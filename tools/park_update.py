"""Prepare or audit a local ARM64 release directory. No uploads, signing or APK installs.

From Park with Android SDK Build Tools 36.0.0, JDK 17+ and Python 3.11+:
  python -m tools.park_update build --target NEW --base OLD --out FRESH_DIR
  python -m tools.park_update verify --manifest FRESH_DIR/update.json --base OLD

NEW and OLD can be APK files or their release directories. Repeat --base for direct
upgrades from several older builds. Omit --base for a full-APK-only release.
The manifest is unsigned. Clients must independently verify the final APK against
the installed package, version and signing certificate before requesting installation.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "android/release-certificate.sha256"
PACKAGE = "app.ccbuffet.park"
MAX_BYTES = 512 * 1024 * 1024
MAX_RECORDS = 65536
CHUNK = 256 * 1024
MAGIC = b"CCBDLT01"
HEADER = struct.Struct(">8s32s32sq")
COPY = struct.Struct(">qi")
LITERAL = struct.Struct(">i")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def size(path):
    length = path.stat().st_size
    if not 0 < length <= MAX_BYTES:
        raise ValueError(f"Empty or oversized file: {path.name}")
    return length


def local(path):
    if path.drive.startswith("\\\\"):
        raise ValueError("Only local paths are supported")
    return path.resolve()


def relative_file(folder, name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(/[A-Za-z0-9][A-Za-z0-9_.-]*)*", name):
        raise ValueError("Unsafe release filename")
    path = folder / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Invalid file or link in release directory")
    return path


def read_manifest(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate manifest field")
        return result

    if path.stat().st_size > 65536:
        raise ValueError("Oversized manifest")
    result = json.loads(path.read_bytes().decode("utf8"), object_pairs_hook=unique)
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    return result


def asset(folder, metadata, suffix):
    if not isinstance(metadata, dict):
        raise ValueError("Invalid release asset")
    name = metadata["file"]
    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,158}", name)
            or not name.endswith(suffix) or type(metadata["bytes"]) is not int):
        raise ValueError("Invalid release asset")
    return relative_file(folder, name)


def apk_file(path):
    path = local(path)
    if path.is_dir():
        for name in ("version.json", "update.json"):
            version = path / name
            if version.is_file():
                return relative_file(path, read_manifest(version).get("file", "ccbuffet.apk"))
        return relative_file(path, "ccbuffet.apk" if (path / "ccbuffet.apk").is_file() else "candidate/ccbuffet.apk")
    if path.suffix.lower() != ".apk" or not path.is_file():
        raise ValueError(f"Missing APK: {path}")
    return path


def run(path, *cmd):
    result = subprocess.run([*cmd, "./" + path.name], cwd=path.parent, capture_output=True,
                            encoding="utf8", errors="replace")
    if result.returncode:
        raise ValueError(f"{cmd[0].name} rejected {path.name}: {result.stderr[-500:]}")
    return result.stdout


def identity(path):
    """Check the actual historical APK without requiring its sources in the current build."""
    length = size(path)
    if path.suffix.lower() != ".apk":
        raise ValueError("Expected an APK")
    sdk = Path(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or Path.home() / "AppData/Local/Android/Sdk")
    java = Path(os.getenv("JAVA_HOME") or Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Android/Android Studio/jbr")
    tools = sdk / "build-tools/36.0.0"
    exe = ".exe" if os.name == "nt" else ""
    signer = run(path, java / ("bin/java" + exe), "-XX:-UsePerfData", "-jar", tools / "lib/apksigner.jar",
                 "verify", "--verbose", "--print-certs")
    pinned = PIN.read_text("ascii").strip().lower()
    certs = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]{64})$", signer, re.M | re.I)
    certs = [cert.lower() for cert in certs]
    if certs != [pinned] or "Verified using v2 scheme (APK Signature Scheme v2): true" not in signer:
        raise ValueError("APK signer does not match the pinned ccbuffet release certificate")
    manifest = run(path, tools / ("aapt" + exe), "dump", "badging")
    match = re.search(r"^package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'", manifest)
    if (not match or match[1] != PACKAGE or not 0 < int(match[2]) <= 2147483647 or "application-debuggable" in manifest
            or not re.search(r"^native-code: 'arm64-v8a'$", manifest, re.M)):
        raise ValueError("Expected a release APK for app.ccbuffet.park, arm64-v8a only")
    info = dict(package=PACKAGE, versionCode=int(match[2]), version=match[3], bytes=length,
                sha256=digest(path), signerSha256=pinned)
    metadata = path.with_name("version.json")
    if metadata.is_file():
        expected = read_manifest(metadata)
        if any(expected.get(k) != v for k, v in info.items()):
            raise ValueError(f"APK and version.json disagree: {path}")
    return info


def baselines(paths, target):
    releases = {}
    for supplied in paths:
        path = apk_file(supplied)
        info = identity(path)
        code = info["versionCode"]
        if (code >= target["versionCode"] or code in releases or info["package"] != target["package"]
                or info["signerSha256"] != target["signerSha256"]):
            raise ValueError("Expected distinct older versions signed by the same release signer")
        releases[code] = (path, info)
    return releases


def entries(path):
    """Index compressed payload bytes only, independently of ZIP padding and entry names."""
    with zipfile.ZipFile(path) as archive, path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as apk:
        for entry in sorted(archive.infolist(), key=lambda e: e.header_offset):
            length = entry.compress_size
            if length < 24:
                continue
            name, extra = struct.unpack_from("<HH", apk, entry.header_offset + 26)
            offset = entry.header_offset + 30 + name + extra
            if offset + length > len(apk):
                raise ValueError("APK payload outside file")
            yield offset, length, hashlib.sha256(memoryview(apk)[offset:offset + length]).digest()


def chunks(stream, n):
    while n:
        data = stream.read(min(n, CHUNK))
        if not data:
            raise ValueError("Truncated payload")
        yield data
        n -= len(data)


def write_patch(base, old, target, new, dest):
    # Preserve the already-signed target byte for byte. All headers, alignment,
    # central directory, and signing block are emitted as literal bytes.
    indexed = {key: pos for pos, _, key in entries(base)}
    compressor = zlib.compressobj(6)
    count = 0
    with target.open("rb") as src, dest.open("xb") as patch:
        patch.write(HEADER.pack(MAGIC, bytes.fromhex(old["sha256"]), bytes.fromhex(new["sha256"]), new["bytes"]))

        def record(command):
            nonlocal count
            count += 1
            if count > MAX_RECORDS:
                raise ValueError("Too many patch records")
            patch.write(compressor.compress(command))

        def literal(length):
            if length > 0:
                record(b"\x02" + LITERAL.pack(length))
                for data in chunks(src, length):
                    patch.write(compressor.compress(data))

        for offset, length, key in entries(target):
            if key not in indexed:
                continue
            if offset < src.tell():
                raise ValueError("Overlapping APK entries")
            literal(offset - src.tell())
            record(b"\x01" + COPY.pack(indexed[key], length))
            src.seek(offset + length)
        literal(new["bytes"] - src.tell())
        patch.write(compressor.compress(b"\x00"))
        patch.write(compressor.flush())
    return dict(fromCode=old["versionCode"], fromSha256=old["sha256"], file=dest.name,
                bytes=size(dest), sha256=digest(dest))


class Records(io.RawIOBase):
    """Bounded zlib reader rejecting truncated streams and bytes after zlib EOF."""

    def __init__(self, stream):
        self.stream = stream
        self.z = zlib.decompressobj()

    def readable(self):
        return True

    def readinto(self, buf):
        if not buf:
            return 0
        while not self.z.eof:
            block = self.z.unconsumed_tail or self.stream.read(65536)
            if not block:
                raise ValueError("Truncated zlib stream")
            plain = self.z.decompress(block, len(buf))
            if self.z.eof and (self.z.unused_data or self.stream.read(1)):
                raise ValueError("Trailing patch bytes")
            if plain:
                buf[:len(plain)] = plain
                return len(plain)
        return 0


def unpack(stream, layout):
    raw = stream.read(layout.size)
    if len(raw) != layout.size:
        raise ValueError("Truncated header or command")
    return layout.unpack(raw)


def replay(base, patch, target):
    """Reconstruct into SHA-256 using only the base APK and patch, never reading target payloads."""
    total = reused = records = 0
    output = hashlib.sha256()
    length = size(base)
    size(patch)
    with patch.open("rb") as src, base.open("rb") as old:
        magic, before, after, expected = unpack(src, HEADER)
        if (magic != MAGIC or before.hex() != digest(base) or after.hex() != target["sha256"]
                or expected != target["bytes"] or not 0 < expected <= MAX_BYTES):
            raise ValueError("Patch header does not match the base and target APKs")
        with io.BufferedReader(Records(src)) as commands:
            while True:
                op = commands.read(1)
                if op == b"\x00":
                    if commands.read(1):
                        raise ValueError("Unexpected command after end marker")
                    break
                records += 1
                if records > MAX_RECORDS:
                    raise ValueError("Too many records")
                if op == b"\x01":
                    start, n = unpack(commands, COPY)
                    if start < 0 or start + n > length:
                        raise ValueError("Copy outside base APK")
                    old.seek(start)
                    stream = old
                    reused += n
                elif op == b"\x02":
                    n, = unpack(commands, LITERAL)
                    stream = commands
                else:
                    raise ValueError("Unknown or missing command")
                if not 0 < n <= expected - total:
                    raise ValueError("Invalid record length")
                for block in chunks(stream, n):
                    output.update(block)
                total += n
    if total != expected or output.digest() != after:
        raise ValueError("Reconstructed APK length or SHA-256 mismatch")
    return dict(reconstructedSha256=output.hexdigest(), reconstructedBytes=total, reusedBytes=reused, records=records)


def audit(folder, manifest, bases):
    results = []
    patches = manifest["patches"]
    if not isinstance(patches, list) or len(patches) != len(bases):
        raise ValueError("Supply exactly one --base for each patch")
    seen = set()
    for patch in patches:
        path = asset(folder, patch, ".ccpatch")
        code = patch["fromCode"]
        if type(code) is not int or code not in bases or code in seen:
            raise ValueError("Unknown or duplicate patch base")
        seen.add(code)
        base, info = bases[code]
        if (info["sha256"] != patch["fromSha256"] or size(path) != patch["bytes"]
                or digest(path) != patch["sha256"]):
            raise ValueError("Patch metadata mismatch")
        results.append(dict(fromCode=code, patchBytes=patch["bytes"], **replay(base, path, manifest)))
    return dict(versionCode=manifest["versionCode"], targetSha256=manifest["sha256"],
                targetBytes=manifest["bytes"], verifiedPatches=results)


def verify(path, base_paths):
    path = local(path)
    manifest = read_manifest(path)
    if not isinstance(manifest.get("notes", ""), str):
        raise ValueError("Notes must be text")
    expected = identity(asset(path.parent, manifest, ".apk"))
    if any(manifest.get(k) != v or type(manifest[k]) is not type(v) for k, v in expected.items()):
        raise ValueError("Manifest differs from signed APK")
    return audit(path.parent, manifest, baselines(base_paths, expected))


def build(target_path, base_paths, output, notes=""):
    if output.is_symlink() or output.exists():
        raise ValueError("Choose a fresh output directory")
    output = local(output)
    target = apk_file(target_path)
    manifest = identity(target)
    bases = baselines(base_paths, manifest)
    manifest["file"] = f"ccbuffet-{manifest['versionCode']}.apk"
    if notes.strip():
        manifest["notes"] = notes.strip()
    manifest["patches"] = []
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "payload"
        stage.mkdir()
        apk = stage / manifest["file"]
        shutil.copyfile(target, apk)
        if digest(apk) != manifest["sha256"]:
            raise ValueError("Copied APK differs from signed input")
        for code, (base, old) in sorted(bases.items(), reverse=True):
            dest = stage / f"ccbuffet-{code}-{manifest['versionCode']}.ccpatch"
            manifest["patches"].append(write_patch(base, old, apk, manifest, dest))
        contents = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf8")
        if len(contents) > 65536:
            raise ValueError("Oversized manifest")
        (stage / "update.json").write_bytes(contents)
        result = audit(stage, manifest, bases)
        stage.rename(output)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(dest="action", required=True)
    for name in ("build", "verify"):
        sub = subs.add_parser(name)
        sub.add_argument("--base", type=Path, action="append", default=[], help="Older signed APK or release folder")
        if name == "build":
            sub.add_argument("--target", type=Path, required=True)
            sub.add_argument("--out", type=Path, required=True, help="New delivery directory")
            sub.add_argument("--notes", default="")
        else:
            sub.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "build":
            report = build(args.target, args.base, args.out, args.notes)
        else:
            report = verify(args.manifest, args.base)
    except (OSError, KeyError, TypeError, ValueError, zlib.error, zipfile.BadZipFile, struct.error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

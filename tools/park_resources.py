"""Build or verify an offline, signed snapshot of the resource differences from one ARM64 APK.

Run from Park using Python 3.11+, NumPy and the local Android release toolchain. Only the
publisher invokes build. It requires the existing release identity and never generates keys.
  python -m tools.park_resources build --app NEW --kit KIT --revision 1 --out FRESH_DIR
  python -m tools.park_resources verify --app NEW --manifest FRESH_DIR/update.json

KIT can be the kit or assets/runtime directory. It must represent the whole desired
runtime, including earlier unreverted changes. Pass --manifest PREVIOUS/update.json
to carry forward an APK, patches and revision checks. Omitted overrides revert to the
APK, including an empty snapshot. Use --include models/generation.json for a smoke test.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
import zlib

from tools import park_update as app

KIND = "ccbuffet-resources-v1"
LIMIT = 1536 * 1024 * 1024
CODECS = {
    **{f"fonts/{n}.ttf": "xz" for n in ("Sans", "Serif", "WenKai")},
    **{f"models/{n}.ort": "weights" for n in ("ctd", "decoder", "det", "en", "encoder", "image_memory", "lama", "multi")},
    **{f"models/{n}": "copy" for n in ("en.yml", "generation.json", "multi.yml", "preprocessor.json", "vocab.txt")},
}
DEFAULT_KIT = app.ROOT / ".tools/android/kit"
PUBLIC = ("package", "versionCode", "version", "signerSha256")
HEX = re.compile("[0-9a-f]{64}")


def valid_number(value, limit):
    return type(value) is int and 0 < value <= limit


def java(operation, pin, data, *args, env=None):
    home = Path(os.getenv("JAVA_HOME") or Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Android/Android Studio/jbr")
    executable = home / ("bin/java.exe" if os.name == "nt" else "bin/java")
    result = subprocess.run(
        [executable, "-XX:-UsePerfData", "tools/SignData.java", operation, pin, *args],
        cwd=app.ROOT, input=data, env=env, capture_output=True, timeout=90,
    )
    if result.returncode:
        raise ValueError(f"Resource {operation} failed. Check JDK, signing identity and data.")
    return result.stdout.decode("ascii").splitlines()


def sign(raw, pin):
    # Keep verification independent of the publisher's private files and Windows account.
    from tools import android_release

    if not all(p.is_file() and not p.is_symlink() and p.resolve() == p
               for p in (android_release.KEY, android_release.PASS, android_release.CERT)):
        raise ValueError("Restore the existing release credentials before signing")
    env = android_release.credentials()
    try:
        der, signature = java("sign", pin, raw, android_release.KEY.relative_to(app.ROOT), env=env)
    finally:
        env.pop("CCBUFFET_SIGN_PASS", None)
    return dict(payload=base64.b64encode(raw).decode("ascii"), certificate=der, signature=signature)


def check_meta(name, meta):
    if name not in CODECS or not isinstance(meta, dict) or meta.get("codec") != CODECS[name]:
        raise ValueError("Unknown resource or incorrect codec")
    keys = {"bytes", "codec", "hash"}
    if name == "models/decoder.ort":
        keys.add("word_table")
        offset = meta.get("word_table")
        if type(offset) is not int or offset < 0 or offset % 4 or offset + 6144 * 768 * 4 > meta["bytes"]:
            raise ValueError("Invalid decoder word table")
    if (set(meta) != keys or not valid_number(meta["bytes"], app.MAX_BYTES)
            or not HEX.fullmatch(meta["hash"])):
        raise ValueError("Invalid resource metadata")


def check_catalog(catalog):
    if not isinstance(catalog, dict) or set(catalog) != set(CODECS):
        raise ValueError("Expected exactly the 16 supported runtime resources")
    for name, meta in catalog.items():
        check_meta(name, meta)
    if sum(m["bytes"] for m in catalog.values()) > LIMIT:
        raise ValueError("Runtime exceeds 1.5 GiB")
    return catalog


def unpack_envelope(envelope, info):
    if set(envelope) != {"payload", "certificate", "signature"}:
        raise ValueError("Unexpected resource envelope")
    data = "\n".join(envelope[key] for key in ("payload", "certificate", "signature")).encode("ascii")
    pin = info["signerSha256"]
    if hashlib.sha256(base64.b64decode(envelope["certificate"], validate=True)).hexdigest() != pin:
        raise ValueError("Resource certificate differs from release signer")
    java("verify", pin, data)
    payload = json.loads(base64.b64decode(envelope["payload"], validate=True).decode("utf8"))
    if (set(payload) != {"kind", "package", "appCode", "revision", "notes", "files"}
            or payload["kind"] != KIND or payload["package"] != app.PACKAGE
            or type(payload["appCode"]) is not int or payload["appCode"] != info["versionCode"]
            or not valid_number(payload["revision"], 2147483647) or not isinstance(payload["notes"], str)
            or not isinstance(payload["files"], list) or len(payload["files"]) > len(CODECS)):
        raise ValueError("Incorrect resource package, revision or snapshot")
    names = set()
    total = 0
    for row in payload["files"]:
        if (set(row) != {"name", "file", "bytes", "sha256", "meta"} or row["name"] in names
                or not valid_number(row["bytes"], app.MAX_BYTES) or not HEX.fullmatch(row["sha256"])
                or row["file"] != row["sha256"] + ".ccb"):
            raise ValueError("Invalid or duplicated resource")
        check_meta(row["name"], row["meta"])
        names.add(row["name"])
        total += row["meta"]["bytes"]
    if total > LIMIT:
        raise ValueError("Resource snapshot exceeds 1.5 GiB")
    return payload


class Probe:
    """Inspect the file type without retaining the whole decoded model in memory."""

    def __init__(self):
        self.head = bytearray()

    def write(self, data):
        if len(self.head) < 8:
            self.head.extend(data[:8 - len(self.head)])


def check_content(path, name, meta):
    # Reuse the exact bounded Android decompressor, including the decoded SHA-256 check.
    import ink

    adapter = str(app.ROOT / "android/app/src/main/python/ink")
    if adapter not in ink.__path__:
        ink.__path__.append(adapter)
    from ink.android_platform import _decode

    probe = Probe()
    with path.open("rb") as source:
        _decode(source, probe, meta)
    if name.endswith(".ort") and probe.head[4:] != b"ORTM":
        raise ValueError("Expected an ORT model")
    if name.endswith(".ttf") and probe.head[:4] not in (b"\0\1\0\0", b"OTTO", b"ttcf"):
        raise ValueError("Expected a font")
    if name.endswith(".json"):
        with path.open("r", encoding="utf8") as source:
            if not isinstance(json.load(source), dict):
                raise ValueError("Expected JSON configuration")
    elif meta["codec"] == "copy":
        with path.open("r", encoding="utf8") as source:
            while block := source.read(65536):
                if "\x00" in block:
                    raise ValueError("Expected UTF-8 text")


def collect(apk, kit, include, stage):
    kit = app.local(kit)
    folder = kit if (kit / "manifest.json").is_file() else kit / "assets/runtime"
    current = check_catalog(app.read_manifest(app.relative_file(folder, "manifest.json")))
    if len(set(include)) != len(include) or set(include) - CODECS.keys():
        raise ValueError("Use each supported resource name at most once")
    rows = []
    with zipfile.ZipFile(apk) as archive:
        bundled = check_catalog(json.loads(archive.read("assets/runtime/manifest.json")))
        for name, meta in sorted(current.items()):
            src = app.relative_file(folder, name + ".ccb")
            length = app.size(src)
            digest = app.digest(src)
            if name not in include and meta == bundled[name]:
                with archive.open(f"assets/runtime/{name}.ccb") as original:
                    if hashlib.file_digest(original, "sha256").hexdigest() != digest:
                        # Alternate compression is acceptable only if it restores the original data.
                        check_content(src, name, meta)
                continue
            dest = stage / (digest + ".ccb")
            if not dest.exists():
                shutil.copyfile(src, dest)
            if app.size(dest) != length or app.digest(dest) != digest:
                raise ValueError("Changed kit while copying")
            check_content(dest, name, meta)
            rows.append(dict(name=name, file=dest.name, bytes=length, sha256=digest, meta=meta))
    return rows


def index(info, manifest, stage=None):
    """Verify existing APK assets. Copy only explicitly listed APK and patch files."""
    result = {key: info[key] for key in PUBLIC}
    result["patches"] = []
    if manifest is None:
        return result
    manifest = app.local(manifest)
    data = app.read_manifest(manifest)
    if any(data.get(key) != info[key] for key in PUBLIC):
        raise ValueError("Manifest is for a different app build")
    if "resources" in data:
        result["resources"] = data["resources"]
    if "file" not in data:
        if data.get("patches") or "bytes" in data or "sha256" in data:
            raise ValueError("Missing APK in update manifest")
        return result
    if not isinstance(data.get("patches"), list) or any(data.get(k) != v for k, v in info.items()):
        raise ValueError("APK identity or patch list differs from release")
    if "notes" in data:
        if not isinstance(data["notes"], str):
            raise ValueError("APK notes must be text")
        result["notes"] = data["notes"]
    result.update(file=data["file"], bytes=info["bytes"], sha256=info["sha256"])
    seen = set()
    for row in [data, *data["patches"]]:
        is_apk = row is data
        src = app.asset(manifest.parent, row, ".apk" if is_apk else ".ccpatch")
        dest = src
        if stage is not None:
            dest = stage / src.name
            if dest.exists():
                raise ValueError("Repeated release filename")
            shutil.copyfile(src, dest)
        if app.size(dest) != row["bytes"] or app.digest(dest) != row["sha256"]:
            raise ValueError("Existing APK or patch differs from manifest")
        if is_apk:
            continue
        code = row["fromCode"]
        with dest.open("rb") as stream:
            magic, old, new, count = app.unpack(stream, app.HEADER)
        if (set(row) != {"fromCode", "fromSha256", "file", "sha256", "bytes"}
                or not valid_number(code, info["versionCode"] - 1) or code in seen
                or magic != app.MAGIC or old.hex() != row["fromSha256"]
                or new.hex() != info["sha256"] or count != info["bytes"]):
            raise ValueError("Patch references a different APK")
        seen.add(code)
        result["patches"].append(row)
    return result


def summary(snapshot):
    return dict(appCode=snapshot["appCode"], revision=snapshot["revision"],
                files=[row["name"] for row in snapshot["files"]],
                packedBytes=sum(row["bytes"] for row in snapshot["files"]))


def build(apk, kit, out, revision, *, manifest=None, notes="", include=()):
    if out.exists() or out.is_symlink() or not valid_number(revision, 2147483647):
        raise ValueError("Choose a new directory and positive revision")
    apk = app.apk_file(apk)
    info = app.identity(apk)
    out = app.local(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage = Path(tmp) / "release"
        stage.mkdir()
        data = index(info, manifest, stage)
        if "resources" in data and revision <= unpack_envelope(data["resources"], info)["revision"]:
            raise ValueError("Increment the resource revision for this APK")
        rows = collect(apk, kit, include, stage)
        snapshot = dict(kind=KIND, package=app.PACKAGE, appCode=info["versionCode"], revision=revision,
                        notes=notes, files=rows)
        raw = json.dumps(snapshot, separators=(",", ":"), ensure_ascii=False).encode("utf8")
        if len(raw) >= 49152:
            raise ValueError("Resource payload too large")
        data["resources"] = sign(raw, info["signerSha256"])
        if unpack_envelope(data["resources"], info) != snapshot:
            raise ValueError("Generated snapshot did not round trip")
        contents = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf8")
        if len(contents) >= 65536:
            raise ValueError("Keep update.json below 64 KiB")
        (stage / "update.json").write_bytes(contents)
        stage.rename(out)
    return summary(snapshot)


def verify(apk, manifest):
    info = app.identity(app.apk_file(apk))
    manifest = app.local(manifest)
    if manifest.stat().st_size >= 65536:
        raise ValueError("Oversized manifest")
    snapshot = unpack_envelope(index(info, manifest)["resources"], info)
    for row in snapshot["files"]:
        path = app.relative_file(manifest.parent, row["file"])
        if app.size(path) != row["bytes"] or app.digest(path) != row["sha256"]:
            raise ValueError("Resource size or SHA-256 mismatch")
        check_content(path, row["name"], row["meta"])
    return summary(snapshot)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subs = parser.add_subparsers(required=True, dest="operation")
    for command in ("build", "verify"):
        sub = subs.add_parser(command)
        sub.add_argument("--app", type=Path, required=True)
        sub.add_argument("--manifest", type=Path, required=command == "verify")
        if command == "build":
            sub.add_argument("--kit", type=Path, default=DEFAULT_KIT)
            sub.add_argument("--revision", type=int, required=True)
            sub.add_argument("--include", choices=sorted(CODECS), action="append", default=[])
            sub.add_argument("--notes", default="")
            sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.operation == "build":
            result = build(args.app, args.kit, args.out, args.revision, manifest=args.manifest,
                           notes=args.notes, include=args.include)
        else:
            result = verify(args.app, args.manifest)
    except (OSError, RuntimeError, KeyError, TypeError, ValueError, EOFError, subprocess.TimeoutExpired,
            struct.error, zipfile.BadZipFile, zlib.error, lzma.LZMAError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

"""Audit both APK-native libraries and the native Python extensions inside Chaquopy archives."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import struct
import subprocess
import zipfile
from pathlib import Path, PurePosixPath

from ink import __version__
from tools.android_core import CORE, validate
from tools.park_assets import KIT as PARK_KIT, NAMES as PARK_SITES, REV as PARK_REVISION

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "app.ccbuffet.park"
ANDROID = ROOT / "android"
KIT = ROOT / ".tools/android/kit"
CERT = ANDROID / "release-certificate.sha256"
MACHINES = {"arm64-v8a": 183, "x86_64": 62}


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(*args, env=None):
    result = subprocess.run(
        [str(x) for x in args],
        cwd=ROOT,
        env=env,
        text=True,
        check=False,
        capture_output=True,
        encoding="utf8",
        errors="replace",
    )
    if result.returncode:
        # No credentials are accepted as command-line arguments.
        raise RuntimeError(f"{Path(args[0]).name} failed: {(result.stdout + result.stderr)[-1200:]}")
    return result.stdout


def build_tools():
    return Path(os.environ["ANDROID_HOME"]) / "build-tools/36.0.0"


def signer(*args, env=None):
    return run(
        Path(os.environ["JAVA_HOME"]) / "bin/java.exe",
        "-jar",
        build_tools() / "lib/apksigner.jar",
        *args,
        env=env,
    )


def signed_identity(path):
    report = signer("verify", "--verbose", "--print-certs", path)
    m = re.search(r"Signer #1 certificate SHA-256 digest: ([a-fA-F0-9]{64})", report)
    if not m or "Verified using v2 scheme (APK Signature Scheme v2): true" not in report:
        raise RuntimeError("APK signer or v2 signature missing")
    value = m[1].lower()
    if CERT.is_file() and value != CERT.read_text("ascii").strip().lower():
        raise RuntimeError("APK signature does not match the pinned update certificate")
    return value


def inspect_elf(name, data, abi):
    if data[:6] != b"\x7fELF\x02\x01" or struct.unpack_from("<H", data, 18)[0] != MACHINES[abi]:
        raise ValueError(f"Unexpected ABI: {name}")
    start = struct.unpack_from("<Q", data, 32)[0]
    size, count = struct.unpack_from("<HH", data, 54)
    loads = []
    for n in range(count):
        header = struct.unpack_from("<IIQQQQQQ", data, start + n * size)
        if header[0] == 1:
            loads.append(header[-1])
            if header[-1] < 16384 or (header[2] - header[3]) % 16384:
                raise ValueError(f"Not 16 KB aligned: {name}")
    if not loads:
        raise ValueError(f"Invalid library: {name}")


def audit_tree(archive, abi, debug, libs, prefix=""):
    for item in archive.infolist():
        name = item.filename
        path = PurePosixPath(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in name
            or path.name.lower().endswith(
                (".p12", ".keystore", ".jks", ".env", ".sqlite", ".sqlite3", ".dpapi")
            )
            or "工作数据" in path.parts
        ):
            raise ValueError(f"Unwanted private or unsafe file: {name}")
        if not debug and (name.startswith(("assets/test-", "assets/sample/")) or path.name.startswith(("mobile_qa.", "review_qa.", "overlap_qa.", "speed_qa."))):
            raise ValueError("Test files in release build")
        if name.endswith(".so"):
            binary = archive.read(item)
            inspect_elf(name, binary, abi)
            if path.name == "ccruntime.so":
                tag = abi.replace("-", "_")
                wheel = KIT / "wheels" / f"ccbuffet_native-1.0-cp313-cp313-android_26_{tag}.whl"
                with zipfile.ZipFile(wheel) as staged:
                    if binary != staged.read("ccruntime.so"):
                        raise RuntimeError("Packaged inference runtime differs from the staged wheel")
            libs.append(prefix + name)
        elif name.endswith(".imy"):
            with zipfile.ZipFile(io.BytesIO(archive.read(item))) as nested:
                audit_tree(nested, abi, debug, libs, name + "!")


def check_assets(archive):
    manifest = json.loads(archive.read("assets/runtime/manifest.json"))
    graphs = {"models/" + name + ".ort" for name in (
        "ctd", "det", "en", "multi", "encoder", "image_memory", "decoder", "lama"
    )}
    if (
        len(manifest) != 16
        or {k for k in manifest if k.endswith(".ort")} != graphs
        or sum(k.endswith(".ttf") for k in manifest) != 3
    ):
        raise RuntimeError("Incomplete runtime manifest")
    decoder = manifest["models/decoder.ort"]
    offset = decoder.get("word_table")
    if (type(offset) is not int or offset < 0 or offset % 4
            or offset + 6144 * 768 * 4 > decoder["bytes"]):
        raise RuntimeError("Invalid runtime decoder word table")
    for name in [*(k + ".ccb" for k in manifest), "manifest.json"]:
        path = KIT / "assets/runtime" / name
        with archive.open("assets/runtime/" + name) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest(path):
                raise RuntimeError("Changed packaged model or font: " + name)
    return sum(int(m["bytes"]) for m in manifest.values())


def check_core(archive):
    validate()
    hasher = hashlib.sha256()
    sources = ["ink/" + key + ".py" for key in CORE] + ["ink/assets.json"]
    with zipfile.ZipFile(io.BytesIO(archive.read("assets/chaquopy/app.imy"))) as src:
        for name in sorted(sources):
            data = src.read(name)
            if data != (ROOT / name).read_bytes():
                raise RuntimeError("Stale shared core: " + name)
            hasher.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
        for name in ("ink/android_pdf.py", "ink/android_platform.py", "ink/inference.py", "ink/mobile_runtime.py"):
            if src.read(name) != (ANDROID / "app/src/main/python" / name).read_bytes():
                raise RuntimeError("Stale Android code: " + name)
        # Chaquopy compiles top-level modules. Their source hashes are in
        # assets/android-inputs.json, checked below against the current tree.
        for name in ("ccbridge.pyc", "park_bridge.pyc", "park_stream.pyc", "mobile_review.pyc", "mobile_settings.pyc"):
            if len(src.read(name)) < 256:
                raise RuntimeError("Missing Chaquopy bridge: " + name)
    return hasher.hexdigest()


def check_park(archive, abi):
    expected = json.loads((PARK_KIT / "assets.sha256.json").read_text("utf8"))
    entries = {}
    for item in archive.infolist():
        name = item.filename
        if not item.flag_bits & 0x800 and not name.isascii():
            name = name.encode("cp437").decode("utf8")
        entries[name] = item
    for path, sha in expected.items():
        raw = archive.read(entries["assets/" + path])
        if hashlib.sha256(raw).hexdigest() != sha:
            raise RuntimeError("Park asset mismatch: " + path)
    sources = json.loads(archive.read("assets/sources/index.json"))
    if tuple(item["key"] for item in sources["sources"]) != PARK_SITES:
        raise RuntimeError("Unexpected sources in bundled catalog")
    files = {p for p in entries if p.startswith("assets/sources/")}
    if files != {"assets/sources/index.json"} | {"assets/sources/" + k + ".js" for k in PARK_SITES}:
        raise RuntimeError("Unexpected bundled script")
    for name in ("libpark_ffi.so", "libjnidispatch.so"):
        if entries["lib/" + abi + "/" + name].file_size < 10_000:
            raise RuntimeError("Invalid JNI library: " + name)
    return {item["key"]: item["version"] for item in sources["sources"]}


def android_inputs():
    sources = [
        p
        for p in (ANDROID / "app/src/main").rglob("*")
        if p.is_file() and p.suffix in {".kt", ".py", ".aidl", ".png", ".xml"}
    ]
    sources += [
        ANDROID / name
        for name in (
            "app/build.gradle",
            "build.gradle",
            "settings.gradle",
            "shared-modules.txt",
            "python-wheels.json",
            "gradle.properties",
            "native/runtime.cpp",
            "native/sources.json",
            "native/CMakeLists.txt",
            "pdf/splice.cpp",
            "pdf/CMakeLists.txt",
            "pdf/sources.json",
        )
    ]
    sources.append(ROOT / "ink/ui_base.py")
    return {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(sources)}


def inspect(path, abi="arm64-v8a", debug=False, signed=True):
    path = Path(path).resolve(strict=True)
    target = path.relative_to(ROOT)
    sdk = build_tools()
    run(sdk / "zipalign.exe", "-c", "-P", 16, 4, target)
    manifest = run(sdk / "aapt2.exe", "dump", "badging", target)
    identity = re.search(r"package: name='([^']+)' versionCode='(\d+)' versionName='([^']+)'", manifest)
    if not identity:
        raise RuntimeError("Cannot read Android manifest")
    package = PACKAGE + (".debug" if debug else "")
    version_code = int(identity[2])
    major, minor, patch = map(int, __version__.split("."))
    if (
        identity[1] != package
        or "application-label:'ccbuffet'" not in manifest
        or identity[3] != __version__
        or version_code // 100 != major * 10000 + minor * 100 + patch
        or ("application-debuggable" in manifest) != debug
        or "minSdkVersion:'26'" not in manifest
        or "targetSdkVersion:'36'" not in manifest
        or f"native-code: '{abi}'" not in manifest
    ):
        raise RuntimeError("Wrong app ID, version, ABI, API levels or build type")
    permissions = set(re.findall(r"uses-permission: name='([^']+)'", manifest))
    known = {
        "android.permission." + n
        for n in (
            "INTERNET",
            "FOREGROUND_SERVICE",
            "POST_NOTIFICATIONS",
            "REQUEST_INSTALL_PACKAGES",
            "FOREGROUND_SERVICE_DATA_SYNC",
            "FOREGROUND_SERVICE_MEDIA_PROCESSING",
        )
    }
    known.add(package + ".DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION")
    if permissions - known:
        raise RuntimeError("Unexpected permission: " + repr(permissions - known))
    libs = []
    with zipfile.ZipFile(path) as z:
        if len(z.namelist()) != len(set(z.namelist())):
            raise ValueError("Duplicate APK entries")
        audit_tree(z, abi, debug, libs)
        if not all(
            any(p.endswith(name) for p in libs) for name in ("cv2.so", "ccruntime.so", "libonnxruntime.so", "libccpdf.so")
        ):
            raise RuntimeError("Missing native components")
        if debug:
            graph = KIT / "qa/test-thread-scale.ort"
            bundled_graph = "assets/test-thread-scale.ort"
            # The public distribution excludes the internal instrumentation suite.
            # If either side includes the test graph, still require a byte match.
            if (ANDROID / "app/src/androidTest").is_dir() or graph.exists() or bundled_graph in z.namelist():
                if not graph.is_file() or bundled_graph not in z.namelist() or z.read(bundled_graph) != graph.read_bytes():
                    raise RuntimeError("Missing or stale test graph")
        expanded = check_assets(z)
        bundled = check_park(z, abi)
        for name in ("qpdf-NOTICE.md", "qpdf-LICENSE.txt"):
            if z.read("assets/notices/" + name) != (KIT / "assets/notices" / name).read_bytes():
                raise RuntimeError("Missing or outdated PDF license: " + name)
        core_sha = check_core(z)
        source_map = z.read("assets/android-inputs.json")
        if json.loads(source_map) != android_inputs():
            raise RuntimeError("Android sources have changed since APK build")
        for file in ("THIRD_PARTY.md", "android/THIRD_PARTY_ANDROID.md", "AppsScript.gs"):
            if z.read("assets/notices/" + Path(file).name) != (ROOT / file).read_bytes():
                raise RuntimeError("Missing or outdated notice: " + file)
    report = dict(
        package=package,
        version=__version__,
        versionCode=version_code,
        parkRevision=PARK_REVISION,
        parkSources=bundled,
        abi=abi,
        minSdk=26,
        targetSdk=36,
        bytes=path.stat().st_size,
        sha256=digest(path),
        elf16k=len(libs),
        expandedBytes=expanded,
        sharedCoreSha256=core_sha,
        androidSourceSha256=hashlib.sha256(source_map).hexdigest(),
    )
    if not debug and signed:
        report["signerSha256"] = signed_identity(target)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("apk", type=Path)
    parser.add_argument("--abi", choices=MACHINES, default="arm64-v8a")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    print(json.dumps(inspect(args.apk, args.abi, args.debug), indent=2))

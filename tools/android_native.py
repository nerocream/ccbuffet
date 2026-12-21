"""Cross-compile the Python OpenCV bindings, ORT bridge and font renderer with the Android NDK."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "android/native"
BASE = ROOT / ".tools/android"
SOURCES = BASE / "sources"
KIT = BASE / "kit"
DEPS = BASE / "deps"
CV = DEPS / "opencv-4.13.0"
HB = DEPS / "uharfbuzz-0.57.0/harfbuzz"
ABIS = ("arm64-v8a", "x86_64")
LOCK = json.loads((NATIVE / "sources.json").read_text("utf8"))
PYTHON_LOCK = json.loads((ROOT / "android/python-wheels.json").read_text("utf8"))


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def obtain(name, catalogue=LOCK):
    entry = catalogue[name]
    path = SOURCES / name
    if not path.exists() or digest(path) != entry["sha256"]:
        if os.environ.get("CC_ANDROID_OFFLINE") == "1":
            raise RuntimeError(f"Offline build needs verified input {name}")
        SOURCES.mkdir(parents=True, exist_ok=True)
        cmd = ["curl.exe", "-fsSL", "--connect-timeout", "20", "--retry", "3"]
        url = entry["url"]
        if url.endswith("/"):
            index = subprocess.check_output(cmd + [url]).decode("utf8")
            match = re.search(r'href="(https://pypi\.flet\.dev/[^"]+/' + re.escape(name) + r")#", index)
            if not match:
                raise ValueError(f"Missing pinned wheel: {name}")
            url = match[1]
        partial = path.with_suffix(path.suffix + ".part")
        subprocess.run(cmd + ["-o", partial, url], check=True)
        if digest(partial) != entry["sha256"]:
            raise ValueError(f"SHA-256 mismatch for {name}")
        partial.replace(path)
    return path


def wheelhouse(abi):
    """Expose only version-locked and hashed third-party packages to Gradle's pip."""
    files = {**PYTHON_LOCK, **{n: m for n, m in LOCK.items() if n.startswith(("pillow-", "numpy-"))}}
    dest = KIT / "python"
    dest.mkdir(parents=True, exist_ok=True)
    for wheel in dest.glob("*.whl"):
        if wheel.name not in files:
            raise ValueError(f"Unexpected wheel in the local package directory: {wheel.name}")
    for name, ref in files.items():
        if "android_24_" in name and not name.endswith(abi.replace("-", "_") + ".whl"):
            continue
        source = obtain(name, files)
        target = dest / name
        if not target.is_file() or digest(target) != ref["sha256"]:
            shutil.copyfile(source, target)
            if digest(target) != ref["sha256"]:
                raise RuntimeError(f"Failed to stage {name}")


def prepare(abi, refresh=False):
    deps = DEPS / abi
    jni = KIT / "jni" / abi
    notices = KIT / "assets/notices"
    for folder in (deps, jni, notices):
        folder.mkdir(parents=True, exist_ok=True)
    tag = abi.replace("-", "_")
    lock_id = digest(NATIVE / "sources.json")
    stamp = deps / ".ready"
    if (
        not refresh
        and stamp.exists()
        and stamp.read_text() == lock_id
        and (jni / "libonnxruntime.so").exists()
        and (HB / "src/harfbuzz.cc").exists()
        and (CV / "modules/python/test/CMakeLists.txt").exists()
    ):
        return deps
    for name in LOCK:
        if name.endswith(".tar.gz"):
            continue
        if "android_24_" in name and not name.endswith(f"_{tag}.whl"):
            continue
        if name.startswith("target-") and not name.endswith(abi + ".zip"):
            continue
        with zipfile.ZipFile(obtain(name)) as z:
            for member in z.namelist():
                if member.endswith("/"):
                    continue
                if name.endswith(".aar"):
                    if member.startswith("headers/") or member == f"jni/{abi}/libonnxruntime.so":
                        z.extract(member, deps / "ort")
                        if member.endswith(".so"):
                            shutil.copyfile(deps / "ort" / member, jni / Path(member).name)
                elif member.startswith(("include/", "jniLibs/", "pybind11/include/", "numpy/_core/include/")):
                    z.extract(member, deps)
                elif member.startswith("opt/include/") and "libfreetype" in name:
                    z.extract(member, deps)
                elif member.startswith("opt/lib/") and member.endswith(".so") and "turbojpeg" not in member:
                    z.extract(member, deps)
                    shutil.copyfile(deps / member, jni / Path(member).name)
                elif ".dist-info/licenses/" in member:
                    # Use plain names so the APK also carries the license files from native wheels.
                    suffix = member.split(".dist-info/licenses/")[-1].replace("/", "_")
                    (notices / (name.split("-")[0] + "_" + suffix + ".txt")).write_bytes(z.read(member))
    if not (HB / "src/harfbuzz.cc").is_file():
        subprocess.run(
            [
                "tar.exe",
                "-xf",
                obtain("uharfbuzz-0.57.0.tar.gz"),
                "-C",
                DEPS,
                "uharfbuzz-0.57.0/harfbuzz/src",
                "uharfbuzz-0.57.0/harfbuzz/COPYING",
            ],
            check=True,
        )
    if not (CV / "modules/python/test/CMakeLists.txt").is_file():
        subprocess.run(["tar.exe", "-xf", obtain("opencv4-4.13.0.tar.gz"), "-C", DEPS], check=True)
    # OpenCV disables all Python targets on Android before inspecting custom headers.
    # Only enable that target in the disposable source cache, never on the desktop.
    cmake = CV / "modules/python/CMakeLists.txt"
    source = cmake.read_text("utf8")
    guard = "if(ANDROID OR APPLE_FRAMEWORK OR WINRT)"
    if guard in source:
        cmake.write_text(source.replace(guard, "if(APPLE_FRAMEWORK OR WINRT)", 1), "utf8")
    elif "if(APPLE_FRAMEWORK OR WINRT)" not in source:
        raise RuntimeError("Review OpenCV's Android binding guard")
    shutil.copyfile(CV / "LICENSE", notices / "OpenCV.txt")
    shutil.copyfile(HB / "COPYING", notices / "HarfBuzz.txt")
    stamp.write_text(lock_id)
    return deps


def make_wheel(abi, binaries):
    name, version = "ccbuffet_native", "1.0"
    tag = "cp313-cp313-android_26_" + abi.replace("-", "_")
    info = f"{name}-{version}.dist-info"
    dest = KIT / "wheels" / f"{name}-{version}-{tag}.whl"
    dest.parent.mkdir(parents=True, exist_ok=True)
    items = {f.name: f.read_bytes() for f in binaries}
    items[info + "/METADATA"] = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".encode()
    items[info + "/WHEEL"] = f"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: {tag}\n".encode()
    records = []
    tmp = dest.with_suffix(".part")
    with zipfile.ZipFile(tmp, "w") as z:
        for key, data in items.items():
            h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            z.writestr(zipfile.ZipInfo(key), data)
            records.append(f"{key},sha256={h},{len(data)}")
        z.writestr(zipfile.ZipInfo(info + "/RECORD"), "\n".join(records + [info + "/RECORD,,", ""]))
    if dest.is_file() and digest(dest) == digest(tmp):
        tmp.unlink()
    else:
        tmp.replace(dest)
    print(f"Ready: {dest}", flush=True)


def fingerprint(abi):
    inputs = [path for path in NATIVE.rglob("*") if path.is_file()] + [Path(__file__)]
    wheel = KIT / "wheels" / f"ccbuffet_native-1.0-cp313-cp313-android_26_{abi.replace('-', '_')}.whl"
    outputs = [wheel, *sorted((KIT / "jni" / abi).glob("*.so"))]
    return {
        "inputs": {p.relative_to(ROOT).as_posix(): digest(p) for p in sorted(inputs)},
        "outputs": {p.relative_to(ROOT).as_posix(): digest(p) for p in outputs if p.is_file()},
    }


def build(abi, jobs, rebuild=False):
    wheelhouse(abi)
    # Verify local binary inputs on every build, even when CMake can be skipped.
    for name in LOCK:
        if (
            name.endswith(".whl")
            and "android_24_" in name
            and not name.endswith(abi.replace("-", "_") + ".whl")
        ):
            continue
        if name.startswith("target-") and not name.endswith(abi + ".zip"):
            continue
        obtain(name)
    stamp = BASE / f"native-{abi}.json"
    previous = json.loads(stamp.read_text("utf8")) if stamp.is_file() else None
    state = fingerprint(abi)
    if not rebuild and previous == state and (KIT / "assets/notices/OpenJPEG.txt").is_file():
        print(f"Verified native runtime for {abi}", flush=True)
        return
    deps = prepare(abi, refresh=rebuild or previous is None or previous["outputs"] != state["outputs"])
    shutil.copyfile(CV / "3rdparty/openjpeg/LICENSE", KIT / "assets/notices/OpenJPEG.txt")
    sdk = Path(os.environ["ANDROID_HOME"])
    ndk = sdk / "ndk/28.2.13676358"
    bin_dir = sdk / "cmake/3.22.1/bin"
    cmake = bin_dir / "cmake.exe"
    strip = ndk / "toolchains/llvm/prebuilt/windows-x86_64/bin/llvm-strip.exe"
    os.environ["PYTHONUTF8"] = "1"
    common = [
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=MinSizeRel",
        "-DANDROID_PLATFORM=android-26",
        "-DANDROID_STL=c++_static",
        "-DANDROID_ABI=" + abi,
        "-DCMAKE_MAKE_PROGRAM=" + (bin_dir / "ninja.exe").as_posix(),
        "-DCMAKE_TOOLCHAIN_FILE=" + (ndk / "build/cmake/android.toolchain.cmake").as_posix(),
    ]
    native = BASE / f"build-{abi}"
    cv = BASE / f"cv-{abi}"
    # The OpenCV 4.13 generator doesn't invalidate headers when BUILD_LIST grows.
    # Invalidate just this generated artifact if the codec bindings are missing.
    header = cv / "modules/python_bindings_generator/pyopencv_generated_include.h"
    if header.exists() and "imgcodecs.hpp" not in header.read_text("utf8"):
        header.unlink()

    def compile_target(src, dst, target, flags):
        subprocess.run([cmake, "-S", src, "-B", dst, *common, *flags], check=True)
        subprocess.run([cmake, "--build", dst, "--target", target, "--parallel", str(jobs)], check=True)

    compile_target(NATIVE, native, "ccruntime", ["-DDEPS=" + deps.as_posix(), "-DHB=" + HB.as_posix()])
    disabled = (
        "BUILD_SHARED_LIBS BUILD_TESTS BUILD_PERF_TESTS BUILD_EXAMPLES BUILD_ANDROID_EXAMPLES "
        "BUILD_ANDROID_PROJECTS BUILD_ANDROID_SERVICE BUILD_DOCS BUILD_JAVA BUILD_KOTLIN_EXTENSIONS "
        "BUILD_opencv_apps BUILD_opencv_world BUILD_opencv_python2 ENABLE_PRECOMPILED_HEADERS "
        "WITH_IPP WITH_FFMPEG WITH_TBB WITH_OPENCL WITH_LAPACK WITH_EIGEN WITH_ITT WITH_OPENEXR WITH_KLEIDICV "
        "WITH_PROTOBUF WITH_TIFF WITH_JASPER WITH_PNG WITH_JPEG WITH_WEBP WITH_ADE "
        "WITH_ANDROID_MEDIANDK WITH_ANDROID_NATIVE_CAMERA WITH_FLATBUFFERS"
    )
    exe = Path(sys.executable).as_posix()
    lib = (deps / f"jniLibs/{abi}/libpython3.13.so").as_posix()
    compile_target(
        CV,
        cv,
        "opencv_python3",
        [
            *["-D" + name + "=OFF" for name in disabled.split()],
            "-DBUILD_LIST=core,imgproc,photo,imgcodecs,python3",
            "-DBUILD_opencv_python3=ON",
            "-DWITH_OPENJPEG=ON",
            "-DBUILD_OPENJPEG=ON",
            "-DWITH_AVIF=OFF",
            "-DOPENCV_SKIP_PYTHON_LOADER=ON",
            "-DOPENCV_PYTHON_SKIP_DETECTION=ON",
            "-DOPENCV_FORCE_PYTHON_LIBS=ON",
            "-DOPENCV_DOWNLOAD_MIRROR_ID=OFF",
            "-DPYTHON3_EXECUTABLE=" + exe,
            "-DPYTHON_DEFAULT_EXECUTABLE=" + exe,
            "-DPYTHON_DEFAULT_AVAILABLE=TRUE",
            "-DPYTHON3_VERSION_MAJOR=3",
            "-DPYTHON3_VERSION_MINOR=13",
            "-DPYTHON3_VERSION_STRING=3.13.16",
            "-DPYTHON3_CVPY_SUFFIX=.so",
            "-DPYTHON3LIBS_FOUND=TRUE",
            "-DPYTHON3INTERP_FOUND=TRUE",
            "-DPYTHON3_LIBRARIES=" + lib,
            "-DPYTHON3_LIBRARY=" + lib,
            "-DPYTHON3_INCLUDE_PATH=" + (deps / "include/python3.13").as_posix(),
            "-DPYTHON3_NUMPY_INCLUDE_DIRS=" + (deps / "numpy/_core/include").as_posix(),
            "-DPYTHON3_NUMPY_VERSION=2.5.4",
            "-DPYTHON3_PACKAGES_PATH=python",
            "-DCPU_DISPATCH=",
            "-DOPENCV_PYTHON_EXTENSION_BUILD_PATH=" + (cv / "python").as_posix(),
        ],
    )
    binaries = [native / "ccruntime.so", cv / "python/cv2.so"]
    if b"imread" not in binaries[1].read_bytes():
        raise RuntimeError("OpenCV wheel has no image decoder binding")
    for path in binaries:
        subprocess.run([strip, "--strip-unneeded", path], check=True)
    make_wheel(abi, binaries)
    stamp.write_text(json.dumps(fingerprint(abi), indent=2), "utf8")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("abi", choices=ABIS)
    cli.add_argument("--jobs", type=int, default=4)
    cli.add_argument("--rebuild", action="store_true")
    args = cli.parse_args()
    build(args.abi, args.jobs, args.rebuild)

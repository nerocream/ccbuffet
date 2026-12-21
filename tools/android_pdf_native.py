"""Cross-compile only the QPDF library and our isolated document merger."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

from tools.android_native import ABIS, BASE, CV, DEPS, KIT, ROOT, digest, obtain

PDF = ROOT / "android/pdf"
LOCK = json.loads((PDF / "sources.json").read_text("utf8"))
TURBO = CV / "3rdparty/libjpeg-turbo"


def build(abi, jobs, rebuild=False):
    archive, = LOCK
    src = obtain(archive, LOCK)
    directory = DEPS / archive.removesuffix(".tar.gz")
    stamp = directory / ".verified"
    check = LOCK[archive]["sha256"]
    if rebuild or not stamp.exists() or stamp.read_text("ascii") != check:
        # Upstream CMake also reads its manual and test CMake files when only building libqpdf.
        with tarfile.open(src) as data:
            data.extractall(DEPS, filter="data")
        stamp.write_text(check, "ascii")
    notices = KIT / "assets/notices"
    notices.mkdir(parents=True, exist_ok=True)
    for name in ("NOTICE.md", "LICENSE.txt"):
        shutil.copyfile(directory / name, notices / ("qpdf-" + name))
    jpeg = KIT / "jni" / abi / "libjpeg.so"
    out = KIT / "pdf" / abi / "libccpdf.so"
    record = BASE / f"pdf-{abi}.json"
    inputs = [Path(__file__), jpeg, ROOT / "android/native/sources.json", *PDF.glob("*")]
    state = {p.relative_to(ROOT).as_posix(): digest(p) for p in inputs if p.is_file()}
    if not rebuild and out.is_file() and record.is_file():
        if json.loads(record.read_text("utf8")) == {"inputs": state, "output": digest(out)}:
            print(f"Verified PDF library for {abi}", flush=True)
            return

    sdk = Path(os.environ["ANDROID_HOME"])
    ndk = sdk / "ndk/28.2.13676358"
    bin_dir = sdk / "cmake/3.22.1/bin"
    cmake = bin_dir / "cmake.exe"
    strip = ndk / "toolchains/llvm/prebuilt/windows-x86_64/bin/llvm-strip.exe"
    dst = BASE / f"pdf-{abi}"
    subprocess.run([
        cmake, "-S", PDF, "-B", dst, "-G", "Ninja",
        "-DCMAKE_BUILD_TYPE=MinSizeRel", "-DANDROID_PLATFORM=android-26",
        "-DANDROID_STL=c++_static", "-DANDROID_ABI=" + abi,
        "-DCMAKE_MAKE_PROGRAM=" + (bin_dir / "ninja.exe").as_posix(),
        "-DCMAKE_TOOLCHAIN_FILE=" + (ndk / "build/cmake/android.toolchain.cmake").as_posix(),
        "-DQPDF=" + directory.as_posix(), "-DTURBO=" + TURBO.as_posix(),
        "-DLIBJPEG_LIB_PATH=" + jpeg.as_posix(),
    ], check=True)
    subprocess.run([cmake, "--build", dst, "--target", "ccpdf", "--parallel", str(jobs)], check=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([strip, "--strip-unneeded", "-o", out, dst / out.name], check=True)
    record.write_text(json.dumps({"inputs": state, "output": digest(out)}, indent=2), "utf8")
    print(f"Built isolated PDF library for {abi}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("abi", choices=ABIS)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--rebuild", action="store_true")
    args = parser.parse_args()
    build(args.abi, args.jobs, args.rebuild)

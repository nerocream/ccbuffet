"""Build upstream Android libraries in an isolated ASCII staging tree (Windows NDK)."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

from tools.park_assets import KIT, REV, UP, upstream_files


def build(abis):
    files = upstream_files()
    # UniFFI reads the complete graph including optional non-Android targets.
    subprocess.run(["cargo", "metadata", "--locked", "--format-version=1"], cwd=UP,
                   check=True, stdout=subprocess.DEVNULL)
    # Some Windows clang drivers write long link response files in the system code
    # page. Both the target directory and Rust's bundled .rlib paths must be ASCII.
    with tempfile.TemporaryDirectory(prefix="ccpark-", ignore_cleanup_errors=True) as tmp:
        stage = Path(tmp)
        if not str(stage).isascii():
            raise RuntimeError("Set TEMP and TMP to an ASCII-only build location")
        src = stage / "src"
        print("Starting isolated Android build", abis, flush=True)
        # Some Rust crates also inline files from the web client at compile time.
        for path in files:
            dest = src / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(UP / path, dest)
        sysroot = Path(subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip())
        env = os.environ.copy()
        if not str(sysroot).isascii():
            shutil.copytree(sysroot / "bin", stage / "rust/bin")
            shutil.copytree(sysroot / "lib", stage / "rust/lib")
            env["PATH"] = str(stage / "rust/bin") + os.pathsep + env["PATH"]
        env["TMP"] = env["TEMP"] = str(stage)
        env["CARGO_PROFILE_RELEASE_STRIP"] = "debuginfo"
        env["CARGO_BUILD_JOBS"] = os.environ.get("CARGO_BUILD_JOBS", "4")
        try:
            subprocess.run([sys.executable, "-B", str(src / "tools/build_android_core.py"),
                            env["ANDROID_NDK_HOME"], str(stage / "kit"), abis], cwd=src, env=env, check=True)
        except subprocess.CalledProcessError:
            if (stage / "kit/jniLibs").is_dir():
                shutil.copytree(stage / "kit/jniLibs", KIT.parent / "park-recovery" / REV, dirs_exist_ok=True)
            raise
        for abi in abis.split(","):
            if (stage / "kit/jniLibs" / abi / "libpark_ffi.so").stat().st_size < 1_000_000:
                raise RuntimeError("Invalid native library")
        shutil.copytree(stage / "kit", KIT, dirs_exist_ok=True)
        print("Copied JNI and Kotlin bindings", flush=True)


if __name__ == "__main__":
    build(sys.argv[1] if len(sys.argv) > 1 else "arm64-v8a,x86_64")

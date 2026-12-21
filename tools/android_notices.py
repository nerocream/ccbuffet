"""Copy notices from build inputs. Never enumerate or include workspace data."""

import shutil
from pathlib import Path

from tools.android_native import KIT, ROOT


def prepare():
    out = KIT / "assets/notices"
    out.mkdir(parents=True, exist_ok=True)
    for name in (
        "THIRD_PARTY.md",
        "AppsScript.gs",
        "android/THIRD_PARTY_ANDROID.md",
        "licenses/Apache-2.0.txt",
    ):
        shutil.copyfile(ROOT / name, out / Path(name).name)
    for name in (
        "onnxruntime-directml",
        "httpx",
        "httpcore",
        "certifi",
        "anyio",
        "h11",
        "idna",
        "PyYAML",
        "typing_extensions",
    ):
        for src in sorted((ROOT / "licenses" / name).glob("*")):
            if src.is_file() and ("license" in src.name.lower() or "notices" in src.name.lower()):
                tag = name.removesuffix("-directml")
                shutil.copyfile(src, out / f"{tag}_{src.stem}.txt")
    python = ROOT / ".tools/python/cpython-3.13-windows-x86_64-none/LICENSE.txt"
    shutil.copyfile(python if python.exists() else ROOT / "licenses/Python.txt", out / "CPython.txt")
    print(f"Included {len(list(out.iterdir()))} local notice and script files")


if __name__ == "__main__":
    prepare()

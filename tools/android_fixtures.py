"""Create the desktop codec suite for a debug Android build, entirely from synthetic pixels."""

from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path

from tools.format_samples import create_format_pack

DEST = Path(__file__).resolve().parents[1] / ".tools/android/kit/qa"


def prepare():
    DEST.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEST.parent) as temp:
        folder = Path(temp) / "qa"
        pages = create_format_pack(folder)
        with zipfile.ZipFile(DEST / "test-formats.zip", "w", zipfile.ZIP_DEFLATED) as out:
            for file in sorted(folder.rglob("*")):
                if file.is_file():
                    out.write(file, file.relative_to(folder).as_posix())
    print(f"{pages} pages for offline Android verification")


if __name__ == "__main__":
    prepare()

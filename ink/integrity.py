"""Verify locally published images before reuse, including approved external edits."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from PIL import Image

from .pictures import longpath

NOTICE = "成品可能经外部编辑，已保留文件并暂停本页合成。请在页面菜单中沿用外部编辑，或只重排另存。"


def signature(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dimensions(path, size, *, verify=False):
    if isinstance(size, str):
        size = json.loads(size)
    with Image.open(path) as image:
        actual = image.size
        if image.getexif().get(274) in (5, 6, 7, 8):
            actual = actual[::-1]
        if size and tuple(size) != actual:
            raise ValueError("成品尺寸与原页不符，请恢复原尺寸或仅重排另存。")
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("单页成品不能是多帧文件。")
        if verify:
            image.load()


def matches(page):
    path = longpath(page["output"])
    if not path.is_file():
        return False
    try:
        if page.get("output_digest") and signature(path) != page["output_digest"]:
            return False
        dimensions(path, page.get("size"))
        return True
    except (OSError, ValueError, TypeError, Image.DecompressionBombError):
        return False

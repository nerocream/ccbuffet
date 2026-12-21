"""Read and assemble PDFs through a separate Android isolated process."""

from __future__ import annotations

import tempfile
from pathlib import Path

from PIL import Image


def _read(path, page=-1, limit=0, output=""):
    from java import jclass

    try:
        meta = list(jclass("app.ccbuffet.mobile.PdfRaster").read(str(path), page, limit, str(output)))
    except Exception as exc:
        if "SecurityException" in str(exc) or "受保护" in str(exc):
            raise ValueError("PDF 需要密码，请先解锁再导入") from None
        raise ValueError("PDF 损坏、空间不足或设备无法读取此页") from None
    if not meta or meta[0] <= 0:
        raise ValueError("PDF 没有可用页面")
    return meta


def page_count(path):
    return _read(path)[0]


def splice(source, replacements, target, expected, indices):
    """Pass only open descriptors to the isolated merger. The caller owns all streams."""
    from java import jarray, jclass, jint

    try:
        with Path(source).open("rb") as original:
            ok = jclass("app.ccbuffet.mobile.PdfRaster").splice(
                original.fileno(), replacements.fileno(), target.fileno(), expected, jarray(jint)(indices)
            )
    except Exception:
        ok = False
    if not ok:
        raise ValueError("未能保留未选原页，请检查原书和可用空间。已生成的单页图片仍然保留")


def size(path, page):
    if page < 0:
        raise ValueError("PDF 页码无效")
    with tempfile.TemporaryDirectory() as tmp:
        return _read(path, page, 0, Path(tmp) / "size")[1:3]


def render(path, page, limit, expected):
    if page < 0 or limit < 1:
        raise ValueError("PDF 页码或渲染尺寸无效")
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "page.png"
        count, _, _, width, height = _read(path, page, limit, target)
        if expected is not None and expected != count:
            raise ValueError("PDF 页数已改变，请重新导入")
        with Image.open(target, formats=("PNG",)) as image:
            if image.size != (width, height) or width * height > 12_000_000:
                raise ValueError("PDF 页面尺寸异常")
            return image.convert("RGB")

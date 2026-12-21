"""Local PDF support. Keep desktop PDFium calls serialized, including handle disposal."""

from __future__ import annotations

import math
import os
import sys
import tempfile
import threading
import uuid
import zlib
from contextlib import closing, contextmanager
from pathlib import Path

_android = hasattr(sys, "getandroidapilevel")
if _android:
    from . import android_pdf
else:
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

_lock = threading.RLock()


@contextmanager
def _document(path):
    with _lock, Path(path).open("rb") as source:
        try:
            with closing(pdfium.PdfDocument(source)) as doc:
                if not len(doc):
                    raise ValueError("PDF 没有可用页面")
                yield doc
        except pdfium.PdfiumError as exc:
            if exc.err_code == raw.FPDF_ERR_PASSWORD:
                raise ValueError("PDF 需要密码，请先解锁再导入") from exc
            raise ValueError("PDF 损坏或无法读取，请检查文件") from exc


def page_count(path):
    if _android:
        return android_pdf.page_count(path)
    with _document(path) as doc:
        return len(doc)


def _size(page):
    w, h = page.get_size()
    if not all(math.isfinite(v) and 0.01 <= v <= 1_000_000 for v in (w, h)):
        raise ValueError("PDF 页面尺寸异常")
    return w, h


def render(path, index=0, *, limit=10000, expected=None):
    if _android:
        return android_pdf.render(path, index, limit, expected)
    with _document(path) as doc:
        if not 0 <= index < len(doc) or (expected is not None and expected != len(doc)):
            raise ValueError("PDF 页数已改变，请重新导入")
        with closing(doc[index]) as page:
            w, h = _size(page)
            scale = min(3.0, limit / max(w, h), math.sqrt(12_000_000 / (w * h)))
            # PDFium stores dimensions as floats and rounds fractional pixels up.
            scale *= 1 - 1e-7
            with closing(page.render(scale=scale)) as bitmap:
                # convert() detaches even when the bitmap is already RGB.
                return bitmap.to_pil().convert("RGB")


def _original_size(source, index):
    if _android:
        return android_pdf.size(source, index)
    with _document(source) as doc, closing(doc[index]) as page:
        return _size(page)


def _write(stream, pages, check, progress):
    """Image-only PDF 1.4. Only offsets and page references survive between pages."""
    from .pictures import is_pdf, longpath, read_picture
    from PIL import Image

    offsets = [0]

    def write(s):
        stream.write(s.encode("ascii"))

    def obj(body, payload=None):
        offsets.append(stream.tell())
        write(f"{len(offsets) - 1} 0 obj\n<<{body}")
        if payload is not None:
            write(f" /Length {len(payload)}>>\nstream\n")
            stream.write(payload)
            write("\nendstream\n")
        else:
            write(">>\n")
        write("endobj\n")

    stream.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    obj("/Type /Catalog /Pages 2 0 R")
    kids = " ".join(f"{3 + i * 3} 0 R" for i in range(len(pages)))
    obj(f"/Type /Pages /Count {len(pages)} /Kids [{kids}]")
    for i, row in enumerate(pages):
        check()
        progress(i, len(pages), row["id"], "合成 PDF · " + row["rel"])
        if not ready(row):
            raise ValueError("成品已更改或缺失，请先核对外部编辑。")
        path = longpath(row["output"])
        picture = read_picture(path)
        rgb, _ = picture.on_white()
        w, h = rgb.size
        # Preserve physical size and orientation if the original is still available.
        size = (w / 3, h / 3)
        if row.get("source_rel"):
            source = longpath(Path(row["root"]) / row["source_rel"])
            if is_pdf(source) and source.is_file():
                try:
                    ow, oh = _original_size(source, row["frame_index"])
                    if abs(w * oh - h * ow) <= max(ow, oh):
                        size = ow, oh
                except (OSError, IndexError, ValueError):
                    pass
        width, height = (f"{v:.6f}" for v in size)
        image_id = 4 + 3 * i
        obj(
            f"/Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            f"/Resources << /XObject << /Im {image_id} 0 R >> >> /Contents {image_id + 1} 0 R"
        )
        # Reuse JPEG bytes without re-encoding. Other outputs are compressed losslessly.
        jpeg = False
        if picture.kind == "JPEG":
            with Image.open(path, formats=("JPEG",)) as original:
                jpeg = original.mode == "RGB" and original.getexif().get(274, 1) == 1
        codec = "DCTDecode" if jpeg else "FlateDecode"
        obj(
            f"/Type /XObject /Subtype /Image /Width {w} /Height {h} "
            f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /{codec}",
            path.read_bytes() if jpeg else zlib.compress(rgb.tobytes(), 3),
        )
        obj("", f"q {width} 0 0 {height} 0 0 cm /Im Do Q".encode("ascii"))
        del picture, rgb
    start = stream.tell()
    if start > 9_999_999_999:
        raise ValueError("PDF 过大，请分批导出")
    write(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        write(f"{offset:010d} 00000 n \n")
    write(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n")


def ready(page, *, verify=True):
    from .integrity import matches

    return (
        page["stage"] in ("done", "review")
        and not page["error"]
        and page["output"]
        and (matches(page) if verify else Path(page["output"]).is_file())
    )


def _write_selected(stream, replacements, source, expected, check, progress):
    """Keep unselected page objects, including text, rotation and original image streams."""
    indices = [p["frame_index"] for p in replacements]
    if indices != sorted(set(indices)) or not 0 <= indices[0] <= indices[-1] < expected:
        raise ValueError("待合成的 PDF 页码无效")
    # Only the selected images need a temporary PDF. Do not take the PDFium lock
    # while encoding them, waiting for pause/resume or sending progress signals.
    with tempfile.TemporaryFile(dir=Path(stream.name).parent) as temporary:
        _write(temporary, replacements, check, progress)
        temporary.seek(0)
        check()
        progress(len(indices), len(indices), replacements[-1]["id"], "合成 PDF · 保留未选原页")
        if _android:
            android_pdf.splice(source, temporary, stream, expected, indices)
            return
        with _document(source) as original, closing(pdfium.PdfDocument(temporary)) as translated:
            if len(original) != expected or len(translated) != len(indices):
                raise ValueError("PDF 页数已改变，请重新导入")
            # The source was opened read-only. Replace consecutive runs in memory,
            # keeping page numbers stable, and save solely to the new output stream.
            start = 0
            while start < len(indices):
                end = start + 1
                while end < len(indices) and indices[end] == indices[end - 1] + 1:
                    end += 1
                at = indices[start]
                for _ in range(start, end):
                    original.del_page(at)
                original.import_pages(translated, pages=list(range(start, end)), index=at)
                start = end
            original.save(stream, flags=raw.FPDF_NO_INCREMENTAL)


def export_pdf(path, pages, check=lambda: None, progress=lambda *args: None, *, original=None):
    """Publish only complete books, and never replace an existing file."""
    from .pictures import longpath

    path = longpath(path)
    if not pages or not all(ready(p, verify=False) for p in pages):
        raise ValueError("有页面未完成或成品缺失，请先处理这些页面")
    if path.exists():
        raise FileExistsError("同名文件已存在，请另选文件名")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{uuid.uuid4().hex}.part")
    expected = len(pages)
    try:
        with temp.open("xb") as out:
            if original is None:
                _write(out, pages, check, progress)
            else:
                expected = pages[0]["frame_count"]
                if any(
                    p["frame_count"] != expected
                    or longpath(Path(p["root"]) / p["source_rel"]) != longpath(original)
                    for p in pages
                ):
                    raise ValueError("选页合成需要来自同一份 PDF 的页面")
                _write_selected(out, pages, longpath(original), expected, check, progress)
        if page_count(temp) != expected:
            raise ValueError("PDF 页数校验失败")
        check()
        if os.name == "nt":
            temp.rename(path)
        elif _android:
            from .android_platform import publish

            publish(temp, path)
        else:
            os.link(temp, path)
        return path
    finally:
        temp.unlink(missing_ok=True)

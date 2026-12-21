"""Local raster formats shared by the importer, preview, proof view and pipeline."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError
if hasattr(sys, "getandroidapilevel"):
    from .android_platform import register_codecs

    register_codecs()
else:
    from pillow_heif import register_heif_opener

    register_heif_opener()
# Keep the decoder list explicit. In particular, do not delegate documents or
# vector files to an external application, even if they have picture suffixes.
FORMATS = {
    "JPEG": "jpg jpeg jfif jpe jfi jif mpo",
    "PNG": "png apng",
    "WEBP": "webp",
    "BMP": "bmp",
    "DIB": "dib",
    "GIF": "gif",
    "TIFF": "tif tiff",
    "AVIF": "avif avifs",
    "HEIF": "heic heif hif heics heifs",
    "JPEG2000": "jp2 j2k jpc jpf jpx j2c",
    "TGA": "tga",
    "ICO": "ico",
    "QOI": "qoi",
    "PPM": "ppm pgm pbm pnm",
    "PCX": "pcx",
}
EXTENSIONS = frozenset("." + ext for names in FORMATS.values() for ext in names.split())
PDF_ENABLED = True
if PDF_ENABLED:
    EXTENSIONS |= {".pdf"}
CACHE_SUFFIXES = frozenset((".img", ".image", ".dat", ".bin", ".cache", ""))
IMAGE_FILTER = (
    ("图片、PDF 与缓存图 (" if PDF_ENABLED else "图片与缓存图 (")
    + " ".join("*" + ext for ext in sorted(EXTENSIONS | CACHE_SUFFIXES) if ext)
    + ");;全部文件 (*)"
)
FORMAT_SUMMARY = "IMG · JPG · PNG · WebP · BMP · GIF · TIFF · AVIF · HEIC / HEIF 等"
FORMAT_DETAILS = (
    "支持 "
    + "、".join(names.upper().replace(" ", "/") for names in FORMATS.values())
    + "。IMG、IMAGE、DAT、BIN、CACHE 及无扩展名文件按内容识别。"
    "多页 TIFF 逐页导入。动画按首帧处理，多图 HEIF 读取主图。"
)
MAX_PIXELS = 24_000_000 if hasattr(sys, "getandroidapilevel") else 110_000_000
if PDF_ENABLED:
    FORMAT_SUMMARY = "PDF · " + FORMAT_SUMMARY
    FORMAT_DETAILS += "PDF 按原页序逐页导入，每本单独成包。"
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")


def longpath(path, force=False):
    """Keep ordinary paths readable. Use extended syntax for deeply nested files on Windows."""
    p = Path(path)
    if os.name != "nt":
        return p
    s = os.path.abspath(p)
    if (not force and len(s) < 225) or s.startswith("\\\\?\\"):
        return p
    if s.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + s[2:])
    return Path("\\\\?\\" + s)


def _header(path):
    with longpath(path).open("rb") as stream:
        return stream.read(64)


def _cache_signature(data):
    """Probe only a short prefix of unknown files such as disk images."""
    if data.startswith(
        TIFF_MAGIC
        + (
            b"\xff\xd8\xff",
            b"\x89PNG\r\n\x1a\n",
            b"BM",
            b"GIF87a",
            b"GIF89a",
            b"\x00\x00\x00\x0cjP  \r\n\x87\n",
            b"\xff\x4f\xff\x51",
            b"qoif",
            b"\x00\x00\x01\x00",
        )
    ):
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    if data[:2] in (b"P1", b"P2", b"P3", b"P4", b"P5", b"P6") and data[2:3].isspace():
        return True
    if data[:2] in (b"\x0a\x00", b"\x0a\x02", b"\x0a\x03", b"\x0a\x05"):
        return True
    if data[:4] in (b"\x0c\0\0\0", b"\x28\0\0\0", b"\x40\0\0\0", b"\x6c\0\0\0", b"\x7c\0\0\0"):
        return True
    if (
        len(data) >= 18
        and data[1] in (0, 1)
        and data[2] in (1, 2, 3, 9, 10, 11)
        and data[16] in (8, 16, 24, 32)
        and data[12:14] != b"\0\0"
        and data[14:16] != b"\0\0"
    ):
        return True
    if data[4:8] == b"ftyp":
        return any(
            data[i : i + 4]
            in (
                b"avif",
                b"avis",
                b"heic",
                b"heix",
                b"hevc",
                b"hevx",
                b"mif1",
                b"msf1",
                b"heis",
                b"heim",
            )
            for i in range(8, len(data), 4)
            if i != 12
        )
    return False


def is_pdf(path):
    if not PDF_ENABLED:
        return False
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        return True
    try:
        return suffix in CACHE_SUFFIXES and _header(path).startswith(b"%PDF-")
    except OSError:
        return False


def is_picture(path):
    """A conventional extension is queued even when damaged, so the UI can show its error."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext in EXTENSIONS or is_pdf(path):
        return True
    if ext not in CACHE_SUFFIXES:
        return False
    try:
        if not _cache_signature(_header(path)):
            return False
        with Image.open(longpath(path), formats=tuple(FORMATS)) as im:
            return im.width > 0 and im.height > 0
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError, Image.DecompressionBombError):
        return False


def document_pages(path):
    if is_pdf(path):
        from .pdf_io import page_count

        return page_count(longpath(path))
    return tiff_pages(path)


def tiff_pages(path):
    """Count the actual main TIFF pages, also for TIFF data in an .img file."""
    try:
        if _header(path).startswith(TIFF_MAGIC):
            with Image.open(longpath(path), formats=("TIFF",)) as im:
                return im.n_frames
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError, Image.DecompressionBombError):
        # Keep a damaged named image in the queue for a page-specific error.
        pass
    return 1


@dataclass
class Picture:
    image: Image.Image
    kind: str
    size: tuple[int, int]
    notice: str

    def on_white(self):
        """Composite alpha once for OCR and preview. Preserve it for lossless output."""
        if "A" in self.image.getbands() or "transparency" in self.image.info:
            rgba = self.image.convert("RGBA")
            alpha = rgba.getchannel("A")
            white = Image.new("RGB", rgba.size, "white")
            white.paste(rgba, (0, 0), alpha)
            return white, alpha
        rgb = self.image if self.image.mode == "RGB" else self.image.convert("RGB")
        return rgb, None


def read_picture(path, frame=0, *, preview=False, expected=None, thumbnail=None):
    """Decode by signature. Both the full image and thumbnail follow EXIF orientation."""
    if is_pdf(path):
        from .pdf_io import render

        image = render(longpath(path), frame, limit=thumbnail or 10000, expected=expected)
        return Picture(image, "PDF", image.size, "")
    try:
        with Image.open(longpath(path), formats=tuple(FORMATS)) as opened:
            kind = opened.format
            if frame:
                if kind != "TIFF":
                    raise ValueError("源文件不再是多页 TIFF，请重新导入")
                opened.seek(frame)
            if opened.width * opened.height > MAX_PIXELS:
                raise ValueError(
                    "图片超过手机单页 2400 万像素限制，请分段后再处理"
                    if MAX_PIXELS == 24_000_000
                    else "图片超过 1.1 亿像素，请分段后再处理"
                )
            notice = ""
            if kind == "GIF" and opened.is_animated:
                notice = "GIF 动画，仅处理首帧"
            elif kind in ("WEBP", "PNG", "AVIF") and getattr(opened, "is_animated", False):
                if kind == "PNG" and opened.info.get("default_image"):
                    opened.seek(1)
                notice = f"{'APNG' if kind == 'PNG' else kind} 动画，仅处理首帧"
            elif kind in ("HEIF", "MPO") and getattr(opened, "n_frames", 1) > 1:
                notice = f"{kind} 多图文件，仅处理主图"
            # Shelf covers never need a full-size RGB copy. Let JPEG decoders
            # subsample before the EXIF transform, after the pixel safety check.
            if thumbnail:
                opened.thumbnail((thumbnail, thumbnail), Image.Resampling.LANCZOS)
            # TIFF and HEIF decoders may handle orientation internally on load.
            image = ImageOps.exif_transpose(opened)
            if image.mode.startswith("I;16"):
                image = image.convert("I").point(lambda v: v / 257).convert("L")
            size = image.size
            if preview:
                w, h = size
                scale = min(1.0, 6500 / max(w, h), (12_000_000 / (w * h)) ** 0.5)
                if scale < 1:
                    image.thumbnail(
                        (max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS
                    )
            return Picture(image, kind, size, notice)
    except Image.DecompressionBombError as exc:
        raise ValueError("图片像素过多，请分段后再处理") from exc
    except UnidentifiedImageError as exc:
        raise ValueError("无法识别图片内容，文件可能损坏或并非受支持的图片") from exc
    except EOFError as exc:
        raise ValueError("图片页不存在或文件不完整，请检查原文件") from exc

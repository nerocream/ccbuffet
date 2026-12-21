"""Small local codec fixtures, no real comic or network dependency."""

from pathlib import Path

from PIL import Image

from ink.pictures import FORMATS


def create_format_pack(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    base = Image.new("RGB", (72, 48), (216, 91, 52))
    base.paste((15, 95, 175), (4, 12, 39, 45))
    for kind, names in FORMATS.items():
        ext = names.split()[0]
        file = folder / f"{kind} A.{ext}"
        opts = {"sizes": [(32, 32)]} if kind == "ICO" else {}
        image = base.resize((32, 32)) if kind == "ICO" else base
        image.save(file, kind, **opts)
        (folder / f"{kind} B.IMG").write_bytes(file.read_bytes())
    for ext in ["jfif", "jpe", "jpeg", "image", "dat", "cache", "bin", "hif", "heif", "tiff"]:
        source = {"hif": "HEIF A.heic", "heif": "HEIF A.heic", "tiff": "TIFF A.tif"}.get(ext)
        (folder / f"第2章.{ext}").write_bytes((folder / (source or "JPEG A.jpg")).read_bytes())
    (folder / "没有后缀").write_bytes((folder / "WEBP A.webp").read_bytes())
    (folder / "错标.jpg").write_bytes((folder / "PNG A.png").read_bytes())
    exif = Image.Exif()
    exif[274] = 6
    base.save(folder / "转向.img", "JPEG", exif=exif)
    sub = folder / "子目录"
    sub.mkdir()
    Image.new("RGBA", (16, 24), (240, 80, 12, 120)).save(sub / "透明.png")
    Image.new("I;16", (32, 20), 32768).save(sub / "扫描.tiff")
    second = Image.new("RGB", (40, 56), "green")
    base.save(sub / "双页.img", "TIFF", save_all=True, append_images=[second])
    base.save(sub / "双页.pdf", "PDF", save_all=True, append_images=[second], resolution=216)
    motion = Image.new("RGB", base.size, "green")
    for kind, ext in [("GIF", "gif"), ("PNG", "apng"), ("WEBP", "webp")]:
        base.save(sub / ("双帧." + ext), kind, save_all=True, append_images=[motion], duration=120)
    (folder / "pages.json").write_text("{}", encoding="utf8")
    (folder / "disk.img").write_bytes(bytes(8192))
    (folder / "普通.dat").write_bytes(b"hello")
    (folder / "损坏.img").write_bytes(b"\xff\xd8\xffnot an image")
    return len(FORMATS) * 2 + 13 + 7 + 2

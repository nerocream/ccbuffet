"""Android-only storage, Keystore and codecs. The app owns one private model cache."""

from __future__ import annotations

import base64
import errno
import hashlib
import io
import json
import lzma
import os
import tempfile
import threading
import zipfile
import zlib
from pathlib import Path

import numpy as np

from .compact import HEADER, MAGIC, SEGMENT

_guard = threading.RLock()
_checked = set()
_resources = {}
_overrides = {}
_apk = _root = None


def _device():
    from java import jclass

    return jclass("app.ccbuffet.mobile.Device")


def publish(temp, path):
    # SELinux can deny hard links. Reserve a new name exclusively in app-private
    # storage before publishing a complete image or PDF via an atomic rename.
    with path.open("xb"):
        pass
    try:
        os.replace(temp, path)
    except OSError:
        path.unlink(missing_ok=True)
        raise


def protect(data, endpoint, decrypt):
    try:
        encoded = _device().protect(base64.b64encode(data).decode("ascii"), endpoint, decrypt)
        return base64.b64decode(str(encoded), validate=True)
    except Exception:
        raise ValueError("无法解锁此设备上的密钥，请核对接口地址或重新填写密钥。") from None


def setup(apk, root):
    global _apk, _root, _resources
    with _guard, zipfile.ZipFile(str(apk)) as source:
        _apk, _root = Path(str(apk)), Path(str(root))
        _resources = json.loads(source.read("assets/runtime/manifest.json"))
        _overrides.clear()
        _checked.clear()


class _Inflate(io.RawIOBase):
    """Bound both compressed and expanded buffers, including the 340 MB encoder."""

    def __init__(self, stream):
        self.stream = stream
        self.decoder = zlib.decompressobj()

    def readable(self):
        return True

    def readinto(self, buf):
        while not self.decoder.eof:
            chunk = self.decoder.unconsumed_tail or self.stream.read(128 * 1024)
            if not chunk:
                raise ValueError("模型压缩数据不完整")
            out = self.decoder.decompress(chunk, len(buf))
            if out:
                buf[: len(out)] = out
                return len(out)
        if self.decoder.unused_data or self.stream.read(1):
            raise ValueError("模型包含额外数据")
        return 0


def _exact(reader, size):
    data = reader.read(size)
    if len(data) != size:
        raise ValueError("内置资源不完整")
    return data


def _copy(reader, writer, size):
    while size:
        chunk = _exact(reader, min(512 * 1024, size))
        writer(chunk)
        size -= len(chunk)


def _expand(reader, writer, expected):
    magic, size, count, block = HEADER.unpack(_exact(reader, HEADER.size))
    if magic != MAGIC or size != expected or block != 64 or count > 65535:
        raise ValueError("无效的模型格式")
    cursor = 0
    for offset, groups in SEGMENT.iter_unpack(_exact(reader, SEGMENT.size * count)):
        end = offset + groups * block * 4
        if offset < cursor or groups == 0 or end > size:
            raise ValueError("模型分段无效")
        _copy(reader, writer, offset - cursor)
        scales = np.frombuffer(_exact(reader, 2 * groups), "<f2").astype("<f4")
        for i in range(0, groups, 4096):
            s = scales[i : i + 4096]
            weights = np.frombuffer(_exact(reader, len(s) * block), "i1").reshape(-1, block)
            writer(memoryview(weights * s[:, None]).cast("B"))
        cursor = end
    _copy(reader, writer, size - cursor)


def _decode(source, out, meta):
    checksum = hashlib.sha256()

    def write(data):
        out.write(data)
        checksum.update(data)

    codec = meta["codec"]
    if codec == "weights":
        reader = io.BufferedReader(_Inflate(source), buffer_size=256 * 1024)
        _expand(reader, write, meta["bytes"])
    elif codec in ("xz", "copy"):
        reader = lzma.LZMAFile(source) if codec == "xz" else source
        _copy(reader, write, meta["bytes"])
    else:
        raise ValueError("内置资源格式无效")
    if reader.read(1) or checksum.hexdigest() != meta["hash"]:
        raise ValueError("内置资源校验失败，请重新安装完整 APK")


def activate_resources(entries):
    """Publish one complete, signed set only after every member is decoded and verified."""
    global _resources
    with _guard, zipfile.ZipFile(_apk) as archive:
        defaults = json.loads(archive.read("assets/runtime/manifest.json"))
        active = {}
        for row in entries:
            name, meta = row["name"], row["meta"]
            digest = row["sha256"]
            if (name not in defaults or name in active or not 0 < meta["bytes"] <= 512 * 1024**2
                    or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)):
                raise ValueError("更新资源无效")
            packed = _root.parent / "ccbuffet-data" / (digest + ".ccb")
            dest = _root / "updated" / digest / Path(name).name
            if not dest.is_file() or dest.stat().st_size != meta["bytes"] or not _matches(dest, meta["hash"]):
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_suffix(".tmp")
                try:
                    if not _matches(packed, digest):
                        raise ValueError("压缩资源校验失败")
                    with packed.open("rb") as stream, tmp.open("wb") as file:
                        _decode(stream, file, meta)
                    os.replace(tmp, dest)
                finally:
                    tmp.unlink(missing_ok=True)
            active[name] = dest
            defaults[name] = meta
        _resources = defaults
        _overrides.clear()
        _overrides.update(active)
        _checked.clear()
        _checked.update(active)


def _matches(path, digest):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def resource(name, log=lambda _: None):
    with _guard:
        meta = _resources[name]
        if name in _overrides:
            path = _overrides[name]
            if name not in _checked and not _matches(path, meta["hash"]):
                raise ValueError("更新资源校验失败，请在应用更新中恢复内置资源")
            _checked.add(name)
            return path
        path = _root / name
        if path.is_file() and path.stat().st_size == meta["bytes"]:
            if name in _checked:
                return path
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == meta["hash"]:
                    _checked.add(name)
                    return path
        log("正在准备本地资源 · " + path.stem)
        path.parent.mkdir(exist_ok=True, parents=True)
        tmp = path.with_suffix(".part")
        try:
            with (
                zipfile.ZipFile(_apk) as archive,
                archive.open(f"assets/runtime/{name}.ccb") as source,
                tmp.open("wb") as out,
            ):
                _decode(source, out, meta)
            os.replace(tmp, path)
        except OSError as exc:
            raise ValueError("本地资源写入失败，请检查可用存储空间") from exc
        finally:
            tmp.unlink(missing_ok=True)
        _checked.add(name)
        return path


def decoder_classifier(path):
    """Read the tied output matrix from the already verified, expanded decoder."""
    meta = _resources["models/decoder.ort"]
    offset = meta.get("word_table")
    size = 6144 * 768 * 4
    if (type(offset) is not int or offset < 0 or offset % 4
            or offset + size > meta["bytes"] or path.stat().st_size != meta["bytes"]):
        raise ValueError("识别模型的词表位置无效，请重新安装完整 APK")
    # A read-only mapping avoids another copy of the 18 MiB source. Transpose
    # the *restored* weights, never re-quantize or approximate the word table.
    try:
        weights = np.memmap(path, mode="r", offset=offset, dtype="<f4", shape=(6144, 768))
    except OSError as exc:
        if exc.errno == errno.ENOMEM:
            raise MemoryError("识别词表映射内存不足") from exc
        raise
    result = np.ascontiguousarray(weights.T)
    result.flags.writeable = False
    return result


def verify_resources(callback):
    with _guard:
        _checked.clear()
        for i, name in enumerate(sorted(_resources), 1):
            callback(i - 1, len(_resources), name)
            resource(name)
        callback(len(_resources), len(_resources), "本地资源校验完成")
    return len(_resources)


def native_face(path):
    import ccruntime

    return ccruntime.Face(str(resource("fonts/" + Path(path).name)))


def register_codecs():
    """Use the system HEIF/AVIF codecs and the bundled OpenJPEG decoder."""
    from PIL import Image, Jpeg2KImagePlugin

    os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = "24000000"
    Image.init()

    def jpeg2000(stream, filename):
        import cv2

        if not filename:
            raise SyntaxError("无法读取原图")
        with Jpeg2KImagePlugin.Jpeg2KImageFile(str(filename)) as header:
            if header.width * header.height > 24_000_000:
                raise ValueError("图片超过手机单页 2400 万像素限制，请分段后再处理")
            expected = header.size
        try:
            raster = cv2.imread(str(filename), cv2.IMREAD_UNCHANGED)
        except cv2.error:
            raster = None
        if raster is None or (raster.shape[1], raster.shape[0]) != expected:
            raise ValueError("无法解码 JPEG 2000 图片")
        if raster.dtype == np.uint16:
            raster = (raster >> 8).astype(np.uint8)
        if raster.ndim == 3:
            raster = cv2.cvtColor(raster, cv2.COLOR_BGRA2RGBA if raster.shape[2] == 4 else cv2.COLOR_BGR2RGB)
        img = Image.fromarray(raster)
        img.format = "JPEG2000"
        return img

    def factory(stream, filename):
        if not filename:
            raise SyntaxError("无法读取原图")
        with tempfile.TemporaryDirectory() as tmp:
            decoded = Path(tmp) / "image.png"
            try:
                kind = str(_device().decodeImage(str(filename), str(decoded)))
            except Exception:
                raise ValueError("此手机无法解码该 HEIF / AVIF 图片，或图片过大") from None
            with Image.open(decoded, formats=("PNG",)) as png:
                img = png.copy()
                img.format = kind
                img._exclusive_fp = False
                return img

    Image.register_open("HEIF", factory, lambda prefix: prefix[4:8] == b"ftyp")
    Image.register_open("AVIF", factory, lambda p: p[4:8] == b"ftyp" and p[8:12] in (b"avif", b"avis"))
    if not hasattr(Image.core, "jpeg2k_decoder"):
        Image.register_open("JPEG2000", jpeg2000, Jpeg2KImagePlugin._accept)

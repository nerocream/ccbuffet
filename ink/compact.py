"""Read the standalone build's model and font resources, without extracting files."""

from __future__ import annotations

import ctypes
import hashlib
import io
import lzma
import struct
import zlib
from functools import lru_cache

import numpy as np

HEADER = struct.Struct("<8sIII")
SEGMENT = struct.Struct("<II")
MAGIC = b"MOYIW01\0"
RESOURCE_ID = 201


@lru_cache(maxsize=1)
def bundle():
    """Read a view of the executable's mapped RCDATA section. Valid for the process lifetime."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr = ctypes.c_void_p

    def call(name, result_type, *args):
        fn = getattr(kernel, name)
        fn.argtypes = [ptr] * len(args)
        fn.restype = result_type
        value = fn(*args)
        if not value:
            raise ctypes.WinError(ctypes.get_last_error())
        return value

    resource = call("FindResourceW", ptr, None, RESOURCE_ID, 10)  # RT_RCDATA
    size = call("SizeofResource", ctypes.c_uint32, None, resource)
    handle = call("LoadResource", ptr, None, resource)
    address = call("LockResource", ptr, handle)
    return memoryview((ctypes.c_ubyte * size).from_address(address)).toreadonly().cast("B")


def slice_data(meta):
    start, size = meta["offset"], meta["bytes"]
    data = bundle()[start : start + size]
    if len(data) != size:
        raise ValueError("内置资源不完整")
    return data


def matches(meta):
    return hashlib.sha256(slice_data(meta)).hexdigest() == meta["hash"]


def unpack(data: bytes, expected_size: int) -> bytes:
    """Rebuild the original ONNX wire format with float32 values for CPU or DirectML."""
    raw = memoryview(data)
    magic, size, count, block = HEADER.unpack_from(raw)
    if magic != MAGIC or size != expected_size or block != 64 or count > 65535:
        raise ValueError("模型格式无效")
    table_end = HEADER.size + count * SEGMENT.size
    index = table_end
    out = io.BytesIO()
    for offset, groups in SEGMENT.iter_unpack(raw[HEADER.size : table_end]):
        gap = offset - out.tell()
        if gap < 0 or not groups or offset + groups * block * 4 > size:
            raise ValueError("模型分段无效")
        out.write(raw[index : index + gap])
        index += gap
        scales = np.frombuffer(raw, "<f2", groups, offset=index).astype(np.float32)
        index += 2 * groups
        weights = np.frombuffer(raw, "i1", block * groups, offset=index).reshape(-1, block)
        out.write(weights * scales[:, None])
        index += block * groups
    out.write(raw[index:])
    if out.tell() != size:
        raise ValueError("模型长度不匹配")
    return out.getvalue()


def model_bytes(meta):
    return unpack(zlib.decompress(slice_data(meta)), meta["original"])


def font_bytes(meta):
    if not matches(meta):
        raise ValueError("内置字库校验失败，请重新复制程序")
    return lzma.decompress(slice_data(meta))

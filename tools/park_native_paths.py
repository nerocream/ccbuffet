"""Remove local Windows build roots from non-executable source-location strings.

Only covers our two build products. Unknown Windows user paths fail the audit.
Never touch code, symbols, relocation tables, signatures or third-party APKs.
"""
import argparse
import base64
import hashlib
import io
import os
from pathlib import Path
import re
import struct
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ABIS = ("arm64-v8a", "x86_64")
_BASE = rb"[A-Za-z]:[\\/]"
_SEG = rb"[^\\/:\0<>|\r\n]{1,160}"
_WORK = _BASE + rb"(?:" + _SEG + rb"[\\/]){0,12}?"
_HOME = _BASE + rb"Users[\\/]" + _SEG + rb"[\\/]AppData[\\/]Local[\\/]"
PREFIXES = (
    re.compile(_HOME + rb"(?:" + _SEG + rb"[\\/]){0,8}ccpark-[\w.-]+[\\/]src[\\/]"),
    re.compile(_HOME + rb"Android[\\/]Sdk[\\/]"),
    re.compile(_WORK + rb"\.tools[\\/]cargo[\\/]registry[\\/]"),
    re.compile(_WORK + rb"\.tools[\\/]android[\\/]"),
    re.compile(_WORK + rb"\.venv[\\/]Scripts[\\/]"),
)
USER = re.compile(_BASE + rb"Users[\\/]", re.I)


def data_bounds(raw):
    if raw[:6] != b"\x7fELF\x02\x01":
        raise ValueError("Expected a 64-bit little-endian Android library")
    offset = struct.unpack_from("<Q", raw, 40)[0]
    stride, count, strings = struct.unpack_from("<HHH", raw, 58)
    if stride != 64 or not 0 < strings < count or offset + count * stride > len(raw):
        raise ValueError("Unexpected ELF section table")
    headers = [struct.unpack_from("<IIQQQQIIQQ", raw, offset + i * stride) for i in range(count)]
    start, size = headers[strings][4:6]
    names = raw[start:start+size]
    sections = [(s[4], s[4] + s[5]) for s in headers
                if names[s[0]:].split(b"\0", 1)[0] == b".rodata" and s[1] == 1 and (s[2] & 7) == 2]
    if len(sections) != 1 or sections[0][1] > len(raw):
        raise ValueError("Expected one read-only constant data section")
    return sections[0]


def normalize(raw):
    left, right = data_bounds(raw)
    data = raw[left:right]
    total = 0
    for prefix in PREFIXES:
        # Both C and Rust may store a string's length separately.
        data, count = prefix.subn(lambda m: b"build/".ljust(len(m[0])-1, b"_") + b"/", data)
        total += count
    result = raw[:left] + data + raw[right:]
    if len(raw) != len(result) or USER.search(result) or b"#!sandbox." in result:
        raise ValueError("Unrecognized native build path, check the input")
    return result, total


def clean_wheel(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        items = {name: z.read(name) for name in z.namelist()}
        if len(items) != len(z.namelist()):
            raise ValueError("Duplicate native wheel member")
    record = "ccbuffet_native-1.0.dist-info/RECORD"
    prev = items.pop(record)
    def records():
        lines = []
        for key, data in items.items():
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
            lines.append(f"{key},sha256={digest},{len(data)}")
        return "\n".join(lines + [record + ",,", ""]).encode()
    if records() != prev or USER.search(items["ccruntime.so"]):
        raise ValueError("Check the native wheel and its RECORD before preparing it")
    items["cv2.so"], count = normalize(items["cv2.so"])
    if not count:
        return raw, 0
    output = io.BytesIO()
    with zipfile.ZipFile(output,"w") as z:
        for key, data in items.items():
            z.writestr(zipfile.ZipInfo(key), data)
        z.writestr(zipfile.ZipInfo(record), records())
    return output.getvalue(), count


def prepare(abi, write=False):
    if abi not in ABIS:
        raise ValueError("Unknown ABI")
    wheel = f"ccbuffet_native-1.0-cp313-cp313-android_26_{abi.replace('-', '_')}.whl"
    for path, processor in [
        (ROOT/".tools/park-kit/jniLibs"/abi/"libpark_ffi.so", normalize),
        (ROOT/".tools/android/kit/wheels"/wheel, clean_wheel),
    ]:
        if path.resolve(strict=True) != path:
            raise ValueError("Native inputs must be private copies under the project")
        data, count = processor(path.read_bytes())
        if count:
            if not write:
                raise ValueError("Native build paths remain. Run tools.park_native_paths --prepare first")
            if processor(data)[1]:
                raise ValueError("Native path remapping is not repeatable")
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stage:
                stage.write(data)
            os.replace(stage.name, path)
        print(f"{abi} {path.name} checked, {count} build prefixes remapped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--abi", choices=ABIS)
    args = parser.parse_args()
    for target in ([args.abi] if args.abi else ABIS):
        prepare(target, args.prepare)

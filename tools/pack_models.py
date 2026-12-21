"""Build Windows RCDATA for the portable edition from verified upstream weights."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import lzma
import shutil
import zlib
from pathlib import Path

import numpy as np
import onnx

from ink.assets import MANIFEST, verify
from ink.compact import HEADER, MAGIC, SEGMENT, unpack

BLOCK = 64
STAGE = Path(".tools/lite")


def ranges(raw):
    """Only target large float32 matrices and convolution kernels, never shapes or biases."""
    graph = onnx.load_model_from_string(raw).graph
    constants = [
        a.t for node in graph.node for a in node.attribute if a.type == onnx.AttributeProto.TENSOR
    ]
    cursor = 0
    spans = []
    for t in [*constants, *graph.initializer]:
        if t.data_type != onnx.TensorProto.FLOAT or len(t.dims) not in (2, 3, 4):
            continue
        if len(t.dims) == 2 and "/convg2g/fu/" in t.name:
            continue  # Precomputed DFT, not learned weights.
        data = t.raw_data
        if len(data) < 16384:
            continue
        # Locate the raw bytes through the length-prefixed TensorProto field.
        # No reserialization, external tensors or edits to graph operators.
        field = b"\x4a" + varint(len(data))
        start = raw.find(field + data, cursor)
        if start < 0:
            raise ValueError(f"Cannot locate tensor {t.name}")
        offset = start + len(field)
        spans.append((offset, len(data) // (BLOCK * 4)))
        cursor = offset + len(data)
    if sum(g * BLOCK * 4 for _, g in spans) < len(raw) * 0.9:
        raise ValueError("Unexpected model structure")
    return spans


def varint(value):
    data = bytearray()
    while value >= 128:
        data.append((value & 127) | 128)
        value >>= 7
    data.append(value)
    return bytes(data)


def encode(raw, spans, bits=8):
    result = io.BytesIO()
    result.write(HEADER.pack(MAGIC, len(raw), len(spans), BLOCK))
    for pos, groups in spans:
        result.write(SEGMENT.pack(pos, groups))
    cursor = 0
    limit = (1 << (bits - 1)) - 1
    view = memoryview(raw)
    for pos, groups in spans:
        result.write(view[cursor:pos])
        matrix = np.frombuffer(raw, "<f4", groups * BLOCK, offset=pos).reshape(-1, BLOCK)
        scales = np.maximum(np.abs(matrix).max(axis=1) / limit, np.float32(2**-24)).astype("<f2")
        if not np.isfinite(scales).all():
            raise ValueError("Invalid scale")
        codes = np.rint(matrix / scales[:, None]).clip(-limit, limit).astype("i1")
        if bits < 8:
            # A few least-squares refinements reduce clipping error for lower precision.
            for _ in range(3):
                quant = codes.astype(np.float32)
                norm = np.maximum((quant * quant).sum(axis=1), 1)
                scales = np.maximum((matrix * quant).sum(axis=1) / norm, np.float32(2**-24)).astype(
                    "<f2"
                )
                codes = np.rint(matrix / scales[:, None]).clip(-limit, limit).astype("i1")
        result.write(scales)
        result.write(codes)
        cursor = pos + groups * BLOCK * 4
    result.write(view[cursor:])
    return result.getvalue()


def share_embeddings(raw):
    """Replace an exact duplicate of the token embedding with its constant transpose."""
    model = onnx.load_model_from_string(raw)
    table = model.graph.initializer
    original = next(t for t in table if t.name.endswith(".word_embeddings.weight"))
    matrix = onnx.numpy_helper.to_array(original)
    for t in table:
        if list(t.dims) == list(matrix.T.shape) and np.array_equal(
            onnx.numpy_helper.to_array(t), matrix.T
        ):
            node = onnx.helper.make_node("Transpose", [original.name], [t.name], perm=[1, 0])
            model.graph.node.insert(0, node)
            table.remove(t)
            return model.SerializeToString()
    raise ValueError("Expected tied word embeddings")


def encode_model(path, bits):
    if path.name == "lama.onnx":
        from tools.optimize_lama import optimize

        raw = optimize(path)
    else:
        raw = path.read_bytes()
    if path.name == "decoder.onnx":
        raw = share_embeddings(raw)
    spans = ranges(raw)
    data = encode(raw, spans, bits)
    # Check reconstruction at build time with the actual runtime reader.
    decoded = unpack(data, len(raw))
    onnx.checker.check_model(decoded)
    return zlib.compress(data, 5), len(raw)


def add(stream, data, original):
    meta = {
        "bytes": len(data),
        "offset": stream.tell(),
        "hash": hashlib.sha256(data).hexdigest(),
        "original": original,
    }
    stream.write(data)
    return meta


def prepare(dst, bits, ocr_bits):
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "models").mkdir(exist_ok=True)
    models = {}
    fonts = {}
    with (dst / "resources.part").open("wb") as resource:
        for key, meta in MANIFEST.items():
            path = Path("models") / key
            if not verify(path, meta):
                raise ValueError(f"Upstream file did not verify: {path}")
            if key.endswith(".onnx"):
                precision = ocr_bits if key in ("encoder.onnx", "decoder.onnx") else bits
                data, expanded = encode_model(path, precision)
                model = add(resource, data, expanded)
                if key == "lama.onnx":
                    model["directml"] = True
                models[key] = {**model, "bits": precision}
                print(f"{key:22} {meta['bytes'] / 1e6:8.2f} -> {len(data) / 1e6:8.2f} MB", flush=True)
                del data
            else:
                shutil.copyfile(path, dst / "models" / key)
                models[key] = {k: meta[k] for k in ("bytes", "hash")}
        for path in sorted(Path("fonts").glob("*.ttf")):
            raw = path.read_bytes()
            data = lzma.compress(raw, preset=5)
            fonts[path.name] = add(resource, data, len(raw))
            print(f"{path.name:22} {len(raw) / 1e6:8.2f} -> {len(data) / 1e6:8.2f} MB", flush=True)
    assert set(fonts) == {"Sans.ttf", "Serif.ttf", "WenKai.ttf"}
    (dst / "resources.part").replace(dst / "resources.bin")
    for name, table in (("assets", models), ("fonts", fonts)):
        (dst / f"{name}.json").write_text(json.dumps(table, indent=2) + "\n", encoding="utf8")
    print("Total RCDATA %.2f MB" % ((dst / "resources.bin").stat().st_size / 1e6))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--bits", type=int, choices=(6, 7, 8), default=8)
    cli.add_argument("--ocr-bits", type=int, choices=(6, 7, 8))
    cli.add_argument("--stage", type=Path, default=STAGE)
    opts = cli.parse_args()
    prepare(opts.stage, opts.bits, opts.ocr_bits or opts.bits)

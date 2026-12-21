"""Build the Android runtime pack from the same verified weights and fonts as the EXE."""

from __future__ import annotations

import hashlib
import json
import lzma
import os
import shutil
import tempfile
import zlib
from pathlib import Path

import numpy as np
import onnxruntime as ort
from onnxruntime.tools.ort_format_model.ort_flatbuffers_py.fbs.InferenceSession import (
    InferenceSession,
)

from ink.assets import MANIFEST, verify
from ink.compact import unpack
from tools.android_graphs import image_memory, prune_detector, text_decoder
from tools.optimize_lama import optimize
from tools.pack_models import BLOCK, encode, share_embeddings

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / ".tools/android"
ASSETS = BASE / "kit/assets"


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ort_ranges(raw):
    """Only quantize large float tensors. Keep shapes, biases and Fourier bases lossless."""
    graph = InferenceSession.GetRootAs(raw).Model().Graph()
    base = np.frombuffer(raw, np.uint8).ctypes.data
    spans = []
    for idx in range(graph.InitializersLength()):
        t = graph.Initializers(idx)
        if t.DataType() != 1 or t.DimsLength() not in (2, 3, 4) or t.RawDataLength() < 16384:
            continue
        if t.DimsLength() == 2 and b"/convg2g/fu/" in (t.Name() or b""):
            continue
        offset = t.RawDataAsNumpy().ctypes.data - base
        groups = t.RawDataLength() // (4 * BLOCK)
        if offset < 0 or offset + groups * BLOCK * 4 > len(raw):
            raise ValueError("Invalid ORT tensor span")
        spans.append((offset, groups))
    if sum(n * BLOCK * 4 for _, n in spans) < len(raw) * 0.87:
        raise ValueError("Unexpected ORT layout, revalidate the converter")
    return sorted(spans)


def word_table_offset(raw):
    """Locate the verified decoder's input embedding without relying on ORT ordering."""
    graph = InferenceSession.GetRootAs(raw).Model().Graph()
    base = np.frombuffer(raw, np.uint8).ctypes.data
    for i in range(graph.InitializersLength()):
        tensor = graph.Initializers(i)
        if tensor.Name() == b"decoder.bert.embeddings.word_embeddings.weight":
            if (tensor.DataType() != 1 or list(tensor.DimsAsNumpy()) != [6144, 768]
                    or tensor.RawDataLength() != 6144 * 768 * 4):
                raise ValueError("Unexpected decoder word table")
            offset = tensor.RawDataAsNumpy().ctypes.data - base
            if offset < 0 or offset % 4 or offset + tensor.RawDataLength() > len(raw):
                raise ValueError("Invalid word table offset")
            return offset
    raise ValueError("Missing decoder word table")


def mobile_model(path, *, projection=False):
    # A portable ORT graph can use a file mapping as the backing store for its weights.
    # Hardware-specific optimizations are left to the phone.
    with tempfile.TemporaryDirectory(dir=BASE) as tmp:
        model = Path(tmp) / "mobile.ort"
        source = str(path)
        if projection:
            if path.name != "decoder.onnx":
                raise ValueError("Image memory requires the original text decoder")
            source = image_memory(path)
        elif path.name == "ctd.onnx":
            source = prune_detector(path)
        elif path.name == "lama.onnx":
            source = optimize(path)
        elif path.name == "decoder.onnx":
            source = text_decoder(share_embeddings(path.read_bytes()))
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
        opts.intra_op_num_threads = 2
        opts.optimized_model_filepath = str(model)
        opts.log_severity_level = 3
        ort.InferenceSession(source, opts, providers=["CPUExecutionProvider"])
        del source
        raw = model.read_bytes()
        bits = 6 if path.stem in ("encoder", "decoder") else 8
        packed = encode(raw, ort_ranges(raw), bits)
        length = len(raw)
        del raw
        restored = unpack(packed, length)
        checksum = hashlib.sha256(restored).hexdigest()
        meta = dict(codec="weights", bytes=length, hash=checksum)
        if path.name == "decoder.onnx" and not projection:
            meta["word_table"] = word_table_offset(restored)
        model.write_bytes(restored)
        del restored
        opts.optimized_model_filepath = ""
        ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        return zlib.compress(packed, 5), meta


def prepare():
    folder = ASSETS / "runtime"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = BASE / "pack-cache.json"
    old = json.loads(stamp.read_text("utf8")) if stamp.exists() else {}
    recipe = [ort.__version__] + [
        digest(p)
        for p in (Path(__file__), ROOT / "tools/pack_models.py", ROOT / "tools/optimize_lama.py",
                  ROOT / "tools/android_graphs.py", ROOT / "ink/compact.py")
    ]
    entries = {}
    sources = [(ROOT / "models" / name, False) for name in MANIFEST]
    sources.append((ROOT / "models/decoder.onnx", True))
    sources += [(ROOT / "fonts" / (font + ".ttf"), False) for font in ("Sans", "Serif", "WenKai")]
    for path, projection in sources:
        if path.name in MANIFEST and not verify(path, MANIFEST[path.name]):
            raise ValueError(f"Model verification failed: {path.name}")
        name = f"{path.parent.name}/{path.name}"
        if projection:
            name = "models/image_memory.ort"
        elif path.suffix == ".onnx":
            name = name.removesuffix(".onnx") + ".ort"
        dest = folder / (name + ".ccb")
        dest.parent.mkdir(exist_ok=True)
        key = [digest(path), *recipe]
        if (
            old.get(name, {}).get("source") == key
            and dest.is_file()
            and digest(dest) == old[name]["packed"]
        ):
            entries[name] = old[name]["meta"]
            continue
        print(f"Packing {name}", flush=True)
        if path.suffix == ".onnx":
            data, meta = mobile_model(path, projection=projection)
        else:
            data = path.read_bytes()
            font = path.suffix == ".ttf"
            meta = dict(codec="xz" if font else "copy", bytes=len(data), hash=key[0])
            if font:
                data = lzma.compress(data, preset=5)
        tmp = dest.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        entries[name] = meta
        old[name] = dict(source=key, packed=hashlib.sha256(data).hexdigest(), meta=entries[name])
        stamp.write_text(json.dumps(old, indent=2), "utf8")
        print(f"  {meta['bytes'] / 1e6:.2f} -> {len(data) / 1e6:.2f} MB", flush=True)
        del data
    for stale in folder.rglob("*.ccb"):
        if stale.relative_to(folder).as_posix().removesuffix(".ccb") not in entries:
            stale.unlink()
    (folder / "manifest.json").write_text(json.dumps(entries, sort_keys=True), "utf8")
    docs = ASSETS / "notices"
    docs.mkdir(exist_ok=True)
    for src in [ROOT / "THIRD_PARTY.md", ROOT / "AppsScript.gs", *(ROOT / "fonts").glob("*-OFL.txt")]:
        shutil.copyfile(src, docs / src.name)
    print(f"{len(entries)} resources ready at {folder}", flush=True)


if __name__ == "__main__":
    prepare()

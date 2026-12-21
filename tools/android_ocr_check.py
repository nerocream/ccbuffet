"""Offline 41202 -> 41203 Android model parity check. Use trusted local APKs only.

Compare restored weights and all floating-point scores. No book, API key, Android
SDK or image data is needed. Run as python -m tools.android_ocr_check OLD NEW.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import tempfile
from zipfile import ZipFile
import zlib

import numpy as np
import onnxruntime as ort
from onnxruntime.tools.ort_format_model.ort_flatbuffers_py.fbs.InferenceSession import (
    InferenceSession,
)

from ink.compact import unpack


def require(value, message):
    if not value:
        raise ValueError(message)


def weights(raw):
    """Account for shape and type as well as the bytes in every initializer."""
    graph = InferenceSession.GetRootAs(raw).Model().Graph()
    result = Counter()
    table = None
    for i in range(graph.InitializersLength()):
        item = graph.Initializers(i)
        if not item.RawDataLength():
            continue
        dims = tuple(map(int, item.DimsAsNumpy())) if item.DimsLength() else ()
        data = item.RawDataAsNumpy()
        result[item.DataType(), dims, hashlib.sha256(data).digest()] += 1
        if item.Name() == b"decoder.bert.embeddings.word_embeddings.weight":
            require(dims == (6144, 768) and item.DataType() == 1, "Unexpected classifier")
            table = data.ctypes.data - np.frombuffer(raw, "u1").ctypes.data
    return result, table


def extract(apk, manifest, folder, name):
    key = f"models/{name}.ort"
    meta = manifest[key]
    encoded = apk.read(f"assets/runtime/{key}.ccb")
    raw = unpack(zlib.decompress(encoded), meta["bytes"])
    require(hashlib.sha256(raw).hexdigest() == meta["hash"], f"Damaged {name}")
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.ort").write_bytes(raw)
    tensors, table = weights(raw)
    if "word_table" in meta:
        require(meta["word_table"] == table and table is not None, "Misplaced word table")
    return tensors


def model(folder, name, threads):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    opts.enable_mem_pattern = False
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.add_session_config_entry("session.set_denormal_as_zero", "1")
    path = folder / f"{name}.ort"
    session = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
    names = [item.name for item in session.get_inputs()]

    def run(*values):
        return session.run(None, dict(zip(names, values, strict=True)))

    return run


def same(before, after, stage):
    require(before.shape == after.shape and before.dtype == after.dtype, stage + " shape")
    require(before.tobytes() == after.tobytes(), stage + " values")
    return before.size


def verify(previous, current, tmp, threads):
    old, new = tmp / "old", tmp / "new"
    with ZipFile(previous) as a, ZipFile(current) as b:
        left, right = [json.loads(z.read("assets/runtime/manifest.json")) for z in (a, b)]
        require(set(right) == set(left) | {"models/image_memory.ort"}, "Runtime asset list")
        for name in left.keys() - {"models/ctd.ort", "models/decoder.ort"}:
            require(left[name] == right[name], f"Changed {name}")
            path = "assets/runtime/" + name + ".ccb"
            with a.open(path) as x, b.open(path) as y:
                require(hashlib.file_digest(x, "sha256").digest()
                        == hashlib.file_digest(y, "sha256").digest(), name)
        detector = extract(a, left, old, "ctd")
        kept = extract(b, right, new, "ctd")
        require(kept < detector, "Detector weights changed")
        base = extract(a, left, old, "decoder")
        split = extract(b, right, new, "decoder") + extract(b, right, new, "image_memory")
        require(split == base, "Lost or changed decoder weights")

    rng = np.random.default_rng(41203)
    detect = model(old, "ctd", threads)
    reduced = model(new, "ctd", threads)
    detector_values = 0
    for case in range(3):
        x = rng.random((1, 3, 1024, 1024), dtype=np.float32)
        if case == 0:
            x.fill(0.5)
        elif case == 1:
            x[:, :, :, 602:] = np.float32(114 / 255)
        objects, mask, _ = detect(x)
        new_objects, new_mask = reduced(x)
        detector_values += same(objects, new_objects, "boxes")
        detector_values += same(mask, new_mask, "mask")
    del detect, reduced

    full = model(old, "decoder", threads)
    memory = model(new, "image_memory", threads)
    decode = model(new, "decoder", threads)
    offset = right["models/decoder.ort"]["word_table"]
    table = np.memmap(new / "decoder.ort", "<f4", "r", offset=offset, shape=(6144, 768))
    classifier = np.ascontiguousarray(table.T)
    del table
    values = 0
    for batch in (1, 3):
        hidden = rng.normal(size=(batch, 197, 768)).astype("f")
        keys = memory(hidden)
        for length in (1, 2, 5, 12, 37, 80, 160):
            tokens = rng.integers(0, 6144, (batch, length), dtype=np.int64)
            tokens[:, 0] = 2
            previous_scores = full(tokens, hidden)[0]
            current_scores = decode(tokens, *keys, classifier)[0]
            values += same(previous_scores, current_scores, "all decoder logits")
    return dict(
        ort=ort.__version__, threads=threads, exact=True, retained=kept.total(),
        detector_initializers=detector.total(), decoder_initializers=base.total(),
        detector_values=detector_values, decoder_values=values,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("current", type=Path)
    parser.add_argument("--threads", type=int, choices=(1, 2, 3, 4), default=2)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        report = verify(args.previous, args.current, Path(folder), args.threads)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()

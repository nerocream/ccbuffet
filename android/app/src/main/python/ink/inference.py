"""CPU backend for Android. The desktop keeps its existing DirectML session pool."""

from __future__ import annotations

import os
import threading
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np

from .android_platform import decoder_classifier, resource


# A projection session owns only fixed weights. The projected arrays themselves
# are local to the current set of bubbles and are never stored in the pool.
_MANGA = ("encoder", "image_memory", "decoder")


class SessionPool:
    def __init__(self):
        self.sessions = {}
        self.data = {"manga_single": True}
        self.device = SimpleNamespace(calls=0, failure=None)
        self.lock = threading.RLock()
        self.policy = None
        self.threads = 4

    def configure(self, policy):
        with self.lock:
            self.policy = policy
            if not policy.level or self.threads != policy.threads:
                self.sessions.clear()
            self.threads = policy.threads
            if policy.level < 2:
                self.trim()

    def trim(self):
        with self.lock:
            self.sessions.pop("lama", None)
            if not self.policy.keep_ocr:
                for name in _MANGA:
                    self.sessions.pop(name, None)

    def adjust(self, pixels=0, seconds=0):
        policy = self.policy
        previous = policy.level, policy.keep_ocr, policy.threads
        policy.refresh(pixels, seconds)
        if previous != (policy.level, policy.keep_ocr, policy.threads):
            self.configure(policy)
            return True
        return False

    def close(self):
        with self.lock:
            self.sessions.clear()


# Memory patterns describe offsets, not the values of earlier pages. The large
# detector (CTD) gained little and cost an extra ~100 MiB on both Android ABIs.
# Long decoder histories and variable inpainting tasks also stay unplanned.
_PLANNED = frozenset(("det", "encoder", "multi", "en"))


class _Planned:
    """Bound ORT's per-shape metadata during a long or heterogeneous book."""

    MAX_SHAPES = 24

    def __init__(self, native, shape):
        self.session = native
        self.shapes = {shape}
        self.reused = False

    def accepts(self, shape):
        if shape in self.shapes:
            self.reused = True
            return True
        if len(self.shapes) >= self.MAX_SHAPES:
            return False
        self.shapes.add(shape)
        return True

    def run(self, *inputs):
        return self.session.run(*inputs)


class _Decoder:
    """The transposed word table lives and is released with its native session."""

    def __init__(self, session, path):
        self.session = session
        self.weights = decoder_classifier(path)

    def run(self, *inputs):
        return self.session.run(*inputs, self.weights)


class Models:
    def __init__(self, root, gpu=False, log=lambda _: None, check=lambda: None, pool=None, lane="ocr"):
        self.root = root
        self.gpu = False
        self.pool = pool or SessionPool()
        self.data = self.pool.data
        self.log, self.check = log, check

    def file(self, key):
        return resource("models/" + key, self.log)

    def release(self, *names):
        with self.pool.lock:
            for name in names:
                self.pool.sessions.pop(name, None)

    def decoder_inputs(self, hidden):
        """The decoder consumes image keys and values in layer order."""
        return self.run("image_memory", hidden)

    def run(self, name, *inputs):
        import ccruntime

        self.check()
        for attempt in range(2):
            try:
                return self._infer(ccruntime, name, inputs)
            except (MemoryError, RuntimeError) as exc:
                # Only a local model invocation is safe to replay automatically.
                oom = isinstance(exc, MemoryError) or any(
                    word in str(exc).lower() for word in
                    ("out of memory", "failed to allocate", "bad_alloc", "cannot allocate memory")
                )
                policy = self.pool.policy
                if not oom or not policy or attempt or policy.memory_failure:
                    raise
                policy.memory_failure = True
                self.pool.close()
                self.pool.adjust()
                self.log("可用内存不足，已释放模型并改为逐页处理")
            self.check()

    def _infer(self, runtime, name, inputs):
        policy = self.pool.policy
        with self.pool.lock:
            sessions = self.pool.sessions
            if not policy or policy.level < 2:
                if name == "lama":
                    self.release(*_MANGA, "ctd")
                elif name == "ctd" or name in _MANGA:
                    self.release("lama")
                    if not policy or not policy.keep_ocr:
                        self.release(*(_MANGA if name == "ctd" else ("ctd",)))
            planned = (name in _PLANNED and len(inputs) == 1
                       and (not policy or policy.level > 0))
            if isinstance(sessions.get(name), _Planned) and (
                not planned or not sessions[name].accepts(inputs[0].shape)
            ):
                # A few wide captions should not disable the common 320-wide
                # batches for the rest of a book. Start a fresh bounded set
                # only if shapes actually repeated. Release the old session first.
                planned = planned and sessions[name].reused
                del sessions[name]
            if name not in sessions:
                path = self.file(name + ".ort")
                self.check()
                self.log("加载 " + name + " · CPU")
                threads = min(self.pool.threads, os.cpu_count() or 2)
                if name == "lama" and policy and policy.level == 2:
                    threads = min(2, threads)
                if planned:
                    native = runtime.Session(str(path), threads, True)
                    sessions[name] = _Planned(native, inputs[0].shape)
                else:
                    native = runtime.Session(str(path), threads)
                    sessions[name] = _Decoder(native, path) if name == "decoder" else native
                if policy:
                    policy.loads += 1
            elif policy:
                policy.hits += 1
            session = sessions[name]
        self.check()
        # Only high mode permits concurrent, independent OCR and inpainting sessions.
        # A local reference keeps a running session alive across a pressure signal.
        with nullcontext() if policy and policy.level == 2 else self.pool.lock:
            result = session.run(*(np.ascontiguousarray(x) for x in inputs))
            if name == "lama" and not np.isfinite(result[0]).all():
                raise ValueError("背景修复结果无效")
            return result

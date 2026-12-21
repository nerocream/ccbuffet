"""Per-task metrics without filenames, text, credentials or endpoint identifiers."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import json
import threading
import time
import uuid


STAGES = {
    "vision": "视觉复核",
    "read": "读取",
    "ocr": "识别",
    "classify": "页面判断",
    "translate": "翻译",
    "repair": "擦字",
    "compose": "排版",
    "export": "导出",
}


class Performance:
    def __init__(self, action, translator):
        self.action = action
        self.start = time.perf_counter()
        self.lock = threading.Lock()
        self.sums = Counter()
        self.pages = {}
        self.translator = translator
        self.initial = (translator.requests, translator.request_seconds, translator.reused)
        self.initial_wait = getattr(translator, "wait_seconds", 0.0)
        self.initial_review = getattr(translator, "review_seconds", 0.0)
        self.initial_retries = getattr(translator, "partial_retries", 0)
        self.initial_restored = getattr(translator, "restored", 0)
        self.first_output = None
        self._active = {"ocr": 0, "translate": 0}
        self._parallel_since = None
        self.parallel_seconds = 0.0

    def info(self, pid, **data):
        with self.lock:
            self.pages.setdefault(pid, {}).update(data)

    def output_saved(self):
        # The coordinator may still be waiting on a different page's OCR.
        with self.lock:
            if self.first_output is None:
                self.first_output = round(time.perf_counter() - self.start, 4)

    @contextmanager
    def track(self, pid, key):
        with self.lock:
            start = time.perf_counter()
            if key in self._active:
                self._active[key] += 1
                if self._parallel_since is None and all(self._active.values()):
                    self._parallel_since = start
        try:
            yield
        finally:
            with self.lock:
                end = time.perf_counter()
                duration = end - start
                if key in self._active:
                    self._active[key] -= 1
                    if self._parallel_since is not None and not all(self._active.values()):
                        # Record actual concurrent time once. This is not an
                        # estimate of how long a serial run would have taken.
                        self.parallel_seconds += end - self._parallel_since
                        self._parallel_since = None
                self.sums[key] += duration
                page = self.pages.setdefault(pid, {})
                page[key] = round(page.get(key, 0) + duration, 4)

    def finish(self, home, complete, gpu=None, *, mobile=None):
        wall = time.perf_counter() - self.start
        tr = self.translator
        count = tr.requests - self.initial[0]
        seconds = tr.request_seconds - self.initial[1]
        saved = tr.reused - self.initial[2]
        data = dict(
            action=self.action,
            complete=complete,
            wall_seconds=round(wall, 4),
            ocr_translate_seconds=round(self.parallel_seconds, 4),
            first_output_seconds=self.first_output,
            mobile=mobile,
            requests=count,
            http_seconds=round(seconds, 4),
            wait_seconds=round(getattr(tr, "wait_seconds", 0.0) - self.initial_wait, 4),
            review_http_seconds=round(getattr(tr, "review_seconds", 0.0) - self.initial_review, 4),
            partial_retries=getattr(tr, "partial_retries", 0) - self.initial_retries,
            restored=getattr(tr, "restored", 0) - self.initial_restored,
            cache_hits=saved,
            gpu=gpu,
            stage_seconds={k: round(v, 4) for k, v in self.sums.items()},
            pages=self.pages,
        )
        result = (
            "任务耗时 %.1f 秒 · " % wall
            + " · ".join(
                f"{title} {self.sums[k]:.1f}s" for k, title in STAGES.items() if k in self.sums
            )
            + f" · HTTP {count} 次 / {seconds:.1f}s · 缓存 {saved} 条"
        )
        directory = home / "性能"
        temp = directory / (uuid.uuid4().hex + ".part")
        try:
            directory.mkdir(exist_ok=True)
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
            temp.replace(directory / "最近任务.json")
        except OSError:
            result += " · 性能记录无法写入"
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        return result

"""Resource limits for a single mobile job. No changes to recognition or render settings."""
from __future__ import annotations

from contextlib import contextmanager
import threading

from .inference import SessionPool

MODES = ("power", "balanced", "high")
LABELS = ("省电", "均衡", "高性能")


def capacity():
    from .android_platform import _device

    try:
        return tuple(int(n) for n in _device().capacity())
    except Exception:
        # Old/unsupported devices and the host-side test harness.
        return 0, 0, True, False, 0


class Policy:
    def __init__(self, requested, probe=capacity):
        self.requested = requested
        self.probe = probe
        self.level = 0
        self.initial = None
        self.changes = self.samples = 0
        self.elapsed = 0.0
        self.memory_failure = False
        self.reason = ""
        self.loads = self.hits = 0
        self.refresh()

    def refresh(self, pixels=0, seconds=0):
        total, free, limited, saving, heat = self.probe()
        if seconds > 0:
            self.elapsed = seconds if not self.samples else self.elapsed * 0.7 + seconds * 0.3
            self.samples += 1
        requested = self.requested
        limit = MODES.index(requested) if requested in MODES else 2
        reason = ""
        if self.memory_failure:
            limit, reason = 0, "内存不足，已释放模型"
        elif saving or heat >= 3:
            limit, reason = 0, "系统省电" if saving else "设备温度较高"
        elif limited or free < 1500 or total < 3600:
            limit, reason = 0, "可用内存受限"
        elif pixels > 5_000_000:
            limit, reason = 0, "大幅原图"
        elif limit == 2:
            if heat >= 2:
                limit, reason = 1, "设备升温"
            elif total < 6400 or free < 3200 or pixels > 3_000_000:
                limit, reason = 1, "预留处理空间"
            elif requested == "auto" and (self.samples < 2 or self.elapsed < 0.45):
                limit, reason = 1, "按实际耗时调度"
        # Free memory can fluctuate while native weights are mapped. Avoid repeated
        # teardown/reload near a boundary. Safety downgrades always take effect.
        if self.initial is not None and limit > self.level:
            if free < (3600 if limit == 2 else 1800):
                limit = self.level
                reason = "预留处理空间"
        if self.initial is None:
            self.initial = limit
        elif limit != self.level:
            self.changes += 1
        self.reason = reason
        self.level = limit
        self.threads = 2 if saving or heat >= 3 or requested == "power" else 4
        self.keep_ocr = limit == 2 or (limit == 1 and free >= 2100)
        return limit

    def report(self):
        return dict(requested=self.requested, start=LABELS[self.initial], effective=LABELS[self.level],
                    reason=self.reason, switches=self.changes, model_loads=self.loads,
                    model_hits=self.hits, fallback=self.memory_failure)


_guard = threading.Lock()
_idle = _timer = None


def release_idle(expected=None):
    """Expire only this lease. A late timer must never close an active/newer job."""
    global _idle, _timer
    with _guard:
        if _idle is None or (expected is not None and _timer is not expected):
            return
        old = _idle
        _timer.cancel()
        _timer = _idle = None
    old.close()


@contextmanager
def sessions(opts, probe=capacity):
    global _idle, _timer
    policy = Policy(opts.get("performance", "auto"), probe)
    with _guard:
        pool = _idle or SessionPool()
        if _timer:
            _timer.cancel()
        _timer = _idle = None
    pool.configure(policy)
    try:
        yield pool
    finally:
        policy.refresh()
        with _guard:
            if not policy.level or _idle is not None or not pool.sessions:
                pool.close()
            else:
                if policy.level == 1:
                    pool.trim()
                _idle = pool
                lifetime = 45 if policy.level == 2 else 20
                timer = threading.Timer(lifetime, lambda: release_idle(timer))
                timer.daemon = True
                _timer = timer
                timer.start()

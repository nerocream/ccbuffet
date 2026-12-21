"""Durable delivery receipts. The only temporarily stored text is validated translation lines."""

from __future__ import annotations
import json
import re
import threading
import time
import httpx

from .store import fingerprint, js

UNCERTAIN = (
    "上次请求结果未知，供应商可能已计费。请先在“设置 → 用量与任务记录 → 请求记录”核对并确认是否允许重发。"
)


class Uncertain(Exception):
    pass


def binding(page, position, source):
    blocks = page.get("blocks", [])
    block = blocks[position - 1] if 0 < position <= len(blocks) else {}
    return fingerprint(
        page.get("uid"),
        page["id"],
        page.get("signature"),
        block.get("block_id") or [position, block.get("box")],
        block.get("bubble_id"),
        source,
    )


def parameters(opts, p):
    return fingerprint(
        opts["engine"],
        opts["source"],
        opts["target"],
        opts["system"],
        opts["prompt"],
        p["url"],
        p["api"],
        p["model"],
        p.get("reasoning_effort"),
        p.get("max_tokens"),
        p.get("temp"),
    )


def _number(n):
    if isinstance(n, str) and n.isascii() and n.isdecimal() and len(n) <= 15:
        n = int(n)
    return n if type(n) is int and 0 <= n < 10**15 else None


def _label(v):
    return v if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", v) else ""


def response_body(response):
    """Some compatible gateways return SSE even for a non-streaming POST."""
    if (
        response.headers.get("content-type", "").split(";")[0].strip().lower()
        != "text/event-stream"
    ):
        return response.json()
    chunks = []
    usage = None
    finish = ""
    completed = False
    final = None
    for event in re.split(r"\r?\n\r?\n", response.text):
        data = "\n".join(
            line[5:].lstrip() for line in event.splitlines() if line.startswith("data:")
        )
        if not data:
            continue
        if completed:
            raise ValueError("事件流结束后仍有正文")
        if data.strip() == "[DONE]":
            completed = True
            continue
        item = json.loads(data)
        if not isinstance(item, dict) or item.get("error"):
            raise ValueError("事件流无效")
        if item.get("type") in ("response.completed", "response.incomplete", "response.failed"):
            if final is not None or chunks:
                raise ValueError("事件流结束标志重复")
            final = item["response"]
            if final.get("status") != item["type"].split(".")[1]:
                raise ValueError("事件流结束状态不一致")
            continue
        if item.get("usage"):
            usage = item["usage"]
        for choice in item.get("choices", []):
            if choice.get("index", 0) != 0 or finish or final is not None:
                raise ValueError("事件流包含多个答复")
            delta = choice.get("delta", {})
            if delta.get("refusal"):
                raise ValueError("模型未返回该页译文")
            chunks.append(delta.get("content") or "")
            finish = choice.get("finish_reason")
    if final is not None:
        return final
    if not completed or finish not in ("stop", "length", "max_tokens", "refusal", "content_filter"):
        raise ValueError("模型返回的事件流不完整")
    return {
        "choices": [{"message": {"content": "".join(chunks)}, "finish_reason": finish}],
        "usage": usage,
    }


def diagnostics(raw):
    raw = raw if isinstance(raw, dict) else {}
    usage = raw.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("completion_tokens_details") or usage.get("output_tokens_details")
    reason = _number(details.get("reasoning_tokens")) if isinstance(details, dict) else None
    if reason is None:
        reason = _number(usage.get("reasoning_tokens"))
    tin = _number(usage.get("input_tokens", usage.get("prompt_tokens")))
    tout = _number(usage.get("output_tokens", usage.get("completion_tokens")))
    finish = raw.get("stop_reason") or raw.get("status")
    visible = None
    try:
        if "choices" in raw:
            choice = raw["choices"][0]
            finish = choice.get("finish_reason") or finish
            content = choice["message"].get("content")
            visible = len(content or "") if isinstance(content, (str, type(None))) else None
        elif "output" in raw:
            finish = (raw.get("incomplete_details") or {}).get("reason") or finish
            visible = sum(
                len(part["text"])
                for node in raw["output"]
                if node.get("type") == "message"
                for part in node.get("content", [])
                if part.get("type") == "output_text"
            )
        elif "content" in raw:
            visible = sum(
                len(part["text"]) for part in raw["content"] if part.get("type") == "text"
            )
    except (KeyError, AttributeError, IndexError, TypeError):
        pass
    return tin, tout, reason, visible, _label(finish)


class Gate:
    """Admission control per service and account, bounded by the configured RPM and concurrency."""

    def __init__(self, maximum):
        self.maximum = self.limit = max(1, maximum)
        self.lock = threading.Lock()
        self.active = self.success = self.sluggish = 0
        self.next_time = self.average = 0.0

    def enter(self, rpm, check):
        start = time.monotonic()
        while True:
            check()
            with self.lock:
                now = time.monotonic()
                if self.active < self.limit and now >= self.next_time:
                    self.active += 1
                    self.next_time = now + 60 / max(1, rpm)
                    return now - start
                delay = self.next_time - now if self.next_time > now else 0.03
            time.sleep(min(0.1, delay))

    def leave(self, elapsed, status, retry_after=None):
        with self.lock:
            self.active -= 1
            if status in (0, 408, 429) or status >= 500:
                self.limit = max(1, self.limit // 2)
                self.success = self.sluggish = 0
                if status == 429:
                    wait = (
                        int(retry_after)
                        if retry_after and re.fullmatch(r"\d{1,5}", retry_after)
                        else 1
                    )
                    self.next_time = max(self.next_time, time.monotonic() + max(1, wait))
            elif status == 200:
                self.sluggish = (
                    self.sluggish + 1 if self.average and elapsed > max(2, 2 * self.average) else 0
                )
                self.average = 0.85 * self.average + 0.15 * elapsed if self.average else elapsed
                self.success += 1
                if self.sluggish >= 2:
                    self.limit = max(1, self.limit - 1)
                    self.success = self.sluggish = 0
                elif self.success >= max(3, 2 * self.limit) and not self.sluggish:
                    self.limit = min(self.maximum, self.limit + 1)
                    self.success = 0


class Attempt:
    def __init__(self, db, page, items, task, opts, profile, url, body):
        self.db, self.page, self.profile, self.task = db, page, profile, task
        self.digest = fingerprint(url, body)
        self.settings = parameters(opts, profile)
        self.parts = []
        self.chars = 0
        self.id = None
        self.budget = bool(opts["budget"])
        self.waiting = self.elapsed = 0
        self.request_id = ""
        for item in items:
            target, position = page.get("_bindings", {}).get(item["id"], (page, item["id"]))
            key = binding(target, position, item["source"])
            self.parts.append((item["id"], target["id"], key, position))
            self.chars += len(item["source"])

    def start(self):
        db = self.db
        with db.conn:
            db.run("BEGIN IMMEDIATE")
            if self.budget and db.rows(
                "SELECT id FROM api_attempt WHERE state IN ('unknown','sending') LIMIT 1"
            ):
                raise Uncertain(UNCERTAIN)
            for _, pid, key, _ in self.parts:
                if db.rows(
                    """SELECT a.id FROM api_part p JOIN api_attempt a ON p.attempt=a.id
                            WHERE p.page=? AND p.binding=? AND a.task=? AND a.state IN ('sending','unknown') LIMIT 1""",
                    pid,
                    key,
                    self.task,
                ):
                    raise Uncertain(UNCERTAIN)
            self.id = db.run(
                """INSERT INTO api_attempt(sid,task,model,digest,settings,state,waiting)
                                VALUES(?,?,?,?,?,'sending',?)""",
                (
                    self.page["sid"],
                    self.task,
                    self.profile["model"],
                    self.digest,
                    self.settings,
                    round(self.waiting * 1000),
                ),
            ).lastrowid
            db.conn.executemany(
                """INSERT INTO api_part(attempt,part,page,binding,position)
                                   VALUES(?,?,?,?,?)""",
                [(self.id, *row) for row in self.parts],
            )
        self.started = time.perf_counter()

    def network(self, response=None, error=None):
        if self.id is None:
            return
        self.elapsed = round((time.perf_counter() - self.started) * 1000)
        status = None if response is None else response.status_code
        if response is not None:
            self.request_id = _label(
                response.headers.get("x-request-id") or response.headers.get("request-id")
            )
        if status == 200:
            return
        unsent = isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
        state = (
            "unsent" if unsent else "unknown" if status in (None, 408, 502, 504) else "http_error"
        )
        with self.db.conn:
            self.db.run(
                """UPDATE api_attempt SET state=?,elapsed=?,request_id=?,status=? WHERE id=?""",
                (state, self.elapsed, self.request_id, status, self.id),
            )
        if state == "unknown":
            raise Uncertain(UNCERTAIN) from None

    def finish(self, raw, usage, state, lines=(), *, visual_blocks=None):
        """Record consumption and valid parts in the same transaction, before the next call."""
        db = self.db
        tin, tout, cost = usage
        engine = "vision" if self.task == "vision" else "ai"
        with db.conn:
            db.run(
                """UPDATE api_attempt SET state=?,elapsed=?,request_id=?,status=200,
                     tin=?,tout=?,reasoning=?,visible=?,finish=?,cost=? WHERE id=?""",
                (state, self.elapsed, self.request_id, *diagnostics(raw), cost, self.id),
            )
            db.run(
                """INSERT INTO usage(sid,page,engine,model,calls,chars,tin,tout,cost)
                      VALUES(?,?,?,?,1,?,?,?,?)""",
                (
                    self.page["sid"],
                    self.page["id"],
                    engine,
                    self.profile["model"],
                    self.chars,
                    tin,
                    tout,
                    cost,
                ),
            )
            if self.task == "translate":
                for line in lines:
                    db.run(
                        "UPDATE api_part SET result=? WHERE attempt=? AND part=?",
                        (js([line["text"], line["kind"]]), self.id, line["id"]),
                    )
            if visual_blocks is not None:
                db.run(
                    "UPDATE page SET blocks=?,updated=unixepoch() WHERE id=?",
                    (js(visual_blocks), self.page["id"]),
                )


def staged(db, page, settings):
    return {
        r["binding"]: json.loads(r["result"])
        for r in db.rows(
            """
        SELECT p.binding,p.result FROM api_part p JOIN api_attempt a ON p.attempt=a.id
        WHERE p.page=? AND p.result IS NOT NULL AND a.settings=? ORDER BY a.id""",
            page["id"],
            settings,
        )
    }


def acknowledge(db, page):
    keys = [
        (page["id"], binding(page, i, b["src"]))
        for i, b in enumerate(page["blocks"], 1)
        if b.get("dst")
        and not b.get("retry_translation")
        and ("_fix_ids" not in page or b.get("block_id") in page["_fix_ids"])
    ]
    if keys:
        with db.conn:
            db.conn.executemany(
                "UPDATE api_part SET result=NULL WHERE page=? AND binding=? AND result IS NOT NULL",
                keys,
            )

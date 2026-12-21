"""Bounded offline preparation and rendering around ordered, resumable translation."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from . import alignment, ocr_remote, sounds, integrity, pending_boxes, receipts
from .balloons import bind_balloons
from .binding import identify
from .config import check_access
from .inference import Models, SessionPool
from . import lettering
from .pictures import is_pdf, read_picture
from .page_types import (
    Decision,
    classify,
    measure,
    named_cover,
    palette,
    protect_artwork,
    route_blocks,
)
from .performance import Performance
from .repair import repair
from .store import Store, fingerprint, longpath, safe_name, snapshot
from .translate import (
    Blocked,
    Translator,
    UncertainDelivery,
    groupable,
    needs_translation,
    profile_label,
    requested,
)
from .vision import scan


class Cancelled(Exception):
    pass


class Control:
    def __init__(self):
        self.stopped = threading.Event()
        self.paused = threading.Event()

    def check(self):
        while self.paused.is_set() and not self.stopped.is_set():
            time.sleep(0.1)
        if self.stopped.is_set():
            raise Cancelled()


def source_path(page):
    return longpath(Path(page["root"]) / (page.get("source_rel") or page["rel"]))


file_signature = integrity.signature


FRAME_PREFIX = "frame1:"


def frame_signature(pixels, alpha):
    """Hash exactly one oriented page, without materializing the rest of the file."""
    digest = hashlib.sha256(str(pixels.shape).encode("ascii"))
    digest.update(np.ascontiguousarray(pixels))
    if alpha is not None:
        digest.update(np.ascontiguousarray(alpha))
    return FRAME_PREFIX + digest.hexdigest()


def has_edits(page):
    return bool(
        page["edited"]
        or any(
            b.get("manual")
            or b.get("manual_box")
            or b.get("manual_dst")
            or b.get("reason") == "手动保留"
            for b in page["blocks"]
        )
    )


def read_image(path, frame=0):
    rgb, alpha = read_picture(path, frame).on_white()
    return np.asarray(rgb), alpha


def atomic_image(img, path, kind="PNG", quality=96, replace=True, copy_from=None):
    path = longpath(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = longpath(path.with_name("." + uuid.uuid4().hex[:12] + ".part"))
    try:
        with temp.open("xb") as f:
            if copy_from is not None:
                import shutil

                with longpath(copy_from).open("rb") as src:
                    shutil.copyfileobj(src, f, 1024 * 1024)
            else:
                img.save(f, format=kind, quality=quality, subsampling=0, compress_level=3)
        if not replace:
            integrity.dimensions(temp, img.size, verify=True)
        if replace:
            os.replace(temp, path)
        else:
            if os.name == "nt":
                os.rename(temp, path)
            elif hasattr(sys, "getandroidapilevel"):
                from .android_platform import publish

                publish(temp, path)
            else:
                os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def noncolliding(path):
    if not path.exists():
        return path
    for i in range(2, 100000):
        trial = path.with_name(f"{path.stem} ({i})" + path.suffix)
        if not trial.exists():
            return trial
    raise FileExistsError("同名文件过多")


def export_root(db, opts):
    return Path(opts["output"]) if opts["output"] else db.home / "汉化成品"


def output_folder(db, page, opts):
    base = longpath(export_root(db, opts))
    base.mkdir(parents=True, exist_ok=True)
    folder = longpath(base / (safe_name(page["name"]) + "_" + page["uid"][:8]))
    if folder.resolve() == Path(page["root"]).resolve():
        raise ValueError("输出目录与原图目录相同")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".ccbuffet-output").touch()
    return folder


def output_target(db, page, opts):
    folder = output_folder(db, page, opts)
    ext = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}[opts["format"]]
    path = noncolliding(longpath((folder / page["rel"]).with_suffix(ext)))
    actual = longpath(path, True).resolve()
    if (
        not actual.is_relative_to(longpath(folder, True).resolve())
        or actual == longpath(source_path(page), True).resolve()
    ):
        raise ValueError("不安全的输出路径")
    return path


def preflight_output(db, page, opts):
    try:
        path = output_target(db, page, opts)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".probe") as f:
            Image.new("RGB", (2, 2)).save(f, format=opts["format"])
            f.flush()
    except (OSError, ValueError, KeyError) as exc:
        raise ValueError(f"输出预检失败，未提交新请求。请检查目录、权限和格式。{exc}") from None


def accept_external(db, page):
    latest = db.page(page["id"])
    if (
        latest["stage"] not in ("done", "review")
        or not page.get("output")
        or latest["output"] != page["output"]
    ):
        raise ValueError("当前成品已改变，请刷新后再核对。")
    path = longpath(page["output"])
    if path.resolve() == source_path(latest).resolve():
        raise ValueError("不能将原图作为外部成品。")
    size = latest["size"]
    if not size:
        size = read_picture(source_path(latest), latest["frame_index"]).image.size
    signature = file_signature(path)
    integrity.dimensions(path, size, verify=True)
    if signature != file_signature(path):
        raise ValueError("文件正被修改，请保存后再核对。")
    flags = [f for f in latest["flags"] if f != integrity.NOTICE]
    with db.conn:
        # Approval never updates the ownership checksum used by cleanup.
        db.run(
            "INSERT OR REPLACE INTO approved_output VALUES(?,?,?)",
            (latest["id"], latest["output"], signature),
        )
        db.run(
            "UPDATE page SET flags=?,stage=?,updated=unixepoch() WHERE id=?",
            (json.dumps(flags, ensure_ascii=False), "review" if flags else "done", latest["id"]),
        )


def export_image(db, page, opts, img, copy_from=None):
    path = output_target(db, page, opts)
    atomic_image(img, path, opts["format"], opts["quality"], False, copy_from)
    db.record_export(page["id"], path, file_signature(path))
    return str(path)


def _manifest(pages, source):
    return fingerprint(
        file_signature(source), [(p["frame_index"], p["id"], p.get("output_digest")) for p in pages]
    )


def _book_current(db, pages, source):
    """A partial PDF must not suppress another selection or the eventual full export."""
    target = {p["id"] for p in pages}
    candidates = {}
    manifest = _manifest(pages, source)
    for row in db.run(
        """SELECT e.path, e.page_id,e.digest,m.digest FROM page_export e JOIN page p ON p.id=e.page_id
           JOIN book_manifest m ON m.path=e.path
           WHERE p.pid=? AND e.path LIKE '%.pdf'""",
        (pages[0]["pid"],),
    ):
        candidates.setdefault((row[0], row[2], row[3]), set()).add(row[1])
    changed = False
    for (name, digest, version), owners in candidates.items():
        if owners != target or version != manifest:
            continue
        try:
            if file_signature(name) == digest:
                return True
            changed = True
        except OSError:
            continue
    if changed:
        raise ValueError("已有合成 PDF 经外部修改，已保留。可手动另存新 PDF。")
    return False


def export_book(db, page, opts, check, progress, *, selected=None, changed=True):
    from .pdf_io import export_pdf, ready

    rel = Path(page["source_rel"])
    pages = [p for p in db.pages(page["sid"], page["pid"]) if p["source_rel"] == page["source_rel"]]
    if [p["frame_index"] for p in pages] != list(range(page["frame_count"])):
        if selected is not None:
            raise ValueError("队列缺少原书页面，已保留单页成品。请重新导入完整 PDF 后合成。")
        return None
    if selected is not None:
        pages = [p for p in pages if p["id"] in selected]
    if not pages or not all(ready(p, verify=False) for p in pages):
        if selected is not None:
            raise ValueError("所选页有错误或成品缺失，请处理后再合成")
        return None
    if not changed and not all(map(ready, pages)):
        raise ValueError(integrity.NOTICE)
    if not changed and _book_current(db, pages, source_path(page)):
        return None
    partial = len(pages) < page["frame_count"]
    folder = output_folder(db, page, opts)
    suffix = "_选页汉化.pdf" if partial else "_汉化.pdf"
    path = noncolliding(longpath(folder / rel.with_name(rel.stem + suffix)))
    if not longpath(path, True).resolve().is_relative_to(longpath(folder, True).resolve()):
        raise ValueError("不安全的 PDF 输出路径")
    manifest = _manifest(pages, source_path(page))
    export_pdf(path, pages, check, progress, original=source_path(page) if partial else None)
    digest = file_signature(path)
    with db.conn:
        db.run("INSERT OR REPLACE INTO book_manifest VALUES(?,?)", (str(path), manifest))
        db.conn.executemany(
            "INSERT INTO page_export(page_id,path,digest) VALUES(?,?,?)",
            [(p["id"], str(path), digest) for p in pages],
        )
    return path


def ocr_warning(j, b):
    if b.get("ocr_issue"):
        message = f"第 {j} 框{b['ocr_issue']}，已保留原文"
    else:
        message = f"第 {j} 框多次识别结果不同，已采用置信度最高的完整读数，请核对"
    note = b.get("ocr_remote_error")
    return message + (f"（{note}）" if note else "")


def qa(blocks):
    issues = []
    if not blocks:
        issues.append("未检测到文字，原样输出")
    for j, b in enumerate(blocks, 1):
        if b.get("ocr_issue"):
            issues.append(ocr_warning(j, b))
            continue
        if b.get("ocr_method") == "置信度择优" and not b.get("skip"):
            issues.append(ocr_warning(j, b))
        if b.get("sound_flag"):
            issues.append(f"第 {j} 框" + b["sound_flag"])
        if b.get("sound_draw") == "keep":
            continue
        if b.get("skip"):
            if b.get("uncertain_rows"):
                issues.append(f"第 {j} 框有文字行未读全，已保留原文")
            elif b.get("reason") in ("识别存疑", "音效识别存疑"):
                issues.append(f"第 {j} 框识别不清，保留原文")
            continue
        if not b.get("dst", "").strip():
            issues.append(f"第 {j} 框缺少译文")
        elif b["dst"] == b["src"] or re.search("[ぁ-ゟァ-ヺ]|[a-zA-Z]{6,}", b["dst"]):
            issues.append(f"第 {j} 框可能残留原文")
        if b.get("score", 1) < 0.7:
            issues.append(f"第 {j} 框识别置信度低")
        if b.get("alignment_flag"):
            issues.append(f"第 {j} 框" + b["alignment_flag"])
        if b.get("retry_translation"):
            issues.append(f"第 {j} 框尚未完成重译，暂用上次译文")
    return issues


def report(db, sid, opts, selected=None):
    pages = db.pages(sid)
    records = [
        p
        for p in pages
        if (selected is None or p["id"] in selected) and (p["error"] or p["stage"] == "review")
    ]
    if not records:
        return
    folder = longpath(export_root(db, opts) / "检查报告")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".ccbuffet-output").touch()
    target = noncolliding(longpath(folder / f"空间{sid}_{time.strftime('%Y%m%d_%H%M%S')}.txt"))
    with target.open("x", encoding="utf-8-sig") as f:
        for p in records:
            f.write(
                f"{p['name']} / {p['rel']}  {p['error'] or '；'.join(json.loads(p['flags']))}\n"
            )
    return target


@dataclass
class Work:
    page: dict
    decision: Decision = field(default_factory=Decision)
    notice: str = ""
    kind: str = ""
    pixels: np.ndarray | None = None
    original: Image.Image | None = None
    mask: np.ndarray | None = None
    clean: np.ndarray | None = None
    planned: tuple | None = None
    layout_terms: tuple = ()
    issues: list = field(default_factory=list)
    result: str = ""
    error: str = ""

    @property
    def id(self):
        return self.page["id"]

    @property
    def pending(self):
        return (
            not self.result
            and not self.decision.keep
            and any(requested(self.page, b) for b in self.page["blocks"])
        )

    def save(self, db, **fields):
        db.update(self.id, error="", **fields)
        self.page.update(fields, error="")

    def load(self, opts):
        page = self.page
        source = source_path(page)
        picture = (
            read_picture(source, page["frame_index"], expected=page["frame_count"])
            if is_pdf(source)
            else read_picture(source, page.get("frame_index", 0))
        )
        self.notice = picture.notice
        self.kind = picture.kind
        rgb, alpha = picture.on_white()
        self.pixels = np.asarray(rgb)
        if alpha is not None and opts["format"] != "JPEG":
            self.original = picture.image.convert("RGBA")
        if page["frame_count"] > 1:
            if picture.kind not in ("TIFF", "PDF"):
                raise ValueError("源文件不再是多页 TIFF 或 PDF，请重新导入")
            return frame_signature(self.pixels, alpha)

    def release(self):
        self.mask = self.pixels = self.original = self.clean = None
        self.planned = None


class Pipeline:
    def __init__(
        self, home, resources, opts, control=None, signal=lambda *args: None, client=None, pool=None
    ):
        self.db = Store(home)
        self.opts = opts
        self.control = control or Control()
        self.check = self.control.check
        self.signal = signal
        self.resources = Path(resources)
        self.owns_pool = pool is None
        self.pool = pool or SessionPool()
        self.models = Models(
            self.resources / "models", opts["gpu"], self.log, self.check, self.pool, "ocr"
        )
        self.retoucher = Models(
            self.resources / "models", opts["gpu"], self.log, self.check, self.pool, "repair"
        )
        self.translator = Translator(
            self.db, opts, self.check, self.log, client, fonts=self.resources / "fonts"
        )
        self.local = threading.local()
        self.pos = self.total = 0
        self.fixed_blocks = 0
        self.emit_lock = threading.Lock()
        self.metrics = None
        self.feed = None
        self.selection_only = False
        self.pdf_files = []
        self.pdf_errors = []

    def log(self, msg):
        with self.emit_lock:
            self.signal(self.pos, self.total, getattr(self.local, "pid", 0), str(msg))

    def close(self):
        if self.owns_pool:
            self.pool.close()
        self.translator.close()
        self.db.close()

    def _cache_path(self, work, suffix):
        return self.db.home / "cache" / work.page["uid"] / f"{work.id}-{suffix}.png"

    def _reference(self, db, page):
        pid = page["pid"]
        if pid not in self.pack_stats:
            total = db.one("SELECT count(*) n FROM page WHERE pid=?", pid)["n"]
            self.pack_stats[pid] = (total, None)
        total, ref = self.pack_stats[pid]
        if self.feed is not None:
            # Don't misclassify the newest downloaded page as the back cover.
            total = self.feed.sizes.get(pid, total)
        if (
            ref is None
            and total >= 5
            and self.opts["protect_special"]
            and min(page["seq"], total - page["seq"] - 1) <= 1
        ):
            # Sample only the selected pack's selected pages, never adjacent directories.
            samples = []
            for seq in sorted({total // 3, total // 2, 2 * total // 3}):
                row = db.run("SELECT id FROM page WHERE pid=? AND seq=?", (pid, seq)).fetchone()
                if not row or row[0] not in self.selected:
                    continue
                self.check()
                other = db.page(row[0])
                try:
                    path = source_path(other)
                    from .pictures import FORMATS

                    if is_pdf(path):
                        from .pdf_io import render

                        samples.append(
                            palette(np.array(render(path, other["frame_index"], limit=160)))
                        )
                        continue

                    with Image.open(path, formats=tuple(FORMATS)) as im:
                        if other["frame_index"]:
                            im.seek(other["frame_index"])
                        if im.width * im.height > 18_000_000:
                            continue
                        im.draft("RGB", (160, 160))
                        im.thumbnail((160, 160))
                        samples.append(palette(np.array(im.convert("RGB"))))
                except (OSError, SyntaxError, ValueError, EOFError, Image.DecompressionBombError):
                    continue
            ref = float(np.median(samples)) if len(samples) >= 2 else 1.0
            self.pack_stats[pid] = (total, ref)
        return total, ref

    def _prepare(self, db, work, action):
        page = work.page
        opts = self.opts
        force_scan = action in ("rescan", "rebuild")
        pid = work.id
        self.local.pid = pid
        self.check()
        self.log("读取 " + page["rel"])
        check_order = (
            action == "fix"
            and opts.get("_fix_order", False)
            and pending_boxes.owned_output(db, page)
        )
        if action == "fix" and not pending_boxes.eligible(page, check_order=check_order):
            work.result = "skip"
            self.log("没有可局部修复的待检查文字框")
            return
        with self.metrics.track(pid, "read"):
            source = source_path(page)
            old_signature = page["signature"]
            legacy = (
                page["frame_count"] > 1
                and bool(old_signature)
                and not old_signature.startswith(FRAME_PREFIX)
            )
            if page["frame_count"] > 1:
                digest = work.load(opts)
                # A legacy hash can only be upgraded while the source file still matches.
                if legacy and file_signature(source) == old_signature:
                    db.update(pid, signature=digest)
                    page["signature"] = digest
            else:
                digest = file_signature(source)
            same = digest == page["signature"]
            if (
                same
                and action == "auto"
                and page["stage"] in ("done", "review")
                and page["output"]
                and not page.get("output_digest")
                and integrity.matches(page)
            ):
                # Pre-checksum libraries have no historic bytes to compare.
                # Baseline the first valid file without taking ownership of it.
                page["output_digest"] = file_signature(page["output"])
                with db.conn:
                    db.run(
                        "INSERT OR IGNORE INTO approved_output VALUES(?,?,?)",
                        (pid, page["output"], page["output_digest"]),
                    )
            if (
                same
                and action == "auto"
                and page["stage"] in ("done", "review")
                and page["output"]
                and Path(page["output"]).is_file()
                and not integrity.matches(page)
            ):
                work.result = "review"
                work.save(
                    db,
                    stage="review",
                    flags=list(dict.fromkeys([*page["flags"], integrity.NOTICE])),
                )
                self.log(integrity.NOTICE)
                return
            if (
                same
                and action == "auto"
                and integrity.NOTICE in page["flags"]
                and page.get("output")
                and Path(page["output"]).is_file()
            ):
                flags = [f for f in page["flags"] if f != integrity.NOTICE]
                work.save(db, stage="review" if flags else "done", flags=flags)
            if (
                not same
                and old_signature
                and not force_scan
                and (
                    has_edits(page)
                    or (legacy and (page["blocks"] or page["summary"]))
                    or (
                        action in ("translate", "redo")
                        and any(b.get("dst") for b in page["blocks"])
                    )
                )
            ):
                raise ValueError(
                    "原图有变动，已保留原有校对和译文。请恢复原图，或确认后重新识别当前页。"
                )
            if (
                same
                and action == "auto"
                and not page["error"]
                and page["stage"] in ("done", "review")
                and Path(page["output"]).is_file()
                and not any(
                    b.get("retry_translation") and not b.get("skip") for b in page["blocks"]
                )
            ):
                work.result = "skip"
                return
            if same and action == "ocr" and page["stage"] != "new" and page["role"]:
                work.result = "skip"
                return
            if action in ("render", "fix") and not same:
                raise ValueError("原图发生变化或尚未识别，请先重新识别")
            if action == "fix":
                if not integrity.matches(page):
                    raise ValueError("成品缺失、尺寸不符或经外部修改，已保留原页。请先核对成品。")
                page["_fix_digest"] = page["output_digest"] or file_signature(page["output"])
                st = source.stat()
                page["_fix_source"] = (st.st_size, st.st_mtime_ns)
                integrity.dimensions(page["output"], page["size"], verify=True)
            elif action not in ("ocr", "rescan"):
                preflight_output(db, page, opts)
            if work.pixels is None:
                work.load(opts)
        h, w = work.pixels.shape[:2]
        if action == "fix":
            with self.metrics.track(pid, "ocr"):
                if not pending_boxes.prepare(
                    work.pixels,
                    page,
                    self.models,
                    dict(opts, _fix_order=check_order),
                    db.reading(page["pid"]),
                ):
                    work.result = "skip"
                    self.log("局部复核未能确认原文，保留原页，未提交翻译")
                    return
                preflight_output(db, page, dict(opts, format="PNG"))
                work.issues.extend(page["_fix_flags"])
                self.log(
                    f"局部修复 · {len(page['_fix_ids'])} 框 · 待补译 {sum(requested(page, b) for b in page['blocks'])} 条"
                )
                if h * w > 5_000_000:
                    work.release()
            return
        auto = page["mode"] == "auto" and opts["protect_special"]
        edited = same and not force_scan and has_edits(page)
        named = named_cover(page["rel"]) if page["frame_count"] == 1 and auto and not edited else ""
        bypass = page["mode"] == "keep" or bool(named)
        rescan = (
            not same
            or force_scan
            or page["stage"] == "new"
            or (page["scan"] == "bypass" and not bypass)
        )
        if rescan and action == "render" and not bypass:
            raise ValueError("本页没有可重排的识别结果，请先执行本地识别")
        if (
            same
            and action in ("translate", "redo", "rebuild")
            and any(b.get("dst") for b in page["blocks"])
            and not (
                page["has_pending"]
                or (
                    page["has_previous"] and any(b.get("retry_translation") for b in page["blocks"])
                )
            )
        ):
            identify(page)
            page["_baseline"] = snapshot(page)
        features = {}
        mode = opts.get("ocr_mode", "smart") if opts["detail"] else "fast"
        book_order = db.reading(page["pid"])
        tag = fingerprint("recognition-v10", opts["source"], mode, opts["sfx"])
        if rescan:
            with self.metrics.track(pid, "ocr"):
                if bypass:
                    blocks = []
                    tag = "bypass"
                elif (
                    np.ptp(work.pixels[::48, ::48], axis=(0, 1)).max() <= 2
                    and np.ptp(work.pixels, axis=(0, 1)).max() <= 2
                ):
                    blocks = []
                else:
                    self.log("检测文字区域")
                    blocks, work.mask = scan(
                        work.pixels,
                        self.models,
                        opts["source"],
                        opts["sfx"],
                        mode != "fast",
                        features=features,
                        ocr_mode=mode,
                        book_order=book_order,
                    )
                page.update(
                    blocks=blocks,
                    signature=digest,
                    summary="",
                    size=[w, h],
                    clean="",
                    scan=tag,
                    model="",
                    output="",
                    stage="ocr",
                )
        blocks = page["blocks"]
        with self.metrics.track(pid, "classify"):
            if not rescan and blocks:
                if (
                    not edited
                    and action in ("translate", "auto", "ocr")
                    and not page["has_pending"]
                    and (action == "translate" or not any(b.get("dst") for b in blocks))
                ):
                    from .panels import order

                    blocks[:] = order(work.pixels, blocks, opts["source"], book_order)
                # Reflow an older cache safely. Manual block overrides remain authoritative.
                features = measure(work.pixels, blocks)
                protect_artwork(work.pixels, blocks)
            if page["mode"] == "keep":
                decision = Decision("手动保留", True, False, "已指定保留整页")
            elif named:
                decision = Decision(named, True, False, "文件名标明" + named)
            elif not blocks:
                if not features:
                    features = measure(work.pixels, blocks)
                # A completely unrecognized legacy page remains reviewable after a reflow.
                if not rescan and not page["role"]:
                    decision = Decision("未检测到文字", True, True, "请确认原图是否有台词")
                else:
                    decision = classify(page, blocks, features, 1)
                    if not decision.keep:
                        decision = Decision("未检测到文字", True, True, "请确认原图是否有台词")
            elif edited:
                decision = Decision("已校对")
            else:
                if not rescan or not features:
                    if not features:
                        features = measure(work.pixels, blocks)
                    # Reflowing a legacy page must never create new text to translate.
                    previously_skipped = [b for b in blocks if b.get("skip") and not b.get("dst")]
                    skipped_reasons = [b.get("reason", "") for b in previously_skipped]
                    route_blocks(blocks, opts["sfx"])
                    if action == "render" and page["mode"] == "auto":
                        for b, reason in zip(previously_skipped, skipped_reasons):
                            b.update(skip=True, reason=reason)
                if auto:
                    total, reference = self._reference(db, page)
                    decision = classify(page, blocks, features, total, reference)
                else:
                    decision = Decision()
            work.decision = decision
            if blocks:
                if not decision.keep:
                    bind_balloons(work.pixels, blocks, source_only=True)
                    for b in blocks:
                        b.pop("capacity", None)
                        if b.get("balloon") or b.get("balloon_parts"):
                            b["capacity"] = lettering.capacity(b, opts)
                        if b.get("dst") and not b.get("alignment_flag"):
                            reason = alignment.check(b)
                            if reason:
                                b["alignment_flag"] = reason
                identify(page)
            if decision.review:
                work.issues.append(decision.why)
            if action in ("ocr", "rescan") or decision.keep:
                work.issues.extend(
                    ocr_warning(i, b) for i, b in enumerate(blocks, 1)
                    if b.get("ocr_issue") or (b.get("ocr_method") == "置信度择优" and not b.get("skip"))
                )
            if work.notice:
                work.issues.append(work.notice)
            self.metrics.info(
                pid,
                role=decision.role,
                protected=decision.keep,
                blocks=len(blocks),
                shaped=sum(bool(b.get("balloon") or b.get("balloon_parts")) for b in blocks),
            )
            if decision.role != "正文":
                self.log(
                    f"{page['rel']} · {decision.role}" + (" · 保留原图" if decision.keep else "")
                )
        targets = []
        if action in ("translate", "redo"):
            if not decision.keep:
                for b in blocks:
                    if opts.get("keep_manual") and b.get("dst") and alignment.manual_translation(b):
                        b.pop("retry_translation", None)
                    elif not b["skip"] and b["src"].strip():
                        targets.append(b)
            if (
                not targets
                and not rescan
                and page["stage"] in ("done", "review")
                and not page["error"]
                and Path(page["output"]).is_file()
            ):
                work.result = "skip"
                return
        if rescan:
            if work.mask is not None and blocks:
                atomic_image(Image.fromarray(work.mask), self._cache_path(work, "mask"))
            db.update(
                pid,
                decision=decision,
                edited=False,
                reset_revision=True,
                baseline=page.pop("_baseline", None),
                stage="ocr",
                size=[w, h],
                blocks=blocks,
                signature=digest,
                summary="",
                clean="",
                output="",
                flags=work.issues,
                model="",
                scan=tag,
                error="",
            )
        else:
            db.update(
                pid,
                decision=decision,
                blocks=blocks,
                **({"flags": work.issues, "error": ""} if action in ("ocr", "rescan") else {}),
            )
        if action in ("ocr", "rescan"):
            work.result = "ocr"
            return
        page["_blanks_only"] = action in ("render", "fill")
        if targets:
            for b in targets:
                b["retry_translation"] = True
            page["summary"] = ""
        elif page["has_pending"] and work.pending and not page["_blanks_only"]:
            # The first paid attempt failed before saving any new lines.
            page["summary"] = ""
        if work.pending and action == "render":
            raise ValueError("请补齐译文，或设置保留原文")
        # Bound the lookahead. Large pages are reopened in the render lane only.
        if h * w > 5_000_000:
            work.release()

    def _scan_task(self, pid, action):
        with closing(Store(self.db.home, initialize=False)) as db:
            work = Work(db.page(pid))
            try:
                self._prepare(db, work, action)
            except (Blocked, Cancelled):
                raise
            except Exception as exc:
                work.result = "error"
                work.error = str(exc)[:320] or type(exc).__name__
            if work.result:
                work.release()
            return work

    def _translate(self, works):
        pages = [w.page for w in works]
        if self.selection_only:
            for page in pages:
                page["_selected"] = self.selected
                page["_prior"] = tuple(self.prior)
        self.local.pid = works[0].id
        self.check()
        self.metrics.info(works[0].id, batch=[w.id for w in works])

        def save(page):
            if "_fix_ids" in page:
                page["_fix_profile"] = profile_label(self.opts)
                return
            complete = not any(needs_translation(b) for b in page["blocks"])
            # A fresh translation still needs new lettering, but can reuse the
            # erased background when the repair stage verifies its geometry tag.
            clean = page["clean"] if self.opts["clean_cache"] else ""
            self.db.update(
                page["id"],
                error="",
                stage="translated" if complete else "ocr",
                blocks=page["blocks"],
                summary=page["summary"],
                clean=clean,
                output="" if complete else page.get("output", ""),
                model=self.translator.p["model"] if self.opts["engine"] != "gas" else "LanguageApp",
                translation_profile=profile_label(self.opts)
                + (" · 参数与术语 " + page["_edition"] if page.get("_edition") else ""),
            )
            page["clean"] = clean

        with self.metrics.track(works[0].id, "translate"):
            # Persist outstanding work before the first paid request. Until an
            # individual response succeeds, the last translation remains readable.
            for page in pages:
                if (
                    any(b.get("retry_translation") for b in page["blocks"])
                    and not page["_blanks_only"]
                ):
                    self.db.update(
                        page["id"],
                        blocks=page["blocks"],
                        stage="ocr",
                        error="",
                        baseline=page.pop("_baseline", None),
                    )
            try:
                self.translator.translate_group(pages, save)
            except Blocked as exc:
                for job in works:
                    if job.pending:
                        self.db.update(job.id, error=str(exc)[:320])
                raise
            if any(w.pending for w in works):
                raise ValueError("仍有空译文，请检查对应原文或标记保留")

    def _visual_check(self, work):
        # Never dispatch from a look-ahead worker. Local OCR, manual proof,
        # retranslation and reflow must not make an implicit image request.
        page = work.page
        self.local.pid = work.id
        profile = ocr_remote.selected_profile(self.opts)
        if not profile:
            raise Blocked("视觉复核配置已变更，请在识别与排版中重新选择，或改用智能识别。")
        check_access(self.opts)
        if work.pixels is None:
            digest = work.load(self.opts)
            if page["frame_count"] == 1:
                digest = file_signature(source_path(page))
            if digest != page["signature"]:
                raise Blocked("复核前原图已发生变化，已停止提交。")
        blocks = page["blocks"]
        with self.metrics.track(work.id, "vision"):
            ocr_remote.verify(self, work, profile)
            route_blocks(blocks, self.opts["sfx"])
            bind_balloons(work.pixels, blocks, source_only=True)
            for b in blocks:
                if b.get("ocr_method") == "视觉复核" and (
                    b.get("balloon") or b.get("balloon_parts")
                ):
                    b["capacity"] = lettering.capacity(b, self.opts)
            identify(page)
            self.db.update(work.id, blocks=blocks)
        if work.pixels.size > 15_000_000:
            work.release()

    def _repair_task(self, work, action):
        pid = work.id
        self.local.pid = pid
        self.check()
        page = work.page
        opts = self.opts
        blocks = page.get("_fix_draw", page["blocks"])
        if work.pixels is None:
            with self.metrics.track(pid, "read"):
                digest = (
                    work.load(opts)
                    if page["frame_count"] > 1
                    else file_signature(source_path(page))
                )
                if digest != page["signature"]:
                    raise ValueError("处理期间原图发生变化，请重新处理")
                if work.pixels is None:
                    work.load(opts)
        if work.decision.keep:
            return work
        with self.metrics.track(pid, "repair"):
            self.log("擦除原文 · " + page["rel"])
            # Classifications from the translator are only available now. Apply
            # exactly the same placement policy on initial output and on reflow.
            for b in blocks:
                if b.get("kind") in ("标题", "拟声词"):
                    b.pop("print_lines", None)
                    b.pop("balloon", None)
                    b.pop("balloon_parts", None)
                    b.pop("capacity", None)
            sounds.plan(work.pixels, blocks, opts["sfx"])
            for b in blocks:
                if b.get("sound_draw"):
                    b.pop("print_lines", None)
                    b.pop("balloon", None)
                    b.pop("balloon_parts", None)
                    b.pop("capacity", None)
            maskpath = self._cache_path(work, "mask")
            cleanpath = self._cache_path(work, "clean")
            tag = fingerprint(
                "repair-v12",
                page["signature"],
                page["frame_index"],
                opts["repair"],
                [
                    (
                        b["box"],
                        b["lines"],
                        b["skip"],
                        b["vertical"],
                        bool(b["dst"]),
                        b.get("full_erase"),
                        b.get("sound_draw"),
                        b.get("manual_box"),
                        bool(b.get("manual_box") and not b.get("src", "").strip()),
                        b.get("balloon"),
                        b.get("balloon_parts"),
                        b.get("print_lines"),
                        b.get("slant_checked"),
                        b.get("angle") if b.get("slant_checked") else None,
                    )
                    for b in blocks
                ],
            )
            reusable = (
                page["clean"] == tag and cleanpath.is_file() and action not in ("redo", "fix")
            )

            def preflight(guards):
                nonlocal tag
                work.planned = lettering.plan(
                    (work.pixels.shape[1], work.pixels.shape[0]),
                    blocks,
                    self.resources / "fonts",
                    dict(opts, _layout_terms=work.layout_terms),
                    guards,
                )
                if guards or any(
                    b.get("render_error") or b.get("unpainted") or b.get("repair") == "避让标注"
                    for b in blocks
                ):
                    # These masks depend on the actual lettering. Rebuild from
                    # source after any edit rather than restoring rectangles.
                    tag = ""

            if reusable:
                preflight({})
            if reusable and tag:
                with Image.open(cleanpath) as img:
                    work.clean = np.asarray(img.convert("RGB"))
                work.issues.extend(
                    i for i in page["flags"] if "背景" in i or "笔画" in i or "保留区域" in i
                )
                self.metrics.info(pid, clean_cache=True)
            else:
                if work.mask is None and maskpath.is_file():
                    with Image.open(maskpath) as img:
                        if img.size == (work.pixels.shape[1], work.pixels.shape[0]):
                            work.mask = np.asarray(img)
                if work.mask is None:
                    work.mask = np.zeros(work.pixels.shape[:2], np.uint8)
                work.clean, issues = repair(
                    work.pixels,
                    blocks,
                    work.mask,
                    self.retoucher,
                    opts["repair"],
                    preflight=preflight,
                )
                work.issues.extend(issues)
                if action == "fix":
                    work.mask = None
                    return work
                if opts["clean_cache"] and tag:
                    atomic_image(Image.fromarray(work.clean), cleanpath)
                with closing(Store(self.db.home, initialize=False)) as db:
                    work.save(
                        db,
                        stage="clean",
                        clean=tag if opts["clean_cache"] else "",
                        blocks=blocks,
                        flags=work.issues,
                    )
                self.metrics.info(
                    pid,
                    lama_blocks=sum(b.get("repair") == "LaMa" for b in blocks),
                    lama_runs=len(
                        {b.get("repair_group") for b in blocks if b.get("repair") == "LaMa"}
                    ),
                )
            work.mask = None
        return work

    def _output_task(self, future):
        work = future.result()
        pid = work.id
        self.local.pid = pid
        self.check()
        opts = self.opts
        page = work.page
        blocks = page["blocks"]
        copy_from = None
        if work.decision.keep:
            out = work.original if work.original is not None else Image.fromarray(work.pixels)
            if work.kind == opts["format"] and page["frame_count"] == 1 and not work.notice:
                if file_signature(source_path(page)) != page["signature"]:
                    raise ValueError("原图已变化，请重新处理")
                copy_from = source_path(page)
        else:
            with self.metrics.track(pid, "compose"):
                self.log("匹配原作方向并排版 · " + page["rel"])
                out, more = lettering.compose(
                    work.clean,
                    page.get("_fix_draw", blocks),
                    self.resources / "fonts",
                    opts,
                    work.pixels,
                    planned=work.planned,
                )
                work.issues += more + qa(page.get("_fix_draw", blocks))
                if "_fix_ids" in page:
                    if not page.get("_fix_profile") and not any(
                        b.get("render_box") for b in page["_fix_draw"]
                    ):
                        self.log("该页仍没有可安全排入的区域，沿用原成品")
                        return "skip"
                    out = pending_boxes.overlay(
                        page["output"], work.pixels, out, pending_boxes.replacement_areas(page)
                    )
                elif work.original is not None:
                    from PIL import ImageChops

                    different = ImageChops.difference(out, Image.fromarray(work.pixels))
                    r, g, b = different.split()
                    changed = ImageChops.lighter(r, ImageChops.lighter(g, b)).point(
                        lambda x: 255 if x else 0
                    )
                    work.original.paste(out, (0, 0), changed)
                    out = work.original
        self.check()
        with (
            self.metrics.track(pid, "export"),
            closing(Store(self.db.home, initialize=False)) as db,
        ):
            if "_fix_ids" in page:
                st = source_path(page).stat()
                if (
                    snapshot(db.page(pid)) != page["_baseline"]
                    or (st.st_size, st.st_mtime_ns) != page["_fix_source"]
                    or file_signature(page["output"]) != page["_fix_digest"]
                ):
                    raise ValueError("修复期间页面或成品已变化，已取消写入")
                opts = dict(opts, format="PNG")
            path = export_image(db, page, opts, out, copy_from)
            stage = "review" if work.issues else "done"
            if "_fix_ids" in page:
                profile = page.get("_fix_profile")
                db.update(
                    pid,
                    stage=stage,
                    output=path,
                    flags=list(dict.fromkeys(work.issues)),
                    blocks=blocks,
                    clean="",
                    error="",
                    baseline=page["_baseline"],
                    translation_profile="局部修复 · " + profile
                    if profile
                    else page["translation_profile"],
                )
                receipts.acknowledge(db, page)
                self.metrics.output_saved()
                work.release()
                return stage
            work.save(
                db, stage=stage, output=path, flags=list(dict.fromkeys(work.issues)), blocks=blocks
            )
            self.metrics.output_saved()
            work.release()
        return stage

    def run(self, ids, action="auto", *, selection_only=False, feed=None):
        ids = list(dict.fromkeys(ids))
        self.selected = set(ids)
        self.selection_only = selection_only
        self.prior = deque(maxlen=self.opts.get("depth", 3))
        self.pos, self.total = 0, len(ids)
        self.pack_stats = {}
        self.metrics = Performance(action, self.translator)
        device = self.pool.device
        initial_gpu_calls = device.calls
        self.translator.no_cache = action in ("redo", "translate", "rebuild")
        self.translator.spent = 0
        self.translator.unpriced = False
        self.vision_failure = ""
        self.fixed_blocks = 0
        spaces = set()
        interrupted = set()
        books = {}
        self.pdf_errors = []
        self.pdf_files = []
        stats = dict(done=0, review=0, error=0, skip=0, ocr=0)
        complete = False
        # On memory-constrained devices keep the same ordered translation batches
        # and checkpoints, with only one full-resolution page in the local stages.
        policy = getattr(self.pool, "policy", None)
        level = policy.level if policy else (0 if self.opts.get("low_memory", False) else 2)
        if policy:
            self.log("性能模式 · " + policy.report()["effective"])
        self.feed = feed

        def finish(work, future=None):
            self.local.pid = work.id
            try:
                result = future.result() if future else work.result
            except (Blocked, Cancelled):
                raise
            except Exception as exc:
                work.error = str(exc)[:320] or type(exc).__name__
                result = "error"
            if result == "error":
                self.db.update(work.id, error=work.error)
                self.log("跳过异常页 · " + work.error)
            self.metrics.info(work.id, result=result)
            stats[result] += 1
            if action == "fix" and result in ("done", "review"):
                self.fixed_blocks += sum(
                    bool(b.get("render_box")) and not b.get("unpainted") and not b.get("skip")
                    for b in work.page["_fix_draw"]
                )
            if (
                result in ("done", "review", "skip")
                and (action != "fix" or result != "skip")
                and work.page.get("source_rel")
                and self.opts.get("pdf_auto", True)
                and is_pdf(source_path(work.page))
            ):
                key = work.page["pid"], work.page["source_rel"]
                if result != "skip" or key not in books:
                    books[key] = (work.page, result != "skip")
            with self.emit_lock:
                self.pos += 1
                self.signal(self.pos, self.total, work.id, "已处理 " + work.page["rel"])
            work.release()

        try:
            # Single readers per model family. Only the coordinator accesses translation memory.
            with (
                ThreadPoolExecutor(1, thread_name_prefix="ccbuffet-ocr") as scanner,
                ThreadPoolExecutor(1, thread_name_prefix="ccbuffet-repair") as fixer,
                ThreadPoolExecutor(1, thread_name_prefix="ccbuffet-layout") as writer,
            ):
                incoming = deque()
                outgoing = deque()
                group = []
                remaining = iter(ids)
                scanned = 0

                def prefetch(wait=False):
                    # Poll, never block the translation coordinator behind a slow
                    # download while there are scanned pages ready to translate.
                    while len(incoming) < (2 if level == 2 else 1):
                        pid = next(remaining, None)
                        if pid is None:
                            if feed is None:
                                break
                            pid = feed.pull(wait=wait and not incoming)
                            self.total = len(ids) + feed.total
                            if pid is None:
                                break
                            self.selected.add(pid)
                        incoming.append(scanner.submit(self._scan_task, pid, action))

                def fresh_pages(window):
                    marks = ",".join("?" for _ in window)
                    rows = self.db.rows(
                        f"SELECT id,pid,seq FROM page WHERE id IN ({marks}) AND stage='new' "
                        "AND blocks='[]' AND summary='' AND NOT EXISTS "
                        "(SELECT 1 FROM term_source WHERE page_id=page.id) AND NOT EXISTS "
                        "(SELECT 1 FROM page_revision WHERE page_id=page.id AND pending IS NOT NULL)",
                        *window,
                    )
                    return {row["id"]: row for row in rows}

                def cannot_join_next():
                    # Only overlap a fixed, authorized selection with a fresh scan.
                    # A live feed can still change the scope of the glossary. Revising
                    # an existing page can invalidate its terms or prior responses.
                    if (not level or not incoming or feed is not None or action != "auto"
                            or self.opts.get("ocr_mode") == "vision"):
                        return False
                    if incoming[0].done():
                        return False
                    # Waiting for the next scan can start a replacement prefetch
                    # before the coordinator builds the request. Check the whole
                    # window (at most two scans plus the replacement), including
                    # any revision capable of changing context during that time.
                    window = ids[scanned:scanned + 3]
                    fresh = fresh_pages(window)
                    if len(fresh) != len(window):
                        return False
                    following = fresh[window[0]]
                    last = group[-1].page
                    if (following["pid"] != last["pid"]
                            or following["seq"] != last["seq"] + 1):
                        return True
                    return not groupable(
                        [job.page for job in group], self.opts,
                        self.translator.batch_limit, reserve_next=True,
                    )

                def during_translation():
                    # A fixed, fresh run may spend several page times waiting for the
                    # current batch. Let the one local scanner work up to the next
                    # batch boundary. Do not advance a live feed, paid calls or context.
                    count = min(len(group), 3)
                    if (
                        not policy or not level or count <= len(incoming) or not incoming
                        or not policy.level
                        or feed is not None or action != "auto" or incoming[0].done()
                        or self.opts["engine"] != "ai" or not self.opts["context"]
                        or self.opts.get("ocr_mode") == "vision"
                    ):
                        return []
                    window = ids[scanned:scanned + count]
                    if len(window) <= len(incoming):
                        return []
                    last = group[-1].page
                    fresh = fresh_pages(window)
                    if any(
                        pid not in fresh or fresh[pid]["pid"] != last["pid"]
                        or fresh[pid]["seq"] != last["seq"] + offset
                        for offset, pid in enumerate(window, 1)
                    ):
                        return []

                    def scan_and_release(pid):
                        # The preceding model may have fallen back to serial mode
                        # while the network call was in progress. Yield this slot
                        # back to the coordinator without opening another image.
                        if not policy.level:
                            return None
                        self.metrics.info(pid, ahead=True)
                        item = self._scan_task(pid, action)
                        # _prepare already stored the OCR result and lossless mask.
                        # Reuse the normal low-memory path, including source validation.
                        item.release()
                        return item

                    return [scanner.submit(scan_and_release, pid) for pid in window[len(incoming):]]

                def translate_pending():
                    extra = during_translation()
                    try:
                        self._translate(group)
                    finally:
                        # With a single scanner, started jobs form a prefix. Remove
                        # only unstarted jobs from the tail on a fast reply or stop.
                        while extra and extra[-1].cancel():
                            extra.pop()
                        for future in extra:
                            next(remaining)
                            incoming.append(future)

                def flush():
                    if not group:
                        return
                    self.check()
                    if group[0].pending and group[0].page["sid"] in interrupted:
                        for job in group:
                            job.result = "error"
                            job.error = "本空间有请求结果未知，已暂停后续翻译。请在设置中的「用量与任务记录」核对。"
                    if group[0].pending:
                        try:
                            check_access(self.opts)
                        except ValueError as exc:
                            # A configuration error must not truncate the user's
                            # pending source import when a translation is requested.
                            raise Blocked(str(exc)) from exc
                        try:
                            translate_pending()
                        except UncertainDelivery as exc:
                            sid = group[0].page["sid"]
                            queued = ",".join(str(int(i)) for i in ids)
                            independent = self.db.rows(
                                "SELECT 1 FROM page p JOIN pack k ON k.id=p.pid WHERE p.id IN ("
                                + queued
                                + ") AND k.sid!=? LIMIT 1",
                                sid,
                            )
                            if not independent or self.opts["budget"]:
                                raise
                            interrupted.add(sid)
                            for job in group:
                                job.error = str(exc)
                                job.result = "error"
                            self.log("已暂停本空间的翻译，继续处理其他空间。")
                        except (Blocked, Cancelled):
                            raise
                        except Exception as exc:
                            for job in group:
                                job.error = str(exc)[:320] or type(exc).__name__
                                job.result = "error"
                    for job in group:
                        # Download order can differ from the order in which the
                        # user originally imported packs. Never use a page which
                        # was merely prefetched as context for an earlier chapter.
                        if (self.selection_only and job.result in ("", "skip")
                                and not job.decision.keep and not job.page.get("preserve")
                                and (job.page.get("summary") or job.page.get("blocks"))):
                            self.prior.append(job.id)
                        if len(outgoing) >= (2 if level == 2 else 1):
                            finish(*outgoing.popleft())
                        if job.result:
                            outgoing.append((job, None))
                        else:
                            if not job.decision.keep:
                                translated = "\n".join(
                                    b.get("dst", "")
                                    for b in job.page["blocks"]
                                    if not b.get("skip")
                                )
                                if translated:
                                    words = self.db.active_terms(
                                        job.page["sid"],
                                        self.selected if self.selection_only else None,
                                    )
                                    job.layout_terms = tuple(
                                        dict.fromkeys(
                                            t["dst"]
                                            for t in words
                                            if 2 <= len(t["dst"]) <= 80 and t["dst"] in translated
                                        )
                                    )
                            repaired = fixer.submit(self._repair_task, job, action)
                            outgoing.append((job, writer.submit(self._output_task, repaired)))
                        if level == 0:
                            finish(*outgoing.popleft())
                    group.clear()

                try:
                    prefetch(wait=True)
                    while incoming or (feed is not None and not feed.done):
                        self.check()
                        if not incoming:
                            flush()
                            while outgoing:
                                finish(*outgoing.popleft())
                            prefetch(wait=True)
                            if not incoming:
                                break
                        work = incoming.popleft().result()
                        if work is None:
                            # Only fixed selections can defer a speculative slot.
                            # No worker has opened this page or written its OCR.
                            self.check()
                            work = scanner.submit(self._scan_task, ids[scanned], action).result()
                        scanned += 1
                        if policy:
                            size = work.page.get("size") or [0, 0]
                            duration = self.metrics.pages.get(work.id, {}).get("ocr", 0.0)
                            if self.pool.adjust(size[0] * size[1], duration):
                                self.log("性能模式 · " + policy.report()["effective"])
                            level = policy.level
                            if level == 0:
                                while outgoing:
                                    finish(*outgoing.popleft())
                                for queued in group:
                                    queued.release()
                        spaces.add(work.page["sid"])
                        if (
                            not work.result
                            and not work.decision.keep
                            and action in ("auto", "rebuild")
                            and self.opts.get("ocr_mode") == "vision"
                            and any(ocr_remote.eligible(b) for b in work.page["blocks"])
                        ):
                            flush()
                            if work.page["sid"] not in interrupted:
                                self._visual_check(work)
                        if level:
                            prefetch()
                        elif work.pending and self.opts.get("page_batch", 1) > 1:
                            work.release()
                        if group and (
                            not work.pending
                            or not groupable(
                                [j.page for j in group] + [work.page],
                                self.opts,
                                self.translator.batch_limit,
                            )
                        ):
                            flush()
                        group.append(work)
                        if (
                            not work.pending
                            or self.opts["engine"] != "ai"
                            or not self.opts["context"]
                            or len(group) >= min(3, self.opts.get("page_batch", 1))
                            or cannot_join_next()
                        ):
                            flush()
                        while outgoing and (outgoing[0][1] is None or outgoing[0][1].done()):
                            finish(*outgoing.popleft())
                        if not level:
                            prefetch()
                    flush()
                    while outgoing:
                        finish(*outgoing.popleft())
                finally:
                    for future in incoming:
                        future.cancel()
            if action not in ("ocr", "rescan"):
                for page, changed in books.values():
                    self.check()
                    try:
                        book = export_book(
                            self.db,
                            page,
                            self.opts,
                            self.check,
                            self.signal,
                            selected=self.selected if selection_only else None,
                            changed=changed,
                        )
                        if book:
                            self.pdf_files.append(book)
                            self.log("已合成 PDF · " + str(book))
                    except Cancelled:
                        raise
                    except Exception as exc:
                        self.pdf_errors.append(f"{page['source_rel']} · {exc}")
                        self.log("合成 PDF 失败 · " + self.pdf_errors[-1])
                for sid in (
                    spaces
                    if action != "fix" or stats["done"] or stats["review"] or stats["error"]
                    else ()
                ):
                    try:
                        location = report(
                            self.db, sid, self.opts, self.selected if selection_only else None
                        )
                    except OSError:
                        self.log("无法写入检查报告，请检查输出目录权限。")
                        continue
                    if location:
                        self.log("检查报告 · " + str(location))
            complete = True
            return stats
        finally:
            self.local.pid = 0
            self.log(
                self.metrics.finish(
                    self.db.home,
                    complete,
                    {"calls": device.calls - initial_gpu_calls, "fallback": device.failure},
                    mobile=policy.report() if policy else None,
                )
            )

    def process(self, page, action):
        """Single-page compatibility entry for scripts."""
        counts = self.run([page["id"]], action)
        if counts["error"]:
            raise ValueError(self.db.page(page["id"])["error"])
        return next(name for name, n in counts.items() if n)

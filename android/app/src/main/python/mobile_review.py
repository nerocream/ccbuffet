"""UI operations for the mobile edition of the shared OCR and proofreading workflow."""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image

from ink import integrity, pending_boxes
from ink.pictures import MAX_PIXELS
from ink.pipeline import accept_external, atomic_image, output_target
from ink.store import fingerprint, snapshot
from ink.translate import profile_label


def require_pack(db, data):
    pack = db.run(
        """SELECT p.uid FROM pack p JOIN space s ON p.sid=s.id
           WHERE p.id=? AND p.sid=? AND s.archived=0 AND s.merged IS NULL
           AND p.id NOT IN (SELECT pid FROM park_stage)""",
        (data["pid"], data["sid"]),
    ).fetchone()
    if not pack or pack[0] != data.get("uid"):
        raise ValueError("图片包已经变动，请重新打开作品。")


def fix_plan(db, data, opts):
    """Only the immutable page snapshot and exact processing options authorize the final selection."""
    sid = data["sid"]
    requested = data.get("ids")
    if not requested or any(type(i) is not int for i in requested):
        raise ValueError("请选择需要修复的页面。")
    selected = set(requested)
    if db.space(sid)["archived"]:
        raise ValueError("请先恢复已归档的空间。")
    regular, ordered, revisions = [], [], []
    read = layout = order = 0
    for row in db.pages(sid):
        if row["id"] not in selected:
            continue
        selected.remove(row["id"])
        if row["stage"] not in ("done", "review") or not row["output"]:
            continue
        page = db.page(row["id"])
        if not pending_boxes.eligible(page, check_order=True):
            continue
        problems = [pending_boxes.problem(b, check_order=True) for b in page["blocks"]]
        check = problems.count("order") if pending_boxes.owned_output(db, page) else 0
        if "read" in problems or "layout" in problems:
            regular.append(row["id"])
        elif not check:
            continue
        read += problems.count("read")
        layout += problems.count("layout")
        order += check
        ordered.append(row["id"])
        revisions.append(fingerprint(page["uid"], page["id"], snapshot(page),
                                     page["output_digest"], db.reading(page["pid"])))
    if selected:
        raise ValueError("处理范围已变化，请重新选择页面。")
    if not ordered:
        raise ValueError("选中页没有可局部修复的文字框。仅检查已有成品，保留人工校对、主动保留和受保护内容。")
    return dict(sid=sid, ids=requested, ordinary=regular, withOrder=ordered, read=read,
                layout=layout, order=order, profile=profile_label(opts),
                revision=fingerprint("android-fix-v1", sid, requested, revisions, opts))


def confirmed_fix(db, data, opts):
    plan = fix_plan(db, data, opts)
    order = data.get("checkOrder") is True
    if data.get("revision") != plan["revision"] or (order and not plan["order"]):
        raise ValueError("待修复范围或配置已变化，请再次确认。")
    ids = plan["withOrder"] if order else plan["ordinary"]
    if not ids:
        raise ValueError("本次只有行序疑点，请先确认是否复核并重译。")
    # Fix must never enter the optional online OCR path, even in high accuracy mode.
    return ids, dict(opts, _fix_order=order, ocr_mode="smart", ocr_profile="")


def output_state(db, data):
    require_pack(db, data)
    page = db.page(data["id"])
    if (page["pid"] != data["pid"] or page["stage"] not in ("done", "review")
            or page["has_pending"] or not page["output"]):
        raise ValueError("此页没有可用成品，请先完成处理。")
    path = Path(page["output"])
    if not path.is_file() or path.resolve() != path or not path.is_relative_to(db.home / "汉化成品"):
        raise ValueError("当前成品文件已丢失或移动，请用已有译文重排。")
    checksum = integrity.signature(path)
    modified = bool(page["output_digest"] and page["output_digest"] != checksum)
    return page, dict(revision=fingerprint(snapshot(page), page["uid"], checksum),
                      modified=modified, legacy=not page["output_digest"])


def approve_output(db, data):
    page, info = output_state(db, data)
    if info["revision"] != data.get("revision"):
        raise ValueError("成品已变化，请重新检查。")
    accept_external(db, page)
    return {}


def import_edition(db, data, cache):
    """Keep a private copy of one selected SAF image, never claim it as app-generated."""
    page, state = output_state(db, data)
    if state["revision"] != data.get("revision"):
        raise ValueError("页面或成品已变化，请重新选择。")
    if state["modified"] or integrity.NOTICE in page["flags"]:
        raise ValueError("工作库中的原成品已改变，请先核对并确认沿用。")
    name = data["temp"]
    if not isinstance(name, str) or not re.fullmatch(r"cc-edit-[0-9]{1,24}\.part", name):
        raise ValueError("无效的临时文件。")
    source = cache / name
    if source.resolve() != source or not source.is_file() or source.stat().st_nlink != 1:
        raise ValueError("请重新选择修订图。")
    original = Path(page["output"])
    old_digest = page["output_digest"] or integrity.signature(original)
    size = page["size"]
    if not size:
        raise ValueError("请先重排，以确定原页尺寸。")
    if state["legacy"]:
        integrity.dimensions(original, size, verify=True)
    digest = integrity.signature(source)
    if digest == old_digest:
        raise ValueError("所选图片与当前成品完全相同。")
    try:
        with Image.open(source, formats=("PNG", "JPEG", "WEBP")) as image:
            kind = image.format
            if image.width * image.height > MAX_PIXELS or tuple(size) != image.size:
                raise ValueError(f"请选取与原页尺寸相同的修订图（{size[0]} × {size[1]}）。")
            if getattr(image, "n_frames", 1) != 1 or image.getexif().get(274, 1) != 1:
                raise ValueError("请先将修订图按实际方向保存为单帧图片。")

            dest = output_target(db, page, dict(format=kind, output=""))
            if dest.resolve() != dest or not dest.is_relative_to(db.home / "汉化成品"):
                raise ValueError("成品目录无效。")
            # The source is open only for metadata. atomic_image fully decodes the finished
            # private copy exactly once before publication, including for a truncated PNG.
            atomic_image(image, dest, replace=False, copy_from=source)
    except (SyntaxError, Image.DecompressionBombError):
        raise ValueError("无法读取修订图，请选择有效的 PNG、JPEG 或 WebP。") from None
    except OSError:
        raise ValueError("无法保存修订图，请检查图片格式和可用存储空间。") from None

    try:
        if integrity.signature(dest) != digest or output_state(db, data)[1] != state:
            raise ValueError("核对时文件已更改，请重新选择。")
        with db.conn:
            if state["legacy"]:
                db.run("INSERT INTO approved_output VALUES(?,?,?)",
                       (page["id"], str(original), old_digest))
            db.run("INSERT INTO approved_output VALUES(?,?,?)", (page["id"], str(dest), digest))
            db.update(page["id"], baseline=snapshot(page), translation_profile="外部编辑",
                      output=str(dest), error="", clean="")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return {}


def request_log(db):
    # Diagnostics carry only numeric source coordinates. The UI already has library
    # labels and can resolve them without writing titles or paths to a report.
    attempts = db.rows(
        """SELECT a.id,a.sid,a.stamp,a.task,a.model,a.state,a.status,a.elapsed,a.waiting,
                  a.request_id,a.tin,a.tout,a.reasoning,a.visible,a.finish,a.cost
           FROM api_attempt a
           WHERE a.state IN ('sending','unknown') OR a.id IN
              (SELECT id FROM api_attempt ORDER BY id DESC LIMIT 200)
           ORDER BY a.state IN ('sending','unknown') DESC,a.id DESC"""
    )
    by_id = {}
    for row in attempts:
        row["parts"] = by_id[row["id"]] = []
    ids = list(by_id)
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        slots = ",".join("?" for _ in chunk)
        for link in db.rows(
            f"""SELECT a.attempt,p.id AS page,p.pid,a.position,k.seq AS packNo,p.seq+1 AS number
                FROM api_part a JOIN page p ON a.page=p.id JOIN pack k ON k.id=p.pid
                WHERE a.attempt IN ({slots}) ORDER BY a.attempt,a.part""", *chunk,
        ):
            by_id[link.pop("attempt")].append(link)
    return attempts

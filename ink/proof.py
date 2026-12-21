"""Shared edits for the desktop dialog and the Android touch editor."""

import re
from collections import Counter

from .binding import identify
from .store import snapshot


def new_block(box):
    return dict(
        src="",
        dst="",
        box=box,
        lines=[box],
        skip=False,
        vertical=box[3] - box[1] > box[2] - box[0],
        manual_box=True,
        angle=0,
        lang="auto",
        score=1.0,
        ctd=False,
    )


def move_box(block, box):
    block.update(box=box, lines=[box], manual_box=True)
    for key in (
        "balloon",
        "balloon_parts",
        "source_style",
        "print_lines",
        "capacity",
        "layout",
        "render_box",
        "render_px",
        "render_lines",
        "render_parts",
        "render_gap",
        "render_tracking",
        "render_error",
        "render_overflow",
        "render_reflow",
        "render_contrast",
        "repair_box",
        "line_height",
        "slant_checked",
        "stack_parent",
        "artwork",
        "ocr_lines",
        "ocr_evidence",
        "ocr_suggestions",
    ):
        block.pop(key, None)


def edit_block(b, *, src, dst, skip, vertical, font_px, full_erase, color, angle):
    src, dst, color = src.strip(), dst.strip(), color.strip()
    if b.get("ocr_issue") and (not skip or src != b["src"]):
        from .ocr_review import apply_geometry

        apply_geometry(b)
        b.pop("ocr_issue", None)
        b.pop("ocr_remote_error", None)
        b.pop("uncertain_rows", None)
        b["ocr_method"] = "手动校对"
        b["reason"] = ""
    elif src != b["src"] and b.get("ocr_candidates"):
        b["ocr_method"] = "手动校对"
    if dst != b["dst"]:
        b.pop("alignment_flag", None)
        b["manual_dst"] = bool(dst)
    elif src != b["src"] and dst:
        b["alignment_flag"] = "原文已修改，请核对已有译文"
    if dst != b["dst"] or src != b["src"] or skip:
        b.pop("retry_translation", None)
    if (
        src != b["src"]
        or dst != b["dst"]
        or skip != b["skip"]
        or vertical != b["vertical"]
        or font_px != b.get("font_px", 0)
        or color != b.get("color", "")
        or angle != round(b.get("angle", 0))
    ):
        b.setdefault("manual_dst", bool(b.get("manual") and dst))
        b["manual"] = True
        if vertical != b["vertical"] or angle != round(b.get("angle", 0)):
            b.pop("slant_checked", None)
            b.pop("stack_parent", None)
        for key in ("sound_draw", "sound_flag", "render_error", "render_overflow", "capacity", "artwork"):
            b.pop(key, None)
    b.update(
        src=src,
        dst=dst,
        skip=skip,
        vertical=vertical,
        font_px=font_px,
        full_erase=full_erase,
        color=color,
        angle=b["angle"] if b.get("slant_checked") else angle,
    )
    if skip and not b.get("reason"):
        b["reason"] = "手动保留"
    elif not skip:
        b["reason"] = ""


def compare_lines(page, old):
    """Pair by stable block identity, never by row order or repeated dialogue."""
    counts = [Counter(b.get("block_id") for b in p["blocks"]) for p in (page, old)]
    previous = {
        key: b
        for b in old["blocks"]
        if (key := b.get("block_id")) and all(c[key] == 1 for c in counts)
    }
    matched = set()
    for block in page["blocks"]:
        key = block.get("block_id")
        before = previous.get(key) if key not in matched else None
        if before:
            matched.add(key)
        changed = not before or any(block.get(k) != before.get(k) for k in ("src", "dst", "skip"))
        eligible = bool(
            changed
            and before
            and before["src"] == block["src"]
            and before["dst"].strip()
            and not (block["skip"] or before["skip"])
        )
        yield before, block, changed, eligible
    for block in old["blocks"]:
        if not block.get("block_id") or block.get("block_id") not in matched:
            yield block, None, True, False


def adopt_lines(db, page, old, keys):
    if not keys or old != db.previous(page) or snapshot(page) != snapshot(db.page(page["id"])):
        raise ValueError("页面或所选译文已改变，请重新打开对比窗口。")
    matches = {
        b["block_id"]: before
        for before, b, _, eligible in compare_lines(page, old)
        if eligible and b["block_id"] in keys
    }
    if set(matches) != set(keys) or page["mode"] == "keep" or page["preserve"]:
        raise ValueError("所选文字框无法安全对应，请在校对窗口手动修改。")
    draft = dict(page, blocks=[dict(b) for b in page["blocks"]])
    for b in draft["blocks"]:
        if before := matches.get(b.get("block_id")):
            b.update(dst=before["dst"], manual_dst=True, manual=True)
            for name in (
                "retry_translation",
                "alignment_flag",
                "sound_draw",
                "sound_flag",
                "render_error",
            ):
                b.pop(name, None)
    return save_proof(db, draft, "render", edition="逐句校对")


def save_proof(db, page, action, *, edition=None):
    blocks = page["blocks"]
    if any(b.get("color") and not re.fullmatch("#[a-fA-F0-9]{6}", b["color"]) for b in blocks):
        raise ValueError("字色请留空或填写六位十六进制颜色，例如 #153440。")
    if action == "render" and any(not b["skip"] and not b["dst"] for b in blocks):
        raise ValueError("部分台词尚未翻译。可以选择补译空白，或勾选保留原文。")
    if any(not b["src"] and not b["dst"] and not b["skip"] for b in blocks):
        raise ValueError("请填写新框原文或译文，或删除空框。")
    identify(page)
    history = {}
    previous = db.page(page["id"])

    def script(blocks):
        return [(b.get("src"), b.get("dst"), b.get("skip")) for b in blocks]

    if script(previous["blocks"]) != script(blocks):
        history["summary"] = ""
        if [b.get("block_id") for b in blocks] != [b.get("block_id") for b in previous["blocks"]]:
            for b in blocks:
                b.pop("panel", None)
                b.pop("in_panel", None)
    if edition:
        if previous["signature"] != page["signature"]:
            raise ValueError("原图已更新，请重新打开校对窗口。")
        if any(b.get("dst") for b in previous["blocks"]):
            identify(previous)
            history["baseline"] = snapshot(previous)
        history["translation_profile"] = edition
    db.update(
        page["id"],
        blocks=blocks,
        stage="ocr",
        output="",
        clean="",
        flags=[
            f"第 {i} 框{b['ocr_issue']}，已保留原文"
            for i, b in enumerate(blocks, 1)
            if b.get("ocr_issue")
        ],
        error="",
        edited=True,
        **history,
    )
    return "fill" if action == "auto" else action

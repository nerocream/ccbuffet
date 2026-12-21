"""Revisit unresolved regions without overwriting the rest of an existing edition."""

from __future__ import annotations

import re
from copy import deepcopy

from PIL import Image, ImageChops, ImageOps

from . import lettering, ocr_review, vision
from .balloons import bind_balloons
from .binding import identify
from .page_types import measure, protect_artwork, repeated_mark, route_blocks
from .store import longpath, snapshot


def _out_of_order(b):
    """Offer revision only for reversed baselines with a common writing span."""
    if (
        b.get("vertical")
        or b.get("angle")
        or not b.get("bubble")
        or b.get("paragraph")
        or b.get("fragments")
        or b.get("render_parts")
        or not b.get("render_box")
        or not b.get("repair_box")
        or not b.get("src")
        or b.get("skip")
        or b.get("ocr_issue")
        or b.get("render_error")
        or b.get("unpainted")
        or b.get("lang") not in ("en", "ja")
        or not 2 <= len(b.get("lines", [])) <= 30
    ):
        return False
    lines = b["lines"]
    for (x, y, r, t), (l, u, s, d) in zip(lines, lines[1:]):
        if y + t - u - d >= 0.82 * max(t - y, d - u) and min(r, s) - max(x, l) > 0.5 * min(
            r - x, s - l
        ):
            return True
    return False


def _reordered(image, b, models):
    """Prove the same words in the old order and a unique physical row order."""
    ordered = vision.ordered_lines(b["lines"])
    if ordered == b["lines"] or vision.area(b["box"]) > 820_000:
        return None
    zone = vision.clamp(b["box"], image.shape[1], image.shape[0], 4)
    data = ocr_review._ink(image, zone)
    if data is None:
        return None
    gray, mask = data
    rows = ocr_review._rows(mask, zone)
    if len(rows) != len(ordered):
        return None
    # Require one unique old detection for each independent band of ink.
    mapping = ocr_review._aligned_first(dict(b, _ocr_rows=list(range(len(rows)))), rows)
    if any(i is None for i in mapping) or [b["lines"][i] for i in mapping] != ordered:
        return None
    if any(
        vision.overlap(row, prior) < 0.84 * vision.area(row) for row, prior in zip(rows, ordered)
    ):
        return None
    models.check()
    lang = b["lang"]
    patches = [ocr_review._normalized(gray, zone, row, False) for row in rows]
    values = ocr_review._read(patches, models, lang, False)
    if len(values) != len(rows) or any(not word or c < 0.82 for word, c in values):
        return None
    # A change in wording, spelling or numbers is not an order-only repair.
    original = [v for i, v in sorted(zip(mapping, values))]
    before = ocr_review._combine(original, lang)
    after = ocr_review._combine(values, lang)
    if not ocr_review._print_match(before, b["src"]) or ocr_review.normal(
        after
    ) == ocr_review.normal(before):
        return None
    if lang == "en":
        other = vision.ctc_batch(patches, models, "multi")
    else:
        binary = [ocr_review._normalized(gray, zone, row, False, True) for row in rows]
        other = ocr_review._read(binary, models, lang, False)
    if len(other) != len(values) or not all(
        c >= 0.74 and ocr_review._print_match(word, alt)
        for (word, _), (alt, c) in zip(values, other)
    ):
        return None
    fresh = {
        k: deepcopy(b[k])
        for k in (
            "box",
            "ctd",
            "angle",
            "vertical",
            "lang",
            "block_id",
            "bubble",
            "panel",
            "in_panel",
            "color",
            "font_px",
        )
        if k in b
    }
    fresh.update(
        src=b["src"], lines=ordered, dst="", reason="", skip=False, angle=0, vertical=False
    )
    ocr_review.accept(fresh, after, "行序复核", sum(score for _, score in values) / len(values))
    return fresh


def problem(b, *, check_order=False):
    """Separate unread originals from translated lines that failed to render."""
    if (
        b.get("manual")
        or b.get("manual_box")
        or b.get("manual_dst")
        or b.get("artwork")
        or b.get("decorated")
        or b.get("sound_draw")
        or b.get("retry_translation")
        or b.get("sound") in ("音效", "疑似音效")
        or b.get("kind") in ("标题", "拟声词")
        or b.get("reason") not in (None, "", "识别存疑", "原文待核对")
        or b.get("ocr_method") == "手动校对"
    ):
        return ""
    if b.get("dst", "").strip():
        if check_order and _out_of_order(b):
            return "order"
        return (
            "layout"
            if (
                not b.get("skip")
                and not b.get("ocr_issue")
                and (b.get("unpainted") or (b.get("render_error") and not b.get("render_box")))
            )
            else ""
        )
    if b.get("skip") and b.get("reason") not in ("原文待核对", "识别存疑"):
        return ""
    return (
        "read"
        if b.get("ocr_issue") or b.get("reason") == "识别存疑" or b.get("uncertain_rows")
        else ""
    )


def eligible(page, *, check_order=False):
    return (
        page.get("mode") != "keep"
        and not page.get("preserve")
        and not page.get("has_pending")
        and page.get("stage") in ("review", "done")
        and page.get("output")
        and any(problem(b, check_order=check_order) for b in page.get("blocks", ()))
    )


def owned_output(db, page):
    """Do not paint over a user-edited output even if approved for other work."""
    return bool(
        page.get("output_digest")
        and db.run(
            "SELECT 1 FROM page_export WHERE page_id=? AND path=? AND digest=?",
            (page["id"], page["output"], page["output_digest"]),
        ).fetchone()
    )


def _guard(b):
    # Keep both the original and its printed translation out of the patch.
    box = vision.union([b[k] for k in ("box", "render_box", "repair_box") if b.get(k)])
    return dict(box=box, lines=[box], skip=True, src="", dst="", vertical=False)


def _verified(block):
    if (
        block.get("skip")
        or block.get("ocr_issue")
        or block.get("uncertain_rows")
        or block.get("sound") in ("音效", "疑似音效")
        or block.get("artwork")
        or block.get("decorated")
        or not block["src"].strip()
        or block["score"] < 0.75
    ):
        return False
    if block.get("ocr_method"):
        return True
    # A strong single score doesn't resolve a previously disputed reading.
    first, second = block.get("_ocr_rows", ()), block.get("_ocr_alts", ())
    return bool(
        len(first) == len(second) == len(block["lines"])
        and first
        and all(
            s and min(c, d) >= 0.85 and ocr_review._print_match(s, t)
            for (s, c), (t, d) in zip(first, second)
        )
    )


def _recognize(image, old, models, opts, reading):
    runs = {}
    seeds = []
    groups = []
    for i, b in enumerate(old):
        if problem(b) != "read":
            continue
        models.check()
        g = dict(
            _origin=i,
            box=b["box"],
            lines=b.get("lines") or [b["box"]],
            ctd=b.get("ctd", True),
            angle=b.get("angle", 0),
            vertical=b.get("vertical", False),
        )
        if b.get("ocr_lines"):
            lines = ocr_review.retry_lines(image, b)
            g.update(lines=lines, box=vision.union([b["box"], *lines]))
        if not g["angle"]:
            g["lines"] = vision.ordered_lines(g["lines"], g["vertical"])
        seeds.append(g)
    # Resolve enclosed paper once even if several originals need a new reading.
    parents = {g["_origin"]: [] for g in seeds}
    pairs = {}
    for owner in vision.separate_balloons(image, seeds):
        if owner.get("stack_parent"):
            pairs.setdefault(tuple(owner["stack_parent"]), set()).add(owner["_origin"])
        parents[owner["_origin"]].extend(vision.refine(image, owner))
    for i, groups_for_block in parents.items():
        b = old[i]
        if b.get("uncertain_rows") and not b.get("ocr_lines") and len(groups_for_block) == 1:
            groups_for_block[0]["uncertain_rows"] = True
        runs[i] = slice(len(groups), len(groups) + len(groups_for_block))
        groups.extend(groups_for_block)
    if not groups:
        return {}
    # Read only these regions. Keeping one result per group is necessary for
    # stable ID assignment even when a recognizer returns an empty string.
    lang = opts["source"]
    found = vision.transcribe(image, groups, models, lang, recheck=True)
    if len(found) != len(groups):
        raise ValueError("局部识别返回数量不符，已保留原页")
    surroundings = [dict(b) for i, b in enumerate(old) if i not in runs]
    all_blocks = surroundings + found
    papers = {}
    measure(image, all_blocks, owners=True, regions_only=True, papers=papers)
    protect_artwork(image, all_blocks)
    ocr_review.review(image, all_blocks, papers, models, lang, targets={id(b) for b in found})
    route_blocks(found, opts["sfx"])
    guards = [_guard(b)["box"] for b in old]
    replacements = {}
    peers = {i: ids for ids in pairs.values() for i in ids}
    for i, span in runs.items():
        parts = found[span]
        original = old[i]
        if not parts or not all(_verified(b) for b in parts):
            continue
        if any(
            vision.overlap(b["box"], guard)
            for b in parts
            for j, guard in enumerate(guards)
            if j != i and j not in peers.get(i, ())
        ):
            continue
        if len(parts) == 1:
            b = parts[0]
            if original.get("block_id"):
                b["block_id"] = original["block_id"]
            for key in ("panel", "in_panel"):
                if key in original:
                    b[key] = original[key]
            ocr_review.remember(b, original["src"], *original.get("ocr_candidates", []))
        else:
            # The old ID described the interleaved parent, not either child.
            rtl = reading == "rtl" or (reading == "auto" and parts[0].get("lang") == "ja")
            parts = vision.reading_order(parts, rtl)
        for b in parts:
            b.setdefault("ocr_method", "逐行交叉复核")
            for key in ("_owner", "_ocr_rows", "_ocr_alts"):
                b.pop(key, None)
        replacements[i] = parts
    # A line moved between two boxes. Neither may be published in isolation.
    for ids in pairs.values():
        if not ids.issubset(replacements):
            for i in ids:
                replacements.pop(i, None)
    return replacements


def prepare(image, page, models, opts, reading):
    """Build an in-memory draft. Saving translations must not publish half a patch."""
    old = [
        dict(b, skip=True, reason="重复图案") if repeated_mark(image, b) else b
        for b in page["blocks"]
    ]
    replacements = _recognize(image, old, models, opts, reading)
    updated = set()
    for i, b in enumerate(old):
        issue = problem(b, check_order=opts.get("_fix_order", False))
        if issue == "layout":
            replacements[i] = [deepcopy(b)]
        if issue == "order":
            box = _guard(b)["box"]
            if any(vision.overlap(box, _guard(o)["box"]) for o in old if o is not b):
                continue
            new = _reordered(image, b, models)
            if new:
                replacements[i] = [new]
                updated.add(i)
    if not replacements:
        return False
    baseline = snapshot(page)
    blocks, draw, index = [], [], {}
    previous = {}
    for i, b in enumerate(old):
        if i in replacements:
            if i in updated:
                previous[len(blocks)] = b
            blocks.extend(replacements[i])
            draw.extend(replacements[i])
        else:
            if b is page["blocks"][i]:
                index[i + 1] = len(blocks) + 1
            blocks.append(b)
            draw.append(_guard(b))
    bind_balloons(image, draw, source_only=True)
    identify(dict(page, blocks=draw))
    ids = set()
    for b in draw:
        if b["skip"]:
            continue
        ids.add(b["block_id"])
        b.pop("capacity", None)
        if b.get("balloon") or b.get("balloon_parts"):
            b["capacity"] = lettering.capacity(b, opts)
    if not ids or any(b.get("block_id") in ids for j, b in enumerate(old) if j not in replacements):
        raise ValueError("局部修复的文字框编号冲突，已保留原页")
    flags = []
    for message in page["flags"]:
        match = re.match(r"第 (\d+) 框", message)
        if match:
            number = index.get(int(match[1]))
            if number is None:
                continue
            message = f"第 {number} 框" + message[match.end() :]
        flags.append(message)
    page.update(
        blocks=blocks,
        _fix_ids=ids,
        _fix_draw=draw,
        _fix_flags=flags,
        _fix_previous=previous,
        _baseline=baseline,
        _blanks_only=True,
    )
    return True


def replacement_areas(page):
    """Old Chinese ink on white paper is invisible in a source/draft difference."""
    boxes = []
    for i, old in page.get("_fix_previous", {}).items():
        b = page["blocks"][i]
        if (
            not b.get("dst")
            or b.get("skip")
            or b.get("render_error")
            or b.get("unpainted")
            or not b.get("render_box")
            or not b.get("repair_box")
        ):
            raise ValueError("行序修复未能安全嵌字，已保留原成品和原译文")
        boxes.extend((old["render_box"], old["repair_box"]))
    return boxes


def overlay(previous, original, painted, replace_boxes=()):
    """Copy only differing pixels, keeping any unrelated external edits intact."""
    with Image.open(longpath(previous)) as image:
        rgba = image.mode in ("LA", "RGBA") or "transparency" in image.info
        base = ImageOps.exif_transpose(image).convert("RGBA" if rgba else "RGB")
    if base.size != painted.size:
        raise ValueError("已有成品尺寸发生变化，已取消局部修复")
    red, green, blue = ImageChops.difference(painted, Image.fromarray(original)).split()
    mask = ImageChops.lighter(red, ImageChops.lighter(green, blue)).point(lambda p: 255 if p else 0)
    for box in replace_boxes:
        mask.paste(255, tuple(box))
    base.paste(painted, (0, 0), mask)
    return base

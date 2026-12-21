"""Mask refinement, local background repair and conservative region expansion."""

from __future__ import annotations

import cv2
import numpy as np

from . import source_style
from .ownership import PageGuards
from .vision import area, clamp, crop, overlap, union


def grow(m, r):
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))
    return cv2.dilate(m, k)


def _straight_rules(diff):
    """Narrow, high-contrast strokes crossing the *padded* cutout on textured paper."""
    strong = diff > 80
    guard = np.zeros_like(strong)
    for dark, marks in ((strong, guard), (strong.T, guard.T)):
        if dark.shape[0] < 16:
            continue
        runs = np.flatnonzero(np.diff(np.r_[False, dark.mean(0) > 0.97, False]))
        for start, stop in runs.reshape(-1, 2):
            if stop - start <= max(4, min(14, dark.shape[0] // 8)):
                marks[:, start:stop] = True
    return guard


def infer_style(patch, prob, block, offset, guards=None):
    if block.get("slant_checked") and not block.get("manual_box"):
        from .slanted import ink_mask

        return ink_mask(patch, block, offset)
    x, y = offset
    h, w = patch.shape[:2]
    allowed = np.zeros((h, w), np.uint8)
    sizes = []
    lines = block.get("print_lines") or block.get("lines") or [block["box"]]
    for left, top, right, bottom in lines:
        sizes.append(right - left if block["vertical"] else bottom - top)
        a = clamp([left - x, top - y, right - x, bottom - y], w, h, 2)
        crop(allowed, a)[:] = 255
    orig = union(lines) if block.get("print_lines") else block["box"]
    a = [orig[0] - x, orig[1] - y, orig[2] - x, orig[3] - y]
    manual = block.get("manual_box")
    if manual:
        # The user's half-open rectangle is a hard limit, including after dilation.
        allowed.fill(0)
        crop(allowed, clamp(a, w, h))[:] = 255
    line_height = None if block.get("print_lines") else block.get("line_height")
    em = max(10, min(160, round(float(line_height or np.median(sizes)) * 0.84)))
    # A border ring estimates background, while a learned mask limits edits on textured pages.
    ring = grow(allowed, max(3, em // 9)) > allowed
    sample = patch[ring]
    if len(sample) < 5:
        sample = patch.reshape(-1, 3)
    bg = np.median(sample, axis=0).astype(np.uint8)
    diff = cv2.absdiff(patch, np.broadcast_to(bg, patch.shape).copy()).max(axis=2)
    flat = np.mean(np.max(np.abs(sample.astype(np.int16) - bg), axis=1) < 14) > 0.88
    support = np.zeros_like(allowed)
    crop(support, clamp(a, w, h, 2))[:] = 255
    # A detector heatmap over the whole box is not evidence that an
    # independent line between two recognized rows belongs to this speaker.
    if len(lines) > 1 and not manual:
        support &= grow(allowed, max(1, min(4, em // 10)))
    learned = (prob > 63) & (support > 0)
    candidate = (diff > 26) & ((allowed > 0) | learned)
    reliable = np.sum(learned) > max(6, 0.01 * np.sum(allowed > 0))
    protected = None
    if (
        len(lines) == 1
        and not manual
        and not block.get("sound_draw")
        and not block.get("print_lines")
        and not block.get("balloon")
    ):
        # When an old detector returned a whole balloon as one line, a white
        # outline or the black fill could be the only high-contrast component.
        # Check independently of the paper estimate, including textured crops.
        width, height = orig[2] - orig[0], orig[3] - orig[1]
        if min(width, height) >= 56 and max(width, height) < 3 * min(width, height):
            if width * height > 1_000_000:
                return None
            sample_diff = crop(diff, clamp(a, w, h))
            if sample_diff.size:
                _, _, stats, _ = cv2.connectedComponentsWithStats(
                    (sample_diff > 64).astype(np.uint8)
                )
                _, _, sx, sy, area = stats[1:].T
                broad = (sx >= 0.48 * width) & (sy >= 0.48 * height)
                if np.any(broad & ((area < 0.13 * sx * sy) | (area > 0.53 * sx * sy))):
                    # Distinguish a genuinely empty outline from faint text for
                    # which we can display a caption without touching the page.
                    inner = sample_diff[height // 4:3 * height // 4, width // 4:3 * width // 4]
                    if inner.size and np.ptp(inner) < 4 and not block.get("manual_dst"):
                        block["repair_note"] = "只检测到气泡边线，未找到正文笔画"
                    return None
    if manual:
        mask = allowed > 0
        if not block.get("full_erase"):
            mask &= diff > 26
    elif flat:
        # Remove components that reach the outer edge (frames, adjacent drawings).
        n, labels, stats, _ = cv2.connectedComponentsWithStats((diff > 21).astype("uint8"))
        ok = np.zeros(n, bool)
        ok[np.unique(labels[candidate])] = True
        ok[0] = False
        touches = (
            (stats[:, 0] == 0)
            | (stats[:, 1] == 0)
            | (stats[:, 0] + stats[:, 2] >= w)
            | (stats[:, 1] + stats[:, 3] >= h)
        )
        touches[0] = False
        if not block.get("sound_draw"):
            frames = source_style.enclosing_lines(stats, orig[2] - orig[0], orig[3] - orig[1])
            if len(lines) == 1 and (frames & ok).any():
                # The only alleged line includes its own frame. Without a
                # narrower supported baseline, even a short translation is unsafe.
                return None
            touches |= frames
        if len(lines) > 1:
            # The 2 px fringe helps finish a glyph. An entirely separate mark
            # between rows must not become erasable when two fringes touch.
            assigned = np.zeros(n, bool)
            for left, top, right, bottom in lines:
                row = clamp([left - x, top - y, right - x, bottom - y], w, h)
                assigned[np.unique(crop(labels, row))] = True
            touches |= ok & ~assigned
        # A closed or broken balloon outline can lie entirely inside the crop.
        # Keep large structures which emerge from the printed rows, even when
        # neither end reaches the crop edge.
        tall = (stats[:, 2] > 1.45 * em) & (stats[:, 3] > 1.45 * em)
        if tall[1:].any():
            distant = grow(support, max(2, round(0.15 * em))) == 0
            exterior = np.zeros(n, bool)
            exterior[np.unique(labels[distant])] = True
            touches |= tall & exterior
            touches[0] = False
        protected = touches[labels]
        ok[touches] = False
        if block.get("decorated"):
            center_x = stats[:, 0] + 0.5 * stats[:, 2]
            ok[(center_x < a[0]) | (center_x >= a[2])] = False
        mask = ok[labels] & (grow(support, 2) > 0)
    elif reliable:
        # Include anti-aliased strokes just outside the predicted mask.
        mask = learned | (
            (grow(learned.astype("uint8"), max(2, em // 10)) > 0) & (diff > 65) & candidate
        )
    else:
        gray = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
        med = cv2.GaussianBlur(gray, (0, 0), max(2, em * 0.12))
        mask = (cv2.absdiff(gray, med) > 28) & (allowed > 0)
    if not manual:
        if protected is None:
            protected = _straight_rules(diff)
        mask &= ~protected
        fallback = not (
            block.get("balloon") or block.get("balloon_parts") or block.get("sound_draw")
        )
        if guards is not None and (
            np.any(protected & (support > 0)) or (fallback and protected.any())
        ):
            guards[id(block)] = (x, y, protected)
    count = int(mask.sum())
    if count < 3:
        return None
    fg = np.median(patch[mask & (diff >= np.percentile(diff[mask], 62))], axis=0).astype(int)
    if np.max(abs(fg - bg)) < 55:
        fg = np.repeat(255 if bg.mean() < 130 else 14, 3)
    if flat:
        density = count / max(allowed.sum() / 255, 1)
        weight = round(min(730, max(390, 300 + 970 * density)) / 10) * 10
    else:
        weight = 530
    if block.get("paragraph"):
        # Dense print covers more area than dialogue at the same apparent weight.
        weight = 450 if flat else 500
        em = max(em, round(max(sizes) * 0.84)) if len(sizes) <= 2 else em
    radius = max(1, min(4, round(em * 0.045)))
    ink = grow(mask.astype("uint8") * 255, radius)
    if manual:
        ink &= allowed
    else:
        # Dilation can otherwise put a neighbouring border back in the mask.
        ink[protected] = 0
        if flat and guards is not None and not block.get("sound_draw"):
            # An inner illustration or an undetected mark need not touch an OCR
            # line. Test the final ink against unassigned source pixels as well.
            remaining = (diff > 48) & (ink == 0)
            if remaining.any():
                if fallback:
                    risk = remaining
                else:
                    risk = np.zeros_like(remaining)
                    for part in block.get("balloon_parts") or (block,):
                        shape = part.get("balloon")
                        if shape:
                            cv2.fillPoly(
                                risk.view(np.uint8),
                                [np.int32(shape["poly"]) - (np.int32([x, y]))],
                                1,
                            )
                    risk &= remaining
                if risk.any():
                    guards[id(block)] = (x, y, protected | remaining)
    block.update(ink=fg.tolist(), paper=bg.tolist(), em=em, weight=weight, flat=bool(flat))
    if block.get("sound_draw") == "replace":
        # A second contrasting band in the original lettering warrants an outline.
        samples = patch[mask].astype(np.int16)
        spread = samples.mean(axis=1)
        if np.mean(spread < 60) > 0.085 and np.mean(spread > 200) > 0.085:
            block["sound_stroke"] = max(1, round(em * 0.047))
        else:
            block["sound_stroke"] = 0 if flat else max(1, round(em * 0.055))
        block["weight"] = min(890, max(590, int(weight) + 150))
        block["sound_shadow"] = bool(block["sound_stroke"] and weight >= 700 and em > 35)
    return ink


def paper_fill(patch, mask, paper, em):
    """Retain paper grain and slow changes in luminance on scanned, almost-flat pages."""
    if mask.size > 2_500_000:
        return np.asarray(paper, dtype=np.uint8)
    pixels = mask > 0
    valid = (grow(mask, 1) == 0) & (np.max(np.abs(patch.astype(np.int16) - paper), axis=2) < 17)
    if valid.sum() < 80:
        return np.asarray(paper, dtype=np.uint8)
    samples = patch[valid]
    if np.mean((samples.astype(np.float32) - paper) ** 2) < 0.8:
        return np.asarray(paper, dtype=np.uint8)

    # Estimate local color only from undisturbed paper; sample the residuals as
    # RGB triples so the noise matches the original scan and remains deterministic.
    data = np.empty((*valid.shape, 4), np.float32)
    data[:, :, :3] = patch * valid[:, :, None]
    data[:, :, 3] = valid
    span = 2 * max(7, min(55, round(em * 0.75))) + 1
    blurred = cv2.blur(data, (span, span))
    density = blurred[:, :, 3:]
    mean = blurred[:, :, :3] / np.maximum(1e-5, density)
    mean[density[:, :, 0] < 0.012] = paper
    residuals = samples - mean[valid]
    indices = np.random.default_rng(757).integers(len(samples), size=int(pixels.sum()))
    return np.clip(np.rint(mean[pixels] + residuals[indices] * 0.94), 0, 255).astype(np.uint8)


def halftone(patch, mask):
    """Match a repeating grid along the short axis and interpolate same-phase samples.

    Only accept a periodic peak on both sides of the text. Directional scene edges or
    irregular textures fall back to model inpainting.
    """
    if patch.shape[0] > patch.shape[1]:
        out = halftone(patch.transpose(1, 0, 2).copy(), mask.T.copy())
        return None if out is None else out.transpose(1, 0, 2)
    h, w = mask.shape
    if h < 30 or h * w > 2000000 or not mask.any():
        return None
    mono = cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY).astype(np.float32)
    valid = grow(mask, 3) == 0
    errors = []
    for period in range(1, min(28, h // 5) + 1):
        ok = valid[:-period] & valid[period:]
        if ok.sum() < w * h * 0.16:
            return None
        delta = mono[period:] - mono[:-period]
        rms = np.sqrt(np.mean(np.square(delta[ok])))
        errors.append(float(rms))
    period = int(np.argmin(errors)) + 1
    if period < 2 or errors[0] < 2 or errors[period - 1] > min(7, errors[0] * 0.45):
        return None
    y, x = np.nonzero(mask)
    ya = y.copy()
    yb = y.copy()
    for _ in range(h // period):
        seek_a = ~valid[ya, x] & (ya >= period)
        seek_b = ~valid[yb, x] & (yb + period < h)
        if not (seek_a.any() or seek_b.any()):
            break
        ya[seek_a] -= period
        yb[seek_b] += period
    if not (valid[ya, x] & valid[yb, x]).all():
        return None
    start = patch[ya, x].astype(np.float32)
    end = patch[yb, x].astype(np.float32)
    if np.percentile(np.abs(start - end), 96) > 52:
        return None
    result = patch.copy()
    result[y, x] = np.round(start + (end - start) * ((y - ya) / (yb - ya))[:, None]).astype(
        np.uint8
    )
    return result


def _lama_patch(patch, mask, models):
    # All square intermediates live at model resolution. A long strip must
    # never require a source-resolution square, even when restoring the result.
    h, w = patch.shape[:2]
    side = 512
    scale = side / max(h, w)
    rw, rh = max(1, round(w * scale)), max(1, round(h * scale))
    a = cv2.resize(patch, (rw, rh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    m = cv2.resize(mask, (rw, rh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_NEAREST)
    left, top = (side - rw) // 2, (side - rh) // 2
    padding = (top, side - top - rh, left, side - left - rw)
    a = cv2.copyMakeBorder(a, *padding, cv2.BORDER_REFLECT_101)
    # Reflected ink is still ink. An unmasked copy in the padding lets LaMa
    # reconstruct the source lettering, particularly in a short final tile.
    m = cv2.copyMakeBorder(m, *padding, cv2.BORDER_REFLECT_101)
    out = models.run(
        "lama",
        a.transpose(2, 0, 1)[None].astype("float32") / 255.0,
        (m[None, None] > 0).astype("float32"),
    )[0]
    out = np.clip(out[0].transpose(1, 2, 0), 0, 255).astype("uint8")
    return cv2.resize(out[top : top + rh, left : left + rw], (w, h), interpolation=cv2.INTER_CUBIC)


def lama(patch, mask, models):
    """Keep detail on long pages with overlapping strips in the original orientation."""
    h, w = mask.shape
    length, width = max(h, w), min(h, w)
    if length <= 1536 or length <= 3 * width:
        return _lama_patch(patch, mask, models)
    span = min(2048, max(1024, width * 3))
    blend = span // 8
    result = patch.copy()
    weight = np.linspace(0, 1, blend, dtype=np.float32).reshape(
        (blend, 1, 1) if h > w else (1, blend, 1)
    )
    for start in range(0, length, span - blend):
        models.check()
        end = min(length, start + span)
        roi = np.s_[start:end, :] if h > w else np.s_[:, start:end]
        if mask[roi].any():
            tile = _lama_patch(patch[roi], mask[roi], models)
            dest = result[roi]
            if start:
                edge = np.s_[:blend, :] if h > w else np.s_[:, :blend]
                tile[edge] = np.rint(dest[edge] * (1 - weight) + tile[edge] * weight)
            dest[:] = tile
        if end == length:
            break
    return result


def fit_area(img, b, blocks):
    box = union(b["print_lines"]) if b.get("print_lines") else b["box"]
    if not b.get("flat") or b.get("manual_box") or b.get("paragraph") or b.get("decorated"):
        return box
    h, w = img.shape[:2]
    result = box[:]
    maxpad = min(46, int(b["em"] * 0.68))
    for d in range(2, maxpad + 1, 2):
        c = clamp(box, w, h, d)
        if any(other is not b and overlap(c, other["box"]) for other in blocks):
            break
        patch = crop(img, c)
        border = np.concatenate(
            [
                patch[:2].reshape(-1, 3),
                patch[-2:].reshape(-1, 3),
                patch[:, :2].reshape(-1, 3),
                patch[:, -2:].reshape(-1, 3),
            ],
            axis=0,
        )
        if (np.max(abs(border.astype(np.int16) - b["paper"]), axis=1) > 38).mean() > 0.015:
            break
        result = c
    return result


def _combine(pending):
    """Group nearby masks without shrinking unrelated content to fit a single patch."""
    groups = []
    for outer, mask, b, index in sorted(pending, key=lambda rec: (rec[0][1], rec[0][0])):
        best = None
        best_cost = None
        for j, (bounds, parts) in enumerate(groups):
            merged = union([bounds, outer])
            side = max(merged[2] - merged[0], merged[3] - merged[1])
            if len(parts) >= 8 or side > max(
                512, 1.22 * max(bounds[2] - bounds[0], bounds[3] - bounds[1])
            ):
                continue
            gap = max(
                0,
                outer[0] - bounds[2],
                bounds[0] - outer[2],
                outer[1] - bounds[3],
                bounds[1] - outer[3],
            )
            if gap > 44 or area(merged) > 2.6 * (area(bounds) + area(outer)):
                continue
            cost = side + gap
            if best is None or cost < best_cost:
                best, best_cost = j, cost
        if best is None:
            groups.append((outer, [(outer, mask, b, index)]))
        else:
            bounds, parts = groups[best]
            parts.append((outer, mask, b, index))
            groups[best] = (union([bounds, outer]), parts)
    return groups


def _protected(b):
    return b["skip"] or b.get("sound_draw") in ("keep", "note")


def _complex(dst, pending, models, issues):
    for bounds, parts in _combine(pending):
        models.check()
        patch = crop(dst, bounds)
        mask = np.zeros(patch.shape[:2], np.uint8)
        for outer, ink, b, index in parts:
            x, y = outer[0] - bounds[0], outer[1] - bounds[1]
            region = mask[y : y + ink.shape[0], x : x + ink.shape[1]]
            np.maximum(region, ink, out=region)
        models.log(f"复杂背景修复 · {len(parts)} 框")
        try:
            result = lama(patch, mask, models)
            method = "LaMa"
        except (RuntimeError, FileNotFoundError, ValueError):
            models.check()
            result = cv2.inpaint(patch, mask, 3, cv2.INPAINT_TELEA)
            issues.append(f"第 {parts[0][3]} 框所在区域已回退到快速修复")
            method = "局部修复"
        for _, _, b, _ in parts:
            b.update(repair=method, repair_group=parts[0][3])
        pixels = mask > 0
        patch[pixels] = result[pixels]


def _overlay_style(img, b):
    """Use a bounded paper sample for a new caption without erasing any original art."""
    x, y, r, t = b["box"]
    sample = img[y : t : max(1, (t - y) // 48), x : r : max(1, (r - x) // 48)]
    paper = np.median(sample.reshape(-1, 3), axis=0)
    foreground = 255 if np.dot(paper, [0.299, 0.587, 0.114]) < 130 else 14
    flat = bool(np.mean(np.max(np.abs(sample - paper), axis=2) < 14) > 0.88)
    em = max(10, min(160, round(min(r - x, t - y) * 0.84)))
    b.update(
        ink=[foreground] * 3,
        paper=paper.astype(int).tolist(),
        weight=460,
        flat=flat,
        em=em,
        layout=b["box"],
        repair="仅嵌字",
    )


def repair(img, blocks, prob, models, method="auto", *, preflight=None):
    h, w = img.shape[:2]
    dst = img.copy()
    issues = []
    pending = []
    prepared = []
    guards = PageGuards()
    needs_placement = set()
    for j, b in enumerate(blocks, 1):
        models.check()
        for attr in ("unpainted", "repair", "repair_group", "repair_box", "repair_note"):
            b.pop(attr, None)
        if _protected(b) or not b["dst"]:
            continue
        box = b["box"]
        if not (
            b.get("source_style")
            or b.get("balloon")
            or b.get("balloon_parts")
            or b.get("sound_draw")
        ):
            style = source_style.measure(img, b)
            if style:
                b["source_style"] = style
        if b.get("manual_box") and not b.get("src", "").strip() and not b.get("full_erase"):
            _overlay_style(img, b)
            continue
        pad = max(10, min(80, min(box[2] - box[0], box[3] - box[1]) // 2))
        outer = clamp(box, w, h, pad)
        patch = crop(dst, outer)
        mask = infer_style(crop(img, outer), crop(prob, outer), b, outer[:2], guards)
        if mask is None:
            if b.get("manual_box") and not b.get("full_erase"):
                _overlay_style(img, b)
                continue
            if (preflight is not None and not b.get("sound_draw") and not b.get("full_erase")
                    and not b.get("repair_note")):
                _overlay_style(img, b)
                b.update(repair="避让标注", repair_note="未能定位原字笔画")
                continue
            b["unpainted"] = True
            b.setdefault("repair_note", "未能定位原字笔画")
            issues.append(f"第 {j} 框{b['repair_note']}，保留原文")
            continue
        # Protect even the dilated edge of a nearby title or an original effect.
        conflicts = []
        incomplete = False
        for other in blocks:
            if other is b or not _protected(other):
                continue
            a = other["box"]
            if not overlap(a, outer):
                continue
            protected = crop(
                mask,
                clamp(
                    [a[0] - outer[0], a[1] - outer[1], a[2] - outer[0], a[3] - outer[1]],
                    patch.shape[1],
                    patch.shape[0],
                ),
            )
            # The detector's rectangle may include a wide empty margin. Only
            # the actual dilated eraser and the planned glyphs will be painted.
            if not overlap(box, a):
                protected[:] = 0
                continue
            if preflight is not None and id(b) in guards and guards.incomplete(
                crop(img, outer), crop(prob, outer), b, outer[:2], a
            ):
                incomplete = True
                conflicts.append(other)
                continue
            if preflight is None or protected.any():
                conflicts.append(other)
                continue
            if not b.get("bubble"):
                needs_placement.add(id(b))
            protected[:] = 0
        if conflicts and not incomplete and preflight is not None:
            refined = guards.separate(
                img, crop(prob, outer), mask, b, conflicts, outer
            )
            if refined is not None:
                mask = refined
                conflicts.clear()
                needs_placement.add(id(b))
        pixels = mask > 0
        if conflicts or not pixels.any():
            if conflicts and preflight is not None and not b.get("sound_draw"):
                # Never erase disputed pixels. Try a nearby caption, reserving
                # this original as well as the neighbour during preflight.
                b.update(repair="避让标注", repair_note="与保留区域重叠")
                continue
            b["unpainted"] = True
            b["repair_note"] = "与保留区域重叠"
            issues.append(f"第 {j} 框与保留区域重叠，保留原文")
            continue
        xx, yy, ww, hh = cv2.boundingRect(mask)
        left, top = outer[0] + xx, outer[1] + yy
        b["repair_box"] = [left, top, left + ww, top + hh]
        prepared.append((outer, mask, b, j))
    _layout(img, blocks)
    if preflight is not None:
        preflight(guards)
        # A failed layout expands that neighbour's protected area from the
        # eraser mask to its entire original. Re-plan before erasing anything.
        # Each pass permanently moves at least one disputed eraser to a note.
        while True:
            retained = [
                (id(b), b["box"]) for b in blocks if b.get("render_error") or b.get("unpainted")
                or not b.get("dst") or b.get("repair") == "避让标注"
            ]
            changed = False
            for outer, mask, b, _ in prepared:
                if (id(b) in guards.windows and b.get("render_error")
                        and b.get("repair") != "避让标注" and b["render_error"] != "字库缺字"):
                    # Nothing fit inside the verified area. Restore both
                    # originals as hard obstacles before trying a side note.
                    del guards.windows[id(b)]
                    b.update(repair="避让标注", repair_note="与保留区域重叠")
                    b.pop("repair_box", None)
                    changed = True
                    continue
                if (b.get("render_error") or b.get("repair") == "避让标注"
                        or b.get("sound_draw") or b.get("full_erase") or b.get("manual_box")):
                    continue
                x, y, r, t = outer
                cleared = guards.windows.get(id(b), ())
                if any(
                    left < r and right > x and top < t and bottom > y
                    and owner not in cleared
                    and mask[max(0, top-y):bottom-y, max(0, left-x):right-x].any()
                    for owner, (left, top, right, bottom) in retained
                ):
                    b.update(repair="避让标注", repair_note="擦字范围与保留区域重叠")
                    b.pop("repair_box", None)
                    changed = True
            if not changed:
                break
            models.check()
            preflight(guards)
        for b in blocks:
            if (b.get("repair") == "避让标注" or id(b) in needs_placement) and not b.get("render_box"):
                b["unpainted"] = True
                b.setdefault("repair_note", "未确认安全的嵌字位置")
    # Run the costly repair model only after glyph coverage, bounds, and
    # collisions have been checked. A failed neighbour keeps its ink too.
    untouched = [
        (id(b), b["box"]) for b in blocks
        if b.get("render_error") or b.get("unpainted") or not b.get("dst") or b.get("repair") == "避让标注"
    ]
    for outer, mask, b, j in prepared:
        models.check()
        if preflight is not None and (
            b.get("render_error") or b.get("unpainted") or b.get("repair") == "避让标注"
        ):
            b.pop("repair_box", None)
            continue
        patch = crop(dst, outer)
        x, y, r, t = outer
        cleared = guards.windows.get(id(b), ())
        for owner, (l, top, right, bottom) in untouched:
            if l < r and right > x and top < t and bottom > y and owner not in cleared:
                mask[max(0, top - y) : bottom - y, max(0, l - x) : right - x] = 0
        pixels = mask > 0
        if not pixels.any():
            b["unpainted"] = True
            b["repair_note"] = "擦字范围与保留区域重叠"
            issues.append(f"第 {j} 框与保留区域重叠，保留原文")
            continue
        if b["flat"] and method != "lama":
            fill = paper_fill(patch, mask, b["paper"], b["em"])
            patch[pixels] = fill
            b["repair"] = "纸纹" if fill.ndim == 2 else "纯色"
        else:
            repaired = halftone(patch, mask) if method != "lama" else None
            if repaired is not None:
                patch[pixels] = repaired[pixels]
                b["repair"] = "网点插值"
            elif method == "fast" or (
                method == "auto" and np.count_nonzero(mask) < 320 and max(mask.shape) <= 110
            ):
                fixed = cv2.inpaint(patch, mask, 3, cv2.INPAINT_TELEA)
                patch[pixels] = fixed[pixels]
                b["repair"] = "局部修复"
            else:
                pending.append((outer, mask, b, j))
            if np.mean(pixels) > 0.32 or not b.get("ctd"):
                issues.append(f"第 {j} 框背景复杂，建议检查")
    _complex(dst, pending, models, issues)
    return dst, issues


def _layout(dst, blocks):
    for b in blocks:
        if not _protected(b) and b.get("em") and not b.get("unpainted"):
            if b.get("manual_box") or b.get("slant_checked") or b.get("sound_draw") == "replace":
                b["layout"] = b["box"]
            elif b.get("balloon"):
                b["layout"] = b["balloon"]["bounds"]
            else:
                b["layout"] = fit_area(dst, b, blocks)
    for i, a in enumerate(blocks):
        for b in blocks[:i]:
            if a["skip"] or b["skip"]:
                continue
            if overlap(a.get("layout", a["box"]), b.get("layout", b["box"])):
                for item in (a, b):
                    if item.get("sound_draw") != "note" and not item.get("balloon"):
                        item["layout"] = item["box"]

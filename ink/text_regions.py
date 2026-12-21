"""Refine detector rows in source pixels, without consulting OCR text or language."""

from __future__ import annotations

import math

import cv2
import numpy as np

from .bubble_parts import _clusters, lobes
from .source_style import enclosing_lines


def _bounds(lines):
    return [fn(v) for fn, v in zip((min, min, max, max), zip(*lines))]


def _axes(line, vertical):
    x, y, r, b = line
    return (y, -r, b, -x) if vertical else (x, y, r, b)


def _stack(group, lines):
    rows = sorted(lines, key=lambda l: sum(_axes(l, group["vertical"])[1::2]))
    return dict(group, box=_bounds(rows), lines=rows, segmented=True)


def _staggered(group):
    """A pair of offset paragraphs can have overlapping boxes but disjoint baselines."""
    lines = group["lines"]
    if not 6 <= len(lines) <= 48 or group.get("paragraph") or group.get("decorated"):
        return []
    vertical = group["vertical"]
    parts = _clusters(lines, vertical)
    if len(parts) != 2 or min(map(len, parts)) < 2:
        return []
    # Short runs can occupy opposite ends of a diagonal, connected bubble.
    # Require separate centers, independent row spacing and a gap between
    # the actual baselines on both axes; a hanging indent fails this test.
    if min(map(len, parts)) == 2:
        runs = [
            np.asarray(sorted((_axes(b, vertical) for b in p), key=lambda box: box[1] + box[3]))
            for p in parts
        ]
        runs.sort(key=lambda p: p[0, 1])
        a, b = runs
        em = float(np.median([t - y for p in runs for _, y, _, t in p]))
        if em < 6 or not -0.35 * em <= b[0, 1] - a[-1, 3] <= 0.95 * em:
            return []
        for run in runs:
            x, y, r, t = run.T
            pitch = np.diff((y + t) * 0.5)
            if min(pitch) < 0.53 * em or max(pitch) > 1.6 * em or np.ptp((x + r) * 0.5) > 0.9 * em:
                return []
        if (
            min(a[-1, 2], b[0, 2]) - max(a[-1, 0], b[0, 0]) > -0.12 * em
            or abs(np.mean(a[:, 0] + a[:, 2]) - np.mean(b[:, 0] + b[:, 2])) < 5.2 * em
        ):
            return []
        return [dict(_stack(group, part), stack_parent=group["box"]) for part in parts]
    runs = [np.asarray([_axes(row, vertical) for row in part]) for part in parts]
    runs.sort(key=lambda run: np.median(run[:, 0] + run[:, 2]))
    em = float(np.median([t - y for run in runs for x, y, r, t in run]))
    if em < 5 or runs[0][:, 2].max() - runs[1][:, 0].min() <= 0.40 * em:
        # Ordinary separated columns already follow the user's reading order.
        return []
    mid = []
    for run in runs:
        x, y, r, t = run.T
        centers = (x + r) * 0.5
        pitch = np.diff(np.sort((y + t) * 0.5))
        if (
            min(pitch) < 0.52 * em
            or max(pitch) > 1.65 * em
            or np.ptp(centers) > 1.45 * em
            or np.median(r - x) < 1.65 * em
        ):
            return []
        mid.append(np.median(centers))
    if mid[1] - mid[0] < 2.1 * em:
        return []
    # Two or more simultaneous rows with a real gutter. An indent, a single
    # side note or a ragged final line is not a second speaker.
    simultaneous = set()
    for i, (_, y, r, t) in enumerate(runs[0]):
        for j, (left, top, _, bottom) in enumerate(runs[1]):
            common = min(t, bottom) - max(y, top)
            if common > -0.12 * em and left - r < 0.25 * em:
                return []
            if common >= 0.42 * em:
                simultaneous.add((i, j))
    if any(len({p[k] for p in simultaneous}) < 2 for k in (0, 1)):
        return []
    return [dict(_stack(group, part), stack_parent=group["box"]) for part in parts]


def adjacent_stacks(a, b):
    """Only sibling stacks with disjoint rows may share empty rectangle corners."""
    if not a.get("stack_parent") or a.get("stack_parent") != b.get("stack_parent"):
        return False
    if a.get("manual_box") or b.get("manual_box") or not a.get("lines") or not b.get("lines"):
        return False
    return all(
        x >= right or r <= left or y >= bottom or t <= top
        for x, y, r, t in a["lines"]
        for left, top, right, bottom in b["lines"]
    )


def _lanes(group):
    """Separate aligned text stacks, even if the paper has a connecting neck."""
    lines = group["lines"]
    if len(lines) < 4 or abs(group.get("angle", 0)) > 8:
        return [group]
    axes = [_axes(l, group["vertical"]) for l in lines]
    em = max(1.0, float(np.median([t - y for x, y, r, t in axes])))
    # Work along the baseline first. A ragged paragraph may have very different
    # line centers but still shares the same left or right margin.
    centers = [(x + r) * 0.5 for x, y, r, t in axes]
    order = sorted(range(len(lines)), key=centers.__getitem__)
    cuts = [0]
    for i in range(2, len(lines) - 1):
        left, right = order[i - 1], order[i]
        if i - cuts[-1] < 2 or centers[right] - centers[left] < em * 1.65:
            continue
        a, b = order[cuts[-1] : i], order[i:]
        if max(axes[j][2] for j in a) - min(axes[j][0] for j in b) > em * 0.40:
            continue
        cuts.append(i)
    if len(cuts) == 1:
        # Stacks above one another can share both margins. A distinct leading
        # gap between two sets of rows is stronger evidence than a single indent.
        order = sorted(range(len(lines)), key=lambda i: axes[i][1])
        bottom = axes[order[0]][3]
        for i, j in enumerate(order[1:], 1):
            y, t = axes[j][1], axes[j][3]
            if i - cuts[-1] >= 2 and len(lines) - i >= 2 and y - bottom > em * 1.35:
                cuts.append(i)
            bottom = max(bottom, t)
    if len(cuts) == 1:
        return [group]
    cuts.append(len(lines))
    return [_stack(group, [lines[j] for j in order[a:b]]) for a, b in zip(cuts, cuts[1:])]


def _variants(group):
    """Find a secondary run of overlapping, sloped rows next to regular print."""
    if group["vertical"] or len(group["lines"]) < 5 or abs(group.get("angle", 0)) > 5:
        return [group]
    rows = sorted(group["lines"], key=lambda l: l[1] + l[3])
    heights = np.array([t - y for x, y, r, t in rows])
    for tail in (True, False):
        if not tail:
            rows.reverse()
            heights = heights[::-1]
        for i in range(3, len(rows) - 1):
            if heights[i] < heights[i - 1] * 1.35:
                continue
            normal = float(np.median(heights[:i]))
            if normal < 4 or min(heights[i:]) < normal * 1.35 or max(heights[:i]) > normal * 1.4:
                continue
            extra = sorted(rows[i:], key=lambda l: l[1])
            overlap = [a[3] - b[1] for a, b in zip(extra, extra[1:])]
            if np.median(overlap) < 0.27 * np.median(heights[i:]):
                continue
            main, note = _stack(group, rows[:i]), _stack(group, extra)
            # Do not give the small print access to the last regular baseline.
            at, edge = (1, 3) if tail else (3, 1)
            bound = main["box"][edge]
            if tail and note["box"][1] < bound or not tail and note["box"][3] > bound:
                note["box"][at] = bound
            if note["box"][3] - note["box"][1] < normal:
                continue
            # The row detector often clips small trailing marks on sloping text.
            # Use the spare space within the parent detector's original extent.
            margin = max(1, round(normal * 0.25))
            if tail:
                note["box"][3] = min(group["box"][3], note["box"][3] + margin)
            else:
                note["box"][1] = max(group["box"][1], note["box"][1] - margin)
            note["annotation"] = True
            return [main, note]
    return [group]


def _ink(gray, *, reflow=False):
    """Discard panel borders and illustration strokes entering the crop."""
    if reflow:
        # The outer margin may be white even around a black balloon.
        dy, dx = gray.shape[0] // 4, gray.shape[1] // 4
        median = float(np.median(gray[dy:-dy, dx:-dx]))
    else:
        median = float(np.median(gray))
    if 97 < median < 158:
        return None
    delta = max(46, int(0.31 * max(median, 255 - median)))
    bits = gray < median - delta if median >= 128 else gray > median + delta
    n, lab, stats, _ = cv2.connectedComponentsWithStats(bits.astype(np.uint8))
    if n < 4 or n > 2500:
        return None
    x, y, w, h, area = stats.T
    keep = (x > 0) & (y > 0) & (x + w < gray.shape[1]) & (y + h < gray.shape[0]) & (area >= 2)
    keep &= ~enclosing_lines(stats, gray.shape[1], gray.shape[0])
    keep[0] = False
    mask = keep[lab].astype(np.uint8)
    if not (0.001 if reflow else 0.025) < mask.mean() < 0.47:
        return None
    return mask


def _bands(mask):
    """Require repeated baselines, plausible pitch, consistent height and real ink."""
    h, w = mask.shape
    counts = mask.sum(axis=1)
    active = counts > max(1, 0.032 * w)
    spans = np.flatnonzero(np.diff(np.r_[0, active, 0].astype(int))).reshape(-1, 2)
    lines = []
    for a, b in spans:
        if b - a < max(4, h * 0.025):
            continue
        col = np.flatnonzero(mask[a:b].any(axis=0))
        l, r = int(col[0]), int(col[-1]) + 1
        if r - l < 1.45 * (b - a):
            continue
        lines.append((l, int(a), r, int(b)))
    if not 2 <= len(lines) <= 30:
        return None
    l, y, r, t = np.array(lines).T
    heights = t - y
    em = float(np.median(heights))
    if (
        min(heights) < em * 0.55
        or max(heights) > em * 1.62
        or np.median(r - l) < 2.35 * em
        or np.max(y[1:] - t[:-1]) > em * 1.25
        or t[-1] - y[0] < h * 0.33
    ):
        return None
    if min(np.ptp(l), np.ptp(r), np.ptp((l + r) * 0.5)) > max(1.5 * em, 0.22 * w):
        return None
    coverage = sum(int(counts[a:b].sum()) for a, b in zip(y, t)) / max(1, int(counts.sum()))
    if coverage < 0.85:
        return None
    quality = coverage * len(lines) / (1 + float(np.std(heights)) / em)
    return lines, em, quality


def contiguous_print(image, a, b):
    """Demand a single uninterrupted run of ink when there is no paper owner."""
    down = a["vertical"]
    if min(a["score"], b["score"]) < 0.87 or any(
        len(p["lines"]) < 2 or abs(p["angle"]) > 3 for p in (a, b)
    ):
        return False
    rows = a["lines"] + b["lines"]
    if len(rows) > 24:
        return False
    x, y, r, t = np.asarray([_axes(row, down) for row in rows]).T
    pitch = np.diff((y + t) * 0.5)
    step = float(np.median(pitch))
    if (
        step < 6
        or pitch.min() < 0.73 * step
        or pitch.max() > 1.27 * step
        or np.ptp((x + r) * 0.5) > step * 0.85
        or np.ptp(t - y) > 0.56 * step
    ):
        return False
    l, u, right, bottom = _bounds(rows)
    if (right - l) * (bottom - u) > 750_000:
        return False
    crop = image[u:bottom, l:right]
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY) if crop.ndim == 3 else crop
    plane = gray.T[::-1] if down else gray
    tone = float(np.median(plane))
    if 78 < tone < 177:
        return False
    # Inspect the raw projection. Component filtering could delete a frame
    # or a separator and turn two independent speakers into a single line.
    ink = plane < tone - 55 if tone >= 177 else plane > tone + 55
    bands = _bands(ink)
    if not bands or len(bands[0]) != len(rows):
        return False
    _, top, _, end = np.asarray(bands[0]).T
    centers = (top + end) * 0.5
    boundary = len(a["lines"])
    seam = ink[end[boundary - 1] : top[boundary]].sum(1)
    return bool(
        np.all(np.abs(np.diff(centers) - step) < 0.20 * step)
        and np.ptp(end - top) <= 0.31 * step
        and np.all(np.abs(centers + y.min() - (y + t) * 0.5) < 0.29 * step)
        and seam.size
        and seam.min() == 0
        and seam.sum() <= 0.04 * plane.shape[1]
        and not np.any(ink.sum(1) > plane.shape[1] * 0.85)
    )


def _project(img, box, *, tilted=False, angle_hint=None):
    x, y, r, t = box
    w, h = r - x, t - y
    if min(w, h) < 16 or w * h > 1_000_000 or h < 0.36 * w or h > 2.45 * w:
        return None
    gray = cv2.cvtColor(img[y:t, x:r], cv2.COLOR_RGB2GRAY)
    ink = _ink(gray)
    if ink is None:
        return None
    best = None
    # Only try angles for overlapping baselines. Rotate the binary thumbnail
    # during the search, and the source just once for recognition.
    pad = math.ceil(0.17 * max(h, w)) if tilted else 0
    shape = w + 2 * pad, h + 2 * pad
    angles = range(-16, 17, 2) if tilted else (0,)
    if tilted and angle_hint is not None:
        angles = (angle_hint - 2, angle_hint, angle_hint + 2)
    for angle in angles:
        mat = cv2.getRotationMatrix2D((w * 0.5, h * 0.5), angle, 1)
        mat[:, 2] += pad
        mask = cv2.warpAffine(ink, mat, shape, flags=cv2.INTER_NEAREST) if tilted else ink
        bands = _bands(mask)
        if not bands:
            continue
        lines, em, score = bands
        if tilted:
            score *= 1 + float(np.var(mask.sum(axis=1))) / (w * w)
        if best is None or score > best[0]:
            best = score, angle, mat, lines, em
    if best is None:
        return None
    _, angle, mat, lines, em = best
    inv = cv2.invertAffineTransform(mat)
    out = []
    for l, a, s, b in lines:
        pts = np.array([(l, a), (l, b), (s, a), (s, b)]) @ inv[:, :2].T + inv[:, 2]
        low, top = np.floor(pts.min(axis=0)).astype(int)
        high, end = np.ceil(pts.max(axis=0)).astype(int)
        out.append(
            [
                int(x + max(0, low - 1)),
                int(y + max(0, top - 1)),
                int(x + min(w, high + 1)),
                int(y + min(h, end + 1)),
            ]
        )
    result = dict(
        lines=out,
        box=_bounds(out),
        vertical=False,
        angle=angle,
        recovered=True,
        line_height=round(em + 2),
    )
    if tilted:
        rotated = cv2.warpAffine(img[y:t, x:r], mat, shape, borderMode=cv2.BORDER_REPLICATE)
        result["_patches"] = [
            rotated[max(0, a - 2) : b + 2, max(0, l - 2) : s + 2].copy() for l, a, s, b in lines
        ]
    return result


def print_rows(img, block):
    """Recover reliable baselines for reflow only. Never rewrite stored OCR geometry."""
    lines = block.get("lines") or [block["box"]]
    if len(lines) != 1 or block.get("angle") or block.get("manual_box") or block.get("paragraph"):
        return None
    x, y, r, d = lines[0]
    w, h = r - x, d - y
    if min(w, h) < 36 or min(x, y) < 0 or r > img.shape[1] or d > img.shape[0] or w * h > 1_000_000:
        return None
    down = block.get("vertical")
    if down:
        w, h = h, w
    if h < 0.36 * w or h > 2.45 * w:
        return None
    crop = img[y:d, x:r]
    gray = crop if crop.ndim == 2 else cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    mask = _ink(gray.T if down else gray, reflow=True)
    if mask is None:
        return None
    measured = _bands(mask)
    if measured:
        rows = measured[0]
    else:
        # A single compact line surrounded by broad, empty margins.
        l, t, span, height = cv2.boundingRect(mask)
        if (
            span < 1.9 * height
            or height > h * 0.47
            or height < 6
            or not 0.055 < mask.sum() / (span * height) < 0.52
        ):
            return None
        rows = [(l, t, l + span, t + height)]
    result = []
    for l, t, right, bottom in rows:
        if down:
            result.append([x + t - 1, y + l - 1, x + bottom + 1, y + right + 1])
        else:
            result.append([x + l - 1, y + t - 1, x + right + 1, y + bottom + 1])
    return result[::-1] if down else result


def ordered_lines(lines, vertical=False):
    """Sort by baseline. Horizontally overlapping words cannot share a line."""
    if vertical:
        return sorted(lines, key=lambda box: -box[2])
    rows = []
    for box in sorted(lines, key=lambda z: z[1] + z[3]):
        l, y, r, t = box
        if rows:
            a = rows[-1][0]
            offset = abs(y + t - a[1] - a[3]) / 2
            if offset < 0.38 * min(t - y, a[3] - a[1]) and all(
                min(r, b[2]) - max(l, b[0]) < 0.12 * min(r - l, b[2] - b[0]) for b in rows[-1]
            ):
                rows[-1].append(box)
                continue
        rows.append([box])
    return [box for row in rows for box in sorted(row, key=lambda z: z[0])]


def _column(mask, offset, vertical):
    """Extract a complete stack. A missed short row cancels the proposed split."""
    x, y, w, h = cv2.boundingRect(mask)
    if min(w, h) < 15:
        return None
    cut = mask[y : y + h, x : x + w]
    bands = _bands(cut)
    if not bands:
        return None
    rows, em, _ = bands
    if em < 5 or any(
        not 0.82 * em < ((c + d) - (a + b)) / 2 < 2.2 * em
        for (_, a, _, b), (_, c, _, d) in zip(rows, rows[1:])
    ):
        return None
    free = cut.copy()
    result = []
    for l, top, r, end in rows:
        free[max(0, top - 1) : end + 1] = 0
        a = int(x + l + offset[0] - 1)
        b = int(y + top + offset[1] - 1)
        c = int(x + r + offset[0] + 1)
        d = int(y + end + offset[1] + 1)
        result.append([b, a, d, c] if vertical else [a, b, c, d])
    if free.sum() > max(3, 0.07 * em**2):
        return None
    return (result[::-1] if vertical else result), em


def separate_print(image, first, second):
    """Redistribute print across overlapping detectors sharing one paper region."""
    # Only a unique blank gutter between complete stacks can move a row
    # across boxes. Whole-page reading direction never decides ownership.
    pair = first, second
    vertical = first["vertical"]
    if vertical != second["vertical"] or any(
        b.get("manual")
        or b.get("manual_box")
        or b.get("paragraph")
        or b.get("decorated")
        or b.get("stack_parent")
        or b.get("artwork")
        or abs(b.get("angle", 0)) >= 3
        for b in pair
    ):
        return None
    outer = _bounds([b["box"] for b in pair])
    x, y, r, d = outer
    if min(r - x, d - y) < 38 or (r - x) * (d - y) > 900_000:
        return None
    pad = max(2, min(10, round(min(r - x, d - y) * 0.03)))
    x, y = max(0, x - pad), max(0, y - pad)
    gray = cv2.cvtColor(image[y : d + pad, x : r + pad], cv2.COLOR_RGB2GRAY)
    plane = _ink(gray.T if vertical else gray)
    if plane is None:
        return None
    axis = int(vertical)
    origins = sorted(pair, key=lambda b: sum(b["box"][axis::2]))
    mid = [sum(b["box"][axis::2]) / 2 for b in origins]
    along, across = (y, x) if vertical else (x, y)
    cols = np.flatnonzero(plane.any(0))
    candidate = None
    for k in np.flatnonzero(np.diff(cols) >= max(5, plane.shape[1] * 0.024)):
        gap = int(cols[k + 1] - cols[k] - 1)
        cut = int((cols[k] + cols[k + 1] + 1) // 2)
        if not mid[0] < along + cut < mid[1]:
            continue
        parts = (
            _column(plane[:, :cut], (along, across), vertical),
            _column(plane[:, cut:], (along + cut, across), vertical),
        )
        if not all(parts):
            continue
        small, large = sorted(em for _, em in parts)
        if gap < 0.50 * small or large > small * 1.58 or mid[1] - mid[0] < small * 1.8:
            continue
        resolved = []
        for b, (lines, em) in zip(origins, parts):
            # Most of the print must be anchored inside its own proposal.
            # A neighbouring box can own a misplaced end row, not an entire run.
            l, top, right, end = b["box"]
            supported = sum(
                max(0, min(right, c) - max(l, a)) * max(0, min(end, t) - max(top, u))
                >= 0.70 * (c - a) * (t - u)
                for a, u, c, t in lines
            )
            if supported < 0.60 * len(lines):
                break
            resolved.append(
                dict(
                    _stack(b, lines), recovered=True, line_height=round(em + 2), stack_parent=outer
                )
            )
        if len(resolved) == 2:
            if candidate is not None:
                return None
            candidate = resolved if origins[0] is first else resolved[::-1]
    return candidate


def paper_mask(gray, zone, box):
    """Return the silhouette of the paper surrounding the text, including glyph holes.

    Input polarity has already been normalized to dark print on light paper.
    The mask is only for recognition. It must never be used for erasure.
    """
    x, y = zone[:2]
    l, t, r, b = box
    a = slice(max(0, t - y), b - y), slice(max(0, l - x), r - x)
    sample = gray[a]
    if not sample.size:
        return None
    median = float(np.median(sample))
    if median < 180:
        return None
    white = gray > max(162, median - 48)
    _, labels = cv2.connectedComponents(white.astype(np.uint8))
    hist = np.bincount(labels[a].ravel())
    hist[0] = 0
    key = int(hist.argmax())
    if not key or hist[key] < sample.size * 0.39:
        return None
    contours, _ = cv2.findContours(
        (labels == key).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    canvas = np.zeros_like(gray)
    cv2.fillPoly(canvas, contours, 1)
    if canvas[a].mean() < 0.89 or canvas.mean() < 0.28:
        return None
    return canvas.astype(bool)


def nested_print(image, outer, inner):
    """Require a single ink stack to account for the entire larger proposal."""
    x, y, r, t = outer
    if min(r - x, t - y) < 38 or (r - x) * (t - y) > 650_000:
        return None
    l, u, s, b = inner
    pad = min(12, max(5, round(0.14 * min(s - l, b - u))))
    zone = [max(x, l - pad), max(y, u - pad), min(r, s + pad), min(t, b + pad)]
    rows = _project(image, zone)
    if not rows:
        return None
    gray = cv2.cvtColor(image[y:t, x:r], cv2.COLOR_RGB2GRAY)
    if np.median(gray) < 128:
        gray = 255 - gray
    paper = paper_mask(gray, outer, inner)
    if paper is None or paper.mean() < 0.50:
        return None
    ink = paper & (gray < 194)
    count = int(ink.sum())
    if count < 50:
        return None
    for a, u, c, d in rows["lines"]:
        ink[u - y : d - y, a - x : c - x] = False
    # One short word or even a separate punctuation mark can invalidate the merge.
    if int(ink.sum()) > min(5, 0.004 * count):
        return None
    return rows


def _neighboring_rows(image, parts):
    """Two overlapping single rows may sit beside a separate projected stack."""
    pair = [p for p in parts if not p.get("recovered") and len(p["lines"]) == 1]
    if len(parts) != 3 or len(pair) != 2 or any(p["vertical"] for p in pair):
        return parts
    ordered = sorted(pair, key=lambda p: p["box"][1])
    a, b = [p["box"] for p in ordered]
    if a[3] <= b[1] or min(a[2], b[2]) - max(a[0], b[0]) < 0.68 * min(a[2] - a[0], b[2] - b[0]):
        return parts
    x, y, r, t = _bounds([a, b])
    zone = [max(0, x - 3), max(0, y - 3), min(image.shape[1], r + 3), min(image.shape[0], t + 3)]
    run = _project(image, zone)
    if not run or len(run["lines"]) != 2:
        return parts
    top, bottom = run["lines"]
    if bottom[1] - top[3] > 0.55 * run["line_height"]:
        return parts
    for (l, u, s, d), (x, y, r, t) in zip(run["lines"], (a, b)):
        if not (y <= u < d <= t and l >= x - 2 and s <= r + 2):
            return parts
    group = dict(pair[0], **run)
    return [group if p is pair[0] else p for p in parts if p is not pair[1]]


def distinct_runs(img, group):
    """Keep an isolated oversized heading or drawn exclamation off regular dialogue."""
    detected = group["lines"]
    if (
        not group.get("ctd")
        or not 3 <= len(detected) <= 24
        or group["vertical"]
        or group.get("angle")
        or group.get("stack_parent")
        or group.get("manual")
        or group.get("manual_box")
        or group.get("recovered")
        or group.get("paragraph")
        or group.get("decorated")
        or group.get("annotation")
    ):
        return [group]
    heights = np.array([d - y for _, y, _, d in detected])
    if max(heights[0], heights[-1]) < 1.78 * np.median(heights):
        return [group]
    l, u, r, d = group["box"]
    if min(r - l, d - u) < 46 or (r - l) * (d - u) > 600000:
        return [group]
    x, y = max(0, l - 6), max(0, u - 6)
    gray = cv2.cvtColor(img[y : d + 6, x : r + 6], cv2.COLOR_RGB2GRAY)
    if np.median(gray) < 128:
        gray = 255 - gray
    paper = paper_mask(gray, [x, y, r + 6, d + 6], group["box"])
    if paper is not None:
        gray[~paper] = 255
    mask = _ink(gray)
    if mask is None:
        return [group]
    active = mask.sum(1) > max(1, round(0.012 * mask.shape[1]))
    spans = [
        (int(a), int(b))
        for a, b in np.flatnonzero(np.diff(np.r_[0, active, 0].astype(int))).reshape(-1, 2)
        if b - a >= 5
    ]
    if not 3 <= len(spans) <= 24:
        return [group]
    lead = spans[0][1] - spans[0][0] > spans[-1][1] - spans[-1][0]
    top, bottom = spans[0 if lead else -1]
    ordinary = spans[1:] if lead else spans[:-1]
    em = float(np.median([b - a for a, b in ordinary]))
    gap = ordinary[0][0] - bottom if lead else top - ordinary[-1][1]
    if em < 8 or bottom - top < 2.5 * em or gap < 0.40 * em:
        return [group]
    data = _bands(mask[ordinary[0][0] : ordinary[-1][1]])
    if not data or len(data[0]) != len(ordinary):
        return [group]
    origin = ordinary[0][0]
    lines = [
        [x + a - 1, y + origin + b - 1, x + c + 1, y + origin + e + 1] for a, b, c, e in data[0]
    ]
    cols = np.flatnonzero(mask[top:bottom].any(0))
    large = [x + int(cols[0]) - 1, y + top - 1, x + int(cols[-1]) + 2, y + bottom + 1]
    if large[2] - large[0] < (0.85 if gap > em else 1.05) * (bottom - top):
        return [group]
    leftover = mask.copy()
    for a, b, c, e in [*lines, large]:
        if not any(
            max(0, min(c, s) - max(a, z)) * max(0, min(e, h) - max(b, k))
            >= 0.75 * (c - a) * (e - b)
            for z, k, s, h in detected
        ):
            return [group]
        leftover[b - y : e - y, a - x : c - x] = 0
    if leftover.sum() > 0.01 * mask.sum():
        return [group]
    main = dict(
        _stack(group, lines), recovered=True, line_height=round(em + 2), stack_parent=group["box"]
    )
    accent = dict(_stack(group, [large]), _expressive=True, stack_parent=group["box"])
    return [accent, main] if lead else [main, accent]


def refine(img, group):
    """Recover stacked text mislabeled as a single line before the batched OCR pass."""
    if group.get("manual") or group.get("manual_box") or abs(group.get("angle", 0)) > 8:
        return [group]
    lines = group["lines"]
    pockets = lobes(img, group)
    if pockets:
        return [dict(_stack(group, rows), lobe=True) for rows in pockets]
    offset = _staggered(group)
    if offset:
        return offset
    if group.get("ctd") and len(lines) <= 3 and not (group["vertical"] and len(lines) > 1):
        # Probe offset mini-paragraphs separately. A whole-box projection would
        # span both bubbles and include drawing between them.
        x, y, r, t = group["box"]
        staggered = len(lines) > 1 and np.ptp([(a + c) / 2 for a, b, c, d in lines]) > 0.22 * (
            r - x
        )
        candidates = lines if staggered else [group["box"]]
        refined = []
        for box in candidates:
            replacement = _project(img, box)
            if replacement is not None and (staggered or len(replacement["lines"]) > len(lines)):
                refined.append(dict(group, **replacement))
            elif staggered:
                refined.append(dict(group, box=box, lines=[box]))
        if any(g.get("recovered") for g in refined):
            if staggered:
                refined = _neighboring_rows(img, refined)
            for g in refined:
                if len(refined) > 1:
                    g["segmented"] = True
            return refined
    result = []
    for part in _lanes(group):
        for item in _variants(part):
            if item.get("annotation"):
                probe = _project(img, item["box"], tilted=True)
                if probe is not None:
                    item.update(probe)
                else:
                    item["uncertain_rows"] = True
            result.append(item)
    return result

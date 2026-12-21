"""Final local check of physically complete print stacks before translation."""

from __future__ import annotations

import re

import cv2
import numpy as np

from . import ocr_review as review
from . import text_regions, vision
from .ownership import fixed


def _separate_print(block, others, extent, bands):
    """A neighbour in an empty corner may intersect the hull, not a read.

    The normalizer pads a crop *after* taking it. Leave an extra safety
    margin for punctuation and keep manual, translated and art bounds hard.
    """
    for other in others:
        if other is block or not vision.overlap(extent, other["box"]):
            continue
        if not bands or fixed(other) or other.get("dst"):
            return False
        for l, t, r, d in bands:
            pad = max(3, min(10, round(min(r - l, d - t) * 0.10)))
            if vision.overlap([l - pad, t - pad, r + pad, d + pad], other["box"]):
                return False
    return True


def _regular(rows, vertical, mask, zone):
    """All strokes must belong to a regular sequence, including very short words."""
    if not 1 <= len(rows) <= 24:
        return False
    x, y = zone[:2]
    ink = mask.copy()
    sizes = [r - l if vertical else d - t for l, t, r, d in rows]
    em = float(np.median(sizes))
    if min(sizes) < max(7, 0.63 * em) or max(sizes) > 1.45 * em:
        return False
    for l, t, r, d in rows:
        section = ink[t - y : d - y, l - x : r - x]
        if not 0.045 < section.mean() < 0.67:
            return False
        columns = np.flatnonzero(section.any(int(vertical)))
        if len(columns) < 2 or np.max(np.diff(columns)) > 1.6 * em:
            return False
        section[:] = 0
    if ink.sum() > min(7, 0.005 * mask.sum()):
        return False
    spans = [(t, -r, d, -l) if vertical else (l, t, r, d) for l, t, r, d in rows]
    starts, tops, ends, bottoms = np.array(spans).T
    return bool(
        np.median(ends - starts) >= 1.95 * em
        and min(np.ptp(starts), np.ptp(ends), np.ptp((starts + ends) * 0.5)) <= 1.55 * em
        and np.all(tops[1:] - bottoms[:-1] <= 1.12 * em)
    )


def _detached(mask, zone, block):
    """Leave distant flecks and separate ellipses alone, outside the new print box."""
    lines = block["lines"]
    if block["vertical"] or len(lines) < 2:
        return mask
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    sizes = [h for _, _, _, h, area in stats[1:] if h >= 5 and area >= 12]
    if len(sizes) < 5 or n > 900:
        return mask
    em = float(np.percentile(sizes, 70))
    if not 7 <= em <= 84:
        return mask
    x, y = zone[:2]
    # Join the letters before testing distance. A detached word with normal
    # height must survive even when every detector missed it.
    pad = max(2, round(0.62 * em))
    kernel = np.ones((2 * pad + 1,) * 2, np.uint8)
    _, clusters = cv2.connectedComponents(cv2.dilate(mask, kernel))
    yy, xx = np.nonzero(mask)
    member = clusters[yy, xx]
    if np.max(member) > 48:
        return mask
    keep = mask.copy()
    for k in np.unique(member):
        which = member == k
        left, top = int(xx[which].min()), int(yy[which].min())
        r, d = int(xx[which].max()) + 1, int(yy[which].max()) + 1
        a = [left + x, top + y, r + x, d + y]
        if any(vision.overlap(a, line) for line in lines):
            continue
        tiny = d - top <= 0.5 * em and r - left <= 2.2 * em
        outside = max(block["box"][0] - a[2], a[0] - block["box"][2]) > 2.4 * em
        if tiny or (
            outside and r - left < 2.1 * em and d - top < 1.9 * em and which.sum() < 0.7 * em**2
        ):
            keep[yy[which], xx[which]] = 0
    return keep


def _print(image, block, others):
    vertical = block["vertical"]
    box = block["box"]
    x, y, r, t = box
    if min(r - x, t - y) < 12 or not 220 <= vision.area(box) <= 640_000:
        return None
    pad = max(5, min(18, round(min(r - x, t - y) * 0.10)))
    zone = vision.clamp(box, image.shape[1], image.shape[0], pad)
    expanded = block.get("ocr_lines", ())
    if expanded:
        # Follow newly found punctuation and words. An outlying, stray speck
        # must be proved to be outside the paper before it can be ignored.
        extension = vision.union([box, *expanded])
        if vision.area(extension) > 1.80 * vision.area(box):
            return None
        zone = vision.clamp(extension, image.shape[1], image.shape[0], pad)
    gray = cv2.cvtColor(vision.crop(image, zone), cv2.COLOR_RGB2GRAY)
    if np.median(gray) < 128:
        gray = 255 - gray
    if np.median(gray) < 178:
        return None
    paper = text_regions.paper_mask(gray, zone, box)
    if paper is None and block.get("bubble"):
        # Coarse detections can include the entire balloon, frame and all.
        dx, dy = (r - x) // 4, (t - y) // 4
        paper = text_regions.paper_mask(gray, zone, [x + dx, y + dy, r - dx, t - dy])
        if paper is not None and np.mean(paper) < 0.40:
            return None
    if paper is not None:
        gray[~paper] = 255
    mask = text_regions._ink(gray)
    if mask is None:
        return None
    mask = _detached(mask, zone, block)
    rows = review._rows(mask, zone, vertical)
    if expanded:
        if any(
            vision.overlap(row, box) < 0.15 * vision.area(row)
            and (
                paper is None
                or np.count_nonzero(
                    vision.crop(
                        mask,
                        [row[0] - zone[0], row[1] - zone[1], row[2] - zone[0], row[3] - zone[1]],
                    )
                )
                >= 3
            )
            for row in expanded
        ):
            return None
    if not _regular(rows, vertical, mask, zone):
        return None
    if len(rows) == 1 and (not block.get("bubble") or len(block["lines"]) != 1):
        return None
    area = vision.union(rows)
    if vision.overlap(box, area) < 0.85 * vision.area(area):
        return None
    if not _separate_print(block, others, area, rows):
        return None
    # A clipped edge is not evidence for dropping a letter or line. Count
    # unassigned ink inside the actual detections, even if filtering removed it.
    missing = (gray < 163) & (mask == 0)
    u, v = zone[:2]
    for l, a, s, b in block["lines"]:
        sl = slice(max(0, a - v), b - v), slice(max(0, l - u), s - u)
        if missing[sl].sum() > max(4, 0.015 * mask[sl].sum()) or not mask[sl].any():
            return None
    # Preserve antialiasing but keep other strokes out of each normalized crop.
    halo = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    gray[halo == 0] = 255
    return gray, zone, rows


def _words(s):
    return "".join(c for c in review.normal(s) if c.isalnum())


def _spacing(text, english):
    """Use word spaces observed by the English reader without changing letters."""
    word, confidence = english
    if confidence < 0.73 or not text.isascii() or not word.isascii():
        return text
    compact = "".join(text.split())
    if compact.casefold() != "".join(word.split()).casefold():
        return text
    pieces = word.split()
    if len(pieces) <= len(text.split()) or any(len(p) == 1 and not p.isalpha() for p in pieces):
        return text
    chars = iter(compact)
    return " ".join("".join(next(chars) for _ in piece) for piece in pieces)


def _anchors(block, rows):
    """A crop that samples other rows or only part of a word is not a complete read."""
    prior = review._aligned_first(block, rows)
    alt = review._aligned_first(block, rows, "_ocr_alts")
    if block["vertical"]:
        return prior, alt
    for i, row in enumerate(rows):
        if not (prior[i] or alt[i]):
            continue
        box = max(block["lines"], key=lambda z: vision.overlap(z, row))
        clipped = vision.overlap(box, row) < 0.92 * vision.area(row)
        bad = any(
            j != i and vision.overlap(box, other) >= 0.18 * vision.area(other)
            for j, other in enumerate(rows)
        )
        if clipped or (bad and not (prior[i] and alt[i] and min(prior[i][1], alt[i][1]) >= 0.8)):
            prior[i] = alt[i] = None
    return prior, alt


def _agreement(first, alt, reads, *, vertical=False):
    """Require independent support. A second threshold alone never beats a disputed word."""
    proposals = [(s, float(c)) for s, c in reads if s.strip() and c >= 0.73]
    if len(proposals) < 2:
        return None
    candidates = []
    for s, c in proposals:
        if c < 0.86 or not _words(s):
            continue
        support = sum(review._print_match(s, t) for t, _ in proposals)
        if support < 2:
            continue
        if len(reads) == 4:
            # Each recognizer must agree on at least one view.
            if not all(
                any(p >= 0.73 and review._print_match(s, word) for word, p in reads[j::2])
                for j in (0, 1)
            ):
                continue
        if any(
            val and val[1] >= 0.86 and _words(val[0]) and _words(val[0]) != _words(s)
            for val in (first, alt)
        ):
            continue
        if any(score >= 0.85 and _words(t) != _words(s) for t, score in proposals):
            continue
        if vertical and first and not review._print_match(s, first[0]):
            continue
        candidates.append((support, c, s))
    if not candidates and len(reads) == 4 and first and first[1] >= 0.86:
        # Both views of a question/exclamation can disagree on the number
        # of dots before the mark. Retain the original punctuation verbatim.
        def question(s):
            return re.sub(r"(?<=[a-z])\.+(?=[!?]+$)", ".", review.normal(s))

        if (
            re.search(r"\.{2,}[!?]+$", first[0])
            and all(c >= 0.82 and question(s) == question(first[0]) for s, c in reads)
            and sum(review._print_match(first[0], s) for s, _ in reads) >= 2
        ):
            return first
    if not candidates:
        return None
    support, c, s = max(candidates)
    if any(v == support and not review._print_match(word, s) for v, _, word in candidates):
        return None
    if first and first[1] >= 0.80 and review._print_match(first[0], s):
        return first
    return s, c


def _confirm_spelling(first, alt, reads):
    """Preserve an existing ordinary word only when both readers repeatedly see it."""
    if not first or not alt or not re.fullmatch(r"[A-Za-z]{3,}[,.]*", first[0]):
        return None
    word = _words(first[0])
    same = _words(alt[0]) == word
    # Disagreement in the original crop requires unanimity in four clean
    # views, a reliable original, and no change to punctuation or short words.
    if not same:
        if (
            len(word) >= 5
            and first[1] >= 0.85
            and len(reads) == 4
            and re.fullmatch(r"[A-Za-z]{5,}", alt[0])
            and all(c >= 0.9 and review._print_match(first[0], s) for s, c in reads)
        ):
            return first
        return None
    if first[1] < 0.65 or min(first[1], alt[1]) < 0.45:
        return None
    if not all(re.fullmatch(r"[A-Za-z]+[,.]*", s) or c < 0.85 for s, c in reads):
        return None
    if any(_words(s) != word and (c >= 0.85 or re.search(r"\d", s)) for s, c in reads):
        return None
    for s, c in sorted(reads, key=lambda v: -v[1]):
        if c < 0.88 or _words(s) != word:
            continue
        if sum(p >= 0.66 and review._print_match(s, t) for t, p in reads) >= 3:
            return s, c
    return None


def _terminal(gray, zone, row, choices):
    """Resolve disagreements about a printed dash or ellipsis using actual end marks."""
    if any(c < 0.73 for _, c in choices):
        return None
    parsed = [re.fullmatch(r"([a-z]{3,})(-|\.*!?)", review.normal(s)) for s, _ in choices]
    if not all(parsed) or len({m[1] for m in parsed}) != 1:
        return None
    x, y = zone[:2]
    l, t, r, d = row
    ink = (gray[t - y : d - y, l - x : r - x] < 155).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    components = sorted((tuple(a) for a in stats[1:] if a[4] > 3), key=lambda a: a[0] + a[2])
    if len(components) < 3:
        return None
    em = d - t
    end = components[-1]
    _, top, width, height, _ = end
    if 0.23 * em < top < 0.61 * em and height < 0.30 * em and width > max(0.53 * em, 2.5 * height):
        suffix = "-"
    else:
        # Italic exclamation marks can have a wide diagonal stem. Require
        # a separate dot underneath before counting it as the final mark.
        px, py, pw, ph, _ = components[-2]
        bang = (
            top <= 0.15 * em
            and width <= 0.56 * em
            and height >= 1.2 * width
            and 0.45 * em < height < 0.8 * em
            and abs(end[0] - px - pw) <= 0.44 * em
            and -0.12 * em <= py - top - height <= 0.28 * em
        )
        if bang:
            components.pop()
        dots = 0
        for _, upper, w, h, _ in reversed(components):
            if upper < 0.58 * em or not (0.09 * em <= h <= 0.38 * em and w <= 0.65 * em):
                break
            dots += 1
        if dots < (3 if bang else 2):
            return None
        suffix = "..!" if bang else ".."
    confirmed = [v for v, m in zip(choices, parsed) if review._print_match(v[0], m[1] + suffix)]
    if len(confirmed) >= 2 and min(c for _, c in confirmed) >= 0.81:
        return max(confirmed, key=lambda v: v[1])
    return None


def _sloping_stack(image, block, others, models):
    """Check a sloping paragraph returned as one line against independent ink bands."""
    from .slanted import isolate

    if (
        block["lang"] != "en"
        or block["vertical"]
        or not block.get("bubble")
        or not 6 < abs(block["angle"]) <= 28
        or len(block["lines"]) != 1
        or not 2200 <= vision.area(block["box"]) <= 450000
    ):
        return False
    x, y, r, d = block["box"]
    l, t, right, bottom = zone = vision.clamp(block["box"], image.shape[1], image.shape[0], 12)
    if any(o is not block and vision.overlap(zone, o["box"]) for o in others):
        return False
    gray = cv2.cvtColor(vision.crop(image, zone), cv2.COLOR_RGB2GRAY)
    if np.median(gray) < 128:
        gray = 255 - gray
    dx, dy = (r - x) // 4, (d - y) // 4
    paper = text_regions.paper_mask(gray, zone, [x + dx, y + dy, r - dx, d - dy])
    if paper is None:
        return False
    gray[~paper] = 255
    trial = text_regions._project(
        cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB),
        [0, 0, right - l, bottom - t],
        tilted=True,
        angle_hint=block["angle"],
    )
    if not trial or not 3 <= len(trial["lines"]) <= 12:
        return False
    lines = [[l + a, t + b, l + c, t + e] for a, b, c, e in trial["lines"]]
    candidate = dict(block, lines=lines, box=vision.union(lines))
    run = isolate(image, candidate)
    if not run:
        return False
    # Do not trust even two matching readings if their masks omit a glyph.
    mark = np.zeros_like(gray)
    u, v = run["offset"]
    m = run["mask"]
    a, b = max(u, l), max(v, t)
    c, e = min(u + m.shape[1], right), min(v + m.shape[0], bottom)
    mark[b - t : e - t, a - l : c - l] = m[b - v : e - v, a - u : c - u]
    remainder = (gray < 144) & (cv2.dilate(mark, np.ones((3, 3), np.uint8)) == 0)
    if remainder.sum() > max(5, 0.004 * np.count_nonzero(mark)):
        return False
    models.check()
    patches = run["patches"]
    first = vision.ctc_batch(patches, models, "en")
    second = vision.ctc_batch(patches, models, "multi")
    if (
        len(first) != len(lines)
        or len(second) != len(first)
        or any(
            not s or c < 0.88 or d < 0.82 or not review._print_match(s, t)
            for (s, c), (t, d) in zip(first, second)
        )
    ):
        return False
    if not any(review._print_match(s, block["src"]) for s, _ in first):
        return False
    text = review._combine(first, "en")
    if not re.search("[a-zA-Z]{2}", text) or vision.JP.search(text):
        return False
    review.accept(block, text, "倾斜逐行复核", np.mean([c for _, c in first]))
    block.update(
        lines=[lines[i] for i in run["order"]],
        box=candidate["box"],
        slant_checked=run["signature"],
        line_height=run["height"],
        recovered=True,
    )
    block.pop("ocr_lines", None)
    block.pop("ocr_evidence", None)
    return True


def _dialogue_context(block, others):
    """Unframed print alone on an illustration may be a credit or title."""
    return block.get("bubble") or (
        len(block["lines"]) >= 2
        and any(
            o is not block
            and o.get("bubble")
            and o.get("ctd")
            and not o.get("artwork")
            and not o.get("decorated")
            and len(o.get("lines", ())) >= 2
            for o in others
        )
    )


def _pair_ink(image, block):
    """Two irregular proposals can contain two printed paragraphs on the same paper."""
    box, lines = block["box"], block["lines"]
    heights = [d - t for _, t, _, d in lines]
    if (
        not 3 <= len(lines) <= 18
        or max(heights) < 1.8 * min(heights)
        or np.ptp([(l + r) / 2 for l, _, r, _ in lines]) < 0.21 * (box[2] - box[0])
        or not 2_500 <= vision.area(box) <= 540_000
    ):
        return
    zone = vision.clamp(box, image.shape[1], image.shape[0], 16)
    x, y = zone[:2]
    gray = cv2.cvtColor(vision.crop(image, zone), cv2.COLOR_RGB2GRAY)
    if np.median(gray) < 128:
        gray = 255 - gray
    # The parent rectangle straddles the neck and may include a label from
    # the panel. Require independent line anchors on a single piece of paper.
    paper = None
    for line in sorted(lines, key=vision.area, reverse=True)[:3]:
        paper = text_regions.paper_mask(gray, zone, line)
        if paper is not None:
            break
    if paper is None or not 0.34 < paper.mean() < 0.92:
        return
    guards, inside = [], []
    for line in lines:
        l, t, r, d = line
        share = paper[t - y : d - y, l - x : r - x].mean()
        if share >= 0.80:
            inside.append(line)
        elif share == 0 and vision.area(line) < 0.05 * vision.area(box):
            guards.append(line)
        else:
            return
    if len(inside) < 2 or len(guards) > 1:
        return
    gray[~paper] = 255
    ink = text_regions._ink(gray)
    if ink is None or ((gray < 163) & (ink == 0)).sum() > 5:
        return
    # A sloping, oversized headline can hang alongside the first printed
    # word. Separate only whole components, retaining a guard for each side.
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    sizes = [h for _, _, _, h, a in stats[1:] if h >= 5 and a >= 10]
    if not 12 <= len(sizes) <= 240:
        return
    em = float(np.median(sizes))
    if not 8 <= em <= 64:
        return
    large = stats[:, 3] > 1.85 * em
    large[0] = False
    if large.any():
        # A single touching pair of printed lines is not an accent. Demand
        # multiple oversized components on a distinctly sloping baseline.
        if (
            large.sum() < 2
            or np.ptp(stats[large, 1]) < 0.55 * em
            or max(stats[large, 3]) < 2.4 * em
        ):
            return
        radius = round(0.30 * em)
        nearby = cv2.dilate(
            large[labels].astype(np.uint8), np.ones((2 * radius + 1,) * 2, np.uint8)
        )
        large[np.unique(labels[nearby > 0])] = True
        large[0] = False
        ink[large[labels]] = 0
    ys = np.flatnonzero(ink.any(1))
    gaps = np.flatnonzero(np.diff(ys) > 1.35 * em)
    if len(gaps) != 1:
        return
    cut = int(ys[gaps[0]] + 1)
    stacks = []
    for plane, top in ((ink[:cut], y), (ink[cut:], y + cut)):
        rows = review._rows(plane, [x, top])
        if not 3 <= len(rows) <= 10 or not _regular(rows, False, plane, [x, top]):
            return
        for row in rows:
            if max(vision.overlap(row, a) for a in inside) < 0.80 * vision.area(row):
                return
        stacks.append(rows)
    a, b = [vision.union(rows) for rows in stacks]
    if any(vision.overlap(q, box) != vision.area(q) for q in (a, b)):
        return
    if abs(a[0] + a[2] - b[0] - b[2]) < 5 * em:
        return
    if large.any():
        parts = [[], []]
        for l, t, w, h, _ in stats[large].tolist():
            if y + t >= a[1] or y + t + h > a[1] + em:
                return
            parts[int(y + t + h + 3 >= a[1])].append([x + l, y + t, x + l + w, y + t + h])
        guards.extend(vision.union(group) for group in parts if group)
    for guard in guards:
        margin = vision.clamp(guard, image.shape[1], image.shape[0], 3)
        if any(vision.overlap(row, margin) for rows in stacks for row in rows):
            return
    return gray, zone, stacks, guards


def _word_with_dash(gray, zone, row, reads, models):
    """Verify a final dash that a recognizer has attached to the preceding letter."""
    possible = [(s, c) for s, c in reads if c >= 0.88 and re.fullmatch(r"[a-zA-Z]{3,}-", s)]
    if not possible:
        return
    text, score = max(possible, key=lambda v: v[1])
    if any(c >= 0.85 and _words(s) != _words(text) for s, c in reads):
        return
    x, y = zone[:2]
    l, t, r, d = row
    ink = (gray[t - y : d - y, l - x : r - x] < 155).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    parts = sorted((p for p in stats[1:].tolist() if p[4] > 3), key=lambda p: p[0] + p[2])
    if len(parts) < 3:
        return
    left, top, width, height, area = parts[-1]
    em = d - t
    if (
        not 0.28 * em <= top < 0.57 * em
        or height > 0.28 * em
        or width < max(0.6 * em, 3 * height)
        or area < 0.65 * width * height
        or max(p[0] + p[2] for p in parts[:-1]) > left
    ):
        return
    models.check()
    patches = [review._normalized(gray, zone, [l, t, l + left, d], False, k) for k in (False, True)]
    for key in ("en", "multi"):
        words = vision.ctc_batch(patches, models, key)
        if len(words) != 2 or not all(
            c >= 0.84 and review.normal(s) == review.normal(text[:-1]) for s, c in words
        ):
            return
    return text, score


def recover_pair(image, b, others, models):
    """Commit a split only when both stacks are complete and independently verified."""
    if (
        b.get("ocr_issue") != "无法确认行列边界"
        or b.get("lang") not in ("en", "ja")
        or not b.get("ctd")
        or b.get("angle")
        or b.get("vertical")
        or b.get("annotation")
        or b.get("stack_parent")
        or b.get("recovered")
        or b.get("manual_dst")
        or b.get("manual")
        or b.get("manual_box")
        or b.get("artwork")
        or b.get("paragraph")
        or b.get("decorated")
        or b.get("dst")
        or not _dialogue_context(b, others)
        or not _separate_print(b, others, b["box"], b.get("lines"))
    ):
        return
    data = _pair_ink(image, b)
    if not data:
        return
    gray, zone, stacks, guards = data
    # Each stack also has a whole-block verification pass. Confirm the final
    # crop boundaries before any recognition work, including newly found ink.
    if not _separate_print(b, others, b["box"], [vision.union(rows) for rows in stacks] + guards):
        return
    common = dict(
        vertical=False,
        angle=0,
        ctd=True,
        dst="",
        segmented=True,
        stack_parent=b["box"],
        lang=b["lang"],
    )
    parts = []
    for rows in stacks:
        box = vision.union(rows)
        chosen = _read_rows(gray, zone, rows, b, models, split=True)
        if not chosen or min(score for _, score in chosen) < 0.85:
            return
        text = review._combine(chosen, b["lang"])
        if b["lang"] == "ja":
            whole, confidence = vision.manga(review._normalized(gray, zone, box, False), models)
            if (
                confidence < 0.80
                or not vision.JP.search(text)
                or not review._print_match(text, whole)
            ):
                return
        elif not re.search(r"[a-zA-Z]{2}", text) or vision.JP.search(text):
            return
        if len(_words(text)) < 5 or not all(_words(word) for word, _ in chosen):
            return
        parts.append(
            dict(
                common,
                box=box,
                lines=rows,
                src=text,
                skip=False,
                reason="",
                score=round(float(np.mean([p for _, p in chosen])), 3),
                line_height=round(np.median([d - t for _, t, _, d in rows])) + 2,
                bubble=True,
                recovered=True,
                ocr_method="分组逐行复核",
            )
        )
    combined = " ".join(p["src"] for p in parts)
    if re.findall(r"\d+", b["src"]) != re.findall(r"\d+", combined) or (
        b["score"] >= 0.78 and len(_words(combined)) < 0.85 * len(_words(b["src"]))
    ):
        return
    for box in guards:
        parts.append(
            dict(
                common,
                box=box,
                lines=[box],
                src="",
                skip=True,
                score=0.0,
                bubble=False,
                artwork=True,
                reason="艺术字保护",
            )
        )
    return parts


def _read_rows(gray, zone, rows, b, models, *, split=False, observations=None):
    lang, vertical = b["lang"], b["vertical"]
    first, alts = _anchors(b, rows)
    if lang == "ja" and len(rows) > 8:
        return None
    models.check()
    patches = [review._normalized(gray, zone, row, vertical) for row in rows]
    a = review._read(patches, models, lang, vertical)
    if lang == "en":
        c = vision.ctc_batch(patches, models, "multi")
    else:
        binary = [review._normalized(gray, zone, row, vertical, True) for row in rows]
        c = review._read(binary, models, lang, vertical)
    if len(a) != len(rows) or len(c) != len(rows):
        if observations:
            observations[1].clear()
        return None
    # Share the scores already computed during the final cross-check, but
    # only with the same pixel-aligned set of rows from the current review.
    passes = observations[1] if observations and observations[0] == rows else None
    if observations and len(observations[0]) != len(rows):
        observations[1].clear()
    if passes is not None:
        passes.extend((a, c))
    chosen = [
        _agreement(orig, alt, (s, t), vertical=vertical)
        for orig, alt, s, t in zip(first, alts, a, c)
    ]
    retry = [i for i, v in enumerate(chosen) if not v]
    if retry and lang == "en":
        models.check()
        # A tall original crop may be a poor veto because it includes the
        # edge of another row. It can still corroborate the very same word.
        aligned = review._aligned_first(b, rows)
        alternatives = review._aligned_first(b, rows, "_ocr_alts")
        binary = [review._normalized(gray, zone, rows[i], False, True) for i in retry]
        other = [vision.ctc_batch(binary, models, key) for key in ("en", "multi")]
        if any(len(r) != len(retry) for r in other):
            if observations:
                observations[1].clear()
            return None
        if passes is not None:
            for values in other:
                aligned_reads = [None] * len(rows)
                for i, value in zip(retry, values):
                    aligned_reads[i] = value
                passes.append(aligned_reads)
        for i, pair in zip(retry, zip(*other)):
            reads = (a[i], c[i], *pair)
            chosen[i] = _agreement(first[i], alts[i], reads)
            if not chosen[i]:
                chosen[i] = _confirm_spelling(aligned[i], alternatives[i], reads)
            if not chosen[i] and all(
                not orig or orig[1] < 0.85 or _words(orig[0]) == _words(a[i][0])
                for orig in (first[i], alts[i])
            ):
                chosen[i] = _terminal(gray, zone, rows[i], reads)
                if split and not chosen[i]:
                    chosen[i] = _word_with_dash(gray, zone, rows[i], reads, models)
    if not all(chosen):
        return None
    if lang == "en":
        chosen = [(_spacing(word, en), score) for (word, score), en in zip(chosen, a)]
    return chosen


def recover(image, b, others, models, observations=None):
    """Run only on disputed local OCR. No remote calls, guesses or partial substitutions."""
    if (
        not (b.get("ocr_issue") or b.get("reason") == "识别存疑")
        or not (b.get("ctd") or b.get("bubble"))
        or b.get("artwork")
        or b.get("manual")
        or b.get("manual_box")
        or b.get("manual_dst")
        or b.get("decorated")
        or b.get("paragraph")
        or b.get("stack_parent")
        or b.get("dst")
        or b.get("annotation")
        or b.get("lang") not in ("en", "ja")
        or b.get("vertical")
        and b["lang"] != "ja"
        or b.get("ocr_issue") in ("本地复核未完成", "本地复核返回行数不符")
    ):
        return False
    if not _dialogue_context(b, others):
        return False
    if abs(b.get("angle", 0)) > 6:
        return _sloping_stack(image, b, others, models)
    data = _print(image, b, others)
    if not data:
        return False
    gray, zone, rows = data
    lang, vertical = b["lang"], b["vertical"]
    chosen = _read_rows(gray, zone, rows, b, models, observations=observations)
    if not chosen:
        return False
    text = review._combine(chosen, lang)
    if lang == "en":
        if not re.search("[a-zA-Z]{2}", text) or vision.JP.search(text):
            return False
    elif not vision.JP.search(text) or not review._print_match(text, b["src"]):
        return False
    old = b["src"]
    # Do not shorten a plausible original or discard digits in a correction.
    if (
        old
        and b["score"] >= 0.78
        and (
            len(_words(text)) < len(_words(old)) * 0.85
            or re.findall(r"\d+", text) != re.findall(r"\d+", old)
        )
    ):
        return False
    if len(rows) == 1 and not review._print_match(text, old):
        return False
    if review._print_match(text, old) and len(old.split()) >= len(text.split()):
        text = old
    review.accept(b, text, "逐行交叉复核", np.mean([score for _, score in chosen]))
    b.pop("ocr_lines", None)
    b.pop("ocr_evidence", None)
    b.update(
        lines=rows,
        box=vision.union(rows),
        recovered=True,
        angle=0,
        line_height=round(np.median([r - x if vertical else t - y for x, y, r, t in rows])) + 2,
    )
    return True

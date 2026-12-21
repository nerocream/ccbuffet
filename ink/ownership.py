"""Resolve local print collisions without changing source boxes or running another model."""
from __future__ import annotations

import cv2
import numpy as np

from .vision import area, clamp, crop, overlap


def fixed(b):
    """User decisions and decorative lettering always retain their original protection."""
    return (
        b.get("manual") or b.get("manual_box") or b.get("manual_dst") or b.get("full_erase")
        or b.get("artwork") or b.get("decorated") or b.get("sound_draw")
        or b.get("annotation") or b.get("kind") in ("标题", "拟声词")
        or b.get("sound") in ("音效", "疑似音效")
        or b.get("reason") in ("手动保留", "艺术字保护", "艺术标题", "重复图案", "拟声词", "音效识别存疑")
    )


def outside(box, window):
    """The parts of a half-open rectangle outside a local, verified opening."""
    if not overlap(box, window):
        return [box]
    l, t, r, d = box
    x, y, a, b = window
    parts = []
    if t < y:
        parts.append([l, t, r, y])
    if b < d:
        parts.append([l, b, r, d])
    if l < x:
        parts.append([l, max(t, y), x, min(d, b)])
    if a < r:
        parts.append([a, max(t, y), r, min(d, b)])
    return parts


def _local(rect, origin, shape, pad=0):
    x, y, r, d = rect
    u, v = origin
    return clamp([x - u, y - v, r - u, d - v], shape[1], shape[0], pad)


def _grow(mask, radius):
    size = 2 * radius + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    return cv2.dilate(mask.view(np.uint8), kernel) != 0


def _contrast(patch, paper, delta):
    """Max-channel distance without allocating a full colour difference map."""
    lo = tuple(int(c) - delta for c in paper)
    hi = tuple(int(c) + delta for c in paper)
    return cv2.inRange(patch, lo, hi) == 0


def _anchored(b, other, component, em, ink, origin):
    """An entire glyph can be swallowed by the edge of a much coarser, failed read.

    Require an independent line, the expected type size, another substantial
    glyph on its baseline, and a displaced, low-confidence neighbour. A high
    OCR score alone never overrides visible strokes.
    """
    if (
        not b.get("bubble") or b.get("score", 0) < 0.82
        or not other.get("ocr_issue") or other.get("score", 1) >= 0.60
        or len(b.get("lines", ())) != 1 or len(b.get("src", "").strip()) < 2
        or area(other["box"]) < 2.5 * area(b["box"])
    ):
        return False
    l, t, r, d = b["lines"][0]
    a, c, w, h = component
    down = b.get("vertical")
    length, thickness = (d - t, r - l) if down else (r - l, d - t)
    if not (0.68 * em <= thickness <= 1.45 * em and length >= 2.0 * em):
        return False
    center = ((2*a + w - l - r) if down else (2*c + h - t - d)) / 2
    if abs(center) > 0.22 * em or not 0.52 * em <= min(w, h) <= 1.2 * em:
        return False
    nx, ny, nr, nd = other["box"]
    if (nr - nx if down else nd - ny) < 2.1 * em:
        return False
    # Look for companion ink outside the contested area, along the same run.
    rest = crop(ink, _local([l, t, r, d], origin, ink.shape)).copy()
    ox, oy = max(l, nx) - l, max(t, ny) - t
    rest[oy:min(d, nd)-t, ox:min(r, nr)-l] = False
    return np.count_nonzero(rest) >= 0.18 * em**2


def _resolve(patch, prob, eraser, b, neighbors, origin, corners):
    """Classify connected marks under an existing eraser on locally flat paper.

    Work only in the padded cutout. Never divide a connected mark between two
    owners. Returning None leaves the caller's original mask untouched.
    """
    em = int(b["em"])
    shape = eraser.shape
    strokes = _contrast(patch, b["paper"], 26)
    moving = eraser != 0
    ink = strokes & moving
    evidence = np.count_nonzero(ink)
    verified = prob > 63
    isolated = len(corners) == len(neighbors)
    if evidence < 12:
        return None
    if isolated:
        # On a detached line the antialiased fringe may be as wide as the
        # stroke. Demand direct support for the dark/light cores, then check
        # proximity per whole component. Never extend the eraser itself.
        core = ink & _contrast(patch, b["paper"], 127)
        strong = np.count_nonzero(core)
        if (strong < max(12, 0.35 * evidence) or np.count_nonzero(core & verified) < 0.90 * strong
                or np.count_nonzero(ink & verified) < 0.50 * evidence):
            return None
    elif np.count_nonzero(ink & verified) < 0.68 * evidence:
        return None
    support = np.zeros(shape, np.uint8)
    for row in b.get("print_lines") or b.get("lines") or [b["box"]]:
        if overlap(row, b["box"]):
            crop(support, _local(row, origin, shape))[:] = 1
    n, labels, stats, _ = cv2.connectedComponentsWithStats(strokes.view(np.uint8))
    if n > 2048:
        return None
    counts = stats[:, 4]
    inside = np.bincount(labels[support != 0], minlength=n)
    claimed = np.bincount(labels[moving], minlength=n)
    learned = np.bincount(labels[verified], minlength=n)
    nearby = np.bincount(labels[_grow(verified, 2)], minlength=n) if isolated else None
    foreign = np.zeros(n, bool)
    # A few pixels past the source are needed for antialiasing and dilation.
    pad = max(2, min(5, round(em * 0.065)))
    window = _local(b["box"], origin, shape, pad)
    u, v = origin
    opening = [window[0]+u, window[1]+v, window[2]+u, window[3]+v]
    allowed = {}
    for other in neighbors:
        peer = other["box"]
        rect = _local(peer, origin, shape)
        region = crop(labels, rect)
        crossed = crop(moving, rect)
        hits = np.unique(region[crossed])
        if len(hits) > 64:
            return None
        share = np.bincount(region.ravel(), minlength=n)
        for k in hits:
            if not k:
                continue
            x, y, w, h, count = (int(z) for z in stats[k])
            # A neighbour's punctuation or letter may have been caught by a
            # two-pixel fringe. Protect that whole mark and its antialiasing.
            if inside[k] <= 0.18 * count and share[k] >= 0.4 * count:
                foreign[k] = True
                continue
            supported = (learned[k] >= 0.30 * count and nearby[k] >= 0.88 * count
                         if isolated else learned[k] >= 0.66 * count)
            if (
                inside[k] < 0.86 * count or not supported
                or claimed[k] < 0.92 * count or count < 3
                or max(w, h) > 1.65 * em or min(w, h) > 1.35 * em
                or min(x, y, shape[1]-x-w, shape[0]-y-h) <= 0
            ):
                return None
            comp = [x+u, y+v, x+u+w, y+v+h]
            rows = other.get("print_lines") or other.get("lines") or [peer]
            separate = id(other) in corners or not any(overlap(comp, line) for line in rows)
            if not separate and share[k] > 0.16 * count and not _anchored(
                b, other, (x+u, y+v, w, h), em, ink, origin
            ):
                return None
        allowed[id(other)] = opening
    # Keep the whole of every neighbouring component, even outside its
    # original rectangle. Never shave through a glyph to create room.
    if foreign.any():
        keep = _grow(foreign[labels], pad)
        if np.any(keep & ink & ~foreign[labels]):
            return None
        moving &= ~keep
    if np.count_nonzero(ink & moving) < 0.65 * evidence:
        return None
    for other in neighbors:
        rect = _local(other["box"], origin, shape)
        for piece in outside(rect, window):
            if crop(ink & moving, piece).any():
                return None
            crop(moving, piece)[:] = False
        # If clipping the foreign mark cleared the conflict, no text may
        # enter that neighbour's rectangle, even on a later planning pass.
        if not crop(moving, rect).any():
            allowed.pop(id(other))
        elif other.get("reason") == "页码或署名":
            return None
    return moving.view(np.uint8) * 255, allowed, pad


class PageGuards(dict):
    """Per-preflight permissions. Never serialize or reuse across pages."""

    def __init__(self):
        super().__init__()
        self.windows = {}
        self.remaining = 1_500_000
        self.trials = 16

    def incomplete(self, patch, prob, block, origin, neighbor):
        """A stroke running out of the cutout can be rejected as a frame.

        Detect a substantial, model-supported missing part in the interior
        of a source line. The usual eraser test cannot see discarded ink.
        """
        prev = self.get(id(block))
        if prev is None or not block.get("flat") or fixed(block) or not block.get("paper"):
            return False
        x, y, keep = prev
        if (x, y) != tuple(origin) or keep.shape != prob.shape:
            return False
        em = block.get("em", 20)
        inset = max(2, round(em * 0.1))
        threshold = max(9, round(0.08 * em**2))
        l, t, r, d = neighbor
        for a, c, u, v in block.get("print_lines") or block.get("lines") or [block["box"]]:
            rect = [max(l, a+inset), max(t, c+inset), min(r, u-inset), min(d, v-inset)]
            if area(rect) < threshold:
                continue
            cut = _local(rect, origin, keep.shape)
            missing = crop(keep, cut) & (crop(prob, cut) > 63)
            if np.count_nonzero(missing) < threshold:
                continue
            sample = crop(patch, cut)[missing].astype(np.int16)
            contrast = np.abs(sample - block["paper"]).max(axis=1)
            if np.count_nonzero(contrast > 45) >= threshold:
                return True
        return False

    def _empty_corner(self, page, block, other):
        """Recognize an isolated line between two perpendicular runs.

        Some automatic regions have only their outer rectangle as line data.
        Require clear paper on every side of the smaller line and independent
        print along both axes of the larger region. The eraser still needs
        segmentation and whole-component agreement for every disputed mark.
        """
        box, peer = block["box"], other["box"]
        if (
            not block.get("ctd") or block.get("score", 0) < 0.82 or not block.get("source_style")
            or len(block.get("lines", ())) != 1 or len(block["src"].strip()) < 2
            or other.get("reason") not in ("识别存疑", "原文待核对", "保留")
            or other.get("print_lines") or other.get("lines") != [peer]
            or area(peer) < 3 * area(box) or area(peer) > min(160_000, self.remaining)
            or overlap(box, peer) != area(box)
        ):
            return False
        # Detector boxes include leading. Prefer measured glyph height for
        # the two projections, but keep the paper gap based on the full row.
        height = block["source_style"].get("height") or block["em"]
        em = max(0.7 * block["em"], min(block["em"], height))
        gap = max(5, round(0.4 * block["em"]))
        l, t, r, d = _local(box, peer[:2], (peer[3] - peer[1], peer[2] - peer[0]))
        if min(l, t, peer[2] - peer[0] - r, peer[3] - peer[1] - d) < gap:
            return False
        self.remaining -= area(peer)
        ink = _contrast(crop(page, peer), block["paper"], 26)
        ink[t:d, l:r] = False
        if ink[t-gap:d+gap, l-gap:r+gap].any():
            return False

        def run(band):
            if band.size == 0:
                return False
            span = np.flatnonzero(band.any(axis=0))
            return (span.size >= em and span[-1] - span[0] >= 1.6 * em
                    and np.count_nonzero(band) >= 0.18 * em**2)

        # Exclude the two corner intersections so that one diagonal mark
        # outside the source cannot count as two independent runs.
        along = ink[:, l-gap:r+gap]
        across = ink[t-gap:d+gap].T
        return ((run(along[:t-gap]) or run(along[d+gap:]))
                and (run(across[:l-gap]) or run(across[r+gap:])))

    def separate(self, page, prob, eraser, block, others, outer):
        if (
            not self.trials or eraser.size > min(self.remaining, 320_000)
            or not 1 <= len(others) <= 3 or fixed(block) or any(fixed(b) or b.get("dst") for b in others)
            or not block.get("flat") or not block.get("paper") or not 9 <= block.get("em", 0) <= 160
            or abs(block.get("angle", 0)) >= 3 or block.get("slant_checked")
            or block.get("balloon_parts") or block.get("paragraph")
            or block.get("score", 0) < 0.68 or not block.get("src", "").strip()
            or not (block.get("bubble") or block.get("balloon") or block.get("source_style"))
        ):
            return None
        self.remaining -= eraser.size
        self.trials -= 1
        corners = {id(b) for b in others if self._empty_corner(page, block, b)}
        result = _resolve(crop(page, outer), prob, eraser, block, others, outer[:2], corners)
        if result is None:
            return None
        clean, allowed, pad = result
        key = id(block)
        # Reflow can extend beyond the eraser cutout. Inspect a bounded
        # margin of actual paper for stray letters, rules and artwork too.
        span = clamp(outer, page.shape[1], page.shape[0], min(96, 2 * int(block["em"])))
        if area(span) > min(self.remaining, 320_000):
            span = outer
        else:
            self.remaining -= area(span)
        pixels = _contrast(crop(page, span), block["paper"], 18)
        inner = crop(pixels, _local(outer, span[:2], pixels.shape))
        inner[clean != 0] = False
        if key in self:
            x, y, prev = self[key]
            if (x, y) != tuple(outer[:2]) or prev.shape != inner.shape:
                return None
            inner |= prev
        self[key] = (*span[:2], _grow(pixels, pad))
        self.windows[key] = allowed
        return clean

"""Measure typography exclusively in the original page, in source pixels."""

from __future__ import annotations

import cv2
import numpy as np


def enclosing_lines(stats, width, height):
    """Find sparse outlines enclosing other marks in an over-wide detection."""
    x, y, w, h, area = stats.T
    frames = (w >= max(36, width * 0.5)) & (h >= max(36, height * 0.5)) & (area < 0.19 * w * h)
    frames[0] = False
    # A thin single letter can itself be a loop. Only treat it as a frame
    # with independent interior marks, not just a hole in the glyph.
    for i in np.flatnonzero(frames):
        inside = (
            (x > x[i]) & (y > y[i]) & (x + w < x[i] + w[i]) & (y + h < y[i] + h[i]) & (area >= 3)
        )
        if not inside.any():
            frames[i] = False
    return frames


def _line(roi):
    # Measure the visible ink rather than detection padding. Dark balloons
    # use the same calculation with the contrast reversed.
    h, w = roi.shape
    if min(w, h) < 5 or max(h, w) > 6000 or w * h > 600_000:
        return None
    paper = float(np.median(roi))
    if 78 < paper < 177:
        return None
    bits = (roi < paper - 70 if paper >= 177 else roi > paper + 70).astype(np.uint8)
    if not 0.016 < bits.mean() < 0.48:
        return None
    n, labels, stats, _ = cv2.connectedComponentsWithStats(bits)
    if n < 2 or n > 1200:
        return None
    x, y, ww, hh, area = stats.T
    good = (area >= 3) & (hh >= max(2, h * 0.1)) & (ww < max(w * 0.96, h * 1.35)) & (hh < 1.1 * h)
    good &= ~((ww > h * 1.9) & (hh < h * 0.28))
    good[0] = False
    bits = good[labels].view(np.uint8)
    if not bits.any():
        return None
    counts = bits.sum(axis=1)
    visible = np.flatnonzero(counts >= max(1, 0.07 * counts.max()))
    if len(visible) < 3:
        return None
    height = int(visible[-1] - visible[0] + 1)
    if height < max(5, h * 0.32) or len(visible) < height * 0.45:
        return None
    # Area / perimeter estimates stroke thickness. It does not change abruptly
    # when the detector includes one extra letter, line or sliver of margin.
    contours, _ = cv2.findContours(bits, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    perimeter = sum(cv2.arcLength(c, True) for c in contours)
    width = 2 * float(bits.sum()) / max(1, perimeter + sum(good) * 3)
    mid = (visible[0] + visible[-1]) * 0.5
    active = bits.any(axis=0)
    columns = np.flatnonzero(active)
    gaps = np.diff(columns) - 1
    gaps = gaps[(gaps > 0) & (gaps < 0.35 * height)]
    spacing = float(np.median(gaps)) if gaps.size >= 3 else 0
    span = int(columns[-1] - columns[0] + 1)
    # Soft coverage discounts anti-aliasing and isolated speckles outside the
    # actual glyphs. Dense Latin capitals and thin kana use the same measure.
    contrast = np.abs(roi[bits != 0].astype(np.float32) - paper)
    coverage = float(contrast.sum()) / (height * span * max(paper, 255 - paper))
    return height, width / height, mid, spacing, span, coverage


def measure(img, b):
    """Estimate a type size, weight and pitch for one run of source lettering."""
    rows = b.get("print_lines") or b.get("lines") or [b["box"]]
    if (
        b.get("manual_box")
        or b.get("sound_draw")
        or b.get("decorated")
        or b.get("paragraph")
        or abs(b.get("angle", 0)) > 8
        or len(rows) > 72
    ):
        return None
    down = b.get("vertical", False)
    values = []
    for x, y, r, t in rows:
        patch = img[max(0, y) : t, max(0, x) : r]
        if patch.size == 0 or patch.size > 1_800_000:
            continue
        gray = patch if patch.ndim == 2 else cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
        found = _line(gray.T if down else gray)
        if found:
            height, ratio, mid, spacing, span, coverage = found
            values.append((height, ratio, mid + (x if down else y), spacing, span, coverage))
    if not values or len(values) * 2 < len(rows):
        return None
    hh, ratios, centers, gaps, spans, coverage = np.asarray(values).T
    height = float(np.median(hh))
    if np.median(np.abs(hh - height)) > 0.24 * height:
        return None
    # Smooth and quantize to avoid large weight jumps near a density cutoff.
    contrast = float(np.median(ratios))
    weight = 10 * round(max(360, min(760, 295 + 1950 * contrast)) / 10)
    style = dict(
        height=round(height, 2), weight=weight, span=round(float(np.quantile(spans, 0.85)), 2)
    )
    if len(values) >= 2 and 0.10 <= np.median(coverage) <= 0.60:
        style["coverage"] = round(float(np.median(coverage)), 3)
    pitch = np.diff(np.sort(centers))
    if pitch.size and np.all((pitch > height * 0.88) & (pitch < height * 2.1)):
        style["pitch"] = round(float(np.median(pitch)), 2)
    if np.count_nonzero(gaps) > 0:
        style["space"] = round(float(np.median(gaps[gaps > 0])), 2)
    return style

"""Conservative page-level reading order. Text orientation and line OCR are independent."""

from __future__ import annotations
import cv2
import numpy as np
from . import vision as v


def _frames(image):
    h, w = image.shape[:2]
    factor = min(1.0, 2200 / max(h, w), 1100 / min(h, w))
    if min(h, w) * factor < 120:
        return []
    small = (
        cv2.resize(image, (round(w * factor), round(h * factor)), interpolation=cv2.INTER_AREA)
        if factor < 1
        else image
    )
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    height, width = gray.shape
    span = max(16, min(width, height) // 12)
    candidates = []
    # Remove isolated letters and short strokes before testing border coverage.
    for plane in (gray < 95, gray > 201):
        binary = np.uint8(plane)
        h_lines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((1, span), np.uint8))
        v_lines = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((span, 1), np.uint8))
        combined = cv2.morphologyEx(h_lines | v_lines, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        contours, _ = cv2.findContours(combined, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        for contour in contours:
            x, y, ww, hh = cv2.boundingRect(contour)
            if (
                min(ww, hh) < 1.7 * span
                or ww * hh < height * width * 0.012
                or ww * hh > height * width * 0.94
            ):
                continue
            if cv2.contourArea(contour) < 0.75 * ww * hh:
                continue
            r, b = x + ww, y + hh
            # A filled area of paper is not by itself a panel. The edges
            # must be actual rules and have a quieter side.
            if np.mean(combined[y:b, x:r]) > 0.6:
                continue
            bands = [h_lines[max(0, t - 3) : t + 3, x:r].max(0).mean() for t in (y, b)]
            bands.extend(v_lines[y:b, max(0, t - 3) : t + 3].max(1).mean() for t in (x, r))
            if min(bands) < 0.68 or sum(bands) < 3.4:
                continue
            candidates.append([round(i / factor) for i in (x, y, r, b)])
    frames = []
    for rect in sorted(candidates, key=v.area):
        if any(v.overlap(rect, p) > 0.65 * v.area(p) for p in frames):
            continue
        frames.append(rect)
    return frames


def _sequence(frames, rtl):
    if len(frames) < 2:
        return frames
    # Use complete horizontal gutters before vertical ones. No split is
    # allowed to cut through another panel.
    for axis in (1, 0):
        ordered = sorted(frames, key=lambda b: b[axis])
        end = ordered[0][axis + 2]
        gaps = []
        for i, rect in enumerate(ordered[1:], 1):
            if rect[axis] >= end - 2:
                gaps.append((rect[axis] - end, i))
            end = max(end, rect[axis + 2])
        if gaps:
            _, cut = max(gaps)
            first, second = ordered[:cut], ordered[cut:]
            if axis == 0 and rtl:
                first, second = second, first
            left = _sequence(first, rtl)
            right = _sequence(second, rtl)
            return left + right if left and right else []
    return []


def order(image, blocks, lang="auto", reading="auto"):
    if len(blocks) < 2 or any(b.get("manual") or b.get("manual_box") for b in blocks):
        return blocks
    for b in blocks:
        b.pop("panel", None)
        b.pop("in_panel", None)
    languages = [
        b.get("lang")
        for b in blocks
        if not b.get("skip") and not b.get("artwork") and not b.get("sound_draw")
    ]
    rtl = reading == "rtl" or (
        reading == "auto"
        and (lang == "ja" or (lang == "auto" and languages.count("ja") > len(languages) / 2))
    )
    fallback = v.reading_order(blocks, rtl)
    frames = _frames(image)
    if not 2 <= len(frames) <= 60:
        return fallback
    by_panel = {}
    unassigned = []
    for block in fallback:
        box = block["box"]
        ratios = [v.overlap(box, r) / max(1, v.area(box)) for r in frames]
        if max(ratios) < 0.88 or sum(vv > 0.12 for vv in ratios) != 1:
            if block.get("skip"):
                unassigned.append(block)
                continue
            return fallback
        by_panel.setdefault(ratios.index(max(ratios)), []).append(block)
    if len(by_panel) < 2:
        return fallback
    sequence = _sequence([frames[i] for i in by_panel], rtl)
    if not sequence:
        return fallback
    ordered = []
    for panel, rect in enumerate(sequence, 1):
        for n, b in enumerate(by_panel[frames.index(rect)], 1):
            b.update(panel=panel, in_panel=n)
            ordered.append(b)
    # Non-dialogue outside a frame keeps its original position in the list.
    reserved = {id(b) for b in unassigned}
    it = iter(ordered)
    return [b if id(b) in reserved else next(it) for b in fallback]

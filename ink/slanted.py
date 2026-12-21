"""Re-read a tilted run of print and isolate the very same strokes for repair."""

from __future__ import annotations

import hashlib

import cv2
import numpy as np

from .text_regions import _bands, _ink


def _letters(plane, pitch):
    # A pale border around an isolated glyph is useful on top of a drawing.
    # Pixels in the surrounding panel are not part of the erasure mask.
    n, labels, stats, _ = cv2.connectedComponentsWithStats((plane < 133).astype("uint8"))
    if not 3 <= n <= 2000:
        return None
    keep = np.zeros(n, bool)
    pad = max(2, round(0.092 * pitch))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * pad + 1,) * 2)
    height, width = plane.shape
    for i, (x, y, w, h, area) in enumerate(stats):
        if (
            not i
            or min(x, y, width - x - w, height - y - h) < 2
            or area < max(3, 0.002 * pitch**2)
            or area > pitch**2 * 1.8
            or h > 1.1 * pitch
            or w > 3.6 * pitch
        ):
            continue
        region = np.s_[max(0, y - pad) : y + h + pad, max(0, x - pad) : x + w + pad]
        core = (labels[region] == i).astype("uint8")
        ring = cv2.dilate(core, kernel) > core
        keep[i] = np.any(ring) and np.mean(plane[region][ring] > 205) > 0.72
    return keep[labels].view(np.uint8)


def isolate(image, block, offset=(0, 0)):
    """Deskew once. Group by rotated centers even when detector boxes intersect."""
    angle = block.get("angle", 0)
    rows = block.get("lines", [])
    if (
        not 3 <= len(rows) <= 18
        or not 3 <= abs(angle) <= 28
        or block.get("vertical")
        or block.get("manual_box")
        or block.get("artwork")
        or block.get("decorated")
        or block.get("paragraph")
        or block.get("sound_draw")
    ):
        return None
    dx, dy = offset
    l, u, r, d = block["box"]
    if min(r - l, d - u) < 30 or (r - l) * (d - u) > 750_000:
        return None
    pad = max(5, min(24, round(0.27 * (d - u) / len(rows))))
    x, y = max(0, l - dx - pad), max(0, u - dy - pad)
    rgb = image[y : d - dy + pad, x : r - dx + pad]
    h, w = rgb.shape[:2]
    if min(h, w) < 30:
        return None
    mat = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1)
    centers = []
    for i, (a, b, c, e) in enumerate(rows):
        X, Y = mat.dot([(a + c) / 2 - dx - x, (b + e) / 2 - dy - y, 1])
        centers.append((Y, X, (c - a) / 2, i))
    centers.sort()
    ys = np.asarray([z[0] for z in centers])
    steps = np.diff(ys)
    pitch = float(np.median(steps))
    if (
        not 12 <= pitch <= 150
        or steps.min() < 0.63 * pitch
        or steps.max() > 1.45 * pitch
        or np.ptp([z[1] for z in centers]) > max(1.6 * pitch, 0.33 * w)
        or any(z[2] < 0.42 * pitch for z in centers)
    ):
        return None
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    tone = float(np.median(gray))
    if 82 < tone < 173:
        return None
    reverse = tone < 128
    plane = cv2.warpAffine(
        255 - gray if reverse else gray, mat, (w, h), borderMode=cv2.BORDER_REPLICATE
    )
    # A small italic note in a balloon often has only one or two blank
    # pixels between characters. On uniform paper use complete ink bands
    # instead of requiring a separate clear border around every glyph.
    plain = _ink(plane) if block.get("bubble") else None
    bands = _bands(plain) if plain is not None else None
    rows_on_paper = None
    if (
        bands
        and len(bands[0]) == len(centers)
        and all(
            abs((t + d) / 2 - cy) < 0.26 * pitch
            and l >= cx - radius - 0.2 * pitch
            and r <= cx + radius + 0.2 * pitch
            for (l, t, r, d), (cy, cx, radius, _) in zip(bands[0], centers)
        )
    ):
        rows_on_paper = bands[0]
    letters = plain if rows_on_paper else _letters(plane, pitch)
    if letters is None:
        return None
    cuts = np.rint(np.r_[ys[0] - pitch / 2, (ys[:-1] + ys[1:]) / 2, ys[-1] + pitch / 2]).astype(int)
    selected = np.zeros_like(letters)
    patches, heights = [], []
    padded = cv2.dilate(letters, np.ones((3, 3), np.uint8))
    cleaned = np.where(padded, plane, 255).astype(np.uint8)
    for j, ((_, cx, radius, _), a, b) in enumerate(zip(centers, cuts, cuts[1:])):
        if rows_on_paper:
            left, a, right, b = rows_on_paper[j]
            zone = np.s_[max(0, a - 1) : b + 1, max(0, left - 1) : right + 1]
        else:
            zone = np.s_[max(0, a) : b, max(0, round(cx - radius)) : round(cx + radius)]
        mask = letters[zone]
        if not mask.size:
            return None
        left, top, width, height = cv2.boundingRect(mask)
        if (
            not 0.29 * pitch <= height <= 1.11 * pitch
            or width < 0.72 * radius
            or not 0.045 < mask.sum() / max(1, width * height) < 0.59
        ):
            return None
        selected[zone] = mask
        cut = cleaned[zone][max(0, top - 1) : top + height + 1, max(0, left - 1) : left + width + 1]
        m = max(1, round(pitch * 0.10))
        view = cv2.copyMakeBorder(cut, m, m, m * 2, m * 2, cv2.BORDER_CONSTANT, value=255)
        patches.append(cv2.cvtColor(view, cv2.COLOR_GRAY2RGB))
        heights.append(height)
    # Project only the components used for recognition back onto source pixels.
    mark = cv2.warpAffine(selected * 255, cv2.invertAffineTransform(mat), (w, h))
    return dict(
        patches=patches,
        signature=hashlib.sha256(mark).hexdigest()[:24],
        order=[z[3] for z in centers],
        height=int(np.median(heights)),
        pitch=round(pitch, 2),
        reverse=reverse,
        mask=mark,
        offset=(x, y),
    )


def ink_mask(image, block, offset):
    """Return no mask if the checked run can no longer be reproduced."""
    result = isolate(image, block, offset)
    if (
        result is None
        or result["height"] != block.get("line_height")
        or result["signature"] != block.get("slant_checked")
    ):
        return None
    x, y = result["offset"]
    mark = result["mask"]
    mask = np.zeros(image.shape[:2], np.uint8)
    mask[y : y + mark.shape[0], x : x + mark.shape[1]] = mark
    radius = max(1, round(0.045 * result["height"]))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1,) * 2)
    mask = cv2.dilate((mask > 10).astype(np.uint8) * 255, kernel)
    paper = 0 if result["reverse"] else 255
    block.update(
        ink=[255 - paper] * 3,
        paper=[paper] * 3,
        em=result["height"],
        weight=480,
        flat=True,
        source_style=dict(height=result["height"], pitch=result["pitch"], weight=480),
    )
    return mask

"""Disambiguate multiple groups of print on connected paper, before any translation."""

from __future__ import annotations

import cv2
import numpy as np

from .source_style import measure


def bounds(rows):
    return [fn(values) for fn, values in zip((min, min, max, max), zip(*rows))]


def _clusters(rows, vertical):
    # Search in baseline coordinates. An indented or very short last row often
    # belongs to the same paragraph; allow it to share just one margin.
    boxes = [(y, x, b, r) if vertical else (x, y, r, b) for x, y, r, b in rows]
    ids = list(range(len(boxes)))
    for i, (l, u, r, d) in enumerate(boxes):
        for j, (x, y, a, b) in enumerate(boxes[:i]):
            if ids[i] == ids[j]:
                continue
            em = max(1, min(d - u, b - y))
            along = min(r, a) - max(l, x)
            across = min(d, b) - max(u, y)
            if across < -0.98 * em:
                continue
            if across < -0.25 * em and max(d - u, b - y) > 1.42 * em:
                continue
            if along < 0.13 * min(r - l, a - x) and (across < 0.6 * em or along < -0.62 * em):
                continue
            ids = [ids[j] if k == ids[i] else k for k in ids]
    return [[row for k, row in zip(ids, rows) if k == owner] for owner in dict.fromkeys(ids)]


def _depth(img, box, rows, em):
    """Use the outer paper boundary only to establish the presence of a neck."""
    x, y, r, b = box
    h, w = img.shape[:2]
    margin = min(512, round(max(em * 6, 0.45 * max(r - x, b - y))))
    l, t = max(0, x - margin), max(0, y - margin)
    patch = img[t : min(b + margin, h), l : min(r + margin, w)]
    if not patch.size or patch.shape[0] * patch.shape[1] > 2_500_000:
        return None
    gray = patch if patch.ndim == 2 else cv2.cvtColor(patch, cv2.COLOR_RGB2GRAY)
    seeds = [(a - l, c - t, z - l, d - t) for a, c, z, d in rows]
    if any(
        a < 0 or c < 0 or z > gray.shape[1] or d > gray.shape[0] or z <= a or d <= c
        for a, c, z, d in seeds
    ):
        return None
    tone = float(np.median([np.median(gray[c:d:2, a:z:2]) for a, c, z, d in seeds]))
    if 65 < tone < 190:
        return None
    plane = (gray >= 204 if tone >= 190 else gray <= 51).astype(np.uint8)
    _, labels = cv2.connectedComponents(plane, connectivity=4)
    owners = set()
    label = None
    for a, c, z, d in seeds:
        crop = labels[c:d, a:z]
        if label is None or np.count_nonzero(crop == label) < 0.26 * crop.size:
            values, counts = np.unique(crop[crop > 0], return_counts=True)
            if not counts.size or counts.max() < 0.26 * crop.size:
                return None
            label = values[counts.argmax()]
            owners.add(label)
    # Fresh OCR already splits most distinct enclosures. A legacy ID can still
    # straddle two balloons whose outlines touch, with a thin wall between them.
    if len(owners) > 8:
        return None
    paper = ((labels == label) if len(owners) == 1 else np.isin(labels, list(owners))).view(
        np.uint8
    )
    if paper[0].any() or paper[-1].any() or paper[:, 0].any() or paper[:, -1].any():
        if len(owners) > 1:
            return None
        # An interrupted boundary is connected to the page. Mask only these
        # printed rows, and require real walls on both sides of the neck.
        for a, c, z, d in seeds:
            plane[max(0, c - 1) : d + 1, max(0, a - 1) : z + 1] = 1
        return None, np.array([l, t]), plane
    contours, _ = cv2.findContours(paper, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if len(contours) != len(owners):
        return None
    solid = cv2.drawContours(np.zeros_like(paper), contours, -1, 1, cv2.FILLED)
    if paper.sum() < solid.sum() * 0.5:
        return None
    return cv2.distanceTransform(solid, cv2.DIST_L2, 5), np.array([l, t]), solid


def _opposing_walls(paper, p, q, em):
    """Verify a waist across the line of centers, even when a wall has a gap."""
    vector = q - p
    normal = np.array([-vector[1], vector[0]]) / np.linalg.norm(vector)
    reach = min(640, int(8 * em))
    cross = np.linspace(p, q, 13)[:, None, :] + normal * np.arange(-reach, reach + 1)[:, None]
    xs, ys = np.rint(cross).astype(int).T
    h, w = paper.shape
    hit = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
    hit &= paper[ys.clip(0, h - 1), xs.clip(0, w - 1)] == 0
    for rays in (hit[reach:], hit[reach::-1]):
        # No hit outside the crop counts as proof of a wall.
        distance = np.where(rays.any(axis=0), rays.argmax(axis=0), 0)
        near, far = distance[:4], distance[-4:]
        if np.count_nonzero(near) < 2 or np.count_nonzero(far) < 2:
            return False
        bowl = min(near.max(), far.max())
        neck = distance[4:9]
        if (
            bowl < 1.05 * em
            or np.any(neck < 0.38 * em)
            or np.count_nonzero(bowl - neck > max(0.12 * bowl, 0.3 * em)) < 2
        ):
            return False
    return True


def lobes(img, block):
    """Return stacks in original text order. Never infer ownership from the translation."""
    rows = block.get("lines") or []
    if (
        not 2 <= len(rows) <= 48
        or block.get("manual_box")
        or block.get("paragraph")
        or block.get("decorated")
        or abs(block.get("angle", 0)) > 8
    ):
        return []
    vertical = block.get("vertical", False)
    parts = _clusters(rows, vertical)
    if not 2 <= len(parts) <= 8:
        return []
    em = float(np.median([r - x if vertical else b - y for x, y, r, b in rows]))
    if em < 5:
        return []
    boxes = np.array([bounds(p) for p in parts])
    centers = (boxes[:, :2] + boxes[:, 2:]) * 0.5
    if np.linalg.norm(np.ptp(centers, axis=0)) < 1.45 * em:
        return []
    result = _depth(img, bounds(rows), rows, em)
    if result is None:
        return []
    depth, offset, paper = result
    centers -= offset
    # Join nearby groups unless a real drop in distance to the wall separates
    # their centers. A single oval has no such depression between two interior points.
    ids = list(range(len(parts)))
    heights = [float(np.median([r - l if vertical else d - t for l, t, r, d in p])) for p in parts]
    metrics = {}

    def separate_print(i, j):
        # Detector padding alone must never create a second voice. Verify a
        # large physical type change on two distinct, well-separated baselines.
        if max(heights[i], heights[j]) < 1.4 * min(heights[i], heights[j]):
            return False
        at = 0 if vertical else 1
        first, second = boxes[i], boxes[j]
        gap = max(first[at], second[at]) - min(first[at + 2], second[at + 2])
        if gap < 0.25 * min(heights[i], heights[j]):
            return False
        for k in (i, j):
            if k not in metrics:
                run = measure(img, dict(lines=parts[k], box=boxes[k], vertical=vertical))
                metrics[k] = run["height"] if run and run.get("space") else 0
        return min(metrics[i], metrics[j]) > 0 and max(metrics[i], metrics[j]) >= 1.45 * min(
            metrics[i], metrics[j]
        )

    for i, p in enumerate(centers):
        for j, q in enumerate(centers[:i]):
            if np.linalg.norm(p - q) > 2.0 * em:
                if depth is not None:
                    x, y = np.rint(np.linspace(p, q, 25)).astype(int).T
                    profile = depth[y, x]
                    tip = min(profile[0], profile[-1])
                    throat = float(np.min(profile[5:20]))
                    if tip > 0.72 * em and tip - throat > max(0.14 * tip, 0.26 * em):
                        continue
                if _opposing_walls(paper, p, q, em):
                    continue
            if depth is not None and separate_print(i, j):
                continue
            ids = [ids[j] if k == ids[i] else k for k in ids]
    if len(set(ids)) < 2:
        return []
    membership = {id(row): k for p, k in zip(parts, ids) for row in p}
    result = [[row for row in rows if membership[id(row)] == k] for k in dict.fromkeys(ids)]
    areas = [bounds(group) for group in result]
    for i, (l, t, r, b) in enumerate(areas):
        for x, y, a, c in areas[:i]:
            if min(a, r) > max(l, x) and min(b, c) > max(t, y):
                return []
    return result

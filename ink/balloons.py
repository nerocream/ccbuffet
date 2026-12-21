"""Infer safe lettering contours from enclosed, nearly uniform paper in a comic page.

Recognition boxes are immutable. The resulting polygons describe *placement* only,
never the area to erase. All public coordinates refer to the original image.
"""

from __future__ import annotations

from collections import defaultdict
from math import sqrt

import cv2
import numpy as np

from . import bubble_parts, source_style
from .text_regions import print_rows

_MAX_PIXELS = 2_600_000


def _eligible(b, source_only=False):
    return not (
        b.get("skip")
        or b.get("slant_checked")
        or b.get("manual_box")
        or b.get("decorated")
        or b.get("paragraph")
        or b.get("sound") in ("音效", "疑似音效")
        or (not source_only and (b.get("kind") in ("拟声词", "标题") or b.get("sound_draw")))
    )


def _area(box):
    x, y, r, t = box
    return max(0, r - x) * max(0, t - y)


def _local(box, x, y):
    return (box[0] - x, box[1] - y, box[2] - x, box[3] - y)


def _crop(array, box, pad=0):
    x, y, r, t = box
    return array[max(0, y - pad) : max(0, t + pad), max(0, x - pad) : max(0, r + pad)]


def _component(labels, box):
    """Look through holes left by ink. Reject ambiguous assignments."""
    roi = _crop(labels, box)
    if min(roi.shape) < 4:
        return None
    step = max(1, int(sqrt(roi.size / 30000)))
    sample = roi[::step, ::step]
    values, counts = np.unique(sample[sample != 0], return_counts=True)
    if not counts.size or counts.max() < sample.size * 0.21:
        return None
    i = int(values[counts.argmax()])
    # Require paper on both sides. A patch of white from just one of two
    # balloons is not evidence for a text detector box spanning their border.
    for half in (
        sample[:, : sample.shape[1] // 2],
        sample[:, sample.shape[1] // 2 :],
        sample[: sample.shape[0] // 2],
        sample[sample.shape[0] // 2 :],
    ):
        if np.count_nonzero(half == i) < 0.095 * half.size:
            return None
    return i


def _covered(box, bounds, area):
    x, y, r, t = box
    l, u, w, h = bounds
    return (
        area >= 0.49 * _area(box)
        and min(x - l, l + w - r) >= -0.14 * (r - x)
        and min(y - u, u + h - t) >= -0.14 * (t - y)
    )


def _partition(rect, anchor, neighbor, shared, margin):
    """Keep the half-plane containing the anchor, including clearance around protected text."""
    if not _area(rect):
        return rect
    ax, ay, ar, at = anchor
    bx, by, br, bt = neighbor
    xgap = max(ax - br, bx - ar)
    ygap = max(ay - bt, by - at)
    # For an overlapping pair, split along the least-overlapping axis.
    axis = int(ygap / max(1, min(at - ay, bt - by)) > xgap / max(1, min(ar - ax, br - bx)))
    out = list(rect)
    if anchor[axis] + anchor[axis + 2] <= neighbor[axis] + neighbor[axis + 2]:
        edge = neighbor[axis]
        if shared:
            edge = min(edge, (edge + anchor[axis + 2]) // 2)
        out[axis + 2] = min(rect[axis + 2], edge - margin)
    else:
        edge = neighbor[axis + 2]
        if shared:
            edge = max(edge, (edge + anchor[axis] + 1) // 2)
        out[axis] = max(rect[axis], edge + margin)
    return out


def _body(paper, em, rectangular, shared=False):
    """Distance-based opening trims tails without a large structuring element."""
    h, w = paper.shape
    pad = max(3, round(min(em * 0.42, 0.061 * min(h, w))))
    depth = cv2.distanceTransform(np.pad(paper, 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    radius = float(depth.max())
    if radius < pad + 4:
        return None
    trim = max(pad, radius * (0.26 if rectangular else 0.54))
    core = depth >= trim
    n, _, stats, _ = cv2.connectedComponentsWithStats(core.astype(np.uint8))
    # Multiple substantial cores after removing narrow necks are ambiguous.
    if not shared and n > 2 and np.count_nonzero(stats[1:, 4] > np.max(stats[1:, 4]) * 0.10) > 1:
        return None
    to_core = cv2.distanceTransform((~core).astype(np.uint8), cv2.DIST_L2, 5)
    opened = (depth >= pad) & (to_core <= trim - pad)
    return opened.astype(np.uint8), pad


def _shape(zone, anchor, offset, scale, group, pad):
    """Keep the component anchored to the original text and reject unsafe simplification."""
    contours, _ = cv2.findContours(zone, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    chain = max(contours, key=cv2.contourArea)
    if cv2.contourArea(chain) < max(135, 0.52 * _area(anchor)):
        return None
    poly = cv2.approxPolyDP(chain, min(2.5, pad * 0.25), True)
    if not 3 <= len(poly) <= 180:
        return None
    # A single polygon cannot encode holes. Reject islands or an accidental
    # bridge across a concavity rather than filling in non-paper pixels.
    proof = np.zeros_like(zone)
    cv2.fillPoly(proof, [poly], 1)
    if np.any(proof > cv2.dilate(zone, np.ones((3, 3), np.uint8))):
        return None
    if _crop(proof, anchor).sum() < 0.56 * _area(anchor):
        return None
    depth = cv2.distanceTransform(np.pad(proof, 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    m = cv2.moments(depth)
    if m["m00"] <= 0:
        return None
    x, y = [round(m[name] / m["m00"]) for name in ("m10", "m01")]
    if depth[y, x] < 0.58 * depth.max():
        return None
    origin = np.asarray(offset, dtype=np.float64)
    vertices = np.rint((poly[:, 0] + origin + 0.5) / scale - 0.5).astype(int)
    center = np.rint((np.array([x, y]) + origin + 0.5) / scale - 0.5).astype(int)
    bounds = [*vertices.min(axis=0).tolist(), *(vertices.max(axis=0) + 1).tolist()]
    return {"group": group, "bounds": bounds, "poly": vertices.tolist(), "center": center.tolist()}


def _distribute(rgb, component, origin, indices, boxes, lines, scale, group):
    h, w = component.shape
    contours, _ = cv2.findContours(component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return {}
    outline = max(contours, key=cv2.contourArea)
    solid = np.zeros_like(component)
    cv2.drawContours(solid, [outline], -1, 1, cv2.FILLED)
    compactness = solid.mean()
    if compactness < 0.36 or component.sum() < solid.sum() * 0.45:
        return {}
    # Rectangular white comic panels are easy to confuse with speech bubbles.
    area = sum(_area(boxes[i]) for i in indices)
    if compactness > 0.94 and area < 0.11 * w * h:
        return {}
    if area < 0.006 * w * h:
        return {}
    local = {i: _local(box, *origin) for i, box in boxes.items()}
    if any(_crop(solid, local[i]).sum() < 0.78 * _area(local[i]) for i in indices):
        return {}
    em = float(np.median([size for i in indices for _, size in lines[i]]))
    known = np.zeros_like(component)
    for i in indices:
        for line, size in lines[i]:
            _crop(known, _local(line, *origin), max(2, round(size * 0.09)))[:] = 1
    # Mask only ink belonging to measured lines. Illustrations, missed text,
    # marks and other blocked regions must not become usable interior.
    unknown = solid & ~(component | known)
    obstacles = []
    if np.any(unknown):
        count, marks = cv2.connectedComponents(unknown)
        if count > 1024:
            return {}
        sizes = np.bincount(marks.ravel())
        significant = np.flatnonzero(sizes[1:] >= max(3, int(0.00002 * w * h))) + 1
        if len(significant) > 20:
            return {}
        for mark in significant:
            x, y, rw, rh = cv2.boundingRect((marks == mark).view(np.uint8))
            obstacles.append((x, y, x + rw, y + rh))
    step = max(1, int(sqrt(w * h / 8000)))
    mask = (component[::step, ::step] > 0) & (known[::step, ::step] == 0)
    samples = rgb[::step, ::step][mask]
    if samples.size < 30 or np.max(np.std(samples, axis=0)) > 15:
        return {}
    body = _body(solid, em, compactness > 0.89, len(indices) > 1)
    if body is None:
        return {}
    usable, pad = body
    active = set(indices)
    result = {}
    for i in indices:
        anchor = local[i]
        rect = (0, 0, w, h)
        for j, other in local.items():
            if j == i or not _crop(usable, other, pad).any():
                continue
            rect = _partition(rect, anchor, other, j in active, max(2, pad // 2))
        for obstacle in obstacles:
            if _crop(usable, obstacle, pad).any():
                rect = _partition(rect, anchor, obstacle, False, pad)
        if _area(rect) < 0.55 * _area(anchor):
            continue
        l, u, r, t = rect
        view = usable[u:t, l:r]
        data = _shape(view, _local(anchor, l, u), (origin[0] + l, origin[1] + u), scale, group, pad)
        if data is not None:
            original = boxes[i]
            far = (
                abs((original[0] + original[2]) * 0.5 - origin[0] - w * 0.5) > w * 0.24
                or abs((original[1] + original[3]) * 0.5 - origin[1] - h * 0.5) > h * 0.24
            )
            if len(indices) > 1 or (far and len(lines[i]) > 1):
                _anchor(data, boxes[i], scale, pad)
            result[i] = data
    return result


def _find(rgb, plane, boxes, lines, scale, tone):
    # Halftones can create hundreds of thousands of islands. Avoid allocating
    # statistics per island per OpenCV worker. Only measure labels under text.
    _, labels = cv2.connectedComponents(plane, connectivity=4)
    height, width = labels.shape
    groups = defaultdict(list)
    for i in lines:
        label = _component(labels, boxes[i])
        if label is not None:
            groups[label].append(i)
    found = {}
    for label, indices in groups.items():
        mask = (labels == label).view(np.uint8)
        bounds = x, y, w, h = cv2.boundingRect(mask)
        if x <= 0 or y <= 0 or x + w >= width or y + h >= height or min(w, h) < 20:
            continue
        component = mask[y : y + h, x : x + w]
        area = cv2.countNonZero(component)
        if area < 0.31 * w * h:
            continue
        indices = [i for i in indices if _covered(boxes[i], bounds, area)]
        if not indices:
            continue
        group = f"{tone}.{x}.{y}.{w}.{h}"
        roi = rgb[y : y + h, x : x + w]
        found.update(_distribute(roi, component, (x, y), indices, boxes, lines, scale, group))
    return found


def _anchor(data, box, scale, pad):
    x, y, r, t = box
    source = (np.array([(x + r) / 2, (y + t) / 2]) + 0.5) / scale - 0.5
    preferred = 0.85 * source + 0.15 * np.array(data["center"])
    if cv2.pointPolygonTest(np.int32(data["poly"]), tuple(map(float, preferred)), True) > pad:
        data["center"] = np.rint(preferred).astype(int).tolist()


def _source_zone(gray, boxes, lines, scale, i, enclosure, margins, *, singleton=False):
    """Limit a recovered stack to its own paper, including open and joined balloons.

    A measured enclosure remains a hard upper bound. If tracing failed, use a
    small uniform neighbourhood of the observed ink, never the connected panel.
    """
    x, y, r, t = box = boxes[i]
    height, width = gray.shape
    em = float(np.median([size for _, size in lines[i]]))
    if (len(lines[i]) < 2 and not singleton) or em < 5 or _area(box) > 1_000_000:
        return None
    margin = margins[i]
    pad = max(2, round(0.14 * em))
    rect = (max(0, x - margin), max(0, y - margin), min(width, r + margin), min(height, t + margin))
    for j, other in boxes.items():
        # Adjacent local margins can overlap even when neither reaches the
        # other's text. Partition the shared whitespace before making polygons.
        reach = margins.get(j, 0)
        if (
            j != i
            and rect[0] < other[2] + reach
            and other[0] - reach < rect[2]
            and rect[1] < other[3] + reach
            and other[1] - reach < rect[3]
        ):
            rect = _partition(rect, box, other, j in lines, pad)
    if _area(rect) < 0.68 * _area(box):
        return None
    l, u, right, bottom = rect
    patch = gray[u:bottom, l:right]
    anchor = _local(box, l, u)
    if enclosure:
        poly = np.rint((np.asarray(enclosure["poly"]) + 0.5) * scale - 0.5).astype(np.int32)
        zone = cv2.fillPoly(np.zeros_like(patch), [poly - (l, u)], 1)
    else:
        paper = float(np.median(gray[y:t, x:r]))
        if 48 < paper < 207:
            return None
        zone = (np.abs(patch.astype(np.int16) - paper) < 38).astype(np.uint8)
        if _crop(zone, anchor).mean() < 0.54:
            return None
        # Ignore only ink inside detected rows. Unknown drawings and the nearest
        # panel edges still constrain the polygon, including its safety margin.
        for line, _ in lines[i]:
            _crop(zone, _local(line, l, u))[:] = 1
        zone = cv2.erode(zone, np.ones((2 * pad + 1,) * 2, np.uint8), borderValue=0)
    name = enclosure["group"] if enclosure else f"local.{x}.{y}.{r}.{t}"
    data = _shape(zone, anchor, (l, u), scale, name, pad)
    if data:
        # The ink center is more informative than the centroid of a large lobe.
        _anchor(data, box, scale, pad)
        data["local"] = True
    return data


def _bridge(rgb, gray, boxes, lines, scale, i):
    """Close only short interruptions in an analysis copy, never on the page."""
    x, y, r, t = box = boxes[i]
    em = float(np.median([s for _, s in lines[i]]))
    if em < 7 or _area(box) > 800_000:
        return None
    h, w = gray.shape
    pad = min(360, max(30, round(4.5 * em)))
    l, u = max(0, x - pad), max(0, y - pad)
    q = gray[u : min(h, t + pad), l : min(w, r + pad)]
    if q.size > 1_600_000:
        return None
    value = np.median(gray[y:t:2, x:r:2])
    if 65 < value < 190:
        return None
    bright = value >= 190
    other = (q < 204 if bright else q > 51).astype(np.uint8)
    length = min(15, 2 * round(em * 0.18) + 1)
    walls = other.copy()
    for a, _ in lines[i]:
        _crop(walls, _local(a, l, u), 1)[:] = 0
    border = other.copy()
    eye = np.eye(length, dtype=np.uint8)
    for k in (
        np.ones((1, length), np.uint8),
        np.ones((length, 1), np.uint8),
        eye,
        eye[::-1].copy(),
    ):
        border |= cv2.morphologyEx(
            walls, cv2.MORPH_CLOSE, k, borderType=cv2.BORDER_CONSTANT, borderValue=0
        )
    for a, _ in lines[i]:
        loc = _local(a, l, u)
        _crop(border, loc, 1)[:] = _crop(other, loc, 1)
    if np.array_equal(border, other):
        return None
    _, label = cv2.connectedComponents(1 - border, connectivity=4)
    index = _component(label, _local(box, l, u))
    if index is None:
        return None
    patch = (label == index).view(np.uint8)
    a, c, ww, hh = cv2.boundingRect(patch)
    if min(a, c, patch.shape[1] - a - ww, patch.shape[0] - c - hh) < 1 or min(ww, hh) < 20:
        return None
    component = patch[c : c + hh, a : a + ww]
    origin = (l + a, u + c)
    area = cv2.countNonZero(component)
    if area < 0.36 * ww * hh or not _covered(box, (*origin, ww, hh), area):
        return None
    # Restrict bridges to the perimeter. A new patch away from it might be a
    # closing between characters or nearby line art, not a real balloon.
    ring = cv2.dilate(patch, np.ones((3, 3), np.uint8)) > patch
    changed = ring & (border != other)
    if not np.any(changed) or int(changed.sum()) > max(length * 4, ring.sum() * 0.075):
        return None
    name = "arc.{}.{}.{}.{}".format(*origin, ww, hh)
    roi = rgb[u + c : u + c + hh, l + a : l + a + ww]
    found = _distribute(roi, component, origin, [i], boxes, lines, scale, name).get(i)
    if found:
        found["bridged"] = True
    return found


def _assign(blocks, candidates, shape, scale):
    # A dark inset inside a light panel can have its own text. Check the two
    # independently traced layers together, giving the smaller enclosure priority.
    if not candidates:
        return
    used = np.zeros(shape, np.uint8)
    for i, data in sorted(candidates.items(), key=lambda pair: _area(pair[1]["bounds"])):
        points = np.rint((np.array(data["poly"]) + 0.5) * scale - 0.5).astype(np.int32)
        x, y, w, h = cv2.boundingRect(points)
        crop = used[y : y + h, x : x + w]
        points -= (x, y)
        footprint = cv2.fillPoly(np.zeros_like(crop), [points], 1)
        if np.any(crop & footprint):
            continue
        crop |= footprint
        blocks[i]["balloon"] = data


def bind_balloons(img, blocks, *, source_only=False):
    """Attach safe source-coordinate polygons to dialogue only, preserving order and OCR boxes."""
    expanded = []
    parents = []
    for block in blocks:
        block.pop("balloon", None)
        block.pop("balloon_parts", None)
        block.pop("source_style", None)
        block.pop("print_lines", None)
        if source_only:
            block.pop("bubble_group", None)
        if not _eligible(block, source_only):
            expanded.append(block)
            continue
        recovered = print_rows(img, block) if source_only else None
        if recovered:
            block["print_lines"] = recovered
        pockets = bubble_parts.lobes(img, dict(block, lines=recovered) if recovered else block)
        if not pockets:
            expanded.append(block)
            continue
        # Legacy pages keep their ID, translation and erasure mask. Only the
        # typesetter sees the subregions; it must place all of them or none.
        children = []
        for pocket in pockets:
            child = dict(
                box=bubble_parts.bounds(pocket),
                lines=pocket,
                vertical=block.get("vertical", False),
                lobe=True,
            )
            children.append(child)
        parents.append((block, children))
        expanded.extend(children)
    _bind(img, expanded, source_only)
    for block in expanded:
        if block.get("balloon") or (source_only and _eligible(block, source_only)):
            style = source_style.measure(img, block)
            if style and block.get("balloon"):
                block["balloon"]["style"] = style
            elif style:
                block["source_style"] = style
    for block, children in parents:
        block["balloon_parts"] = children
        shared = {p["balloon"]["group"] for p in children if p.get("balloon")}
        if len(shared) == 1:
            block["bubble_group"] = next(iter(shared))


def _bind(img, blocks, source_only):
    if not any(_eligible(block, source_only) for block in blocks):
        return
    h, w = img.shape[:2]
    if min(w, h) < 20:
        return
    ratio = min(1.0, sqrt(_MAX_PIXELS / (h * w)), 24000 / max(w, h))
    W, H = round(w * ratio), round(h * ratio)
    if min(W, H) < 16:
        return
    scale = np.array([W / w, H / h])
    rgb = img if ratio == 1 else cv2.resize(img, (W, H), interpolation=cv2.INTER_AREA)
    gray = (
        rgb.reshape(H, W)
        if rgb.ndim == 2 or rgb.shape[2] == 1
        else cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    )

    def scaled(box):
        x, y, r, t = np.rint(np.array(box) * np.tile(scale, 2)).astype(int).tolist()
        return (max(0, x), max(0, y), min(W, r), min(H, t))

    boxes = {}
    lines = {}
    for i, b in enumerate(blocks):
        box = scaled(bubble_parts.bounds(b["print_lines"]) if b.get("print_lines") else b["box"])
        if not _area(box):
            continue
        boxes[i] = box
        if not _eligible(b, source_only):
            continue
        values = []
        for source in b.get("print_lines") or b.get("lines") or [b["box"]]:
            line = scaled(source)
            if _area(line):
                x, y, r, t = line
                size = r - x if b.get("vertical") else t - y
                if b.get("line_height") and not b.get("print_lines"):
                    size = max(1, round(b["line_height"] * ratio))
                values.append((line, size))
        if values:
            lines[i] = values
    if not lines:
        return
    bright = _find(rgb, (gray >= 204).astype(np.uint8), boxes, lines, scale, "light")
    dark = _find(rgb, (gray <= 51).astype(np.uint8), boxes, lines, scale, "dark")
    candidates = {i: bright.get(i) or dark[i] for i in bright.keys() ^ dark.keys()}
    margins = {
        i: max(4, round(0.72 * float(np.median([s for _, s in rows])))) for i, rows in lines.items()
    }
    for i in lines:
        if i not in bright and i not in dark:
            curved = _bridge(rgb, gray, boxes, lines, scale, i)
            if curved:
                candidates[i] = curved
        pocket = blocks[i].get("lobe", False)
        if (
            pocket
            or blocks[i].get("segmented")
            or blocks[i].get("recovered")
            or (i not in candidates and len(lines[i]) > 1 and i not in bright and i not in dark)
        ):
            local = _source_zone(
                gray, boxes, lines, scale, i, candidates.get(i), margins, singleton=pocket
            )
            if local:
                candidates[i] = local
            elif candidates.get(i) and pocket:
                _anchor(candidates[i], boxes[i], scale, 3)
    _assign(blocks, candidates, gray.shape, scale)

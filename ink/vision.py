"""Comic regions, Paddle CTC and Japanese manga OCR. All coordinates are in source pixels."""

from __future__ import annotations

import math
import re
import unicodedata

import cv2
import numpy as np
import yaml
from PIL import Image

from .inference import Models
from .page_types import measure, protect_artwork, route_blocks
from .text_regions import (
    contiguous_print,
    distinct_runs,
    nested_print,
    ordered_lines,
    refine,
    separate_print,
)

JP = re.compile(r"[\u3040-\u30ff\u3400-\u9fff々]")
EN = re.compile(r"[a-zA-Z]")
cv2.setNumThreads(3)


def clamp(box, w, h, pad=0):
    x, y, r, b = box
    return [
        max(0, int(x - pad)),
        max(0, int(y - pad)),
        min(w, int(math.ceil(r + pad))),
        min(h, int(math.ceil(b + pad))),
    ]


def area(b):
    return max(0, b[2] - b[0]) * max(0, b[3] - b[1])


def overlap(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def union(boxes):
    return [f(x) for f, x in zip((min, min, max, max), zip(*boxes))]


def crop(img, box):
    x, y, r, b = box
    return img[y:b, x:r]


def tiles(length, span):
    if length <= span:
        return [0]
    return np.linspace(
        0, length - span, 1 + math.ceil((length - span) / (span * 0.78)), dtype=int
    ).tolist()


def suppress_boxes(proposals, limit=0.4):
    """Non-maximum suppression on pixel boundaries, in descending score order."""
    kept = []
    for box, score in sorted(proposals, key=lambda pair: -pair[1]):
        for other, _ in kept:
            intersection = overlap(box, other)
            if intersection > limit * (area(box) + area(other) - intersection):
                break
        else:
            kept.append((box, score))
    return kept


def raw_ctd(img, models):
    h, w = img.shape[:2]
    scale = 1024 / max(h, w)
    rw, rh = max(1, round(w * scale)), max(1, round(h * scale))
    patch = np.full((1024, 1024, 3), 114, np.uint8)
    patch[:rh, :rw] = cv2.resize(
        img, (rw, rh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC
    )
    tensor = np.ascontiguousarray(patch.transpose(2, 0, 1)[None], dtype=np.float32)
    tensor *= np.float32(1 / 255)
    # The portable graph also exports a third map which this detector never reads.
    objs, mask = models.run("ctd", tensor)[:2]
    locs = objs[0]
    locs = locs[locs[:, 4] > 0.28]
    proposals = []
    for cx, cy, bw, bh, conf, _, _ in locs / np.array([scale] * 4 + [1] * 3):
        b = clamp([cx - bw * 0.5, cy - bh * 0.5, cx + bw * 0.5, cy + bh * 0.5], w, h)
        if min(b[2] - b[0], b[3] - b[1]) < 6 or area(b) > w * h * 0.93:
            continue
        proposals.append((b, float(conf)))
    result = suppress_boxes(proposals)
    prob = cv2.resize((mask[0, 0, :rh, :rw] * 255).astype(np.uint8), (w, h))
    return result, prob


def raw_db(img, models):
    h, w = img.shape[:2]
    scale = min(2.0, 1280 / max(h, w))
    rw, rh = [max(32, round(i * scale / 32) * 32) for i in (w, h)]
    # Resize the contiguous RGB input, then reverse the channels while copying
    # directly into the final NCHW tensor. Preserve the original float32 order.
    resized = cv2.resize(img, (rw, rh))
    a = np.ascontiguousarray(resized.transpose(2, 0, 1)[::-1], dtype=np.float32)
    del resized
    a /= np.float32(255.0)
    a -= np.asarray([0.485, 0.456, 0.406], np.float32)[:, None, None]
    a /= np.asarray([0.229, 0.224, 0.225], np.float32)[:, None, None]
    p = models.run("det", a[None])[0][0, 0]
    del a
    contours, _ = cv2.findContours(
        (p > 0.29).astype("uint8"), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE
    )
    lines = []
    for c in contours:
        x, y, bw, bh = cv2.boundingRect(c)
        if min(bw, bh) < 4 or max(bw, bh) < 10:
            continue
        region = p[y : y + bh, x : x + bw]
        conf = float(region[region > 0.29].mean())
        if conf < 0.55 or cv2.contourArea(c) < bw * bh * 0.13:
            continue
        rect = cv2.minAreaRect(c)
        angle = rect[2]
        if angle > 45:
            angle -= 90
        dx = min(bw, bh) * 0.47
        b = clamp(
            [(x - dx) * w / rw, (y - dx) * h / rh, (x + bw + dx) * w / rw, (y + bh + dx) * h / rh],
            w,
            h,
        )
        if min(b[2] - b[0], b[3] - b[1]) >= 6:
            lines.append((b, conf, angle))
    return lines


def _balloon_outline(box, regions, img, mask):
    """A detector can return the outline of the same balloon as a second, giant line."""
    x, y, r, t = box
    short = min(r - x, t - y)
    if short < 76 or not regions:
        return False
    vicinity = clamp(box, img.shape[1], img.shape[0], round(0.28 * short))
    nearby = [
        p
        for p, _ in regions
        if min(p[2] - p[0], p[3] - p[1]) * 3.4 < short
        and area(p) * 3 < area(box)
        and overlap(vicinity, p)
    ]
    if not nearby:
        return False
    ink = crop(mask, box) > 63
    edges = cv2.Canny(cv2.cvtColor(crop(img, box), cv2.COLOR_RGB2GRAY), 55, 135)
    for a, b, c, d in nearby:
        if not overlap(box, [a, b, c, d]):
            continue
        zone = clamp([a - x, b - y, c - x, d - y], r - x, t - y, 4)
        crop(ink, zone)[:] = False
        crop(edges, zone)[:] = 0
    # A pair of thin elliptical edges scales with perimeter rather than area.
    return ink.mean() < 0.006 and np.count_nonzero(edges) < max(
        0.024 * edges.size, 3.4 * sum(edges.shape)
    )


def _outline_stroke(group, img, mask):
    """A tiny line proposal may contain only a fragment of a longer outline."""
    if group.get("ctd", True) or len(group["lines"]) != 1:
        return False
    x, y, r, t = box = group["box"]
    w, h = r - x, t - y
    short, long = sorted((w, h))
    if short < 6 or not 10 <= long <= 96 or crop(mask, box).any():
        return False
    # Require the same thin, unbranched stroke well beyond BOTH ends of the
    # proposal. A dash, kana, punctuation or a glyph touching the rim must not
    # be excluded just because part of it looks like a line.
    pad = max(6, round(long * 0.4))
    if x < pad or y < pad or r + pad > img.shape[1] or t + pad > img.shape[0]:
        return False
    patch = cv2.cvtColor(img[y - pad : t + pad, x - pad : r + pad], cv2.COLOR_RGB2GRAY)
    if w > h:
        patch = patch.T
    sides = patch[:, [0, -1]]
    if np.ptp(sides, axis=0).max() > 16:
        return False
    if int(sides.min()) - int(patch.min()) >= 64:
        ink = patch < int(sides.min()) - 20
    elif int(patch.max()) - int(sides.max()) >= 64:
        ink = patch > int(sides.max()) + 20
    else:
        return False
    width = ink.sum(axis=1)
    if width.min() == 0 or width.max() > max(3, short * 0.35) or np.ptp(width) > 2:
        return False
    left = ink.argmax(axis=1)
    right = ink.shape[1] - ink[:, ::-1].argmax(axis=1)
    if np.any(right - left != width):
        return False
    # A second faint stroke on the darker side can lie between both sides'
    # grey levels. Check each paper surface separately before dropping a box.
    cols = np.arange(ink.shape[1])
    values = patch.astype(np.int16)
    for index, paper in ((0, cols < left[:, None]), (-1, cols >= right[:, None])):
        if np.max(np.abs(values - sides[:, index, None])[paper]) > 20:
            return False
    centre = (left + right - 1) / 2
    chord = np.linspace(centre[0], centre[-1], len(centre))
    return bool(
        np.abs(np.diff(centre)).max() <= 1.5
        and np.abs(centre - chord).max() <= max(1.5, long * 0.06)
        and ink[pad:-pad, pad:-pad].any(axis=1).mean() >= 0.85
    )


def _extra_line(box, regions, img, mask):
    # High-DPI PDF rendering can scale blank line proposals past the tiny-box cutoff.
    # Check channel variation independently so a solid colored fill counts as blank.
    size = area(box)
    if size < 4096 or (size <= 500_000 and crop(mask, box).max() < 24):
        if np.ptp(crop(img, box), axis=(0, 1)).max() < (12 if size < 4096 else 4):
            return False
    # If all ink in a partial overlap is already inside the comic detector's box,
    # reading the clipped strokes again creates a duplicate, often garbled sentence.
    x, y, r, t = box
    for other, _ in regions:
        fraction = overlap(box, other) / area(box)
        if not 0.08 <= fraction <= 0.45 or area(box) > 500_000:
            continue
        a, b, c, d = other
        unique = np.ones((t - y, r - x), dtype=bool)
        crop(unique, clamp([a - x, b - y, c - x, d - y], r - x, t - y, 3))[:] = False
        if not unique.any() or np.ptp(crop(img, box)[unique], axis=0).max() < 16:
            return False
    return not _balloon_outline(box, regions, img, mask)


def detect(img, models, detail=True):
    h, w = img.shape[:2]
    span = min(1950, max(1024, int(min(w, h) * 1.65)))
    regions = []
    lines = []
    mask = np.zeros((h, w), np.uint8)
    for y in tiles(h, span):
        for x in tiles(w, span):
            part = img[y : y + span, x : x + span]
            hh, ww = part.shape[:2]
            boxes, prob = raw_ctd(part, models)
            target = mask[y : y + hh, x : x + ww]
            np.maximum(target, prob, out=target)
            for bucket, items in (
                (regions, boxes),
                (lines, raw_db(part, models) if detail or not boxes else []),
            ):
                for b, confidence, *other in items:
                    cut = (
                        (b[0] < 4 and x)
                        or (b[1] < 4 and y)
                        or (b[2] > ww - 4 and x + ww < w)
                        or (b[3] > hh - 4 and y + hh < h)
                    )
                    bucket.append(
                        (
                            [b[0] + x, b[1] + y, b[2] + x, b[3] + y],
                            confidence * (0.5 if cut else 1),
                            *other,
                        )
                    )

    def dedup(items):
        kept = []
        for item in sorted(items, key=lambda q: -q[1] * area(q[0]) ** 0.26):
            b = item[0]
            if any(overlap(b, k[0]) > 0.67 * min(area(b), area(k[0])) for k in kept):
                continue
            kept.append(item)
        return kept

    if detail:
        from .ocr_review import rescue_columns

        lines = rescue_columns(img, lines, models)
    regions = dedup(regions)
    groups = [{"box": b, "conf": v, "lines": [], "angles": [], "ctd": True} for b, v in regions]
    single = []
    for b, v, angle in dedup([line for line in lines if _extra_line(line[0], regions, img, mask)]):
        if groups:
            g = max(groups, key=lambda r: overlap(r["box"], b))
            if overlap(g["box"], b) > 0.45 * area(b):
                g["lines"].append(b)
                g["angles"].append(angle)
                continue
        if v > 0.62:
            single.append((b, v, angle))
    # The second detector often returns one box per separate printed line.
    for b, v, angle in sorted(single, key=lambda l: (l[0][1], l[0][0])):
        for g in reversed(groups):
            if g["ctd"]:
                continue
            a = g["lines"][-1]
            ah, bh = a[3] - a[1], b[3] - b[1]
            wa, wb = a[2] - a[0], b[2] - b[0]
            near = (
                b[1] - a[3] < min(ah, bh) * 0.55
                and abs((a[0] + a[2]) - (b[0] + b[2])) < max(wa, wb) * 0.75
            )
            beside = (
                max(a[0], b[0]) - min(a[2], b[2]) < min(wa, wb) * 0.6
                and abs(a[1] - b[1]) < max(ah, bh) * 0.4
            )
            if (near and wa >= ah and wb >= bh and min(ah, bh) > 0.52 * max(ah, bh)) or (
                beside and ah > wa * 1.5 and bh > wb * 1.5
            ):
                g["lines"].append(b)
                g["angles"].append(angle)
                break
        else:
            groups.append({"box": b, "conf": v, "lines": [b], "angles": [angle], "ctd": False})
    for g in groups:
        b = g["box"] = union([g["box"]] + g["lines"])
        vertical = sum(1 for a in g["lines"] if a[3] - a[1] > (a[2] - a[0]) * 1.32)
        g["vertical"] = (
            vertical > len(g["lines"]) / 2 if g["lines"] else b[3] - b[1] > (b[2] - b[0]) * 1.25
        )
        g["angle"] = round(float(np.median(g["angles"])), 1) if g["angles"] else 0
        if abs(g["angle"]) < 3 or abs(g["angle"]) > 36:
            g["angle"] = 0
        if g["vertical"]:
            g["lines"].sort(key=lambda line: -line[2])
        elif len(g["lines"]) > 1 and not g["angle"]:
            g["lines"] = ordered_lines(g["lines"])
        elif len(g["lines"]) > 1:
            # Words on one baseline may have slightly different top edges.
            ordered = reading_order([{"box": line} for line in g["lines"]], False)
            g["lines"] = [row["box"] for row in ordered]
    groups = [g for g in groups if g["ctd"] or not _balloon_outline(g["box"], regions, img, mask)]
    return groups, mask


def _ctc_input(img):
    h, w = img.shape[:2]
    width = min(1920, max(12, round(w * 48 / h)))
    a = np.zeros((48, max(320, width), 3), np.float32)
    a[:, :width] = cv2.resize(img[:, :, ::-1], (width, 48)).astype("float32") / 127.5 - 1.0
    return a.transpose(2, 0, 1)


def _ctc_decode(probs, vocab):
    ids = probs.argmax(axis=-1)
    take = (ids != 0) & (np.r_[True, ids[1:] != ids[:-1]])
    text = "".join(vocab[i] for i in ids[take]).strip()
    return text, float(probs[take, ids[take]].mean()) if text else 0.0


def ctc_batch(images, models, name):
    """Never change a recognizer's padding to make a batch. Bucket by exact width."""
    if name not in models.data:
        cfg = yaml.safe_load(models.file(name + ".yml").read_text("utf8"))
        models.data[name] = [""] + cfg["PostProcess"]["character_dict"] + [" "]
    vocab = models.data[name]
    buckets = {}
    results = [None] * len(images)

    def flush(entries):
        y = models.run(name, np.stack([a for _, a in entries]))[0]
        if len(y) != len(entries):
            raise ValueError("识别模型返回批数不符")
        for (i, _), probs in zip(entries, y):
            results[i] = _ctc_decode(probs, vocab)
        entries.clear()

    for i, img in enumerate(images):
        a = _ctc_input(img)
        width = a.shape[2]
        group = buckets.setdefault(width, [])
        group.append((i, a))
        if len(group) >= max(1, (1600 if name == "multi" else 2560) // width):
            flush(group)
    for group in buckets.values():
        if group:
            flush(group)
    return results


def ctc(img, models, name):
    return ctc_batch([img], models, name)[0]


def manga_batch(images, models):
    """Decode a few bubbles together and retire finished rows immediately."""
    if "vocab" not in models.data:
        models.data["vocab"] = models.file("vocab.txt").read_text("utf8").splitlines()
    vocab = models.data["vocab"]
    array = np.stack(
        [
            np.asarray(
                Image.fromarray(img).convert("L").resize((224, 224), Image.Resampling.BILINEAR),
                dtype=np.float32,
            )
            for img in images
        ]
    )
    hidden = models.run("encoder", np.repeat((array[:, None] / 127.5 - 1.0), 3, axis=1))[0]
    # The Android graph separates the image-only part of cross attention.
    # Other backends still pass the original single encoder tensor.
    project = getattr(models, "decoder_inputs", None)
    memory = project(hidden) if project is not None else (hidden,)
    del hidden
    output = [None] * len(images)
    active = list(range(len(images)))
    paths = [[2] for _ in active]
    scores = [[] for _ in active]
    for step in range(160):
        logits = models.run(
            "decoder", np.asarray([paths[i] for i in active], dtype=np.int64), *memory
        )[0]
        remaining = []
        for j, i in enumerate(active):
            ids = paths[i]
            last = logits[j, -1]
            if len(ids) > 4:
                for k in range(len(ids) - 2):
                    if ids[k : k + 2] == ids[-2:]:
                        last[ids[k + 2]] = -np.inf
            token = int(last.argmax())
            if token not in (0, 3):
                scores[i].append(1.0 / np.exp(last - last[token]).sum())
                ids.append(token)
                if step < 159:
                    remaining.append(j)
                    continue
            text = "".join(vocab[token].removeprefix("##") for token in ids if token >= 5)
            output[i] = (
                unicodedata.normalize("NFKC", text),
                float(np.mean(scores[i])) if scores[i] else 0.0,
            )
        if not remaining:
            break
        if len(remaining) != len(active):
            active = [active[j] for j in remaining]
            memory = tuple(value[remaining] for value in memory)
    return output


def manga(img, models):
    return manga_batch([img], models)[0]


def orient_patch(roi, angle):
    if not angle:
        return roi
    h, w = roi.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1)
    temp = cv2.warpAffine(roi, mat, (w, h), borderMode=cv2.BORDER_REPLICATE)
    k = int(min(h * 0.35, abs(math.sin(math.radians(angle))) * w * 0.38))
    return temp[k : h - k]


def split_paragraphs(group):
    """Separate a large heading and paragraphs from dense, left-aligned print."""
    lines = group["lines"]
    if group["vertical"] or group.get("recovered") or abs(group["angle"]) > 5 or len(lines) < 3:
        return [group]
    heights = [b[3] - b[1] for b in lines]
    em = float(np.median(heights))
    if em < 1 or np.median([b[2] - b[0] for b in lines]) < 7 * em:
        return [group]
    starts = np.array([b[0] for b in lines])
    if np.mean(np.abs(starts - np.median(starts)) < em * 1.15) < 0.6:
        return [group]
    parts = []
    for line in lines:
        if parts:
            prev = union(parts[-1])
            gap = line[1] - prev[3]
            head = max(b[3] - b[1] for b in parts[-1]) > em * 1.4
            if gap > em * 0.95 or (gap > -em * 0.12 and head != (line[3] - line[1] > em * 1.4)):
                parts.append([])
        else:
            parts.append([])
        parts[-1].append(line)
    return [
        dict(
            group,
            lines=ordered_lines(part),
            box=union(part),
            paragraph=True,
            align="left",
        )
        for part in parts
    ]


def trim_heading(img, group, text):
    """Protect flanking ornaments when a wide single-line CJK heading includes icons."""
    if group["vertical"] or group["angle"] or len(group["lines"]) != 1 or group["ctd"]:
        return
    if not re.fullmatch(r"[\u3400-\u9fff]{2,10}", text):
        return
    left, top, right, bottom = group["box"]
    h, w = bottom - top, right - left
    if h < 44 or w < len(text) * h * 1.18:
        return
    gray = cv2.cvtColor(crop(img, group["box"]), cv2.COLOR_RGB2GRAY)
    paper = np.median(gray)
    bits = (np.abs(gray.astype(np.float32) - paper) > 100).astype("uint8")
    _, _, stats, _ = cv2.connectedComponentsWithStats(bits)
    letters = [s for s in stats[1:] if s[3] > h * 0.73 and s[2] > h * 0.3]
    if len(letters) != len(text):
        return
    x0 = int(min(s[0] for s in letters))
    x1 = int(max(s[0] + s[2] for s in letters))
    if min(x0, w - x1) < h * 0.4 or abs(x0 - (w - x1)) > h * 0.35:
        return
    group["box"] = [left + x0, top, left + x1, bottom]
    group["lines"] = [group["box"]]
    group["decorated"] = True


def _line_images(img, g):
    if g.get("_patches"):
        return g["_patches"]
    h, w = img.shape[:2]
    b = g["box"]
    lines = g["lines"] or [b]
    if not g["lines"] and b[3] - b[1] > 0.47 * (b[2] - b[0]):
        # Recover separated English lines when only the comic detector fired.
        gray = cv2.cvtColor(crop(img, b), cv2.COLOR_RGB2GRAY)
        ink = (abs(gray.astype(float) - np.median(gray)) > 60).mean(1) > 0.012
        runs = np.flatnonzero(np.diff(np.r_[False, ink, False].astype(int))).reshape(-1, 2)
        cand = [[b[0], b[1] + int(y), b[2], b[1] + int(z)] for y, z in runs if z - y >= 6]
        if len(cand) > 1:
            lines = cand
    return [orient_patch(crop(img, clamp(line, w, h, 2)), g["angle"]) for line in lines]


def _japanese(values, lang, review=False):
    if lang == "en":
        return False
    if review and lang == "auto" and len(values) >= 3:
        # One faint glyph mistaken for another script must not switch an
        # entire multi-line speaker to a different recognizer.
        strong = [s for s, c in values if c >= 0.85 and EN.search(s) and not JP.search(s)]
        if (
            len(strong) > len(values) / 2
            and sum(len(EN.findall(s)) for s in strong) >= 6
            and not any(JP.search(s) and c >= 0.65 for s, c in values)
        ):
            return False
    return lang == "ja" or any(
        JP.search(s) and (len(JP.findall(s)) >= len(EN.findall(s)) * 0.4 or c > 0.9)
        for s, c in values
    )


def _best_row(value, english):
    t, score = english
    raw, confidence = value
    if not t or raw and confidence > score + 0.09 and not JP.search(raw):
        return value
    return english


def _contrast_row(roi):
    """Normalize dark or faint paper, with a quiet border for a single local retry."""
    h, w = roi.shape[:2]
    if min(w, h) < 5 or w < h * 1.15 or w * h > 400_000:
        return None
    gray = cv2.cvtColor(roi, cv2.COLOR_RGB2GRAY)
    low, high = np.percentile(gray, [4, 96])
    if high - low < 16:
        return None
    normalized = np.clip((gray.astype(np.float32) - low) * (255 / (high - low)), 0, 255).astype(
        np.uint8
    )
    if np.median(normalized) < 128:
        normalized = 255 - normalized
    pad = max(1, round(h * 0.1))
    framed = cv2.copyMakeBorder(
        normalized, pad, pad, pad * 2, pad * 2, cv2.BORDER_CONSTANT, value=255
    )
    return cv2.cvtColor(framed, cv2.COLOR_GRAY2RGB)


def _retry_rows(jobs, models):
    """Batch only weak rows. Never lose a baseline in a high average score."""
    by_model = {"en": [], "multi": []}
    for g, regions, values, english in jobs:
        if not g.get("ctd") and len(regions) < 2:
            continue
        for i, roi in enumerate(regions):
            raw, score = values[i] if english is None else _best_row(values[i], english[i])
            if raw and score >= 0.60:
                continue
            enhanced = _contrast_row(roi)
            if enhanced is not None:
                by_model["multi" if english is None else "en"].append(
                    (enhanced, g, values if english is None else english, i, score)
                )
    for name, items in by_model.items():
        if not items:
            continue
        try:
            output = ctc_batch([item[0] for item in items], models, name)
        except Exception:
            models.check()
            # A failed optional pass must not invalidate valid first-pass rows.
            output = [("", 0)] * len(items)
        for (_, g, results, i, score), (raw, c) in zip(items, output):
            if raw and c >= max(0.68, score + 0.10):
                results[i] = (raw, c)
                g["retried"] = True
            elif len(results) > 1 and score < 0.32 and name == "en":
                g["uncertain_rows"] = True


def recognize(img, g, models, lang, prepared=None):
    h, w = img.shape[:2]
    b = g["box"]
    patch = crop(img, clamp(b, w, h, 2))
    if g["vertical"] and lang != "en":
        text, score = manga(patch, models)
        return text, score, "ja"
    if prepared is None:
        rois = _line_images(img, g)
        values = [ctc(roi, models, "multi") if lang != "en" else ("", 0) for roi in rois]
        english = None
    else:
        rois, values, english = prepared
    if _japanese(values, lang, g.get("_ocr_smart", False)):
        # Manga OCR downsamples the entire crop to 224x224. On printed paragraphs
        # the line recognizer preserves details that disappear at that resolution.
        if g.get("paragraph") or (
            len(values) == 1 and values[0][1] >= 0.87 and (not g["ctd"] or len(values[0][0]) >= 12)
        ):
            parts = []
            for roi, (value, c) in zip(rois, values):
                if c < 0.7:
                    alternative, confidence = manga(roi, models)
                    if alternative and confidence > c:
                        value, c = alternative, confidence
                parts.append((value, c))
            combined = "".join(v for v, _ in parts)
            combined = re.sub(
                r"[０-９Ａ-Ｚａ-ｚ]", lambda m: unicodedata.normalize("NFKC", m[0]), combined
            )
            return combined, float(np.mean([s for _, s in parts])), "ja"
        return (*manga(patch, models), "ja")
    words = []
    rows = []
    alternatives = []
    for j, (roi, (value, c)) in enumerate(zip(rois, values)):
        en = english[j] if english else ctc(roi, models, "en")
        t, s = _best_row((value, c), en)
        alternatives.append((value, c) if (t, s) == en else en)
        rows.append((t, s))
        if t:
            words.append((t, s))
    if g.get("_ocr_smart"):
        g["_ocr_rows"] = rows
        if lang == "auto" or g.get("_ocr_dual"):
            g["_ocr_alts"] = alternatives
    text = " ".join(t for t, _ in words)
    text = re.sub(r"(?<=[A-Za-z])- (?=[A-Za-z])", "-", text)
    return text, float(np.mean([s for _, s in words])) if words else 0.0, "en"


def reading_order(items, rtl):
    rows = []
    for item in sorted(items, key=lambda i: i["box"][1]):
        b = item["box"]
        for row in rows:
            a = row[0]["box"]
            if min(a[3], b[3]) - b[1] > 0.35 * min(a[3] - a[1], b[3] - b[1]):
                row.append(item)
                break
        else:
            rows.append([item])
    ordered = [i for row in rows for i in sorted(row, key=lambda i: i["box"][0], reverse=rtl)]
    siblings = {}
    for index, b in enumerate(ordered):
        if b.get("stack_parent") and not b.get("vertical"):
            siblings.setdefault(tuple(b["stack_parent"]), []).append(index)
    for slots in siblings.values():
        group = [ordered[i] for i in slots]
        heights = [d - y for b in group for _, y, _, d in b.get("lines", ())]
        stack = sorted(group, key=lambda b: b["box"][1])
        separate = (
            len(stack) >= 2
            and all(
                a["box"][3] - b["box"][1] < 0.32 * np.median(heights)
                for a, b in zip(stack, stack[1:])
            )
            if heights
            else False
        )
        if heights and (
            separate or np.ptp([b["box"][1] for b in group]) > 1.65 * np.median(heights)
        ):
            # Empty overlapping corners do not put the upper and lower
            # speakers on one baseline. Keep unrelated items in their slots.
            for i, b in zip(slots, stack):
                ordered[i] = b
    return ordered


def _crowded_print(group, english):
    """Detect compressed annotations and words interrupted by fragment boundaries."""
    lines = group.get("lines", ())
    if (
        not lines
        or group.get("vertical")
        or group.get("manual")
        or group.get("manual_box")
        or len(lines) != len(english)
        or any(not word or score < 0.91 for word, score in english)
    ):
        return False
    # The extra reading can flag an apparent high-confidence label for review.
    # At this confidence _best_row cannot silently replace the first reading.
    if len(lines) == 1:
        count = len("".join(english[0][0].split()))
        x, y, r, d = lines[0]
        return count >= 5 and r - x < 0.36 * count * (d - y)
    if len(lines) < 4:
        return False
    shared = sum(
        min(d, v) - max(y, u) > 0.56 * min(d - y, v - u)
        and min(r, s) - max(x, l) < 0.40 * min(r - x, s - l)
        for (x, y, r, d), (l, u, s, v) in zip(lines, lines[1:])
    )
    return shared >= 2 and shared * 3 >= len(lines)


def _second_english_pass(jobs, models):
    """Cross-check uncertain, crowded or previously held groups in one batch."""
    check = [
        (g, rows, values)
        for g, rows, values, en in jobs
        if g.get("_ocr_smart")
        and (
            g.get("_ocr_check")
            or g.get("stack_parent")
            or (len(rows) >= 3 and abs(g.get("angle", 0)) > 8)
            or _crowded_print(g, en)
            # A blank alone gets the contrast retry below. Only a disputed
            # reading warrants checking the whole group in a second model.
            or any(word and c < 0.78 for word, c in en)
        )
    ]
    if not check:
        return
    patches = [roi for _, rows, _ in check for roi in rows]
    try:
        alternatives = ctc_batch(patches, models, "multi")
    except Exception:
        models.check()
        return
    if len(alternatives) != len(patches):
        return
    offset = 0
    for g, rows, values in check:
        # The user's explicit language must survive an uncertain second pass.
        values[:] = [
            (s, c) if not JP.search(s) else ("", 0)
            for s, c in alternatives[offset : offset + len(rows)]
        ]
        offset += len(rows)
        g["_ocr_dual"] = True


def recognize_groups(img, groups, models, lang):
    """Batch only compatible regions. Model outputs are restored to detector order."""
    h, w = img.shape[:2]
    results = [None] * len(groups)
    vi = [i for i, g in enumerate(groups) if g["vertical"] and lang != "en"]
    for start in range(0, len(vi), 4):
        indices = vi[start : start + 4]
        crops = [crop(img, clamp(groups[i]["box"], w, h, 2)) for i in indices]
        if len(crops) == 1 or models.data.get("manga_single"):
            outputs = [manga(x, models) for x in crops]
        else:
            try:
                outputs = manga_batch(crops, models)
            except Exception:
                models.check()
                models.data["manga_single"] = True
                outputs = [manga(x, models) for x in crops]
        for i, (s, c) in zip(indices, outputs):
            results[i] = (s, c, "ja")
    flat = [i for i, value in enumerate(results) if value is None]
    for start in range(0, len(flat), 12):
        indices = flat[start : start + 12]
        rois = [_line_images(img, groups[i]) for i in indices]
        lines = [roi for regions in rois for roi in regions]
        name = "en" if lang == "en" else "multi"
        try:
            values = ctc_batch(lines, models, name)
        except Exception:
            models.check()
            values = [ctc(roi, models, name) for roi in lines]
        offset = 0
        prepared = []
        english = []
        for i, regions in zip(indices, rois):
            chunk = values[offset : offset + len(regions)]
            offset += len(regions)
            if lang == "en":
                prepared.append((regions, [("", 0)] * len(regions), chunk))
            elif _japanese(chunk, lang, groups[i].get("_ocr_smart", False)):
                prepared.append((regions, chunk, None))
            else:
                prepared.append((regions, chunk, len(english)))
                english.extend(regions)
        if english:
            try:
                english = ctc_batch(english, models, "en")
            except Exception:
                models.check()
                english = [ctc(roi, models, "en") for roi in english]
        jobs = []
        for i, (regions, values, en) in zip(indices, prepared):
            if isinstance(en, int):
                en = english[en : en + len(regions)]
            jobs.append((groups[i], regions, values, en))
        if lang == "en":
            _second_english_pass(jobs, models)
        _retry_rows(jobs, models)
        for i, (group, regions, values, en) in zip(indices, jobs):
            results[i] = recognize(img, group, models, lang, (regions, values, en))
    return results


def _split_shared_paper(img, groups, anchors):
    """Only repair isolated collisions. Never claim a third region's ink."""
    owners = {}
    for i, a in enumerate(anchors):
        if a.get("_owner"):
            owners.setdefault(a["_owner"], []).append(i)
    peers = {}
    for nearby in owners.values():
        for k, i in enumerate(nearby):
            for j in nearby[:k]:
                if overlap(anchors[i]["box"], anchors[j]["box"]):
                    peers.setdefault(i, []).append(j)
                    peers.setdefault(j, []).append(i)
    updated = list(groups)
    for i, others in peers.items():
        if len(others) != 1 or i < others[0] or len(peers[others[0]]) != 1:
            continue
        j = others[0]
        parts = separate_print(img, groups[i], groups[j])
        if not parts or any(
            k not in (i, j) and overlap(g["box"], part["box"])
            for k, g in enumerate(groups)
            for part in parts
        ):
            continue
        updated[i], updated[j] = parts
    return updated


def _nested_proposals(img, groups, anchors):
    """Resolve duplicate detector boxes before they can guard each other."""
    resolved = list(groups)
    for i, outer in enumerate(groups):
        if (
            outer.get("ctd") is not False
            or len(outer["lines"]) != 1
            or any(k in outer for k in ("_origin", "manual", "manual_box", "artwork"))
        ):
            continue
        box = outer["box"]
        inside = [j for j, g in enumerate(groups) if i != j and overlap(box, g["box"])]
        if len(inside) != 1:
            continue
        j = inside[0]
        child = groups[j]
        owner = anchors[j].get("_owner")
        if (
            not owner
            or anchors[i].get("_owner", owner) != owner
            or not child.get("ctd")
            or child["lines"]
            or any(k in child for k in ("_origin", "manual", "manual_box", "artwork"))
            or area(child["box"]) > 0.60 * area(box)
            or overlap(box, child["box"]) < 0.95 * area(child["box"])
        ):
            continue
        observed = nested_print(img, box, child["box"])
        if observed:
            resolved[i] = None
            resolved[j] = dict(child, **observed)
    return resolved


def separate_balloons(img, groups):
    """Split an over-grouped detector box *before* OCR, using enclosed paper per line."""
    probes = [
        [dict(box=line) for line in g["lines"]] if len(g["lines"]) > 1 else [] for g in groups
    ]
    if not any(probes) and len(groups) < 2:
        return groups
    anchors = [dict(box=g["box"]) for g in groups]
    measure(img, [p for part in probes for p in part] + anchors, owners=True, regions_only=True)
    unique = _nested_proposals(img, groups, anchors)
    if any(g is None for g in unique):
        keep = [i for i, g in enumerate(unique) if g is not None]
        groups = [unique[i] for i in keep]
        probes = [probes[i] for i in keep]
        anchors = [anchors[i] for i in keep]
    resolved = _split_shared_paper(img, groups, anchors)
    out = []
    for group, old, lines in zip(resolved, groups, probes):
        if group is not old or not lines:
            out.append(group)
            continue
        parts = {}
        for line in lines:
            parts.setdefault(line.get("_owner"), []).append(line["box"])
        if len(parts.keys() - {None}) < 2:
            out.append(group)
            continue
        # An unassigned line might be an isolated caption. Never attach it by proximity.
        uncertain = parts.pop(None, [])
        for rows in [*parts.values(), *([line] for line in uncertain)]:
            vertical = sum(b - t > (r - l) * 1.32 for l, t, r, b in rows) > len(rows) / 2
            rows = ordered_lines(rows, vertical)
            out.append(dict(group, box=union(rows), lines=rows, vertical=vertical))
    return out


def _continuation(a, b):
    # Compare along the line and across baselines, with right-to-left columns for Japanese.
    if a["lang"] != b["lang"] or a["vertical"] != b["vertical"] or abs(a["angle"] - b["angle"]) > 4:
        return False
    if re.search(r"[。！？!?…]|[.]$", a["src"][-1:]):
        return False
    vertical = a["vertical"]

    def axes(box):
        x, y, r, t = box
        return (y, -r, t, -x) if vertical else (x, y, r, t)

    ax, ay, ar, at = axes(a["box"])
    bx, by, br, bt = axes(b["box"])
    thickness = [
        float(np.median([axes(line)[3] - axes(line)[1] for line in block["lines"]]))
        for block in (a, b)
    ]
    em = min(thickness)
    if not em or max(thickness) > 1.48 * em:
        return False
    # A broken baseline or consecutive rows with a substantial shared span.
    if min(at, bt) - max(ay, by) >= 0.68 * max(at - ay, bt - by):
        return -0.08 * em <= bx - ar <= 0.72 * em
    common = min(ar, br) - max(ax, bx)
    return -0.1 * em <= by - at <= 0.66 * em and common >= 0.65 * min(ar - ax, br - bx)


def _open_continuation(image, a, b):
    """Compare neighbouring runs only when no closed paper owner was detected."""
    if a["lang"] != b["lang"] or re.search(r"[。！？!?….][”’」』）)\"]*$", a["src"]):
        return False
    x, y, r, d = a["box"]
    l, u, s, t = b["box"]
    close = (
        min(t, d) > max(y, u) and abs(x - s) <= 0.4 * (r - x)
        if a["vertical"]
        else min(r, s) > max(x, l) and abs(d - u) <= 0.4 * (d - y)
    )
    return close and contiguous_print(image, a, b)


def join_fragments(blocks, image=None):
    """Join contiguous fragments only on fresh OCR. Never regroup an edited translation."""
    groups = {}
    for b in blocks:
        owner = b.pop("_owner", None)
        if (owner is not None or image is not None) and not (
            b["skip"]
            or b.get("paragraph")
            or b.get("segmented")
            or b.get("ocr_candidates")
            or b.get("decorated")
            or b.get("manual")
            or b.get("manual_box")
            or b.get("dst")
            or b["score"] < 0.65
            or b.get("sound") in ("音效", "疑似音效")
        ):
            groups.setdefault((owner, b["vertical"]), []).append(b)
    removed = set()
    for (owner, vertical), parts in groups.items():
        if len(parts) < 2:
            continue
        parts = (
            sorted(parts, key=lambda p: (-p["box"][2], p["box"][1]))
            if vertical
            else reading_order(parts, False)
        )
        if owner is None:
            # Global reading order can interleave a third balloon between
            # fragments. Search spatial neighbours before assigning page IDs.
            parts.sort(key=lambda p: -p["box"][2] if vertical else p["box"][1])
        a = parts[0]
        for j, b in enumerate(parts[1:], 1):
            if owner is None:
                matches = [
                    p for p in parts[:j] if id(p) not in removed and _open_continuation(image, p, b)
                ]
                if len(matches) != 1:
                    continue
                a = matches[0]
            box = union([a["box"], b["box"]])
            if (owner is not None and not _continuation(a, b)) or any(
                c is not a and c is not b and id(c) not in removed and overlap(box, c["box"])
                for c in blocks
            ):
                a = b
                continue
            a.setdefault("fragments", [dict(box=a["box"], src=a["src"])]).append(
                dict(box=b["box"], src=b["src"])
            )
            joiner = " " if a["lang"] == "en" and not a["src"].endswith("-") else ""
            a.update(
                box=box,
                lines=a["lines"] + b["lines"],
                src=a["src"] + joiner + b["src"],
                score=min(a["score"], b["score"]),
                ctd=a["ctd"] or b["ctd"],
            )
            removed.add(id(b))
    return [b for b in blocks if id(b) not in removed]


def recover_single_line(img, mask, group):
    """Keep a full, confirmed ink row when the line detector clipped it at a tile edge."""
    lines = group["lines"]
    if (
        not lines
        or not group["ctd"]
        or group["vertical"]
        or group["angle"]
        or group.get("conf", 0) < 0.55
    ):
        return
    box = group["box"]
    x, y, r, b = box
    w, h = r - x, b - y
    if w < 3.8 * h or h < 10 or w * h > 1_500_000:
        return
    left, _, right, _ = union(lines)
    margin = max(4, int(0.38 * h))
    if left - x < margin and r - right < margin:
        return
    gray = cv2.cvtColor(crop(img, box), cv2.COLOR_RGB2GRAY)
    marked = (crop(mask, box) >= 100) & (np.abs(gray.astype(np.int16) - int(np.median(gray))) > 50)
    rows = marked.mean(axis=1) >= 0.018
    spans = np.flatnonzero(np.diff(np.r_[False, rows, False].astype(int))).reshape(-1, 2)
    bands = [(a, z) for a, z in spans if z - a >= max(3, h * 0.13)]
    if len(bands) != 1 or bands[0][1] - bands[0][0] < h * 0.43:
        return
    a, z = bands[0]
    columns = np.flatnonzero(marked[a:z].any(axis=0)) + x
    if len(columns) < max(4, w * 0.20) or np.max(np.diff(columns)) > h * 1.25:
        return
    if np.count_nonzero((columns < left - 2) | (columns >= right + 2)) >= margin:
        # Recognition and erasure must agree on the recovered extent.
        group["lines"] = [box]


def transcribe(img, groups, models, lang, smart=True, *, recheck=False):
    """Return one reading per localized group, including unreadable regions."""
    blocks = []
    if smart:
        for g in groups:
            g["_ocr_smart"] = True
            if recheck and lang == "en":
                g["_ocr_check"] = True
    models.log(f"批量识别 {len(groups)} 个文字区域")
    values = recognize_groups(img, groups, models, lang)
    for g, (text, conf, source) in zip(groups, values):
        text = text.strip()
        trim_heading(img, g, text)
        b = g["box"]
        reason = ""
        if g.get("_expressive"):
            # Segmentation isolated a drawn accent from the regular lines.
            # A recognizer can be very confident about hand lettering too.
            reason = "艺术字保护"
            g["artwork"] = True
        elif (
            g.get("uncertain_rows")
            or not text
            or conf < 0.38
            or len(text) > 155
            and source == "ja"
            and not g.get("paragraph")
        ):
            reason = "识别存疑"
        elif re.fullmatch(r"[\d\s.·/—-]+", text) or re.search(
            r"https?://|www\.|©|\.com\b|@\w", text, re.I
        ):
            reason = "页码或署名"
        elif not g["ctd"] and (conf < 0.62 or len(text) < 2):
            reason = "识别存疑"
        elif not re.search("[A-Za-z0-9\u3040-\u30ff\u3400-\u9fff]", text):
            reason = "符号"
        blocks.append(
            {
                "src": text,
                "dst": "",
                "box": b,
                "lines": g["lines"] or [b],
                "vertical": g["vertical"],
                "angle": g["angle"],
                "lang": source,
                "score": round(conf, 3),
                "skip": bool(reason),
                "reason": reason,
                "ctd": g["ctd"],
                **{
                    k: g[k]
                    for k in (
                        "paragraph",
                        "align",
                        "decorated",
                        "artwork",
                        "segmented",
                        "stack_parent",
                        "lobe",
                        "annotation",
                        "recovered",
                        "line_height",
                        "retried",
                        "uncertain_rows",
                    )
                    if k in g
                },
            }
        )
        for key in ("_ocr_rows", "_ocr_alts"):
            if g.get(key):
                blocks[-1][key] = g[key]
    return blocks


def scan(
    img,
    models: Models,
    lang="auto",
    sfx="smart",
    detail=True,
    *,
    features=None,
    ocr_mode="smart",
    book_order="auto",
):
    groups, mask = detect(img, models, detail and ocr_mode != "fast")
    groups = [g for g in groups if not _outline_stroke(g, img, mask)]
    groups = separate_balloons(img, groups)
    for group in groups:
        recover_single_line(img, mask, group)
    groups = [part for g in groups for part in refine(img, g)]
    if detail and ocr_mode in ("smart", "vision"):
        groups = [part for g in groups for part in distinct_runs(img, g)]
    groups = [part for g in groups for part in split_paragraphs(g)]
    smart = detail and ocr_mode in ("smart", "vision")
    blocks = transcribe(img, groups, models, lang, smart)
    papers = {} if smart else None
    measured = measure(img, blocks, owners=True, papers=papers)
    protect_artwork(img, blocks)
    # An empty OCR result says nothing about the drawn strokes behind it.
    # Only discard unused proposals after artwork has acquired its guards.
    blocks = [b for b in blocks if b["src"] or b["ctd"] or b.get("artwork")]
    if papers is not None:
        from .ocr_review import review

        review(img, blocks, papers, models, lang)
    for b in blocks:
        b.pop("_ocr_rows", None)
        b.pop("_ocr_alts", None)
    if features is not None:
        features.update(measured)
    route_blocks(blocks, sfx)
    blocks = join_fragments(blocks, img)
    if any(b.get("fragments") for b in blocks):
        route_blocks(blocks, sfx)
    from .panels import order

    return order(img, blocks, lang, book_order), mask

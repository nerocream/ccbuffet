"""Second reading of uncertain speech, using only the original local pixels.

Detection and recognition can fail independently. In particular, a missing line
does not lower the average score of the surviving characters.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import re
import unicodedata

import cv2
import numpy as np

from . import vision as v
from .balloons import _partition
from .text_regions import adjacent_stacks, paper_mask


def normal(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _print_match(first, other):
    """Compare emphatic punctuation for local confirmation, never for output."""

    def key(value):
        text = normal(value)
        # No decimal, version, identifier, missing mark or !/? substitution.
        return re.sub(
            r"(?<=[^\W\d_])([.!?]+)$",
            lambda m: re.sub(r"\.{2,}|!+|\?+", lambda p: ".." if p[0][0] == "." else p[0][0], m[0]),
            text,
        )

    return key(first) == key(other)


def remember(block, *values):
    choices = list(block.get("ocr_candidates", []))
    for text in values:
        if text and text not in choices and len(text) <= 1200:
            choices.append(text)
    if choices:
        block["ocr_candidates"] = choices[:5]


def hold(block, why):
    remember(block, block["src"])
    block.update(skip=True, reason="原文待核对", ocr_issue=why)
    if block.get("_ocr_rows") and not block.get("ocr_evidence"):
        lines = block.get("ocr_lines") or block["lines"]
        _keep_rows(
            block, lines, _aligned_first(block, lines), _aligned_first(block, lines, "_ocr_alts")
        )


def _keep_rows(block, lines, *passes):
    """Persist pixel-anchored readings only. Never reconstruct these from the UI history."""
    if not 1 <= len(lines) <= 30:
        return
    evidence = []
    for box, readings in zip(lines, zip(*passes)):
        choices = {}
        methods = {}
        for method, reading in enumerate(readings):
            if reading and reading[0] and 0.52 <= reading[1] <= 1 and len(reading[0]) <= 300:
                choices[reading[0]] = max(round(float(reading[1]), 3), choices.get(reading[0], 0))
                methods.setdefault(reading[0], []).append(
                    (
                        "初读", "第二识别器", "局部复读", "二值复读",
                        "逐行复核", "逐行交叉复核", "二值逐行复核", "二值交叉复核",
                    )[method]
                )
        evidence.append(
            dict(
                box=box,
                reads=list(choices),
                scores=list(choices.values()),
                methods=list(methods.values()),
            )
        )
    if len(evidence) == len(lines) and any(e["reads"] for e in evidence):
        block["ocr_evidence"] = evidence


def accept(block, text, method, confidence=None):
    remember(block, block["src"], text)
    block.update(src=text, skip=False, reason="", ocr_method=method)
    if confidence is not None:
        block["score"] = round(float(confidence), 3)
    for k in (
        "ocr_issue",
        "uncertain_rows",
        "sound",
        "sound_flag",
        "sound_draw",
        "ocr_remote_error",
    ):
        block.pop(k, None)


def _extent(block, others, paper, shape):
    # The detector box can end on a first/last line. Inspect adjacent paper
    # only where it belongs to this speaker. Neighbours include protected art.
    box = block["box"]
    vert = block["vertical"]
    em = block.get("line_height") or np.median(
        [r - x if vert else t - y for x, y, r, t in block["lines"]]
    )
    h, w = shape[:2]
    pad = min(96, round(em * 1.65)) if paper else 5
    zone = v.clamp(box, w, h, pad)
    if paper:
        # A missing end word can be wider than a row is tall. Allow room along
        # the reading axis only, still bound by the paper and nearby speakers.
        axis = int(vert)
        zone[axis] -= min(120, round(em * 1.65))
        zone[axis + 2] += min(120, round(em * 1.65))
        zone = [
            max(zone[0], paper[0]),
            max(zone[1], paper[1]),
            min(zone[2], paper[2]),
            min(zone[3], paper[3]),
        ]
    for other in others:
        if other is block or not v.overlap(zone, other["box"]) or adjacent_stacks(block, other):
            continue
        zone = _partition(zone, box, other["box"], True, 1)
    if (
        v.overlap(zone, box) < v.area(box) * 0.94
        or v.area(zone) > 950_000
        or min(zone[2] - zone[0], zone[3] - zone[1]) < 8
    ):
        return None
    return zone


def _ink(image, zone):
    gray = cv2.cvtColor(v.crop(image, zone), cv2.COLOR_RGB2GRAY)
    median = int(np.median(gray))
    if 82 < median < 173:
        return None
    if median < 128:
        gray = 255 - gray
        median = 255 - median
    # Use contrast relative to paper, including faint strokes and reverse print.
    bits = (gray < median - max(18, int(0.075 * median))).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(bits)
    if n < 2 or n > 2200:
        return None
    x, y, w, h, a = stats.T
    keep = (x > 0) & (y > 0) & (x + w < gray.shape[1]) & (y + h < gray.shape[0]) & (a >= 2)
    keep[0] = False
    mask = keep[labels]
    if not 0.004 < mask.mean() < 0.45:
        return None
    return gray, mask


def _inside_paper(data, zone, block):
    """Exclude border texture without discarding any detected character."""
    if len(block["lines"]) < 2:
        # A lone label or sound annotation has no second baseline to confirm
        # its extent. Keep the original edge evidence for the regular review.
        return data
    gray, mask = data
    paper = paper_mask(gray, zone, block["box"])
    if paper is None or paper.all():
        return data
    retained = mask & paper
    if retained.sum() < 20:
        return data
    rejected = mask & ~paper
    x, y = zone[:2]
    for l, t, r, b in block["lines"]:
        section = slice(max(0, t - y), b - y), slice(max(0, l - x), r - x)
        if rejected[section].sum() > max(2, 0.01 * mask[section].sum()):
            return data
    return np.where(paper, gray, np.uint8(255)), retained


def _rows(mask, zone, vertical=False):
    plane = mask.T if vertical else mask
    counts = plane.sum(1)
    # Preserve narrow letters, punctuation and tiny stand-alone short words.
    active = counts >= max(2, min(6, round(0.009 * plane.shape[1])))
    runs = np.flatnonzero(np.diff(np.r_[0, active, 0].astype(int))).reshape(-1, 2)
    bands = []
    for a, t in runs:
        if t - a < 3:
            continue
        cols = np.flatnonzero(plane[a:t].any(0))
        if len(cols) < 2:
            continue
        l, r = int(cols[0]), int(cols[-1]) + 1
        if (
            vertical
            and bands
            and a - bands[-1][3] <= max(1, (t - a) * 0.10)
            and min(bands[-1][2], r) - max(bands[-1][0], l) > 0
        ):
            prev = bands.pop()
            l, a, r = min(l, prev[0]), prev[1], max(r, prev[2])
        bands.append((l, int(a), r, int(t)))
    if not 1 <= len(bands) <= 30:
        return []
    thick = np.asarray([t - y for x, y, r, t in bands])
    em = float(np.median(thick))
    if em < 4 or max(thick) > em * 2.15 or min(thick) < em * 0.29:
        return []
    # Reject several independent columns of print, unless already separated.
    centers = [(x + r) * 0.5 for x, y, r, t in bands]
    if np.ptp(centers) > max(em * 2.5, plane.shape[1] * 0.43):
        return []
    if len(bands) > 1 and max(b[1] - a[3] for a, b in zip(bands, bands[1:])) > 2.0 * em:
        return []
    x, y = zone[:2]
    if vertical:
        return [[x + a, y + l, x + t, y + r] for l, a, r, t in reversed(bands)]
    return [[x + l, y + a, x + r, y + t] for l, a, r, t in bands]


def _column_coverage(proposals, columns):
    explained = {}
    for proposal in proposals:
        box = proposal[0]
        coverage = [v.overlap(box, col) / max(1, v.area(col)) for col in columns]
        n = coverage.index(max(coverage))
        if (
            coverage[n] >= 0.75
            and v.overlap(box, columns[n]) >= 0.35 * v.area(box)
            and sum(q > 0.20 for q in coverage) == 1
        ):
            if n not in explained or coverage[n] > explained[n][0]:
                explained[n] = (coverage[n], proposal)
    return explained


def rescue_columns(image, native, models):
    """Only replace isolated groups with unresolved long parallel ink runs."""
    papers = {}
    v.measure(image, [], regions_only=True, papers=papers)
    proposals = list(native)
    checked = changed = 0
    for zone in sorted(papers.values(), key=v.area, reverse=True)[:80]:
        if checked >= 8:
            break
        if not 1800 <= v.area(zone) <= 620000:
            continue
        data = _ink(image, zone)
        if data is None:
            continue
        columns = _rows(data[1], zone, vertical=True)
        if not 2 <= len(columns) <= 6 or any(b - y < 2.5 * (r - x) for x, y, r, b in columns):
            continue
        local = [q for q in proposals if v.overlap(q[0], zone)]
        anchored = _column_coverage(local, columns)
        if any(v.overlap(q[0], zone) != v.area(q[0]) for q in local) or len(anchored) == len(
            columns
        ):
            continue
        # A nearly complete column with a separate tail is already evidence
        # for the whole-bubble recognizer. Do not recrop it or drop its tail.
        if any(ratio < 0.95 for ratio, _ in anchored.values()):
            continue
        models.check()
        checked += 1
        left, top, right, bottom = zone
        rotated = np.ascontiguousarray(np.rot90(image[top:bottom, left:right], -1))
        try:
            rebuilt = [
                ([left + y, bottom - r, left + b, bottom - x], score, angle)
                for (x, y, r, b), score, angle in v.raw_db(rotated, models)
            ]
        except Exception:
            models.check()
            break
        matches = _column_coverage(rebuilt, columns)
        if len(rebuilt) != len(columns) or len(matches) != len(columns):
            continue
        proposals = [q for q in proposals if not v.overlap(q[0], zone)]
        proposals.extend(anchored.get(i, matches[i])[1] for i in range(len(columns)))
        changed += 1
    if checked:
        models.log(f"竖排局部补检 · 复查 {checked} 处 · 补全 {changed} 处")
    return proposals


def _normalized(gray, zone, line, vertical, alternate=False):
    l, t = zone[:2]
    x, y, r, b = line
    roi = gray[y - t : b - t, x - l : r - l]
    lo, hi = np.percentile(roi, [4, 96])
    if hi - lo < 16:
        lo, hi = roi.min(), roi.max()
    view = np.clip((roi.astype(np.float32) - lo) * (255 / max(1.0, float(hi - lo))), 0, 255).astype(
        np.uint8
    )
    em = roi.shape[1] if vertical else roi.shape[0]
    pad = max(1, round(em * (0.14 if alternate else 0.22)))
    a, c = (pad * 2, pad) if vertical else (pad, pad * 2)
    view = cv2.copyMakeBorder(view, a, a, c, c, cv2.BORDER_CONSTANT, value=255)
    if alternate:
        if max(view.shape) < 850:
            view = cv2.resize(view, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        view = cv2.threshold(view, 0, 255, cv2.THRESH_OTSU | cv2.THRESH_BINARY)[1]
    return cv2.cvtColor(view, cv2.COLOR_GRAY2RGB)


def _read(patches, models, language, vertical):
    if vertical:
        result = []
        for i in range(0, len(patches), 4):
            models.check()
            batch = patches[i : i + 4]
            if len(batch) == 1 or models.data.get("manga_single"):
                result.extend(v.manga(p, models) for p in batch)
            else:
                try:
                    result.extend(v.manga_batch(batch, models))
                except Exception:
                    models.check()
                    models.data["manga_single"] = True
                    result.extend(v.manga(p, models) for p in batch)
        return result
    return v.ctc_batch(patches, models, "en" if language == "en" else "multi")


def _combine(values, language):
    text = (" " if language == "en" else "").join(s.strip() for s, _ in values if s.strip())
    if language == "en":
        text = re.sub(r"(?<=[A-Za-z])- (?=[A-Za-z])", "-", text)
    return text


def _matches(a, b):
    return SequenceMatcher(None, normal(a), normal(b), autojunk=False).ratio()


def _readable(text, lang):
    if not text or len(text) > 1200 or re.search(
        r"[\x00-\x1f\ufffd]|https?://|www\.|©|\.com\b|@\w", text, re.I
    ):
        return False
    if lang == "en":
        return bool(re.search("[a-zA-Z0-9]", text) and not v.JP.search(text))
    return bool(v.JP.search(text) or re.search("[a-zA-Z0-9]", text))


def _complete_reading(text, original):
    """A high score on a cropped fragment cannot justify dropping the rest."""
    a, b = normal(text), normal(original)
    if len(a) < len(b) * 0.72 or len(re.findall(r"\d+", a)) < len(re.findall(r"\d+", b)):
        return False
    negative = r"\b(?:not|never|no)\b|n['’]t\b|ない|ません"
    return not re.search(negative, original, re.I) or bool(re.search(negative, text, re.I))


def _best_reading(block, readings, others, *, repeated=False):
    """Rank complete transcripts, not a mosaic of individually high-scoring columns."""
    from .print_recovery import _dialogue_context

    if (
        block.get("ocr_issue") != "多次识别结果不一致" or not readings
        or block.get("uncertain_rows") or block.get("dst")
        or block.get("manual") or block.get("manual_box") or block.get("manual_dst")
        or block.get("artwork") or block.get("decorated") or block.get("annotation")
        or block.get("kind") in ("标题", "拟声词")
        or block.get("sound") in ("音效", "疑似音效")
        or not (repeated or _dialogue_context(block, others) or block.get("ctd"))
    ):
        return False
    old, lang = block["src"], block["lang"]
    choices = []
    seen = set()
    for rows in readings:
        if len(rows) != len(block["lines"]) or not rows or not all(
            pair and 0.68 <= pair[1] <= 1 and _readable(pair[0], lang) for pair in rows
        ):
            continue
        text = _combine(rows, lang)
        if not _readable(text, lang) or not (v.JP if lang == "ja" else v.EN).search(text):
            continue
        seen.add(normal(text))
        if block["score"] >= 0.78 and (
            not _complete_reading(text, old) or re.findall(r"\d+", text) != re.findall(r"\d+", old)
        ):
            continue
        if repeated and len(normal(text)) < 0.72 * len(normal(old)):
            continue
        choices.append((text, float(np.mean([c for _, c in rows]))))
    if not choices:
        return False
    # Compare a whole-bubble score only against whole readings. Never mix
    # original and re-read Japanese columns from different word orders.
    strongest = max(choices, key=lambda p: p[1])
    if not block.get("_ocr_rows") and 0.68 <= block["score"] <= 1 and _readable(old, lang):
        seen.add(normal(old))
        if _complete_reading(old, strongest[0]):
            choices.insert(0, (old, block["score"]))
    if len(seen) < 2 and not (repeated and normal(strongest[0]) != normal(old)):
        return False
    text, score = max(choices, key=lambda p: p[1])
    accept(block, text, "置信度择优", score)
    return True


def _choose_reading(block, lines, passes, *, others=()):
    """Last resort for differing readings of the same complete, aligned print."""
    if (
        block.get("ocr_issue") != "多次识别结果不一致"
        or block.get("uncertain_rows")
        or block.get("dst")
        or block.get("annotation")
        or block.get("sound") in ("音效", "疑似音效")
        or not 1 <= len(lines) == len(block["lines"]) <= 30
        or not passes
        or any(len(values) != len(lines) for values in passes)
    ):
        return False
    lang = block["lang"]
    old = block["src"]
    # Wide captions can arrive as DB rows only. Manga OCR resizes the entire
    # paragraph to one square. Prefer complete, independently repeated lines
    # over a weak whole-patch reading, never a credit or isolated symbol.
    confirmed_rows = (
        lang == "ja" and not block["vertical"] and not block.get("_ocr_rows")
        and block["score"] < 0.68 and len(lines) >= 2 and len(passes) >= 4
        and all(
            a and b and 0.90 <= min(a[1], b[1]) <= max(a[1], b[1]) <= 1
            and normal(a[0]) == normal(b[0]) and len(re.findall("[ぁ-ゖァ-ヺ]", a[0])) >= 2
            and _readable(a[0], lang)
            for a, b in zip(passes[2], passes[3])
        )
    )
    if not (block.get("bubble") or block.get("ctd") or confirmed_rows):
        return False
    # A sparse local recheck explicitly targets particular rows. For the
    # other rows reuse their original aligned readings with the original
    # scores. Never fill a missing recognition from another speculative pass.
    anchored = passes[0]
    complete = []
    for i, values in enumerate(passes):
        if not any(values):
            continue
        if i in (2, 3, 6, 7) and block.get("_ocr_rows"):
            values = [a if b is None else b for a, b in zip(anchored, values)]
        complete.append(values)
    if not _best_reading(block, complete, others, repeated=confirmed_rows):
        return False
    _keep_rows(block, lines, *passes)
    return True


def _aligned_first(block, lines, key="_ocr_rows"):
    """Associate first-pass readings by location. A missing line shifts all later indices."""
    previous = block.get(key, [])
    old = block["lines"]
    if not old or len(previous) != len(old):
        return [None] * len(lines)
    # Both directions must have a unique winner. A merged detection cannot
    # supply a reliable first reading for either half of the split.
    scores = [[v.overlap(line, b) / max(1, v.area(line)) for b in old] for line in lines]
    aligned = []
    for j, row in enumerate(scores):
        best = max(row)
        i = row.index(best)
        competing = max(
            [
                0.0,
                *(s for k, s in enumerate(row) if k != i),
                *(r[i] for k, r in enumerate(scores) if k != j),
            ]
        )
        aligned.append(previous[i] if best >= 0.50 and best - competing >= 0.12 else None)
    return aligned


def _retains_columns(base, readings):
    """Allow insertions of entire columns only, never shuffled or dropped characters."""
    offsets = {0}
    for value, _ in readings:
        col = normal(value)
        offsets |= {i + len(col) for i in offsets if base.startswith(col, i)}
    return bool(base) and len(base) in offsets


def _detached_mark(block, zone, mask, lines, extra, reads, binary, reread):
    """A detached symbol or sparse border must not veto an intact Japanese stack."""
    if (
        not block.get("bubble")
        or not block.get("ctd")
        or block["score"] < 0.90
        or len(block["lines"]) > 2
        or len(lines) != 2
        or len(extra) != 1
        or len(v.JP.findall(block["src"])) < 3
    ):
        return False
    j = lines.index(extra[0])
    i = 1 - j
    main, mark = lines[i], lines[j]
    x, _, r, _ = block["box"]
    a, t, b, d = mark
    em = np.median([right - left for left, _, right, _ in block["lines"]])
    # Both treatments must independently confirm the original, covering every
    # detector column. Never join the outlying strokes to the removal mask.
    if (
        i not in reread or j not in reread
        or min(reads[i][1], binary[i][1]) < 0.90
        or not normal(reads[i][0]) == normal(binary[i][0]) == normal(block["src"])
        or v.overlap(main, block["box"]) != v.area(main)
        or any(v.overlap(main, row) < 0.60 * v.area(row) for row in block["lines"])
        or max(a - r, x - b) < max(8, 0.20 * em)
    ):
        return False
    first, confidence = reads[j]
    other, _ = binary[j]
    if normal(first) == normal(other) or re.search(r"\d", first + other):
        return False
    ox, oy = zone[:2]
    pixels = mask[t - oy : d - oy, a - ox : b - ox]
    if not pixels.size:
        return False
    n, _, stats, _ = cv2.connectedComponentsWithStats(pixels.astype(np.uint8))
    if n == 2:
        # A solid stand-alone symbol, with no corroborated letter reading.
        return (
            max(pixels.shape) <= 1.15 * em and pixels.mean() > 0.46
            and len(first) == 1 and unicodedata.category(first).startswith("S")
            and len(other) <= 1
        )
    # Fragmented ink along the outside edge of the balloon. A genuine faint
    # column, single numeral, or short word must still trigger normal review.
    return (
        n > 5 and pixels.shape[0] > 4 * em and pixels.mean() < 0.06
        and pixels.any(1).mean() < 0.5 and stats[1:, 2:4].max() < 0.45 * em
        and confidence < 0.52 and not any(ch.isalnum() for ch in other)
    )


def _evidence(block):
    rows = block.get("_ocr_rows", [])
    missed = block.get("uncertain_rows") or any(not s for s, _ in rows)
    weak = block["score"] < 0.7 or any(c < 0.66 for _, c in rows)
    disputed = any(
        a and b and normal(a) != normal(b) and (min(c, d) >= 0.82 or v.JP.search(b))
        for (a, c), (b, d) in zip(rows, block.get("_ocr_alts", []))
    )
    return bool(missed), weak or disputed


def _complete_paper(image, block, paper, others, zone):
    """Look beyond a clipped local crop only on isolated, well-structured paper."""
    old = block["lines"]
    if (
        not paper
        or not zone
        or paper == zone
        or not 2 <= len(old) <= 12
        or v.area(paper) > min(450000, 25 * v.area(block["box"]))
        or any(o is not block and v.overlap(paper, o["box"]) for o in others)
    ):
        return None
    data = _ink(image, paper)
    if not data:
        return None
    data = _inside_paper(data, paper, block)
    vertical = block["vertical"]
    rows = _rows(data[1], paper, vertical)
    if not len(old) < len(rows) <= len(old) + 2:
        return None
    aligned = set()
    extra = []
    for row in rows:
        fractions = [v.overlap(row, a) / max(1, v.area(row)) for a in old]
        if max(fractions) >= 0.78 and sum(q > 0.3 for q in fractions) == 1:
            aligned.add(fractions.index(max(fractions)))
        elif max(fractions) < 0.15 and v.overlap(row, zone) < 0.8 * v.area(row):
            extra.append(row)
        else:
            return None
    if not extra or len(aligned) != len(old):
        return None
    for x, y, r, b in extra:
        length, thickness = (b - y, r - x) if vertical else (r - x, b - y)
        if length < 1.35 * thickness or thickness < 5:
            return None
        ink = data[1][y - paper[1] : b - paper[1], x - paper[0] : r - paper[0]]
        if not 0.04 < ink.mean() < 0.72 or cv2.connectedComponents(ink.astype(np.uint8))[0] < 3:
            return None
    return paper, data, rows


def _tilted(image, block, others, models):
    from .slanted import isolate

    if any(v.overlap(block["box"], b["box"]) for b in others if b is not block):
        return False
    run = isolate(image, block)
    if not run:
        return False
    models.check()
    lang = block["lang"]
    patches = run["patches"]
    first = _read(patches, models, lang, False)
    models.check()
    second = (
        v.ctc_batch(patches, models, "multi")
        if lang == "en"
        else _read(patches, models, lang, True)
    )
    order = run["order"]
    if len(first) != len(order) or len(second) != len(order):
        return False
    old, alt = block.get("_ocr_rows", []), block.get("_ocr_alts", [])
    text = _combine(first, lang)
    selected = list(first)
    remember(block, block["src"], text, _combine(second, lang))
    for i, ((word, score), (other, confidence)) in enumerate(zip(first, second)):
        if (
            not word.strip()
            or not _print_match(word, other)
            or score < 0.88
            or confidence < 0.82
            or not re.search(r"[^\W_]", word)
        ):
            return False
        j = order[i]
        if len(old) != len(order):
            continue
        prior, quality = old[j]
        if not prior:
            continue
        if _print_match(prior, word):
            if quality >= 0.88 and (
                len(normal(prior)) > len(normal(word))
                or (re.search(r"['’]\s+\w", word) and not re.search(r"['’]\s+\w", prior))
            ):
                selected[i] = (prior, quality)
            continue
        # A strong new pair alone cannot rewrite numbers, short words or two
        # independent, matching first readings. Keep disputed evidence local.
        if (
            min(score, confidence) < 0.90
            or len(normal(word)) < 4
            or _matches(prior, word) < 0.80
            or re.findall(r"\d+", prior) != re.findall(r"\d+", word)
            or (len(alt) == len(order) and alt[j][1] > 0.78 and _print_match(prior, alt[j][0]))
            or (
                quality >= 0.8
                and any(
                    token.casefold() not in word.casefold()
                    for token in re.findall(r"\b\w{1,3}\b|\b\w+['’]\w+\b", prior)
                )
            )
        ):
            return False
    if len(old) != len(order) and _matches(block["src"], text) < 0.90:
        return False
    block.update(
        lines=[block["lines"][i] for i in order],
        slant_checked=run["signature"],
        line_height=run["height"],
    )
    accept(block, _combine(selected, lang), "倾斜逐行复核", np.mean([c for _, c in first]))
    return True


def _trim_flecks(lines, mask, zone, originals, vertical):
    """An isolated bit of artwork far outside a row must not extend its eraser."""
    out = []
    for row in lines:
        prior = max(originals, key=lambda box: v.overlap(box, row))
        if v.overlap(row, prior) < 0.5 * v.area(row):
            out.append(row)
            continue
        x, y, r, b = row
        ink = mask[y - zone[1] : b - zone[1], x - zone[0] : r - zone[0]]
        plane = ink.T if vertical else ink
        em = plane.shape[0]
        axis = int(vertical)
        corrected = list(row)
        for side in (0, 2):
            over = (row[axis + side] - prior[axis + side]) * (side - 1)
            if over < 1.6 * em:
                continue
            view = plane[:, ::-1] if side else plane
            active = np.flatnonzero(view.any(0))
            gaps = np.flatnonzero(np.diff(active) > 1.45 * em)
            for gap in gaps:
                first = int(active[gap + 1])
                small = np.flatnonzero(view[:, :first].any(1))
                if (
                    first <= over + 0.3 * em
                    and 0 < small.size
                    and np.ptp(small) + 1 < em * 0.38
                    and (
                        active[gap] < em * 0.38
                        or (gap + 1 < em * 0.30 and view[:, :first].sum() < 0.025 * em**2)
                    )
                ):
                    corrected[axis + side] += (1 - side) * first
                    break
                # More distant gaps would discard a real glyph or word.
                if first > over + 0.3 * em or small.size >= 0.38 * em:
                    break
        out.append(corrected)
    return out


def retry_lines(image, block):
    """Do not make the rejected crop the sole reference when revisiting a page."""
    previous = block["ocr_lines"]
    original = block.get("lines")
    if not original or len(previous) != len(original) or block.get("angle"):
        return previous
    zone = v.clamp(v.union([block["box"], *previous]), image.shape[1], image.shape[0], 4)
    data = _ink(image, zone) if v.area(zone) < 950_000 else None
    return _trim_flecks(previous, data[1], zone, original, block["vertical"]) if data else previous


def _probe(image, block, paper, others, models, *, force=False):
    vertical = block["vertical"]
    language = block["lang"]
    missed, weak = _evidence(block)
    weak = weak or force
    if missed:
        block["uncertain_rows"] = True
    if not vertical and abs(block.get("angle", 0)) >= 3 and len(block["lines"]) >= 3:
        mids = [y + d for _, y, _, d in block["lines"]]
        if missed or weak or mids != sorted(mids):
            if _tilted(image, block, others, models):
                return
            if abs(block["angle"]) > 8 or mids != sorted(mids):
                hold(block, "倾斜文字或混排文字识别不完整")
                return
    if missed and not paper and not block.get("bubble"):
        hold(block, "有文字行未读全，无法确认气泡边界")
        return
    if not (paper or block.get("bubble") or len(block["lines"]) >= 2 or missed):
        return
    if abs(block.get("angle", 0)) > 8 or (vertical and language != "ja"):
        if missed or weak:
            hold(block, "倾斜文字或混排文字识别不完整")
        return
    zone = _extent(block, others, paper, image.shape)
    stacked = bool(block.get("stack_parent"))
    extended = None if stacked else _complete_paper(image, block, paper, others, zone)
    if extended:
        zone, data, lines = extended
    else:
        data = _ink(image, zone) if zone else None
        if data and (paper or block.get("bubble")):
            data = _inside_paper(data, zone, block)
    if data is None:
        if missed or weak:
            hold(block, "文字行不全或对比度不足")
        return
    gray, mask = data
    if stacked:
        # Mask the other speaker's rows, not its overlapping bounding rectangle.
        x, y = zone[:2]
        for other in others:
            if other is block or not adjacent_stacks(block, other):
                continue
            for l, a, r, d in other["lines"]:
                if v.overlap([l, a, r, d], zone):
                    mask[max(0, a - y) : d - y, max(0, l - x) : r - x] = False
    if not extended:
        lines = _rows(mask, zone, vertical)
    old = block["lines"]
    text = block["src"]
    if not lines:
        if missed or weak:
            hold(block, "无法确认行列边界")
        return
    if old:
        lines = _trim_flecks(lines, mask, zone, old, vertical)
    thickness = [r - x if vertical else t - y for x, y, r, t in lines]

    # Compare ink coverage per row, including rows the detector never proposed.
    matches = [max(old, key=lambda x: v.overlap(row, x)) for row in lines]
    coverage = [v.overlap(row, prior) / v.area(row) for row, prior in zip(lines, matches)]
    extra = [row for row, ratio in zip(lines, coverage) if ratio < 0.35]
    more = len(lines) > len(old)
    # One letter clipped off a long line moves the coverage ratio very little.
    axis = int(vertical)
    edges = [
        ratio < 0.78
        or max(prior[axis] - row[axis], row[axis + 2] - prior[axis + 2]) >= max(3, 0.20 * em)
        for row, prior, em, ratio in zip(lines, matches, thickness, coverage)
    ]
    clipped = any(edges)
    small = min(thickness) < (17 if vertical else 13)
    if not (missed or weak or more or clipped or small):
        return
    if len(lines) < len(old) and not (weak or missed):
        # Joined glyphs are not evidence that the first pass was wrong.
        return
    if vertical and (len(lines) > 9 or len(lines) == 1 and not (weak or missed or clipped)):
        if missed or weak:
            hold(block, "竖排文字需要核对")
        return
    recovered = more or bool(extra)
    bounded = bool(paper or block.get("bubble")) or all(
        v.overlap(row, block["box"]) == v.area(row) for row in lines
    )
    if extra and (not bounded or len(lines) > len(old) + 3):
        # Never recruit independent lettering from the adjacent artwork.
        if missed or weak:
            hold(block, "文字可能超出识别范围")
        return
    # The new ink must account for a substantial part of the original region.
    new_area = v.union(lines)
    if v.overlap(new_area, block["box"]) < 0.32 * v.area(block["box"]):
        if missed or weak:
            hold(block, "文字与原框位置不一致")
        return
    if extra:
        # An inference failure must not turn a detected gap back into a
        # high-confidence partial reading. Keep the area for manual review.
        block["uncertain_rows"] = True
        if len(lines) >= len(old) and not any(
            v.overlap(new_area, other["box"]) for other in others if other is not block
        ):
            block["ocr_lines"] = lines
    models.check()
    # Keep reliable rows intact when a different row in the bubble needs work.
    # In auto mode both recognizers ran on the original, at no extra cost.
    first = _aligned_first(block, lines)
    alternative = _aligned_first(block, lines, "_ocr_alts")
    values = list(first)
    inspect = []
    for i, (a, b) in enumerate(zip(first, alternative)):
        agreed = a and b and min(a[1], b[1]) >= 0.94 and normal(a[0]) == normal(b[0])
        if (
            force
            or not a
            or not a[0]
            or a[1] < 0.90
            or edges[i]
            or thickness[i] <= 7
            or (b and normal(a[0]) != normal(b[0]))
            or (not agreed and thickness[i] < 13)
            or v.area(matches[i]) > 3.5 * v.area(lines[i])
        ):
            inspect.append(i)
    if not inspect:
        if missed:
            hold(block, "有文字行未读全")
        return
    patches = [_normalized(gray, zone, lines[i], vertical) for i in inspect]
    results = _read(patches, models, language, vertical)
    if len(results) != len(inspect):
        hold(block, "本地复核返回行数不符")
        return
    for i, value in zip(inspect, results):
        values[i] = value
    alt = _combine(values, language)
    base = normal(text)
    full = len(values) == len(lines) and all(s.strip() and c >= 0.70 for s, c in values)
    tiny = {i for i, h in enumerate(thickness) if h <= 6 and not vertical}
    # A typography-only difference is safe only for a complete, aligned re-read.
    # The original spelling and emphasis remain byte-for-byte intact.
    same_print = (
        full
        and len(old) == len(lines)
        and not (extra or missed or tiny or clipped)
        and all(
            orig and min(orig[1], verdict[1]) >= 0.78 and _print_match(orig[0], verdict[0])
            for orig, verdict in zip(first, values)
        )
    )
    if same_print and normal(alt) != base and normal(_combine(first, language)) == base:
        remember(block, alt)
        accept(block, text, "标点复核", np.mean([c for _, c in values]))
        return
    if (
        full
        and normal(alt) == base
        and not extra
        and not missed
        and not tiny
        and len(lines) >= len(old)
    ):
        if weak and len(lines) >= len(old):
            accept(
                block,
                alt if alt.casefold() == text.casefold() else text,
                "本地复核",
                np.mean([c for _, c in values]),
            )
        return
    # A different reading is evidence, not a reason to blindly substitute.
    # Run a second treatment only on differing or uncertain rows.
    different = []
    for i in inspect:
        s, c = values[i]
        if not first[i] or normal(s) != normal(first[i][0]) or c < 0.80 or not s or i in tiny:
            different.append(i)
    variants = list(values)
    if different:
        more_patches = [_normalized(gray, zone, lines[i], vertical, True) for i in different]
        more_values = _read(more_patches, models, language, vertical)
        if len(more_values) != len(different):
            hold(block, "本地复核返回行数不符")
            return
        for i, choice in zip(different, more_values):
            variants[i] = choice
    other = _combine(variants, language)
    chosen = []
    ambiguous = False
    for i, ((s, c), (s2, c2)) in enumerate(zip(values, variants)):
        old_row = first[i]
        if s and normal(s) == normal(s2) and c >= 0.78 and c2 >= 0.68:
            # Casing can differ on a tiny glyph. Retain the stronger actual
            # reading rather than imposing casing from a glossary.
            chosen.append((s, c) if c >= c2 else (s2, c2))
        elif old_row and old_row[0] and normal(old_row[0]) in (normal(s), normal(s2)):
            second = alternative[i]
            # Binarization can destroy an intact thin stroke. A tiny row is
            # safe only with repeated agreement, never one high score alone.
            consistent = normal(s) == normal(s2) and max(c, c2) >= 0.80
            independent = (
                second
                and second[1] >= 0.80
                and min(old_row[1], c) >= 0.95
                and normal(second[0]) == normal(old_row[0]) == normal(s)
            )
            if (i in tiny and not (consistent or independent)) or (
                second
                and second[1] >= 0.82
                and normal(second[0]) != normal(old_row[0])
                and normal(second[0]) in (normal(s), normal(s2))
            ):
                ambiguous = True
            chosen.append(old_row)
        else:
            ambiguous = True
            chosen.append((s, c) if c >= c2 else (s2, c2))
    candidate = _combine(chosen, language)
    same = normal(candidate) == base
    if same and not (missed or extra or weak or (ambiguous and tiny)):
        return
    if (
        (not full or ambiguous)
        and not (weak or missed or extra or more)
        and _matches(text, candidate) < 0.55
    ):
        # An unreliable alternative alone must not replace good original text.
        return
    if not same or missed or weak or extra or ambiguous:
        remember(block, text, alt, other, candidate)
    supported = (
        len(chosen) == len(lines) and not ambiguous and all(s and c >= 0.68 for s, c in chosen)
    )
    close = bool(base) and _matches(text, candidate) >= 0.68
    # A middle column breaks a substring match. Require the original text to
    # survive in reading order once just the newly found regions are removed.
    preserved = bool(base and extra) and base == normal(
        _combine([value for row, value in zip(lines, chosen) if row not in extra], language)
    )
    if vertical and more and not extra:
        # A coarse detector may return the entire bubble as a single region.
        preserved = _retains_columns(base, chosen)
    close = close or preserved
    if not base:
        close = len(lines) >= 2 and bool(paper)
    # Don't let a high-scoring partial transcript remove a detected row.
    if len(lines) < len(old) or (base and len(normal(candidate)) < 0.72 * len(base)):
        supported = False
    if recovered and not bounded:
        supported = False
    if vertical and not same and not (more and preserved and full):
        supported = False
    if not re.search(r"[^\W_]", candidate, re.UNICODE) or re.search(r"[\x00-\x1f\ufffd]", candidate):
        supported = False
    conflict = any(
        v.overlap(row, other_block["box"])
        for row in lines
        for other_block in others
        if other_block is not block and not adjacent_stacks(block, other_block)
    )
    if conflict:
        supported = False
    if (
        vertical and extra and ambiguous and bounded and not (missed or weak or conflict)
        and _detached_mark(block, zone, mask, lines, extra, values, variants, different)
    ):
        block.pop("ocr_lines", None)
        accept(block, text, "置信度择优", block["score"])
        return
    if (
        (recovered or clipped)
        and not conflict
        and bounded
        and len(lines) >= len(old)
        and (close or not base)
    ):
        # Carry confirmed geometry forward for erasure even if the user must
        # decide between two transcriptions. Never erase unconfirmed text.
        block["ocr_lines"] = lines
    if supported and close and not ((extra or missed) and same):
        if same:
            candidate = text
        accept(
            block,
            candidate,
            "本地补读" if recovered or missed else "本地复核",
            np.mean([c for _, c in chosen]),
        )
        apply_geometry(block)
    elif (
        missed
        or weak
        or more
        or extra
        or (ambiguous and tiny)
        or (not same and (full or _matches(text, candidate) >= 0.6))
    ):
        passes = [
            first,
            alternative,
            [v if i in inspect else None for i, v in enumerate(values)],
            [v if i in different else None for i, v in enumerate(variants)],
        ]
        if not conflict and lines == (block.get("ocr_lines") or old):
            _keep_rows(block, lines, *passes)
        hold(block, "检测到未读全的行或列" if recovered or missed else "多次识别结果不一致")
        # Keep raw scores only for this call. A prior UI candidate, a displaced
        # line or a missing row cannot participate in the confidence fallback.
        if (
            not (missed or recovered or clipped or conflict or tiny)
            and matches == old
            and (not block.get("_ocr_rows") or all(first))
        ):
            return lines, passes


def apply_geometry(block):
    lines = block.pop("ocr_lines", None)
    if lines and not block.get("manual_box"):
        block.update(lines=lines, box=v.union([block["box"], *lines]), recovered=True)
        block.pop("balloon", None)
        block.pop("capacity", None)


def _orphan(image, zone, owner, models, lang):
    # Strong evidence is required to promote a new region without either
    # detector's initial vote. Structured, aligned rows inside bounded paper.
    data = _ink(image, zone)
    if data is None:
        return
    gray, mask = data
    whole = {}
    for vertical in (False,) if lang == "en" else (False, True):
        lines = _rows(mask, zone, vertical)
        if not 2 <= len(lines) <= 12:
            continue
        widths = [b - y if vertical else r - x for x, y, r, b in lines]
        heights = [r - x if vertical else b - y for x, y, r, b in lines]
        if (
            min(heights) < 6
            or max(heights) > min(heights) * 1.55
            or np.median(widths) < 2.2 * np.median(heights)
        ):
            continue
        if sum(v.area(row) for row in lines) < 0.035 * v.area(zone):
            continue
        x, y, r, t = v.union(lines)
        if min(x - zone[0], y - zone[1], zone[2] - r, zone[3] - t) < max(3, 0.4 * min(heights)):
            continue
        if any(v.area(row) > 200_000 for row in lines):
            continue
        patches = [_normalized(gray, zone, row, vertical) for row in lines]
        language = "ja" if vertical or lang == "ja" else "en"
        values = None
        if not vertical and lang == "auto":
            check = _read(patches, models, "ja", False)
            if v._japanese(check, lang):
                language = "ja"
                values = check
        if values is None:
            values = _read(patches, models, language, vertical)
        if not all(s.strip() and c >= 0.88 for s, c in values):
            continue
        text = _combine(values, language)
        if len(normal(text)) < 5 or not re.search(r"[A-Za-zぁ-ヺ一-龯]", text):
            continue
        if language == "ja":
            # A regular grid of kana can score highly read across columns in the
            # wrong order. Verify the reading order with the intact text block.
            if not v.JP.search(text):
                continue
            key = x, y, r, t
            if key not in whole:
                whole[key] = v.manga(_normalized(gray, zone, key, vertical), models)
            original, confidence = whole[key]
            if confidence < 0.76 or _matches(text, original) < 0.92:
                continue
        confirm = _read(
            [_normalized(gray, zone, row, vertical, True) for row in lines],
            models,
            language,
            vertical,
        )
        if normal(_combine(confirm, language)) != normal(text) or min(c for s, c in confirm) < 0.77:
            continue
        return dict(
            box=[x, y, r, t],
            lines=lines,
            vertical=vertical,
            angle=0,
            lang=language,
            score=round(float(np.mean([c for _, c in values])), 3),
            src=text,
            dst="",
            bubble=True,
            _owner=owner,
            reason="",
            skip=False,
            ctd=False,
            recovered=True,
            ocr_method="气泡补检",
        )


def review(image, blocks, papers, models, lang, *, targets=None):
    from .print_recovery import recover, recover_pair

    original = list(blocks)
    splits = {}
    occupied = {b.get("_owner") for b in blocks}
    for b in original:
        if targets is not None and id(b) not in targets:
            continue
        if (
            b.get("manual")
            or b.get("manual_box")
            or b.get("manual_dst")
            or b.get("dst")
            or (b.get("skip") and not b.get("reason"))
            or b.get("artwork")
            or b.get("decorated")
            or b.get("paragraph")
            or b.get("reason") not in ("", "识别存疑")
        ):
            continue
        try:
            observations = _probe(
                image,
                b,
                papers.get(b.get("_owner")),
                original,
                models,
                force=targets is not None and not b.get("_ocr_alts"),
            )
            if b.get("skip") and not recover(image, b, original, models, observations):
                if observations and _choose_reading(b, *observations, others=original):
                    continue
                if targets is None:
                    parts = recover_pair(image, b, original, models)
                    if parts:
                        splits[id(b)] = parts
        except Exception:
            # Optional ONNX backends raise several unrelated exception types.
            # Cancellation must still propagate through the model callback.
            models.check()
            if targets is not None or any(_evidence(b)):
                hold(b, "本地复核未完成")
    if targets is not None:
        return
    if splits:
        # Keep the neighbouring proposals fixed for the entire review. Only
        # a fresh scan may replace one original with several independent IDs.
        blocks[:] = [p for b in original for p in splits.get(id(b), (b,))]
    # Keep the optional pass bounded even on dense pages with many tiny holes.
    possible = [
        (owner, z)
        for owner, z in papers.items()
        if owner not in occupied
        and 1800 <= v.area(z) <= min(620000, image.shape[0] * image.shape[1] * 0.36)
    ]
    checked = 0
    for owner, z in sorted(possible, key=lambda entry: -v.area(entry[1])):
        if checked >= 12:
            break
        if any(v.overlap(z, b["box"]) for b in blocks):
            continue
        checked += 1
        models.check()
        try:
            new = _orphan(image, z, owner, models, lang)
        except Exception:
            models.check()
            continue
        if new:
            blocks.append(new)
    fixed = sum(bool(b.get("ocr_method")) for b in blocks)
    held = sum(bool(b.get("ocr_issue")) for b in blocks)
    if fixed or held:
        models.log(f"气泡复核 · 补读或确认 {fixed} 框 · 待核对 {held} 框")

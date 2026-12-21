"""Local evidence for covers, illustrations, title pages and speech bubbles."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata

import cv2
import numpy as np

from . import sounds

_COVER = re.compile(
    r"(?:^|[\s._()\[\]\-\d])(?:(?:front|back)[ _-]?)?cover(?:[ _-]?(?:front|back))?[\s._()\[\]\-\d]*$|封[面底]|裏?表紙|カバー",
    re.I,
)
_CREDIT = re.compile(
    r"奥付|版[権权權]頁?|著作権|無断転載|転載禁止|発行[者所日]|印刷所|ISBN|all rights reserved|copyright",
    re.I,
)
_AD = re.compile(
    r"広告|廣告|新刊案内|発売中|好評発売|on sale now|order now|advertise(?:ment)?\b|now available", re.I
)
_AFTERWORD = re.compile(r"あとがき|後書き|后记|後記|作者のことば|afterword|author['’]?s? notes?", re.I)
_TOC = re.compile(r"目[次錄録录]|もくじ|table of contents|\bcontents\b", re.I)
_CHAPTER = re.compile(
    r"第?[0-9一二三四五六七八九十百]+\s*[章話话回]|\b(chapter|episode|part)\s*[0-9IVX]+|プロローグ|エピローグ",
    re.I,
)
_BOOK = re.compile(
    r"\bvol(?:ume)?\.?\s*\d+|第?\d+[巻卷]|illustration[s]?\s*by|story\s*by|著者|原作[：:]|comics?\b|漫画[：:]",
    re.I,
)


@dataclass(frozen=True)
class Decision:
    role: str = "正文"
    keep: bool = False
    review: bool = False
    why: str = ""


def named_cover(name):
    stem = unicodedata.normalize("NFKC", Path(name).stem)
    if not _COVER.search(stem):
        return ""
    return "封底" if re.search(r"back[ _-]?cover|cover[ _-]?back|封底|裏表紙", stem, re.I) else "封面"


def _scaled(img, longest):
    h, w = img.shape[:2]
    scale = min(1.0, longest / max(h, w))
    return (
        cv2.resize(
            img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA
        )
        if scale < 1
        else img
    )


def palette(img):
    a = _scaled(img, 160)
    return float(np.mean(a.max(axis=2) - a.min(axis=2) > 34))


def _rulings(gray):
    h, w = gray.shape
    if min(w, h) < 40:
        return 0
    # Long parallel rules count as panel evidence. A lone border is not a grid.
    lines = (gray < 88).astype("uint8")
    total = 0
    for plane in (lines, lines.T):
        length = max(15, int(plane.shape[1] * 0.34))
        horiz = cv2.morphologyEx(plane, cv2.MORPH_OPEN, np.ones((1, length), np.uint8))
        full = horiz.mean(axis=1) > 0.34
        x = int(len(full) * 0.095)
        full = full[x : len(full) - x]
        transitions = np.flatnonzero(np.diff(np.r_[0, full.astype(int), 0])).reshape(-1, 2)
        total += sum(int(t - b <= max(7, len(full) * 0.027)) for b, t in transitions)
    return total


def measure(img, blocks, *, owners=False, regions_only=False, papers=None):
    """Measure at thumbnail resolution. Use enclosed paper, not script or box length, for dialogue."""
    h, w = img.shape[:2]
    small = _scaled(img, 840)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    H, W = gray.shape
    bounds = np.array([W / w, H / h, W / w, H / h])
    for b in blocks:
        b["bubble"] = False
        b.pop("_owner", None)
    for tone, plane in enumerate((gray > 223, gray < 34)):
        _, labels, stats, _ = cv2.connectedComponentsWithStats(plane.astype("uint8"))
        if papers is not None:
            # Save only the geometry of enclosed, paper-like components, including
            # ones with no OCR boxes. Never use this area as an erasure mask.
            possible = np.flatnonzero((stats[:, 4] >= 520) & (stats[:, 4] < W * H * 0.34))
            for i in possible:
                l, u, ww, hh, a = map(int, stats[i])
                if (
                    not i
                    or min(l, u) <= 0
                    or l + ww >= W
                    or u + hh >= H
                    or min(ww, hh) < 18
                    or a < 0.35 * ww * hh
                    or a > 0.94 * ww * hh
                ):
                    continue
                papers[tone, int(i)] = (
                    np.rint(np.array([l, u, l + ww, u + hh]) / bounds).astype(int).tolist()
                )
        for b in blocks:
            if b["bubble"] or b.get("paragraph"):
                continue
            x, y, r, t = np.rint(np.array(b["box"]) * bounds).astype(int)
            bw, bh = r - x, t - y
            if min(bw, bh) < 2:
                continue
            ids = labels[y:t, x:r].ravel()
            if not ids.size:
                continue
            counts = np.bincount(ids)
            counts[0] = 0
            i = int(counts.argmax())
            if not i or counts[i] < 0.30 * bw * bh:
                continue
            l, u, ww, hh, a = map(int, stats[i])
            if l <= 0 or u <= 0 or l + ww >= W or u + hh >= H or a > W * H * 0.34 or a < 0.86 * bw * bh:
                continue
            if ww < bw * 0.96 or hh < bh * 0.96 or a < ww * hh * 0.25:
                continue
            # A rectangular page panel behind a small caption is not an oval balloon.
            if a > ww * hh * 0.91 and ww * hh > bw * bh * 5:
                continue
            if (
                l <= x + bw * 0.15
                and u <= y + bh * 0.15
                and l + ww >= r - bw * 0.15
                and u + hh >= t - bh * 0.15
            ):
                b["bubble"] = True
                if owners:
                    b["_owner"] = (tone, i)
    if regions_only:
        return
    return dict(
        color=palette(small),
        rules=_rulings(gray),
        texture=float((cv2.Canny(gray, 50, 115) > 0).mean()),
        width=w,
        height=h,
    )


def repeated_mark(img, b):
    """Verify repeated, scattered shapes in a drawing without inferring a script."""
    if (
        b.get("ctd", True)
        or b.get("bubble")
        or b.get("balloon")
        or b.get("reason") != "识别存疑"
        or b.get("manual")
        or b.get("manual_box")
        or b.get("manual_dst")
        or b.get("ocr_issue")
        or b.get("dst")
        or len(b.get("lines", [])) != 1
        or len(b.get("src", "").strip()) != 1
    ):
        return False
    x, y, r, t = b["box"]
    short, size = sorted((r - x, t - y))
    if short < 7 or size > min(72, 0.035 * min(img.shape[:2])):
        return False
    pad = size * 3
    l, u = max(0, x - pad), max(0, y - pad)
    sample = img[u : t + pad, l : r + pad]
    gray = cv2.cvtColor(sample, cv2.COLOR_RGB2GRAY)
    if (cv2.Canny(gray, 60, 130) != 0).mean() < 0.19 or gray.std() < 40:
        return False
    pixels = gray[y - u : t - u, x - l : r - l]
    if np.median(pixels) < 128:
        gray = 255 - gray
    count, labels, stats, _ = cv2.connectedComponentsWithStats((gray < 140).astype(np.uint8))
    if not 4 <= count <= 2500:
        return False
    a, top, w, h, area = stats.T
    good = (
        (np.minimum(w, h) >= short * 0.25)
        & (np.maximum(w, h) <= short * 1.05)
        & (a > 0)
        & (top > 0)
        & (a + w < gray.shape[1])
        & (top + h < gray.shape[0])
        & (area > 0.18 * w * h)
        & (area < 0.80 * w * h)
    )
    inside = good & (l + a >= x) & (u + top >= y) & (l + a + w <= r) & (u + top + h <= t)
    if inside.sum() != 1:
        return False
    index = int(np.argmax(inside))

    # Repeated units of an ornament should match in size and silhouette,
    # and occur in two dimensions. A repeated word stays on one baseline.
    def shape(i):
        col, row = a[i], top[i]
        ink = (labels[row : row + h[i], col : col + w[i]] == i).astype(np.float32)
        return cv2.resize(ink, (16, 16), interpolation=cv2.INTER_AREA)

    glyph = shape(index)
    good &= (w >= w[index] * 0.72) & (w <= w[index] * 1.4)
    good &= (h >= h[index] * 0.72) & (h <= h[index] * 1.4)
    same = [i for i in np.flatnonzero(good) if np.abs(shape(i) - glyph).mean() < 0.24]
    if len(same) < 4:
        return False
    coords = np.column_stack((a[same], top[same]))
    scatter = np.linalg.eigvalsh(np.cov(coords.T))
    return bool(scatter[0] > 0.45 * short**2)


def protect_artwork(img, blocks):
    """Protect drawn lettering from both text translation and erasure.

    The evidence comes entirely from the original image. An OCR guess, script
    or model classification cannot turn illustration strokes into dialogue.
    """
    h, w = img.shape[:2]
    short = min(h, w)
    reference = []
    sizes = []
    for b in blocks:
        lines = b.get("lines") or [b["box"]]
        widths = [r - x if b.get("vertical") else t - y for x, y, r, t in lines]
        em = b.get("line_height") or float(np.median(widths))
        sizes.append(em)
        if (len(lines) >= 2 or b.get("bubble") or b.get("balloon")) and em < 0.075 * short:
            reference.extend([em] * min(5, len(lines)))
    normal = max(5, float(np.median(reference)) if reference else 0.026 * short)
    for b, em in zip(blocks, sizes):
        if repeated_mark(img, b):
            b.update(skip=True, reason="重复图案")
            continue
        if (
            b.get("manual")
            or b.get("manual_box")
            or b.get("manual_dst")
            or b.get("reason") == "手动保留"
            or b.get("bubble")
            or b.get("balloon")
            or b.get("paragraph")
            or b.get("recovered")
            or len(b.get("lines", [])) > 2
        ):
            continue
        large = em >= max(1.85 * normal, 0.042 * short)
        angled = abs(b.get("angle", 0)) >= 12
        if not large and not (angled and em >= 1.28 * normal):
            continue
        x, y, r, t = b["box"]
        if min(r - x, t - y) < 10:
            continue
        margin = max(4, round(min(r - x, t - y) * 0.13))
        l, u = max(0, x - margin), max(0, y - margin)
        # Limit the cost on large scans. Texture in the outer ring is independent
        # of the lettering itself, including white-on-black dialogue.
        sample = img[u : t + margin, l : r + margin]
        if not sample.size:
            continue
        rgb = _scaled(sample, 480)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        left, top, right, bottom = np.rint(
            np.array([x - l, y - u, r - l, t - u])
            * np.tile([gray.shape[1] / sample.shape[1], gray.shape[0] / sample.shape[0]], 2)
        ).astype(int)
        inside = gray[top:bottom, left:right]
        ring = np.ones_like(gray, bool)
        ring[top:bottom, left:right] = False
        if not inside.size or ring.sum() < 24:
            continue
        border = gray[ring]
        edges = float(np.mean(cv2.Canny(gray, 60, 130)[ring] > 0))
        texture = edges > 0.075 and float(border.std()) > 32
        ink_contrast = (
            float(inside.std()) > 52 and min((inside < 85).mean(), (inside > 175).mean()) > 0.045
        )
        oversize = em > max(0.075 * short, 2.65 * normal)
        # Demand corroborating style evidence. Size or background alone does
        # not identify an effect, and plain captions have a quiet outer ring.
        if not (texture and ink_contrast and (oversize or angled or (large and not b.get("ctd")))):
            continue
        b.update(artwork=True, skip=True, reason="艺术字保护")
        for key in ("sound", "sound_draw", "sound_flag", "retry_translation", "alignment_flag"):
            b.pop(key, None)


def route_blocks(blocks, mode):
    """Re-evaluate only automatic exclusions, never manual edits."""
    mode = sounds.setting(mode)
    for b in blocks:
        if b.get("manual") or b.get("manual_box"):
            continue
        if b.get("reason") in ("拟声词", "音效识别存疑", "艺术标题"):
            b.update(reason="", skip=False)
        if b.get("skip"):
            continue
        hint = sounds.classify(b, b.get("bubble", False))
        b["sound"] = hint
        if hint == "音效" and mode == "keep":
            b.update(skip=True, reason="拟声词")
        elif hint in ("音效", "疑似音效") and b.get("score", 1) < 0.58:
            b.update(skip=True, reason="音效识别存疑")


def classify(page, blocks, info, pack_total, reference=None):
    """Decisions use original pack position, even when the UI filters the queue."""
    if page.get("mode") == "keep":
        return Decision("手动保留", True, False, "已指定保留整页")
    if page.get("mode") == "body":
        return Decision()
    named = named_cover(page["rel"]) if page.get("frame_count", 1) == 1 else ""
    if named:
        return Decision(named, True, False, "文件名标明" + named)
    w, h = info["width"], info["height"]
    first = page["seq"] == 0
    last = pack_total > 1 and page["seq"] == pack_total - 1
    edge = pack_total > 1 and (first or last)
    near = pack_total >= 6 and min(page["seq"], pack_total - 1 - page["seq"]) <= 1
    if not blocks:
        if info["texture"] < 0.0005 and info["color"] < 0.02:
            return Decision("空白页", True, False, "未检测到文字")
        return Decision("插画页", True, True, "未检测到文字，建议确认")
    text = unicodedata.normalize("NFKC", "\n".join(b["src"] for b in blocks))
    spoken = sum(b.get("bubble", False) and not b.get("skip") for b in blocks)
    speech_like = any(
        not b.get("skip")
        and b.get("sound") not in ("音效", "疑似音效")
        and re.search(
            r"\b(?:I|we|you|your|don't|let's|please|wait)\b|[？?]|(?:です|ます|ね|よ|かな)[。？！!?]?$",
            b["src"],
            re.I,
        )
        for b in blocks
    )
    ruled = info["rules"] >= 2
    if _AFTERWORD.search(text):
        return Decision("后记")
    if _TOC.search(text):
        return Decision("目录")
    if (
        not spoken
        and (_CREDIT.search(text) or _AD.search(text))
        and (not speech_like or len(_CREDIT.findall(text)) >= 2)
    ):
        role = "版权页" if _CREDIT.search(text) else "广告页"
        if not ruled or edge or len(_CREDIT.findall(text)) >= 2:
            return Decision(role, True, False, "检测到出版或推广信息")
    titles = []
    for b in blocks:
        if (
            b.get("skip")
            or b.get("bubble")
            or b.get("paragraph")
            or b.get("sound") in ("音效", "疑似音效", "感叹")
        ):
            continue
        x, y, r, t = b["box"]
        bw, bh = r - x, t - y
        em = float(
            np.median(
                [
                    (a[2] - a[0] if b["vertical"] else a[3] - a[1])
                    for a in (b.get("lines") or [b["box"]])
                ]
            )
        )
        typical = em / min(h, w)
        wide = bw > w * 0.33 or bh > h * 0.28
        if (
            wide
            and typical >= 0.067
            or typical >= 0.115
            or b.get("decorated")
            or (abs(b.get("angle", 0)) >= 9 and wide and typical > 0.044)
        ):
            titles.append(b)
    if _CHAPTER.search(text):
        for b in titles:
            b.update(skip=True, reason="艺术标题")
        return Decision("扉页", why="保留艺术标题" if titles else "")
    # Presence of real balloons / multiple panels takes precedence over page number or color.
    if spoken or ruled or len(blocks) > 12 or (speech_like and not _BOOK.search(text)):
        if titles and (spoken or ruled) and len(titles) < len(blocks):
            for b in titles:
                if b.get("decorated") or _BOOK.search(b["src"]):
                    b.update(skip=True, reason="艺术标题")
        return Decision()
    color = info["color"]
    contrast = reference is not None and color > 0.12 and color > reference + 0.11
    sparse = len(blocks) <= 5
    illustrated = info["texture"] > 0.022
    credits = bool(_BOOK.search(text))
    if (
        not credits
        and not titles
        and any(b.get("sound") in ("音效", "疑似音效", "感叹") for b in blocks)
    ):
        return Decision()
    score = (
        2 * bool(titles)
        + 2 * credits
        + 2 * contrast
        + int(sparse)
        + int(illustrated)
        + int(color > 0.13)
    )
    if (
        (edge or near)
        and pack_total > 1
        and ((score >= 4 and (titles or credits)) or (contrast and sparse and illustrated))
    ):
        role = "封底" if last else "封面" if first else "插画页"
        return Decision(role, True, False, "版式、文字比例与包内位置符合封面或插画特征")
    if (edge or near) and sparse and illustrated and color > 0.15 and len(text.strip()) < 64:
        return Decision("疑似插画", True, True, "缺少分格和对白，暂时保留")
    if titles:
        for b in titles:
            b.update(skip=True, reason="艺术标题")
        all_protected = all(b["skip"] for b in blocks)
        return Decision("疑似扉页", all_protected, True, "大字标题已保护，若为对白可改按正文处理")
    return Decision()

"""Shape Chinese with OpenType vertical substitutions. Coordinates use image pixels."""

from __future__ import annotations

import io
import math
import sys
import threading
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageColor

from .assets import FONTS, load_font
from .balloon_layout import NO_HEAD, NO_TAIL, Region
from .linebreak import distribute, penalties
from .ownership import fixed, outside
from .vision import overlap

if not hasattr(sys, "getandroidapilevel"):
    import freetype as ft
    import uharfbuzz as hb

FONT_OPTIONS = {"自动": "Sans", "思源黑体": "Sans", "思源宋体": "Serif", "霞鹜文楷": "WenKai"}
_font_lock = threading.Lock()


def wrap(text, width, vertical, terms=()):
    """Balance lines, keeping punctuation and short Latin words together."""
    output = []
    for para in text.splitlines():
        s = para.strip()
        if not s:
            continue
        breaks = penalties(s, terms)
        costs = [0.0]
        for c in s:
            costs.append(costs[-1] + (1 if vertical or ord(c) > 255 else 0.59))
        n = len(s)
        best = [(float("inf"), -1)] * (n + 1)
        best[0] = (0.0, -1)
        for end in range(1, n + 1):
            for start in range(end - 1, -1, -1):
                length = costs[end] - costs[start]
                if length > width + 0.01 and start < end - 1:
                    break
                penalty = breaks[start]
                if start:
                    if s[start] in NO_HEAD or s[start - 1] in NO_TAIL:
                        penalty += 3.0
                    if (
                        s[start - 1].isascii()
                        and s[start - 1].isalnum()
                        and s[start].isascii()
                        and s[start].isalnum()
                    ):
                        penalty += 1.2
                if n >= 4 and end - start == 1 and width >= 2:
                    penalty += 0.6
                val = best[start][0] + ((width - length) / width) ** 2 + 0.25 + penalty
                if val < best[end][0]:
                    best[end] = val, start
        lines = []
        while n > 0:
            j = best[n][1]
            lines.append(s[j:n].strip())
            n = j
        output.extend(reversed(lines))
    return [l for l in output if l]


class Face:
    def __init__(self, path):
        data = load_font(path)
        self.ft = ft.Face(io.BytesIO(data))
        self.hb = hb.Font(hb.Face(data))
        self.weight = None

    def size(self, px, weight):
        if self.ft.has_multiple_masters and self.weight != weight:
            self.ft.set_var_design_coords([weight])
            self.hb.set_variations({"wght": weight})
            self.weight = weight
        self.ft.set_pixel_sizes(0, px)
        self.hb.scale = (px * 64, px * 64)

    def draw(self, text, vertical, px, tracking=0):
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        buf.direction = "ttb" if vertical else "ltr"
        buf.language = "zh-hans"
        hb.shape(self.hb, buf, {"vert": vertical, "kern": not vertical})
        x, y = 0, 0
        stamps = []
        previous = None
        missing = False
        for info, p in zip(buf.glyph_infos, buf.glyph_positions):
            separate = previous is not None and previous != info.cluster
            if separate and tracking:
                if vertical:
                    y -= tracking * 64
                else:
                    x += tracking * 64
            previous = info.cluster
            missing |= info.codepoint == 0
            self.ft.load_glyph(info.codepoint, ft.FT_LOAD_RENDER | ft.FT_LOAD_NO_HINTING)
            slot = self.ft.glyph
            bmp = slot.bitmap
            if bmp.width and bmp.rows:
                a = np.frombuffer(bytes(bmp.buffer), np.uint8).reshape(bmp.rows, bmp.pitch)[
                    :, : bmp.width
                ]
                dx = round((x + p.x_offset) / 64) + slot.bitmap_left
                dy = round((y - p.y_offset) / 64) - slot.bitmap_top
                if tracking < 0 and separate and stamps:
                    # Never let tracking push a glyph into its neighbour.
                    left, top, last = stamps[-1]
                    if vertical:
                        move = max(0, min(-tracking, top + last.shape[0] + 1 - dy))
                        y -= move * 64
                        dy += move
                    else:
                        move = max(0, min(-tracking, left + last.shape[1] + 1 - dx))
                        x += move * 64
                        dx += move
                stamps.append((dx, dy, a))
            x += p.x_advance
            y -= p.y_advance
        if not stamps:
            return np.zeros((1, 1), np.uint8), missing
        l = min(x for x, y, m in stamps)
        t = min(y for x, y, m in stamps)
        r = max(x + m.shape[1] for x, y, m in stamps)
        b = max(y + m.shape[0] for x, y, m in stamps)
        a = np.zeros((b - t, r - l), np.uint8)
        for x, y, m in stamps:
            v = a[y - t : y - t + m.shape[0], x - l : x - l + m.shape[1]]
            np.maximum(v, m, out=v)
        return a, missing


@lru_cache(maxsize=3)
def face(path):
    if hasattr(sys, "getandroidapilevel"):
        from .android_platform import native_face

        return native_face(path)
    return Face(path)


def shape(
    text,
    width,
    height,
    vertical,
    size,
    family,
    weight,
    gap,
    left_align=False,
    terms=(),
    record=None,
    *,
    exact=False,
    wrapped=None,
):
    longest, cross = (height, width) if vertical else (width, height)
    if len(text) > (1200 if exact else 1024):
        return None, 0, False
    for px in ([size] if exact else range(max(6, int(size)), 4, -1)):
        lines = wrapped if exact and wrapped is not None else wrap(
            text, max(1, longest / px + 0.08), vertical, terms
        )
        if len(lines) > 1 and ((len(lines) - 1) * (1 + gap) + 0.86) * px > cross:
            continue
        f = face(family)
        f.size(px, weight)
        rendered = [f.draw(line, vertical, px) for line in lines]
        if not rendered:
            break
        missing = any(v for a, v in rendered)
        parts = [a.T if vertical else a for a, v in rendered]
        if vertical:
            parts.reverse()
        ystep = round(px * (1 + gap))
        w = max(a.shape[1] for a in parts)
        h = (len(parts) - 1) * ystep + max(a.shape[0] for a in parts)
        if (w > longest or h > cross) and (exact or px > 5):
            continue
        mask = np.zeros((h, w), np.uint8)
        for i, a in enumerate(parts):
            y = i * ystep + ((h - (len(parts) - 1) * ystep) - a.shape[0]) // 2
            x = 0 if left_align else (w - a.shape[1]) // 2
            view = mask[y : y + a.shape[0], x : x + a.shape[1]]
            np.maximum(view, a, out=view)
        if vertical:
            mask = mask.T.copy()
        if record is not None:
            record["render_lines"] = lines
        return mask, px, missing
    return None, 0, False


def _use_contour(b):
    return bool(
        b.get("balloon")
        and not b.get("manual_box")
        and not b.get("sound_draw")
        and b.get("kind") not in ("标题", "拟声词")
    )


def _style(b):
    if b.get("sound_draw") or b.get("manual_box") or b.get("kind") in ("拟声词", "标题"):
        return {}
    return (b.get("balloon") or {}).get("style") or b.get("source_style") or {}


@lru_cache(maxsize=64)
def _ruler(file, down, weight):
    # A fixed optical ruler per face. The translated sentence, its punctuation
    # and its meaning are never used to select the target size or weight.
    with _font_lock:
        f = face(file)
        f.size(64, weight)
        measures, densities = [], []
        for c in "国汉安字春":
            ink, missing = f.draw(c, down, 64)
            if missing or not ink.size:
                continue
            projection = ink.sum(axis=0 if down else 1).cumsum()
            if not projection[-1]:
                continue
            # Use the central 90% of ink to avoid sizing a whole line by a
            # solitary protruding stroke. Bound the correction by the actual
            # glyph extent. It cannot enlarge a measured face by more than 9%.
            top, end = np.searchsorted(projection, projection[-1] * np.array([0.05, 0.95]))
            extent = len(projection)
            measures.append(max(0.92 * extent, min(extent, (end - top + 1) / 0.90)))
            densities.append(float(projection[-1]) / (255 * 64 * extent))
    if not measures:
        return 0.92, None
    return max(0.8, min(1.06, float(np.median(measures)) / 64)), float(np.median(densities))


def _geometry(b, opts, fonts=None):
    down = (
        b.get("vertical", False)
        if opts.get("direction", "auto") == "auto"
        else opts["direction"] == "v"
    )
    left = not down and b.get("align") == "left"
    style = _style(b)
    em = b.get("font_px")
    if not em and style.get("height"):
        ratio = 0.92
        if fonts is not None:
            file, weight = _font(b, opts, fonts)
            ratio = _ruler(file, down, weight)[0]
        em = round(style["height"] / ratio)
    em = em or b.get("em")
    if not em and not _use_contour(b):
        em = 32
    if not em:
        # Translation precedes repair.infer_style, so match its OCR-based estimate.
        sizes = [
            r - l if b.get("vertical") else d - t
            for l, t, r, d in b.get("print_lines") or b.get("lines") or [b["box"]]
        ]
        em = max(10, min(160, round(float(b.get("line_height") or np.median(sizes)) * 0.84)))
    em = max(7, min(180, round(em * opts.get("scale", 100) / 100)))
    stroke = opts.get("stroke", -1)
    if stroke < 0:
        stroke = 0 if b.get("flat", _use_contour(b)) else max(1, round(em * 0.065))
        if b.get("slant_checked") and not b.get("manual_box"):
            stroke = max(1, round(em * 0.09))
        if b.get("sound_draw") == "replace":
            stroke = b.get("sound_stroke", stroke)
    if b.get("sound_draw") == "note":
        stroke = 0
        em = b["em"]
    gap = opts.get("gap", 18) / 100
    if style.get("pitch") and gap == 0.18 and not b.get("font_px"):
        gap = max(0.05, min(0.48, style["pitch"] * opts.get("scale", 100) / 100 / em - 1))
    elif left and len(b.get("lines", [])) > 2 and gap == 0.18:
        gap = 0.35
    return down, left, em, stroke, gap


def _font(b, opts, fonts):
    family = FONT_OPTIONS.get(opts.get("font"), "Sans")
    source = _style(b)
    weight = source.get("weight", b.get("weight", 460 if _use_contour(b) else 500))
    file = Path(fonts) / (family + ".ttf")
    if not hasattr(sys, "getandroidapilevel") and file.name not in FONTS and not file.exists():
        file = Path("C:/Windows/Fonts/msyh.ttc")
    if source.get("coverage") and not b.get("font_px"):
        _, density = _ruler(file, b.get("vertical", False), weight)
        if density is not None:
            correction = max(-80, min(50, (source["coverage"] - density) * 680))
            weight = max(350, min(780, round((weight + correction) / 10) * 10))
    return file, weight


def capacity(block, opts):
    """Suggested number of CJK characters at the intended original type size."""
    if block.get("balloon_parts"):
        return min(220, sum(capacity(p, opts) for p in block["balloon_parts"]))
    down, _, em, stroke, gap = _geometry(block, opts)
    if _use_contour(block):
        try:
            area = Region(block["balloon"], down, block.get("angle", 0), stroke)
            return area.capacity(em, gap)
        except (KeyError, TypeError, ValueError):
            pass
    l, t, r, b = block["box"]
    return max(1, min(220, int((r - l) * (b - t) / em**2)))


class _MissingGlyph(Exception):
    pass


def _fit(
    block,
    opts,
    fonts,
    blocked=(),
    page_size=None,
    preview=False,
    guard=None,
    *,
    bounds=None,
    minimum_px=None,
):
    down, left, em, stroke, gap = _geometry(block, opts, fonts)
    contour = block.get("balloon")
    if bounds is not None:
        a, t, r, d = bounds
        contour = dict(
            bounds=bounds,
            center=[(a + r) // 2, (t + d) // 2],
            poly=[[a, t], [r - 1, t], [r - 1, d - 1], [a, d - 1]],
        )
        if opts.get("stroke", -1) < 0:
            stroke = max(1, stroke)
    elif not contour:
        # Weak or open edge. Try alternate line layouts in the small validated
        # neighbourhood without promoting a rectangle to an observed balloon.
        a, t, r, d = block.get("layout", block["box"])
        if r - a < 4 or d - t < 4:
            return None
        contour = dict(
            bounds=[a + 1, t + 1, r - 1, d - 1],
            center=[(a + r) // 2, (t + d) // 2],
            poly=[[a + 1, t + 1], [r - 2, t + 1], [r - 2, d - 2], [a + 1, d - 2]],
        )
    area = Region(
        contour,
        down,
        block.get("angle", 0),
        stroke,
        blocked,
        page_size,
        block["box"],
        guard,
        reflow=minimum_px is not None,
    )
    file, weight = _font(block, opts, fonts)

    native = hasattr(sys, "getandroidapilevel")
    style = _style(block)
    tracking = 0
    if style.get("space") and not native:
        tracking = max(-0.035, min(0.07, (style["space"] / style["height"] - 0.1) * 0.5))

    @lru_cache(maxsize=64)
    def draw(line, px, track=0):
        # Face size and weight are mutable. Preview and final rendering run on
        # different threads, so keep sizing and shaping in one critical section.
        with _font_lock:
            f = face(file)
            f.size(px, weight)
            ink, missing = f.draw(line, down, px, track) if track else f.draw(line, down, px)
            if missing and file.name != "Sans.ttf":
                f = face(Path(fonts) / "Sans.ttf")
                f.size(px, weight)
                ink, missing = f.draw(line, down, px, track) if track else f.draw(line, down, px)
            if missing:
                raise _MissingGlyph
            return ink

    return area.fit(
        block["dst"].strip(),
        em,
        gap,
        draw,
        left,
        preview,
        len(block.get("print_lines") or block.get("lines") or ()),
        terms=opts.get("_layout_terms", ()),
        tracking=tracking,
        can_track=not native,
        record=None if preview else block,
        measured=bool(style.get("height")),
        source_span=style.get("span", 0) * opts.get("scale", 100) / 100,
        minimum_px=minimum_px,
    )


def needs_shortening(block, opts, fonts):
    """Consult the actual typesetter before asking for a more concise translation."""
    if not _use_contour(block) or not block.get("dst", "").strip():
        return False
    try:
        return _fit(block, opts, fonts, preview=True) is None
    except (_MissingGlyph, KeyError, TypeError, ValueError):
        # A shorter translation cannot correct missing glyphs or invalid geometry.
        return False


def _rectangle(b, opts, fonts, flow=None, *, wrapped=None):
    """Legacy placement for captions, hand-drawn boxes and effects."""
    effect = b.get("sound_draw") == "replace"
    note = b.get("sound_draw") == "note"
    text = b["dst"].strip()
    l, t, r, bt = b["box"] if b.get("manual_box") else b.get("layout", b["box"])
    width, height = r - l, bt - t
    down, left_align, em, stroke, gap = _geometry(b, opts, fonts)
    angle = 0 if note else b.get("angle", 0)
    file, weight = _font(b, opts, fonts)
    shadow = min(5, max(1, em // 22)) if effect and stroke and b.get("sound_shadow") else 0
    inset = stroke + shadow + 1
    max_w, max_h = width - inset * 2, height - inset * 2
    if flow:
        # Use the same shaping, fallback fonts, rotation and stroke as a normal
        # caption. Only the line limits change. The eraser never sees these.
        em, max_w, max_h = flow
        gap = min(gap, 0.10)
        if opts.get("stroke", -1) < 0:
            stroke = max(1, round(em * 0.065))
    if min(max_w, max_h) < 1:
        return None, 0
    with _font_lock:
        m, px, missing = shape(
            text,
            max_w,
            max_h,
            down,
            em,
            file,
            weight,
            gap,
            left_align,
            opts.get("_layout_terms", ()),
            b,
            exact=bool(flow),
            wrapped=wrapped,
        )
        if missing and file.name != "Sans.ttf":
            m, px, missing = shape(
                text,
                max_w,
                max_h,
                down,
                em,
                Path(fonts) / "Sans.ttf",
                weight,
                gap,
                left_align,
                opts.get("_layout_terms", ()),
                b,
                exact=bool(flow),
                wrapped=wrapped,
            )
    if missing:
        raise _MissingGlyph
    if m is None:
        return None, 0
    mask = Image.fromarray(m)
    if effect:
        # Stretch a short sound along its original baseline without stretching dialogue.
        bound = max_h if down else max_w
        axis = mask.height if down else mask.width
        stretch = max(axis, min(round(axis * 1.34), bound))
        if stretch > axis:
            dims = (mask.width, stretch) if down else (stretch, mask.height)
            mask = mask.resize(dims, Image.Resampling.LANCZOS)
    if angle:
        mask = mask.rotate(-angle, expand=True, resample=Image.Resampling.BICUBIC)
    orig_w = mask.width
    if not flow:
        mask.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
    px = round(px * mask.width / orig_w)
    x = l + inset if left_align else (l + r - mask.width) // 2
    y = (t + bt - mask.height) // 2
    ink = np.asarray(mask)
    edge = None
    if stroke:
        x, y = x - stroke, y - stroke
        ink = cv2.copyMakeBorder(ink, stroke, stroke, stroke, stroke, cv2.BORDER_CONSTANT)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (stroke * 2 + 1,) * 2)
        edge = cv2.dilate(ink, kernel)
    # Rotated masks have transparent corners. Measure the actual footprint.
    a, c, w, h = cv2.boundingRect(edge if stroke else ink)
    if not w or not h:
        return None, 0
    ink = ink[c : c + h, a : a + w]
    if stroke:
        edge = edge[c : c + h, a : a + w]
    box = [x + a, y + c, x + a + w + shadow, y + c + h + shadow]
    return (ink, edge, box, px), shadow


def _restore(img, original, b):
    if (original is not None and b.get("sound_draw") != "note"
            and b.get("repair") not in ("仅嵌字", "避让标注")):
        l, t, r, bt = b.get("repair_box", b["box"])
        l, t, r, bt = max(0, l), max(0, t), min(img.width, r), min(img.height, bt)
        if r > l and bt > t:
            img.paste(Image.fromarray(original[t:bt, l:r]), (l, t))


def _preserve(b):
    return (
        b.get("skip")
        or b.get("unpainted")
        or b.get("sound_draw") == "keep"
        or not b.get("dst", "").strip()
    )


def _hits_guard(guard, x, y, ink, edge, shadow):
    if guard is None:
        return False
    left, top, mask = guard

    def hits(pixels, dx, dy):
        l, t = max(0, -dx), max(0, -dy)
        r, b = min(pixels.shape[1], mask.shape[1] - dx), min(pixels.shape[0], mask.shape[0] - dy)
        return (
            r > l
            and b > t
            and np.any((pixels[t:b, l:r] > 0) & mask[t + dy : b + dy, l + dx : r + dx])
        )

    return hits(ink if edge is None else edge, x - left, y - top) or (
        shadow and hits(ink, x - left + shadow, y - top + shadow)
    )


def _clear_render(b):
    for key in list(b):
        if key.startswith("render_"):
            b.pop(key)


class _LayoutError(ValueError):
    pass


def _pieces(b, opts):
    parts = b.get("balloon_parts")
    if (
        not parts
        or b.get("manual_box")
        or b.get("sound_draw")
        or b.get("kind") in ("标题", "拟声词")
    ):
        return [b]
    chunks = distribute(b["dst"].strip(), parts, opts.get("_layout_terms", ()))
    if chunks is None:
        raise _LayoutError("连体气泡分句不明确，请在译文中按原文分区换行")
    result = []
    for part, chunk in zip(parts, chunks):
        if not part.get("balloon"):
            raise _LayoutError("连体气泡边界不明确")
        child = {key: b[key] for key in ("angle", "font_px", "flat", "weight", "align") if key in b}
        child.update(part, dst=chunk)
        result.append(child)
    return result


def _prepare_one(child, size, opts, fonts, blocked, guard, *, allow_small=False):
    shadow = 0
    if _use_contour(child) or (
        _style(child) and child.get("flat") and not child.get("slant_checked")
    ):
        result = _fit(child, opts, fonts, blocked, size, guard=guard)
    else:
        result, shadow = _rectangle(child, opts, fonts)
    if result is None:
        raise _LayoutError("没有足够空间排入清晰的译文")
    ink, edge, box, px = result
    if not allow_small and px < 10 and not child.get("sound_draw") and not child.get("font_px"):
        # Very small rectangular captions technically fit but become unreadable
        # after downsampling a large scan for the phone display.
        if _geometry(child, opts, fonts)[2] >= 10:
            raise _LayoutError("自动字号过小")
    if (
        not allow_small
        and child.get("slant_checked")
        and not child.get("font_px")
        and px < _geometry(child, opts, fonts)[2] * 0.72
    ):
        raise _LayoutError("倾斜文字在原框内过小")
    x, y, r, bt = box
    if child.get("sound_draw") == "note" and px < 11:
        raise _LayoutError("音效标注过小")
    if x < 0 or y < 0 or r > size[0] or bt > size[1]:
        raise _LayoutError("译文超出画面")
    if any(overlap(box, other) for other in blocked):
        raise _PlacementConflict((ink, edge, box, px, shadow))
    if _hits_guard(guard, x, y, ink, edge, shadow):
        raise _LayoutError("译文字形触及分镜线或画面轮廓")
    return (ink, edge, box, px, shadow)


def _nearby(size, anchor, dims, blocked, guard, px):
    """Try the original centre first, then the nearest obstacle and page edges."""
    w, h = dims
    if w > size[0] or h > size[1]:
        return
    l, t, r, b = anchor
    x0, y0 = (l + r - w) // 2, (t + b - h) // 2
    max_x, max_y = size[0] - w, size[1] - h
    reach = max(28, 3 * px)
    xs, ys = {x0, l, r - w}, {y0, t, b - h}
    for a, c, u, v in blocked:
        if a < r + w + reach and u > l - w - reach and c < b + h + reach and v > t - h - reach:
            xs.update((a - w - 1, u + 1))
            ys.update((c - h - 1, v + 1))
    def positions(candidates, origin, limit, outside):
        # Reserve both sides of the original even when all 12 nearest trials
        # would lie *inside* it. Guard offsets cannot crowd out those exits.
        bounded = {max(0, min(i, limit)) for i in candidates}
        nearest = set(sorted(bounded, key=lambda i: (abs(i - origin), i))[:12])
        if guard is not None:
            for step in (max(2, px // 4), px // 2, px, 2 * px):
                nearest.update((origin - step, origin + step))
        nearest.update(outside)
        return {i for i in nearest if 0 <= i <= limit}

    xs = positions(xs, x0, max_x, (l - w - 1, r + 1))
    ys = positions(ys, y0, max_y, (t - h - 1, b + 1))
    for distance, x, y in sorted(
        (math.hypot(x - x0, y - y0), x, y) for x in xs for y in ys
    ):
        box = [x, y, x + w, y + h]
        if x > r + reach or x + w < l - reach or y > b + reach or y + h < t - reach:
            continue
        if not any(overlap(box, other) for other in blocked):
            yield distance, box


def _reflow(child, size, opts, fonts, blocked, guard):
    """Relax the bubble edge only. Preserve direction, words, neighbours and page bounds."""
    text = child["dst"].strip()
    if not text or len(text) > 1200 or child.get("sound_draw") or child.get("artwork"):
        return None
    down, _, em, _, _ = _geometry(child, opts, fonts)
    anchor = ((child.get("balloon") or {}).get("bounds")
              if _use_contour(child) and child.get("repair") != "避让标注" else None)
    anchor = anchor or child["box"]
    l, t, r, b = anchor
    w, h = r - l, b - t
    if min(w, h) <= 0 or not overlap(anchor, [0, 0, *size]):
        return None
    # As on desktop, try the actual paper and nearby safe bands first. This
    # lets transparent corners overlap without moving a single protected pixel.
    # Keep the wider mobile fallback for captions and much longer translations.
    if (
        (_use_contour(child) or (_style(child) and child.get("flat")))
        and not child.get("slant_checked") and child.get("repair") != "避让标注"
        and len(text) <= 512
    ):
        for margin, ratio in ((0, 0.56), (0.5, 0.55), (1.35, 0.44)):
            bounds = None
            if margin:
                pad = max(6, round(em * margin))
                dw, dh = min(size[0], w + 2 * pad), min(size[1], h + 2 * pad)
                x = max(0, min(size[0] - dw, (l + r - dw) // 2))
                y = max(0, min(size[1] - dh, (t + b - dh) // 2))
                bounds = [x, y, x + dw, y + dh]
            result = _fit(
                child, opts, fonts, blocked, size, guard=guard, bounds=bounds,
                minimum_px=max(10, round(em * ratio)),
            )
            if result is not None:
                child.update(render_reflow="外扩" if margin else "框内重排", render_overflow=bool(margin))
                return (*result, 0)
    along, across = (h, w) if down else (w, h)
    width, height = size[::-1] if down else size
    # Estimate the physical text area before rasterizing. Keep a local anchor even
    # for very long webtoons. A budget is a hint, never a text truncation point.
    units = sum(1 if down or ord(c) > 255 else 0.59 for c in text)
    ratio = max(0.4, min(3.5, along / across))
    ideal = math.sqrt(units * ratio * 1.10)
    floor = min(em, 10)
    natural = math.sqrt(w * h / max(1, units))
    start = min(em, max(14, round(max(0.72 * em, natural))))
    start = min(start, max(floor, round(1.12 * math.sqrt(width * height / max(1, units)))))
    sizes = [start, round(start * 0.86), round(start * 0.72), round(start * 0.57), floor]
    best = None
    # The physical line length is cells * px. Its wrapping width in em is
    # identical across sizes. Keep only this caption's (at most 30) trials.
    wraps = {}
    for px in dict.fromkeys(max(floor, x) for x in sizes):
        penalty = 1.9 * (start - px)
        if best and penalty >= best[0]:
            break
        limit = min(2048, width) // px
        if not limit:
            continue
        spans = [math.ceil(ideal), round(along / px), math.ceil(ideal * 1.38),
                 round(ideal * 0.72), math.ceil(math.sqrt(units * width / height)), limit]
        drawn = set()
        for cells in dict.fromkeys(max(1, min(limit, n)) for n in spans):
            if cells * (1 + height // px) < units * 0.93:
                continue
            if cells not in wraps:
                wraps[cells] = wrap(text, cells + 0.08, down, opts.get("_layout_terms", ()))
            lines = wraps[cells]
            key = tuple(lines)
            if key in drawn:
                continue
            trial = dict(child)
            dims = (cells * px, min(2048, height))
            flow = (px, *(dims[::-1] if down else dims))
            result, shadow = _rectangle(trial, opts, fonts, flow, wrapped=lines)
            if result is None or not trial.get("render_lines"):
                continue
            # Only successful exact-size rasters can be deduplicated. A
            # narrower trial that failed may still succeed at a larger width.
            drawn.add(key)
            ink, edge, rect, _ = result
            dw, dh = rect[2] - rect[0], rect[3] - rect[1]
            base = penalty + max(0, dw - w) + max(0, dh - h)
            if best and base >= best[0]:
                continue
            for distance, box in _nearby(size, anchor, (dw, dh), blocked, guard, px):
                score = base + 1.6 * distance
                if best and score >= best[0]:
                    break
                if _hits_guard(guard, *box[:2], ink, edge, shadow):
                    continue
                best = score, (ink, edge, box, px, shadow), trial["render_lines"]
                break
    if best:
        child.update(render_lines=best[2], render_reflow="外扩", render_overflow=True)
        return best[1]
    return None


class _PlacementConflict(_LayoutError):
    def __init__(self, result):
        super().__init__("译文与其他文字区域重叠")
        self.result = result


def _joint_positions(size, blocks, candidates, blocked, guards):
    """Translate (never rescale) two or three rasterized captions together.

    Try the existing positions and a compact row or column in anchor order.
    Keep the union local, with at most one small shift per caption. No search
    over font sizes, word wraps or permutations is needed here.
    """
    starts = [item[2] for item in candidates]
    anchors = [b["box"] for b in blocks]
    limit = [max(4, min(64, round(item[3] * 0.75))) for item in candidates]

    def arrangements():
        if not any(overlap(a, b) for j, a in enumerate(starts) for b in starts[:j]):
            yield 0, starts
        for axis in (0, 1):
            centers = [(a[axis] + a[axis + 2]) / 2 for a in anchors]
            order = sorted(range(len(starts)), key=centers.__getitem__)
            if any(centers[i] - centers[j] < max(3, 0.36 * min(limit[i], limit[j]))
                   for j, i in zip(order, order[1:])):
                continue
            # Determine where the group may start without any caption leaving
            # the page, changing sides or moving far from its own source.
            offsets = [0] * len(starts)
            extent = 0
            for i in order:
                offsets[i] = extent
                extent += starts[i][axis + 2] - starts[i][axis] + 2
            ideal = [r[axis] - off for r, off in zip(starts, offsets)]
            low = max(0, max(pos - m for pos, m in zip(ideal, limit)))
            high = min(size[axis] - extent + 2, min(pos + m for pos, m in zip(ideal, limit)))
            if low > high:
                continue
            midpoint = max(low, min(high, round(sum(ideal) / len(ideal))))
            for start in dict.fromkeys((midpoint, low, high)):
                boxes = []
                for box, pos in zip(starts, ideal):
                    moved = list(box)
                    moved[axis] += start - pos
                    moved[axis + 2] += start - pos
                    boxes.append(moved)
                yield sum((start - pos)**2 for pos in ideal), boxes

    for _, boxes in sorted(arrangements(), key=lambda candidate: candidate[0]):
        for b, initial, item, rect in zip(blocks, starts, candidates, boxes):
            ink, edge, _, _, shadow = item
            l, t, r, d = rect
            if any(overlap(rect, other) for other in blocked):
                break
            if _hits_guard(guards.get(id(b)), l, t, ink, edge, shadow):
                break
            if rect != initial and _use_contour(b):
                # Check the whole shifted footprint, including concavities.
                polygon = np.int32(b["balloon"]["poly"]) - np.int32([l, t])
                valid = np.zeros((d - t, r - l), np.uint8)
                cv2.fillPoly(valid, [polygon], 1)
                if not valid.all():
                    break
        else:
            return boxes
    return None


def _joint_layout(size, blocks, fonts, opts, guards, deferred, cached, reserved, occupied, ready):
    """Give mutually blocked captions one joint attempt before normal reflow."""
    if len(deferred) < 2:
        return
    eligible = []
    for n, (children, error) in deferred.items():
        b = blocks[n - 1]
        if (
            len(children) == 1 and children[0] is b and not fixed(b)
            and not b.get("font_px") and not b.get("paragraph") and not b.get("balloon_parts")
            and b.get("repair") not in ("避让标注", "仅嵌字")
            and id(b) not in getattr(guards, "windows", {})
            and (n in cached or (error == "没有足够空间排入清晰的译文" and _use_contour(b)))
            and len(b["dst"]) <= 160
        ):
            eligible.append(n)
    if not 2 <= len(eligible) <= 24:
        return
    budget = 12
    pending = set(eligible)
    for number in eligible:
        if number not in pending:
            continue
        group = [number]
        pending.remove(number)
        for n in group:
            for k in eligible:
                if k in pending and (overlap(blocks[n-1]["box"], blocks[k-1]["box"])
                                     or overlap(reserved[n-1], reserved[k-1])):
                    group.append(k)
                    pending.remove(k)
        if not 2 <= len(group) <= min(3, budget):
            continue
        budget -= len(group)
        group.sort()
        targets = [blocks[n-1] for n in group]
        external = occupied + [box for i, box in enumerate(reserved, 1) if i not in group]
        candidates = []
        trials = []
        for n, b in zip(group, targets):
            trial = dict(b)
            result = cached.get(n)
            if result is None:
                # Only a previously clipped contour may need one extra fit.
                _clear_render(trial)
                try:
                    result = _prepare_one(trial, size, opts, fonts, external, guards.get(id(b)))
                except (_LayoutError, _MissingGlyph):
                    break
            trials.append(trial)
            candidates.append(result)
        else:
            rects = _joint_positions(size, targets, candidates, external, guards)
            if rects is None:
                continue
            # Commit atomically. A failed group leaves the original fallback,
            # including its priority and all neighbouring positions, intact.
            for n, b, trial, item, box in zip(group, targets, trials, candidates, rects):
                ink, edge, _, px, shadow = item
                _clear_render(b)
                b.update({k: v for k, v in trial.items() if k.startswith("render_")})
                b["render_reflow"] = "框内重排"
                if overlap(box, b["box"]) < (box[2] - box[0]) * (box[3] - box[1]):
                    b["render_overflow"] = True
                ready[n] = [(b, (ink, edge, box, px, shadow))]
                occupied.append(box)
                del deferred[n]


def plan(size, blocks, fonts, opts, guards=None, *, can_restore=True):
    """Preflight every part before allowing removal of any ink in a shared source block."""
    draws = []
    issues = []
    occupied = []
    reserved = [
        b["box"] if _preserve(b) or b.get("sound_draw") == "note" else b.get("repair_box", b["box"])
        for b in blocks
    ]
    windows = getattr(guards, "windows", {})

    def obstacles(index, keep_self=False):
        # An opening is private to one eraser, one neighbour and this pass.
        key = id(blocks[index - 1])
        holes = windows.get(key) if not keep_self else None
        if holes is None:
            return occupied + [box for i, box in enumerate(reserved, 1) if i != index or keep_self]
        x, y, known = guards[key]
        result = occupied + outside([0, 0, *size], [x, y, x + known.shape[1], y + known.shape[0]])
        for i, box in enumerate(reserved, 1):
            if i == index:
                continue
            window = holes.get(id(blocks[i - 1]))
            if window is None:
                result.append(box)
            else:
                result.extend(outside(box, window))
        return result

    # Reserve ordinary placements first. A long first line must not displace a
    # neighbour which already fits, or change a manually retained region.
    ready, deferred = {}, {}
    cached = {}
    cache_bytes = 2 * 1024 * 1024
    for n, b in enumerate(blocks, 1):
        _clear_render(b)
        if _preserve(b):
            continue
        note = b.get("sound_draw") == "note"
        blocked = obstacles(n, note)
        guard = guards.get(id(b)) if guards else None
        try:
            children = _pieces(b, opts)
            if b.get("repair") == "避让标注":
                deferred[n] = children, "原文旁没有安全的标注位置"
                continue
            pending = []
            placed = []
            for child in children:
                try:
                    result = _prepare_one(child, size, opts, fonts, blocked + placed, guard)
                except _LayoutError as exc:
                    if b.get("sound_draw"):
                        raise
                    if isinstance(exc, _PlacementConflict) and len(children) == 1 and len(cached) < 24:
                        ink, edge = exc.result[:2]
                        cost = ink.nbytes + (edge.nbytes if edge is not None else 0)
                        if cost <= cache_bytes:
                            cached[n] = exc.result
                            cache_bytes -= cost
                    deferred[n] = children, str(exc)
                    break
                placed.append(result[2])
                pending.append((child, result))
            else:
                ready[n] = pending
                occupied.extend(placed)
        except _MissingGlyph:
            b["render_error"] = "字库缺字"
        except _LayoutError as exc:
            b["render_error"] = str(exc)
        except (KeyError, TypeError, ValueError):
            if not (_use_contour(b) or b.get("balloon_parts")):
                raise
            b["render_error"] = "气泡轮廓无效"

    _joint_layout(size, blocks, fonts, opts, guards or {}, deferred, cached, reserved, occupied, ready)
    cached.clear()
    for n, (children, error) in deferred.items():
        b = blocks[n - 1]
        blocked = obstacles(n, b.get("repair") == "避让标注")
        guard = guards.get(id(b)) if guards else None
        pending, placed = [], []
        try:
            for child in children:
                _clear_render(child)
                others = blocked + placed
                result = None
                if len(children) > 1:
                    others += [other["box"] for other in children if other is not child]
                    try:
                        result = _prepare_one(child, size, opts, fonts, others, guard)
                    except _LayoutError:
                        pass
                if result is None:
                    result = _reflow(child, size, opts, fonts, others, guard)
                if result is None and "过小" in error:
                    # A real but small caption is preferable to losing its text.
                    # Keep bounds, neighbours, protected ink and the font checks.
                    try:
                        result = _prepare_one(child, size, opts, fonts, others, guard, allow_small=True)
                        if result[3] < 5:
                            result = None
                    except _LayoutError:
                        pass
                if result is None:
                    b["render_error"] = error
                    break
                pending.append((child, result))
                placed.append(result[2])
            else:
                ready[n] = pending
                occupied.extend(placed)
        except _MissingGlyph:
            b["render_error"] = "字库缺字"

    for n, b in enumerate(blocks, 1):
        if n not in ready:
            error = b.get("render_error")
            if error:
                _clear_render(b)
                b["render_error"] = error
                action = "保留原字" if can_restore or b.get("sound_draw") == "note" else "未嵌字"
                issues.append(f"第 {n} 框{error}，{action}")
            continue
        pending = ready[n]
        if b.get("repair") == "避让标注":
            issues.append(f"第 {n} 框{b.get('repair_note', '保留原字')}，译文已在原文旁标注")
        elif any(child.get("render_overflow") for child, _ in pending):
            b["render_overflow"] = True
            b["render_reflow"] = "外扩"
            issues.append(f"第 {n} 框已调整译文位置，可能超出原框，请核对")
        elif any(child.get("render_reflow") for child, _ in pending):
            b["render_reflow"] = "框内重排"
            issues.append(f"第 {n} 框已在原框内重新排版，请核对")
        fg = tuple(b.get("ink", [15] * 3))
        if b.get("color"):
            fg = ImageColor.getrgb(b["color"])
        details = []
        for child, (ink, edge, box, px, shadow) in pending:
            em = _geometry(child, opts, fonts)[2]
            if px < max(10, em * 0.52):
                issues.append(f"第 {n} 框字号偏小（{px}px）")
            details.append(
                dict(
                    box=list(map(int, box)),
                    px=int(px),
                    text=child["dst"],
                    lines=child.get("render_lines", []),
                )
            )
            draws.append((b, ink, edge, shadow, box[0], box[1], fg))
        b.update(
            render_box=[
                fn(z) for fn, z in zip((min, min, max, max), zip(*(d["box"] for d in details)))
            ],
            render_px=min(d["px"] for d in details),
        )
        if len(details) > 1:
            b.update(
                render_parts=details, render_lines=[line for d in details for line in d["lines"]]
            )
    return draws, issues


def compose(clean, blocks, fonts, opts, original=None, *, planned=None):
    img = Image.fromarray(clean).convert("RGB")
    if planned is None:
        planned = plan(img.size, blocks, fonts, opts, can_restore=original is not None)
        for b in blocks:
            if b.get("render_error"):
                _restore(img, original, b)
    draws, warnings = planned
    issues = list(warnings)
    painted = set()
    for b, ink, edge, shadow, x, y, fg in draws:
        if _preserve(b):
            continue
        # A valid glyph box can still leave the page unchanged, e.g. white
        # glyphs on white paper. Contrast only inside the validated footprint.
        if edge is None:
            h, w = ink.shape
            step = max(1, min(w, h) // 72)
            sample = clean[y:y+h:step, x:x+w:step][ink[::step, ::step] > 64]
            if len(sample) and np.mean(np.max(np.abs(sample.astype(np.int16) - fg), axis=1)) < 36:
                if b.get("color"):
                    edge = ink
                    ink = cv2.erode(ink, np.ones((3, 3), np.uint8),
                                     borderType=cv2.BORDER_CONSTANT, borderValue=0)
                else:
                    fg = (255,) * 3 if sum(fg) < 385 else (10,) * 3
                b["render_contrast"] = True
        painted.add(id(b))
        mask = Image.fromarray(ink)
        if shadow:
            img.paste(tuple(max(0, v // 3) for v in fg), (x + shadow, y + shadow), mask)
        if edge is not None:
            outline = (255,) * 3 if sum(fg) < 385 else (10,) * 3
            img.paste(outline, (x, y), Image.fromarray(edge))
        img.paste(fg, (x, y), mask)
    # An eraser can still be vetoed *after* preflight if a neighbouring
    # placement failed. Do not leave a stale render_box or an unexplained gap.
    for n, b in enumerate(blocks, 1):
        if b.get("render_contrast"):
            issues.append(f"第 {n} 框字色接近底色，已增强对比")
        if id(b) in painted or not b.get("dst", "").strip() or b.get("render_error"):
            continue
        _clear_render(b)
        if b.get("skip") or b.get("sound_draw") == "keep":
            continue
        # Repair already left these pixels intact. Restoring a whole detector
        # rectangle here could overwrite an adjacent caption just drawn above.
        reason = b.get("repair_note") or "未能完成嵌字"
        b["render_error"] = reason
        issues.append(f"第 {n} 框{reason}，未嵌入译文")
    return img, issues

"""Fit dialogue against a safe contour, in reading order and at final pixel resolution."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from math import ceil, sqrt
from typing import NamedTuple

import cv2
import numpy as np

from .linebreak import penalties

NO_HEAD = "，。、：；？！）』」】》”’…—,.!?)]～"
NO_TAIL = "（『「【《“‘(["


class Row(NamedTuple):
    start: int
    stop: int
    middle: float


class Text:
    """Break costs in ems. Explicit editor line breaks remain mandatory."""

    def __init__(self, text, vertical, terms=()):
        paragraphs = [part.strip() for part in text.splitlines() if part.strip()]
        self.chars = "".join(paragraphs)
        self.penalties = penalties(self.chars, terms)
        self.breaks = set()
        offset = 0
        for part in paragraphs:
            offset += len(part)
            self.breaks.add(offset)
        self.width = [0.0]
        for c in self.chars:
            self.width.append(self.width[-1] + (1.0 if vertical or ord(c) > 255 else 0.59))
        self.uniform = vertical or all(ord(c) > 255 for c in self.chars)
        self.next_break = []
        self.neutral = [0.0] * len(self.penalties)
        for i in self.breaks:
            self.penalties[i] = 0
        for paragraph in paragraphs:
            self.next_break.extend([len(self.next_break) + len(paragraph)] * len(paragraph))
        for i in range(1, len(self.chars)):
            if i not in self.breaks and (self.chars[i] in NO_HEAD or self.chars[i - 1] in NO_TAIL):
                self.neutral[i] = self.penalties[i] = 25

    def split(self, limits):
        choice = self.candidate(limits)
        return choice[1] if choice else None

    def candidate(self, limits, *, geometry=False):
        """Compare feasible outlines at fixed size. Never drop a mandatory break."""
        s = self.chars
        n = len(s)
        total = self.width[-1]
        space = sum(limits)
        count = len(limits)
        if (
            not n
            or total > space + 0.001
            or count > n
            or len(self.breaks) > count
            or min(limits) <= 0
        ):
            return None
        if count == 1:
            return 0.0, [s]
        if self.uniform and sum(int(limit + 0.001) for limit in limits) < n:
            return None
        penalties = self.neutral if geometry else self.penalties
        if self.uniform and n >= 55 and len(self.breaks) == 1:
            return self._long(limits, penalties, space)
        # Only keep breaks that can reach the end within the remaining space.
        paths = [{0: (0.0, 0)}]
        remaining = space
        penalize = n >= 2 * count
        width = self.width
        for i, limit in enumerate(limits):
            remaining -= limit
            ideal = total * limit / space
            unit = 1 / max(1, ideal)
            ends = {}
            last = n - (count - 1 - i)
            first = bisect_left(width, total - remaining - 0.001)
            for start, (cost, _) in paths[-1].items():
                hi = min(last, self.next_break[start])
                if self.uniform:
                    hi = min(hi, start + int(limit + 0.001))
                else:
                    hi = bisect_right(width, width[start] + limit + 0.001, start + 1, hi + 1) - 1
                for end in range(max(start + 1, first), hi + 1):
                    length = width[end] - width[start]
                    score = cost + penalties[end] + ((length - ideal) * unit) ** 2
                    if penalize and end - start == 1:
                        score += 8 if s[start] in NO_HEAD else 1.5
                    elif penalize and 2 <= end - start <= 4 and s[end - 1] in NO_HEAD:
                        # A single ideograph followed by a comma or repeated
                        # marks is still a stranded character on the page.
                        if len(s[start:end].rstrip(NO_HEAD)) <= 1:
                            score += 2.2
                    if 0 < i < count - 1 and end - start <= 2 and n > count * 3 and limit >= 4:
                        score += 0.65
                    if end not in ends or score < ends[end][0]:
                        ends[end] = score, start
            if not ends:
                return None
            paths.append(ends)
        if n not in paths[-1]:
            return None
        lines = []
        end = n
        for path in paths[:0:-1]:
            start = path[end][1]
            line = s[start:end].strip()
            if not line:
                return None
            lines.append(line)
            end = start
        return paths[-1][n][0], lines[::-1]

    def _long(self, limits, penalties, space):
        """Same recurrence for long, uniform-width runs using vectorized sliding windows."""
        s = self.chars
        n = len(s)
        costs = np.full(n + 1, np.inf)
        costs[0] = 0
        history = []
        breaks = np.asarray(penalties)
        singles = None
        if n >= 2 * len(limits):
            singles = np.array([8 if c in NO_HEAD else 1.5 for c in s])
        for limit in limits:
            cap = min(n, int(limit + 0.001))
            if not cap:
                return None
            # Each row holds all reachable starts for a particular end. Padding
            # masks starts before the paragraph so the last slot spans a single glyph.
            prev = np.lib.stride_tricks.sliding_window_view(
                np.pad(costs[:-1], (cap - 1, 0), constant_values=np.inf), cap
            )
            ideal = n * limit / space
            values = prev + ((np.arange(cap, 0, -1) - ideal) / max(1, ideal)) ** 2
            if singles is not None:
                values[:, -1] += singles
            starts = values.argmin(axis=1)
            history.append(starts - cap)
            costs[1:] = values[np.arange(n), starts] + breaks[1:]
            costs[0] = np.inf
        if not np.isfinite(costs[n]):
            return None
        lines = []
        end = n
        for step in reversed(history):
            start = end + int(step[end - 1])
            line = s[start:end].strip()
            if not line:
                return None
            lines.append(line)
            end = start
        return float(costs[n]), lines[::-1]


class Region:
    """Local paper mask. Transform once so horizontal and vertical lines share a solver."""

    def __init__(
        self,
        data,
        vertical,
        angle,
        stroke,
        blocked=(),
        page_size=None,
        source=None,
        guard_pixels=None,
        *,
        reflow=False,
    ):
        l, t, r, b = map(int, data["bounds"])
        x, y = map(int, data["center"])
        if not (l <= x < r and t <= y < b and 3 <= len(data["poly"]) <= 512):
            raise ValueError("气泡轮廓无效")
        # Bound transient raster memory for unusually large scans and long webtoons.
        l, t, r, b = max(0, l, x - 1024), max(0, t, y - 1024), min(r, x + 1024), min(b, y + 1024)
        if page_size:
            r, b = min(r, page_size[0]), min(b, page_size[1])
        if l >= r or t >= b:
            raise ValueError("气泡在画面外")
        self.vertical = vertical
        self.reflow = reflow
        self.stroke = stroke
        # A guard band lets the final check detect clipped antialias/outline pixels.
        guard = stroke + 3
        self.origin = (l - guard, t - guard)
        safe = np.zeros((b - t, r - l), np.uint8)
        poly = np.array(data["poly"], dtype=np.int32) - np.int32([l, t])
        if poly.shape != (len(poly), 2):
            raise ValueError("气泡轮廓无效")
        cv2.fillPoly(safe, [poly], 1)
        if guard_pixels is not None:
            ox, oy, keep = guard_pixels
            a, c = max(l, ox), max(t, oy)
            right, bottom = min(r, ox + keep.shape[1]), min(b, oy + keep.shape[0])
            if a < right and c < bottom:
                target = safe[c - t : bottom - t, a - l : right - l]
                target[keep[c - oy : bottom - oy, a - ox : right - ox] != 0] = 0
        self.protected = []
        for x1, y1, x2, y2 in blocked:
            if x2 > l and y2 > t and x1 < r and y1 < b:
                safe[max(0, y1 - t) : y2 - t, max(0, x1 - l) : x2 - l] = 0
                self.protected.append((x1, y1, x2, y2))
        self.safe = np.pad(safe, guard)
        cx, cy = x - self.origin[0], y - self.origin[1]
        # If a protected original blocks the center, also try the original
        # text's baseline instead of shrinking through a narrow opening.
        sx, sy = cx, cy
        if source is not None and self.protected:
            sx = (source[0] + source[2] - 1) / 2 - self.origin[0]
            sy = (source[1] + source[3] - 1) / 2 - self.origin[1]
        self.rotation = None
        area = self.safe
        if angle:
            h, w = area.shape
            self.rotation = cv2.getRotationMatrix2D((cx, cy), angle, 1)
            a, c = np.abs(self.rotation[0, :2])
            dims = (ceil(a * w + c * h), ceil(a * h + c * w))
            # Center the rotated raster, preserving the source anchor.
            shift = np.array(dims) * 0.5 - self.rotation @ [w * 0.5, h * 0.5, 1]
            self.rotation[:, 2] += shift
            cx, cy = cx + shift[0], cy + shift[1]
            sx, sy = self.rotation @ [sx, sy, 1]
            area = cv2.warpAffine(area, self.rotation, dims, flags=cv2.INTER_NEAREST)
        if vertical:
            cx, cy = cy, area.shape[1] - 1 - cx
            sx, sy = sy, area.shape[1] - 1 - sx
            area = np.ascontiguousarray(np.rot90(area))
        self.area = area
        self.cx, self.cy = float(cx), float(cy)
        self.sx, self.sy = float(sx), float(sy)

    def rows(self, px, gap, minimum=1, maximum=80, ideal=1):
        """Take the intersection over the entire line height, avoiding tails and holes."""
        pad = self.stroke + (2 if self.rotation is not None else 0)
        pitch = max(round(px * (1 + gap)), px + 2 * self.stroke)
        h = self.area.shape[0]
        maximum = min(maximum, 1 + (h - px - 2 * pad) // pitch)
        spans = {}
        centers = [self.cy]
        if abs((h - 1) / 2 - self.cy) > px * 0.15:
            centers.append((h - 1) / 2)
        if self.protected and all(abs(self.sy - c) > px * 0.15 for c in centers):
            centers.append(self.sy)
        if self.reflow:
            # A neighbour can cut across every original baseline. Try centers
            # of nearby free bands, including the side left by a page edge.
            open_rows = self.area.any(axis=1)
            ends = np.flatnonzero(np.diff(open_rows, prepend=False, append=False))
            extra = [(a + b - 1) / 2 for a, b in ends.reshape(-1, 2) if b - a >= px]
            for center in sorted(extra, key=lambda c: abs(c - self.cy))[:4]:
                if all(abs(center - c) > px * 0.15 for c in centers):
                    centers.append(center)
        for count in sorted(range(minimum, maximum + 1), key=lambda k: abs(ideal - k)):
            for center in centers:
                top = round(center - ((count - 1) * pitch + px - 1) / 2)
                rows = []
                for i in range(count):
                    y = top + i * pitch
                    if y - pad < 0 or y + px + pad > h:
                        break
                    if y not in spans:
                        inside = self.area[y - pad : y + px + pad].all(axis=0)
                        changes = np.flatnonzero(np.diff(inside, prepend=False, append=False))
                        runs = [(int(l) + pad, int(r) - pad) for l, r in changes.reshape(-1, 2)]
                        # Prefer a continuous run near the visual center.
                        spans[y] = max(
                            runs,
                            key=lambda p: p[1] - p[0] - 0.3 * abs(p[0] + p[1] - 2 * self.sx),
                            default=(0, 0),
                        )
                    l, r = spans[y]
                    if r - l < px * 0.4:
                        break
                    rows.append(Row(l, r, y + (px - 1) / 2))
                if len(rows) == count:
                    yield rows

    def capacity(self, px, gap):
        counts = (
            sum(int((r.stop - r.start) / px + 0.05) for r in rows) for rows in self.rows(px, gap)
        )
        return max(1, min(220, max(counts, default=0)))

    def _place(self, rows, lines, draw, px, left):
        pieces = []
        floor = 0
        for row, line in zip(rows, lines):
            part = draw(line, px)
            if self.vertical:
                part = np.rot90(part)
            h, w = part.shape
            x = (
                row.start
                if left
                else max(row.start, min(row.stop - w, round(self.cx - (w - 1) / 2)))
            )
            y = round(row.middle - (h - 1) / 2)
            if x + w > row.stop or y < floor or y + h > self.area.shape[0]:
                return None
            pieces.append((x, y, part))
            floor = y + h + 2 * self.stroke
        ink = np.zeros_like(self.area)
        for x, y, part in pieces:
            ink[y : y + part.shape[0], x : x + part.shape[1]] = part
        if self.vertical:
            ink = np.ascontiguousarray(np.rot90(ink, -1))
        if self.rotation is not None:
            ink = cv2.warpAffine(
                ink,
                self.rotation,
                self.safe.shape[::-1],
                flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
            )
        edge = ink
        if self.stroke:
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (self.stroke * 2 + 1,) * 2)
            edge = cv2.dilate(ink, kernel)
        if np.any((edge != 0) & (self.safe == 0)):
            return None
        l, t, w, h = cv2.boundingRect(edge)
        if not w or not h:
            return None
        x, y = l + self.origin[0], t + self.origin[1]
        # The exact mask above already excludes every protected pixel. On
        # retry allow only the *transparent* corners of a run to intersect.
        if not self.reflow and any(
            x < r and x + w > a and y < b and y + h > c for a, c, r, b in self.protected
        ):
            return None
        rect = np.s_[t : t + h, l : l + w]
        return (
            ink[rect].copy(),
            edge[rect].copy() if self.stroke else None,
            [x, y, x + w, y + h],
            px,
        )

    def fit(
        self,
        text,
        em,
        gap,
        draw,
        left=False,
        preview=False,
        source_lines=0,
        *,
        terms=(),
        tracking=0,
        can_track=False,
        record=None,
        measured=False,
        source_span=0,
        minimum_px=None,
    ):
        """Fit locally. Compare phrasing only among layouts of the same size."""
        if len(text) > 1024:
            return None
        content = Text(text, self.vertical, terms)
        n = len(content.chars)
        if n > 512 or not n:
            return None
        h, w = self.area.shape
        total = content.width[-1]
        ideal = max(1, sqrt(total * h / w / (1 + gap))) if total > 3 else 1
        if source_lines and total > 3:
            ideal = 0.65 * ideal + 0.35 * min(source_lines, ceil(total / 2))
        minimum = min(em, max(10, ceil(em * (0.72 if preview or measured else 0.55))))
        if minimum_px is not None:
            minimum = min(em, max(1, minimum_px))
        sizes = list(range(em, minimum, -max(1, round(em * 0.023)))) + [minimum]
        for px in sizes:
            # All normal-size spacing variants compete before reducing the size.
            # Actual raster checks remain mandatory, including for mixed scripts.
            least = max(len(content.breaks), ceil(total / (w / px * 1.07 + 0.15)))
            maximum = min(n, 80, 1 + h // px)
            if least > maximum:
                continue
            preferred = round(px * tracking) if can_track else 0
            tight = -min(3, round(px * 0.045)) if can_track else 0
            alternatives = [(gap, preferred), (min(gap, 0.06), preferred)]
            if preferred:
                alternatives.append((gap, 0))
            if tight:
                alternatives.extend([(gap, tight), (min(gap, 0.06), tight)])
            candidates = []
            seen = set()
            for leading, track in dict.fromkeys(alternatives):
                best_count = None
                for rows in self.rows(px, leading, least, maximum, ideal):
                    count = len(rows)
                    # Explore extra splits locally instead of materializing every
                    # partition of long paragraphs in oversized bubbles.
                    if best_count is not None and abs(count - ideal) > best_count + 2:
                        break
                    key = (tuple(rows), track)
                    if key in seen:
                        continue
                    seen.add(key)
                    limits = [(r.stop - r.start + track) / (px + track) + 0.10 for r in rows]
                    trial = content.candidate(limits)
                    if not trial:
                        continue
                    penalty, lines = trial
                    if best_count is None:
                        best_count = abs(count - ideal)
                    y = (rows[0].middle + rows[-1].middle) * 0.5
                    # Strongly uneven outer rows shift the visible center of
                    # rotated type even when their baselines are symmetrical.
                    skew = abs(len(lines[0]) - len(lines[-1])) / max(1, max(map(len, lines)))
                    score = (
                        penalty
                        + (4 if self.rotation is not None else 0.32) * skew**2
                        + 0.12 * (count - ideal) ** 2
                        + 0.22 * count
                        + 0.35 * abs(y - self.cy) / px
                        + 0.12 * (leading != gap)
                        + 0.18 * (track != preferred)
                    )
                    if source_span and source_lines > 1:
                        # Broad connected paper does not imply the source was a
                        # single wide line. Compare footprints at this same px.
                        length = max(
                            sum(1 if self.vertical or ord(c) > 255 else 0.59 for c in line)
                            for line in lines
                        )
                        span = length * px + (length - 1) * track
                        overflow = max(0, span / max(2.8 * px, source_span) - 1)
                        score += min(6, 4.5 * overflow**2)
                        if count == 1 and total > 4:
                            score += 0.45
                    candidates.append((score, rows, lines, track, leading, limits))
            candidates.sort(key=lambda a: a[0])
            # A good phrase boundary can be just too wide when shaped. Exhaust
            # the same-size alternatives before moving to the next pixel size.
            for geometry in (False, True):
                for _, rows, lines, track, leading, limits in candidates:
                    if geometry:
                        alternative = content.candidate(limits, geometry=True)
                        if not alternative or alternative[1] == lines:
                            continue
                        lines = alternative[1]

                    def render(value, size):
                        return draw(value, size, track) if can_track else draw(value, size)

                    found = self._place(rows, lines, render, px, left)
                    if found is not None:
                        if record is not None:
                            record.update(
                                render_lines=lines,
                                render_gap=round(leading, 4),
                                render_tracking=track,
                            )
                        return found
        return None

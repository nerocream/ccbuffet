"""Offline break opportunities. They rank layouts at a fixed size, never choose the font."""

from __future__ import annotations

from functools import lru_cache
import re
import sys
import unicodedata


@lru_cache(maxsize=1)
def _icu():
    # Windows ships ICU in System32. Do not search the comic folder for DLLs.
    if sys.platform != "win32":
        return None
    import ctypes as c

    try:
        lib = c.CDLL("icu.dll", winmode=0x800)
        lib.ubrk_open.argtypes = (c.c_int, c.c_char_p, c.c_char_p, c.c_int, c.POINTER(c.c_int))
        lib.ubrk_open.restype = c.c_void_p
        lib.ubrk_close.argtypes = (c.c_void_p,)
        lib.ubrk_close.restype = None
        lib.ubrk_next.argtypes = (c.c_void_p,)
        lib.ubrk_next.restype = c.c_int
        return lib
    except (AttributeError, OSError):
        return None


def word_ends(text):
    if not re.search(r"[\u3400-\u9fff]", text):
        return None
    if hasattr(sys, "getandroidapilevel"):
        # Run the phone's own dictionary. No per-word crossings of the Java bridge.
        try:
            from .android_platform import _device

            return set(_device().chineseWordEnds(text))
        except Exception:
            # System locale data can be stripped on vendor ROMs.
            return None
    lib = _icu()
    if not lib:
        return None
    import ctypes as c

    # ICU reports UTF-16 unit indices. Keep the bytes alive for the iterator.
    data = text.encode("utf-16-le", errors="replace")
    status = c.c_int()
    it = lib.ubrk_open(1, b"zh_CN", data, len(data) // 2, c.byref(status))
    if not it:
        return None
    try:
        if status.value > 0:
            return None
        units = set()
        while (idx := lib.ubrk_next(it)) >= 0:
            units.add(idx)
        if len(data) == 2 * len(text):
            return units
        end = 0
        result = set()
        for i, ch in enumerate(text, 1):
            end += 1 + (ord(ch) > 0xFFFF)
            if end in units:
                result.add(i)
        return result
    finally:
        lib.ubrk_close(it)


# The rules also work when the system word iterator is unavailable.
_NUM = r"[0-9０-９一二三四五六七八九十百千万亿零〇两]+"
_UNIT = r"(?:小时|分钟|公里|千米|米|厘米|秒|天|个月|岁|艘|位|人|个|张|件|次|点半|点|时|分|年|月|日|号|块|元|万|[%％])"
_NUMBER = re.compile(
    rf"(?:第|[上下中]午|凌晨|晚上)?{_NUM}(?:[.．:：/]{_NUM})*(?:{_UNIT}(?:{_NUM}{_UNIT})*)?"
)
_LATIN = re.compile(r"[A-Za-z0-9]+(?:[-'’._][A-Za-z0-9]+)*")
_PAIRS = re.compile(r"[…—]{2,}|[！？!?]{2,}")
_PUNCT = "。？！；，、：,.!?;:…—"
_PREFIX = "把被从向在将是让给"
_SUFFIX = "的地得着了过啊吗呢吧嘛呀啦么们馆院店厅站楼"
_NEGATIVE = re.compile(r"(?:没有|不是|不能|不再|别再|不要|不必|没能|不|别|未|没|勿)[\u3400-\u9fff]")
_MODIFIER = re.compile(r"(?<=[是为从在向])([\u3400-\u9fff]{2,5}?)的")
_LOCATION = re.compile(r"(?:门口|旁边|附近|里面|外面|身后|以前|以后|之前|之后)")
_REPETITION = re.compile(r"([\u3400-\u9fff])[、，…—]{1,2}\1")
_GROUP_NOUN = re.compile(r"(?<=的)[\u3400-\u9fff]{1,4}?[人族]")


def penalties(text, terms=()):
    """Penalty at the gap *before* each character; forced breaks take precedence."""
    n = len(text)
    costs = [0.0] * (n + 1)
    ends = word_ends(text)
    for i in range(1, n):
        a, b = text[i - 1 : i + 1]
        if a in _PUNCT or a.isspace():
            costs[i] = -0.75 if a in "。？！!?；" else -0.51
        elif ends is not None and i not in ends:
            costs[i] = 4.0
        elif a in _PREFIX or b in _SUFFIX:
            costs[i] = 1.3
        if (
            a in "·・"
            or b in "·・"
            or unicodedata.category(b).startswith("M")
            or "\u200d" in (a, b)
        ):
            costs[i] = 12.0

    def protect(start, stop, penalty):
        for j in range(start + 1, stop):
            costs[j] = max(costs[j], penalty)

    for regex, cost in ((_NEGATIVE, 2.5), (_LATIN, 7), (_NUMBER, 7), (_PAIRS, 12)):
        for m in regex.finditer(text):
            protect(*m.span(), cost)
    for m in _MODIFIER.finditer(text):
        protect(m.start(), m.end(), 0.85)
    for m in _REPETITION.finditer(text):
        protect(m.start(), m.end(), 3)
    for m in _GROUP_NOUN.finditer(text):
        protect(m.start(), m.end(), 2)
    for m in _LOCATION.finditer(text):
        if m.start() and text[m.start() - 1] not in _PUNCT:
            protect(m.start() - 1, m.end(), 0.85)
    for term in terms:
        if not 2 <= len(term) <= n:
            continue
        pos = text.find(term)
        while pos != -1:
            protect(pos, pos + len(term), 11)
            end = pos + len(term)
            if end < n and text[end] in "人族":
                costs[end] = max(3.0, costs[end])
            pos = text.find(term, pos + len(term))
    return costs


def distribute(text, parts, terms=()):
    """Legacy translations have no separate IDs. Use only strong clause boundaries."""
    paras = [p.strip() for p in text.splitlines() if p.strip()]
    if len(paras) == len(parts):
        return paras
    if len(paras) != 1 or len(text) > 512 or not 2 <= len(parts) <= 8:
        return None
    s = paras[0]
    costs = penalties(s, terms)
    punctuation = re.compile(r"[。！？!?；;…，、：,]+[”’」』】）]*")
    boundaries = {
        m.end(): (0.8 if m[0][0] in "，、：," else 0)
        for m in punctuation.finditer(s)
        if costs[m.end()] <= 0 and m.end() < len(s)
    }
    if len(boundaries) < len(parts) - 1 or len(boundaries) > 64:
        return None
    # Original ink spans measured in ems approximate the amount of speech per lobe.
    weights = []
    for part in parts:
        rows = part["lines"]
        weights.append(
            sum(
                (b - y) / max(1, r - x) if part["vertical"] else (r - x) / max(1, b - y)
                for x, y, r, b in rows
            )
        )
    paths = {0: (0, [])}
    ratio = len(s) / max(1, sum(weights))
    for i, weight in enumerate(weights):
        updated = {}
        last = i == len(parts) - 1
        for end in [len(s)] if last else boundaries:
            for start, (score, lines) in paths.items():
                if start >= end:
                    continue
                chunk = s[start:end].strip()
                if not any(c.isalnum() for c in chunk):
                    continue
                cost = (
                    score
                    + boundaries.get(end, 0)
                    + ((len(chunk) - weight * ratio) / max(2, ratio * weight)) ** 2
                )
                if end not in updated or cost < updated[end][0]:
                    updated[end] = cost, lines + [chunk]
        paths = updated
    return paths.get(len(s), (0, None))[1]

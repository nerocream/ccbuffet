"""Match relevant names in quoted dialogue, independently of the translator."""

from __future__ import annotations

import re
import unicodedata
from . import alignment


def fold(s):
    return unicodedata.normalize("NFKC", s).replace("’", "'").replace("‐", "-").casefold()


def _word(c):
    return (
        c.isdigit()
        or ("LATIN" in unicodedata.name(c, ""))
        or unicodedata.category(c).startswith("M")
    )


def spans(name, text):
    """Require Latin word boundaries, including accents and compound names."""
    if not name:
        return
    pos = 0
    while (start := text.find(name, pos)) != -1:
        end = pos = start + len(name)
        if _word(name[0]) and start:
            if _word(text[start - 1]) or (
                text[start - 1] in "-'" and start > 1 and _word(text[start - 2])
            ):
                continue
        if _word(name[-1]) and end < len(text):
            if _word(text[end]):
                continue
            if text[end] in "-'" and end + 1 < len(text) and _word(text[end + 1]):
                if not (
                    text[end : end + 2] == "'s"
                    and (len(text) == end + 2 or not _word(text[end + 2]))
                ):
                    continue
        yield start, end


def relevant(terms, originals, profiles):
    text = fold(originals)
    hits = []
    for t in terms:
        p = profiles.get(t["src"], {})
        for alias in [t["src"], *re.split("[,，、;；\n]", p.get("aliases", ""))]:
            name = fold(alias.strip())
            if name:
                hits.extend((a, b, t, alias.strip()) for a, b in spans(name, text))
    hits.sort(key=lambda hit: (hit[0] - hit[1], not hit[2]["manual"], hit[0]))
    result = []
    used = set()
    reserved = bytearray(len(text))
    for start, end, t, alias in hits:
        if any(reserved[start:end]):
            continue
        reserved[start:end] = b"\1" * (end - start)
        key = t["src"]
        if key in used:
            continue
        used.add(key)
        p = profiles.get(key, {})
        notes = [t["detail"]]
        if alias != key:
            notes.append("别名 " + alias)
        for name, label in (("relation", "关系与称呼"), ("voice", "语气"), ("example", "例句")):
            if p.get(name):
                notes.append(label + " " + p[name][:120])
        result.append([key, t["dst"], " · ".join(filter(None, notes))[:480]])
        if len(result) == 100:
            break
    return result


def echoed(source, translated, kind="对白"):
    """Conservative dialogue echo test. Preserve names, codes and sound effects."""
    if kind in ("拟声词", "标题"):
        return False

    def letters(s):
        return "".join(c for c in fold(s) if c.isalnum())

    if letters(translated) != letters(source):
        return False
    words = re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", source)
    return (len(words) >= 5 and sum(map(len, words)) >= 14) or len(
        re.findall(r"[ぁ-ヺ]", source)
    ) >= 9


def trusted(b):
    return bool(
        b.get("dst")
        and b.get("ocr_method") != "置信度择优"
        and not any(
            b.get(k)
            for k in ("skip", "ocr_issue", "alignment_flag", "retry_translation", "sound_flag")
        )
        and not alignment.check(b)
        and (
            alignment.manual_translation(b) or not echoed(b.get("src", ""), b["dst"], b.get("kind"))
        )
    )


def reliable(blocks):
    return not any(
        b.get("ocr_issue") or (not b.get("skip") and b.get("src") and not trusted(b))
        for b in blocks
    )


def source_key(b, i):
    return b.get("block_id") or str(i)

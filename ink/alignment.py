"""Conservative, offline checks on a single original/translation pair."""

from __future__ import annotations

import re
import unicodedata

from . import sounds

# Match entire utterances only. A synonym outside this small vocabulary is not an error.
_PHRASES = (
    ("yes yeah yep はい うん そうです", "是 是的 对 對 对的 對的 嗯 没错 沒錯"),
    ("no nope いいえ いや 違います", "不 不行 不是 不对 不對 才不是 不要"),
    ("thanks thankyou ありがとう ありがとうございます", "谢谢 謝謝 谢谢你 謝謝你 多谢 多謝 感谢 感謝"),
    ("sorry imsorry ごめん ごめんなさい", "对不起 對不起 抱歉 很抱歉 不好意思"),
    (
        "hello hi こんにちは goodmorning おはよう おはようございます",
        "你好 你们好 你們好 嗨 哈喽 哈囉 早 早安 早上好",
    ),
    (
        "goodbye bye seeyou さようなら さよなら またね goodnight おやすみ おやすみなさい",
        "再见 再見 拜拜 再会 再會 回头见 回頭見 晚安",
    ),
    (
        "stop 止まれ やめて やめろ wait 待って 待て ちょっと待って",
        "停 住手 停下 停下來 停下来 别动 別動 等 等等 等一下 稍等",
    ),
    ("go letsgo 行け 行こう", "走 快走 冲 衝 出发 出發 走吧"),
    ("turnleft 左に曲がって", "向左转 向左轉 左转 左轉 往左"),
    ("turnright 右に曲がって", "向右转 向右轉 右转 右轉 往右"),
)
_SOURCE = {s: n for n, (src, _) in enumerate(_PHRASES) for s in src.split()}
_TARGET = {s: n for n, (_, dst) in enumerate(_PHRASES) for s in dst.split()}


def _key(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _numbers(text):
    text = unicodedata.normalize("NFKC", text)
    return re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text))


def manual_translation(block):
    # Older libraries only have a single manual flag. Honour it until a
    # replacement is explicitly requested or a machine response is applied.
    return block.get("manual_dst", block.get("manual", False))


def check(block):
    """Return a QA reason or an empty string. Never mutate a block or call a provider."""
    src, dst = block.get("src"), block.get("dst")
    if not src or not dst or block.get("skip") or manual_translation(block) or sounds.is_sound(block):
        return ""
    origin = _SOURCE.get(_key(src))
    if origin is not None and _TARGET.get(_key(dst), origin) != origin:
        return "短句含义与原文不符，疑似串框"
    # Avoid flagging written-out numbers, date reordering and routine unit conversions.
    a, b = _numbers(src), _numbers(dst)
    if (
        len(a) == len(b) == 1
        and a != b
        and (
            (_key(src).isdigit() and _key(dst).isdigit())
            or re.search(
                r"\b(room|gate|flight|bus|train|number|no)\.?\s*#?\d|号室|号車|番線|番地",
                src,
                re.IGNORECASE,
            )
        )
    ):
        return "原文和译文的编号不同，疑似串框"
    return ""


def accept_edit(block, text, *, review=False):
    """Do not 'fix' a conflict by deleting the very phrase or number under review."""
    if check(dict(block, dst=text)):
        return False
    if review:
        origin = _SOURCE.get(_key(block["src"]))
        if origin is not None:
            return _TARGET.get(_key(text)) == origin
        return _numbers(block["src"]) == _numbers(text)
    numbers = _numbers(block["dst"])
    candidate = _numbers(text)
    if not numbers and candidate:
        return sorted(candidate) == sorted(_numbers(block["src"]))
    return sorted(numbers) == sorted(candidate)

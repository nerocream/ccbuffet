"""Sound effects: classify conservatively, supply choices, and reserve a safe drawing area."""

from __future__ import annotations

import re
import unicodedata

import cv2
import numpy as np

# Candidates, not literal replacements. The translator still sees the dialogue and can
# choose a different rendition. These mappings never turn arbitrary katakana into SFX.
_BANK = {
    "ドン ドーン ドドン ズドン boom bam bang wham": "咚 砰 轰",
    "ドカン ボン バゴン kaboom": "轰隆 轰",
    "バン パン pow pop": "砰 啪",
    "パチ パチン ペシ ペチ slap smack snap": "啪 啪嗒",
    "ガン ゴン ゴツン bonk thunk": "咚 哐",
    "バタン ドサ ドサッ thud slam": "砰 咚 扑通",
    "ドス ドシン stomp": "咚 咚咚",
    "ドンドン ドドド knock": "咚咚 砰砰",
    "ゴゴゴ ゴォォ rumble": "隆隆 轰隆隆",
    "ゴロゴロ ゴロッ": "轰隆隆 咕噜咕噜",
    "ガシャ ガシャーン バリバリ crash smash": "哗啦 哐当",
    "ガタ ガタン ゴトン clank clunk": "哐当 咯噔",
    "ガチャ ガチャリ カチャ カチ カチッ click": "咔哒 喀嚓",
    "カシャ パシャ shutter": "咔嚓 咔嗒",
    "カタカタ カタッ rattle": "咔嗒咔嗒 哒哒",
    "トン トントン コツ コツコツ タッ tap tick": "嗒 嗒嗒 叩叩",
    "タタタ ダダダ patter": "哒哒哒 踏踏踏",
    "ザッ サッ シュッ ブン ビュン ヒュッ whoosh swoosh swish": "嗖 呼—— 唰",
    "ヒュー ピュー whistle": "咻 呼——",
    "ザー ザーザー ザアア ザァァ": "哗啦 沙沙",
    "ザバン バシャ バシャッ splash": "哗啦 扑通",
    "ポタ ポタポタ drip": "滴答 滴嗒",
    "チャプ チャポン plop": "扑通 哗",
    "ゴク ゴクッ gulp": "咕咚",
    "サラサラ サワサワ カサカサ rustle": "沙沙 窸窣",
    "ザワ ザワザワ murmur": "窃窃私语 嘈杂",
    "キー キィ ギィ ギギギ screech creak": "吱呀 嘎吱",
    "キュッ キュ キュキュ squeak": "吱 嘎吱",
    "ギュ ギュッ": "紧紧 攥紧",
    "ピ ピッ ピピ ピピピ beep bleep": "嘀 嘀嘀",
    "リン リンリン チリン ding ring": "铃铃 叮 叮铃",
    "ブー ブブブ buzz bzz": "嗡嗡 嘟——",
    "ジリリリ リリリ": "铃铃铃",
    "ドキ ドキッ ドキドキ バクバク thump": "怦 怦怦 扑通扑通",
    "ビク ビクッ": "一颤 一惊",
    "キラ キラキラ ピカ ピカッ": "闪 闪闪",
    "シーン シン": "静—— 寂静",
    "シュー プシュ hiss": "嘶—— 噗嗤",
    "プルプル ブルブル": "发抖 颤抖",
    "クスクス フフッ chuckle": "嘻嘻 呵呵",
    "ハア ハァ フー ホッ sigh": "呼 唉",
    "ニャー ニャン meow": "喵 喵呜",
    "ワン ワンワン woof bark": "汪 汪汪",
    "チュン チュンチュン chirp": "啾啾 叽叽",
}
_TRAD = str.maketrans("轰当扑哗咔紧闪嘈杂铃静发颤惊叽窃语", "轟當撲嘩咔緊閃嘈雜鈴靜發顫驚嘰竊語")
CANDIDATES = {k: v.split() for keys, v in _BANK.items() for k in keys.split()}
SPEECH = {
    "ハイ",
    "イイエ",
    "ヤダ",
    "ヤメテ",
    "イヤ",
    "ダメ",
    "アリガトウ",
    "ゴメン",
    "ナニ",
    "オイ",
    "アッ",
    "エッ",
    "ウソ",
    "マジ",
    "ママ",
    "パパ",
    "オーケー",
    "ワァ",
    "チョット",
}
EXCLAMATIONS = {"sigh", "gulp", "chuckle", "ハア", "ハァ", "フー", "ホッ", "クスクス", "フフッ"}
AMBIGUOUS = {
    "ワン",
    "シン",
    "リン",
    "パン",
    "キー",
    "キラ",
    "ring",
    "click",
    "tap",
    "pop",
    "tick",
    "snap",
    "shutter",
    "bark",
}


def key(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = "".join(chr(ord(ch) + 96) if "ぁ" <= ch <= "ゖ" else ch for ch in text)
    return re.sub(r"[\s!?.…~〜・、。―—「」『』]+", "", text)


def choices(text, target="zh-CN"):
    word = key(text)
    words = CANDIDATES.get(word)
    if not words:
        word = re.sub(r"ー+", "ー", word).rstrip("ッ")
        words = CANDIDATES.get(word) or CANDIDATES.get(word.rstrip("ー"), [])
    if target == "zh-TW":
        return [s.translate(_TRAD) for s in words]
    return words


def classify(block, bubble=False):
    """Return a routing hint, never a decision to skip a short utterance."""
    word = key(block["src"])
    if not word or word in SPEECH or block.get("paragraph"):
        return ""
    if bubble:
        return "感叹" if word in EXCLAMATIONS or choices(word) else "对白"
    if choices(word):
        if word in AMBIGUOUS and abs(block.get("angle", 0)) < 10:
            return "疑似音效"
        return "感叹" if word in EXCLAMATIONS else "音效"
    if re.fullmatch(r"([ァ-ヺー]{1,3})\1{1,4}ッ?", word):
        return "疑似音效"
    if re.fullmatch(r"[ァ-ヺー]{2,10}", word) and abs(block.get("angle", 0)) >= 12:
        return "疑似音效"
    return ""


def is_sound(b):
    return (b.get("sound") == "音效" or b.get("kind") == "拟声词") and b.get("sound") not in (
        "对白",
        "感叹",
    )


def hints(b, target):
    role = b.get("sound")
    if not role:
        return {}
    if role in ("对白", "感叹"):
        return {"hint": role + ("·气泡内" if b.get("bubble") else "")}
    hint = {"hint": role, "choices": choices(b["src"], target)}
    if abs(b.get("angle", 0)) >= 10:
        hint["style"] = "倾斜"
    return hint


def setting(value):
    # Also accept the previous scan API's boolean.
    return ("replace" if value else "keep") if isinstance(value, bool) else value


def _busy(rgb):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    spread = np.percentile(gray, 97) - np.percentile(gray, 3)
    return spread > 28 or (cv2.Canny(gray, 40, 90) > 0).mean() > 0.009


def _nearby(img, b, blocked, em, n):
    """Smallest readable note on empty paper. No opaque label behind it."""
    h, w = img.shape[:2]
    x, y, r, t = b["box"]
    v = b["vertical"]
    for size in sorted({max(14, min(40, round(em * f))) for f in (0.54, 0.4, 0.33)}, reverse=True):
        bw, bh = size * n + 8, size + 8
        if v:
            bw, bh = bh, bw
        cy, cx = (y + t - bh) // 2, (x + r - bw) // 2
        positions = []
        base = max(4, size // 4)
        # Look just past the outline of a decorated glyph, never more than one small character away.
        for gap in (base, base + min(20, max(6, em // 5))):
            around = [(r + gap, cy), (x - bw - gap, cy), (cx, t + gap), (cx, y - bh - gap)]
            positions.extend(around if v else around[2:] + around[:2])
        for a, c in positions:
            d, e = a + bw, c + bh
            if a < 4 or c < 4 or d > w - 4 or e > h - 4:
                continue
            if any(
                a < rr + 3 and d > l - 3 and c < bb + 3 and e > tt - 3 for l, tt, rr, bb in blocked
            ):
                continue
            patch = img[c - 2 : e + 2, a - 2 : d + 2]
            if _busy(patch):
                continue
            # Do not place notes over small isolated marks or ruled panel edges.
            tone = float(np.median(patch))
            if (np.abs(patch.astype(np.float32) - np.median(patch, axis=(0, 1))) > 28).any(
                2
            ).mean() > 0.003:
                continue
            b.update(
                sound_draw="note",
                layout=[a, c, d, e],
                em=size,
                flat=True,
                weight=630,
                ink=[24 if tone > 135 else 246] * 3,
            )
            return True
    return False


def plan(img, blocks, mode):
    """Decide before erasure. Notes and protected effects must never enter inpainting."""
    mode = setting(mode)
    blocked = [b["box"] for b in blocks]
    blocked.extend(b["balloon"]["bounds"] for b in blocks if b.get("balloon"))
    blocked.extend(
        p["balloon"]["bounds"]
        for b in blocks
        for p in b.get("balloon_parts", ())
        if p.get("balloon")
    )
    for b in blocks:
        b.pop("sound_draw", None)
        b.pop("sound_flag", None)
        if (
            b.get("skip")
            or not is_sound(b)
            or not b.get("dst")
            or b.get("manual_box")
            or b.get("manual")
        ):
            continue
        x, y, r, t = b["box"]
        w, h = r - x, t - y
        em = max(
            8,
            min(
                180,
                round(
                    float(
                        np.median(
                            [
                                z[2] - z[0] if b["vertical"] else z[3] - z[1]
                                for z in b.get("lines") or [b["box"]]
                            ]
                        )
                    )
                ),
            ),
        )
        n = len(b["dst"].strip())

        def preserve(reason):
            b["sound_draw"] = "keep"
            b["sound_flag"] = reason

        if mode == "keep":
            b["sound_draw"] = "keep"
            continue
        if (
            b.get("score", 1) < 0.58
            or key(b["dst"]) == key(b["src"])
            or re.search("[ぁ-ヺa-zA-Z]", b["dst"])
            or not re.search("[\u3400-\u9fff]", b["dst"])
        ):
            preserve("音效译文或识别存疑，保留原字")
            continue
        if n > max(5, len(key(b["src"])) * 2) or n > 10:
            preserve("音效译文过长，保留原字")
            continue
        H, W = img.shape[:2]
        pad = max(4, min(16, em // 5))
        outer = img[max(0, y - pad) : min(H, t + pad), max(0, x - pad) : min(W, r + pad)]
        border = min(pad, outer.shape[0] // 4, outer.shape[1] // 4)
        samples = np.concatenate(
            [
                outer[:border].reshape(-1, 3),
                outer[-border:].reshape(-1, 3),
                outer[:, :border].reshape(-1, 3),
                outer[:, -border:].reshape(-1, 3),
            ]
        )
        textured = (
            np.max(np.abs(samples.astype(np.int16) - np.median(samples, axis=0)), axis=1) > 24
        ).mean() > 0.09
        artistic = abs(b.get("angle", 0)) >= 12 or em > 0.078 * min(W, H) or w * h > 0.04 * W * H
        if mode == "smart" and (
            textured or artistic and (not b.get("ctd") or abs(b.get("angle", 0)) >= 15)
        ):
            if _nearby(img, b, blocked, em, n):
                blocked.append(b["layout"])
            else:
                preserve("艺术音效周围缺少安全留白，保留原字")
        else:
            b["sound_draw"] = "replace"

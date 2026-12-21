"""User preferences. Windows DPAPI secrets are bound to the endpoint and current account."""

import base64
import ctypes as c
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .providers import PROVIDERS, key_hint, provider_for, variable_hint

DEFAULT_URL = PROVIDERS["OpenAI"].url
PROFILE = {
    "reasoning_effort": "",
    "name": "OpenAI",
    "url": DEFAULT_URL,
    "model": "gpt-5.4",
    "api": "responses",
    "secret": "",
    "input_price": 2.5,
    "output_price": 15.0,
    "free_model": False,
    "timeout": 120,
    "max_tokens": 6000,
    "temp": -1.0,
    "retries": 2,
    "batch": 25,
    "concurrency": 1,
    "rpm": 30,
}
DEFAULTS = {
    "engine": "ai",
    "source": "auto",
    "target": "zh-CN",
    "gas_wait": False,
    "gas": "",
    "gas_secret": "",
    "gas_limit": 4900,
    "gpu": True,
    "sfx": "smart",
    "protect_special": True,
    "page_batch": 3,
    "detail": True,
    "ocr_mode": "smart",
    "ocr_profile": "",
    "recursive": True,
    "format": "PNG",
    "quality": 95,
    "clean_cache": True,
    "pdf_auto": True,
    "direction": "auto",
    "scale": 100,
    "font": "自动",
    "stroke": -1,
    "gap": 18,
    "repair": "auto",
    "theme": "dark",
    "output": "",
    "depth": 3,
    "cache": True,
    "context": True,
    "prompt": "忠实保留情绪、语气、人物关系和信息。译成自然口语，按人物性格区分措辞，避免翻译腔。",
    "system": "你是专业漫画翻译和中文编辑。",
    "active": 0,
    "shorten": True,
    "verify_alignment": True,
    "budget": 0.0,
    "profiles": [PROFILE],
}


def settings(db):
    saved = db.setting("settings", {})
    opts = {**DEFAULTS, **saved}
    if opts["ocr_mode"] not in ("fast", "smart", "vision") or "ocr_mode" not in saved:
        opts["ocr_mode"] = "smart" if opts["detail"] else "fast"
    if isinstance(opts["sfx"], bool):
        # v0.2's unchecked default suppressed short dialogue as well as effects.
        opts["sfx"] = "replace" if opts["sfx"] else "smart"
    opts["profiles"] = [{**PROFILE, **p} for p in opts["profiles"]]
    return opts


def validate_url(url, gas=False):
    try:
        u = urlsplit(url)
        ok = (
            u.scheme == "https"
            and u.hostname
            and not u.username
            and not u.password
            and not u.query
            and not u.fragment
        )
        if gas:
            ok = (
                ok
                and u.hostname == "script.google.com"
                and u.path.startswith("/macros/s/")
                and u.path.endswith("/exec")
            )
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(
            "请使用 Google 脚本部署的 /exec 地址"
            if gas
            else "请填写 HTTPS 接口根地址，不含密钥或查询参数"
        )
    return url.rstrip("/")


class Blob(c.Structure):
    _fields_ = [("size", c.c_uint32), ("ptr", c.c_void_p)]


def _protect(data, endpoint, decrypt):
    if hasattr(sys, "getandroidapilevel"):
        from .android_platform import protect

        return protect(data, endpoint, decrypt)
    src = c.create_string_buffer(data)
    scope = c.create_string_buffer(endpoint.encode())
    inp = Blob(len(data), c.addressof(src))
    entropy = Blob(len(scope) - 1, c.addressof(scope))
    out = Blob()
    lib = c.windll.crypt32
    fn = lib.CryptUnprotectData if decrypt else lib.CryptProtectData
    if not fn(c.byref(inp), None, c.byref(entropy), None, None, 1, c.byref(out)):
        raise ValueError("无法解锁此密钥，请用当前 Windows 用户重新填写")
    try:
        return c.string_at(out.ptr, out.size)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(out.ptr))


def seal(text, url):
    return (
        base64.b64encode(_protect(text.strip().encode(), url, False)).decode() if text.strip() else ""
    )


def unlock(value, url):
    return _protect(base64.b64decode(value), url, True).decode() if value else ""


def file_keys(path):
    return text_keys(Path(path).read_text(encoding="utf-8-sig"))


def text_keys(text):
    """Recognize provider variables without saving a second plaintext .env file."""
    values = {}
    for line in text.removeprefix("\ufeff").splitlines():
        m = re.fullmatch(
            r"""\s*(?:export\s+)?([A-Z][A-Z0-9_]{0,95})\s*=\s*(?:"([^"]*)"|'([^']*)'|([^#\s]*))\s*(?:#.*)?""",
            line,
        )
        if m and variable_hint(m[1]):
            value = next((s.strip() for s in m.groups()[1:] if s), "")
            if value:
                values.setdefault(m[1], value)
    return values


def key_from_file(path, variable="OPENAI_API_KEY"):
    return file_keys(path).get(variable, "")


def validate_key(value, url):
    if not value:
        return ""
    # A dotenv assignment hides the key prefix. Allow trailing base64 padding.
    if (
        not value.isascii()
        or not value.isprintable()
        or any(c.isspace() for c in value)
        or re.match(r"[A-Za-z_][A-Za-z0-9_.-]*=(?!=*$)", value)
        or re.match(
            r"(?:[a-z0-9_.-]*(?:key|token|secret)(?:[_.-][a-z0-9_.-]+)?|authorization)[:=]",
            value,
            re.I,
        )
        or value.startswith(("'", '"', "{", "["))
    ):
        raise ValueError("请只填写密钥值，不要包含变量名、空格或授权头。整行配置请用「关联 .env」。")
    provider = provider_for(url)
    if provider and key_hint(value) not in ("", provider):
        raise ValueError("密钥前缀与当前服务商不一致，请核对所选服务商")
    return value


def api_key(p):
    url = validate_url(p["url"])
    provider = provider_for(url)
    if p["secret"]:
        value = unlock(p["secret"], url)
    elif p.get("envfile"):
        variable = p.get("envvar", "OPENAI_API_KEY")
        if not provider or variable_hint(variable) != provider:
            return ""
        value = key_from_file(p["envfile"], variable)
    elif url == DEFAULT_URL and p.get("use_env", True):
        value = os.environ.get("OPENAI_API_KEY", "").strip()
    else:
        return ""
    return validate_key(value, url)


def pricing_known(profile):
    return bool(profile["input_price"] or profile["output_price"] or profile.get("free_model"))


def check_budget_price(opts):
    if (
        opts["engine"] != "gas"
        and opts["budget"]
        and not pricing_known(opts["profiles"][opts["active"]])
    ):
        raise ValueError("已设费用提醒线，但当前模型单价未知。请填写单价、确认免费或关闭提醒线。")


def check_access(opts):
    if opts["engine"] != "gas":
        p = opts["profiles"][opts["active"]]
        if not api_key(p):
            raise ValueError("请先在翻译设置中填写 API Key。也可以先只做本地识别。")
        if not p["model"].strip():
            raise ValueError("请填写模型名")
        check_budget_price(opts)
    if opts["engine"] != "ai":
        if not opts["gas"] or not opts["gas_secret"]:
            raise ValueError("Google Apps Script 尚未配置，可切换为 AI 翻译")
        validate_url(opts["gas"], True)
        if not unlock(opts["gas_secret"], opts["gas"]):
            raise ValueError("请重新填写 Apps Script 令牌")

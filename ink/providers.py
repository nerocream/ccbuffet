"""Key hints are local only. Never identify a key by probing multiple hosts."""

import re
from typing import NamedTuple

import httpx


class Provider(NamedTuple):
    url: str
    api: str
    variables: tuple[str, ...]
    prefixes: tuple[str, ...]


PROVIDERS = {
    "OpenAI": Provider(
        "https://api.openai.com/v1", "responses", ("OPENAI_API_KEY",), ("sk-proj-", "sk-svcacct-")
    ),
    "DeepSeek": Provider("https://api.deepseek.com", "chat", ("DEEPSEEK_API_KEY",), ()),
    "Gemini": Provider(
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "chat",
        ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        ("AIza",),
    ),
    "Claude": Provider(
        "https://api.anthropic.com/v1", "plain", ("ANTHROPIC_API_KEY",), ("sk-ant-api",)
    ),
    "OpenRouter": Provider(
        "https://openrouter.ai/api/v1", "plain", ("OPENROUTER_API_KEY",), ("sk-or-v1-",)
    ),
    "Groq": Provider("https://api.groq.com/openai/v1", "plain", ("GROQ_API_KEY",), ("gsk_",)),
}


def provider_for(url):
    return next((name for name, p in PROVIDERS.items() if p.url == url.rstrip("/")), "")


def key_hint(value):
    # A bare sk- prefix is shared by several unrelated services.
    return next((name for name, p in PROVIDERS.items() if value.strip().startswith(p.prefixes)), "")


def variable_hint(name):
    return next(
        (
            provider
            for provider, p in PROVIDERS.items()
            if any(name == var or name.startswith(var + "_") for var in p.variables)
        ),
        "",
    )


_EXCLUDE = re.compile(
    r"embed|rerank|moderat|audio|voice|whisper|realtime|(?:^|[-/])(?:tts|stt|asr|sora|dall-e|omni-moderation|guard|safety|search|transcrib|image|video|codex|computer-use|deep-research|robotic|music|ocr|live|predict|instruct-code|compound|canary|router|nano-banana|agent|tool-use|tokenizer|speech|vision-only|prompt-guard|classif)",
    re.I,
)
_TEXT = re.compile(
    r"(?:^|/)(?:gpt[-.]|chatgpt-|o[134](?:[-.]|$)|deepseek[-.]|gemini[-.]|claude[-.]|llama-?|qwen|kimi-|glm-|mistral|mixtral|gemma|command-r|grok-|yi-|ernie-|doubao-)|(?:^|[-/])(chat|instruct)(?:$|[-:.])",
    re.I,
)


def _rank(name):
    m = name.lower().split("/")[-1]
    preview = bool(re.search(r"preview|experimental|(?:^|-)exp(?:-|$)|beta|:free", m))
    costly = bool(re.search(r"^gpt-.*-pro(?:-|$)|opus|ultra|reasoner|thinking|^o[134]", m))
    small = bool(re.search(r"mini|little|nano|small|lite|haiku|instant|flash|(?:^|-)[1-9]b(?:-|$)", m))
    dated = bool(re.search(r"(?:-\d{4}-\d{2}-\d{2}|-\d{8})$", m))
    tier = (
        0
        if re.search(
            r"^gpt-|^claude-.*sonnet|^gemini-.*pro|^deepseek-.*(?:chat|pro)|^qwen.*(?:max|plus)", m
        )
        else 1
    )
    match = re.search(
        r"(?:gpt-|gemini-|claude-(?:sonnet-|opus-|haiku-)?|deepseek-v|qwen|llama-?)(\d{1,2})(?:[.-](\d{1,2})\b)?",
        m,
    )
    version = tuple(-int(n or 0) for n in match.groups()) if match else (0, 0)
    return (preview, costly, small, tier, dated, version, len(name), name)


def recommend(items, provider, preferred=""):
    """Use only returned chat-capable names. Keep manual selection possible for private aliases."""
    if (
        preferred
        and preferred in items
        and (not _EXCLUDE.search(preferred) or isinstance(items, ModelList))
    ):
        return preferred
    options = [m for m in items if _TEXT.search(m) and not _EXCLUDE.search(m)]
    family = {
        "OpenAI": ("gpt-", "o1", "o3", "o4"),
        "DeepSeek": ("deepseek-",),
        "Gemini": ("gemini-",),
        "Claude": ("claude-",),
    }.get(provider)
    if family:
        options = [m for m in options if m.lower().startswith(family)]
    # Private aliases may carry capability data but no recognizable family name.
    advertised = getattr(items, "efforts", {})
    fallback = [m for m in items if advertised.get(m) and not _EXCLUDE.search(m)]
    return min(options or fallback, key=_rank, default="")


class ModelList(list):
    """List-compatible for the mobile bridge. Only store validated capability fields."""

    def __init__(self, names, efforts):
        super().__init__(names)
        self.efforts = efforts


def list_models(profile):
    from .config import api_key, validate_url
    from .reasoning import discover

    url = validate_url(profile["url"])
    key = api_key(profile)
    if not key:
        raise ValueError("请填写密钥")
    headers = {"Authorization": "Bearer " + key}
    service = provider_for(url)
    if service == "Claude":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    data = []
    cursors = set()
    endpoint = url + "/models"
    while True:
        try:
            r = httpx.get(endpoint, headers=headers, timeout=20, follow_redirects=False)
        except (httpx.HTTPError, ValueError, UnicodeError):
            raise ValueError("无法读取模型列表，请检查网络和接口地址。也可以手动填写模型名。") from None
        if r.status_code != 200:
            raise ValueError(
                f"读取模型列表失败 (HTTP {r.status_code})，可核对服务商和权限，或手动填写模型名。"
            )
        try:
            page = r.json()
            if not isinstance(page["data"], list):
                raise TypeError
            data.extend(page["data"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("接口未返回兼容的模型列表，请手动填写模型名。") from None
        if service != "Claude" or page.get("has_more") is not True:
            break
        cursor = page.get("last_id")
        if (
            not isinstance(cursor, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,180}", cursor)
            or cursor in cursors
            or len(cursors) >= 100
            or key in cursor
        ):
            raise ValueError("模型列表分页标识无效，请手动填写模型名。")
        cursors.add(cursor)
        endpoint = url + "/models?after_id=" + cursor
    result = set()
    efforts = {}
    for entry in data:
        if not isinstance(entry, dict):
            continue
        name = entry.get("id")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_.:/@+-]{1,180}", name)
            or key in name
            or key_hint(name)
        ):
            continue
        if service == "Gemini":
            name = name.removeprefix("models/")
        arch = entry.get("architecture")
        if not isinstance(arch, dict):
            arch = {}
        outputs = arch.get("output_modalities") or entry.get("output_modalities")
        if isinstance(outputs, list) and outputs and "text" not in outputs:
            continue
        info = discover(entry, service)
        # Keep the conservative translation ranking separate from manual selection.
        if name and (
            not _EXCLUDE.search(name)
            or "codex" in name.lower()
            or (isinstance(outputs, list) and "text" in outputs)
            or info.get("levels")
        ):
            result.add(name)
            if info and key not in str(info):
                efforts[name] = info
    return ModelList(sorted(result, key=_rank), efforts)

"""Discover reasoning controls independently of model names and serialize by API dialect."""

import re

from .providers import provider_for

LABELS = {
    "": "模型默认",
    "none": "直接翻译（无额外推理）",
    "minimal": "极低 · minimal",
    "low": "低 · low",
    "medium": "中 · medium",
    "high": "高 · high",
    "xhigh": "极高 · xhigh",
    "max": "最高 · max",
}
BASIC = ("low", "medium", "high")
STANDARD = tuple(LABELS)[1:]
EXTENDED = (*BASIC, "xhigh", "max")


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _supported(value):
    return value is True or _mapping(value).get("supported") is True


def _level(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,23}", value)


def discover(entry, service):
    """Retain only normalized capability flags, never raw API responses or credentials."""
    caps = _mapping(entry.get("capabilities"))
    meta = _mapping(entry.get("reasoning")) or _mapping(caps.get("reasoning"))
    settings = _mapping(caps.get("effort"))
    info = {}
    levels = None
    inputs = entry.get("input_modalities") or _mapping(entry.get("architecture")).get(
        "input_modalities"
    )
    if isinstance(inputs, list) and inputs and "text" in inputs:
        info["image_input"] = "image" in inputs
    # DeepSeek publishes its enabled-thinking levels separately from the off switch.
    deepseek = _mapping(entry.get("effort")) if service == "DeepSeek" else {}
    if isinstance(deepseek.get("supported_levels"), list):
        offered = [s for s in deepseek["supported_levels"] if _level(s)]
        if offered:
            levels = ["none", *offered]
            if deepseek.get("default_level") in offered:
                info["default"] = deepseek["default_level"]
    if "supported_efforts" in meta:
        levels = meta["supported_efforts"]
        if not service and meta is entry.get("reasoning"):
            info["field"] = "reasoning.effort"
        if levels is None and service == "OpenRouter":
            levels = list(STANDARD)
    if levels is None:
        for source in (entry, caps, meta):
            for key in (
                "supported_reasoning_efforts",
                "reasoning_efforts",
                "reasoning_effort",
                "effort",
            ):
                options = source.get(key)
                if isinstance(options, dict):
                    options = options.get("enum", options.get("values"))
                if isinstance(options, list):
                    levels = options
                    break
            if levels is not None:
                break
    if settings and "supported" in settings:
        choices = [k for k, value in settings.items() if k != "supported" and _supported(value)]
        if choices or settings["supported"] is False:
            levels = choices if settings["supported"] else []
    if service == "Claude":
        modes = _mapping(_mapping(caps.get("thinking")).get("types"))
        if _supported(modes.get("adaptive")):
            info["adaptive"] = True
        elif _supported(modes.get("enabled")) and levels == []:
            info["budget"] = True
            levels = list(BASIC)
        if _supported(modes.get("disabled")) and isinstance(levels, list) and levels:
            levels = ["none", *levels]
    if meta.get("mandatory") is True:
        info["mandatory"] = True
    if isinstance(levels, list):
        values = {v for v in levels if _level(v)}
        if info.get("mandatory"):
            values.discard("none")
        if values or not levels or info.get("mandatory"):
            info["levels"] = [v for v in STANDARD if v in values] + sorted(values.difference(STANDARD))
    if _level(meta.get("default_effort")):
        info["default"] = meta["default_effort"]
    params = entry.get("supported_parameters")
    if isinstance(params, list):
        if "reasoning_effort" in params:
            info["field"] = "reasoning_effort"
        elif "reasoning" in params or "reasoning.effort" in params:
            info["field"] = "reasoning.effort"
    return info


def service_for(url):
    url = url.strip().rstrip("/")
    if url == "https://api.deepseek.com/v1":
        return "DeepSeek"
    return provider_for(url)


def _name(model):
    return re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model.lower().strip().removeprefix("openai/"))


def presets(url, model):
    """Suggestions only. A missing model name here must never block an explicit choice."""
    service = service_for(url)
    model = _name(model)
    if not model:
        return ()
    if service == "OpenRouter":
        return STANDARD
    if service == "DeepSeek":
        return ("none", "low", "high", "max")
    if service == "Claude":
        return EXTENDED
    if service == "Gemini":
        if model.startswith("gemini-4"):
            return (
                (*BASIC, "xhigh") if model.startswith(("gemini-4-neon", "gemini-4-hydrogen")) else BASIC
            )
        if model.startswith(("gemini-3-flash", "gemini-3.1-flash")):
            return ("minimal", *BASIC)
        if model.startswith("gemini-2.5-flash"):
            return ("none", *BASIC)
        if model.startswith(("gemini-2.5-", "gemini-3.1-pro")):
            return BASIC
        if model.startswith("gemini-3-pro"):
            return ("low", "high")
        return ()
    if service == "Groq":
        if "gpt-oss-" in model:
            return BASIC
        if "muse-spark" in model:
            return (*BASIC, "xhigh")
        if "qwen3.8" in model:
            return ("none", "default", *BASIC)
    if service not in ("OpenAI", ""):
        return ()
    if model.startswith("gpt-6"):
        return (
            ("none", *EXTENDED) if model in ("gpt-6.1-terra", "gpt-6-luna", "gpt-6-sol") else EXTENDED
        )
    if model == "gpt-5.6" or model.startswith("gpt-5.6-"):
        return ("none", *EXTENDED)
    if re.match(r"o(?:1|3|4)(?:-|$)", model):
        return () if model.startswith(("o1-mini", "o1-preview")) else BASIC
    if model.startswith("gpt-5"):
        if "-chat" in model:
            return ()
        if "-pro" in model:
            return ("high",) if model.startswith("gpt-5-pro") else ("medium", "high", "xhigh")
        if "codex" in model:
            return (
                (*BASIC, "xhigh")
                if model.startswith(("gpt-5.2", "gpt-5.3", "gpt-5.1-codex-max"))
                else BASIC
            )
        if model.startswith("gpt-5.1"):
            return ("none", *BASIC)
        if model.startswith("gpt-5."):
            return ("none", *BASIC, "xhigh")
        return ("minimal", *BASIC)
    return ()


def choices(url, model, info=None, *, manual=False):
    info = info or {}
    if not model.strip():
        return ()
    if "levels" in info:
        levels = info["levels"]
    else:
        suggested = presets(url, model)
        levels = tuple(dict.fromkeys((*STANDARD, *suggested))) if manual else suggested or STANDARD
    return tuple(v for v in levels if _level(v) and (v != "none" or not info.get("mandatory")))


def capability(profile):
    info = _mapping(profile.get("reasoning_info"))
    if (info.get("model"), info.get("url")) == (profile["model"], profile["url"]):
        return info
    return {}


def effort(profile):
    value = profile.get("reasoning_effort", "")
    if value and _level(value) and profile["model"].strip():
        # Only an explicit capability response constrains a saved setting. A
        # provider's private alias can support controls absent from our presets.
        info = capability(profile)
        if "levels" in info and value not in info["levels"]:
            return ""
        if value == "none" and info.get("mandatory"):
            return ""
        return value
    return ""


def cache_key(profile):
    level = effort(profile)
    if not level:
        return ()
    info = capability(profile)
    key = ("reasoning_effort", level)
    if info.get("budget"):
        return (*key, "budget", profile["max_tokens"])
    if info.get("adaptive"):
        return (*key, "adaptive")
    if not service_for(profile["url"]) and info.get("field") == "reasoning.effort":
        return (*key, "nested")
    return key


def field(profile):
    service = service_for(profile["url"])
    if service == "Claude":
        if effort(profile) == "none":
            return "thinking.type"
        return "thinking.budget_tokens" if capability(profile).get("budget") else "output_config.effort"
    if profile["api"] == "responses" or service == "OpenRouter":
        return "reasoning.effort"
    if service == "DeepSeek" and effort(profile) == "none":
        return "thinking.type"
    if not service and capability(profile).get("field") == "reasoning.effort":
        return "reasoning.effort"
    return "reasoning_effort"


def claude_options(profile):
    level = effort(profile)
    if level == "none":
        return {"thinking": {"type": "disabled"}}
    info = capability(profile)
    if info.get("budget"):
        # Legacy Claude models expose a token budget instead of effort levels.
        share = {"low": 0.25, "medium": 0.5, "high": 0.75}[level]
        limit = profile["max_tokens"]
        if limit <= 1024:
            raise ValueError("Claude 思考预算至少为 1024，请提高最大输出 Token")
        return {"thinking": {"type": "enabled", "budget_tokens": max(1024, int(limit * share))}}
    result = {"output_config": {"effort": level}}
    if info.get("adaptive"):
        result["thinking"] = {"type": "adaptive"}
    return result


def configure(profile, data):
    level = effort(profile)
    service = service_for(profile["url"])
    if service == "OpenAI" and (level or _name(profile["model"]).startswith(("gpt-6", "gpt-5.6"))):
        if level != "none":
            data.pop("temperature", None)
        if profile["api"] != "responses":
            data["max_completion_tokens"] = data.pop("max_tokens")
    if not level:
        return
    if field(profile) == "reasoning.effort":
        data["reasoning"] = {"effort": level}
    elif service == "DeepSeek":
        data["thinking"] = {"type": "disabled" if level == "none" else "enabled"}
        if level != "none":
            data["reasoning_effort"] = level
    else:
        data["reasoning_effort"] = level
        if service == "Groq":
            name = profile["model"].lower()
            if "gpt-oss-" in name:
                data["include_reasoning"] = False
            elif "qwen3.8" in name or "muse-spark" in name:
                data["reasoning_format"] = "hidden"

"""Validate UI drafts at the boundary. Encrypted secrets never go back to the UI."""

from __future__ import annotations

import math
import re
from copy import deepcopy

from ink import config, providers, reasoning, ocr_remote

CHOICES = {
    "source": ("auto", "en", "ja"),
    "ocr_mode": ("fast", "smart", "vision"),
    "target": ("zh-CN", "zh-TW"),
    "direction": ("auto", "h", "v"),
    "sfx": ("smart", "keep", "replace"),
    "repair": ("auto", "fast", "lama"),
    "font": ("自动", "思源黑体", "思源宋体", "霞鹜文楷"),
    "engine": ("ai", "gas", "hybrid"),
    "theme": ("light", "dark"),
    "performance": ("auto", "power", "balanced", "high"),
    "format": ("PNG", "JPEG", "WEBP"),
}
SWITCHES = (
    "recursive",
    "detail",
    "protect_special",
    "context",
    "cache",
    "shorten",
    "verify_alignment",
    "low_latency",
    "clean_cache",
    "gas_wait",
    "pdf_auto",
)
NUMBERS = {
    "budget": (0.0, 99999),
    "depth": (0, 12),
    "page_batch": (1, 3),
    "scale": (50, 200),
    "gap": (0, 80),
    "stroke": (-1, 12),
    "quality": (50, 100),
    "gas_limit": (1, 20000),
}
PROFILE_NUMBERS = {
    "input_price": (0.0, 10000),
    "output_price": (0.0, 10000),
    "batch": (1, 30),
    "concurrency": (1, 5),
    "rpm": (1, 600),
    "retries": (0, 5),
    "timeout": (5, 600),
    "max_tokens": (256, 100000),
    "temp": (-1.0, 2),
}


def current(db):
    opts = deepcopy(config.settings(db))
    opts.update(gpu=False, output="", low_memory=True)
    opts.setdefault("performance", "auto")
    opts.setdefault("low_latency", True)
    for profile in opts["profiles"]:
        profile["use_env"] = False
    if not opts["detail"]:
        opts["ocr_mode"] = "fast"
    if opts["ocr_mode"] == "vision" and not ocr_remote.selected_profile(opts):
        opts.update(ocr_mode="smart", ocr_profile="")
    return opts


def public(opts):
    result = {k: opts[k] for k in (*CHOICES, *NUMBERS, *SWITCHES, "system", "prompt", "active", "gas")}
    result["has_gas"] = bool(opts["gas_secret"])
    vision = ocr_remote.selected_profile(opts)
    result["visionIndex"] = opts["profiles"].index(vision) if vision else -1
    result["new_profile"] = {
        **{k: v for k, v in config.PROFILE.items() if k != "secret"},
        "has_key": False,
        "provider_pinned": False,
        "id": -1,
    }
    result["profiles"] = [
        {
            **{k: p[k] for k in config.PROFILE if k != "secret"},
            "has_key": bool(p["secret"]),
            "imageInput": ocr_remote.allows_images(p),
            "id": i,
            "provider_pinned": p.get(
                "provider_pinned", bool(p["secret"]) or not providers.provider_for(p["url"])
            ),
            "reasoning_info": reasoning.capability(p),
        }
        for i, p in enumerate(opts["profiles"])
    ]
    result["providers"] = {
        name: dict(url=p.url, api=p.api, prefixes=p.prefixes) for name, p in providers.PROVIDERS.items()
    }
    return result


def numbers(data, dest, bounds):
    for k, (low, high) in bounds.items():
        try:
            value = float(data.get(k, dest[k]))
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError
            if type(low) is int and not value.is_integer():
                raise ValueError
            dest[k] = type(low)(value)
        except (ValueError, TypeError):
            raise ValueError(f"请检查 {k}，允许范围 {low} 至 {high}") from None


def secure_value(old, url, text, clear, previous_url):
    if text:
        if not url:
            raise ValueError("请先填写接口地址")
        return config.seal(text, url)
    if clear:
        return ""
    if old and url != previous_url:
        raise ValueError("接口地址已变更，请重新填写密钥或明确清除旧密钥。")
    return old


def clean_info(profile):
    """Only persist the selected model's capability flags, never an unfiltered provider response."""
    raw = reasoning.capability(profile)
    info = {k: True for k in ("mandatory", "adaptive", "budget") if raw.get(k) is True}
    if isinstance(raw.get("image_input"), bool):
        info["image_input"] = raw["image_input"]
    if raw.get("field") in ("reasoning_effort", "reasoning.effort"):
        info["field"] = raw["field"]
    if isinstance(raw.get("levels"), list):
        levels = reasoning.choices(profile["url"], profile["model"], raw)
        info["levels"] = list(dict.fromkeys(levels))
    if info:
        info.update(model=profile["model"], url=profile["url"])
    return info


def efforts(data):
    profile = {
        "url": data.get("url", "").strip().rstrip("/"),
        "model": data.get("model", "").strip(),
        "api": data.get("api", "responses"),
        "reasoning_effort": data.get("reasoning_effort", ""),
        "reasoning_info": data.get("reasoning_info", {}),
    }
    url, model = profile["url"], profile["model"]
    info = clean_info(profile)
    presets = reasoning.presets(url, model)
    allow_manual = bool(model and presets and "levels" not in info)
    level = reasoning.effort(profile)
    manual = data.get("manual", False) or bool(level and allow_manual and level not in presets)
    values = reasoning.choices(url, model, info, manual=manual)
    if not model:
        note = "先选择或填写模型名"
    elif "levels" in info and not values:
        note = "服务商标明此模型没有可选档位"
    elif info.get("budget"):
        note = "按最大输出 Token 的 25%、50%、75% 分配思考预算，最低 1024"
    elif "levels" in info:
        note = "档位由服务商提供"
    elif manual or not presets:
        note = "通用档位，实际支持以服务商为准"
    else:
        note = "本地推荐档位"
    if not level:
        from ink.translate import dialogue_profile

        effective = dialogue_profile(dict(engine=data.get("engine", "ai"), profiles=[profile],
                                          active=0, low_latency=data.get("low_latency", False)))
        chosen = reasoning.effort(effective)
        detail = (f"普通对白使用{reasoning.LABELS.get(chosen, chosen)}，其余请求使用模型默认值"
                  if chosen else "模型默认，不发送推理参数")
    else:
        field = reasoning.field(profile)
        detail = (
            field
            if field == "thinking.budget_tokens"
            else f"{field} = {'disabled' if field == 'thinking.type' else level}"
        )
    return {
        "items": [{"value": v, "title": reasoning.LABELS.get(v, v)} for v in ("", *values)],
        "note": note,
        "detail": detail,
        "allow_manual": allow_manual,
        "manual": manual,
    }


def profile_for(data, previous):
    idx = data.get("id", -1)
    old = previous[idx] if isinstance(idx, int) and 0 <= idx < len(previous) else config.PROFILE
    p = {**config.PROFILE, **old, "use_env": False}
    url = config.validate_url(data.get("url", p["url"]).strip())
    key = config.validate_key(data.get("key", "").strip(), url)
    pinned = bool(data.get("provider_pinned", old.get("provider_pinned", False)))
    if (
        key
        and not pinned
        and (not providers.key_hint(key) or providers.key_hint(key) != providers.provider_for(url))
    ):
        raise ValueError("仅凭前缀无法确定服务商，请先手动选择。")
    for value in (data.get("name", ""), data.get("model", ""), url):
        if (
            (key and (key == value or (len(key) >= 8 and key in value)))
            or providers.key_hint(value)
            or re.search(r"(?:sk-[\w-]{13,}|AIza[\w-]{20,}|gsk_[\w-]{20,})", value)
        ):
            raise ValueError("密钥只能填入密钥栏，请检查配置名称、模型和地址。")
    if key and not providers.provider_for(url) and not data.get("custom_confirmed"):
        raise ValueError("请确认自定义接口地址可以接收这把密钥。")
    p.update(
        url=url,
        name=data.get("name", p["name"]).strip() or "API",
        provider_pinned=pinned,
        api=data.get("api", p["api"]),
        model=data.get("model", p["model"]).strip(),
        free_model=bool(data.get("free_model", p["free_model"])),
        secret=secure_value(old["secret"], url, key, data.get("clear"), old["url"]),
    )
    if p["api"] not in ("responses", "chat", "plain"):
        raise ValueError("请选择接口协议")
    p["reasoning_info"] = clean_info({**p, "reasoning_info": data.get("reasoning_info", {})})
    level = data.get("reasoning_effort", old.get("reasoning_effort", ""))
    p["reasoning_effort"] = reasoning.effort({**p, "reasoning_effort": level})
    if "\n" in p["model"] or "\n" in p["name"] or len(p["model"]) > 200 or len(p["name"]) > 100:
        raise ValueError("请检查模型和配置名称")
    numbers(data, p, PROFILE_NUMBERS)
    return p


def models(db, data):
    profile = profile_for(data, current(db)["profiles"])
    items = providers.list_models(profile)
    chosen = providers.recommend(items, providers.provider_for(profile["url"]), profile["model"])
    capabilities = {}
    for name, flags in getattr(items, "efforts", {}).items():
        selected = {
            **profile,
            "model": name,
            "reasoning_info": {**flags, "model": name, "url": profile["url"]},
        }
        capabilities[name] = clean_info(selected)
    return {"models": list(items), "chosen": chosen, "capabilities": capabilities}


def _ocr_options(opts, data, approved):
    # A saved account can move in the list. Never apply an old grant to a new destination.
    if "detail" in data and "ocr_mode" not in data:
        opts["ocr_mode"] = "smart" if opts["detail"] else "fast"
    opts["detail"] = opts["ocr_mode"] != "fast"
    opts["ocr_profile"] = ""
    if opts["ocr_mode"] != "vision":
        return False
    if data.get("approveVision") is True:
        index = data.get("visionIndex")
        if type(index) is not int or not 0 <= index < len(opts["profiles"]):
            raise ValueError("请先选择支持图片输入的接口配置。")
        p = opts["profiles"][index]
        if not p["model"] or ocr_remote.allows_images(p) is False:
            raise ValueError("请使用支持图片输入的视觉模型。")
        if not config.api_key(p):
            raise ValueError("请先为视觉复核配置有效的密钥。")
        opts["ocr_profile"] = ocr_remote.identity(p)
    elif approved:
        opts["ocr_profile"] = approved
        p = ocr_remote.selected_profile(opts)
        if p is None or ocr_remote.allows_images(p) is False:
            opts.update(ocr_mode="smart", ocr_profile="")
            return True
        # Only the layout screen can intentionally select a different account.
        if data.get("choosingVision") and data.get("visionIndex") != opts["profiles"].index(p):
            raise ValueError("更换视觉复核配置需要重新确认。")
    else:
        raise ValueError("高精度识别需单独确认发送疑难框局部图。")
    if opts["budget"] and not config.pricing_known(p):
        raise ValueError("请先设置视觉复核模型单价或确认免费。")
    return False


def save(db, data):
    opts = current(db)
    approved = opts.get("ocr_profile") if opts["ocr_mode"] == "vision" else ""
    for k, choices in CHOICES.items():
        if k in data:
            if data[k] not in choices:
                raise ValueError("设置选项无效")
            opts[k] = data[k]
    for k in SWITCHES:
        if k in data:
            opts[k] = bool(data[k])
    for k in ("prompt", "system"):
        if k in data:
            opts[k] = data[k].strip()
    numbers(data, opts, NUMBERS)
    if "profiles" in data:
        profiles = [profile_for(p, opts["profiles"]) for p in data["profiles"]]
        active = int(data["active"])
        if not 0 <= active < len(profiles):
            raise ValueError("请至少保留一套接口配置")
        opts.update(profiles=profiles, active=active)
    gas = data.get("gas", opts["gas"]).strip()
    if gas:
        gas = config.validate_url(gas, True)
    token = data.get("gas_key", "").strip()
    if token and (not token.isprintable() or "\n" in token or token in gas):
        raise ValueError("请检查脚本令牌")
    opts["gas_secret"] = secure_value(opts["gas_secret"], gas, token, data.get("clear_gas"), opts["gas"])
    opts["gas"] = gas
    config.check_budget_price(opts)
    revoked = _ocr_options(opts, data, approved)
    db.set("settings", opts)
    result = public(opts)
    if revoked:
        result["visionRevoked"] = True
    return result

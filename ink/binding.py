"""Stable page-local identities kept in the existing block JSON."""

from __future__ import annotations

from .store import fingerprint


def identify(page):
    """Reading order and message content must not participate in identity."""
    scope = fingerprint(page["uid"], page["id"], page.get("frame_index", 0), page["signature"])
    seen = set()
    for b in page["blocks"]:
        key = b.get("block_id")
        if not isinstance(key, str) or not key or key in seen:
            ordinal = 0
            while True:
                key = fingerprint(scope, b["box"], b.get("lines"), ordinal)[:24]
                if key not in seen:
                    break
                ordinal += 1
            b["block_id"] = key
        seen.add(key)
        shape = b.get("balloon")
        if b.get("manual_box"):
            b.pop("bubble_group", None)
        elif shape:
            b["bubble_group"] = shape["group"]
        group = b.get("bubble_group")
        b["bubble_id"] = fingerprint(scope, "bubble", group)[:24] if group else key

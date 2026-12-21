"""Shared one-based queue numbers for the desktop and Android page selectors."""

from __future__ import annotations

import re


def parse_pages(value, total):
    """Parse without expanding overlapping intervals more than once."""
    if not value.strip():
        raise ValueError("请输入要汉化的页码。")
    intervals = []
    for token in re.split(r"[,，、;；\n]", value.strip()):
        m = re.fullmatch(r"\s*(\d{1,9})\s*(?:[-－—–~～至]\s*(\d{1,9})\s*)?", token)
        if not m:
            raise ValueError("页码格式有误。请用逗号分隔，连续页用短横线连接。")
        a, b = int(m[1]), int(m[2] or m[1])
        if not 1 <= a <= total or not 1 <= b <= total:
            raise ValueError(f"页码超出范围，请输入 1 至 {total} 之间的数字。")
        if a > b:
            raise ValueError(f"区间 {a}-{b} 的起始页应小于结束页。")
        intervals.append((a, b))
    result = []
    for a, b in sorted(intervals):
        result.extend(range(max(a, result[-1] + 1 if result else 1), b + 1))
    return result


def format_pages(numbers):
    """Represent any non-contiguous selection in a form that can be edited."""
    runs = []
    for i in sorted(set(numbers)):
        if runs and runs[-1][1] == i - 1:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)

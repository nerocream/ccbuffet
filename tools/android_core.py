"""Reject missing dependencies before an Android build can ship a broken import."""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android"
ADAPTERS = ANDROID / "app/src/main/python"
CORE = (ANDROID / "shared-modules.txt").read_text("utf8").split()


def dependencies(source, modules):
    """Inspect direct, relative, lazy and package imports without executing any project code."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for name in node.names:
                if name.name.startswith("ink."):
                    yield name.name.split(".")[1]
        if not isinstance(node, ast.ImportFrom):
            continue
        name = node.module or ""
        if node.level == 1:
            name = "ink." + name if name else "ink"
        if name.startswith("ink."):
            yield name.split(".")[1]
        elif name == "ink":
            for sym in node.names:
                if sym.name in modules:
                    yield sym.name


def validate(core=CORE):
    if not core or "__init__" not in core or len(set(core)) != len(core):
        raise ValueError("Empty or duplicate shared modules")
    if any(not re.fullmatch(r"[a-z_][a-z0-9_]*", name) for name in core):
        raise ValueError("Invalid Android shared module name")
    mobile = {p.stem for p in (ADAPTERS / "ink").glob("*.py")}
    if mobile.intersection(core):
        raise ValueError("A shared module would overwrite a platform adapter")
    local = {p.stem for p in (ROOT / "ink").glob("*.py")} | mobile
    allowed = set(core) | mobile
    files = [ROOT / "ink" / (name + ".py") for name in core] + sorted(ADAPTERS.rglob("*.py"))
    problems = []
    for file in files:
        for name in set(dependencies(file.read_bytes(), local)) - allowed:
            problems.append(f"{file.relative_to(ROOT)} imports ink.{name}")
    if problems:
        raise ValueError("Missing in android/shared-modules.txt: " + ", ".join(sorted(problems)))
    return len(core)


if __name__ == "__main__":
    print(f"Verified dependency closure of {validate()} shared modules and Android adapters")

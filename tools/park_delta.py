"""Compare the two working copies with the immutable Android migration baseline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    if not path.is_file():
        return None
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def compare(baseline, main, park):
    originals = json.loads((baseline / "baseline.json").read_text("utf8"))
    result = dict(main_only=[], park_only=[], identical_change=[], divergent=[])
    for name, expected in sorted(originals.items()):
        if Path(name).is_absolute() or ".." in Path(name).parts or digest(baseline / name) != expected:
            raise ValueError("Unexpected baseline file: " + name)
        a, b = digest(main / name), digest(park / name)
        if a == b == expected:
            continue
        if a == b:
            kind = "identical_change"
        elif a == expected:
            kind = "park_only"
        elif b == expected:
            kind = "main_only"
        else:
            kind = "divergent"
        result[kind].append(name)
    return {"tracked": len(originals), **result}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Compare original tracked files without writing either tree.")
    cli.add_argument("--main", type=Path, default=ROOT.parent)
    cli.add_argument("--base", type=Path, default=ROOT / ".base")
    args = cli.parse_args()
    if not (args.main / "android/app/build.gradle").is_file():
        cli.error("Pass the original Android migration workspace with --main")
    if not (args.base / "baseline.json").is_file():
        cli.error("Pass the private 0.4.8 merge baseline with --base")
    print(json.dumps(compare(args.base.resolve(), args.main.resolve(), ROOT), indent=2, ensure_ascii=False))

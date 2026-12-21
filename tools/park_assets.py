"""Assemble the five comic plug-ins from upstream without modifying its checkout."""
import hashlib
import json
from pathlib import Path
from tools.park_credits import write_notices
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
UP = ROOT / ".upstream/Hentai-Park"
REV = "9dc14f58b59aaefba697c438058b5c7f803f95a5"
NAMES = ("ehentai", "jm", "nhentai", "wnacg", "pica")
KIT = ROOT / ".tools/park-kit"
ASSETS = KIT / "assets"
JS = ROOT / ".tools/js"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*cmd):
    return subprocess.check_output(["git", "-C", str(UP), *cmd], text=True).strip()


def upstream_files():
    if (UP / ".git").exists():
        if git("rev-parse", "HEAD") != REV or git("status", "--porcelain", "--untracked-files=no"):
            raise RuntimeError("Hentai-Park should be a clean checkout at " + REV)
        return git("-c", "core.quotepath=false", "ls-files").splitlines()
    # The source distribution contains a path- and hash-checked upstream snapshot,
    # not a private working copy or its .git configuration.
    manifest = json.loads((UP.parent / "source-manifest.json").read_text("utf8"))
    if manifest["commit"] != REV:
        raise RuntimeError("Unexpected upstream revision")
    for name, fingerprint in manifest["files"].items():
        path = UP / name
        if not path.resolve().is_relative_to(UP) or sha(path) != fingerprint:
            raise RuntimeError("Modified upstream source: " + name)
    return list(manifest["files"])


def main():
    upstream_files()
    if sha(ROOT / ".tools/native-deps/jna-5.18.1.aar") != "7f053e3ec99e14dd71259c82c1c8a02738d64a13c31226b2acc170f3060951e0":
        sys.exit("JNA checksum mismatch")
    notices = ASSETS / "notices"
    sources = ASSETS / "sources"
    notices.mkdir(parents=True, exist_ok=True)
    sources.mkdir(parents=True, exist_ok=True)
    original = UP / "assets/sources"
    manifest = json.loads((original / "index.json").read_text("utf-8"))
    entries = {item["key"]: item for item in manifest["sources"]}
    manifest["sources"] = [entries[k] for k in NAMES]
    for source in manifest["sources"]:
        assert source["type"] == "comic" and source["file"] == source["key"] + ".js"
        path = original / source["file"]
        shutil.copyfile(path, sources / path.name)
    (sources / "index.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf8")
    assert {p.name for p in sources.iterdir()} == {"index.json"} | {n+".js" for n in NAMES}
    shutil.copyfile(UP / "LICENSE", notices / "Hentai-Park-AGPL-3.0.txt")
    script = JS / "scripts/build-polyfills.mjs"
    script.parent.mkdir(parents=True, exist_ok=True)
    (JS / "apps/source-runner").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(UP / "clients/web/scripts/build-polyfills.mjs", script)
    subprocess.run(["node", str(script), str(ASSETS / "park_polyfills.js")], cwd=JS, check=True)
    parts = ["ccbuffet · Android\n\n适配自 twobirdsfly/Hentai-Park v0.17.2\n"
             "https://github.com/twobirdsfly/Hentai-Park/tree/" + REV + "\n\n"
             "本版保留原作的站点插件与 Rust 运行时。2026-12-17，ccbuffet 适配 Android Discovery.kt、ChapterReader.kt 和 ComicLayouts.kt，接入栏目、章节预读、阅读进度、本地汉化成品和导入操作。"
             "本应用与 Hentai-Park 分别安装，互不共享账号。请参阅随附的 GNU AGPL v3 许可证。\n"
             "JNA 5.18.1 (Apache License 2.0) · https://github.com/java-native-access/jna\n"]
    for package in ("linkedom", "core-js-pure"):
        path = JS / "node_modules" / package
        lic = next(p for p in path.iterdir() if p.name.lower().startswith("license"))
        parts += [package, lic.read_text("utf8")]
    (notices / "Park-组件说明.txt").write_text("\n\n".join(parts), "utf8")
    write_notices(UP, JS, notices / "Park-Licenses.txt")
    summary = {p.relative_to(ASSETS).as_posix(): sha(p) for p in ASSETS.rglob("*") if p.is_file()}
    (KIT / "assets.sha256.json").write_text(json.dumps(summary, indent=2), "utf8")
    print("Pinned upstream and validated", len(NAMES), "comic sources", REV)


if __name__ == "__main__":
    main()

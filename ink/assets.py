from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import httpx

MANIFEST = json.loads(Path(__file__).with_name("assets.json").read_text(encoding="utf-8"))
EMBEDDED = any("offset" in m for m in MANIFEST.values())
FONTS = (
    json.loads(Path(__file__).with_name("fonts.json").read_text(encoding="utf-8")) if EMBEDDED else {}
)


def load_font(path):
    path = Path(path)
    if path.name in FONTS:
        from .compact import font_bytes

        return font_bytes(FONTS[path.name])
    return path.read_bytes()


def export_docs(resources, destination):
    """Include only the packaged documentation. Never bundle the user's workspace."""
    from zipfile import ZIP_DEFLATED, ZipFile

    root = Path(resources)
    files = [root / name for name in ("README.md", "AppsScript.gs", "THIRD_PARTY.md")]
    files += sorted((root / "fonts").glob("*-OFL.txt"))
    files += sorted(p for p in (root / "licenses").rglob("*") if p.is_file())
    with ZipFile(destination, "x", compression=ZIP_DEFLATED) as archive:
        for src in files:
            archive.write(src, src.relative_to(root).as_posix())


def present(path: Path, meta: dict) -> bool:
    if "offset" in meta:
        from .compact import slice_data

        try:
            return len(slice_data(meta)) == meta["bytes"]
        except (OSError, ValueError):
            return False
    return path.is_file() and path.stat().st_size == meta["bytes"]


def verify(path: Path, meta: dict) -> bool:
    if not present(path, meta):
        return False
    if "offset" in meta:
        from .compact import matches

        return matches(meta)
    h = hashlib.sha256() if len(meta["hash"]) == 64 else hashlib.sha1(b"blob %d\0" % meta["bytes"])
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest() == meta["hash"]


def fetch(folder: Path, key: str, progress=print, source=None):
    if EMBEDDED:
        raise RuntimeError("内置资源需通过重新复制完整 EXE 修复")
    meta = MANIFEST[key]
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / key
    if verify(target, meta):
        return
    partial = target.with_suffix(target.suffix + ".part")
    n = meta["bytes"]
    progress("获取模型 %s (%.1f MB)" % (key, n / 1e6))
    if source:
        import shutil

        shutil.copyfile(Path(source) / key, partial)
    else:
        offset = partial.stat().st_size if partial.exists() else 0
        if offset >= n:
            offset = 0
        headers = {"Range": "bytes=%d-" % offset} if offset else {}
        with httpx.stream("GET", meta["url"], headers=headers, follow_redirects=True, timeout=90) as r:
            if r.status_code not in (200, 206):
                raise RuntimeError(f"下载 {key} 失败 (HTTP {r.status_code})")
            with partial.open("ab" if r.status_code == 206 else "wb") as f:
                for chunk in r.iter_bytes(1024 * 512):
                    f.write(chunk)
                    if f.tell() > n:
                        raise RuntimeError("文件长度异常 " + key)
                    if f.tell() // (8 << 20) != (f.tell() - len(chunk)) // (8 << 20):
                        progress(f"{key}  {f.tell() / n:.0%}")
    if not verify(partial, meta):
        raise ValueError("校验失败 " + key)
    os.replace(partial, target)
    progress(key + "  校验通过")


if __name__ == "__main__":
    import concurrent.futures
    import sys

    def download(key):
        try:
            fetch(Path("models"), key)
            return True
        except Exception as e:
            print(key, type(e).__name__, str(e)[:150])
            return False

    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        sys.exit(0 if all(list(pool.map(download, sys.argv[1:] or list(MANIFEST)))) else 1)

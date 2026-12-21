"""Restore the pinned Android build inputs without replacing checkout sources.

Uses only Python 3.11+ standard library modules. The release ZIP is a transport
for the ignored .tools/ files, never a source overlay for the working tree.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = Path(__file__).with_name("android-kit.lock.json")
RELEASES = "https://github.com/nerocream/ccbuffet/releases/download"
CHUNK = 1024 * 1024


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_lock(path: Path = LOCK) -> dict:
    lock = json.loads(path.read_text("utf-8"))
    tag = re.fullmatch(r"v\d+\.\d+\.\d+-(\d+)", lock["tag"])
    if not tag or lock["archive"] != f"ccbuffet-{tag[1]}-source.zip":
        raise ValueError("Expected a versioned ccbuffet release archive")
    if not lock["files"] or not isinstance(lock["size"], int) or lock["size"] <= 0:
        raise ValueError("No Android inputs or invalid archive length")
    for value in [lock["sha256"], *lock["files"].values()]:
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Invalid SHA-256 in Android dependency lock")
    return lock


def targets(root: Path, files: dict[str, str]) -> dict[str, Path]:
    paths = {}
    seen = set()
    for name in files:
        parts = name.split("/")
        if (not name.startswith(("android/kit/", "park-kit/", "native-deps/"))
                or "\\" in name or ":" in name or name.casefold() in seen
                or any(p in {"", ".", ".."} for p in parts)):
            raise ValueError(f"Invalid Android input path: {name}")
        seen.add(name.casefold())
        path = root / ".tools" / name
        if path.resolve() != path or path.is_symlink():
            raise ValueError(f"Linked build input: {name}")
        paths[name] = path
    return paths


def download(lock: dict, dest: Path) -> None:
    url = f"{RELEASES}/{lock['tag']}/{lock['archive']}"
    print(f"Downloading {url} ({lock['size']:,} bytes)", flush=True)
    request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
    with urllib.request.urlopen(request, timeout=60) as response, dest.open("xb") as output:
        if not response.geturl().startswith("https://"):
            raise ValueError("Expected HTTPS release download")
        while chunk := response.read(CHUNK):
            if output.tell() + len(chunk) > lock["size"]:
                raise ValueError("Release archive exceeds the pinned size")
            output.write(chunk)


def stage(archive: Path, lock: dict, names: list[str], folder: Path) -> None:
    if archive.stat().st_size != lock["size"] or digest(archive) != lock["sha256"]:
        raise ValueError(f"Size or SHA-256 mismatch for {lock['archive']}")
    with zipfile.ZipFile(archive) as source:
        if len(source.namelist()) != len(set(source.namelist())):
            raise ValueError("Duplicate release archive entry")
        for name in names:
            member = source.getinfo(".tools/" + name)
            if member.is_dir() or stat.S_ISLNK(member.external_attr >> 16):
                raise ValueError(f"Invalid release archive entry: {name}")
            dest = folder / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with source.open(member) as incoming, dest.open("xb") as output:
                shutil.copyfileobj(incoming, output, CHUNK)
            if digest(dest) != lock["files"][name]:
                raise ValueError(f"Build input SHA-256 mismatch: {name}")


def prepare(root: Path, lock: dict, archive: Path | None = None, check: bool = False) -> int:
    root = root.resolve()
    paths = targets(root, lock["files"])
    missing = []
    for name, dest in paths.items():
        if not dest.exists():
            missing.append(name)
        elif not dest.is_file() or digest(dest) != lock["files"][name]:
            raise ValueError(f"Modified input .tools/{name}. Back it up and move it before restoring.")
    if not missing:
        return 0
    if check:
        raise ValueError(f"Missing {len(missing)} inputs, including .tools/{missing[0]}")

    # Final paths are only populated after the entire requested set is verified.
    cache = root / ".tools"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="prepare-", dir=cache) as tmp:
        folder = Path(tmp)
        if archive is None:
            archive = folder / lock["archive"]
            download(lock, archive)
        stage(archive, lock, missing, folder)
        for name in missing:
            dest = paths[name]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or dest.resolve() != dest:
                raise FileExistsError(f"Build input changed during preparation: {name}")
            (folder / name).rename(dest)
    return len(missing)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--archive", type=Path, help="Use the matching local release source ZIP")
    mode.add_argument("--check", action="store_true", help="Only verify local files, without writing or downloading")
    args = parser.parse_args()
    try:
        lock = read_lock()
        installed = prepare(ROOT, lock, args.archive, args.check)
    except (KeyError, OSError, ValueError, zipfile.BadZipFile) as exc:
        sys.exit(f"Android build inputs: {exc}")
    print(f"Verified {len(lock['files'])} inputs from {lock['tag']}, restored {installed}.")


if __name__ == "__main__":
    main()

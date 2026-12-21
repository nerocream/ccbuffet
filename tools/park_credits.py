"""Build third-party notices from the exact local dependency graph, without machine paths."""
import hashlib
import json
from pathlib import Path
import subprocess


def write_notices(upstream, js, out):
    files = {}
    packages = []

    def component(name, version, licence, folder, extra=None):
        refs = []
        candidates = [f for f in folder.iterdir()
                      if f.name.upper().startswith(("LICENSE", "COPYING", "NOTICE", "COPYRIGHT"))]
        if extra:
            candidates.append(folder / extra)
        for src in sorted(set(candidates)):
            if not src.is_file() or src.stat().st_size > 500_000 or src.is_symlink():
                continue
            body = src.read_bytes()
            if b"\0" in body:
                continue
            text = body.decode("utf8", "replace").replace("\r\n", "\n").strip()
            if not text:
                continue
            code = hashlib.sha256(text.encode()).hexdigest()[:12]
            files[code] = text
            refs.append(code)
        packages.append(f"{name} {version}  ·  {licence or 'see upstream'}" +
                        ("  [" + ", ".join(sorted(set(refs))) + "]" if refs else ""))

    meta = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", "aarch64-linux-android"],
        cwd=upstream))
    crates = {p["id"]: p for p in meta["packages"]}
    nodes = {p["id"]: p for p in meta["resolve"]["nodes"]}
    todo = [p["id"] for p in crates.values() if p["name"] == "park-ffi"]
    seen = set()
    while todo:
        key = todo.pop()
        if key in seen:
            continue
        seen.add(key)
        pkg = crates[key]
        if pkg["source"]:
            component("Rust / " + pkg["name"], pkg["version"], pkg["license"],
                      Path(pkg["manifest_path"]).parent, pkg.get("license_file"))
        for dep in nodes[key]["deps"]:
            if any(k["kind"] is None for k in dep["dep_kinds"]):
                todo.append(dep["pkg"])
    for folder in (js / "node_modules").iterdir():
        if not folder.is_dir() or folder.name.startswith(("@", ".")) or folder.name == "esbuild":
            continue
        pkg = json.loads((folder / "package.json").read_text("utf8"))
        component("npm / " + pkg["name"], pkg["version"], pkg["license"], folder)
    text = ["Hentai-Park · Android 依赖与许可",
            "上游版本和来源见组件说明、Cargo.lock 与 package-lock.json。相同的许可文本按摘要合并。",
            "JNA 5.18.1 · Apache-2.0 · https://github.com/java-native-access/jna",
            "boolbase 1.0.0 · ISC · Felix Boehm · https://github.com/fb55/boolbase",
            "\n".join(sorted(packages))]
    text.extend(f"[{key}]\n{body}" for key, body in sorted(files.items()))
    out.write_text("\n\n".join(text) + "\n", encoding="utf8", newline="\n")
    print("Dependency notices:", len(packages), "packages,", len(files), "unique texts")

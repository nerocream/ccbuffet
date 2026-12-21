"""Explicit library removal. File cleanup is limited to named, validated artifacts."""

from __future__ import annotations

import hashlib
import re
import stat
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from .store import Store, longpath, safe_name

SPACE_CHAIN = """WITH RECURSIVE chain(id) AS (
    SELECT ? UNION SELECT s.id FROM space s JOIN chain ON s.merged=chain.id
) """


@dataclass(frozen=True)
class Page:
    id: int
    pid: int
    uid: str
    pack: str
    rel: str
    seq: int
    source_rel: str | None = None


@dataclass(frozen=True)
class Export:
    page_id: int
    path: str
    digest: str
    saved: int


@dataclass(frozen=True)
class Plan:
    scope: str
    sid: int
    name: str
    pid: int | None
    pages: tuple[Page, ...]
    exports: tuple[Export, ...]
    translations: int

    @property
    def packs(self):
        return len({p.pid for p in self.pages})


@dataclass
class Result:
    pages: int
    caches: int = 0
    outputs: int = 0
    translations: int = 0
    bytes_removed: int = 0
    skipped: int = 0
    problems: list[str] = field(default_factory=list)

    def skip(self, path, reason):
        self.skipped += 1
        if len(self.problems) < 6:
            self.problems.append(f"{path} · {reason}")

    def message(self, scope):
        title = {
            "pages": f"已删除 {self.pages} 页",
            "pack": f"已删除图片包，共 {self.pages} 页",
            "space": f"已删除空间，共 {self.pages} 页",
            "cache": "已清理当前空间缓存",
        }[scope]
        parts = [title, f"图像缓存 {self.caches} 个"]
        if self.translations:
            parts.append(f"翻译缓存 {self.translations} 条")
        if self.outputs:
            parts.append(f"成品 {self.outputs} 个")
        if self.bytes_removed:
            parts.append(f"移除 {self.bytes_removed / 1048576:,.2f} MiB")
        if self.skipped:
            parts.append(f"已保留 {self.skipped} 个无法安全清理的文件")
        return "  ·  ".join(parts)


def prepare(db, sid, scope, *, ids=(), pid=None):
    """Snapshot the exact operation shown in the confirmation dialog."""
    chosen = set(ids)
    if scope not in ("pages", "pack", "space", "cache"):
        raise ValueError("未知的清理范围")
    if (scope == "pages") != bool(chosen) or (scope == "pack") != (pid is not None):
        raise ValueError("请明确选择页面或图片包")
    space = db.space(sid)
    if space["archived"]:
        raise ValueError("请先恢复归档空间")
    pages = tuple(
        Page(*row)
        for row in db.run(
            """SELECT p.id,a.id,a.uid,a.name,p.rel,p.seq,f.source_rel FROM page p JOIN pack a ON a.id=p.pid
               LEFT JOIN page_frame f ON f.page_id=p.id
               WHERE a.sid=? AND (? IS NULL OR a.id=?) ORDER BY a.seq,p.seq""",
            (sid, pid, pid),
        )
        if not chosen or row[0] in chosen
    )
    if (chosen and len(chosen) != len(pages)) or (scope == "pack" and not pages):
        raise ValueError("所选页面或图片包已发生变化，请刷新后重试")
    exports = ()
    translations = 0
    if scope == "cache":
        translations = db.one(
            SPACE_CHAIN + "SELECT count(*) n FROM cache WHERE sid IN (SELECT id FROM chain)", sid
        )["n"]
    else:
        selected = {p.id for p in pages}
        owned = {}
        shared = set()
        for row in db.run(
            """SELECT e.page_id,e.path,e.digest,e.saved FROM page_export e
                   JOIN page p ON p.id=e.page_id JOIN pack a ON a.id=p.pid
                   WHERE a.sid=? ORDER BY e.page_id,e.path""",
            (sid,),
        ):
            if row[0] in selected:
                owned.setdefault(row[1], Export(*row))
            elif row[1].lower().endswith(".pdf"):
                shared.add(row[1])
        exports = tuple(e for name, e in owned.items() if name not in shared)
    return Plan(scope, sid, space["name"], pid, pages, exports, translations)


def _erase_records(db, plan, clear_translations):
    sid = plan.sid
    if plan.scope == "cache":
        db.run(
            """UPDATE page SET clean='', stage=CASE WHEN stage='clean' THEN 'translated' ELSE stage END
               WHERE pid IN (SELECT id FROM pack WHERE sid=?)""",
            (sid,),
        )
        if clear_translations:
            db.run(SPACE_CHAIN + "DELETE FROM cache WHERE sid IN (SELECT id FROM chain)", (sid,))
        return

    db.run("CREATE TEMP TABLE removed(id INTEGER PRIMARY KEY)")
    db.conn.executemany("INSERT INTO removed VALUES(?)", [(p.id,) for p in plan.pages])
    # Keep historical billing and Google quota totals even when SQLite reuses IDs.
    db.run("UPDATE usage SET page=NULL WHERE page IN (SELECT id FROM removed)")
    db.run("DELETE FROM page WHERE id IN (SELECT id FROM removed)")
    for pid in {p.pid for p in plan.pages}:
        remaining = db.rows("SELECT id,seq FROM page WHERE pid=? ORDER BY seq", pid)
        if not remaining:
            db.run("DELETE FROM pack WHERE id=? AND sid=?", (pid, sid))
        else:
            # Page classification and batching rely on contiguous zero-based indices.
            db.conn.executemany(
                "UPDATE page SET seq=? WHERE id=?",
                [(i, r["id"]) for i, r in enumerate(remaining) if i != r["seq"]],
            )
    if plan.scope != "space":
        packs = db.rows("SELECT id,seq FROM pack WHERE sid=? ORDER BY seq", sid)
        db.conn.executemany(
            "UPDATE pack SET seq=? WHERE id=?",
            [(i, r["id"]) for i, r in enumerate(packs, 1) if i != r["seq"]],
        )
        return

    # A merged space may have merged children of its own. All packs were moved
    # to the surviving space by Store.merge, but hidden notes and terms remain.
    db.run("CREATE TEMP TABLE gone AS " + SPACE_CHAIN + "SELECT id FROM chain", (sid,))
    db.run("DELETE FROM pack WHERE sid IN (SELECT id FROM gone)")
    db.run("UPDATE usage SET sid=NULL WHERE sid IN (SELECT id FROM gone)")
    db.run("UPDATE api_attempt SET sid=NULL WHERE sid IN (SELECT id FROM gone)")
    db.run("DELETE FROM cache WHERE sid IN (SELECT id FROM gone)")
    db.run("DELETE FROM term WHERE sid IN (SELECT id FROM gone)")
    db.run("DELETE FROM term_source WHERE sid IN (SELECT id FROM gone)")
    db.run("DELETE FROM term_profile WHERE sid IN (SELECT id FROM gone)")
    db.run("DELETE FROM options WHERE key='last' AND value IN (SELECT CAST(id AS TEXT) FROM gone)")
    db.run("DELETE FROM space WHERE id IN (SELECT id FROM gone)")


def _protected(db, plan, delete_outputs):
    # A generated output may itself have been explicitly imported as a new source.
    # Imported files are regular files under resolved roots. Only look up paths
    # that could match this cleanup, not every image on unrelated storage.
    names = {f"{p.id}-{suffix}.png" for p in plan.pages for suffix in ("mask", "clean")}
    if delete_outputs:
        names.update(Path(entry.path).name.casefold() for entry in plan.exports)

    def relevant(name):
        return "~" in name or Path(name).name.casefold() in names

    paths = {
        Path(root) / name
        for root, name in db.run(
            """SELECT a.root,coalesce(f.source_rel,p.rel) FROM page p
               JOIN pack a ON a.id=p.pid LEFT JOIN page_frame f ON f.page_id=p.id"""
        )
        if relevant(name)
    }
    selected = {p.id for p in plan.pages} if plan.scope != "cache" else set()
    for page_id, path in db.run("SELECT page_id,path FROM page_export"):
        if page_id not in selected and relevant(path):
            paths.add(Path(path))
    return paths


def _regular(path):
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & 0x400
    ):
        raise ValueError("链接或非普通文件")
    return info


def _output_folder(path, page):
    rel = Path(page.rel)
    book = path.suffix.lower() == ".pdf" and page.source_rel
    if book:
        rel = Path(page.source_rel)
    if rel.anchor or ".." in rel.parts or not rel.name:
        raise ValueError("图片相对路径无效")
    folder = path.parents[len(rel.parts) - 1]
    expected = safe_name(page.pack) + "_" + page.uid[:8]
    if (
        folder.name != expected
        or path.parent != folder / rel.parent
        or (not book and path.suffix.lower() not in (".png", ".jpg", ".webp"))
        or not re.fullmatch(
            re.escape(rel.stem) + (r"_(?:选页)?汉化" if book else "") + r"(?: \([0-9]+\))?",
            path.stem,
        )
    ):
        raise ValueError("成品路径与图片包不匹配")
    return folder


def _unlink(path, page, protected, result, export=None):
    """Fail closed on missing ownership evidence and never walk a directory tree."""
    try:
        if not re.fullmatch("[0-9a-f]{32}", page.uid):
            raise ValueError("图片包标识不合法")
        if (
            not path.is_absolute()
            or ".." in path.parts
            or any(":" in part for part in path.parts[1:])
        ):
            raise ValueError("路径无效")
        folder = _output_folder(path, page) if export else None
        path = longpath(path, True)
        try:
            info = _regular(path)
        except FileNotFoundError:
            return
        for parent in path.parents:
            entry = parent.lstat()
            if stat.S_ISLNK(entry.st_mode) or getattr(entry, "st_file_attributes", 0) & 0x400:
                raise ValueError("目录含链接或重解析点")
        if path in protected or path.resolve(strict=True) in protected:
            raise ValueError("仍是导入原图或其他页面的成品")
        if export:
            for marker in (".ccbuffet-output", ".moyi-output"):
                try:
                    _regular(longpath(folder / marker, True))
                    break
                except FileNotFoundError:
                    continue
            else:
                raise ValueError("未找到成品目录标记")
            if export.digest:
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != export.digest:
                        raise ValueError("成品内容已被改动")
            elif info.st_mtime_ns // 1_000_000_000 > export.saved:
                raise ValueError("旧版成品在记录后有修改")
        current = _regular(path)
        if (current.st_ino, current.st_size, current.st_mtime_ns) != (
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
        ):
            raise ValueError("清理期间文件已变更")
        path.unlink()
        result.bytes_removed += info.st_size
        if export:
            result.outputs += 1
        else:
            result.caches += 1
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        result.skip(path, str(exc))


def execute(home, plan, *, delete_outputs=False, clear_translations=False, progress=None):
    if (plan.scope == "cache" and delete_outputs) or (plan.scope != "cache" and clear_translations):
        raise ValueError("清理选项与所选范围不匹配")
    with closing(Store(home, initialize=False)) as db, db.conn:
        db.run("BEGIN IMMEDIATE")
        ids = [p.id for p in plan.pages] if plan.scope == "pages" else []
        if prepare(db, plan.sid, plan.scope, ids=ids, pid=plan.pid) != plan:
            raise ValueError("列表已发生变化，请重新确认删除范围")
        protected_paths = _protected(db, plan, delete_outputs)
        _erase_records(db, plan, clear_translations)

    # No file is touched until SQLite has successfully committed. Individual
    # locked or replaced files are reported, never retried with broader scope.
    result = Result(len(plan.pages), translations=plan.translations if clear_translations else 0)
    protected = set()
    try:
        for path in protected_paths:
            absolute = longpath(path, True)
            protected.add(absolute)
            protected.add(absolute.resolve())
    except (OSError, ValueError, RuntimeError):
        result.skip("文件清理", "无法核实原图位置，本次保留全部文件")
        return result
    outputs = {}
    if delete_outputs:
        for entry in plan.exports:
            outputs.setdefault(entry.page_id, []).append(entry)
    cache = Path(home).absolute() / "cache"
    used_dirs = set()
    for i, page in enumerate(plan.pages, 1):
        previous = result.caches
        for suffix in ("mask", "clean"):
            _unlink(cache / page.uid / f"{page.id}-{suffix}.png", page, protected, result)
        if previous != result.caches:
            used_dirs.add(cache / page.uid)
        for entry in outputs.get(page.id, []):
            _unlink(Path(entry.path), page, protected, result, entry)
        if progress and (i % 25 == 0 or i == result.pages):
            progress(i, result.pages, 0, f"清理文件 · {i} / {result.pages}")
    for folder in used_dirs:
        # Only a verified cache directory we just used, and only when empty.
        try:
            path = longpath(folder, True)
            if path.resolve(strict=True) == path and not path.is_symlink():
                path.rmdir()
        except (OSError, RuntimeError):
            pass
    return result

"""Import one complete Park chapter or share using the normal mobile library.

All paths are generated inside filesDir. An origin and its pack commit in the
same SQLite transaction. The inbox remains independent of workspace deletion.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import struct
import uuid
import zipfile
import zlib
from pathlib import Path

from PIL import Image

from ink.pictures import CACHE_SUFFIXES, EXTENSIONS, FORMATS, MAX_PIXELS, document_pages
from ink.store import natural, safe_name

MAX_PAGES = 2000
MAX_MEMBER = 96 * 1024**2
MAX_TOTAL = 4 * 1024**3
RESERVE = 128 * 1024**2


def _key(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise ValueError("待汉化索引无效")
    return value


def origin_index(db):
    # Resolve against current pack IDs after merge, archive, deletion or row-id reuse.
    if not db.run("SELECT 1 FROM sqlite_master WHERE type='table' AND name='park_origin'").fetchone():
        return []
    return db.rows(
        """SELECT o.work, o.identity, p.sid, p.id pid, p.uid, s.archived, COUNT(*) total,
                  SUM(CASE WHEN g.output!='' THEN 1 ELSE 0 END) ready
           FROM park_origin o JOIN pack p ON o.pid=p.id JOIN space s ON s.id=p.sid
           JOIN page g ON g.pid=p.id WHERE s.merged IS NULL GROUP BY p.id ORDER BY p.seq"""
    )


def _rows(db, work):
    db.run("""CREATE TABLE IF NOT EXISTS park_origin(
      identity TEXT PRIMARY KEY,work TEXT NOT NULL,
      pid INTEGER NOT NULL UNIQUE REFERENCES pack(id) ON DELETE CASCADE)""")
    db.run("CREATE INDEX IF NOT EXISTS park_work ON park_origin(work)")
    db.run("""CREATE TABLE IF NOT EXISTS park_complete(
      pid INTEGER PRIMARY KEY REFERENCES pack(id) ON DELETE CASCADE,
      total INTEGER NOT NULL CHECK(total>0))""")
    return db.rows(
        """SELECT o.identity,p.id pid,p.uid,p.sid,s.archived,p.name,
                  (SELECT count(*) FROM page WHERE pid=p.id) total
           FROM park_origin o JOIN pack p ON o.pid=p.id JOIN space s ON s.id=p.sid
           WHERE o.work=? AND s.merged IS NULL ORDER BY p.seq""",
        work,
    )


def _result(db, rows):
    if not rows:
        raise ValueError("没有找到对应的图片包，请重新导入")
    sid = rows[0]["sid"]
    if any(r["archived"] for r in rows):
        raise ValueError("作品已归档，请先到空间里恢复")
    if any(r["sid"] != sid for r in rows):
        raise ValueError("章节已移至不同空间，请分开处理")
    ids = [p["id"] for r in rows for p in db.rows("SELECT id FROM page WHERE pid=? ORDER BY seq", r["pid"])]
    if not ids:
        raise ValueError("该图片包内没有可用页面")
    pid = rows[0]["pid"] if len(rows) == 1 else 0
    db.set("mobile-space", sid)
    db.set("selection-" + str(sid), {"pid": pid, "page": ids[0]})
    return {"sid": sid, "pid": pid, "uid": rows[0]["uid"], "ids": ids, "packs": [r["pid"] for r in rows],
            "message": f"工作台已就绪 · {len(rows)} 包 · {len(ids)} 页"}


def lookup(db, data):
    rows = _rows(db, _key(data["work"]))
    if "select" not in data:
        return {"origins": rows, "staged": db.rows(
            """SELECT t.identity,t.expected,s.archived FROM park_stage t
               JOIN pack p ON p.id=t.pid JOIN space s ON s.id=p.sid WHERE t.work=?""", data["work"],
        )}
    keys = list(dict.fromkeys(_key(k) for k in data["select"]))
    indexed = {r["identity"]: r for r in rows}
    if any(k not in indexed for k in keys):
        raise ValueError("已导入的章节已变化，请重新选择")
    return _result(db, [indexed[k] for k in keys] if keys else rows)


def work_space(db, work):
    rows = _rows(db, work) + db.rows(
        """SELECT p.sid,s.archived FROM park_stage t JOIN pack p ON p.id=t.pid
           JOIN space s ON s.id=p.sid WHERE t.work=?""", work,
    )
    if any(row["archived"] for row in rows):
        raise ValueError("作品已归档，请先到空间里恢复")
    if len({r["sid"] for r in rows}) > 1:
        raise ValueError("章节已移至不同空间，请分开处理")
    return rows[0]["sid"] if rows else None


def publish(db, work, identity, sid, pid):
    db.run("INSERT INTO park_origin(identity,work,pid) VALUES (?,?,?)", (identity, work, pid))
    # Preserve the published length. A later partial deletion must not make the
    # remaining original pages look like a complete offline copy of a chapter.
    db.run("INSERT INTO park_complete(pid,total) SELECT ?,COUNT(*) FROM page WHERE pid=?", (pid, pid))
    db.run("DELETE FROM park_stage WHERE identity=? AND pid=?", (identity, pid))
    db.run("DELETE FROM park_provisional WHERE sid=?", (sid,))


def _source(base, data, work, identity):
    kind = data["kind"]
    if kind == "work":
        parent = base / "park-pending" / work / identity / "pages"
    elif kind in ("images", "pdf", "cbz"):
        token = str(data.get("token", ""))
        if work != identity or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", token):
            raise ValueError("分享文件索引无效")
        parent = base / "park-inbox" / token
    else:
        raise ValueError("请先选择要导入的作品")
    if not parent.is_dir() or parent.resolve() != parent:
        raise ValueError("暂存文件已丢失，请重新分享或下载")
    files = sorted(parent.iterdir())
    n = int(data["count"])
    if not 1 <= n <= MAX_PAGES or len(files) != n or (kind in ("pdf", "cbz") and n != 1):
        raise ValueError("暂存页数不匹配，请重试")
    for i, f in enumerate(files, 1):
        if f.is_symlink() or not f.is_file() or f.stem != f"{i:06d}":
            raise ValueError("暂存文件不完整，请重试")
        if kind in ("pdf", "cbz"):
            if f.suffix != "." + kind:
                raise ValueError("文档格式不匹配")
        elif f.suffix not in (EXTENSIONS - {".pdf"}) | {".img"}:
            raise ValueError("图片格式不支持")
    return files


def _copy(stream, target, length, control):
    if length <= 0 or length > MAX_TOTAL or length + RESERVE > shutil.disk_usage(target.parent).free:
        raise ValueError("文件为空、过大或手机空间不足")
    with target.open("xb") as dest:
        remaining = length
        while remaining:
            control.check()
            buf = stream.read(min(128 * 1024, remaining))
            if not buf:
                raise ValueError("文件提前结束，请重新获取")
            dest.write(buf)
            remaining -= len(buf)
        if stream.read(1):
            raise ValueError("文件大小异常")


def _check(path, control, left):
    try:
        count = document_pages(path)
        if not 1 <= count <= left:
            raise ValueError("每次最多导入 2000 页")
        if path.suffix == ".pdf":
            return count
        # Decode before committing, one page at a time. A login HTML page,
        # truncated picture or a renamed document cannot become a valid pack.
        with Image.open(path, formats=tuple(FORMATS)) as image:
            for index in range(count):
                control.check()
                if index:
                    image.seek(index)
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("图片超过单页像素限制，请分段后再处理")
                image.load()
        return count
    except (OSError, SyntaxError, EOFError, OverflowError, Image.DecompressionBombError, struct.error) as exc:
        raise ValueError("无法读取第 " + str(path.stem).lstrip("0") + " 项，请检查文件是否损坏") from exc


def copy_page(src, dest, control, remaining, *, remote):
    # Originals are private and immutable. A hard link survives inbox deletion.
    try:
        os.link(src, dest)
    except OSError:
        with src.open("rb") as stream:
            _copy(stream, dest, src.stat().st_size, control)
    try:
        return _check(dest, control, remaining)
    except ValueError:
        if remote:
            # Refetch a damaged image on the next attempt, even with a matching hash.
            (src.parent.parent / (src.stem + ".sha256")).unlink(missing_ok=True)
        raise


def _members(z):
    items = []
    for info in z.infolist():
        name = info.orig_filename.replace("\\", "/")
        parts = name.split("/")
        if (name.startswith("/") or ".." in parts or ":" in name or "\x00" in name or len(name) > 1024
                or stat.S_ISLNK(info.external_attr >> 16)):
            raise ValueError("压缩包含不安全的文件路径")
        if info.is_dir() or any(p.startswith(".") or p == "__MACOSX" for p in parts):
            continue
        suffix = Path(name).suffix.lower()
        if suffix not in (EXTENSIONS - {".pdf"}) | CACHE_SUFFIXES:
            continue
        if info.flag_bits & 1:
            raise ValueError("请先解密压缩包再分享")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError("压缩方式不支持，请改为普通 ZIP")
        if not 1 <= info.file_size <= MAX_MEMBER:
            raise ValueError("压缩包中存在空图片或单张超过 96 MiB 的图片")
        items.append((name, info, suffix if suffix in EXTENSIONS else ".img"))
    if not 1 <= len(items) <= MAX_PAGES or sum(v.file_size for _, v, _ in items) > MAX_TOTAL:
        raise ValueError("压缩包内需有 1 至 2000 张图片，展开后最多 4 GiB")
    return sorted(items, key=lambda item: natural(item[0]))


def _unzip(src, folder, control, signal):
    try:
        with src.open("rb") as stream:
            # Bound memory before ZipFile constructs a ZipInfo for every member.
            end = zipfile._EndRecData(stream)
            if not end or end[zipfile._ECD_ENTRIES_TOTAL] > 5000 or end[zipfile._ECD_SIZE] > 4 * 1024**2:
                raise ValueError("压缩包目录不完整或过大")
        with zipfile.ZipFile(src) as z:
            items = _members(z)
            pages = 0
            for index, (_, info, suffix) in enumerate(items, 1):
                control.check()
                signal(index - 1, len(items), 0, "解包并校验图片")
                output = folder / (f"{index:06d}" + suffix)
                with z.open(info) as stream:
                    _copy(stream, output, info.file_size, control)
                pages += _check(output, control, MAX_PAGES - pages)
                yield output.name
    except (zipfile.BadZipFile, NotImplementedError, zlib.error, UnicodeError, struct.error, EOFError) as exc:
        raise ValueError("压缩包损坏或格式不受支持，请重新分享普通 CBZ 或 ZIP") from exc


def import_book(db, imports, data, control, signal):
    work, identity = _key(data["work"]), _key(data["identity"])
    rows = _rows(db, work)
    control.check()
    for row in rows:
        if row["identity"] == identity:
            return _result(db, [row])
    sid = work_space(db, work)
    files = _source(imports.parent, data, work, identity)
    if data["kind"] == "work" and db.rows("SELECT 1 FROM park_stage WHERE identity=?", identity):
        # The user may resume a stopped translation with “仅导入”. Finish the
        # original pack and preserve its existing translations without a new call.
        from park_stream import Chapter

        chapter = Chapter(db, imports, data, control)
        for index in range(1, len(files) + 1):
            signal(index - 1, len(files), 0, "校验并继续导入")
            chapter.accept(index)
        return lookup(db, {"work": work, "select": [identity]})
    title = safe_name(data["title"])[:54]
    label = safe_name(data.get("chapter") or title)[:54]
    root = imports / uuid.uuid4().hex
    folder = root / label
    folder.mkdir(parents=True)
    committed = False
    try:
        if data["kind"] == "cbz":
            names = list(_unzip(files[0], folder, control, signal))
        else:
            names = []
            pages = 0
            for index, src in enumerate(files):
                control.check()
                signal(index, len(files), 0, "校验并导入工作台")
                dest = folder / (label + ".pdf" if data["kind"] == "pdf" else src.name)
                pages += copy_page(src, dest, control, MAX_PAGES - pages, remote=data["kind"] == "work")
                names.append(dest.name)
        control.check()

        def remember(space_id, pack_id):
            if sid is None:
                db.run("UPDATE space SET name=? WHERE id=?", (title, space_id))
            publish(db, work, identity, space_id, pack_id)
            control.check()

        _, pid = db.import_pack(folder, sid, files=names, after_insert=remember)
        committed = True
        return _result(db, [row for row in _rows(db, work) if row["pid"] == pid])
    finally:
        if not committed:
            shutil.rmtree(root, ignore_errors=True)

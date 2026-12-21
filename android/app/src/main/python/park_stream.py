"""Private, resumable page ingestion for an explicitly confirmed translation.

The source handle stays with the Android downloader. Only the coordinator changes
the library, using immutable local files and a bounded queue of ready notices.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from collections import deque
from pathlib import Path

from ink import removal
from ink.store import page_sources, safe_name
from park_bridge import MAX_MEMBER, MAX_PAGES, _key, _rows, copy_page, lookup, publish, work_space


def _digest(path, control):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while buf := stream.read(128 * 1024):
            control.check()
            digest.update(buf)
    return digest.hexdigest()


def _private_folder(imports, root):
    folder = Path(root)
    if (folder.parent.parent != imports or not re.fullmatch("[a-f0-9]{32}", folder.parent.name)
            or folder.resolve() != folder or folder.is_symlink()):
        raise ValueError("下载目录已变化，请重新导入")
    return folder


class Chapter:
    def __init__(self, db, imports, meta, control):
        self.db, self.control = db, control
        self.work = _key(meta["work"])
        self.identity = _key(meta["identity"])
        self.expected = int(meta["count"])
        if not 1 <= self.expected <= MAX_PAGES:
            raise ValueError("本章无可用页面或超过 2000 页")
        self.title = safe_name(meta["title"])[:54]
        self.source = imports.parent / "park-pending" / self.work / self.identity / "pages"
        self.sid = work_space(db, self.work)
        self.slot = self.received = self.frames = 0
        self.pid = None
        rows = db.rows(
            """SELECT t.*,p.root FROM park_stage t JOIN pack p ON p.id=t.pid
               WHERE t.identity=?""", self.identity,
        )
        if rows:
            row = rows[0]
            if row["work"] != self.work or row["expected"] != self.expected:
                raise ValueError("章节页数已变化，为保护已译内容，请核对后移除暂存条目再导入")
            self.pid, self.received, self.frames = row["pid"], row["received"], row["frames"]
            self.folder = _private_folder(imports, row["root"])
        else:
            self.folder = imports / uuid.uuid4().hex / safe_name(meta.get("chapter") or self.title)[:54]

    def accept(self, index):
        self.control.check()
        if index != self.slot + 1 or index > self.expected:
            raise ValueError("下载顺序异常，已保存进度")
        name = f"{index:06d}.img"
        src, dest = self.source / name, self.folder / name
        if src.resolve() != src or not src.is_file() or not 1 <= src.stat().st_size <= MAX_MEMBER:
            raise ValueError("未找到有效的已下载页")
        stamp = src.parent.parent / f"{index:06d}.sha256"
        if not stamp.is_file() or stamp.is_symlink() or stamp.stat().st_size != 64:
            raise ValueError("缺少下载校验信息，请重试")
        digest = stamp.read_text("ascii")
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("下载校验信息无效，请重试")
        db = self.db
        if index <= self.received:
            row = db.one("SELECT * FROM park_piece WHERE identity=? AND slot=?", self.identity, index)
            if digest != row["digest"]:
                raise ValueError("原页已变化，为保护已译内容，请核对后移除暂存条目再导入")
            # The downloader has just verified src. Restore a missing app-private
            # copy only when it matches the exact binding of the paid page.
            if dest.is_symlink():
                raise ValueError("已保存文件路径无效")
            if not dest.is_file() or (not dest.samefile(src) and _digest(dest, self.control) != digest):
                dest.unlink(missing_ok=True)
                copy_page(src, dest, self.control, row["frames"], remote=True)
            pages = db.rows(
                "SELECT id FROM page WHERE pid=? AND seq>=? AND seq<? ORDER BY seq",
                self.pid, row["first_seq"], row["first_seq"] + row["frames"],
            )
            if len(pages) != row["frames"]:
                raise ValueError("暂存页已变化，请重新导入")
            self.slot = index
            return [page["id"] for page in pages]

        if not self.pid:
            self.folder.mkdir(parents=True)
        else:
            # A crash can leave a link for the next uncommitted slot.
            dest.unlink(missing_ok=True)
        committed = False
        try:
            frames = copy_page(src, dest, self.control, MAX_PAGES - self.frames, remote=True)
            if self.frames + frames + self.expected - index > MAX_PAGES:
                raise ValueError("每章最多导入 2000 页")
            self.control.check()

            def remember(sid, pid):
                if self.sid is None:
                    db.run("UPDATE space SET name=? WHERE id=?", (self.title, sid))
                    db.run("INSERT INTO park_provisional(sid) VALUES (?)", (sid,))
                db.run(
                    """INSERT INTO park_stage(identity,work,pid,expected,received,frames)
                       VALUES (?,?,?,?,0,0)""", (self.identity, self.work, pid, self.expected),
                )
                self._advance(sid, pid, index, digest, frames)

            if not self.pid:
                self.sid, self.pid = db.import_pack(self.folder, self.sid, files=[name], after_insert=remember)
                committed = True
                ids = [p["id"] for p in db.rows("SELECT id FROM page WHERE pid=? ORDER BY seq", self.pid)]
            else:
                entries = list(page_sources(self.folder, [name]))
                if len(entries) != frames:
                    raise ValueError("页面帧数已变化，请重试")
                with db.conn:
                    ids = db.insert_pages(self.pid, entries, self.frames)
                    self._advance(self.sid, self.pid, index, digest, frames)
                committed = True
            self.frames += frames
            self.slot = self.received = index
            return ids
        finally:
            if not committed:
                dest.unlink(missing_ok=True)
                if not self.pid:
                    shutil.rmtree(self.folder.parent, ignore_errors=True)

    def _advance(self, sid, pid, slot, digest, frames):
        self.db.run(
            "INSERT INTO park_piece(identity,slot,digest,first_seq,frames) VALUES(?,?,?,?,?)",
            (self.identity, slot, digest, self.frames, frames),
        )
        self.db.run("UPDATE park_stage SET received=?,frames=? WHERE pid=?", (slot, self.frames + frames, pid))
        if slot == self.expected:
            publish(self.db, self.work, self.identity, sid, pid)
        self.control.check()


class PageFeed:
    def __init__(self, db, imports, data, control, listener):
        self.db, self.imports, self.control, self.listener = db, imports, control, listener
        self.work, self.title = _key(data["work"]), data["title"]
        self.keys = list(dict.fromkeys(_key(k) for k in data["select"]))
        if not self.keys:
            raise ValueError("请先选择章节")
        work_space(db, self.work)
        self.known = {r["identity"]: r for r in _rows(db, self.work)}
        self.order, self.ready = deque(self.keys), deque()
        self.total = 0
        self.chapter = None
        self.sizes = {}

    @property
    def done(self):
        return not self.order and not self.ready

    def pull(self, wait):
        while not self.ready:
            self.control.check()
            if not self.order:
                return None
            identity = self.order[0]
            if identity in self.known:
                row = self.known[identity]
                ids = self.db.rows("SELECT id FROM page WHERE pid=? ORDER BY seq", row["pid"])
                self.ready.extend(p["id"] for p in ids)
                self.total += len(ids)
                self.order.popleft()
                continue
            raw = str(self.listener.nextPage(wait))
            if raw == "end":
                raise ValueError("下载提前结束，已保留进度")
            if not raw:
                if wait:
                    continue
                return None
            event = json.loads(raw)
            if event["identity"] != identity:
                raise ValueError("选择范围已变化，请重新选择章节")
            if self.chapter is None:
                self.chapter = Chapter(self.db, self.imports, dict(event, title=self.title, work=self.work), self.control)
                self.total += self.chapter.expected
            chapter = self.chapter
            if event["count"] != chapter.expected:
                raise ValueError("下载页数已变化，请重试")
            ids = chapter.accept(event["index"])
            self.ready.extend(ids)
            self.total += len(ids) - 1
            self.sizes[chapter.pid] = chapter.frames + chapter.expected - chapter.received
            if chapter.slot == chapter.expected:
                self.order.popleft()
                self.chapter = None
        return self.ready.popleft()

    def finish(self):
        # If the provider is unavailable, still finish the explicitly requested
        # import. Do not make more paid requests or run a second translation job.
        while not self.done:
            self.pull(wait=True)
        target = lookup(self.db, {"work": self.work, "select": self.keys})
        sid = target["sid"]
        uids = {r["id"]: r["uid"] for r in self.db.packs(sid)}
        chosen = set(target["packs"])
        self.db.set("mobile-range-" + str(sid), {
            str(p["id"]): uids[p["pid"]] for p in self.db.pages(sid) if p["pid"] in chosen
        })
        return target


def discard(db, imports, work):
    """Drop only unpublished chapters when the user removes their inbox entry."""
    work = _key(work)
    rows = db.rows(
        """SELECT p.sid,p.id,p.root FROM park_stage t JOIN pack p ON p.id=t.pid
           WHERE t.work=?""", work,
    )
    for row in rows:
        sid = row["sid"]
        folder = _private_folder(imports, row["root"])
        only = (db.rows("SELECT 1 FROM park_provisional WHERE sid=?", sid)
                and not db.rows("SELECT 1 FROM pack WHERE sid=? AND id!=?", sid, row["id"]))
        plan = removal.prepare(db, sid, "space") if only else removal.prepare(db, sid, "pack", pid=row["id"])
        removal.execute(db.home, plan, delete_outputs=True)
        # Never recurse into a directory supplied by the site. Only remove our
        # generated page links within the verified private UUID directory.
        for path in folder.glob("*.img"):
            if re.fullmatch(r"\d{6}\.img", path.name) and not path.is_symlink():
                path.unlink(missing_ok=True)
        try:
            folder.rmdir()
            folder.parent.rmdir()
        except OSError:
            pass
    return {}

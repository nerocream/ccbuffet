"""SQLite workspace. One connection per thread. Files and original paths are immutable."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path

from .pictures import EXTENSIONS as EXTENSIONS
from .pictures import document_pages, is_pdf, is_picture, longpath

STATES = {
    "new": "待处理",
    "ocr": "已识别",
    "translated": "待嵌字",
    "clean": "已擦字",
    "done": "已完成",
    "review": "待检查",
    "error": "出错",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS space(
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, notes TEXT DEFAULT '', archived INTEGER DEFAULT 0,
 created INTEGER DEFAULT (unixepoch()), merged INTEGER REFERENCES space(id));
CREATE TABLE IF NOT EXISTS pack(
 id INTEGER PRIMARY KEY, sid INTEGER NOT NULL REFERENCES space(id), name TEXT NOT NULL,
 root TEXT NOT NULL, seq INTEGER NOT NULL, uid TEXT UNIQUE NOT NULL);
CREATE TABLE IF NOT EXISTS page(
 id INTEGER PRIMARY KEY, pid INTEGER NOT NULL REFERENCES pack(id), rel TEXT NOT NULL, seq INTEGER NOT NULL,
 stage TEXT DEFAULT 'new', error TEXT DEFAULT '', blocks TEXT DEFAULT '[]', flags TEXT DEFAULT '[]',
 signature TEXT DEFAULT '', summary TEXT DEFAULT '', output TEXT DEFAULT '', clean TEXT DEFAULT '',
 size TEXT DEFAULT '[]', scan TEXT DEFAULT '', model TEXT DEFAULT '', updated INTEGER DEFAULT (unixepoch()),
 UNIQUE(pid,rel));
CREATE INDEX IF NOT EXISTS ind_pack ON pack(sid,seq);
CREATE TABLE IF NOT EXISTS pack_reading(
 pid INTEGER PRIMARY KEY REFERENCES pack(id) ON DELETE CASCADE,
 direction TEXT NOT NULL CHECK(direction IN ('ltr','rtl')));
CREATE INDEX IF NOT EXISTS ind_page ON page(pid,seq);
CREATE TABLE IF NOT EXISTS park_stage(
 identity TEXT PRIMARY KEY,work TEXT NOT NULL,pid INTEGER NOT NULL UNIQUE REFERENCES pack(id) ON DELETE CASCADE,
 expected INTEGER NOT NULL,received INTEGER NOT NULL,frames INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS park_provisional(
 sid INTEGER PRIMARY KEY REFERENCES space(id) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS park_piece(
 identity TEXT NOT NULL REFERENCES park_stage(identity) ON DELETE CASCADE,
 slot INTEGER NOT NULL, digest TEXT NOT NULL, first_seq INTEGER NOT NULL, frames INTEGER NOT NULL,
 PRIMARY KEY(identity,slot));
CREATE TABLE IF NOT EXISTS page_frame(
 page_id INTEGER PRIMARY KEY REFERENCES page(id) ON DELETE CASCADE,
 source_rel TEXT NOT NULL, frame_index INTEGER NOT NULL, frame_count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS page_export(
 page_id INTEGER NOT NULL REFERENCES page(id) ON DELETE CASCADE,
 path TEXT NOT NULL, digest TEXT NOT NULL, saved INTEGER NOT NULL DEFAULT (unixepoch()),
 PRIMARY KEY(page_id,path));
CREATE TABLE IF NOT EXISTS approved_output(
 page_id INTEGER NOT NULL REFERENCES page(id) ON DELETE CASCADE, path TEXT NOT NULL,
 digest TEXT NOT NULL, PRIMARY KEY(page_id,path));
CREATE TABLE IF NOT EXISTS book_manifest(path TEXT PRIMARY KEY, digest TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS forget_book AFTER DELETE ON page_export
BEGIN
 DELETE FROM book_manifest WHERE path=OLD.path;
END;
CREATE TABLE IF NOT EXISTS page_policy(
 page_id INTEGER PRIMARY KEY REFERENCES page(id) ON DELETE CASCADE,
 mode TEXT NOT NULL DEFAULT 'auto', role TEXT NOT NULL DEFAULT '',
 preserve INTEGER NOT NULL DEFAULT 0, why TEXT NOT NULL DEFAULT '', edited INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS page_revision(
 page_id INTEGER PRIMARY KEY REFERENCES page(id) ON DELETE CASCADE,
 profile TEXT NOT NULL DEFAULT '', previous TEXT, pending TEXT);
CREATE TABLE IF NOT EXISTS term(
 sid INTEGER NOT NULL REFERENCES space(id), src TEXT NOT NULL, dst TEXT NOT NULL, detail TEXT DEFAULT '',
 manual INTEGER DEFAULT 0, PRIMARY KEY(sid,src));
CREATE TABLE IF NOT EXISTS term_profile(
 sid INTEGER NOT NULL,src TEXT NOT NULL,profile TEXT NOT NULL, PRIMARY KEY(sid,src));
CREATE TABLE IF NOT EXISTS term_source(
 sid INTEGER NOT NULL,src TEXT NOT NULL,dst TEXT NOT NULL,detail TEXT DEFAULT '',
 page_id INTEGER NOT NULL DEFAULT 0,block TEXT NOT NULL,position INTEGER NOT NULL,
 hits INTEGER NOT NULL,proof TEXT NOT NULL, PRIMARY KEY(sid,src,dst,page_id,block));
CREATE INDEX IF NOT EXISTS source_page ON term_source(page_id);
CREATE TRIGGER IF NOT EXISTS remove_page_sources AFTER DELETE ON page
BEGIN
 DELETE FROM term WHERE manual=0 AND (sid,src,dst) IN
   (SELECT sid,src,dst FROM term_source WHERE page_id=OLD.id)
   AND NOT EXISTS(SELECT 1 FROM term_source s WHERE s.sid=term.sid AND s.src=term.src AND s.dst=term.dst AND s.page_id!=OLD.id);
 DELETE FROM term_source WHERE page_id=OLD.id;
END;
CREATE TABLE IF NOT EXISTS cache(
 sid INTEGER REFERENCES space(id), tag TEXT, value TEXT NOT NULL, PRIMARY KEY(sid,tag));
CREATE TABLE IF NOT EXISTS usage(
 id INTEGER PRIMARY KEY, sid INTEGER, page INTEGER, engine TEXT, model TEXT,
 calls INTEGER DEFAULT 0, chars INTEGER DEFAULT 0, tin INTEGER DEFAULT 0, tout INTEGER DEFAULT 0,
 cost REAL DEFAULT 0, saved INTEGER DEFAULT 0, stamp INTEGER DEFAULT (unixepoch()));
CREATE TABLE IF NOT EXISTS api_attempt(
 id INTEGER PRIMARY KEY, sid INTEGER, task TEXT NOT NULL, model TEXT NOT NULL,
 digest TEXT NOT NULL, settings TEXT NOT NULL, state TEXT NOT NULL, stamp INTEGER DEFAULT (unixepoch()),
 status INTEGER, request_id TEXT DEFAULT '', finish TEXT DEFAULT '', elapsed INTEGER,
 waiting INTEGER, tin INTEGER, tout INTEGER, reasoning INTEGER, visible INTEGER,
 resolved INTEGER, cost REAL);
CREATE INDEX IF NOT EXISTS api_state ON api_attempt(state,sid);
CREATE TABLE IF NOT EXISTS api_part(
 attempt INTEGER NOT NULL REFERENCES api_attempt(id) ON DELETE CASCADE,
 part INTEGER NOT NULL, page INTEGER REFERENCES page(id) ON DELETE CASCADE,
 binding TEXT NOT NULL, position INTEGER NOT NULL, result TEXT, PRIMARY KEY(attempt,part));
CREATE INDEX IF NOT EXISTS api_page ON api_part(page,binding);
CREATE TABLE IF NOT EXISTS options(key TEXT PRIMARY KEY, value TEXT);
"""


def js(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def snapshot(page):
    """Freeze the editable page before touching its blocks. Never include API settings."""
    keys = (
        "stage",
        "blocks",
        "flags",
        "signature",
        "summary",
        "output",
        "size",
        "scan",
        "model",
        "edited",
        "role",
        "preserve",
        "why",
        "mode",
        "updated",
        "translation_profile",
    )
    return js({k: page[k] for k in keys})


def fingerprint(*items):
    return hashlib.sha256(js(items).encode()).hexdigest()


def natural(path):
    return [
        int(v) if i % 2 else v.casefold() for i, v in enumerate(re.split(r"([0-9]+)", str(path)))
    ]


def safe_name(s):
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s).strip(". ")[:80] or "未命名"


def page_sources(folder, files):
    """Each document has one immutable source and independent page outputs."""
    taken = {Path(f).as_posix().casefold() for f in files}
    for name in files:
        src = Path(name)
        count = document_pages(folder / src)
        if count <= 1 and not is_pdf(folder / src):
            yield src.as_posix(), None
            continue
        for index in range(count):
            stem = f"{src.stem} [页 {index + 1:04}]"
            display = src.with_name(stem + src.suffix).as_posix()
            j = 1
            while display.casefold() in taken:
                j += 1
                display = src.with_name(f"{stem} ({j}){src.suffix}").as_posix()
            taken.add(display.casefold())
            yield display, (src.as_posix(), index, count)


def discover(folder, recursive=True):
    folder = longpath(folder, True).resolve(strict=True)
    if not folder.is_dir():
        raise ValueError("请选择图片文件夹")
    files = []
    folder = longpath(folder)
    for root, dirs, names in os.walk(folder):
        if (
            ".ccbuffet-output" in names
            or ".moyi-output" in names
            or "library.sqlite3" in names
            and "cache" in dirs
        ):
            dirs.clear()
            continue
        dirs[:] = (
            [
                d
                for d in dirs
                if not d.startswith(".")
                and not (Path(root) / d).is_symlink()
                and not (
                    (Path(root) / d).stat().st_file_attributes & 0x400 if os.name == "nt" else False
                )
            ]
            if recursive
            else []
        )
        files += [
            (Path(root) / n).relative_to(folder).as_posix()
            for n in names
            if not (Path(root) / n).is_symlink() and is_picture(Path(root) / n)
        ]
    if not files:
        raise ValueError(f"{folder.name} 中没有支持的图片。IMG 等缓存文件需含可识别的图片数据。")
    return sorted(files, key=natural)


class Store:
    def __init__(self, home, *, initialize=True):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.home / "library.sqlite3", timeout=20)
        self.conn.row_factory = sqlite3.Row
        self.run = self.conn.execute
        self.run("PRAGMA foreign_keys=ON")
        if initialize:
            self.run("PRAGMA journal_mode=WAL")
            upgrade_exports = (
                self.run(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='page_export'"
                ).fetchone()
                is None
            )
            self.conn.executescript(SCHEMA)
            # Older versions retained only the last known output. Never infer
            # ownership of numbered siblings by scanning the export directory.
            if upgrade_exports:
                with self.conn:
                    self.run(
                        """INSERT OR IGNORE INTO page_export(page_id,path,digest,saved)
                           SELECT id,output,'',updated FROM page WHERE output!=''"""
                    )

    def close(self):
        self.conn.close()

    def record_export(self, page_id, path, digest):
        with self.conn:
            self.run("DELETE FROM approved_output WHERE page_id=? AND path=?", (page_id, str(path)))
            self.run(
                "INSERT OR REPLACE INTO page_export(page_id,path,digest) VALUES(?,?,?)",
                (page_id, str(path), digest),
            )

    def rows(self, q, *v):
        return [dict(r) for r in self.run(q, v)]

    def one(self, q, *v):
        r = self.run(q, v).fetchone()
        if r is None:
            raise LookupError("未找到该记录")
        return dict(r)

    def setting(self, k, default=None):
        r = self.run("SELECT value FROM options WHERE key=?", (k,)).fetchone()
        return json.loads(r[0]) if r else default

    def set(self, k, v):
        with self.conn:
            self.run("REPLACE INTO options VALUES(?,?)", (k, js(v)))

    def spaces(self, archived=False):
        return self.rows(
            """SELECT s.*,COUNT(p.id) total,COUNT(DISTINCT a.id) packs,
            coalesce(sum(p.stage IN ('done','review')),0) done FROM space s
            LEFT JOIN pack a ON a.sid=s.id LEFT JOIN page p ON p.pid=a.id
            WHERE s.merged IS NULL AND s.archived=?
            AND (a.id IS NULL OR a.id NOT IN (SELECT pid FROM park_stage))
            GROUP BY s.id ORDER BY s.id DESC""",
            int(archived),
        )

    def space(self, sid):
        return self.one("SELECT * FROM space WHERE id=? AND merged IS NULL", sid)

    def import_pack(self, folder, sid=None, recursive=True, files=None, *, after_insert=None):
        folder = longpath(folder).resolve()
        if files is None and folder.is_file():
            if not is_picture(folder):
                raise ValueError(f"{folder.name} 不是支持的图片")
            files, folder = [folder.name], folder.parent
        files = list(files) if files is not None else discover(folder, recursive)
        if not files or any(Path(f).anchor or ".." in Path(f).parts for f in files):
            raise ValueError("图片列表无效")
        entries = list(page_sources(folder, files))
        name = (
            Path(files[0]).stem
            if len(files) == 1 and is_pdf(folder / files[0])
            else folder.name or "漫画"
        )
        with self.conn:
            if sid is None:
                sid = self.run("INSERT INTO space(name) VALUES(?)", (name,)).lastrowid
            else:
                self.space(sid)
            seq = self.one("SELECT coalesce(max(seq),0)+1 n FROM pack WHERE sid=?", sid)["n"]
            pid = self.run(
                "INSERT INTO pack(sid,name,root,seq,uid) VALUES(?,?,?,?,?)",
                (sid, name, str(folder), seq, uuid.uuid4().hex),
            ).lastrowid
            self.insert_pages(pid, entries)
            if after_insert is not None:
                after_insert(sid, pid)
        return sid, pid

    def insert_pages(self, pid, entries, start=0):
        """Insert already validated sources inside the caller's pack transaction."""
        ids = []
        for i, (display, frame) in enumerate(entries, start):
            page_id = self.run(
                "INSERT INTO page(pid,rel,seq) VALUES(?,?,?)", (pid, display, i)
            ).lastrowid
            if frame is not None:
                self.run("INSERT INTO page_frame VALUES(?,?,?,?)", (page_id, *frame))
            ids.append(page_id)
        return ids

    def packs(self, sid):
        return self.rows(
            """SELECT a.*,COUNT(p.id) total FROM pack a JOIN page p ON p.pid=a.id
                           WHERE sid=? AND a.id NOT IN (SELECT pid FROM park_stage)
                           GROUP BY a.id ORDER BY a.seq""",
            sid,
        )

    def reading(self, pid):
        value = self.run("SELECT direction FROM pack_reading WHERE pid=?", (pid,)).fetchone()
        return value[0] if value else "auto"

    def set_reading(self, pid, direction):
        if direction not in ("auto", "ltr", "rtl"):
            raise ValueError("无效的阅读方向")
        with self.conn:
            if direction == "auto":
                self.run("DELETE FROM pack_reading WHERE pid=?", (pid,))
            else:
                self.run("INSERT OR REPLACE INTO pack_reading VALUES(?,?)", (pid, direction))

    def relocate(self, pid, directory):
        folder = longpath(directory).resolve(strict=True)
        files = self.rows(
            """SELECT coalesce(f.source_rel,p.rel) rel, coalesce(f.frame_count,1) frames
               FROM page p LEFT JOIN page_frame f ON p.id=f.page_id WHERE p.pid=?
               GROUP BY coalesce(f.source_rel,p.rel), f.frame_count""",
            pid,
        )
        for f in files:
            path = longpath(folder / f["rel"])
            if not path.is_file() or not longpath(path, True).resolve().is_relative_to(
                longpath(folder, True).resolve()
            ):
                raise ValueError("新位置缺少对应文件或目标在目录外：" + f["rel"])
            if document_pages(path) != f["frames"]:
                raise ValueError("新位置的 PDF / TIFF 页数与原文件不一致：" + f["rel"])
        with self.conn:
            self.run("UPDATE pack SET root=? WHERE id=?", (str(folder), pid))

    def pages(self, sid, pid=None):
        q = """SELECT p.id,p.rel,p.pid,p.stage,p.error,p.output,p.flags,p.updated,p.size,a.name,a.root,a.sid,
            coalesce(approved.digest,exp.digest,'') output_digest,
            a.seq pack_no,p.seq,f.source_rel,coalesce(f.frame_index,0) frame_index,
            coalesce(pol.mode,'auto') mode,coalesce(pol.role,'') role,coalesce(pol.preserve,0) preserve,
            coalesce(pol.why,'') why,
            coalesce(f.frame_count,1) frame_count FROM page p JOIN pack a ON a.id=p.pid
            LEFT JOIN page_export exp ON exp.page_id=p.id AND exp.path=p.output
            LEFT JOIN approved_output approved ON approved.page_id=p.id AND approved.path=p.output
            LEFT JOIN page_policy pol ON pol.page_id=p.id
            LEFT JOIN page_frame f ON p.id=f.page_id WHERE a.sid=?
            AND a.id NOT IN (SELECT pid FROM park_stage)"""
        args = [sid]
        if pid:
            q += " AND a.id=?"
            args.append(pid)
        return self.rows(q + " ORDER BY a.seq,p.seq", *args)

    def page(self, page_id):
        row = self.one(
            """SELECT p.*,a.name,a.root,a.sid,a.uid,a.seq pack_no,f.source_rel,
               coalesce(approved.digest,exp.digest,'') output_digest,
               coalesce(r.profile,'') translation_profile, r.previous IS NOT NULL has_previous,
               r.pending IS NOT NULL has_pending,
               coalesce(pol.mode,'auto') mode,coalesce(pol.role,'') role,coalesce(pol.preserve,0) preserve,
               coalesce(pol.why,'') why,coalesce(pol.edited,0) edited,
               coalesce(f.frame_index,0) frame_index,coalesce(f.frame_count,1) frame_count
               FROM page p JOIN pack a ON a.id=p.pid
               LEFT JOIN page_export exp ON exp.page_id=p.id AND exp.path=p.output
               LEFT JOIN approved_output approved ON approved.page_id=p.id AND approved.path=p.output
               LEFT JOIN page_revision r ON r.page_id=p.id
               LEFT JOIN page_policy pol ON pol.page_id=p.id
               LEFT JOIN page_frame f ON p.id=f.page_id WHERE p.id=?""",
            page_id,
        )
        for k in ("blocks", "flags", "size"):
            row[k] = json.loads(row[k])
        return row

    def set_mode(self, page_id, mode):
        if mode not in ("auto", "keep", "body"):
            raise ValueError("页面模式无效")
        with self.conn:
            self.run(
                """INSERT INTO page_policy(page_id,mode) VALUES(?,?) ON CONFLICT(page_id)
                     DO UPDATE SET mode=excluded.mode,role='',why='',preserve=0""",
                (page_id, mode),
            )
            self.run(
                """UPDATE page SET stage=CASE WHEN signature='' OR scan='bypass' THEN 'new'
                     ELSE 'ocr' END, clean='',output='',flags='[]',error='',updated=unixepoch()
                     WHERE id=?""",
                (page_id,),
            )

    def previous(self, page):
        row = self.run(
            "SELECT previous FROM page_revision WHERE page_id=?", (page["id"],)
        ).fetchone()
        if not row or not row[0]:
            return None
        old = json.loads(row[0])
        if old["signature"] and old["signature"] == page["signature"]:
            return old
        return None

    def swap_previous(self, page, old, *, use_output):
        """Change the active edition without rewriting files or spending API credit."""
        pid = page["id"]
        with self.conn:
            self.run("BEGIN IMMEDIATE")
            current = self.page(pid)
            if snapshot(page) != snapshot(current) or not old or old != self.previous(current):
                raise ValueError("页面已更新，请重新打开对比窗口。")
            if current["mode"] != old["mode"]:
                raise ValueError("页面处理方式已改变，请先恢复原处理方式。")
            output = old["output"] if use_output else ""
            stage = old["stage"] if output else "ocr"
            self.run(
                """UPDATE page SET stage=?,blocks=?,flags=?,summary=?,output=?,clean='',size=?,scan=?,
                   model=?,error='',updated=unixepoch() WHERE id=?""",
                (
                    stage,
                    js(old["blocks"]),
                    js(old["flags"]),
                    old["summary"],
                    output,
                    js(old["size"]),
                    old["scan"],
                    old["model"],
                    pid,
                ),
            )
            self.run("INSERT OR IGNORE INTO page_policy(page_id) VALUES(?)", (pid,))
            self.run(
                "UPDATE page_policy SET role=?,preserve=?,why=?,edited=? WHERE page_id=?",
                (old["role"], old["preserve"], old["why"], old["edited"], pid),
            )
            self.run(
                "UPDATE page_revision SET profile=?,previous=?,pending=NULL WHERE page_id=?",
                (old["translation_profile"], snapshot(current), pid),
            )
            self._prune_sources(pid, old["blocks"])
            self.run("UPDATE api_part SET result=NULL WHERE page=?", (pid,))

    def update(
        self,
        page_id,
        *,
        decision=None,
        edited=None,
        baseline=None,
        translation_profile=None,
        reset_revision=False,
        **fields,
    ):
        allowed = "stage error blocks flags signature summary output clean size scan model".split()
        if not set(fields).issubset(allowed):
            raise ValueError("字段无效")
        with self.conn:
            if reset_revision:
                self.run("DELETE FROM page_revision WHERE page_id=?", (page_id,))
            if baseline is not None:
                self.run(
                    """INSERT INTO page_revision(page_id,pending) VALUES(?,?)
                       ON CONFLICT(page_id) DO UPDATE SET pending=excluded.pending""",
                    (page_id, baseline),
                )
            if translation_profile is not None:
                # Only a committed translation advances history. Retain the same
                # baseline through cancellation, retries and later checkpoints.
                self.run(
                    """INSERT INTO page_revision(page_id,profile) VALUES(?,?)
                       ON CONFLICT(page_id) DO UPDATE SET
                       profile=excluded.profile,previous=coalesce(pending,previous),pending=NULL""",
                    (page_id, translation_profile),
                )
            if edited is not None or decision:
                self.run("INSERT OR IGNORE INTO page_policy(page_id) VALUES(?)", (page_id,))
            if edited is not None:
                self.run("UPDATE page_policy SET edited=? WHERE page_id=?", (int(edited), page_id))
            if decision:
                self.run(
                    "UPDATE page_policy SET role=?,preserve=?,why=? WHERE page_id=?",
                    (decision.role, int(decision.keep), decision.why, page_id),
                )
            if not fields:
                return
            if "blocks" in fields:
                self._prune_sources(page_id, fields["blocks"])
                if edited or reset_revision:
                    self.run("UPDATE api_part SET result=NULL WHERE page=?", (page_id,))
            args = [js(v) if k in ("blocks", "flags", "size") else v for k, v in fields.items()]
            self.run(
                "UPDATE page SET "
                + ",".join(k + "=?" for k in fields)
                + ",updated=unixepoch() WHERE id=?",
                args + [page_id],
            )

    def terms(self, sid):
        return self.rows("SELECT * FROM term WHERE sid=? ORDER BY manual DESC,src", sid)

    def term_sources(self, sid):
        return self.rows(
            """SELECT s.*,p.rel,p.pid,k.name AS pack_name,t.dst AS preferred,t.manual,
                EXISTS(SELECT 1 FROM term_source r WHERE r.sid=s.sid AND r.src=s.src AND r.dst!=s.dst)
                OR s.dst!=t.dst AS conflict
                FROM term_source s JOIN term t ON t.sid=s.sid AND t.src=s.src
                LEFT JOIN page p ON p.id=s.page_id LEFT JOIN pack k ON k.id=p.pid
                WHERE s.sid=? ORDER BY conflict DESC,s.src,k.seq,p.seq,s.position""",
            sid,
        )

    def profiles(self, sid):
        return {
            r["src"]: json.loads(r["profile"])
            for r in self.rows("SELECT * FROM term_profile WHERE sid=?", sid)
        }

    def _prune_sources(self, page_id, blocks):
        from . import memory

        records = self.rows("SELECT rowid,* FROM term_source WHERE page_id=?", page_id)
        if not records:
            return
        current = {
            memory.source_key(b, i): (i, fingerprint(b["src"], b["dst"]))
            for i, b in enumerate(blocks, 1)
            if memory.trusted(b)
        }
        for r in records:
            position, proof = current.get(r["block"], (0, None))
            if proof == r["proof"]:
                if position != r["position"]:
                    self.run(
                        "UPDATE term_source SET position=? WHERE rowid=?", (position, r["rowid"])
                    )
                continue
            self.run("DELETE FROM term_source WHERE rowid=?", (r["rowid"],))
            self.run(
                """DELETE FROM term WHERE sid=? AND src=? AND dst=? AND manual=0 AND NOT EXISTS
                     (SELECT 1 FROM term_source s WHERE s.sid=term.sid AND s.src=term.src AND s.dst=term.dst)""",
                (r["sid"], r["src"], r["dst"]),
            )

    def remember(self, sid, terms, *, page=None):
        from . import memory

        if page and (page["sid"] != sid or not memory.reliable(page["blocks"])):
            return
        with self.conn:
            for t in terms:
                a, b = t.get("src", "").strip(), t.get("dst", "").strip()
                if not (a and b and len(a) < 100 and len(b) < 100):
                    continue
                detail = t.get("detail", "")[:200]
                if page is not None:
                    hits = []
                    for i, block in enumerate(page["blocks"], 1):
                        if not memory.trusted(block) or block.get("kind") == "拟声词":
                            continue
                        n = sum(1 for _ in memory.spans(memory.fold(a), memory.fold(block["src"])))
                        if n:
                            hits.append(
                                (
                                    page["id"],
                                    memory.source_key(block, i),
                                    i,
                                    n,
                                    fingerprint(block["src"], block["dst"]),
                                )
                            )
                    if not hits:
                        continue
                else:
                    hits = [(0, "", 0, 1, "")]
                self.run("INSERT OR IGNORE INTO term VALUES(?,?,?,?,0)", (sid, a, b, detail))
                for pid, block, pos, n, proof in hits:
                    self.run(
                        """INSERT INTO term_source VALUES(?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(sid,src,dst,page_id,block) DO UPDATE SET
                            hits=CASE WHEN excluded.page_id=0 THEN term_source.hits+1 ELSE excluded.hits END,
                            detail=excluded.detail,position=excluded.position,proof=excluded.proof""",
                        (sid, a, b, detail, pid, block, pos, n, proof),
                    )

    def edit_space(self, sid, name, notes, terms, *, profiles=None):
        if not name.strip():
            raise ValueError("请填写空间名称")
        with self.conn:
            self.run(
                "UPDATE space SET name=?,notes=? WHERE id=?", (name.strip(), notes.strip(), sid)
            )
            self.run("DELETE FROM term WHERE sid=?", (sid,))
            self.conn.executemany(
                "INSERT INTO term VALUES(?,?,?,?,?)",
                [
                    (sid, a.strip(), b.strip(), v.strip(), manual)
                    for a, b, v, manual in terms
                    if a.strip() and b.strip()
                ],
            )
            for table in ("term_source", "term_profile"):
                self.run(
                    f"DELETE FROM {table} WHERE sid=? AND src NOT IN (SELECT src FROM term WHERE sid=?)",
                    (sid, sid),
                )
            if profiles is not None:
                self.run("DELETE FROM term_profile WHERE sid=?", (sid,))
                for src, p in profiles.items():
                    profile = {
                        k: v.strip()
                        for k, v in p.items()
                        if k in ("aliases", "relation", "voice", "example") and v.strip()
                    }
                    if profile:
                        self.run("INSERT INTO term_profile VALUES(?,?,?)", (sid, src, js(profile)))

    def archive(self, sid, archived):
        with self.conn:
            self.run("UPDATE space SET archived=? WHERE id=?", (int(archived), sid))

    def merge(self, dest, other):
        if dest == other:
            raise ValueError("请选择两个不同的空间")
        with self.conn:
            self.run("BEGIN IMMEDIATE")
            target, source = self.space(dest), self.space(other)
            offset = self.one("SELECT coalesce(max(seq),0) n FROM pack WHERE sid=?", dest)["n"]
            self.run("UPDATE pack SET sid=?,seq=seq+? WHERE sid=?", (dest, offset, other))
            notes = [target["notes"]]
            if source["notes"]:
                notes.append("【" + source["name"] + "】\n" + source["notes"])
            current = {t["src"]: t for t in self.terms(dest)}
            conflicts = []
            for t in self.terms(other):
                prev = current.get(t["src"])
                if prev and (
                    prev["dst"] != t["dst"] or t["detail"] and prev["detail"] != t["detail"]
                ):
                    conflicts.append(f"{t['src']} → {t['dst']} {t['detail']}".strip())
            if conflicts:
                notes.append(
                    "【合并备查 · "
                    + source["name"]
                    + "，以现有术语表为准】\n"
                    + "\n".join(conflicts)
                )
            self.run(
                "UPDATE space SET notes=? WHERE id=?", ("\n\n".join(filter(None, notes)), dest)
            )
            self.run(
                "INSERT OR IGNORE INTO term SELECT ?,src,dst,detail,manual FROM term WHERE sid=?",
                (dest, other),
            )
            self.run(
                "INSERT OR IGNORE INTO cache SELECT ?,tag,value FROM cache WHERE sid=?",
                (dest, other),
            )
            self.run("UPDATE usage SET sid=? WHERE sid=?", (dest, other))
            self.run("UPDATE api_attempt SET sid=? WHERE sid=?", (dest, other))
            for table in ("term_source", "term_profile"):
                self.run(f"UPDATE OR IGNORE {table} SET sid=? WHERE sid=?", (dest, other))
                self.run(f"DELETE FROM {table} WHERE sid=?", (other,))
            self.run("UPDATE space SET merged=? WHERE id=?", (dest, other))
        return conflicts

    def context(self, page, originals, depth=3):
        from . import memory

        sid = page["sid"]
        selected = page.get("_selected")
        # Filter before LIMIT. SQLite builds on supported devices may have
        # different bind parameter limits for very long books.
        include = ""
        if selected is not None:
            ids = ",".join(str(int(n)) for n in selected) or "NULL"
            include = f" AND p.id IN ({ids})"
        query = """SELECT p.id,p.seq,p.pid,p.summary,p.blocks FROM page p JOIN pack a ON a.id=p.pid
            LEFT JOIN page_policy pol ON pol.page_id=p.id
            WHERE a.sid=? AND p.stage in ('translated','clean','review','done')
            AND (a.id=? OR a.id NOT IN (SELECT pid FROM park_stage))
            AND coalesce(pol.preserve,0)=0 AND (p.summary!='' OR p.blocks!='[]')""" + include
        prior = page.get("_prior")
        if prior is None:
            prev = self.rows(
                query + " AND (a.seq,p.seq)<(?,?) ORDER BY a.seq DESC,p.seq DESC LIMIT ?",
                sid, page["pid"], page["pack_no"], page["seq"], depth,
            )
        elif prior:
            # The coordinator supplies a small, ordered window of confirmed
            # predecessor IDs. Pack insertion order is irrelevant for this scope.
            slots = ",".join("?" for _ in prior)
            rows = self.rows(query + f" AND p.id IN ({slots})", sid, page["pid"], *prior)
            by_id = {r["id"]: r for r in rows}
            prev = [by_id[pid] for pid in reversed(prior) if pid in by_id]
        else:
            prev = []
        history = []
        recent_sounds = {}
        from .sounds import key as sound_key

        wanted = {sound_key(s) for s in originals.splitlines()}
        following = page
        for p in prev:
            blocks = json.loads(p["blocks"])
            pairs = []
            for b in blocks:
                if not memory.trusted(b):
                    continue
                if b.get("kind") == "拟声词":
                    key = sound_key(b["src"])
                    if key in wanted:
                        recent_sounds.setdefault(key, [b["src"], b["dst"]])
                else:
                    pairs.append([b["src"], b["dst"]])
            summary = p["summary"][:450] if memory.reliable(blocks) else ""
            if pairs or summary:
                part = {"摘要": summary, "对白": pairs[-8:]}
                if selected is not None and (
                    p["pid"] != following["pid"] or following["seq"] != p["seq"] + 1
                ):
                    part["间隔说明"] = "后续选页不连续，不推测中间剧情"
                history.insert(0, part)
                following = p
        terms = self.active_terms(sid, selected)
        return {
            "设定": self.space(sid)["notes"][:3000],
            "词表": memory.relevant(terms, originals, self.profiles(sid)),
            "前文": history,
            **({"近期音效": list(recent_sounds.values())[-10:]} if recent_sounds else {}),
        }

    def active_terms(self, sid, selected=None):
        """The local compositor and translation context must respect the same scope."""
        rows = self.rows(
            """SELECT t.*,EXISTS(SELECT 1 FROM term_source s WHERE s.sid=t.sid
                      AND s.src=t.src AND s.dst!=t.dst) AS conflict FROM term t WHERE t.sid=?""",
            sid,
        )
        if selected is not None:
            ids = ",".join(str(int(n)) for n in selected) or "NULL"
            scoped = {
                r["src"]
                for r in self.rows(
                    "SELECT DISTINCT src FROM term_source WHERE sid=? AND page_id IN (" + ids + ")",
                    sid,
                )
            }
        return [
            t
            for t in rows
            if t["manual"] or (not t["conflict"] and (selected is None or t["src"] in scoped))
        ]

    def recall(self, sid, tag):
        row = self.run("SELECT value FROM cache WHERE sid=? AND tag=?", (sid, tag)).fetchone()
        return json.loads(row[0]) if row else None

    def cache(self, sid, tag, result):
        with self.conn:
            self.run("REPLACE INTO cache VALUES(?,?,?)", (sid, tag, js(result)))

    def charge(self, sid, page, engine, model="", calls=0, chars=0, tin=0, tout=0, cost=0, saved=0):
        with self.conn:
            self.run(
                """INSERT INTO usage(sid,page,engine,model,calls,chars,tin,tout,cost,saved)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (sid, page, engine, model, calls, chars, tin, tout, cost, saved),
            )

    def stats(self, since=0, sid=None):
        args = [since]
        if sid:
            args.append(sid)
        q = "SELECT " + ",".join(
            "coalesce(sum(" + k + "),0) " + k for k in "calls chars tin tout cost saved".split()
        )
        q += ", coalesce(sum(CASE WHEN engine IN ('ai','vision') AND cost IS NULL THEN calls ELSE 0 END),0) unpriced"
        q += ", coalesce(sum(CASE WHEN engine='vision' THEN calls ELSE 0 END),0) vision"
        q += " FROM usage WHERE stamp>=?" + (" AND sid=?" if sid else "")
        stats = self.one(q, *args)
        stats["unknown"] = self.one(
            "SELECT count(*) AS n FROM api_attempt WHERE state IN ('sending','unknown') AND stamp>=?"
            + (" AND sid=?" if sid else ""),
            *args,
        )["n"]
        return stats

    def resolve_attempt(self, attempt):
        """An explicit user acknowledgement, not a claim about billing."""
        with self.conn:
            self.run(
                """UPDATE api_attempt SET state='resolved',resolved=unixepoch()
                        WHERE id=? AND state IN ('sending','unknown')""",
                (attempt,),
            )

    def google_today(self):
        return self.one(
            "SELECT coalesce(sum(calls),0) n FROM usage WHERE engine='gas' AND stamp>?",
            time.time() - 86400,
        )["n"]

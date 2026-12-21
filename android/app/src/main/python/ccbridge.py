"""Small, local API for the Android UI. A fresh Store is opened on each calling thread."""

from __future__ import annotations

import io
import json
import re
import threading
import time
from contextlib import closing
from copy import deepcopy
from pathlib import Path

import mobile_settings as prefs
import mobile_review as review

from ink import __version__, config, integrity, proof, providers, removal
from ink.binding import identify
from ink.mobile_runtime import release_idle, sessions
from ink.page_numbers import format_pages, parse_pages
from ink.pictures import (
    CACHE_SUFFIXES,
    EXTENSIONS,
    _cache_signature,
    is_pdf,
    is_picture,
    read_picture,
)
from ink.pipeline import Cancelled, Control, Pipeline, file_signature, source_path
from ink.store import STATES, Store, discover, fingerprint, js
from ink.store import snapshot as edition_snapshot
from ink.translate import Blocked, Translator, profile_label

_write_lock = threading.RLock()
_settings_lock = threading.RLock()
_job_options = None
_home = _imports = _assets = _apk = _edit_cache = None


def initialize(data, apk, cache=None):
    global _home, _imports, _assets, _apk, _edit_cache
    root = Path(str(data)).resolve()
    _edit_cache = Path(str(cache)).resolve() if cache else root
    _home, _imports, _assets = root / "工作数据", root / "imports", root / "resources"
    _apk = Path(str(apk))
    _imports.mkdir(parents=True, exist_ok=True)
    if hasattr(__import__("sys"), "getandroidapilevel"):
        from ink.android_platform import setup

        setup(_apk, _assets)
    with closing(Store(_home)) as db:
        return js(
            {
                "version": __version__,
                "extensions": sorted(EXTENSIONS | CACHE_SUFFIXES),
                "cache_suffixes": sorted(CACHE_SUFFIXES),
                "theme": prefs.current(db)["theme"],
            }
        )


def cache_header(prefix):
    """Run the same short header probe before copying an unknown SAF file."""
    data = bytes(prefix)
    return data.startswith(b"%PDF-") or _cache_signature(data)


def _edition_note(row):
    if row.get("output"):
        if row.get("stage") not in ("done", "review"):
            return "当前显示上次成品，新译文尚未排版"
        if row.get("preserve"):
            return "本页保留原图"
    return ""


def _page_info(row):
    item = {k: row[k] for k in ("id", "pid", "rel", "stage", "mode", "role", "why", "error", "name")}
    item.update(
        status=STATES["error" if row["error"] else row["stage"]],
        flags=json.loads(row["flags"]),
        editionNote=_edition_note(row),
        ready=bool(row["output"] and Path(row["output"]).is_file()),
        external=integrity.NOTICE in json.loads(row["flags"]),
        extension=Path(row["output"]).suffix,
        pdfPages=row["frame_count"] if row.get("source_rel") and is_pdf(source_path(row)) else 0,
    )
    return item


def snapshot(db, query):
    from park_bridge import origin_index

    spaces = db.spaces()
    sid = query.get("sid", 0) or db.setting("mobile-space", 0)
    if not any(s["id"] == sid for s in spaces):
        sid = spaces[0]["id"] if spaces else 0
    opts = prefs.current(db)
    packs = db.packs(sid) if sid else []
    for pack in packs:
        pack.pop("root", None)
        pack["reading"] = db.reading(pack["id"])
    pages = db.pages(sid) if sid else []
    # Avoid decoding the two full block lists for every row just to show a menu item.
    with_previous = (
        {
            row[0]
            for row in db.run(
                """SELECT r.page_id FROM page_revision r JOIN page p ON p.id=r.page_id
               JOIN pack a ON p.pid=a.id WHERE a.sid=? AND r.previous IS NOT NULL""",
                (sid,),
            )
        }
        if pages
        else set()
    )
    previous = db.setting("mobile-range-" + str(sid), {})
    valid = {p["id"]: p["uid"] for p in packs}
    return {
        "version": __version__,
        "spaces": spaces,
        "archived": db.spaces(True),
        "parkOrigins": origin_index(db),
        "sid": sid,
        "packs": packs,
        "pages": [dict(_page_info(p), hasPrevious=p["id"] in with_previous) for p in pages],
        "lastRange": [p["id"] for p in pages if previous.get(str(p["id"])) == valid.get(p["pid"])],
        "translationProfile": profile_label(opts),
        "settings": prefs.public(opts),
        "usage": db.stats(),
        "today": db.google_today(),
        "space_usage": db.stats(sid=sid) if sid else {},
        "last": db.setting("mobile-last", {}),
        "selection": db.setting("selection-" + str(sid), {}),
    }


def _reader_pages(db, data):
    """Only resolve a live pack selected from the library. Never accept client paths."""
    sid, pid = data["sid"], data["pid"]
    pack = db.run(
        """SELECT a.uid FROM pack a JOIN space s ON s.id=a.sid
           WHERE a.sid=? AND a.id=? AND s.archived=0 AND s.merged IS NULL
             AND a.id NOT IN (SELECT pid FROM park_stage)""",
        (sid, pid),
    ).fetchone()
    if not pack or pack[0] != data["uid"]:
        raise ValueError("图片包已变动，请重新打开作品")

    online = data.get("identity")
    if online:
        if not db.run("SELECT 1 FROM sqlite_master WHERE type='table' AND name='park_origin'").fetchone():
            return {"pages": []}
        origin = db.run(
            "SELECT 1 FROM park_origin WHERE pid=? AND identity=? AND work=?",
            (pid, online, data["work"]),
        ).fetchone()
        if not origin:
            return {"pages": []}
        sealed = None
        if db.run("SELECT 1 FROM sqlite_master WHERE type='table' AND name='park_complete'").fetchone():
            sealed = db.run("SELECT total FROM park_complete WHERE pid=?", (pid,)).fetchone()
        # Pre-upgrade data has no sealed count. Only trust an explicit single-chapter total.
        expected = sealed[0] if sealed else data.get("expected", 0)
        if not expected:
            return {"pages": []}

    def direct(path, base):
        if not path:
            return ""
        path = Path(path)
        if path.suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp", ".img"):
            return ""
        if not path.is_absolute() or ".." in path.parts or not path.is_relative_to(base) or not path.is_file():
            return ""
        return str(path) if path.resolve() == path else ""

    pages = []
    rows = db.pages(sid, pid)
    if online and len(rows) != expected:
        return {"pages": []}
    for p in rows:
        # PDFs, multi-frame images and formats Android cannot decode use preview().
        src = direct(source_path(p), _imports) if p["frame_count"] == 1 else ""
        if online and not src:
            return {"pages": []}
        dest = direct(p["output"], _home / "汉化成品")
        pages.append(dict(id=p["id"], original=src, result=dest, editionNote=_edition_note(p),
                          ready=bool(dest or (p["output"] and Path(p["output"]).is_file()))))
    return {"pages": pages}


def _import_root(data):
    folder = Path(data["folder"]).resolve(strict=True)
    if (
        not folder.is_relative_to(_imports)
        or len(folder.relative_to(_imports).parts) != 2
        or not re.fullmatch(r"[a-f0-9-]{32,36}", folder.parent.name)
    ):
        raise ValueError("请选择由系统导入的图片包")
    return folder


def _import(db, data):
    folder = _import_root(data)
    sid = data.get("sid") or None
    groups = {}
    for name in discover(folder, recursive=True):
        groups.setdefault(name if is_pdf(folder / name) else None, []).append(name)
    ids, packs, errors = [], [], []
    for book, names in groups.items():
        try:
            sid, pid = db.import_pack(folder, sid, files=names)
        except (ValueError, OSError, LookupError) as exc:
            errors.append(f"{book or folder.name} · {exc}")
            continue
        packs.append(pid)
        ids.extend(p["id"] for p in db.pages(sid, pid))
    if not ids:
        raise ValueError(errors[0] if errors else "没有可导入的图片或 PDF")
    # A mixed collection is named after the selected folder. A single PDF keeps its title.
    if not data.get("sid") and len(packs) > 1:
        db.edit_space(sid, folder.name, "", [])
    pid = packs[0] if len(packs) == 1 else 0
    db.set("mobile-space", sid)
    db.set("selection-" + str(sid), {"pid": pid, "page": ids[0]})
    return {"sid": sid, "pid": pid, "ids": ids, "packs": packs, "warnings": errors}


def _revision(page):
    return fingerprint(page["uid"], page["id"], edition_snapshot(page))


def _embed_notice(page, b):
    """Explain the saved edition, including old pages without a per-line error."""
    if not b.get("dst", "").strip():
        return ""
    if b.get("skip"):
        return "已保留原文，未嵌入译文"
    if page.get("preserve"):
        return "本页保留原图，未嵌入译文"
    if page.get("stage") not in ("done", "review") or not page.get("output"):
        return "本页译文尚未生成新成品，可保存并重排"
    if b.get("sound_draw") == "keep":
        return b.get("sound_flag") or "按音效设置保留原字，未嵌入译文"
    if b.get("render_error"):
        return "译文未嵌入，" + b["render_error"]
    if b.get("unpainted"):
        return "译文未嵌入，" + (b.get("repair_note") or "原字未能安全擦除")
    if not b.get("render_box"):
        return "此版没有这句的嵌字记录，请核对成品或保存并重排"
    if b.get("repair") == "避让标注":
        return b.get("repair_note", "保留原字") + "，译文已在旁边标注"
    if b.get("render_contrast"):
        return "字色接近底色，已增强对比"
    if b.get("render_overflow"):
        return "已调整译文位置，可能超出原框"
    if b.get("render_reflow"):
        return "已在原框内重新排版"
    return ""


def proof_data(db, page_id):
    page = db.page(page_id)
    if not page["signature"] or not page["size"] or page["scan"] == "bypass":
        raise ValueError("请先按正文处理并进行本地识别")
    if page["mode"] == "keep":
        raise ValueError("请先将此页改为按正文处理")
    rev = _revision(page)
    identify(page)
    blocks = []
    for b in page["blocks"]:
        fields = {
            k: b[k]
            for k in (
                "block_id",
                "box",
                "src",
                "dst",
                "vertical",
                "skip",
                "color",
                "font_px",
                "full_erase",
                "manual_box",
                "reason",
                "score",
                "ocr_candidates",
                "ocr_suggestions",
                "ocr_issue",
                "ocr_remote_error",
                "ocr_method",
                "panel",
                "in_panel",
                "alignment_flag",
                "render_error",
            )
            if k in b
        }
        fields["angle"] = round(b.get("angle", 0))
        fields["embed_notice"] = _embed_notice(page, b)
        fields["poly"] = (b.get("balloon") or {}).get("poly", [])
        blocks.append(fields)
    return {"id": page_id, "revision": rev, "size": page["size"], "blocks": blocks}


def _draft(db, data):
    """Apply edits to a private copy. Previewing one line must never commit the draft."""
    page = db.page(int(data["id"]))
    if not page["signature"] or data["revision"] != _revision(page):
        raise ValueError("本页内容已更新，请重新打开校对")
    if page["mode"] == "keep" or page["scan"] == "bypass":
        raise ValueError("请先将此页改为按正文处理")
    w, h = page["size"]
    identify(page)
    original = {b["block_id"]: b for b in page["blocks"]}
    result = []
    edition = None
    for edit in data["blocks"]:
        box = edit["box"]
        if (
            len(box) != 4
            or not all(type(p) is int for p in box)
            or not (0 <= box[0] < box[2] <= w and 0 <= box[1] < box[3] <= h)
        ):
            raise ValueError("请在原图范围内画框")
        key = edit.get("block_id")
        if key and key not in original:
            raise ValueError("台词编号无效或重复，请重新打开校对")
        block = original.pop(key) if key else proof.new_block(box)
        if edit["dst"].strip() != block["dst"] and edit["dst"].strip():
            if edit.get("candidate"):
                edition = "单句重译 · " + profile_label(prefs.current(db))
            elif (
                block["dst"]
                and page["output"]
                and not edition
                and not page["has_previous"]
                and not page["has_pending"]
            ):
                # The very first manual correction can be compared offline. Later touch-ups
                # should not displace a real retranslation that the user may want to restore.
                edition = "手动校对"
        if box != block["box"]:
            proof.move_box(block, box)
        px, angle = int(edit.get("font_px", 0)), int(edit.get("angle", 0))
        if not 0 <= px <= 180 or not -90 <= angle <= 90:
            raise ValueError("字号应为 0 至 180，角度应为 -90 至 90")
        proof.edit_block(
            block,
            src=edit["src"],
            dst=edit["dst"],
            vertical=bool(edit["vertical"]),
            skip=bool(edit["skip"]),
            font_px=px,
            angle=angle,
            color=edit.get("color", ""),
            full_erase=bool(block.get("manual_box") and edit.get("full_erase")),
        )
        result.append(block)
    page["blocks"] = result
    identify(page)
    return page, edition


def save_proof(db, data):
    page, edition = _draft(db, data)
    action = data.get("action", "")
    if action not in ("", "render", "fill"):
        raise ValueError("校对操作无效")
    return {"action": proof.save_proof(db, page, action, edition=edition)}


def _suggest(db, data):
    page, _ = _draft(db, data)
    index = data["index"]
    if type(index) is not int or not 0 <= index < len(page["blocks"]):
        raise ValueError("请先选中要重译的台词")
    opts = prefs.current(db)
    config.check_access(opts)
    with closing(Translator(db, opts)) as translator:
        text = translator.suggest(page, index)
    return {"index": index, "text": text, "model": profile_label(opts)}


def _editions(db, page_id, token=None):
    current = db.page(page_id)
    previous = db.previous(current)
    if not previous:
        raise ValueError("没有可对比的上一版译文")
    revision = fingerprint(_revision(current), previous)
    if token is not None and token != revision:
        raise ValueError("本页已更新，请重新打开新旧对比")
    return current, previous, revision


def _usable_output(db, page_id, edition):
    """Do not silently re-link missing, replaced or unrelated files after an edit."""
    if not edition["output"] or edition["stage"] not in ("done", "review"):
        return False
    try:
        path = Path(edition["output"]).resolve(strict=True)
        if not path.is_relative_to(_home / "汉化成品") or not path.is_file():
            return False
        row = db.run(
            "SELECT digest FROM page_export WHERE page_id=? AND path=?", (page_id, str(path))
        ).fetchone()
        approved = db.run(
            "SELECT digest FROM approved_output WHERE page_id=? AND path=?", (page_id, str(path))
        ).fetchone()
        digest = (approved or row or ("",))[0]
        return bool(digest and digest == file_signature(path))
    except OSError:
        return False


def _comparison(db, data):
    page_id = data["id"]
    page, old, token = _editions(db, page_id)
    editable = page["mode"] != "keep" and not page["preserve"]
    lines = []

    def text(block):
        if not block:
            return "—"
        return "保留原文" if block["skip"] else block["dst"] or "未翻译"

    for before, current, changed, eligible in proof.compare_lines(page, old):
        src = (current or before)["src"]
        if before and current and before["src"] != src:
            src = f"旧  {before['src']}\n新  {src}"
        lines.append(
            {
                "src": src,
                "old": text(before),
                "new": text(current),
                "changed": changed,
                "key": current["block_id"] if editable and eligible else "",
            }
        )
    reusable = _usable_output(db, page_id, old)
    return {
        "id": page_id,
        "revision": token,
        "old": old["translation_profile"] or old["model"] or "未记录模型",
        "new": page["translation_profile"] or page["model"] or "未记录模型",
        "lines": lines,
        "images": reusable and _usable_output(db, page_id, page),
        "canRestore": page["mode"] == old["mode"],
    }


def _choose_edition(db, command, data):
    page, old, _ = _editions(db, data["id"], data["revision"])
    if command == "adoptLines":
        return {"action": proof.adopt_lines(db, page, old, set(data["keys"]))}
    reuse = _usable_output(db, page["id"], old)
    ready = all(b["skip"] or b["dst"] for b in old["blocks"])
    render = not reuse and ready and old["blocks"] and not old["preserve"]
    db.swap_previous(page, old, use_output=reuse)
    return {"action": "render" if render else "", "ready": reuse}


def _memory(db, sid):
    pairs = []
    for row in db.run(
        """SELECT p.rel,p.blocks FROM page p JOIN pack a ON a.id=p.pid
           WHERE a.sid=? AND p.blocks!='[]' AND a.id NOT IN (SELECT pid FROM park_stage)
           ORDER BY a.seq DESC,p.seq DESC LIMIT 60""",
        (sid,),
    ):
        for block in json.loads(row["blocks"]):
            if block.get("dst") and not block.get("skip"):
                pairs.append([row["rel"], block["src"], block["dst"]])
            if len(pairs) == 100:
                break
        if len(pairs) == 100:
            break
    profiles = db.profiles(sid)
    terms = db.terms(sid)
    sources = []
    conflicts = set()
    for item in db.term_sources(sid):
        sources.append({k: item[k] for k in ("src", "dst", "hits", "page_id", "pid", "rel",
                                              "pack_name", "position", "conflict", "detail")})
        if item["conflict"]:
            conflicts.add(item["src"])
    for t in terms:
        t["conflict"] = t["src"] in conflicts
        t.update(profiles.get(t["src"], {}))
    return {"space": db.space(sid), "terms": terms, "pairs": pairs, "sources": sources}


def _edit_memory(db, data):
    terms, seen, profiles = [], set(), db.profiles(data["sid"])
    for row in data["terms"]:
        src, dst, note = (row.get(k, "").strip() for k in ("src", "dst", "detail"))
        if not (src or dst or note):
            continue
        if not src or not dst or src in seen:
            raise ValueError("请补齐原文和译名，确保同一原文只出现一次。")
        seen.add(src)
        terms.append((src, dst, note, int(row.get("manual", 1))))
        fields = ("aliases", "relation", "voice", "example")
        if any(k in row for k in fields):
            profiles[src] = {k: row.get(k, "").strip() for k in fields}
    profiles = {k: v for k, v in profiles.items() if k in seen}
    db.edit_space(data["sid"], data["name"], data["notes"], terms, profiles=profiles)
    return {}


def _outputs(db, ids):
    result = []
    for page_id in dict.fromkeys(ids):
        p = db.page(page_id)
        path = Path(p["output"]).resolve()
        if path.is_file() and path.is_relative_to(_home / "汉化成品"):
            if not integrity.matches(p):
                raise ValueError("成品校验未通过。请先在页面菜单中核对外部编辑，或只重排另存。")
            result.append({"path": str(path), "rel": path.relative_to(_home / "汉化成品").as_posix()})
    if not result:
        raise ValueError("所选页面还没有成品，请先完成汉化或重排")
    return {"outputs": result}


def _removal(db, data, execute=False):
    from dataclasses import asdict

    plan = removal.prepare(db, data["sid"], data["scope"], ids=data.get("ids", ()), pid=data.get("pid"))
    token = fingerprint(asdict(plan))
    if not execute:
        return {
            **data,
            "token": token,
            "name": plan.name,
            "packs": plan.packs,
            "pages": [f"{p.pack} / {p.rel}" for p in plan.pages],
            "outputs": len(plan.exports),
            "translations": plan.translations,
        }
    if data.get("token") != token:
        raise ValueError("列表已变化，请重新确认清理范围")
    result = removal.execute(
        _home,
        plan,
        delete_outputs=bool(data.get("delete_outputs")),
        clear_translations=bool(data.get("clear_translations")),
    )
    if plan.scope == "space":
        db.run("DELETE FROM options WHERE key=?", ("selection-" + str(plan.sid),))
        db.conn.commit()
    return {"message": result.message(plan.scope)}


def _loose_files(db, data, command):
    """Only user-requested operations on unreferenced, app-private copies.

    SAF documents and files still used by any frame or any archived space are out of scope.
    Recheck the exact list shown to the user before exporting or removing anything.
    """
    area = data["area"]
    if area == "imports":
        base = _imports
        used = {
            (Path(root) / rel).resolve()
            for root, rel in db.run(
                """SELECT a.root,coalesce(f.source_rel,p.rel) FROM page p
                   JOIN pack a ON a.id=p.pid LEFT JOIN page_frame f ON f.page_id=p.id"""
            )
        }
    elif area == "results":
        base = _home / "汉化成品"
        used = {Path(path).resolve() for (path,) in db.run("SELECT path FROM page_export UNION SELECT path FROM approved_output")}
        used.update(Path(p).resolve() for (p,) in db.run("SELECT output FROM page WHERE output!=''"))
    else:
        raise ValueError("无效的文件范围")
    files = []
    if base.is_symlink():
        raise ValueError("应用目录无效")
    for path in sorted(base.rglob("*")):
        if (
            path.name.startswith(".")
            or path.is_symlink()
            or not path.is_file()
            or path.resolve() != path
            or path in used
        ):
            continue
        rel = path.relative_to(base)
        if area == "imports":
            if (
                len(rel.parts) < 3
                or not re.fullmatch(r"[a-f0-9-]{32,36}", rel.parts[0])
                or not is_picture(path)
            ):
                continue
        elif (
            len(rel.parts) < 2
            or path.suffix.lower() not in (".png", ".jpg", ".webp", ".pdf")
            or not (base / rel.parts[0] / ".ccbuffet-output").is_file()
        ):
            continue
        info = path.stat()
        if info.st_nlink == 1:
            files.append((rel.as_posix(), info.st_size, info.st_mtime_ns, info.st_ino))
    token = fingerprint(area, files)
    if command == "loose":
        return {
            "area": area,
            "token": token,
            "names": [f[0] for f in files],
            "bytes": sum(f[1] for f in files),
        }
    if not files or data.get("token") != token:
        raise ValueError("文件列表已变化，请重新确认")
    if command == "looseOutputs":
        return {"outputs": [{"rel": f[0], "path": str(base / f[0])} for f in files]}
    for name, length, stamp, ino in files:
        path = base / name
        info = path.lstat()
        if path.resolve() != path or (info.st_size, info.st_mtime_ns, info.st_ino) != (length, stamp, ino):
            raise ValueError("文件已变化，已中止清理")
        path.unlink()
    return {"message": f"已清理 {len(files)} 个无关联的应用内文件"}


def _range(data):
    """Numbers are relative to the selected pack, before any search/status filter."""
    ids = data["queue"]
    visible = set(data["visible"])
    if "fill" in data:
        picked = set(data["fill"]) & visible
        spec = format_pages(i for i, pid in enumerate(ids, 1) if pid in picked)
    else:
        spec = data["spec"]
    try:
        numbers = parse_pages(spec, len(ids))
    except ValueError as exc:
        return {"spec": spec, "error": str(exc), "ids": []}
    chosen = [ids[n - 1] for n in numbers if ids[n - 1] in visible]
    return {"spec": spec, "ids": chosen, "hidden": len(numbers) - len(chosen)}


def _batch(db, spaces):
    """Freeze the chosen active spaces in import order, including stable pack identities."""
    selected = set(spaces)
    current = [s["id"] for s in reversed(db.spaces()) if s["id"] in selected and s["total"]]
    if not current:
        raise ValueError("请选择包含图片的空间")
    if set(current) != selected:
        raise ValueError("空间已变动，请重新选择")
    ids = []
    packs = []
    for sid in current:
        ids.extend(p["id"] for p in db.pages(sid))
        packs.extend((sid, p["uid"], p["total"]) for p in db.packs(sid))
    return {"ids": ids, "batch": {"spaces": current, "token": fingerprint(packs, ids)}}


def _dispatch(db, command, data):
    sid = data.get("sid", 0)
    if command == "parkLookup":
        from park_bridge import lookup

        return lookup(db, data)
    if command == "parkDiscard":
        from park_stream import discard

        return discard(db, _imports, data["work"])
    if command == "readerPages":
        return _reader_pages(db, data)
    if command == "snapshot":
        return snapshot(db, data)
    if command == "select":
        db.space(sid)
        db.set("mobile-space", sid)
        db.set("selection-" + str(sid), {k: data.get(k, 0) for k in ("pid", "page")})
    elif command == "import":
        return _import(db, data)
    elif command == "importedFiles":
        root = _import_root(data)
        rows = db.run(
            """SELECT DISTINCT coalesce(f.source_rel,p.rel) FROM page p
               JOIN pack a ON a.id=p.pid LEFT JOIN page_frame f ON f.page_id=p.id
               WHERE a.root=?""",
            (str(root),),
        )
        return {"files": [row[0] for row in rows]}
    elif command == "outputs":
        return _outputs(db, data["ids"])
    elif command in ("loose", "looseOutputs", "prune"):
        return _loose_files(db, data, command)
    elif command in ("plan", "remove"):
        return _removal(db, data, command == "remove")
    elif command == "batch":
        return _batch(db, data["spaces"])
    elif command == "reading":
        review.require_pack(db, data)
        db.set_reading(data["pid"], data["direction"])
    elif command == "fixPlan":
        return review.fix_plan(db, data, prefs.current(db))
    elif command == "outputState":
        return review.output_state(db, data)[1]
    elif command == "importEdition":
        return review.import_edition(db, data, _edit_cache)
    elif command == "approveOutput":
        return review.approve_output(db, data)
    elif command == "mode":
        db.set_mode(data["id"], data["mode"])
    elif command == "memory":
        return _memory(db, sid)
    elif command == "editMemory":
        return _edit_memory(db, data)
    elif command == "archive":
        db.archive(sid, data["archived"])
    elif command == "merge":
        return {"conflicts": db.merge(sid, data["other"])}
    elif command == "models":
        return prefs.models(db, data)
    elif command == "efforts":
        return prefs.efforts(data)
    elif command == "env":
        values = config.text_keys(data["text"])
        return {
            "entries": [
                {"name": k, "provider": providers.variable_hint(k), "value": v}
                for k, v in values.items()
                if providers.variable_hint(k)
            ]
        }
    elif command == "proof":
        return proof_data(db, data["id"])
    elif command == "edit":
        return save_proof(db, data)
    elif command == "suggest":
        return _suggest(db, data)
    elif command == "compare":
        return _comparison(db, data)
    elif command in ("adoptLines", "restore"):
        return _choose_edition(db, command, data)
    elif command in ("metrics", "allowRetry"):
        if command == "allowRetry":
            # Acknowledge one named record. No network activity, no batch acknowledgement.
            attempt = data.get("attempt")
            if type(attempt) is not int or not db.rows(
                "SELECT id FROM api_attempt WHERE id=? AND state IN ('sending','unknown')",
                attempt,
            ):
                raise ValueError("请求状态已变化，请刷新后重试")
            db.resolve_attempt(attempt)
        path = _home / "性能/最近任务.json"
        report = json.loads(path.read_text("utf8")) if path.is_file() else {}
        report["attempts"] = review.request_log(db)
        return report
    else:
        raise ValueError("未知操作")
    return {}


def activate_resources(payload):
    from ink import android_platform, lettering

    with _write_lock, _settings_lock:
        if _job_options is not None:
            return False
        release_idle()
        android_platform.activate_resources(json.loads(str(payload)))
        with lettering._font_lock:
            lettering.face.cache_clear()
            lettering._ruler.cache_clear()
        return True


def begin_job():
    """One foreground job can encompass an import and several chapter pipelines."""
    global _job_options
    with _settings_lock, closing(Store(_home, initialize=False)) as db:
        if _job_options is not None:
            raise ValueError("已有任务在运行")
        _job_options = prefs.current(db)


def end_job():
    global _job_options
    with _settings_lock:
        _job_options = None


def _processing_options(db):
    # Never re-read a new endpoint, key, budget or OCR policy halfway through an import.
    with _settings_lock:
        return deepcopy(_job_options) if _job_options is not None else prefs.current(db)


def call(command, payload):
    try:
        data = json.loads(str(payload))
        command = str(command)
        if command == "range":
            return js(_range(data))
        # Read a committed WAL snapshot on a separate connection. Keep library mutations
        # serialized with process(), even when the user switches space or opens settings.
        if command in {"snapshot", "readerPages", "metrics", "loose", "efforts", "models", "env"}:
            with closing(Store(_home, initialize=False)) as db:
                db.run("PRAGMA query_only=ON")
                db.run("BEGIN")
                return js(_dispatch(db, command, data))
        if command == "settings":
            with _settings_lock, closing(Store(_home, initialize=False)) as db:
                return js(prefs.save(db, data))
        with _write_lock, closing(Store(_home, initialize=False)) as db:
            return js(_dispatch(db, str(command), data))
    except UnicodeError:
        return js({"problem": "无法读取此文件的文字编码"})
    except (ValueError, LookupError, Blocked) as exc:
        return js({"problem": str(exc)[:280]})
    except OSError:
        return js({"problem": "无法读写本地文件，请检查格式和可用空间"})


def book_cover(sid):
    """Resolve just the first page of the first visible pack, without loading OCR data."""
    with closing(Store(_home, initialize=False)) as db:
        db.run("PRAGMA query_only=ON")
        page = db.one(
            """SELECT a.root,p.rel,f.source_rel,coalesce(f.frame_index,0) frame
               FROM space s JOIN pack a ON a.sid=s.id
               JOIN page p ON p.id=(SELECT id FROM page WHERE pid=a.id ORDER BY seq,id LIMIT 1)
               LEFT JOIN page_frame f ON f.page_id=p.id
               WHERE s.id=? AND s.archived=0 AND s.merged IS NULL
               AND NOT EXISTS (SELECT 1 FROM park_stage WHERE pid=a.id)
               ORDER BY a.seq,a.id LIMIT 1""",
            int(sid),
        )
    pic = read_picture(source_path(page), page["frame"], thumbnail=384)
    with io.BytesIO() as dest:
        pic.on_white()[0].save(dest, format="JPEG", quality=86)
        return dest.getvalue()


def preview(page_id, output, bound=2304, edition=""):
    with closing(Store(_home, initialize=False)) as db:
        if edition:
            current, previous, _ = _editions(db, page_id, edition)
            page = current if output else previous
            if not _usable_output(db, page_id, page):
                raise ValueError("成品文件已变动，请改用逐句对比")
        else:
            page = db.page(page_id)
    path = Path(page["output"]) if output or edition else source_path(page)
    pic = read_picture(path, 0 if output or edition else page["frame_index"], preview=True)
    img = pic.on_white()[0]
    img.thumbnail((bound, bound))
    dest = io.BytesIO()
    img.save(dest, format="JPEG", quality=93, subsampling=0)
    return dest.getvalue()


class PhoneControl(Control):
    def __init__(self, listener):
        super().__init__()
        self.listener = listener

    def check(self):
        while self.listener.isPaused() and not self.listener.isCancelled():
            time.sleep(0.12)
        if self.listener.isCancelled():
            raise Cancelled()


def _execute(db, data, listener):
    action = data["action"]
    control = PhoneControl(listener)
    scoped = bool(data.get("scoped"))

    def signal(pos, total, page_id, message):
        listener.progress(pos, total, page_id, message)

    if action == "parkImport":
        from park_bridge import import_book

        return import_book(db, _imports, data, control, signal)

    if action == "pdf":
        from ink.pdf_io import export_pdf

        ids = list(dict.fromkeys(data["ids"]))
        if not ids:
            raise ValueError("请先选择要合成的页面")
        # Follow the same pack and page order as the queue, regardless of tap order.
        first = db.page(ids[0])
        chosen = set(ids)
        rows = [p for p in db.pages(first["sid"]) if p["id"] in chosen]
        if len(rows) != len(chosen):
            raise ValueError("所选页面不属于同一个空间")
        # One job at a time. The SAF copy removes this temporary file after transmission.
        dest = _home.parent / "pdf-transfer" / "output.pdf"
        dest.unlink(missing_ok=True)
        original = None
        if data.get("keepOriginal"):
            original = source_path(first)
            if (
                not first.get("source_rel")
                or not is_pdf(original)
                or any(p["pid"] != first["pid"] or p["source_rel"] != first["source_rel"] for p in rows)
            ):
                raise ValueError("保留未选原页需要选择同一本 PDF 的成品")
            if len(db.pages(first["sid"], first["pid"])) != first["frame_count"]:
                raise ValueError("队列缺少原书页面，请重新导入完整 PDF 后合成")
        export_pdf(dest, rows, control.check, signal, original=original)
        count = first["frame_count"] if original is not None else len(rows)
        return {"path": str(dest), "count": count, "message": f"已合成 {count} 页 PDF"}

    if action == "verify":
        from ink.android_platform import verify_resources

        def report(i, n, msg):
            control.check()
            signal(i, n, 0, msg)

        return {"message": f"{verify_resources(report)} 个本地资源已校验"}
    opts = _processing_options(db)
    info = {}
    feed = None
    if action == "parkStream":
        from park_stream import PageFeed

        feed = PageFeed(db, _imports, data, control, listener)
        ids, action, scoped = [], "auto", True
    elif action == "fix":
        ids, opts = review.confirmed_fix(db, data, opts)
        scoped = True
    elif action in ("auto", "ocr", "rescan", "render", "fill", "translate", "rebuild"):
        ids = list(dict.fromkeys(data["ids"]))
        if not ids:
            raise ValueError("没有选中页面")
        batch = data.get("batch")
        if batch is not None:
            if scoped or action not in ("auto", "ocr", "translate"):
                raise ValueError("批量操作无效")
            plan = _batch(db, batch["spaces"])
            if plan["batch"] != batch or plan["ids"] != ids:
                raise ValueError("批量处理范围已变化，请重新确认")
        if action == "rescan" and len(ids) != 1:
            raise ValueError("请逐页确认重新识别")
        if action == "translate":
            if not scoped and batch is None and len(ids) != 1:
                raise ValueError("重译前请先确认翻译范围")
            opts = dict(opts, keep_manual=data.get("keepManual") is True)
        if action == "rebuild" and not scoped:
            raise ValueError("重新识别并汉化前请先确认翻译范围")
        if scoped:
            sid = data.get("sid")
            requested = set(ids)
            pages = [p for p in db.pages(sid) if p["id"] in requested]
            if len(pages) != len(ids):
                raise ValueError("翻译范围已变化，请重新选择页面")
            if action != "auto" or data.get("parkOrder") is not True:
                ids = [p["id"] for p in pages]
            if action in ("auto", "rebuild", "translate"):
                valid = {p["id"]: p["uid"] for p in db.packs(sid)}
                db.set("mobile-range-" + str(sid), {str(p["id"]): valid[p["pid"]] for p in pages})
    else:
        raise ValueError("任务类型无效")
    control.check()
    with sessions(opts) as pool, closing(
        Pipeline(_home, _assets, opts, control=control, signal=signal, pool=pool)
    ) as pipeline:
        if feed is not None:
            try:
                stats = pipeline.run(ids, action, selection_only=True, feed=feed)
            except Blocked as exc:
                signal(0, 0, 0, "翻译暂停，继续导入已选原页")
                info = feed.finish()
                return dict(info, translationProblem=str(exc)[:240], message="已导入 · " + str(exc)[:240])
            info = feed.finish()
        else:
            stats = pipeline.run(ids, action, selection_only=scoped)
    msg = " · ".join(
        f"{label} {stats[key]} 页"
        for key, label in (
            ("done", "已完成"),
            ("ocr", "已识别"),
            ("review", "待检查"),
            ("skip", "已跳过"),
            ("error", "出错"),
        )
        if stats[key]
    )
    if action == "fix":
        info["fixed"] = pipeline.fixed_blocks
        msg = (f"已修复 {pipeline.fixed_blocks} 个文字框" if pipeline.fixed_blocks
               else "没有可安全替换的文字框，已保留原页") + (" · " + msg if msg else "")
    if pipeline.pdf_files:
        msg += f" · 已合成 {len(pipeline.pdf_files)} 本 PDF"
    if pipeline.pdf_errors:
        info["warnings"] = pipeline.pdf_errors
    return {**info, "stats": stats, "message": msg or "处理完毕"}


def process(payload, listener):
    with _write_lock, closing(Store(_home, initialize=False)) as db:
        try:
            result = _execute(db, json.loads(str(payload)), listener)
        except Cancelled:
            result = {"message": "已停止，已完成的进度已保存"}
        except (ValueError, Blocked) as exc:
            result = {"problem": str(exc)[:280]}
        except OSError:
            result = {"problem": "无法读写图片或模型，请检查存储空间"}
        db.set(
            "mobile-last",
            {
                "time": int(time.time()),
                **{k: result[k] for k in ("message", "problem", "stats") if k in result},
            },
        )
        return js(result)

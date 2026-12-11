"""Desktop storage and upgrade boundary for the native conversation runtime."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import time
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from .store import CompanionStore, pack, terms


def digest(scope):
    return hashlib.sha256(scope.encode()).hexdigest()


def readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


class DesktopStore(CompanionStore):
    def __init__(self, folder, settings):
        self.folder = Path(folder)
        self.owner = settings.get("owner", "")
        self.primary = False
        path = ":memory:"
        if self.owner:
            base = self.folder / "companion.db"
            with closing(sqlite3.connect(base)) as registry, registry:
                registry.execute("CREATE TABLE IF NOT EXISTS desktop_owner(id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT)")
                registry.execute("INSERT OR IGNORE INTO desktop_owner VALUES(1,?)", (digest(self.owner),))
                self.primary = registry.execute("SELECT digest FROM desktop_owner WHERE id=1").fetchone()[0] == digest(self.owner)
            path = base if self.primary else self.folder / "profiles" / digest(self.owner) / "companion.db"
            path.parent.mkdir(parents=True, exist_ok=True)
        super().__init__(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS desktop_imports(scope TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS desktop_legacy_state(scope TEXT, kind TEXT, payload TEXT);
        """)
        self.import_drawers(settings)

    def import_drawers(self, settings):
        if not self.primary:
            return
        scopes = [("owner", self.owner), *(("friend", ident) for ident in settings.get("friends", []) if ident != self.owner),
                  *(("group", ident) for ident in dict.fromkeys(settings.get("groups", []) + settings.get("shadow_groups", [])))]
        for kind, ident in scopes:
            legacy = kind + ":" + ident
            path = self.folder / "drawers" / (digest(legacy) + ".sqlite")
            if not path.is_file() or self.db.execute("SELECT 1 FROM desktop_imports WHERE scope=?", (legacy,)).fetchone():
                continue
            key = ("group:" if kind == "group" else "private:") + ident
            with closing(readonly(path)) as src, self.transaction():
                if self.db.execute("SELECT 1 FROM desktop_imports WHERE scope=?", (legacy,)).fetchone():
                    continue
                self.connect(key, key)
                epoch = self.conversation(key)["epoch"]
                at = path.stat().st_mtime
                for role, text in src.execute("SELECT role,text FROM turns ORDER BY id"):
                    if role in ("assistant", "user"):
                        self.db.execute("""INSERT INTO messages(chat_key,epoch,role,content,delivery_status,created)
                            VALUES(?,?,?,?,?,?)""", (key, epoch, role, text, "sent" if role == "assistant" else "received", at))
                mapped = {}
                notes = src.execute("SELECT id,content,vector,supersedes,retired FROM notes ORDER BY id").fetchall()
                if notes:
                    source = self.manual_source(key, at, "导入旧版记忆")
                for old_id, content, vector, previous, retired in notes:
                    new = self.db.execute("""INSERT INTO memories(scope_key,kind,topic,content,status,source_id,embedding_blob,created)
                              VALUES(?, 'fact','导入记忆',?,?,?,?,?)""",
                              (key, content, "retracted" if retired else "active", source, pack(json.loads(vector or "null")), at)).lastrowid
                    self.db.execute("INSERT INTO memories_fts(rowid,terms) VALUES(?,?)", (new, " ".join(terms(content))))
                    mapped[old_id] = new
                    if previous in mapped:
                        self.db.execute("UPDATE memories SET status='superseded',superseded_by=? WHERE id=?", (new, mapped[previous]))
                if kind == "group":
                    # The earlier release kept its public impressions in notes. The
                    # group runtime now reads a bounded, separate group_notes table.
                    title = (settings.get("persona") or {}).get("owner_title", "")
                    recent = src.execute("SELECT id,content FROM notes WHERE retired=0 ORDER BY id DESC LIMIT 16").fetchall()
                    for old_id, content in reversed(recent):
                        note = " ".join(content.split())
                        if title:
                            note = note.replace(title, "").strip()
                        if note:
                            self.db.execute("""INSERT OR IGNORE INTO group_notes(chat_key,topic,note,updated)
                                        VALUES(?,?,?,?)""",(key, f"旧群印象 {old_id}",note[:60],at))
                for title, body, timestamp in src.execute("SELECT title,body,at FROM books ORDER BY id"):
                    if kind == "owner":
                        self.db.execute("INSERT INTO self_notes(trait,content,created) VALUES(?,?,?)", (title,body,timestamp))
                    else:
                        self.db.execute("INSERT INTO desktop_legacy_state VALUES(?,?,?)", (key,"book",json.dumps([title,body,timestamp],ensure_ascii=False)))
                for table, column in (("repairs", "note"), ("psyche", "data")):
                    self.db.executemany("INSERT INTO desktop_legacy_state VALUES(?,?,?)",
                                        ((key,table,row[0]) for row in src.execute(f"SELECT {column} FROM {table}")))
                self.db.execute("INSERT INTO desktop_imports VALUES(?)", (legacy,))
        self.import_metrics()

    def import_metrics(self):
        db = self.db
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if db.execute("SELECT 1 FROM desktop_imports WHERE scope='metrics'").fetchone():
            return
        with self.transaction():
            if db.execute("SELECT 1 FROM desktop_imports WHERE scope='metrics'").fetchone():
                return
            if "tokens" in tables:
                db.execute("""INSERT INTO token_usage(created,provider,model,requested_model,purpose,chat_kind,
                    prompt_tokens,cached_tokens,completion_tokens,reasoning_tokens,total_tokens,elapsed_ms,usage_reported)
                    SELECT at,'legacy','未记录','未记录',
                        CASE WHEN purpose IN ('owner_direct','friend_direct') THEN 'private_chat'
                             WHEN purpose='vision' THEN 'vision_relay' WHEN purpose='voice' THEN 'asr' ELSE purpose END,
                        CASE WHEN purpose IN ('owner_direct','friend_direct','hippocampus') THEN 'private'
                             WHEN purpose IN ('group_direct','group_ambient','group_notes') THEN 'group' ELSE 'unknown' END,
                        coalesce(prompt,0),coalesce(cached,0),coalesce(output,0),0,coalesce(prompt,0)+coalesce(output,0),0,
                        coalesce(prompt,0)+coalesce(output,0)>0 FROM tokens ORDER BY id""")
            if "traces" in tables:
                for uid, at, ms in db.execute("SELECT turn,min(at),max(ms) FROM traces GROUP BY turn ORDER BY min(id)"):
                    events = [{"stage":stage, "offset_ms":offset, "data":{}} for stage, offset in db.execute(
                        "SELECT stage,ms FROM traces WHERE turn=? ORDER BY id", (uid,))]
                    db.execute("""INSERT OR IGNORE INTO neural_traces(uid,chat_key,track,started,elapsed_ms,outcome,events)
                        VALUES(?,?, 'legacy',?,?, 'imported',?)""", (uid,"legacy",at,ms,json.dumps(events,ensure_ascii=False)))
            db.execute("INSERT INTO desktop_imports VALUES('metrics')")

    def manual_source(self, key, at, label="控制台手工记忆"):
        # Mark this provenance explicitly, without putting an invented bot reply in the live epoch.
        return self.db.execute("""INSERT INTO messages(chat_key,epoch,role,content,delivery_status,created)
                  VALUES(?,0,'assistant',?,'sent',?)""", (key,label,at)).lastrowid

    def edit_memory(self, key, ident, content=None, vector=None):
        with self.transaction():
            self.connect(key, key)
            if ident is not None and not self.db.execute("SELECT 1 FROM memories WHERE id=? AND scope_key=? AND status='active'",
                                                        (ident,key)).fetchone():
                raise ValueError("找不到有效记忆")
            if content is None:
                if ident is None: raise ValueError("缺少记忆编号")
                self.db.execute("UPDATE memories SET status='retracted' WHERE id=? AND scope_key=?", (ident,key))
                return
            same = self.db.execute("SELECT id FROM memories WHERE content=? AND scope_key=? AND status='active'",(content,key)).fetchone()
            if same:
                if same[0] == ident: return
                raise ValueError("库中已有相同内容")
            at = time()
            source = self.manual_source(key,at)
            new = self.add_memory(key,source,"fact","手工记忆",content,vector,at)
            if ident is not None:
                self.db.execute("UPDATE memories SET status='superseded',superseded_by=? WHERE id=? AND scope_key=?", (new,ident,key))

    def backup(self):
        backup_dir = self.folder / "backups"
        backup_dir.mkdir(exist_ok=True)
        name = "companion-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8] + ".zip"
        sources = [self.folder / "companion.db", *sorted(self.folder.glob("profiles/*/companion.db")),
                   *sorted(self.folder.glob("drawers/*.sqlite"))]
        with TemporaryDirectory(dir=backup_dir) as staging:
            archive = Path(staging) / name
            with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
                for source in sources:
                    if not source.is_file(): continue
                    snapshot = Path(staging) / "snapshot.sqlite"
                    with closing(readonly(source)) as src, closing(sqlite3.connect(snapshot)) as dst:
                        src.backup(dst)
                        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                            raise ValueError("数据库快照校验失败")
                    bundle.write(snapshot,source.relative_to(self.folder).as_posix())
                    snapshot.unlink()
            archive.replace(backup_dir / name)
        return name

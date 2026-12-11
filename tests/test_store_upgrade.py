"""Upgrade fixtures use the released table shapes, with synthetic conversations only."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from companion.config import DEFAULT
from companion.engine import DesktopStore


DRAWER = """
CREATE TABLE turns(id INTEGER PRIMARY KEY, role TEXT, text TEXT);
CREATE TABLE notes(id INTEGER PRIMARY KEY, content TEXT, vector TEXT, supersedes INTEGER, retired INTEGER DEFAULT 0);
CREATE UNIQUE INDEX active_note_content ON notes(content) WHERE retired=0;
CREATE VIRTUAL TABLE idx USING fts5(terms);
CREATE TABLE repairs(id INTEGER PRIMARY KEY, note TEXT UNIQUE);
CREATE TABLE books(id INTEGER PRIMARY KEY, title TEXT, body TEXT, at REAL);
CREATE TABLE psyche(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT);
"""


class PortableUpgrade(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder/"drawers").mkdir()
        self.owner = "private:1"
        self.settings = {**DEFAULT,"owner":"1","groups":["3"],"friends":["2"]}
        with closing(sqlite3.connect(self.folder/"companion.db")) as db,db:
            db.executescript("""
                CREATE TABLE tokens(id INTEGER PRIMARY KEY,at REAL,purpose TEXT,prompt INTEGER,output INTEGER,cached INTEGER);
                CREATE TABLE traces(id INTEGER PRIMARY KEY,at REAL,turn TEXT,stage TEXT,ms INTEGER);
            """)
            db.executemany("INSERT INTO tokens(at,purpose,prompt,output,cached) VALUES(?,?,?,?,?)",
                           [(10.,"owner_direct",11,7,5),(21.,"group_ambient",9,3,4)])
            db.executemany("INSERT INTO traces(at,turn,stage,ms) VALUES(?,?,?,?)",[
                (10.,"first","入站聚拢",2),(11.,"second","入站聚拢",3),
                (12.,"first","回执送达",11),(13.,"first","长期记忆整理",47)])
        self.drawer("owner:1",[
            ("桂花茶",None,1),("改成茉莉茶",1,1),("还是桂花茶",2,0),("单独撤回的便条",None,1)])
        self.drawer("friend:2",[("喜欢玻璃风铃",None,0)])
        self.drawer("group:3",[("旧读书会安排",None,1),("本周日讨论散文",1,0)])
        self.drawer("friend:4",[("研究天文台",None,0)])

    def drawer(self,scope,notes):
        path=self.folder/"drawers"/(hashlib.sha256(scope.encode()).hexdigest()+".sqlite")
        with closing(sqlite3.connect(path)) as db,db:
            db.executescript(DRAWER)
            for i,(content,prev,retired) in enumerate(notes,1):
                db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",(i,content,"[1.0,0.0]",prev,retired))
                db.execute("INSERT INTO idx(rowid,terms) VALUES(?,?)",(i,content))
            db.executemany("INSERT INTO turns(role,text) VALUES(?,?)",[
                ("user",scope+" 的旧来信"),("assistant",scope+" 的旧回复")])
            db.execute("INSERT INTO books VALUES(1,?,?,?)",(scope+" 书签","沿河车站",9.5))
            db.execute("INSERT INTO repairs VALUES(1,?)",("旧修正 "+scope,))
            db.execute("INSERT INTO psyche VALUES(1,?)",(json.dumps({"trust":0.7,"closeness":0.6}),))
        return path

    def test_links_scope_books_live_group_impressions_and_legacy_archive(self):
        with closing(DesktopStore(self.folder,self.settings)) as store:
            self.assertEqual(store.recent_transcript(self.owner),
                [{"role":"user","content":"owner:1 的旧来信"},{"role":"assistant","content":"owner:1 的旧回复"}])
            links=store.db.execute("SELECT id,content,status,superseded_by FROM memories WHERE scope_key=? ORDER BY id",
                                    (self.owner,)).fetchall()
            self.assertEqual([r["status"] for r in links],["superseded","superseded","active","retracted"])
            self.assertEqual([r["superseded_by"] for r in links],[links[1]["id"],links[2]["id"],None,None])
            self.assertEqual([r.content for r in store.recall(self.owner,"桂花茶")],["还是桂花茶"])
            self.assertEqual(store.recall(self.owner,"不相关",[1.,0.])[0].cosine,1.)
            self.assertEqual([r["content"] for r in store.active("private:2")],["喜欢玻璃风铃"])
            self.assertEqual(store.recall("private:2","桂花茶"),[])
            self.assertEqual(store.db.execute("SELECT trait,content,created FROM self_notes").fetchall()[0][:],
                             ("owner:1 书签","沿河车站",9.5))
            self.assertEqual([r["note"] for r in store.group_impressions("group:3")],["本周日讨论散文"])
            self.assertNotIn("导入旧版",str(store.group_history("group:3",None,24)))
            archive=store.db.execute("SELECT kind,payload FROM desktop_legacy_state WHERE scope=?",("private:2",)).fetchall()
            notes={r["kind"]:r["payload"] for r in archive}
            self.assertEqual(json.loads(notes["book"]),["friend:2 书签","沿河车站",9.5])
            self.assertEqual(notes["repairs"],"旧修正 friend:2")
            self.assertEqual(json.loads(notes["psyche"])["trust"],.7)
            self.assertEqual(store.db.execute("PRAGMA foreign_key_check").fetchall(),[])

    def test_ledger_order_idempotence_late_authorization_and_new_owner(self):
        original={p:p.read_bytes() for p in (self.folder/"drawers").glob("*.sqlite")}
        def counts(store):
            return tuple(store.db.execute("SELECT count(*) FROM "+table).fetchone()[0] for table in
                ("messages","memories","memories_fts","self_notes","desktop_legacy_state","token_usage","neural_traces","group_notes"))
        with closing(DesktopStore(self.folder,self.settings)) as store:
            first_counts=counts(store)
            store.import_drawers(self.settings)
            self.assertEqual(counts(store),first_counts)
            self.assertEqual(store.active("private:4"),[])
            tokens=[tuple(r) for r in store.db.execute(
                "SELECT purpose,chat_kind,prompt_tokens,cached_tokens,completion_tokens,total_tokens FROM token_usage ORDER BY id")]
            self.assertEqual(tokens,[("private_chat","private",11,5,7,18),("group_ambient","group",9,4,3,12)])
            traces=store.db.execute("SELECT uid,started,elapsed_ms,events FROM neural_traces ORDER BY id").fetchall()
            self.assertEqual([r[0] for r in traces],["first","second"])
            self.assertEqual(traces[0][1:3], (10.,47.))
            self.assertEqual([(e["stage"],e["offset_ms"]) for e in json.loads(traces[0]["events"])],
                             [("入站聚拢",2),("回执送达",11),("长期记忆整理",47)])
            first_path=store.path
        with closing(DesktopStore(self.folder,self.settings)) as reopened:
            self.assertEqual(counts(reopened),first_counts)
            reopened.import_drawers({**self.settings,"friends":["2","4"]})
            self.assertEqual([r.content for r in reopened.recall("private:4","天文台")],["研究天文台"])
            extra_counts=counts(reopened)
            reopened.import_drawers({**self.settings,"friends":["2","4"]})
            self.assertEqual(counts(reopened),extra_counts)
        with closing(DesktopStore(self.folder,{**self.settings,"owner":"8"})) as another:
            self.assertNotEqual(another.path,first_path)
            self.assertFalse(any(counts(another)))
            another.edit_memory("private:2",None,"新主人独有的笔记")
        with closing(DesktopStore(self.folder,self.settings)) as returned:
            self.assertEqual(counts(returned),extra_counts)
            self.assertEqual(returned.recall("private:2","新主人"),[])
        self.assertTrue(all(p.read_bytes()==data for p,data in original.items()))

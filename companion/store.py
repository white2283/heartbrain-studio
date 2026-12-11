from contextlib import contextmanager, nullcontext
import json
import math
import re
import sqlite3
import struct

from . import psychology as psy
from .models import Appraisal, Hit


INBOUND_SCHEMA = """CREATE TABLE IF NOT EXISTS inbound(chat_key TEXT,qq_message_id TEXT,mid INTEGER REFERENCES messages,
 status TEXT DEFAULT 'received',fragment TEXT NOT NULL DEFAULT '',PRIMARY KEY(chat_key,qq_message_id));"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS token_usage(
 id INTEGER PRIMARY KEY, created REAL NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
 requested_model TEXT NOT NULL, purpose TEXT NOT NULL, chat_kind TEXT NOT NULL, turn_uid TEXT,
 usage_reported INTEGER NOT NULL DEFAULT 1,
 prompt_tokens INTEGER NOT NULL, cached_tokens INTEGER NOT NULL, completion_tokens INTEGER NOT NULL,
 reasoning_tokens INTEGER NOT NULL, total_tokens INTEGER NOT NULL, elapsed_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS token_usage_time ON token_usage(created,provider);
CREATE INDEX IF NOT EXISTS token_usage_turn ON token_usage(turn_uid);
CREATE TABLE IF NOT EXISTS neural_traces(
 id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL, chat_key TEXT NOT NULL, track TEXT NOT NULL,
 started REAL NOT NULL, elapsed_ms REAL DEFAULT 0, outcome TEXT DEFAULT 'running', mid INTEGER,
 events TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS trace_message ON neural_traces(mid);
CREATE TRIGGER IF NOT EXISTS trim_traces AFTER INSERT ON neural_traces BEGIN
 DELETE FROM neural_traces WHERE id <= (SELECT id FROM neural_traces ORDER BY id DESC LIMIT 1 OFFSET 240);
END;
CREATE TABLE IF NOT EXISTS trace_stats(day TEXT,metric TEXT,bucket INTEGER,n INTEGER NOT NULL,
 PRIMARY KEY(day,metric,bucket));
CREATE TABLE IF NOT EXISTS console_sessions(digest TEXT PRIMARY KEY,expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS conversations(
 chat_key TEXT PRIMARY KEY, profile_id TEXT NOT NULL, epoch INTEGER NOT NULL DEFAULT 1,
 working_state_json TEXT NOT NULL DEFAULT '{}', last_user_at REAL, last_bot_at REAL);
CREATE TABLE IF NOT EXISTS messages(
 id INTEGER PRIMARY KEY, chat_key TEXT NOT NULL REFERENCES conversations, epoch INTEGER NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('user','assistant')), content TEXT NOT NULL, inner_sense TEXT NOT NULL DEFAULT '',
 delivery_status TEXT NOT NULL CHECK(delivery_status IN ('received','pending','sent','partial','failed','unknown')),
 parent_id INTEGER REFERENCES messages, created REAL NOT NULL, cold_status TEXT, image_summary TEXT NOT NULL DEFAULT '',
 CHECK((role='user')=(delivery_status='received')));
CREATE INDEX IF NOT EXISTS timeline ON messages(chat_key,epoch,id);
CREATE TABLE IF NOT EXISTS memories(
 id INTEGER PRIMARY KEY, scope_key TEXT NOT NULL REFERENCES conversations, kind TEXT NOT NULL
 CHECK(kind IN ('preference','fact','episode','contrast_case')), topic TEXT NOT NULL, content TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','superseded','retracted')),
 superseded_by INTEGER REFERENCES memories, source_id INTEGER NOT NULL REFERENCES messages,
 embedding_blob BLOB, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS active_memory ON memories(scope_key,status,kind,topic);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(terms);
CREATE TABLE IF NOT EXISTS episodes(
 message_id INTEGER PRIMARY KEY REFERENCES messages, chat_key TEXT NOT NULL REFERENCES conversations,
 created REAL NOT NULL, valid INTEGER NOT NULL DEFAULT 1, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS repairs(
 target_id INTEGER PRIMARY KEY REFERENCES messages, chat_key TEXT NOT NULL REFERENCES conversations,
 opened_by INTEGER NOT NULL REFERENCES messages, resolved_by INTEGER REFERENCES messages);
CREATE TABLE IF NOT EXISTS psychology_state(profile_id TEXT PRIMARY KEY, updated REAL NOT NULL, state_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS model_tuning(endpoint TEXT,model TEXT,ordinary_effort TEXT NOT NULL
 CHECK(ordinary_effort IN ('low','none')),PRIMARY KEY(endpoint,model));
CREATE TABLE IF NOT EXISTS delivery_receipts(mid INTEGER REFERENCES messages,bubble INTEGER,qq_message_id TEXT,
 PRIMARY KEY(mid,bubble));
CREATE TABLE IF NOT EXISTS drawing_jobs(id INTEGER PRIMARY KEY,chat_key TEXT NOT NULL,status TEXT NOT NULL,
 image BLOB,expires REAL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reminders(id INTEGER PRIMARY KEY,chat_key TEXT NOT NULL,text TEXT NOT NULL,
 due REAL NOT NULL,repeat TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'active');
CREATE TABLE IF NOT EXISTS reminder_runs(task_id INTEGER REFERENCES reminders,due REAL,status TEXT NOT NULL,
 mid INTEGER REFERENCES messages,PRIMARY KEY(task_id,due));
CREATE TABLE IF NOT EXISTS poke_times(chat_key TEXT PRIMARY KEY,at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS proactive_runs(id INTEGER PRIMARY KEY,chat_key TEXT NOT NULL,kind TEXT NOT NULL,
 status TEXT NOT NULL,started REAL NOT NULL,finished REAL,mid INTEGER REFERENCES messages,model TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_pulse ON proactive_runs(chat_key) WHERE status IN ('evaluating','executing');
CREATE TABLE IF NOT EXISTS inquiries(id INTEGER PRIMARY KEY,topic TEXT,question TEXT,status TEXT,findings TEXT,
 updated REAL,query TEXT,source TEXT,scientific_name TEXT DEFAULT '',find_text TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS self_notes(id INTEGER PRIMARY KEY,trait TEXT,content TEXT,created REAL);
CREATE TABLE IF NOT EXISTS group_digests(id INTEGER PRIMARY KEY,room TEXT,created REAL,status TEXT,note TEXT,model TEXT);
CREATE TABLE IF NOT EXISTS group_observations(id INTEGER PRIMARY KEY,room TEXT,event TEXT,member TEXT,
 summary TEXT,has_image INTEGER,addressed INTEGER,reply_to TEXT,created REAL,recalled INTEGER DEFAULT 0,
 digest INTEGER REFERENCES group_digests,UNIQUE(room,event));
CREATE TABLE IF NOT EXISTS group_window(chat_key TEXT,qq_message_id TEXT,mid INTEGER UNIQUE REFERENCES messages,
 actor_id TEXT,speaker TEXT,reply_to_qq_id TEXT,recalled INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(chat_key,qq_message_id));
CREATE TABLE IF NOT EXISTS group_activity(chat_key TEXT,kind TEXT,actor TEXT,at REAL,cursor INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS group_activity_time ON group_activity(chat_key,kind,at);
CREATE TABLE IF NOT EXISTS group_notes(id INTEGER PRIMARY KEY,chat_key TEXT NOT NULL CHECK(chat_key LIKE 'group:%'),topic TEXT NOT NULL,note TEXT NOT NULL,updated REAL NOT NULL,UNIQUE(chat_key,topic));
CREATE TABLE IF NOT EXISTS group_affect_events(
 id INTEGER PRIMARY KEY,
 chat_key TEXT NOT NULL CHECK(chat_key LIKE 'group:%'),
 kind TEXT NOT NULL CHECK(kind IN ('owner_warmth','group_loved','group_ignored','group_shushed','group_scolded')),
 levels_json TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
 vent_status TEXT NOT NULL DEFAULT 'none' CHECK(vent_status IN ('none','pending','vented','expired')));
CREATE INDEX IF NOT EXISTS group_affect_time ON group_affect_events(created DESC,vent_status);
CREATE INDEX IF NOT EXISTS group_notes_room ON group_notes(chat_key,updated DESC);
""" + INBOUND_SCHEMA


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def terms(text):
    tokens = []
    for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text.lower()):
        if part.isascii() or len(part) == 1:
            tokens.append(part)
        else:
            tokens.extend(part[i:i+2] for i in range(len(part)-1))
    return tokens


def pack(vector):
    return struct.pack(f"<{len(vector)}f", *vector) if vector else None


def cosine(query, blob):
    if not query or not blob or len(blob) != 4*len(query):
        return None
    other = struct.unpack(f"<{len(query)}f", blob)
    denom = math.sqrt(sum(x*x for x in query)*sum(x*x for x in other))
    return sum(a*b for a,b in zip(query, other))/denom if denom else None


class CompanionStore:
    def __init__(self, path):
        self.path = path
        self.owner_key = ""
        self.bot_name = "阿獭"
        self.owner_title = "主人"
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        if "usage_reported" not in {r[1] for r in self.db.execute("PRAGMA table_info(token_usage)")}:
            self.db.execute("ALTER TABLE token_usage ADD COLUMN usage_reported INTEGER NOT NULL DEFAULT 1")
        for col in ("scientific_name","find_text"):
            if col not in {r[1] for r in self.db.execute("PRAGMA table_info(inquiries)")}:
                self.db.execute(f"ALTER TABLE inquiries ADD COLUMN {col} TEXT DEFAULT ''")
        if "image_summary" not in {r[1] for r in self.db.execute("PRAGMA table_info(messages)")}:
            with self.transaction():
                self.db.execute("ALTER TABLE messages ADD COLUMN image_summary TEXT NOT NULL DEFAULT ''")
                if "image_summary" in {r[1] for r in self.db.execute("PRAGMA table_info(inbound)")}:
                    self.db.execute("""UPDATE messages SET image_summary=(SELECT image_summary FROM inbound WHERE mid=messages.id)
                        WHERE id IN (SELECT mid FROM inbound WHERE image_summary!='' AND status='received')""")
                    self.db.execute("UPDATE inbound SET image_summary='' WHERE image_summary!=''")
        if "fragment" not in {r[1] for r in self.db.execute("PRAGMA table_info(inbound)")}:
            with self.transaction():
                self.db.execute("ALTER TABLE inbound RENAME TO inbound_single")
                self.db.execute(INBOUND_SCHEMA)
                self.db.execute("""INSERT INTO inbound(chat_key,qq_message_id,mid,status,fragment)
                    SELECT i.chat_key,i.qq_message_id,i.mid,i.status,COALESCE(m.content,'') FROM inbound_single i
                    LEFT JOIN messages m ON m.id=i.mid""")
                self.db.execute("DROP TABLE inbound_single")
        if "evidence" not in {r[1] for r in self.db.execute("PRAGMA table_info(inquiries)")}:
            self.db.execute("ALTER TABLE inquiries ADD COLUMN evidence TEXT DEFAULT ''")
        self.db.execute("CREATE INDEX IF NOT EXISTS inbound_turn ON inbound(mid)")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 2:
            with self.transaction():
                keys = self.db.execute("SELECT DISTINCT chat_key FROM episodes").fetchall()
                for (key,) in keys:
                    self._replay_relief(key)
                for key, at in self.db.execute("""SELECT min(chat_key),updated FROM conversations
                    JOIN psychology_state USING(profile_id) GROUP BY profile_id""").fetchall():
                    self.save_psyche(key, at)
                self.db.execute("PRAGMA user_version=2")

    def close(self):
        self.db.close()

    def default_effort(self, endpoint, model):
        row = self.db.execute("SELECT ordinary_effort FROM model_tuning WHERE endpoint=? AND model=?",
                              (endpoint,model)).fetchone()
        return row[0] if row else "low"

    def save_effort(self, endpoint, model, effort):
        self.db.execute("INSERT OR REPLACE INTO model_tuning VALUES(?,?,?)",(endpoint,model,effort))

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def connect(self, key, profile):
        self.db.execute("INSERT OR IGNORE INTO conversations(chat_key,profile_id) VALUES(?,?)", (key,profile))

    def conversation(self, key):
        return self.db.execute("SELECT * FROM conversations WHERE chat_key=?", (key,)).fetchone()

    def working(self, key, now):
        data = json.loads(self.conversation(key)["working_state_json"])
        return data if 0 <= now-data.get("topic_touched_at", -1e20) <= 86400 else {}

    def new_epoch(self, key):
        self.db.execute("UPDATE conversations SET epoch=epoch+1, working_state_json='{}' WHERE chat_key=?", (key,))

    def receive(self, key, content, now, qq_id=None, *, fragments=()):
        with self.transaction():
            row = self.conversation(key)
            mid = self.db.execute("""INSERT INTO messages(chat_key,epoch,role,content,delivery_status,created)
                        VALUES(?,?,'user',?,'received',?)""", (key,row["epoch"],content,now)).lastrowid
            self.db.execute("UPDATE conversations SET last_user_at=? WHERE chat_key=?", (now,key))
            if qq_id is not None:
                fragments = [(qq_id,content)]
            self.db.executemany("INSERT INTO inbound(chat_key,qq_message_id,mid,fragment) VALUES(?,?,?,?)",
                                [(key,str(q),mid,t) for q,t in fragments])
            return mid

    def outgoing(self,key,text,now):
        return self.db.execute("""INSERT INTO messages(chat_key,epoch,role,content,delivery_status,created)
            SELECT chat_key,epoch,'assistant',?,'pending',? FROM conversations WHERE chat_key=?""",
            (text,now,key)).lastrowid

    def recalled(self,key,qq_id):
        if key.startswith("group:"):
            return bool(self.db.execute("SELECT 1 FROM group_window WHERE chat_key=? AND qq_message_id=? AND recalled=1",
                                        (key,str(qq_id))).fetchone())
        return bool(self.db.execute("SELECT 1 FROM inbound WHERE chat_key=? AND qq_message_id=? AND status='recalled'",
                                    (key,str(qq_id))).fetchone())

    def image_note(self,mid,note):
        clean = " ".join((note or "").split())[:40]
        if not clean:
            return
        self.db.execute("""UPDATE messages SET image_summary=? WHERE id=?
            AND NOT EXISTS(SELECT 1 FROM inbound i WHERE i.mid=messages.id AND i.status='recalled')
            AND NOT EXISTS(SELECT 1 FROM group_window g WHERE g.mid=messages.id AND g.recalled=1)""",
            ("[图片："+clean+"]",mid))

    def recall_inbound(self,key,qq_id,now):
        with self.transaction():
            self.db.execute("""INSERT INTO inbound(chat_key,qq_message_id,status) VALUES(?,?,'recalled')
                ON CONFLICT(chat_key,qq_message_id) DO UPDATE SET status='recalled', fragment=''""",(key,str(qq_id)))
            mid = self.db.execute("SELECT mid FROM inbound WHERE chat_key=? AND qq_message_id=?",(key,str(qq_id))).fetchone()[0]
            if mid is None:
                return
            remaining = self.db.execute("SELECT fragment FROM inbound WHERE mid=? AND status='received' ORDER BY rowid",(mid,))
            self.db.execute("UPDATE messages SET content=?,image_summary='' WHERE id=?",("\n".join(r[0] for r in remaining),mid))
            replies = "SELECT id FROM messages WHERE parent_id=?"
            self.db.execute("UPDATE memories SET status='retracted' WHERE source_id IN ("+replies+")",(mid,))
            self.db.execute("UPDATE episodes SET valid=0 WHERE message_id IN ("+replies+")",(mid,))
            self.db.execute("DELETE FROM repairs WHERE opened_by IN ("+replies+")",(mid,))
            self.db.execute("UPDATE conversations SET working_state_json='{}' WHERE chat_key=?",(key,))
            self._replay_relief(key)
            self.save_psyche(key,now)

    def draft(self, key, parent, content, inner, now):
        cur = self.db.execute("""INSERT INTO messages(chat_key,epoch,role,content,inner_sense,
                    delivery_status,parent_id,created) SELECT chat_key,epoch,'assistant',?,?,'pending',id,?
                    FROM messages WHERE id=? AND chat_key=? AND role='user'""", (content,inner,now,parent,key))
        if cur.rowcount != 1:
            raise ValueError("找不到这轮来信")
        return cur.lastrowid

    def delivered(self, key, mid, status, now, visible=None):
        if status not in ("sent", "partial", "failed", "unknown") or (status == "partial" and not visible):
            raise ValueError("送达状态或已送达正文缺失")
        with self.transaction():
            changed = self.db.execute("""UPDATE messages SET delivery_status=?, content=COALESCE(?,content),
                    cold_status=? WHERE id=? AND chat_key=? AND delivery_status='pending'""",
                    (status, visible, "queued" if status=="sent" else None, mid, key)).rowcount
            if changed and status in ("sent", "partial"):
                self.db.execute("UPDATE conversations SET last_bot_at=? WHERE chat_key=?", (now,key))
        return bool(changed)

    def group_receive(self,key,qq,actor,speaker,ref,text,now):
        with self.transaction():
            inserted = self.db.execute("""INSERT OR IGNORE INTO group_window(chat_key,qq_message_id,actor_id,speaker,reply_to_qq_id)
                     VALUES(?,?,?,?,?)""",(key,qq,actor,speaker,ref))
            if not inserted.rowcount:
                return None
            self.connect(key,key)
            mid = self.db.execute("""INSERT INTO messages(chat_key,epoch,role,content,delivery_status,created,cold_status)
                SELECT chat_key,epoch,'user',?,'received',?,'group' FROM conversations WHERE chat_key=?""",(text,now,key)).lastrowid
            self.db.execute("UPDATE group_window SET mid=? WHERE chat_key=? AND qq_message_id=?",(mid,key,qq))
            self.db.execute("UPDATE conversations SET last_user_at=? WHERE chat_key=?",(now,key))
        return mid

    def group_receipt(self,key,qq):
        return qq is not None and not self.recalled(key,qq) and bool(self.db.execute(
            """SELECT 1 FROM delivery_receipts d JOIN messages m ON m.id=d.mid
               WHERE m.chat_key=? AND d.qq_message_id=?""",(key,str(qq))).fetchone())

    def group_recall(self,key,qq):
        with self.transaction():
            self.db.execute("""INSERT INTO group_window(chat_key,qq_message_id,recalled) VALUES(?,?,1)
                ON CONFLICT(chat_key,qq_message_id) DO UPDATE SET recalled=1""",(key,qq))
            self.db.execute("""UPDATE messages SET content='',image_summary='',inner_sense='' WHERE chat_key=?
                AND (id=(SELECT mid FROM group_window WHERE chat_key=? AND qq_message_id=?)
                OR id IN (SELECT mid FROM delivery_receipts WHERE qq_message_id=?)
                OR id IN (SELECT mid FROM inbound WHERE chat_key=? AND qq_message_id=?))""",(key,key,qq,qq,key,qq))
            self.db.execute("UPDATE inbound SET fragment='',status='recalled' WHERE chat_key=? AND qq_message_id=?",(key,qq))

    def group_quote(self,key,qq):
        if self.recalled(key,qq):
            return ""
        inbound=self.db.execute("""SELECT m.content FROM group_window g JOIN messages m ON m.id=g.mid
                   WHERE g.chat_key=? AND g.qq_message_id=? AND g.recalled=0""",(key,str(qq))).fetchone()
        if inbound:
            return inbound[0][:400]
        row=self.db.execute("""SELECT m.content,d.bubble FROM delivery_receipts d JOIN messages m ON m.id=d.mid
                   WHERE m.chat_key=? AND d.qq_message_id=?""",(key,str(qq))).fetchone()
        if row:
            bubbles=row[0].split("\n\n")
            if 0<=row[1]<len(bubbles):
                return bubbles[row[1]][:400]
        return ""

    def group_history(self,key,before,limit):
        rows=self.db.execute("""SELECT m.role,m.content,m.image_summary,g.speaker,g.reply_to_qq_id,r.speaker AS quoted
            FROM messages m LEFT JOIN group_window g ON g.mid=m.id
            LEFT JOIN group_window r ON r.chat_key=g.chat_key AND r.qq_message_id=g.reply_to_qq_id AND r.recalled=0
            WHERE m.chat_key=? AND m.epoch>0 AND m.id<? AND m.content!='' AND m.delivery_status IN ('received','sent','partial')
            AND COALESCE(g.recalled,0)=0 ORDER BY m.id DESC LIMIT ?""",(key,before or 2**63-1,min(limit,24))).fetchall()
        history=[]
        for row in reversed(rows):
            body=row["content"]
            if row["role"]=="user":
                target=row["quoted"] or (self.bot_name if self.group_receipt(key,row["reply_to_qq_id"]) else "")
                name=(row["speaker"] or "群友")+(" 回复 "+target if target else "")
                body=f"[{name}]：{body}"+(" "+row["image_summary"] if row["image_summary"] else "")
            history.append(dict(role=row["role"],content=body))
        return history

    def recent_transcript(self, key, *, before=None, limit=20, epoch=None):
        if key.startswith("group:"):
            return self.group_history(key,before,limit)
        epoch = self.conversation(key)["epoch"] if epoch is None else epoch
        rows = self.db.execute("""SELECT role,content||CASE WHEN image_summary!='' THEN char(10)||image_summary ELSE '' END
             FROM messages m WHERE m.chat_key=? AND epoch=? AND id<?
             AND (m.role='user' AND content!='' OR NOT EXISTS(
                 SELECT 1 FROM inbound x WHERE x.mid IN(m.id,m.parent_id) AND x.status='recalled'))
             AND delivery_status IN ('received','sent','partial') ORDER BY id DESC LIMIT ?""",
             (key,epoch,before if before is not None else 2**63-1,limit)).fetchall()
        result = []
        for role, content in reversed(rows):
            if result and result[-1]["role"] == role:
                result[-1]["content"] += "\n"+content
            else:
                result.append(dict(role=role, content=content))
        return result

    def active(self, key, kind=None):
        return self.db.execute("""SELECT * FROM memories WHERE scope_key=? AND status='active'
                    AND (? IS NULL OR kind=?) ORDER BY id""", (key,kind,kind)).fetchall()

    def has_memories(self, key):
        return self.db.execute("SELECT 1 FROM memories WHERE scope_key=? AND status='active' LIMIT 1",
                               (key,)).fetchone() is not None

    def add_memory(self, key, source, kind, topic, content, vector, now, old=None):
        """在调用方的事务中写入，替换与索引随事件一起提交。"""
        if not self.db.in_transaction:
            raise RuntimeError("记忆写入需要事务")
        source_row = self.db.execute("SELECT 1 FROM messages WHERE id=? AND chat_key=? AND delivery_status='sent'",
                                     (source,key)).fetchone()
        if not source_row:
            raise ValueError("来源不是本会话已送达消息")
        existing = self.db.execute("""SELECT id FROM memories WHERE scope_key=? AND kind=? AND topic=?
                   AND content=? AND status='active' AND kind IN ('preference','fact')""",
                   (key,kind,topic,content)).fetchone()
        if existing:
            mid = existing["id"]
        else:
            mid = self.db.execute("""INSERT INTO memories(scope_key,kind,topic,content,source_id,embedding_blob,created)
                                 VALUES(?,?,?,?,?,?,?)""", (key,kind,topic,content,source,pack(vector),now)).lastrowid
            self.db.execute("INSERT INTO memories_fts(rowid,terms) VALUES(?,?)",
                            (mid," ".join(terms(topic+" "+content))))
        if kind == "preference":
            self.db.execute("""UPDATE memories SET status='superseded', superseded_by=? WHERE scope_key=?
                      AND status='active' AND kind='preference' AND id<>? AND (id=? OR topic=?)""",
                      (mid,key,mid,old,topic))
        return mid

    def recall(self, key, query, vector=None, limit=4):
        tokens = list(dict.fromkeys(terms(query)))[:128]
        ranks = {}
        if tokens:
            rows = self.db.execute("""SELECT m.id,bm25(memories_fts) AS rank FROM memories_fts
                JOIN memories m ON m.id=memories_fts.rowid WHERE memories_fts MATCH ?
                AND m.scope_key=? AND m.status='active' ORDER BY rank LIMIT 24""",
                (" OR ".join('"'+t+'"' for t in tokens),key))
            ranks = {r["id"]:1/(1+i*.3) for i,r in enumerate(rows)}
        hits = []
        for row in self.active(key):
            cos = cosine(vector,row["embedding_blob"])
            lex = ranks.get(row["id"],0.)
            if not lex and (cos is None or cos < .46):
                continue
            score = .72*max(0.,cos or 0.)+.28*lex if cos is not None else .65*lex
            hits.append(Hit(row["id"],row["topic"],row["content"],row["kind"],lex,cos,score))
        return sorted(hits, key=lambda h:(h.score,h.id), reverse=True)[:limit]

    def remember_episode(self, key, mid, now, appraisal, signal="", *, confirmed_misread=False):
        with nullcontext() if self.db.in_transaction else self.transaction():
            event = psy.episode(appraisal,signal,confirmed_misread=confirmed_misread)
            if self.owner_key and key == self.owner_key and self.conversation(key)["profile_id"] == self.owner_key:
                # Preserve the numeric appraisal context when old group events are later pruned.
                event["social_worry_at_appraisal"] = psy.mood(self.group_affect_pulses(now),now)["worry"]
            self.db.execute("INSERT INTO episodes(message_id,chat_key,created,payload) VALUES(?,?,?,?)",
                            (mid,key,now,dump(event)))
            self._replay_relief(key)

    def _replay_relief(self, key):
        # Keep the uncapped sum between events, just as mood() does before its final clamp.
        accumulated = last_at = 0.
        rows = self.db.execute("""SELECT message_id,created,payload FROM episodes WHERE chat_key=?
                AND valid=1 ORDER BY created,message_id""", (key,)).fetchall()
        for mid, at, raw in rows:
            event = json.loads(raw)
            accumulated *= 2 ** (-(at-last_at) / (3600 * psy.HALF_HOURS["worry"]))
            prior = min(1., accumulated + event.get("social_worry_at_appraisal", 0.0))
            appraisal = Appraisal.read(event["appraisal"])
            value = round(appraisal.relevance * psy.relief(appraisal, prior), 5)
            levels = event["levels"]
            if event.get("prior_worry") != prior or levels["relief"] != value:
                event["prior_worry"], levels["relief"] = prior, value
                self.db.execute("UPDATE episodes SET payload=? WHERE message_id=?", (dump(event),mid))
            accumulated += min(.40, levels["worry"])
            last_at = at

    def open_repairs(self, key):
        return [r[0] for r in self.db.execute(
            "SELECT target_id FROM repairs WHERE chat_key=? AND resolved_by IS NULL ORDER BY target_id", (key,))]

    def last_visible_reply(self, key):
        row = self.db.execute("""SELECT content FROM messages WHERE chat_key=? AND epoch>0 AND role='assistant'
            AND NOT EXISTS(SELECT 1 FROM inbound i WHERE i.mid=messages.parent_id AND i.status='recalled')
            AND delivery_status IN ('sent','partial') ORDER BY id DESC LIMIT 1""", (key,)).fetchone()
        return row[0] if row else ""

    def repair(self, key, source, target, action):
        row = self.db.execute("""SELECT id FROM messages WHERE id=? AND chat_key=?
                AND delivery_status='sent' AND id<?""", (target,key,source)).fetchone()
        if not row:
            return False
        if action == "open":
            self.db.execute("UPDATE episodes SET valid=0 WHERE chat_key=? AND message_id=?", (key,target))
            self._replay_relief(key)
            return bool(self.db.execute("INSERT OR IGNORE INTO repairs VALUES(?,?,?,NULL)",
                                        (target,key,source)).rowcount)
        if action == "resolve":
            return bool(self.db.execute("""UPDATE repairs SET resolved_by=? WHERE chat_key=?
                AND target_id=? AND resolved_by IS NULL""", (source,key,target)).rowcount)
        return False

    def record_group_affect(self, chat_key, kind, levels, now, summary="", vent_pending=False):
        row = self.db.execute("""INSERT INTO group_affect_events(chat_key,kind,levels_json,summary,created,vent_status)
            VALUES(?,?,?,?,?,?)""", (chat_key,kind,dump(levels),summary,now,"pending" if vent_pending else "none"))
        return row.lastrowid

    def group_affect_pulses(self, now):
        rows = self.db.execute("""SELECT created,levels_json FROM group_affect_events
            WHERE created BETWEEN ? AND ? ORDER BY created,id""", (now-72*3600,now))
        return [(at,json.loads(levels)) for at,levels in rows]

    def psyche(self, key, now):
        conv = self.conversation(key)
        # An older conversation can share a profile id. Owner contact and private
        # repairs must still be drawn exclusively from the bound conversation.
        owner_profile = self.owner_key and (key == self.owner_key or conv["profile_id"] == self.owner_key)
        scope_column = "c.chat_key" if owner_profile else "c.profile_id"
        scope = key if owner_profile else conv["profile_id"]
        records = [(r[0],json.loads(r[1])) for r in self.db.execute(f"""SELECT e.created,e.payload FROM episodes e
            JOIN conversations c USING(chat_key) WHERE e.valid=1 AND {scope_column}=? AND e.created<=?
            ORDER BY e.created,e.message_id""", (scope,now))]
        open_ids = [r[0] for r in self.db.execute(f"""SELECT target_id FROM repairs JOIN conversations c USING(chat_key)
                            WHERE {scope_column}=? AND resolved_by IS NULL ORDER BY target_id""", (scope,))]
        pulses = [(ts,ev["levels"]) for ts,ev in records]
        if self.owner_key and key == self.owner_key and conv["profile_id"] == self.owner_key:
            pulses.extend(self.group_affect_pulses(now))
        m = psy.mood(pulses,now)
        r = psy.relationship([ev for _,ev in records],open_ids)
        needs = psy.intrinsic(now,conv["last_bot_at"] or now,m,r)
        return dict(mood=m, relationship=r, open_repairs=open_ids, needs=needs)

    def save_psyche(self, key, now):
        self.db.execute("INSERT OR REPLACE INTO psychology_state VALUES(?,?,?)",
                        (self.conversation(key)["profile_id"],now,dump(self.psyche(key,now))))

    def retract_memory(self, key, mem_id):
        with self.transaction():
            cur = self.db.execute(
                "UPDATE memories SET status='retracted' WHERE id=? AND scope_key=? AND status='active'",
                (int(mem_id), key),
            )
            if cur.rowcount:
                self.db.execute("DELETE FROM memories_fts WHERE rowid=?", (int(mem_id),))
            return bool(cur.rowcount)

    def group_impressions(self, key, limit=8):
        if not key.startswith("group:"):
            return []
        return [
            dict(topic=r["topic"], note=r["note"])
            for r in self.db.execute(
                "SELECT topic,note FROM group_notes WHERE chat_key=? ORDER BY updated DESC,id DESC LIMIT ?",
                (key, limit),
            ).fetchall()
        ]

    def save_group_impressions(self, key, items, now, cap=16):
        if not key.startswith("group:"):
            raise ValueError("group_notes 仅允许 group: 会话")
        cleaned = []
        for item in items or ():
            if not isinstance(item, dict):
                continue
            topic = re.sub(r"\s+", " ", str(item.get("topic") or "")).strip()[:24]
            note = re.sub(r"\s+", " ", str(item.get("note") or "")).strip()
            if self.owner_title:
                note = note.replace(self.owner_title, "")
            note = note[:60]
            if len(topic) >= 2 and len(note) >= 4:
                cleaned.append((topic, note))
        if not cleaned:
            return 0
        with self.transaction():
            for topic, note in cleaned[:3]:
                self.db.execute(
                    """INSERT INTO group_notes(chat_key,topic,note,updated) VALUES(?,?,?,?)
                       ON CONFLICT(chat_key,topic) DO UPDATE SET note=excluded.note, updated=excluded.updated""",
                    (key, topic, note, now),
                )
            self.db.execute(
                """DELETE FROM group_notes WHERE chat_key=? AND id NOT IN (
                   SELECT id FROM group_notes WHERE chat_key=? ORDER BY updated DESC,id DESC LIMIT ?)""",
                (key, key, cap),
            )
        return len(cleaned[:3])

    def prune_group_history(self, now, keep_days=14, min_keep_per_group=30):
        cutoff = now - keep_days * 86400
        with self.transaction():
            self.db.execute("DELETE FROM group_affect_events WHERE created<?",(cutoff,))
            groups = [
                r[0]
                for r in self.db.execute(
                    "SELECT DISTINCT chat_key FROM messages WHERE chat_key LIKE 'group:%'"
                ).fetchall()
            ]
            deleted_msgs = 0
            for gkey in groups:
                keep_ids = {
                    r[0]
                    for r in self.db.execute(
                        "SELECT id FROM messages WHERE chat_key=? ORDER BY id DESC LIMIT ?",
                        (gkey, min_keep_per_group),
                    ).fetchall()
                }
                old_ids = [
                    r[0]
                    for r in self.db.execute(
                        "SELECT id FROM messages WHERE chat_key=? AND created<?",
                        (gkey, cutoff),
                    ).fetchall()
                    if r[0] not in keep_ids
                ]
                if not old_ids:
                    continue
                marks = ",".join("?" * len(old_ids))
                # Preserve Beijing day/hour counts for the 30-day dashboard before the group window expires.
                self.db.execute(f"""INSERT INTO trace_stats(day,metric,bucket,n)
                    SELECT date(created,'unixepoch','+8 hours'),
                           CASE role WHEN 'user' THEN 'archived_in' ELSE 'archived_group_out' END,
                           CAST(strftime('%H',created,'unixepoch','+8 hours') AS INTEGER), count(*)
                    FROM messages WHERE id IN ({marks}) AND created>=?
                    AND (role='user' OR delivery_status IN ('sent','partial')) GROUP BY 1,2,3
                    ON CONFLICT(day,metric,bucket) DO UPDATE SET n=n+excluded.n""",(*old_ids,now-31*86400))
                self.db.execute(f"DELETE FROM delivery_receipts WHERE mid IN ({marks})", old_ids)
                self.db.execute(f"DELETE FROM group_window WHERE mid IN ({marks})", old_ids)
                self.db.execute(f"DELETE FROM inbound WHERE mid IN ({marks})", old_ids)
                deleted_msgs += self.db.execute(f"DELETE FROM messages WHERE id IN ({marks})", old_ids).rowcount
            # Keep the latest cursor entry per (chat_key, kind) in group_activity
            self.db.execute("""INSERT INTO trace_stats(day,metric,bucket,n)
                SELECT date(at,'unixepoch','+8 hours'),'archived_chime',0,count(*) FROM group_activity
                WHERE kind='chime' AND at>=? AND at<? AND rowid NOT IN (
                    SELECT MAX(rowid) FROM group_activity GROUP BY chat_key,kind)
                GROUP BY 1 ON CONFLICT(day,metric,bucket) DO UPDATE SET n=n+excluded.n""",(now-31*86400,cutoff))
            self.db.execute("DELETE FROM trace_stats WHERE day<date(?,'unixepoch','+8 hours','-30 days')",(now,))
            deleted_act = self.db.execute(
                """DELETE FROM group_activity WHERE at<? AND rowid NOT IN (
                   SELECT MAX(rowid) FROM group_activity GROUP BY chat_key,kind)""",
                (cutoff,),
            ).rowcount
            self.db.execute("DELETE FROM group_observations WHERE created<?", (cutoff,))
            self.db.execute("DELETE FROM group_digests WHERE created<? AND id NOT IN (SELECT DISTINCT digest FROM group_observations WHERE digest IS NOT NULL)", (cutoff,))
        return {"deleted_group_messages": deleted_msgs, "deleted_group_activity": deleted_act}

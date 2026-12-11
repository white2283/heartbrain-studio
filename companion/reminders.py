import asyncio
from datetime import datetime, timedelta, timezone
from time import time
from .persona import current_persona

CST = timezone(timedelta(hours=8))


class Reminders:
    def __init__(self, store, clock=time):
        self.store, self.clock = store, clock
        self.db = store.db

    def recover(self):
        self.db.execute("UPDATE reminder_runs SET status='unknown' WHERE status='executing'")

    def manage(self, key, action, text="", when="", repeat="once", id=None):
        if action == "list":
            return [dict(id=r[0], text=r[1], when=datetime.fromtimestamp(r[2], CST).isoformat(), repeat=r[3])
                    for r in self.db.execute("SELECT id,text,due,repeat FROM reminders WHERE chat_key=? AND status='active' ORDER BY due", (key,))]
        if action == "cancel":
            changed = self.db.execute("UPDATE reminders SET status='cancelled' WHERE id=? AND chat_key=? AND status='active'", (id,key)).rowcount
            return {"cancelled":bool(changed)}
        if action != "create" or not text.strip() or len(text)>500 or repeat not in ("once","daily"):
            raise ValueError("提醒内容或周期不对")
        due = datetime.fromisoformat(when)
        if due.utcoffset()!=timedelta(hours=8) or due.timestamp() <= self.clock():
            raise ValueError("需要未来的北京时间")
        with self.store.transaction():
            active = self.db.execute("SELECT count(*) FROM reminders WHERE chat_key=? AND status='active'", (key,)).fetchone()[0]
            if active >= 20:
                raise ValueError("已经有二十条提醒啦")
            rid = self.db.execute("INSERT INTO reminders(chat_key,text,due,repeat) VALUES(?,?,?,?)",
                                  (key,text.strip(),due.timestamp(),repeat)).lastrowid
        return {"id":rid, "when":due.isoformat(), "text":text, "repeat":repeat}

    async def tick(self, send):
        now = self.clock()
        self.db.execute("UPDATE drawing_jobs SET image=NULL WHERE image IS NOT NULL AND expires<=?", (now,))
        for task in self.db.execute("SELECT * FROM reminders WHERE status='active' AND due<=? ORDER BY due", (now,)).fetchall():
            key, due, rid = task["chat_key"], task["due"], task["id"]
            with self.store.transaction():
                fresh = self.db.execute("SELECT 1 FROM reminders WHERE id=? AND status='active' AND due=?", (rid,due)).fetchone()
                if not fresh:
                    continue
                self.db.execute("INSERT INTO reminder_runs VALUES(?,?,'executing',NULL)", (rid,due))
                if task["repeat"]=="daily":
                    nxt = due + (int((now-due)//86400)+1)*86400
                    self.db.execute("UPDATE reminders SET due=? WHERE id=?", (nxt,rid))
                else:
                    self.db.execute("UPDATE reminders SET status='finished' WHERE id=?", (rid,))
            title = getattr(self.store, "owner_title", "") or current_persona().owner_title
            body = f"{title}，到提醒时间了："+task["text"]
            mid = self.store.outgoing(key, body, now)
            status, ids = await send(key, [[{"type":"text","data":{"text":body}}]])
            self.store.delivered(key,mid,status,self.clock())
            with self.store.transaction():
                self.db.execute("UPDATE messages SET cold_status='reminder' WHERE id=?", (mid,))
                self.db.executemany("INSERT INTO delivery_receipts VALUES(?,?,?)", [(mid,i,v) for i,v in enumerate(ids)])
                self.db.execute("UPDATE reminder_runs SET status=?,mid=? WHERE task_id=? AND due=?", (status,mid,rid,due))

    async def run(self, send):
        while True:
            await self.tick(send)
            await asyncio.sleep(1)

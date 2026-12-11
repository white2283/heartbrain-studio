import asyncio
import json
import logging
from time import perf_counter

from .models import Appraisal, strip_internal
from .persona import current_persona
from .store import dump
from .telemetry import Trace, elapsed
from .usage import account


log = logging.getLogger(__name__)
INSTRUCTIONS = """你在聊天结束后整理两人的记忆。返回一个 JSON 对象。
working_topic: {topic:当前还在聊的具体事情, continues:是否承接原话题,
suggestion:{character}刚给的具体建议或承诺（没有写空串）, unfinished:仍悬着的事的字符串数组}。
memory_ops: 数组。普通问候、饭后犯困、单轮夸奖、表态、眼前物品、纯吐槽、猜谜、一次性要求一律 []。
只有明确持续的个人偏好或约定、长期个人事实、值得在将来重提的共同大事才存。
每项 {kind:preference/fact/episode, topic:具体且稳定的主题名, content:一条完整的有效版本（保留真实条件）,
basis:standing_preference/personal_fact/shared_milestone, quote:本轮来信中直接支持的连续原话, supersedes_id:旧ID或null}。
改口时用已有主题名和旧ID，删去被取消的条件。误读教训只经 repair_op 写，勿写进 memory_ops。
repair_op: null 或 {action:open/resolve,target_id:数值,lesson:一条具体语境对照}。
昵称打趣、装作抓包和亲昵斗嘴本身不构成纠错。找不到实际听错的前一句就写 null。
对方指出先前误读或建议脱离现场，即使语气亲昵也 open，target_id 取那条错误回复的 ID。
若对方澄清上一句的本意，{character}也承认听岔了，误解当时已经发生。把听岔那一轮的先前回复登记为 open；引起误会的更早原话不是目标。当前气氛轻松照样可以有正向评价。
对方明确释怀、笑说不逗了或接受认错后接着聊，用 resolve，target_id 取未结修复的原目标。
来信只是拒绝建议、补充信息、自己改主意都不算纠错。
appraisal: 平静写 null，有明显互动才给 {relevance,novelty,valence,goal_alignment,controllability,certainty,
urgency,value_fit,relationship_fit,social_exposure,event_source,responsibility,choice_owner}。
valence、goal_alignment、value_fit、relationship_fit 范围 -1..1，其他数值 0..1。
event_source 是 self/user/situation，responsibility 是 self/user/none，choice_owner 是 self/user/shared。
评价{character}在互动中的感受。亲昵纠错时，亲近程度可高、自己刚才的建议很不合适、这回有点丢脸和愧疚，这些同时成立。
麻烦终于解决时可以有明显的正向转折。真心认可可让{character}高兴，被模仿打趣也可亲近。
signal: 仅当对方实际兑现或违背承诺时用 promise_kept 或 promise_broken；对方要空间 space_requested，
主动恢复亲近 reconnected，其余写空串。没照建议做绝非失信。
简单寒暄的完整输出示例：
{"working_topic":{"topic":"","continues":false,"suggestion":"","unfinished":[]},"memory_ops":[],"repair_op":null,"appraisal":null,"signal":""}
只写紧凑 JSON，不附说明。topic、content、lesson 各写一个短句，quote 只取最短的直接原话。
评价这轮实际解决了什么，开心和亲近都可以独立出现。"""


def extract_json(text):
    clean = strip_internal(text).strip()
    if clean.startswith("```"):
        clean = clean.split("\n",1)[-1].removesuffix("```").strip()
    decoder = json.JSONDecoder()
    start = clean.find("{")
    while start >= 0:
        try:
            obj, _ = decoder.raw_decode(clean[start:])
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(obj, dict) and isinstance(obj.get("working_topic"), dict):
                return obj
        start = clean.find("{", start+1)
    raise ValueError("整理结果缺失完整话题对象")


class Hippocampus:
    def __init__(self, store, providers, persona=None):
        self.store = store
        self.providers = providers
        self.persona = persona
        self.bus = None
        self.jobs = {}
        self.elapsed = {}

    def instructions(self):
        name = (self.persona or current_persona()).bot_name
        return INSTRUCTIONS.replace("{character}", name)

    def schedule(self, key):
        if key.startswith("group:"):
            return
        if key not in self.jobs or self.jobs[key].done():
            self.jobs[key] = asyncio.create_task(self._drain(key))

    async def wait(self, key):
        if key.startswith("group:"):
            return
        self.schedule(key)
        await asyncio.shield(self.jobs[key])

    async def _drain(self, key):
        db = self.store.db
        while row := db.execute("""SELECT * FROM messages WHERE chat_key=? AND delivery_status='sent'
                           AND cold_status='queued' ORDER BY id LIMIT 1""", (key,)).fetchone():
            start = perf_counter()
            facts = {}
            prior=None
            if self.bus:
                await self.bus.flush()
                prior=db.execute("SELECT uid,started,elapsed_ms FROM neural_traces WHERE mid=?",(row["id"],)).fetchone()
            try:
                with account("hippocampus","private",prior[0] if prior else None):
                    facts = await self.consolidate(key,row) or {}
            except Exception as exc:
                reason = f"HTTP{exc.status}" if hasattr(exc,"status") else type(exc).__name__
                log.warning("后台整理失败 message=%d (%s)",row["id"],reason)
                db.execute("UPDATE messages SET cold_status=? WHERE id=? AND cold_status='queued'",
                           ("error:"+reason,row["id"]))
            duration = elapsed(start)
            self.elapsed[row["id"]] = round(duration)
            if prior:
                status = db.execute("SELECT cold_status FROM messages WHERE id=?",(row["id"],)).fetchone()[0]
                trace = Trace(self.bus,prior[0],key,"private",prior[1],start-prior[2]/1000)
                trace.emit("hippocampus_done", status=status, ms=duration, **facts)

    async def consolidate(self, key, row):
        s, mid, now = self.store,row["id"],row["created"]
        user = s.db.execute("SELECT content FROM messages WHERE id=? AND chat_key=?",
                            (row["parent_id"],key)).fetchone()[0]
        image = s.db.execute("SELECT image_summary FROM messages WHERE id=?", (row["parent_id"],)).fetchone()
        if image and image[0]:
            user += "\n" + image[0]
        previous = s.db.execute("""SELECT id, content FROM messages WHERE chat_key=? AND epoch=?
              AND id<? AND delivery_status='sent' AND NOT EXISTS(SELECT 1 FROM inbound i
              WHERE i.mid=messages.parent_id AND i.status='recalled') ORDER BY id DESC LIMIT 5""", (key,row["epoch"],mid)).fetchall()
        prev_ids = {r["id"] for r in previous}
        working = s.working(key,now)
        preferences = [dict(id=r["id"],topic=r["topic"],content=r["content"]) for r in s.active(key,"preference")]
        opened = s.open_repairs(key)
        packet = dict(前文=s.recent_transcript(key,before=row["parent_id"],epoch=row["epoch"],limit=6),
                      上下文摘要=working, 先前回复=[dict(r) for r in previous], 来信=user,
                      实际回复=row["content"], 当前偏好=preferences, 未结修复目标=opened)
        result = await self.providers.chat([dict(role="system",content=self.instructions()),
            dict(role="user",content=dump(packet))],structured=True)
        obj = extract_json(result.text)
        topic = obj["working_topic"]
        new_state = dict(topic=str(topic.get("topic") or ""),topic_touched_at=now,
                         continues=topic.get("continues") is True, suggestion=str(topic.get("suggestion") or ""),
                         unfinished=[v for v in topic.get("unfinished") or [] if isinstance(v,str)])
        ops = []
        basis = {"preference":"standing_preference","fact":"personal_fact","episode":"shared_milestone"}
        for op in obj.get("memory_ops") or []:
            if (isinstance(op,dict) and op.get("kind") in basis and op.get("basis")==basis[op["kind"]]
                and isinstance(op.get("quote"),str) and op["quote"].strip() and op["quote"] in user
                and isinstance(op.get("topic"),str) and op["topic"].strip()
                and isinstance(op.get("content"),str) and op["content"].strip()):
                ops.append(op)
        repair = obj.get("repair_op")
        if not isinstance(repair,dict):repair = {}
        action, target = repair.get("action"), repair.get("target_id")
        if isinstance(target,str) and target.isdecimal():
            target = int(target)
        if type(target) is not int: target = None
        if new_state["continues"] and not new_state["suggestion"] and action!="open":
            new_state["suggestion"] = working.get("suggestion","")
        if action=="open" and target in prev_ids and repair.get("lesson"):
            ops.append(dict(kind="contrast_case",topic="误读对照",content=repair["lesson"]))
        vectors = await self.providers.embed([op["topic"]+" "+op["content"] for op in ops])
        appraisal = obj.get("appraisal")
        before = s.psyche(key,now)["mood"]
        applied = []
        memory_details = []
        with s.transaction():
            if s.db.execute("SELECT 1 FROM inbound WHERE mid=? AND status='recalled'",(row["parent_id"],)).fetchone():
                s.db.execute("UPDATE messages SET cold_status='recalled' WHERE id=?", (mid,))
                return
            # A replay, or a second worker racing this result, has no second effect.
            if not s.db.execute("UPDATE messages SET cold_status='done' WHERE id=? AND cold_status='queued'",
                                (mid,)).rowcount:
                return
            changed = False
            if (action=="open" and target in prev_ids) or (action=="resolve" and target in opened):
                changed = s.repair(key,mid,target,action)
            for op,vector in zip(ops,vectors):
                if op["kind"]!="contrast_case" or changed:
                    mem_id = s.add_memory(key,mid,op["kind"],op["topic"],op["content"],vector,now,op.get("supersedes_id"))
                    superseded=[item[0] for item in s.db.execute("SELECT id FROM memories WHERE scope_key=? AND superseded_by=?",(key,mem_id))]
                    applied.append(dict(id=mem_id,topic=op["topic"],supersedes=superseded))
                    memory_details.append(dict(id=mem_id,kind=op["kind"],topic=op["topic"],content=op["content"][:200],
                                               quote=str(op.get("quote") or "")[:120],supersedes=superseded))
            misread = changed and action=="open"
            if isinstance(appraisal,dict) or obj.get("signal") or misread:
                s.remember_episode(key,mid,now,Appraisal.read(appraisal or {}),obj.get("signal") or "",
                                   confirmed_misread=misread)
            s.db.execute("UPDATE conversations SET working_state_json=? WHERE chat_key=? AND epoch=?",
                         (dump(new_state),key,row["epoch"]))
            s.save_psyche(key,now)
        psy_after = s.psyche(key,now)
        after = psy_after["mood"]
        return dict(working_topic=new_state, memory_ops=applied, memory_details=memory_details,
                    repair_op=repair if changed else None, appraisal=appraisal,
                    signal=obj.get("signal") or "", mood_before=before, mood_after=after,
                    relationship_after=psy_after["relationship"],
                    mood_delta={k:round(v-before[k],5) for k,v in after.items()})

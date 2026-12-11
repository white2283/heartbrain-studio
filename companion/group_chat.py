"""活跃群的旁听、相关性判断、热聊斗图多模态识别、群印象薄与防双AI熔断。模型上下文只取本群公开数据。"""
import asyncio
import base64
from collections import defaultdict
from dataclasses import dataclass, field
from time import perf_counter
from .telemetry import current, emit, media_event, elapsed
import json
import re
import unicodedata
from uuid import uuid4

from .usage import group_digest
from .heart import midnight
from .policy import DEFAULT_WAKE_WORDS, in_quiet_hours
from .media import MAX_BYTES,multimodal
from .mind import STAGE_DIRECTION,InboundDebouncer,faces,split_bubbles,strip_internal,unpack_reply
from .skills import drawing_requested,SkillTurn

PRIVATE_COMMANDS = {"/console","/status","/reset","/model","/help","/帮助","/?","/group","/群","/bot","/friend","/好友","/memory","/记忆"}
LINK_PATTERN = re.compile(r"https?://\S+|www\.[a-z0-9.-]+\.[a-z]{2,}\S*|b23\.tv/\S+",re.I)
LOW_INFO = re.compile(r"(?:哈|呵|嘿|嘻|嗯|哦|噢|啊|额|呃|唔|诶|欸|233+|666+|hh+|lol|ok)+",re.I)
# Only these coarse categories leave the group via the affect table.
GROUP_AFFECT = {
    "owner_warmth": ({"joy": .16, "warmth": .20}, "", 180),
    "group_loved": ({"joy": .14, "warmth": .12, "curiosity": .10}, "", 180),
    "group_shushed": ({"embarrassment": .28, "worry": .22, "hurt": .14}, "在群里搭话被嫌吵要求安静", 120),
    "group_scolded": ({"hurt": .32, "worry": .24, "embarrassment": .22}, "在群里挨凶被怼了", 120),
    "group_ignored": ({"embarrassment": .22, "worry": .16}, "在群里主动接话结果没人搭理冷场了", 0),
}
PRAISE_WORDS = r"可爱|聪明|厉害|贴贴|摸摸|抱抱|喜欢你|真棒|真乖|棒棒|好乖"
PRAISE = re.compile(PRAISE_WORDS)
NEGATED_PRAISE = re.compile(r"(?:不|没|算不上|谈不上|哪有)(?:是|够|怎么|那么|这么|太|很|想|要|真的|特别|觉得){0,3}(?:" + PRAISE_WORDS + r")")
SCOLD = re.compile(r"闭嘴|滚(?:蛋|开|出去|远点|一边去|一边儿去)|滚(?=$|[\s，。？！、,.!?啊呀吧啦])|智障|傻逼|有病(?!历|因)|烦死|吵死|垃圾(?!桶|分类|回收|处理|收集)|废物|蠢货|白痴")
DIRECT_ACK = re.compile(r"你(?:刚才|刚刚|刚)(?:说|提到|问|发|推荐)的|我(?:明白|懂)你刚才的意思")
FOLLOWUP = re.compile(r"\bdirect_followup\b|承接对话|斗图互动", re.I)

SPACE_PHRASE = re.compile(
    r"(?:请|麻烦|拜托)?(?:你)?(?:"
    r"(?:别|不要)(?:再)?插嘴(?:了)?|"
    r"不是(?:在)?(?:和|跟|对)你(?:说|讲话)(?:的|话)?|"
    r"没(?:在)?(?:和|跟|对)你(?:说|讲话)(?:话)?|"
    r"先(?:歇着|休息|安静|闭嘴)(?:会儿|一下)?|"
    r"(?:先)?(?:闭麦|安静点|安静一下)|(?:别|不要)(?:再)?吵(?:了)?|"
    r"(?:太|真|好)?(?:话痨|吵|啰嗦)(?:了)?)(?:吧|啊|呀|哦|啦)?"
)
AMBIENT = (
    "你正在熟人群里，【本次最新消息】没有直接点你的名。先结合前面的群聊语境判断【本次最新消息】是否跟你有关系、值得你自然接一句；"
    "【认人铁律】每条群消息开头的 [发言人]（或 [发言人 回复 被回复人]）是该句唯一的说话人，句中的 @某人 是被点名的对象；你在群里叫{identity}，看清是谁在说话、在对谁说，严禁把前文其他群友的名字张冠李戴；群友与其他伙伴连续对话或称呼相近时，看清指向谁，不替别人对号入座。\n"
    "默认输出 <skip/> 保持安静，只有以下三类才开口：\n"
    "1. direct_followup（承接对话/斗图互动）：你刚才发过言，最新消息（包括纯表情包或带图调侃）是在顺着你的话继续聊、追问你、回应你或拿表情包逗你；\n"
    "2. public_help（公开求助）：最新消息向群里公开请教具体问题（非打听某位群友的私事近况），你能给出简短有用的回答；\n"
    "3. group_invitation（全群话题）：最新消息面向大家抛出了轻松开放的话题或好玩画面（如美食、游戏、日常趣事），你能像熟人群友一样自然接一句俏皮话。\n"
    "以下情况必须只写 <skip/>：群友分享的网址链接或[分享卡片]及围绕该链接内容展开的讨论、群友正在与另一位特定对象或另一机器人连续对话且未点你名、群友彼此交谈或互发表情包延续他人对话、打听某位群友近况私事、严肃工作排障与运维工单、普通感叹附和、讨论机器人设置/费用、或嫌话多让安静。\n"
    "决定开口时，先写 <inner_sense>触发类别与速记</inner_sense>，再写一个简短自然的气泡（除非确有必要否则不拆两段，总字数不超过45字；{self_reference}；按群名片或用你称呼，只给自己的看法，句尾不要习惯性反问“你呢/你怎么看”）。"
)
NOTES_PROMPT = (
    "你是本群公开印象速记员。只根据提供的本群公开对话，提炼 0 到 2 条长期有用的“群友公开口味喜好/常聊游戏话题梗/群内公开约定”。"
    "寒暄水聊、一次性工单排障、讨论机器人技术开关/唤醒词设置/限流规则/模型或余额费用、普通问答或无新信息时必须返回空数组；严禁猜测群友私事；每条 note 不超过 45 字。"
    "只输出 JSON：{\"notes\":[{\"topic\":\"简短主题\",\"note\":\"公开印象\"}]}"
)


def is_pic_seg(part):
    return part.get("type") in ("image","mface") and isinstance(part.get("data"),dict) and bool(
        part["data"].get("file") or part["data"].get("url"))


def parse_notes_json(text):
    clean=(text or "").strip()
    if clean.startswith("```"):
        clean=clean.split("\n",1)[-1].removesuffix("```").strip()
    dec=json.JSONDecoder()
    pos=clean.find("{")
    while pos>=0:
        try:
            obj,_=dec.raw_decode(clean[pos:])
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(obj,dict) and isinstance(obj.get("notes"),list):
                return obj
        pos=clean.find("{",pos+1)
    return None


def requests_space(text,wake_words=()):
    cleaned=re.sub(r'[“”‘’"\'`][^“”‘’"\'`\n]*[“”‘’"\'`]',"",text or "")
    names=list(dict.fromkeys([*DEFAULT_WAKE_WORDS,*(wake_words or ())]))
    pat="|".join("@?"+re.escape(w) for w in sorted(names,key=len,reverse=True) if w)
    if pat:
        cleaned=re.sub(rf"^\s*(?:{pat})\s*[,，:：!！?？、~～]*","",cleaned)
    parts=[p.strip() for p in re.split(r"[，,。.!！?？;；\n]+",cleaned) if p.strip()]
    return bool(parts) and all(SPACE_PHRASE.fullmatch(p) for p in parts)


def ordinary_candidate(text,*,at_other=False,ref_other=False,skip_links=True):
    if at_other or ref_other:
        return False
    if skip_links and (LINK_PATTERN.search(text or "") or "[分享卡片]" in (text or "")):
        return False
    cleaned=re.sub(r"\[(?:图片|动画表情|表情包|语音|语音（未听清[^]]*）|第\d+条语音未能解析)\]|@\S+","",text or "")
    cleaned=re.sub(r"\[语音：([^\]]*)\]",r"\1",cleaned).strip()
    compact="".join(c for c in cleaned if not c.isspace() and not unicodedata.category(c).startswith(("P","S")))
    return bool(compact) and not LOW_INFO.fullmatch(compact)


@dataclass
class Mention:
    qq: str | None
    mid: int
    actor: str
    speaker: str
    text: str
    parts: list
    poke: bool
    quote_batch: bool = False
    rendered: str = ""
    voices: list = field(default_factory=list)
    arrival: float = field(default_factory=perf_counter)


class GroupChat:
    def __init__(self,app):
        self.app,self.s,self.db,self.clock=app,app.s,app.s.db,app.clock
        self.direct=InboundDebouncer(self.reply_batch,app.cfg.get("debounce_ms",1800)/1000,combine=list)
        self.timers={}
        self.note_jobs={}
        self.waiting=defaultdict(int)
        self.generation=defaultdict(int)
        self.recalls=defaultdict(int)
        self.candidate_mid={}
        self.candidate_since={}
        self.candidate_actor={}
        self.candidate_media={}
        self.candidate_voices={}
        self.yield_until={}
        self.actor_mute_until=defaultdict(dict)
        self.peer_reply_times=defaultdict(lambda:defaultdict(list))
        self.ambient_chain=defaultdict(int)
        self.ambient_rest_until={}
        self.last_ambient_at={}
        self.pending_chime={}
        self.evaluating_chimes=set()
        self.link_actor_until={}
        self.member_names={}
        self.skip_trace_at={}
        self.closed=False

    def record_affect(self, key, kind, now):
        levels, summary, throttle = GROUP_AFFECT[kind]
        if throttle and self.db.execute(
            "SELECT 1 FROM group_affect_events WHERE chat_key=? AND kind=? AND created>? LIMIT 1",
            (key, kind, now - throttle),
        ).fetchone():
            return
        self.s.record_group_affect(key, kind, levels, now, summary, vent_pending=bool(summary))

    def observe_chime(self, key, addressed, now):
        pending = self.pending_chime.get(key)
        if pending is None:
            return
        age = now - pending["at"]
        if addressed and age <= 600:
            del self.pending_chime[key]
            return
        stale = age > 900 and pending["msgs"] >= 2 and not in_quiet_hours(self.app.cfg, now)
        pending["msgs"] += 1
        if stale:
            self.record_affect(key, "group_ignored", now)
            del self.pending_chime[key]
        elif pending["msgs"] >= int(self.app.cfg.get("ignore_msg_window", 8)):
            pending.setdefault("due_at", now)

    def settle_ignored(self, key):
        pending = self.pending_chime.get(key)
        if pending and "due_at" in pending:
            self.record_affect(key, "group_ignored", pending["due_at"])
            del self.pending_chime[key]

    def settle_if_idle(self, key):
        # The existing relevance pass can still classify the threshold message as a reply.
        if key not in self.timers and key not in self.evaluating_chimes:
            self.settle_ignored(key)

    def observe_social(self, key, actor, text, addressed, poke, targets_other, now):
        """Return True when a request for space or a targeted scolding calls for silence."""
        if not poke and (addressed or not targets_other) and requests_space(text, self.app.cfg.get("wake_words") or self.app.persona.suggested_wake_words()):
            self.record_affect(key, "group_shushed", now)
            return True
        if SCOLD.search(text):
            if addressed or (not targets_other and self.spoke_within(key, now, 45)):
                self.record_affect(key, "group_scolded", now)
                return True
            return False
        if self.app.owner and actor == str(self.app.owner):
            if addressed:
                self.record_affect(key, "owner_warmth", now)
        elif poke or (addressed and PRAISE.search(text) and not NEGATED_PRAISE.search(text)):
            self.record_affect(key, "group_loved", now)
        return False

    def is_wake_call(self,key,text):
        src=text or ""
        if not src:
            return False
        words = self.app.cfg.get("wake_words") or self.app.persona.suggested_wake_words()
        hits = [word for word in words if word and word in src]
        if not hits:
            return False
        ambiguous = set(self.app.cfg.get("ambiguous_wake_words", []))
        rivals = self.app.cfg.get("rival_speaker_keywords", [])
        if self.app.cfg.get("smart_rival_wake_guard", True) and all(w in ambiguous for w in hits):
            for rival in rivals:
                if rival and self.db.execute(
                    "SELECT 1 FROM group_window WHERE chat_key=? AND recalled=0 AND instr(speaker,?)>0 LIMIT 1",
                    (key, rival),
                ).fetchone():
                    return False
        return True

    def clear_cooldowns(self,scope="all",group_id="",actor_id=""):
        if scope=="all":
            self.ambient_rest_until.clear()
            self.ambient_chain.clear()
            self.yield_until.clear()
            self.actor_mute_until.clear()
            self.peer_reply_times.clear()
            self.link_actor_until.clear()
            self.skip_trace_at.clear()
            return
        k="group:"+str(group_id)
        if scope=="group":
            self.ambient_rest_until.pop(k,None)
            self.ambient_chain.pop(k,None)
            self.yield_until.pop(k,None)
            self.actor_mute_until.pop(k,None)
            self.peer_reply_times.pop(k,None)
            for pair in list(self.link_actor_until):
                if pair[0]==k:
                    self.link_actor_until.pop(pair,None)
            for pair in list(self.skip_trace_at):
                if pair[0]==k:
                    self.skip_trace_at.pop(pair,None)
        elif scope=="actor" and actor_id:
            aid=str(actor_id)
            self.actor_mute_until[k].pop(aid,None)
            self.peer_reply_times[k].pop(aid,None)
            self.link_actor_until.pop((k,aid),None)

    def emit_rule_skip(self,key,actor,speaker,content,reason,*,detail="",remaining_s=0,track="ambient"):
        now=self.clock()
        if actor!=self.app.owner and now-self.skip_trace_at.get((key,reason),-999)<12:
            return
        self.skip_trace_at[(key,reason)]=now
        trace=self.app.bus.start(key,track,now)
        with trace.scope():
            line=f"[{speaker}]：{content}"[:300]
            emit("debounce",count=1,ms=0,window_ms=0,fragments=[line])
            self.trace_gate(key)
            emit("skipped",reason=reason,detail=detail,remaining_s=remaining_s,rule_gate=True)

    def ambient_block_reason(self,key):
        if self.closed or self.waiting[key]:
            return None
        mode=self.app.group_modes.get(key.split(":",1)[1],"active")
        if mode!="active":
            return ("mention_only","本群当前设为「仅 @ 回复」，未点名消息自动静默",0)
        now=self.clock()
        if self.ambient_rest_until.get(key,0)>now:
            rem=max(1,round(self.ambient_rest_until[key]-now))
            return ("ambient_rest",f"连续自主插话已达上限，闭麦休息剩余 {rem} 秒（@或直呼唤醒词可穿透，也可在【规则与限流】一键解除）",rem)
        if self.yield_until.get(key,0)>now:
            rem=max(1,round(self.yield_until[key]-now))
            return ("yield_quiet",f"群友刚才要求安静，礼貌退让剩余 {rem} 秒（@或直呼唤醒词可立即唤醒）",rem)
        if in_quiet_hours(self.app.cfg,now):
            qs,qe=self.app.cfg.get("quiet_start","00:30"),self.app.cfg.get("quiet_end","08:00")
            return ("quiet_hours",f"当前处于免打扰安静窗（{qs}–{qe}），不主动插话（@或点名仍正常回复）",0)
        daily_limit=self.app.cfg.get("ambient_daily_limit",100)
        if daily_limit<=0 or self.count(key,"chime",midnight(now)-.0001)>=daily_limit:
            return ("daily_quota",f"本群今日自主接话已达上限（{daily_limit} 句），今日仅响应 @ 或点名",0)
        return None

    async def resolve_member_name(self,key,group_id,uid,hint="",*,fetch=False):
        uid=str(uid or "").strip()
        if uid in ("all","0"):
            return "全体成员"
        if uid==self.app.bot.self_id:
            return self.app.persona.bot_name
        clean_hint=re.sub(r"^@+|[\[\]\r\n]","",str(hint or "")).strip()[:50]
        if clean_hint and not clean_hint.isdigit() and not re.fullmatch(r"群友\d*",clean_hint):
            if uid:
                self.member_names[(key,uid)]=clean_hint
            return clean_hint
        if uid and (key,uid) in self.member_names:
            return self.member_names[(key,uid)]
        if uid:
            prev=self.db.execute("""SELECT speaker FROM group_window WHERE chat_key=? AND actor_id=?
                AND speaker!='' AND speaker!='群友' AND speaker NOT GLOB '群友[0-9]*'
                ORDER BY mid DESC LIMIT 1""",(key,uid)).fetchone()
            if prev:
                self.member_names[(key,uid)]=prev[0]
                return prev[0]
            if fetch and group_id is not None:
                try:
                    info=await self.app.bot.api("get_group_member_info",{"group_id":group_id,"user_id":uid})
                    fetched=re.sub(r"[\[\]\r\n]","",(info.get("card") or info.get("nickname") or "").strip())[:50]
                    if fetched and not re.fullmatch(r"群友\d*",fetched):
                        self.member_names[(key,uid)]=fetched
                        return fetched
                except Exception:
                    pass
        return "某位群友"

    def in_hot_banter(self,key):
        window=self.app.cfg.get("sticker_banter_s",180)
        if window<=0:
            return False
        return self.spoke_within(key, self.clock(), window)

    def spoke_within(self, key, now, window):
        conv=self.db.execute("SELECT last_bot_at FROM conversations WHERE chat_key=?",(key,)).fetchone()
        return bool(conv and conv[0] is not None and 0<=now-conv[0]<=window)

    def ambient_system_prompt(self,key):
        p=self.app.persona
        nick_part=f"（昵称{p.group_nickname}）" if p.group_nickname and p.group_nickname!=p.bot_name else ""
        avoid_part=f"，别句句端着自称“{p.forbidden_self_pronoun}”" if p.forbidden_self_pronoun else ""
        amb = AMBIENT.format(identity=p.bot_name+nick_part,
                             self_reference=f"平时自然自称“我”或“{p.bot_name}”{avoid_part}")
        return p.render_soul("group")+"\n"+amb+self.room_notes_hint(key)

    def direct_system_prompt(self,key):
        p=self.app.persona
        nick_part=f"（昵称{p.group_nickname}）" if p.group_nickname and p.group_nickname!=p.bot_name else ""
        avoid_part=f"（别句句连着自称“{p.forbidden_self_pronoun}”）" if p.forbidden_self_pronoun else ""
        return (p.render_soul("group")
                +f"\n这是群里的公开聊天记录，每条开头的 [发言人]（或 [发言人 回复 被回复人]）是该句唯一的说话人，句中的 @某人 是被点名的对象；你在群里叫{p.bot_name}{nick_part}。"
                +f"开口前看清是谁在对谁说话（例如有人同时 @{p.bot_name} 和 @另一人 让互相打招呼时，要对被 @ 的那个人打招呼，切勿张冠李戴成前文其他群友）。"
                +f"接被点名的那句话，优先按真实群名片/昵称或直接用“你”称呼（若方括号内只是[群友]或带数字编号，一律直接称呼“你”，绝不喊“群友”或数字尾号），平时自然自称“我”或“{p.bot_name}”{avoid_part}，直接给自己的看法。尽量一个短气泡把话说完（最多不超过两段）。"
                +"只谈本群公开说过的事。碰到有人打听群友的私事，让本人决定何时分享，别猜也别追着打听。请先写 <inner_sense>速记</inner_sense>，再写正文。"
                +self.room_notes_hint(key))

    def room_notes_hint(self,key):
        items=self.s.group_impressions(key,limit=8)
        if not items:
            return ""
        return "\n本群公开熟人印象（仅供自然接话参考，不必硬提）："+"；".join(x["note"] for x in items)

    def actor_blocked(self,key,actor):
        if not actor or actor==self.app.owner:
            return False
        if actor in set(map(str,self.app.cfg.get("bot_ignore_qq",[]))):
            return True
        mutes=self.actor_mute_until[key]
        until=mutes.get(actor,0)
        if until>self.clock():
            return True
        if until:
            mutes.pop(actor,None)
        return False

    def note_human_turn(self,key,actor):
        return

    def note_bot_reply(self,key,actors,track):
        now=self.clock()
        win=self.app.cfg.get("peer_window_s",300)
        cap=self.app.cfg.get("max_peer_streak",5)
        peer_cd=self.app.cfg.get("peer_cooldown_s",600)
        if cap>0 and peer_cd>0:
            for actor in actors:
                if actor and actor!=self.app.owner:
                    hist=[t for t in self.peer_reply_times[key][actor] if now-t<win]
                    hist.append(now)
                    if len(hist)>=cap:
                        self.actor_mute_until[key][actor]=now+peer_cd
                        self.peer_reply_times[key].pop(actor,None)
                    else:
                        self.peer_reply_times[key][actor]=hist
        if track=="ambient":
            if now-self.last_ambient_at.get(key,0)>=300:
                self.ambient_chain[key]=0
            self.last_ambient_at[key]=now
            self.ambient_chain[key]+=1
            amb_cap=self.app.cfg.get("max_ambient_chain",4)
            amb_rest=self.app.cfg.get("ambient_rest_s",600)
            if amb_cap>0 and amb_rest>0 and self.ambient_chain[key]>=amb_cap:
                self.ambient_rest_until[key]=now+amb_rest
                self.ambient_chain[key]=0

    def interrupt(self,key,*,recall=False,clear_candidate=False):
        self.generation[key]+=1
        if recall:
            self.recalls[key]+=1
            self.candidate_media.pop(key,None)
            self.candidate_voices.pop(key,None)
            job=self.note_jobs.pop(key,None)
            if job:
                job.cancel()
        if clear_candidate:
            self.candidate_mid.pop(key,None)
            self.candidate_actor.pop(key,None)
            self.candidate_media.pop(key,None)
            self.candidate_voices.pop(key,None)
        timer=self.timers.pop(key,None)
        if timer:
            timer.cancel()

    def close(self):
        self.closed=True
        self.pending_chime.clear()
        for timer in self.timers.values():
            timer.cancel()
        self.timers.clear()
        for job in self.note_jobs.values():
            job.cancel()
        self.note_jobs.clear()

    def maybe_schedule_notes(self,key):
        if self.closed or key in self.note_jobs:
            return
        threshold=self.app.cfg.get("group_notes_every",24)
        if threshold<=0:
            return
        now=self.clock()
        if self.count(key,"notes",midnight(now)-.0001)>=12:
            return
        last=self.db.execute("SELECT at,cursor FROM group_activity WHERE chat_key=? AND kind='notes' ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
        if last and now-last[0]<self.app.cfg.get("group_notes_cooldown_s",600):
            return
        n=self.db.execute("SELECT COUNT(*) FROM group_window WHERE chat_key=? AND recalled=0 AND mid>?",
                          (key,last[1] if last else 0)).fetchone()[0]
        if n<threshold:
            return
        job=asyncio.create_task(self.digest_notes(key,self.recalls[key]))
        self.note_jobs[key]=job
        job.add_done_callback(lambda t:self.note_jobs.pop(key,None) if self.note_jobs.get(key) is t else None)

    @group_digest
    async def digest_notes(self,key,recall_ver):
        try:
            async with self.app.locks[key]:
                if self.closed or recall_ver!=self.recalls[key]:
                    return
                latest=self.db.execute("SELECT MAX(mid) FROM group_window WHERE chat_key=? AND recalled=0",(key,)).fetchone()[0]
                if not latest:
                    return
                transcript=self.s.recent_transcript(key,limit=24)
                if len(transcript)<4:
                    return
                self.mark(key,"notes",cursor=latest)
                existing=self.s.group_impressions(key,limit=12)
                lines="\n".join(
                    (m["content"] if m["role"]=="user" else f"[{self.app.persona.bot_name}]："+m["content"])
                    for m in transcript
                )
                user_payload="【已有本群印象】\n"+("；".join(f"{x['topic']}：{x['note']}" for x in existing) or "（暂无）")+"\n\n【本群近期公开对话】\n"+lines
                out=await self.app.providers.chat(
                    [dict(role="system",content=NOTES_PROMPT),dict(role="user",content=user_payload)],
                    effort="low",
                    structured=True,
                )
                if self.closed or recall_ver!=self.recalls[key]:
                    return
                data=parse_notes_json(strip_internal(out.text))
                if data:
                    self.s.save_group_impressions(key,data["notes"],self.clock())
        except Exception:
            return

    def schedule_ambient(self,key):
        if self.closed or self.waiting[key] or not self.ambient_ready(key):
            return
        old=self.timers.pop(key,None)
        if old:
            old.cancel()
        loop=asyncio.get_running_loop()
        wait=self.app.cfg.get("ambient_wait_ms",3000)/1000
        self.timers[key]=loop.call_later(wait,self.launch,key,self.generation[key])

    async def handle(self,key,event):
        try:
            await self._handle(key,event)
        finally:
            self.settle_if_idle(key)

    async def _handle(self,key,event):
        if event.get("notice_type")=="group_recall":
            qq=str(event.get("message_id",""))
            self.interrupt(key,recall=True)
            self.app.media.forget(key,qq)
            self.s.group_recall(key,qq)
            return
        actor=str(event.get("user_id",""))
        if actor==self.app.bot.self_id or not actor:
            return
        if actor in set(map(str,self.app.cfg.get("bot_ignore_qq",[]))):
            return
        poke=(event.get("post_type")=="notice" and event.get("sub_type")=="poke"
              and str(event.get("target_id"))==self.app.bot.self_id)
        if not poke and event.get("post_type")!="message":
            return
        parts=event.get("message",[])
        if not isinstance(parts,list):
            return
        sender=event.get("sender") or {}
        raw_name=(sender.get("card") or sender.get("nickname") or "").strip()
        resolved=await self.resolve_member_name(key,event.get("group_id"),actor,raw_name,fetch=not raw_name)
        speaker="群友" if resolved=="某位群友" else resolved
        ref=next((str(p["data"]["id"]) for p in parts if p.get("type")=="reply" and "id" in p["data"]),None)
        at_targets=[str(p["data"].get("qq","")) for p in parts if p.get("type")=="at"]
        at=self.app.bot.self_id in at_targets
        at_other=any(t and t!=self.app.bot.self_id for t in at_targets)
        has_pic=any(is_pic_seg(p) for p in parts)
        has_voice=any(p.get("type")=="record" for p in parts)
        v_lines,v_metas=(await self.app.transcribe_parts(parts)) if has_voice else ([],[])
        v_iter=iter(v_lines)
        text="".join(p["data"].get("text","") for p in parts if p.get("type")=="text").strip()
        seg_texts=[]
        for p in parts:
            ptype=p.get("type")
            pdata=p.get("data") or {}
            if ptype=="text":
                seg_texts.append(pdata.get("text",""))
            elif ptype=="image":
                seg_texts.append("[图片]")
            elif ptype=="mface":
                seg_texts.append(str(pdata.get("summary") or "[表情包]"))
            elif ptype=="record":
                seg_texts.append(next(v_iter,"[语音]"))
            elif ptype=="at":
                tqq=str(pdata.get("qq",""))
                thint=pdata.get("name") or pdata.get("card") or pdata.get("nickname") or pdata.get("text") or ""
                tname=await self.resolve_member_name(key,event.get("group_id"),tqq,thint,fetch=at)
                seg_texts.append(f"@{tname} ")
            elif ptype in ("forward","video","file","json","xml"):
                seg_texts.append({"forward":"[合并转发]","video":"[视频]","file":"[文件]"}.get(ptype,"[分享卡片]"))
        content="".join(seg_texts).strip()
        spoken_text="\n".join(m["text"] for m in v_metas if m.get("text"))
        effective_text="\n".join(filter(None,[text,spoken_text])).strip()
        if poke:
            content=text=effective_text=f"戳了戳{self.app.persona.bot_name}"
        qq=str(event["message_id"]) if event.get("message_id") is not None else None
        cmd=text.split(maxsplit=1)[0] if text else ""
        if cmd=="/console":
            return
        if not poke and not at and cmd!="/画图" and (
            (at_other and cmd.startswith("/"))
            or re.fullmatch(r"/(?:抽卡|抽签|今日运势|今日猪猪|抽塔罗牌|塔罗牌|签到|打卡|jrrp|运势)",cmd,re.I)
        ):
            return
        mid=self.s.group_receive(key,qq or "notice-"+uuid4().hex,actor,speaker,ref,content or "[群消息]",self.clock())
        if mid is None:
            return
        if cmd in PRIVATE_COMMANDS or re.search(r"(?:帮我|给我|请你)?(?:设置提醒|提醒我|给我定个闹钟)",effective_text):
            return
        ref_bot=self.s.group_receipt(key,ref)
        ref_other=ref is not None and not ref_bot
        addressed=at or poke or ref_bot or self.is_wake_call(key,effective_text)
        now = self.clock()
        acknowledged = addressed or (not at_other and not ref_other and DIRECT_ACK.search(effective_text))
        self.observe_chime(key, acknowledged, now)
        if self.observe_social(key, actor, effective_text, addressed, poke, at_other or ref_other, now):
            yld=self.app.cfg.get("yield_seconds",180)
            if yld>0:
                self.yield_until[key]=self.clock()+yld
            self.interrupt(key,clear_candidate=True)
            return
        self.maybe_schedule_notes(key)
        if self.actor_blocked(key,actor):
            rem=max(1,round(self.actor_mute_until[key].get(actor,0)-self.clock()))
            self.emit_rule_skip(
                key,actor,speaker,content or "[群消息]","peer_cooldown",
                detail=f"该群友近期高频连回已触发静默保护，剩余 {rem} 秒（可在【规则与限流】一键解除）",
                remaining_s=rem,track="direct" if addressed else "ambient",
            )
            return
        skip_links=self.app.cfg.get("skip_group_links",True)
        has_link=skip_links and (bool(LINK_PATTERN.search(effective_text)) or any(p.get("type") in ("json","xml") for p in parts))
        if has_link and not addressed:
            self.note_human_turn(key,actor)
            cap_s=self.app.cfg.get("link_caption_skip_s",15)
            if cap_s>0:
                self.link_actor_until[(key,actor)]=self.clock()+cap_s
            self.interrupt(key,clear_candidate=True)
            self.emit_rule_skip(
                key,actor,speaker,content or "[分享卡片]","link_shield",
                detail="未点名的网址链接或分享卡片按规则自动静默跳过（可在【规则与限流】关闭此屏蔽）",
            )
            return
        in_link_caption=(not addressed and self.clock()<self.link_actor_until.get((key,actor),0))
        if in_link_caption:
            return
        text_cand=ordinary_candidate(effective_text,at_other=at_other,ref_other=ref_other,skip_links=skip_links)
        sticker_cand=(has_pic and not at_other and not ref_other and (text_cand or self.in_hot_banter(key)))
        if addressed or cmd=="/画图" or "重发" in text and "画" in text:
            self.note_human_turn(key,actor)
            self.yield_until.pop(key,None)
            self.interrupt(key,clear_candidate=True)
            self.waiting[key]+=1
            try:
                await self.direct.submit(key,Mention(qq,mid,actor,speaker,effective_text,parts,poke,rendered=content,voices=v_metas))
            finally:
                self.waiting[key]-=1
        elif self.app.cfg.get("ambient_enabled", True) and (text_cand or sticker_cand):
            self.note_human_turn(key,actor)
            if actor!=self.candidate_actor.get(key) and not has_pic:
                self.candidate_media.pop(key,None)
            if actor!=self.candidate_actor.get(key) and not v_metas:
                self.candidate_voices.pop(key,None)
            self.candidate_since[key]=perf_counter()
            self.candidate_mid[key]=mid
            self.candidate_actor[key]=actor
            if has_pic:
                self.candidate_media[key]=(mid,qq,parts)
            if v_metas:
                self.candidate_voices[key]=(mid,v_metas)
            self.schedule_ambient(key)
            if key not in self.timers:
                blk=self.ambient_block_reason(key)
                if blk:
                    self.emit_rule_skip(key,actor,speaker,content or "[群消息]",blk[0],detail=blk[1],remaining_s=blk[2])
        elif (at_other or ref_other) and actor!=self.candidate_actor.get(key):
            self.note_human_turn(key,actor)
            self.interrupt(key,clear_candidate=True)
        elif key in self.timers and actor==self.candidate_actor.get(key):
            self.schedule_ambient(key)

    def launch(self,key,generation):
        self.timers.pop(key,None)
        if self.closed:
            return
        task=asyncio.create_task(self.chime(key,generation))
        self.app.tasks.add(task)
        task.add_done_callback(self.app.finished)

    def count(self,key,kind,since,actor=None):
        return self.db.execute("""SELECT COUNT(*) FROM group_activity WHERE chat_key=? AND kind=? AND at>?
            AND (? IS NULL OR actor=?)""",(key,kind,since,actor,actor)).fetchone()[0]

    def mark(self,key,kind,actor=None,cursor=0):
        self.db.execute("INSERT INTO group_activity VALUES(?,?,?,?,?)",(key,kind,actor,self.clock(),cursor))

    def ambient_ready(self,key):
        if self.closed or self.waiting[key] or not self.app.allowed(key) or not self.app.cfg.get("ambient_enabled", True):
            return False
        if self.app.group_modes.get(key.split(":",1)[1],"active")!="active":
            return False
        now=self.clock()
        for box in (self.yield_until,self.ambient_rest_until):
            until=box.get(key,0)
            if until>now:
                return False
            if until:
                box.pop(key,None)
        cand_actor=self.candidate_actor.get(key)
        if cand_actor and self.actor_blocked(key,cand_actor):
            return False
        if in_quiet_hours(self.app.cfg,now):
            return False
        cooldown=self.app.cfg.get("ambient_cooldown_s",20)
        daily_limit=self.app.cfg.get("ambient_daily_limit",100)
        if cooldown>0 and self.count(key,"chime",now-cooldown):
            return False
        if daily_limit<=0 or self.count(key,"chime",midnight(now)-.0001)>=daily_limit:
            return False
        cand=self.candidate_mid.get(key,0)
        if not cand:
            return False
        last=self.db.execute("SELECT cursor FROM group_activity WHERE chat_key=? AND kind='evaluate' ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
        if last and cand<=last[0]:
            return False
        live=self.db.execute("SELECT 1 FROM group_window WHERE chat_key=? AND mid=? AND recalled=0",(key,cand)).fetchone()
        return bool(live)

    async def chime(self,key,generation):
        if self.closed:
            return
        async with self.app.locks[key]:
            self.evaluating_chimes.add(key)
            try:
                await self._judge_chime(key,generation)
            finally:
                self.evaluating_chimes.discard(key)
                self.settle_if_idle(key)

    async def _judge_chime(self,key,generation):
        if self.closed or generation!=self.generation[key] or not self.ambient_ready(key):
            return
        row=self.db.execute("SELECT mid,actor_id FROM group_window WHERE chat_key=? AND recalled=0 ORDER BY mid DESC LIMIT 1",(key,)).fetchone()
        if not row or self.actor_blocked(key,row[1]):
            return
        latest,latest_actor=row[0],row[1]
        last_eval=self.db.execute("SELECT cursor FROM group_activity WHERE chat_key=? AND kind='evaluate' ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
        prev_cursor=last_eval[0] if last_eval else 0
        trace=self.app.bus.start(key,"ambient",self.clock(),self.candidate_since.get(key))
        with trace.scope():
            rows_since=self.db.execute("""SELECT m.content FROM group_window g JOIN messages m ON m.id=g.mid
                WHERE g.chat_key=? AND g.mid>? AND g.recalled=0 ORDER BY g.mid DESC LIMIT 5""",(key,prev_cursor)).fetchall()
            emit("debounce", count=self.db.execute("SELECT count(*) FROM group_window WHERE chat_key=? AND mid>? AND recalled=0",(key,prev_cursor)).fetchone()[0],
                 ms=elapsed(trace.start), window_ms=self.app.cfg.get("ambient_wait_ms",3000),
                 fragments=[r[0][:240] for r in reversed(rows_since)])
            await self.evaluate(key,generation,latest,latest_actor,prev_cursor)
            if not trace.finished:
                emit("skipped",reason="recalled_or_filtered")

    def trace_gate(self,key,transcript=None):
        now=self.clock()
        tx=transcript if transcript is not None else self.s.recent_transcript(key,limit=24)
        conv=self.db.execute("SELECT last_bot_at FROM conversations WHERE chat_key=?",(key,)).fetchone()
        since_bot=round(now-conv[0],1) if (conv and conv[0] is not None and now>=conv[0]) else None
        last_n=self.db.execute("SELECT cursor FROM group_activity WHERE chat_key=? AND kind='notes' ORDER BY rowid DESC LIMIT 1",(key,)).fetchone()
        pending_n=self.db.execute("SELECT COUNT(*) FROM group_window WHERE chat_key=? AND recalled=0 AND mid>?",
                                  (key,last_n[0] if last_n else 0)).fetchone()[0]
        emit("recall_and_gate",window=len(tx),hot=self.in_hot_banter(key),since_bot_s=since_bot,
             chain=self.ambient_chain.get(key,0) if now-self.last_ambient_at.get(key,0)<300 else 0,
             chain_max=self.app.cfg.get("max_ambient_chain",4),
             rest_until=max(self.ambient_rest_until.get(key,0),self.yield_until.get(key,0)),
             notes_pending=pending_n,notes_threshold=self.app.cfg.get("group_notes_every",24),
             impressions=[dict(topic=x["topic"],note=x["note"]) for x in self.s.group_impressions(key,limit=8)],
             inbound_text=(tx[-1]["content"][:500] if tx else ""),
             transcript_tail=[dict(role=m["role"],text=m["content"][:180]) for m in tx[-4:]])

    async def evaluate(self,key,generation,latest,latest_actor,prev_cursor):
        pictures=[]
        pic_mid=pic_qq=None
        media_entry=self.candidate_media.get(key)
        if media_entry and media_entry[0]>prev_cursor:
            pic_mid,pic_qq,pic_parts=media_entry
            if not (pic_qq and self.s.recalled(key,pic_qq)):
                pictures,_,_,_=await self.app._pictures(key,pic_qq,pic_parts,"",MAX_BYTES,3,0,followup=False)
            if self.closed or generation!=self.generation[key] or self.waiting[key] or (pic_qq and self.s.recalled(key,pic_qq)):
                if pic_qq:
                    self.app.media.forget(key,pic_qq)
                return
        transcript=self.s.recent_transcript(key,limit=24)
        if not transcript or transcript[-1]["role"]!="user":
            return
        voice_entry=self.candidate_voices.get(key)
        amb_voices=voice_entry[1] if (voice_entry and voice_entry[0]>prev_cursor) else []
        media_event(pictures,voices=amb_voices)
        self.trace_gate(key,transcript)
        self.mark(key,"evaluate",cursor=latest)
        # If the turn is pure sticker/image with no meaningful text and image failed to load, do not guess blind
        raw_last=re.sub(r"^\[[^\]]+\]：","",transcript[-1]["content"]).strip()
        if not pictures and not ordinary_candidate(raw_last,skip_links=self.app.cfg.get("skip_group_links",True)):
            return
        sys_prompt=self.ambient_system_prompt(key)
        plain_user="【本次最新消息】\n"+transcript[-1]["content"]
        user_content=plain_user
        if pictures:
            if any(p.is_animated for p in pictures):
                sys_prompt+="\n带 #1..#4 角标的是同一动图表情包按时间顺序抽取的关键帧。"
            sys_prompt+=("\n最新消息附带了表情包或图片。请先看清画面动作与图中文字，用不超过40字写在 <image_summary>...</image_summary> 中（放在最前面）。"
                         "如果这张图是在承接/回应/吐槽你刚才的话（斗图互动），或向全群分享好玩画面，接着写 <inner_sense>...</inner_sense> 并用一到两个俏皮短气泡回应画面；"
                         "如果是其他群友彼此斗图与你无关，在 </image_summary> 后直接写 <skip/>。")
            user_content=multimodal(user_content,pictures)
        msgs=[dict(role="system",content=sys_prompt),
              *transcript[:-1],
              dict(role="user",content=user_content)]
        out=await self.app.providers.chat(msgs,effort="low")
        raw=strip_internal(out.text)
        summary=re.search(r"<image_summary>(.*?)</image_summary>",raw,re.S|re.I) if pictures else None
        if summary:
            if pic_mid is not None and not (pic_qq and self.s.recalled(key,pic_qq)):
                self.s.image_note(pic_mid,summary[1])
            raw=raw[:summary.start()]+raw[summary.end():]
        inner,body=unpack_reply(raw)
        self.trace_output(out,inner or "群内旁听",body,summary,
                          requested_model=getattr(getattr(self.app.providers,"config",None),"chat_model",""),
                          sys_prompt=sys_prompt,user_prompt=plain_user,msg_blocks=len(msgs))
        if re.search(r"<skip\s*/?>",raw,re.I):
            emit("skipped",reason="<skip/>",model=out.model)
            return
        if (self.closed or generation!=self.generation[key] or self.waiting[key] or not self.app.allowed(key)
                or not self.app.cfg.get("ambient_enabled", True) or self.actor_blocked(key,latest_actor)):
            return
        bubbles=self.bubbles(body)
        if not bubbles or sum(len(b) for b in bubbles)>90:
            return
        await self.deliver(key,bubbles,[],None,out.model,"ambient",trigger_actor=latest_actor,
                           followup=bool(FOLLOWUP.search(inner)))

    @staticmethod
    def trace_output(out,scene,body,summary,*,requested_model="",sys_prompt="",user_prompt="",tools_enabled=(),msg_blocks=0):
        emit("thought_decoded",inner_sense=" ".join(scene.split())[:48],image_summary=summary[1][:120] if summary else "",
             model=out.model,requested_model=requested_model,effort="low",tools_enabled=list(tools_enabled),
             message_blocks=msg_blocks,system_prompt=sys_prompt,user_prompt=user_prompt,visible_output=body[:1000],
             elapsed_ms=getattr(out,"elapsed_ms",None),
             gateway_wait_ms=getattr(out,"gateway_wait_ms",None),output_tokens=getattr(out,"output_tokens",None))

    def bubbles(self,body):
        clean=re.sub(r"群友\d{3,4}","你",self.app.persona.scrub_non_owner(body))
        parts=split_bubbles(clean,self_names=self.app.persona.self_names())
        res=parts if len(parts)<=2 else [parts[0]," ".join(parts[1:])]
        tr=current.get()
        if tr:
            tr.shaping=dict(
                raw_body=body[:800],
                stripped_actions=bool(STAGE_DIRECTION.search(clean)),
                faces_in_raw=faces(clean),
                faces_avoided=[],
                faces_kept=faces("\n".join(res)),
                bubble_count=len(res),
                total_chars=sum(len(b) for b in res),
            )
        return res

    def admit(self,key,items):
        now=self.clock()
        room_cap=self.app.cfg.get("direct_per_min_room",8)
        actor_cap=self.app.cfg.get("direct_per_min_actor",4)
        if self.count(key,"direct",now-60)>=room_cap:
            return []
        live=[i for i in items if not self.actor_blocked(key,i.actor)
              and (i.actor==self.app.owner or self.count(key,"speaker",now-60,i.actor)<actor_cap)]
        if live:
            self.mark(key,"direct")
            for actor in {i.actor for i in live}:
                self.mark(key,"speaker",actor)
        return live

    async def reply_batch(self,key,items):
        async with self.app.locks[key]:
            batch=[]
            if len({item.actor for item in items})>1:
                for item in items:
                    item.quote_batch=True
            for item in items:
                if item.qq and self.s.recalled(key,item.qq) or self.actor_blocked(key,item.actor):
                    continue
                if item.poke or drawing_requested(item.text,self.app.persona.self_names()):
                    if batch:
                        await self.answer(key,batch)
                        batch=[]
                    await self.answer(key,[item])
                else:
                    batch.append(item)
            if batch:
                await self.answer(key,batch)

    async def answer(self,key,items):
        trace=self.app.bus.start(key,"direct",self.clock(),min(i.arrival for i in items))
        with trace.scope():
            emit("debounce",count=len(items),ms=elapsed(trace.start),window_ms=self.app.cfg.get("debounce_ms",1800),
                 fragments=[f"[{i.speaker}]：{i.text or ('戳一戳' if i.poke else '[附图]')}"[:240] for i in items[:6]])
            await self.answer_direct(key,items)
            if not trace.finished:
                emit("skipped",reason="rate_limit_or_recall")

    async def answer_direct(self,key,items):
        if not self.app.allowed(key):
            return
        items=[i for i in items if not (i.qq and self.s.recalled(key,i.qq)) and not self.actor_blocked(key,i.actor)]
        if not items:
            return
        last=items[-1]
        work="\n".join(i.text for i in items)
        drawing=drawing_requested(work,self.app.persona.self_names())
        can_draw=(bool(self.app.cfg.get("drawing_enabled",True)) and len(items)==1 and last.actor==self.app.owner and drawing
                  and key.split(":",1)[1] in map(str,self.app.cfg.get("drawing_groups",[])))
        if drawing and not can_draw:
            await self.deliver(key,["呜，我的小画板这会儿不接单啦 (｡･ω･｡)"],items,None,"local:draw-refusal","direct")
            return
        ctx=SkillTurn(key,last.actor,False,can_draw,work,last.poke,persona_names=self.app.persona.self_names())
        version=self.recalls[key]
        ctx.current=lambda:self.recalls[key]==version and self.app.allowed(key) and not self.actor_blocked(key,last.actor)
        if can_draw and (work.startswith("/画图") or "重发" in work and "画" in work):
            try:
                await self.app.skills.execute(ctx,"draw_image",{"prompt":work.removeprefix("/画图").strip()})
                body="画好啦，给你们看~"
            except Exception:
                body="唔，这张画刚才没拿到。"
            await self.finish(key,items,ctx,[body],"command",version)
            return
        items=self.admit(key,items)
        if not items:
            return
        ctx.text="\n".join(i.text for i in items)
        pictures=[]
        pic_mid=None
        budget=MAX_BYTES
        slots=5
        notes=[]
        for item in items:
            imgs,missing,used,count=await self.app._pictures(key,item.qq,item.parts,item.text,budget,slots,5-slots,followup=False)
            if item.qq and self.s.recalled(key,item.qq):
                self.app.media.forget(key,item.qq)
            if imgs:
                pic_mid=item.mid
            pictures.extend(imgs)
            notes.extend(missing)
            budget-=used
            slots-=count
        dir_voices=[vm for it in items for vm in it.voices]
        media_event(pictures,voices=dir_voices)
        self.trace_gate(key)
        if version!=self.recalls[key]:
            await self.finish(key,items,ctx,[],"local:recall",version)
            return
        prompt=self.direct_system_prompt(key)
        if ctx.names():
            prompt+="\n"+self.app.skills.instructions(ctx)
        msgs=[dict(role="system",content=prompt),*self.s.recent_transcript(key,before=items[0].mid,limit=24)]
        focus=[]
        for i in items:
            ref=next((p["data"].get("id") for p in i.parts if p["type"]=="reply"),None)
            quote=self.s.group_quote(key,ref) if ref is not None else ""
            shown=i.rendered or i.text or "点了你"
            focus.append(f"[{i.speaker}]：{shown}"+("（引用原话："+quote+"）" if quote else ""))
        focus="\n".join(focus)
        msgs.append(dict(role="user",content="这轮直接找你的是：\n"+focus))
        if pictures:
            if any(p.is_animated for p in pictures):
                prompt+="\n带序号的是同一动图的关键帧，按时间顺序看。"
            prompt+="\n你正在看附图。先把看得清的客观画面用不超过40个字写在 <image_summary>...</image_summary> 中，放在 <inner_sense> 之前，再直接跟对方聊图。"
            msgs[0]["content"]=prompt
            msgs[-1]["content"]=multimodal(msgs[-1]["content"],pictures)
        if notes:
            msgs[0]["content"]+="\n"+"\n".join(notes)
        try:
            out=await (self.app.skills.chat(self.app.providers,msgs,"low",ctx) if ctx.names()
                       else self.app.providers.chat(msgs,effort="low"))
            raw=strip_internal(out.text)
            summary=re.search(r"<image_summary>(.*?)</image_summary>",raw,re.S|re.I) if pictures else None
            if summary:
                if version==self.recalls[key] and pic_mid is not None:
                    self.s.image_note(pic_mid,summary[1])
                raw=raw[:summary.start()]+raw[summary.end():]
            inner,body=unpack_reply(raw)
            self.trace_output(out,inner or "群内点名",body,summary,
                              requested_model=getattr(getattr(self.app.providers,"config",None),"chat_model",""),
                              sys_prompt=msgs[0]["content"],user_prompt="这轮直接找你的是：\n"+focus,
                              tools_enabled=ctx.names(),msg_blocks=len(msgs))
            bubbles=self.bubbles(body)
            model=out.model
        except Exception as exc:
            model="local:"+type(exc).__name__
            bubbles=[]
        await self.finish(key,items,ctx,bubbles or ["唔，刚刚卡了一下。"],model,version)

    async def finish(self,key,items,ctx,bubbles,model,version):
        if version!=self.recalls[key]:
            items=[i for i in items if not i.qq or not self.s.recalled(key,i.qq)]
            if ctx.job:
                self.db.execute("UPDATE drawing_jobs SET status='cancelled',image=NULL WHERE id=?",(ctx.job,))
                ctx.job=None
            if not items:
                return
            bubbles=["我在呀，刚才有条消息撤回啦。"]
            model="local:recall"
        await self.deliver(key,bubbles,items,ctx,model,"direct")

    async def deliver(self,key,bubbles,items,ctx,model,track,*,trigger_actor=None,followup=False):
        if not self.app.allowed(key) or any(self.actor_blocked(key,i.actor) for i in items):
            if ctx and ctx.job:
                self.db.execute("UPDATE drawing_jobs SET status='cancelled',image=NULL WHERE id=? AND chat_key=?", (ctx.job,key))
            return
        outgoing=[[{"type":"text","data":{"text":b}}] for b in bubbles]
        if items and items[-1].qq:
            latest=items[-1]
            interleaved=self.db.execute("""SELECT 1 FROM group_window WHERE chat_key=? AND mid>? AND actor_id!=?
                                         AND recalled=0 LIMIT 1""",(key,latest.mid,latest.actor)).fetchone()
            if interleaved or latest.quote_batch:
                outgoing[0].insert(0,{"type":"reply","data":{"id":latest.qq}})
        if ctx and ctx.job:
            image=self.app.drawings.ready(key,ctx.job)
            outgoing[-1].append({"type":"image","data":{"file":"base64://"+base64.b64encode(image).decode("ascii")}})
        mid=self.s.outgoing(key,"\n\n".join(bubbles),self.clock())
        sending=perf_counter()
        status,ids,terminal=await self.app.bot.deliver(key,outgoing)
        with self.s.transaction():
            if ctx and ctx.job:
                self.app.drawings.receipt(ctx.job,terminal if len(outgoing)-len(ids)<=1 else "failed")
            visible=bubbles[:len(ids)] if status=="partial" else bubbles
            self.db.execute("UPDATE messages SET delivery_status=?,content=?,cold_status='group' WHERE id=?",
                            (status,"\n\n".join(visible),mid))
            self.db.executemany("INSERT INTO delivery_receipts VALUES(?,?,?)",[(mid,i,v) for i,v in enumerate(ids)])
            if ids:
                self.db.execute("UPDATE conversations SET last_bot_at=? WHERE chat_key=?",(self.clock(),key))
                if track=="ambient":
                    self.mark(key,"chime")
        if ids:
            actors={i.actor for i in items} if items else ({trigger_actor} if trigger_actor else set())
            delivered_at = self.clock()
            if track == "ambient" and not followup:
                self.settle_ignored(key)
                self.pending_chime[key] = {"at": delivered_at, "msgs": 0}
            else:
                self.pending_chime.pop(key, None)
            if self.app.owner and str(self.app.owner) in actors:
                self.record_affect(key, "owner_warmth", delivered_at)
            self.note_bot_reply(key,actors,track)
        emit("delivered",mid=mid,bubbles=visible,model=model,delivery_status=status,receipts=len(ids),ms=elapsed(sending))
        if self.app.observed:
            self.app.observed.put_nowait(dict(mid=mid,model=model,bubbles=bubbles,status=status,track=track,
                tools=ctx.trace if ctx else [],job=ctx.job if ctx else None,receipts=len(ids)))

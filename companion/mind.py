import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
import logging
import re
import unicodedata
from time import perf_counter, time

from .consolidate import Hippocampus
from .telemetry import current, emit, elapsed
from .models import Turn, strip_internal
from .persona import current_persona, profile_from_card, rank_anchors, select_anchors, system_prompt
from .psychology import translate_felt_sense


log = logging.getLogger(__name__)
TAG = re.compile(r"<\s*(/?)\s*inner[\s_-]*sense\s*[/]?[>＞]?",re.I)
ANSWER = re.compile(r"(?:^|[\s。])(?:回复正文|回复|正文|reply)\s*[:：]\s*",re.I)
STAGE_DIRECTION = re.compile(
    r"[（(](?:"
    r"\s*(?:__CHARACTER_NAME__)?(?:(?:轻轻|乖巧|乖乖|悄悄|软软|偷偷|默默|小声|赶紧|偷偷摸摸)地?)?"
    r"(?:内心[：:]|心想|心里想|小声嘀咕|叉腰|咽口水|拍肚皮|坐好|摇尾巴|"
    r"甩尾巴|摇了摇尾巴|鼓起腮帮|鼓着脸|鼓脸|眨眨眼|歪头|抱住|蹭蹭|探头|冒出|探出|"
    r"露(?:出|头|脸|个)|缩(?:回|进|了|着|起|脖)|钻(?:出|进|到|了)|趴(?:在|下|着|到|好)|"
    r"凑(?:近|过|上|到)|扑(?:过|向|进|上|到)|贴贴|晃(?:动|了|着|脑袋|尾巴)|"
    r"点头|摇头|低头|抬头|仰头|转圈|捂(?:住|着|脸|嘴|胸)|托腮|举手|叹气|"
    r"骄傲|挺胸|拍(?:了?拍)?胸|松(?:了?一?)?口气|偷笑|坏笑|干笑|傻笑|轻笑|得意|"
    r"抿嘴|撇嘴|嘟嘴|握拳|挥(?:了?挥)?手|招手|摊手|挑眉|皱眉|扶额|擦泪|抹泪|吸鼻|跺脚|"
    r"笑(?:了|着|眯眯|嘻嘻|出声|起来|(?=[)）]))|哭(?:了|着|唧唧|起来|(?=[)）]))|"
    r"吐舌|擦汗|星星眼|对手指|竖起|比心|吸溜)[^()（）\n]*"
    r"|[^()（）\n]*?(?:不用写|不写|不带|不加|别写|禁止写|换成|改用|用颜文字|颜文字|动作描写|括号动作|写动作|提示词|人设|字数上限|拆气泡|自我提醒)[^()（）\n]*"
    r")[)）]"
)
# Separate faces from prose before Markdown cleanup: stars and grave accents can be eyes.
FACE = re.compile(
    r"[（(][><Tt][_.-][><Tt][)）]|"
    r"(?:[٩୧ヾヽづ]|╰|╭)?[（(](?=[^()（）\n]{0,28}[ωᴗ▽ڡ﹃︿◡‸₃へДд益∀✧♡•˘´｀ಥっつ╹･^꒳ε˙])"
    r"[^()（）\n\u3400-\u9fff]{1,32}[)）](?:ﾉ[♡ﾞ]?|و✧?|۶|づ|つ|ノ|╯|╮|zzz|[oOy](?![a-zA-Z])|[♡✧♪])?"
)


def face_key(face):
    return "".join(unicodedata.normalize("NFKC", face).replace("\u200b", "").split()).casefold()


def faces(text):
    return [match.group() for match in FACE.finditer(text)]


def prompt_text(content):
    """Preserve the turn's text instructions without serializing its binary media."""
    if isinstance(content, list):
        content = "\n".join(part["text"] for part in content if part.get("type") == "text")
    text = re.sub(r"data:[\w.+-]+/[\w.+-]+;base64,[A-Za-z0-9+/=_-]+", "[附件]", content, flags=re.I)
    return strip_internal(text)


WRAPPER = re.compile(r"</?(?:escape|reply|response|final|model)[ \t]*>", re.I)
SECONDARY = re.compile(
    r"""<(?P<tag>text|span)\b[^>]*\bcolor\s*=\s*["']?secondary\b[^>]*>(?P<note>.*?)</(?P=tag)\s*>""",
    re.I | re.S,
)


def unpack_reply(raw):
    raw = strip_internal(raw)
    raw = SECONDARY.sub(lambda m: "<inner_sense>"+m["note"]+"</inner_sense>",raw)
    raw = WRAPPER.sub("", raw).strip().removeprefix("```text").removeprefix("```").removesuffix("```").strip()
    tags = list(TAG.finditer(raw))
    closing = next((t for t in tags if t[1]),None)
    if closing:
        opening = next((t for t in tags if not t[1] and t.end()<=closing.start()), None)
        inner = raw[opening.end() if opening else 0:closing.start()].strip()
        body = raw[closing.end():].strip()
        label = ANSWER.match(body)
        return inner, body[label.end():] if label else body
    if tags:
        before = raw[:tags[0].start()].strip()
        rest = raw[tags[0].end():].strip()
        if tags[0].group().rstrip(">＞").rstrip().endswith("/"):
            return "", rest or before
        marker = ANSWER.search(rest)
        if marker:
            return rest[:marker.start()].strip(),rest[marker.end():].strip()
        inner, newline, body = rest.partition("\n")
        if newline and body.strip():
            return inner, body.strip()
        if not before:
            sentences = re.split(r"(?<=[。！？!?])\s*", rest, maxsplit=1)
            if len(sentences)==2 and sentences[1]:
                return sentences[0], sentences[1]
        return rest, before
    return "",ANSWER.sub("",raw,count=1) if ANSWER.match(raw) else raw


def split_bubbles(body, previous_faces=(), self_names=()):
    names = list(dict.fromkeys(self_names or current_persona().self_names()))
    pat = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True) if n)
    if pat:
        body = re.sub(rf"(?m)^\s*\[?(?:{pat})\]?\s*[:：]\s*", "", body)
        stage_rx = re.compile(STAGE_DIRECTION.pattern.replace("__CHARACTER_NAME__", pat))
        body = stage_rx.sub("", body)
    else:
        body = STAGE_DIRECTION.sub("",body)
    avoid = {face_key(f) for f in previous_faces}
    # Use a placeholder only inside this call, so marks in the chosen face survive intact.
    marker = "\x00face\x00"
    body = body.replace(marker, "")
    chosen = next((m for m in FACE.finditer(body) if face_key(m.group()) not in avoid), None)
    body = FACE.sub(lambda m: marker if chosen and m.start()==chosen.start() else "", body)
    body = re.sub(r"(?m)^\s{0,3}(?:#{1,6}\s+|>\s*|[-*]\s+)","",body)
    body = body.replace("**","").replace("__","").replace("`","").strip()
    body = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"\1", body)
    body = re.sub(r"[ \t]{2,}", " ", body)
    if chosen:
        body = body.replace(marker, chosen.group())
    parts = [" ".join(p.splitlines()).strip() for p in re.split(r"\n\s*\n",body)]
    parts = [p for p in parts if p]
    return parts if len(parts)<=3 else [*parts[:2]," ".join(parts[2:])]


@dataclass
class Batch:
    texts: list = field(default_factory=list)
    waiters: list = field(default_factory=list)
    trace: object = None
    timer: asyncio.TimerHandle | None = None


class InboundDebouncer:
    def __init__(self, reply, window=1.8, combine="\n".join, begin=None):
        self.reply, self.window = reply,window
        self.combine = combine
        self.begin = begin
        self.pending = {}
        self.running = set()

    async def submit(self, key, text):
        loop = asyncio.get_running_loop()
        batch = self.pending.setdefault(key,Batch())
        if self.begin and not batch.texts:
            batch.trace = self.begin(key)
        if batch.timer:
            batch.timer.cancel()
        future = loop.create_future()
        batch.texts.append(text)
        batch.waiters.append(future)
        batch.timer = loop.call_later(self.window,self._launch,key)
        return await future

    def _launch(self, key):
        batch = self.pending.pop(key)
        batch.timer.cancel()
        task = asyncio.create_task(self._deliver(key,batch))
        self.running.add(task)
        task.add_done_callback(self.running.discard)
        return task

    async def flush(self, key):
        if key in self.pending:
            await self._launch(key)

    async def _deliver(self, key, batch):
        try:
            if batch.trace:
                with batch.trace.scope():
                    frags = [
                        (x[:300] if isinstance(x,str) else (
                            getattr(x,"text","")[:300]
                            or ("[戳一戳]" if getattr(x,"poke",False)
                                else "[语音消息]" if any(p.get("type")=="record" for p in getattr(x,"parts",()))
                                else "[图片/表情]")
                        ))
                        for x in batch.texts[:8]
                    ]
                    emit("debounce", count=len(batch.texts), ms=elapsed(batch.trace.start),
                         window_ms=round(self.window*1000), fragments=frags)
                    result = await self.reply(key,self.combine(batch.texts))
                    if not batch.trace.finished:
                        emit("skipped", reason="empty_or_recalled")
            else:
                result = await self.reply(key,self.combine(batch.texts))
        except asyncio.CancelledError:
            for future in batch.waiters:
                if not future.done():
                    future.cancel()
            raise
        except Exception as exc:
            for future in batch.waiters:
                if not future.done():
                    future.set_exception(exc)
        else:
            for future in batch.waiters:
                if not future.done():
                    future.set_result(result)


class Mind:
    def __init__(self, store, providers, clock=time, *, owner_profile_id="private:owner", persona=None):
        self.store, self.providers, self.clock = store,providers,clock
        providers.usage_store,providers.usage_clock=store,clock
        config = providers.config
        providers.ordinary_effort = store.default_effort(config.chat_url, config.chat_model)
        self.owner_profile_id = owner_profile_id
        self.persona = profile_from_card(persona or current_persona())
        self.hippocampus = Hippocampus(store,providers,persona=self.persona)
        self.locks = defaultdict(asyncio.Lock)
        self.inbound = InboundDebouncer(self.reply)

    def set_persona(self, profile):
        self.persona = profile_from_card(profile)
        self.hippocampus.persona = self.persona

    async def reply(self, key, text, *, owner=None, qq_id=None, fragments=(), images=(), skills=None, skill_turn=None):
        if key.startswith("group:"):
            raise ValueError("群聊使用独立滑窗")
        async with self.locks[key]:
            start, now = perf_counter(),self.clock()
            s = self.store
            conv = s.conversation(key)
            if conv is None:
                s.connect(key,key)
                conv = s.conversation(key)
            prior_last_user_at = conv["last_user_at"]
            gap_hours = 0.0 if prior_last_user_at is None else max(0.0, (now-prior_last_user_at)/3600)
            if owner is None:
                owner = conv["profile_id"] == self.owner_profile_id
            history = s.recent_transcript(key)
            parent = s.receive(key,text,now,qq_id,fragments=fragments)
            p = self.persona
            ranked = rank_anchors(text,history,profile=p)
            anchors = [a for a,_,_ in ranked]
            anchor_details = [dict(name=a.name,score=sc,matched=m,
                                   sample=a.good if owner else p.scrub_non_owner(a.good)) for a,sc,m in ranked]
            hits = []
            embed_ms = None
            active_memories = s.active(key)
            if active_memories:
                embed_start = perf_counter()
                vector, = await self.providers.embed([text],timeout=1.15)
                embed_ms = elapsed(embed_start)
                hits = s.recall(key,text,vector)
            working = s.working(key,now)
            whispers = [h.content for h in hits]
            if owner:
                whispers.extend("我喜欢的小细节："+row[0] for row in s.db.execute(
                    "SELECT trait FROM self_notes ORDER BY id DESC LIMIT 3"))
            topic = working.get("topic","")
            if topic:
                whispers.append("刚才聊到"+topic)
                if working.get("suggestion"):
                    whispers.append("上次说过："+working["suggestion"])
                if working.get("unfinished"):
                    whispers.append("还悬着："+"、".join(working["unfinished"]))
            psyche = s.psyche(key,now)
            top = anchors[0].name
            casual = top=="馋嘴" and all(a.name not in ("吐槽细节","让人说完","认错带玩笑") for a in anchors)
            felt = translate_felt_sense(psyche["mood"],psyche["relationship"],psyche["needs"],
                                        casual=casual, gap_hours=gap_hours)
            if felt:
                whispers.append(felt)
            previous = s.last_visible_reply(key)
            previous_faces = faces(previous)
            if previous_faces:
                whispers.append("上一句的小表情是"+"、".join(previous_faces)+"，这次换个神态，或只说话就好。")
            nuanced = top in ("认错带玩笑","学舌","被懂得","会错意")
            effort = "low" if nuanced else self.providers.ordinary_effort
            emit("recall_and_gate", embed_ms=embed_ms, anchors=[a.name for a in anchors],
                 anchor_details=anchor_details, felt_sense=felt, psyche=psyche, previous_faces=previous_faces,
                 whispers=list(whispers), working_state=working, effort=effort,
                 inbound_text=text[:600], memory_total=len(active_memories),
                 history_turns=len(history),
                 history_tail=[dict(role=m["role"],text=m["content"][:180]) for m in history[-4:]],
                 hits=[dict(id=h.id,topic=h.topic,content=h.content[:180],score=h.score,cos=h.cosine,lex=h.lexical) for h in hits])
            msgs = [dict(role="system",content=system_prompt(anchors,whispers,owner,profile=p)),*history,
                    dict(role="user",content=text)]
            # A previously unanswered inbound message belongs to the same user block.
            if history and history[-1]["role"]=="user":
                msgs[-2] = dict(role="user",content=history[-1]["content"]+"\n"+text)
                msgs.pop()
            if images:
                from .media import multimodal
                if any(picture.is_animated for picture in images):
                    msgs[0]["content"] += "\n标有 #1、#2 等角标的是同一张动图按时间先后抽取的关键帧。按编号对比哪些轮廓一开始就有、哪些东西是后来才出现的。只说看清的变化和文字，别凭颜色给画面补细节。"
                msgs[0]["content"] += "\n你正在看附图。把看得清的客观画面用不超过40个字写在 <image_summary>...</image_summary> 中，放在场景速记之前。这轮场景速记也写图里的东西。再直接跟对方聊图。"
                msgs[-1]["content"] = multimodal(msgs[-1]["content"],images)
            if skills and skill_turn and skill_turn.names():
                msgs[0]["content"] += "\n"+skills.instructions(skill_turn)
            # Tool continuations may append assistant and tool messages to this same list.
            system_text = prompt_text(msgs[0]["content"])
            user_text = prompt_text(msgs[-1]["content"])
            wait_ms = tokens = None
            request_start = perf_counter()
            note = ""
            out = None
            try:
                if skills and skill_turn and skill_turn.names():
                    out = await skills.chat(self.providers,msgs,effort,skill_turn)
                else:
                    out = await self.providers.chat(msgs,effort=effort)
                raw = strip_internal(out.text)
                summary = re.search(r"<image_summary>(.*?)</image_summary>",raw,re.S|re.I) if images else None
                if summary:
                    note = " ".join(summary[1].split())[:40]
                    s.image_note(parent,note)
                    raw = raw[:summary.start()]+raw[summary.end():]
                inner,body = unpack_reply(raw)
                inner = " ".join(inner.split())[:80] or anchors[0].name
                if images and not summary:
                    note = "收到图片，未取得画面速记"
                    s.image_note(parent,note)
                clean_target = body if owner else p.scrub_non_owner(body)
                bubbles = split_bubbles(clean_target, previous_faces, self_names=p.self_names())
                tr = current.get()
                if tr:
                    tr.shaping = dict(
                        raw_body=body[:800],
                        stripped_actions=bool(STAGE_DIRECTION.search(clean_target)),
                        faces_in_raw=faces(clean_target),
                        faces_avoided=list(previous_faces),
                        faces_kept=faces("\n".join(bubbles)),
                        bubble_count=len(bubbles),
                        total_chars=sum(len(b) for b in bubbles),
                    )
                model,ms = out.model,out.elapsed_ms
                wait_ms,tokens = out.gateway_wait_ms,out.output_tokens
                if not bubbles:
                    model = "local:empty-body"
            except Exception as exc:
                reason = f"HTTP{exc.status}" if hasattr(exc,"status") else type(exc).__name__
                log.warning("聊天请求失败 (%s)",reason)
                inner,bubbles,model,ms = "",[],"local:"+reason,round((perf_counter()-request_start)*1000)
            if not bubbles:
                bubbles = ["刚才没接上，请再说一次？"]
            emit("thought_decoded", inner_sense=inner, image_summary=note, model=model,
                 system_prompt=system_text, user_prompt=user_text,
                 requested_model=getattr(getattr(self.providers,"config",None),"chat_model",""),
                 effort=effort, tools_enabled=skill_turn.names() if (skills and skill_turn) else [],
                 message_blocks=len(msgs), visible_output="\n".join(bubbles)[:1000],
                 gateway_wait_ms=wait_ms, elapsed_ms=ms, output_tokens=tokens)
            mid = s.draft(key,parent,"\n\n".join(bubbles),inner,now)
            return Turn(mid,bubbles,inner,model,effort,ms,round((perf_counter()-start)*1000),
                        len(history),[a.name for a in anchors],hits,felt,topic,wait_ms,tokens)

    def acknowledge(self, key, turn, status="sent", visible=None):
        changed = self.store.delivered(key,turn.message_id,status,self.clock(),visible)
        if changed and status=="sent":
            if turn.model.startswith("local:"):
                self.store.db.execute("UPDATE messages SET cold_status='local' WHERE id=?",(turn.message_id,))
            else:
                self.hippocampus.schedule(key)

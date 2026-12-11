"""Full console read models and mutations for the authenticated Windows desktop."""
import asyncio
import hashlib
import json
import re
import time

import aiohttp
from aiohttp import web

from .config import SECRET
from .console_data import analytics, controls, engine_state, library, resolve_private_scope, trace_summaries
from .mind import strip_internal
from .policy import POLICY_DEFAULTS, policy_snapshot, validate_policy_patch
from .usage import per_turn

HIDDEN = {"reasoning_content", "reasoning_excerpt", "thinking_content", "analysis_content",
          "analysis", "thinking", "reasoning", "raw_output", "raw_json", "authorization", "api_key"} | SECRET
KEY_PATTERN = re.compile(r"(?i)\b(?:sk-[\w-]{10,}|(?:bearer\s+|gh[pousr]_)[\w.~+/=-]{12,})")


def disclose(value, credentials):
    """Keep input, authored character output and measured stages; remove provider internals."""
    if isinstance(value,dict):
        result={}
        for key,item in value.items():
            if str(key).lower() in HIDDEN:
                # The trace schema calls a conversation identifier "chat_key" too.
                if key!="chat_key" or not isinstance(item,str) or not re.fullmatch(r"(?:private|group):[1-9]\d{0,19}",item):
                    continue
            result[key]=disclose(item,credentials)
        return result
    if isinstance(value,(list,tuple)):
        return [disclose(v,credentials) for v in value]
    if isinstance(value,str):
        value=strip_internal(value)
        for secret in credentials:
            if secret:value=value.replace(secret,"[凭据已隐藏]")
        return KEY_PATTERN.sub("[凭据已隐藏]",value)
    return value


class Desk:
    def __init__(self,studio):
        self.studio=studio
        self.balance_cache=None
        self.write_lock=asyncio.Lock()

    @property
    def runtime(self):
        runtime=getattr(self.studio,"runtime",None)
        if runtime is None:
            raise web.HTTPConflict(reason="请先完成桌面向导")
        return runtime

    def credentials(self):
        values=self.studio.settings.value
        return [values.get(k,"") for k in SECRET]

    def result(self,value):
        return web.json_response(disclose(value,self.credentials()))

    def local_only(self,req):
        from .console import LOCAL
        if not req[LOCAL]:
            raise web.HTTPForbidden()

    def engine(self):
        c=self.studio.settings.value
        digest=hashlib.sha256(c["chat_key"].encode()).digest()
        balance=self.balance_cache[1] if self.balance_cache and self.balance_cache[0]==digest else None
        return engine_state(self.studio.settings,balance)

    async def balance(self,req):
        self.local_only(req)
        if not self.engine()["deepseek_configured"]:raise ValueError("请先配置官方直连渠道和密钥")
        value=self.studio.settings.value["chat_key"]
        async with self.studio.http.get("https://api.deepseek.com/user/balance",
                headers={"Authorization":"Bearer "+value},allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=10)) as response:
            if response.status!=200:raise ValueError("余额查询失败，请核对该渠道的凭据")
            data=await response.json(content_type=None)
        if type(data.get("is_available")) is not bool or not isinstance(data.get("balance_infos"),list):
            raise ValueError("余额接口数据格式异常")
        items=[]
        for item in data["balance_infos"]:
            if item.get("currency") not in ("CNY","USD"):raise ValueError("不支持的币种")
            clean={"currency":item["currency"]}
            for k in ("total_balance","granted_balance","topped_up_balance"):
                n=str(item.get(k,""))
                if not re.fullmatch(r"-?\d+(?:\.\d+)?",n):raise ValueError("余额数字格式异常")
                clean[k]=n
            items.append(clean)
        if self.studio.settings.value["chat_key"]!=value:raise web.HTTPConflict()
        data={"is_available":data["is_available"],"balance_infos":items}
        self.balance_cache=hashlib.sha256(value.encode()).digest(),data
        return self.result(data)

    async def stream(self,req):
        runtime=self.runtime
        token=req.cookies.get("studio_session")
        out=web.StreamResponse(headers={"Content-Type":"text/event-stream","Cache-Control":"no-store",
                                         "X-Content-Type-Options":"nosniff"})
        def authorized():
            session=self.studio.sessions.get(token)
            return session and session[0]>time.monotonic() and self.studio.runtime is runtime
        with runtime.bus.subscribe() as q:
            await out.prepare(req)
            await out.write(b": ready\n\n")
            while authorized():
                try:
                    packet=await asyncio.wait_for(q.get(),8)
                    if not authorized() or packet.get("stage")=="closed":break
                    body=json.dumps(disclose(packet,self.credentials()),ensure_ascii=False,separators=(",",":"))
                    frame=("data: "+body+"\n\n").encode("utf-8")
                except TimeoutError:
                    frame=b": live\n\n"
                try:await asyncio.wait_for(out.write(frame),3)
                except (ConnectionError,TimeoutError):break
        return out

    async def detail(self,req):
        runtime=self.runtime
        await runtime.bus.flush()
        db=runtime.s.db
        row=db.execute("SELECT * FROM neural_traces WHERE uid=?",(req.match_info["uid"],)).fetchone()
        if not row:raise web.HTTPNotFound()
        return self.result({**dict(row),"events":json.loads(row["events"]),"token_usage":per_turn(db,row["uid"])})

    async def read(self,req):
        from .persona import persona_snapshot
        app=self.runtime
        await app.bus.flush()
        name=req.match_info["name"]
        if name=="traces":value=trace_summaries(app.s.db)
        elif name=="analytics":value=analytics(app,int(req.query.get("days",7)),self.engine())
        elif name=="policy":value=policy_snapshot(app)
        elif name=="persona":value=persona_snapshot(app.persona)
        elif name=="library":value=library(app,req.query.get("scope"))
        elif name=="control":value=controls(app,self.engine())
        else:raise web.HTTPNotFound()
        return self.result(value)

    async def save_persona(self,method,body):
        from .persona import PERSONA_PRESETS,card_from_profile,persona_snapshot,profile_from_card,validate_persona_patch
        sync=body.pop("sync_wake_words",method=="preset")
        if type(sync) is not bool:raise ValueError("唤醒词开关无效")
        if method=="preset":
            label=body.get("preset","")
            if label not in PERSONA_PRESETS:raise ValueError("未知模板")
            card=PERSONA_PRESETS[label]
            profile=profile_from_card(card)
        else:
            profile=validate_persona_patch(self.runtime.persona,body)
            card=card_from_profile(profile)
        patch={"persona":card}
        if sync:patch["tuning"]={**self.studio.settings.value.get("tuning",{}),"wake_words":profile.suggested_wake_words()}
        await self.studio.save(patch)
        return persona_snapshot(self.runtime.persona)

    async def memory(self,req,mid,body):
        app=self.runtime
        scope=resolve_private_scope(app,body.get("scope") or req.query.get("scope"))
        db=app.s.db
        if mid is not None:
            record=db.execute("SELECT id FROM memories WHERE id=? AND scope_key=? AND status='active'",(mid,scope)).fetchone()
            if not record:raise web.HTTPNotFound()
        if req.method=="DELETE":
            return {"removed":app.s.retract_memory(scope,mid)}
        note=body.get("content","").strip()
        if not 1<=len(note)<=500:raise ValueError("记忆内容应为 1 至 500 字")
        vectors=await app.providers.embed([note],timeout=8)
        vector=vectors[0] if vectors else None
        if app is not self.studio.runtime:raise web.HTTPConflict()
        kind="preference" if re.search("喜欢|偏好|习惯|讨厌|过敏|爱吃|不吃|不喝|最爱",note) else "fact"
        topic=note[:24]
        with app.s.transaction():
            if mid is None:
                app.s.connect(scope,scope)
                source=app.s.outgoing(scope,"[手动登记记忆]",app.clock())
                db.execute("UPDATE messages SET delivery_status='sent',cold_status='manual',epoch=0 WHERE id=?",(source,))
            else:
                current=db.execute("SELECT id FROM memories WHERE id=? AND scope_key=? AND status='active'",(mid,scope)).fetchone()
                if not current:raise web.HTTPConflict()
                source=app.s.outgoing(scope,"[修订记忆]",app.clock())
                db.execute("UPDATE messages SET delivery_status='sent',cold_status='manual',epoch=0 WHERE id=?",(source,))
            new_id=app.s.add_memory(scope,source,kind,topic,note,vector,app.clock(),old=mid)
            if mid is not None and new_id!=mid:
                db.execute("UPDATE memories SET status='superseded',superseded_by=? WHERE id=? AND scope_key=?",(new_id,mid,scope))
        return {"id":new_id}

    async def write(self,req):
        async with self.write_lock:
            return await self.mutate(req)

    async def mutate(self,req):
        app=self.runtime
        name,ident,method=req.match_info["name"],req.match_info.get("ident"),req.method
        body=await req.json() if req.can_read_body else {}
        if not isinstance(body,dict):raise ValueError("需要 JSON 对象")
        cfg=self.studio.settings.value
        result={"ok":True}
        if name=="logout" and ident is None and method=="POST":
            self.studio.sessions.pop(req.cookies.get("studio_session"),None)
            response=web.json_response(result);response.del_cookie("studio_session",path="/")
            return response
        if name=="deepseek" and ident=="balance" and method=="POST":
            return await self.balance(req)
        if name=="persona" and ((method=="PUT" and ident is None) or (method=="POST" and ident=="preset")):
            return self.result(await self.save_persona(ident,body))
        if name=="policy":
            if ident is None and method=="PUT":
                values=validate_policy_patch(app.cfg,body)
                await self.studio.save({"tuning":values})
            elif ident=="reset" and method=="POST":
                await self.studio.save({"tuning":dict(POLICY_DEFAULTS)})
            elif ident=="cooldown" and method=="POST":
                scope=body.get("scope","all")
                gid,actor=body.get("group_id",""),body.get("actor_id","")
                if scope not in ("group","actor","all"):raise ValueError("未知冷却范围")
                if scope!="all" and (gid not in app.active_groups or scope=="actor" and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}",actor)):raise ValueError("冷却目标无效")
                app.groups.clear_cooldowns(scope,gid,actor)
            else:raise web.HTTPNotFound()
            return self.result(policy_snapshot(self.runtime))
        if name=="memories" and ((method=="POST" and ident is None) or (ident and method in ("PUT","DELETE"))):
            return self.result(await self.memory(req,int(ident) if ident else None,body))
        if name in ("groups","bots","friends"):
            target=ident if ident is not None else body.get("id","")
            if not isinstance(target,str) or not re.fullmatch(r"[1-9]\d{0,19}",target):raise ValueError("无效的账号或群号")
            if name!="groups" and target==cfg["owner"]:raise ValueError("主人不列入该名单")
            if ident and name=="groups" and method=="PUT":
                mode=body.get("mode","")
                if mode not in ("active","mention_only","paused") or target not in app.active_groups:raise ValueError("未知群或模式")
                await self.studio.save({"group_modes":{**cfg.get("group_modes",{}),target:mode}})
            else:
                if not ((ident and method=="DELETE") or (ident is None and method=="POST")):raise web.HTTPNotFound()
                ids=list({"groups":app.active_groups,"friends":app.cfg.get("private_whitelist",[]),"bots":app.cfg.get("bot_ignore_qq",[])}[name])
                if method=="POST" and target not in ids:ids.append(target)
                if method=="DELETE" and target in ids:ids.remove(target)
                patch={"rules":{"bot_ids":ids}} if name=="bots" else {name:ids}
                if name=="groups" and method=="DELETE":patch["group_modes"]={k:v for k,v in cfg.get("group_modes",{}).items() if k!=target}
                await self.studio.save(patch)
        elif name=="books" and method=="POST" and not ident:
            title,note=body.get("title","").strip(),body.get("body","").strip()
            if not 1<=len(title)<=120 or not 1<=len(note)<=4000:raise ValueError("请填写读书卡标题和正文")
            cur=app.s.db.execute("INSERT INTO self_notes(trait,content,created) VALUES(?,?,?)",(title,note,app.clock()))
            result={"id":cur.lastrowid}
        elif name in ("group-notes","self-notes") and method=="DELETE" and ident:
            sql="DELETE FROM group_notes WHERE id=?" if name=="group-notes" else "DELETE FROM self_notes WHERE id=?"
            if not app.s.db.execute(sql,(int(ident),)).rowcount:raise web.HTTPNotFound()
        elif name=="reminders":
            scope="private:"+app.owner
            if ident and method=="DELETE":result=app.reminders.manage(scope,"cancel",id=int(ident))
            elif not ident and method=="POST":result=app.reminders.manage(scope,"create",text=body["text"],when=body["when"],repeat=body.get("repeat","once"))
            else:raise web.HTTPNotFound()
        elif name=="backup" and method=="POST" and not ident:
            self.local_only(req)
            result={"name":await self.studio.backup()}
        else:raise web.HTTPNotFound()
        return self.result(result)


def install(studio,app):
    desk=Desk(studio)
    app.router.add_get("/api/desk/stream",desk.stream)
    app.router.add_get("/api/desk/traces/{uid}",desk.detail)
    app.router.add_get("/api/desk/{name}",desk.read)
    app.router.add_route("*","/api/desk/{name}/{ident}",desk.write)
    app.router.add_route("*","/api/desk/{name}",desk.write)
    return desk

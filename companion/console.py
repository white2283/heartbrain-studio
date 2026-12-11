import asyncio
import ipaddress
import os
from collections import deque
from pathlib import Path
import secrets
import shutil
import httpx
import time
from urllib.parse import urlsplit
import aiohttp
from aiohttp import web
from .brand import TITLE,CHINESE,VERSION
from .config import Settings, PROVIDERS, Config
from .console_auth import dynamic, matches
from .engine import DesktopStore
from .transport import CompanionApp
from .studio_routes import install
from .usage import account
from .onebot import OneBot
from .persona import PERSONA_PRESETS,validate
from .providers import Providers, GatewayHTTPError

STATIC=Path(__file__).with_name("console_static")
LOCAL=web.RequestKey("local",bool)
def local(value):
    try:return ipaddress.ip_address(value).is_loopback
    except ValueError:return False
def json_rows(cursor):return [dict(r) for r in cursor]

class Studio:
    def __init__(self,home):
        self.home=Path(home)
        self.settings=Settings(self.home/"data")
        self.store=DesktopStore(self.settings.folder,self.settings.value)
        self.runtime=None
        self.provider=None
        self.tickets={}
        self.sessions={}
        self.failures={}
        self.listener=None
        self.lan_site=None
        self.lan_port=None
        self.guard=asyncio.Lock()
        self.runner=None
    def launch_url(self):
        now=time.monotonic()
        self.tickets={k:v for k,v in self.tickets.items() if v>now}
        token=secrets.token_urlsafe(32)
        self.tickets[token]=now+90
        return f"http://127.0.0.1:{self.port}/entry/{token}"
    def new_session(self,response,is_local):
        now=time.monotonic()
        token=secrets.token_urlsafe(32)
        self.sessions={k:v for k,v in self.sessions.items() if v[0]>now}
        self.sessions[token]=(now+12*3600,is_local)
        response.set_cookie("studio_session",token,httponly=True,samesite="Strict",path="/")
        return response
    async def start(self):
        self.http=aiohttp.ClientSession(trust_env=False)
        self.probe=OneBot(self.http)
        app=web.Application(client_max_size=128*1024,middlewares=[self.middleware])
        app.router.add_get("/health",self.health)
        app.router.add_get("/entry/{ticket}",self.entry)
        app.router.add_get("/",self.asset)
        app.router.add_get("/static/{name}",self.asset)
        app.router.add_post("/login",self.login)
        self.desk=install(self,app)
        app.router.add_get("/api/stream",self.desk.stream)
        app.router.add_route("*","/api/{name}",self.api)
        self.runner=web.AppRunner(app,access_log=None,shutdown_timeout=2)
        await self.runner.setup()
        site=web.TCPSite(self.runner,"127.0.0.1",0)
        await site.start()
        self.port=self.runner.addresses[0][1]
        await self.network()
        await self.reconnect()
    async def network(self):
        if self.settings.value["lan"] and not self.lan_site:
            other=web.TCPSite(self.runner,"0.0.0.0",0)
            await other.start()
            self.lan_site=other
            self.lan_port=next(p for h,p in self.runner.addresses if h=="0.0.0.0")
        elif not self.settings.value["lan"] and self.lan_site:
            await self.lan_site.stop()
            self.lan_site=self.lan_port=None
    async def reconnect(self):
        await self.disconnect()
        value=self.settings.value
        if self.store.owner != value["owner"]:
            new_store = DesktopStore(self.settings.folder,value)
            if not self.store.owner:
                columns = [row[1] for row in self.store.db.execute("PRAGMA table_info(token_usage)") if row[1] != "id"]
                fields = ",".join(columns)
                values = ",".join("?" for _ in columns)
                rows = self.store.db.execute(f"SELECT {fields} FROM token_usage")
                with new_store.transaction():
                    new_store.db.executemany(f"INSERT INTO token_usage({fields}) VALUES({values})",rows)
            self.store.close()
            self.store = new_store
        self.store.import_drawers(value)
        if value["finished"]:
            self.provider=Providers(Config.from_desktop(value))
            self.provider.usage_store=self.store
            self.runtime=CompanionApp.from_desktop(value,self.store,self.provider,on_change=self.runtime_changed,console_command=self.console_command)
            self.listener=asyncio.create_task(self.runtime.run())

    def runtime_changed(self, patch):
        self.settings.save(patch)
        if any(name in patch for name in ("friends","groups","shadow_groups")):
            self.store.import_drawers(self.settings.value)

    def console_command(self,text):
        parts=text.split(maxsplit=2)
        if len(parts)==1:
            if self.lan_port:
                return f"局域网工作台端口 {self.lan_port}，登录使用暗号加北京时间四位时分。"
            return "从 Windows 托盘选择「打开工作台」。可在保险箱开启局域网访问。"
        if len(parts)==3 and parts[1]=="prefix":
            phrase=parts[2]
            if not 8<=len(phrase)<=64 or any(ch.isspace() for ch in phrase):
                return "新暗号须为 8 至 64 个非空白字符。"
            self.settings.save({"passphrase":phrase})
            self.sessions={k:v for k,v in self.sessions.items() if v[1]}
            return "局域网暗号已更新，远程会话已退出。"
        return "用法 /console 或 /console prefix 新暗号"

    async def disconnect(self):
        if self.runtime:
            self.runtime.bus.publish({"stage":"closed"})
            await self.runtime.close()
            if self.listener:
                self.listener.cancel()
                await asyncio.gather(self.listener,return_exceptions=True)
            await self.runtime.bus.flush()
            self.runtime=self.listener=None
        if self.provider:
            await self.provider.http.aclose()
            self.provider=None

    async def stop(self):
        self.sessions.clear()
        await self.disconnect()
        await self.runner.cleanup()
        await self.http.close()
        self.store.close()

    @web.middleware
    async def middleware(self,req,handler):
        sock=req.transport.get_extra_info("sockname")
        is_local=bool(sock and sock[1]==self.port and local(req.remote or ""))
        host=urlsplit("//"+req.host).hostname
        try:ipaddress.ip_address(host or "")
        except ValueError:raise web.HTTPForbidden()
        if is_local and not local(host):raise web.HTTPForbidden()
        if not is_local and not self.settings.value["lan"]:raise web.HTTPForbidden()
        req[LOCAL]=is_local
        if req.method not in ("GET","HEAD"):
            if req.headers.get("X-Studio")!="1" or (req.headers.get("Origin") and req.headers["Origin"]!="http://"+req.host):
                raise web.HTTPForbidden()
        if req.path.startswith("/api/"):
            session=self.sessions.get(req.cookies.get("studio_session"))
            if not session or session[0]<time.monotonic() or session[1]!=is_local:raise web.HTTPUnauthorized()
        try:response=await handler(req)
        except (ValueError,TypeError,KeyError,IndexError) as exc:
            msg=str(exc) if type(exc) is ValueError and len(str(exc))<80 else "输入无效"
            return web.json_response({"error":msg},status=400)
        except (aiohttp.ClientError,httpx.HTTPError,GatewayHTTPError,TimeoutError,OSError):
            return web.json_response({"error":"连接失败，请检查地址、网络及凭据。"},status=502)
        response.headers.update({"Cache-Control":"no-store","Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff",
              "Content-Security-Policy":"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"})
        return response
    async def health(self,req):return web.json_response({"ok":True,"version":VERSION})
    async def entry(self,req):
        if not req[LOCAL] or self.tickets.pop(req.match_info["ticket"],0)<time.monotonic():raise web.HTTPForbidden()
        res=web.Response(status=303,headers={"Location":"/"})
        return self.new_session(res,True)
    async def asset(self,req):
        name=req.match_info.get("name","index.html")
        if name not in ("index.html","setup.html","setup.js","app.js","style.css","styles.css","charts.js"):raise web.HTTPNotFound()
        return web.FileResponse(STATIC/name)
    async def login(self,req):
        c=self.settings.value
        if not c["lan"] or req[LOCAL]:raise web.HTTPForbidden()
        now=time.time()
        trials=self.failures.setdefault(req.remote,deque(maxlen=5))
        if len(trials)==5 and now-trials[0]<300:raise web.HTTPTooManyRequests()
        phrase=(await req.json()).get("password","")
        if not matches(c["passphrase"],phrase,now):
            trials.append(now)
            raise web.HTTPUnauthorized()
        trials.clear()
        return self.new_session(web.json_response({"ok":True}),False)
    async def save(self,patch):
        async with self.guard:
            before=self.settings.value
            if patch.get("base_url",before["base_url"])!=before["base_url"] and "chat_key" not in patch:
                patch={**patch,"chat_key":""}
            if any(k in patch and patch[k]!=before[k] for k in ("http_url","ws_url")) and "bot_token" not in patch:
                patch={**patch,"bot_token":""}
            candidate=self.settings.candidate(patch)
            self.settings.replace(candidate)
            try:
                if any(before[k]!=candidate[k] for k in ("lan","passphrase","owner")):
                    self.sessions={k:v for k,v in self.sessions.items() if v[1]}
                    await self.network()
                if any(before[k]!=candidate[k] for k in ("http_url","ws_url","bot_token","owner","finished")):
                    await self.reconnect()
                elif self.runtime:
                    self.provider.config=Config.from_desktop(candidate)
                    self.store.import_drawers(candidate)
                    self.runtime.apply_desktop(candidate)
                    if before["paused"]!=candidate["paused"]:
                        await self.runtime.set_paused(candidate["paused"])
            except Exception:
                self.settings.replace(before)
                await self.network()
                await self.reconnect()
                raise

    async def backup(self):
        async with self.guard:
            if self.runtime: await self.runtime.bus.flush()
            return await asyncio.to_thread(self.store.backup)

    async def api(self,req):
        name=req.match_info["name"]
        c=self.settings.value
        if req.method=="GET":
            if name=="state":
                data={"brand":TITLE,"chinese":CHINESE,"version":VERSION,"config":self.settings.public(),
                      "online":bool(self.runtime and self.runtime.bot.online),"ffmpeg":bool((self.home/"tools"/"ffmpeg.exe").is_file() or shutil.which("ffmpeg")),"lan_port":self.lan_port,
                      "presets":PERSONA_PRESETS,"providers":PROVIDERS,"local":req[LOCAL]}
            elif name=="traces":
                if self.runtime: await self.runtime.bus.flush()
                data=json_rows(self.store.db.execute("SELECT id,uid AS turn,started,track,elapsed_ms,outcome FROM neural_traces ORDER BY id DESC LIMIT 240"))
            elif name=="stats":
                data=json_rows(self.store.db.execute("""SELECT date(created,'unixepoch','+8 hours') day,purpose,count(*) calls,
                    sum(prompt_tokens) input,sum(completion_tokens) output,sum(cached_tokens) cached FROM token_usage
                    GROUP BY day,purpose ORDER BY day DESC LIMIT 365"""))
            elif name=="memory":
                data=json_rows(self.store.db.execute("""SELECT m.id,m.content,m.status!='active' retired,
                    (SELECT p.id FROM memories p WHERE p.superseded_by=m.id AND p.scope_key=m.scope_key LIMIT 1) supersedes
                    FROM memories m WHERE m.scope_key=? ORDER BY m.id DESC LIMIT 150""",("private:"+c["owner"],)))
            elif name=="library":
                data=json_rows(self.store.db.execute("SELECT id,trait AS title,content AS body,created AS at FROM self_notes ORDER BY id DESC LIMIT 150"))
            elif name=="persona":data=c["persona"]
            else:raise web.HTTPNotFound()
            return web.json_response(data)
        if req.method!="POST":raise web.HTTPMethodNotAllowed(req.method,["GET","POST"])
        patch=await req.json()
        if not isinstance(patch,dict):raise ValueError("需要 JSON 对象")
        if name in ("settings","finish","probe_bot","groups","probe_model") and not req[LOCAL]:raise web.HTTPForbidden()
        if name in ("settings","finish"):
            if "finished" in patch:raise ValueError("请使用向导完成初始化")
            if name=="finish":patch["finished"]=True
            await self.save(patch)
            return web.json_response({"ok":True})
        if name in ("groups","probe_bot","probe_model"):
            test={k:v for k,v in patch.items() if k in ("http_url","ws_url","bot_token","provider","base_url","chat_key","chat_model")}
            if test.get("base_url",c["base_url"])!=c["base_url"]:test.setdefault("chat_key","")
            if test.get("http_url",c["http_url"])!=c["http_url"]:test.setdefault("bot_token","")
            candidate=self.settings.candidate(test)
            if name=="groups":
                data=await self.probe.action(candidate,"get_group_list")
                return web.json_response([{"id":str(g["group_id"]),"name":str(g.get("group_name",""))} for g in data])
            if name=="probe_bot":
                data=await self.probe.action(candidate,"get_login_info")
                async with asyncio.timeout(8):
                    async with self.http.ws_connect(candidate["ws_url"],headers=self.probe.headers(candidate)):pass
                return web.json_response({"nickname":data.get("nickname",""),"socket":True})
            async with self.guard, Providers(Config.from_desktop(candidate)) as probe:
                probe.usage_store=self.store
                with account("connection_test","private"):
                    result=await probe.chat([{"role":"user","content":"请用一句简短的问候测试连接。"}])
                reply=result.text
            return web.json_response({"reply":reply[:160]})
        if name=="backup":
            if not req[LOCAL]:raise web.HTTPForbidden()
            return web.json_response({"name":await self.backup()})
        if name in ("memory","library"):
            if not c["owner"]:raise ValueError("请先绑定主人")
            scope="private:"+c["owner"]
            if name=="library":
                title,body=patch.get("title"),patch.get("body")
                if not all(isinstance(s,str) and s.strip() for s in (title,body)) or len(title)>160 or len(body)>8000:raise ValueError("读书标题或正文无效")
                self.store.db.execute("INSERT INTO self_notes(trait,content,created) VALUES(?,?,?)",(title.strip(),body.strip(),time.time()))
            else:
                item=patch.get("id")
                if item is not None and type(item) is not int:raise ValueError("记忆编号无效")
                if patch.get("remove") is True:self.store.edit_memory(scope,item)
                else:
                    content=patch.get("content")
                    if not isinstance(content,str) or not 1<=len(content.strip())<=1200:raise ValueError("记忆正文无效")
                    store=self.store
                    vector=(await self.provider.embed([content]))[0] if self.provider else None
                    if self.store is not store:raise ValueError("当前账号已切换")
                    store.edit_memory(scope,item,content.strip(),vector)
            return web.json_response({"ok":True})
        if name=="persona":await self.save({"persona":validate(patch)})
        elif name=="rules":await self.save({"rules":patch})
        elif name=="pause":await self.save({"paused":not c["paused"]})
        else:raise web.HTTPNotFound()
        return web.json_response({"ok":True})

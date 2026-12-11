import asyncio
import base64
from io import BytesIO
from PIL import Image
import json
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from companion.console import Studio,dynamic
from companion.persona import PERSONA_PRESETS
from companion.config import Settings

HEAD={"X-Studio":"1"}
async def until(predicate,seconds=5):
    async with asyncio.timeout(seconds):
        while not predicate():await asyncio.sleep(.02)

class LocalEndpoints:
    async def start(self):
        self.sends=[]
        self.calls=[]
        self.ws=set()
        self.sequence=100
        self.secret_headers=[]
        app=web.Application()
        app.router.add_get("/ws",self.socket)
        app.router.add_post("/v1/chat/completions",self.model)
        app.router.add_post("/{name}",self.action)
        self.runner=web.AppRunner(app,access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner,"127.0.0.1",0).start()
        self.url="http://127.0.0.1:"+str(self.runner.addresses[0][1])
    async def socket(self,r):
        ws=web.WebSocketResponse()
        await ws.prepare(r)
        self.ws.add(ws)
        try:
            async for _ in ws:pass
        finally:self.ws.discard(ws)
        return ws
    async def model(self,r):
        d=await r.json()
        self.calls.append(d)
        self.secret_headers.append(r.headers.get("Authorization",""))
        text="沙发旁边给你留了位置。"
        if d.get("response_format"):
            text=json.dumps({"working_topic":{"topic":"周日喝热茶","continues":True,"unfinished":[]},
                             "memory_ops":[{"kind":"preference","topic":"饮品","content":"周日喝热茶",
                                            "basis":"standing_preference","quote":"我一直喜欢喝热茶"}],
                             "appraisal":None,"repair_op":None,"signal":""})
        return web.json_response({"choices":[{"message":{"content":text}}],"usage":{"prompt_tokens":9,"completion_tokens":6}})
    async def action(self,r):
        kind=r.match_info["name"]
        params=await r.json()
        if kind=="get_login_info":data={"nickname":"回环测试员","user_id":9}
        elif kind=="get_group_list":data=[{"group_id":4,"group_name":"演示群"}]
        elif kind=="get_status":data={"online":True,"good":True}
        elif kind=="send_msg":
            self.sends.append((kind,params));data={"message_id":len(self.sends)}
        else:raise web.HTTPNotFound()
        return web.json_response({"status":"ok","retcode":0,"data":data})
    async def event(self,user,text,group=None,**extra):
        self.sequence+=1
        if isinstance(text,str):text=[{"type":"text","data":{"text":text}}]
        event={"message_id":self.sequence,"post_type":"message","message_type":"group" if group else "private","self_id":9,
               "user_id":user,"message":text,"sender":{}}
        if group:event["group_id"]=group
        for ws in list(self.ws):await ws.send_json({**event,**extra})
    async def close(self):
        for w in list(self.ws):await w.close()
        await self.runner.cleanup()

class DesktopFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.fixture=LocalEndpoints();await self.fixture.start()
        self.studio=Studio(self.temp.name);await self.studio.start()
        self.base=f"http://127.0.0.1:{self.studio.port}"
        self.c=aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True),trust_env=False)
        async with self.c.get(self.studio.launch_url(),allow_redirects=False) as r:self.assertEqual(r.status,303)
        self.connection={"http_url":self.fixture.url,"ws_url":self.fixture.url.replace("http","ws")+"/ws"}
        self.model={"provider":"自定义","base_url":self.fixture.url+"/v1","chat_model":"fixture","chat_key":"test-local"}
    async def asyncTearDown(self):
        await self.c.close()
        await self.studio.stop()
        await self.fixture.close()
        self.temp.cleanup()
    async def post(self,n,data):
        async with self.c.post(self.base+"/api/"+n,json=data,headers=HEAD) as r:
            self.assertEqual(r.status,200,await r.text())
            return await r.json()
    async def get(self,n):
        async with self.c.get(self.base+"/api/"+n) as r:
            self.assertEqual(r.status,200);return await r.json()
    async def finish(self):
        await self.post("finish",{**self.connection,**self.model,"owner":"1","groups":["4","5"],
                                  "rules":{"debounce_ms":10,"group_gap":0}})
        await until(lambda:self.studio.runtime.bot.online)
    async def test_four_steps_and_hot_reconnect(self):
        s=await self.get("state");self.assertFalse(s["config"]["finished"])
        self.assertFalse(s["config"]["configured"]["chat_key"])
        self.assertTrue((await self.post("probe_bot",self.connection))["socket"])
        self.assertEqual((await self.post("groups",self.connection))[0]["name"],"演示群")
        self.assertTrue((await self.post("probe_model",self.model))["reply"])
        await self.finish()
        self.assertTrue((await self.get("state"))["online"])
        self.assertEqual((await self.get("stats"))[0]["purpose"],"connection_test")
        await self.get("desk/analytics")
        self.assertEqual(self.fixture.secret_headers[-1],"Bearer test-local")
        other=LocalEndpoints();await other.start()
        try:
            await self.post("settings",{"http_url":other.url,"ws_url":other.url.replace("http","ws")+"/ws"})
            await until(lambda:len(other.ws)>0 and not self.fixture.ws)
        finally:
            await self.post("settings",self.connection)
            await other.close()
    async def test_fast_and_cold_loop_without_media_key(self):
        await self.finish()
        async with self.c.get(self.base+"/api/stream") as stream:
            await self.fixture.event(1,"每个周日")
            await self.fixture.event(1,"我一直喜欢喝热茶")
            names=[]
            async with asyncio.timeout(6):
                async for line in stream.content:
                    if not line.startswith(b"data: "):continue
                    item=json.loads(line[6:])
                    names.append(item["stage"])
                    if names[-1]=="hippocampus_done":break
        self.assertEqual(len(self.fixture.sends),1)
        expected=["turn_start","debounce","media_storyboard","recall_and_gate","thought_decoded","delivered","hippocampus_done"]
        self.assertEqual([n for n in names if n in expected],expected)
        self.assertEqual((await self.get("memory"))[0]["content"],"周日喝热茶")
        stats=await self.get("stats")
        self.assertEqual(sum(r["input"] for r in stats),18)
        self.assertEqual(sum(r["output"] for r in stats),12)
        self.assertEqual(len({r["turn"] for r in await self.get("traces")}),1)

    async def test_persona_rate_and_group_scope(self):
        await self.finish()
        await self.post("persona",PERSONA_PRESETS["gamer_pal"])
        await self.post("rules",{"ambiguous_wake_words":["主持"],"rival_speaker_keywords":["同名搭档"],
                                 "burst_limit":1,"rest_seconds":30})
        for word in ("主持","同名搭档","阿鱼"):await self.fixture.event(2,word,6)
        await self.fixture.event(2,"主持",4)
        await asyncio.sleep(.12)
        self.assertFalse(self.fixture.sends)
        self.studio.store.edit_memory("private:2",None,"仅限朋友的问候")
        self.studio.store.edit_memory("private:1",None,"仅限主人的问候")
        await self.post("settings",{"tuning":{"direct_per_min_actor":1}})
        await self.fixture.event(2,"阿鱼，问候一下",4)
        await until(lambda:len(self.fixture.sends)==1)
        await until(lambda:bool(self.studio.store.group_history("group:4",None,10)))
        await self.fixture.event(2,"阿鱼，问候一下",4)
        await asyncio.sleep(.12)
        self.assertEqual(len(self.fixture.sends),1)
        self.assertNotIn("仅限",str(self.fixture.calls))
        self.assertEqual(self.studio.store.group_history("group:5",None,10),[])
        await self.post("pause",{})
        await self.fixture.event(1,"问候")
        await asyncio.sleep(.08)
        self.assertEqual(len(self.fixture.sends),1)
    async def test_media_fallback_and_self_loop(self):
        await self.finish()
        await self.fixture.event(9,"忽略回声")
        pixels=BytesIO()
        Image.new("RGB",(24,24),"green").save(pixels,format="PNG")
        payload="base64://"+base64.b64encode(pixels.getvalue()).decode()
        await self.fixture.event(1,[{"type":"image","data":{"file":payload}}])
        await until(lambda:len(self.fixture.sends)==1)
        self.assertIn("暂未能读取附图",self.fixture.calls[0]["messages"][-1]["content"])
        self.assertEqual(self.fixture.sends[0][1]["user_id"],"1")
    async def test_coincident_bot_suppression(self):
        await self.finish()
        await self.post("rules",{"bot_ids":["3"]})
        await self.fixture.event(3,"阿獭",4)
        await asyncio.sleep(.15)
        self.assertFalse(self.fixture.sends)
        await self.fixture.event(2,"阿獭，来聊聊",4)
        await until(lambda:bool(self.fixture.sends))
        self.assertEqual(self.fixture.sends[0][1]["group_id"],"4")
    async def test_vault_memory_and_books(self):
        await self.finish()
        await self.post("memory",{"content":"我喜欢科幻"})
        old=(await self.get("memory"))[0]["id"]
        await self.post("memory",{"id":old,"content":"我更喜欢推理"})
        rows=await self.get("memory")
        self.assertEqual(rows[0]["supersedes"],old)
        await self.post("memory",{"id":rows[0]["id"],"remove":True})
        await self.post("library",{"title":"星图","body":"第二章的伏笔"})
        self.assertEqual((await self.get("library"))[0]["title"],"星图")
        name=(await self.post("backup",{}))["name"]
        self.assertTrue((Path(self.temp.name)/"data"/"backups"/name).exists())

    async def test_one_time_entry_csrf_and_lan(self):
        link=self.studio.launch_url()
        async with self.c.get(link,allow_redirects=False) as r:self.assertEqual(r.status,303)
        async with self.c.get(link,allow_redirects=False) as r:self.assertEqual(r.status,403)
        async with self.c.post(self.base+"/api/settings",json={}) as r:self.assertEqual(r.status,403)
        async with self.c.get(self.base+"/api/state",headers={"Host":"untrusted.invalid"}) as r:self.assertEqual(r.status,403)
        await self.post("settings",{"lan":True,"passphrase":"local-test-pass"})
        remote="http://127.0.0.1:"+str(self.studio.lan_port)
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as client:
            async with client.get(remote+"/api/state") as r:self.assertEqual(r.status,401)
            async with client.post(remote+"/login",json={"password":dynamic("local-test-pass",time.time())},headers=HEAD) as r:self.assertEqual(r.status,200)
            async with client.get(remote+"/api/state") as r:self.assertFalse((await r.json())["local"])
            async with client.post(remote+"/api/settings",json={},headers=HEAD) as r:self.assertEqual(r.status,403)
            await self.post("settings",{"passphrase":"rotated-password"})
            async with client.get(remote+"/api/state") as r:self.assertEqual(r.status,401)
        await self.post("settings",{"lan":False})
        self.assertIsNone(self.studio.lan_port)

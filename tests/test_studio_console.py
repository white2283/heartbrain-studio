"""Authenticated full-console integration, including data ownership and lexical fallback."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

import aiohttp
from aiohttp import web

from companion.console import Studio
from companion.persona import PERSONA_PRESETS
from zipfile import ZipFile
from companion.config import DEFAULT, SECRET
from companion.console_data import engine_state
from companion.studio_routes import Desk, disclose


class ConsoleDisclosure(unittest.TestCase):
    def test_trace_export_keeps_prompt_and_character_mood_only(self):
        fake_credential="synthetic value"
        payload={"input":"prompt with "+fake_credential,"events":[{"stage":"thought_decoded","data":{
            "inner_sense":"角色有一点好奇","reasoning_content":"never-display","reasoning_excerpt":"private",
            "user_prompt":"问候","text":"<think>hidden</think>你好"}}],"authorization":"private"}
        safe=disclose(payload,[fake_credential])
        self.assertEqual(safe["events"][0]["data"],dict(inner_sense="角色有一点好奇",user_prompt="问候",text="你好"))
        self.assertNotIn(fake_credential,json.dumps(safe))
        self.assertNotIn("authorization",safe)
        self.assertEqual(disclose({"chat_key":"private:41","config":{"chat_key":fake_credential}},[fake_credential]),
                         {"chat_key":"private:41","config":{}})

    def test_all_saved_credentials_and_exact_official_balance_origin(self):
        secret_values={name:"fixture-value-"+name for name in SECRET}
        value={**DEFAULT,**secret_values}
        settings=SimpleNamespace(value=value)
        desk=Desk(SimpleNamespace(settings=settings))
        sample={"drawing_token":value["drawing_token"],"prompt":" ".join(secret_values.values())}
        output=disclose(sample,desk.credentials())
        self.assertNotIn("drawing_token",output)
        self.assertTrue(all(raw not in output["prompt"] for raw in secret_values.values()))
        for url,allowed in [("https://api.deepseek.com/v1",True),("http://api.deepseek.com",False),
                            ("https://api.deepseek.com.invalid",False),("https://api.deepseek.com:443/v1",False),
                            ("https://api.deepseek.com@invalid.example",False)]:
            with self.subTest(url=url):
                value["base_url"]=url
                self.assertEqual(engine_state(settings,None)["deepseek_configured"],allowed)


class StudioWorkbench(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self.close_temp)
        async def fake(req):
            if req.path=="/ws":
                ws=web.WebSocketResponse();await ws.prepare(req)
                async for _ in ws:pass
                return ws
            return web.json_response({"status":"ok","retcode":0,"data":{"nickname":"合成伙伴","user_id":37}})
        testapp=web.Application();testapp.router.add_route("*","/{rest:.*}",fake)
        self.fake_runner=web.AppRunner(testapp,access_log=None);await self.fake_runner.setup()
        net=web.TCPSite(self.fake_runner,"127.0.0.1",0);await net.start()
        self.addAsyncCleanup(self.fake_runner.cleanup)
        link="127.0.0.1:"+str(self.fake_runner.addresses[0][1])
        self.studio=Studio(Path(self.temp.name))
        self.studio.settings.save({"owner":"41","provider":"Ollama","base_url":"http://"+link+"/v1",
            "chat_model":"example","http_url":"http://"+link,"ws_url":"ws://"+link+"/ws","finished":True})
        await self.studio.start();self.addAsyncCleanup(self.studio.stop)
        self.http=aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        self.addAsyncCleanup(self.http.close)
        async with self.http.get(self.studio.launch_url()) as res:self.assertEqual(res.status,200)
        self.base="http://127.0.0.1:"+str(self.studio.port)+"/api/desk/"

    async def close_temp(self):self.temp.cleanup()

    async def request(self,method,path,body=None,status=200):
        async with self.http.request(method,self.base+path,json=body,headers={"X-Studio":"1"}) as res:
            self.assertEqual(res.status,status,(path,await res.text()))
            if status!=200:return
            return await res.json()

    async def test_library_edits_scoped_and_recall_without_vector(self):
        await self.request("POST","friends",{"id":"43"})
        for scope,content in [("private:41","喜欢红茶"),("private:43","喜欢乌龙茶")]:
            await self.request("POST","memories",{"scope":scope,"content":content})
        owner=await self.request("GET","library");friend=await self.request("GET","library?scope=private:43")
        self.assertEqual([m["content"] for m in owner["memories"]],["喜欢红茶"])
        self.assertEqual([m["content"] for m in friend["memories"]],["喜欢乌龙茶"])
        mid=owner["memories"][0]["id"]
        await self.request("DELETE",f"memories/{mid}?scope=private:43",status=404)
        result=await self.request("PUT",f"memories/{mid}",{"scope":"private:41","content":"最近改喝花茶"})
        self.assertTrue(self.studio.runtime.s.recall("private:41","花茶"))
        await self.request("DELETE",f'memories/{result["id"]}?scope=private:41')
        await self.request("POST","books",{"title":"合成阅读","body":"书页上的春天"})
        self.assertEqual((await self.request("GET","library"))["notes"][-1]["content"],"书页上的春天")
        self.assertFalse((await self.request("GET","library?scope=private:43"))["notes"])

    async def test_live_data_and_desktop_mutations_share_runtime(self):
        await self.request("POST","groups",{"id":"44"})
        await self.request("PUT","groups/44",{"mode":"mention_only"})
        await self.request("POST","bots",{"id":"45"})
        await self.request("PUT","policy",{"max_ambient_chain":5,"ambiguous_wake_words":["伙伴"]})
        self.assertEqual((await self.request("GET","policy"))["values"]["max_ambient_chain"],5)
        ctl=await self.request("GET","control")
        self.assertEqual(ctl["groups"][0]["mode"],"mention_only")
        self.assertIn("45",ctl["bots"])
        for mode in ("paused","active"):
            await self.request("PUT","groups/44",{"mode":mode})
            control=await self.request("GET","control")
            analytics=await self.request("GET","analytics")
            self.assertEqual(control["groups"][0]["mode"],mode)
            self.assertEqual(analytics["gauges"]["group"]["mode"],mode)
            self.assertEqual(self.studio.runtime.group_modes.get("44","active"),mode)
        got=await self.request("POST","persona/preset",{"preset":"blank_custom","sync_wake_words":True})
        self.assertEqual(got["profile"]["bot_name"],PERSONA_PRESETS["blank_custom"]["nickname"])
        self.assertEqual(self.studio.settings.value["persona"]["nickname"],got["profile"]["bot_name"])
        run=self.studio.runtime
        t=run.bus.start("private:41","private",run.clock())
        t.emit("thought_decoded",system_prompt="合成角色提示",user_prompt="你好",inner_sense="平静")
        t.emit("skipped",reason="synthetic")
        summaries=await self.request("GET","traces")
        detail=await self.request("GET","traces/"+summaries[0]["uid"])
        self.assertEqual(detail["events"][1]["data"]["system_prompt"],"合成角色提示")
        for days in (7,14,30):
            metrics=await self.request("GET","analytics?days="+str(days))
            self.assertEqual(len(metrics["daily"]),days)
            self.assertEqual(len(metrics["tokens"]["daily"]),days)
            self.assertEqual(len(metrics["hourly"]),24)
        await self.request("POST","policy/cooldown",{"scope":"all"})
        await self.request("POST","policy/reset",{})
        archive=await self.request("POST","backup",{})
        self.assertIn(archive["name"],[b["name"] for b in (await self.request("GET","control"))["backups"]])
        with ZipFile(run.s.folder/"backups"/archive["name"]) as bundle:
            path=Path(self.temp.name)/"test-snapshot.sqlite"
            path.write_bytes(bundle.read("companion.db"))
            with closing(sqlite3.connect(path)) as snapshot:
                self.assertEqual(snapshot.execute("SELECT count(*) FROM neural_traces").fetchone()[0],1)
        await self.request("GET","analytics?days=5",status=400)
        async with self.http.post(self.base+"logout") as res:self.assertEqual(res.status,403)
        await self.request("POST","logout",{})
        await self.request("GET","control",status=401)

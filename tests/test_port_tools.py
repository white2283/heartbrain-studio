"""Native tool continuations, request identity, and offline HTTP boundary checks."""
import asyncio
import ipaddress
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from companion.config import Config, DEFAULT
from companion.providers import Providers
from companion.skills import Skills, SkillTurn
from companion.store import CompanionStore
from companion.transport import CompanionApp, Incoming, text_segment
from companion.web import public_ips, public_query, public_read, web_fetch


def tool_message(ident, name, args):
    return {"role":"assistant", "content":None, "tool_calls":[{
        "id":ident, "type":"function", "function":{"name":name, "arguments":json.dumps(args)},
        "extra_content":{"google":{"thought_signature":"fixture-signature"}},
    }]}


class ToolLoop(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = CompanionStore(":memory:")
        self.addCleanup(self.store.close)
        self.clock = [1000.]
        self.robot = SimpleNamespace(api=AsyncMock(return_value={}))
        self.skills = Skills(self.store,None,None,self.robot,lambda:self.clock[0],owner_id="operator")

    async def test_three_continuations_keep_model_destination_and_tool_receipts(self):
        original = Config("first-fixture", provider="custom", chat_url="https://first.invalid/v1/chat/completions", chat_model="text-one")
        changed = Config("alternate-fixture", provider="custom", chat_url="https://another.invalid/v1/chat/completions", chat_model="text-two")
        link = "https://example.invalid/station"
        messages = [tool_message("a","web_search",{"query":"public station"}),
                    tool_message("b","web_fetch",{"url":link}),
                    tool_message("c","send_poke",{}), {"role":"assistant","content":"已核对铭牌。"}]
        requests = []
        ctx = SkillTurn("private:operator","operator",True,False,"查网页，然后戳我一下")
        async with Providers(original) as provider:
            async def scripted(url, key, body, _phases):
                i = len(requests)
                requests.append((url,key,body["model"],tuple(t["function"]["name"] for t in body.get("tools",())),
                                 list(body["messages"])))
                provider.config = changed
                return {"choices":[{"message":messages[i]}], "model":"fixture-result"}
            provider.post = scripted
            search = AsyncMock(return_value=[{"url":link}])
            fetch = AsyncMock(return_value={"source":link,"text":"nameplate"})
            with patch("companion.skills.web_search",search), patch("companion.skills.web_fetch",fetch):
                out = await self.skills.chat(provider, [{"role":"system","content":"检索公开资料"},
                    {"role":"user","content":ctx.text}], "low",ctx)
        self.assertEqual(out.text,"已核对铭牌。")
        self.assertEqual(len(requests),4)
        self.assertEqual([r[:3] for r in requests], [(original.chat_url,original.chat_key,original.chat_model)]*4)
        self.assertTrue(all(set(r[3])=={"web_search","web_fetch","send_poke"} for r in requests[:3]))
        self.assertFalse(requests[3][3])
        final = requests[3][4]
        self.assertEqual([m["tool_call_id"] for m in final if m["role"]=="tool"], ["a","b","c"])
        self.assertEqual([m["tool_calls"][0]["extra_content"] for m in final if m["role"]=="assistant"],
                         [{"google":{"thought_signature":"fixture-signature"}}]*3)
        self.assertEqual([d["step"] for d in ctx.trace if d["ok"]], [1,2,3])
        self.robot.api.assert_awaited_once_with("send_poke",{"user_id":"operator"})

    async def test_fourth_action_is_rejected_and_group_quota_is_per_room(self):
        async def reply(*_,**kwargs):
            self.calls += 1
            message = tool_message(str(self.calls),"web_search",{"query":f"catalog entry {self.calls}"})
            return SimpleNamespace(tool_calls=message["tool_calls"], raw_message=message)
        self.calls = 0
        ctx = SkillTurn("group:fixture","person",False,False,"查文档")
        search = AsyncMock(return_value=[])
        provider = SimpleNamespace(chat=reply)
        msgs = [{"role":"system","content":"资料"},{"role":"user","content":"文档"}]
        with patch("companion.skills.web_search",search):
            with self.assertRaisesRegex(ValueError,"往返超限"):
                await self.skills.chat(provider,msgs,"low",ctx)
            self.assertEqual((self.calls,search.await_count), (4,3))
            for idx in (4,5):
                await self.skills.execute(ctx,"web_search",{"query":f"catalog entry {idx}"})
            # Identical arguments use the already returned result and consume no additional quota.
            await self.skills.execute(ctx,"web_search",{"query":"catalog entry 5"})
            with self.assertRaisesRegex(ValueError,"次数"):
                await self.skills.execute(ctx,"web_search",{"query":"catalog entry 6"})
            other = SkillTurn("group:other","person",False,False,"查文档")
            await self.skills.execute(other,"web_search",{"query":"catalog entry 6"})
            self.assertEqual(search.await_count,6)
            self.clock[0] += 601
            await self.skills.execute(ctx,"web_search",{"query":"catalog entry 6"})
            self.assertEqual(search.await_count,7)

    async def test_revoked_recipient_cannot_poke_or_receive_a_late_reply(self):
        ready, resume = asyncio.Event(), asyncio.Event()
        conf = {**DEFAULT, "owner":"1", "friends":["2"], "debounce_ms":1}
        async def waiting(_msgs, **kwargs):
            ready.set()
            await resume.wait()
            if self.turns == 0:
                self.turns += 1
                msg = tool_message("first","send_poke",{})
                return SimpleNamespace(text="",tool_calls=msg["tool_calls"],raw_message=msg)
            return SimpleNamespace(text="聊完了。",model="fixture",elapsed_ms=1,
                                   gateway_wait_ms=1,output_tokens=5,tool_calls=[])
        self.turns = 0
        provider = SimpleNamespace(chat=waiting, config=Config("fixture"), ordinary_effort="low")
        app = CompanionApp.from_desktop(conf,self.store,provider)
        self.addAsyncCleanup(app.bot.http.aclose)
        self.addCleanup(app.groups.close)
        app.bot.http.post = AsyncMock(side_effect=AssertionError("失效目的地不得发送"))
        packet = Incoming("piece", "2", "戳我一下",text_segment("戳我一下"),False,False)
        job = asyncio.create_task(app.process_batch("private:2",[packet]))
        await asyncio.wait_for(ready.wait(),2)
        app.apply_desktop({**conf,"friends":[]})
        resume.set()
        await asyncio.wait_for(job,2)
        app.bot.http.post.assert_not_awaited()
        pending = self.store.db.execute("SELECT count(*) FROM messages WHERE role='assistant' AND delivery_status IN ('sent','pending')").fetchone()[0]
        self.assertEqual(pending,0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM poke_times").fetchone()[0],0)


class ReadOnlyWeb(unittest.IsolatedAsyncioTestCase):
    async def test_nonpublic_resolution_is_rejected_as_one_set(self):
        loop = asyncio.get_running_loop()
        for ips in ([],["127.0.0.1"],["1.1.1.1","::1"]):
            with self.subTest(ips=ips):
                rows = [(0,0,0,"",(ip,443)) for ip in ips]
                with patch.object(loop,"getaddrinfo",AsyncMock(return_value=rows)), self.assertRaises(ValueError):
                    await public_ips("fixture.invalid",443)
        resolver = AsyncMock(side_effect=AssertionError("非法输入不能触发解析"))
        with patch("companion.web.public_ips",resolver):
            for invalid in ("file:///sample", "https://guest@fixture.invalid/"):
                with self.assertRaises(ValueError):
                    await public_read(invalid,200)
        resolver.assert_not_awaited()
        with self.assertRaises(ValueError):public_query("联系方式 test@example.invalid")

    async def test_bounded_get_revalidates_redirect_and_keeps_original_host(self):
        observed = []
        async def handle(req):
            observed.append((req.method,req.url.host,req.headers["host"],req.extensions["sni_hostname"]))
            if req.headers["host"]=="catalog.invalid":
                return httpx.Response(302,headers={"location":"https://entry.invalid/article"})
            return httpx.Response(200,stream=httpx.ByteStream(b"<p>read-only</p>"))
        resolver = AsyncMock(side_effect=[[ipaddress.ip_address("1.1.1.1")], [ipaddress.ip_address("8.8.8.8")]])
        make_client = httpx.AsyncClient
        with patch("companion.web.public_ips",resolver), patch("companion.web.httpx.AsyncClient",
                side_effect=lambda **kw:make_client(transport=httpx.MockTransport(handle),**kw)):
            raw,source = await public_read("https://catalog.invalid/start",128)
        self.assertEqual(raw,b"<p>read-only</p>")
        self.assertEqual(source,"https://entry.invalid/article")
        self.assertEqual(observed,[("GET","1.1.1.1","catalog.invalid","catalog.invalid"),
                                   ("GET","8.8.8.8","entry.invalid","entry.invalid")])
        self.assertEqual([call.args[0] for call in resolver.await_args_list],["catalog.invalid","entry.invalid"])
        async def oversize(req):
            return httpx.Response(200,stream=httpx.ByteStream(b"abcde"))
        with patch("companion.web.public_ips",AsyncMock(return_value=[ipaddress.ip_address("1.1.1.1")])), \
             patch("companion.web.httpx.AsyncClient",side_effect=lambda **kw:make_client(transport=httpx.MockTransport(oversize),**kw)):
            with self.assertRaisesRegex(ValueError,"过大"):
                await public_read("https://example.invalid/entry",4)

    async def test_html_extraction_reads_visible_anchor_without_following_scripts(self):
        html = b'<script>hidden()</script><dt id="Station.roof">roof</dt><dd>brass plate</dd>'
        address = "https://example.invalid/reference"
        fetch = AsyncMock(return_value=(html,address))
        with patch("companion.web.public_read",fetch):
            result = await web_fetch(address,"Station.roof")
        self.assertEqual(result, {"source":address,"text":"roof brass plate"})
        fetch.assert_awaited_once()

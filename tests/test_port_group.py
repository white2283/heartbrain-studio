import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock,patch

from datetime import datetime, timedelta, timezone
from aiohttp import web
from companion.config import Config, DEFAULT
from companion.persona import PERSONA_PRESETS, profile_from_card
from companion.providers import Completion
from companion.mind import split_bubbles,unpack_reply
from companion.skills import SkillTurn
from companion.store import CompanionStore
from companion.transport import CompanionApp,text_segment
GROUP="synthetic-room"
ROOM="group:"+GROUP
DAY=datetime(2026,6,8,15,tzinfo=timezone(timedelta(hours=8))).timestamp()


OWNER_ID, BOT_ID, GUEST_ID, FIRST_ROOM, NEXT_ROOM, IGNORED_ID, FIRST_MEMBER, NEXT_MEMBER, THIRD_MEMBER, FOURTH_MEMBER = (str(10**5+i) for i in range(10))


class PublicGroupPipeline(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s=CompanionStore(":memory:")
        self.addCleanup(self.s.close)
        self.clock=[DAY]
        self.p=SimpleNamespace(config=Config("fixture",chat_model="test-model",provider="custom",chat_url="http://localhost"),chat=AsyncMock(return_value=Completion(
            text="<inner_sense>朋友</inner_sense>[阿獭]：好呀",model="fixture",tool_calls=(),
            gateway_wait_ms=2,elapsed_ms=5,output_tokens=4,raw_message={})))
        self.app=CompanionApp(dict(owner_qq="owner",http_url="http://localhost",ws_url="ws://localhost",
            group_whitelist=[GROUP],drawing_groups=[GROUP],debounce_ms=10,ambient_wait_ms=70),self.s,self.p,clock=lambda:self.clock[0])
        self.app.bot.self_id="bot"
        self.addAsyncCleanup(self.app.bot.http.aclose)
        self.addCleanup(self.app.groups.close)
        self.app.bot.deliver=AsyncMock(return_value=("sent",["receipt"],"sent"))

    def msg(self,qq,text,who="guest",*,at=None,ref=None,parts=None):
        seg=text_segment(text) if parts is None else parts
        if ref: seg.insert(0,{"type":"reply","data":{"id":ref}})
        if at: seg.insert(0,{"type":"at","data":{"qq":at}})
        return dict(user_id=who,group_id=GROUP,message_id=qq,post_type="message",sender=dict(nickname=who),message=seg)

    def recall(self,qq):
        return self.app.handle(dict(group_id=GROUP,user_id="guest",message_id=qq,post_type="notice",notice_type="group_recall"))

    async def test_batched_speakers_interleaving_quote_and_clean_prefix(self):
        handle=self.app.handle
        await asyncio.gather(handle(self.msg("a","一句",at="bot")),handle(self.msg("b","另一句","other",at="bot")))
        self.p.chat.assert_awaited_once()
        key,out=self.app.bot.deliver.await_args.args
        self.assertEqual(out[0],[{"type":"reply","data":{"id":"b"}},*text_segment("好呀")])
        await handle(self.msg("c","跟一句",who="other",ref="a"))
        history=self.s.recent_transcript(ROOM)
        self.assertIn({"role":"assistant","content":"好呀"},history)
        self.assertEqual(history[-1]["content"],"[other 回复 guest]：跟一句")

    async def test_listen_recall_images_and_reject_foreign_reference(self):
        self.app.bot.api=AsyncMock(return_value={})
        await self.app.handle(self.msg("a","",at="all",parts=[{"type":"image","data":{"file":"fixture.gif"}}]))
        self.app.bot.api.assert_not_awaited()
        self.p.chat.assert_not_awaited()
        self.assertIn("[图片]",self.s.recent_transcript(ROOM)[0]["content"])
        await self.recall("a")
        await self.app.handle(self.msg("a","迟到的副本",at="bot"))
        self.assertEqual(self.s.recent_transcript(ROOM),[])
        await self.app.handle(self.msg("b","大家说什么了",at="bot",ref="unverified"))
        self.app.bot.api.assert_not_awaited()
        self.assertNotIn("迟到",str(self.p.chat.await_args))

    async def test_only_owner_can_draw_and_no_group_admin_commands(self):
        self.app.drawings.generate=AsyncMock(side_effect=AssertionError("越权"))
        self.app.bot.api=AsyncMock()
        for i,msg in enumerate(["/model","/reset","/status","提醒我五分钟后交功课"]):
            await self.app.handle(self.msg(str(i),msg,"owner",at="bot"))
        self.p.chat.assert_not_awaited()
        self.app.bot.deliver.assert_not_awaited()
        await asyncio.gather(self.app.handle(self.msg("5","挑一杯","owner",at="bot")),
                             self.app.handle(self.msg("6","帮我画一幅风景",at="bot")))
        await self.app.handle(self.msg("7","重发上一张画"))
        self.app.drawings.generate.assert_not_awaited()
        self.assertNotIn("draw_image",str(self.p.chat.await_args))
        self.assertNotIn("主人",str(self.app.bot.deliver.await_args_list))
        forged=SkillTurn(ROOM,"guest",False,True,"帮我画一张图")
        with self.assertRaises(ValueError):
            await self.app.skills.execute(forged,"draw_image",{"prompt":"花"})

    async def test_group_and_person_rates_and_search_limit(self):
        for i in range(5):
            await self.app.handle(self.msg("peer"+str(i),"阿獭好呀"))
        self.assertEqual(self.p.chat.await_count,4)
        for i in range(6):
            await self.app.handle(self.msg("owner"+str(i),"阿獭好呀","owner"))
        self.assertEqual(self.p.chat.await_count,8)
        self.clock[0]+=60
        await self.app.handle(self.msg("later","阿獭在吗"))
        self.assertEqual(self.p.chat.await_count,9)
        with patch("companion.skills.web_search",AsyncMock(return_value=["result"])) as search:
            for _ in range(5):
                ctx=SkillTurn(ROOM,"guest",False,False,"查天气")
                await self.app.skills.execute(ctx,"web_search",{"query":"public weather"})
            with self.assertRaises(ValueError):
                await self.app.skills.execute(SkillTurn(ROOM,"other",False,False,"查天气"),"web_search",{"query":"weather"})
            self.assertEqual(search.await_count,5)
            self.clock[0]+=600
            await self.app.skills.execute(SkillTurn(ROOM,"other",False,False,"查天气"),"web_search",{"query":"weather"})

    async def test_ambient_bounds_and_interrupt(self):
        groups=self.app.groups
        await self.app.handle(self.msg("low1","哈哈哈"))
        await self.app.handle(self.msg("other1","你吃了吗",at="someone_else"))
        await asyncio.sleep(.09)
        self.p.chat.assert_not_awaited()
        await self.app.handle(self.msg("0","怎么老想着吃，小馋猫","owner"))
        self.assertTrue(groups.ambient_ready(ROOM))
        await self.recall("0")
        await asyncio.sleep(.09)
        self.p.chat.assert_not_awaited()
        await self.app.handle(self.msg("quiet","阿獭，先安静会儿","owner"))
        self.assertFalse(groups.ambient_ready(ROOM))
        await self.app.handle(self.msg("wake",self.app.persona.bot_name+"出来说话","owner"))
        self.assertEqual(self.p.chat.await_count,1)
        await self.app.handle(self.msg("new","大家中午吃啥呀","owner"))
        self.assertTrue(groups.ambient_ready(ROOM))
        groups.interrupt(ROOM)
        for i in range(100): groups.mark(ROOM,"chime")
        self.clock[0]+=10
        self.assertFalse(groups.ambient_ready(ROOM))
        self.clock[0]+=86400
        self.assertTrue(groups.ambient_ready(ROOM))
        self.clock[0]=DAY-13*3600
        self.assertFalse(groups.ambient_ready(ROOM))

    async def test_poke_and_foreign_receipt(self):
        self.app.bot.api=AsyncMock(return_value={})
        ctx=SkillTurn(ROOM,"peer",False,False,"戳了戳",True)
        self.assertTrue((await self.app.skills.execute(ctx,"send_poke",{}))["sent"])
        self.assertFalse((await self.app.skills.execute(SkillTurn(ROOM,"peer",False,False,"戳了戳",True),"send_poke",{}))["sent"])
        self.app.bot.api.assert_awaited_once_with("send_poke",{"user_id":"peer","group_id":GROUP})
        await self.app.handle(self.msg("hi","阿獭在吗"))
        self.assertTrue(self.s.group_receipt(ROOM,"receipt"))
        self.assertFalse(self.s.group_receipt("group:other","receipt"))

    async def test_interleaving_and_recall_during_generation(self):
        for retract in (False,True):
            with self.subTest(retract=retract):
                entered,release=asyncio.Event(),asyncio.Event()
                async def delayed(*args,**kwargs):
                    entered.set()
                    await release.wait()
                    return SimpleNamespace(text="旧稿的细节",model="fixture",tool_calls=())
                self.p.chat.side_effect=delayed
                suffix=str(retract)
                q="question"+suffix
                task=asyncio.create_task(self.app.handle(self.msg(q,"阿獭选哪种？")))
                await asyncio.wait_for(entered.wait(),2)
                other="later"+suffix
                await self.app.handle(self.msg(other,"插一句","other"))
                if retract:
                    await self.recall(other)
                release.set()
                await task
                _,parts=self.app.bot.deliver.await_args.args
                if retract:
                    self.assertNotIn("旧稿的细节",str(parts))
                    self.assertIn("撤回",str(parts))
                else:
                    self.assertEqual(parts[0][0],{"type":"reply","data":{"id":q}})

    def test_profile_supplies_group_identity_and_wake_names(self):
        profile = profile_from_card(PERSONA_PRESETS["gentle_cat"])
        self.app.persona = profile
        self.assertTrue(self.app.groups.is_wake_call(ROOM, profile.bot_name + "看看"))
        self.assertIn(profile.bot_name, self.app.groups.direct_system_prompt(ROOM))
        self.assertNotIn("阿獭", self.app.groups.direct_system_prompt(ROOM))

    async def test_anti_bot_pingpong_circuit_breaker(self):
        self.app.cfg["bot_ignore_qq"]=["ignored_bot"]
        await self.app.handle(self.msg("ig1","阿獭你好","ignored_bot",at="bot"))
        self.p.chat.assert_not_awaited()
        # Slow peer AI ping-ponging every 20s via @ / quote -> trips 5-turn breaker for 600s
        for i in range(7):
            self.clock[0]+=20
            await self.app.handle(self.msg("ai"+str(i),"阿獭继续聊呀","other_ai",at="bot"))
        self.assertEqual(self.p.chat.await_count,5)
        self.assertTrue(self.app.groups.actor_blocked(ROOM,"other_ai"))
        # Owner is never blocked during peer mute
        for i in range(6):
            self.clock[0]+=20
            await self.app.handle(self.msg("ow"+str(i),"阿獭我来啦","owner",at="bot"))
        self.assertEqual(self.p.chat.await_count,11)
        # Alternating two AIs on un-mentioned ambient -> trips 4-turn room ambient chain breaker
        before=self.p.chat.await_count
        for i in range(6):
            self.clock[0]+=25
            who="bot_a" if i%2==0 else "bot_b"
            await self.app.handle(self.msg("amb"+str(i),"大家觉得夜宵吃什么呢",who))
            await asyncio.sleep(.09)
        self.assertEqual(self.p.chat.await_count-before,4)
        self.assertFalse(self.app.groups.ambient_ready(ROOM))

    async def test_help_group_and_bot_commands_persist(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            db_path=Path(tmp,"cmd.db")
            cfg=dict(owner_qq=OWNER_ID,http_url="http://localhost",ws_url="ws://localhost",
                     group_whitelist=[FIRST_ROOM],drawing_enabled=False,debounce_ms=10)
            s=CompanionStore(db_path)
            app=CompanionApp(cfg,s,self.p)
            app.bot.self_id=BOT_ID
            sent=[]
            async def fake_deliver(key,bubbles):
                sent.append((key,bubbles[0][0]["data"]["text"]))
                return "sent",["r"+str(len(sent))],"sent"
            app.bot.deliver=fake_deliver
            try:
                # Non-owner and group /help must be ignored
                await app.handle(dict(user_id=GUEST_ID,post_type="message",message_id="x1",message=text_segment("/help")))
                await app.handle(dict(group_id=FIRST_ROOM,user_id=OWNER_ID,post_type="message",message_id="x2",message=text_segment("/help")))
                self.assertEqual(sent,[])
                # Owner private /help, /group add, /bot add
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="c1",message=text_segment("/help")))
                self.assertIn("/group add",sent[-1][1])
                self.assertFalse(app.allowed(f"group:{NEXT_ROOM}"))
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="c2",message=text_segment(f"/group add {NEXT_ROOM}")))
                self.assertTrue(app.allowed(f"group:{NEXT_ROOM}"))
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="c3",message=text_segment(f"/bot add {OWNER_ID}")))
                self.assertIn("不能把主人",sent[-1][1])
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="c4",message=text_segment(f"/bot add {IGNORED_ID}")))
                self.assertTrue(app.groups.actor_blocked(f"group:{NEXT_ROOM}",IGNORED_ID))
            finally:
                app.groups.close()
                await app.bot.http.aclose()
                s.close()
            # Restart on same DB -> whitelist & bot block persist, and /group del removes cleanly
            s2=CompanionStore(db_path)
            app2=CompanionApp(cfg,s2,self.p)
            app2.bot.self_id=BOT_ID
            app2.bot.deliver=fake_deliver
            try:
                self.assertTrue(app2.allowed(f"group:{NEXT_ROOM}"))
                self.assertTrue(app2.groups.actor_blocked(f"group:{NEXT_ROOM}",IGNORED_ID))
                await app2.handle(dict(user_id=OWNER_ID,post_type="message",message_id="c5",message=text_segment(f"/group del {FIRST_ROOM}")))
                self.assertFalse(app2.allowed(f"group:{FIRST_ROOM}"))
            finally:
                app2.groups.close()
                await app2.bot.http.aclose()
                s2.close()

    async def test_memory_commands_group_image_summary_notes_and_pruning(self):
        import sqlite3
        import tempfile
        from io import BytesIO
        from pathlib import Path
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            pic=folder/"ramen.png"
            Image.new("RGB",(24,24),"orange").save(pic)
            s=CompanionStore(folder/"v35.db")
            self.p.embed=AsyncMock(return_value=[[0.1]*1024])
            cfg=dict(owner_qq=OWNER_ID,http_url="http://localhost",ws_url="ws://localhost",
                     group_whitelist=[GROUP],drawing_enabled=False,cache_roots={"/cache":str(folder)},
                     debounce_ms=10,ambient_wait_ms=60,group_notes_every=4,group_notes_cooldown_s=10)
            app=CompanionApp(cfg,s,self.p,clock=lambda:self.clock[0])
            app.bot.self_id="bot"
            app.bot.api=AsyncMock(return_value={"file":"/cache/ramen.png"})
            sent=[]
            async def fake_deliver(key,bubbles):
                sent.append((key,[b[0]["data"]["text"] for b in bubbles]))
                return "sent",["rcpt"+str(len(sent))],"sent"
            app.bot.deliver=fake_deliver
            try:
                # 1. /memory add, /memory list, /memory del
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="m_add",
                                      message=text_segment("/memory add 主人最喜欢喝热的桂花乌龙茶")))
                self.assertIn("已存入长期记忆 #1",sent[-1][1][0])
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="m_ls",
                                      message=text_segment("/memory")))
                self.assertIn("桂花乌龙茶",sent[-1][1][0])
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="m_del",
                                      message=text_segment("/memory del 1")))
                self.assertEqual(len(s.active(f"private:{OWNER_ID}")),0)
                self.assertEqual(s.db.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0],0)

                # 2. Group image <image_summary> saved into group_history & wiped on recall
                self.p.chat.return_value=SimpleNamespace(
                    text="<image_summary>一碗铺满大片牛肉的红烧拉面</image_summary><inner_sense>馋了</inner_sense>看着好香呀！",
                    model="fixture",tool_calls=())
                img_parts=[{"type":"at","data":{"qq":"bot"}},{"type":"image","data":{"file":"ramen.png"}},
                           {"type":"text","data":{"text":"大家看我的夜宵"}}]
                await app.handle(self.msg("img1","",who="peer1",parts=img_parts))
                self.assertNotIn("image_summary",sent[-1][1][0])
                hist=s.recent_transcript(ROOM)
                self.assertTrue(any("一碗铺满大片牛肉的红烧拉面" in m["content"] for m in hist))
                await app.handle(dict(group_id=GROUP,user_id="peer1",message_id="img1",post_type="notice",notice_type="group_recall"))
                self.assertFalse(any("红烧拉面" in m["content"] for m in s.recent_transcript(ROOM)))

                # 3. Physically isolated group_notes (SQLite kernel rejects private:* keys!)
                with self.assertRaises(sqlite3.IntegrityError):
                    s.db.execute("INSERT INTO group_notes(chat_key,topic,note,updated) VALUES(?,'x','y',1)", ("private:"+OWNER_ID,))
                self.p.chat.return_value=SimpleNamespace(
                    text='{"notes":[{"topic":"阿杰口味","note":"阿杰周末聚餐偏爱炭火烤鱼"}]}',
                    model="fixture",tool_calls=())
                for idx in range(4):
                    await app.handle(self.msg("gn"+str(idx),"周末去吃炭火烤鱼吧",who="阿杰"))
                while app.groups.note_jobs:
                    await asyncio.sleep(.02)
                app.groups.interrupt(ROOM,clear_candidate=True)
                notes=s.group_impressions(ROOM)
                self.assertEqual(len(notes),1)
                self.assertIn("炭火烤鱼",notes[0]["note"])
                await app.handle(dict(user_id=OWNER_ID,post_type="message",message_id="gn_view",
                                      message=text_segment(f"/group notes {GROUP}")))
                self.assertIn("炭火烤鱼",sent[-1][1][0])

                # 4. 14-day group pruning keeps private:* intact and trims >14d excess group chatter
                old_ts=self.clock[0]-20*86400
                for k in range(40):
                    s.group_receive(ROOM,"old"+str(k),"peer1","阿杰",None,"二十天前的群闲聊",old_ts)
                res=s.prune_group_history(self.clock[0],keep_days=14,min_keep_per_group=30)
                self.assertGreaterEqual(res["deleted_group_messages"],10)
                self.assertGreaterEqual(s.db.execute("SELECT COUNT(*) FROM messages WHERE chat_key LIKE 'private:%'").fetchone()[0],3)
            finally:
                app.groups.close()
                await app.bot.http.aclose()
                s.close()

    async def test_hot_banter_sticker_vision_and_cold_room_skip(self):
        import tempfile
        from pathlib import Path
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            frames=[Image.new("RGB",(40,40),c) for c in ("navy","cyan","white")]
            meme=folder/"meme.gif"
            frames[0].save(meme,save_all=True,append_images=frames[1:],duration=80,loop=0)
            self.app.media.roots={"/cache":str(folder)}
            self.app.bot.api=AsyncMock(return_value={"file":"/cache/meme.gif"})
            # 1. Cold room (bot hasn't spoken) -> standalone sticker must NOT waste vision call
            await self.app.handle(self.msg("cold1","",who="owner",parts=[{"type":"image","data":{"file":"meme.gif"}}]))
            await asyncio.sleep(.09)
            self.p.chat.assert_not_awaited()
            # 2. Bot speaks in room -> enters 3-minute hot-banter window
            await self.app.handle(self.msg("w1","阿獭去炒两个菜","owner"))
            self.assertEqual(self.p.chat.await_count,1)
            self.clock[0]+=25
            self.p.chat.return_value=SimpleNamespace(
                text="<image_summary>一只举着黑锅铲发抖的小团子动图</image_summary><inner_sense>斗图</inner_sense>别拿黑锅嘲笑我嘛！",
                model="fixture",tool_calls=())
            # 3. Standalone mface / GIF sticker without @ or text -> triggers multimodal chime!
            await self.app.handle(self.msg("hot1","",who="owner",
                                           parts=[{"type":"mface","data":{"file":"meme.gif","summary":"[举锅发抖]"}}]))
            async with asyncio.timeout(3):
                while self.app.groups.timers or self.app.tasks:
                    await asyncio.sleep(.01)
            self.assertEqual(self.p.chat.await_count,2)
            req_content=self.p.chat.await_args.args[0][-1]["content"]
            self.assertIsInstance(req_content,list)
            self.assertEqual(req_content[1]["type"],"image_url")
            self.assertTrue(any("黑锅铲" in m["content"] for m in self.s.recent_transcript(ROOM)))

    async def test_owner_casual_speech_respects_ambient_rest_while_at_bypasses(self):
        before=self.p.chat.await_count
        # 4 un-mentioned ambient turns (even with owner speaking!) must trigger 10-min ambient rest
        for i in range(6):
            self.clock[0]+=25
            who="owner" if i%2==0 else "guest"
            await self.app.handle(self.msg("cas"+str(i),"今天晚饭吃什么好呢",who))
            await asyncio.sleep(.09)
        self.assertEqual(self.p.chat.await_count-before,4)
        self.assertFalse(self.app.groups.ambient_ready(ROOM))
        # Direct @ during mandatory ambient rest still replies immediately without unlocking ambient rest!
        await self.app.handle(self.msg("at_during_rest","帮我拍个板","owner",at="bot"))
        self.assertEqual(self.p.chat.await_count-before,5)
        self.assertFalse(self.app.groups.ambient_ready(ROOM))
        await self.app.handle(self.msg("peer_at_rest","也理理我","guest",at="bot"))
        self.assertEqual(self.p.chat.await_count-before,6)
        self.assertFalse(self.app.groups.ambient_ready(ROOM))

    async def test_group_poke_resolves_real_member_name_without_qq_tail(self):
        # 1. Member has spoken before -> group poke notice (no sender field) reuses stored group card
        await self.app.handle(dict(user_id=FIRST_MEMBER,group_id=GROUP,message_id="m_prev",post_type="message",
                                   sender=dict(card="秋林"),message=text_segment("大家好呀")))
        await self.app.handle(dict(post_type="notice",sub_type="poke",group_id=GROUP,user_id=FIRST_MEMBER,target_id="bot"))
        sent_prompt=str(self.p.chat.await_args.args[0])
        self.assertIn("[秋林]：戳了戳阿獭",sent_prompt)
        self.assertNotIn("群友"+FIRST_MEMBER[-4:],sent_prompt)
        # 2. Brand-new member pokes before speaking -> queries get_group_member_info and scrubs any accidental 群友XXXX
        self.app.bot.api=AsyncMock(return_value={"card":"阿狸"})
        self.p.chat.return_value=SimpleNamespace(text="<inner_sense>戳</inner_sense>群友9999找我玩呀",model="fixture",tool_calls=())
        await self.app.handle(dict(post_type="notice",sub_type="poke",group_id=GROUP,user_id=NEXT_MEMBER,target_id="bot"))
        self.app.bot.api.assert_awaited_once_with("get_group_member_info",{"group_id":GROUP,"user_id":NEXT_MEMBER})
        self.assertIn("[阿狸]：戳了戳阿獭",str(self.p.chat.await_args.args[0]))
        _,delivered=self.app.bot.deliver.await_args.args
        self.assertEqual(delivered[0][0]["data"]["text"],"你找我玩呀")

    async def test_multi_at_mention_preserves_second_target_name(self):
        # Reproduces "@阿獭 @蓝莓 你们俩都互相打个招呼" where @蓝莓 has never spoken yet
        self.app.bot.api=AsyncMock(return_value={"card":"蓝莓"})
        self.p.chat.return_value=SimpleNamespace(text="<inner_sense>打招呼</inner_sense>蓝莓你好呀~",model="fixture",tool_calls=())
        parts=[
            {"type":"at","data":{"qq":"bot"}},
            {"type":"text","data":{"text":" "}},
            {"type":"at","data":{"qq":THIRD_MEMBER}},
            {"type":"text","data":{"text":" 你们俩都互相打个招呼"}},
        ]
        await self.app.handle(dict(user_id=FOURTH_MEMBER,group_id=GROUP,message_id="m_dual",post_type="message",
                                   sender=dict(card="远山"),message=parts))
        self.app.bot.api.assert_awaited_once_with("get_group_member_info",{"group_id":GROUP,"user_id":THIRD_MEMBER})
        msgs=self.p.chat.await_args.args[0]
        self.assertIn("[远山]：@阿獭  @蓝莓  你们俩都互相打个招呼".replace("  "," "),msgs[-1]["content"].replace("  "," "))
        self.assertIn("@蓝莓",self.s.recent_transcript(ROOM)[-2]["content"])

    async def test_private_and_group_free_voice_transcription(self):
        import base64, io, wave
        buf=io.BytesIO()
        with wave.open(buf,"wb") as wf:
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000)
            wf.writeframes(b"\x00\x00"*1600)
        b64_wav=base64.b64encode(buf.getvalue()).decode("ascii")
        self.app.bot.api=AsyncMock(return_value={"base64":b64_wav})
        # 1. Private voice message -> transcribed and answered
        self.p.transcribe=AsyncMock(return_value=("今晚吃糖醋小排好不好",3,120))
        with patch.object(self.app.mind.hippocampus, "schedule") as consolidate:
            await self.app.handle(dict(user_id="owner",post_type="message",message_id="pv1",
                                       message=[{"type":"record","data":{"file":"rec_priv.amr"}}]))
            consolidate.assert_called_once_with("private:owner")
        self.assertEqual(self.app.bot.deliver.await_args.args, ("private:owner",[text_segment("好呀")]))
        await asyncio.sleep(.05)
        self.assertEqual(self.p.chat.await_count,1)
        self.assertIn("[语音：今晚吃糖醋小排好不好]",str(self.p.chat.await_args.args[0]))
        # 2. Group voice calling bot's name ("阿獭") without @ -> wakes direct reply immediately!
        self.p.transcribe=AsyncMock(return_value=("阿獭帮我挑一杯奶茶",2,95))
        await self.app.handle(self.msg("gv_direct","",who="guest",parts=[{"type":"record","data":{"file":"rec_g1.amr"}}]))
        self.assertEqual(self.p.chat.await_count,2)
        self.assertIn("[语音：阿獭帮我挑一杯奶茶]",str(self.p.chat.await_args.args[0]))
        # 3. Group casual laugh voice ("哈哈哈") -> transcribed into group_window, skipped at 0 LLM cost!
        self.p.transcribe=AsyncMock(return_value=("哈哈哈",1,80))
        await self.app.handle(self.msg("gv_laugh","",who="other",parts=[{"type":"record","data":{"file":"rec_g2.amr"}}]))
        await asyncio.sleep(.1)
        self.assertEqual(self.p.chat.await_count,2)
        self.assertIn("[语音：哈哈哈]",self.s.recent_transcript(ROOM)[-1]["content"])
        # 4. Group casual topic voice -> transcribed & triggers 3s ambient evaluation!
        self.p.transcribe=AsyncMock(return_value=("大家今晚要不要一起去吃烧烤呀",4,110))
        await self.app.handle(self.msg("gv_amb","",who="other",parts=[{"type":"record","data":{"file":"rec_g3.amr"}}]))
        await asyncio.sleep(.11)
        self.assertEqual(self.p.chat.await_count,3)
        self.assertIn("[语音：大家今晚要不要一起去吃烧烤呀]",str(self.p.chat.await_args.args[0]))

    async def test_shared_links_and_cards_are_skipped_by_default_including_followup_caption(self):
        # 1. Plain URL followed 1s later by same speaker's caption ("这东西太好玩了") -> 0 LLM calls!
        await self.app.handle(self.msg("lk1","https://example.org/read/demo","mio"))
        self.clock[0]+=1
        await self.app.handle(self.msg("lk2","这东西太好玩了","mio"))
        await asyncio.sleep(.11)
        self.p.chat.assert_not_awaited()
        # 2. QQ App JSON share card + caption -> 0 LLM calls!
        self.clock[0]+=30
        await self.app.handle(self.msg("lk3","",who="peer2",parts=[{"type":"json","data":{"data":"{}"}}]))
        await self.app.handle(self.msg("lk4","快看这个分享","peer2"))
        await asyncio.sleep(.11)
        self.p.chat.assert_not_awaited()
        # 3. Another member asking a normal unrelated question (or after 15s window) still works normally!
        self.clock[0]+=20
        await self.app.handle(self.msg("lk5","大家晚饭吃面条还是米饭呀","mio"))
        await asyncio.sleep(.11)
        self.assertEqual(self.p.chat.await_count,1)

    async def test_postmortem_meta_paren_bystander_breaker_nicknames_and_cmd_spam(self):
        from companion.group_chat import AMBIENT, NOTES_PROMPT
        self.app.cfg.update(wake_words=["阿獭", "搭档"], ambiguous_wake_words=["搭档"], rival_speaker_keywords=["另一位搭档"])
        self.assertIn("对号入座",AMBIENT)
        self.assertIn("唤醒词设置",NOTES_PROMPT)
        # 1. Leaked meta self-reminder parenthetical is stripped, while kaomoji & genuine noun parenthetical survive
        shaped=split_bubbles("那当然啦，旧城（河畔）我可熟了 (骄傲挺胸不用写动作，换成颜文字) (*`꒳´*)")
        self.assertEqual(shaped,["那当然啦，旧城（河畔）我可熟了 (*`꒳´*)"])
        # Other bots' card draws and daily commands never enter the room window.
        await self.app.handle(self.msg("sp1","/抽卡",who="peer1",at="other_bot"))
        await self.app.handle(self.msg("sp2","/今日运势",who="peer2"))
        self.assertEqual(self.s.recent_transcript(ROOM),[])
        # 3. Smart "搭档" wake guard: wakes normally in rooms without "另一位搭档", yields when "另一位搭档" is present
        await self.app.handle(self.msg("q0","阿獭，先安静会儿","owner"))
        await self.app.handle(self.msg("dfy_ok","搭档呢","peer1"))
        self.assertEqual(self.p.chat.await_count,1)
        await self.app.handle(dict(user_id="other_bot",group_id=GROUP,message_id="rv0",post_type="message",
                                   sender=dict(card="另一位搭档"),message=text_segment("咕噜咕噜"),))
        await self.app.handle(self.msg("q1","阿獭，先安静会儿","owner"))
        await self.app.handle(self.msg("ambig1","搭档摸了","peer1"))
        self.assertEqual(self.p.chat.await_count,1)
        await self.app.handle(self.msg("xxb1","阿獭在不在","peer1"))
        self.assertEqual(self.p.chat.await_count,2)
        # 4. Rolling 5-min peer breaker still trips at 5 replies EVEN WHEN bystanders cheer between every turn!
        before=self.p.chat.await_count
        for i in range(7):
            self.clock[0]+=20
            await self.app.handle(self.msg("cheer"+str(i),"烧起来吧！","bystander",at="someone_else"))
            await self.app.handle(self.msg("pi"+str(i),"阿獭接着背圆周率","rival_ai"))
        self.assertEqual(self.p.chat.await_count-before,5)
        self.assertTrue(self.app.groups.actor_blocked(ROOM,"rival_ai"))
        # 5. load_audio retries transient 1st-call NapCat race and succeeds on 2nd call
        import base64, io, wave
        buf=io.BytesIO()
        with wave.open(buf,"wb") as wf:
            wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(16000)
            wf.writeframes(b"\x00\x00"*800)
        b64_wav=base64.b64encode(buf.getvalue()).decode("ascii")
        self.app.bot.api=AsyncMock(side_effect=[RuntimeError("not flushed"),RuntimeError("not flushed"),{"base64":b64_wav}])
        with patch("companion.media.asyncio.sleep",new_callable=AsyncMock):
            raw,fname,mime=await self.app.media.load_audio({"file":"race.amr"})
        self.assertEqual((fname,mime),("voice.wav","audio/wav"))

    async def test_shadow_threshold_inflight_recall_and_privacy(self):
        shadow=self.app.shadow
        started,release=asyncio.Event(),asyncio.Event()
        async def digest(msgs,*,structured):
            self.assertTrue(structured)
            self.assertNotIn("fixture@example.org",msgs[1]["content"])
            started.set()
            await release.wait()
            return SimpleNamespace(text=json.dumps(dict(topic="纸灯",atmosphere="愉快",would_reply="可接话",addressed_bot=False)),model=Config.chat_model)
        self.p.chat.side_effect=digest
        for i in range(6):
            shadow.observe(dict(group_id="test-room",user_id="peer",message_id=i,post_type="message",
                               message=text_segment("做纸灯 fixture@example.org")),"bot")
        await asyncio.wait_for(started.wait(), 3)
        shadow.observe(dict(group_id="test-room",notice_type="group_recall",message_id=0),"bot")
        release.set()
        await asyncio.gather(*shadow.jobs.values())
        self.assertEqual(self.s.db.execute("SELECT status,note FROM group_digests").fetchone()[:],("recalled",None))
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM group_observations WHERE recalled=0 AND digest IS NULL").fetchone()[0],5)
        self.assertEqual(self.s.db.execute("SELECT COUNT(*) FROM group_observations WHERE summary LIKE '%@%'").fetchone()[0],0)
        room=self.s.db.execute("SELECT room FROM group_observations LIMIT 1").fetchone()[0]
        for _ in range(5):
            self.s.db.execute("INSERT INTO group_digests(room,status,created) VALUES(?,'done',?)",(room,self.clock[0]))
        self.clock[0]+=601
        shadow.tick()
        await asyncio.gather(*shadow.jobs.values())
        self.assertEqual(self.p.chat.await_count,1)

    async def test_desktop_ws_events_http_replies_hot_profile_and_pause(self):
        packets, connections = asyncio.Queue(), asyncio.Queue()
        disconnected = asyncio.Event()
        headers = []

        async def action(request):
            headers.append(request.headers.get("Authorization"))
            name = request.match_info["name"]
            data = await request.json()
            if name == "get_login_info":
                result = {"user_id":"local-bot"}
            elif name == "send_msg":
                await packets.put(data)
                result = {"message_id":"msg-"+str(len(headers))}
            elif name == "get_group_list":
                result = []
            else:
                result = {}
            return web.json_response({"status":"ok", "retcode":0, "data":result})

        async def events(request):
            headers.append(request.headers.get("Authorization"))
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await connections.put(ws)
            async for _ in ws:
                pass
            disconnected.set()
            return ws

        api = web.Application()
        api.router.add_post("/{name}",action)
        api.router.add_get("/events",events)
        server = web.AppRunner(api,access_log=None)
        await server.setup()
        self.addAsyncCleanup(server.cleanup)
        await web.TCPSite(server,"127.0.0.1",0).start()
        host = "127.0.0.1:"+str(server.addresses[0][1])
        value = {**DEFAULT,"owner":OWNER_ID,"groups":[FIRST_ROOM],"http_url":"http://"+host,
                 "ws_url":"ws://"+host+"/events","bot_token":"test-local","friends":[GUEST_ID]}
        app = CompanionApp.from_desktop(value,self.s,self.p)
        job = asyncio.create_task(app.run())
        self.addAsyncCleanup(app.close)
        ws = await asyncio.wait_for(connections.get(),5)
        self.assertEqual(await app.bot.api("get_group_list",{}),[])
        for author in ("unlisted",OWNER_ID):
            await ws.send_json(dict(user_id=author,post_type="message",message_id="help-"+author,
                                    message=text_segment("/help")))
        response = await asyncio.wait_for(packets.get(),5)
        self.assertEqual(response["message_type"],"private")
        self.assertEqual(response["user_id"],OWNER_ID)
        self.assertIn("/group",response["message"][0]["data"]["text"])
        app.groups.ambient_rest_until["group:"+FIRST_ROOM] = DAY
        changed = {**value,"friends":[],"shadow_groups":[NEXT_ROOM],"tuning":{"debounce_ms":20},
                   "group_modes":{FIRST_ROOM:"mention_only"}, "persona":PERSONA_PRESETS["gentle_cat"]}
        app.apply_desktop(changed)
        self.assertEqual(app.groups.ambient_rest_until["group:"+FIRST_ROOM],DAY)
        self.assertFalse(app.allowed("private:"+GUEST_ID))
        self.assertFalse(app.allowed("group:"+NEXT_ROOM))
        self.assertEqual(app.persona.bot_name,profile_from_card(changed["persona"]).bot_name)
        self.assertEqual(app.inbound.window,.02)
        app.apply_desktop({**changed,"tuning":{"max_ambient_chain":0}})
        self.assertFalse(app.groups.ambient_rest_until)
        await app.set_paused(True)
        await asyncio.wait_for(disconnected.wait(),3)
        self.assertFalse(app.bot.online)
        self.assertTrue(all(t.done() for t in app._tickers))
        self.assertFalse(app.allowed("private:"+OWNER_ID))
        await app.set_paused(False)
        await asyncio.wait_for(connections.get(),5)
        self.assertTrue(app.allowed("private:"+OWNER_ID))
        self.assertEqual(set(headers),{"Bearer test-local"})
        await app.close()
        self.assertTrue(job.done())
        self.assertTrue(app.bot.http.is_closed)

"""Social affect captured through the group transport with real SQLite and fake receipts."""
import json
import re
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from companion.config import Config
from companion.providers import Completion
from companion.store import CompanionStore
from companion.transport import CompanionApp

GROUP = "room"
KEY = "group:" + GROUP
DAY = datetime(2026, 6, 8, 14, tzinfo=timezone(timedelta(hours=8))).timestamp()
FORBIDDEN_SQL = re.compile(
    r"private:|\b(?:memories(?:_fts)?|episodes|repairs|psychology_state|self_notes|reminders|working_state_json)\b", re.I
)


class GroupAffectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = DAY
        self.sequence = 0
        self.store = CompanionStore(":memory:")
        self.addCleanup(self.store.close)
        result = Completion("好呀", "fixture", 2, (), 1, 1, {})
        self.model = SimpleNamespace(config=Config("fixture"), chat=AsyncMock(return_value=result))
        self.app = CompanionApp(dict(owner_qq="owner", http_url="http://localhost", ws_url="ws://localhost",
            group_whitelist=[GROUP,"another"], ambient_enabled=False, ambient_daily_limit=0, group_notes_every=0, debounce_ms=5,
            max_peer_streak=0, direct_per_min_room=100, direct_per_min_actor=100),
            self.store,self.model,clock=lambda:self.now)
        self.groups = self.app.groups
        self.addAsyncCleanup(self.app.bot.http.aclose)
        self.addCleanup(self.groups.close)
        self.app.bot.self_id = "bot"
        self.app.bot.deliver = AsyncMock(return_value=("sent",["receipt"],"sent"))
        self.app.bot.api = AsyncMock(return_value={})
        self.sql = []
        self.store.db.set_trace_callback(self.sql.append)

    def tearDown(self):
        self.store.db.set_trace_callback(None)
        self.assertFalse([q for q in self.sql if FORBIDDEN_SQL.search(q)])

    async def message(self, text, actor="guest", *, at=None, ref=None, room=GROUP, ident=None):
        self.sequence += 1
        parts = []
        if ref:
            parts.append({"type":"reply","data":{"id":ref}})
        if at:
            parts.append({"type":"at","data":{"qq":at}})
        parts.append({"type":"text","data":{"text":text}})
        await self.app.handle(dict(post_type="message",user_id=actor,group_id=room,
                                   message_id=ident or str(self.sequence),sender={"nickname":"名字不会被记下"},message=parts))

    async def poke(self, actor):
        await self.app.handle(dict(post_type="notice",notice_type="notify",sub_type="poke",
                                   group_id=GROUP,user_id=actor,target_id="bot",sender={"nickname":"群友"}))

    def events(self, key=KEY):
        rows = self.store.db.execute("SELECT kind,levels_json,summary,vent_status FROM group_affect_events WHERE chat_key=? ORDER BY id",(key,))
        return [(k,json.loads(v),s,state) for k,v,s,state in rows]

    async def chime(self, status="sent"):
        self.store.connect(KEY,KEY)
        receipts = ["receipt"] if status=="sent" else []
        self.app.bot.deliver.return_value = (status,receipts,status)
        await self.groups.deliver(KEY,["来聊聊"],[],None,"fixture","ambient",trigger_actor="guest")

    async def test_address_kinds_throttle_and_anonymous_positive_pulses(self):
        await self.message("今天怎样",actor="owner",at="bot")
        await self.message("又聊起来了",actor="owner",ref="receipt")
        await self.message("普通讨论",at="bot")
        await self.message("不怎么可爱",at="bot")
        await self.message("很可爱",at="somebody")
        await self.poke("friend")
        await self.message("真棒",ref="receipt")
        self.assertEqual(self.events(),[
            ("owner_warmth",{"joy":.16,"warmth":.20},"","none"),
            ("group_loved",{"joy":.14,"warmth":.12,"curiosity":.10},"","none")])
        await self.message("真可爱",at="bot",room="another")
        self.assertEqual(self.events("group:another")[0][0],"group_loved")
        self.now += 180
        await self.message("真聪明",at="bot")
        await self.message(self.app.persona.bot_name+"，在吗",actor="owner")
        self.assertEqual([v[0] for v in self.events()][-2:],["group_loved","owner_warmth"])

    async def test_space_scolding_and_target_window_remain_silent(self):
        await self.message("别再插嘴了")
        await self.message("先安静一下")
        await self.message("你这蠢货",at="bot")
        self.app.bot.deliver.assert_not_awaited()
        self.model.chat.assert_not_awaited()
        self.assertEqual(self.events(),[
            ("group_shushed",{"embarrassment":.28,"worry":.22,"hurt":.14},"在群里搭话被嫌吵要求安静","pending"),
            ("group_scolded",{"hurt":.32,"worry":.24,"embarrassment":.22},"在群里挨凶被怼了","pending")])
        self.assertGreater(self.groups.yield_until[KEY],self.now)
        await self.message("废物",at="other",room="another")
        await self.message("先闭麦",at="other",room="another")
        self.assertFalse(self.events("group:another"))
        self.now += 120
        await self.chime()
        await self.message("废物",at="other")
        await self.message("垃圾分类的桶在哪里")
        self.now += 45
        await self.message("你给我滚")
        self.assertEqual([v[0] for v in self.events()].count("group_scolded"),2)
        self.now += 120
        await self.message("你这废物")
        self.assertEqual([v[0] for v in self.events()].count("group_scolded"),2)
        await self.message("滚一边去",at="bot")
        self.assertEqual([v[0] for v in self.events()].count("group_scolded"),3)

    async def test_ignored_counts_distinct_messages_and_cancels_on_acknowledgment(self):
        await self.chime("failed")
        self.assertFalse(self.groups.pending_chime)
        await self.chime()
        await self.message("另一个群的旁人",room="another")
        for i in range(7):
            await self.message("各聊各的",ident=f"before-{i}")
        await self.message("重投的同一条",ident="before-0")
        self.assertEqual(self.groups.pending_chime[KEY]["msgs"],7)
        self.now += 600
        await self.message("刚才那条我看到了",ref="receipt")
        self.assertNotIn(KEY,self.groups.pending_chime)
        self.assertFalse(self.events())
        await self.chime()
        for _ in range(8):
            await self.message("其他话题")
        await self.message("更多旁人的闲聊")
        self.assertNotIn(KEY,self.groups.pending_chime)
        self.assertEqual(self.events(),[("group_ignored",{"embarrassment":.22,"worry":.16},"在群里主动接话结果没人搭理冷场了","pending")])

    async def test_delayed_ignore_quiet_window_and_semantic_followup(self):
        self.now = DAY + 12 * 3600
        await self.chime()
        await self.message("路过一")
        await self.message("路过二")
        self.now += 901
        await self.message("夜里有人经过")
        self.assertFalse(self.events())
        self.app.cfg["quiet_hours_enabled"] = False
        await self.message("下一条")
        self.assertEqual(self.events()[0][0],"group_ignored")
        self.app.cfg.update(ambient_enabled=True,ambient_daily_limit=100,ambient_wait_ms=60000,ambient_cooldown_s=0)
        await self.chime()
        await self.message("还有什么细节")
        self.model.chat.return_value = Completion("<inner_sense>direct_followup 承接对话</inner_sense>可以继续聊。",
                                                 "fixture",2,(),1,1,{})
        await self.groups.evaluate(KEY,self.groups.generation[KEY],self.groups.candidate_mid[KEY],"guest",0)
        self.assertNotIn(KEY,self.groups.pending_chime)
        self.assertEqual(len(self.events()),1)

    async def test_eighth_message_can_still_be_a_reply(self):
        await self.chime()
        for _ in range(7):
            await self.message("路过闲聊")
        await self.message("对呀，你刚才说的那本书我也喜欢")
        self.assertFalse(self.groups.pending_chime)
        self.assertFalse(self.events())
        for answer,expected in (("<inner_sense>direct_followup</inner_sense>没错。",0),("<skip/>",1)):
            self.app.cfg["ambient_enabled"] = False
            await self.chime()
            for _ in range(7):
                await self.message("各自在聊")
            self.app.cfg.update(ambient_enabled=True,ambient_daily_limit=100,ambient_wait_ms=60000,ambient_cooldown_s=0)
            self.groups.ambient_rest_until.clear()
            await self.message("后来这件事还有下文吗")
            self.assertEqual(self.events(),[])
            self.model.chat.reset_mock()
            self.model.chat.return_value = Completion(answer,"fixture",2,(),1,1,{})
            self.groups.timers.pop(KEY).cancel()
            await self.groups.chime(KEY,self.groups.generation[KEY])
            self.model.chat.assert_awaited_once()
            self.assertEqual(len(self.events()),expected)
            self.assertNotIn(KEY,self.groups.pending_chime)

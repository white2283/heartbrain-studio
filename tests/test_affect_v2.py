"""Affective Engine V2 contracts, exercised against the native runtime and SQLite."""
import importlib
import json
import sqlite3
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from companion import psychology as psy
from companion.config import Config
from companion.transport import CompanionApp, text_segment
from companion.mind import Mind
from companion.models import Appraisal
from companion.store import CompanionStore


def load_tests(loader, tests, pattern):
    for name in ("affect_group_cases", "affect_vent_cases", "affect_console_cases"):
        module = importlib.import_module(f"{__package__}.{name}" if __package__ else name)
        tests.addTests(loader.loadTestsFromModule(module))
    return tests


class FeltSenseTests(unittest.TestCase):
    def whisper(self, *, closeness=.55, gap=0, needs=None, **pulse):
        return psy.translate_felt_sense(psy.mood([(0,pulse)],0), {**psy.BASE,"closeness":closeness},
                                        {"hunger":0,**(needs or {})}, gap_hours=gap)

    def test_half_lives_scale_and_clip(self):
        expected = dict(joy=8, warmth=24, curiosity=8, worry=8, irritation=3, hurt=10,
                        guilt=6, embarrassment=4, relief=6, disengagement=5)
        self.assertEqual(psy.HALF_HOURS, expected)
        for key, half in expected.items():
            for scale in (.5,1,2):
                with self.subTest(key=key,scale=scale):
                    self.assertAlmostEqual(psy.mood([(0,{key:.4})],half*3600*scale,scale)[key],.2)
        with self.assertRaises(ValueError):
            psy.mood([],0,0)

    def test_thresholds_and_priority(self):
        self.assertIn("委屈",self.whisper(hurt=.16,joy=.3,gap=25,closeness=.8))
        self.assertIn("委屈",self.whisper(embarrassment=.18))
        self.assertIn("想念",self.whisper(gap=24,closeness=.56,joy=.25))
        self.assertIn("亮晶晶",self.whisper(joy=.22,warmth=.3))
        self.assertIn("暖融融",self.whisper(warmth=.22))
        self.assertIn("暖融融",self.whisper(closeness=.68))
        self.assertIn("好奇",self.whisper(curiosity=.24))
        self.assertIn("好奇",self.whisper(needs={"curiosity_drive":.64}))
        self.assertEqual(self.whisper(gap=23.99,closeness=.56),"")
        m=psy.mood([(0,dict(hurt=.22,joy=.3))],0)
        needs={"hunger":1}
        for attr, label in (("repair_debt","听岔"),("boundary_tension","安静")):
            self.assertIn(label,psy.translate_felt_sense(m,{**psy.BASE,attr:.2},needs,casual=True))
        self.assertIn("惦记",self.whisper(worry=.31,hurt=.4))
        self.assertIn("踏实",self.whisper(relief=.33,hurt=.4))
        self.assertIn("尝一小口",psy.translate_felt_sense(m,psy.BASE,needs,casual=True))


class EmotionalDiodeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.s=CompanionStore(":memory:")
        self.addCleanup(self.s.close)
        self.owner,self.friend,self.room="private:1","private:2","group:3"
        self.s.owner_key=self.owner
        for key in (self.owner,self.friend,self.room):
            self.s.connect(key,key)

    def test_only_owner_mood_changes_and_reads_only_last_72_hours(self):
        now=90*3600
        before={k:self.s.psyche(k,now) for k in (self.owner,self.friend,self.room)}
        self.s.record_group_affect(self.room,"group_scolded",{"hurt":.32},now)
        self.s.record_group_affect(self.room,"group_loved",{"warmth":.12},now-72*3600)
        for ts in (now-72*3600-1,now+1):
            self.s.record_group_affect(self.room,"group_loved",{"joy":.14},ts)
        after=self.s.psyche(self.owner,now)
        self.assertAlmostEqual(after["mood"]["hurt"],.32)
        self.assertAlmostEqual(after["mood"]["warmth"],.12/8)
        self.assertEqual(after["mood"]["joy"],0)
        self.assertEqual(after["relationship"],before[self.owner]["relationship"])
        self.s.connect("private:4",self.owner)
        for key in (self.friend,self.room,"private:4"):
            self.assertEqual(sum(self.s.psyche(key,now)["mood"].values()),0)
        self.s.owner_key=""
        self.assertEqual(self.s.psyche(self.owner,now),before[self.owner])

    def test_event_constraints_and_pruning(self):
        now=16*86400
        for key,kind in ((self.owner,"group_loved"),(self.room,"free_text")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.s.record_group_affect(key,kind,{},now)
        for ts in (0,now):
            self.s.record_group_affect(self.room,"group_ignored",{"worry":.16},ts,"冷场",True)
        self.s.prune_group_history(now)
        rows=self.s.db.execute("SELECT kind,vent_status,created FROM group_affect_events").fetchall()
        self.assertEqual([tuple(r) for r in rows],[("group_ignored","pending",now)])

    def test_comfort_after_scolding_can_relieve_worry_without_affecting_trust(self):
        now=1000
        self.s.record_group_affect(self.room,"group_scolded",{"hurt":.32,"worry":.24},now)
        a=Appraisal(relevance=1,valence=.9,goal_alignment=.9,relationship_fit=.9,certainty=1)
        for key in (self.owner,self.friend):
            parent=self.s.receive(key,"没关系，陪你聊会儿",now+300)
            mid=self.s.draft(key,parent,"谢谢，心里踏实一些了","",now+300)
            self.s.delivered(key,mid,"sent",now+300)
            self.s.remember_episode(key,mid,now+300,a)
        owner=self.s.psyche(self.owner,now+300)
        friend=self.s.psyche(self.friend,now+300)
        self.assertEqual(owner["relationship"],friend["relationship"])
        self.assertGreater(owner["mood"]["relief"],.25)
        self.assertEqual(friend["mood"]["relief"],0)
        self.assertGreater(owner["mood"]["warmth"],.22)
        # Legacy aliases sharing the owner's profile cannot acquire comfort from that exchange.
        alias="private:4"
        self.s.connect(alias,self.owner)
        self.assertEqual(sum(self.s.psyche(alias,now+300)["mood"].values()),0)
        parent=self.s.receive(alias,"我的事",now+301)
        mid=self.s.draft(alias,parent,"听到了","",now+301)
        self.s.delivered(alias,mid,"sent",now+301)
        self.s.remember_episode(alias,mid,now+301,a,signal="promise_broken")
        self.assertLess(self.s.psyche(alias,now+301)["relationship"]["trust"],owner["relationship"]["trust"])
        self.assertEqual(self.s.psyche(self.owner,now+301)["relationship"],owner["relationship"])

    async def test_real_previous_arrival_reaches_the_prompt(self):
        now=[0.0]
        model=SimpleNamespace(config=SimpleNamespace(chat_url="http://localhost",chat_model="test"),
                              chat=AsyncMock(return_value=SimpleNamespace(text="见到你啦",model="test",elapsed_ms=1,
                                                                         gateway_wait_ms=1,output_tokens=4)))
        mind=Mind(self.s,model,lambda:now[0],owner_profile_id=self.owner)
        with patch("companion.mind.translate_felt_sense", wraps=psy.translate_felt_sense) as felt:
            await mind.reply(self.owner,"在吗")
            self.assertEqual(felt.call_args.kwargs["gap_hours"],0)
            mid=self.s.outgoing(self.owner,"在呀",0)
            self.s.delivered(self.owner,mid,"sent",0)
            self.s.remember_episode(self.owner,mid,0,Appraisal(relevance=1,relationship_fit=1,certainty=1))
            now[0]=25*3600
            turn=await mind.reply(self.owner,"我回来啦")
            self.assertEqual(felt.call_args.kwargs["gap_hours"],25)
            self.assertIn("想念",turn.felt)
            self.assertIn(turn.felt,model.chat.await_args.args[0][0]["content"])

    async def test_scolding_to_vent_to_comfort_through_application(self):
        now=[4000.0]
        next_receipt=iter(("vent-receipt","reply-receipt"))
        doc={"working_topic":{"topic":"聊完好多了","continues":False,"unfinished":[]},
             "appraisal":{"relevance":1,"valence":.9,"goal_alignment":.9,"relationship_fit":.9,"certainty":1},
             "memory_ops":[],"repair_op":None,"signal":""}
        async def chat(messages, **options):
            if options.get("structured"):
                text=json.dumps(doc, ensure_ascii=False)
            elif len(model.chat.await_args_list)==1:
                text="<inner_sense>想讨个抱抱</inner_sense>刚刚有点难过，想靠一会儿。"
            else:
                text="<inner_sense>安心下来</inner_sense>嗯，听你这么说心里踏实多了。"
            return SimpleNamespace(text=text, model="fixture", elapsed_ms=1, gateway_wait_ms=1, output_tokens=6)
        model=SimpleNamespace(config=Config("fixture"),chat=AsyncMock(side_effect=chat),
                              embed=AsyncMock(side_effect=lambda texts: [None]*len(texts)))
        cfg=dict(owner_qq="1",http_url="http://localhost",ws_url="ws://localhost",group_whitelist=["3"],
                 quiet_hours_enabled=False,debounce_ms=5,send_delay_ms=0)
        app=CompanionApp(cfg,self.s,model,clock=lambda:now[0])
        app.bot.self_id="bot"
        self.addAsyncCleanup(app.bot.http.aclose)
        self.addCleanup(app.groups.close)
        app.bot.deliver=AsyncMock(side_effect=lambda *args:("sent",[next(next_receipt)],"sent"))
        self.s.receive(self.owner,"晚些时候再聊",now[0]-3600)
        event=dict(post_type="message",message_type="group",group_id="3",user_id="2",message_id="group-line",
                   sender={"card":"不可转述的测试名片"},message=[{"type":"at","data":{"qq":"bot"}},*text_segment("废物，测试原话")])
        await app.handle(event)
        model.chat.assert_not_awaited()
        app.bot.deliver.assert_not_awaited()
        now[0]+=181
        self.assertEqual(await app.heart.tick(),"sent")
        prompt=str(model.chat.await_args.args[0])
        self.assertNotIn("不可转述的测试名片",prompt)
        self.assertNotIn("测试原话",prompt)
        self.assertIn("委屈",self.s.working(self.owner,now[0])["topic"])
        self.assertEqual(self.s.db.execute("SELECT vent_status FROM group_affect_events").fetchone()[0],"vented")
        now[0]+=20
        await app.handle(dict(post_type="message",message_type="private",user_id="1",message_id="comfort",
                              message=text_segment("来抱抱，没关系，我陪你。")))
        await app.mind.hippocampus.jobs[self.owner]
        state=self.s.psyche(self.owner,now[0])
        self.assertGreater(state["mood"]["warmth"],.22)
        self.assertGreater(state["mood"]["relief"],.25)
        self.assertEqual(state["relationship"]["trust"],psy.BASE["trust"])
        self.assertEqual(sum(self.s.psyche(self.friend,now[0])["mood"].values()),0)
        self.assertEqual([call.args[0] for call in app.bot.deliver.await_args_list],[self.owner,self.owner])
        self.assertIn("小窗",str(model.chat.await_args_list[1].args[0]))

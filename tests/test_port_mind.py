"""End-to-end private loops against real SQLite, with deterministic model replies."""
import asyncio
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from companion.consolidate import extract_json
from companion.heart import HeartScheduler, midnight
from companion.media import Picture
from companion.mind import InboundDebouncer, Mind, faces, split_bubbles, unpack_reply
from companion.models import Appraisal
from companion.persona import (PERSONA_PRESETS, card_from_profile, current_persona,
                               persona_scope, profile_from_card, rank_anchors,
                               select_anchors, system_prompt)
from companion.psychology import HALF_HOURS, emotions, mood, relationship
from companion.reminders import CST, Reminders
from companion.store import CompanionStore
from companion.telemetry import NeuralBus


class CharacterTests(unittest.TestCase):
    def test_four_distinct_voices_have_all_contrasts_and_round_trip(self):
        voices=[]
        for name,card in PERSONA_PRESETS.items():
            p=profile_from_card(card)
            self.assertEqual(card_from_profile(p), card)
            self.assertEqual(len(p.anchors),19)
            self.assertEqual(len({a.name for a in p.anchors}),19)
            self.assertTrue(all(a.cues and a.user and a.stiff and a.good for a in p.anchors))
            voices.append([a.good for a in p.anchors])
        self.assertTrue(all(len(set(samples))==4 for samples in zip(*voices)))

    def test_custom_card_context_and_contrast_ranking(self):
        card=deepcopy(PERSONA_PRESETS["blank_custom"])
        card.update(nickname="阿澄",group_nickname="车票收藏家",owner_title="队长")
        card["soul"]="你喜欢车票，也喜欢和{owner_title}讨论车站。"
        card["boundaries"]["owner"]="喜欢称呼对方{owner_title}。"
        with persona_scope(card) as p:
            self.assertEqual(current_persona().suggested_wake_words(),["阿澄","车票收藏家"])
            ranked=rank_anchors("茶杯和马克杯，换成你更喜欢哪个？",[])
            self.assertEqual(ranked[0][0].name,"自己挑")
            self.assertGreater(ranked[0][1],0)
            self.assertIn("换成你",ranked[0][2])
            repeated="嗯嗯，过会儿见"
            self.assertEqual(select_anchors(repeated,[{"role":"assistant","content":repeated}])[0].name,"学舌")
            quoted=rank_anchors("我翻到一张票根，上面写着“总算搞定通关”",[])
            self.assertEqual(quoted[0][0].name,"顺着日常")
            for owner in (False,True):
                prompt=system_prompt([a for a,_,_ in ranked],["书架旁有一只杯子"],owner)
                self.assertIn("阿澄",prompt)
                self.assertIn("生硬",prompt)
                self.assertIn("书架旁有一只杯子",prompt)
                self.assertEqual("队长" in prompt,owner)
        self.assertNotEqual(current_persona().bot_name,"阿澄")

    def test_public_output_wrappers_stage_and_face_shaping(self):
        prior, fresh="(｡･ω･｡)ﾉ♡","(*´▽\x60*)"
        hidden="<think>discard</think><inner_sense>一句问候</inner_sense>"
        inner,body=unpack_reply(hidden+"阿澄：**午安**（阿澄轻轻招手）"+prior+"\n\n票根（旧版）"+fresh)
        self.assertEqual(inner,"一句问候")
        self.assertEqual(split_bubbles(body,[prior],["阿澄"]),["午安","票根（旧版）"+fresh])
        self.assertEqual(faces("午安 "+fresh),[fresh])
        self.assertEqual(unpack_reply("<analysis>unfinished"),("",""))
        self.assertEqual(unpack_reply("private fragment</think>午安"),("","午安"))
        self.assertEqual(unpack_reply("前句<think>private<analysis>sub</analysis>part</think>后句"),("","前句后句"))
        self.assertEqual(len(split_bubbles("一\n\n二\n\n三\n\n四")),3)

    def test_appraisal_relief_half_lives_and_bond_signals(self):
        happy=Appraisal(relevance=1,valence=.8,goal_alignment=.9)
        self.assertEqual(len(vars(happy)),13)
        self.assertEqual(len(HALF_HOURS),10)
        self.assertEqual(emotions(happy,prior_worry=.149)["relief"],0)
        self.assertGreater(emotions(happy,prior_worry=.15)["relief"],0)
        packet=Appraisal(valence=.2,relationship_fit=.8,relevance=1,certainty=.9)
        pulse=emotions(packet,confirmed_misread=True)
        self.assertTrue(all(pulse[k]>0 for k in ("warmth","guilt","embarrassment")))
        self.assertAlmostEqual(mood([(0,pulse)],HALF_HOURS["warmth"]*3600)["warmth"],.2)
        event={"levels":pulse,"signal":"space_requested"}
        bond=relationship([event],["one"])
        self.assertGreater(bond["boundary_tension"],0)
        self.assertGreater(bond["repair_debt"],0)
        self.assertEqual(bond["trust"],relationship([],[])["trust"])

    def test_cold_wire_requires_working_state(self):
        self.assertEqual(extract_json('说明 {"unused":1} {"working_topic":{"topic":"火车"}}')["working_topic"]["topic"],"火车")
        hidden = '<think>{"working_topic":{"topic":"内部草稿"}}</think>'
        visible = '{"working_topic":{"topic":"车票"}}'
        self.assertEqual(extract_json(hidden+visible)["working_topic"]["topic"],"车票")
        with self.assertRaises(ValueError):extract_json('{"working_topic":true}')


class ScriptedModel:
    config=SimpleNamespace(chat_url="https://example.invalid/v1",chat_model="demo-model")
    def __init__(self):
        self.reply="收到。"
        self.document={}
        self.calls=[]
    async def embed(self,texts,*,timeout=5):
        return [None]*len(texts)
    async def chat(self,messages,*,structured=False,**kwargs):
        self.calls.append((structured,messages))
        text=json.dumps(self.document,ensure_ascii=False) if structured else self.reply
        return SimpleNamespace(text=text,model=self.config.chat_model,elapsed_ms=2,gateway_wait_ms=1,output_tokens=4)


class FullMindTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store=CompanionStore(Path(tmp.name)/"companion.db")
        self.addCleanup(self.store.close)
        self.clock=[datetime(2026,6,8,15,0,tzinfo=CST).timestamp()]
        self.key="private:7"
        self.store.connect(self.key,self.key)
        self.model=ScriptedModel()
        self.profile=profile_from_card(PERSONA_PRESETS["gamer_pal"])
        self.mind=Mind(self.store,self.model,lambda:self.clock[0],owner_profile_id=self.key,persona=self.profile)
        self.sent=[]
        async def sender(key,segments):
            self.sent.append((key,segments))
            return "sent",[str(len(self.sent))]
        self.send=sender
    async def confirmed(self,incoming,document,reply="听到了。",key=None):
        key=key or self.key
        self.model.document={"working_topic":{"topic":"当前事情","continues":True},**document}
        self.model.reply=reply
        turn=await self.mind.reply(key,incoming)
        self.mind.acknowledge(key,turn)
        await self.mind.hippocampus.wait(key)
        self.clock[0]+=2
        return turn

    async def test_cold_evidence_supersedes_and_lexical_recall(self):
        preference=dict(kind="preference",basis="standing_preference",topic="饮品习惯",content="平时选桂花茶",quote="平时选桂花茶")
        fake={**preference,"topic":"假设","quote":"当事人没有说过"}
        await self.confirmed("记住，平时选桂花茶",{"memory_ops":[preference,fake]})
        actual=self.store.active(self.key)
        self.assertEqual(len(actual),1)
        first=actual[0]["id"]
        new={**preference,"quote":"改成红茶","content":"平时选红茶","supersedes_id":first}
        await self.confirmed("我改成红茶了",{"memory_ops":[new]})
        self.assertEqual([r["content"] for r in self.store.active(self.key)],["平时选红茶"])
        turn=await self.mind.reply(self.key,"红茶怎么泡")
        self.assertTrue(any(h.content=="平时选红茶" and h.cosine is None for h in turn.hits))
        self.assertEqual(self.store.recall("private:8","红茶",None),[])
        self.assertEqual(turn.history_size,4)
        self.assertIn("阿鱼",self.model.calls[-1][1][0]["content"])
        self.assertIn("老大",self.model.calls[-1][1][0]["content"])

    async def test_replay_preserves_prompts_without_media_or_model_internals(self):
        self.model.reply = ("<think>private draft</think><image_summary>红色车票</image_summary>"
                            "<inner_sense>查看盖了章的旧票</inner_sense>看到了。")
        bus = NeuralBus(self.store)
        trace = bus.start(self.key, "private", self.clock[0])
        text = "看看这张车票。" * 140
        with trace.scope():
            turn = await self.mind.reply(self.key, text, images=[Picture("image/png", b"example-image", False)])
        events = json.loads(self.store.db.execute("SELECT events FROM neural_traces WHERE uid=?", (trace.uid,)).fetchone()[0])
        data = next(e["data"] for e in events if e["stage"] == "thought_decoded")
        sent_system = self.model.calls[-1][1][0]["content"]
        self.assertEqual(data["system_prompt"], sent_system)
        self.assertEqual(data["user_prompt"], text)
        self.assertEqual(data["visible_output"], "看到了。")
        self.assertEqual(data["inner_sense"],"查看盖了章的旧票")
        self.assertNotIn(data["inner_sense"],turn.anchors)
        stored = self.store.db.execute("SELECT inner_sense,content FROM messages WHERE id=?", (turn.message_id,)).fetchone()
        self.assertEqual(tuple(stored), ("查看盖了章的旧票","看到了。"))
        self.assertNotIn("private draft", json.dumps(events))
        self.assertNotIn(";base64,", json.dumps(events))

    async def test_repair_lifecycle_and_idempotent_delivery(self):
        original=await self.confirmed("我还没到车站",{})
        change={"repair_op":{"action":"open","target_id":original.message_id,"lesson":"尚未到站不等于已经上车"}}
        correction=await self.confirmed("你把没到站听成上车啦",change)
        self.assertEqual(self.store.open_repairs(self.key),[original.message_id])
        self.assertGreater(self.store.psyche(self.key,self.clock[0])["relationship"]["repair_debt"],0)
        self.mind.acknowledge(self.key,correction)
        await self.mind.hippocampus.wait(self.key)
        self.assertEqual(len(self.store.active(self.key,"contrast_case")),1)
        await self.confirmed("说开就好",{"repair_op":{"action":"resolve","target_id":original.message_id}})
        self.assertEqual(self.store.open_repairs(self.key),[])

    async def test_partial_delivery_not_consolidated_and_face_history(self):
        self.model.reply="第一段 (｡･ω･｡)ﾉ♡\n\n第二段"
        turn=await self.mind.reply(self.key,"你好")
        self.mind.acknowledge(self.key,turn,"partial",turn.bubbles[0])
        await self.mind.hippocampus.wait(self.key)
        self.assertFalse(any(structured for structured,_ in self.model.calls))
        next_turn=await self.mind.reply(self.key,"还在吗")
        self.assertNotIn("(｡･ω･｡)ﾉ♡","".join(next_turn.bubbles))
        self.assertEqual(self.store.last_visible_reply(self.key),turn.bubbles[0])

    async def test_debounce_reset_and_independent_persona_scopes(self):
        calls=[]
        async def reply(key,text):
            calls.append((key,text,current_persona().bot_name))
            return text
        bus=InboundDebouncer(reply,window=10)
        with persona_scope(PERSONA_PRESETS["blank_custom"]):
            a=asyncio.create_task(bus.submit("me","第一条"))
            b=asyncio.create_task(bus.submit("me","第二条"))
            await asyncio.sleep(0)
            await bus.flush("me")
            self.assertEqual(await a,await b)
        self.assertEqual(calls,[("me","第一条\n第二条","小星")])

    async def test_heart_care_and_await_reply(self):
        await self.confirmed("拼图还差一块",{"working_topic":{"topic":"拼图","unfinished":["找最后一块"]}})
        self.clock[0]+=4000
        heart=HeartScheduler(self.store,self.model,self.key,self.send,lambda:self.clock[0],persona=self.profile)
        self.assertEqual(heart.gate(self.clock[0]),"")
        self.assertEqual(heart.motive(self.clock[0]),"care_spark")
        self.model.reply="拼图那块找到了吗？"
        self.assertEqual(await heart.tick(),"sent")
        self.clock[0]+=5000
        self.assertEqual(heart.gate(self.clock[0]),"await_reply")
        self.assertEqual(len(self.sent),1)
        self.assertEqual(midnight(self.clock[0])%86400,16*3600)

    async def test_reminder_recovers_without_duplicate_and_repeats(self):
        self.store.owner_title="队长"
        r=Reminders(self.store,lambda:self.clock[0])
        due=self.clock[0]+10
        when=datetime.fromtimestamp(due,CST).isoformat()
        item=r.manage(self.key,"create","关好窗户",when,"daily")
        self.clock[0]=due+3*86400
        await r.tick(self.send)
        r.recover()
        await r.tick(self.send)
        self.assertEqual(len(self.sent),1)
        self.assertIn("队长",str(self.sent[0]))
        self.assertGreater(datetime.fromisoformat(r.manage(self.key,"list")[0]["when"]).timestamp(),self.clock[0])
        self.assertTrue(r.manage(self.key,"cancel",id=item["id"])["cancelled"])

    async def test_reading_uses_card_interests_and_requires_citable_evidence(self):
        heart = HeartScheduler(self.store, self.model, self.key, self.send, lambda:self.clock[0], persona=self.profile)
        topic = {"topic":"车站铭牌", "question":"铭牌装在哪里？", "query":"station nameplate", "find":"roof"}
        note = {"evidence":2, "finding":"铭牌固定在屋檐下", "trait":"我喜欢这块铭牌", "message":"铭牌原来挂在檐下。"}
        address = "https://example.invalid/station"
        page = {"text":"This is a station. The nameplate sits under the roof.", "source":address+"?view=full"}
        def answer(value):
            return SimpleNamespace(text=json.dumps(value,ensure_ascii=False), model="demo-model")
        async def observe_fetch(*_args):
            return page.copy()
        with patch("companion.heart.field_guide",new=AsyncMock(return_value=[])), \
             patch("companion.heart.web_search",new=AsyncMock(return_value=[{"title":"Station nameplate","url":address}])), \
             patch("companion.heart.web_fetch",new=observe_fetch):
            self.model.chat = AsyncMock(side_effect=[answer(topic),answer({**note,"evidence":3})])
            raw,_ = await heart.research(self.clock[0])
            self.assertEqual(raw, "<skip/>")
            prompt = self.model.chat.await_args_list[0].args[0][0]["content"]
            self.assertIn(self.profile.reading_interests, prompt)
            self.assertEqual(self.store.db.execute("SELECT count(*) FROM self_notes").fetchone()[0], 0)
            self.model.chat = AsyncMock(side_effect=[answer(topic),answer(note)])
            raw,_ = await heart.research(self.clock[0])
        self.assertEqual(raw, note["message"])
        stored = self.store.db.execute("SELECT source,evidence,findings FROM inquiries WHERE status='read'").fetchone()
        self.assertEqual(tuple(stored), (address,"The nameplate sits under the roof.",note["finding"]))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM self_notes").fetchone()[0], 1)

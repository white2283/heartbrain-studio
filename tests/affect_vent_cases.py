"""Private pulse integration checks using real scoped SQLite and synthetic clocks/receipts."""
import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from companion.heart import HeartScheduler
from companion.persona import PersonaProfile
from companion.reminders import CST
from companion.store import CompanionStore
from companion.telemetry import NeuralBus


class AffectVentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = CompanionStore(":memory:")
        self.addCleanup(self.store.close)
        self.now = datetime(2025, 9, 6, 14, tzinfo=CST).timestamp()
        self.owner = "private:1"
        self.store.owner_key = self.owner
        self.store.connect(self.owner,self.owner)
        self.store.receive(self.owner,"午安",self.now-600)
        self.provider = SimpleNamespace(chat=AsyncMock(return_value=SimpleNamespace(
            text="<think>discard-provider-detail</think><inner_sense>小雨</inner_sense>队长，能让我靠一会吗？\n\n多余的第二个气泡。",
            model="fixture")))
        self.send = AsyncMock(return_value=("sent",["fake-receipt"]))
        self.profile = PersonaProfile(bot_name="澄澄",owner_title="队长",
                                      soul="{bot_name}喜欢雨声，{relation}",owner_relation="会向{owner_title}说心里话。")
        self.cfg = {"heart_daily_limit":0}
        self.heart = HeartScheduler(self.store,self.provider,self.owner,self.send,
                                    lambda:self.now,self.cfg,persona=self.profile)
        self.heart.bus = NeuralBus(self.store)

    def record(self, kind="group_scolded", age=240):
        return self.store.record_group_affect("group:3",kind,{"worry":.3},self.now-age,
                                              summary="DO-NOT-RELAY member quotation",vent_pending=True)

    def status(self, ident):
        return self.store.db.execute("SELECT vent_status FROM group_affect_events WHERE id=?", (ident,)).fetchone()[0]

    async def test_vent_prompt_receipt_working_topic_and_replay(self):
        event = self.record()
        self.store.db.execute("UPDATE conversations SET working_state_json=? WHERE chat_key=?",
                              (json.dumps({"topic":"漫画","unfinished":["书签"],"topic_touched_at":self.now-600}),self.owner))
        self.assertEqual(self.heart.motive(self.now),"group_vent")
        self.assertEqual(await self.heart.tick(),"sent")
        self.assertEqual(self.status(event),"vented")
        outgoing = self.send.await_args.args
        self.assertEqual(outgoing,(self.owner,[[{"type":"text","data":{"text":"队长，能让我靠一会吗？"}}]]))
        prompt = self.provider.chat.await_args.args[0]
        self.assertIn(self.profile.render_soul("owner"),prompt[0]["content"])
        self.assertIn("group_scolded",prompt[1]["content"])
        self.assertNotIn("DO-NOT-RELAY",str(prompt))
        self.assertNotIn("group:3",str(prompt))
        work = self.store.working(self.owner,self.now)
        self.assertEqual(work["unfinished"],["书签"])
        self.assertIn("委屈",work["topic"])
        self.assertEqual(work["topic_touched_at"],self.now)
        trace = self.store.db.execute("SELECT events FROM neural_traces WHERE track='group_vent'").fetchone()
        self.assertNotIn("discard-provider-detail",trace[0])
        self.assertNotIn("DO-NOT-RELAY",trace[0])
        self.assertEqual([e["stage"] for e in json.loads(trace[0])],[
            "turn_start","debounce","recall_and_gate","thought_decoded","delivered","hippocampus_done"])
        self.assertEqual(json.loads(trace[0])[-1]["data"]["status"],"working_updated")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM delivery_receipts").fetchone()[0],1)

    async def test_ignored_threshold_expiry_and_no_empty_care(self):
        old = self.record("group_ignored",12*3600+1)
        first = self.record("group_ignored",400)
        self.assertEqual(self.heart.vent_gate(self.now),"no_vent")
        self.assertEqual(self.status(old),"expired")
        self.assertEqual(self.status(first),"pending")
        self.cfg["heart_daily_limit"] = 2
        self.store.db.execute("UPDATE conversations SET working_state_json=? WHERE chat_key=?",
                              (json.dumps({"topic":"  ","unfinished":[" "],"topic_touched_at":self.now}),self.owner))
        self.assertEqual(self.heart.motive(self.now),"solo_curiosity")
        second = self.record("group_ignored",180)
        self.assertEqual(await self.heart.tick(),"sent")
        self.assertEqual([self.status(x) for x in (first,second)],["vented","vented"])

    async def test_daily_cap_independent_cooldown_and_await_reply(self):
        self.record("group_shushed")
        self.assertEqual(await self.heart.tick(),"sent")
        self.now += 7300
        self.record()
        self.assertEqual(self.heart.vent_gate(self.now),"await_reply")
        self.store.receive(self.owner,"回来啦",self.now-400)
        self.cfg["group_vent_cooldown_s"] = 7400
        self.assertEqual(self.heart.vent_gate(self.now),"cooldown")
        self.cfg["group_vent_daily_limit"] = 1
        self.assertEqual(self.heart.vent_gate(self.now),"daily_quota")
        self.cfg.update(group_vent_daily_limit=2,group_vent_cooldown_s=7200)
        self.assertEqual(await self.heart.tick(),"sent")
        self.assertEqual(self.send.await_count,2)

    async def test_waiting_quiet_space_owner_activity_and_configuration(self):
        self.record(age=179)
        self.assertEqual(self.heart.vent_gate(self.now),"settling")
        self.now += 1
        self.assertEqual(self.heart.vent_gate(self.now),"")
        self.heart.last_arrival = self.now-299
        self.assertEqual(self.heart.vent_gate(self.now),"quiet_window")
        self.heart.last_arrival = None
        with patch.object(self.store,"psyche", return_value={"relationship":{"boundary_tension":.1}}):
            self.assertEqual(self.heart.vent_gate(self.now),"space_requested")
        self.cfg.update(quiet_start="13:00",quiet_end="16:00")
        self.assertEqual(self.heart.vent_gate(self.now),"quiet_hours")
        self.cfg.update(quiet_hours_enabled=False, group_vent_enabled=False)
        self.assertEqual(self.heart.vent_gate(self.now),"vent_disabled")
        self.cfg.update(group_vent_enabled=True,group_vent_daily_limit=0)
        self.assertEqual(self.heart.vent_gate(self.now),"vent_disabled")
        self.cfg["group_vent_daily_limit"]=2
        self.store.db.execute("UPDATE conversations SET last_user_at=NULL WHERE chat_key=?",(self.owner,))
        self.assertEqual(self.heart.vent_gate(self.now),"no_contact")

    async def test_inflight_gate_and_batch_boundaries(self):
        original = self.record()
        entered, release = asyncio.Event(), asyncio.Event()
        async def waiting(*args,**kwargs):
            entered.set()
            await release.wait()
            return self.provider.chat.return_value
        self.provider.chat.side_effect = waiting
        task = asyncio.create_task(self.heart.tick())
        await entered.wait()
        self.assertEqual(await self.heart.tick(),"busy")
        self.heart.last_arrival = self.now
        release.set()
        self.assertEqual(await task,"skipped")
        self.send.assert_not_awaited()
        self.assertEqual(self.status(original),"pending")
        self.heart.last_arrival = None
        self.now += 301
        added = []
        async def send_then_arrival(*args):
            added.append(self.record(age=0))
            return "sent",["fake-receipt"]
        self.send.side_effect = send_then_arrival
        self.assertEqual(await self.heart.tick(),"sent")
        self.assertEqual(self.status(original),"vented")
        self.assertEqual(self.status(added[0]),"pending")

    async def test_unknown_and_partial_are_not_marked_vented(self):
        event = self.record()
        self.send.return_value = ("sent",[])
        self.assertEqual(await self.heart.tick(),"unknown")
        self.assertEqual(self.status(event),"pending")
        self.now += 7300
        self.assertEqual(self.heart.vent_gate(self.now),"await_reply")
        self.store.receive(self.owner,"回来啦",self.now-600)
        self.send.return_value = ("partial",["incomplete"])
        self.assertEqual(await self.heart.tick(),"partial")
        self.assertEqual(self.status(event),"pending")
        self.assertEqual(self.store.working(self.owner,self.now),{})

    async def test_retry_backoff_is_persistent_and_specific_to_failed_batch(self):
        event = self.record()
        self.provider.chat.side_effect = ConnectionError()
        with self.assertLogs(HeartScheduler.__module__,level="WARNING"):
            self.assertEqual(await self.heart.tick(),"error")
        self.assertEqual(self.status(event),"pending")
        self.heart.recover()
        self.assertEqual(self.heart.vent_gate(self.now),"evaluation_cooldown")
        await self.heart.tick()
        self.provider.chat.assert_awaited_once()
        self.provider.chat.side_effect = None
        self.provider.chat.return_value = SimpleNamespace(text="",model="fixture")
        self.record("group_shushed")
        self.assertEqual(await self.heart.tick(),"skipped")
        self.assertEqual(self.provider.chat.await_count,2)
        self.now += 2700
        self.assertEqual(self.heart.vent_gate(self.now),"")
        self.send.assert_not_awaited()

    async def test_new_event_during_generation_and_recovery_at_transport_boundary(self):
        event = self.record()
        async def event_in_flight(*args):
            self.now += 25
            self.record("group_shushed",age=0)
            return self.provider.chat.return_value
        self.provider.chat.side_effect = event_in_flight
        self.assertEqual(await self.heart.tick(),"skipped")
        self.send.assert_not_awaited()
        self.assertEqual(self.status(event),"pending")
        self.now += 180
        db = self.store.db
        db.execute("INSERT INTO proactive_runs(chat_key,kind,status,started) VALUES(?,'group_vent','evaluating',?)",
                   (self.owner,self.now-1))
        self.heart.recover()
        self.assertEqual(self.heart.vent_gate(self.now),"")
        db.execute("INSERT INTO proactive_runs(chat_key,kind,status,started) VALUES(?,'group_vent','executing',?)",
                   (self.owner,self.now-1))
        self.heart.recover()
        self.assertEqual(self.heart.vent_gate(self.now),"await_reply")
        self.assertEqual(self.status(event),"pending")

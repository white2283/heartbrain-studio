"""Console contracts for the one-way group affect ledger."""
from contextlib import closing
from types import SimpleNamespace
import unittest

from companion.console_data import analytics
from companion.models import Appraisal
from companion.persona import DEFAULT_PERSONA
from companion.policy import current_policy, validate_policy_patch
from companion.store import CompanionStore


class AffectConsoleTests(unittest.TestCase):
    def test_owner_trend_orders_samples_and_only_exposes_levels(self):
        now=1_000_000
        with closing(CompanionStore(":memory:")) as store:
            app=SimpleNamespace(s=store,clock=lambda:now,owner="1",cfg={},active_groups=[],persona=DEFAULT_PERSONA,
                                providers=SimpleNamespace(config=SimpleNamespace(chat_model="test")),
                                console=SimpleNamespace(last_balance=None))
            owner="private:"+app.owner
            store.owner_key=owner
            store.record_group_affect("group:3","group_loved",{"joy":0.14},now-3)
            self.assertEqual(analytics(app,7,{})["trend"],[])
            for key in ("private:2",owner):
                store.connect(key,key)
                mid=store.receive(key,"问候",now-2)
                store.remember_episode(key,mid,now-2,Appraisal(valence=1,relevance=1))
            store.record_group_affect("group:3","group_shushed",{"hurt":0.14},now-1,"固定摘要",True)
            store.record_group_affect("group:3","group_loved",{"joy":0.14},now-10*86400)
            store.record_group_affect("group:3","group_loved",{"joy":0.14},now+1)
            points=analytics(app,7,{})["trend"]
            self.assertEqual([(p["at"],p["source"]) for p in points],[(now-3,"group"),(now-2,"private"),(now-1,"group")])
            self.assertEqual(points[-1]["levels"],{"hurt":0.14})
            self.assertTrue(all(set(p)=={"at","source","levels"} for p in points))
            for i in range(245):
                store.record_group_affect("group:3","group_loved",{"joy":0.14},now-500+i)
            recent=analytics(app,7,{})["trend"]
            self.assertEqual(len(recent),240)
            self.assertEqual(recent[-3:],points)

    def test_vent_policy_defaults_and_limits(self):
        defaults={"group_vent_enabled":True,"group_vent_daily_limit":2,"group_vent_cooldown_s":7200,
                  "vent_ignore_threshold":2,"ignore_msg_window":8}
        self.assertEqual({k:current_policy({})[k] for k in defaults},defaults)
        for k,lo,hi in (("group_vent_daily_limit",0,10),("group_vent_cooldown_s",600,86400),
                        ("vent_ignore_threshold",1,10),("ignore_msg_window",3,30)):
            for accepted in (lo,hi):
                self.assertEqual(validate_policy_patch({}, {k:accepted})[k],accepted)
            for invalid in (lo-1,hi+1,True,lo+0.5):
                with self.subTest(k=k,invalid=invalid), self.assertRaises(ValueError):
                    validate_policy_patch({}, {k:invalid})
        self.assertFalse(validate_policy_patch({}, {"group_vent_enabled":False})["group_vent_enabled"])
        with self.assertRaises(ValueError):
            validate_policy_patch({}, {"group_vent_enabled":"未知"})

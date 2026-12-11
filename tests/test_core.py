"""Portable release guarantees exercised through the desktop's native store and providers."""
import base64
from contextlib import closing
import io
import json
import platform
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock
from zipfile import ZipFile

from PIL import Image

from companion.config import DEFAULT, PROVIDERS, Config, Settings, protect
from companion.engine import DesktopStore
from companion.media import multimodal, normalized
from companion.mind import faces, split_bubbles
from companion.models import Appraisal
from companion.persona import PERSONA_PRESETS, profile_from_card, select_anchors, validate
from companion.providers import Providers
from companion.telemetry import NeuralBus
from companion.vision_relay import UNREAD, flatten, padded


class DataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.store = DesktopStore(self.home, {**DEFAULT, "owner":"1"})
        self.addCleanup(self.store.close)

    def test_physical_scope_isolation(self):
        keys = ("private:1", "private:2", "private:3", "group:4", "group:5")
        for index, key in enumerate(keys):
            self.store.edit_memory(key, None, f"唯一主题{index}")
            self.store.receive(key, f"抽屉{index}", 10)
        for index, key in enumerate(keys):
            self.assertEqual([x.content for x in self.store.recall(key, "主题")], [f"唯一主题{index}"])
            self.assertIn(f"抽屉{index}", self.store.recent_transcript(key)[0]["content"])
        other = DesktopStore(self.home, {**DEFAULT, "owner":"2"})
        with closing(other):
            self.assertNotEqual(other.path, self.store.path)
            self.assertEqual(other.active("group:4"), [])
            other.edit_memory("group:4", None, "另一位主人的群话题")
            self.assertEqual(self.store.recall("group:4", "主人的群话题"), [])

    def test_lexical_version_chain_and_repair(self):
        key = "private:1"
        self.store.edit_memory(key, None, "周六去游泳")
        old = self.store.recall(key, "游泳")[0].id
        self.store.edit_memory(key, old, "周日去游泳")
        hit, = self.store.recall(key, "游泳")
        self.assertEqual(hit.content, "周日去游泳")
        previous = self.store.db.execute("SELECT status,superseded_by,source_id FROM memories WHERE id=?", (old,)).fetchone()
        self.assertEqual(tuple(previous[:2]), ("superseded", hit.id))
        new_source = self.store.active(key)[0]["source_id"]
        with self.store.transaction():
            self.assertTrue(self.store.repair(key, new_source, previous["source_id"], "open"))
        self.assertEqual(self.store.open_repairs(key), [previous["source_id"]])
        self.assertTrue(self.store.retract_memory(key, hit.id))
        self.assertEqual(self.store.recall(key, "游泳"), [])

    def test_memory_can_revert_to_an_earlier_preference(self):
        key = "private:1"
        previous = None
        for content in ("周六运动", "周末阅读", "周六运动"):
            self.store.edit_memory(key, previous, content)
            previous = self.store.recall(key, content)[0].id
        chain = self.store.db.execute("SELECT id,status,superseded_by FROM memories WHERE scope_key=? ORDER BY id", (key,)).fetchall()
        first, second, latest = chain
        self.assertEqual([r["status"] for r in chain], ["superseded", "superseded", "active"])
        self.assertEqual((first["superseded_by"], second["superseded_by"]), (second["id"], latest["id"]))
        self.assertEqual(self.store.recall(key, "运动")[0].id, latest["id"])

    def test_vector_and_fts(self):
        key = "private:7"
        self.store.edit_memory(key, None, "草莓蛋糕", [1, 0])
        self.store.edit_memory(key, None, "螺丝刀", [0, 1])
        semantic, = self.store.recall(key, "甜点", [1, 0])
        self.assertEqual((semantic.content, semantic.cosine), ("草莓蛋糕", 1))
        lexical, = self.store.recall(key, "螺丝")
        self.assertEqual(lexical.content, "螺丝刀")
        self.assertIsNone(lexical.cosine)
        self.assertGreater(lexical.lexical, 0)

    def test_public_window_and_trace_ring(self):
        key = "group:3"
        for index in range(28):
            self.store.group_receive(key, str(index), "2", "友邻", None, f"会话 {index}", index)
        window = self.store.group_history(key, None, limit=100)
        self.assertEqual(len(window), 24)
        self.assertTrue(window[0]["content"].endswith("会话 4"))
        bus = NeuralBus(self.store)
        ids = []
        for index in range(244):
            trace = bus.start(key, "direct", index)
            trace.emit("delivered", delivery_status="sent")
            ids.append(trace.uid)
        saved = self.store.db.execute("SELECT uid FROM neural_traces ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in saved], ids[-240:])

    def test_snapshot_contains_scoped_db_only(self):
        self.store.edit_memory("private:1", None, "电影名单")
        with closing(DesktopStore(self.home, {**DEFAULT, "owner":"2"})) as other:
            other.edit_memory("private:2", None, "乐谱")
        (self.home / "credentials.dat").write_bytes(b"excluded")
        name = self.store.backup()
        with ZipFile(self.home / "backups" / name) as bundle:
            names = bundle.namelist()
            self.assertEqual(len(names), 2)
            self.assertIn("companion.db", names)
            self.assertTrue(any(n.startswith("profiles/") and n.endswith("/companion.db") for n in names))
            self.assertNotIn("credentials.dat", names)

    def test_occ_and_precondition_for_relief(self):
        key = "private:2"
        self.store.connect(key, key)
        self.assertEqual(len(vars(Appraisal())), 13)
        good = Appraisal(relevance=1, valence=1, goal_alignment=1)
        alarm = Appraisal(relevance=1, valence=-1, urgency=1, controllability=0)
        for at, event in ((10,good), (11,alarm)):
            with self.store.transaction():
                mid = self.store.manual_source(key, at)
                self.store.remember_episode(key, mid, at, event)
        self.assertEqual(self.store.psyche(key, 10)["mood"]["relief"], 0)
        worry = self.store.psyche(key, 11)["mood"]["worry"]
        self.assertGreater(worry, 0)
        self.assertAlmostEqual(self.store.psyche(key, 11+6*3600)["mood"]["worry"], worry/2)
        with self.store.transaction():
            mid = self.store.manual_source(key, 12)
            self.store.remember_episode(key, mid, 12, good)
        self.assertGreater(self.store.psyche(key, 12)["mood"]["relief"], 0)

    def test_presets_round_trip_and_anchors(self):
        for card in PERSONA_PRESETS.values():
            self.assertEqual(validate(json.loads(json.dumps(card))), card)
            self.assertEqual(len(select_anchors("今天联机玩游戏", [], profile=profile_from_card(card))), 3)
        self.assertEqual(split_bubbles("（轻轻摇头）真的？(>_<)", faces("昨天(>_<)")), ["真的？"])
        with self.assertRaises(ValueError):
            validate({"nickname":"abc"})

    def test_motion_and_micro_images(self):
        tiny = io.BytesIO()
        Image.new("RGB", (9,18), "red").save(tiny,"PNG")
        part = multimodal("看图", [normalized(tiny.getvalue())])[-1]
        uri = padded(part)["image_url"]["url"]
        with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1]))) as enlarged:
            self.assertGreaterEqual(min(enlarged.size), 32)
            center = tuple(s//2 for s in enlarged.size)
            self.assertEqual(enlarged.getpixel(center), (255,0,0))
        frames = [Image.new("RGB",(60,40),c) for c in ("red","blue","green","yellow")]
        raw = io.BytesIO()
        frames[0].save(raw,"GIF",save_all=True,append_images=frames[1:],duration=100)
        result = normalized(raw.getvalue())
        self.assertTrue(result.is_animated)
        self.assertEqual(result.kind, "image/png")
        with Image.open(io.BytesIO(result.data)) as sheet:
            self.assertEqual(sheet.size, (120,116))
            self.assertEqual([sheet.getpixel(p) for p in ((10,30),(70,30),(10,95),(70,95))],
                             [(255,0,0),(0,0,255),(0,128,0),(255,255,0)])

    @unittest.skipUnless(platform.system()=="Windows","原生 DPAPI")
    def test_dpapi_persistence_and_tamper(self):
        s=Settings(self.home)
        sample="test-only-"+self.home.name
        s.save({"chat_key":sample})
        self.assertNotIn(sample.encode(),s.path.read_bytes())
        self.assertEqual(Settings(self.home).value["chat_key"],sample)
        self.assertNotIn("chat_key",s.public())
        self.assertTrue(s.public()["configured"]["chat_key"])
        blob=bytearray(protect(b"a secret"));blob[-1]^=1
        with self.assertRaises(OSError):protect(bytes(blob),True)

    def test_settings_validation(self):
        s=Settings(self.home)
        self.assertEqual(len(PROVIDERS),6)
        self.assertEqual(s.value["rules"]["ambiguous_wake_words"],[])
        for change in ({"base_url":"ftp://example.invalid"},{"lan":True},{"finished":True},
                       {"rules":{"debounce_ms":-1}},{"groups":["abc"]}):
            with self.assertRaises(ValueError):s.candidate(change)


class OptionalMedia(unittest.IsolatedAsyncioTestCase):
    async def test_optional_key_skips_network(self):
        async with Providers(Config("")) as p:
            p.post = AsyncMock(side_effect=AssertionError("意外调用接口"))
            p.http.post = AsyncMock(side_effect=AssertionError("意外调用接口"))
            self.assertEqual(await p.embed(["甜点", "茶"]), [None,None])
            self.assertEqual(await p.transcribe(b"sound"), ("",None,0))
            picture = {"type":"image_url", "image_url":{"url":"data:image/png;base64,"}}
            messages, summary = await flatten(p, "", [{"role":"user", "content":[picture]}])
            self.assertEqual(summary, UNREAD)
            self.assertIn(UNREAD, messages[0]["content"])
            p.post.assert_not_awaited()
            p.http.post.assert_not_awaited()

    async def test_provider_compatibility(self):
        for channel, (base, model) in PROVIDERS.items():
            c = {**DEFAULT, "base_url":base or "http://localhost:8080/v1", "chat_model":model or "test",
                 "chat_key":"fixture", "provider":channel}
            async with Providers(Config.from_desktop(c)) as p:
                p.post = AsyncMock(return_value={"choices":[{"message":{"content":"好"}}]})
                self.assertEqual((await p.chat([{"role":"user","content":"你好"}])).text, "好")
                url, _, body, _ = p.post.await_args.args
                self.assertEqual(url, c["base_url"].rstrip("/")+"/chat/completions")
                self.assertEqual(body["model"], c["chat_model"])

    async def test_vector_failure_falls_back(self):
        async with Providers(Config("", vector_key="fixture")) as p:
            p.post = AsyncMock(side_effect=TimeoutError())
            self.assertEqual(await p.embed(["茶点"]), [None])
            self.assertEqual(p.vector_failed, 1)

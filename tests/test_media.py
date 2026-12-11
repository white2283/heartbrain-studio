import base64
import io
import json
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from PIL import Image

from companion.config import ASR_MODEL, VISION_MODEL, Config, DEFAULT
from companion.media import Media, cached_file, image_type, multimodal, normalized
from companion.mind import faces, split_bubbles
from companion.providers import GatewayHTTPError, Providers
from companion.store import CompanionStore
from companion.transport import CompanionApp, OneBot, Rejected


class OptionalWireTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.router.add_post("/v1/{tail:.*}", self.receive)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        self.base = "http://127.0.0.1:" + str(self.runner.addresses[0][1]) + "/v1"
        self.cfg = {**DEFAULT, "provider":"自定义", "base_url":self.base,
                    "chat_model":"text-fixture", "chat_key":"primary-fixture", "media_key":"media-fixture"}
        cfg = Config.from_desktop(self.cfg)
        self.p = Providers(replace(cfg, vector_url=self.base+"/embeddings"))
        self.store = CompanionStore(":memory:")
        self.p.usage_store = self.store
        self.packets = []
        self.status = None
        self.addCleanup(self.store.close)
        self.addAsyncCleanup(self.runner.cleanup)
        self.addAsyncCleanup(self.p.http.aclose)

    async def receive(self, req):
        tail = req.match_info["tail"]
        key = req.headers.get("Authorization")
        if tail == "audio/transcriptions":
            fields = await req.post()
            self.packets.append((key, fields["model"], fields["file"].file.read()))
            return web.json_response({"text":"<|zh|>周末去公园", "usage":{"seconds":1}})
        body = await req.json()
        self.packets.append((key, body))
        if self.status:
            return web.json_response({},status=self.status)
        if tail == "embeddings":
            return web.json_response({"data":[{"index":0, "embedding":[1.0]+[0.0]*1023}],
                                      "usage":{"prompt_tokens":4}, "model":body["model"]})
        if body.get("response_format"):
            return web.json_response({},status=422)
        reply = json.dumps({"summary":"红色圆形","detail":"中央有红色圆形"}, ensure_ascii=False) if body["model"]==VISION_MODEL else '{"topic":"聊天"}'
        return web.json_response({"choices":[{"message":{"content":reply}}], "usage":{"prompt_tokens":4},
                                  "model":body["model"]})

    async def test_visual_vector_and_asr_requests(self):
        photo = io.BytesIO()
        Image.new("RGB",(16,12),"red").save(photo,"PNG")
        audio = io.BytesIO()
        with wave.open(audio,"wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(bytes(320))
        image = normalized(photo.getvalue())
        vector, = await self.p.embed(["茶点"])
        self.assertEqual((len(vector),vector[0]), (1024,1.0))
        with patch("companion.vision_relay.VISION_URL",self.base+"/vision"), patch("companion.providers.ASR_URL",self.base+"/audio/transcriptions"):
            reply = await self.p.chat([{"role":"user","content":multimodal("看到了什么",[image])}])
            text, seconds, _ = await self.p.transcribe(audio.getvalue(),"voice.wav","audio/wav")
        self.assertIn("红色圆形",reply.text)
        self.assertEqual((text,seconds),("周末去公园",1))
        self.assertEqual([r[0] for r in self.packets],["Bearer media-fixture","Bearer media-fixture","Bearer primary-fixture","Bearer media-fixture"])
        self.assertEqual(self.packets[0][1]["model"], self.p.config.vector_model)
        vision = self.packets[1][1]
        self.assertEqual(vision["model"], VISION_MODEL)
        uri = vision["messages"][0]["content"][1]["image_url"]["url"]
        with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1]))) as im:
            self.assertGreaterEqual(min(im.size), 32)
        forwarded = self.packets[2][1]["messages"][0]["content"]
        self.assertIn("红色圆形",forwarded)
        self.assertNotIn("base64",forwarded)
        self.assertEqual(self.packets[-1][1:],(ASR_MODEL,audio.getvalue()))
        ledger = [r[0] for r in self.store.db.execute("SELECT purpose FROM token_usage ORDER BY id")]
        self.assertEqual(ledger[:3],["embedding","vision_relay","private_chat"])

    async def test_compatible_json_without_format(self):
        reply = await self.p.chat([{"role":"user","content":"JSON"}],structured=True)
        self.assertIn("topic",reply.text)
        self.assertIn("response_format",self.packets[0][1])
        self.assertNotIn("response_format",self.packets[1][1])

    async def test_credential_failure_not_retried(self):
        self.status = 401
        with self.assertRaises(GatewayHTTPError):
            await self.p.chat([],structured=True)
        self.assertEqual(len(self.packets),1)

    async def test_allowlisted_media_folder_and_actions(self):
        bot = OneBot(self.base, "ws://localhost")
        self.addAsyncCleanup(bot.http.aclose)
        with self.assertRaises(Rejected):
            await bot.api("send_private_msg", {})
        with self.assertRaises(Rejected):
            await bot.api("send_msg", {"message_type":"group", "group_id":"outside"})
        with tempfile.TemporaryDirectory() as folder:
            allowed = Path(folder)/"received"
            allowed.mkdir()
            cfg = {**self.cfg,"media_dir":str(allowed)}
            runtime = CompanionApp.from_desktop(cfg, self.store, self.p)
            self.addAsyncCleanup(runtime.close)
            photo = allowed/"fixture.png"
            Image.new("RGB",(24,24),"orange").save(photo)
            bot = runtime.bot
            bot.api = AsyncMock(return_value={"file":str(photo)})
            data = [{"file":"incoming-id"}]
            images, notes, _ = await runtime.media.load("group:fixture", "media", data)
            self.assertEqual(images[0].data, photo.read_bytes())
            self.assertFalse(notes)
            self.assertEqual(runtime.drawings.token, "")
            other = Path(folder)/"private.png"
            other.write_bytes(photo.read_bytes())
            bot.api.return_value = {"file":str(other)}
            self.assertFalse((await runtime.media.load("group:fixture","outside",data))[0])
            remote = CompanionApp.from_desktop({**cfg,"http_url":"https://example.invalid"},self.store,self.p)
            self.addAsyncCleanup(remote.close)
            remote.bot.api=AsyncMock(return_value={"file":str(photo)})
            self.assertFalse((await remote.media.load("group:fixture","remote",data))[0])

    def test_parenthetical_words_are_preserved(self):
        self.assertEqual(split_bubbles("本周(周日)再见 (^ω^)", faces("上次(周日) (^ω^)")), ["本周(周日)再见"])

    async def test_media_bounds_and_static_gif(self):
        stream = io.BytesIO()
        Image.new("RGB",(10,10),"red").save(stream,format="GIF")
        original = stream.getvalue()
        kind, data, animated = normalized(original)
        self.assertFalse(animated)
        self.assertEqual((kind,image_type(data),data),("image/gif","image/gif",original))
        with self.assertRaises(ValueError):
            normalized(original,len(original)-1)
        with self.assertRaises(ValueError):
            normalized(b"plain")
        with tempfile.TemporaryDirectory() as folder:
            Path(folder,"a.gif").write_bytes(original)
            roots = {"/cache":folder}
            self.assertEqual(cached_file("/cache/a.gif",roots,1000),original)
            for invalid in ("/cache/../escape","/cached/a.gif"):
                with self.assertRaises(ValueError):
                    cached_file(invalid,roots,1000)
            try:
                Path(folder,"link").symlink_to(Path(folder,"a.gif"))
            except OSError:
                pass
            else:
                with self.assertRaises(ValueError):
                    cached_file("/cache/link",roots,1000)
            clock=[0]
            bot=SimpleNamespace(api=AsyncMock(return_value={"file":"/cache/a.gif"}))
            media=Media(bot,roots,lambda:clock[0])
            images,notes,_=await media.load("private:test","1",[{"file":"a.gif"}]*6)
            self.assertEqual((len(images),len(notes)),(5,1))
            self.assertFalse(media.previous("private:other","1"))
            clock[0]=901
            self.assertFalse(media.previous("private:test","1"))

    async def test_temporal_storyboard_gif_and_webp(self):
        for fmt in ("GIF","WEBP"):
            with self.subTest(fmt=fmt):
                frames=[Image.new("RGB",(640,320),(30*i,0,0)) for i in range(7)]
                stream=io.BytesIO()
                frames[0].save(stream,format=fmt,save_all=True,append_images=frames[1:],duration=100,loop=0,lossless=True)
                picture=normalized(stream.getvalue())
                self.assertTrue(picture.is_animated)
                self.assertEqual(picture.kind,"image/png")
                with Image.open(io.BytesIO(picture.data)) as sheet:
                    self.assertEqual(sheet.size,(1024,548))
                    for tile,source in enumerate((0,2,4,6)):
                        x,y=(tile%2)*512,(tile//2)*274
                        self.assertEqual(sheet.getpixel((x+100,y+100)),(30*source,0,0))
                        self.assertGreater(len(sheet.crop((x,y,x+24,y+18)).getcolors()),1)
        static=io.BytesIO()
        frames[0].save(static,format="WEBP",lossless=True)
        picture=normalized(static.getvalue())
        self.assertFalse(picture.is_animated)
        self.assertEqual(picture.data,static.getvalue())

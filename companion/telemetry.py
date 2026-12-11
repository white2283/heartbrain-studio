"""Owner console events. Each producer publishes facts from its own turn."""
import asyncio
import base64
from collections import deque
from contextlib import contextmanager, closing
from contextvars import ContextVar
from datetime import datetime, timedelta
from io import BytesIO
import logging
import sqlite3
from time import perf_counter, time
from uuid import uuid4

from PIL import Image
from .reminders import CST
from .store import dump

current = ContextVar("neural_trace", default=None)
log = logging.getLogger(__name__)


def elapsed(start):
    return round((perf_counter() - start) * 1000, 2)


def emit(stage, **data):
    trace = current.get()
    if trace:
        trace.emit(stage, **data)


def media_event(pictures, voices=()):
    if not current.get():
        return
    preview = None
    specs = []
    for pic in pictures[:5]:
        info = dict(mime=pic.kind, bytes=len(pic.data), animated=bool(pic.is_animated), width=None, height=None)
        try:
            with Image.open(BytesIO(pic.data)) as im:
                info["width"], info["height"] = im.size
        except (ValueError, OSError, Image.DecompressionBombError):
            pass
        specs.append(info)
    if pictures:
        try:
            with Image.open(BytesIO(pictures[0].data)) as source:
                source.thumbnail((240, 240))
                tile = source.convert("RGB")
                for quality in (75, 55, 35):
                    buf = BytesIO()
                    tile.save(buf, "JPEG", quality=quality)
                    if buf.tell() < 13500:
                        preview = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
                        break
        except (ValueError, OSError, Image.DecompressionBombError):
            pass
    payload = dict(count=len(pictures), animated=any(p.is_animated for p in pictures), preview=preview, specs=specs)
    if voices:
        payload["voices"] = list(voices)
    emit("media_storyboard", **payload)


class NeuralBus:
    def __init__(self, store):
        self.db = store.db
        self.listeners = set()
        self.path = store.path
        self.background = False
        self.pending = deque()
        self.writer = None
        self.audit_group = None

    @contextmanager
    def subscribe(self):
        queue = asyncio.Queue(96)
        self.listeners.add(queue)
        try:
            yield queue
        finally:
            self.listeners.discard(queue)

    def publish(self, packet):
        for queue in self.listeners.copy():
            if queue.full():
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait({"stage": "resync"})
            queue.put_nowait(packet)

    def start(self, key, track, now, started=None):
        trace = Trace(self, uuid4().hex, key, track, now, started)
        trace.emit("turn_start")
        return trace

    def enqueue(self, trace, event):
        if not self.background or str(self.path)==":memory:":
            trace.persist(self.db,event)
            return
        self.pending.append((trace,event))
        if not self.writer or self.writer.done():
            self.writer=asyncio.create_task(self.drain())

    def commit(self,batch):
        with closing(sqlite3.connect(self.path,timeout=5)) as db, db:
            for trace,event in batch:
                if self.audit_group:
                    db.set_trace_callback(self.audit_group if trace.track in ("direct","ambient") else None)
                trace.persist(db,event)

    async def drain(self):
        while self.pending:
            batch=[self.pending.popleft() for _ in range(min(len(self.pending),128))]
            try:
                await asyncio.to_thread(self.commit,batch)
            except sqlite3.OperationalError:
                await asyncio.sleep(.1)
                try:
                    await asyncio.to_thread(self.commit,batch)
                except sqlite3.Error as exc:
                    log.warning("轨迹持久化失败 (%s)",type(exc).__name__)
            except Exception as exc:
                log.warning("轨迹持久化失败 (%s)",type(exc).__name__)

    async def flush(self):
        if self.writer:
            await asyncio.shield(self.writer)


class Trace:
    def __init__(self, bus, uid, key, track, now, started=None):
        self.bus, self.uid, self.key, self.track = bus, uid, key, track
        self.now = now
        self.start = started if started is not None else perf_counter()
        self.finished = False
        self.vision_cache = {}
        self.shaping = None

    @contextmanager
    def scope(self):
        token = current.set(self)
        try:
            yield self
        except BaseException as exc:
            if not self.finished:
                self.emit("skipped", reason=type(exc).__name__)
            raise
        finally:
            current.reset(token)

    def emit(self, stage, **data):
        ms = elapsed(self.start)
        if stage in ("delivered", "skipped"):
            self.finished = True
        if stage=="thought_decoded" and self.vision_cache:
            data.setdefault("vision_relay",[dict(summary=s,detail=d) for s,d in self.vision_cache.values()])
        if stage=="delivered" and self.shaping:
            data.setdefault("shaping",self.shaping)
        if stage in ("thought_decoded","hippocampus_done"):
            from .usage import per_turn
            data["token_usage"]=per_turn(self.bus.db,self.uid)
        event = dict(stage=stage, offset_ms=ms, data=data)
        self.bus.publish(dict(uid=self.uid, chat_key=self.key, track=self.track, started=self.now, emitted_at=time(), **event))
        try:
            self.bus.enqueue(self,event)
        except Exception as exc:
            log.warning("轨迹排队失败 (%s)",type(exc).__name__)

    def persist(self, db, event):
        stage,data,ms=event["stage"],event["data"],event["offset_ms"]
        if stage=="turn_start":
            db.execute("INSERT INTO neural_traces(uid,chat_key,track,started) VALUES(?,?,?,?)",
                       (self.uid,self.key,self.track,self.now))
            cutoff=(datetime.fromtimestamp(self.now,CST).date()-timedelta(days=30)).isoformat()
            db.execute("DELETE FROM trace_stats WHERE day<?",(cutoff,))
        outcome = data.get("delivery_status",stage) if stage in ("delivered","skipped") else None
        changed = db.execute("""UPDATE neural_traces SET events=json_insert(events,'$[#]',json(?)),
              mid=coalesce(?,mid),outcome=coalesce(?,outcome),
              elapsed_ms=CASE WHEN ?='hippocampus_done' THEN elapsed_ms ELSE ? END WHERE uid=?""",
              (dump(event),data.get("mid"),outcome,stage,ms,self.uid)).rowcount
        if changed:
            day = datetime.fromtimestamp(self.now,CST).date().isoformat()
            metrics = []
            if stage in ("delivered","skipped"):
                if not data.get("rule_gate"):
                    metrics.append(("latency",round(ms)))
                metrics.append((self.track + ("_skip" if stage=="skipped" else "_"+str(outcome)),0))
            if stage=="media_storyboard" and data.get("count"):
                metrics.append(("vision",0))
            if stage=="media_storyboard" and data.get("voices"):
                metrics.append(("voice",0))
            if stage=="recall_and_gate" and data.get("hits"):
                metrics.append(("memory",0))
            if stage=="tool_step" and data.get("tool") in ("web_search","web_fetch") and data.get("ok"):
                metrics.append(("web",0))
            if stage=="hippocampus_done" and data.get("status")=="done":
                metrics.append(("cold",0))
            db.executemany("""INSERT INTO trace_stats VALUES(?,?,?,1) ON CONFLICT(day,metric,bucket)
                          DO UPDATE SET n=n+1""",[(day,m,b) for m,b in metrics])

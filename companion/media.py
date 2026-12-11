import asyncio
import base64
from collections import OrderedDict
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import subprocess
from time import monotonic
from typing import NamedTuple

import httpx
from PIL import Image, ImageDraw
from .web import public_read

MAX_BYTES = 8 * 1024 * 1024
DEFAULT_ROOTS = {}
IMAGE_FOLLOWUP = re.compile(r"(刚才|刚刚|之前|上[一张幅]|那[张幅个]|这[张幅个]|图[里上中]|角落|角[上下]|右上|左下|右下|左上|编号|看清|再看)")


def image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("图片格式未知")


def normalize_audio(raw, budget=MAX_BYTES):
    if not raw or len(raw) > budget:
        raise ValueError("音频大小无效")
    if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return raw, "voice.wav", "audio/wav"
    if raw.startswith(b"ID3") or (len(raw) > 2 and raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0):
        return raw, "voice.mp3", "audio/mpeg"
    if raw.startswith(b"OggS"):
        return raw, "voice.ogg", "audio/ogg"
    if raw.startswith(b"fLaC"):
        return raw, "voice.flac", "audio/flac"
    home = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    bundled = home / "tools" / "ffmpeg.exe"
    ffmpeg = str(bundled) if bundled.is_file() else shutil.which("ffmpeg")
    if ffmpeg:
        out = subprocess.run(
            [ffmpeg, "-nostdin", "-loglevel", "error", "-protocol_whitelist", "pipe", "-i", "pipe:0", "-t", "90", "-ar", "16000", "-ac", "1", "-f", "wav", "pipe:1"],
            input=raw,
            capture_output=True,
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=True,
        ).stdout
        if out and len(out) <= budget:
            return out, "voice.wav", "audio/wav"
    raise ValueError("音频格式不支持")


class Picture(NamedTuple):
    kind: str
    data: bytes
    is_animated: bool = False


def storyboard(frame, count):
    cells = min(count, 4)
    columns = 2
    frames = []
    for i in range(cells):
        frame.seek(round(i * (count-1) / (cells-1)))
        tile = frame.convert("RGBA")
        tile.thumbnail((512,512),Image.Resampling.LANCZOS)
        frames.append(tile)
    width = max(24, frames[0].width)
    height = frames[0].height + 18
    sheet = Image.new("RGB",(columns*width, ((cells+1)//2)*height), "white")
    draw = ImageDraw.Draw(sheet)
    for i,tile in enumerate(frames):
        x, y = i%columns*width, i//columns*height
        draw.text((x+2,y+1),f"#{i+1}",fill="black")
        sheet.paste(tile,(x,y+18),tile)
    dest = BytesIO()
    sheet.save(dest,format="PNG")
    return dest.getvalue()


def normalized(data, budget=MAX_BYTES):
    if len(data) > budget:
        raise ValueError("图片超限")
    kind = image_type(data)
    with Image.open(BytesIO(data)) as frame:
        if frame.width * frame.height > 25_000_000:
            raise ValueError("图片像素超限")
        animated = kind in ("image/gif","image/webp") and getattr(frame,"is_animated",False) and frame.n_frames>1
        if animated:
            data = storyboard(frame,frame.n_frames)
            kind = "image/png"
        else:
            frame.verify()
    if len(data) > budget:
        raise ValueError("转换后的图片超限")
    return Picture(kind, data, animated)


def decoded(text, budget):
    text = text.removeprefix("base64://")
    if len(text) > 4*((budget+2)//3):
        raise ValueError("附件超限")
    return base64.b64decode(text, validate=True)


def cached_file(path, roots, budget):
    path = str(path).replace("\\", "/")
    for container, host in roots.items():
        container = str(container).replace("\\", "/")
        try:
            relative = PurePosixPath(path).relative_to(PurePosixPath(container))
        except ValueError:
            continue
        if not relative.parts or ".." in relative.parts or any("\\" in p or ":" in p for p in relative.parts):
            raise ValueError("缓存路径无效")
        base = Path(host).resolve(strict=True)
        current = base
        for component in relative.parts:
            current = current / component
            if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
                raise ValueError("缓存路径含链接")
        current.resolve(strict=True).relative_to(base)
        if os.open in os.supports_dir_fd:
            flags = os.O_RDONLY | os.O_NOFOLLOW
            directory = os.open(base, flags | os.O_DIRECTORY)
            try:
                for component in relative.parts[:-1]:
                    child = os.open(component, flags | os.O_DIRECTORY, dir_fd=directory)
                    os.close(directory)
                    directory = child
                fd = os.open(relative.name, flags | os.O_NONBLOCK, dir_fd=directory)
            finally:
                os.close(directory)
            stream = os.fdopen(fd, "rb")
        else:
            stream = current.open("rb")
        with stream:
            attrs = os.fstat(stream.fileno())
            if not stat.S_ISREG(attrs.st_mode) or attrs.st_size > budget:
                raise ValueError("缓存文件无效")
            return stream.read(budget + 1)
    raise ValueError("不在缓存目录中")


class Media:
    def __init__(self, bot, roots, clock=monotonic):
        self.bot, self.roots, self.clock = bot, roots, clock
        self.recent = OrderedDict()

    def forget(self, key, mid=None):
        for slot in list(self.recent):
            if slot[0] == key and (mid is None or slot[1] == str(mid)):
                del self.recent[slot]

    def previous(self, key, mid=None):
        now = self.clock()
        for slot, (at, _) in list(self.recent.items()):
            if at + 900 <= now:
                del self.recent[slot]
        for (chat, msg), (_, images) in reversed(self.recent.items()):
            if chat == key and (mid is None or msg == str(mid)):
                return images
        return []

    async def one(self, data, budget):
        token = data.get("file", "")
        url = data.get("url", "")
        if isinstance(token, str) and token.startswith("base64://"):
            raw = decoded(token[9:], budget)
            pic = await asyncio.to_thread(normalized, raw, budget)
            return pic, max(len(raw), len(pic.data))
        if isinstance(token, str) and re.fullmatch(r"[\w.-]{1,240}", token) and token not in (".",".."):
            try:
                info = await self.bot.api("get_image", {"file": token})
                url = url or info.get("url", "")
                raw = (decoded(info["base64"], budget) if info.get("base64") else
                       await asyncio.to_thread(cached_file, info.get("file", ""), self.roots, budget))
                picture = await asyncio.to_thread(normalized, raw, budget)
                return picture, max(len(raw),len(picture[1]))
            except (ValueError, OSError, RuntimeError, httpx.HTTPError):
                pass
        raw, _ = await public_read(url, budget)
        picture = await asyncio.to_thread(normalized, raw, budget)
        return picture, max(len(raw),len(picture[1]))

    async def load(self, key, mid, inputs, budget=MAX_BYTES, slots=5, offset=0):
        images, notes, used = [], [], 0
        for i, data in enumerate(inputs[:slots], offset+1):
            try:
                picture, size = await self.one(data, budget - used)
                used += size
                images.append(picture)
            except Exception:
                notes.append(f"[第{i}张图片未能读取画面]")
        if len(inputs) > slots:
            notes.append(f"[第{offset+slots+1}张起共{len(inputs)-slots}张图片未能读取画面]")
        if images and mid is not None:
            self.recent[key, str(mid)] = self.clock(), images
            while len(self.recent) > 6:
                self.recent.popitem(last=False)
        return images, notes, used

    async def load_audio(self, data, budget=MAX_BYTES):
        token = data.get("file", "")
        url = data.get("url", "")
        if isinstance(token, str) and token.startswith("base64://"):
            raw = decoded(token[9:], budget)
            return await asyncio.to_thread(normalize_audio, raw, budget)
        if isinstance(token, str) and re.fullmatch(r"[\w.-]{1,240}", token) and token not in (".",".."):
            for attempt in range(2):
                for fmt in ("mp3", "wav"):
                    try:
                        info = await self.bot.api("get_record", {"file": token, "out_format": fmt})
                        b64 = info.get("base64") or ""
                        if b64:
                            raw = decoded(b64, budget)
                            return await asyncio.to_thread(normalize_audio, raw, budget)
                        url = url or info.get("url", "")
                        if info.get("file"):
                            raw = await asyncio.to_thread(cached_file, info["file"], self.roots, budget)
                            return await asyncio.to_thread(normalize_audio, raw, budget)
                    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, httpx.HTTPError):
                        continue
                if attempt == 0:
                    await asyncio.sleep(.3)
        if url:
            raw, _ = await public_read(url, budget)
            return await asyncio.to_thread(normalize_audio, raw, budget)
        raise ValueError("未能读取语音数据")


def multimodal(text, images):
    return [{"type":"text", "text":text}, *[
        {"type":"image_url", "image_url":{"url":"data:"+kind+";base64,"+base64.b64encode(data).decode("ascii")}}
        for kind, data, _ in images]]

import asyncio
from dataclasses import dataclass, field
import json
import logging
import math
from statistics import median
from time import perf_counter, time
import re

import httpx

from .config import ASR_MODEL, ASR_URL, Config, BALANCE_URL, DEEPSEEK_MODELS
from . import usage
from .vision_relay import flatten


log = logging.getLogger(__name__)
CHAT_MAX_TOKENS = 1600
STRUCTURED_MAX_TOKENS = 2400
TRANSIENT_HTTP = {502, 503, 504}


class GatewayNotice(RuntimeError):
    """HTTP 成功，但网关返回了客户端接入提示。"""


class TruncatedCompletion(RuntimeError):
    """模型用尽了输出预算，正文或 JSON 不完整。"""


class GatewayHTTPError(RuntimeError):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


@dataclass(frozen=True)
class Completion:
    text: str
    model: str
    elapsed_ms: int
    tool_calls: tuple
    gateway_wait_ms: int | None
    output_tokens: int | None
    raw_message: dict
    # Opaque protocol state required only by an official reasoning-model tool continuation.
    continuation: str = field(default="", repr=False, compare=False)


class Providers:
    def __init__(self, config: Config):
        self.config = config
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(35., connect=8.), trust_env=False)
        self.vector_ok = 0
        self.vector_failed = 0
        self.vector_dimensions = set()
        self.vector_models = set()
        self.chat_models = set()
        self.ordinary_effort = "low"
        self.probe_results = []
        self.transport_retries = []
        self.usage_store = None
        self.usage_clock = time

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.http.aclose()

    def record(self,provider,requested,response,start,purpose=None):
        if self.usage_store is not None:
            usage.save(self.usage_store.db,self.usage_clock(),provider,requested,response,
                       round((perf_counter()-start)*1000),purpose)

    async def metered_post(self,provider,url,key,body,phases=None,purpose=None):
        start=perf_counter()
        response={}
        try:
            response=await self.post(url,key,body,phases)
            return response
        finally:
            self.record(provider,body["model"],response,start,purpose)

    async def balance(self):
        key=self.config.deepseek_key
        if not key:
            raise ValueError("请先配置 DeepSeek 官方密钥")
        response=await self.http.get(BALANCE_URL,headers={"Authorization":"Bearer "+key},timeout=10)
        if not response.is_success:
            raise GatewayHTTPError(response.status_code)
        data=response.json()
        if not isinstance(data.get("is_available"),bool) or not isinstance(data.get("balance_infos"),list):
            raise ValueError("官方余额格式异常")
        items=[]
        for entry in data["balance_infos"]:
            currency=entry.get("currency")
            if currency not in ("CNY","USD"):
                raise ValueError("未知币种")
            item={"currency":currency}
            for field in ("total_balance","granted_balance","topped_up_balance"):
                value=str(entry.get(field,""))
                if not re.fullmatch(r"-?\d+(?:\.\d+)?",value):
                    raise ValueError("官方金额格式异常")
                item[field]=value
            items.append(item)
        return dict(is_available=data["is_available"],balance_infos=items)

    async def transcribe(self, audio_bytes, filename="voice.mp3", mime="audio/mpeg", timeout=15):
        key = self.config.vector_key
        if not key or not audio_bytes:
            return "", None, 0
        start = perf_counter()
        last_err = None
        for attempt in range(2):
            call_start = perf_counter()
            payload = {}
            try:
                response = await self.http.post(
                    ASR_URL,
                    headers={"Authorization": "Bearer " + key},
                    data={"model": ASR_MODEL},
                    files={"file": (filename, audio_bytes, mime)},
                    timeout=timeout,
                )
                if response.status_code in (429, 500, 502, 503, 504) and attempt == 0:
                    await asyncio.sleep(.35)
                    continue
                if response.is_error:
                    raise GatewayHTTPError(response.status_code)
                payload = response.json()
                raw = str(payload.get("text") or "")
                text = " ".join(re.sub(r"<\|[^|>]*\|>", " ", raw).split()).strip()
                secs = (payload.get("usage") or {}).get("seconds")
                return text, (int(secs) if isinstance(secs, (int, float)) else None), round((perf_counter() - start) * 1000)
            except (httpx.HTTPError, GatewayHTTPError, ValueError) as exc:
                last_err = exc
                if attempt == 0 and not (isinstance(exc, GatewayHTTPError) and exc.status in (400, 401, 403)):
                    await asyncio.sleep(.35)
                    continue
                raise
            finally:
                self.record("siliconflow", ASR_MODEL, payload, call_start, purpose="asr")
        raise last_err

    async def post(self, url, token, body, phases=None):
        headers = {"Content-Type":"application/json; charset=utf-8"}
        if token:
            headers["Authorization"] = "Bearer " + token
        async def trace(event, _):
            if event.endswith(("send_request_body.complete","receive_response_headers.complete")):
                phases[event.split(".",1)[-1]] = perf_counter()

        timeout = httpx.Timeout(65.,connect=8.) if "response_format" in body else self.http.timeout
        response = await self.http.post(url, headers=headers,timeout=timeout,
                        extensions={"trace":trace} if phases is not None else {},
                        content=json.dumps(body,ensure_ascii=False).encode("utf-8"))
        if response.is_error:
            raise GatewayHTTPError(response.status_code)
        response.raise_for_status()
        return response.json()

    async def chat(self, messages, *, effort=None, structured=False, tools=()):
        effort = self.ordinary_effort if effort is None else effort
        if effort not in ("none", "low"):
            raise ValueError("聊天思考档仅支持 none 或 low")
        config=usage.pinned_config.get() or self.config
        deep=config.official_deepseek and config.chat_model in DEEPSEEK_MODELS
        model="deepseek-chat" if deep and structured else config.chat_model
        url=config.chat_url
        key=config.chat_key
        if not key and config.provider != "ollama":
            raise ValueError("当前渠道缺少密钥")
        vision=""
        if not config.native_vision:
            messages,vision=await flatten(self,config.vector_key,messages)
        body = dict(model=model, messages=messages,
                    max_tokens=STRUCTURED_MAX_TOKENS if structured else CHAT_MAX_TOKENS, temperature=.15 if structured else .45)
        if "gemini" in model.lower():
            body["reasoning_effort"]=effort
        if deep:
            body["thinking"]={"type":"enabled" if model=="deepseek-reasoner" else "disabled"}
        if structured:
            body["response_format"] = {"type":"json_object"}
        if tools:
            body["tools"] = list(tools)
        start = perf_counter()
        for attempt in range(3):
            phases = {}
            try:
                response=await self.metered_post(config.provider,url,key,body,phases)
                error = response.get("error")
                if isinstance(error,dict):
                    code = str(error.get("code","")).lower()
                    statuses = {"bad_gateway":502,"service_unavailable":503,"gateway_timeout":504}
                    status = statuses.get(code) or (int(code) if code.isascii() and code.isdigit() else None)
                    if status:
                        raise GatewayHTTPError(status)
                    raise ValueError("网关返回错误对象")
                choice = response["choices"][0]
                msg = choice["message"]
                content = msg.get("content") or ""
                if not isinstance(content,str):
                    raise ValueError("聊天渠道未返回文本正文")
                content = re.sub(r"<(?:think|analysis)(?:\s[^>]*)?>.*?(?:</(?:think|analysis)>|$)", "", content, flags=re.S|re.I)
                continuation = (msg.get("reasoning_content") or "") if deep and msg.get("tool_calls") else ""
                msg = {k: msg[k] for k in ("role","tool_calls") if k in msg} | {"role":"assistant","content":content}
                if ("当前客户端不支持" in content and "Coding 客户端" in content
                        or "本站仅限主流 Coding" in content):
                    raise GatewayNotice("网关返回客户端接入限制")
                break
            except (GatewayHTTPError, httpx.TransportError) as exc:
                if attempt < 2 and isinstance(exc, GatewayHTTPError) and exc.status in (400,422) and ("response_format" in body or "reasoning_effort" in body):
                    body.pop("response_format" if "response_format" in body else "reasoning_effort")
                    continue
                if attempt==2 or isinstance(exc, GatewayHTTPError) and exc.status not in TRANSIENT_HTTP:
                    raise
                reason = f"HTTP {exc.status}" if isinstance(exc, GatewayHTTPError) else type(exc).__name__
                self.transport_retries.append(("后台" if structured else "前台", reason))
                await asyncio.sleep(.6 * (attempt+1))
        if choice.get("finish_reason") in ("length","max_tokens"):
            raise TruncatedCompletion("模型报告输出达到 token 上限")
        if vision:
            content="<image_summary>"+vision.replace("<","＜").replace(">","＞")+"</image_summary>"+re.sub(r"<image_summary>.*?</image_summary>","",content,flags=re.S|re.I)
        model = response.get("model") or "网关未返回模型标识"
        self.chat_models.add(model)
        wait_ms = None
        if "receive_response_headers.complete" in phases and "send_request_body.complete" in phases:
            wait_ms = round((phases["receive_response_headers.complete"]-phases["send_request_body.complete"])*1000)
        return Completion(content,model,round((perf_counter()-start)*1000),
                          tuple(msg.get("tool_calls") or ()),wait_ms,(response.get("usage") or {}).get("completion_tokens"), msg, continuation)

    async def measure_effort(self):
        """启动校准时交错测同一问候。普通聊天始终只发一次。"""
        if self.probe_results:
            return self.ordinary_effort
        messages = [dict(role="system",content="请用一句自然的中文打个招呼。"),
                    dict(role="user",content="午安呀。")]
        timings = {"low": [], "none": []}
        for effort in ("low","none","none","low"):
            try:
                result = await self.chat(messages, effort=effort)
            except GatewayHTTPError as exc:
                if effort == "none" and exc.status in (400,422):
                    self.ordinary_effort = "low"
                    self.probe_results.append((effort, f"HTTP {exc.status}", None))
                    break
                raise
            if not result.text.strip() or not any("\u3400" <= c <= "\u9fff" for c in result.text):
                self.probe_results.append((effort,"无可用中文正文",result.elapsed_ms))
                break
            timings[effort].append(result.elapsed_ms)
            self.probe_results.append((effort, result.text.strip(), result.elapsed_ms))
        if len(timings["none"]) == len(timings["low"]) == 2 and median(timings["none"]) < median(timings["low"]):
            self.ordinary_effort = "none"
        return self.ordinary_effort

    async def embed(self, texts, *, timeout=5.):
        config=usage.pinned_config.get() or self.config
        if not texts or not config.vector_key:
            return [None]*len(texts)
        try:
            async with asyncio.timeout(timeout):
                data=await self.metered_post("siliconflow",config.vector_url,config.vector_key,
                                             dict(model=config.vector_model,input=texts),purpose="embedding")
            ordered = sorted(data["data"],key=lambda row:row["index"])
            vectors = [row["embedding"] for row in ordered]
            if ([row["index"] for row in ordered] != list(range(len(texts))) or
                any(len(v)!=1024 or not all(map(math.isfinite,v)) for v in vectors)):
                raise ValueError("向量返回形状不符")
            self.vector_ok += 1
            self.vector_dimensions.update(map(len,vectors))
            self.vector_models.add(data.get("model") or "接口未返回标识")
            return vectors
        except (httpx.HTTPError, GatewayHTTPError, TimeoutError, KeyError, IndexError, ValueError, TypeError) as exc:
            self.vector_failed += 1
            log.warning("向量降级到 FTS5 (%s)", type(exc).__name__)
            return [None]*len(texts)

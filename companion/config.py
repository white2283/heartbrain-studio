from dataclasses import dataclass, field, replace
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit
from copy import deepcopy
from .persona import PERSONA_PRESETS, validate

PROVIDERS = {
    "DeepSeek": ["https://api.deepseek.com/v1","deepseek-chat"],
    "SiliconFlow": ["https://api.siliconflow.cn/v1","Qwen/Qwen3-8B"],
    "DashScope": ["https://dashscope.aliyuncs.com/compatible-mode/v1","qwen-plus"],
    "OpenRouter": ["https://openrouter.ai/api/v1","openrouter/auto"],
    "Ollama": ["http://127.0.0.1:11434/v1","qwen3:8b"],
    "自定义": ["",""]}
DEFAULT = {"provider":"DeepSeek","base_url":PROVIDERS["DeepSeek"][0],"chat_model":"deepseek-chat",
           "http_url":"http://127.0.0.1:3000","ws_url":"ws://127.0.0.1:3001",
           "media_dir":"","chat_key":"","media_key":"","bot_token":"","owner":"","groups":[],
           "friends":[],"shadow_groups":[],"group_modes":{},"tuning":{},
           "vision_mode":"auto","drawing_token":"","drawing_enabled":False,
           "lan":False,"passphrase":"","finished":False,"paused":False,
           "persona":PERSONA_PRESETS["sunny_otter"],
           "rules":{"ambiguous_wake_words":[],"rival_speaker_keywords":[],"bot_ids":[],
                    "debounce_ms":600,"group_gap":30,"burst_limit":3,"rest_seconds":180,"ambient":True}}
SECRET = {"drawing_token","chat_key","media_key","bot_token","passphrase"}
class Blob(ctypes.Structure):
    _fields_=[("size",wintypes.DWORD),("data",ctypes.POINTER(ctypes.c_ubyte))]

def protect(data, decrypt=False):
    buffer=ctypes.create_string_buffer(data)
    src=Blob(len(data),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_ubyte)))
    dst=Blob()
    api=ctypes.WinDLL("crypt32",use_last_error=True)
    function=api.CryptUnprotectData if decrypt else api.CryptProtectData
    function.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.POINTER(Blob),ctypes.c_void_p,
                       ctypes.c_void_p,wintypes.DWORD,ctypes.POINTER(Blob)]
    if not function(ctypes.byref(src),None,None,None,None,1,ctypes.byref(dst)):
        raise OSError("当前 Windows 用户无法读写凭据")
    free=ctypes.windll.kernel32.LocalFree
    free.argtypes=[ctypes.c_void_p]
    free.restype=ctypes.c_void_p
    try:
        return ctypes.string_at(dst.data,dst.size)
    finally:
        free(dst.data)

def identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r"[1-9]\d{0,19}",value):
        raise ValueError("账号或群号格式错误")
    return value

def url(value, schemes):
    try:
        u=urlsplit(value)
        if u.scheme not in schemes or not u.hostname or u.username or u.password or u.query or u.fragment:
            raise ValueError()
        _=u.port
    except (TypeError,ValueError):
        raise ValueError("服务地址格式错误") from None
    return value.rstrip("/")

def check(c):
    if not isinstance(c["media_dir"],str):raise ValueError("媒体缓存目录无效")
    if c["media_dir"]:
        path=Path(c["media_dir"])
        if not path.is_absolute() or path.drive.startswith("\\\\") or path.parent==path or not path.is_dir():
            raise ValueError("请选择本机存在的媒体缓存子目录")
    if c["owner"]: identifier(c["owner"])
    if not isinstance(c["groups"],list): raise ValueError("群列表无效")
    c["groups"]=list(dict.fromkeys(identifier(i) for i in c["groups"]))
    for name in ("friends", "shadow_groups"):
        if not isinstance(c[name], list):
            raise ValueError("白名单须为账号列表")
        c[name] = list(dict.fromkeys(identifier(v) for v in c[name]))
    if not isinstance(c["group_modes"], dict) or any(identifier(k) != k or v not in ("paused", "mention_only", "active") for k, v in c["group_modes"].items()):
        raise ValueError("群模式无效")
    if c["vision_mode"] not in ("auto", "native", "relay"):
        raise ValueError("视觉模式无效")
    if not isinstance(c["tuning"], dict):
        raise ValueError("调参格式无效")
    from .policy import coerce_field
    c["tuning"] = {k: coerce_field(k, v) for k, v in c["tuning"].items()}
    for k in ("drawing_token","chat_key","media_key","bot_token","passphrase","chat_model"):
        if not isinstance(c[k],str) or len(c[k])>4096: raise ValueError("连接字段无效")
    if c["provider"] not in PROVIDERS or not c["chat_model"].strip(): raise ValueError("模型无效")
    for k,schemas in [("http_url",("http","https")),("ws_url",("ws","wss")),("base_url",("http","https"))]:
        c[k]=url(c[k],schemas)
    for k in ("lan","paused","finished","drawing_enabled"):
        if type(c[k]) is not bool: raise ValueError("开关无效")
    from .console_auth import normalized
    if c["lan"] and len(normalized(c["passphrase"]))<8:raise ValueError("局域网暗号至少八位")
    if c["finished"] and not (c["owner"] and (c["chat_key"] or c["provider"]=="Ollama")):
        raise ValueError("请先绑定主人并配置聊天渠道")
    c["persona"]=validate(c["persona"])
    rules=c["rules"]
    if set(rules)!=set(DEFAULT["rules"]): raise ValueError("规则项无效")
    for k,limit in [("debounce_ms",5000),("group_gap",3600),("burst_limit",50),("rest_seconds",86400)]:
        if type(rules[k]) is not int or not (int(k=="burst_limit")<=rules[k]<=limit):raise ValueError("规则数值越界")
    if type(rules["ambient"]) is not bool: raise ValueError("群接话开关无效")
    for k in ("ambiguous_wake_words","rival_speaker_keywords","bot_ids"):
        if not isinstance(rules[k],list) or len(rules[k])>100 or any(not isinstance(v,str) or not 0<len(v)<=80 for v in rules[k]):raise ValueError("规则列表无效")
    return c

class Settings:
    def __init__(self,folder):
        self.folder=Path(folder)
        self.folder.mkdir(parents=True,exist_ok=True)
        self.path=self.folder/"credentials.dat"
        self.value=deepcopy(DEFAULT)
        if self.path.exists():self.value=self.candidate(json.loads(protect(self.path.read_bytes(),True)))

    def candidate(self,patch):
        if not isinstance(patch,dict) or set(patch)-set(DEFAULT):raise ValueError("未知配置")
        c=deepcopy(self.value)
        for k,v in patch.items():
            if k in ("rules","tuning"):
                if not isinstance(v, dict): raise ValueError("策略无效")
                c[k].update(v)
            else:c[k]=v
        return check(c)

    def save(self,patch):
        self.replace(self.candidate(patch))

    def replace(self,c):
        """Persist an already validated complete profile atomically."""
        blob=protect(json.dumps(c,ensure_ascii=False).encode())
        with tempfile.NamedTemporaryFile(dir=self.folder,delete=False) as f:
            tmp=Path(f.name)
            try:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            except BaseException:
                f.close()
                tmp.unlink(missing_ok=True)
                raise
        try: os.replace(tmp,self.path)
        finally: tmp.unlink(missing_ok=True)
        self.value=c

    def public(self):
        return {**{k:v for k,v in self.value.items() if k not in SECRET},
                "configured":{k:bool(self.value[k]) for k in SECRET}}

DEEPSEEK_MODELS = ("deepseek-chat", "deepseek-reasoner")
BALANCE_URL = "https://api.deepseek.com/user/balance"
VISION_URL = "https://api.siliconflow.cn/v1/chat/completions"
VISION_MODEL = "Qwen/Qwen3-VL-8B-Instruct"
ASR_URL = "https://api.siliconflow.cn/v1/audio/transcriptions"
ASR_MODEL = "FunAudioLLM/SenseVoiceSmall"


@dataclass(frozen=True)
class Config:
    """Immutable endpoint/credential pair pinned for a model turn and its tool continuations."""
    chat_key: str = field(repr=False)
    vector_key: str = field(default="", repr=False)
    chat_model: str = "deepseek-chat"
    chat_url: str = "https://api.deepseek.com/v1/chat/completions"
    vector_model: str = "BAAI/bge-m3"
    vector_url: str = "https://api.siliconflow.cn/v1/embeddings"
    provider: str = "deepseek"
    vision_mode: str = "auto"

    @property
    def official_deepseek(self):
        endpoint = urlsplit(self.chat_url)
        return endpoint.scheme == "https" and endpoint.netloc.lower() == "api.deepseek.com"

    @property
    def deepseek_key(self):
        return self.chat_key if self.official_deepseek else ""

    @property
    def native_vision(self):
        if self.vision_mode != "auto":
            return self.vision_mode == "native"
        return bool(re.search(r"gemini|vision|(?:^|[-_/])vl(?:[-_/:]|$)|gpt-(?:4o|4\.1|5)|pixtral|llava", self.chat_model, re.I))

    @classmethod
    def from_desktop(cls, value):
        return cls(value["chat_key"], value["media_key"], value["chat_model"],
                   value["base_url"].rstrip("/") + "/chat/completions",
                   provider=value["provider"].lower(), vision_mode=value.get("vision_mode", "auto"))

    def select(self, name):
        if not isinstance(name, str) or not name.strip() or len(name) > 256 or any(ch.isspace() for ch in name):
            raise ValueError("模型名称无效")
        return replace(self, chat_model=name)

import re
import asyncio
import base64
from collections import defaultdict
from dataclasses import dataclass, replace
import json
import logging
from pathlib import Path
from time import time, perf_counter
from urllib.parse import urlsplit
from ipaddress import ip_address
from .telemetry import NeuralBus, emit, media_event, elapsed

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .drawing import Drawings
from .usage import today_usage
from .group_shadow import GroupShadow
from .group_chat import GroupChat
from .heart import HeartScheduler
from .persona import PERSONA_PRESETS, load_saved_persona, profile_from_card, persona_snapshot, validate_persona_patch
from .policy import POLICY_DEFAULTS, load_saved_policy, policy_snapshot, validate_policy_patch
from .media import Media, IMAGE_FOLLOWUP, DEFAULT_ROOTS, MAX_BYTES
from .mind import InboundDebouncer, Mind
from .reminders import Reminders
from .skills import drawing_requested, Skills, SkillTurn

log = logging.getLogger(__name__)

ADMIN_COMMANDS = ("/console","/help","/帮助","/?","/status","/reset","/画图","/model","/group","/群","/bot","/friend","/好友","/memory","/记忆")
HELP_TEXT = (
    "{bot}的主人指令：\n"
    "/help — 显示这份指令说明（也可用 /帮助）\n"
    "/status — 查看当前模型、记忆、提醒与白名单状态\n"
    "/memory — 查看当前记住的长期偏好与事实\n"
    "/memory add <内容> — 手动添加一条长期记忆\n"
    "/memory del <编号> — 删除指定编号的记忆\n"
    "/friend — 查看允许私聊的好友白名单（也可用 /好友）\n"
    "/friend add <QQ号> — 允许该好友私聊（独立记忆抽屉，免重启生效）\n"
    "/friend del <QQ号> — 移出私聊白名单（立即静默，历史记忆可在控制台管理）\n"
    "/group — 查看白名单群号与当前回复模式（/group notes 查看群印象薄）\n"
    "/group add <群号> — 开启新群白名单（免重启秒生效）\n"
    "/group pause <群号> — 暂停该群一切回复（保留群卡片与记忆）\n"
    "/group at <群号> — 仅在被 @/引用/点名时回复（关闭自主接话）\n"
    "/group resume <群号> — 恢复该群正常活跃回复\n"
    "/group del <群号> — 从白名单列表移除（群印象仍保留在库内）\n"
    "/bot — 查看群内已屏蔽的机器人QQ\n"
    "/bot add <QQ号> — 屏蔽群内某机器人账号防互聊\n"
    "/bot del <QQ号> — 取消屏蔽该账号\n"
    "/console — 查看桌面控制台入口说明\n"
    "/model [模型名] — 切换当前 OpenAI 兼容渠道的模型\n"
    "/reset — 私聊翻到新的一页（保留长期记忆）\n"
    "/画图 <描述> — 使用已配置的绘图渠道生成插画"
)


class Rejected(RuntimeError):
    pass


class OneBot:
    def __init__(self, url, ws, token="", delay_ms=600, *, allowed=None, ready_file=None):
        self.headers = {"Authorization":"Bearer "+token} if token else {}
        self.http = httpx.AsyncClient(base_url=url,headers=self.headers,timeout=12,trust_env=False)
        self.ws, self.delay = ws, delay_ms/1000
        self.self_id = None
        self.online = False
        self.allowed = allowed or (lambda key: False)
        self.ready_file = Path(ready_file) if ready_file else None

    def guard(self,key):
        if not self.allowed(key):
            raise Rejected("未授权的出站目的地")

    async def api(self, action, data):
        if action in ("send_msg","send_poke"):
            group = data.get("group_id")
            kind = "group" if group is not None else "private"
            if action=="send_msg" and (data.get("message_type")!=kind or group is not None and "user_id" in data):
                raise Rejected("出站目的地不一致")
            self.guard(kind+":"+str(group if group is not None else data.get("user_id","")))
            if action=="send_poke" and group is None:
                self.guard("private:"+str(data.get("user_id","")))
        elif action=="get_group_member_info":
            self.guard("group:"+str(data.get("group_id","")))
        elif action not in ("get_login_info","get_group_list","get_status","get_image","get_msg","get_record"):
            raise Rejected("未授权的 OneBot 操作")
        resp = await self.http.post("/"+action,json=data)
        resp.raise_for_status()
        obj = resp.json()
        if obj.get("status")=="failed" or obj.get("retcode") not in (0,None):
            raise Rejected("OneBot 拒绝操作")
        if obj.get("status")!="ok" or obj.get("retcode")!=0:
            raise RuntimeError("回执不完整")
        return obj["data"] if obj.get("data") is not None else {}

    async def deliver(self,key,bubbles):
        self.guard(key)
        kind, target = key.split(":",1)
        params = {"message_type":kind, "user_id" if kind=="private" else "group_id":target}
        ids = []
        for i, segments in enumerate(bubbles):
            if i:
                await asyncio.sleep(self.delay)
            try:
                result = await self.api("send_msg",dict(params,message=segments))
                mid = result.get("message_id")
                if mid is None or str(mid) in ("","0"):
                    raise RuntimeError("回执缺少消息号")
            except Rejected:
                return ("partial" if ids else "failed"),ids,"failed"
            except (httpx.HTTPError, ValueError, RuntimeError,TypeError):
                return ("partial" if ids else "unknown"),ids,"unknown"
            ids.append(str(mid))
        return "sent",ids,"sent"

    async def send(self,key,bubbles):
        status,ids,_ = await self.deliver(key,bubbles)
        return status,ids

    async def events(self):
        retry = 1
        while True:
            try:
                login = await self.api("get_login_info", {})
                self.self_id = str(login["user_id"])
                await self.api("get_status", {})
                async with connect(self.ws, additional_headers=self.headers, proxy=None, max_size=2**20,
                                   open_timeout=10, close_timeout=2) as ws:
                    self.online = True
                    retry = 1
                    if self.ready_file:
                        self.ready_file.touch(mode=0o600)
                    async for raw in ws:
                        try:
                            event = json.loads(raw)
                        except (ValueError, UnicodeDecodeError):
                            continue
                        if isinstance(event, dict):
                            yield event
            except (httpx.HTTPError, OSError, TimeoutError, KeyError, ValueError, RuntimeError, WebSocketException):
                pass
            finally:
                self.online = False
                if self.ready_file:
                    self.ready_file.unlink(missing_ok=True)
            await asyncio.sleep(retry)
            retry = min(20, retry * 2)


def text_segment(text):
    return [{"type":"text","data":{"text":text}}]


@dataclass
class Incoming:
    qq: str | None
    actor: str
    text: str
    parts: list
    poke: bool
    mention: bool


class CompanionApp:
    @staticmethod
    def _desktop_cfg(value):
        rules=value.get("rules", {})
        host = urlsplit(value["http_url"]).hostname
        try:
            loopback = ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        media_dir = value.get("media_dir")
        cfg={
            "owner_qq": value.get("owner", ""), "http_url": value["http_url"], "ws_url": value["ws_url"],
            "group_whitelist": list(value.get("groups", [])), "private_whitelist": list(value.get("friends", [])),
            "shadow_groups": list(value.get("shadow_groups", [])), "bot_ignore_qq": list(rules.get("bot_ids", [])),
            "paused": value.get("paused", False), "ambient_enabled": rules.get("ambient", True),
            "ambient_rest_s": rules.get("rest_seconds", 600), "max_ambient_chain": rules.get("burst_limit", 4),
            "ambient_cooldown_s": rules.get("group_gap", 20), "drawing_enabled": value.get("drawing_enabled", False),
            "drawing_token": value.get("drawing_token",""),
            "cache_roots": {media_dir:media_dir} if loopback and media_dir else {},
            "group_modes": dict(value.get("group_modes", {})),
            **{k:v for k,v in rules.items() if k in POLICY_DEFAULTS},
            **{k:v for k,v in value.get("tuning", {}).items() if k in POLICY_DEFAULTS},
        }
        return cfg

    @classmethod
    def from_desktop(cls, value, store, providers, *, console_command=None, on_change=None, clock=time, observed=None):
        """Use the portable profile as the authority for endpoints, access lists, and persona."""
        cfg = cls._desktop_cfg(value)
        return cls(cfg, store, providers, value.get("bot_token", ""), clock, observed,
                   persona=profile_from_card(value["persona"]), console_command=console_command,
                   on_change=on_change, desktop=True)

    def apply_desktop(self, value):
        """Apply an already validated desktop profile to the live conversation and its schedulers."""
        cfg = self._desktop_cfg(value)
        if str(cfg["owner_qq"]) != self.owner:
            raise ValueError("更换主人须重新打开会话库")
        shadows = set(map(str, cfg["shadow_groups"]))
        active = [g for g in dict.fromkeys(map(str, cfg["group_whitelist"])) if g not in shadows]
        modes = {str(g):v for g,v in cfg["group_modes"].items() if str(g) in active}
        for gid in self.active_groups:
            if gid not in active or self.group_modes.get(gid) != modes.get(gid):
                self.groups.interrupt("group:"+gid, clear_candidate=True)
        self.active_groups = active
        self.group_modes = modes
        # set_paused owns cancellation and completion of all outstanding work.
        cfg.pop("paused")
        self.cfg.update({k:v for k,v in cfg.items() if k not in POLICY_DEFAULTS})
        self._apply_policy({**POLICY_DEFAULTS, **{k:v for k,v in cfg.items() if k in POLICY_DEFAULTS}})
        self.media.roots = cfg["cache_roots"]
        self.drawings.enabled = bool(cfg["drawing_enabled"])
        self.drawings.token = cfg["drawing_token"]
        self.persona = profile_from_card(value["persona"])
        self._sync_persona_refs()

    def __init__(self, cfg, store, providers, token="", clock=time, observed=None, *,
                 persona=None, console_command=None, on_change=None, desktop=False):
        self._on_change = on_change
        self._console_command = console_command
        self._closed = False
        self._runner = None
        self._cycle = None
        self._unpaused = asyncio.Event()
        if not cfg.get("paused"):
            self._unpaused.set()
        self.cfg, self.s, self.providers, self.clock = cfg, store, providers, clock
        self.owner = str(cfg["owner_qq"])
        store.owner_key = "private:" + self.owner if self.owner else ""
        saved = store.db.execute("SELECT value FROM settings WHERE name='chat_model'").fetchone()
        if saved and not desktop:
            try:
                providers.config=providers.config.select(saved[0])
            except ValueError:
                log.warning("已保存模型暂不可用，启用当前已配置渠道")
        saved_groups = store.db.execute("SELECT value FROM settings WHERE name='group_whitelist'").fetchone()
        if saved_groups and not desktop:
            self.active_groups = list(dict.fromkeys(map(str,json.loads(saved_groups[0]))))
        else:
            shadows = set(map(str,cfg.get("shadow_groups",[])))
            self.active_groups = [g for g in dict.fromkeys(map(str,cfg.get("group_whitelist",[]))) if g not in shadows]
        saved_modes = store.db.execute("SELECT value FROM settings WHERE name='group_modes'").fetchone()
        self.group_modes = ({str(k):v for k,v in json.loads(saved_modes[0]).items() if v in ("mention_only","paused")}
                            if saved_modes and not desktop else dict(cfg.get("group_modes",{})))
        saved_bots = store.db.execute("SELECT value FROM settings WHERE name='bot_ignore_qq'").fetchone()
        if saved_bots and not desktop:
            self.cfg["bot_ignore_qq"] = list(dict.fromkeys(map(str,json.loads(saved_bots[0]))))
        saved_friends = store.db.execute("SELECT value FROM settings WHERE name='private_whitelist'").fetchone()
        if saved_friends and not desktop:
            self.cfg["private_whitelist"] = [u for u in dict.fromkeys(map(str,json.loads(saved_friends[0]))) if u!=self.owner]
        saved_policy = load_saved_policy(store.db)
        if saved_policy:
            self.cfg.update({k:v for k,v in saved_policy.items() if not desktop or k not in cfg})
        self.persona = persona or load_saved_persona(store.db)
        self.s.bot_name = self.persona.bot_name
        self.s.owner_title = self.persona.owner_title
        self.bot = OneBot(cfg["http_url"],cfg["ws_url"],token,cfg.get("send_delay_ms",600),
                          allowed=self.allowed,ready_file=cfg.get("ready_file"))
        self.media = Media(self.bot,cfg.get("cache_roots",DEFAULT_ROOTS))
        self.mind = Mind(store,providers,clock,owner_profile_id="private:"+self.owner,persona=self.persona)
        self.reminders = Reminders(store,clock)
        self.drawings = Drawings(store,cfg.get("drawing_token",""),clock,enabled=bool(cfg.get("drawing_enabled",True)))
        self.skills = Skills(store,self.drawings,self.reminders,self.bot,clock,owner_id=self.owner)
        self.heart = HeartScheduler(store,providers,"private:"+self.owner,self.send,clock,cfg=self.cfg,persona=self.persona)
        self.shadow = GroupShadow(store,providers,clock)
        self.observed = observed
        self.locks = defaultdict(asyncio.Lock)
        self.tasks = set()
        self.bus = NeuralBus(store)
        self.mind.hippocampus.bus = self.bus
        self.heart.bus = self.bus

        self.inbound = InboundDebouncer(self.process_batch,cfg.get("debounce_ms",1800)/1000,combine=list,
                                        begin=lambda key:self.bus.start(key,"private",self.clock()))
        self.groups = GroupChat(self)

    def select_model(self,name):
        config=self.providers.config.select(name)
        self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('chat_model',?)",(config.chat_model,))
        self.providers.config=config
        self.providers.ordinary_effort="low"
        if self._on_change:
            self._on_change({"chat_model": config.chat_model})
        return config.chat_model

    def update_policy(self, patch):
        merged = validate_policy_patch(self.cfg, patch)
        with self.s.transaction():
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('policy_limits',?)",
                              (json.dumps(merged, ensure_ascii=False),))
        self._apply_policy(merged)
        return policy_snapshot(self)

    def _apply_policy(self, merged):
        self.cfg.update(merged)
        win = merged["debounce_ms"] / 1000
        self.inbound.window = win
        self.groups.direct.window = win
        if merged["max_ambient_chain"] <= 0 or merged["ambient_rest_s"] <= 0:
            self.groups.ambient_rest_until.clear()
            self.groups.ambient_chain.clear()
        if merged["max_peer_streak"] <= 0 or merged["peer_cooldown_s"] <= 0:
            self.groups.actor_mute_until.clear()
            self.groups.peer_reply_times.clear()
        if not merged["skip_group_links"] or merged["link_caption_skip_s"] <= 0:
            self.groups.link_actor_until.clear()

    def reset_policy(self):
        defaults = {k: (list(v) if isinstance(v, list) else v) for k, v in POLICY_DEFAULTS.items()}
        return self.update_policy(defaults)

    def _sync_persona_refs(self):
        self.s.bot_name = self.persona.bot_name
        self.s.owner_title = self.persona.owner_title
        self.mind.set_persona(self.persona)
        self.heart.persona = self.persona

    def update_persona(self, patch, *, sync_wake=False):
        profile = validate_persona_patch(self.persona, patch)
        with self.s.transaction():
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('persona_profile',?)",
                              (json.dumps(profile.to_dict(), ensure_ascii=False),))
        self.persona = profile
        self._sync_persona_refs()
        if sync_wake:
            self.update_policy({"wake_words": profile.suggested_wake_words()})
        return persona_snapshot(self.persona)

    def apply_persona_preset(self, preset_id, *, sync_wake=True):
        if preset_id not in PERSONA_PRESETS:
            raise ValueError("未知的人设预设模板")
        return self.update_persona(profile_from_card(PERSONA_PRESETS[preset_id]).to_dict(), sync_wake=sync_wake)

    async def _manage_memory(self, key, text):
        t = self.persona.owner_title or "主人"
        rest = re.sub(r"^(?:/memory|/记忆)\s*", "", text, count=1).strip()
        if not rest or rest.lower() in ("list","ls","列表"):
            rows = list(reversed(self.s.active(key)))[:20]
            if not rows:
                return f"目前还没有记下长期记忆哟，{t}~ 可以多跟我聊聊，或发 /memory add <内容> 手动记一条！"
            labels = {"preference":"偏好","fact":"事实","episode":"经历","contrast_case":"细节"}
            lines = [f"#{r['id']} [{labels.get(r['kind'],r['kind'])}] {r['content']}" for r in rows]
            return f"当前生效记忆（共 {len(self.s.active(key))} 条，显示最新 {len(lines)} 条）：\n" + "\n".join(lines) + "\n（发 /memory del <编号> 可擦除任意一条）"
        parts = rest.split(maxsplit=1)
        action = parts[0].lower()
        arg = parts[1].strip() if len(parts)==2 else ""
        if action in ("del","rm","remove","删除","擦除","忘掉"):
            m = re.fullmatch(r"#?(\d+)", arg)
            if not m:
                return "用法：/memory del <编号>，例如 /memory del 1（先发 /memory 查看编号）。"
            mid = int(m.group(1))
            if self.s.retract_memory(key, mid):
                return f"已经把 #{mid} 号记忆从脑瓜里擦掉啦，{t}~"
            return f"没找到生效中的 #{mid} 号记忆哟，发 /memory 可以查看当前编号。"
        if action in ("add","记住","添加") and len(arg)>=2:
            note = arg[:200]
            kind = "preference" if re.search(r"喜欢|爱吃|偏好|习惯|讨厌|不吃|不喝|过敏|最爱", note) else "fact"
            vector = None
            if hasattr(self.providers, "embed"):
                try:
                    res = await self.providers.embed([note], timeout=2.5)
                    vector = res[0] if res else None
                except Exception:
                    vector = None
            now = self.clock()
            with self.s.transaction():
                src = self.s.outgoing(key, "[主人手动登记记忆]", now)
                self.s.db.execute("UPDATE messages SET delivery_status='sent',cold_status='manual',epoch=0 WHERE id=?", (src,))
                mem_id = self.s.add_memory(key, src, kind, note[:24], note, vector, now)
            return f"记牢啦{t}！(˶ᵔ ᵕ ᵔ˶) 已存入长期记忆 #{mem_id}：{note}"
        return "用法：/memory 查看列表，/memory add <内容> 手动添加，/memory del <编号> 删除。"

    def _manage_groups(self, text):
        parts = text.split()
        if len(parts)>=2 and parts[1].lower() in ("notes","印象","印象薄"):
            targets = [parts[2]] if len(parts)==3 else list(self.active_groups)
            if not targets:
                return "当前还没有开启的白名单群哟。"
            blocks = []
            for g in targets:
                items = self.s.group_impressions("group:"+str(g), limit=16)
                if items:
                    blocks.append(f"群 {g} 公开印象（{len(items)} 条）：\n" + "\n".join(f"· {x['topic']}：{x['note']}" for x in items))
                else:
                    blocks.append(f"群 {g} 目前还没有攒下公开熟人印象（群里多聊几轮就会自动记下啦）。")
            return "\n\n".join(blocks)
        if len(parts)==1 or (len(parts)==2 and parts[1].lower() in ("list","ls","列表")):
            if not self.active_groups:
                return "当前白名单群为空，发 /group add <群号> 即可开启啦，主人~"
            labels = {"active":"正常活跃","mention_only":"仅@回复","paused":"已暂停回复"}
            lines = [f"· {g}（{labels.get(self.group_modes.get(g,'active'),'正常活跃')}）" for g in self.active_groups]
            return f"当前白名单群（共 {len(self.active_groups)} 个）：\n" + "\n".join(lines)
        action = parts[1].lower() if len(parts)>=2 else ""
        gid = parts[2].strip() if len(parts)==3 else ""
        if action in ("add","on","开启","添加") and re.fullmatch(r"\d{5,12}",gid):
            self.cfg["shadow_groups"] = [g for g in map(str,self.cfg.get("shadow_groups",[])) if g!=gid]
            already = gid in self.active_groups
            was_muted = gid in self.group_modes
            if not already:
                self.active_groups.append(gid)
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('group_whitelist',?)",
                              (json.dumps(self.active_groups,ensure_ascii=False),))
            if was_muted:
                self.set_group_mode(gid,"active")
                return f"已恢复群 {gid} 为正常活跃模式啦，主人~ (˶ᵔ ᵕ ᵔ˶)"
            if already:
                return f"群 {gid} 已经在白名单里啦，主人~"
            return f"已将群 {gid} 加入白名单啦，主人~ 现在拉我进去就能直接聊！(˶ᵔ ᵕ ᵔ˶)"
        if action in ("pause","mute","暂停","静音") and re.fullmatch(r"\d{5,12}",gid):
            if gid not in self.active_groups:
                return f"群 {gid} 不在白名单里哟，主人~"
            self.set_group_mode(gid,"paused")
            return f"已暂停群 {gid} 的一切回复（群卡片与历史印象完好保留，随时点恢复或发 /group resume {gid} 即可开启），主人~"
        if action in ("at","mention","仅@","点名") and re.fullmatch(r"\d{5,12}",gid):
            if gid not in self.active_groups:
                return f"群 {gid} 不在白名单里哟，主人~"
            self.set_group_mode(gid,"mention_only")
            return f"已将群 {gid} 切换为「仅 @/引用/点名时回复」（已关闭自主插嘴），主人~"
        if action in ("resume","active","恢复","正常") and re.fullmatch(r"\d{5,12}",gid):
            if gid not in self.active_groups:
                return f"群 {gid} 不在白名单里哟，主人~"
            self.set_group_mode(gid,"active")
            return f"群 {gid} 已恢复正常活跃回复啦，主人~ (˶ᵔ ᵕ ᵔ˶)"
        if action in ("del","rm","remove","off","关闭","删除","移除") and re.fullmatch(r"\d{5,12}",gid):
            if gid not in self.active_groups:
                return f"群 {gid} 本来就不在白名单里哟，主人~"
            self.active_groups = [g for g in self.active_groups if g!=gid]
            self.groups.interrupt("group:"+gid,clear_candidate=True)
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('group_whitelist',?)",
                              (json.dumps(self.active_groups,ensure_ascii=False),))
            if self.group_modes.pop(gid,None) is not None:
                self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('group_modes',?)",
                                  (json.dumps(self.group_modes,ensure_ascii=False),))
            return f"已将群 {gid} 移出白名单列表（历史群印象仍保留在库中），主人~"
        return "用法：/group 查看列表，/group add <群号> 开启，/group pause|at|resume <群号> 切换回复模式，/group del <群号> 移除。"

    def set_group_mode(self, gid, mode):
        gid = str(gid)
        if gid not in self.active_groups:
            raise KeyError("该群不在白名单中")
        if mode not in ("active","mention_only","paused"):
            raise ValueError("群模式无效")
        if mode=="active":
            self.group_modes.pop(gid,None)
        else:
            self.group_modes[gid] = mode
            self.groups.interrupt("group:"+gid,clear_candidate=True)
        self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('group_modes',?)",
                          (json.dumps(self.group_modes,ensure_ascii=False),))
        return mode

    def _manage_bots(self, text):
        parts = text.split()
        bots = list(dict.fromkeys(map(str,self.cfg.get("bot_ignore_qq",[]))))
        if len(parts)==1 or (len(parts)==2 and parts[1].lower() in ("list","ls","列表")):
            if not bots:
                return "当前没有屏蔽的群机器人QQ，发 /bot add <QQ号> 即可添加。"
            return f"已屏蔽的群机器人QQ（共 {len(bots)} 个）：\n" + "\n".join(bots)
        action = parts[1].lower() if len(parts)>=2 else ""
        qid = parts[2].strip() if len(parts)==3 else ""
        if action in ("add","添加","屏蔽") and re.fullmatch(r"\d{5,12}",qid):
            if qid==self.owner:
                return "不能把主人自己的QQ加进机器人屏蔽名单呀！(｡･ω･｡)"
            if qid not in bots:
                bots.append(qid)
            self.cfg["bot_ignore_qq"] = bots
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('bot_ignore_qq',?)",
                              (json.dumps(bots,ensure_ascii=False),))
            return f"已在群聊中屏蔽机器人账号 {qid} 啦，主人~"
        if action in ("del","rm","remove","取消","移除","删除") and re.fullmatch(r"\d{5,12}",qid):
            if qid not in bots:
                return f"账号 {qid} 不在屏蔽名单里哟。"
            bots = [b for b in bots if b!=qid]
            self.cfg["bot_ignore_qq"] = bots
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('bot_ignore_qq',?)",
                              (json.dumps(bots,ensure_ascii=False),))
            return f"已取消对账号 {qid} 的屏蔽啦，主人~"
        return "用法：/bot 查看列表，/bot add <QQ号> 屏蔽机器人，/bot del <QQ号> 取消屏蔽。"

    def _manage_friends(self, text):
        parts = text.split()
        friends = [u for u in dict.fromkeys(map(str,self.cfg.get("private_whitelist",[]))) if u!=self.owner]
        if len(parts)==1 or (len(parts)==2 and parts[1].lower() in ("list","ls","列表")):
            if not friends:
                return "当前私聊好友白名单为空（仅响应主人一人），发 /friend add <QQ号> 即可放行好友私聊~"
            lines = []
            for uid in friends:
                fkey = "private:"+uid
                mcount = len(self.s.active(fkey)) if self.s.conversation(fkey) else 0
                lines.append(f"· {uid}（独立记忆 {mcount} 条）")
            return f"当前私聊好友白名单（共 {len(friends)} 人）：\n" + "\n".join(lines)
        action = parts[1].lower() if len(parts)>=2 else ""
        qid = parts[2].strip() if len(parts)==3 else ""
        if action in ("add","on","添加","开启","放行") and re.fullmatch(r"\d{5,12}",qid):
            if qid==self.owner:
                return "主人本来就是最高权限主人呀，不用加进好友白名单啦~ (˶ᵔ ᵕ ᵔ˶)"
            already = qid in friends
            if not already:
                friends.append(qid)
            self.cfg["private_whitelist"] = friends
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('private_whitelist',?)",
                              (json.dumps(friends,ensure_ascii=False),))
            if already:
                return f"好友 {qid} 已经在私聊白名单里啦，主人~"
            return f"已将好友 {qid} 加入私聊白名单啦，主人~ 我会以普通朋友身份跟他聊，并把他的记忆单独存进独立小抽屉！"
        if action in ("del","rm","remove","off","移除","删除","关闭","取消") and re.fullmatch(r"\d{5,12}",qid):
            if qid not in friends:
                return f"账号 {qid} 不在私聊好友白名单里哟。"
            friends = [u for u in friends if u!=qid]
            self.cfg["private_whitelist"] = friends
            self.s.db.execute("INSERT OR REPLACE INTO settings VALUES('private_whitelist',?)",
                              (json.dumps(friends,ensure_ascii=False),))
            return f"已将 {qid} 移出私聊白名单，后续私聊已静默（历史记忆仍可在网页透视台查看或清理），主人~"
        return "用法：/friend 查看列表，/friend add <QQ号> 放行好友私聊，/friend del <QQ号> 移出白名单。"

    def allowed(self,key):
        if self._closed or self.cfg.get("paused"):
            return False
        kind, _, target = key.partition(":")
        if not target:
            return False
        if kind=="private":
            return target==self.owner or target in map(str,self.cfg.get("private_whitelist",[]))
        return (kind=="group" and target not in map(str,self.cfg.get("shadow_groups",[]))
                and target in self.active_groups and self.group_modes.get(target,"active")!="paused")

    async def send(self,key,bubbles):
        if not self.allowed(key):
            return "failed",[]
        return await self.bot.send(key,bubbles)

    async def handle(self,e):
        if self._closed or self.cfg.get("paused"):
            return
        actor = str(e.get("user_id",""))
        group = e.get("group_id")
        key = "group:"+str(group) if group is not None else "private:"+actor
        if group is not None and str(group) in map(str,self.cfg.get("shadow_groups",[])):
            if actor!=self.bot.self_id or e.get("notice_type")=="group_recall":
                self.shadow.observe(e,self.bot.self_id)
            return
        if not self.allowed(key):
            return
        if group is not None:
            await self.groups.handle(key,e)
            return
        if actor==self.bot.self_id:
            return
        notice = e.get("notice_type")
        if notice in ("friend_recall","group_recall"):
            self.media.forget(key,e.get("message_id"))
            self.s.recall_inbound(key,e.get("message_id"),self.clock())
            return
        poke = e.get("post_type")=="notice" and e.get("sub_type")=="poke" and str(e.get("target_id"))==self.bot.self_id
        if not poke and e.get("post_type")!="message":
            return
        if group is None and actor==self.owner:
            self.heart.last_arrival = self.clock()
        parts = e.get("message",[])
        if not isinstance(parts,list):
            return
        mention = any(p.get("type")=="at" and str(p["data"].get("qq"))==self.bot.self_id for p in parts)
        text = "".join(p["data"].get("text","") for p in parts if p.get("type")=="text").strip()
        if poke:
            t_lbl = self.persona.owner_title or "主人"
            text = f"[{t_lbl}戳了戳你]" if key=="private:"+self.owner else "[对方戳了戳你]"
        qq = e.get("message_id")
        packet = Incoming(str(qq) if qq is not None else None,actor,text,parts,poke,mention)
        cmd = text.split(maxsplit=1)[0] if text else ""
        if group is None and not poke and cmd not in ADMIN_COMMANDS:
            await self.inbound.submit(key,packet)
        else:
            await self.inbound.flush(key)
            await self.process_batch(key,[packet])

    async def process_batch(self,key,packets):
        async with self.locks[key]:
            if not self.allowed(key):
                return
            self.s.connect(key,key)
            pending = []
            seen = set()
            for packet in packets:
                if packet.qq is not None:
                    if packet.qq in seen or self.s.db.execute(
                            "SELECT 1 FROM inbound WHERE chat_key=? AND qq_message_id=?",(key,packet.qq)).fetchone():
                        continue
                    seen.add(packet.qq)
                pending.append(packet)
            used = slots = 0
            loaded = []
            has_direct = any(p.get("type") in ("image","mface") for packet in pending for p in packet.parts)
            for packet in pending:
                images,notes,cost,count = await self._pictures(key,packet.qq,packet.parts,packet.text,
                    MAX_BYTES-used,5-slots,slots,followup=not has_direct and not any(entry[2] for entry in loaded))
                v_lines,v_metas = await self.transcribe_parts(packet.parts)
                used += cost
                slots += count
                content = "\n".join(filter(None,[packet.text,*v_lines,*notes])) or ("[图片]" if images else "")
                if content:
                    loaded.append((packet,content,images,v_metas))
            live = []
            for packet,content,images,v_metas in loaded:
                if packet.qq is not None and self.s.recalled(key,packet.qq):
                    self.media.forget(key,packet.qq)
                else:
                    live.append((packet,content,images,v_metas))
            if not live:
                return
            first = live[0][0]
            owner = key=="private:"+self.owner
            drawing_on = bool(self.cfg.get("drawing_enabled",True))
            can_draw = drawing_on and owner and first.actor==self.owner
            text = "\n".join(content for _,content,_,_ in live)
            imgs = [pic for _,_,images,_ in live for pic in images]
            voices = [vm for _,_,_,v_metas in live for vm in v_metas]
            media_event(imgs, voices=voices)
            fragments = [(packet.qq,content) for packet,content,_,_ in live if packet.qq is not None]
            ctx = SkillTurn(key,first.actor,owner,can_draw,text,first.poke,persona_names=self.persona.self_names())
            ctx.current = lambda: self.allowed(key) and not any(self.s.recalled(key,qq) for qq,_ in fragments)
            if not ctx.current():
                return
            cmd = text.split(maxsplit=1)[0]
            draw_off_hit = owner and not drawing_on and (cmd=="/画图" or drawing_requested(text,self.persona.self_names()))
            if draw_off_hit or cmd in ADMIN_COMMANDS or ("重发" in text and "画" in text and can_draw):
                if not (owner or (can_draw and (cmd=="/画图" or "重发" in text))):
                    return
                t_lbl = self.persona.owner_title or "主人"
                b_lbl = self.persona.bot_name or "助手"
                if cmd in ("/help","/帮助","/?"):
                    body = HELP_TEXT.format(bot=b_lbl)
                elif cmd in ("/memory","/记忆"):
                    body = await self._manage_memory(key,text)
                elif cmd in ("/group","/群"):
                    body = self._manage_groups(text)
                elif cmd=="/bot":
                    body = self._manage_bots(text)
                elif cmd in ("/friend","/好友"):
                    body = self._manage_friends(text)
                elif cmd=="/console":
                    body = self._console_command(text) if self._console_command else "请在 Windows 托盘中选择「打开工作台」。"
                elif cmd=="/model":
                    parts = text.split()
                    try:
                        if len(parts)>1:
                            self.select_model(text.split(maxsplit=1)[1])
                        body = "当前模型 "+self.providers.config.chat_model
                    except ValueError as exc:
                        body = str(exc)
                elif cmd=="/reset":
                    self.s.new_epoch(key)
                    self.media.forget(key)
                    body = f"翻到新的一页啦，{t_lbl}~"
                elif cmd=="/status":
                    draw_state = "已开启" if drawing_on else "已关闭"
                    friends_n = len([u for u in dict.fromkeys(map(str,self.cfg.get("private_whitelist",[]))) if u!=self.owner])
                    used,rate=today_usage(self.s.db,self.clock())
                    body = (f"当前人设 {b_lbl}（称呼：{t_lbl}）\n聊天模型 {self.providers.config.chat_model}\n生效记忆 {len(self.s.active(key))} 条\n"
                            f"待触发提醒 {len(self.reminders.manage(key,'list'))} 条\n"
                            f"私聊好友 {friends_n} 人 · 白名单群 {len(self.active_groups)} 个 · 生图 {draw_state}\n今日 Token 消耗 {used:,}（缓存命中 {rate:.1%}）")
                elif draw_off_hit:
                    body = f"小画板已经先收起来关掉啦，{t_lbl}~ (｡･ω･｡)"
                else:
                    try:
                        await self.skills.execute(ctx,"draw_image",{"prompt":text.removeprefix("/画图").strip()})
                        body = "给你看看我的画呀~"
                    except Exception:
                        body = "唔，这次没取到画。"
                if self._on_change and cmd in ("/group","/群","/bot","/friend","/好友"):
                    if cmd in ("/group","/群"):
                        self._on_change({"groups":list(self.active_groups),"shadow_groups":list(self.cfg.get("shadow_groups",[])),
                                         "group_modes":dict(self.group_modes)})
                    elif cmd=="/bot":
                        self._on_change({"rules":{"bot_ids":list(self.cfg.get("bot_ignore_qq",[]))}})
                    else:
                        self._on_change({"friends":list(self.cfg.get("private_whitelist",[]))})
                parent = self.s.receive(key,"/console" if cmd=="/console" else text,self.clock(),
                    fragments=[(q,"/console") for q,_ in fragments] if cmd=="/console" else fragments)
                mid = self.s.draft(key,parent,body,"",self.clock())
                bubbles, turn = [body], None
            else:
                turn = await self.mind.reply(key,text,owner=owner,fragments=fragments,images=imgs,skills=self.skills,skill_turn=ctx)
                mid, bubbles = turn.message_id,turn.bubbles
            if not ctx.current():
                if ctx.job:
                    self.s.db.execute("UPDATE drawing_jobs SET status='cancelled',image=NULL WHERE id=? AND chat_key=?", (ctx.job,key))
                self.s.delivered(key, mid, "failed", self.clock())
                return
            outgoing = [text_segment(b) for b in bubbles]
            if ctx.job:
                data = self.drawings.ready(key,ctx.job)
                outgoing[-1].append({"type":"image","data":{"file":"base64://"+base64.b64encode(data).decode("ascii")}})
            sending = perf_counter()
            status, ids, terminal = await self.bot.deliver(key,outgoing)
            visible = "\n\n".join(bubbles[:len(ids)]) if status=="partial" else None
            if ctx.job:
                self.drawings.receipt(ctx.job,terminal if len(outgoing)-len(ids)<=1 else "failed")
            self.s.db.executemany("INSERT INTO delivery_receipts VALUES(?,?,?)",[(mid,i,v) for i,v in enumerate(ids)])
            if turn:
                emit("delivered", mid=mid, bubbles=bubbles, delivery_status=status, receipts=len(ids), ms=elapsed(sending))
                self.mind.acknowledge(key,turn,status,visible)
            else:
                self.s.delivered(key,mid,status,self.clock(),visible)
                self.s.db.execute("UPDATE messages SET cold_status='command' WHERE id=?",(mid,))
            if self.observed:
                self.observed.put_nowait(dict(mid=mid,model=turn.model if turn else "command",bubbles=bubbles,
                    status=status,images=len(imgs),animations=sum(p.is_animated for p in imgs),
                    tools=ctx.trace,job=ctx.job,receipts=len(ids)))

    async def transcribe_parts(self,parts,limit=3):
        records = [p.get("data") or {} for p in parts if p.get("type")=="record"]
        if not records:
            return [],[]
        lines,metas = [],[]
        for idx,rec in enumerate(records[:limit],1):
            try:
                raw,fname,mime = await self.media.load_audio(rec)
                if hasattr(self.providers,"transcribe"):
                    spoken,secs,ms = await self.providers.transcribe(raw,fname,mime)
                else:
                    spoken,secs,ms = "",None,0
                if spoken:
                    lines.append(f"[语音：{spoken}]")
                    metas.append(dict(text=spoken[:240],seconds=secs,ms=ms,bytes=len(raw),mime=mime))
                else:
                    lines.append("[语音（未听清具体话语）]")
                    metas.append(dict(text="",seconds=secs,ms=ms,bytes=len(raw),mime=mime))
            except Exception:
                lines.append(f"[第{idx}条语音未能解析]")
        return lines,metas

    async def pictures(self,key,mid,parts,text):
        images,notes,_,_ = await self._pictures(key,mid,parts,text,MAX_BYTES,5,0)
        return images,notes

    async def _pictures(self,key,mid,parts,text,budget,slots,offset,*,followup=True):
        inputs = [p["data"] for p in parts if p.get("type") in ("image","mface")]
        refs = [p["data"].get("id") for p in parts if p.get("type")=="reply"]
        if refs and key.startswith("group:") and not self.s.group_receipt(key,refs[0]):
            known = self.s.db.execute("SELECT 1 FROM group_window WHERE chat_key=? AND qq_message_id=? AND recalled=0",
                                      (key,str(refs[0]))).fetchone()
            if not known:
                refs=[]
        quoted, notes = [], []
        quoted_inputs = []
        if refs and not self.s.recalled(key,refs[0]):
            quoted = self.media.previous(key,refs[0])
            if not quoted:
                try:
                    msg = await self.bot.api("get_msg",{"message_id":refs[0]})
                    same = ("group:"+str(msg.get("group_id"))==key if msg.get("message_type")=="group" else
                            "private:"+str(msg.get("sender",{}).get("user_id"))==key)
                    if same:
                        quoted_inputs = [p["data"] for p in msg["message"] if p.get("type") in ("image","mface")]
                except (RuntimeError,httpx.HTTPError,ValueError,KeyError):
                    notes.append("[引用消息未能读取]")
        images,failed,used = await self.media.load(key,mid,inputs,budget,slots,offset)
        notes.extend(failed)
        images = list(images)
        count = min(len(inputs),slots)
        if quoted_inputs and not self.s.recalled(key,refs[0]):
            fresh,failed,cost = await self.media.load(key,refs[0],quoted_inputs,budget-used,slots-count,offset+count)
            notes.extend(failed)
            if self.s.recalled(key,refs[0]):
                self.media.forget(key,refs[0])
            else:
                images.extend(fresh)
            return images,notes,used+cost,min(slots,count+len(quoted_inputs))
        if refs and self.s.recalled(key,refs[0]):
            self.media.forget(key,refs[0])
            quoted = []
        if followup and not inputs and not refs and IMAGE_FOLLOWUP.search(text):
            quoted = self.media.previous(key)
        for picture in quoted:
            if count>=slots or used+len(picture.data)>budget:
                notes.append("[引用图片超出本轮读取上限]")
                break
            images.append(picture)
            used += len(picture.data)
            count += 1
        return images,notes,used,count

    def finished(self,task):
        self.tasks.discard(task)
        if not task.cancelled() and task.exception():
            log.warning("OneBot 事件处理失败 (%s)",type(task.exception()).__name__)

    async def run(self):
        if self._closed:
            return
        self._runner = asyncio.current_task()
        self.bus.background = True
        try:
            while not self._closed:
                await self._unpaused.wait()
                if self._closed:
                    break
                self._cycle = asyncio.create_task(self._run_cycle())
                try:
                    await asyncio.shield(self._cycle)
                except asyncio.CancelledError:
                    if self._runner.cancelling():
                        raise
                finally:
                    if not self._cycle.done():
                        self._cycle.cancel()
                        await asyncio.gather(self._cycle, return_exceptions=True)
                    self._cycle = None
        finally:
            await self._teardown()

    async def set_paused(self, paused):
        """Quiesce connections and schedulers in place; resume with their stored state."""
        self.cfg["paused"] = bool(paused)
        if paused:
            self._unpaused.clear()
            cycle = self._cycle
            if cycle and not cycle.done():
                cycle.cancel()
                await asyncio.gather(cycle, return_exceptions=True)
        else:
            self._unpaused.set()

    async def _run_cycle(self):
        self.groups.closed = False
        self.s.prune_group_history(self.clock())
        self.reminders.recover()
        self.heart.recover()
        self.shadow.recover()
        self.s.db.execute("UPDATE drawing_jobs SET status='delivery_unknown' WHERE status='ready'")
        self.s.db.execute("UPDATE drawing_jobs SET status='generation_failed' WHERE status='generating'")
        self._tickers = [asyncio.create_task(loop) for loop in (self.reminders.run(self.send),self.heart.run(),self.shadow.run())]
        try:
            async for e in self.bot.events():
                task = asyncio.create_task(self.handle(e))
                self.tasks.add(task)
                task.add_done_callback(self.finished)
        finally:
            await self._drain_jobs()

    async def close(self):
        task=self._runner
        if task and task is not asyncio.current_task() and not task.done():
            self._closed=True
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._teardown()

    async def _teardown(self):
        if getattr(self, "_torn_down", False):
            return
        self._torn_down = True
        self._closed = True
        await self._drain_jobs()
        await self.bot.http.aclose()

    async def _drain_jobs(self):
        jobs=set(getattr(self, "_tickers", [])) | self.tasks | set(self.groups.note_jobs.values())
        self.groups.close()
        self.groups.candidate_mid.clear()
        self.groups.candidate_media.clear()
        self.groups.candidate_voices.clear()
        for batcher in (self.inbound, self.groups.direct):
            for batch in batcher.pending.values():
                if batch.timer:
                    batch.timer.cancel()
                for future in batch.waiters:
                    future.cancel()
            batcher.pending.clear()
            jobs.update(batcher.running)
        jobs.update(self.shadow.jobs.values())
        jobs.update(self.mind.hippocampus.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs,return_exceptions=True)
        await self.bus.flush()

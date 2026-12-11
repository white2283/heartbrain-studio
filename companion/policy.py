"""Runtime-configurable rate limits, wake rules, quiet hours, and cooldown inspection."""
import json
import re
from .heart import midnight

DEFAULT_WAKE_WORDS = []

# (default, type_kind, min_val, max_val)
POLICY_SPEC = {
    # 1. 群旁听与连聊休息
    "max_ambient_chain": (4, "int", 0, 50),
    "ambient_rest_s": (600, "int", 0, 7200),
    "ambient_daily_limit": (100, "int", 0, 2000),
    "ambient_cooldown_s": (20, "int", 0, 600),
    "ambient_wait_ms": (3000, "int", 50, 30000),
    "group_notes_every": (24, "int", 0, 200),
    # 2. 单群友与防双 AI 熔断
    "max_peer_streak": (5, "int", 0, 50),
    "peer_window_s": (300, "int", 30, 3600),
    "peer_cooldown_s": (600, "int", 0, 7200),
    "direct_per_min_room": (8, "int", 1, 120),
    "direct_per_min_actor": (4, "int", 1, 60),
    # 3. 唤醒词与群过滤规则
    "wake_words": (DEFAULT_WAKE_WORDS, "words", 0, 24),
    "ambiguous_wake_words": ([], "words", 0, 24),
    "rival_speaker_keywords": ([], "words", 0, 24),
    "smart_rival_wake_guard": (True, "bool", None, None),
    "skip_group_links": (True, "bool", None, None),
    "link_caption_skip_s": (15, "int", 0, 120),
    "sticker_banter_s": (180, "int", 0, 1800),
    "yield_seconds": (180, "int", 0, 3600),
    # 4. 深夜免打扰与私聊主动关怀
    "quiet_hours_enabled": (True, "bool", None, None),
    "quiet_start": ("00:30", "hhmm", None, None),
    "quiet_end": ("08:00", "hhmm", None, None),
    "heart_daily_limit": (2, "int", 0, 10),
    "heart_cooldown_s": (14400, "int", 300, 86400),
    "heart_quiet_after_chat_s": (3600, "int", 60, 43200),
    "debounce_ms": (1800, "int", 5, 15000),
    # 5. 群聊情绪与小窗倾诉
    "group_vent_enabled": (True, "bool", None, None),
    "group_vent_daily_limit": (2, "int", 0, 10),
    "group_vent_cooldown_s": (7200, "int", 600, 86400),
    "vent_ignore_threshold": (2, "int", 1, 10),
    "ignore_msg_window": (8, "int", 3, 30),
}

POLICY_DEFAULTS = {
    k: (list(v[0]) if isinstance(v[0], list) else v[0])
    for k, v in POLICY_SPEC.items()
}

HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def parse_hhmm(value):
    m = HHMM_RE.fullmatch(str(value or "").strip())
    if not m:
        raise ValueError("时间格式须为 HH:MM（00:00–23:59）")
    return int(m.group(1)) * 60 + int(m.group(2))


def in_quiet_hours(cfg, now):
    if not cfg.get("quiet_hours_enabled", True):
        return False
    try:
        start_m = parse_hhmm(cfg.get("quiet_start", "00:30"))
        end_m = parse_hhmm(cfg.get("quiet_end", "08:00"))
    except ValueError:
        start_m, end_m = 30, 480
    if start_m == end_m:
        return False
    cur = int((now - midnight(now)) // 60) % 1440
    return (start_m <= cur < end_m) if start_m < end_m else (cur >= start_m or cur < end_m)


def coerce_field(key, raw):
    if key not in POLICY_SPEC:
        raise ValueError(f"未知的策略配置项：{key}")
    default, kind, lo, hi = POLICY_SPEC[key]
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)) and raw in (0, 1):
            return bool(raw)
        if isinstance(raw, str) and raw.strip().lower() in ("true", "false", "1", "0"):
            return raw.strip().lower() in ("true", "1")
        raise ValueError(f"{key} 须为布尔开关")
    if kind == "int":
        if isinstance(raw, bool) or raw is None or str(raw).strip() == "":
            raise ValueError(f"{key} 须为整数")
        value = float(str(raw).strip())
        if not value.is_integer():
            raise ValueError(f"{key} 须为整数")
        val = int(value)
        if not (lo <= val <= hi):
            raise ValueError(f"{key} 超出允许范围（{lo}～{hi}）")
        return val
    if kind == "hhmm":
        s = str(raw or "").strip()
        parse_hhmm(s)
        return s
    if kind == "words":
        if isinstance(raw, str):
            parts = re.split(r"[,，、;；\n\r]+", raw)
        elif isinstance(raw, list):
            parts = [str(x) for x in raw]
        else:
            raise ValueError("唤醒词须为文本或列表")
        cleaned = []
        for item in parts:
            w = item.strip()
            if not w:
                continue
            if len(w) > 20 or any(ch in w for ch in "\t\0"):
                raise ValueError("单个唤醒词长度须在 1～20 字以内")
            if w not in cleaned:
                cleaned.append(w)
        if len(cleaned) > hi:
            raise ValueError(f"唤醒词最多配置 {hi} 个")
        return cleaned
    return default


def current_policy(cfg):
    out = {}
    for k, (default, _, _, _) in POLICY_SPEC.items():
        if k in cfg:
            try:
                out[k] = coerce_field(k, cfg[k])
                continue
            except (ValueError, TypeError):
                pass
        out[k] = list(default) if isinstance(default, list) else default
    return out


def validate_policy_patch(cfg, patch):
    if not isinstance(patch, dict) or not patch:
        raise ValueError("未提供有效的配置参数")
    merged = current_policy(cfg)
    for k, v in patch.items():
        merged[k] = coerce_field(k, v)
    return merged


def load_saved_policy(db):
    row = db.execute("SELECT value FROM settings WHERE name='policy_limits'").fetchone()
    if not row:
        return {}
    try:
        raw = json.loads(row[0])
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    valid = {}
    for k, v in raw.items():
        if k in POLICY_SPEC:
            try:
                valid[k] = coerce_field(k, v)
            except (ValueError, TypeError):
                continue
    return valid


def policy_snapshot(app):
    now = app.clock()
    pol = current_policy(app.cfg)
    quiet_now = in_quiet_hours(app.cfg, now)
    group_states = []
    actor_states = []
    gchat = app.groups
    chain_cap = pol["max_ambient_chain"]
    streak_cap = pol["max_peer_streak"]
    peer_win = pol["peer_window_s"]

    all_keys = list(dict.fromkeys(
        ["group:" + gid for gid in app.active_groups]
        + list(gchat.ambient_rest_until.keys())
        + list(gchat.yield_until.keys())
        + list(gchat.actor_mute_until.keys())
    ))
    for key in all_keys:
        if not key.startswith("group:"):
            continue
        gid = key.split(":", 1)[1]
        amb_rem = max(0, round(gchat.ambient_rest_until.get(key, 0) - now))
        yld_rem = max(0, round(gchat.yield_until.get(key, 0) - now))
        chain = gchat.ambient_chain.get(key, 0) if now - gchat.last_ambient_at.get(key, 0) < 300 else 0
        today_amb = gchat.count(key, "chime", midnight(now) - 0.001)
        mode = app.group_modes.get(gid, "active")
        if gid in app.active_groups or amb_rem > 0 or yld_rem > 0:
            group_states.append(dict(
                id=gid,
                mode=mode,
                chain=chain,
                chain_max=chain_cap,
                ambient_rest_s=amb_rem,
                yield_s=yld_rem,
                today_ambient=today_amb,
                daily_limit=pol["ambient_daily_limit"],
            ))
        mutes = gchat.actor_mute_until.get(key, {})
        peers = gchat.peer_reply_times.get(key, {})
        seen_actors = list(dict.fromkeys(list(mutes.keys()) + list(peers.keys())))
        for actor in seen_actors:
            mute_rem = max(0, round(mutes.get(actor, 0) - now))
            recent = len([t for t in peers.get(actor, []) if now - t < peer_win])
            if mute_rem <= 0 and recent <= 0:
                continue
            speaker = gchat.member_names.get((key, actor), "")
            if not speaker:
                prev = app.s.db.execute(
                    "SELECT speaker FROM group_window WHERE chat_key=? AND actor_id=? AND speaker!='' ORDER BY mid DESC LIMIT 1",
                    (key, actor),
                ).fetchone()
                speaker = prev[0] if prev else ""
            actor_states.append(dict(
                group_id=gid,
                actor_id=actor,
                speaker=speaker or "群友",
                mute_remaining_s=mute_rem,
                recent_replies=recent,
                streak_max=streak_cap,
            ))

    p = getattr(app, "persona", None)
    return dict(
        values=pol,
        defaults=POLICY_DEFAULTS,
        quiet_active=quiet_now,
        cooldowns=dict(groups=group_states, actors=actor_states),
        persona_meta=dict(bot_name=p.bot_name, group_nickname=p.group_nickname, owner_title=p.owner_title) if p else None,
    )

"""Read models for the dashboard. Timestamps are grouped by Beijing calendar day."""
from collections import Counter
from datetime import datetime,timedelta
import json
import math
from pathlib import Path
import re

from .config import Config
from .heart import midnight
from .reminders import CST
from .usage import overview
from urllib.parse import urlsplit


def persona_meta(app):
    p=app.persona
    return dict(bot_name=p.bot_name,group_nickname=p.group_nickname,owner_title=p.owner_title)


def rooms(app):
    now=app.clock()
    result=[]
    for gid in app.active_groups:
        key="group:"+gid
        mode=app.group_modes.get(gid,"active")
        count=app.groups.count(key,"chime",midnight(now)-.001)
        window=app.groups.count(key,"chime",now-600)
        direct=app.groups.count(key,"direct",midnight(now)-.001)
        inbound=app.s.db.execute("""SELECT count(*) FROM messages WHERE chat_key=? AND role='user'
                                AND created>=?""",(key,midnight(now))).fetchone()[0]
        rest=max(app.groups.yield_until.get(key,0),app.groups.ambient_rest_until.get(key,0))
        chain=app.groups.ambient_chain.get(key,0) if now-app.groups.last_ambient_at.get(key,0)<300 else 0
        chain_max=app.cfg.get("max_ambient_chain",4)
        result.append(dict(id=gid,mode=mode,today=count,direct=direct,inbound=inbound,last10=window,chain=chain,
                           chain_max=chain_max,
                           remaining=0 if (rest>now or mode!="active") else (max(0,chain_max-chain) if chain_max>0 else 0),
                           rest_seconds=max(0,round(rest-now))))
    return result


def analytics(app,days,engine):
    if days not in (7,14,30):
        raise ValueError("统计周期支持 7、14 或 30 天")
    db=app.s.db
    now=app.clock()
    day=datetime.fromtimestamp(now,CST).date()
    first=day-timedelta(days=days-1)
    since=midnight(now)-(days-1)*86400
    key="private:"+app.owner
    daily={(first+timedelta(days=i)).isoformat():dict(private=0,direct=0,ambient=0,skipped=0) for i in range(days)}
    hour=[0]*24
    for d,track,n in db.execute("""SELECT date(created,'unixepoch','+8 hours'),
          CASE WHEN chat_key LIKE 'private:%' THEN 'private' ELSE 'direct' END,count(*)
          FROM messages WHERE created BETWEEN ? AND ? AND role='assistant' AND delivery_status IN ('sent','partial')
          AND coalesce(cold_status,'') NOT IN ('command','proactive','manual','reminder')
          GROUP BY 1,2""",(since,now)):
        daily[d][track]=n
    for h,n in db.execute("""SELECT strftime('%H',created,'unixepoch','+8 hours'),count(*) FROM messages
          WHERE created BETWEEN ? AND ? AND role='user' GROUP BY 1""",(since,now)):
        hour[int(h)]=n
    for d,n in db.execute("""SELECT date(at,'unixepoch','+8 hours'),count(*) FROM group_activity
             WHERE kind='chime' AND at BETWEEN ? AND ? GROUP BY 1""",(since,now)):
        daily[d]["ambient"]=n
    caps=dict(vision=0,voice=0,web=0,memory=0,cold=0)
    hist=Counter()
    for d,metric,b,n in db.execute("SELECT * FROM trace_stats WHERE day BETWEEN ? AND ?",(first.isoformat(),day.isoformat())):
        if metric=="archived_in":
            hour[b]+=n
        elif metric=="archived_group_out":
            daily[d]["direct"]+=n
        elif metric=="archived_chime":
            daily[d]["ambient"]+=n
        elif metric=="ambient_skip":
            daily[d]["skipped"]+=n
        elif metric=="latency":
            hist[b]+=n
        elif metric in caps:
            caps[metric]+=n
    for row in daily.values():
        row["direct"]=max(0,row["direct"]-row["ambient"])
    total=sum(hist.values())
    def percentile(p):
        count=0
        for ms,n in sorted(hist.items()):
            count+=n
            if count>=math.ceil(total*p):
                return ms
    bins=[0]*4
    for ms,n in hist.items():
        bins[0 if ms<2000 else 1 if ms<3500 else 2 if ms<=5000 else 3]+=n
    psyche=app.s.psyche(key,now) if app.s.conversation(key) else {}
    rel=psyche.get("relationship",{})
    mood=psyche.get("mood",{})
    updated=db.execute("SELECT updated FROM psychology_state WHERE profile_id=?",(key,)).fetchone()
    trend=[]
    if psyche:
        rows=db.execute("""SELECT created,source,levels FROM (
            SELECT created, 'private' AS source, message_id AS seq, json_extract(payload,'$.levels') AS levels
            FROM episodes WHERE chat_key=? AND valid=1 AND created BETWEEN ? AND ?
            UNION ALL
            SELECT created, 'group' AS source, id AS seq, levels_json AS levels
            FROM group_affect_events WHERE created BETWEEN ? AND ?
        ) ORDER BY created DESC, source DESC, seq DESC LIMIT 240""",(key,since,now,since,now))
        trend=[dict(at=at,source=source,levels=json.loads(levels)) for at,source,levels in rows][::-1]
    groups=rooms(app)
    last=db.execute("""SELECT chat_key FROM group_activity ORDER BY at DESC,rowid DESC LIMIT 1""").fetchone()
    active=next((g for g in groups if last and "group:"+g["id"]==last[0]),groups[0] if groups else None)
    heart=db.execute("SELECT count(*) FROM proactive_runs WHERE chat_key=? AND status IN ('sent','partial') AND finished>=?",
                     (key,midnight(now))).fetchone()[0]
    return dict(days=days,updated=now,tokens=overview(db,now,days),engine=engine,gauges=dict(relationship=rel,
                vitality=round((mood["joy"]+mood["relief"]+1-mood["worry"])/3,4) if mood else None,
                group=active,quotas=dict(heart=heart,heart_max=app.cfg.get("heart_daily_limit",2),ambient=active["today"] if active else 0,
                                        ambient_max=app.cfg.get("ambient_daily_limit",100))),
                quiet=dict(enabled=bool(app.cfg.get("quiet_hours_enabled",True)),start=app.cfg.get("quiet_start","00:30"),end=app.cfg.get("quiet_end","08:00")),
                daily=[dict(day=d,**v) for d,v in daily.items()],hourly=hour,latency=dict(bins=bins,p50=percentile(.5),
                p90=percentile(.9),samples=total),capabilities=caps,psyche=mood,trend=trend,
                psyche_updated=updated[0] if updated else None,persona_meta=persona_meta(app))


def private_scopes(app):
    db=app.s.db
    owner_key="private:"+app.owner
    wl=[u for u in dict.fromkeys(map(str,app.cfg.get("private_whitelist",[]))) if u!=app.owner]
    wl_set=set(wl)
    extra=[r[0].split(":",1)[1] for r in db.execute(
        "SELECT chat_key FROM conversations WHERE chat_key LIKE 'private:%' AND chat_key!=? ORDER BY last_user_at DESC",(owner_key,))]
    uids=list(dict.fromkeys([app.owner,*wl,*extra]))
    items=[]
    for uid in uids:
        fkey="private:"+uid
        is_owner=(uid==app.owner)
        has_conv=bool(app.s.conversation(fkey))
        mcount=len(app.s.active(fkey)) if has_conv else 0
        msgs=db.execute("SELECT count(*) FROM messages WHERE chat_key=? AND role='user'",(fkey,)).fetchone()[0] if has_conv else 0
        if not is_owner and uid not in wl_set and mcount==0 and msgs==0:
            continue
        items.append(dict(key=fkey,id=uid,owner=is_owner,whitelisted=(is_owner or uid in wl_set),memories=mcount,messages=msgs))
    return items


def resolve_private_scope(app,raw_scope=None):
    owner_key="private:"+app.owner
    if not raw_scope:
        return owner_key
    raw=str(raw_scope).strip()
    if raw==owner_key:
        return owner_key
    if not raw.startswith("private:"):
        raise ValueError("仅支持私聊记忆抽屉")
    uid=raw.split(":",1)[1]
    wl_set={str(u) for u in app.cfg.get("private_whitelist",[])}
    if not re.fullmatch(r"[0-9]{5,12}",uid) and uid not in wl_set and not app.s.conversation(raw):
        raise ValueError("无效的私聊抽屉编号")
    if uid not in wl_set and not app.s.conversation(raw):
        raise ValueError("该账号不在私聊白名单且无历史抽屉")
    return raw


def library(app,scope=None):
    db=app.s.db
    key=resolve_private_scope(app,scope)
    is_owner=(key=="private:"+app.owner)
    now=app.clock()
    has_conv=bool(app.s.conversation(key))
    mems=[dict(id=r["id"],kind=r["kind"],topic=r["topic"],content=r["content"]) for r in reversed(app.s.active(key))] if has_conv else []
    profile=None
    if not is_owner:
        psy=app.s.psyche(key,now) if has_conv else {}
        work=app.s.working(key,now) if has_conv else {}
        recent=[dict(role=m["role"],text=m["content"][:220]) for m in (app.s.recent_transcript(key,limit=6) if has_conv else [])]
        uid=key.split(":",1)[1]
        profile=dict(id=uid,whitelisted=uid in {str(u) for u in app.cfg.get("private_whitelist",[])},
                     mood=psy.get("mood",{}),relationship=psy.get("relationship",{}),
                     working_topic=work,recent=recent)
    return dict(scope=key,is_owner=is_owner,scopes=private_scopes(app),profile=profile,memories=mems,
                persona_meta=persona_meta(app),
                inquiries=[dict(r) for r in db.execute("SELECT topic,question,query,source,evidence,findings,status FROM inquiries ORDER BY updated DESC")] if is_owner else [],
                notes=[dict(r) for r in db.execute("SELECT * FROM self_notes ORDER BY id DESC")] if is_owner else [])


def engine_state(settings, last_balance):
    c=settings.value
    official = (urlsplit(c["base_url"]).scheme == "https" and
                urlsplit(c["base_url"]).netloc.lower() == "api.deepseek.com")
    vision="native" if Config.from_desktop(c).native_vision else "relay" if c.get("media_key") else "text"
    return dict(provider=c["provider"],vision=vision,
                models=[c["chat_model"]],deepseek_configured=bool(official and c.get("chat_key")),
                balance=last_balance if official else None)


def trace_summaries(db):
    rows=db.execute("""SELECT t.id,t.uid,t.chat_key,t.started,t.track,t.outcome,t.elapsed_ms,t.events,
                              m.content AS bot_text,m.inner_sense AS bot_inner,p.content AS parent_text
                       FROM neural_traces t
                       LEFT JOIN messages m ON m.id=t.mid
                       LEFT JOIN messages p ON p.id=m.parent_id
                       ORDER BY t.id DESC LIMIT 240""").fetchall()
    out=[]
    for row in rows:
        try:
            evs=json.loads(row["events"] or "[]")
        except Exception:
            evs=[]
        by_stage={e.get("stage"):(e.get("data") or {}) for e in evs if isinstance(e,dict)}
        deb=by_stage.get("debounce",{})
        ms_ev=by_stage.get("media_storyboard",{})
        gate=by_stage.get("recall_and_gate",{})
        td=by_stage.get("thought_decoded",{})
        dv=by_stage.get("delivered",{})
        sk=by_stage.get("skipped",{})
        inp=""
        v_texts=[v.get("text","") for v in (ms_ev.get("voices") or []) if isinstance(v,dict) and v.get("text")]
        if gate.get("inbound_text"):
            inp=str(gate["inbound_text"])
        elif v_texts:
            inp="[语音："+" / ".join(v_texts)+"]"
        elif deb.get("fragments"):
            inp=" / ".join(str(x) for x in deb["fragments"] if x)
        elif td.get("user_prompt"):
            inp=str(td["user_prompt"]).removeprefix("【本次最新消息】\n").removeprefix("这轮直接找你的是：\n")
        elif gate.get("transcript_tail"):
            inp=str(gate["transcript_tail"][-1].get("text",""))
        elif row["parent_text"]:
            inp=str(row["parent_text"])
        elif gate.get("topic") or (gate.get("working_topic") or {}).get("topic"):
            inp=str(gate.get("topic") or gate["working_topic"].get("topic") or "")
        inner=str(td.get("inner_sense") or row["bot_inner"] or "").strip()
        if dv.get("bubbles"):
            rep=" ".join(str(b) for b in dv["bubbles"] if b)
        elif row["bot_text"]:
            rep=" ".join(str(row["bot_text"]).split())
        elif sk or row["outcome"]=="skipped":
            r_map={"ambient_rest":"连聊闭麦休息","yield_quiet":"礼貌退让安静","peer_cooldown":"单人连回冷却",
                   "link_shield":"网址/卡片屏蔽","quiet_hours":"免打扰安静窗","daily_quota":"日额度已满","mention_only":"仅@模式"}
            r_raw=str(sk.get("reason") or "skip")
            r_txt=r_map.get(r_raw,r_raw)+(f" · 剩 {sk['remaining_s']}s" if sk.get("remaining_s") else "")
            rep="静默 ("+r_txt+")"
        else:
            rep=""
        out.append(dict(
            id=row["id"],uid=row["uid"],chat_key=row["chat_key"],started=row["started"],
            track=row["track"],outcome=row["outcome"],elapsed_ms=row["elapsed_ms"],
            input_preview=" ".join(inp.split())[:110],
            inner_preview=" ".join(inner.split())[:90],
            reply_preview=" ".join(rep.split())[:110],
            model=str(td.get("model") or ""),
        ))
    return out


def controls(app,engine):
    db=app.s.db
    groups=rooms(app)
    for g in groups:
        g["notes"]=[dict(r) for r in db.execute("SELECT id,topic,note FROM group_notes WHERE chat_key=? ORDER BY updated DESC",("group:"+g["id"],))]
    files=sorted((app.s.folder / "backups").glob("*.zip"),reverse=True)
    friends=[s for s in private_scopes(app) if not s["owner"] and s["whitelisted"]]
    return dict(engine=engine,groups=groups,friends=friends,bots=app.cfg.get("bot_ignore_qq",[]),model=app.providers.config.chat_model,
                persona_meta=persona_meta(app),
                reminders=app.reminders.manage("private:"+app.owner,"list"),
                backups=[dict(name=f.name,size=f.stat().st_size,at=f.stat().st_mtime) for f in files if f.is_file() and f.suffix in (".db",".zip")])

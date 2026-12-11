"""Per-request accounting. Only dimensions and counts are retained in the long-term ledger."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime,timedelta
from functools import wraps
from .reminders import CST

scope=ContextVar("usage_scope",default=None)
pinned_config=ContextVar("turn_provider_config",default=None)
FIELDS=("prompt_tokens","cached_tokens","completion_tokens","reasoning_tokens","total_tokens")
MODULES={"private_chat":"private","hippocampus":"cold","group_direct":"direct","group_notes":"direct",
         "group_ambient":"ambient","proactive":"proactive","vision_relay":"media","embedding":"media","asr":"media",
         "connection_test":"other","chat":"private","consolidation":"cold","vision":"media"}


@contextmanager
def account(purpose,kind,uid=None):
    token=scope.set((purpose,kind,uid))
    try:
        yield
    finally:
        scope.reset(token)


def group_digest(fn):
    @wraps(fn)
    async def wrapped(*args,**kwargs):
        with account("group_notes","group"):
            return await fn(*args,**kwargs)
    return wrapped


def dimensions():
    from .telemetry import current
    if scope.get():
        return scope.get()
    t=current.get()
    if t:
        purpose={"private":"private_chat","direct":"group_direct","ambient":"group_ambient"}.get(t.track,"proactive")
        return purpose,"group" if t.track in ("direct","ambient") else "private",t.uid
    return "private_chat","private",None


def counts(data):
    u=data.get("usage") or {}
    prompt=int(u.get("prompt_tokens") or 0)
    completion=int(u.get("completion_tokens") or 0)
    cached=u.get("prompt_cache_hit_tokens")
    if cached is None:
        cached=(u.get("prompt_tokens_details") or {}).get("cached_tokens")
    return dict(prompt_tokens=prompt,cached_tokens=int(cached or 0),completion_tokens=completion,
                reasoning_tokens=int((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0),
                total_tokens=int(u.get("total_tokens") or prompt+completion))


def save(db,now,provider,requested,response,ms,override=None):
    purpose,kind,uid=dimensions()
    record=dict(created=now,provider=provider,model=response.get("model") or requested,requested_model=requested,
                purpose=override or purpose,chat_kind=kind,turn_uid=uid,elapsed_ms=ms,usage_reported=int(any(k in (response.get("usage") or {}) for k in ("prompt_tokens","completion_tokens","total_tokens"))),**counts(response))
    db.execute("""INSERT INTO token_usage(created,provider,model,requested_model,purpose,chat_kind,turn_uid,
               elapsed_ms,usage_reported,prompt_tokens,cached_tokens,completion_tokens,reasoning_tokens,total_tokens)
               VALUES(:created,:provider,:model,:requested_model,:purpose,:chat_kind,:turn_uid,:elapsed_ms,:usage_reported,
                      :prompt_tokens,:cached_tokens,:completion_tokens,:reasoning_tokens,:total_tokens)""",record)


def per_turn(db,uid):
    rows=[dict(row) for row in db.execute("""SELECT provider,model,requested_model,purpose,elapsed_ms,usage_reported,
          prompt_tokens,cached_tokens,completion_tokens,reasoning_tokens,total_tokens FROM token_usage
          WHERE turn_uid=? ORDER BY id""",(uid,))]
    return dict(calls=rows,**{k:sum(r[k] for r in rows) for k in FIELDS})


def today_usage(db,now):
    start=datetime.fromtimestamp(now,CST).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    row=db.execute("""SELECT sum(total_tokens),sum(cached_tokens),sum(prompt_tokens)
                   FROM token_usage WHERE created BETWEEN ? AND ?""",(start,now)).fetchone()
    return row[0] or 0,(row[1] or 0)/row[2] if row[2] else 0


def overview(db,now,days):
    today=datetime.fromtimestamp(now,CST).replace(hour=0,minute=0,second=0,microsecond=0)
    first=today-timedelta(days=days-1)
    daily={}
    for i in range(days):
        day=(first+timedelta(days=i)).date().isoformat()
        daily[day]=dict(day=day,billing=dict(uncached=0,cached=0,output=0),
                        modules=dict.fromkeys(MODULES.values(),0),total=0)
    groups={}
    sums=dict.fromkeys(FIELDS,0)
    unreported=0
    records=db.execute("""SELECT date(created,'unixepoch','+8 hours'),provider,model,requested_model,purpose,
        count(*),sum(prompt_tokens),sum(cached_tokens),sum(completion_tokens),sum(reasoning_tokens),sum(total_tokens),sum(1-usage_reported)
        FROM token_usage WHERE created BETWEEN ? AND ? GROUP BY 1,2,3,4,5""",(first.timestamp(),now))
    for day,provider,model,requested,purpose,n,p,c,out,reason,total,missing in records:
        unreported+=missing
        row=daily[day]
        row["billing"]["uncached"]+=max(0,p-c)
        row["billing"]["cached"]+=c
        row["billing"]["output"]+=out
        row["modules"][MODULES.get(purpose,"other")]+=total
        row["total"]+=total
        group=groups.setdefault((provider,model,requested,purpose),dict(provider=provider,model=model,requested_model=requested,
                                purpose=purpose,calls=0,total_tokens=0))
        group["calls"]+=n
        group["total_tokens"]+=total
        for k,v in zip(FIELDS,(p,c,out,reason,total)):
            sums[k]+=v
    return dict(**sums,unreported=unreported,today=daily[today.date().isoformat()]["total"],
                cache_rate=sums["cached_tokens"]/sums["prompt_tokens"] if sums["prompt_tokens"] else None,
                daily=list(daily.values()),breakdown=sorted(groups.values(),key=lambda g:-g["total_tokens"]))

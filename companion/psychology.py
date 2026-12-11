"""评价、事件强度和慢变量各有时间尺度。所有时间都取自账本。"""
import math
from dataclasses import asdict

from .models import Appraisal


HALF_HOURS = dict(joy=3, warmth=12, curiosity=4, worry=6, irritation=3,
                  hurt=8, guilt=6, embarrassment=2.5, relief=4, disengagement=5)
BASE = dict(closeness=.55, trust=.65, felt_understood=.55, psychological_safety=.65,
            repair_debt=0., boundary_tension=0.)


def clip(x, low=0., high=1.):
    return min(high, max(low, x))


def relief(a: Appraisal, prior_worry):
    if prior_worry < .15 or a.valence <= 0 or a.goal_alignment <= 0:
        return 0.
    return clip((.4 + .8 * clip(prior_worry)) * a.goal_alignment * a.valence * (1 - .35 * a.urgency))


def emotions(a: Appraisal, *, confirmed_misread=False, prior_worry=0.0):
    pos, neg = max(0., a.valence), max(0., -a.valence)
    friendly, hostile = max(0., a.relationship_fit), max(0., -a.relationship_fit)
    mismatch = max(0., -a.goal_alignment, -a.value_fit)
    own = a.responsibility == "self" or confirmed_misread
    if confirmed_misread:
        # 修复进展顺利与上一句确实说错可以同时成立，不能用前者抹掉后者。
        mismatch = max(mismatch, neg, .5*a.certainty)
    # 对方有自己的选择。意见不同本身没有伤害项。
    pressure = mismatch if a.choice_owner != "user" or a.event_source == "situation" else 0.
    levels = dict(
        joy=pos*(.45+.55*max(0., a.goal_alignment)),
        warmth=friendly*(.65+.35*a.certainty),
        curiosity=a.novelty*(1-.65*a.urgency),
        worry=neg*(1-a.controllability)*(.35+.65*a.urgency),
        irritation=neg*pressure*(0 if own else .65),
        hurt=neg*hostile*(a.event_source == "user"),
        guilt=float(own)*mismatch*(.45+.55*a.certainty),
        embarrassment=float(own)*max(mismatch, neg)*(.35+.65*a.social_exposure),
        relief=relief(a, prior_worry),
        disengagement=max(0., -a.value_fit)*(1-a.urgency)*(1-friendly)*float(not own),
    )
    return {k: round(clip(v*a.relevance), 5) for k, v in levels.items()}


def mood(episodes, now):
    result = dict.fromkeys(HALF_HOURS, 0.)
    for when, levels in episodes:
        hours = max(0., now-when)/3600
        for k, half in HALF_HOURS.items():
            result[k] += min(.40, levels.get(k, 0.)) * 2**(-hours/half)
    return {k: min(1., v) for k, v in result.items()}


def relationship(events, repairs):
    r = BASE.copy()
    for event in events:
        e, signal = event["levels"], event.get("signal")
        r["closeness"] = clip(r["closeness"]+.022*e["warmth"]-.012*e["hurt"])
        r["felt_understood"] = clip(r["felt_understood"]+.03*e["warmth"]-.018*e["embarrassment"])
        r["psychological_safety"] = clip(r["psychological_safety"]+.015*e["warmth"]-.03*e["hurt"])
        if signal in ("promise_kept", "promise_broken"):
            r["trust"] = clip(r["trust"]+(.035 if signal == "promise_kept" else -.05))
        if signal in ("space_requested", "reconnected"):
            r["boundary_tension"] = clip(r["boundary_tension"]+(.12 if signal == "space_requested" else -.12))
    r["repair_debt"] = min(1., .22*len(repairs))
    return r


def intrinsic(now, last_contact, m, r, utc_offset=8):
    gap = min(48., max(0., now-last_contact)/3600)
    hour = (now/3600+utc_offset) % 24
    hunger = max(math.exp(-((hour-h)/1.25)**2) for h in (7.5, 12., 18.5))
    return dict(relatedness=clip(.63-gap*.004+.14*m["warmth"]),
                curiosity_drive=clip(.48+.18*m["curiosity"]+.003*gap),
                autonomy=clip(.7-.25*r["boundary_tension"]), hunger=hunger)


def translate_felt_sense(m, r, needs, *, casual=False):
    if r["repair_debt"] > 0:
        return "唔，刚才听岔啦，我心里还有点不好意思。"
    if r["boundary_tension"] >= .1:
        return "我想安静陪一会儿。"
    if m["worry"] > .30 and m["relief"] < .18:
        return "那件事我还惦记着呢。"
    if m["relief"] > .32 and m["relief"] >= m["worry"]:
        return "呼，这下我心里也踏实一点啦。"
    if casual and needs["hunger"] > .98 and m["worry"] < .1:
        return "唔，听得我也想尝一小口了。"
    return ""


def episode(appraisal, signal, *, confirmed_misread=False, prior_worry=0.0):
    levels = emotions(appraisal, confirmed_misread=confirmed_misread, prior_worry=prior_worry)
    return dict(appraisal=asdict(appraisal), levels=levels, prior_worry=prior_worry,
                signal=signal,confirmed_misread=confirmed_misread)

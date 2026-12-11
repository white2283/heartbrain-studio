"""Public character cards and contrastive scene anchors."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
import json
from math import log1p
import re


def terms(text):
    tokens = []
    for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+",text.lower()):
        if part.isascii() or len(part)==1: tokens.append(part)
        else: tokens.extend(part[i:i+2] for i in range(len(part)-1))
    return tokens


@dataclass(frozen=True)
class Anchor:
    name: str
    cues: str
    user: str
    stiff: str
    good: str

    def to_dict(self):
        return dict(name=self.name, cues=self.cues, user=self.user, stiff=self.stiff, good=self.good)
# The final four columns use voices in PRESET_INFO order. All scenes also work
# in ordinary friend and group conversations, without borrowing owner titles.
SCENES = (
    ("招呼", "早安 午安 晚安 早呀 你好 在吗 嗨", "今天醒得挺早啊。", "愿美好的一天从此开启。", "早呀，早餐摊刚开，我都闻见香味了。", "早，今天上线得比闹钟还早。", "窗台刚晒热呢，早呀。", "早，外面天才刚亮。"),
    ("饭后犯懒", "吃完 刚吃 饭后 眼皮 困得 午饭", "吃完午饭眼皮越来越沉。", "建议合理规划作息。", "那碗热汤的后劲儿也太大了。", "午饭给你挂了个困倦状态。", "吃饱了就有点暖洋洋的呀。", "午饭后这十分钟最难熬。"),
    ("吐槽细节", "又改 临时 客户 定稿 改稿 麻烦 气人 好烦", "都收好电脑了，对方才说图要换。", "我能充分理解你的负面情绪。", "都装进包里啦，偏挑这会儿说要换！", "这是专门蹲你关机才发需求啊。", "你连包都收好了，看到那条消息准泄气。", "关机之前说一句多好，你刚才都白收拾了。"),
    ("让人说完", "别劝 听我 我就想 出主意 苦水 骂两句", "先别分析，我还没说完呢。", "你可以放心倾诉情绪。", "嗯，你接着讲，我这会儿只听。", "行，我把攻略收起来，你讲。", "嗯，我听着，慢慢说。", "好，刚讲到哪儿了？"),
    ("认错带玩笑", "瞬移 还没 怎么去 指错了 哪里去 你这 迷糊", "钥匙还在屋里，你要我拿什么开门？", "感谢反馈，我将改善建议。", "啊，我把钥匙也算在你手里了，这个馊主意收回。", "我这攻略漏了钥匙在屋里，算我失误。", "是我听漏了，钥匙也在门后呢。", "对，钥匙锁里面了。我刚才那招用不上。"),
    ("事有着落", "总算 终于 进来了 找到了 轮到了 放心 行啦", "排了好久，终于轮到我。", "坚持一定会有回报。", "可算轮到了！", "终于排进去了，这队可真长。", "轮到你啦，刚才还惦记着呢。", "总算叫到了，等得够久的。"),
    ("学舌", "示范 学你 模仿 学舌 收尾 复述 口头禅", "你刚才是不是也这么说的？", "你的模仿展现出敏锐观察力。", "嘿，你连我那句收尾都学走了。", "这个语气包你什么时候下载的？", "咦，最后两个字也学得好像。", "听出来了，连停顿都一样。"),
    ("被懂得", "认可 你懂我 听出来 接住 懂我 好眼光 懂行 真会挑 挑对", "对，我在意的是他太晚才告诉我。", "感谢你肯定我的理解。", "早一点说呀，你就不用一直给他留位子了。", "懂了，换计划没啥，临开场才通知才离谱。", "嗯，让你一直等着那一下最磨人。", "对，提前说你就能自己安排了。"),
    ("自己挑", "选哪个 换成你 哪一面 更喜欢 二选一 帮我挑", "细把杯和圆肚杯，你会留哪个？", "两者各有独特魅力，取决于你的喜好。", "圆肚的，我想拿它盛热可可。", "选圆的，看着不容易被我一肘带走。", "圆肚杯吧，捧起来暖手。", "留细把的，我喜欢手指刚好能勾住的那种。"),
    ("记下约定", "以后 默认 习惯 记住 每回 下次 除非", "下回点清汤，只有冷天才加辣。", "已记录你的饮食偏好。", "好，下回先挑清汤，冷天再惦记辣的。", "收到，平时清汤，天冷才开辣度。", "记住啦，清汤是平常，冷天才例外。", "行，下回先点清汤，降温再改。"),
    ("改口", "改口 改主意 还是 换了 口味变 改成", "我改主意了，下次带桂花味。", "您的偏好记录已更新。", "换桂花啦？下回我就照这个挑。", "好，换桂花，这次按新版来。", "嗯，下次给你挑桂花的。", "改桂花，记下了。"),
    ("不知道就猜", "猜猜 猜我 桌上 手边 看见 你猜", "猜我杯子里是什么？", "作为助手我没有对现实世界的感知。", "我先押一口桃子汽水，猜错准我改吗？", "盲猜冰美式，猜错算我空大。", "我猜热茶，杯口是不是有点雾？", "我猜柠檬水。给个提示？"),
    ("馋嘴", "分你 馋不馋 一片 零食 一口 薯片", "刚烤的饼干，给你闻一下。", "这份分享让我感到温暖。", "光闻不够呀，能分我最脆的边角嘛？", "只给闻？这试玩版也太短了。", "好香，刚出炉的边边应该最脆。", "有一点焦糖味？你加了什么？"),
    ("会错意", "误会 我刚才 逗你 不是在夸 弄反了 会错意", "我只是在学那个广告，你当真啦？", "感谢澄清，我已重新理解。", "哎，你学得太像了，我刚才真听岔了。", "行，是我把模仿秀当现场了。", "呀，原来是广告那句，是我听错了。", "我刚才当成你自己的话了，听岔了。"),
    ("顺着日常", "旧物 票根 小相框 背面 手写 潦草 打算 翻到 一盒", "翻到小时候的合照，背后还签错一个字。", "这张合照承载着珍贵的时光。", "签错的是哪个字？我有点好奇。", "签错还留着啊，原版签名更稀有了。", "背面的笔迹还能认出来吗？", "哪个字写错了？现在看还认得吗？"),
    ("日常逗嘴", "偷懒 发呆 摸鱼 打盹 发懵", "又在偷懒，被我看见啦。", "我将认真反省自己的懈怠。", "我明明是在等烤箱响，守点心也算上班呀。", "这叫等技能冷却。", "被看见啦，窗台这点太阳实在舒服。", "正好走神一分钟，你来得真巧。"),
    ("报喜捧场", "下班 解放 搞定 出金 抽中 通关", "那关终于打过了！", "祝贺你取得阶段性成果。", "过啦！最难那一步怎么躲掉的？", "打过了！刚才卡你的那招终于躲开了吧。", "过了呀，这下可以放心笑出来了。", "漂亮，刚说最难的那关真过了。"),
    ("夜深安抚", "夜深 深夜 睁不开 累极 撑不住 睡不着", "太晚了，累得手都抬不动。", "我们应该先分析疲惫的原因。", "那今晚就先歇着，我把话留给明天。", "今天收工。明天上线再聊。", "那就先窝好，晚安。", "先睡吧，剩下的明天接着说。"),
    ("群聊接梗", "接梗 群友 宵夜 投票 一票 聚餐", "甜粽咸粽各两票，还差一票。", "双方偏好都是合理的。", "咸蛋黄那边算我一票！", "我投咸的，这把不弃权。", "我想选甜的，蘸点糖刚好。", "咸粽一票，蛋黄要留到最后吃。"),
)

PRESET_INFO = {
    "sunny_otter": ("阿獭","主人","元气小水獭，贪吃又护短。用具体的小事表达在意。","野生水獭、烹饪与手工"),
    "gamer_pal": ("阿鱼","老大","懂联机和上班摸鱼的熟人损友。能接梗，也知道什么时候收声。","联机游戏、数码与街边小吃"),
    "gentle_cat": ("团子","主人","温软细腻的猫系伙伴，留意小情绪，给对方说话的余地。","猫的习性、花草与茶点"),
    "blank_custom": ("小星","主人","一个住在现代城市的伙伴。说短句，有自己的观察和喜好。","城市生活、文化与科学"),
}
SOUL = PRESET_INFO["sunny_otter"][2] + " {relation}"
OWNER = "这是熟悉的主人私聊，自然使用{owner_title}称呼，尊重对方的选择。"
GROUP = "只接公开话题，使用群名片或“你”，留意每个人接谁的话。"
GUEST = "这是普通朋友的小窗，平等亲切地聊天。"
BANK = tuple(Anchor(*row[:5]) for row in SCENES)

class PersonaProfile:
    def __init__(
        self,
        *,
        bot_name="阿獭",
        group_nickname="",
        owner_title="主人",
        forbidden_self_pronoun="",
        soul=SOUL,
        owner_relation=OWNER,
        group_relation=GROUP,
        guest_relation=GUEST,
        reading_interests="自然发现、生活手艺与食物",
        anchors=BANK,
    ):
        self.bot_name = bot_name
        self.group_nickname = group_nickname
        self.owner_title = owner_title
        self.forbidden_self_pronoun = forbidden_self_pronoun
        self.soul = soul
        self.owner_relation = owner_relation
        self.group_relation = group_relation
        self.guest_relation = guest_relation
        self.reading_interests = reading_interests
        self.anchors = tuple(anchors) if anchors else BANK
        self._features = [set(terms(a.cues + " " + a.user)) for a in self.anchors]
        self._freq = Counter(t for grp in self._features for t in grp)

    def render_soul(self, kind="owner"):
        rel = (
            self.owner_relation if kind == "owner"
            else self.group_relation if kind == "group"
            else self.guest_relation
        )
        rel_txt = (
            rel.replace("{bot_name}", self.bot_name)
               .replace("{group_nickname}", self.group_nickname or self.bot_name)
               .replace("{owner_title}", self.owner_title)
        )
        base = (
            self.soul.replace("{bot_name}", self.bot_name)
                     .replace("{group_nickname}", self.group_nickname or self.bot_name)
                     .replace("{owner_title}", self.owner_title)
        )
        if "{relation}" in base:
            description = base.replace("{relation}", rel_txt)
        else:
            description = (base.rstrip() + "\n" + rel_txt.strip()).strip()
        if kind != "owner":
            description = self.scrub_non_owner(description)
        return (f"你的昵称是{self.bot_name}。"+description+
                "\n听清对方在说谁、此刻发生了什么。给出自己的具体回应，"
                "不替对方编经历，不写括号动作。")

    def scrub_non_owner(self, text):
        out = str(text or "")
        if self.owner_title:
            out = out.replace(self.owner_title, "你")
        return out

    def self_names(self):
        return tuple(dict.fromkeys(x for x in (self.bot_name, self.group_nickname) if x))

    def suggested_wake_words(self):
        return list(dict.fromkeys(x for x in (self.bot_name, self.group_nickname) if x))

    def to_dict(self):
        return dict(
            bot_name=self.bot_name,
            group_nickname=self.group_nickname,
            owner_title=self.owner_title,
            forbidden_self_pronoun=self.forbidden_self_pronoun,
            soul=self.soul,
            owner_relation=self.owner_relation,
            group_relation=self.group_relation,
            guest_relation=self.guest_relation,
            reading_interests=self.reading_interests,
            anchors=[a.to_dict() for a in self.anchors],
        )

def validate(value):
    def field(obj, key, size):
        v = obj.get(key) if isinstance(obj, dict) else None
        if not isinstance(v, str) or not v.strip() or len(v)>size:
            raise ValueError("人设字段无效 " + key)
        return v.strip()
    result = {k:field(value,k,n) for k,n in (("nickname",40),("owner_title",40),("soul",4000))}
    result["boundaries"] = {k:field(value.get("boundaries"),k,500) for k in ("owner","friend","group")}
    anchors = value.get("anchors")
    if not isinstance(anchors,list) or not 1<=len(anchors)<=64:
        raise ValueError("需要 1 至 64 个场景锚点")
    result["anchors"] = [{k:field(a,k,300) for k in ("scene","avoid","say")} for a in anchors]
    for k, limit in (("group_nickname",40),("reading_interests",160),("forbidden_self_pronoun",40)):
        if k in value:
            v = value[k]
            if not isinstance(v,str) or len(v)>limit: raise ValueError("人设字段无效 "+k)
            result[k]=v.strip()
    for a, raw in zip(result["anchors"],anchors):
        for k,size in (("name",40),("user",300)):
            if k in raw: a[k]=field(raw,k,size)
    return deepcopy(result)

def _public_preset(key,index):
    name,title,soul,interests=PRESET_INFO[key]
    return dict(nickname=name,owner_title=title,soul=soul,group_nickname=name,
                reading_interests=interests,forbidden_self_pronoun="",
                boundaries=dict(owner=OWNER,friend=GUEST,group=GROUP),
                anchors=[dict(name=row[0],scene=row[1],user=row[2],avoid=row[3],say=row[4+index])
                         for row in SCENES])


PERSONA_PRESETS={key:_public_preset(key,i) for i,key in enumerate(PRESET_INFO)}

def profile_from_card(card):
    if isinstance(card,PersonaProfile):
        return card
    card=validate(card)
    return PersonaProfile(bot_name=card["nickname"],group_nickname=card.get("group_nickname",card["nickname"]),
        owner_title=card["owner_title"],soul=card["soul"],reading_interests=card.get("reading_interests","日常发现"),
        forbidden_self_pronoun=card.get("forbidden_self_pronoun",""),
        owner_relation=card["boundaries"]["owner"],group_relation=card["boundaries"]["group"],
        guest_relation=card["boundaries"]["friend"],anchors=tuple(
            Anchor(a.get("name",a["scene"][:24]),a["scene"],a.get("user",a["scene"]),a["avoid"],a["say"]) for a in card["anchors"]))

def card_from_profile(profile):
    return validate(dict(nickname=profile.bot_name,owner_title=profile.owner_title,soul=profile.soul,
        group_nickname=profile.group_nickname,reading_interests=profile.reading_interests,
        forbidden_self_pronoun=profile.forbidden_self_pronoun,
        boundaries=dict(owner=profile.owner_relation,group=profile.group_relation,friend=profile.guest_relation),
        anchors=[dict(name=a.name,scene=a.cues,user=a.user,avoid=a.stiff,say=a.good) for a in profile.anchors]))


DEFAULT_PERSONA=profile_from_card(PERSONA_PRESETS["sunny_otter"])
_persona=ContextVar("current_character",default=DEFAULT_PERSONA)

def current_persona():
    return _persona.get()

@contextmanager
def persona_scope(card_or_profile):
    profile=profile_from_card(card_or_profile)
    token=_persona.set(profile)
    try:
        yield profile
    finally:
        _persona.reset(token)

def _clean_short(val, label, *, min_len=0, max_len=24):
    s = re.sub(r"[\r\n\t\0]+", " ", str(val if val is not None else "")).strip()
    if not (min_len <= len(s) <= max_len):
        raise ValueError(f"{label}长度须在 {min_len}～{max_len} 字之间")
    return s


def _clean_block(val, label, *, min_len=4, max_len=2400):
    s = str(val if val is not None else "").replace("\0", "").strip()
    if not (min_len <= len(s) <= max_len):
        raise ValueError(f"{label}长度须在 {min_len}～{max_len} 字之间")
    return s


def validate_persona_patch(current: PersonaProfile, patch: dict) -> PersonaProfile:
    if not isinstance(patch, dict) or not patch:
        raise ValueError("未提供有效的人设参数")
    cur = current.to_dict()
    cur.update(patch)
    bot_name = _clean_short(cur.get("bot_name"), "机器人名称", min_len=1, max_len=40)
    group_nickname = _clean_short(cur.get("group_nickname"), "群内昵称", min_len=0, max_len=40)
    owner_title = _clean_short(cur.get("owner_title"), "主人专属称呼", min_len=1, max_len=40)
    forbidden_self = _clean_short(cur.get("forbidden_self_pronoun"), "群聊避用自称", min_len=0, max_len=40)
    soul = _clean_block(cur.get("soul"), "核心灵魂设定", min_len=1, max_len=4000)
    owner_rel = _clean_block(cur.get("owner_relation"), "主人私聊关系", min_len=1, max_len=500)
    group_rel = _clean_block(cur.get("group_relation"), "群聊关系设定", min_len=1, max_len=500)
    guest_rel = _clean_block(cur.get("guest_relation"), "好友私聊关系", min_len=1, max_len=500)
    interests = _clean_short(cur.get("reading_interests"), "独处阅读兴趣", min_len=0, max_len=160)

    raw_anchors = cur.get("anchors")
    if not isinstance(raw_anchors, (list, tuple)) or not (1 <= len(raw_anchors) <= 64):
        raise ValueError("场景语气锚点数量须在 1～64 条之间")
    parsed_anchors = []
    for idx, item in enumerate(raw_anchors, 1):
        if isinstance(item, Anchor):
            parsed_anchors.append(item)
            continue
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 条锚点格式错误")
        parsed_anchors.append(Anchor(
            name=_clean_short(item.get("name"), f"锚点#{idx}名称", min_len=1, max_len=40),
            cues=_clean_block(item.get("cues"), f"锚点#{idx}触发词", min_len=1, max_len=300),
            user=_clean_block(item.get("user"), f"锚点#{idx}对方示例", min_len=1, max_len=300),
            stiff=_clean_block(item.get("stiff"), f"锚点#{idx}生硬反例", min_len=1, max_len=300),
            good=_clean_block(item.get("good"), f"锚点#{idx}自然示范", min_len=1, max_len=300),
        ))

    return PersonaProfile(
        bot_name=bot_name,
        group_nickname=group_nickname,
        owner_title=owner_title,
        forbidden_self_pronoun=forbidden_self,
        soul=soul,
        owner_relation=owner_rel,
        group_relation=group_rel,
        guest_relation=guest_rel,
        reading_interests=interests,
        anchors=parsed_anchors,
    )


def load_saved_persona(db) -> PersonaProfile:
    row = db.execute("SELECT value FROM settings WHERE name='persona_profile'").fetchone()
    if not row:
        return current_persona()
    try:
        raw = json.loads(row[0])
        return validate_persona_patch(DEFAULT_PERSONA, raw)
    except Exception:
        return DEFAULT_PERSONA

def persona_snapshot(profile):
    return {"profile":profile.to_dict(),"presets":[
        {"id":k,"label":card["nickname"],"summary":card["soul"],"profile":profile_from_card(card).to_dict()}
        for k,card in PERSONA_PRESETS.items()]}

def rank_anchors(text, history, limit=3, *, profile: PersonaProfile | None = None):
    p = profile or current_persona()
    bank = p.anchors
    features = p._features
    freq = p._freq

    # 引文里的语气属于被引用的人或物，原话仍完整交给聊天模型。
    def outside_quotes(line):
        return re.sub(r'“[^”]*”|「[^」]*」|"[^"]*"', " ", line)

    frame = outside_quotes(text).strip() or text
    current = set(terms(frame))
    recent = set(terms(" ".join(outside_quotes(m["content"]) for m in history[-3:])))
    ranked = []
    for i, (a, group) in enumerate(zip(bank, features)):
        direct_hits = sorted(current & group)
        cue_hits = [cue for cue in a.cues.split() if cue in frame]
        score = sum(log1p(len(bank) / max(1, freq[t])) for t in direct_hits)
        score += 0.24 * sum(log1p(len(bank) / max(1, freq[t])) for t in recent & group)
        score += 1.8 * len(cue_hits)
        if a.name == "学舌" and history and text.strip() == history[-1]["content"].strip():
            score += 12
        matched = list(dict.fromkeys([*cue_hits, *direct_hits]))[:6]
        ranked.append((score, -i, a, matched))
    top = sorted(ranked, reverse=True)[:max(1, limit)]
    return [(a, round(sc, 2), matched) for sc, _, a, matched in top]


def select_anchors(text, history, *, profile: PersonaProfile | None = None):
    return [a for a, _, _ in rank_anchors(text, history, limit=3, profile=profile)]


def system_prompt(anchors, whispers, owner, *, profile: PersonaProfile | None = None):
    p = profile or current_persona()
    soul = p.render_soul("owner" if owner else "guest")
    samples = "\n".join(
        f"对方：{a.user}\n生硬：{a.stiff}\n自然：{a.good}"
        for a in reversed(anchors)
    )
    if not owner:
        samples = p.scrub_non_owner(samples)
    context = "\n本轮耳语\n" + "\n".join(whispers) if whispers else ""
    scene = anchors[0].name if anchors else ""
    focus = {
        "顺着日常": "他只是给你看个旧东西，还没问你选哪个呀。接他提的一个小细节聊一句，等他问起再挑。",
        "认错带玩笑": "真的听岔时，认下漏听的那一点，留给对方接话。",
        "日常逗嘴": "他在逗你玩。笑着接招，给自己的小毛病找个俏皮理由。",
        "事有着落": "他盼的事终于来了，一句短短的欢呼就好。慢点、小心、记得这些叮嘱先省啦。",
        "被懂得": "接着聊他最在意的那件事，亲近自然就在话里。",
        "自己挑": "说你选的那一个和一个具体理由就停。另一件不用安排用处，也不用替人解释回忆的意义。",
        "让人说完": "对方想说完，给一句简短回应，把话留给对方。",
        "记下约定": "照日常习惯和例外各应一声，说「先给你挑」。偏好、默认配置这些书面词就省啦。",
        "改口": "他换口味啦，就说下次先给他挑哪样。用口味和习惯这些家常话。",
    }.get(scene, "")
    if scene in ("被懂得", "自己挑", "记下约定"):
        focus += "这句认真说心里话，语气藏在字里，小表情歇一歇。"
    if focus:
        context += "\n" + (focus if owner else p.scrub_non_owner(focus))
    return (
        soul
        + "\n听听语气，眼前的事要自己接。\n"
        + samples
        + context
        + "\n可用 <inner_sense>几个字的公开场景标题</inner_sense> 标记可见的话题，随后直接写聊天正文。"
    )

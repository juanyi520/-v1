# -*- coding: utf-8 -*-
"""
剧本引擎：稿件 → 人设随机分配 → 对话剧本（JSON）→ 程序化校验
=========================================================================
设计要点
  1. 人设每次随机：24 个角色模板里每场随机抽 10 个，并随机绑定到设备；
     主脚本运行时还会再打乱一次「角色↔设备」映射，同一账号不会固定性格。
  2. 剧本按稿件分段生成：条目带 abs_t（绝对秒偏移），直播拖堂时可按段落手动重锚。
  3. 生成后强制校验：≤15 字、无表情符号、跨角色去重、禁语、单角色配额、同设备间隔。
  4. 两种生成模式：
       本地模式（默认，无需联网）：按段落关键词 + 发言配比 + 人设语气组装
       LLM 模式（--llm）：调用 OpenAI 兼容接口，需环境变量 LLM_API_KEY

用法
    python 剧本引擎.py --manuscript 稿件.txt --devices 10 --out comment_script.json
    python 剧本引擎.py --demo                     # 内置示例稿件，先跑通链路
    python 剧本引擎.py --manuscript 稿件.txt --llm # 用大模型生成
"""
import argparse
import difflib
import json
import os
import random
import re
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))

# ============================================================
# 大模型配置（留空 key = 走本地生成模式，不联网也能跑）
#   · 填好 LLM_API_KEY 后，命令加 --llm 即切换为大模型生成
#   · 也支持环境变量覆盖：LLM_API_KEY / LLM_BASE_URL / LLM_MODEL
# ============================================================
LLM_API_KEY = ""                                  # ← 本地填 key 或设置环境变量 LLM_API_KEY
LLM_BASE_URL = "https://api.deepseek.com"         # OpenAI 兼容接口地址（可换国内中转）
LLM_MODEL = "deepseek-chat"                       # 模型名（按服务商实际模型名修改）
PREFER_LLM = False                                # True = 默认走大模型；默认 False 走本地生成，--llm 可强制大模型

# ============================================================
# 一、人设池（每场随机抽取，不固定）
# ============================================================
# style 决定发言类型倾向，tone 只用于 LLM 提示词，避免十个人一个腔调
PERSONA_POOL = [
    {"grade": "27届", "identity": "双非本科·机械", "style": "焦虑型", "tone": "句子短，爱连问，常问来不来得及"},
    {"grade": "27届", "identity": "二本·汉语言", "style": "焦虑型", "tone": "担心专业没优势，反复确认门槛"},
    {"grade": "27届", "identity": "普通一本·电气", "style": "务实型", "tone": "问流程、问时间节点，不闲聊"},
    {"grade": "27届", "identity": "民办本科·计算机", "style": "务实型", "tone": "关心能投什么层级，语气平实"},
    {"grade": "27届", "identity": "双非·视觉传达", "style": "理性型", "tone": "话少，信息密度高，偶尔纠正别人"},
    {"grade": "27届", "identity": "211·财务", "style": "理性型", "tone": "问得具体，喜欢确认细节"},
    {"grade": "28届", "identity": "大一·不分专业", "style": "规划型", "tone": "提前规划，问现在该准备什么"},
    {"grade": "28届", "identity": "大二·自动化", "style": "规划型", "tone": "关心时间线，习惯做计划"},
    {"grade": "29届", "identity": "大一新生", "style": "潜水型", "tone": "全场只说一两次，简短附和"},
    {"grade": "26届", "identity": "择业期·未落实", "style": "过来人", "tone": "有经历，爱给经验，偶尔泼冷水"},
    {"grade": "25届", "identity": "已上岸·国企", "style": "过来人", "tone": "讲自己怎么做的，不夸张"},
    {"grade": "25届", "identity": "二战求职中", "style": "感慨型", "tone": "情绪外露，感慨多，问得少"},
    {"grade": "家长", "identity": "孩子27届", "style": "务实型", "tone": "语气稳，常说我家孩子，不用网络词"},
    {"grade": "家长", "identity": "孩子25届已工作", "style": "分享型", "tone": "爱分享经验，语气平和"},
    {"grade": "27届", "identity": "专升本·会计", "style": "焦虑型", "tone": "担心学历被卡，反复确认"},
    {"grade": "27届", "identity": "双一流·材料", "style": "理性型", "tone": "关注岗位匹配度，问得克制"},
    {"grade": "28届", "identity": "大二·土木", "style": "务实型", "tone": "问实习和证书，目标明确"},
    {"grade": "27届", "identity": "三本·市场营销", "style": "焦虑型", "tone": "怕简历没亮点，问得很急"},
    {"grade": "26届", "identity": "待业·跨专业", "style": "感慨型", "tone": "后悔准备晚，语气偏低落"},
    {"grade": "家长", "identity": "孩子28届", "style": "潜水型", "tone": "偶尔插一句，多为附和"},
    {"grade": "27届", "identity": "专科·机电", "style": "务实型", "tone": "问能不能报，关心硬条件"},
    {"grade": "28届", "identity": "大二·统计", "style": "理性型", "tone": "关注笔试内容，问得有条理"},
    {"grade": "25届", "identity": "上岸·央企", "style": "分享型", "tone": "愿意讲细节，语气自然"},
    {"grade": "27届", "identity": "普通本科·新闻", "style": "焦虑型", "tone": "担心文科岗少，问得频繁"},
]

# 发言类型配比：都只会提问就会被看出是脚本
SPEECH_MIX = [("提问", 0.30), ("附和", 0.20), ("补充", 0.20), ("感慨", 0.15), ("追问", 0.15)]

# 大模型常返回同义类型名，统一归一到五类
TYPE_ALIASES = {
    "补充经验": "补充", "经验": "补充", "补充说明": "补充", "分享": "补充", "经验分享": "补充",
    "询问": "提问", "问题": "提问", "疑问": "提问",
    "赞同": "附和", "认可": "附和", "共鸣": "附和",
    "感叹": "感慨", "情绪": "感慨",
    "继续追问": "追问", "跟进": "追问",
}

# 人设风格 → 发言类型倾向（权重越高越容易说这类话）
STYLE_AFFINITY = {
    "焦虑型": {"提问": 3, "追问": 2, "感慨": 2, "附和": 1, "补充": 0},
    "务实型": {"提问": 3, "追问": 1, "补充": 2, "附和": 1, "感慨": 0},
    "理性型": {"提问": 2, "追问": 2, "补充": 2, "附和": 1, "感慨": 0},
    "规划型": {"提问": 3, "追问": 1, "补充": 1, "附和": 1, "感慨": 0},
    "过来人": {"补充": 3, "感慨": 2, "附和": 1, "提问": 1, "追问": 0},
    "感慨型": {"感慨": 3, "附和": 2, "提问": 1, "补充": 1, "追问": 0},
    "分享型": {"补充": 3, "附和": 2, "感慨": 1, "提问": 1, "追问": 0},
    "潜水型": {"附和": 3, "感慨": 1, "提问": 1, "补充": 0, "追问": 0},
}

# ============================================================
# 二、短语库（{kw} 会被段落关键词替换）
#   结构：(模板, requires, kw_pool)
#     requires：None=都可以 / parent=仅家长 / student=仅学生 / experienced=仅往届 / junior=仅低年级
#     kw_pool ：该句式适合搭配的话题词（None=不含 {kw}）
# ============================================================
PHRASES = {
    "提问": [
        ("{kw}现在投还来得及吗", None, {"网申", "简历", "秋招", "春招", "投递"}),
        ("{kw}具体怎么准备", None, {"笔试", "面试", "行测", "申论", "无领导", "半结构化", "结构化", "终面", "群面"}),
        ("老师{kw}要注意啥", None, {"网申", "简历", "笔试", "面试", "体检", "政审", "签约"}),
        ("{kw}一般什么时候开始", None, {"网申", "秋招", "春招", "投递", "签约"}),
        ("想问下{kw}怎么弄", None, {"网申", "简历", "三方", "签约", "政审", "体检"}),
        ("{kw}要提前准备吗", None, {"笔试", "面试", "简历", "无领导"}),
        ("{kw}卡得严不严", None, {"网申", "简历", "体检", "政审"}),
        ("{kw}要准备到什么程度", None, {"笔试", "面试", "行测", "简历"}),
        ("我家孩子{kw}该怎么弄", "parent", {"网申", "简历", "投递", "笔试"}),
        ("孩子{kw}现在开始晚不晚", "parent", {"网申", "简历", "笔试", "秋招"}),
        ("大一现在要准备{kw}吗", "junior", {"简历", "实习", "笔试"}),
    ],
    "附和": [
        ("同问，我也卡在这", "student", None),
        ("说得对，我也是这样", "student", None),
        ("这个我也想知道", None, None),
        ("确实，听完清楚多了", None, None),
        ("有道理，记下来了", None, None),
        ("我也是这么想的", "student", None),
        ("对，我也在纠结这个", "student", None),
        ("我家孩子也在问这个", "parent", None),
        ("这个我们也想了解", "parent", None),
    ],
    "补充": [
        ("{kw}记得早点弄", None, {"网申", "简历", "笔试", "投递"}),
        ("补充一点，{kw}要留时间", None, {"笔试", "面试", "简历", "网申"}),
        ("{kw}提前问清楚更稳", None, {"签约", "三方", "体检", "政审"}),
        ("我去年{kw}就是这么弄的", "experienced", {"网申", "投递", "简历", "面试"}),
        ("过来人说下，{kw}别拖", "experienced", {"网申", "简历", "投递"}),
        ("我们学校{kw}走另一个流程", "student", {"网申", "三方", "签约", "政审"}),
    ],
    "感慨": [
        ("听下来压力好大", "student", None),
        ("感觉自己准备太晚了", "student", None),
        ("今年竞争是不是更激烈", None, None),
        ("信息量有点大，得记一下", None, None),
        ("原来还有这么多讲究", None, None),
        ("有点慌，得赶紧动起来", "student", None),
        ("我们那届也是这样", "experienced", None),
    ],
    "追问": [
        ("那{kw}要多久准备", None, {"笔试", "面试", "无领导", "半结构化"}),
        ("{kw}之后还要做什么", None, {"网申", "笔试", "面试", "签约", "体检"}),
        ("如果{kw}没过怎么办", None, {"笔试", "行测", "申论", "面试", "终面", "群面"}),
        ("这个和{kw}冲突吗", None, {"笔试", "面试", "终面", "签约"}),
        ("{kw}是不是越早越好", None, {"网申", "投递", "简历", "笔试"}),
    ],
}

# 能当"动作主语"的话题词（"专业现在投还来得及吗"这种搭配要避免）
ACTION_KEYWORDS = {
    "网申", "简历", "笔试", "面试", "秋招", "春招", "投递", "三方", "签约", "无领导",
    "半结构化", "结构化", "终面", "群面", "体检", "政审", "行测", "申论", "offer", "实习",
}

# 话题关键词：用于从段落文本里取词
TOPIC_KEYWORDS = [
    "网申", "简历", "笔试", "面试", "秋招", "春招", "国企", "央国企", "择业期", "应届生",
    "三方", "体检", "政审", "签约", "报到证", "无领导", "半结构化", "终面", "岗位", "投递",
    "实习", "专业", "生源地", "四级", "专升本", "民办", "双非", "行测", "申论", "专业面",
    "结构化", "群面", "offer", "薪酬", "户口", "编制", "笔试时间", "投递时间",
]

BANNED_WORDS = ["包过", "保过", "保就业", "稳上岸", "必过", "内部指标", "花钱", "代投",
                "加微信", "私聊", "内推费", "保offer", "百分百"]
EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF\u2190-\u21FF\u2B00-\u2BFF]"
)


# ============================================================
# 三、稿件分段与关键词
# ============================================================
def split_manuscript(text):
    """按标题行 / 空行分段，过滤过短片段"""
    text = text.replace("\r\n", "\n")
    blocks, cur = [], []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            if cur:
                blocks.append(" ".join(cur))
                cur = []
            continue
        if s.startswith("#") or re.match(r"^[一二三四五六七八九十]+[、.．]", s):
            if cur:
                blocks.append(" ".join(cur))
                cur = []
            s = s.lstrip("#").strip()
        cur.append(s)
    if cur:
        blocks.append(" ".join(cur))
    segs = [b for b in blocks if len(b) >= 12]
    return segs or [text.strip()]


def extract_keywords(seg_text, fallback="网申"):
    """从段落里取话题词，区分「可作动作主语」与普通话题词"""
    hits = [k for k in TOPIC_KEYWORDS if k in seg_text]
    hits.sort(key=lambda k: seg_text.index(k))
    action = [k for k in hits if k in ACTION_KEYWORDS]
    if not hits:
        cands = re.findall(r"[\u4e00-\u9fa5]{2,6}", seg_text)
        hits = [cands[0][:3]] if cands else [fallback]
    if not action:
        action = [fallback]
    return {"all": hits[:4], "action": action[:3]}


# ============================================================
# 四、人设分配（每场随机）
# ============================================================
def assign_personas(device_count, rng):
    """随机抽角色并随机绑定设备；确保至少 2 个家长、2 个潜水型质量"""
    picked = rng.sample(PERSONA_POOL, min(device_count, len(PERSONA_POOL)))
    # 尽量保证角色多样性：家长与潜水型优先入池
    for need in ({"家长"}, {"潜水型"}):
        if not any(p["grade"] == "家长" for p in picked) and "家长" in need:
            extra = rng.choice([p for p in PERSONA_POOL if p["grade"] == "家长" and p not in picked])
            picked[rng.randrange(len(picked))] = extra
        if not any(p["style"] == "潜水型" for p in picked) and "潜水型" in need:
            extra = rng.choice([p for p in PERSONA_POOL if p["style"] == "潜水型" and p not in picked])
            picked[rng.randrange(len(picked))] = extra

    personas = []
    for dev, p in enumerate(picked):
        personas.append({
            "dev": dev,
            "grade": p["grade"],
            "identity": p["identity"],
            "style": p["style"],
            "tone": p["tone"],
            # 潜水型全场限量，其他角色正常配额
            "quota": 2 if p["style"] == "潜水型" else 8,
        })
    return personas


# ============================================================
# 五、本地生成
# ============================================================
def persona_allows(persona, req):
    """短语的人设门槛：家长/学生/往届/低年级"""
    if req is None:
        return True
    if req == "parent":
        return persona["grade"] == "家长"
    if req == "student":
        return persona["grade"] != "家长"
    if req == "experienced":
        return persona["grade"] in ("25届", "26届")
    if req == "junior":
        return persona["grade"] in ("28届", "29届")
    return True


def pick_type(rng):
    """按全局配比抽发言类型（保证整体不像问卷，也不像刷屏）"""
    types = [t for t, _ in SPEECH_MIX]
    weights = [w for _, w in SPEECH_MIX]
    return rng.choices(types, weights=weights, k=1)[0]


def choose_persona(rng, candidates, stype):
    """在候选角色里挑最贴合该发言类型的（风格权重）"""
    weights = [max(1, STYLE_AFFINITY.get(p["style"], {}).get(stype, 1)) for p in candidates]
    return rng.choices(candidates, weights=weights, k=1)[0]


def make_text(rng, stype, kws, persona):
    """按人设门槛 + 话题词搭配挑一句；搭配不成立则返回 None"""
    action = kws.get("action") or []
    cands = []
    for tmpl, req, pool in PHRASES[stype]:
        if not persona_allows(persona, req):
            continue
        if pool is None:
            cands.append((tmpl, None))
        else:
            usable = [k for k in action if k in pool]
            if usable:
                cands.append((tmpl, usable))
    if not cands:
        return None
    tmpl, usable = rng.choice(cands)
    if usable:
        return tmpl.replace("{kw}", rng.choice(usable))
    return tmpl


def clean_len(text):
    return len(re.sub(r"\s+", "", text))


def similar(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


def local_generate(segs, personas, dev_count, seg_seconds, per_seg, rng):
    """本地模式：逐段落生成条目"""
    entries = []
    used_texts = []
    device_last_t = {i: -9999 for i in range(dev_count)}
    persona_count = {p["dev"]: 0 for p in personas}

    # 发言类型按全局配比先发好牌，再打乱，避免小样本下某种类型被抽光
    total_slots = per_seg * len(segs)
    bag = []
    for t, w in SPEECH_MIX:
        bag += [t] * max(1, round(total_slots * w))
    while len(bag) < total_slots:
        bag.append(pick_type(rng))
    bag = bag[:total_slots]
    rng.shuffle(bag)
    type_idx = 0

    for si, seg in enumerate(segs, start=1):
        kws = extract_keywords(seg)
        slots = sorted(rng.uniform(5, max(10, seg_seconds - 10)) for _ in range(per_seg))
        seg_types = bag[type_idx:type_idx + len(slots)]
        type_idx += len(slots)
        # 同一段别清一色，和别的段换一个
        if len(seg_types) > 1 and len(set(seg_types)) == 1 and type_idx < len(bag):
            seg_types[0], bag[type_idx] = bag[type_idx], seg_types[0]
        for slot, seg_type in zip(slots, seg_types):
            abs_t = int((si - 1) * seg_seconds + slot)
            # 选一个还没超配额、且与上次发言间隔够久的设备
            candidates = [p for p in personas
                          if persona_count[p["dev"]] < p["quota"]
                          and abs_t - device_last_t[p["dev"]] >= 90]
            if not candidates:
                continue
            for _ in range(12):
                persona = choose_persona(rng, candidates, seg_type)
                stype = seg_type
                text = make_text(rng, stype, kws, persona)
                if not text:
                    stype = pick_type(rng)
                    text = make_text(rng, stype, kws, persona)
                if not text:
                    continue
                if clean_len(text) > 15:
                    continue
                if EMOJI_RE.search(text) or "~" in text:
                    continue
                if any(b in text for b in BANNED_WORDS):
                    continue
                if any(similar(text, u) > 0.82 for u in used_texts):
                    continue
                break
            else:
                continue
            used_texts.append(text)
            persona_count[persona["dev"]] += 1
            device_last_t[persona["dev"]] = abs_t
            entries.append({
                "seg": si, "abs_t": abs_t, "dev": persona["dev"],
                "type": stype, "role": f"{persona['grade']}·{persona['identity']}·{persona['style']}",
                "text": text,
            })
    entries.sort(key=lambda e: e["abs_t"])
    return entries


# ============================================================
# 六、LLM 生成（可选）
# ============================================================
def llm_generate(segs, personas, seg_seconds, per_seg):
    import requests
    key = (os.environ.get("LLM_API_KEY") or LLM_API_KEY or "").strip()
    base = (os.environ.get("LLM_BASE_URL") or LLM_BASE_URL).rstrip("/")
    model = os.environ.get("LLM_MODEL") or LLM_MODEL
    if not key:
        raise RuntimeError("未填写 LLM_API_KEY（可在 剧本引擎.py 顶部填写，或设置同名环境变量）")

    persona_desc = "\n".join(
        f"设备{p['dev']}：{p['grade']}，{p['identity']}，{p['style']}，{p['tone']}" for p in personas)
    entries = []
    for si, seg in enumerate(segs, start=1):
        prompt = f"""你在为一场校招/央国企求职直播写弹幕评论，需要像真人观众，不要像客服。

【本段直播内容】
{seg}

【观众人设】
{persona_desc}

要求：
1. 生成 {per_seg} 条弹幕，每条不超过 15 个汉字；
2. 不要表情符号、不要颜文字、不要波浪号；
3. type 只能取这五个值之一：提问、附和、补充、感慨、追问；
4. 这 {per_seg} 条的 type 不要全部相同；
5. 把这几条分散到不同设备上，同一段内同一设备最多 1 条；
6. 语气符合各自人设，家长不要用网络用语；
7. 不要出现"包过、保过、稳上岸"等承诺性表述；
8. 同一段内不要重复表达。

只输出 JSON 数组，格式：
[{{"dev":0,"type":"提问","text":"网申现在投还来得及吗"}}]"""
        r = requests.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": model, "temperature": 0.9,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=60,
        )
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        m = re.search(r"\[.*\]", content, re.S)
        if not m:
            continue
        for item in json.loads(m.group(0)):
            text = str(item.get("text", "")).strip()
            try:
                dev = int(item.get("dev", 0))
            except Exception:
                dev = 0
            raw_type = str(item.get("type", "提问")).strip()
            stype = TYPE_ALIASES.get(raw_type, raw_type)
            if stype not in PHRASES:
                stype = "提问"
            entries.append({
                "seg": si,
                "abs_t": int((si - 1) * seg_seconds + random.uniform(5, max(10, seg_seconds - 10))),
                "dev": dev,
                "type": stype,
                "role": next((f"{p['grade']}·{p['identity']}·{p['style']}" for p in personas if p["dev"] == dev), ""),
                "text": text,
            })
    entries.sort(key=lambda e: e["abs_t"])
    return entries


# ============================================================
# 七、校验
# ============================================================
def validate(entries, personas, dev_count):
    """返回 (通过条目, 报告)"""
    report = {"total": len(entries), "dropped": [], "warnings": []}
    ok = []
    seen = []
    per_dev_last = {}
    counters = {}
    for e in entries:
        text = e["text"].strip()
        reasons = []
        if not text:
            reasons.append("空文本")
        if clean_len(text) > 15:
            reasons.append(f"超长({clean_len(text)}字)")
        if EMOJI_RE.search(text):
            reasons.append("含表情/符号")
        if any(b in text for b in BANNED_WORDS):
            reasons.append("含禁语")
        if any(similar(text, s) > 0.82 for s in seen):
            reasons.append("与已有条目重复")
        if e["dev"] >= dev_count:
            reasons.append("设备索引越界")
        last = per_dev_last.get(e["dev"])
        if last is not None and e["abs_t"] - last < 90:
            reasons.append("同设备间隔不足90秒")
        quota = next((p["quota"] for p in personas if p["dev"] == e["dev"]), 8)
        if counters.get(e["dev"], 0) >= quota:
            reasons.append("超出单角色配额")

        if reasons:
            report["dropped"].append({"text": text, "why": "、".join(reasons)})
            continue
        seen.append(text)
        per_dev_last[e["dev"]] = e["abs_t"]
        counters[e["dev"]] = counters.get(e["dev"], 0) + 1
        ok.append(e)

    # 人味检查：问号占比过高会显得像问卷
    q = sum(1 for e in ok if e["text"].rstrip().endswith("?"))
    if ok and q / len(ok) > 0.55:
        report["warnings"].append(f"问句占比偏高 {q}/{len(ok)}，建议增加附和/补充类")

    # 发言类型分布
    dist = {}
    for e in ok:
        dist[e["type"]] = dist.get(e["type"], 0) + 1
    report["type_dist"] = dist
    report["kept"] = len(ok)
    report["span_minutes"] = round((ok[-1]["abs_t"] / 60), 1) if ok else 0
    return ok, report


# ============================================================
# 八、示例稿件（--demo 用）
# ============================================================
DEMO_MANUSCRIPT = """
# 一、秋招时间线
秋招一般从每年八月开始，提前批集中在七月到八月，正式批九十月最密集，网申截止多在十月下旬。

# 二、网申环节
网申要看专业、生源地、四六级和实习。简历一页纸，把项目写成可量化的结果，投递前重新核对岗位要求。

# 三、笔试准备
央国企笔试多考行测和专业课，部分单位加申论。收到笔试通知后再集中刷题，提前两周比较稳。

# 四、面试形式
面试有结构化、半结构化和无领导小组讨论。无领导不要硬抢leader，抓住有效发言更关键。

# 五、择业期与签约
择业期一般两年，期间仍算应届生。三方协议签约前要确认违约金、报到证和户口安排。

# 六、常见误区
投多个岗位不会失效，但同一集团重复投递要谨慎。体检政审环节别掉以轻心。
"""


# ============================================================
# 九、主流程
# ============================================================
def rebalance_devices(entries, personas, dev_count):
    """
    LLM 容易把多条分给同一台设备，导致配额/间隔校验丢条。
    这里按「配额 + 90 秒间隔 + 人设风格倾向」重排设备归属：
    LLM 指定的设备若合规就保留，不合规才改派。
    """
    device_last_t = {p["dev"]: -9999 for p in personas}
    counters = {p["dev"]: 0 for p in personas}
    out = []
    for e in sorted(entries, key=lambda x: x["abs_t"]):
        if e["dev"] >= dev_count:
            e["dev"] = e["dev"] % max(1, dev_count)
        t = e["abs_t"]
        cands = [p for p in personas
                 if counters[p["dev"]] < p["quota"] and t - device_last_t[p["dev"]] >= 90]
        if not cands:
            continue
        preferred = [p for p in cands if p["dev"] == e["dev"]]
        if preferred:
            p = preferred[0]
        else:
            weights = [max(1, STYLE_AFFINITY.get(x["style"], {}).get(e["type"], 1)) for x in cands]
            p = random.choices(cands, weights=weights, k=1)[0]
        e["dev"] = p["dev"]
        e["role"] = f"{p['grade']}·{p['identity']}·{p['style']}"
        counters[p["dev"]] += 1
        device_last_t[p["dev"]] = t
        out.append(e)
    return out


def build(manuscript_path, dev_count, seg_seconds, per_seg, out_path, use_llm, seed=None):
    rng = random.Random(seed)
    if manuscript_path:
        with open(manuscript_path, encoding="utf-8") as f:
            raw = f.read()
        source = os.path.basename(manuscript_path)
    else:
        raw, source = DEMO_MANUSCRIPT, "(内置示例稿件)"

    segs = split_manuscript(raw)
    personas = assign_personas(dev_count, rng)
    print(f"稿件分段：{len(segs)} 段；角色：{len(personas)} 个（本场随机）")

    if use_llm:
        try:
            entries = llm_generate(segs, personas, seg_seconds, per_seg)
            if not entries:
                raise RuntimeError("模型未返回可解析的 JSON 剧本")
            entries = rebalance_devices(entries, personas, dev_count)
            mode = "llm"
        except Exception as e:
            print(f"LLM 生成失败（{e}），回退本地模式")
            entries = local_generate(segs, personas, dev_count, seg_seconds, per_seg, rng)
            mode = "local(fallback)"
    else:
        entries = local_generate(segs, personas, dev_count, seg_seconds, per_seg, rng)
        mode = "local"

    ok, report = validate(entries, personas, dev_count)

    data = {
        "meta": {
            "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "source": source,
            "mode": mode,
            "segments": len(segs),
            "seg_seconds": seg_seconds,
            "device_count": dev_count,
            "kept": report["kept"],
            "span_minutes": report["span_minutes"],
        },
        "personas": personas,
        "report": report,
        "entries": ok,
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    print(f"\n生成完成：{report['kept']} 条，覆盖约 {report['span_minutes']} 分钟 → {out_path}")
    print(f"发言类型分布：{report.get('type_dist')}")
    if report["dropped"]:
        print(f"校验丢弃 {len(report['dropped'])} 条：")
        for d in report["dropped"][:10]:
            print(f"  - {d['text']} （{d['why']}）")
    for w in report["warnings"]:
        print(f"提示：{w}")

    print("\n人设分配（本场随机）：")
    for p in personas:
        print(f"  设备{p['dev']}: {p['grade']} {p['identity']} {p['style']} —— {p['tone']}")

    print("\n前 12 条预览：")
    for e in ok[:12]:
        print(f"  [{e['abs_t']:>4}s] 设备{e['dev']} {e['role']} | {e['type']} | {e['text']}")
    return data


def main():
    ap = argparse.ArgumentParser(description="稿件 → 对话剧本生成器")
    ap.add_argument("--manuscript", help="稿件文本文件路径（不传则用内置示例）")
    ap.add_argument("--devices", type=int, default=10, help="设备数量，默认 10")
    ap.add_argument("--seg-seconds", type=int, default=180, help="每段稿件预计时长（秒），默认 180")
    ap.add_argument("--per-seg", type=int, default=3, help="每段生成几条，默认 3")
    ap.add_argument("--out", default=os.path.join(BASE, "comment_script.json"), help="输出 JSON 路径")
    ap.add_argument("--llm", action="store_true", help="使用大模型生成（需 LLM_API_KEY）")
    ap.add_argument("--local", action="store_true", help="强制本地生成，忽略 PREFER_LLM 设置")
    ap.add_argument("--seed", type=int, default=None, help="固定随机种子，便于复现")
    ap.add_argument("--demo", action="store_true", help="用内置示例稿件跑通链路")
    args = ap.parse_args()

    use_llm = (args.llm or PREFER_LLM) and not args.local
    build(None if args.demo else args.manuscript, args.devices, args.seg_seconds,
          args.per_seg, args.out, use_llm, args.seed)


if __name__ == "__main__":
    main()

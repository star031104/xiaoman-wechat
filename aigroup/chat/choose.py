"""38.3 多写几句、挑最好的一句（取代“拦下来改写一句”）。

以前：写 2 句 → 挑一句 → 发前检查 → 有毛病就改写（被叫到）或者不说。改写出来的常常比原句还差（体检 11-09：拦错的 73%），
而且一条毛病一条规则，规则越加越多、互相打架。

现在：
1. 写：一次写 3 句，风格不一样（接内容 / 接梗或情绪 / 最短的）。
2. 每句过一遍规则：
   - 底线（直接不能用）：隐私和安全（hard_issues）、quality 里的硬规则（自称 AI、链接、思考外泄……）、
     编具体事实（price_src：价格、比分、日期没出处；看不清的图认牌子；引了没对上的 OCR 字）、把别人的话安错人（misattrib）。
     安静期、管理员叫停在 speak 的 preflight 里，不在这里。
   - 其余规则全部只扣分：quality 的软规则照原分（AI 腔、八股这些 1~5 分）；发前检查每命中一条扣 6 分（= 不说的分），
     “这句根本不该说”（〔不说〕那几条）扣 8 分；
     影子（shadow）的只记录不扣分。
3. 一次便宜模型的“挑选”：拿出过的毛病清单（FAILURE_MODES）和 4 条通用原则，给每句打 1~5 分、标毛病，再说哪句最好、或者不说更好。
   4 条原则只写在这里（不再一条毛病一条规则）：接话题不评人；像群友不像助手；长短跟群友差不多；场面读对。
4. 总分 = 规则扣分 + 模型的扣分 + 太长的扣分，挑最低的。
   - 被叫到 / 小屋手动：照发总分最低的；全撞底线就重新写一批（只一次），还不行就回一句最短的。
   - 没被叫到：最低的也 ≥ 6 分、或者挑选说“不说更好”，就不说。
每次的几句、各自的扣分、选了哪句、为什么，都记进 trace（quality 一栏），18 点复核时抽查挑得对不对。
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
import zlib

from aigroup.chat import policy
from aigroup.core import rollout
from aigroup.chat.checks import CRITIC_GUIDE, CRITIC_GUIDE_TOPIC, DROP, FAILURE_MODES, JOKE_OK, JOKE_OK_TOPIC, STYLE_IDX, critic_index
from aigroup.chat.quality import HARD, check_bubbles
from aigroup.chat.rulebook import hard_checks
from aigroup.llm import schemas

log = logging.getLogger("aigroup.group")
tlog = logging.getLogger("aigroup.text.group")

SKIP_AT = 6.0                    # 没被叫到时，最好的一句也扣到这么多就不说（和以前的 SOFT_BLOCK 一样）
HARD_CHECKS = hard_checks()                     # 底线（rulebook 里层是“底线”的）：编具体事实、把别人的话安错人
HARD_QUALITY = ("说了幕后的事", "碰了雷区")       # quality 里不到 HARD 分、但算底线的（rulebook.QUALITY_EXTRA 层是“底线”）
RULE_PEN = 6.0                   # 发前规则命中一条 = 和不说一样差（规则都来自确认过的事故）：没被叫到就不会发
DROP_PEN = 8.0                   # “这句根本不该说”（〔不说〕那几条）

PRINCIPLES = policy.judge_list()        # 39.0 四条原则只在 chat/policy.py 写一份（她写稿时看的说法也在那）


def principles_text(group_len: int = 10, style: str = "40") -> str:
    return "\n".join(f"{i + 1}. {p.format(L=group_len or 10)}" for i, p in enumerate(policy.judge_list(style)))


def judge_prompt(ctx: str, cands: list[str], *, brief: str = "", read: str = "", mine: str = "", sore: str = "",
                 mentioned: bool = False, group_len: int = 10, style: str = "40", answer: bool = False, topic: bool = False) -> str:
    """挑选：每句标毛病（清单）+ 按 4 条原则打 1~5 分 + 选一句（或者不说）。topic：排期 joke_topic（玩笑也得接住眼前这句）开了没有。"""
    lines = "\n".join(f"{k + 1}. {c}" for k, c in enumerate(cands))
    return (
        "一个人在朋友群里聊天，下面是她想发的几种说法。帮她挑一句最好的。\n\n"
        "# 先看每句有没有犯这些毛病（只看这些；没犯就是没犯，别挑剔说法，别嫌不够稳妥）\n"
        + "\n".join(f"{i + 1}. {m}" for i, m in enumerate(FAILURE_MODES))
        + "\n\n" + (CRITIC_GUIDE_TOPIC if topic else CRITIC_GUIDE) + "\n"
        "（上面是给一句话找毛病的尺度；下面每句都照这个尺度单独看一遍。）\n\n"
        "# 再按这 4 条给每句打 1~5 分（5 = 像个会聊天的群友，1 = 一看就不对）\n"
        + principles_text(group_len, style) + "\n\n"
        + f"# 最近的群聊（最后几条最新）\n{ctx}\n\n"
        + (f"# 最近几句群友话的意思（读过的）\n{read}\n\n" if read else "")
        + (f"{sore}\n（第 24 条对着这里看）\n\n" if sore else "")
        + (f"# 她今天早些时候说过的（看第 6、9、14 条：同一个意思、同一个梗、同一个句架子）\n{mine}\n\n" if mine else "")
        + (f"# 她这次刚查到的资料（第 5 条只看这里和群聊里有没有；这里写着的数字、比分、判断照说不算毛病）\n{brief}\n\n"
           if brief else "# 她这次没查资料\n\n")
        + ("# 有人在叫她，这次一定要回一句\n\n" if mentioned else
           "# 没人叫她：都不好、或者这时候插话不如不说，best 就写 0\n\n")
        + ("# 这一刻有人在问她 / 她刚查完资料：带着具体内容（数字、名字、日期）把话说清楚的那句更好，别挑最短最空的\n\n"
           if answer and str(style) != "39" else "")
        + f"# 她想发的几种说法\n{lines}\n\n"
        "只输出 JSON：{\"cands\": [{\"k\": 序号, \"kind\": \"事实/看法/玩笑/关心\", \"bad\": 毛病序号（没有写 0）, "
        "\"why\": \"一句话\", \"score\": 1到5}], \"best\": 最好那句的序号（没人叫她、不说更好写 0）}"
    )


RANK_WANT = ("抓住了对方话里一个具体的东西（一个细节、一个词、一个数字），不是泛泛地回应",
             "带了一样新东西：一个信息、她自己的看法或态度、一个梗 / 玩笑、一个能让人接着往下聊的口子",
             "语气像这个群里的人随手打的字")
RANK_DONT = ("把对方的话换个说法再同意一遍（“确实”“太真实了”“这谁顶得住”“说得对”）",
             "谁都能说、放哪都行的空话；只会回一句“X 是啥”“没听过”",
             "答非所问、接的不是眼下这句；像客服、像念稿、像在总结")
NOTHING = re.compile(r"^\s*(无|没有|没|none|null|-|—)?\s*[。.]?\s*$", re.I)


def judge_prompt_rank(ctx: str, cands: list[str], *, brief: str = "", read: str = "", mine: str = "",
                      answer: bool = False, taste: str = "") -> str:
    """40.0 多问一句“群友最想接哪句”：只排序、只写每句带了什么新东西，不找毛病、不打分。
    找毛病和底分还是 judge_prompt 那一问（事故清单和四条原则，回归集一直在量它），两问同时发，结果在 merge_rank 里合起来。
    为什么要加这一问：按四条原则各打 1~5 分，几句都“没毛病”时全是 4 分，分不出高下，最后总是长度说了算、挑中最短最空的那句；
    排序逼它在几句之间比（Verbalized Sampling、HumorRank 都是这个思路：比较比打分稳）。
    为什么不合成一问：试过。让它一边找毛病一边想“哪句带了新东西”，它会把编出来的具体日期当成“新东西”夸、
    把换个说法的重复当成“一个口子”放过，回归集 99 条里认出的从 64 条掉到 44 条（补上底分也只回到 61）。"""
    lines = "\n".join(f"{k + 1}. {c}" for k, c in enumerate(cands))
    return (
        "一个人在朋友群里聊天，下面是她想发的几种说法。帮她挑一句最好的——群友最想接的那句。\n"
        "这几句有没有毛病已经另外查过了，这里只管一件事：把它们从“群友最想接”排到“最不想接”。\n\n"
        "群友想接的：\n" + "\n".join(f"- {x}" for x in RANK_WANT) + "\n"
        "群友不想接的：\n" + "\n".join(f"- {x}" for x in RANK_DONT) + "\n"
        "长短不是标准：短不等于好，长也不等于差——闲聊接一句就够，有人认真问就得把话说清楚。\n"
        "新东西得是真的：群聊里、她查到的资料里都没有的具体数字、日期、经历是编的，不算新东西；她今天早些时候说过的意思再说一遍也不算。\n"
        "每句还要写它带了什么新东西（adds）：一个信息 / 一个看法 / 一个梗 / 一个口子，照实写几个字；什么都没带就写“无”。\n\n"
        + (taste + "\n\n" if taste else "")
        + f"# 最近的群聊（最后几条最新）\n{ctx}\n\n"
        + (f"# 最近几句群友话的意思（读过的）\n{read}\n\n" if read else "")
        + (f"# 她今天早些时候说过的\n{mine}\n\n" if mine else "")
        + (f"# 她这次刚查到的资料\n{brief}\n\n" if brief else "")
        + ("# 这一刻有人在问她 / 她刚查完资料：带着具体内容（数字、名字、日期）把话说清楚的那句排前面，别把最短最空的排第一\n\n"
           if answer else "")
        + f"# 她想发的几种说法\n{lines}\n\n"
        "只输出 JSON：{\"cands\": [{\"k\": 序号, \"adds\": \"带了什么新东西（没有写 无）\"}], "
        "\"rank\": [从最想接到最不想接的序号]}"
    )


def parse_judge(raw: str, n: int, topic: bool = False) -> dict:
    """挑选的结果 → {"cands": {k: {"bad", "why", "score", "kind"}}, "best": k 或 0 或 None}。认不出就返回空。
    40.0 排序那一问的回答也用它读：每句多出 pos（排第几，0 = 最想接）和 adds（带了什么新东西，“无” = 空话）。"""
    try:
        d = json.loads(re.search(r"\{.*\}", raw or "", re.S).group(0))
    except Exception:  # noqa: BLE001
        return {}
    out: dict = {"cands": {}, "best": None}
    for c in d.get("cands") or [] if isinstance(d.get("cands"), list) else []:
        if not isinstance(c, dict):
            continue
        try:
            k = int(c.get("k"))
        except (TypeError, ValueError):
            continue
        if not 1 <= k <= n:
            continue
        try:
            sc = max(1.0, min(5.0, float(c.get("score"))))
        except (TypeError, ValueError):
            sc = 3.0
        bad = critic_index(c.get("bad")) if c.get("bad") not in (None, False, 0, "0", "") else 0
        kind = str(c.get("kind") or "")
        if bad and "玩笑" in kind and bad not in (JOKE_OK_TOPIC if topic else JOKE_OK):      # 玩笑只认那几条
            bad = 0
        if bad and "看法" in kind and bad in (3, 8):
            bad = 0
        if bad == 13:                    # 接错人交给规则（misattrib）：模型分不清谁说的哪句
            bad = 0
        out["cands"][k] = {"bad": bad, "why": str(c.get("why") or "")[:80], "score": sc, "kind": kind[:4]}
        if "adds" in c:
            out["cands"][k]["adds"] = "无" if NOTHING.match(str(c.get("adds") or "")) else str(c.get("adds"))[:30]
    try:
        b = int(d.get("best"))
        out["best"] = b if 0 <= b <= n else None
    except (TypeError, ValueError):
        out["best"] = None
    if isinstance(d.get("rank"), list):                       # 40.0 排序：没排进去的按原顺序接在后面
        order = []
        for x in d["rank"]:
            try:
                x = int(x)
            except (TypeError, ValueError):
                continue
            if 1 <= x <= n and x not in order:
                order.append(x)
        if order:
            order += [k for k in range(1, n + 1) if k not in order]
            for pos, k in enumerate(order):
                out["cands"].setdefault(k, {"bad": 0, "why": "", "score": 3.0, "kind": ""})["pos"] = pos
            out["rank"] = order
    return out


def merge_rank(j: dict, r: dict, n: int) -> dict:
    """40.0 把排序那一问（r：名次、带了什么新东西）并进找毛病那一问（j：毛病、底分、best）。
    排序没问成 → 原样返回 j（judge_penalty 看不到名次，就按 39.x 的打分算）；找毛病没问成 → 只有名次，没有毛病和底分。"""
    if not r or not r.get("rank"):
        return j
    out = j if j and j.get("cands") else {"cands": {}, "best": (j or {}).get("best")}
    for k in range(1, n + 1):
        rc = (r.get("cands") or {}).get(k) or {}
        had = k in out["cands"]
        c = out["cands"].setdefault(k, {"bad": 0, "why": "", "score": 3.0, "kind": ""})
        if had:
            c["abs"] = c["score"]                 # 找毛病那一问打的底分：≤2 = 这句本身就不对（judge_penalty 里照扣）
        c["pos"] = int(rc.get("pos", n - 1))
        if "adds" in rc:
            c["adds"] = rc["adds"]
    out["rank"] = list(r["rank"])
    return out


EMPTY_PEN = 0.8              # 什么新东西都没带的那句再扣多少（41.0 起是常量，以前是没人调过的开关 empty_pen）


def judge_penalty(j: dict | None, rank_step: float = 0.7, empty_pen: float = EMPTY_PEN) -> tuple[float, list[str]]:
    """挑选给这一句的扣分：犯了清单里的毛病扣 4（风格类的扣 1.5）。
    打分版（39.x）：分数每差 1 分扣 0.8。排序版（40.0，有名次 pos）：每往后排一名扣 rank_step；什么新东西都没带（adds = 无）再扣 empty_pen；
    底分 ≤2（这句本身就不对）照打分版的算法再扣——3 分以上不扣，谁先谁后归排序管。"""
    if not j:
        return 0.0, []
    hits = []
    low = None
    if "pos" in j:
        pen = round(int(j["pos"]) * float(rank_step), 2)
        if j.get("adds") == "无":
            pen = round(pen + float(empty_pen), 2)
            hits.append("挑选：没带新东西")
        if j.get("abs") is not None and float(j["abs"]) <= 2:
            low = float(j["abs"])
            pen = round(pen + (5.0 - low) * 0.8, 2)
    else:
        pen = round((5.0 - float(j.get("score", 3.0))) * 0.8, 2)
        low = float(j.get("score", 3.0)) if float(j.get("score", 3.0)) <= 2 else None
    bad = int(j.get("bad") or 0)
    if bad:
        style = bad in STYLE_IDX
        pen += 1.5 if style else 4.0
        mode = FAILURE_MODES[bad - 1].split("（")[0] if 0 < bad <= len(FAILURE_MODES) else "毛病"
        hits.append(f"挑选：{mode}——{j.get('why', '')[:40]}")
    if low is not None:
        hits.append(f"挑选打 {low:.0f} 分：{j.get('why', '')[:40]}")
    return pen, hits


EMOJI_TOKEN = re.compile(r"\[[^\[\]\s]{1,8}\]")       # [困] [旺柴] [表情包:…] 这种不算字数


def said_len(bubbles) -> int:
    """她这一轮要发的几条合起来几个字：小表情、空白、分条的斜杠不算。"""
    t = " ".join(bubbles) if isinstance(bubbles, (list, tuple)) else str(bubbles or "").replace(" / ", " ")
    return len(re.sub(r"\s", "", EMOJI_TOKEN.sub("", t)))


def turn_length_penalty(n_chars: int, burst: dict, group_len: int, *, mentioned: bool, answer: bool,
                        answer_max: float = 90) -> tuple[float, int]:
    """40.0 按“一轮”量长度 → (扣分, 从多少字开始扣)。
    - 回答（有人问她 / 让她查、她刚查完）：超过 answer_max 才扣——这一刻要的是内容，不拿闲聊的长度卡它。
    - 被叫到的闲聊：超过群友一口气的九成位才扣（至少 30 字）。
    - 没被叫到：超过群友一口气的四分之三位才扣（至少 20 字）。
    每多出一条消息的量（群友单条中位，至少 6 个字）扣 1.2，最多扣 3。"""
    if n_chars <= 0:
        return 0.0, 0
    if answer:
        start = float(answer_max or 90)
    elif mentioned:
        start = max(30.0, float((burst or {}).get("p90") or 0))
    else:
        start = max(20.0, float((burst or {}).get("p75") or 0))
    unit = max(6.0, float(group_len or 0))
    return round(min(3.0, max(0.0, (n_chars - start) / unit * 1.2)), 2), int(start)


def length_penalty(n_chars: int, group_len: int, mentioned: bool, ratio: float = 3.0) -> float:
    """比群友长太多扣分：没被叫到超过 ratio/2 倍（默认 1.5）开始扣，被叫到超过 ratio 倍（默认 3）开始扣；最多扣 3。
    ratio 是小屋里的 length_max_ratio。"""
    if not group_len or n_chars <= 0:
        return 0.0
    r = n_chars / group_len
    start = ratio if mentioned else ratio / 2
    return round(min(3.0, max(0.0, (r - start) * 1.2)), 2)


WENYAN_PROMPT = """下面是{name}想在朋友群里说的一句话，先用文言写下了意思。把它翻成她会随手打出来的大白话。

风格：{style}
{target}文言：{wy}

要求：
- 只翻意思，不加文言里没有的事；人名、数字、比分、专有名词照原样
- 像真人打字：口语、可以省主语、不用书面语和成语堆砌
- 不要“我认”“我记下了”“稳”“你掂量”“我不拦”这种江湖腔，不要“要不要我帮你”
- 一两句；想分两条发就用 ||| 隔开
只输出翻好的话。"""


def wenyan_prompt(name: str, wy: str, style: str, target: str = "") -> str:
    """38.4 文言 → 白话（南竹《用文言文打败鱼八股》）：文言里没有那股腔，只带几个字的风格提示翻回来，
    比“白话润色白话”更不容易绕回原来的腔调。"""
    tgt = f"她要接的是这条：{target[:80]}\n" if target else ""
    return WENYAN_PROMPT.format(name=name, style=style or "朋友群里随手打字，短", target=tgt, wy=wy[:60])


class ChooseMixin:
    async def wenyan_cand(self, gid: int, wy: str, target: str = "") -> str:
        """文言那句翻回白话（一次便宜模型调用，6 秒超时）；不成返回空串，这一轮就少一句候选，别的照常。"""
        wy = (wy or "").strip()
        if not wy or not getattr(self, "brain", None):
            return ""
        prompt = wenyan_prompt(self.brain.persona.name, wy, str(self.gk(gid).get("wenyan_style") or ""), target)
        try:
            out = await asyncio.wait_for(self.brain.llm.chat([{"role": "user", "content": prompt}], role="judge",
                                                             temperature=0.8, max_tokens=80, use="wenyan"), 6)
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：文言转白话没成：%s", gid, e)
            return ""
        out = re.sub(r"^(白话|翻译|译文)[:：]\s*", "", str(out or "").strip().strip("“”\"'"))
        return out[:120]

    async def judge_cands(self, gid: int, cands: list[list[str]], *, mentioned: bool, web: str = "",
                          target_uid=None, answer: bool = False) -> dict:
        """便宜模型给几句一起看：找毛病、打底分是一问；排序版（40.0 默认）同时再问一句“群友最想接哪句”。
        每小时有上限（和以前的自检共用 critic_per_hour，一轮算一次）；都没问成返回空（只靠规则挑）。"""
        if (self.check_mode(gid, "critic") == "off" or not getattr(self, "brain", None) or not hasattr(self, "_critic_ctx")
                or len(cands) < 1):
            return {}
        if not self._allow(f"critic_{gid}", int(self.gk(gid).get("critic_per_hour", 30) or 0)):
            return {}
        texts = [" / ".join(c) for c in cands]
        ctx, brief, read, mine, sore = self._critic_ctx(gid, " ".join(texts), web, target_uid)
        L = self.group_len(gid) if hasattr(self, "group_len") else 10
        style = str(self.gk(gid).get("policy_style", "40"))
        if style != "39" and hasattr(self, "burst_len"):
            L = int((self.burst_len(gid) or {}).get("p75") or 0) or max(20, 2 * int(L or 10))   # 40.0 一口气的四分之三位
        g = self.gk(gid)
        topic = rollout.on(self.cfg, "joke_topic")          # 43.0 排期：玩笑也得接住眼前这句（到日子才开）
        rank = str(g.get("judge_style", "rank")) == "rank"
        perm = list(range(len(texts)))
        if rank and g.get("judge_shuffle", True) and len(texts) > 1:
            # 40.0 打乱给裁判看的顺序（它偏爱排在前面的）；用内容当种子，同样的几句每次打乱得一样
            random.Random(zlib.crc32("\n".join(texts).encode("utf-8"))).shuffle(perm)
        shown = [texts[i] for i in perm]

        async def ask(prompt: str, schema: dict, tokens: int) -> str:
            return await asyncio.wait_for(self.brain.llm.chat([{"role": "user", "content": prompt}], role="judge",
                                                              temperature=0.0, max_tokens=tokens, schema=schema, use="judge"),
                                          10 + (self._think_wait("judge", "judge") if hasattr(self, "_think_wait") else 0))
        n = len(texts)
        # 找毛病 + 底分：39.x 那一问（事故清单、四条原则），打分版和排序版都问它
        jobs = [ask(judge_prompt(ctx, shown, brief=brief, read=read, mine=mine, sore=sore, mentioned=mentioned, group_len=L,
                                 style=style, answer=answer, topic=topic), schemas.JUDGE, 120 + 90 * n)]
        if rank:                                   # 40.0 排序版：同时再问一句“群友最想接哪句”
            jobs.append(ask(judge_prompt_rank(ctx, shown, brief=brief, read=read, mine=mine, answer=answer,
                                              taste=self.taste_block(gid) if g.get("judge_taste", True) else ""),
                            schemas.JUDGE_RANK, 80 + 60 * n))
        outs = await asyncio.gather(*jobs, return_exceptions=True)
        for what, o in zip(("挑选（找毛病）", "挑选（排序）"), outs):
            if isinstance(o, BaseException):
                log.info("群 %s：%s没成：%s", gid, what, o)
        j = parse_judge(outs[0], n, topic) if isinstance(outs[0], str) else {}
        if rank and isinstance(outs[1], str):
            j = merge_rank(j, parse_judge(outs[1], n), n)
        if not j or perm == list(range(len(texts))):
            return j
        back = {shown_k + 1: orig + 1 for shown_k, orig in enumerate(perm)}          # 裁判看到的序号 → 原来的序号
        j["cands"] = {back[k]: v for k, v in (j.get("cands") or {}).items() if k in back}
        if j.get("best"):
            j["best"] = back.get(j["best"], j["best"])
        if j.get("rank"):
            j["rank"] = [back[k] for k in j["rank"] if k in back]
        return j

    def taste_pool(self, gid: int) -> tuple[list[str], list[str], dict]:
        """群主的口味样本：他喜欢的几句、不喜欢的几句，和各来自哪里（给小屋看）。三个来源，都是他亲手点的：
        - 打分（40.0）：小屋里打 4～5 分的 / 1～2 分的。每天 18 点自动复核打的分不算——那是“没毛病”的尺子，不是“有意思”的尺子。
        - 二选一（41.0）：同一个时刻的两种说法里他选的那句是喜欢的、没选的是不喜欢的；“都不好”两句都不喜欢；“差不多”不算。
        - 每周改判（41.0）：复核打了 3 分以上、他说“打低了”的是喜欢的；复核打了 4 分以上、他说“打高了”的是不喜欢的
          （没毛病但他觉得没意思——裁判最需要知道的就是这种）；他说“差不多”的跟着复核的分走。"""
        c = self.db.conn
        hi: list[str] = []
        lo: list[str] = []
        src = {"score": [0, 0], "pairs": [0, 0], "audit": [0, 0]}

        def ok(t: str, lo_len: int) -> bool:
            return lo_len <= len(t) <= 70 and not t.startswith("[")

        def put(text, good: bool, kind: str):
            t = str(text or "").strip()
            if not ok(t, 4 if good else 2) or t in hi or t in lo:
                return
            (hi if good else lo).append(t)
            src[kind][0 if good else 1] += 1
        try:
            for r in c.execute("SELECT said, score FROM qq_human_score WHERE group_id=? AND (src='' OR src IS NULL) AND (score>=4 OR score<=2) "
                               "ORDER BY ts DESC LIMIT 200", (gid,)).fetchall():
                put(r["said"], int(r["score"]) >= 4, "score")
        except Exception:  # noqa: BLE001
            pass
        try:                                             # 二选一没存群号：跟着回放记录认群；回放记录过期删了的，只有一个群时才算
            only = len(getattr(self, "groups", None) or [gid]) == 1
            for r in c.execute("SELECT p.a, p.b, p.choice, (SELECT t.group_id FROM qq_trace t WHERE t.trace=p.trace LIMIT 1) AS g "
                               "FROM qq_pairs p WHERE p.choice IN (0, 1, -1) ORDER BY p.ts DESC LIMIT 300").fetchall():
                if not (int(r["g"] or 0) == gid or (r["g"] is None and only)):
                    continue
                try:
                    ta, tb = (" / ".join(str(x) for x in json.loads(r[k] or "[]")) for k in ("a", "b"))
                except (ValueError, TypeError):
                    continue
                ch = int(r["choice"])
                put(ta, ch == 0, "pairs")
                put(tb, ch == 1, "pairs")
        except Exception:  # noqa: BLE001
            pass
        try:
            for r in c.execute("SELECT said, claude, verdict FROM qq_audit WHERE group_id=? ORDER BY ts DESC LIMIT 200", (gid,)).fetchall():
                sc, v = int(r["claude"] or 0), str(r["verdict"] or "")
                if (v == "low" and sc >= 3) or (v == "ok" and sc >= 4):
                    put(r["said"], True, "audit")
                elif (v == "high" and sc >= 4) or (v == "ok" and sc <= 2):
                    put(r["said"], False, "audit")
        except Exception:  # noqa: BLE001
            pass
        return hi, lo, src

    def taste_block(self, gid: int, like: int = 3, dislike: int = 2) -> str:
        """40.0 群主自己点过的句子，给裁判当口味样本：喜欢的几句、不喜欢的几句，每小时换一批（来源见 taste_pool）。喜欢的不到 3 句就不给。"""
        hi, lo, _ = self.taste_pool(gid)
        if len(hi) < 3:
            return ""
        rnd = random.Random(int(time.time() // 3600) * 1000 + gid % 1000)
        hi, lo = rnd.sample(hi, min(like, len(hi))), rnd.sample(lo, min(dislike, len(lo)))
        return ("# 这个群的人以前给她打过高分的几句（看味道：有态度、有具体的东西；那些事早过去了，和这次的话题没关系）\n"
                + "\n".join(f"- {x}" for x in hi)
                + ("\n# 给过低分的几句\n" + "\n".join(f"- {x}" for x in lo) if lo else ""))

    def taste_stats(self, gid: int) -> dict:
        """40.1 小屋“给她的话打分”那张卡片上写的：你亲手打过多少句、喜欢 / 不喜欢的各多少（41.0 连二选一、每周改判一起算）、
        最近一次是哪天、裁判那边现在用不用得上。"""
        try:
            rows = self.db.conn.execute("SELECT ts FROM qq_human_score WHERE group_id=? AND (src='' OR src IS NULL)", (gid,)).fetchall()
        except Exception:  # noqa: BLE001
            rows = []
        hi, lo, src = self.taste_pool(gid)
        off = not self.gk(gid).get("judge_taste", True)
        return {"n": len(rows), "hi": len(hi), "lo": len(lo), "last": max((float(r["ts"] or 0) for r in rows), default=0.0),
                "src": {k: {"hi": v[0], "lo": v[1]} for k, v in src.items()}, "off": off, "on": len(hi) >= 3 and not off}

    async def choose(self, gid: int, cands: list[list[str]], *, recent: list[str], sim: float, qargs: dict, focus=None,
                     target_uid=None, target_row: dict | None = None, mentioned: bool = False, web: str = "",
                     answer: bool = False, answer_max: float | None = None, empty_skip: bool = True) -> dict:
        """empty_skip：这一轮是在接群友的话（不是提醒、答应过的事、冒泡这些她自己要说的）时才传 True——只有这种才会因为“没带新东西”不说。
        几句 → {"i": 选中的下标（-1 = 一句都不能用 / 不说）, "score", "hits", "skip", "hard_all", "hard_reasons",
        "table": [{k, text, rule, judge, len, total, hard, hits}], "judge"}。"""
        rows = []
        for k, c in enumerate(cands):
            q, qh = check_bubbles(c, recent, sim, **qargs)
            hard = [h for h in qh] if q >= HARD else [h for h in qh if h in HARD_QUALITY]
            if hasattr(self, "hard_issues"):
                hard += list(self.hard_issues(gid, c, focus) or [])
            pen, hits, shadow = (q if q < HARD and not hard else 0.0), list(qh), []
            findings = self.rule_findings(gid, c, target_uid=target_uid, target_row=target_row, mentioned=mentioned,
                                          web=web) if hasattr(self, "rule_findings") else []
            for name, mode, why in findings:
                w = why[len(DROP):] if why.startswith(DROP) else why
                if mode != "on":
                    shadow.append((name, w))
                    continue
                if name in HARD_CHECKS:
                    hard.append(w)
                    continue
                pen += DROP_PEN if why.startswith(DROP) else RULE_PEN
                hits.append(f"{name}：{w[:50]}")
            rows.append({"k": k, "text": " / ".join(c), "rule": round(pen, 2), "hard": hard, "hits": hits,
                         "findings": findings, "shadow": shadow})
        ok = [r for r in rows if not r["hard"]]
        j = await self.judge_cands(gid, [cands[r["k"]] for r in ok], mentioned=mentioned, web=web,
                                   target_uid=target_uid, answer=answer) if ok else {}
        L = self.group_len(gid) if hasattr(self, "group_len") else 0
        g = self.gk(gid)
        by_turn = str(g.get("len_unit", "turn")) == "turn"
        burst = (self.burst_len(gid) if by_turn and hasattr(self, "burst_len") else {}) or {}
        for n, r in enumerate(ok, 1):
            jc = (j.get("cands") or {}).get(n)
            jp, jh = judge_penalty(jc, float(g.get("rank_step", 0.7) or 0))
            if jc and "adds" in jc:
                r["adds"] = jc["adds"]
            if jc and "pos" in jc:                         # 40.1 小屋的“每一轮”页要看：排第几、底分几分
                r["pos"] = int(jc["pos"])
            if jc and jc.get("abs") is not None:
                r["score"] = float(jc["abs"])
            elif jc and "pos" not in jc and jc.get("score") is not None:
                r["score"] = float(jc["score"])
            lp, why_len = 0.0, ""
            if g.get("length_match", True):
                if by_turn:
                    # 40.0 拿她这一轮比群友的一口气；有人问她、她刚查完资料时不按闲聊的长度卡
                    lp, start = turn_length_penalty(said_len(cands[r["k"]]), burst, L, mentioned=mentioned, answer=answer,
                                                    answer_max=float(answer_max or g.get("answer_len_max", 90) or 90))
                    why_len = f"太长（这一轮超过 {start} 字）"
                else:
                    lp = length_penalty(len(r["text"].replace(" / ", "")), L, mentioned, float(g.get("length_max_ratio", 3) or 3))
                    why_len = f"太长（群友一般 {L} 字）"
            r["judge"], r["len"] = jp, lp
            r["hits"] += jh + ([why_len] if lp >= 1 else [])
            r["total"] = round(r["rule"] + jp + lp, 2)
        for r in rows:
            r.setdefault("total", None)
        res = {"table": [{x: r.get(x) for x in ("k", "text", "rule", "judge", "len", "total", "hard", "hits", "adds", "pos", "score")}
                         for r in rows],
               "judge": j, "hard_all": not ok, "hard_reasons": list(dict.fromkeys(h for r in rows for h in r["hard"]))[:4],
               "rows": rows, "answer": bool(answer)}
        if not ok:
            res.update(i=-1, score=HARD, hits=res["hard_reasons"], skip=True)
            return res
        best = min(ok, key=lambda r: (r["total"], r["k"]))
        silence = j.get("best") == 0 and not mentioned
        # 40.0 没人叫她、几句都没带新东西：不说（原则第 1 条——只是换个说法再同意一遍的不发）
        empty = [r.get("adds") == "无" for r in ok]
        if empty_skip and not mentioned and not answer and g.get("skip_empty", True) and empty and all(empty):
            silence = True
            res["empty"] = True
        res.update(i=best["k"], best=best["k"], score=best["total"], hits=best["hits"],
                   skip=bool(best["total"] >= SKIP_AT or silence), silence=silence)
        return res

    def choose_log(self, gid: int, res: dict, gate_id=None, chosen: int = -1, outcome: str = ""):
        """选中那句命中的规则记进 qq_check_log（和以前一样能统计）；没选上的不记。规则登记（rules.note）一并记。"""
        rows = res.get("rows") or []
        k = chosen if chosen >= 0 else res.get("best", 0 if rows else -1)     # 没发的也按最好那句记（统计规则命中）
        r = next((x for x in rows if x["k"] == k), None)
        if r is not None:
            for name, mode, why in r.get("findings") or []:
                self.check_log(gid, name, mode, r["text"], why, gate_id)
            j = (res.get("judge") or {}).get("cands") or {}
            ok = [x for x in rows if not x["hard"]]
            pos = next((n for n, x in enumerate(ok, 1) if x["k"] == k), 0)
            jj = j.get(pos) or {}
            if jj.get("bad"):
                self.check_log(gid, "critic", "on", r["text"], f"{jj['bad']}：{jj.get('why', '')}", gate_id)
        try:
            from aigroup.chat.rules import note as _rnote
            hits = (r or {}).get("hits") or res.get("hits") or []
            if hits:
                _rnote(self.db, gid, hits, outcome or ("拦下" if chosen < 0 else "罚分"),
                       (rows[0]["text"] if rows else ""))
        except Exception as e:  # noqa: BLE001
            log.debug("记规则命中失败：%s", e)

    @staticmethod
    def choose_summary(res: dict, chosen: int) -> str:
        """trace 里 quality 一栏：几句、各自扣分、选了哪句。"""
        cands = [{"k": c.get("k"), "text": str(c.get("text") or "")[:80], "rule": c.get("rule"), "judge": c.get("judge"),
                  "len": c.get("len"), "total": c.get("total"), "hard": [str(h)[:40] for h in (c.get("hard") or [])[:2]],
                  "hits": [str(h)[:50] for h in (c.get("hits") or [])[:4]],
                  **({"adds": str(c["adds"])[:20]} if c.get("adds") else {}),
                  **({"pos": c["pos"]} if c.get("pos") is not None else {}),               # 40.1 排第几（0 = 群友最想接）
                  **({"score": c["score"]} if c.get("score") is not None else {})}         # 40.1 底分（1~5）
                 for c in (res.get("table") or [])[:4]]
        d = {"chosen": chosen, "skip": bool(res.get("skip")), "silence": bool(res.get("silence")), "cands": cands}
        if res.get("answer"):                              # 40.0 这一轮按“回答”算的（长度不按闲聊卡）
            d["answer"] = True
        if res.get("empty"):                               # 40.0 几句都没带新东西，所以没说
            d["empty"] = True
        if res.get("wy_k") is not None:                    # 38.4 第几句是文言转白话来的（统计它被挑中的比例）
            d["wy_k"], d["wy"] = res["wy_k"], str(res.get("wy") or "")[:60]
        return json.dumps(d, ensure_ascii=False)

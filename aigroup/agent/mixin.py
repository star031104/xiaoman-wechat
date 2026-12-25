"""19.0 她回话之前先“想一想要不要办点事”：判断层（要不要查、要不要设提醒）→ 研究层（不带人设，用工具查、交一份简报）
→ 简报交给原来的说话层，用她的口吻说。

挂在 GroupChat 上（AgentMixin），用到：self.brain.llm（chat_tools）、self.web（搜索）、self.links（读网页）、
self.memory / self.knowledge（她的记忆）、grow.py 里的提醒（remind_set / remind_list / remind_cancel）。
开关：群设置 agent（默认关，微信群在 config 里打开）。失败时返回 None，调用方退回老的“搜一次”。
"""
from __future__ import annotations

import asyncio
import json
import re
import logging
import time
from datetime import datetime
from urllib.parse import urlparse

from aigroup.agent import prompts as P
from aigroup.agent.loop import tool_loop
from aigroup.core.safety import clean_external, material, outside_list, own_words

log = logging.getLogger("aigroup.agent")
tlog = logging.getLogger("aigroup.trace")


def _date_key(r: dict) -> str:
    return str(r.get("date") or "")


def _bigr(t: str) -> set:
    t = re.sub(r"\s+", "", t or "")
    return {t[i:i + 2] for i in range(len(t) - 1)}


def same_source(rows: list[dict], th: float = 0.6) -> set[int]:
    """20.1 几条结果的摘要几乎一样（互相转载同一段话）：都标“同源”，别当成几个独立来源互相印证。"""
    bs = [_bigr(str(r.get("snippet") or "")) for r in rows]
    out = set()
    for i in range(len(bs)):
        for j in range(i + 1, len(bs)):
            a, b = bs[i], bs[j]
            if len(a) >= 20 and len(b) >= 20 and len(a & b) / max(1, len(a | b)) > th:
                out |= {i, j}
    return out


def format_results(results: list[dict], engine: str) -> str:
    """搜索结果 → 给研究员看的一段：有日期的按日期从旧到新排（最新的放最后），每条包在 <资料> 里。"""
    if not results:
        return "（没搜到东西：换个说法、换中英文、或者放宽 days 再试）"
    from aigroup.net.links import site_name
    rows = sorted(results, key=lambda r: (bool(_date_key(r)), _date_key(r)))
    same = same_source(rows)
    out = []
    for i, r in enumerate(rows):
        host = (urlparse(r.get("url") or "").hostname or "").lower()
        site = r.get("site") or (site_name(host) if host else "")
        auth = r.get("authority")
        # DeepSeek 的 authority 是按整个网站打的（同站每页一样、软文站也可能高），只当“这个网站一般靠不靠谱”的参考
        more = {"网站权威": ["很低", "低", "一般", "高", "很高"][auth]} if isinstance(auth, int) and 0 <= auth <= 4 else {}
        if i in same:
            more["同源"] = "是"
        out.append(material(f'{str(r.get("title") or "")[:200]}\n{r.get("snippet") or ""}\n链接：{r.get("url", "")}',
                            来源=site or host or "未知", 日期=_date_key(r) or "无", **more))
    tail = "" if engine in ("Tavily", "DeepSeek", "缓存") else (
        f"\n（这次用的是{engine}，结果没有发布日期：别把它们当成“最近”的事，需要日期就 read_url 打开看）")
    return "\n".join(out) + tail


def research_budget(g: dict, depth: str, qtype: str) -> tuple[int, float, str]:
    """21.0 力度：按问题类型给轮数 / 秒数 / 快深（prompts.TYPES）；没给类型就按判断层的 quick / deep 和老设置。"""
    t = P.TYPES.get(qtype or "")
    if t:
        _, _, _, _, dep, r, sec = t
        if depth == "deep" and dep == "quick" and qtype not in ("fact", "calc"):
            dep, r, sec = "deep", max(r, 3), max(sec, 30)          # 判断层觉得要深查的，就深一点
        scale = float(g.get("agent_quick_seconds", 15)) / 15 if dep == "quick" else float(g.get("agent_deep_seconds", 40)) / 40
        return r, round(sec * scale, 1), dep
    deep = depth == "deep"
    return (int(g.get("agent_deep_rounds", 4) if deep else g.get("agent_quick_rounds", 2)),
            float(g.get("agent_deep_seconds", 40) if deep else g.get("agent_quick_seconds", 15)),
            "deep" if deep else "quick")


def time_window(after, before) -> tuple[str, str] | None:
    """判断层给的 after / before（YYYY-MM-DD）→ (起, 止)；格式不对的丢掉。"""
    def ok(x):
        x = str(x or "").strip()[:10]
        return x if re.fullmatch(r"20\d\d-\d\d-\d\d", x) else ""
    a, b = ok(after), ok(before)
    return (a, b) if a or b else None


def window_text(w: tuple[str, str] | None) -> str:
    if not w:
        return ""
    a, b = w
    return f"（时间范围：{a or '不限'} 到 {b or '现在'}；搜的时候按这个填 days，旧的不能当成这段时间的事）"


def stale_check(d: dict, w: tuple[str, str] | None) -> dict:
    """20.1 简报的“信息截至”比要的时间段还早：标出来，让她说“这是 x 号的信息”。"""
    if not w or not w[0]:
        return d
    asof = str(d.get("as_of") or "")[:10]
    if re.fullmatch(r"20\d\d-\d\d-\d\d", asof) and asof < w[0]:
        extra = f"查到的信息只到 {asof}，比要问的 {w[0]} 之后还早：说的时候讲明是 {asof} 的情况，之后的不知道"
        d["unknown"] = (str(d.get("unknown") or "") + "；" + extra).strip("；")
        if d.get("confidence") == "high":
            d["confidence"] = "medium"
    return d


def _point_text(x) -> str:
    if isinstance(x, dict):
        return str(x.get("text") or "").strip()
    return str(x or "").strip()


CONF = {"高": "high", "中": "medium", "低": "low", "high": "high", "medium": "medium", "low": "low"}
MAJOR = re.compile(r"退役|转会|离队|加盟|去世|逝世|离世|塌房|被捕|官宣|解散|停更|封号|跑路|倒闭|涨价|降价|暴涨|暴跌|夺冠")


def close_json(text: str) -> str:
    """25.1 交卷的 JSON 被截断（深查带思考，max_tokens 被思考吃掉一大半；10-27 羽毛球那题整份简报只剩 400 字原文）：
    退回到最后一个完整的值，把没关的引号、括号补上。"""
    i = text.find("{")
    if i < 0:
        return ""
    s = text[i:]
    stack, in_str, esc, cut = [], False, False, 0
    for k, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if stack:
                stack.pop()
            if not stack:
                return s[:k + 1]
            cut = k + 1
        elif ch == ",":
            cut = k
    if not stack:
        return s
    body = s[:cut].rstrip().rstrip(",")
    # 补括号：重新数一遍到 body 结尾还开着的
    stack, in_str, esc = [], False, False
    for ch in body:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    return body + "".join(reversed(stack))


BRIEF_KEYS = ("answer_points", "answer_short", "claims", "premise", "answerable", "verdict")


def _brief_json(text: str):
    """研究员交上来的字 → 一个对象：照常读；读不出来把没收尾的括号补上再读；还不行就只把那句结论捞出来。"""
    from aigroup.chat.plan import lenient_json
    d = lenient_json(text or "")
    if not isinstance(d, dict) or not any(k in d for k in BRIEF_KEYS):
        try:
            d2 = json.loads(close_json(re.sub(r"```(?:json)?", "", text or "")))
            if isinstance(d2, dict):
                d = d2
        except ValueError:
            m = re.search(r'"answer_short"\s*:\s*"((?:[^"\\]|\\.)*)"', text or "")
            if m:
                d = {"answer_short": json.loads(f'"{m.group(1)}"'), "confidence": "low"}
    return d


def _brief_claims(d: dict) -> None:
    """一条条说法（各带来源和置信度）收干净；没有说法的（老版本）用 answer_points。就地改 d。"""
    claims = []
    for c in (d.get("claims") or []) if isinstance(d.get("claims"), list) else []:
        if isinstance(c, dict) and str(c.get("text") or "").strip():
            srcs = [x for x in (c.get("sources") or []) if isinstance(x, dict)][:4]
            claims.append({"text": str(c["text"]).strip()[:200], "sources": srcs,
                           "confidence": CONF.get(str(c.get("confidence") or "").strip(), "medium")})
    d["claims"] = claims[:6]
    if not claims:
        pts = d.get("answer_points") or []
        pts = pts if isinstance(pts, list) else [pts]
        d["points"] = [p if isinstance(p, dict) else {"text": str(p)} for p in pts if _point_text(p)][:6]
        d["answer_points"] = [_point_text(p) for p in d["points"]]
        return
    d["points"] = [{"text": c["text"], "conf": c["confidence"], "n_src": len(c["sources"])} for c in claims]
    d["answer_points"] = [c["text"] for c in claims]
    if not d.get("sources"):
        seen, srcs = set(), []
        for c in claims:
            for x in c["sources"]:
                k = (x.get("site") or "", x.get("date") or "")
                if k not in seen:
                    seen.add(k)
                    srcs.append({"site": x.get("site") or "", "date": x.get("date") or "", "title": ""})
        d["sources"] = srcs[:6]
    if not d.get("confidence"):
        order = ["low", "medium", "high"]
        d["confidence"] = order[max(order.index(c["confidence"]) for c in claims[:2])]


def _brief_lists(d: dict) -> None:
    """说法不一样的、辟谣的、没查到的、可以补充的、假设、事实：各自收成干净的列表。就地改 d。"""
    conf = d.get("conflicts") if isinstance(d.get("conflicts"), list) else d.get("conflict")
    d["conflict"] = [c for c in (conf or []) if isinstance(c, dict) and c.get("sides")][:3]
    d["counter"] = [str(x).strip() for x in (d.get("counter") or []) if str(x).strip()][:3] \
        if isinstance(d.get("counter"), list) else ([str(d["counter"])] if d.get("counter") else [])
    d["counter"] = [x for x in d["counter"] if not DODGE_CALL.search(x)]     # 25.1 “没有权威复盘、不支持点名”不是辟谣
    unk = d.get("unknowns")
    if isinstance(unk, list) and unk:
        d["unknown"] = "；".join(str(x) for x in unk if str(x).strip())[:200]
    for k in ("followups", "assumptions"):
        d[k] = [str(x).strip()[:80] for x in (d.get(k) or []) if str(x).strip()][:4] if isinstance(d.get(k), list) else []
    d["facts"] = [f for f in (d.get("facts") or []) if isinstance(f, dict) and f.get("entity") and f.get("value")][:5] \
        if isinstance(d.get("facts"), list) else []


def parse_brief(text: str) -> dict:
    """研究员交的 JSON → 简报。21.0 第 3 版：一句结论 + 一条条说法（各带来源和置信度）+ 冲突 / 辟谣 / 没查到 / 假设 / 可补充；
    20.1 第 2 版（answer_points + conflict + answerable）和更老的也认。返回里总有 answer_points（字符串列表）给老代码和小屋用。"""
    d = _brief_json(text)
    if not isinstance(d, dict) or not any(k in d for k in BRIEF_KEYS):
        t = (text or "").strip()
        return {"answer_points": [t[:400]] if t else [], "premise": "", "as_of": "", "sources": [],
                "confidence": "low", "unknown": "" if t else "没查到", "conflict": [], "counter": [], "facts": [],
                "answerable": bool(t), "points": [], "claims": [], "answer_short": "", "followups": [], "assumptions": []}
    _brief_claims(d)
    d["answer_short"] = str(d.get("answer_short") or "").strip()[:160]
    if d["answer_short"] and not d["answer_points"]:
        d["answer_points"] = [d["answer_short"]]
    d["confidence"] = CONF.get(str(d.get("confidence") or "").strip(), d.get("confidence") or "medium")
    _brief_lists(d)
    d["verdict"] = parse_verdict(d.get("verdict"))
    if d["verdict"] and not d["answer_points"]:
        d["answer_points"] = [d["verdict"]["call"]]
    ans = d.get("answerable")
    d["answerable"] = not (ans is False or str(ans).lower() in ("false", "no", "0")) or bool(d.get("premise"))
    if not d["answer_points"] and not d.get("premise"):
        d["answerable"] = False
    return d


DODGE_CALL = re.compile(r"无法判断|不(敢|好|能)(判断|下结论|点名|说)|没有(权威|专业|现成)|查不到.{0,6}(评分|复盘)|不支持点名")


def parse_verdict(v) -> dict:
    """25.1 判断题 / 选购题的“她自己的判断”：{call, why[{point, data, src}], against, confidence, change_if, assume}；
    没有、或者 call 本身就是在躲（“无法判断”）→ {}。"""
    if not isinstance(v, dict):
        return {}
    call = str(v.get("call") or "").strip()[:120]
    if not call or DODGE_CALL.search(call):
        return {}
    why = []
    for w in v.get("why") or [] if isinstance(v.get("why"), list) else []:
        if isinstance(w, dict) and str(w.get("point") or w.get("data") or "").strip():
            why.append({"point": str(w.get("point") or "").strip()[:80], "data": str(w.get("data") or "").strip()[:100],
                        "src": str(w.get("src") or "").strip()[:40]})
        elif isinstance(w, str) and w.strip():
            why.append({"point": w.strip()[:80], "data": "", "src": ""})
    return {"call": call, "why": why[:3], "against": str(v.get("against") or "").strip()[:100],
            "confidence": CONF.get(str(v.get("confidence") or "").strip(), "medium"),
            "change_if": str(v.get("change_if") or "").strip()[:80], "assume": str(v.get("assume") or "").strip()[:80]}


NUM = re.compile(r"\d+(?:\.\d+)?")


def verify_verdict(d: dict, tool_text: str) -> int:
    """25.1 判断的依据得是真拿到的：why 里的数字在这次工具结果里都找不到的那条删掉（编的数据比不判断更糟）；
    一条有数字的依据都不剩、又没有别的依据 → 把握降到“低”。返回删了几条。"""
    v = d.get("verdict") or {}
    if not v or not tool_text:
        return 0
    keep, n = [], 0
    for w in v.get("why") or []:
        nums = [x for x in NUM.findall(w.get("data") or "") if len(x.replace(".", "")) >= 1 and x not in ("0", "1", "2")]
        if nums and not any(x in tool_text for x in nums):
            n += 1
            continue
        keep.append(w)
    v["why"] = keep
    if not keep:
        v["confidence"] = "low"
    return n


def single_source_major(d: dict) -> list[str]:
    """21.0 重大消息（退役、转会、去世……）只有一个来源的那几条说法。依据：Is Deep Research Reliable?（2026-07）：
    一篇误导文档就让深度研究 54.7% 采信错误结论 → 这种说法要降置信度、要反搜辟谣。"""
    out = []
    for c in d.get("claims") or []:
        if MAJOR.search(c.get("text") or "") and len({(x.get("site") or "") for x in c.get("sources") or []}) < 2:
            out.append(c["text"])
    return out


def verify_citations(d: dict, tool_text: str) -> int:
    """21.1 引用核对：说法后面的来源，网站名或原文摘要得在这次真搜到 / 读到的结果里出现过；对不上的删掉，
    一条说法的来源全删光了就降到“低”。返回删了几个。（深度研究评测：编造引用、计划漂移是最常见的失败）"""
    if not tool_text:
        return 0
    low = tool_text.lower()
    n = 0
    for c in d.get("claims") or []:
        keep = []
        for x in c.get("sources") or []:
            site = str(x.get("site") or "").strip().lower()
            quote = re.sub(r"\s+", "", str(x.get("quote") or ""))
            ok = (site and (site in low or site.replace("www.", "") in low)) or (len(quote) >= 6 and quote[:8] in re.sub(r"\s+", "", tool_text))
            if ok or (not site and not quote):
                keep.append(x)
            else:
                n += 1
        if c.get("sources") and not keep:
            c["confidence"] = "low"
        c["sources"] = keep
    if n and d.get("claims"):
        d["points"] = [{"text": c["text"], "conf": c["confidence"], "n_src": len(c["sources"])} for c in d["claims"]]
    return n


# 45.0 “核实”类的研究目标；群友自己打的字里有没有在问真假、问出处（没人问就不去核实，见 _unasked_check）
VERIFY_RX = re.compile(r"核实|属实|真假|是真是假|是不是真")
DOUBT_RX = re.compile(r"真的假的|真假|真的[吗么嘛？?]|是真的|是真是假|真有|假的|是不是|有这[回种]?事|靠谱|可信|谣|[pP]的|出处|来源|原图|哪来的|哪里的|是哪|在哪|"
                      r"谁[说发做拍画]的|是谁|[啥什]么?梗|[啥什]么?情况|怎么回事|查[查一下]|[？?]")
DEBUNK = re.compile(r"辟谣|澄清|否认|不实|谣言|造谣|假消息")
NOT_DEBUNK = re.compile(r"(未|没|没有|尚无|非|不是)[^，。；：]{0,10}(辟谣|澄清|否认)")


def _debunk(x) -> bool:
    return bool(DEBUNK.search(NOT_DEBUNK.sub("", str(x or ""))))


def debunked(d: dict) -> bool:
    """45.0 反证里真有人辟谣 / 否认了。“未查到明确辟谣”“数据和官方不符”这种是保留意见，不算——
    11-01 以来 23 条反证里真有人否认的只有 1 条，以前一律让她“就说被辟谣了”。"""
    return any(_debunk(x) for x in d.get("counter") or [])


def _brief_say(d: dict) -> list[str]:
    """这份简报该怎么说：前提错了先纠、有判断就把判断说出来、说法不一样时两边都提、没查到就照实说……"""
    v = d.get("verdict") or {}
    say = []
    if d.get("premise"):
        say.append(P.BRIEF_SAY["premise"])
    if v:
        say.append(P.BRIEF_SAY["verdict"])
        if v.get("confidence") == "low":
            say.append(P.BRIEF_SAY["verdict_low"])
    if d.get("answerable") is False and not d.get("premise") and not v:
        say.append(P.BRIEF_SAY["unanswerable"])
    for c in d.get("conflict") or []:
        t = str(c.get("type") or "口径不同")
        if t in P.BRIEF_SAY and P.BRIEF_SAY[t] not in say:
            say.append(P.BRIEF_SAY[t])
    if d.get("counter"):
        say.append(P.BRIEF_SAY["counter" if debunked(d) else "caveat"])
    if d.get("single_major"):
        say.append(P.BRIEF_SAY["single"])
    if (str(d.get("confidence") or "") == "low" or (d.get("unknown") and d.get("answerable") is not False)) and not v:
        say.append(P.BRIEF_SAY["low"])
    if d.get("answer_short") or d.get("followups"):
        say.append(P.BRIEF_SAY["followups"])
    return say


def _verdict_lines(v: dict, word: dict) -> list[str]:
    """她看了数据以后的判断：判断、依据、另一种看法、按什么挑的、看到什么会改判。"""
    return [f"你看了数据以后的判断：{v['call']}{word.get(v.get('confidence'), '')}",
            *(f"  依据：{w['point']}" + (f"（{w['data']}）" if w.get("data") else "") for w in v.get("why") or []),
            *([f"  另一种看法：{v['against']}"] if v.get("against") else []),
            *([f"  你是按这个挑的：{v['assume']}"] if v.get("assume") else []),
            *([f"  看到这些会改判：{v['change_if']}"] if v.get("change_if") else [])]


def brief_block(goal: str, d: dict, fresh: bool = True, asked: bool = False) -> str:
    """简报 → 放进她提示词里的一段。21.0：先给一句结论，再给一条条说法（标把握），再冲突 / 辟谣 / 没查到，最后告诉她这次怎么说。"""
    head = (f"# 你刚在手机上查了一下：{goal}" if fresh else f"# 你刚才查过的（还记得）：{goal}")
    if d.get("as_of"):
        head += f"（信息截至 {d['as_of']}）"
    lines = [head]
    if d.get("premise"):
        lines.append(f"前提：{d['premise']}")
    if d.get("answer_short"):
        lines.append(f"结论：{d['answer_short']}")
    word = {"high": "", "medium": "（大概）", "low": "（不太确定）"}
    if d.get("claims"):
        def _one(c):                             # 30.2 只有一家来源这么说：标出来，别拿去纠正别人
            sites = {str(s.get("site") or "").strip().lower() for s in (c.get("sources") or []) if isinstance(s, dict)}
            if any(k in x for x in sites for k in ("赛事数据接口", "直播吧", "腾讯", "vlr", "liquipedia")):
                return ""                         # 34.1 赛程比分来自结构化数据接口：一家就够，不算“只有一家这么说”
            return "（只有一家这么说）" if len(sites - {""}) == 1 and c.get("confidence") == "high" else ""
        lines += [f"- {c['text']}{word.get(c['confidence'], '')}{_one(c)}" for c in d["claims"]]
    else:
        lines += [f"- {p}" for p in d.get("answer_points") or []]
    if not d.get("answer_points") and not d.get("premise"):
        lines.append("- （什么都没查到）")
    for c in d.get("conflict") or []:
        sides = "；".join(str(x.get("say") or "") for x in c.get("sides") or [] if isinstance(x, dict))
        if sides:
            lines.append(f"说法不一样（{c.get('type') or '口径不同'}）：{sides}")
    for x in d.get("counter") or []:
        lines.append(f"{'辟谣 / 反证' if _debunk(x) else '要留神的'}：{x}")
    if d.get("unknown"):
        lines.append(f"没查到 / 不确定：{d['unknown']}")
    if d.get("followups"):
        lines.append("被追问时可以补：" + "；".join(d["followups"]))
    conf = {"high": "比较有把握", "medium": "大概对", "low": "把握不大"}.get(str(d.get("confidence") or ""), "")
    if conf:
        lines.append(f"把握：{conf}")
    v = d.get("verdict") or {}
    if v:
        lines += _verdict_lines(v, word)
    srcs = [s for s in (d.get("sources") or []) if isinstance(s, dict)][:4]
    if srcs:
        lines.append("来源：" + "；".join(f"{s.get('site') or s.get('title', '')[:20]}"
                                         f"{'（' + str(s.get('date')) + '）' if s.get('date') else ''}" for s in srcs))
    say = _brief_say(d)
    if say:
        lines.append("这次怎么说：" + "；".join(say) + "。")
    lines.append(P.BRIEF_HOWTO)
    if asked and fresh and (d.get("answer_points") or d.get("premise")):
        lines.append(P.BRIEF_ASKED)               # 40.0 被叫去查的：查到的要说出来，别缩成一句评语
    return clean_external("\n".join(lines))       # 42.1 模型会照抄网页上的字：拿给她看之前再洗一道


_ANCHOR_STOP = {"vs", "bo", "bo1", "bo3", "bo5"}


def goal_anchors(text: str) -> set[str]:
    """30.4 一个问题“说的是谁”的硬标记：字母词（队名、赛事、游戏）和数字（日期、届数）。"""
    out = {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", text or "")} - _ANCHOR_STOP
    return out | set(re.findall(r"\d+", text or ""))


def goal_head(goal: str) -> str:
    """30.4 研究目标冒号前那半句（“判断 xx 谁能赢”），后半句“要看哪些方面”每次都差不多，不拿来比。"""
    head = re.split(r"[：:]", goal or "", maxsplit=1)[0]
    return head if len(head.strip()) >= 4 else (goal or "")


# 看起来是在问一件“可以查到”的事（先用它粗筛，真要不要查再让后台模型判断）
ASK_RE = re.compile(r"(是什么|是啥|啥是|什么是|是谁|谁是|什么意思|啥意思|讲了什么|讲的什么|讲什么|讲啥|说的是什么|"
                    r"好看吗|好玩吗|值得|怎么样|咋样|多少钱|几号|哪天|什么时候|啥时候|上线|发售|更新了|最新|新闻|比分|"
                    r"赛程|结果|攻略|配置|推荐|介绍一下|科普|总结一下|查一下|查查|搜一下|搜搜|百度一下|知道.{1,12}吗|听说过)")
DECIDE_PROMPT = """你帮一个在群里聊天的人判断：下面这几句里，有没有她需要先上网查一下才能接得住的事
（作品、游戏、比赛、新闻、人物、地点、概念、书讲了什么、某样东西多少钱 / 什么时候出……）。
闲聊、问她自己的事、问群里某个人的事、表情和玩笑都不用查。
只输出 JSON：{"need": true 或 false, "query": "要搜的关键词（6~20 个字，像在搜索框里打的）"}

群聊：
"""
LEARN_PROMPT = """把下面搜到的内容整理成一条“她记住的知识”，以后聊到时能用。只写确定的事实，别编，别写网址。
只输出 JSON：{"topic": "话题（2~12 个字）", "keys": ["聊到时会出现的关键词", "…（2~5 个，越具体越好）"],
"summary": "一两句话说清楚（不超过 90 个字）"}

搜的是：%s
搜到的：
%s"""


def clean_query(text: str, names: list[str]) -> str:
    t = re.sub(r"\[[^\]]*\]", " ", text or "")
    t = re.sub(r"@\S+", " ", t)
    for n in sorted(names or [], key=len, reverse=True):
        if n:
            t = t.replace(n, " ")
    t = re.sub(r"(你知道|你听说过|有人知道|谁知道|请问|问一下|话说|那个|就是|吗|呢|啊|呀|吧|哈+|？|\?|！|!|，|,|。)", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:30]


class AgentMixin:
    # ---------------- 开关和限额 ----------------
    def agent_on(self, gid: int) -> bool:
        llm = self.brain.llm
        return bool(self.gk(gid).get("agent", False)) and hasattr(llm, "tool_profiles") and bool(llm.tool_profiles())

    async def topic_watch(self, gid: int, force: bool = False) -> list[str]:
        """30.0 群里这几天一直在聊、还会有新进展的事（一项正在进行的比赛、在找的工作、在追的番、在等的发布……）：
        每天看一次是哪一两件，各查一次最新进展，记进账本（之后被问到不用现查，也不会把旧消息当新的说）。
        不写死领域：从她这一周查过的问题和群里三天的聊天里让模型挑。每天最多 topic_watch_max 件。"""
        key = f"topic_watch_{gid}_{self.brain.now():%Y-%m-%d}"
        if (not force and self.db.get(key)) or not self.gk(gid).get("topic_watch", True) or not self.agent_on(gid):
            return []
        self.db.set(key, True)
        week = time.time() - 7 * 86400
        goals = [str(x.get("goal") or "")[:80] for x in (self.db.get("agent_log") or [])
                 if isinstance(x, dict) and int(x.get("gid") or 0) == gid and float(x.get("ts") or 0) > week][-20:]
        rows = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>? "
                                    "AND content NOT LIKE '[%' ORDER BY id DESC LIMIT 80", (gid, time.time() - 3 * 86400)).fetchall()
        chat = " / ".join(str(r["content"] or "")[:40] for r in reversed(rows))[:2400]
        if len(goals) + len(rows) < 8:
            return []
        n = int(self.gk(gid).get("topic_watch_max", 2) or 0)
        prompt = (f"这是一个朋友群。下面是群里这几天的聊天（节选）和群里的 AI 群友这一周查过的问题。挑出群里这几天一直在聊、"
                  f"接下来还会有新进展、值得每天看一眼的事（最多 {n} 件）：比如一件还没结果的事（在等的发布、在投的岗位方向）、正在追的连载、"
                  "一项正在进行的赛事。必须是群友（不是 AI）最近一天自己还在聊的；只是一次性聊过、问过的不算；没有就返回空列表。\n"
                  "每件写：topic（几个字）、query（今天去搜什么，具体到能搜到最新进展，比如“S16 世界赛 今天 赛果 下一轮对阵”）。\n\n"
                  "# 查过的问题\n" + "\n".join(f"- {g}" for g in goals) + f"\n\n# 聊天节选（从早到晚）\n{chat}\n\n"
                  '只输出 JSON：{"topics": [{"topic": "...", "query": "..."}]}')
        d = await self.brain.llm.json([{"role": "user", "content": prompt}], default={}, role="helper")
        picked = []
        day24 = " ".join(str(r["content"] or "") for r in self.db.conn.execute(
            "SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>?", (gid, time.time() - 86400)))
        hist = dict(self.db.get(f"topic_watch_hist_{gid}") or {})
        today_s = f"{self.brain.now():%Y-%m-%d}"
        for t in ((d.get("topics") if isinstance(d, dict) else None) or [])[:n]:
            if not isinstance(t, dict) or not str(t.get("query") or "").strip():
                continue
            q, topic = str(t["query"]).strip()[:80], str(t.get("topic") or "").strip()[:20]
            grams = {topic[i:i + 2] for i in range(max(0, len(topic) - 1))}
            if self.gk(gid).get("topic_watch_strict", True) and not any(x in day24 for x in grams if x.strip()):
                log.info("群 %s 跟进「%s」：最近一天群友没聊，不跟", gid, topic)    # 33.0
                continue
            days = sorted(set(hist.get(topic) or []))[-3:]
            if self.gk(gid).get("topic_watch_strict", True) and len(days) >= 3:
                log.info("群 %s 跟进「%s」：已经连跟 3 天，停", gid, topic)          # 33.0
                continue
            hist[topic] = (days + [today_s])[-5:]
            try:
                await self._agent_research(gid, q, "quick", False, question=topic or q, qtype="recent")
                picked.append(topic or q)
            except Exception as e:  # noqa: BLE001
                log.info("群 %s 跟进「%s」出错：%s", gid, topic, e)
        self.db.set(f"topic_watch_hist_{gid}", hist)
        if picked:
            log.info("群 %s 每天跟进：%s", gid, "、".join(picked))
            self.db.set(f"topic_watch_last_{gid}", {"ts": time.time(), "topics": picked})
        return picked

    def _agent_day_key(self, gid: int) -> str:
        return f"agent_n_{gid}_{self.brain.now():%Y-%m-%d}"

    def _agent_log(self, rec: dict):
        logs = self.db.get("agent_log") or []
        logs = ([rec] + [x for x in logs if isinstance(x, dict)])[:60]
        self.db.set("agent_log", logs)

    def _briefs(self, gid: int) -> list[dict]:
        bs = self.db.get(f"agent_briefs_{gid}") or []
        return [b for b in bs if isinstance(b, dict) and time.time() - float(b.get("ts", 0)) < 6 * 3600]

    def _similar_brief(self, gid: int, goal: str, minutes: float = 30) -> dict | None:
        """24.0 半小时内查过同一件事的简报。
        30.4 只认“几乎一样的问题”：模型看过“最近查过的”还要查，说明它觉得不够用。
        以前按字重合 >=0.5 / 实体词重合 >=0.6 算，同一个模板写的问题（“判断…谁能赢：再看近期战绩、选手状态…”）全被当成同一件，
        问完 A 比赛再问 B 比赛（换了项目、换了队），拿到的还是 A 的简报，她只好说“超纲了 / 没看过”。
        现在：新问题里的字母词和数字（队名、赛事、日期）都要在旧问题里出现过，而且“判断 xx”那半句（冒号前）字二元组重合 >=0.8。"""
        from aigroup.chat.plan import bigram_overlap
        a = goal_anchors(goal)
        for b in self._briefs(gid):
            if time.time() - float(b.get("ts") or 0) > minutes * 60 or not (b.get("brief") or {}).get("answer_points"):
                continue
            og = str(b.get("goal") or "")
            if a <= goal_anchors(og) and bigram_overlap(goal_head(goal), goal_head(og)) >= 0.8:
                return b
        return None

    def _save_brief(self, gid: int, goal: str, d: dict):
        bs = [{"goal": goal, "ts": time.time(), "brief": d}] + self._briefs(gid)
        self.db.set(f"agent_briefs_{gid}", bs[:5])

    def ledger(self):
        lg = getattr(self, "_ledger", None)
        if lg is None:
            from aigroup.memory.ledger import Ledger
            lg = self._ledger = Ledger(self.db, (self.cfg.get("net") or {}).get("ledger_ttl"))
        return lg

    def ledger_write(self, gid: int, d: dict) -> int:
        if not self.gk(gid).get("ledger", True):
            return 0
        try:
            return self.ledger().write(gid, d)
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：记账本出错：%s", gid, e)
            return 0

    def ledger_block(self, gid: int, text: str) -> str:
        if not self.gk(gid).get("ledger", True):
            return ""
        try:
            return self.ledger().block(gid, text, self.cfg.tz)
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：翻账本出错：%s", gid, e)
            return ""

    def _now_text(self) -> str:
        now = self.brain.now()
        return f"{now:%Y-%m-%d %H:%M} 星期{P.WEEK[now.weekday()]}"

    # 24.0 “想一想”之前先用规则筛：线上 146 次里只有 29 次真的要查 / 设提醒，其余每次白花 1~2 秒和一次调用
    NEED_RX = re.compile(r"[？?]|吗|多少|几[点号个天岁]|啥|什么|怎么|咋|哪|谁|是不是|有没有|能不能|会不会|查|搜|提醒|叫我|记得叫|闹钟|"
                         r"最新|新闻|比赛|赛程|比分|战绩|排名|夺冠|赢|输|首发|转会|退役|价格|多少钱|天气|下雨|温度|上线|发布|更新|版本|"
                         r"明天|后天|今晚|周[一二三四五六日天末]|下周|\d|BV|bv|b23|http|链接|视频|UP主|up主|"
                         r"评价|押|预测|分析|说说|讲讲|出处|哪来的|真的假的|对位|赛|局|战队|选手|英雄联盟|LPL|LCK|KPL|瓦|无畏|活动|截图", re.I)

    def agent_needed(self, gid: int, texts: list[str]) -> bool:
        """这批新消息里有没有可能要查资料 / 设提醒的信号（问句、时间、数字、比赛、价格、链接……）。没有就不调“想一想”。"""
        if not self.gk(gid).get("agent_prefilter", True):
            return True
        joined = " ".join(str(t or "") for t in texts)
        return bool(self.NEED_RX.search(joined))

    def agent_needed_ctx(self, gid: int, texts: list[str], mentioned: bool) -> bool:
        """被叫到时多看几句上下文（“@你 评价一下”本身没信号，前面在聊比赛）。"""
        if self.agent_needed(gid, texts):
            return True
        if not mentioned:
            return False
        if self._st(gid).taking(time.time()):             # 45.0 他应了她要帮的忙：光一个“好”也得去办
            return True
        ctx = [str(r["content"] or "") for r in self._rows(gid, 8) if r["role"] == "user"]
        return self.agent_needed(gid, ctx)

    def agent_skip_block(self, gid: int) -> str:
        """没调“想一想”时：半小时内刚查过的简报和账本里还有效的照样给她（和模型说“不用办事”时一样）。"""
        users = [r for r in self._rows(gid, 12) if r["role"] == "user"]
        recent_text = " ".join(str(r["content"] or "") for r in users[-4:])
        led = self.ledger_block(gid, recent_text)
        recent = self._briefs(gid)
        if recent and time.time() - recent[0]["ts"] < 30 * 60:
            return brief_block(recent[0]["goal"], recent[0]["brief"], fresh=False) + ("\n\n" + led if led else "")
        return led

    # ---------------- 入口：说话前先想一想 ----------------
    async def agent_think(self, gid: int, mentioned: bool, who: str = "", trigger=None) -> str | None:
        """返回放进提示词的一段（可能是空字符串：什么都不用办）；出错返回 None（调用方退回老办法）。"""
        rows = list(self._rows(gid, 12))
        users = [r for r in rows if r["role"] == "user"]
        if not users:
            return ""
        asker = users[-1]
        if trigger:
            hit = next((r for r in reversed(users) if r["qq_msg_id"] == trigger), None)
            asker = hit or asker
        recent = self._briefs(gid)
        rec_txt = "\n".join(f"- {b['goal']}（{int((time.time() - b['ts']) / 60)} 分钟前）" for b in recent[:3]) or "（没有）"
        recent_text = " ".join(str(r["content"] or "") for r in users[-4:])
        led = self.ledger_block(gid, recent_text)          # 20.2 账本里还有效的：够答就不用再查
        if led:
            rec_txt += "\n" + led
        deep_on = hasattr(self, "deep_on") and self.deep_on(gid)
        reports = self.deep_sessions(gid) if deep_on else []      # 40.0 一天内认真查过的报告
        if deep_on and (reports or self.deep_running(gid)):
            rec_txt = (self.deep_recent_text(gid) + "\n" + rec_txt).strip()
        focus = (f"{'有人在叫她，' if mentioned else '她想接一句，'}最新一条是 {asker['name']} 说的。"
                 f"说这句话的人（“我”）是：{asker['name']}")
        task = self._st(gid).taking(time.time())
        if task:                                          # 45.0 12-22 “帮我查吧”被当成半开玩笑，从头到尾没查
            focus += (f"\n注意：她刚说过「{task['offer']}」，{task['name']}应了（「{task['text']}」）。这不是玩笑，是真的在让她去办："
                      "上网查得到的（公司、招聘、价格、店、名单、流程……）就调 research，depth 用 deep，goal 把她说要帮的那件事和他前后说的条件都写进去；"
                      "上网办不了的（替他投简历、替他打电话）才回“无”。")
        try:
            gname = await self.group_name(gid)
        except Exception:  # noqa: BLE001
            gname = "群"
        # 24.0 system 里不放时间（每分钟都变，整段缓存都命不中）：时间挪到最后
        msgs = [{"role": "system", "content": P.ROUTER_SYSTEM.format(name=self.brain.persona.name, group=gname)},
                {"role": "user", "content": P.ROUTER_USER.format(transcript=self.transcript(gid, 12), recent=rec_txt,
                                                                 focus=focus, now=self._now_text())}]
        t0 = time.time()
        try:
            m = await self.brain.llm.chat_tools(msgs, P.ROUTER_TOOLS + ([P.REPORT_TOOL] if reports else []), role="helper",
                                                thinking=False, max_tokens=500)
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：判断要不要办事失败：%s", gid, e)
            return None
        calls = [tc for tc in m.get("tool_calls") or [] if mentioned or not self._unasked_check(gid, tc, users)]
        if not calls:
            tlog.info("群 %s 想一想：不用办事（%.1fs）", gid, time.time() - t0)
            hit = self.deep_match(gid, str(asker["content"] or "")) if (reports and mentioned) else None
            if hit is not None:                           # 40.0 被叫到、话里提到了认真查过的那件事：报告给她
                from aigroup.agent.deep import deep_block
                return deep_block(hit, fresh=False) + ("\n\n" + led if led else "")
            if recent and time.time() - recent[0]["ts"] < 30 * 60:
                return brief_block(recent[0]["goal"], recent[0]["brief"], fresh=False) + ("\n\n" + led if led else "")
            return led
        from aigroup.agent.loop import parse_args
        acts, researches, reused_l = [], [], []
        n_par = max(1, int(self.gk(gid).get("agent_parallel", 2) or 1))
        for tc in calls:
            name, args = tc["function"]["name"], parse_args(tc["function"].get("arguments"))
            tlog.info("群 %s 想一想：%s %s", gid, name, json.dumps(args, ensure_ascii=False)[:120])
            if name == "use_report" and reports:          # 40.0 追问认真查过的事：照报告答
                from aigroup.agent.deep import deep_block
                try:
                    k = max(1, min(len(reports), int(args.get("which") or 1)))
                except (TypeError, ValueError):
                    k = 1
                blk = deep_block(reports[k - 1], fresh=False)
                if blk not in reused_l:
                    reused_l.append(blk)
                continue
            if name == "research" and str(args.get("depth") or "") == "report" and str(args.get("goal") or "").strip():
                ask = str(args.get("ask") or "").strip()[:80]
                if ask and deep_on and mentioned and self.deep_may_ask(gid, int(asker["user_id"] or 0)):
                    # 41.0 题目缺了查不下去的东西：先问他一句（同一个人 15 分钟里只问一次），不开始查、不占今天的次数
                    from aigroup.agent.deep import deep_ask_block
                    reused_l.append(deep_ask_block(str(args["goal"]).strip()[:160], ask))
                    self._spawn(self.deep_ask_wait(gid, str(args["goal"]).strip()[:160], dict(asker)))    # 他不接话也不干等
                    continue
                blk = self.deep_start(gid, str(args["goal"]).strip()[:160], dict(asker), mentioned) if deep_on else None
                if blk is not None:                       # 40.0 认真查：后台跑，这一轮她先回一句
                    reused_l.append(blk)
                    continue
                args = {**args, "depth": "deep"}          # 接不了（没开 / 到上限 / 不是有人让查的）：退回普通的深查
            if name == "research" and len(researches) < n_par and str(args.get("goal") or "").strip():
                # 30.1 一次要查两件（“核实截图”+“判断有没有诚意”）：两件一起查，以前只查第一件
                same = self._similar_brief(gid, str(args.get("goal") or ""))
                if same is not None:                      # 24.0 半小时内刚查过同一件事：直接用那份简报，不再查一遍
                    log.info("群 %s：「%s」%d 分钟前刚查过，直接用", gid, same["goal"][:30], (time.time() - same["ts"]) / 60)
                    reused_l.append(brief_block(same["goal"], same["brief"], fresh=False))
                else:
                    researches.append(args)
            elif name == "reminder_set":
                acts.append(self.remind_set(gid, args, int(asker["user_id"]), asker["name"]))
            elif name == "reminder_list":
                acts.append(self.remind_list(gid))
            elif name == "reminder_cancel":
                acts.append(self.remind_cancel(gid, args, int(asker["user_id"] or 0)))      # 42.1 只有设的人、本人和管理员能取消
        if researches and reports and mentioned:
            # 41.0 追问补查：他追问的是认真查过的那件事，路由又要再查一点 → 报告也给她（没给的话补上），
            # 补查的题目里写明“报告里有的不用再查”——以前这种追问只拿到新查的那一小块，报告里现成的答不上
            from aigroup.agent.deep import DEEP_ASK, deep_block
            had = next((b for b in reused_l if "认真查过的（报告还在" in b), None)
            hit = None if had or any(DEEP_ASK in b for b in reused_l) else self.deep_match(gid, str(asker["content"] or ""))
            if hit is not None:
                reused_l.insert(0, deep_block(hit, fresh=False))
            if had or hit is not None:
                title = ((hit or {}).get("report") or {}).get("title") or (hit or {}).get("goal") or "之前那份报告"
                for r in researches:
                    r["goal"] = (str(r.get("goal") or "").strip()[:100]
                                 + f"（接着之前认真查过的《{str(title)[:20]}》追问的：报告里已经有的不用再查，只查这一点）")
        parts = list(reused_l)
        if acts:
            parts.append("# 你刚办的事（回话时顺口确认一下，时间说清楚；没办成的就说没办成）\n" + "\n".join(f"- {a}" for a in acts))
        if researches:
            blocks = await asyncio.gather(*[
                self._agent_research(gid, str(r["goal"]).strip()[:120], "deep" if r.get("depth") == "deep" else "quick", mentioned,
                                     question=str(asker["content"] or "")[:128],
                                     window=time_window(r.get("after"), r.get("before")),
                                     qtype=str(r.get("type") or ""), filler=k == 0)
                for k, r in enumerate(researches)], return_exceptions=True)
            blocks = [b if isinstance(b, (str, type(None))) else None for b in blocks]
            if all(b is None for b in blocks):
                old = await self.web_block(gid, [r["content"] for r in users[-4:]], mentioned)
                if old:
                    parts.append(old)
            parts += [b for b in blocks if b]
        return "\n\n".join(parts)

    def _unasked_check(self, gid: int, tc: dict, users: list) -> bool:
        """45.0 没人叫她、也没人在问真假和出处，她自己想接一句时却要去“核实”：不查，看着什么就接什么。
        12-20 群友晒刚考完那场的截图，没人问真假，她查了一圈回来说人家是编的。"""
        from aigroup.agent.loop import parse_args
        args = parse_args(tc["function"].get("arguments")) if tc["function"]["name"] == "research" else {}
        goal = str(args.get("goal") or "")
        if str(args.get("type") or "") != "source" and not VERIFY_RX.search(goal):
            return False
        if any(DOUBT_RX.search(own_words(r["content"])) for r in users[-4:]):
            return False
        tlog.info("群 %s 想一想：没人问真假，不去核实（%s）", gid, goal[:60])
        return True

    # ---------------- 研究层 ----------------
    def _asker_note(self, gid: int, qtype: str) -> str:
        """26.0 “该不该买 / 适不适合我”：把问的人画像里能用的几项给研究员（预算、用途、在意什么），按他来挑。
        45.0 她说要帮忙、他应了的那件事也一样（“帮我查吧”没说要什么样的，得靠对他的了解）。"""
        if (qtype != "buy" and not self._st(gid).taking(time.time())) or not self.gk(gid).get("agent_buy_profile", True) or not hasattr(self, "person"):
            return ""
        row = next((r for r in reversed(list(self._rows(gid, 8))) if r["role"] == "user"), None)
        if not row:
            return ""
        try:
            prof = (self.person(int(row["user_id"]), gid) or {}).get("profile") or {}
        except Exception:  # noqa: BLE001
            return ""
        keep = {k: v for k, v in prof.items() if v and not str(k).startswith("别碰")}
        if not keep:
            return ""
        txt = "；".join(f"{k}：{str(v)[:60]}" for k, v in list(keep.items())[:8])[:400]
        return (f"\n\n（问的人是 {row['name']}，你对他的了解：{txt}。“适不适合他”按这些挑；"
                "聊天里他自己说的预算、用途优先；对他的了解里没有的写进 verdict.assume。）")

    async def _agent_research(self, gid: int, goal: str, depth: str, mentioned: bool, question: str = "",
                              window: tuple[str, str] | None = None, qtype: str = "", filler: bool = True) -> str | None:
        g = self.gk(gid)
        day_key = self._agent_day_key(gid)
        if int(self.db.get(day_key, 0) or 0) >= int(g.get("agent_per_day", 60)):
            log.info("群 %s：今天查得够多了，退回只搜一次", gid)
            return None
        if not self._allow("research", int(g.get("search_per_hour", 12))):
            log.info("群 %s：这小时查得够多了，退回只搜一次", gid)
            return None
        self.db.set(day_key, int(self.db.get(day_key, 0) or 0) + 1)
        rounds, deadline, depth = research_budget(g, depth, qtype)       # 21.0 按问题类型配力度
        deep = depth == "deep"
        if mentioned:                                    # 21.1 被叫到：群里等不了太久，到点就交卷（没覆盖的写进“没查到”）
            cap = ("agent_mention_judge_cap", 40) if qtype in ("judge", "buy") else \
                ("agent_mention_deep_cap", 25) if deep else ("agent_mention_quick_cap", 12)
            deadline = min(deadline, float(g.get(cap[0], cap[1])))
        want_filler, filler = filler, None
        if want_filler and mentioned and g.get("agent_filler", True) and (deep or deadline > float(g.get("agent_filler_after", 8) or 0) + 3):
            # 38.3 快查也算：交卷时间比“先回一句”的秒数还长得多，就照样先回
            # 21.1 先用她自己的口气短回一句，查完再补。23.3 查得快就不发这句（10-24“我翻翻手机哈”+ 答案连着 5 条）：
            # 过 agent_filler_after 秒还没查完才发
            after = float(g.get("agent_filler_after", 10) or 0)
            if after <= 0:
                await self._agent_filler(gid, goal)
            else:
                async def _late_filler():
                    await asyncio.sleep(after)
                    await self._agent_filler(gid, goal)
                filler = asyncio.ensure_future(_late_filler())
        thinking = deep and bool(g.get("agent_deep_thinking", True))
        msgs = [{"role": "system", "content": P.RESEARCH_SYSTEM.format(
                    now=self._now_text(), name=self.brain.persona.name,
                    rounds=f"这次最多查 {rounds} 轮，一般 {max(1, rounds - 1)} 轮就该交卷。")},
                {"role": "user", "content": P.RESEARCH_USER.format(goal=goal + window_text(window) + P.type_note(qtype)
                                                                   + self._source_note(gid, goal + " " + question, qtype)
                                                                   + self._asker_note(gid, qtype)
                                                                   + self._said_note(gid, goal + " " + question),
                                                                   context=self.transcript(gid, 6))}]
        sp = await self.sports_brief(gid, goal + " " + question) if hasattr(self, "sports_brief") else ""
        if sp:                                       # 34.1 比分、赛程只认赛事数据接口；够回答就一轮交卷
            msgs[-1]["content"] += ("\n\n" + sp + "\n（上面是赛事数据接口直接拿到的赛程比分：比分、时间、对阵、谁晋级照这个说，别再去搜比分；"
                                    "问的就是这些的话直接交卷，不够才搜新闻和背景）")
            if qtype in ("", "fact", "recent", "calc"):
                rounds, deadline = 1, min(deadline, 15.0)
        from aigroup.agent.tools import DEPTH, QUESTION
        QUESTION.set(question or goal)
        DEPTH.set(depth)
        try:
            tb = self.toolbox()
            res = await tool_loop(self.brain.llm, msgs, tb.schemas(recall=True),
                                  lambda n, a: tb.run(n, a, recall=lambda q: self._agent_recall(gid, q)),
                                  max_rounds=rounds, thinking=thinking, deadline_s=deadline, finish_prompt=P.FINISH,
                                  max_tokens=int(g.get("agent_max_tokens", 8000 if thinking else 4000)),
                                  covered_prompt=P.FINISH_COVERED if g.get("agent_stop_on_covered", True) else "")
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：查资料失败：%s", gid, e)
            return None
        finally:
            if filler is not None and not filler.done():
                filler.cancel()
        if sp:
            res.tool_text.append(sp)
        d = parse_brief(res.text)
        dropped = verify_citations(d, "\n".join(res.tool_text)) if g.get("agent_verify_cites", True) else 0
        if g.get("agent_verify_cites", True):
            dropped += verify_verdict(d, "\n".join(res.tool_text))
        log.info("群 %s：查了「%s」（%s，%d 轮，%.0f 秒，%s%s）", gid, goal, depth, res.rounds, res.seconds,
                 {"covered": "都证实了就停", "model": "自己交卷", "deadline": "到点交卷", "rounds": "轮数用完"}.get(res.stop, res.stop),
                 f"，删了 {dropped} 个对不上的来源" if dropped else "")
        for s in res.steps:
            tlog.info("群 %s 查资料：%s", gid, s)
        self._agent_log({"ts": time.time(), "gid": gid, "goal": goal, "depth": depth, "thinking": thinking,
                         "rounds": res.rounds, "seconds": round(res.seconds, 1), "forced": res.forced,
                         "stop": res.stop, "need": res.need[:4], "covered": res.covered[:4], "bad_cites": dropped,
                         "steps": res.steps[:20], "brief": d})
        d = stale_check(d, window)
        if not d.get("answer_points") and not d.get("premise"):
            return brief_block(goal, {"answer_points": [], "unknown": d.get("unknown") or "没查到", "answerable": False})
        d = await self._recheck_major(d, res.steps)
        self._save_brief(gid, goal, d)
        self.ledger_write(gid, d)
        if g.get("remember_web", True) and d.get("confidence") != "low" and d.get("claims"):   # 25.1 只记查到的事实，不记她的判断
            self._spawn(self.learn(gid, goal, [{"title": goal, "snippet": "；".join(d["answer_points"][:3])}]))
        return brief_block(goal, d, asked=bool(mentioned and g.get("brief_asked", True)))

    async def sports_brief(self, gid: int, text: str) -> str:
        """34.1 和这句话有关的赛程比分（直播吧、腾讯赛事、vlr.gg、Liquipedia；见 aigroup/net/sports.py）。"""
        if not self.gk(gid).get("sports_data", True):
            return ""
        if getattr(self, "_sports", None) is None:
            from aigroup.net.sports import SportsHub
            self._sports = SportsHub()
        try:
            out = await self._sports.brief(text)
        except Exception as e:  # noqa: BLE001
            log.info("群 %s 赛事数据出错：%s", gid, e)
            return ""
        if out:
            log.info("群 %s 赛事数据：%s", gid, out.splitlines()[0][:80])
        return out

    def live_block(self, gid: int, text: str) -> str:
        """40.0 群里正在聊比赛：把赛事数据接口的赛程比分带上，她才接得上“谁赢了 / 几比几 / 下一场打谁”。
        数据在后台拉（隔 sports_live_seconds 秒一次），这一轮用上次拉到的；比赛夜一聊几十条，第二句起就有了。"""
        g = self.gk(gid)
        if not g.get("sports_live", True) or not g.get("sports_data", True) or not str(text or "").strip():
            return ""
        from aigroup.net.sports import is_sports
        if not is_sports(text):
            return ""
        cache = self.__dict__.setdefault("_live_cache", {})
        c = cache.setdefault(gid, {})
        now = time.time()
        if now - float(c.get("asked") or 0) > float(g.get("sports_live_seconds", 180) or 180) and not c.get("busy"):
            c.update(busy=True, asked=now)

            async def pull():
                try:
                    out = await self.sports_brief(gid, text)
                    c.update(text=out or "", ts=time.time())
                finally:
                    c["busy"] = False
            try:
                self._spawn(pull())
            except RuntimeError:                         # 没有在跑的事件循环（只在测试里会这样）
                c["busy"] = False
        t = str(c.get("text") or "")
        if not t or now - float(c.get("ts") or 0) > 900 or "里没找到和" in t:
            return ""
        return t + "\n（群里在聊比赛：说到比分、谁赢了、下一场，照上面的说；上面没有的别编，没聊到也别硬报比分）"

    async def _recheck_major(self, d: dict, steps: list[str]) -> dict:
        """21.0 重大消息只有一个来源：降到“中”；研究员没搜过辟谣的，补搜一次“xx 辟谣 / 澄清”，搜到就记进 counter。"""
        single = single_source_major(d)
        if not single:
            return d
        d["single_major"] = single[:2]
        for c in d.get("claims") or []:
            if c["text"] in single and c["confidence"] == "high":
                c["confidence"] = "medium"
        if d.get("confidence") == "high":
            d["confidence"] = "medium"
        if any(re.search(r"辟谣|澄清|不实|谣言|假的", s) for s in steps):
            return d
        try:
            from aigroup.agent.tools import DEPTH
            DEPTH.set("quick")
            q = re.sub(r"[，,。].*$", "", single[0])[:30] + " 辟谣 澄清"
            res, _ = await self.web.agent_search(q, 5, prefer="deepseek")
        except Exception as e:  # noqa: BLE001
            log.info("补搜辟谣出错：%s", e)
            return d
        hit = [r for r in res if re.search(r"辟谣|不实|谣言|澄清|假消息|并未|否认", (r.get("title") or "") + (r.get("snippet") or ""))]
        if hit:
            d["counter"] = (d.get("counter") or []) + [f"{hit[0].get('site') or ''}：{hit[0].get('title', '')[:40]}"]
            d["confidence"] = "low"
        return d

    def _said_note(self, gid: int, text: str) -> str:
        """31.2 她今天在群里说过的、和这次要查的有关的判断 / 比分 / 押注：查的时候对着看，别前后矛盾
        （10-29 17:14 说“UR 被 TEC 2-0 扫了”，18:25 又说“TEC 这届没查到比赛”）。"""
        if not self.gk(gid).get("research_said_today", True) or not hasattr(self, "claims_today"):
            return ""
        from aigroup.chat.address import content_terms
        want = content_terms(text)
        rel = [x for x in self.claims_today(gid, 20) if content_terms(x[6:]) & want][-6:]
        if not rel:
            return ""
        return ("\n\n她今天早些时候在群里说过（和这次有关的）：\n" + "\n".join(f"- {x}" for x in rel)
                + "\n查到的和这些对不上时以查到的为准，并在 answer_points 里写一句“之前说的 X 不对，应该是 Y”；对得上就别和它矛盾。")

    def _source_note(self, gid: int, text: str, qtype: str) -> str:
        """25.1 判断 / 选购 / 比较 / 近况题：按问题里的领域给研究员几行“常去的数据站”。"""
        if qtype not in ("judge", "buy", "compare", "recent") or not self.gk(gid).get("agent_source_hints", True):
            return ""
        from aigroup.agent.tools import source_hints
        try:
            extra = (self.cfg.get("net") or {}).get("source_hints")
        except Exception:  # noqa: BLE001
            extra = None
        h = source_hints(text, extra if isinstance(extra, dict) else None)
        return f"\n\n常去的数据站（参考，打不开就换下一个）：\n{h}" if h else ""

    def toolbox(self):
        """19.3 研究员的工具箱（aigroup/agent/tools.py）：搜索、读任何网页、翻记忆、B 站、电竞、天气、算数。"""
        tb = getattr(self, "_toolbox", None)
        if tb is None:
            from aigroup.agent.tools import Toolbox
            tb = self._toolbox = Toolbox(self.cfg, self.links, self.web, where=getattr(self, "where", None),
                                         tz=self.cfg.tz, video_cache=lambda bv: self.db.get(f"qq_video_{bv}"), reader=getattr(self, "reader", None))
        return tb

    async def _agent_recall(self, gid: int, q: str) -> str:
        out = []
        try:
            found = self.memory.recall(gid, q, k_msgs=6, k_facts=6, wide=True)   # 42.0 她自己去翻记忆（叫到才走）：全量找、带前后
            blk = self.memory.prompt_block(found, self.names(gid))
            if blk:
                out.append(blk)
        except Exception as e:  # noqa: BLE001
            log.info("翻记忆出错：%s", e)
        led = self.ledger_block(gid, q)
        if led:
            out.append(led)
        kn = getattr(self, "knowledge", None)
        if kn is not None:
            es = kn.recall(gid, q, k=4)
            if es:
                out.append("以前查到过的：\n" + "\n".join(f"- {e['topic']}：{e['summary']}"
                                                     f"（{datetime.fromtimestamp(e['ts'], self.cfg.tz):%Y-%m-%d}）"
                                                     for e in es))
        return "\n".join(out) or "（没想起来相关的）"

    # ================= 顺手搜一下（没开研究员时）、搜到的记下来 =================
    async def web_block(self, gid: int, texts: list[str], mentioned: bool) -> str:
        """这一批消息里有她得先查一下的事：搜一搜，返回给她看的一段（不用查就是空）。"""
        if not self.g.get("web_search", True) or getattr(self, "web", None) is None or not self.web.enabled:
            return ""
        recent = [t for t in texts if t][-4:]
        joined = "\n".join(recent)
        if not ASK_RE.search(joined):
            return ""
        if not self._allow("search", int(self.g.get("search_per_hour", 12))):
            log.info("群 %s：这小时搜得够多了，先不搜", gid)
            return ""
        query = ""
        try:
            raw = await self.brain.llm.chat([{"role": "user", "content": DECIDE_PROMPT + joined[-600:]}],
                                            role="helper", json_mode=True, max_tokens=80, temperature=0.2, asked=True)
            from aigroup.chat.plan import lenient_json
            d = lenient_json(raw) or {}
            if not d.get("need"):
                return ""
            query = str(d.get("query") or "").strip()[:40]
        except Exception as e:  # noqa: BLE001
            log.info("判断要不要搜失败：%s", e)
        if not query:
            query = clean_query(recent[-1], list(self.aliases))
        if len(query) < 2:
            return ""
        res = await self.web.search(query)
        if not res:
            return ""
        if self.g.get("remember_web", True):
            self._spawn(self.learn(gid, query, res))
        return self.web.block(query, res)

    async def learn(self, gid: int, query: str, results: list[dict]):
        """把搜到的整理成一条“知道的事”存起来。"""
        if getattr(self, "knowledge", None) is None:
            return
        body = outside_list(results, 5)
        try:
            raw = await self.brain.llm.chat([{"role": "user", "content": LEARN_PROMPT % (query, body)}],
                                            role="helper", json_mode=True, max_tokens=200, temperature=0.2,
                                            background=True)
            from aigroup.chat.plan import lenient_json
            d = lenient_json(raw) or {}
            kid = self.knowledge.add(gid, str(d.get("topic") or query), list(d.get("keys") or []),
                                     str(d.get("summary") or ""), "search", query)
            if kid:
                log.info("群 %s：记住了「%s」", gid, d.get("topic") or query)
        except Exception as e:  # noqa: BLE001
            log.info("整理搜到的东西失败：%s", e)

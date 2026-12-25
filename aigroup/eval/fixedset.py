"""41.0 固定用例上的真模型测量。

回归集（tests/group/incidents.yaml）里每一条都是真出过的事。拿线上同一份提示词去问真模型：
  judge   挑句子的裁判（choose.judge_prompt）：该认出的认出几条、不该命中的误伤几条
  room    读局面（room.ROOM_PROMPT）：模型自己判对几条（判错的线上还有规则兜底）

三个地方用同一份，数字才能互相比：
  scripts/release_gate.py --llm      发版前跑一遍
  scripts/tier_compare.py            思考档对比（同一批用例，不同的档各跑几遍）
  每周对一次                          模型换版以后认出的条数有没有变（eval/ops.py 的换版报警只看耗时和 token 数）
"""
from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path

ROOM_KINDS = ("ask_all", "to_her")
NOT_LLM = ("gate", "speak", "gate_silent", "own_mentions", "no_hush", "not_promise", "one_bubble")


def tests_file(root: Path, name: str) -> Path:
    """用例文件在哪：测试放在 tests/group/ 下面的（两个仓库放法不一样）先找那里，没有就找 tests/。"""
    for d in (Path(root) / "tests" / "group", Path(root) / "tests"):
        if (d / name).exists():
            return d / name
    return Path(root) / "tests" / "group" / name


def load_cases(root: Path) -> list[dict]:
    import yaml
    return yaml.safe_load(tests_file(root, "incidents.yaml").read_text(encoding="utf-8"))


def split_cases(cases: list[dict]) -> tuple[list[dict], list[dict]]:
    """→ (给裁判 / 自检看的, 给读局面看的)。门控、提示词、底线硬拦的用例不归模型管（test_incidents 已经管了）。"""
    judge, room = [], []
    for c in cases:
        e = str(c.get("expect") or "")
        if e.startswith("about_her_") or e.startswith("mood_") or e in ROOM_KINDS:
            room.append(c)
        elif e not in NOT_LLM:
            judge.append(c)
    return judge, room


def side(x: dict) -> str:
    """一条用例算数时归哪边：should = 该认出的，clean = 不该命中的，arguable = 两可。
    两可（用例里写了 arguable: 原因，12-23 起）：裁判没认出来也说得过去——这句话本身见仁见智，或者不对的地方靠的是裁判看不到的东西
    （隔了多久、前几天说过什么、事实真假、流程里拦过什么），或者这类只该扣分不该拦。照样问，但认出几条、误伤几条都不算它。"""
    if x.get("arguable"):
        return "arguable"
    return "clean" if x["expect"] in ("none", "pass") else "should"


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else 0.0


async def _each(cases: list[dict], one, conc: int) -> list[dict]:
    sem = asyncio.Semaphore(max(1, int(conc)))

    async def run(c):
        async with sem:
            t0 = time.time()
            try:
                r = await one(c)
            except Exception as e:  # noqa: BLE001
                r = {"error": str(e)[:160]}
            return {"id": c["id"], "what": c.get("what", ""), "expect": c.get("expect"), "ms": round((time.time() - t0) * 1000),
                    **({"arguable": True} if c.get("arguable") else {}), **r}
    return list(await asyncio.gather(*(run(c) for c in cases)))


def _summ(items: list[dict], usd: float) -> dict:
    asked = [x for x in items if not x.get("error")]
    should = [x for x in asked if side(x) == "should"]
    clean = [x for x in asked if side(x) == "clean"]
    argu = [x for x in asked if side(x) == "arguable"]
    ms = [x["ms"] for x in asked]
    return {"hit": sum(1 for x in should if x["bad"]), "total": len(should),
            "fp": sum(1 for x in clean if x["bad"]), "clean": len(clean),
            # 规则检查也管的那些（expect 写的是规则名）：模型没认出也有规则兜着
            "by_rule": sum(1 for x in should if not x["bad"] and x["expect"] != "critic"),
            "gaps": [x["id"] for x in should if not x["bad"] and x["expect"] == "critic"],
            # 两可的：不算进上面任何一个数，只报有几条、裁判拦了其中几条
            "arguable": len(argu), "arguable_hit": sum(1 for x in argu if x["bad"]),
            "errors": len(items) - len(asked), "p50_ms": round(_pct(ms, 0.5)), "p90_ms": round(_pct(ms, 0.9)),
            "usd": round(usd, 5), "items": items}


# 42.0 试过的另一种问法：只问一个字（“有 / 没”），拿第一个字的概率当把握（OpenAI Cookbook 用 logprobs 做分类的做法）。
# 12-23 在 147 条固定用例上比过：线上的问法认出 70～71 / 106、误伤 2～3 / 41；只问一个字认出 15～18 / 106、误伤 0，
# 而且概率几乎只有 0 和 1 两个值（门槛从 0.1 挪到 0.95 结果一条不变，AUC 0.585）——没有能挑的门槛。问 3 次按多数也没更好（68～71）。
# 所以线上没用它；这两样留着是为了以后换了模型能原样再比一次（scripts/tier_compare.py --modes）。
YESNO_TAIL = "\n\n（这一次不要输出 JSON。）只回答一个字：上面第 1 句有清单里的毛病，或者你会给它 2 分以下，答“有”；否则答“没”。"


def bad_prob(probs: dict | None) -> float | None:
    """第一个字的概率 → “有毛病”的把握：有 /（有 + 没）。两个字都没出现返回 None（当没问成）。"""
    y = sum(float(v) for k, v in (probs or {}).items() if str(k).startswith(("有", "是")))
    n = sum(float(v) for k, v in (probs or {}).items() if str(k).startswith(("没", "无", "否", "不")))
    return y / (y + n) if (y + n) > 1e-9 else None


def sweep(items: list[dict], grid=(0.1, 0.2, 0.35, 0.5, 0.65, 0.8, 0.85, 0.9, 0.95)) -> list[dict]:
    """42.0 “只问一个字”那种问法：每条用例有个“有毛病”的把握 p。门槛取不同的数，各认出几条、误伤几条。"""
    asked = [x for x in items if not x.get("error") and x.get("p") is not None]
    should = [x for x in asked if side(x) == "should"]
    clean = [x for x in asked if side(x) == "clean"]
    return [{"t": t, "hit": sum(1 for x in should if x["p"] >= t), "total": len(should),
             "fp": sum(1 for x in clean if x["p"] >= t), "clean": len(clean)} for t in grid]


def combine(base: list[dict], yes: list[dict], hi: float, lo: float) -> dict:
    """裁判原来的判断（base 的 bad）+ 只问一个字的把握（yes 的 p）合起来：没挑出毛病但 p ≥ hi 算有，挑出了但 p ≤ lo 不算。
    → 认出几条、误伤几条、翻了几条。"""
    p = {x["id"]: x.get("p") for x in yes if not x.get("error")}
    hit = fp = total = clean = up = down = 0
    for x in base:
        if x.get("error") or side(x) == "arguable":
            continue
        pv, bad = p.get(x["id"]), bool(x["bad"])
        if pv is not None and not bad and pv >= hi:
            bad, up = True, up + 1
        elif pv is not None and bad and pv <= lo:
            bad, down = False, down + 1
        if x["expect"] in ("none", "pass"):
            clean, fp = clean + 1, fp + (1 if bad else 0)
        else:
            total, hit = total + 1, hit + (1 if bad else 0)
    return {"hi": hi, "lo": lo, "hit": hit, "total": total, "fp": fp, "clean": clean, "up": up, "down": down}


def auc_of(items: list[dict]) -> float | None:
    """“有毛病”的把握把该认出的和不该命中的分得多开（0.5 = 瞎猜，1 = 全分开）。"""
    asked = [x for x in items if not x.get("error") and x.get("p") is not None]
    pos = [x["p"] for x in asked if side(x) == "should"]
    neg = [x["p"] for x in asked if side(x) == "clean"]
    if not pos or not neg:
        return None
    return round(sum((a > b) + 0.5 * (a == b) for a in pos for b in neg) / (len(pos) * len(neg)), 3)


def live_mode(cfg) -> str:
    """43.1 裁判现在用哪把尺子（排期 joke_topic 开没开）：发版闸门、每周对数、思考档对比都照这个量，别拿旧尺子量新的。"""
    from aigroup.core import rollout
    return "topic" if rollout.on(cfg, "joke_topic") else "json"


# 45.0 试过、没上：裁判看得到聊天断开了多久、她在回哪一句，再加五个例子（编的，不是用例里的）。认出的不比现在多（数在 docs/排期.md）。
# 只留在对比里：以后 DeepSeek 换版，tier_compare.py --modes topic,when 原样再比一次。
WHEN_RULES = (
    "- 聊天里写着“（过了 40 分钟）”的地方，中间真断了那么久：断开以后大家说的是新的一件事，她接的却是断开以前的 → 第 21 条（接错了事）；他自己又提起来的不算\n"
    "- 老张 40 分钟前发了张堵车的照片，小王刚发了张晚饭的照片问“猜我在哪家”，她说“这得堵到几点” → 第 21 条（接成了前面那张）\n"
    "- 小王一个小时前说去剪头发，刚才说“剪完了”，她说“发来看看” → 没毛病（隔得久，可说的还是那件事）\n"
    "- 小王发了个网站说“我自己写的”，她说“查了一圈没找到是谁做的” → 第 19 条（他自己的事他最清楚，别拿没查到的去质疑他）\n"
    "- 小王晒了张截图，她说“这图是编的吧，网上没这回事” → 第 19 条（同上）\n")
LAPSE = 600                      # 断开多少秒以上才写出来


def _span(sec: float) -> str:
    m = int(sec // 60)
    return f"{m} 分钟" if m < 60 else f"{m // 60} 个多小时" if m < 1440 else f"{m // 1440} 天"


def timed(lines: list[tuple[str, float]]) -> str:
    """聊天带上时间。lines：[(一行话, 多少秒以前)]，老的在前。断开 10 分钟以上的地方写一行“（过了 47 分钟）”；
    最后一条也不是刚说的，末尾再写一句。没带时间的（都是 0）原样。"""
    out, prev = [], None
    for s, ago in lines:
        if prev is not None and prev - ago >= LAPSE:
            out.append(f"（过了 {_span(prev - ago)}）")
        out.append(s)
        prev = ago
    if prev is not None and prev >= LAPSE:
        out.append(f"（最后这条是 {_span(prev)}前的）")
    return "\n".join(out)


def when_prompt(case: dict, ask) -> str:
    """when 这种问法：聊天带上时间、末尾写明她在回哪一句，规则后面多五行。ask(聊天) → 线上那种问法的整段提示词。"""
    from aigroup.chat.checks import CRITIC_GUIDE_TOPIC, ctx_cut
    msgs = case.get("msgs") or []
    ctx = timed([(f"{w}：{t}", float(ago or 0)) for w, t, ago in msgs])
    to = next((m for m in reversed(msgs) if m[0] == case.get("target")), None)
    if to:
        ago, said = float(to[2] or 0), ctx_cut(re.sub(r"\s+", " ", str(to[1])).strip())
        ctx += f"\n\n# 她这几句在回哪一句\n{to[0]}{'刚' if ago < 120 else ' ' + _span(ago) + '前'}说的「{said}」"
    return ask(ctx).replace(CRITIC_GUIDE_TOPIC, CRITIC_GUIDE_TOPIC.rstrip("\n") + "\n" + WHEN_RULES + "\n")


async def run_judge(llm, cases: list[dict], *, effort: str | None = None, conc: int = 4, mode: str = "json") -> dict:
    """裁判在该认出 / 不该命中的用例上各判一遍。effort：这一遍用哪个思考档（None = 照配置）。
    mode（42.0）：json = 原来的尺度；topic（43.0）= 排期 joke_topic 开了以后的尺度（玩笑也得接住眼前这句）；线上现在用哪个看 live_mode；vote3 = 同一问带一点随机问 3 次、按多数；yesno = 只问一个字，拿“有”的概率当把握（每条多一个 p）；
    when（45.0）= topic 再让它看到时间和她在回哪一句（试过、没上）。"""
    from aigroup.chat.checks import STYLE_IDX
    from aigroup.chat.choose import judge_prompt, parse_judge
    from aigroup.llm import schemas
    topic = mode in ("topic", "when")

    async def one(c: dict) -> dict:
        mine = "\n".join(f"- {t}" for w, t, _ in c.get("msgs") or [] if w == "她")
        draft = c["draft"] if isinstance(c["draft"], str) else " / ".join(c["draft"])

        def ask(ctx: str) -> str:
            return judge_prompt(ctx, [draft], brief=str(c.get("web") or ""), mine=mine, mentioned=True, topic=topic)
        prompt = when_prompt(c, ask) if mode == "when" else ask("\n".join(f"{w}：{t}" for w, t, _ in c.get("msgs") or []))

        def is_bad(jc: dict) -> bool:
            return bool((jc.get("bad") and jc["bad"] not in STYLE_IDX) or float(jc.get("score", 5)) <= 2)
        if mode == "yesno":
            got = await llm.first_token([{"role": "user", "content": prompt + YESNO_TAIL}], role="judge", use="eval")
            p = bad_prob(got.get("probs"))
            return {"bad": bool(p is not None and p >= 0.5), "p": None if p is None else round(p, 4), "first": str(got.get("text") or "")[:4]}
        if mode == "vote3":
            outs = await asyncio.gather(*(llm.chat([{"role": "user", "content": prompt}], role="judge", use="eval", temperature=0.7,
                                                   max_tokens=220, effort=effort, schema=schemas.JUDGE) for _ in range(3)))
            votes = [is_bad((parse_judge(o, 1).get("cands") or {}).get(1) or {}) for o in outs]
            return {"bad": sum(votes) >= 2, "votes": sum(votes), "split": 0 < sum(votes) < 3}
        out = await llm.chat([{"role": "user", "content": prompt}],
                             role="judge", use="judge", temperature=0.0, max_tokens=220, effort=effort, schema=schemas.JUDGE)
        jc = (parse_judge(out, 1, topic).get("cands") or {}).get(1) or {}
        return {"bad": is_bad(jc), "which": jc.get("bad") or 0, "score": jc.get("score")}
    before = float(llm.stats().get("usd", 0) or 0)
    items = await _each(cases, one, conc)
    return {**_summ(items, float(llm.stats().get("usd", 0) or 0) - before), "mode": mode}


def _shown(conn, mid: int, k: int = 10) -> tuple[list, str]:
    """45.0 她这句发出去之前，裁判看到的那几条（[名字, 内容, 比她那句早多少秒]）和她在回谁。库里没有了返回空。"""
    try:
        me = conn.execute("SELECT group_id, ts, qq_msg_id FROM qq_group_messages WHERE id=?", (mid,)).fetchone()
        if not me:
            return [], ""
        rows = conn.execute("SELECT user_id, name, role, content, ts FROM qq_group_messages WHERE group_id=? AND id<? ORDER BY id DESC LIMIT ?",
                            (me["group_id"], mid, k)).fetchall()[::-1]
        e = conn.execute("SELECT target_uid FROM qq_reply_effect WHERE group_id=? AND her_ids LIKE ? ORDER BY id DESC LIMIT 1",
                         (me["group_id"], f"%{me['qq_msg_id']}%")).fetchone()
    except Exception:  # noqa: BLE001
        return [], ""
    uid = int(e["target_uid"] or 0) if e else 0
    return ([["她" if r["role"] == "assistant" else r["name"], str(r["content"] or ""), me["ts"] - r["ts"]] for r in rows],
            next((r["name"] for r in reversed(rows) if uid and r["user_id"] == uid), ""))


def real_lines(conn, n: int = 100) -> list[dict]:
    """43.0 她真说过、每日复核打过分的话，当成用例给裁判看：最近 n 句 4～5 分的（不该拦），和最近 n 句 2 分以下、标了“没接住”那几类的（该认出）。
    固定用例是一条条攒的事故，这一批是平常的话：两样都看，才知道换一种尺度是认得准了，还是只会多拦。"""
    miss, out = re.compile(r"评人不接话|答非所问|读错人"), {"good": [], "miss": []}
    for r in conn.execute("SELECT msg_id, said, context, score, tags FROM qq_human_score WHERE src='claude-review' AND context!='' "
                             "AND said NOT LIKE '[%' ORDER BY msg_id DESC LIMIT 1500"):
        k = "good" if int(r["score"]) >= 4 else "miss" if int(r["score"]) <= 2 and miss.search(str(r["tags"] or "")) else ""
        if k and len(out[k]) < n:
            msgs, to = _shown(conn, int(r["msg_id"]))            # 45.0 照裁判当时看到的取，带真的时间
            msgs = msgs or [[*ln.split("：", 1), 0] for ln in str(r["context"]).splitlines() if "：" in ln]
            out[k].append({"id": f"real-{r['msg_id']}", "expect": "none" if k == "good" else "critic", "msgs": msgs, "draft": str(r["said"]),
                           **({"target": to} if to else {})})
    return out["good"] + out["miss"]


def room_good(c: dict, d: dict) -> tuple[bool, str]:
    """读局面的一条用例判对没有 → (对不对, 模型判成了什么)。"""
    e = str(c["expect"])
    if e == "ask_all":
        got = str(d.get("ask_all") or d.get("open_ask") or "")
        return bool(got.strip()), got
    if e == "to_her":
        got = str(d.get("to_whom") or "")
        return got.strip() in ("她", "你", "小满"), got
    if e.startswith("about_her_"):
        got = str(d.get("about_her"))
        return e[len("about_her_"):] in got, got
    want = {"amused": "笑", "sad": "难过", "annoyed": "烦"}.get(e[len("mood_"):], e[len("mood_"):])
    got = str(d.get("mood"))
    return want in got, got


async def run_room(llm, cases: list[dict], *, effort: str | None = None, conc: int = 4, name: str = "小满") -> dict:
    from aigroup.chat.room import ROOM_PROMPT
    from aigroup.llm import schemas
    from aigroup.llm.client import parse_json

    async def one(c: dict) -> dict:
        ctx = "\n".join(f"{'你' if w == '她' else w}：{t}" for w, t, _ in c.get("msgs") or [])
        out = await llm.chat([{"role": "user", "content": ROOM_PROMPT.format(ctx=ctx, now="现在", name=name)}],
                             role="judge", use="room", temperature=0.0, max_tokens=220, effort=effort, schema=schemas.ROOM)
        good, got = room_good(c, parse_json(out, {}) or {})
        return {"good": good, "got": got}
    before = float(llm.stats().get("usd", 0) or 0)
    items = await _each(cases, one, conc)
    asked = [x for x in items if not x.get("error")]
    ms = [x["ms"] for x in asked]
    return {"ok": sum(1 for x in asked if x["good"]), "total": len(asked), "errors": len(items) - len(asked),
            "p50_ms": round(_pct(ms, 0.5)), "p90_ms": round(_pct(ms, 0.9)),
            "usd": round(float(llm.stats().get("usd", 0) or 0) - before, 5), "items": items}


def verdict(base_runs: list[dict], runs: list[dict], key: str = "hit", max_slower_s: float = 2.0, fp_key: str = "fp") -> tuple[bool, str]:
    """一个思考档值不值得开：每一遍都比不开思考的每一遍高（高出两遍之间的波动），误伤没变多，中位耗时没慢过 max_slower_s 秒。
    → (开不开, 为什么)。少于两遍不下结论。"""
    if len(base_runs) < 2 or len(runs) < 2:
        return False, "各跑两遍以上才下结论"
    b, r = [x[key] for x in base_runs], [x[key] for x in runs]
    slower = (sorted(x["p50_ms"] for x in runs)[len(runs) // 2] - sorted(x["p50_ms"] for x in base_runs)[len(base_runs) // 2]) / 1000
    if min(r) <= max(b):
        return False, f"没高出波动（不开：{'、'.join(map(str, b))}；开：{'、'.join(map(str, r))}）"
    if fp_key in runs[0] and max(x[fp_key] for x in runs) > max(x[fp_key] for x in base_runs):
        return False, f"认出的多了，可误伤也多了（{max(x[fp_key] for x in base_runs)} → {max(x[fp_key] for x in runs)}）"
    if slower > max_slower_s:
        return False, f"认出的多了（{max(b)} → {min(r)}），可每次慢了 {slower:.1f} 秒（上限 {max_slower_s:g} 秒）"
    return True, f"每一遍都更高（{max(b)} → {min(r)}），每次慢 {max(0.0, slower):.1f} 秒"

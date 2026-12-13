"""39.0 两个模型（或两种写法）在同样的时刻上比一比：两两判、交换顺序、两个裁判、符号检验。

    # 1. 影子对比：陪跑记录（qq_shadow）里还没判过的，A = 当时的主模型、B = 候场模型（比如 GPT）
    python scripts/compare.py shadow [--days 14] [--n 200] [--judges 接口名,接口名]
    # 2. 回放：从回放记录（qq_trace）里取最近她写过稿的时刻，提示词原样发给 --b 指定的接口（A 默认是当时的原文）
    python scripts/compare.py trace --b gpt_sol [--a my_deepseek_deepseek_flash] [--days 3] [--n 60]

怎么判：每个裁判看“最近的聊天 + 两种说法（[不说] 也算一种）”，A/B 换个顺序再判一次，两次一致才算它投了票；
两个裁判（默认一个用现在的 judge 路线、一个用候场接口，各家模型都偏向自家的说法）意见一致才算赢，不然算平。
最后只拿分出胜负的对做符号检验（aigroup/eval/stats.py）：不到 100 对只报数字，不下结论。
影子对比的结果写回 qq_shadow.verdict（小屋“大模型”页能看到）；回放的明细存 data/compare/时间.json。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

JUDGE = """朋友群里，AI 群友“{name}”在下面这段聊天之后要接话。两种做法（“[不说]”表示这次不开口）：
A：{a}
B：{b}

最近的聊天（最后几条最新）：
{ctx}

哪个更像群里一个有个性的真人朋友会做的（该不说就不说也算好）？看：接的是不是他说的那件事、自然不自然、
长短合不合适、有没有助手腔 / 交报告 / 说教、有没有编东西、有没有读错是谁在跟谁说话。
只输出一个字：A 或 B 或 平。"""


def said_of(raw: str) -> str:
    from aigroup.eval.shadow import plan_brief
    ok, act, said = plan_brief(raw or "")
    if not ok:
        return ""
    return said if act == "say" and said else "[不说]"


def history_of(messages: list[dict], n: int = 14) -> str:
    text = "\n".join(m["content"] for m in messages if isinstance(m.get("content"), str))
    m = re.search(r"# 最近的群聊记录[^\n]*\n(.*?)(?:\n\n#|\Z)", text, re.S)
    lines = (m.group(1) if m else "").strip().splitlines()
    return "\n".join(lines[-n:])


async def vote(llm, p, name: str, ctx: str, a: str, b: str) -> str:
    """一个裁判、正反各判一次：一致返回 A / B，不一致或没判出来返回 平。"""
    got = []
    for x, y in ((a, b), (b, a)):
        r = await llm.call_profile(p, [{"role": "user", "content": JUDGE.format(name=name, a=x, b=y, ctx=ctx)}],
                                   role="judge", temperature=0.0, max_tokens=8)
        got.append(str(r.get("text") or "").strip()[:1])
    first = {"A": "A", "B": "B"}.get(got[0], "平")
    second = {"A": "B", "B": "A"}.get(got[1], "平")
    return first if first == second else "平"


async def judge_pair(llm, judges, name, ctx, a, b) -> tuple[str, dict]:
    if a == b:
        return "平", {}
    votes = {p.name: await vote(llm, p, name, ctx, a, b) for p in judges}
    vs = set(votes.values())
    return (vs.pop() if len(vs) == 1 else "平"), votes


def pick_judges(llm, names: str):
    if names:
        return [llm.profiles[n] for n in names.split(",") if n in llm.profiles]
    out = []
    live = (llm.routes.get("judge") or llm.routes.get("gate") or llm.routes.get("chat") or [])[:1]
    out += [llm.profiles[n] for n in live]
    staged = [llm.profiles[n] for n in (getattr(llm, "staged_names", lambda: [])() or []) if n not in live]
    out += staged[:1]
    return out


def report(rows: list[tuple[str, dict]], a: str, b: str) -> dict:
    from aigroup.eval.stats import pairs_needed, summarize
    wins = sum(1 for v, _ in rows if v == "B")
    losses = sum(1 for v, _ in rows if v == "A")
    ties = sum(1 for v, _ in rows if v == "平")
    s = summarize(wins, losses, ties, a=a, b=b)
    per: dict = {}
    for _, vv in rows:
        for j, v in vv.items():
            per.setdefault(j, {"A": 0, "B": 0, "平": 0})[v] += 1
    s["per_judge"] = per
    s["need_for_60pct"] = pairs_needed(0.6)
    return s


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["shadow", "trace"])
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--days", type=float, default=14)
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--judges", default="", help="裁判用哪些接口（逗号分隔）；默认 judge 路线第一个 + 候场接口第一个")
    ap.add_argument("--a", default="", help="trace：A 用哪个接口重写（默认用当时的原文）")
    ap.add_argument("--b", default="", help="trace：B 用哪个接口重写")
    ap.add_argument("--temp", type=float, default=1.1)
    a = ap.parse_args()
    home = ROOT / a.home
    os.environ.setdefault("AIGROUP_HOME", str(home))
    from aigroup.core.config import load_config
    from aigroup.llm.client import LLM
    from aigroup.llm.schemas import plan_for
    cfg = load_config(home / "config.yaml")
    llm = LLM(cfg)
    llm.stage = "shadow"                     # 只是为了能拿到候场接口（这里不改路线、不写设置）
    judges = pick_judges(llm, a.judges)
    if not judges:
        sys.exit("没有能当裁判的接口（--judges 写接口名）")
    try:
        from aigroup.core.config import resolve
        from aigroup.persona import load_persona
        name = load_persona(resolve(cfg, cfg.persona_file)).name
    except Exception:  # noqa: BLE001
        name = "她"
    db = sqlite3.connect(home / "data" / "group.db", timeout=30)
    db.row_factory = sqlite3.Row
    since = time.time() - a.days * 86400
    print(f"裁判：{'、'.join(p.name for p in judges)}", flush=True)
    rows: list[tuple[str, dict]] = []
    if a.mode == "shadow":
        todo = db.execute("SELECT s.id, s.main_raw, s.shadow_raw, s.main_profile, s.shadow_profile, t.messages FROM qq_shadow s "
                          "LEFT JOIN qq_trace t ON t.trace=s.trace WHERE s.ts>? AND s.role='chat' AND s.verdict='' "
                          "AND s.shadow_raw!='' ORDER BY s.id DESC LIMIT ?", (since, a.n)).fetchall()
        for r in todo:
            sa, sb = said_of(r["main_raw"]), said_of(r["shadow_raw"])
            if not sa or not sb:
                continue
            try:
                ctx = history_of(json.loads(r["messages"] or "[]"))
            except ValueError:
                ctx = ""
            if not ctx:
                continue
            v, votes = await judge_pair(llm, judges, name, ctx, sa, sb)
            db.execute("UPDATE qq_shadow SET verdict=?, judge_note=? WHERE id=?",
                       ({"A": "main", "B": "shadow", "平": "tie"}[v], json.dumps(votes, ensure_ascii=False), r["id"]))
            db.commit()
            print(json.dumps({"A": sa[:40], "B": sb[:40], "判": v, "票": votes}, ensure_ascii=False), flush=True)
        done = db.execute("SELECT verdict, judge_note FROM qq_shadow WHERE ts>? AND verdict!=''", (since,)).fetchall()
        rows = [({"main": "A", "shadow": "B", "tie": "平"}[x["verdict"]], json.loads(x["judge_note"] or "{}")) for x in done]
        print(json.dumps(report(rows, "现在的模型", "候场模型"), ensure_ascii=False, indent=1))
        return
    if not a.b or a.b not in llm.profiles:
        sys.exit("trace 模式要写 --b 接口名（config.llm.yaml 里的名字）")
    pa = llm.profiles.get(a.a) if a.a else None
    pb = llm.profiles[a.b]
    traces = db.execute("SELECT trace, messages, raw FROM qq_trace WHERE ts>? AND outcome IN ('say', 'skip', 'blocked') "
                        "AND messages!='' ORDER BY id DESC LIMIT ?", (since, a.n)).fetchall()
    items = []
    for t in traces:
        try:
            msgs = json.loads(t["messages"])
        except ValueError:
            continue
        sch = plan_for(msgs)
        if pa is not None:
            ra = (await llm.call_profile(pa, msgs, role="chat", temperature=a.temp, json_mode=True, schema=sch))["text"]
        else:
            ra = t["raw"]
        rb = (await llm.call_profile(pb, msgs, role="chat", temperature=a.temp, json_mode=True, schema=sch))["text"]
        sa, sb, ctx = said_of(ra), said_of(rb), history_of(msgs)
        if not sa or not sb or not ctx:
            continue
        v, votes = await judge_pair(llm, judges, name, ctx, sa, sb)
        rows.append((v, votes))
        items.append({"trace": t["trace"], "A": sa, "B": sb, "judge": v, "votes": votes})
        print(json.dumps(items[-1], ensure_ascii=False), flush=True)
    summ = report(rows, a.a or "当时的原文", a.b)
    print(json.dumps(summ, ensure_ascii=False, indent=1))
    out = home / "data" / "compare"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{time.strftime('%Y%m%d-%H%M')}.json").write_text(json.dumps({"summary": summ, "items": items}, ensure_ascii=False,
                                                                         indent=1), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())

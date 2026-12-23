"""40.0 “认真查”演练：给一个题目，真模型、真联网跑完整条调研（定题 → 几个研究员分头查 → 写报告 → 核对），不往群里发。

用法（在服务器上；--home 是她的家，用它的 config.yaml、.env 和 Key；库是临时拷的副本，线上不动）：
    python scripts/deep_eval.py --home home/wechat --q "研究一下现在社区对某个新模型的测试和评价" --png /tmp/report.png
    python scripts/deep_eval.py --home home/wechat --probe          # 只探一下社区接口和代理通不通（各发一个请求）
    python scripts/deep_eval.py --home home/wechat --route "帮我查查某某多少钱" "你研究一下某某的评价"     # 只看路由把每句话分到哪一档
    python scripts/deep_eval.py --home home/wechat --chat "你研究一下某某的评价"      # 当成群友 @ 她说了这句，整条路走一遍（先回一句 → 后台查 → 交结果）
    python scripts/deep_eval.py --home home/wechat --bank            # 41.0 题库（tests/group/deep_questions.yaml 的 20 道题）一道一道跑，存基线
    python scripts/deep_eval.py --home home/wechat --bank 5 --tag 41.0   # 每类只跑第一道（抽 5 道）；结果名字里带 41.0
    python scripts/deep_eval.py --home home/wechat --bank --no-gap --tag 42.0-nogap    # 42.0 不补查的那一边（和带补查的比）
    python scripts/deep_eval.py --home home/wechat --bank 5 --tag 定题开思考 --thinking deep_plan=high     # 43.0 换某一步的思考档再跑一遍
    python scripts/deep_eval.py --home home/wechat --compare 甲.json 乙.json           # 两次题库结果并排看；加 --judge 再让模型两两比报告（正反各比一次）
42.0 题库每道题多记：好报告该提到的点提到了几个（题库里 must 写的，地板不是天花板）、补查派了几个人 / 补回几条发现、
来源来自几个站、几条要点有两个以上的来源撑着、写报告时被核对删掉的要点占多少（学 DeepResearch Bench 的两把尺子：内容 + 引用）。
输出：定出来的题目和子问题、每个研究员几轮 / 打开了几个原文 / 交了几条发现、核对删了几条、报告全文、总用时；
--png 把长图存下来看；--say 再让她按报告写一轮要说的话（只打印，不发）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def probe(cfg) -> int:
    """社区接口、国外站点各发一个请求：通不通、走的哪条路、多久。"""
    from aigroup.net.forums import Forums
    from aigroup.net.links import LinkReader
    links = LinkReader(cfg)
    f = Forums(links)
    print(f"代理：{'配了' if links.proxy else '没配'}；先走代理的域名：{'、'.join(links.proxy_hosts) or '（无）'}")
    bad = 0
    for src, q in (("hn", "DeepSeek"), ("github", "deepseek"), ("v2ex", "DeepSeek")):
        t = time.time()
        try:
            r = await asyncio.wait_for(f.search(src, q, days=30), 25)
            print(f"  {src:7s} 通，{len(r)} 条，{time.time() - t:.1f} 秒" + (f"；第一条：{r[0]['title'][:40]}（{r[0]['date']}）" if r else ""))
            if src == "hn" and r and r[0].get("thread"):
                t = time.time()
                th = await asyncio.wait_for(f.thread(r[0]["thread"]), 25)
                print(f"  {src:7s} 帖子热评 通，{len(th.get('comments') or [])} 条评论，{time.time() - t:.1f} 秒")
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"  {src:7s} 不通：{type(e).__name__} {str(e)[:80]}（{time.time() - t:.1f} 秒）")
    t = time.time()
    try:
        tw = await asyncio.wait_for(f.tweet("https://x.com/jack/status/20"), 25)
        print(f"  X 单条帖子 {'通' if tw else '没读到'}，{time.time() - t:.1f} 秒" + (f"：{tw['text'][:30]}" if tw else ""))
        bad += 0 if tw else 1
    except Exception as e:  # noqa: BLE001
        bad += 1
        print(f"  X 单条帖子 不通：{type(e).__name__} {str(e)[:80]}（{time.time() - t:.1f} 秒）")
    for url in ("https://github.com/python/cpython", "https://news.ycombinator.com/"):
        t = time.time()
        try:
            _, buf, _ = await asyncio.wait_for(links._get(url, max_bytes=200000), 25)
            print(f"  读网页 {url} 通，{len(buf)} 字节，{time.time() - t:.1f} 秒")
        except Exception as e:  # noqa: BLE001
            bad += 1
            print(f"  读网页 {url} 不通：{type(e).__name__} {str(e)[:80]}（{time.time() - t:.1f} 秒）")
    from aigroup.agent.report_image import _fonts
    print("  长图字体：" + (str(_fonts()) if _fonts() else "没找到中文字体（长图画不了，只会发文字）"))
    return bad


def copy_ids(home: Path, tmp: Path):
    """把“微信号 ↔ 编号”的对照表也拷进临时环境。不拷的话群号、人的编号在临时环境里是从头新编的，
    对不上聊天记录里的编号：她看不到这个群以前的聊天、每个人的档案，这个群单独调过的开关也不生效。"""
    ids = home / "data" / "wechat" / "ids.db"
    if not ids.is_file():
        return
    (tmp / "data" / "wechat").mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{ids}?mode=ro", uri=True)
    with sqlite3.connect(tmp / "data" / "wechat" / "ids.db") as dst:
        src.backup(dst)
    src.close()


async def chat_modes(a, gc, gid: int, sent: list, brain) -> int:
    """--route：只看路由把每句话分到哪一档（不真查）；--chat：整条路走一遍（真查，只记不发）。"""
    friend = brain.db.conn.execute("SELECT user_id, name FROM qq_group_messages WHERE group_id=? AND role='user' ORDER BY id DESC LIMIT 1",
                                   (gid,)).fetchone()
    uid, name = (int(friend["user_id"]), str(friend["name"])) if friend else (10001, "群友")

    def say(text: str) -> int:
        mid = 880000000 + int(time.time() * 1000) % 100000000
        gc._record(gid, uid, name, text, mid)
        try:
            brain.db.conn.execute("UPDATE qq_group_messages SET to_her=1 WHERE qq_msg_id=?", (mid,))
            brain.db.conn.commit()
        except Exception:  # noqa: BLE001
            pass
        return mid
    if a.route:
        seen: list = []

        async def fake_research(gid_, goal, depth, mentioned, **kw):
            seen.append(("普通的查", depth, goal))
            return None

        def fake_deep(gid_, goal, asker, mentioned):
            seen.append(("认真查", "report", goal))
            return "（演练）"
        gc._agent_research, gc.deep_start = fake_research, fake_deep

        async def no_web(*x, **k):
            return ""
        gc.web_block = no_web
        for text in a.route:
            seen.clear()
            mid = say(text)
            t = time.time()
            await gc.agent_think(gid, True, name, mid)
            print(f"「{text}」→ " + ("；".join(f"{k}（{d}）：{goal[:50]}" for k, d, goal in seen) or "不查") + f"　{time.time() - t:.1f} 秒")
            brain.db.conn.execute("DELETE FROM qq_group_messages WHERE qq_msg_id=?", (mid,))      # 每句单独看：别让上一句留在聊天记录里
            brain.db.conn.commit()
        return 0
    mid = say(a.chat)
    t = time.time()
    st = gc._st(gid)
    async with st.lock:
        await gc.speak(gid, mentioned=True, owner_spoke=False, trigger=mid, who=name)
    print(f"\n先回的（{time.time() - t:.0f} 秒）：")
    n0 = len(sent)
    for segs in sent:
        for x in segs:
            print("  ·", x["data"].get("text", "") if x.get("type") == "text" else f"[{x.get('type')}]")
    run = gc.deep_running(gid)
    print("后台在认真查：" + (str(run.get("goal")) if run else "没有（这句没被分到认真查）"))
    if run:
        await asyncio.gather(*[tk for tk in list(gc._bg)], return_exceptions=True)
        print(f"\n查完交的（从他说话算起 {time.time() - t:.0f} 秒）：")
        for segs in sent[n0:]:
            for x in segs:
                if x.get("type") == "text":
                    print("  ·", x["data"].get("text", ""))
                else:
                    raw = str(x["data"].get("file") or "")
                    print(f"  · [{x.get('type')}，{len(raw) * 3 // 4 // 1024} KB]")
                    if a.png and raw.startswith("base64://"):
                        import base64
                        Path(a.png).write_bytes(base64.b64decode(raw[9:]))
        ss = gc.deep_sessions(gid)
        if ss:
            print("报告存下了：", ss[0]["report"].get("title"), "｜结论：", ss[0]["report"].get("verdict"))
    return 0


def report_text(rep: dict) -> str:
    """报告压成一段字（标题、结论、要点、说法不一样的、没查到的）：数“该提到的点提到没有”、两份报告对比都用它。"""
    rep = rep or {}
    parts = [str(rep.get("title") or ""), str(rep.get("verdict") or ""), *[f"· {x}" for x in rep.get("summary") or []]]
    for sec in rep.get("sections") or []:
        parts.append(f"## {sec.get('h') or ''}")
        parts += [f"- {p.get('text') or ''}（来源 {len(p.get('cite') or [])} 个）" for p in sec.get("points") or [] if isinstance(p, dict)]
    if rep.get("disagree"):
        parts.append("说法不一样的：" + "；".join(str(x) for x in rep["disagree"]))
    if rep.get("unknowns"):
        parts.append("没查到的：" + "；".join(str(x) for x in rep["unknowns"]))
    return "\n".join(x for x in parts if x.strip(" ·#-"))


def must_cover(text: str, must: list | None) -> tuple[int, list[str]]:
    """题库里每道题写了几个“好报告该提到的点”，每个点给几种写法，提到任意一种就算。返回（提到了几个, 没提到的各取第一种写法）。
    这是地板不是天花板：只说明没漏掉谁都会提的东西，不说明报告好。"""
    low = (text or "").lower()
    miss = [str(alts[0]) for alts in must or [] if alts and not any(str(a).lower() in low for a in alts)]
    return len([x for x in must or [] if x]) - len(miss), miss


def bank_row(qid: str, kind: str, s: dict | None, budget, secs: float, must: list | None = None) -> dict:
    """题库里一道题的结果 → 一行数。"""
    s = s or {}
    rep = s.get("report") or {}
    pts = [p for sec in rep.get("sections") or [] for p in sec.get("points") or []]
    text = report_text(rep)
    covered, missed = must_cover(text, must)
    srcs = [x for x in rep.get("sources") or [] if isinstance(x, dict)]
    return {"id": qid, "kind": kind, "ok": bool(rep.get("summary") or rep.get("sections")), "seconds": round(secs),
            "searches": int(getattr(budget, "n_search", 0)), "opens": int(getattr(budget, "n_page", 0)),
            "pages": int(s.get("pages") or 0), "findings": int(s.get("n_findings") or 0),
            "dropped": int(s.get("dropped") or 0), "dropped_points": int(s.get("dropped_points") or 0),
            "points": len(pts), "sources": len(rep.get("sources") or []), "unknowns": len(rep.get("unknowns") or []),
            "disagree": len(rep.get("disagree") or []), "title": str(rep.get("title") or "")[:30],
            "must": len([x for x in must or [] if x]), "covered": covered, "missed": missed,
            "gap_subs": int(s.get("gap_subs") or 0), "gap_findings": int(s.get("gap_findings") or 0),
            "sites": len({str(x.get("site") or "") for x in srcs if x.get("site")}),
            "multi": sum(1 for p in pts if isinstance(p, dict) and len(p.get("cite") or []) >= 2), "text": text}


def bank_summary(rows: list[dict]) -> dict:
    """题库跑完的汇总：交出报告的比例、各项的中位数、被核对删掉的比例。"""
    ok = [r for r in rows if r["ok"]]

    def med(k):
        xs = sorted(r[k] for r in ok)
        return xs[len(xs) // 2] if xs else 0
    found = sum(r["findings"] + r["dropped"] for r in ok)
    must = sum(int(r.get("must") or 0) for r in rows)                  # 没交出报告的题，该提到的点算全没提到
    pts = sum(r["points"] for r in ok)
    wrote = pts + sum(r["dropped_points"] for r in ok)
    return {"n": len(rows), "ok": len(ok), "seconds": med("seconds"), "pages": med("pages"), "findings": med("findings"),
            "sources": med("sources"), "points": med("points"),
            "dropped_rate": round(sum(r["dropped"] for r in ok) / found, 3) if found else 0.0,
            "with_unknowns": sum(1 for r in ok if r["unknowns"]), "with_disagree": sum(1 for r in ok if r["disagree"]),
            "thin": [r["id"] for r in ok if r["sources"] < 3 or r["pages"] < 3],
            "coverage": round(sum(int(r.get("covered") or 0) for r in ok) / must, 3) if must else None,
            "gap_runs": sum(1 for r in ok if r.get("gap_subs")), "gap_findings": sum(int(r.get("gap_findings") or 0) for r in ok),
            "sites": sorted(int(r.get("sites") or 0) for r in ok)[len(ok) // 2] if ok else 0,
            "multi_rate": round(sum(int(r.get("multi") or 0) for r in ok) / pts, 3) if pts else 0.0,
            "dropped_points_rate": round(sum(r["dropped_points"] for r in ok) / wrote, 3) if wrote else 0.0}


JUDGE = """下面是同一个题目的两份调研报告（甲、乙），都是给群友看的。只看内容，不看谁长。
题目：{q}

# 甲
{a}

# 乙
{b}

按这四条各比一次（每条写 "甲" / "乙" / "平"）：
- cover：题目问到的几点，谁答得更全（没答到的点算缺）
- concrete：谁的具体东西更多（数字、名字、日期、是谁说的），空话更少
- honest：谁把“没查到 / 说法不一样 / 只有一家说”交代得更清楚，没有把猜的写成定论
- useful：群友看完，谁的更能直接拿来做决定 / 讲给别人听
最后 overall 写总的谁更好（"甲" / "乙" / "平"），why 一句话。
只输出 JSON：{{"cover": "", "concrete": "", "honest": "", "useful": "", "overall": "", "why": ""}}"""
DIMS = ("cover", "concrete", "honest", "useful", "overall")


def side_by_side(a: dict, b: dict) -> list[str]:
    """两次题库结果并排：每项数一行。"""
    sa, sb = a.get("summary") or {}, b.get("summary") or {}
    name = {"ok": "交出报告（道）", "seconds": "用时中位数（秒）", "pages": "读到的原文（中位数）", "findings": "发现（中位数）",
            "points": "报告要点（中位数）", "sources": "来源（中位数）", "sites": "来自几个站（中位数）", "coverage": "该提到的点提到了",
            "multi_rate": "两个以上来源撑着的要点", "dropped_rate": "核对删掉的发现", "dropped_points_rate": "核对删掉的要点",
            "gap_runs": "补查了的题（道）", "gap_findings": "补查补回的发现（条）", "with_unknowns": "写了没查到的（道）",
            "with_disagree": "写了说法不一样的（道）"}
    pct = {"coverage", "multi_rate", "dropped_rate", "dropped_points_rate"}

    def show(v, k):
        return "—" if v is None else f"{v:.0%}" if k in pct else str(v)
    return [f"{name[k]:　<14s}{show(sa.get(k), k):>8s} → {show(sb.get(k), k):<8s}" for k in name if k in sa or k in sb]


def tally(votes: list[dict]) -> dict:
    """votes：每道题 {dim: "a" / "b" / "tie"}（正反两次判得一样才算赢，不一样算平）。→ 每一条乙赢 / 平 / 输几道。"""
    return {d: {"win": sum(1 for v in votes if v.get(d) == "b"), "tie": sum(1 for v in votes if v.get(d) == "tie"),
                "lose": sum(1 for v in votes if v.get(d) == "a")} for d in DIMS}


async def compare(a, llm=None) -> int:
    """两次题库结果比一比：先并排看数；--judge 再让模型把同一道题的两份报告两两比（甲乙对调各比一次，两次一样才算数）。"""
    from aigroup.chat.plan import lenient_json
    A, B = (json.loads(Path(p).read_text(encoding="utf-8")) for p in a.compare)
    print(f"甲：{a.compare[0]}（{A.get('tag') or A.get('ver')}）\n乙：{a.compare[1]}（{B.get('tag') or B.get('ver')}）\n")
    print("\n".join(side_by_side(A, B)))
    if not a.judge or llm is None:
        return 0
    ra, rb = {r["id"]: r for r in A.get("rows") or []}, {r["id"]: r for r in B.get("rows") or []}
    import yaml

    from aigroup.eval.fixedset import tests_file
    qs = {q["id"]: q["q"] for q in yaml.safe_load(tests_file(ROOT, "deep_questions.yaml").read_text(encoding="utf-8"))}
    both = [i for i in ra if i in rb and ra[i].get("text") and rb[i].get("text")]
    votes, lines = [], []

    async def once(q, x, y):
        raw = await llm.chat([{"role": "user", "content": JUDGE.format(q=q, a=x[:6000], b=y[:6000])}], role="helper", temperature=0.0,
                             max_tokens=400, background=True, json_mode=True, use="eval")
        d = lenient_json(raw or "") or {}
        return {k: str(d.get(k) or "").strip() for k in (*DIMS, "why")} if isinstance(d, dict) else {}
    for i in both:
        try:
            fwd, rev = await asyncio.gather(once(qs.get(i, i), ra[i]["text"], rb[i]["text"]), once(qs.get(i, i), rb[i]["text"], ra[i]["text"]))
        except Exception as e:  # noqa: BLE001
            print(f"  {i} 没比成：{e}")
            continue
        v = {}
        for d in DIMS:                                     # 正着比：甲=A 乙=B；反着比：甲=B 乙=A
            f = {"甲": "a", "乙": "b"}.get(fwd.get(d, ""), "tie")
            r = {"甲": "b", "乙": "a"}.get(rev.get(d, ""), "tie")
            v[d] = f if f == r else "tie"
        votes.append(v)
        lines.append(f"  {i:7s} 总的：{ {'a': '甲', 'b': '乙', 'tie': '平'}[v['overall']] }　{fwd.get('why', '')[:60]}")
    t = tally(votes)
    print(f"\n两两比了 {len(votes)} 道（乙 赢 / 平 / 输）：")
    for d, n in (("overall", "总的"), ("cover", "答得全"), ("concrete", "具体"), ("honest", "交代清楚"), ("useful", "有用")):
        print(f"  {n:　<5s}{t[d]['win']:3d} / {t[d]['tie']:3d} / {t[d]['lose']:3d}")
    print("\n".join(lines))
    if a.out:
        Path(a.out).write_text(json.dumps({"a": a.compare[0], "b": a.compare[1], "tally": t, "votes": dict(zip(both, votes))},
                                          ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


async def run_bank(a, gc, gid, home: Path) -> int:
    """41.0 题库：一道一道跑（不并行——并行会互相抢搜索的额度，数字不稳），每道题存一行。"""
    import yaml

    from aigroup.agent.deep import DeepBudget
    from aigroup.eval.fixedset import tests_file
    qs = yaml.safe_load(tests_file(ROOT, "deep_questions.yaml").read_text(encoding="utf-8"))
    if a.bank and a.bank < len(qs):                       # 抽几道：每一类轮着取，各类都有
        kinds: dict[str, list] = {}
        for q in qs:
            kinds.setdefault(q["kind"], []).append(q)
        picked, i = [], 0
        while len(picked) < a.bank:
            for k in kinds.values():
                if i < len(k) and len(picked) < a.bank:
                    picked.append(k[i])
            i += 1
        qs = picked
    g = gc.gk(gid)
    rows = []
    t_all = time.time()
    for n, q in enumerate(qs, 1):
        t0 = time.time()
        budget = DeepBudget(searches=int(g.get("deep_searches", 60)), pages=int(g.get("deep_pages", 24)),
                            deadline=t0 + float(g.get("deep_minutes", 8)) * 60)
        try:
            s = await gc._deep_work(gid, q["q"], "群友", q["q"], budget, t0)
        except Exception as e:  # noqa: BLE001
            print(f"  {q['id']} 出错：{e}", flush=True)
            s = None
        r = bank_row(q["id"], q["kind"], s, budget, time.time() - t0, q.get("must"))
        rows.append(r)
        print(f"[{n}/{len(qs)}] {r['id']:7s} {'✓' if r['ok'] else '✗'} {r['seconds']:4d} 秒　读到 {r['pages']:2d} 个原文　发现 {r['findings']:2d} 条"
              f"（删 {r['dropped']}）　报告 {r['points']:2d} 点 / {r['sources']:2d} 个来源　该提到的 {r['covered']}/{r['must']}"
              + (f"　补查 {r['gap_subs']} 人 +{r['gap_findings']} 条" if r["gap_subs"] else "")
              + (f"　没提到：{'、'.join(r['missed'][:3])}" if r["missed"] else "") + f"　{r['title']}", flush=True)
    summ = bank_summary(rows)
    print(f"\n题库 {summ['n']} 道：交出报告 {summ['ok']} 道；中位数——用时 {summ['seconds']} 秒、读到 {summ['pages']} 个原文、"
          f"{summ['findings']} 条发现、报告 {summ['points']} 点 / {summ['sources']} 个来源；核对删掉的发现占 {summ['dropped_rate']:.0%}；"
          f"{summ['with_unknowns']} 道写了没查到的、{summ['with_disagree']} 道写了说法不一样的"
          + (f"；来源或原文不到 3 个的：{'、'.join(summ['thin'])}" if summ["thin"] else ""))
    print(f"42.0 加的：该提到的点提到了 {summ['coverage']:.0%}；" if summ["coverage"] is not None else "42.0 加的：", end="")
    print(f"两个以上来源撑着的要点占 {summ['multi_rate']:.0%}；写报告时被核对删掉的要点占 {summ['dropped_points_rate']:.0%}；"
          f"{summ['gap_runs']} 道补查了一轮（补回 {summ['gap_findings']} 条发现）")
    summ["usd"] = round(float(gc.brain.llm.stats().get("usd", 0) or 0), 3)
    print(f"花了约 ${summ['usd']}")
    from aigroup import __version__
    d = home / "data" / "deep_eval"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{time.strftime('%Y%m%d-%H%M')}-bank{'-' + a.tag if a.tag else ''}.json"
    f.write_text(json.dumps({"ts": time.time(), "ver": __version__, "tag": a.tag, "minutes": round((time.time() - t_all) / 60, 1),
                             "summary": summ, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"明细：{f}")
    return 0 if summ["ok"] >= max(1, summ["n"] * 0.8) else 1


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--q", default="", help="要认真查的题目（群友的原话）")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--png", default="", help="长图存到哪")
    ap.add_argument("--out", default="", help="整个结果另存成 JSON")
    ap.add_argument("--say", action="store_true", help="再让她按报告写一轮要说的话（只打印）")
    ap.add_argument("--set", nargs="*", default=[], help="临时改开关，k=v")
    ap.add_argument("--route", nargs="*", default=[], help="只看路由怎么分：每句话当成群友 @ 她说的")
    ap.add_argument("--chat", default="", help="当成群友 @ 她说了这句，整条路走一遍（只记不发）")
    ap.add_argument("--bank", nargs="?", type=int, const=0, default=None, help="跑题库；后面跟数字 = 只抽这么多道（各类轮着取）")
    ap.add_argument("--tag", default="", help="题库结果的文件名里带上这个（比如版本号）")
    ap.add_argument("--thinking", nargs="*", default=[], help="43.0 这一次把某个用途的思考档换成别的，用途=档（比如 deep_plan=high）；只影响这一次")
    ap.add_argument("--no-gap", action="store_true", help="42.0 不补查那一轮（拿来和带补查的比）")
    ap.add_argument("--compare", nargs=2, default=None, metavar=("甲.json", "乙.json"), help="两次题库结果并排看")
    ap.add_argument("--judge", action="store_true", help="--compare 时再让模型两两比报告（正反各一次）")
    a = ap.parse_args()
    home = (ROOT / a.home) if not Path(a.home).is_absolute() else Path(a.home)
    tmp = Path(tempfile.mkdtemp(prefix="deep_"))
    try:
        for name in ("config.yaml", "config.llm.yaml", ".env"):
            if (home / name).exists():
                shutil.copy(home / name, tmp / name)
        shutil.copytree(home / "persona", tmp / "persona")
        (tmp / "data").mkdir()
        src = sqlite3.connect(f"file:{home / 'data' / 'group.db'}?mode=ro", uri=True)
        with sqlite3.connect(tmp / "data" / "group.db") as dst:
            src.backup(dst)
        src.close()
        copy_ids(home, tmp)
        os.environ["AIGROUP_HOME"] = str(tmp)
        from aigroup.core.config import load_config
        cfg = load_config(tmp / "config.yaml")
        if a.probe:
            return await probe(cfg)
        if a.no_gap:
            from aigroup.agent import deep as _deep
            _deep.GAP_SUBS = 0
        if a.compare:
            if a.judge:
                from aigroup.brain import GroupBrain
                return await compare(a, GroupBrain(cfg).llm)
            return await compare(a)
        if not (a.q or a.route or a.chat or a.bank is not None):
            print("要写 --q / --route / --chat / --bank，或者 --probe")
            return 2
        from aigroup.agent.deep import DeepBudget, deep_block
        from aigroup.brain import GroupBrain
        from aigroup.chat.group import GroupChat
        from aigroup.wechat.bot import WeChatBot
        brain = GroupBrain(cfg)
        q = cfg.get("wechat") or {}
        ob = WeChatBot(dict(q), Path(cfg.root))
        sent: list = []

        async def send_group(gid, segs):                   # 只记不发
            sent.append(segs)
            return 900000000 + len(sent)

        async def call(action, **p):
            return []
        ob.send_group, ob.call = send_group, call
        gc = GroupChat(cfg, brain, ob, 0, [ob.gid(g) for g in ob.groups], [])
        gid = sorted(gc.groups)[0]
        for x in a.thinking:
            use, _, eff = x.partition("=")
            brain.llm.set_thinking(use, eff, save=False)
        kv = {}
        for x in a.set:
            k, _, v = x.partition("=")
            kv[k] = {"true": True, "false": False}.get(v.lower(), float(v) if v.replace(".", "", 1).isdigit() else v)
        gc.g.update({"agent": True, "pace": 0, **kv})
        for o in gc.gover.values():
            o.update({"agent": True, "pace": 0, **kv})
        g = gc.gk(gid)
        t0 = time.time()
        if a.route or a.chat:
            return await chat_modes(a, gc, gid, sent, brain)
        if a.bank is not None:
            return await run_bank(a, gc, gid, home)
        budget = DeepBudget(searches=int(g.get("deep_searches", 60)), pages=int(g.get("deep_pages", 24)),
                            deadline=t0 + float(g.get("deep_minutes", 8)) * 60)
        s = await gc._deep_work(gid, a.q, "群友", a.q, budget, t0)
        rep = (s or {}).get("report") or {}
        print(f"\n=== 用时 {time.time() - t0:.0f} 秒；搜了 {budget.n_search} 次，打开 {budget.n_page} 次（成功读到 {(s or {}).get('pages', 0)} 个原文）；"
              f"{(s or {}).get('n_findings', 0)} 条发现，删了 {(s or {}).get('dropped', 0)} 条对不上出处的、{(s or {}).get('dropped_points', 0)} 处对不上数字的 ===")
        print("题目：", (s or {}).get("question"))
        for x in (s or {}).get("subs") or []:
            print(f"  子问题「{x['q'][:40]}」{x['rounds']} 轮 {x['seconds']:.0f} 秒，打开 {x['opened']} 个原文，交了 {x.get('findings', 0)} 条"
                  + ("，到点交卷" if x["forced"] else "，轮数用满" if x.get("full") else "")
                  + (f"，出错：{x['error']}" if x["error"] else ""))
        print("\n" + json.dumps(rep, ensure_ascii=False, indent=1))
        png = None
        if rep and (rep.get("summary") or rep.get("sections")):
            from aigroup.agent.report_image import render_report
            png = render_report(rep, f"{brain.now():%Y-%m-%d} · 查了 {max(1, round((time.time() - t0) / 60))} 分钟 · 打开了 {s.get('pages', 0)} 个网页",
                                brain.persona.name, str((cfg.get("net") or {}).get("font_file") or ""))
            if a.png and png:
                Path(a.png).write_bytes(png)
                print(f"\n长图：{a.png}（{len(png) // 1024} KB）")
            elif not png:
                print("\n长图没画出来（没有 Pillow 或者中文字体）")
            s["image"] = bool(png)
            if a.say:
                st = gc._st(gid)
                async with st.lock:
                    await gc.speak(gid, mentioned=False, owner_spoke=False, trigger=None, who="群友",
                                   why="你刚才答应群友去认真查这件事，现在查完了：把结果告诉他，照下面“怎么说”来。",
                                   web=deep_block(s, fresh=True, asker="群友"), must=True, may_rewrite=True)
                print("\n她会这么说（没发出去）：")
                for segs in sent:
                    for x in segs:
                        if x.get("type") == "text":
                            print("  ·", x["data"].get("text", ""))
        if a.out:
            Path(a.out).write_text(json.dumps({"session": {k: v for k, v in (s or {}).items()}, "seconds": round(time.time() - t0, 1)},
                                              ensure_ascii=False, indent=1), encoding="utf-8")
        for task in list(getattr(gc, "_bg", []) or []):
            task.cancel()
        return 0 if rep else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

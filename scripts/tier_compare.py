"""41.0 思考档对比：同一批固定用例（回归集），不开思考和开各档各跑几遍，看值不值得开。

    python scripts/tier_compare.py --use judge                    挑句子的裁判：off / low / high 各跑 2 遍
    python scripts/tier_compare.py --use room --runs 3
    python scripts/tier_compare.py --use judge --efforts off --runs 1 --tag weekly     每周对一次（看换版以后认出的条数变没变）
    python scripts/tier_compare.py --use judge --modes json,vote3,yesno --runs 2       42.0 裁判换问法：问 3 次按多数、只问一个字看概率
    python scripts/tier_compare.py --use judge --modes json,topic --real 100           43.0 换一种尺度（排期 joke_topic），再加她真说过、复核打过分的话
    python scripts/tier_compare.py --use judge --modes topic,when --real 100           45.0 裁判看得到时间、知道她在回哪一句（比过，没上）
    （不写 --modes 时，裁判用线上现在的那把尺子：排期 joke_topic 开了就是“玩笑也得接住”那把。打印和存的结果里都写明是哪把，换过尺子的两周别直接比）

怎么算值得开（aigroup/eval/fixedset.verdict）：这一档的每一遍都比不开思考的每一遍认出得多（高出两遍之间的波动），
误伤没变多，而且中位耗时慢不过 2 秒（--slower）。同一个模型同一批用例跑两遍，认出的条数本来就会差两三条
（12-17：63～67 / 99），只比一遍看不出真假。

只读线上配置和回归集，不发群、不写数据库；明细存 <home>/data/tier_compare/时间-用途.json，小屋“大模型”页会列最近几次。
花费：不开思考一遍几分钱；high 一遍大约贵三到五倍（思考的 token 按输出算钱）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


SCALE = {"json": "原来的尺度", "topic": "玩笑也得接住", "when": "看得到时间和在回谁"}          # 裁判的几把尺子（fixedset.live_mode 说线上现在用哪把；when 只在对比里有）


def line(effort: str, runs: list[dict], use: str) -> str:
    key, tot = ("ok", "total") if use == "room" else ("hit", "total")
    got = "、".join(f"{r[key]}/{r[tot]}" for r in runs)
    fp = "" if use == "room" else "　误伤 " + "、".join(str(r["fp"]) for r in runs)
    p50 = sorted(r["p50_ms"] for r in runs)[len(runs) // 2] / 1000
    p90 = max(r["p90_ms"] for r in runs) / 1000
    usd = sum(r["usd"] for r in runs) / len(runs)
    err = sum(r["errors"] for r in runs)
    ar = int(runs[0].get("arguable") or 0)
    return (f"  {effort:<5} 认出 {got}{fp}　中位 {p50:.1f} 秒　九成 {p90:.1f} 秒　一遍约 ¥{usd * 7.2:.2f}"
            + (f"　没问成 {err} 次" if err else "") + (f"　两可 {ar} 条不算" if ar else ""))


async def compare_modes(a, llm, cases, home: Path, chain) -> int:
    """42.0 裁判的几种问法在同一批用例上比：认出 / 误伤 / 耗时 / 花费；yesno 另外给出各个门槛的认出和误伤、
    和“线上的问法 + 只问一个字的把握”合起来的结果。12-23 比过一次：另外两种都不比线上的好，线上没换。"""
    from aigroup import __version__
    from aigroup.eval import fixedset
    modes = [m for m in dict.fromkeys(x.strip() for x in a.modes.split(",")) if m in (*SCALE, "vote3", "yesno")]
    res: dict[str, list[dict]] = {}
    for m in modes:
        for k in range(a.runs):
            t0 = time.time()
            r = await fixedset.run_judge(llm, cases, effort="off", conc=a.conc, mode=m)
            res.setdefault(m, []).append(r)
            print(f"  …{m} 第 {k + 1} 遍：认出 {r['hit']}/{r['total']}，误伤 {r['fp']}/{r['clean']}（{time.time() - t0:.0f} 秒，${r['usd']:.4f}）", flush=True)
    print("\n结果（认出 / 该认出的；误伤 / 不该命中的；中位耗时；一遍花多少）")
    name = {**SCALE, "vote3": "问 3 次按多数", "yesno": "只问一个字"}
    name[a.live] += "（线上现在）"
    for m in modes:
        rs = res[m]
        print(f"  {name[m]:　<12s}认出 {'、'.join(str(r['hit']) for r in rs)} / {rs[0]['total']}　误伤 {'、'.join(str(r['fp']) for r in rs)} / {rs[0]['clean']}"
              f"　{sorted(r['p50_ms'] for r in rs)[len(rs) // 2]} 毫秒　${sum(r['usd'] for r in rs) / len(rs):.4f}")
    if res[modes[0]][0].get("arguable"):
        print(f"  （用例里标了两可的 {res[modes[0]][0]['arguable']} 条照样问，但不算进认出和误伤；其中认出："
              + "；".join(f"{name[m]} {'、'.join(str(r['arguable_hit']) for r in res[m])}" for m in modes) + "）")
    out = {"ts": time.time(), "use": "judge-modes", "ver": __version__, "tag": a.tag, "model": llm.profiles[chain[0]].model if chain else "",
           "runs": a.runs, "modes": {m: [{k: v for k, v in r.items() if k != "items"} for r in res[m]] for m in modes}}
    if a.real:
        import sqlite3
        conn = sqlite3.connect(f"file:{home / 'data' / 'group.db'}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        real = fixedset.real_lines(conn, a.real)
        print(f"\n她真说过、复核打过分的话（4～5 分的不该拦，2 分以下标了没接住的该认出）：共 {len(real)} 句")
        for m in [m for m in modes if m in SCALE]:
            r = await fixedset.run_judge(llm, real, effort="off", conc=a.conc, mode=m)
            out.setdefault("real", {})[m] = {k: r[k] for k in ("hit", "total", "fp", "clean", "usd")}
            print(f"  {name[m]:　<12s}没接住的认出 {r['hit']} / {r['total']}　好话多拦 {r['fp']} / {r['clean']}　${r['usd']:.4f}")
    if "vote3" in res:
        out["vote3_split"] = [sum(1 for x in r["items"] if x.get("split")) for r in res["vote3"]]
        print(f"  问 3 次里 3 票不一致的用例：{'、'.join(map(str, out['vote3_split']))} 条")
    if "yesno" in res:
        y = res["yesno"][0]["items"]
        out["yesno_auc"], out["yesno_sweep"] = fixedset.auc_of(y), fixedset.sweep(y)
        print(f"\n只问一个字：把握能把两类分开的程度（AUC）{out['yesno_auc']}；门槛取不同的数：")
        for s in out["yesno_sweep"]:
            print(f"    ≥ {s['t']:.2f}　认出 {s['hit']}/{s['total']}　误伤 {s['fp']}/{s['clean']}")
        if "json" in res:
            base = res["json"][0]["items"]
            grid = [(hi, lo) for hi in (0.7, 0.8, 0.85, 0.9, 0.95) for lo in (0.0, 0.05, 0.1, 0.2)]
            out["combine"] = [fixedset.combine(base, y, hi, lo) for hi, lo in grid]
            b = res["json"][0]
            print(f"\n线上的问法 + 只问一个字的把握（没挑出毛病但把握 ≥ hi 算有；挑出了但把握 ≤ lo 不算）；只用线上的问法是 认出 {b['hit']}/{b['total']}、误伤 {b['fp']}/{b['clean']}：")
            for c in out["combine"]:
                print(f"    hi {c['hi']:.2f} lo {c['lo']:.2f}　认出 {c['hit']}/{c['total']}　误伤 {c['fp']}/{c['clean']}　翻成有 {c['up']}、撤掉 {c['down']}")
    out["items"] = {m: [r["items"] for r in res[m]] for m in modes}
    d = home / "data" / "tier_compare"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{time.strftime('%Y%m%d-%H%M')}-judge-modes{'-' + a.tag if a.tag else ''}.json"
    f.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n明细：{f}")
    return 0


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--use", choices=["judge", "room"], default="judge")
    ap.add_argument("--efforts", default="off,low,high")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--conc", type=int, default=4)
    ap.add_argument("--slower", type=float, default=2.0, help="中位耗时最多能慢几秒")
    ap.add_argument("--strict", action="store_true", help="多比一种：不开思考，但用严格模式的工具调用出 JSON（DeepSeek Beta）")
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--tag", default="")
    ap.add_argument("--modes", default="", help="42.0 裁判的几种问法各跑几遍：json（线上的）、vote3（问 3 次按多数）、yesno（只问一个字看概率）；43.0 topic（排期 joke_topic 的尺度）；45.0 when（看得到时间和在回谁，没上）")
    ap.add_argument("--real", type=int, default=0, help="43.0 和 --modes 一起用：再拿这么多句她真说过、复核打过分的话比一遍")
    a = ap.parse_args()
    home = ROOT / a.home
    if home.exists():
        os.environ.setdefault("AIGROUP_HOME", str(home))
        os.environ.setdefault("AIGROUP_CHANNEL", "wechat")
    from aigroup import __version__
    from aigroup.core.config import load_config
    from aigroup.eval import fixedset
    from aigroup.llm.client import LLM
    from aigroup.llm.models import norm_effort
    cfg = load_config(home / "config.yaml")
    a.live = fixedset.live_mode(cfg)
    llm = LLM(cfg)
    judge_cases, room_cases = fixedset.split_cases(fixedset.load_cases(ROOT))
    cases = room_cases if a.use == "room" else judge_cases
    efforts = list(dict.fromkeys(norm_effort(x) for x in a.efforts.split(",") if x.strip())) or ["off"]
    chain = llm.routes.get("judge") or llm.routes.get("gate") or llm.routes.get("chat") or []
    print(f"用途：{a.use}　用例 {len(cases)} 条　接口 {chain[0] if chain else '？'}"
          f"（{llm.profiles[chain[0]].model if chain else ''}）　各跑 {a.runs} 遍"
          + (f"　尺子：{SCALE[a.live]}" if a.use == "judge" and not a.modes else ""), flush=True)
    res: dict[str, list[dict]] = {}
    if a.modes and a.use == "judge":
        return await compare_modes(a, llm, cases, home, chain)
    if a.strict:
        efforts.append("strict")
    for e in efforts:
        llm.strict_tools = {a.use} if e == "strict" else set()
        eff = "off" if e == "strict" else e
        for k in range(a.runs):
            t0 = time.time()
            if a.use == "room":
                r = await fixedset.run_room(llm, cases, effort=eff, conc=a.conc)
            else:
                r = await fixedset.run_judge(llm, cases, effort=eff, conc=a.conc, mode=a.live)
            res.setdefault(e, []).append(r)
            print(f"  …{e} 第 {k + 1} 遍：{r['ok'] if a.use == 'room' else r['hit']}/{r['total']}（{time.time() - t0:.0f} 秒）", flush=True)
    llm.strict_tools = set()
    if a.strict and not all(getattr(llm.profiles[n], "strict_ok", True) for n in chain[:1]):
        print("  （严格模式被接口拒绝了，strict 那几遍其实是按老办法跑的，不算数）")
    print("\n结果")
    for e in efforts:
        print(line(e, res[e], a.use))
    out = {"ts": time.time(), "use": a.use, "ver": __version__, "tag": a.tag, "model": llm.profiles[chain[0]].model if chain else "",
           "runs": a.runs, "scale": a.live if a.use == "judge" else "", "efforts": {}, "verdicts": {}}
    key = "ok" if a.use == "room" else "hit"
    for e in efforts:
        out["efforts"][e] = [{k: v for k, v in r.items() if k != "items"} for r in res[e]]
        if e != "off" and "off" in res:
            ok, why = fixedset.verdict(res["off"], res[e], key=key, max_slower_s=a.slower)
            out["verdicts"][e] = {"on": ok, "why": why}
            print(f"  {e}：{'建议开' if ok else '不开'}——{why}")
    # 每一档里两遍结果不一样的用例（波动出在哪几条上）
    flips = {}
    for e in efforts:
        by = {}
        for r in res[e]:
            for x in r["items"]:
                by.setdefault(x["id"], []).append(bool(x.get("good" if a.use == "room" else "bad")))
        flips[e] = sorted(i for i, v in by.items() if len(set(v)) > 1)
    out["flips"] = flips
    out["items"] = {e: [r["items"] for r in res[e]] for e in efforts}
    d = home / "data" / "tier_compare"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{time.strftime('%Y%m%d-%H%M')}-{a.use}{'-' + a.tag if a.tag else ''}.json"
    f.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n明细：{f}")


if __name__ == "__main__":
    asyncio.run(main())

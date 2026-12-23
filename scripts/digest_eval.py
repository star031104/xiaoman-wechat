"""43.0 记忆整理的思考档对比：同一段聊天，不开思考和开各档各整理一遍，看“该记的记住了几件、多记了几件”。

    python scripts/digest_eval.py --home home/wechat                                   off / low / high，挑“该记的”最多的 12 段
    python scripts/digest_eval.py --home home/wechat --efforts off,high --windows 20 --runs 2

怎么量：
- 该记的 = 每天复核以后留下来的事（复核补记的 + 整理时记对的），每件都知道出自哪条消息
- 在库的临时副本上，把时间退回到那段聊天刚说完：后面的聊天、那以后记的事、笔记和印象都拿掉，再按线上同一份提示词整理
- 对不对得上由模型判（几档用同一个裁判、同一份提示词，不知道哪份是哪档）；复核时扔掉的那些也一起对，看多记的里有多少是“以前就扔过的”
只读线上的库，不发群、不写线上；明细存 <home>/data/tier_compare/digest-时间.json（里面有群友的事，别外传）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
WIN = 80                                    # 线上整理一次看最近 80 条
REAL_TIME = time.time
MATCH = """下面是从同一段聊天里记下来的事，分三份。
# 甲（该记的）
{t}
# 乙（这次记的）
{e}
# 丙（以前记过、后来被扔掉的）
{d}

乙里每一条，说的是甲里哪一条的事？说的是同一件事才算（措辞不同没关系；只是同一个人、不是同一件事的不算）。对不上甲的，再看是不是丙里的事。
只输出 JSON：{{"乙的编号": "甲的编号" 或 "丙的编号" 或 ""}}，比如 {{"E1": "T2", "E2": "", "E3": "D1"}}"""


def windows(db, gid: int, k: int, least: int) -> list[dict]:
    """→ [{end, start, truth, dropped}]，从新到旧。一段聊天 = 连着的 80 条；挑“该记的”多的那几段，互相不重叠。"""
    ids = [int(r[0]) for r in db.conn.execute("SELECT id FROM qq_group_messages WHERE group_id=? ORDER BY id", (gid,))]
    pos = {m: i for i, m in enumerate(ids)}
    fs = [dict(r) for r in db.conn.execute(
        "SELECT id, text, msg_id, review, subject_id FROM qq_facts WHERE group_id=? AND kind='fact' AND msg_id IS NOT NULL", (gid,))]
    good = [f for f in fs if f["review"] in ("ok", "claude") and int(f["msg_id"]) in pos]
    bad = [f for f in fs if f["review"] == "drop" and int(f["msg_id"]) in pos]
    out, used = [], set()
    cand = []
    for f in good:
        end = min(len(ids) - 1, pos[int(f["msg_id"])] + 12)
        span = range(max(0, end - WIN + 1), end + 1)
        cand.append((sum(1 for g in good if pos[int(g["msg_id"])] in span), end))
    for n, end in sorted(set(cand), reverse=True):
        span = range(max(0, end - WIN + 1), end + 1)
        if n < least or used & set(span) or len(out) >= k:
            continue
        used |= set(span)
        out.append({"end": ids[end], "start": ids[span[0]], "truth": [g for g in good if pos[int(g["msg_id"])] in span],
                    "dropped": [g for g in bad if pos[int(g["msg_id"])] in span]})
    return sorted(out, key=lambda w: -w["end"])


def rewind(gc, gid: int, w: dict) -> float:
    """把这个临时副本退回到这段聊天刚说完的时候。返回那时候的时间。"""
    c = gc.db.conn
    t0, t1 = (float(c.execute("SELECT ts FROM qq_group_messages WHERE id=?", (w[k],)).fetchone()[0]) for k in ("start", "end"))
    c.execute("DELETE FROM qq_group_messages WHERE group_id=? AND id>?", (gid, w["end"]))
    c.execute("DELETE FROM qq_facts WHERE group_id=? AND (created>=? OR msg_id>=?)", (gid, t0, w["start"]))
    c.execute("UPDATE qq_profiles SET note=''")
    c.execute("DELETE FROM kv WHERE k LIKE 'qq_group_notes%' OR k LIKE 'qq_group_norms%' OR k LIKE 'qq_self_notes%' OR k LIKE 'mem_new_%' OR k LIKE 'qq_memes_%'")
    c.commit()
    return t1


def facts_of(gc, text: str) -> list[str]:
    from aigroup.memory.digest import normalize_digest_lines
    out = []
    for x in gc._tagged(normalize_digest_lines(text), "事", 200)[:6]:
        p = [y.strip() for y in x.replace("｜", "|").split("|")]
        if len(p) >= 2 and p[1]:
            out.append(f"{p[0]}：{p[1][:60]}")
    return out


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--efforts", default="off,low,high")
    ap.add_argument("--windows", type=int, default=12)
    ap.add_argument("--least", type=int, default=2, help="一段里至少有几件该记的才拿来考")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--conc", type=int, default=3)
    ap.add_argument("--max-tokens", type=int, default=6000, help="回答最多多长（思考另算）；给少了，开思考的那几档会想到一半没字了")
    a = ap.parse_args()
    home = Path(a.home) if Path(a.home).is_absolute() else ROOT / a.home
    from aigroup.eval.sandbox import open_sandbox
    gc, gid, _sent, close = open_sandbox(home)
    llm, efforts = gc.brain.llm, [x for x in a.efforts.split(",") if x]
    wins = windows(gc.db, gid, a.windows, a.least)
    jobs = []
    for w in wins:                                      # 从新到旧，一段一段往回退：提示词先都拼好，再一起问模型
        t = rewind(gc, gid, w)
        time.time = lambda t=t: t + 60
        ids = [int(k) for k in gc.names(gid)][:20]
        jobs.append((w, gc._digest_prompt(gid, gc.transcript(gid, WIN, quoted=True), ids)[0]))
        time.time = REAL_TIME
    print(f"{len(wins)} 段聊天，该记的一共 {sum(len(w['truth']) for w in wins)} 件，复核扔掉过的 {sum(len(w['dropped']) for w in wins)} 件", flush=True)
    sem, rows = asyncio.Semaphore(a.conc), []

    async def one(w, prompt, eff, run):
        async with sem:
            t0, before = REAL_TIME(), float(llm.stats().get("usd", 0) or 0)
            try:
                out = await llm.chat([{"role": "user", "content": prompt}], role="memory", background=True, use="digest_eval", effort=eff,
                                     max_tokens=a.max_tokens)
            except Exception as e:  # noqa: BLE001
                rows.append({"end": w["end"], "effort": eff, "run": run, "error": str(e)[:120]})
                return
            sec, got = REAL_TIME() - t0, facts_of(gc, out)
            t = "\n".join(f"T{i + 1} {f['subject_id'] or '群'}：{f['text']}" for i, f in enumerate(w["truth"]))
            d = "\n".join(f"D{i + 1} {f['subject_id'] or '群'}：{f['text']}" for i, f in enumerate(w["dropped"])) or "（没有）"
            m = {}
            if got:
                q = MATCH.format(t=t, d=d, e="\n".join(f"E{i + 1} {x}" for i, x in enumerate(got)))
                for _ in range(2):
                    try:
                        m = json.loads(await llm.chat([{"role": "user", "content": q}], role="helper", background=True, json_mode=True,
                                                      use="digest_judge", temperature=0.0))
                        break
                    except Exception:  # noqa: BLE001
                        continue
            hit = {v for v in m.values() if str(v).startswith("T")}
            rows.append({"end": w["end"], "effort": eff, "run": run, "truth": len(w["truth"]), "hit": len(hit), "got": len(got),
                         "old_drop": sum(1 for v in m.values() if str(v).startswith("D")), "sec": round(sec, 1),
                         "usd": float(llm.stats().get("usd", 0) or 0) - before, "facts": got, "match": m,
                         "want": [f["text"] for f in w["truth"]]})
    try:
        await asyncio.gather(*(one(w, p, e, r) for r in range(a.runs) for e in efforts for w, p in jobs))
    finally:
        close()
    for e in efforts:
        xs = [r for r in rows if r["effort"] == e and not r.get("error")]
        if not xs:
            print(f"  {e:<5} 没问成")
            continue
        n, h, g, d = (sum(r[k] for r in xs) for k in ("truth", "hit", "got", "old_drop"))
        by_run = "、".join(f"{sum(r['hit'] for r in xs if r['run'] == k)}/{sum(r['truth'] for r in xs if r['run'] == k)}" for k in range(a.runs))
        sec = sorted(r["sec"] for r in xs)[len(xs) // 2]
        print(f"  {e:<5} 该记的记住 {h}/{n} = {h / max(1, n):.0%}（每遍 {by_run}）　一共记了 {g} 件，对得上的 {h / max(1, g):.0%}，"
              f"以前扔过的 {d} 件　中位 {sec:.0f} 秒　没问成 {sum(1 for r in rows if r['effort'] == e and r.get('error'))}", flush=True)
    d = home / "data" / "tier_compare"
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"digest-{datetime.now():%Y%m%d-%H%M}.json"
    f.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print("明细：", f)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("AIGROUP_CHANNEL", "wechat")
    sys.exit(asyncio.run(main()))

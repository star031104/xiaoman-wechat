"""42.0 回忆放开（排期里的 recall_wide）离线比一比：同一批问题，“只装最近 4000 条” 和 “全量 + 带前后” 各走一遍，看想不想得起来。

做法（在数据库副本上，线上不动）：
- 从群友说过的话里抽 n 句有内容的（一半在最近 4000 条以外——以前想不起来的那段，一半在以内），
  让模型把每句改成“过了很久以后群友会怎么问起这件事”的问句（不照抄原词）；题目存 data/recall_eval.json，以后都用这一套；
- 每道题走两遍线上同样的 recall：窄的（max_docs=4000）和放开的（wide=True）。原话在给出的几条里（或者在带出来的前后句里）算想起来；
- 再量两样：建索引要多久、问一次要多久（各 20 次取中位数）。
用法：python scripts/recall_eval.py [--home home/wechat] [--n 60] [--rebuild] [-v]
结果追加到 data/memory_eval_runs.jsonl（kind=recall_wide）。出题那一步问模型一次（几分钱），别的不花钱。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

QPROMPT = """下面是一个朋友群里以前有人说过的几句话。每句出一道“过了很久以后，群友可能会怎么问起这件事”的问题：口语、短，
不要照抄原句里的词（换个说法，原句里的词最多留一两个要紧的名字）。答案就是那句话。只输出 JSON：{"编号": "问题"}。

%s"""


def pick(rows: list[dict], cut_id: int, n: int, seed: int = 42) -> list[dict]:
    """抽 n 句：一半在 cut_id 以前（窄索引装不到的），一半在以后。只要群友自己打的、够长的、不是纯注解的。"""
    from aigroup.memory.facts import own_words
    ok = [r for r in rows if r["role"] == "user" and len(own_words(r["content"])) >= 12 and not r["content"].startswith("[")]
    old, new = [r for r in ok if r["id"] < cut_id], [r for r in ok if r["id"] >= cut_id]
    rnd = random.Random(seed)
    rnd.shuffle(old)
    rnd.shuffle(new)
    k = min(n // 2, len(old))
    return [{**r, "old": True} for r in old[:k]] + [{**r, "old": False} for r in new[:n - k]]


def score(items: list[dict]) -> dict:
    """items：每道题 {old, narrow, wide, wide_ctx}（想没想起来）。→ 四个比例 + 各有多少题。"""
    def rate(xs, key):
        return round(sum(1 for x in xs if x[key]) / len(xs), 3) if xs else None
    old, new = [x for x in items if x["old"]], [x for x in items if not x["old"]]
    return {"n_old": len(old), "n_new": len(new),
            "old_narrow": rate(old, "narrow"), "old_wide": rate(old, "wide"), "old_wide_ctx": rate(old, "wide_ctx"),
            "new_narrow": rate(new, "narrow"), "new_wide": rate(new, "wide"), "new_wide_ctx": rate(new, "wide_ctx"),
            "lost": sum(1 for x in items if x["narrow"] and not x["wide"])}       # 窄的想得起、放开反而想不起的（被更老的挤掉了）


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    home = (ROOT / a.home) if not Path(a.home).is_absolute() else Path(a.home)
    tmp = Path(tempfile.mkdtemp(prefix="recalleval_"))
    try:
        for name in ("config.yaml", "config.llm.yaml", ".env"):
            if (home / name).exists():
                shutil.copy(home / name, tmp / name)
        if (home / "persona").exists():
            shutil.copytree(home / "persona", tmp / "persona")
        (tmp / "data").mkdir()
        src = sqlite3.connect(f"file:{home / 'data' / 'group.db'}?mode=ro", uri=True)
        with sqlite3.connect(tmp / "data" / "group.db") as dst:
            src.backup(dst)
        src.close()
        os.environ["AIGROUP_HOME"] = str(tmp)
        from aigroup.brain import GroupBrain
        from aigroup.chat.plan import lenient_json
        from aigroup.core.config import load_config
        from aigroup.memory.facts import WIDE_DOCS, Memory, load_embedder
        cfg = load_config(tmp / "config.yaml")
        brain = GroupBrain(cfg)
        db = brain.db
        mem = Memory(db, cfg.tz, load_embedder("", cfg))
        gid = int(db.conn.execute("SELECT group_id FROM qq_group_messages GROUP BY group_id ORDER BY COUNT(*) DESC LIMIT 1").fetchone()[0])
        rows = [dict(r) for r in db.conn.execute("SELECT id, ts, name, role, content FROM qq_group_messages WHERE group_id=? ORDER BY id", (gid,))]
        cut = rows[-4000]["id"] if len(rows) > 4000 else 0
        print(f"这个群 {len(rows)} 条消息；窄索引装最近 4000 条（编号 {cut} 以后），以前的 {sum(1 for r in rows if r['id'] < cut)} 条装不到")
        qfile = home / "data" / "recall_eval.json"
        qs = json.loads(qfile.read_text(encoding="utf-8")) if qfile.exists() and not a.rebuild else []
        if not qs:
            got = pick(rows[:-60], cut, a.n)                     # 最近 60 条还在聊天记录窗口里，不拿来出题
            for i in range(0, len(got), 15):
                part = got[i:i + 15]
                body = "\n".join(f"{k}. {r['content'][:120]}" for k, r in enumerate(part, 1))
                raw = await brain.llm.chat([{"role": "user", "content": QPROMPT % body}], role="helper", temperature=0.5, max_tokens=1500,
                                           background=True, json_mode=True, use="eval")
                d = lenient_json(raw or "") or {}
                for k, r in enumerate(part, 1):
                    q = str((d or {}).get(str(k)) or "").strip()
                    if q:
                        qs.append({"id": r["id"], "old": r["old"], "q": q})
            qfile.write_text(json.dumps(qs, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"出了 {len(qs)} 道题，存在 {qfile}")
        top = rows[-1]["id"] + 1
        items = []
        for x in qs:
            nar = mem.recall(gid, x["q"], skip_after_id=top, max_docs=4000)
            wid = mem.recall(gid, x["q"], skip_after_id=top, wide=True)
            ctx = {r["id"] for seg in mem.windows(gid, wid["messages"], top) for r in seg}
            it = {"id": x["id"], "old": bool(x["old"]), "narrow": any(m["id"] == x["id"] for m in nar["messages"]),
                  "wide": any(m["id"] == x["id"] for m in wid["messages"]), "wide_ctx": x["id"] in ctx}
            items.append(it)
            if a.v:
                print(f"  {'老' if it['old'] else '新'} 窄{'✓' if it['narrow'] else '✗'} 放开{'✓' if it['wide'] else '✗'} 带前后{'✓' if it['wide_ctx'] else '✗'}　{x['q'][:40]}")
        s = score(items)
        t = {}
        for name, n_docs in (("narrow", 4000), ("wide", WIDE_DOCS)):
            build, ask = [], []
            for _ in range(5):
                mem._idx.pop(gid, None)
                t0 = time.perf_counter()
                mem._index(gid, n_docs)
                build.append(time.perf_counter() - t0)
            for x in qs[:20]:
                t0 = time.perf_counter()
                mem.recall(gid, x["q"], skip_after_id=top, **({"wide": True} if name == "wide" else {"max_docs": 4000}))
                ask.append(time.perf_counter() - t0)
            t[name] = {"build_ms": round(statistics.median(build) * 1000), "ask_ms": round(statistics.median(ask) * 1000) if ask else 0}

        def pc(v):
            return "—" if v is None else f"{v:.0%}"
        print(f"\n老的那段（窄索引装不到的，{s['n_old']} 道）：窄 {pc(s['old_narrow'])} → 放开 {pc(s['old_wide'])}（算上带出来的前后句 {pc(s['old_wide_ctx'])}）")
        print(f"近的那段（{s['n_new']} 道）：窄 {pc(s['new_narrow'])} → 放开 {pc(s['new_wide'])}（算上前后句 {pc(s['new_wide_ctx'])}）；"
              f"窄的想得起、放开反而想不起的 {s['lost']} 道")
        print(f"建索引：窄 {t['narrow']['build_ms']} 毫秒 → 放开 {t['wide']['build_ms']} 毫秒；问一次：窄 {t['narrow']['ask_ms']} 毫秒 → 放开 {t['wide']['ask_ms']} 毫秒")
        from aigroup import __version__
        with open(home / "data" / "memory_eval_runs.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "ver": __version__, "kind": "recall_wide", "n": len(items), **s, "time": t}, ensure_ascii=False) + "\n")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

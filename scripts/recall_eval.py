"""42.0 回忆放开（排期里的 recall_wide）离线比一比：同一批“过了很久以后怎么问起这件事”的题，开和不开各走一遍，看原话真进了给她看的提示词没有。

做法（在数据库副本上，线上不动）：
- 从群友说过的话里抽 n 句有内容的（一半在最近 4000 条以外——以前想不起来的那段，一半在以内），
  让模型把每句改成“过了很久以后群友会怎么问起这件事”的问句（不照抄原词）；题目存 data/recall_eval.json，以后都用这一套；
- 每道题量两步：① 检索找不找得到（只装最近 4000 条 / 全量）；② **照线上的办法把整份提示词拼出来，原话还在不在里面**。
  43.1 才加的第二步：12-23 只量了第一步（老的那段 0% → 80%），就说“够开”。12-24 补量才知道，找到的多半没进提示词——
  后面只留最近的两句、几样记忆再平分字数，带上前后就被截断，照那样开，老的只有 3/30，近的反而从 11/30 掉到 6/30；
- 再拿平常聊天的时刻看：开了以后有几成时刻会多出一段、平均多几个字（平常聊天要和没开时一样）；顺带量建索引、问一次各要多久。
用法：python scripts/recall_eval.py [--home home/wechat] [--n 60] [--moments 200] [--rebuild] [-v]
结果追加到 data/memory_eval_runs.jsonl（kind=recall_wide）。出题那一步问模型一次（几分钱），别的不花钱。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import statistics
import sys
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
    """items：每道题 {old, narrow, wide, prompt_off, prompt_on}（检索找没找到 / 没开、开了时原话进没进提示词）。→ 各项的比例 + 各有多少题。"""
    def rate(xs, key):
        return round(sum(1 for x in xs if x[key]) / len(xs), 3) if xs else None
    out = {}
    for name, xs in (("old", [x for x in items if x["old"]]), ("new", [x for x in items if not x["old"]])):
        out[f"n_{name}"] = len(xs)
        out.update({f"{name}_{k}": rate(xs, k) for k in ("narrow", "wide", "prompt_off", "prompt_on")})
    out["lost"] = sum(1 for x in items if x["prompt_off"] and not x["prompt_on"])       # 没开时在、开了反而不在的
    return out


def squeeze(t: str) -> str:
    return re.sub(r"\s+", "", str(t or ""))


def in_prompt(gold: str, prompt: str) -> bool:
    """这句原话在不在提示词里（照提示词里的写法消毒、截短以后再找；只认开头十八个字）。"""
    from aigroup.core.safety import clean_member_text
    key = squeeze(clean_member_text(gold, 80))[:18]
    return bool(key) and key in squeeze(prompt)


async def make_questions(llm, got: list[dict]) -> list[dict]:
    from aigroup.chat.plan import lenient_json
    qs = []
    for i in range(0, len(got), 15):
        part = got[i:i + 15]
        body = "\n".join(f"{k}. {r['content'][:120]}" for k, r in enumerate(part, 1))
        raw = await llm.chat([{"role": "user", "content": QPROMPT % body}], role="helper", temperature=0.5, max_tokens=1500,
                             background=True, json_mode=True, use="eval")
        d = lenient_json(raw or "") or {}
        for k, r in enumerate(part, 1):
            q = str((d or {}).get(str(k)) or "").strip()
            if q:
                qs.append({"id": r["id"], "old": r["old"], "q": q})
    return qs


async def ask_both(gc, gid: int, q: dict, gold: str, asker: int) -> dict:
    """一道题：检索那一步开和不开各找一遍；再照线上的办法拼两份提示词，看原话在不在。"""
    mem = gc.memory
    vector_ready(mem, q["q"])
    it = {"id": q["id"], "old": bool(q["old"]), "narrow": any(m["id"] == q["id"] for m in mem.recall(gid, q["q"])["messages"]),
          "wide": any(m["id"] == q["id"] for m in mem.recall(gid, q["q"], wide=True)["messages"])}
    for key, plan in (("prompt_off", {}), ("prompt_on", {"recall_wide": True})):
        gc.cfg["rollout"] = plan
        gc.db.conn.execute("UPDATE qq_facts SET last_hit=NULL")            # 半小时内给过的不再给：两遍要一样，先清掉（副本里）
        m = await gc.build_messages(gid, True, False, "群友", query=q["q"], focus=[asker])
        it[key] = in_prompt(gold, m[-1]["content"])
    return it


def vector_ready(mem, q: str, tries: int = 3) -> bool:
    """问句的向量先问好（有缓存，后面不再问）。这里问得比平时密得多，免费接口会限流：等两秒再试；还不行就返回 False——那一次只能看词，结果偏松。"""
    if mem.embedder is None:
        return True
    for _ in range(tries):
        try:
            mem.embedder.encode([q[-300:]])
            return True
        except Exception:  # noqa: BLE001
            time.sleep(2)
            if hasattr(mem.embedder, "_down_until"):
                mem.embedder._down_until = 0.0
    return False


def quiet_moments(gc, gid: int, rows: list[dict], n: int) -> dict:
    """平常聊天的时刻：开了以后有几个会多出一段原话，平均多几个字。"""
    from aigroup.eval.sandbox import batch_before
    mem, miss = gc.memory, 0
    at = [i for i in range(30, len(rows)) if rows[i]["role"] == "assistant" and rows[i - 1]["role"] == "user"][-max(n, 1):]
    more = []
    for i in at:
        b = batch_before(rows, i)
        own = [r["content"] for r in rows[max(0, i - 600):i] if r["user_id"] == b[-1]["user_id"]][-200:]
        q = " ".join(r["content"] for r in b)
        miss += not vector_ready(mem, q)
        more.append(len(mem.dug_text(mem.dig(gid, q, skip_after_id=rows[i - 30]["id"], own_texts=own))))
    hit = [x for x in more if x]
    return {"moments": len(more), "with_more": len(hit), "avg_chars": round(sum(hit) / len(hit)) if hit else 0, "no_vector": miss}


def timing(mem, gid: int, qs: list[dict]) -> dict:
    from aigroup.memory.facts import WIDE_DOCS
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
            mem.dig(gid, x["q"]) if name == "wide" else mem.recall(gid, x["q"])
            ask.append(time.perf_counter() - t0)
        t[name] = {"build_ms": round(statistics.median(build) * 1000), "ask_ms": round(statistics.median(ask) * 1000) if ask else 0}
    return t


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--moments", type=int, default=200, help="拿最近多少个平常聊天的时刻看会不会多出东西")
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    home = (ROOT / a.home) if not Path(a.home).is_absolute() else Path(a.home)
    from aigroup.eval.sandbox import open_sandbox
    gc, gid, _, close = open_sandbox(home)
    try:
        rows = [dict(r) for r in gc.db.conn.execute("SELECT id, ts, user_id, name, role, content FROM qq_group_messages WHERE group_id=? ORDER BY id", (gid,))]
        cut = rows[-4000]["id"] if len(rows) > 4000 else 0
        print(f"这个群 {len(rows)} 条消息；窄索引装最近 4000 条（编号 {cut} 以后），以前的 {sum(1 for r in rows if r['id'] < cut)} 条装不到")
        qfile = home / "data" / "recall_eval.json"
        qs = json.loads(qfile.read_text(encoding="utf-8")) if qfile.exists() and not a.rebuild else []
        if not qs:
            qs = await make_questions(gc.brain.llm, pick(rows[:-60], cut, a.n))          # 最近 60 条还在聊天记录窗口里，不拿来出题
            qfile.write_text(json.dumps(qs, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"出了 {len(qs)} 道题，存在 {qfile}")
        text = {r["id"]: r["content"] for r in rows}
        asker = next(int(r["user_id"]) for r in reversed(rows) if r["role"] == "user")
        items = []
        for x in qs:
            if x["id"] not in text:                                  # 那句后来被撤回、删掉了
                continue
            it = await ask_both(gc, gid, x, text[x["id"]], asker)
            items.append(it)
            if a.v:
                print(f"  {'老' if it['old'] else '新'} 找得到 {'✓' if it['narrow'] else '✗'}→{'✓' if it['wide'] else '✗'}"
                      f"　进提示词 {'✓' if it['prompt_off'] else '✗'}→{'✓' if it['prompt_on'] else '✗'}　{x['q'][:40]}")
        s, quiet, t = score(items), quiet_moments(gc, gid, rows, a.moments), timing(gc.memory, gid, qs)

        def pc(v):
            return "—" if v is None else f"{v:.0%}"
        for name, label in (("old", "老的那段（窄索引装不到的）"), ("new", "近的那段")):
            print(f"\n{label}{s['n_' + name]} 道：检索找得到 {pc(s[name + '_narrow'])} → {pc(s[name + '_wide'])}；"
                  f"真进了提示词 {pc(s[name + '_prompt_off'])} → {pc(s[name + '_prompt_on'])}")
        print(f"没开时在提示词里、开了反而不在的：{s['lost']} 道")
        print(f"平常聊天的 {quiet['moments']} 个时刻：{quiet['with_more']} 个会多出一段原话（平均 {quiet['avg_chars']} 个字），别的一个字不变"
              + (f"；其中 {quiet['no_vector']} 个没问到向量，只看了词" if quiet["no_vector"] else ""))
        print(f"建索引：{t['narrow']['build_ms']} → {t['wide']['build_ms']} 毫秒；问一次：{t['narrow']['ask_ms']} 毫秒，开了再多 {t['wide']['ask_ms']} 毫秒")
        from aigroup import __version__
        with open(home / "data" / "memory_eval_runs.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "ver": __version__, "kind": "recall_wide", "n": len(items), **s, "quiet": quiet, "time": t}, ensure_ascii=False) + "\n")
        return 0
    finally:
        close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

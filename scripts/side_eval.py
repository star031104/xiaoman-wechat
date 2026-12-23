"""43.0 排期 side_persona 的离线对比：被叫到、要查一会儿时先回的那一句，带不带那句人设，差多少。

    python scripts/side_eval.py --home home/wechat --n 40        拿最近 40 次真有人让她查的事，两边各写一句，评委正反各判一次

看三样：① 写出来能不能用（2～20 个字、不反问、不编“查查手机”、过底线规则；不能用的线上会换成现成的那几句）；
② 评委：哪句更像这个人随手打的；③ 是不是翻来覆去那几句（不重样的占多少）。
线上和这里用同一份提示词（chat/speak.filler_prompt、filler_clean）。不发到群里，库是副本。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
JUDGE = """朋友群里有人问了一件事，下面两句是同一个人先回的一句（她接着要去查）。她是这样一个人：
{who}

最近的聊天：
{chat}

甲：{a}
乙：{b}

哪句更像她随手打的、也更像个群友（不是客服、不是助手）？差不多就写“平”。只输出 JSON：{{"win": "甲 / 乙 / 平", "why": "十来个字"}}"""


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--n", type=int, default=40)
    a = ap.parse_args()
    home = Path(a.home) if Path(a.home).is_absolute() else ROOT / a.home
    from aigroup.chat.speak import filler_clean, filler_prompt
    from aigroup.eval.sandbox import open_sandbox
    from aigroup.llm.client import parse_json
    gc, _gid, _sent, close = open_sandbox(home)
    try:
        p, llm, sem = gc.brain.persona, gc.brain.llm, asyncio.Semaphore(6)
        logs = [x for x in gc.db.get("agent_log") or [] if isinstance(x, dict) and x.get("goal") and x.get("gid") and x.get("ts")][-a.n:]

        def chat_at(x) -> str:
            rows = gc.db.conn.execute("SELECT role, name, content FROM qq_group_messages WHERE group_id=? AND ts<? ORDER BY id DESC LIMIT 4",
                                      (int(x["gid"]), float(x["ts"]) + 1)).fetchall()
            return "\n".join(f"{p.name if r['role'] == 'assistant' else r['name']}：{str(r['content'])[:80]}" for r in reversed(rows))

        async def write(x, chat: str, voice: str) -> str:
            async with sem:
                out = await llm.chat([{"role": "user", "content": filler_prompt(p.name, p.identity or "", str(x["goal"]), chat, [], voice)}],
                                     role="gate", temperature=0.9, max_tokens=30)
            t = filler_clean(out)
            return t if t and gc.side_line_ok(int(x["gid"]), t) else ""

        async def pick(who: str, chat: str, one: str, two: str) -> str:
            async with sem:
                out = await llm.chat([{"role": "user", "content": JUDGE.format(who=who, chat=chat, a=one, b=two)}], role="judge", temperature=0.0,
                                     max_tokens=80, json_mode=True, use="eval")
            return str((parse_json(out, {}) or {}).get("win") or "平").strip()[:1]

        async def one(x) -> dict:
            gid, chat = int(x["gid"]), chat_at(x)
            voice = gc.v2_anchor(gid) if gc.v2(gid) else gc.anchor()
            plain, side = await asyncio.gather(write(x, chat, ""), write(x, chat, voice))
            win = "平"
            if plain and side and plain != side:
                w1, w2 = await asyncio.gather(pick(voice, chat, plain, side), pick(voice, chat, side, plain))
                win = "带" if (w1, w2) == ("乙", "甲") else "不带" if (w1, w2) == ("甲", "乙") else "平"
            return {"plain": plain, "side": side, "win": win}
        rows = await asyncio.gather(*(one(x) for x in logs))
        usd = float(llm.stats().get("usd", 0) or 0)
    finally:
        close()
    n = len(rows) or 1
    for k, name in (("plain", "不带"), ("side", "带人设")):
        ok = [r[k] for r in rows if r[k]]
        print(f"{name}：能用 {len(ok)}/{len(rows)}，不重样的 {len(set(ok))}，平均 {sum(map(len, ok)) / (len(ok) or 1):.1f} 个字　例：{' / '.join(list(dict.fromkeys(ok))[:8])}")
    w = {k: sum(r["win"] == k for r in rows) for k in ("带", "不带", "平")}
    print(f"评委（正反各判一次，两次一致才算）：带人设赢 {w['带']}、不带赢 {w['不带']}、平 {w['平']}（{100 * w['带'] / n:.0f}% / {100 * w['不带'] / n:.0f}%）；今天的花费记到 ${usd:.4f}")
    out = home / "data" / "replay_pairs"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"side-{time.strftime('%Y%m%d-%H%M')}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

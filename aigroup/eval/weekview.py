"""38.7 小屋首页的两块：她为什么没说话（没被叫到的时刻按原因分）、她这周说得怎么样（每天复核打的分）。
周报的取数脚本（_daily_report/week.py）用的是同一套原因分类。"""
from __future__ import annotations

import collections
import re

REASONS = (("额度", "额度用完|够多了"), ("冷却 / 刚说过", "冷却|已经说了|再等|歇会"), ("安静期", "安静|嫌你|闭嘴"),
           ("局面判断", "^局面"), ("在跟别人说", "跟别人说"), ("门槛没过", "不太想插话"))


def why_kind(why: str) -> str:
    w = str(why or "")
    for k, pat in REASONS:
        if re.search(pat, w):
            return k
    return "她自己选了不说" if w else "其他"


def silence(db, gid: int, t0: float, t1: float) -> dict:
    """没被叫到的时刻：一共几次、她说了几次、没说的按原因各几次（多的在前）。"""
    rows = db.conn.execute("SELECT spoke, why FROM qq_gate_log WHERE group_id=? AND ts>=? AND ts<? AND mentioned=0",
                           (gid, t0, t1)).fetchall()
    cn = collections.Counter(why_kind(r["why"]) for r in rows if not r["spoke"])
    return {"moments": len(rows), "spoke": sum(1 for r in rows if r["spoke"]), "reasons": cn.most_common()}


def quality(db, gid: int, t0: float, t1: float) -> dict:
    """这段时间她说的话里复核打过分的：均分、2 分及以下几句、最常见的毛病、最好和最差各两句。"""
    rows = db.conn.execute(
        "SELECT m.id, m.content, s.score, s.tags, s.better FROM qq_group_messages m LEFT JOIN qq_human_score s "
        "ON s.msg_id=m.id AND s.src='claude-review' WHERE m.group_id=? AND m.role='assistant' AND m.ts>=? AND m.ts<? "
        "AND m.content NOT LIKE '[表情包%' ORDER BY m.id", (gid, t0, t1)).fetchall()
    sc = [r for r in rows if r["score"] is not None]
    tags = collections.Counter(t for r in sc for t in str(r["tags"] or "").split("、") if t and t != "好")
    pick = lambda r: {"said": str(r["content"] or "")[:80], "score": int(r["score"]), "tags": str(r["tags"] or ""),      # noqa: E731
                      "better": str(r["better"] or "")[:80]}
    best = sorted(sc, key=lambda r: (-int(r["score"]), "好" not in str(r["tags"] or ""), -r["id"]))[:2]
    worst = sorted([r for r in sc if int(r["score"]) <= 2], key=lambda r: (int(r["score"]), -r["id"]))[:2]
    return {"said": len(rows), "scored": len(sc), "avg": round(sum(int(r["score"]) for r in sc) / len(sc), 2) if sc else None,
            "low": sum(1 for r in sc if int(r["score"]) <= 2), "tags": tags.most_common(3),
            "best": [pick(r) for r in best if int(r["score"]) >= 4], "worst": [pick(r) for r in worst]}

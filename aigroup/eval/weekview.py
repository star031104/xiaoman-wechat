"""38.7 小屋首页的两块：她为什么没说话（没被叫到的时刻按原因分）、她这周说得怎么样（每天复核打的分）。
周报的取数脚本（_daily_report/week.py）用的是同一套原因分类。"""
from __future__ import annotations

import collections
import json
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
        "SELECT m.id, m.content, s.score, s.tags, s.better, s.adds FROM qq_group_messages m LEFT JOIN qq_human_score s "
        "ON s.msg_id=m.id AND s.src='claude-review' WHERE m.group_id=? AND m.role='assistant' AND m.ts>=? AND m.ts<? "
        "AND m.content NOT LIKE '[表情包%' ORDER BY m.id", (gid, t0, t1)).fetchall()
    sc = [r for r in rows if r["score"] is not None]
    tags = collections.Counter(t for r in sc for t in str(r["tags"] or "").split("、") if t and t != "好")
    pick = lambda r: {"said": str(r["content"] or "")[:80], "score": int(r["score"]), "tags": str(r["tags"] or ""),      # noqa: E731
                      "better": str(r["better"] or "")[:80]}
    best = sorted(sc, key=lambda r: (-int(r["score"]), "好" not in str(r["tags"] or ""), -r["id"]))[:2]
    worst = sorted([r for r in sc if int(r["score"]) <= 2], key=lambda r: (int(r["score"]), -r["id"]))[:2]
    ad = [int(r["adds"]) for r in sc if "adds" in r.keys() and r["adds"] is not None]      # 40.0 复核顺手记的“带了多少新东西”（0~3）
    return {"said": len(rows), "scored": len(sc), "avg": round(sum(int(r["score"]) for r in sc) / len(sc), 2) if sc else None,
            "low": sum(1 for r in sc if int(r["score"]) <= 2), "tags": tags.most_common(3),
            "best": [pick(r) for r in best if int(r["score"]) >= 4], "worst": [pick(r) for r in worst],
            "adds_n": len(ad), "adds_avg": round(sum(ad) / len(ad), 2) if ad else None, "adds_zero": sum(1 for x in ad if x == 0)}


def talk(db, gid: int, t0: float, t1: float) -> dict:
    """40.0 “有没有人想跟她说话”和“她的话里空话占多少”：
    called  这段时间群友冲她说了几条（@ 她、叫她名字、回复她、戳她：消息上记的 to_her）
    said    她说了几轮；direct 其中说完有人直接回她的几轮
    judged  发出去的那句有“带了什么新东西”记录的几轮（40.0 排序版裁判才有）；empty 其中裁判说“没带新东西”的几轮
    held    因为几句都没带新东西、她没说的几轮
    空话率 = empty / judged。只有分均分（没毛病）不够：分数能一直涨，群友照样可以不想理她。"""
    called = db.conn.execute("SELECT COUNT(*) FROM qq_group_messages WHERE group_id=? AND ts>=? AND ts<? AND role='user' AND to_her=1",
                             (gid, t0, t1)).fetchone()[0]
    eff = db.conn.execute("SELECT direct FROM qq_reply_effect WHERE group_id=? AND ts>=? AND ts<?", (gid, t0, t1)).fetchall()
    judged = empty = held = 0
    for r in db.conn.execute("SELECT outcome, quality FROM qq_trace WHERE group_id=? AND ts>=? AND ts<? AND quality LIKE '%\"cands\"%'",
                             (gid, t0, t1)).fetchall():
        try:
            q = json.loads(r["quality"])
        except (TypeError, ValueError):
            continue
        if q.get("empty"):
            held += 1
            continue
        if r["outcome"] != "say" or not isinstance(q.get("cands"), list):
            continue
        c = next((x for x in q["cands"] if x.get("k") == q.get("chosen")), None)
        if c is None or "adds" not in c:
            continue
        judged += 1
        empty += c.get("adds") == "无"
    return {"called": int(called), "said": len(eff), "direct": sum(1 for r in eff if r["direct"]), "judged": judged, "empty": empty,
            "held": held, "empty_rate": round(empty / judged, 3) if judged else None}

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
    """这段时间她说的话里复核打过分的：均分、2 分及以下几句、最常见的毛病、最好和最差各两句。
    41.0 打分口径换过版（qq_human_score.rubric）：只算这段时间里最新那一版口径打的分——两版口径的分不能混着平均。
    rubric = 算的是哪一版；other = 这段时间里按旧口径打的有几句（没算进均分）。"""
    rows = db.conn.execute(
        "SELECT m.id, m.content, s.score, s.tags, s.better, s.adds, s.rubric FROM qq_group_messages m LEFT JOIN qq_human_score s "
        "ON s.msg_id=m.id AND s.src='claude-review' WHERE m.group_id=? AND m.role='assistant' AND m.ts>=? AND m.ts<? "
        "AND m.content NOT LIKE '[表情包%' ORDER BY m.id", (gid, t0, t1)).fetchall()
    allsc = [r for r in rows if r["score"] is not None]
    rubric = str(allsc[-1]["rubric"] or "") if allsc else ""
    sc = [r for r in allsc if str(r["rubric"] or "") == rubric]
    tags = collections.Counter(t for r in sc for t in str(r["tags"] or "").split("、") if t and t != "好")
    pick = lambda r: {"said": str(r["content"] or "")[:80], "score": int(r["score"]), "tags": str(r["tags"] or ""),      # noqa: E731
                      "better": str(r["better"] or "")[:80]}
    best = sorted(sc, key=lambda r: (-int(r["score"]), "好" not in str(r["tags"] or ""), -r["id"]))[:2]
    worst = sorted([r for r in sc if int(r["score"]) <= 2], key=lambda r: (int(r["score"]), -r["id"]))[:2]
    ad = [int(r["adds"]) for r in sc if "adds" in r.keys() and r["adds"] is not None]      # 40.0 复核顺手记的“带了多少新东西”（0~3）
    return {"said": len(rows), "scored": len(sc), "rubric": rubric, "other": len(allsc) - len(sc),
            "avg": round(sum(int(r["score"]) for r in sc) / len(sc), 2) if sc else None,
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


def bursts(db, gid: int, t0: float, t1: float, gap: float = 180.0) -> dict:
    """41.0 连发：她连着说的几条算一串（中间没有群友说话、前后隔不到 gap 秒）。一串 1 条 / 2 条 / 3 条以上各几串。
    复核标的“连发”是人看出来的；这个数是数出来的，两个版本可以直接比。"""
    rows = db.conn.execute("SELECT ts, role FROM qq_group_messages WHERE group_id=? AND ts>=? AND ts<? ORDER BY id",
                           (gid, t0, t1)).fetchall()
    runs, cur, last = [], 0, 0.0
    for r in rows:
        if r["role"] == "assistant" and cur and float(r["ts"]) - last < gap:
            cur += 1
        else:
            if cur:
                runs.append(cur)
            cur = 1 if r["role"] == "assistant" else 0
        last = float(r["ts"])
    if cur:
        runs.append(cur)
    return {"runs": len(runs), "one": sum(1 for x in runs if x == 1), "two": sum(1 for x in runs if x == 2),
            "three_up": sum(1 for x in runs if x >= 3), "max": max(runs or [0])}


def early(db, gid: int, t0: float, t1: float, within: float = 6.0) -> dict:
    """43.0 说早了：她一开口，她在接的那个人 within 秒以内又发了一条。这么短来不及看完她的再打字，是他那时候还没说完。
    n 她接话接了几次（上一条是 3 分钟以内群友说的）；early 其中说早了几次；ids 那几句的编号（最近的在前）。只数，不拦。"""
    rows = db.conn.execute("SELECT id, ts, role, user_id FROM qq_group_messages WHERE group_id=? AND ts>=? AND ts<? ORDER BY ts, id",
                           (gid, t0, t1)).fetchall()
    n, ids = 0, []
    for i, r in enumerate(rows):
        last = rows[i - 1] if i else None
        if r["role"] != "assistant" or last is None or last["role"] == "assistant" or float(r["ts"]) - float(last["ts"]) > 180:
            continue
        n += 1
        soon = (x for x in rows[i + 1:i + 10] if float(x["ts"]) - float(r["ts"]) <= within)
        if any(x["role"] == "user" and x["user_id"] == last["user_id"] for x in soon):
            ids.append(int(r["id"]))
    return {"n": n, "early": len(ids), "ids": ids[::-1][:10]}


def moments(db, gid: int, t0: float, t1: float) -> dict:
    """41.0 她发出去的那些轮，这一刻各是哪种（chat/moment.py 记在回放的计划里）：{种类: 几轮}。"""
    out: collections.Counter = collections.Counter()
    for r in db.conn.execute("SELECT plan FROM qq_trace WHERE group_id=? AND ts>=? AND ts<? AND outcome='say' AND plan LIKE '%\"moment\"%'",
                             (gid, t0, t1)).fetchall():
        try:
            out[str((json.loads(r["plan"]) or {}).get("moment") or "")] += 1
        except (TypeError, ValueError):
            continue
    out.pop("", None)
    return dict(out.most_common())


def four(db, gid: int, t0: float, t1: float) -> dict:
    """41.0 周报表格里的四个数：主指标、冲她说的条数、空话占比、“带了多少新东西”的均值；外加连发。
    复核的均分会跟着口径变（40.0 换过一版），这四个数不靠打分口径：前三个只看群友的反应和裁判的记录。"""
    from aigroup.eval.metrics import main_metric
    m, t, q = main_metric(db, gid, t0, t1), talk(db, gid, t0, t1), quality(db, gid, t0, t1)
    return {"main_good": m["good"], "main_done": m["done"], "main_rate": m["rate"], "main_ci": m["ci"], "disliked": m["disliked"],
            "called": t["called"], "said": t["said"], "direct": t["direct"],
            "empty": t["empty"], "judged": t["judged"], "empty_rate": t["empty_rate"], "held": t["held"],
            "adds_avg": q["adds_avg"], "adds_n": q["adds_n"], "adds_zero": q["adds_zero"],
            "avg": q["avg"], "scored": q["scored"], "low": q["low"], "rubric": q["rubric"], "other_rubric": q["other"],
            "bursts": bursts(db, gid, t0, t1), "early": early(db, gid, t0, t1), "moments": moments(db, gid, t0, t1)}


# ---------------- 42.0 “写得太干净”先有数 ----------------
import re as _re  # noqa: E402

_NOTE = _re.compile(r"\[[^\[\]]{0,600}\]")
_END_PUNCT = _re.compile(r"[。！？!?.~～…，,；;、]$")
_EMOJI_ONLY = _re.compile(r"^[\s\W\d_]*$")


def _style(rows: list) -> dict:
    """一批消息的“干净度”：只看字面，不问模型。rows：按时间排的 (ts, 文字)。
    end_punct  句末带标点的占比（真人随手打字大多不带句号）
    avg_len    平均几个字（方括号里的注解不算）
    one_char   只有一两个字的占比；emoji_only 纯表情 / 纯符号的占比
    per_burst  一口气说几条（两条之间不超过 60 秒算一口气）"""
    texts = [(_NOTE.sub("", str(t or "")).strip(), float(ts)) for ts, t in rows]
    texts = [(t, ts) for t, ts in texts if t]
    n = len(texts)
    if not n:
        return {"n": 0, "end_punct": None, "avg_len": None, "one_char": None, "emoji_only": None, "per_burst": None}
    bursts, last = 0, None
    for _, ts in texts:
        if last is None or ts - last > 60:
            bursts += 1
        last = ts
    return {"n": n, "end_punct": round(sum(1 for t, _ in texts if _END_PUNCT.search(t)) / n, 3),
            "avg_len": round(sum(len(t) for t, _ in texts) / n, 1),
            "one_char": round(sum(1 for t, _ in texts if len(t) <= 2) / n, 3),
            "emoji_only": round(sum(1 for t, _ in texts if _EMOJI_ONLY.match(t)) / n, 3),
            "per_burst": round(n / bursts, 2)}


def clean(db, gid: int, t0: float, t1: float) -> dict:
    """42.0 她和群友的“干净度”并排（只看、不改）：她的句末标点、字数、一口气几条，离群友差多远。
    群友按人各算一遍再取中位数（话多的人不把别人盖掉）；群友那边至少 20 句才算。"""
    rows = db.conn.execute("SELECT ts, role, user_id, content FROM qq_group_messages WHERE group_id=? AND ts>=? AND ts<? ORDER BY id",
                           (gid, t0, t1)).fetchall()
    her = _style([(r["ts"], r["content"]) for r in rows if r["role"] == "assistant"])
    by: dict = {}
    for r in rows:
        if r["role"] == "user":
            by.setdefault(r["user_id"], []).append((r["ts"], r["content"]))
    each = [s for s in (_style(v) for v in by.values()) if s["n"] >= 20]

    def med(key):
        xs = sorted(s[key] for s in each if s[key] is not None)
        return xs[len(xs) // 2] if xs else None
    friends = {"people": len(each), "n": sum(s["n"] for s in each), **{k: med(k) for k in ("end_punct", "avg_len", "one_char", "emoji_only", "per_burst")}}
    return {"her": her, "friends": friends}


def audit_agree(db, gid: int, t0: float | None = None, t1: float | None = None) -> dict:
    """42.0 每天的复核和管理的人“改判”（小屋首页那一块）对一次：一致的占多少，不一致的是打高了多还是打低了多，按复核当时给的分看。
    t0 / t1 不给 = 全部改判。"""
    from aigroup.eval import audit
    audit.ensure(db)
    rows = [r for r in db.conn.execute("SELECT claude, verdict, ts FROM qq_audit WHERE group_id=?", (gid,)).fetchall()
            if (t0 is None or float(r["ts"]) >= t0) and (t1 is None or float(r["ts"]) < t1)]
    n = len(rows)
    by: dict = {}
    for r in rows:
        b = by.setdefault(int(r["claude"]), {"n": 0, "ok": 0, "high": 0, "low": 0})
        b["n"] += 1
        b[r["verdict"] if r["verdict"] in ("ok", "high", "low") else "ok"] += 1
    return {"n": n, "ok": sum(b["ok"] for b in by.values()), "high": sum(b["high"] for b in by.values()),
            "low": sum(b["low"] for b in by.values()), "agree": round(sum(b["ok"] for b in by.values()) / n, 3) if n else None,
            "by_score": {str(k): by[k] for k in sorted(by)}}

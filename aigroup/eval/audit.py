"""38.7 改判：每天的复核是 Claude 打分，标注里用户自己判的不到两成——Claude 判偏了会直接变成她的偏差。
每周从最近 7 天复核打过分的话里抽 QUOTA 句给用户看：差不多 / 打高了 / 打低了。结果有两个用处：
小屋显示“你和 Claude 一致 X%”；不一致的那些带进第二天的复核导出里，让复核照用户的口径校准。"""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta

QUOTA = 30
VERDICTS = ("ok", "high", "low")
SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    trace TEXT NOT NULL UNIQUE,       -- qq_human_score.trace
    msg_id INTEGER,
    said TEXT NOT NULL DEFAULT '',
    claude INTEGER NOT NULL,          -- 复核当时打的分
    verdict TEXT NOT NULL,            -- ok 差不多 / high 打高了 / low 打低了
    ts REAL NOT NULL
);
"""


def ensure(db) -> None:
    db.conn.executescript(SCHEMA)


def week_start(now: datetime) -> float:
    d = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())
    return d.timestamp()


def stats(db, gid: int, now: datetime) -> dict:
    ensure(db)
    rows = db.conn.execute("SELECT verdict, ts FROM qq_audit WHERE group_id=?", (gid,)).fetchall()
    n = len(rows)
    ok = sum(1 for r in rows if r["verdict"] == "ok")
    done = sum(1 for r in rows if float(r["ts"]) >= week_start(now))
    return {"quota": QUOTA, "done_week": done, "n": n, "agree": round(ok / n, 3) if n else None,
            "high": sum(1 for r in rows if r["verdict"] == "high"), "low": sum(1 for r in rows if r["verdict"] == "low")}


def _pool(db, gid: int, now_ts: float) -> list:
    rows = db.conn.execute(
        "SELECT s.trace, s.msg_id, s.said, s.context, s.score, s.tags, s.better, m.ts AS mts FROM qq_human_score s "
        "JOIN qq_group_messages m ON m.id=s.msg_id WHERE s.group_id=? AND s.src='claude-review' AND m.ts>=? "
        "AND s.said NOT LIKE '[表情包%' AND s.trace NOT IN (SELECT trace FROM qq_audit)", (gid, now_ts - 7 * 86400)).fetchall()
    key = lambda r: hashlib.sha1(str(r["trace"]).encode()).hexdigest()      # noqa: E731  每句的顺序固定，不随刷新变
    low = sorted([r for r in rows if int(r["score"]) <= 2], key=key)
    rest = sorted([r for r in rows if int(r["score"]) > 2], key=key)
    out = []                               # 低分和其他的轮着来：低分最要紧（它会让她的话在聊天记录里被截短、不进例子库）
    while low or rest:
        if low:
            out.append(low.pop(0))
        if rest:
            out.append(rest.pop(0))
    return out


def next_items(db, gid: int, now: datetime, k: int = 5) -> dict:
    st = stats(db, gid, now)
    pool = _pool(db, gid, now.timestamp())
    left = max(0, min(QUOTA - st["done_week"], len(pool)))
    items = [{"trace": r["trace"], "said": str(r["said"] or ""), "context": [x for x in str(r["context"] or "").splitlines() if x][-4:],
              "score": int(r["score"]), "tags": str(r["tags"] or ""), "better": str(r["better"] or ""),
              "when": time.strftime("%m-%d %H:%M", time.localtime(float(r["mts"])))} for r in pool[:min(k, left)]]
    return {"items": items, "left": left, "stats": st}


def answer(db, gid: int, trace: str, verdict: str) -> bool:
    ensure(db)
    if verdict not in VERDICTS:
        return False
    r = db.conn.execute("SELECT msg_id, said, score FROM qq_human_score WHERE trace=? AND group_id=? AND src='claude-review'",
                        (trace, gid)).fetchone()
    if not r:
        return False
    db.conn.execute("INSERT OR REPLACE INTO qq_audit(group_id, trace, msg_id, said, claude, verdict, ts) VALUES (?,?,?,?,?,?,?)",
                    (gid, trace, r["msg_id"], str(r["said"] or ""), int(r["score"]), verdict, time.time()))
    db.conn.commit()
    return True


def for_review(db, gid: int, days: float = 21, limit: int = 20) -> list[dict]:
    """用户不同意的那些（最近 days 天）：复核导出里带上，照这个校准。"""
    ensure(db)
    rows = db.conn.execute("SELECT said, claude, verdict FROM qq_audit WHERE group_id=? AND verdict!='ok' AND ts>? "
                           "ORDER BY ts DESC LIMIT ?", (gid, time.time() - days * 86400, limit)).fetchall()
    return [{"said": r["said"], "claude": int(r["claude"]), "verdict": r["verdict"]} for r in rows]

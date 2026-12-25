"""39.0 主指标 + 小事件日志。

主指标（每周看它、两个版本比它）：她主动开口（没人叫她）的话里，
  被接住（效果评估 score≥0.6：有人直接接她的话 / 接着她的话题 / 她说的对象回了）
  而且之后 10 分钟里没让群友嫌（没进安静期；她自己说“先不说”的不算）
的比例。复核打分会漂（换模型、换评分标准都会变），这个数只看群友的反应，最不会骗人。

45.0 起“被接住”只当个数看，不当好坏：这个群本来就聊得乱，没人接多半和她说得好不好无关（2026-12-25 定的）。
所以另外把这几句分成四种数出来：有人直接回她、顺着聊下去、大家在聊别的、当时没人说话。要看好坏，看“被嫌”和复核的分。

qq_events：只追加的小事件（进安静期、复核没成功……），主指标里的“被嫌”就从这里看。
"""
from __future__ import annotations

import logging
import sqlite3
import time

from .stats import wilson

log = logging.getLogger("aigroup.metrics")

EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_events (           -- 39.0 只追加的小事件：进安静期（hush）……
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    group_id INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_qq_events ON qq_events(group_id, kind, ts);
"""
SELF_HUSH = "她自己说了先不说"
WINDOW = 600.0


def log_event(db, gid: int, kind: str, note: str = "", ts: float | None = None):
    row = (float(ts or time.time()), int(gid or 0), str(kind)[:20], str(note or "")[:120])
    try:
        db.conn.execute("INSERT INTO qq_events(ts, group_id, kind, note) VALUES (?,?,?,?)", row)
    except sqlite3.DatabaseError:
        db.conn.executescript(EVENTS_SCHEMA)
        db.conn.execute("INSERT INTO qq_events(ts, group_id, kind, note) VALUES (?,?,?,?)", row)
    db.conn.commit()


def _hushes(db, gid: int, a: float, z: float) -> list[float]:
    try:
        return [float(r["ts"]) for r in db.conn.execute(
            "SELECT ts FROM qq_events WHERE group_id=? AND kind='hush' AND ts>=? AND ts<? AND note!=?",
            (gid, a, z, SELF_HUSH))]
    except sqlite3.DatabaseError:
        return []


def main_metric(db, gid: int, a: float, z: float, window: float = WINDOW) -> dict:
    """[a, z) 里她主动开口的那些：n 句、算完效果 done 句、被接住 engaged、被嫌 disliked、两样都好 good、比例和 95% 区间。
    45.0 被接住的里面有人直接回她的 direct；没接的分两种：大家在聊别的 passed_by、当时没人说话 alone。"""
    rows = db.conn.execute("SELECT ts, done, score, direct FROM qq_reply_effect WHERE group_id=? AND mentioned=0 AND ts>=? AND ts<?",
                           (gid, a, z)).fetchall()
    hs = _hushes(db, gid, a, z + window)
    done = [r for r in rows if r["done"]]
    eng = dis = good = 0
    for r in done:
        e = float(r["score"] or 0) >= 0.6
        d = any(float(r["ts"]) < h <= float(r["ts"]) + window for h in hs)
        eng += e
        dis += d
        good += e and not d
    lo, hi = wilson(good, len(done))
    alone = sum(1 for r in done if float(r["score"] or 0) <= 0)
    return {"n": len(rows), "done": len(done), "engaged": eng, "disliked": dis, "good": good,
            "direct": sum(1 for r in done if r["direct"]), "passed_by": len(done) - eng - alone, "alone": alone,
            "rate": round(good / len(done), 3) if done else None, "ci": [round(lo, 3), round(hi, 3)] if done else None}

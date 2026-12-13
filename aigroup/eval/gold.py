"""39.0 金标准（gold set）：一组冻结的“该不该开口”时刻，只拿来考试，不拿来调参。

以前门槛的权重是拿全部标注训练的，再拿同一批标注算“和标注一致 x%”——等于拿练习题考试。
这里从已经标过的时刻里按层抽 200 个（叫到 / 没叫到 × 当时说了 / 因为什么没说 × 时段），标签冻结进 qq_gold；
gate.labeled_rows 训练时跳过这些时刻。以后每次改门槛、改提示词，都在这 200 个上看：
  - 当时的整条流水线：说了 / 没说 和标注对不对得上；
  - 门槛重新打分：用现在的权重重算概率，该接的时刻排得比不该接的靠前的比例（AUC）。

    python scripts/gold.py sample --n 200      # 抽（已经在金标准里的不会重复抽）
    python scripts/gold.py eval                 # 考
"""
from __future__ import annotations

import collections
import json
import random
import sqlite3
import time

GOLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_gold (            -- 39.0 金标准：冻结的时刻和标注，只考试不调参
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gate_id INTEGER NOT NULL UNIQUE,
    group_id INTEGER NOT NULL,
    ts REAL NOT NULL,
    stratum TEXT NOT NULL DEFAULT '',
    label INTEGER NOT NULL,                   -- 1 该接 / 0 不该接（冻结时从 qq_gate_log.human 抄过来）
    src TEXT NOT NULL DEFAULT '',             -- 谁标的：'' 你 / claude
    added REAL NOT NULL
);
"""
LABELED = ("human IN (0, 1) AND NOT (human=0 AND IFNULL(human_why,'')='说的不对')")


def gold_ids(db) -> set[int]:
    try:
        return {int(r["gate_id"]) for r in db.conn.execute("SELECT gate_id FROM qq_gold")}
    except sqlite3.OperationalError:
        return set()


def stratum(r, tz=None) -> str:
    from datetime import datetime

    from aigroup.eval.weekview import why_kind
    h = datetime.fromtimestamp(float(r["ts"]), tz).hour
    band = "夜" if h < 7 else "上午" if h < 12 else "下午" if h < 18 else "晚上"
    return f"{'叫到' if r['mentioned'] else '没叫'}|{'说了' if r['spoke'] else why_kind(r['why'])}|{band}"


def sample(db, n: int = 200, seed: int = 39, gid: int | None = None, tz=None) -> int:
    """按层抽：每层按它在标注里占的比例分名额，每层至少 1 个。返回这次加了几个。"""
    db.conn.executescript(GOLD_SCHEMA)
    have = gold_ids(db)
    rows = [r for r in db.conn.execute(
        "SELECT id, ts, group_id, mentioned, spoke, why, human, IFNULL(human_src,'') src FROM qq_gate_log WHERE "
        + LABELED + (" AND group_id=?" if gid else ""), (gid,) if gid else ()).fetchall() if int(r["id"]) not in have]
    if not rows or n <= 0:
        return 0
    by: dict[str, list] = collections.defaultdict(list)
    for r in rows:
        by[stratum(r, tz)].append(r)
    rnd = random.Random(seed)
    for v in by.values():
        rnd.shuffle(v)
    take = min(n, len(rows))
    quota = {k: max(1, round(take * len(v) / len(rows))) for k, v in by.items()}
    picked = []
    while len(picked) < take and any(by.values()):          # 名额加起来可能多一点 / 少一点：轮着取，取满为止
        for k in sorted(by, key=lambda k: -quota[k]):
            if by[k] and quota[k] > 0 and len(picked) < take:
                picked.append((k, by[k].pop()))
                quota[k] -= 1
        if all(q <= 0 or not by[k] for k, q in quota.items()):
            quota = {k: 1 for k in by}
    now = time.time()
    db.conn.executemany("INSERT OR IGNORE INTO qq_gold(gate_id, group_id, ts, stratum, label, src, added) VALUES (?,?,?,?,?,?,?)",
                        [(int(r["id"]), int(r["group_id"]), float(r["ts"]), k, int(r["human"]), r["src"], now)
                         for k, r in picked])
    db.conn.commit()
    return len(picked)


def auc(pos: list[float], neg: list[float]) -> float | None:
    if not pos or not neg:
        return None
    wins = sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
    return round(wins / (len(pos) * len(neg)), 3)


def evaluate(db, weights: dict | None = None, gid: int | None = None) -> dict:
    """在金标准上考：当时的流水线（说了没说）、现在的门槛权重重新打分（AUC、按当时的门槛线判的对错）。"""
    from aigroup.chat.gate import likelihood
    try:
        rows = db.conn.execute(
            "SELECT k.label, k.stratum, g.spoke, g.mentioned, g.p, g.threshold, g.feats FROM qq_gold k "
            "JOIN qq_gate_log g ON g.id=k.gate_id" + (" WHERE k.group_id=?" if gid else ""), (gid,) if gid else ()).fetchall()
    except sqlite3.OperationalError:
        rows = []
    if not rows:
        return {"n": 0}
    cm = collections.Counter((int(r["spoke"]), int(r["label"])) for r in rows)
    tp, fp, fn, tn = cm[(1, 1)], cm[(1, 0)], cm[(0, 1)], cm[(0, 0)]
    pos, neg, right = [], [], 0
    for r in rows:
        try:
            f = json.loads(r["feats"] or "{}")
        except ValueError:
            f = {}
        p = likelihood(f, weights) if weights is not None else float(r["p"])
        (pos if r["label"] else neg).append(p)
        right += (p >= float(r["threshold"])) == bool(r["label"])
    per = collections.defaultdict(lambda: [0, 0])
    for r in rows:
        k = r["stratum"].split("|")[1] if "|" in r["stratum"] else r["stratum"]
        per[k][0] += 1
        per[k][1] += int(r["spoke"]) == int(r["label"])
    return {"n": len(rows), "should": tp + fn, "pipeline": {
        "agree": round((tp + tn) / len(rows), 3), "precision": round(tp / (tp + fp), 3) if tp + fp else None,
        "recall": round(tp / (tp + fn), 3) if tp + fn else None, "tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "gate": {"auc": auc(pos, neg), "agree_at_threshold": round(right / len(rows), 3)},
        "by_reason": {k: {"n": v[0], "agree": round(v[1] / v[0], 3)} for k, v in sorted(per.items(), key=lambda x: -x[1][0])}}

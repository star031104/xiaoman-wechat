"""39.0 金标准（gold set）：抽一组冻结的“该不该开口”时刻，只拿来考试，不拿来调参（说明见 aigroup/eval/gold.py）。

    python scripts/gold.py sample [--n 200] [--group 群号]   # 从已经标过的时刻里按层抽（已在金标准里的不会重抽）
    python scripts/gold.py eval [--group 群号]               # 当时的流水线 + 现在的门槛权重，在金标准上各考一次
    python scripts/gold.py show                              # 金标准里各层各有几个、该接的占多少
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["sample", "eval", "show"])
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--group", type=int, default=0)
    ap.add_argument("--seed", type=int, default=39)
    a = ap.parse_args()
    from aigroup.core.store import Store
    from aigroup.eval import gold
    db = Store(ROOT / a.home / "data" / "group.db")
    gid = a.group or None
    if a.cmd == "sample":
        n = gold.sample(db, n=a.n, seed=a.seed, gid=gid)
        print(f"加进金标准 {n} 个时刻（现在一共 {len(gold.gold_ids(db))} 个）")
    elif a.cmd == "eval":
        from aigroup.chat.gate import active_weights
        try:
            w, src = active_weights(db)
        except Exception:  # noqa: BLE001
            w, src = None, "当时记的概率"
        print(f"门槛权重：{src}")
        print(json.dumps(gold.evaluate(db, w, gid=gid), ensure_ascii=False, indent=1))
    else:
        rows = db.conn.execute("SELECT stratum, label FROM qq_gold").fetchall()
        by = collections.defaultdict(lambda: [0, 0])
        for r in rows:
            by[r["stratum"]][0] += 1
            by[r["stratum"]][1] += int(r["label"])
        for k, (n, pos) in sorted(by.items(), key=lambda x: -x[1][0]):
            print(f"{k}：{n} 个，该接 {pos}")
        print(f"一共 {len(rows)} 个")


if __name__ == "__main__":
    main()

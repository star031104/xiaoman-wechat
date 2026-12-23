"""43.0 主循环卡过几次、卡在哪；升级前留的库到期自己清。"""
import asyncio
import os
import sys
import time

from aigroup.app import prune_before
from aigroup.core import looplag as L


class _DB(dict):
    def set(self, k, v):
        self[k] = v


def test_slow_step_is_noted_with_the_function_name():
    db = _DB()

    def heavy_step():                                   # 一口气睡 0.5 秒：主循环在这期间动不了
        time.sleep(0.5)

    async def go():
        w = L.LoopWatch(db, slow=0.2, every=0.05).start()
        await asyncio.sleep(0.2)
        assert L.KEY not in db                          # 平时什么都不记
        heavy_step()
        await asyncio.sleep(0.2)
        w.stop()
    asyncio.run(go())
    d = L.today(db)
    assert d["n"] == 1 and 0.3 <= d["max"] <= 1.5
    assert db[L.KEY]["last"][0][2] == "别的库里"           # 测试文件不在 aigroup/ 里：认不出是自己的代码


def test_where_names_our_own_code_not_the_library():
    seen = []

    class Folder:
        def glob(self, _):                              # prune_before 正在翻文件夹：最里面那层自己的代码就是它
            seen.append(L.where(sys._getframe()))
            return []
    prune_before(Folder())
    assert seen == ["app.py 的 prune_before"]
    assert L.where(None) == "别的库里"


def test_counts_by_day_and_keeps_two_weeks():
    d, t0 = None, time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
    for i in range(20):
        d = L.add(d, t0 + i * 86400, 0.6 + i * 0.1, f"第 {i} 天")
        d = L.add(d, t0 + i * 86400 + 60, 0.5, "短的")
    assert len(d["days"]) == L.KEEP_DAYS and len(d["last"]) == 40
    last = d["days"]["2026-12-20"]
    assert last["n"] == 2 and last["max"] == 2.5 and last["at"] == "第 19 天"          # 记的是最长那次在哪


def test_upgrade_backups_expire_but_review_ones_stay(tmp_path):
    old = time.time() - 20 * 86400
    for n in ("before-41.0.db", "before-41.0.db-wal", "before-42.1.db", "before-mem-review-20261201-180000.db", "group-20261201.db"):
        (tmp_path / n).write_bytes(b"x")
        if n != "before-42.1.db":
            os.utime(tmp_path / n, (old, old))
    assert prune_before(tmp_path) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["before-42.1.db", "before-mem-review-20261201-180000.db", "group-20261201.db"]

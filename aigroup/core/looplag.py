"""43.0 主循环卡过几次、卡在哪。

收消息、想话、发出去、小屋的页面，都排在同一个事件循环里：哪一步一口气算太久（没放到后台线程），别的就全等着。
以前只能从“回得慢”去猜。现在主循环每 0.2 秒报一次到；迟到的时候，旁边一个线程看一眼它正卡在哪个函数，
缓过来以后记一笔：几点、卡了几秒、在哪。只记超过 0.5 秒的。

记在 kv 的 loop_lag 里：每天几次、一共几秒、最长一次（留 14 天）+ 最近 60 笔。小屋首页和周报看它。
只看不管：不打断、不重启。
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from collections import Counter
from pathlib import Path

log = logging.getLogger("aigroup.looplag")

KEY = "loop_lag"
SLOW = 0.5                       # 卡多久才记（秒）
EVERY = 0.2                      # 多久报一次到
KEEP_DAYS, KEEP_LAST = 14, 60
PKG = Path(__file__).resolve().parents[1]


def where(frame) -> str:
    """主线程这一刻在跑什么：自己代码里最里面的两层，“chat/speak.py 的 speak ← chat/group.py 的 _go”。"""
    out, idle = [], frame is not None and frame.f_code.co_filename.endswith("selectors.py")
    while frame is not None and len(out) < 2:
        f = Path(frame.f_code.co_filename)
        if PKG in f.parents and f.name != "looplag.py":
            out.append(f"{f.relative_to(PKG).as_posix()} 的 {frame.f_code.co_name}")
        frame = frame.f_back
    return "机器忙，没轮到它跑" if idle else " ← ".join(out) or "别的库里"


def add(old: dict | None, ts: float, sec: float, at: str) -> dict:
    """往那一份记录里加一笔（纯函数，好测）。"""
    d = old if isinstance(old, dict) else {}
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    days = dict(d.get("days") or {})
    x = days.get(day) or {"n": 0, "sec": 0.0, "max": 0.0, "at": ""}
    days[day] = {"n": x["n"] + 1, "sec": round(x["sec"] + sec, 1), "max": round(max(x["max"], sec), 1), "at": at if sec > x["max"] else x["at"]}
    return {"days": dict(sorted(days.items())[-KEEP_DAYS:]), "last": (list(d.get("last") or []) + [[round(ts), round(sec, 1), at]])[-KEEP_LAST:]}


def today(db, now: float | None = None) -> dict:
    """今天卡过几次 → {n, sec, max, at}；没卡过是空的。"""
    return ((db.get(KEY) or {}).get("days") or {}).get(time.strftime("%Y-%m-%d", time.localtime(now or time.time()))) or {}


def view(db) -> dict:
    """小屋“数据”页和周报用：{rows: [{day, n, sec, max, at}]（新的在前）, say: 一句话}。"""
    days = (db.get(KEY) or {}).get("days") or {}
    rows = [{"day": k, **v} for k, v in sorted(days.items(), reverse=True)]
    n = sum(r["n"] for r in rows)
    worst = max(rows, key=lambda r: r["max"], default=None)
    return {"rows": rows, "say": f"近两周卡过 {n} 次，最长一次 {worst['max']:g} 秒（{worst['day'][5:]}，{worst['at']}）" if worst else "近两周没卡过"}


class LoopWatch:
    def __init__(self, db, slow: float = SLOW, every: float = EVERY):
        self.db, self.slow, self.every = db, slow, every
        self.beat, self.main, self.seen = time.monotonic(), 0, Counter()
        self._quit = threading.Event()
        self._task = None

    def start(self) -> LoopWatch:
        self.main, self.beat = threading.get_ident(), time.monotonic()
        self._task = asyncio.get_running_loop().create_task(self._pulse())
        threading.Thread(target=self._look, name="looplag", daemon=True).start()
        return self

    def stop(self) -> None:
        self._quit.set()
        if self._task:
            self._task.cancel()

    async def _pulse(self) -> None:
        while True:
            t = time.monotonic()
            await asyncio.sleep(self.every)
            self.beat = time.monotonic()
            late, seen = self.beat - t - self.every, self.seen
            self.seen = Counter()
            if late >= self.slow:
                at = seen.most_common(1)[0][0] if seen else "一口气算完的活（正则、大 JSON 这类，中间看不到）"
                log.warning("主循环卡了 %.1f 秒：%s", late, at)
                try:
                    self.db.set(KEY, add(self.db.get(KEY), time.time(), late, at))
                except Exception as e:  # noqa: BLE001
                    log.info("卡顿没记上：%s", e)

    def _look(self) -> None:
        """旁边那个线程：主循环迟到了，就看它这一刻在哪。"""
        while not self._quit.wait(self.every / 2):
            if time.monotonic() - self.beat - self.every >= self.slow / 2:
                try:
                    self.seen[where(sys._current_frames().get(self.main))] += 1
                except Exception:  # noqa: BLE001           栈正好在变：这一眼不算
                    pass

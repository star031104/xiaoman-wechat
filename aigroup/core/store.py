"""她的数据：一个 SQLite 文件（data/group.db）。键值表 kv + 各模块自己的表（每个模块在自己文件里写 SCHEMA，启动时建表）。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class Store:
    def __init__(self, path: str | Path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        try:        # WAL：后台整理印象和回消息同时读写也不容易“数据库被锁”
            self.conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        try:        # 38.7 wal 文件并回库以后截到 8MB 以内（以前一路涨到 39MB，比库本身还大）
            self.conn.execute("PRAGMA journal_size_limit=8388608")
        except sqlite3.DatabaseError:
            pass
        self.conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
        self.conn.commit()

    def settle(self, checkpoint: bool = False) -> bool:
        """38.7 把还开着的写事务提交掉：有的写入后面没跟 commit，写锁会一直占到下一次提交（群里没人说话时能占几个小时），
        外面的脚本（每天的复核、标注）就写不进来，只能停服务。checkpoint=True 时顺手把 wal 并回库里。返回这次有没有提交东西。"""
        did = False
        try:
            if self.conn.in_transaction:
                self.conn.commit()
                did = True
            if checkpoint:
                self.conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.Error:
            pass
        return did

    def get(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["v"])
        except ValueError:
            return default

    def set(self, key: str, value: Any):
        if value is None:
            self.conn.execute("DELETE FROM kv WHERE k=?", (key,))
        else:
            self.conn.execute("INSERT INTO kv(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                              (key, json.dumps(value, ensure_ascii=False)))
        self.conn.commit()

    @contextmanager
    def reader(self):
        """43.0 在别的线程里读库：另开一个只读连接，用完就关；用法和 Store 一样（.conn、.get）。
        和主线程共用一个连接时，出错的种类会串：“表还没建”读错误码之前，别的线程正好读到一行，就报成了别的错，接不住（小屋的数据页因此偶尔空一块）。
        看得到的是已经提交的内容（没提交的写入最多 2 秒就会提交一次，见 app.db_pulse）。"""
        r = Store.__new__(Store)
        r.path = self.path
        r.conn = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10, check_same_thread=False)
        r.conn.row_factory = sqlite3.Row
        try:
            yield r
        finally:
            r.conn.close()

    def backup(self, dest: Path):
        dest.parent.mkdir(parents=True, exist_ok=True)
        b = sqlite3.connect(str(dest))
        src = sqlite3.connect(str(self.path))          # 单独开一个连接：可以在别的线程里备份，不卡聊天
        try:
            with b:
                src.backup(b)
        finally:
            src.close()
            b.close()


def ensure_columns(conn, table: str, cols: dict[str, str]):
    """给老数据库补上新加的列（没有才加）：cols 是 列名 → 类型和默认值，比如 {"aliases": "TEXT NOT NULL DEFAULT ''"}。"""
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    for col, ddl in cols.items():
        if col not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


# ---------------- 43.1 回放、演练：把 kv 退回到以前的某一刻（只给临时副本用） ----------------
# 把钟往回拨的时候，库里那一刻以后才记下的“这会儿怎么样”（刚重新上线、心情、她最近的接法……）得当没发生过：
# 代码里“离现在不到半小时”这种判断，对将来的时间永远成立。12-22、12-23 的四次回放就栽在这：库里记着“12-21 18:35 刚重新上线”，
# 十个时刻有七个被当成“你不在时的旧话”拦掉，提示词里也多了一段“只当知道了，别回”。
# 下面这几样是每晚、每周整理出来的（相处说明书、关系、走样处方、学到的词……），不是哪一刻的状态，留着才像平时。
NIGHTLY_KV = ("drift_rx", "qq_spec_", "qq_relexp_", "qq_relgraph_", "qq_reltone_", "label_nb", "judge_calib")


def _is_ts(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and 1.5e9 < float(v) < 2.5e9


def _later(x, at: float) -> bool:
    """这一项是 at 以后才记的：它自己就是个时间，或者带着 ts。"""
    return _is_ts(x) and float(x) > at or isinstance(x, dict) and _is_ts(x.get("ts")) and float(x["ts"]) > at


def _before(v, at: float):
    """一个 kv 的值退回到 at 那一刻：后来才记的去掉；整个都是后来的返回 None；没有要去的原样返回（同一个对象）。"""
    if _later(v, at):
        return None
    if isinstance(v, list):
        out = [x for x in v if not _later(x, at)]
    elif isinstance(v, dict) and not _is_ts(v.get("ts")):
        out = {k: x for k, x in v.items() if not _later(x, at)}
    else:
        return v
    return v if len(out) == len(v) else (out or None)


def rewind_kv(conn, at: float) -> list[str]:
    """库的副本里，把 kv 退回到 at（时间戳）那一刻。返回动过的键。"""
    changed = []
    for k, raw in conn.execute("SELECT k, v FROM kv").fetchall():
        if str(k).startswith(NIGHTLY_KV):
            continue
        try:
            v = json.loads(raw)
        except (TypeError, ValueError):
            continue
        new = _before(v, at)
        if new is v:
            continue
        if new is None:
            conn.execute("DELETE FROM kv WHERE k=?", (k,))
        else:
            conn.execute("UPDATE kv SET v=? WHERE k=?", (json.dumps(new, ensure_ascii=False), k))
        changed.append(str(k))
    return changed

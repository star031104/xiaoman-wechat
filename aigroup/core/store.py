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

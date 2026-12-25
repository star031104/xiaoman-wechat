"""42.1 聊天记录（qq_group_messages）这张表：建表、记一条、改一条、清旧的。

读谁都能读；写只在这里写（以前 6 个文件各写各的）。都不自己提交：叫的人一般还有别的表要一起写。
"""
from __future__ import annotations

from aigroup.core.safety import cut_text
from aigroup.core.store import ensure_columns

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_group_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    group_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,              -- user（群友，包括他）/ assistant（她）
    content TEXT NOT NULL,
    qq_msg_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_qq_group_messages ON qq_group_messages(group_id, id);
CREATE INDEX IF NOT EXISTS idx_qq_msg_user ON qq_group_messages(user_id, group_id);
CREATE INDEX IF NOT EXISTS idx_qq_msg_qqid ON qq_group_messages(group_id, qq_msg_id);
CREATE INDEX IF NOT EXISTS idx_qq_msg_ts ON qq_group_messages(ts);
CREATE INDEX IF NOT EXISTS idx_qq_msg_gts ON qq_group_messages(group_id, ts);
CREATE INDEX IF NOT EXISTS idx_qq_msg_grole ON qq_group_messages(group_id, role, id);
"""
COLUMNS = {"to_her": "INTEGER NOT NULL DEFAULT 0",   # 这条是在叫她（@、回复她、叫名字、戳）
           "reply_to": "INTEGER"}                    # 引用了哪条消息（QQ 消息 id）
MAX_CHARS = 500                                      # 一条最多存多少字
RECALLED = "[撤回了一条消息]"                         # 42.0 被撤回的消息在她库里只剩这一句（原话不留）
ERASED = "[这条删掉了]"                              # 42.1 她回某个人的话，那个人让她删记录时换成这一句
BLANKS = ("[进群了]", RECALLED, ERASED)              # 没有内容的行：回忆不去翻
WIPED = "qq_wiped"                                   # kv：谁让她删过自己的记录、什么时候删的


def setup(conn):
    conn.executescript(SCHEMA)
    ensure_columns(conn, "qq_group_messages", COLUMNS)


def add(db, gid: int, uid: int, name: str, role: str, text: str, ts: float, mid=None, to_her: bool = False,
        reply_to: int | None = None) -> int:
    cur = db.conn.execute(
        "INSERT INTO qq_group_messages(ts, group_id, user_id, name, role, content, qq_msg_id, to_her, reply_to) "
        "VALUES (?,?,?,?,?,?,?,?,?)", (ts, gid, uid, name, role, cut_text(text, MAX_CHARS), mid, int(to_her), reply_to))
    return int(cur.lastrowid)


def rewrite(db, row_id: int, text: str, like: str = "") -> int:
    """把一条消息换成 text（图、链接、文件看过以后把看到的写回去；撤回）。like：现在的内容是这个样子才换。返回换了几条。"""
    sql, args = "UPDATE qq_group_messages SET content=? WHERE id=?", [cut_text(text, MAX_CHARS), int(row_id)]
    if like:
        sql, args = sql + " AND content LIKE ?", [*args, like]
    return int(db.conn.execute(sql, args).rowcount or 0)


def drop_before(db, ts: float) -> int:
    """keep_days：原始消息只留这么多天的，早于 ts 的清掉。"""
    return int(db.conn.execute("DELETE FROM qq_group_messages WHERE ts<?", (ts,)).rowcount or 0)


# ---------------- 删过记录的人：他删之前说的话不再补进来 ----------------
def note_wiped(db, key, now: float):
    """key：群友的编号，或者“g群号”（整个群删过）。接上微信时会从本地库补最近几十条，删掉的那些不在她库里，
    不记这一笔就会被当成“没见过的”又补回来。"""
    db.set(WIPED, {**(db.get(WIPED) or {}), str(key): now})


def wiped_at(db, gid: int, uid: int) -> float:
    d = db.get(WIPED) or {}
    return max(float(d.get(str(uid)) or 0), float(d.get(f"g{gid}") or 0))

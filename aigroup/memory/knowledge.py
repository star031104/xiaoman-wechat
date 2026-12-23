"""她查过、看来、记住的东西（qq_knowledge；4.0，42.1 从 net/knowledge.py 挪过来）：和群梗词条一样按关键词命中，
聊到了就想起来，常被用到的会变成她的谈资。什么时候查、怎么记在 net/knowledge.py。
"""
from __future__ import annotations

import json
import time

from aigroup.core.safety import clean_external
from aigroup.memory.lore import key_hit

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_knowledge (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    topic TEXT NOT NULL,
    keys TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'search',
    query TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0,
    last_used REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS qq_knowledge_g ON qq_knowledge(group_id, ts);
"""


class Knowledge:
    def __init__(self, db):
        self.db = db
        db.conn.executescript(SCHEMA)
        db.conn.commit()

    def add(self, gid: int, topic: str, keys: list[str], summary: str, source: str = "search", query: str = "") -> int:
        topic, summary = (topic or "").strip()[:20], (summary or "").strip()[:160]
        keys = [k.strip()[:16] for k in keys or [] if isinstance(k, str) and 2 <= len(k.strip()) <= 16][:6]
        if not topic or not summary:
            return 0
        if topic not in keys:
            keys.insert(0, topic)
        row = self.db.conn.execute("SELECT id FROM qq_knowledge WHERE group_id=? AND topic=?", (gid, topic)).fetchone()
        now = time.time()
        if row:                                        # 同一个话题：用新的覆盖（新闻、版本这类会变）
            self.db.conn.execute("UPDATE qq_knowledge SET keys=?, summary=?, source=?, query=?, ts=? WHERE id=?",
                                 (json.dumps(keys, ensure_ascii=False), summary, source, query, now, row["id"]))
            kid = row["id"]
        else:
            kid = self.db.conn.execute(
                "INSERT INTO qq_knowledge(group_id, topic, keys, summary, source, query, ts) VALUES (?,?,?,?,?,?,?)",
                (gid, topic, json.dumps(keys, ensure_ascii=False), summary, source, query, now)).lastrowid
        self.db.conn.commit()
        return int(kid)

    def entries(self, gid: int, limit: int = 200) -> list[dict]:
        rows = self.db.conn.execute("SELECT * FROM qq_knowledge WHERE group_id=? ORDER BY ts DESC LIMIT ?",
                                    (gid, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["keys"] = json.loads(d["keys"] or "[]")
            except ValueError:
                d["keys"] = []
            out.append(d)
        return out

    def update(self, kid: int, summary: str | None = None, topic: str | None = None, keys: list | None = None,
               source: str | None = None):
        """改一条（小屋里改、被群友纠正了改）。"""
        sets, args = [], []
        if summary is not None:
            sets.append("summary=?")
            args.append(str(summary).strip()[:160])
        if topic is not None and str(topic).strip():
            sets.append("topic=?")
            args.append(str(topic).strip()[:20])
        if keys is not None:
            ks = [k.strip()[:16] for k in keys if isinstance(k, str) and 2 <= len(k.strip()) <= 16][:6]
            sets.append("keys=?")
            args.append(json.dumps(ks, ensure_ascii=False))
        if source:
            sets.append("source=?")
            args.append(source)
        if not sets:
            return
        sets.append("ts=?")
        args.append(time.time())
        self.db.conn.execute(f"UPDATE qq_knowledge SET {', '.join(sets)} WHERE id=?", (*args, int(kid)))
        self.db.conn.commit()

    def delete(self, kid: int):
        self.db.conn.execute("DELETE FROM qq_knowledge WHERE id=?", (int(kid),))
        self.db.conn.commit()

    def recall(self, gid: int, text: str, k: int = 3) -> list[dict]:
        """最近聊天里提到了哪些她知道的事（关键词命中），最多 k 条；命中算一次“用到”。"""
        if not text:
            return []
        hits = [e for e in self.entries(gid) if any(key_hit(x, text) for x in e["keys"])]
        hits.sort(key=lambda e: (-sum(1 for x in e["keys"] if key_hit(x, text)), -e["ts"]))
        now = time.time()
        for e in hits[:k]:
            if now - float(e["last_used"] or 0) > 600:
                self.db.conn.execute("UPDATE qq_knowledge SET hits=hits+1, last_used=? WHERE id=?", (now, e["id"]))
        self.db.conn.commit()
        return hits[:k]

    def prompt_block(self, gid: int, text: str) -> str:
        es = self.recall(gid, text)
        if not es:
            return ""
        return clean_external("# 你知道的（之前看过、了解过的；聊到了就自然地用，别背出来）\n" + "\n".join(
            f"- {e['topic']}：{e['summary']}" for e in es))

    def interests_block(self, gid: int, n: int = 6) -> str:
        """她最近常想起来的东西：变成她的谈资和兴趣（人物慢慢长出来的那一部分）。"""
        rows = self.db.conn.execute(
            "SELECT topic, summary FROM qq_knowledge WHERE group_id=? ORDER BY (hits * 2 + (ts > ?)) DESC, ts DESC LIMIT ?",
            (gid, time.time() - 7 * 86400, n)).fetchall()
        if not rows:
            return ""
        return clean_external("# 你最近在了解、感兴趣的东西（你的谈资，可以偶尔主动聊起，也会影响你的口味）\n"
                              + "、".join(r["topic"] for r in rows))

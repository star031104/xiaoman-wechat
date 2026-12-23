"""群梗词条（2.2）：照 SillyTavern 的 World Info / Lorebook 做的“聊到某个词，就把这个梗的意思告诉她”。

每条：关键词（任一命中）、排除词（命中就不触发）、内容、sticky（触发后再保持 N 条消息）、cooldown（触发后 N 条消息内不再触发）、
触发概率、来源（auto 自动 / manual 手写）、状态（new / ok / no）。
- 只扫最近 scan_depth 条消息（默认 6）；一次最多注入 max_entries 条（默认 4）、总字数 400
- 关键词按“整词”匹配：中文前后不能紧挨着别的汉字组成更长的词时才算（像 SillyTavern 的 match whole words，避免“小满足”）——
  中文没有空格，这里放宽成：英文 / 数字关键词要求前后不是字母数字；中文关键词直接子串匹配
- cooldown 解决“老梗反复说”；sticky 让一个梗在接下来几句里都还记得

来源：每晚把判断为“真黑话”的词（learn.py）和整理群聊时写的“梗|关键词|解释”自动变成词条；小屋“学到的”页可以手写、改、删。
"""
from __future__ import annotations

import json
import random
import re
import time

from aigroup.core.safety import clean_external

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_lore (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    keys TEXT NOT NULL DEFAULT '[]',
    exclude TEXT NOT NULL DEFAULT '[]',
    content TEXT NOT NULL,
    sticky INTEGER NOT NULL DEFAULT 3,
    cooldown INTEGER NOT NULL DEFAULT 20,
    prob REAL NOT NULL DEFAULT 1.0,
    source TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL DEFAULT 'new',
    fired_at INTEGER NOT NULL DEFAULT 0,     -- 上次触发时这个群的消息 id
    fires INTEGER NOT NULL DEFAULT 0,
    created REAL, updated REAL
);
CREATE INDEX IF NOT EXISTS idx_qq_lore ON qq_lore(group_id);
"""


def key_hit(key: str, text: str) -> bool:
    key = (key or "").strip()
    if not key:
        return False
    if re.fullmatch(r"[A-Za-z0-9_]+", key):
        return re.search(rf"(?<![A-Za-z0-9_]){re.escape(key)}(?![A-Za-z0-9_])", text, flags=re.I) is not None
    return key in text


class Lore:
    def __init__(self, db, scan_depth: int = 6, max_entries: int = 4, budget: int = 400):
        self.db, self.scan_depth, self.max_entries, self.budget = db, scan_depth, max_entries, budget
        self.blocked: set[str] = set()        # 24.0 不能当梗的词（群友的名字、外号）；GroupChat 每晚更新
        db.conn.executescript(SCHEMA)
        db.conn.commit()

    def add(self, gid: int, keys: list[str], content: str, *, exclude: list[str] | None = None, sticky: int = 3,
            cooldown: int = 20, prob: float = 1.0, source: str = "manual") -> int | None:
        keys = [k.strip()[:20] for k in keys if k and k.strip()][:8]
        content = re.sub(r"\s+", " ", str(content or "")).strip()[:150]
        if not keys or len(content) < 2:
            return None
        if source == "auto":
            keys = [k for k in keys if k not in self.blocked]      # 24.0 群友的名字 / 外号不是梗
            if not keys:
                return None
            from aigroup.memory.facts import forgotten_match
            if forgotten_match(self.db, gid, "lore", keys=keys):  # 24.0 删过的梗不自动加回来
                return None
        now = time.time()
        for r in self.db.conn.execute("SELECT id, keys, source FROM qq_lore WHERE group_id=?", (gid,)).fetchall():
            if set(json.loads(r["keys"])) & set(keys):            # 同一个梗：自动的更新内容，手写的不动
                if r["source"] == "auto" and source == "auto":
                    self.db.conn.execute("UPDATE qq_lore SET content=?, updated=? WHERE id=?", (content, now, r["id"]))
                    self.db.conn.commit()
                return int(r["id"])
        cur = self.db.conn.execute(
            "INSERT INTO qq_lore(group_id, keys, exclude, content, sticky, cooldown, prob, source, created, updated) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)", (gid, json.dumps(keys, ensure_ascii=False),
                                            json.dumps(exclude or [], ensure_ascii=False), content, int(sticky),
                                            int(cooldown), float(prob), source, now, now))
        self.db.conn.commit()
        return int(cur.lastrowid)

    def set_status(self, lid: int, status: str):
        self.db.conn.execute("UPDATE qq_lore SET status=? WHERE id=?", (status, int(lid)))
        self.db.conn.commit()

    def remove(self, lid: int):
        """删一条，留下指纹：每晚自动加梗时不会再加回来（24.0）。"""
        r = self.db.conn.execute("SELECT group_id, keys, content FROM qq_lore WHERE id=?", (int(lid),)).fetchone()
        if r:
            from aigroup.memory.facts import remember_forgotten
            try:
                keys = json.loads(r["keys"] or "[]")
            except ValueError:
                keys = []
            remember_forgotten(self.db, int(r["group_id"]), "lore", r["content"], keys)
        self.db.conn.execute("DELETE FROM qq_lore WHERE id=?", (int(lid),))
        self.db.conn.commit()

    def entries(self, gid: int) -> list[dict]:
        out = []
        for r in self.db.conn.execute("SELECT * FROM qq_lore WHERE group_id=? ORDER BY id", (gid,)).fetchall():
            x = dict(r)
            x["keys"], x["exclude"] = json.loads(x["keys"] or "[]"), json.loads(x["exclude"] or "[]")
            out.append(x)
        return out

    def active(self, gid: int, recent_text: str, now_id: int | None = None, rand: random.Random | None = None,
               skip: set | None = None) -> list[dict]:
        """这一刻该注入的词条。now_id：这个群现在最新的消息 id（算 sticky / cooldown 用）。
        skip（24.0）：不给的词条 id（太久没人用的）：先跳过再算冷却，别白白占了冷却。"""
        if now_id is None:
            r = self.db.conn.execute("SELECT MAX(id) m FROM qq_group_messages WHERE group_id=?", (gid,)).fetchone()
            now_id = int(r["m"] or 0)
        rnd = rand or random
        picked, used = [], 0
        for e in self.entries(gid):
            if e["status"] == "no" or (skip and int(e["id"]) in skip):
                continue
            if self.blocked and e.get("source") == "auto" and set(e["keys"]) <= self.blocked:
                continue                                          # 24.0 只剩名字当关键词的自动梗：不给
            since = now_id - int(e["fired_at"] or 0) if e["fired_at"] else 10 ** 9
            sticky_on = e["fired_at"] and since <= int(e["sticky"])
            hit = any(key_hit(k, recent_text) for k in e["keys"]) and not any(key_hit(x, recent_text) for x in e["exclude"])
            if sticky_on:
                pass                                              # 刚触发过：接下来几条里还记得
            elif not hit:
                continue
            elif since <= int(e["cooldown"]) or rnd.random() >= float(e["prob"]):
                continue                                          # 冷却中：这个梗刚提过，先别再提
            if used + len(e["content"]) > self.budget or len(picked) >= self.max_entries:
                break
            picked.append(e)
            used += len(e["content"])
            if not sticky_on:
                self.db.conn.execute("UPDATE qq_lore SET fired_at=?, fires=fires+1 WHERE id=?", (now_id, e["id"]))
        if picked:
            self.db.conn.commit()
        return picked

    def human_stale(self, gid: int, days: float = 30, now: float | None = None) -> set[int]:
        """22.1 这么多天里没有一个群友（不算她）打过这个梗的任何一个词：先不提（梗是群友的，她不该一个人续命）。"""
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        ck = getattr(self, "_stale_cache", {})
        if ck.get(gid, ("", None))[0] == day:
            return ck[gid][1]
        out = set()
        for e in self.entries(gid):
            if now - float(e.get("created") or now) < days * 86400:
                continue                                        # 新记下的梗：还没到判“没人用”的时候
            used = False
            for k in e["keys"]:
                if k and self.db.conn.execute(
                        "SELECT 1 FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>? AND content LIKE ? LIMIT 1",
                        (gid, now - days * 86400, f"%{k}%")).fetchone():
                    used = True
                    break
            if not used:
                out.add(int(e["id"]))
        ck[gid] = (day, out)
        self._stale_cache = ck
        return out

    def prompt_block(self, gid: int, recent_text: str, stale: set | None = None) -> str:
        es = self.active(gid, recent_text, skip=stale)
        if not es:
            return ""
        return clean_external("# 群里的梗（刚聊到的，知道它是什么意思就行；刚提过的别再硬提）\n"
                              + "\n".join(f"- {'/'.join(e['keys'][:3])}：{e['content']}" for e in es))

    def sync_auto(self, gid: int, jargon: list[dict], memes: list[tuple[list[str], str]]) -> int:
        n = 0
        for j in jargon:
            if self.add(gid, [j["term"]], f"群里的说法，意思是{j['meaning']}", source="auto", cooldown=15):
                n += 1
        for keys, text in memes:
            if self.add(gid, keys, text, source="auto"):
                n += 1
        return n

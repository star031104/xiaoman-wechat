"""她答应过的事（25.0；43.0 从 chat/promise.py 分出来）：她说“我去看看 / 晚点告诉你”时记一笔，说了有内容的话就算兑现。

这里只记、只查；到点还没给的由 chat/promise.py（M8 主动）去补，说之前查一遍在 chat/slips.py（M4 说话）。
"""
from __future__ import annotations

import logging
import re
import time

from aigroup.chat.address import TAG

log = logging.getLogger("aigroup.group")


SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_promises (       -- 25.0 她答应了要去看 / 去查 / 晚点告诉的事
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    group_id INTEGER NOT NULL,
    target_uid INTEGER,
    target_name TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,                         -- 她说的那句（“我这就去查一下”）
    question TEXT NOT NULL DEFAULT '',          -- 对方问的（“明天凌晨四场再预测一下”）
    due REAL NOT NULL,                          -- 到这个时候还没给结果就补
    state TEXT NOT NULL DEFAULT 'open',         -- open / done 兑现了 / followed 补过了 / expired 过太久不补了
    done_ts REAL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_promises ON qq_promises(group_id, state, ts);
"""
# 她答应去看 / 去查 / 晚点给（只认她自己说的；“你去看看”不算）
PROMISE_RX = re.compile(
    r"(我|让我|等我)?(这就|马上|先|去|再)?(去)?(看看|瞅(一?眼|瞅)|翻(一?翻|一下|下)|戳(一?下)|核(一?下|对一下)|查(一?查|一下|下)|搜(一?搜|一下|下))"
    r"(去|再说|再给你|再回你|告诉你|啊|哈)?|"
    r"我(这就|马上|先)?去(看|查|翻|搜|核)|等我(看|查|翻|核|搜|问)|晚点(告诉|跟你说|给你|发你|回你)|回头(告诉|发你|跟你说)|"
    r"还没(核|查|看|翻)完|(核|查|看)完(再|了再)(给|告诉|回)你|稍等|等一?下我")
# 只是在讨论“看看”（“你看看这个”“看看再说吧”）不算：前面得是她自己
_NOT_PROMISE = re.compile(r"你(去|先|再)?(看看|查查|翻翻|搜搜)|一起看看|看看再说吧|看看就好|去看看医生|看看病")
# 说自己已经查到 / 核好了
DONE_RX = re.compile(r"(核|查|翻|搜)(好|到|完)了|核实了|查清楚了|查着了")
_NOTHING = "（什么都没查到）"


def is_promise(text: str) -> bool:
    t = TAG.sub("", text or "").strip()
    if not t or _NOT_PROMISE.search(t):
        return False
    ends = "，,。！!？?；;\n"
    for m in PROMISE_RX.finditer(t):
        # 38.7 只看这一小句：主语是“你”，或者是在问对方（“这说明会，你是打算去看看？”），都不是她答应的事
        start = max(t.rfind(c, 0, m.start()) for c in ends) + 1
        nxt = [i for i in (t.find(c, m.end()) for c in ends) if i >= 0]
        end = min(nxt) if nxt else len(t)
        seg, tail = t[start:m.end()], t[m.end():end + 1]
        if "我" not in seg and ("你" in t[start:m.start()] or re.search(r"[？?]|吗", tail)):
            continue
        return True
    return False


def is_bare_promise(text: str) -> bool:
    """整句就是“我去看看 / 还没核完我再翻翻”这种，没有别的内容。"""
    t = TAG.sub("", text or "").strip()
    if not is_promise(t):
        return False
    rest = PROMISE_RX.sub("", t)
    rest = re.sub(r"[，,。！!~～…\s啊哈呀吧呢嘛哦噢嗯]|我|你|给|再|就|这|那|准数|结果|赛程|比赛|资料|手机|一下|看", "", rest)
    return len(rest) <= 6


def found_something(web: str) -> bool:
    """这次放进提示词的资料里有没有真查到的东西（简报、刚才查过的、账本）。"""
    w = str(web or "")
    if not w.strip():
        return False
    if _NOTHING in w and not re.search(r"^- (?!（什么都没查到）)", w, re.M):
        return False
    return True


class PromiseBookMixin:
    def _promise_init(self):
        self.db.conn.executescript(SCHEMA)
        self.db.conn.commit()

    def open_promises(self, gid: int, now: float | None = None, hours: float = 3) -> list[dict]:
        now = now or time.time()
        return [dict(r) for r in self.db.conn.execute(
            "SELECT * FROM qq_promises WHERE group_id=? AND state='open' AND ts>? ORDER BY id", (gid, now - hours * 3600)).fetchall()]

    def note_sent(self, gid: int, sent: list[str], target_uid=None, question: str = "", target_name: str = "",
                  now: float | None = None):
        """她发出去一批话以后调：有答应的就记一笔；有实在内容的就把之前答应的记成兑现了。"""
        if not self.gk(gid).get("promise_ledger", True):
            return
        now = now or time.time()
        texts = [TAG.sub("", str(x or "")).strip() for x in sent if x and not str(x).startswith("[表情包")]
        texts = [t for t in texts if t]
        if not texts:
            return
        # 这一批里有一句是“我去看看”：整批都算答应（“还没查完，我再翻翻”+“莫慌，这次不乱猜了”）；
        # 除非另有一句明显是结果（说了查到了，或者 15 个字以上）
        has_promise = any(is_promise(t) for t in texts)
        substantive = [t for t in texts if not is_promise(t) and (not has_promise or DONE_RX.search(t) or len(t) >= 15)
                       and len(t) >= 6]
        if substantive:
            for p in self.open_promises(gid, now):
                if now - float(p["ts"]) > 2:              # 同一批里的不算（“我去看看，xx 是……”本身就是答案）
                    self.db.conn.execute("UPDATE qq_promises SET state='done', done_ts=?, note=? WHERE id=?",
                                         (now, substantive[0][:60], p["id"]))
        bare = [t for t in texts if is_promise(t)]
        if bare and not substantive:
            if not question or not target_uid:
                row = next((r for r in reversed(self._rows(gid, 8)) if r["role"] == "user"), None)
                if row is not None:
                    question = question or str(row["content"] or "")
                    target_uid = target_uid or row["user_id"]
            if target_uid and not target_name:
                target_name = ((self.call_name(gid, target_uid) if hasattr(self, "call_name") else "")
                               or self.names(gid).get(str(target_uid), ""))
            if not self.open_promises(gid, now):         # 已经有一笔没兑现的：不重复记
                mins = float(self.gk(gid).get("promise_minutes", 8) or 8)
                self.db.conn.execute(
                    "INSERT INTO qq_promises(ts, group_id, target_uid, target_name, text, question, due) VALUES (?,?,?,?,?,?,?)",
                    (now, gid, target_uid, target_name, bare[0][:80], str(question)[:160], now + mins * 60))
        self.db.conn.commit()

    def promise_mark(self, pid: int, state: str, now: float | None = None):
        """一笔答应的事有结果了：followed 补过了 / expired 过太久不补了。"""
        self.db.conn.execute("UPDATE qq_promises SET state=?, done_ts=COALESCE(?, done_ts) WHERE id=?", (state, now, int(pid)))
        self.db.conn.commit()

    def pending_promise(self, gid: int, now: float | None = None) -> dict | None:
        """还没兑现的答应：账本里 open 的；账本没记上的（比如重启前说的），就看她 15 分钟内最后几句：
        说过“我去看看”、之后再没说过有内容的话。"""
        now = now or time.time()
        op = self.open_promises(gid, now)
        if op:
            return op[0]
        rows = [r for r in self._rows(gid, 12) if r["role"] == "assistant" and now - float(r["ts"]) < 900]
        last = None
        for r in rows:
            c = TAG.sub("", str(r["content"] or "")).strip()
            if is_promise(c):
                last = last or {"ts": float(r["ts"]), "text": c}
            elif last and len(c) >= 6:
                last = None                                  # 后来给过结果了
        return last

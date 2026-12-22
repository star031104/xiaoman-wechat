"""41.0 “刚才聊了啥”：有人问错过了什么（刚才 / 今天 / 昨天 / 这几天），把现成的东西翻给她看，她用自己的话说两三句。

不另外调模型，材料只有两种：
- 近的、少的（最多 60 条、3500 字以内）：直接给原话，带时间和是谁说的；
- 远的、多的：给“带出处的摘要”（memory/episodes.py 每聊完一段写的 1～4 条要点），再加摘要之后还没写进去的那几条原话。
这段时间里有人提到过问的那个人，单独列出来（他最想知道的多半是这个）。
她只照这一段说：谁、聊了什么、有没有定下来；这一段里没有的不补。问的是这个群的事，只翻这个群的记录。

范围怎么定：
- “这周 / 这几天 / 最近”      往前 7 天
- “昨天 / 昨晚”               昨天一整天
- “今天 / 上午 / 下午……”     今天 0 点到现在
- 别的（刚才、错过、爬楼）    从他上一次说话到现在（最多 12 小时）；他 20 分钟内刚说过话，就看最近 2 小时
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta

log = logging.getLogger("aigroup.recap")

RECAP_BRIEF = "你往上翻了翻聊天记录"            # 这段资料的开头；chat/speak.py 靠它认出“这一轮是在补课”
_WHEN = r"刚才|刚刚|之前|方才|上午|下午|早上|中午|晚上|白天|今天|今儿|昨天|昨晚|这周|这几天|这两天|最近|我不在的时候|我走(了)?之后|我睡了之后"
# 时间词和“聊了啥”之间只能夹这些字（“今天群里都聊了啥”）：夹了别的主语（“今天老板讲了什么”“昨天比赛说了啥”）问的就不是群里的事
_GAP = r"[你们大家伙群里都在又还的时候这儿边我不]{0,8}"
ASK_RX = re.compile(
    rf"({_WHEN}){_GAP}(聊|说|讲|吵|讨论|唠|扯)(了|的|到)?(啥|什么|些啥|些什么|哪些|哪了)|"
    r"(你们|大家|大伙|群里)(都)?(在|刚|刚才)?.{0,3}(聊|说|讲|吵|讨论|唠)(了|的)?(啥|什么|些啥|些什么)|"
    r"错过了?(啥|什么|哪些)|有(啥|什么)(我)?(错过|没看到)的|(爬|翻)(了|一下|下)?楼|前情提要|(聊|说)到哪了?|"
    r"(总结|概括|捋|回顾|汇总)(一下|下)?.{0,8}(聊天|群聊|群里|刚才|今天|昨天|这周|上面|记录)|"
    rf"({_WHEN}){_GAP}(发生|出)(了)?(啥|什么)(事)?")
WEEK_RX = re.compile(r"这周|这几天|这两天|最近(几天)?|上周末到现在")
YDAY_RX = re.compile(r"昨天|昨晚|昨儿")
TODAY_RX = re.compile(r"今天|今儿|上午|早上|中午|下午|白天")
RAW_MAX_LINES, RAW_MAX_CHARS = 60, 3500
HOWTO = ("这次怎么说：像群友补课那样两三句说清楚——聊了哪几件事、谁说的、有没有定下来；先说和他有关的。"
         "只说上面有的，不评价、不加你自己的猜测；上面没有的就是没聊。别念时间表，别一条一条列。")


def is_recap_ask(text: str) -> bool:
    t = re.sub(r"\[[^\]]*\]|@\S+", "", str(text or "")).strip()
    return bool(t) and len(t) <= 24 and bool(ASK_RX.search(t))        # 真在问的都是短短一句


def recap_range(text: str, now: datetime, last_seen: float | None) -> tuple[str, float, float]:
    """问的那句话 → (范围的说法, 开始时间, 结束时间)。last_seen：问的人上一次说话的时间（没有就是 None）。"""
    t1 = now.timestamp()
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if WEEK_RX.search(text):
        return "这 7 天", (day0 - timedelta(days=6)).timestamp(), t1
    if YDAY_RX.search(text):
        return "昨天", (day0 - timedelta(days=1)).timestamp(), day0.timestamp()
    if TODAY_RX.search(text):
        return "今天", day0.timestamp(), t1
    if last_seen and t1 - last_seen >= 20 * 60:
        t0 = max(last_seen, t1 - 12 * 3600)
        return f"从他上次说话（{datetime.fromtimestamp(t0, now.tzinfo):%H:%M}）到现在", t0, t1
    return "最近两小时", t1 - 2 * 3600, t1


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


class RecapMixin:
    def recap_ask_row(self, gid: int, n: int = 6):
        """这一批（她上次说话以后）的新消息里，问“聊了啥”的那一条；没有返回 None。"""
        hit = None
        for r in reversed(self._rows(gid, n)):
            if r["role"] != "user":
                break
            if is_recap_ask(r["content"]):
                hit = r
        return hit

    def recap_block(self, gid: int, now: float | None = None) -> str:
        """有人在问错过了什么 → 一段放进提示词的资料（开头是 RECAP_BRIEF）；没人问返回空。"""
        if not self.gk(gid).get("recap", True):
            return ""
        ask = self.recap_ask_row(gid)
        if ask is None:
            return ""
        now = now or time.time()
        tz = getattr(self.cfg, "tz", None) if hasattr(self, "cfg") else None
        uid = int(ask["user_id"] or 0)
        prev = self.db.conn.execute("SELECT MAX(ts) t FROM qq_group_messages WHERE group_id=? AND user_id=? AND role='user' AND id<? "
                                    "AND ts<?", (gid, uid, ask["id"], float(ask["ts"]) - 60)).fetchone()["t"]
        label, t0, t1 = recap_range(str(ask["content"] or ""), datetime.fromtimestamp(now, tz), float(prev) if prev else None)
        rows = [r for r in self.db.conn.execute(
            "SELECT id, ts, user_id, name, role, content FROM qq_group_messages WHERE group_id=? AND ts>? AND ts<=? AND id<? ORDER BY id",
            (gid, t0, t1, ask["id"])).fetchall()
            if not str(r["content"] or "").startswith("[表情包") and not is_recap_ask(r["content"])]
        me = self.brain.persona.name
        head = f"# {RECAP_BRIEF}（{label}，{len(rows)} 条消息）"
        if not rows:
            return (f"{head}\n这段时间群里没人说话。\n这次怎么说：直接告诉他这段时间没人说话，没错过什么；别编。")
        many_days = t1 - t0 > 20 * 3600

        def line(r) -> str:
            d = datetime.fromtimestamp(float(r["ts"]), tz)
            when = f"{d:%m-%d %H:%M}" if many_days else f"{d:%H:%M}"
            return f"{when} {'你（' + me + '）' if r['role'] == 'assistant' else _clip(r['name'], 8)}：{_clip(r['content'], 80)}"
        out = [head]
        raw_ok = len(rows) <= RAW_MAX_LINES and sum(min(80, len(str(r["content"] or ""))) for r in rows) <= RAW_MAX_CHARS
        eps = [] if raw_ok else self._recap_points(gid, t0, t1, tz, many_days)
        if raw_ok:
            out += [line(r) for r in rows]
        elif eps:
            last_b = max(e["b_id"] for e in eps)
            out.append("摘要（每条后面是一句原话）：")
            out += [e["text"] for e in eps]
            tail = [r for r in rows if r["id"] > last_b][-25:]
            if tail:
                out.append("摘要之后又说的：")
                out += [line(r) for r in tail]
        else:                                           # 没有摘要可用：头 15 条 + 尾 45 条，中间略过的写明
            out += [line(r) for r in rows[:15]]
            out.append(f"（中间还有 {len(rows) - 60} 条没列出来）")
            out += [line(r) for r in rows[-45:]]
        names = [n for n in (self.names_of(gid, uid) if hasattr(self, "names_of") else []) if n]
        about = [r for r in rows if r["user_id"] != uid and any(n in str(r["content"] or "") for n in names)][-4:]
        if about:
            out.append(f"这段时间有人提到过{_clip(ask['name'], 8)}：" + "；".join(line(r) for r in about))
        out.append(HOWTO)
        tlog = logging.getLogger("aigroup.think")
        tlog.info("群 %s：%s 在问错过了什么，翻了%s的 %d 条（%s）", gid, _clip(ask["name"], 8), label, len(rows),
                  "原话" if raw_ok else "摘要" if eps else "原话，中间略过")
        return "\n".join(out)

    def _recap_points(self, gid: int, t0: float, t1: float, tz, many_days: bool, cap: int = 24) -> list[dict]:
        """这段时间里的摘要要点（旧 → 新），每条带一句原话。没有摘要功能 / 这段时间没有摘要返回空。"""
        if not hasattr(self, "_ep_items") or not self.gk(gid).get("episodes", True):
            return []
        items = [x for x in self._ep_items(gid) if t0 < x["ts"] <= t1 and x.get("t")]
        items = sorted(items, key=lambda x: x["ts"])[-cap:]
        out = []
        for x in items:
            quote = ""
            if x["ids"]:
                r = self.db.conn.execute("SELECT name, content FROM qq_group_messages WHERE group_id=? AND id=?",
                                         (gid, int(x["ids"][0]))).fetchone()
                if r:
                    quote = f"（{_clip(r['name'], 8)}：「{_clip(r['content'], 40)}」）"
            d = datetime.fromtimestamp(x["ts"], tz)
            when = f"{d:%m-%d %H:%M}" if many_days else f"{d:%H:%M}"
            out.append({"b_id": int(x["b_id"]), "text": f"- {when} 前后：{x['t']}{quote}"})
        return out

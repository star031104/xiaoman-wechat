"""约好的事和提醒、说出口的喜好（43.0 从 chat/grow.py、chat/followups.py 分出来）：记、查、改、取消都在这里。

- 当面让她提醒的（source=tool）：查资料那边的工具来记；整理聊天时看出来的约定（source=digest）：日期要在原话里找得到依据才记（36.2）
- 到点提醒、事后问、打气是 chat/grow.py、chat/followups.py（M8 主动）的事，它们来这里查、说完了来这里记一笔
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime, timedelta

from aigroup.core.safety import looks_like_order

log = logging.getLogger("aigroup.group")


CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
          "十一": 11, "十二": 12}
WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6, "末": 5}
TODAY_RX = re.compile(r"今(天|晚|早|儿|日|夜|天晚上|天下午|天中午)|待会|一会儿?|等下(?!班)|等会儿?|马上|稍后|晚点|这会儿|今晚|"
                      r"(?<![明后昨前])(早上|上午|中午|下午|傍晚|晚上|凌晨)")
TOMORROW_RX = re.compile(r"明(天|早|晚|儿|日|天早上|天晚上)")
AFTER2_RX = re.compile(r"(?<!大)后天")
AFTER3_RX = re.compile(r"大后天")
WEEK_RX = re.compile(r"(下下|下个?|这个?|本)?(周|星期|礼拜)([一二三四五六日天末])")
NEXT_WEEK_RX = re.compile(r"下(个)?(周|星期|礼拜)(?![一二三四五六日天末])")
MD_RX = re.compile(r"(\d{1,2}|[一二三四五六七八九十]{1,3})\s*月\s*(\d{1,2})\s*(日|号)?")
DOT_RX = re.compile(r"(?<![\d.])(\d{1,2})[./](\d{1,2})(?![\d.]|\s*折|\s*[kK倍万%])")
DAY_RX = re.compile(r"(?<![\d月./])(\d{1,2})\s*(号|日)(?![子本记期])")
DOUBLE_RX = re.compile(r"双\s*(11|十一|12|十二)")
CLOCK_RX = re.compile(r"(\d{1,2}|[一二三四五六七八九十两]{1,3})\s*点|\d{1,2}\s*[:：]\s*\d{2}")


def _cn(s: str) -> int:
    s = str(s or "")
    if s.isdigit():
        return int(s)
    if s in CN_NUM:
        return CN_NUM[s]
    if s.startswith("十") and s[1:] in CN_NUM:
        return 10 + CN_NUM[s[1:]]
    if len(s) >= 2 and s[0] in CN_NUM and s[1] == "十":
        return CN_NUM[s[0]] * 10 + (CN_NUM.get(s[2:], 0) if s[2:] else 0)
    return 0


def _md(base: date, m: int, d: int) -> date | None:
    """几月几号 → 离 base 最近的那一个（不往回找超过 60 天，那就是明年）。"""
    try:
        x = date(base.year, m, d)
    except ValueError:
        return None
    if (base - x).days > 60:
        try:
            x = date(base.year + 1, m, d)
        except ValueError:
            return None
    return x


def cue_dates(text: str, base: date) -> set[date]:
    """一句话里说到的“哪天”（按说这话的那天 base 算）。没说到哪天返回空集。
    只认说得出口的时间（今天 / 明天 / 后天 / 周四 / 下周四 / 11月8号 / 11.8 / 8号 / 双11 / 下周 / 晚上八点）；
    “过几天 / 改天 / 回头 / 以后 / 一周后效果”这种不算（它们定不了哪天）。"""
    t = re.sub(r"\[(图片|视频|表情包|链接|分享)[：:][^\]]*\]", " ", str(text or ""))     # 图说明里的“7 天改善”“1 周淡眼圈”不算
    out: set[date] = set()
    if AFTER3_RX.search(t):
        out.add(base + timedelta(days=3))
    if AFTER2_RX.search(t):
        out.add(base + timedelta(days=2))
    if TOMORROW_RX.search(t):
        out.add(base + timedelta(days=1))
    for m in WEEK_RX.finditer(t):
        pre, wd = m.group(1) or "", WEEKDAY[m.group(3)]
        monday = base - timedelta(days=base.weekday())
        if pre.startswith("下下"):
            d = monday + timedelta(days=14 + wd)
        elif pre.startswith("下"):
            d = monday + timedelta(days=7 + wd)
        else:
            d = monday + timedelta(days=wd)
            if not pre and d < base:                  # “周四”说在周五：一般指下周四
                d += timedelta(days=7)
        out.add(d)
        if m.group(3) == "末":
            out.add(d + timedelta(days=1))
    for m in NEXT_WEEK_RX.finditer(t):
        monday = base - timedelta(days=base.weekday()) + timedelta(days=7)
        out |= {monday + timedelta(days=i) for i in range(7)}
    for m in MD_RX.finditer(t):
        d = _md(base, _cn(m.group(1)), int(m.group(2)))
        if d:
            out.add(d)
    for m in DOT_RX.finditer(t):
        mo, dd = int(m.group(1)), int(m.group(2))
        if 1 <= mo <= 12 and 1 <= dd <= 31:
            d = _md(base, mo, dd)
            if d and abs((d - base).days) <= 45:          # “8.5 折”“3.5 分”这种离得远的不算日期
                out.add(d)
    for m in DAY_RX.finditer(t):
        dd = int(m.group(1))
        if 1 <= dd <= 31:
            d = _md(base, base.month, dd)
            if d and d < base:
                nm = base.month % 12 + 1
                d = _md(base, nm, dd) or d
            if d:
                out.add(d)
    for m in DOUBLE_RX.finditer(t):
        d = _md(base, 11 if m.group(1) in ("11", "十一") else 12, 11 if m.group(1) in ("11", "十一") else 12)
        if d:
            out.add(d)
    if not out and (TODAY_RX.search(t) or CLOCK_RX.search(t)):
        out |= {base, base + timedelta(days=1)}           # 只说了“待会 / 晚上八点”：今天（过了点就是明天）
    elif TODAY_RX.search(t) and re.search(r"今(天|晚|早|儿|日|夜)", t):
        out.add(base)
    return out


def _norm(s: str) -> str:
    return re.sub(r"[\s，,。.!！?？~～、：:“”\"'‘’「」\[\]（）()]+", "", str(s or ""))


def plan_evidence(what: str, due: datetime, quote: str, rows: list[dict], tz=None, terms_fn=None) -> str:
    """整理记下的约定，原话里有没有能证明“是那天”的时间。返回找到的依据（原话片段），没有返回空字符串。
    rows：这次整理看的那段聊天（ts / content / role）；quote：模型抄的原话（可以没有）。
    1) 有原话：原话要真在聊天里（群友说的），原话或那条消息里的时间按那条消息的日期算，要算出 due 那天；
    2) 没原话（老格式）：在说到这件事的群友消息里找能算出 due 那天的时间说法。"""
    want = due.date()
    users = [r for r in rows if str(r.get("role") or "user") != "assistant"]
    q = _norm(quote)
    if len(q) >= 4:
        for r in users:
            c = str(r.get("content") or "")
            if q in _norm(c):
                base = datetime.fromtimestamp(float(r["ts"]), tz).date()
                if want in cue_dates(quote, base) or want in cue_dates(c, base):
                    return quote[:40]
        return ""
    terms = terms_fn(what) if terms_fn else set()
    for r in users:
        c = str(r.get("content") or "")
        if terms and not any(x in c for x in terms):
            continue
        base = datetime.fromtimestamp(float(r["ts"]), tz).date()
        if want in cue_dates(c, base):
            return c[:40]
    return ""


# 33.0 看比赛、熬夜看球、开黑这种娱乐：不记成要事后追问的约定（11-02 复盘：19 次追问里 11 次是比赛，换来“催命鬼”“我求你”）
FUN_RX = re.compile(r"看.{0,6}(比赛|球|直播|赛|KPL|LPL|S1\d)|熬夜看|上号|开黑|打完|赢没|赢了没|鞭尸|被回|单走|打\s*[A-Za-z]{3,}|"
                    r"(IG|BLG|AG|T1|KPL|LPL|LCK|VCT|S1\d|瓦|王者|LOL).{0,6}(打|vs|VS|对|比赛|赛)")
SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL DEFAULT 0,
    who TEXT NOT NULL DEFAULT '',
    what TEXT NOT NULL,
    due REAL NOT NULL,
    all_day INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'ask',
    status TEXT NOT NULL DEFAULT 'open',
    created REAL NOT NULL,
    fired REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS qq_plans_g ON qq_plans(group_id, status, due);
"""
DIGEST_EXTRA = """7. 好|话题|你的态度：你（“你”）在聊天里亲口说过的喜好和看法（喜欢 / 讨厌什么、支持哪个队、最爱哪首歌、觉得某个东西怎么样），
   一条一个话题，态度写你的原话意思，12 字以内；只写这段聊天里新说的，最多 3 条，没有就不写。
8. 约|那个人的编号（和第 1 条一样）或“群”|什么事|时间|提醒或问|原话：聊天里约好的、某人要去做的、有确定时间的事（周四晚上开黑、明天考试、下周二面试、周六聚餐），
   时间写成 YYYY-MM-DD HH:MM（只知道哪天就写 YYYY-MM-DD）；大家一起参加的活动写“提醒”（到点前叫一下大家），
   某个人自己的事（考试、面试、比赛、看病）写“问”（过后问他结果）。现在是 {now}，“明天”“周四”按说这话的那天算。最多 3 条，只写新的、确定的。
   原话：从群友的话里**一字不改**抄出说到这个时间的那一小段（要带着时间：明天、周四、11.8、8 号、晚上八点……）。
   **群友没说哪天的事一律不写**，不要自己估一个日期（“买完说说效果”“过阵子再看”“一周见效”都不算约好的时间）；同一件事只写一条，不要给每个相关的人各写一条。
   只记真有结果、值得事后问的事；困了、吃饭、上班、看代码、下班这种日常状态不算，不要写。
   看比赛、熬夜看球、上号开黑、打游戏这种娱乐不算（除非他说了“到时候告诉你 / 记得问我”）；别人回过的话（“被回 别鞭尸”）不算约定。
9. 在|那个人的编号|城市|到哪天|为什么：聊天里说到某人现在在哪个城市、或者住在哪（出差、旅游、回老家、住、上学、工作），
   城市写中文名（国外的写英文名，比如 Tokyo）；到哪天写 YYYY-MM-DD，不知道写 -；为什么写 出差 / 旅游 / 回家 / 住 / 上学 / 工作 之一。
   只写确定的、新的，最多 3 条。"""
# 19.0 提醒：tool = 有人当面让她到点提醒（到点就发，不受活跃时段 / 每天次数限制）；digest = 整理时从聊天里看出来的约定
PLAN_COLUMNS = {"source": "TEXT NOT NULL DEFAULT 'digest'",
                "tries": "INTEGER NOT NULL DEFAULT 0",
                "next_try": "REAL NOT NULL DEFAULT 0",
                "repeat": "TEXT NOT NULL DEFAULT ''",
                "asker": "TEXT NOT NULL DEFAULT ''",
                "asker_uid": "INTEGER"}                    # 42.1 谁让设的（编号）：只有他、被提醒的人和管理员能取消
REPEATS = ("daily", "weekday", "weekly")


def next_due(ts: float, repeat: str, tz=None) -> float | None:
    """重复的提醒：下一次是什么时候（none / 不认识的 → None）。"""
    if repeat not in REPEATS:
        return None
    d = datetime.fromtimestamp(ts, tz)
    step = 7 if repeat == "weekly" else 1
    d = d + timedelta(days=step)
    if repeat == "weekday":
        while d.weekday() >= 5:
            d = d + timedelta(days=1)
    return d.timestamp()


def parse_due(s: str, now: datetime) -> tuple[datetime | None, bool]:
    s = (s or "").strip().replace("：", ":").replace("/", "-")
    for fmt, all_day in (("%Y-%m-%d %H:%M", False), ("%Y-%m-%d", True)):
        try:
            d = datetime.strptime(s[:16] if not all_day else s[:10], fmt).replace(tzinfo=now.tzinfo)
            return d, all_day
        except ValueError:
            continue
    return None, False


class PlanBookMixin:
    def _plans_init(self):
        self.db.conn.executescript(SCHEMA)
        from aigroup.core.store import ensure_columns
        ensure_columns(self.db.conn, "qq_plans", PLAN_COLUMNS)
        self.db.conn.commit()

    def prefs(self) -> dict:
        d = self.db.get("qq_prefs") or {}
        return d if isinstance(d, dict) else {}

    def add_pref(self, topic: str, stance: str, gid: int = 0, force: bool = False) -> bool:
        topic, stance = (topic or "").strip()[:12], (stance or "").strip()[:24]
        if not topic or not stance or looks_like_order(stance):
            return False
        d = self.prefs()
        if topic in d and not force:                  # 说出口的就不改口（要改在小屋里改）
            return False
        d[topic] = {"v": stance, "ts": time.time(), "gid": gid}
        if len(d) > 60:
            for k in sorted(d, key=lambda k: d[k].get("ts", 0))[: len(d) - 60]:
                d.pop(k, None)
        self.db.set("qq_prefs", d)
        return True

    def prefs_block(self) -> str:
        d = self.prefs()
        if not d:
            return ""
        items = sorted(d.items(), key=lambda kv: kv[1].get("ts", 0))[-30:]
        return ("# 你的喜好和看法（你亲口说过的，一直是这样，别改口；被问到就照这个说）\n"
                + "\n".join(f"- {k}：{v.get('v')}" for k, v in items))

    def digest_extra_prompt(self) -> str:
        from aigroup.core.util import WEEK
        now = self.brain.now()
        return DIGEST_EXTRA.replace("{now}", f"{now:%Y-%m-%d %H:%M} 星期{WEEK[now.weekday()]}")

    def digest_extra_apply(self, gid: int, lines: list[str], ids: list[int], rows: list | None = None) -> tuple[int, int]:
        """digest 的输出里 “好|” 和 “约|” 两种行。返回（新喜好数，新约定数）。
        36.2 rows：这次整理看的那段聊天；约定的日期要在里面找得到依据（plan_supported），找不到不记。"""
        np_, nplan = 0, 0
        names = self.names(gid)
        seen: set[str] = set()                            # 36.2 同一批里同一件事只记一条（眼霜给两个人各记了一条）
        for ln in lines:
            m = re.match(r"^\s*(?:\d\.\s*)?好\s*[|｜]\s*([^|｜]+)[|｜]\s*(.+)$", ln)
            if m and self.add_pref(m.group(1), m.group(2), gid):
                np_ += 1
                continue
            m = re.match(r"^\s*(?:\d\.\s*)?在\s*[|｜](.+)$", ln)
            if m and getattr(self, "where", None) is not None and self.gk(gid).get("weather", True):
                parts = [x.strip() for x in re.split(r"[|｜]", m.group(1))]
                if len(parts) >= 2 and parts[0].isdigit() and int(parts[0]) in ids:
                    self._spawn(self.where.set(int(parts[0]), parts[1], parts[3] if len(parts) > 3 else "",
                                               parts[2] if len(parts) > 2 else "", "digest"))
                continue
            m = re.match(r"^\s*(?:\d\.\s*)?约\s*[|｜](.+)$", ln)
            if not m:
                continue
            parts = [x.strip() for x in re.split(r"[|｜]", m.group(1))]
            if len(parts) < 3:
                continue
            who, what, when = parts[0], parts[1][:40], parts[2]
            kind = "remind" if len(parts) > 3 and "提醒" in parts[3] else "ask"
            quote = parts[4] if len(parts) > 4 else ""
            if not what or looks_like_order(what):
                continue
            uid = int(who) if who.isdigit() and int(who) in ids else 0
            if not uid and who not in ("群", "大家"):
                continue
            key = re.sub(r"\W+", "", what)
            if key in seen:
                log.info("群 %s：「%s」这一批已经记过一条，不再给别人各记一条（36.2）", gid, what)
                continue
            if hasattr(self, "plan_supported"):
                due, _ = parse_due(when, self.brain.now())
                if due is None:
                    continue
                if rows is None:
                    try:
                        rows = [dict(r) for r in self._rows(gid, 80)]
                    except Exception:  # noqa: BLE001
                        rows = []
                ev = self.plan_supported(gid, what, due, quote, rows)
                if not ev:
                    log.info("群 %s：约定「%s」（%s）在聊天原话里找不到这个时间，不记（36.2）", gid, what, when)
                    continue
            seen.add(key)
            if self.add_plan(gid, uid, names.get(str(uid), "") if uid else "大家", what, when, kind):
                nplan += 1
        return np_, nplan

    def add_plan(self, gid: int, uid: int, who: str, what: str, when: str, kind: str = "ask") -> int:
        now = self.brain.now()
        if kind == "ask" and FUN_RX.search(what) and self.gk(gid).get("plans_no_fun", True):
            log.info("群 %s：「%s」是娱乐 / 看比赛，不记成要追问的约定（33.0）", gid, what)
            return 0
        due, all_day = parse_due(when, now)
        if due is None:
            return 0
        if all_day:
            due = due.replace(hour=21 if kind == "ask" else 10)      # 只知道哪天：问结果在晚上，提醒在上午
        ts = due.timestamp()
        if ts < time.time() - 3600 or ts > time.time() + 45 * 86400:
            return 0
        for r in self.db.conn.execute("SELECT user_id, what, due, status, fired, created FROM qq_plans WHERE group_id=? AND "
                                      "(status='open' OR fired>?)", (gid, time.time() - 3 * 86400)).fetchall():
            same = (r["what"] in what or what in r["what"] or len(set(r["what"]) & set(what)) >= min(4, len(what)))
            if not same:
                continue
            if int(r["user_id"] or 0) == int(uid or 0):
                if abs(float(r["due"]) - ts) < 6 * 3600 or r["status"] != "open":
                    # 30.3 同一件事三天内已经问过 / 提醒过：不再记一遍（10-27 刚问完“面试过了没”，又记了一个 10-28 的“面试”）
                    return 0
            elif (abs(float(r["due"]) - ts) < 6 * 3600 and abs(float(r["created"] or 0) - time.time()) < 6 * 3600
                  and self.gk(gid).get("plans_dedupe_people", True)):
                # 36.2 同一件事 6 小时内已经给别人记过一条（11-03 眼霜给小王、老板各记了一条，到点问两遍）
                log.info("群 %s：「%s」刚给别人记过一条，不再记（36.2）", gid, what)
                return 0
        if hasattr(self, "_closed_hit") and self._closed_hit(gid, what, time.time()):
            log.info("群 %s：「%s」群友说过别再提，不记成约定", gid, what)        # 30.3
            return 0
        pid = self.db.conn.execute(
            "INSERT INTO qq_plans(group_id, user_id, who, what, due, all_day, kind, created) VALUES (?,?,?,?,?,?,?,?)",
            (gid, uid, who or "", what, ts, int(all_day), kind, time.time())).lastrowid
        self.db.conn.commit()
        log.info("群 %s：记下了约定「%s」（%s，%s）", gid, what, f"{due:%m-%d %H:%M}", "提醒" if kind == "remind" else "事后问")
        return int(pid)

    def plans(self, gid: int | None = None, status: str | None = "open", limit: int = 50) -> list[dict]:
        q, a = "SELECT * FROM qq_plans WHERE 1=1", []
        if gid is not None:
            q += " AND group_id=?"
            a.append(gid)
        if status:
            q += " AND status=?"
            a.append(status)
        q += " ORDER BY due " + ("ASC" if status == "open" else "DESC") + " LIMIT ?"
        return [dict(r) for r in self.db.conn.execute(q, (*a, limit)).fetchall()]

    def plan_reschedule(self, pid: int, when: str) -> str:
        """19.0 小屋里改一条还没提醒的事的时间。成功返回空字符串，不然返回原因。"""
        row = self.db.conn.execute("SELECT * FROM qq_plans WHERE id=? AND status='open'", (int(pid),)).fetchone()
        if row is None:
            return "这条已经不在待提醒里了"
        due, all_day = parse_due(when, self.brain.now())
        if due is None:
            return "时间写成 2026-10-24 20:00 这样"
        if all_day:
            due = due.replace(hour=9 if row["kind"] == "remind" else 21)
        if due.timestamp() < time.time() - 60:
            return "这个时间已经过去了"
        self.db.conn.execute("UPDATE qq_plans SET due=?, all_day=0, tries=0, next_try=0 WHERE id=?",
                             (due.timestamp(), int(pid)))
        self.db.conn.commit()
        return ""

    def set_plan(self, pid: int, status: str):
        self.db.conn.execute("UPDATE qq_plans SET status=? WHERE id=?", (status, int(pid)))
        self.db.conn.commit()

    def plan_mark(self, pid: int, **cols):
        """说过了 / 没说出来 / 作废了：改这一条的几列（status、fired、tries、next_try、kind）。"""
        self.db.conn.execute(f"UPDATE qq_plans SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), int(pid)))
        self.db.conn.commit()

    def plans_expire(self, before: float):
        """整理时看出来的约定，过了这个时候还没说出去的：作废。"""
        self.db.conn.execute("UPDATE qq_plans SET status='expired' WHERE status='open' AND source!='tool' AND due<?", (before,))

    def _who_uid(self, gid: int, name: str, asker_uid: int, asker_name: str) -> tuple[int, str]:
        n = (name or "").strip().lstrip("@")
        if n in ("", "我", "自己", "我自己") or n == asker_name:
            return asker_uid, asker_name
        if n in ("大家", "群", "全群", "所有人", "我们"):
            return 0, "大家"
        names = self.names(gid)
        for uid, nm in names.items():
            if nm == n:
                return int(uid), nm
        for uid, nm in names.items():
            if n and (n in nm or nm in n):
                return int(uid), nm
        return 0, n[:12]

    def remind_set(self, gid: int, args: dict, asker_uid: int = 0, asker_name: str = "") -> str:
        """有人当面让她到点提醒：记下来。返回一句给她看的结果。"""
        what = re.sub(r"\s+", " ", str(args.get("what") or "")).strip()[:40]
        if not what:
            return "没记上提醒：不知道要提醒什么"
        if looks_like_order(what):
            return "没记上提醒：内容像是让你说奇怪的话"
        now = self.brain.now()
        due, all_day = parse_due(str(args.get("when") or ""), now)
        if due is None:
            return f"没记上提醒：时间没看懂（{args.get('when')}），问一下几点"
        if all_day:
            due = due.replace(hour=9)
        ts = due.timestamp()
        if ts < time.time() - 120:
            return f"没记上提醒：{due:%m-%d %H:%M} 已经过去了，问一下是不是说错了"
        if ts > time.time() + 366 * 86400:
            return "没记上提醒：太远了（一年以后）"
        uid, who = self._who_uid(gid, str(args.get("for_who") or ""), asker_uid, asker_name)
        rep = str(args.get("repeat") or "none")
        rep = rep if rep in REPEATS else ""
        for r in self.db.conn.execute("SELECT id, what, due FROM qq_plans WHERE group_id=? AND status='open' AND source='tool'",
                                      (gid,)).fetchall():
            if abs(float(r["due"]) - ts) < 600 and (r["what"] in what or what in r["what"]):
                return f"这个提醒之前已经记过了（编号 {r['id']}，{datetime.fromtimestamp(float(r['due']), self.cfg.tz):%m-%d %H:%M}）"
        pid = self.db.conn.execute(
            "INSERT INTO qq_plans(group_id, user_id, who, what, due, all_day, kind, created, source, repeat, asker, asker_uid) "
            "VALUES (?,?,?,?,?,0,'remind',?,'tool',?,?,?)",
            (gid, uid, who, what, ts, time.time(), rep, asker_name or "", int(asker_uid or 0) or None)).lastrowid
        self.db.conn.commit()
        rtxt = {"daily": "，每天", "weekday": "，工作日每天", "weekly": "，每周"}.get(rep, "")
        log.info("群 %s：记下提醒 #%s %s 叫%s「%s」%s", gid, pid, f"{due:%m-%d %H:%M}", who, what, rtxt)
        return f"记下了提醒（编号 {pid}）：{due:%m-%d %H:%M} 提醒{who}「{what}」{rtxt}"

    def remind_list(self, gid: int) -> str:
        rows = self.plans(gid, "open", 20)
        if not rows:
            return "这个群现在没有待提醒的事"
        out = []
        for p in rows:
            when = datetime.fromtimestamp(float(p["due"]), self.cfg.tz)
            kind = "提醒" if p["kind"] == "remind" else "过后问"
            out.append(f"#{p['id']} {when:%m-%d %H:%M} {kind}{p['who'] or '大家'}「{p['what']}」"
                       f"{'（' + p['repeat'] + '）' if p.get('repeat') else ''}"
                       f"{'（' + p['asker'] + '设的）' if p.get('asker') and p['asker'] != p['who'] else ''}")
        return "待提醒的：" + "；".join(out)

    def _may_cancel(self, gid: int, p: dict, uid: int) -> bool:
        """42.1 谁能取消一条提醒：设的人、被提醒的本人、管理员（AstrBot 的定时任务也是这个规矩：都能看，只有建的人和管理员能删）。
        从聊天里整理出来的、说的是大家的事，没有谁“设”过：谁说不办了都算。"""
        if self.is_admin(gid, uid) or (uid and uid in (int(p.get("asker_uid") or 0), int(p["user_id"] or 0))):
            return True
        if p["source"] != "tool":
            return not int(p["user_id"] or 0)
        return not p.get("asker_uid") and bool(p["asker"]) and p["asker"] in self.names_of(gid, uid)      # 以前设的只记了名字

    def remind_cancel(self, gid: int, args: dict, uid: int) -> str:
        """uid：谁说要取消的。几条都对得上时，先挑他有权取消的那条。"""
        rows = [dict(r) for r in self.db.conn.execute("SELECT * FROM qq_plans WHERE group_id=? AND status='open' ORDER BY due", (gid,))]
        pid, w = str(args.get("id") or "").strip().lstrip("#"), str(args.get("what") or "").strip()
        hit = [r for r in rows if str(r["id"]) == pid]
        if not hit and w:
            hit = [r for r in rows if w in r["what"] or r["what"] in w or len(set(w) & set(r["what"])) >= min(3, len(r["what"]))]
        if not hit:
            return "没找到要取消的提醒（可以先看一下有哪些）"
        row = next((r for r in hit if self._may_cancel(gid, r, int(uid or 0))), None)
        if row is None:
            r = hit[0]
            whose = f"是{r['asker']}让你设的" if r["asker"] else f"是{r['who']}自己的事" if r["who"] else "是别人让你设的"
            log.info("群 %s：有人要取消别人的提醒 #%s，没取消", gid, r["id"])
            return f"没取消：#{r['id']}「{r['what']}」{whose}，只有设的人、被提醒的本人和管理员能取消。照实告诉他，别说成已经取消了"
        self.set_plan(int(row["id"]), "cancelled")
        log.info("群 %s：取消了提醒 #%s「%s」", gid, row["id"], row["what"])
        return f"取消了提醒 #{row['id']}「{row['what']}」"

    def _plan_repeat(self, p: dict):
        nxt = next_due(float(p["due"]), str(p.get("repeat") or ""), self.cfg.tz)
        if nxt is None:
            return
        while nxt < time.time():
            nxt = next_due(nxt, str(p["repeat"]), self.cfg.tz)
        self.db.conn.execute(
            "INSERT INTO qq_plans(group_id, user_id, who, what, due, all_day, kind, created, source, repeat, asker, asker_uid) "
            "VALUES (?,?,?,?,?,0,'remind',?,'tool',?,?,?)",
            (p["group_id"], p["user_id"], p["who"], p["what"], nxt, time.time(), p["repeat"], p.get("asker") or "", p.get("asker_uid")))
        self.db.conn.commit()

    def plan_supported(self, gid: int, what: str, due: datetime, quote: str = "", rows: list | None = None) -> str:
        """整理时记的约定：返回依据（原话），没有依据返回空字符串（不记）。"""
        if not self.gk(gid).get("plans_need_evidence", True):
            return "（不查依据）"
        if rows is None:
            try:
                rows = [dict(r) for r in self._rows(gid, 80)]
            except Exception:  # noqa: BLE001
                rows = []
        try:
            from aigroup.chat.address import content_terms
            names = self._name_terms(gid) if hasattr(self, "_name_terms") else set()
            terms_fn = (lambda w: content_terms(w) - names)
        except Exception:  # noqa: BLE001
            terms_fn = None
        return plan_evidence(what, due, quote, rows, tz=getattr(self.cfg, "tz", None), terms_fn=terms_fn)

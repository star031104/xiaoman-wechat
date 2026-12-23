"""42.1 功能台账：每项功能在真群里用过几次、最近是哪天。

“有代码”不等于“有人用”。做得比用得快：12-23 翻上线记录，33 项功能里有 14 项找不到真群用过的例子。
这里不加模型调用、不新建表：大多数功能库里本来就留着痕迹（看过的文件在 qq_files，调研报告在 qq_deep_reports……），照着数就行；
几处不留痕迹的，用到的时候记一笔 qq_events（kind=use）。

- 每晚数一遍（eval/daily.run_daily），按天记进 kv 的 usage_{群}：有的痕迹过几天就清掉了（调研报告 30 天、回放 14 天），记下来才数得出“一共”。
- 小屋“数据”页和周报都看 view()。两周没动静的标出来：不删，也不再往里加东西，除非你想用。
- 加一项功能，在 FEATURES 里加一行；tests/group/test_usage.py 会拿一条造出来的痕迹试它数不数得到。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from aigroup.chat.recap import RECAP_BRIEF

QUIET_DAYS = 14               # 这么多天没人用：标出来
KEEP_DAYS = 60                # 按天的数留这么久，更早的并成一个总数
STATES = ("在用", "两周没动静", "没人用过", "刚上线", "刚开始记", "关着")
_MSG = "SELECT ts FROM qq_group_messages WHERE group_id=:g AND role='user' AND "


@dataclass(frozen=True)
class Use:
    id: str
    kind: str                 # 聊天 / 看 / 查 / 记 / 主动 / 管 / 你
    name: str
    how: str                  # 怎么触发
    count: object             # 一条查询（每用一次一行，列名 ts，:g 是群号），或者 (db, gid) → [ts, …]
    since: str = ""           # 哪天上线的：不满两周的新功能不标“没人用过”
    note: str = ""            # 数得不全的写明为什么
    counted: str = ""         # 哪天才开始记的（功能早就有，以前不留痕迹）：不满两周的也不标
    switch: str = ""          # 它的总开关（chat/settings.py）：小屋里关掉的写“关着”，别说成没人用


def _kv(db, like: str) -> list[tuple[str, object]]:
    out = []
    for k, v in db.conn.execute("SELECT k, v FROM kv WHERE k LIKE ?", (like,)).fetchall():
        try:
            out.append((k, json.loads(v)))
        except (TypeError, ValueError):
            continue
    return out


def _noon(day: str) -> float:
    return datetime.strptime(day, "%Y-%m-%d").replace(hour=12).timestamp()


def _day_keys(db, prefix: str) -> list[tuple[float, object]]:
    """键的结尾是日期的（agent_n_{群}_2026-12-20）→ [(那天中午, 值)]。"""
    return [(_noon(k[-10:]), v) for k, v in _kv(db, prefix + "%") if re.fullmatch(r"\d{4}-\d\d-\d\d", k[-10:])]


def _lookups(db, gid: int) -> list[float]:
    return [t for t, n in _day_keys(db, f"agent_n_{gid}_") for _ in range(int(n or 0))]


def _shared_news(db, gid: int) -> list[float]:
    return [float(x["ts"]) for x in db.get("qq_shares") or [] if x.get("gid") == gid and x.get("kind") == "news"]


def _videos(db, gid: int) -> list[float]:
    return [float(v["ts"]) for v in db.get(f"qq_videos_{gid}") or [] if v.get("ts")]


def _relooks(db, gid: int) -> list[float]:
    caches = [db.get(v.get("key") or f"qq_video_{v.get('bv')}") or {} for v in db.get(f"qq_videos_{gid}") or []]
    return [float(a["ts"]) for c in caches for a in c.get("asks") or [] if a.get("ts")]


def _care(db, gid: int) -> list[float]:
    return [float(t) for t in db.get(f"v33_long_fires_{gid}") or []] + [t for t, _ in _day_keys(db, f"qq_wxcare_n_{gid}_")]


def _optouts(db, gid: int) -> list[float]:
    from aigroup.chat.room import OPT_IN, OPT_OUT
    rows = db.conn.execute("SELECT ts, content FROM qq_group_messages WHERE group_id=? AND role='user' AND to_her=1 AND content LIKE '%我%' "
                           "AND (content LIKE '%理%' OR content LIKE '%@%' OR content LIKE '%艾特%' OR content LIKE '%回我%')", (gid,)).fetchall()
    return [float(r["ts"]) for r in rows if OPT_OUT.search(str(r["content"])) or OPT_IN.search(str(r["content"]))]


def _erases(db, gid: int) -> list[float]:
    return [float(t) for k, t in (db.get("qq_wiped") or {}).items() if str(k).isdigit()]


def _yearly(db, gid: int) -> list[float]:
    return [float(v) for _, v in _kv(db, f"yearly_sent_{gid}_%") if isinstance(v, (int, float)) and not isinstance(v, bool)]


def _releases(db, gid: int) -> list[float]:
    p, out = Path(__file__).resolve().parents[2] / "deploy" / "releases.log", []
    for ln in p.read_text(encoding="utf-8").splitlines() if p.is_file() else []:
        try:
            out.append(datetime.strptime(ln.split()[0], "%Y-%m-%dT%H:%M").timestamp())
        except (ValueError, IndexError):
            continue
    return out


def _used(what: str) -> str:
    """不留痕迹的那几项：用到时 note() 记的那一笔。"""
    return f"SELECT ts FROM qq_events WHERE group_id IN (:g, 0) AND kind='use' AND note='{what}'"


FEATURES = (
    Use("called", "聊天", "被叫就回", "@、叫名字、回复她", "SELECT ts FROM qq_reply_effect WHERE group_id=:g AND mentioned=1"),
    Use("join", "聊天", "没人叫时接话", "她自己判断：有东西可加才说", "SELECT ts FROM qq_reply_effect WHERE group_id=:g AND mentioned=0"),
    Use("sticker", "聊天", "表情包", "跟在她的短反应后面", "SELECT ts FROM qq_actions WHERE group_id=:g AND kind='sticker' AND ok=1", switch="stickers"),
    Use("hush", "聊天", "被嫌就停，被纠正先认", "“别说了”“不对”", "SELECT ts FROM qq_events WHERE group_id=:g AND kind='hush'", note="只数进了安静期的"),
    Use("optout", "聊天", "不再理某个人", "本人说“小满别理我”；说“小满理我”恢复", _optouts),
    Use("image", "看", "图片、聊天截图，追问再细看", "发图", "SELECT ts FROM qq_images WHERE group_id=:g AND msg_row IS NOT NULL AND status IN ('ok', 'thumb')", switch="see_images"),
    Use("tall", "看", "竖长的截图切块认", "发长图", "SELECT ts FROM qq_images WHERE group_id=:g AND info LIKE '%\"tall\": true%'", "2026-12-22", switch="tall_tiles"),
    Use("link", "看", "链接、公众号、X、Hacker News、GitHub、V2EX", "发链接；平时只读标题和开头",
        _MSG + "content LIKE '%[链接：%' AND content NOT LIKE '%你点开没打开%'", switch="read_links"),
    Use("article", "看", "文章全文", "叫她看，或问里面的事", "SELECT read_ts ts FROM qq_articles WHERE group_id=:g AND status='ok' AND read_ts IS NOT NULL", "2026-12-23"),
    Use("video", "看", "B 站视频：听写、画面、弹幕", "发链接或卡片", _videos, switch="watch_videos"),
    Use("relook", "看", "回看视频的某一段", "追问视频里的内容", _relooks, "2026-12-23"),
    Use("finder", "看", "视频号", "发卡片；只看得到文案和封面", _MSG + "content LIKE '%[分享：视频号%'"),
    Use("file", "看", "文件：PDF、Word、PPT、表格", "叫她看，或问里面的事", "SELECT read_ts ts FROM qq_files WHERE group_id=:g AND status='ok' AND read_ts IS NOT NULL", "2026-12-22", switch="file_read"),
    Use("voice", "看", "语音条", "发语音", _MSG + "content LIKE '%[语音%：%]%' AND content NOT LIKE '%没听清%'", switch="hear_voice"),
    Use("lookup", "查", "顺手查：比分、赛程、天气、算数", "问她", _lookups),
    Use("deep", "查", "认真查：几句结论加一张长图", "“好好查一下”", "SELECT ts FROM qq_deep_reports WHERE group_id=:g", switch="deep_research"),
    Use("news", "查", "刷到的新闻当谈资", "每天上午、傍晚各刷一次", _shared_news, note="只数分享出来的，顺口提到的不算；只发当天的新闻，搜来的多半是昨天以前的，所以很少有"),
    Use("facts", "记", "每个人的事、日子、别碰的事", "平时聊天里记", "SELECT created ts FROM qq_facts WHERE group_id=:g"),
    Use("jargon", "记", "群里的黑话和外号", "平时聊天里记；你也能手动加", "SELECT created ts FROM qq_jargon WHERE group_id=:g AND meaning!=''"),
    Use("recall", "记", "想起以前的聊天", "问老事", "SELECT last_hit ts FROM qq_facts WHERE group_id=:g AND last_hit IS NOT NULL", note="一件事只记得最近一次想起", switch="memory_recall"),
    Use("unsend", "记", "撤回的不再看、不再记", "撤回消息", _MSG + "content='[撤回了一条消息]'", "2026-12-23"),
    Use("mine", "记", "看自己的记录", "/我的记录", _MSG + "(content LIKE '/我的记录%' OR content LIKE '／我的记录%')", switch="member_records_cmd"),
    Use("erase", "记", "删自己的记录", "/删除我的记录 确认", _erases, switch="member_records_cmd"),
    Use("plans", "主动", "约好的事：事前打气、到点提醒、事后问", "群里约了日子", "SELECT fired ts FROM qq_plans WHERE group_id=:g AND source!='tool' AND status='done' AND fired>0", switch="plans"),
    Use("remind", "主动", "设提醒、看提醒、取消提醒", "“提醒我……”", "SELECT created ts FROM qq_plans WHERE group_id=:g AND source='tool'"),
    Use("care", "主动", "想念、天气提醒", "她自己；想念一周最多一次", _care),
    Use("recap", "主动", "刚才聊了啥", "“我错过了什么”", f"SELECT ts FROM qq_trace WHERE group_id=:g AND messages LIKE '%# {RECAP_BRIEF}%'", "2026-12-22", switch="recap"),
    Use("yearly", "主动", "年度回顾长图", "你在小屋点了才发", _yearly, "2026-12-22"),
    Use("control", "管", "叫停、恢复、看状态", "管理员发 /stop、/go、/状态",
        "SELECT ts FROM qq_actions WHERE group_id=:g AND kind='control' AND (text LIKE '叫停 %' OR text='恢复' OR text LIKE '%24 小时发了%')", switch="stop_cmd"),
    Use("home", "你", "小屋 7 页", "电脑浏览器打开", _used("home"), note="一小时最多记一笔", counted="2026-12-23"),
    Use("review", "你", "每日复核，22 点有后备", "17:51 自动跑", "SELECT ts FROM qq_mem_runs WHERE group_id=:g AND undone=0"),
    Use("weekly", "你", "周报", "周六 21:37 自动跑", _used("weekly"), counted="2026-12-23"),
    Use("release", "你", "发版闸门、回滚、备份、恢复演练", "发版时；备份每天一次", _releases, note="只数发版"),
)


def note(db, gid: int, what: str, every: float = 0, now: float | None = None):
    """不留痕迹的功能，用到时记一笔。every：这么多秒里只记一笔。"""
    from aigroup.eval.metrics import log_event
    now = now or time.time()
    if every:
        try:
            if db.conn.execute("SELECT 1 FROM qq_events WHERE kind='use' AND note=? AND ts>? LIMIT 1", (what, now - every)).fetchone():
                return
        except sqlite3.OperationalError:
            pass
    log_event(db, gid, "use", what, now)


def _traces(db, gid: int, f: Use) -> list[float]:
    if callable(f.count):
        return f.count(db, gid)
    try:
        return [float(r[0]) for r in db.conn.execute(f.count, {"g": gid}) if r[0]]
    except sqlite3.OperationalError:                      # 用到才建的表还没有：就是没用过
        return []


def _merged(db, gid: int, tz, now: float) -> dict:
    """库里现在还有的痕迹 + 以前每晚记下的数。{id: {"old": 更早的总数, "to": 并到哪天, "days": {日期: 次数}}}。"""
    today = datetime.fromtimestamp(now, tz)
    d60 = f"{today - timedelta(days=KEEP_DAYS):%Y-%m-%d}"
    saved, out = db.get(f"usage_{gid}") or {}, {}
    for f in FEATURES:
        s = saved.get(f.id) or {}
        old, to, days = int(s.get("old") or 0), str(s.get("to") or ""), dict(s.get("days") or {})
        fresh: dict[str, int] = {}
        for t in _traces(db, gid, f):
            day = f"{datetime.fromtimestamp(t, tz):%Y-%m-%d}"
            fresh[day] = fresh.get(day, 0) + 1
        for day, n in fresh.items():
            if day > to:
                days[day] = max(n, days.get(day, 0))          # 痕迹只会变少（到期清掉、“最近一次”往后挪）：取大的
        last = max([*days, *([s["last"]] if s.get("last") else [])], default="")
        for day in [x for x in days if x <= d60]:
            old, to = old + days.pop(day), max(to, day)
        out[f.id] = {"old": old, "to": to, "days": dict(sorted(days.items())), "last": last}
    return out


def drilled(db, ids: list[str], now: float | None = None) -> None:
    """43.0 功能演练（scripts/feature_drill.py）走通了的：记下是哪天。真群里没人用过、但演练过的，台账里写明。"""
    day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    db.set("feature_drill", {**(db.get("feature_drill") or {}), **{i: day for i in ids}})


def update(db, gid: int, tz=None, now: float | None = None) -> dict:
    """每晚一次：数一遍，记下来。"""
    d = _merged(db, gid, tz, now or time.time())
    db.set(f"usage_{gid}", d)
    return d


def _off(db, gid: int, switch: str) -> bool:
    """这项的总开关在小屋里关着没有（单独给这个群调过的优先）。"""
    from aigroup.chat.settings import DEFAULTS, group_key
    return bool(switch) and not {**DEFAULTS, **(db.get("web_overrides") or {}), **(db.get(group_key(gid)) or {})}.get(switch, True)


def view(db, gid: int, tz=None, now: float | None = None) -> list[dict]:
    """给小屋和周报看：每项 {id, kind, name, how, total, recent, last, state, note, drill}（drill：演练走通是哪天，没有就空）。
    state：在用 / 两周没动静 / 没人用过 / 刚上线（不满两周，还没人用）/ 刚开始记（以前不留痕迹）/ 关着（近两周没用，开关也关着）。"""
    now = now or time.time()
    d = _merged(db, gid, tz, now)
    d14 = f"{datetime.fromtimestamp(now, tz) - timedelta(days=QUIET_DAYS - 1):%Y-%m-%d}"
    out, drill = [], db.get("feature_drill") or {}
    for f in FEATURES:
        x = d[f.id]
        total, recent = x["old"] + sum(x["days"].values()), sum(n for day, n in x["days"].items() if day >= d14)
        state = ("在用" if recent else "关着" if _off(db, gid, f.switch) else "两周没动静" if total else "刚上线" if f.since >= d14 else "刚开始记" if f.counted >= d14 else "没人用过")
        out.append({"id": f.id, "kind": f.kind, "name": f.name, "how": f.how, "total": total, "recent": recent, "last": x["last"],
                    "state": state, "note": f.note, "drill": str(drill.get(f.id) or "")})
    return out


def summary(rows: list[dict]) -> str:
    """一句话：周报和小屋的标题用。"""
    n = Counter(r["state"] for r in rows)
    return f"{len(rows)} 项功能，近两周用过 {n['在用']} 项" + "".join(f"；{k}的 {n[k]} 项" for k in STATES[1:] if n[k])


def text(rows: list[dict]) -> str:
    """周报里贴的那张表。"""
    out = ["| 类 | 功能 | 近两周 | 一共 | 最近一次 | |", "| --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        tail = "" if r["state"] == "在用" else r["state"] + (f"，演练过 {r['drill'][5:]}" if r.get("drill") else "")
        out.append(f"| {r['kind']} | {r['name']} | {r['recent']} | {r['total']} | {r['last'][5:] or '—'} | {tail} |")
    return "\n".join(out)

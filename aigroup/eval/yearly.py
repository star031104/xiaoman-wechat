"""41.0 年度回顾：这个群这一年——用库里现成的东西拼一张长图（和调研报告是同一个画法）。

只数、只抄，不调模型、不编：
  这一年的数字      一共多少条、多少天有人说话、最热闹的一天、最晚的一次、谁说得最多
  她               说了多少句、被叫到多少次、替大家查了多少次、认真查过哪些题目
  群里的词          复核定下来的群里的说法（qq_jargon 里确认是黑话的），按用得多的排
  约好的事          她答应过、到点提醒过的事
  每个月            那个月聊天摘要里的一条（带出处的摘要里现成的话）
小屋里先预览（/api/yearly、/api/yearly/image），你点了“发到群里”才发（/api/yearly/send）；她自己不会发。
群友的称呼会画在图上，所以这张图只发回它自己的群。
"""
from __future__ import annotations

import collections
import json
from datetime import datetime


def _span(year: int, tz) -> tuple[float, float]:
    return datetime(year, 1, 1, tzinfo=tz).timestamp(), datetime(year + 1, 1, 1, tzinfo=tz).timestamp()


def yearly(db, gid: int, year: int, tz, name_of=None, her: str = "她") -> dict:
    """这个群这一年的数。name_of(uid, 库里的名字) → 画在图上的称呼（不给就用库里的名字）。"""
    t0, t1 = _span(year, tz)
    c = db.conn
    rows = c.execute("SELECT ts, user_id, name, role, content, to_her FROM qq_group_messages WHERE group_id=? AND ts>=? AND ts<? ORDER BY id",
                     (gid, t0, t1)).fetchall()
    users = [r for r in rows if r["role"] == "user"]
    hers = [r for r in rows if r["role"] == "assistant"]
    by_day: collections.Counter = collections.Counter()
    by_user: collections.Counter = collections.Counter()
    names: dict[int, str] = {}
    latest = None                                       # 最晚的一次：凌晨 0～5 点里最靠后的那条
    for r in rows:
        d = datetime.fromtimestamp(float(r["ts"]), tz)
        by_day[f"{d:%m-%d}"] += 1
        if r["role"] == "user":
            by_user[int(r["user_id"] or 0)] += 1
            names[int(r["user_id"] or 0)] = str(r["name"] or "")
            if d.hour < 5 and (latest is None or (d.hour, d.minute) > latest[0]):
                latest = ((d.hour, d.minute), f"{d:%m-%d}", int(r["user_id"] or 0))
    nm = (lambda u: (name_of(u, names.get(u, "")) if name_of else names.get(u, "")) or names.get(u, "") or str(u))
    top_day = by_day.most_common(1)[0] if by_day else ("", 0)
    out = {"year": year, "gid": gid, "her": her, "total": len(rows), "by_users": len(users), "by_her": len(hers),
           "days": len(by_day), "top_day": {"day": top_day[0], "n": top_day[1]},
           "latest": ({"time": f"{latest[0][0]:02d}:{latest[0][1]:02d}", "day": latest[1], "who": nm(latest[2])} if latest else None),
           "people": [{"name": nm(u), "n": n} for u, n in by_user.most_common(8)],
           "called": sum(1 for r in users if r["to_her"])}
    # 她替大家查了多少次、认真查过什么
    out["looked_up"] = sum(int(r["v"] or 0) for r in c.execute("SELECT v FROM kv WHERE k LIKE ?", (f"agent_n_{gid}_{year}-%",)).fetchall()
                           if str(r["v"]).isdigit())
    try:
        deep = c.execute("SELECT ts, title, goal FROM qq_deep_reports WHERE group_id=? AND ts>=? AND ts<? ORDER BY id", (gid, t0, t1)).fetchall()
    except Exception:  # noqa: BLE001
        deep = []
    out["deep"] = [{"day": f"{datetime.fromtimestamp(float(r['ts']), tz):%m-%d}", "title": str(r["title"] or r["goal"] or "")[:30]} for r in deep]
    # 群里的词（复核 / 你确认过的）
    try:
        jar = c.execute("SELECT term, meaning, count FROM qq_jargon WHERE group_id=? AND is_jargon=1 AND meaning!='' ORDER BY count DESC LIMIT 8",
                        (gid,)).fetchall()
    except Exception:  # noqa: BLE001
        jar = []
    out["words"] = [{"term": str(r["term"]), "meaning": str(r["meaning"])[:30], "n": int(r["count"] or 0)} for r in jar]
    # 约好的事：她到点提醒过的、答应过的
    try:
        out["reminders"] = int(c.execute("SELECT COUNT(*) n FROM qq_plans WHERE group_id=? AND created>=? AND created<?", (gid, t0, t1)).fetchone()["n"])
    except Exception:  # noqa: BLE001
        out["reminders"] = 0
    try:
        out["promises"] = int(c.execute("SELECT COUNT(*) n FROM qq_promises WHERE group_id=? AND ts>=? AND ts<?", (gid, t0, t1)).fetchone()["n"])
    except Exception:  # noqa: BLE001
        out["promises"] = 0
    # 每个月一条：那个月的摘要里引用原话最多的那条要点
    months: dict[int, tuple[int, str]] = {}
    try:
        eps = c.execute("SELECT b_ts, lines FROM qq_episodes WHERE group_id=? AND b_ts>=? AND b_ts<? ORDER BY id", (gid, t0, t1)).fetchall()
    except Exception:  # noqa: BLE001
        eps = []
    for e in eps:
        m = datetime.fromtimestamp(float(e["b_ts"]), tz).month
        try:
            pts = json.loads(e["lines"] or "[]")
        except ValueError:
            continue
        for p in pts:
            t = str((p or {}).get("t") or "").strip()
            k = len((p or {}).get("ids") or [])
            if t and (m not in months or k > months[m][0]):
                months[m] = (k, t[:60])
    out["months"] = [{"month": m, "line": months[m][1]} for m in sorted(months)]
    per_month: collections.Counter = collections.Counter(datetime.fromtimestamp(float(r["ts"]), tz).month for r in rows)
    out["busiest_month"] = ({"month": per_month.most_common(1)[0][0], "n": per_month.most_common(1)[0][1]} if per_month else None)
    return out


def yearly_report(s: dict) -> dict:
    """年度的数 → 画长图用的那种结构（agent/report_image.render_report 认的）。没有数据的块不画。"""
    her = s.get("her") or "她"
    if not s.get("total"):
        return {"title": f"{s.get('year')} 年这个群", "verdict": "这一年库里没有聊天记录。", "summary": [], "sections": []}
    summary = [f"一共说了 {s['total']} 条话，有 {s['days']} 天群里有人说话"]
    if s["top_day"]["n"]:
        summary.append(f"最热闹的一天是 {s['top_day']['day']}，那天说了 {s['top_day']['n']} 条")
    if s.get("busiest_month"):
        summary.append(f"聊得最多的是 {s['busiest_month']['month']} 月（{s['busiest_month']['n']} 条）")
    if s.get("latest"):
        summary.append(f"最晚的一次是 {s['latest']['day']} 凌晨 {s['latest']['time']}，{s['latest']['who']} 还没睡")
    sections = []
    if s.get("people"):
        sections.append({"h": "谁说得最多", "points": [{"text": f"{p['name']}：{p['n']} 条", "cite": []} for p in s["people"]]})
    hp = [f"{her}说了 {s['by_her']} 句，被叫到 {s['called']} 次"]
    if s.get("looked_up"):
        hp.append(f"替大家查了 {s['looked_up']} 次资料")
    if s.get("reminders") or s.get("promises"):
        hp.append(f"到点提醒 {s.get('reminders', 0)} 次，答应过再回来说的事 {s.get('promises', 0)} 件")
    sections.append({"h": f"{her}这一年", "points": [{"text": x, "cite": []} for x in hp]})
    if s.get("deep"):
        sections.append({"h": "认真查过的题目", "points": [{"text": f"{d['day']}　{d['title']}", "cite": []} for d in s["deep"][-10:]]})
    if s.get("words"):
        sections.append({"h": "群里的词", "points": [{"text": f"{w['term']}：{w['meaning']}", "cite": []} for w in s["words"]]})
    if s.get("months"):
        sections.append({"h": "每个月聊过的一件事", "points": [{"text": f"{m['month']} 月　{m['line']}", "cite": []} for m in s["months"]]})
    return {"title": f"{s['year']} 年这个群", "verdict": "", "summary": summary, "sections": sections, "disagree": [], "unknowns": [],
            "sources": []}

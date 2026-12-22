"""41.0 记忆复核的后备（陪跑）。

每天 18 点的复核是 Claude 做的（质量高，但要你的电脑开着、额度没用完）。它哪天没跑，到晚上 22 点服务器上用 DeepSeek
开思考照同一份口径提一遍——**只存不写**：
  1. 导出还没复核的那段聊天和现有记的事（和给 Claude 的是同一份，memory/review.export）；
  2. 让模型只提“记的事”这一块：add / keep / drop（打分、画像、群笔记不碰——打分换了人，口径就对不上了）；
  3. 提出来的操作单用校验器空跑一遍（review.Applier(dry=True)：原话对不对得上、why 合不合规），
     连同“哪几条过得了校验”存进 qq_mem_standby；
  4. 第二天 Claude 复核时先看一眼（python scripts/mem_review.py standby），觉得对的自己照着做。
它不看，这些东西也不会进记忆；Claude 补上那天的复核以后，这份后备就标成“已经有正式的了”。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime

from aigroup.memory import review as R

log = logging.getLogger("aigroup.standby")
HOUR = 22                    # 几点以后正式的复核还没跑，才轮到后备
EFFORT = "high"              # 后备用 DeepSeek 的哪一档思考

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_mem_standby (      -- 41.0 记忆复核的后备：DeepSeek 提的操作单，只存不写
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL, day TEXT NOT NULL, ts REAL,
    from_id INTEGER, to_id INTEGER, messages INTEGER DEFAULT 0,
    sheet TEXT DEFAULT '',           -- 提出来的操作单（JSON）
    n_ok INTEGER DEFAULT 0, n_bad INTEGER DEFAULT 0,
    rejected TEXT DEFAULT '',        -- 校验没过的（JSON）
    model TEXT DEFAULT '', usd REAL DEFAULT 0,
    seen REAL                        -- Claude 看过的时间（mem_review.py standby --seen）
);
"""
MIN_MSGS = 20                 # 没复核的消息不到这么多：不值得跑
MAX_TEXT = 26000              # 给模型的聊天记录最多这么多字（多了截前面的，留新的）
PROMPT = """你在替一个微信朋友群里的 AI 群友「{her}」整理记忆。下面是还没整理的一段聊天记录，和现在已经记着的事。
只做一件事：提出“记的事”要怎么改——新记哪些（add）、哪些记着的该删（drop）。拿不准就不提，宁缺毋滥。

# 记什么、不记什么
记：身份和长期状态（在读什么、在哪实习、住哪个城市）；有日子的事（考试、面试、出发、生日）；稳定的喜好、讨厌、习惯、立场；
    做成的事和经历；人和人的关系；她自己（about: -1）说过的、以后要前后一致的事。
不记：当下的动作和情绪（“好困”“在地铁上”）；闲聊里的一句评论；对新闻、比赛的一次性点评；转述网上的消息；
      玩笑、互损、反话、假设；她查资料查到的一次性结论；隐私（身份证、住址门牌、病情细节、感情纠纷的细节）。

# 格式（只输出 JSON）
{{"facts": [
  {{"op": "add", "about": 群友的编号（聊天记录里名字后面括号里的数字；她自己是 -1；群里的事是 0）, "text": "一句话，写清是谁、什么事",
    "kind": "fact / event / plan / experience / opinion", "source": "self（本人说自己）/ other（别人说他）/ guess（推出来的）/ said（她自己说的）",
    "msg": 那条消息的编号, "quote": "从那条消息里逐字抄的一小段", "importance": 1~3,
    "until": "只在一段时间成立的写到哪天 YYYY-MM-DD，没有就不写", "when": "这件事是哪天 YYYY-MM-DD，没有就不写"}},
  {{"op": "drop", "id": 已经记着的那条的编号, "why": "玩笑 / 琐碎 / 记错 / 重复 / 过期 / 被取代 之一"}}
]}}
quote 必须能在 msg 那条消息里逐字找到，对不上的会被直接丢掉。已经记着的事别再 add 一遍。没有要改的就输出 {{"facts": []}}。

{text}"""


def ensure(db) -> None:
    db.conn.executescript(SCHEMA)
    db.conn.commit()


def reviewed_today(db, gid: int, now: float, tz) -> bool:
    """今天（0 点以后）正式的复核跑过没有。"""
    last = db.get(f"mem_review_last_{gid}") or {}
    day0 = datetime.fromtimestamp(now, tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return float(last.get("ts") or 0) >= day0


def due(db, gid: int, now: float, tz, hour: int = 22) -> bool:
    """现在该不该跑后备：过了 hour 点、今天正式的复核没跑、今天也还没跑过后备、没复核的消息够多。"""
    d = datetime.fromtimestamp(now, tz)
    if d.hour < hour or reviewed_today(db, gid, now, tz):
        return False
    ensure(db)
    if db.conn.execute("SELECT 1 FROM qq_mem_standby WHERE group_id=? AND day=?", (gid, f"{d:%Y-%m-%d}")).fetchone():
        return False
    mark = int(db.get(R.MARK.format(gid)) or 0)
    n = db.conn.execute("SELECT COUNT(*) c FROM qq_group_messages WHERE group_id=? AND id>?", (gid, mark)).fetchone()["c"]
    return int(n) >= MIN_MSGS


async def run(db, memory, llm, gid: int, tz, *, self_id: int | None = None, her: str = "她", effort: str = "high",
              now: float | None = None) -> dict:
    """跑一遍后备：导出 → 模型提操作单 → 校验器空跑 → 存起来。不写记忆。返回 {"id", "ok", "bad", "messages"}。"""
    from aigroup.llm.client import parse_json
    ensure(db)
    now = now or time.time()
    data = R.export(db, gid, tz, max_msgs=600, ctx=10, self_id=self_id, her=her)
    text = R.render_text(data)
    if len(text) > MAX_TEXT:
        text = text[:3000] + "\n……（中间太长，略过一段）……\n" + text[-(MAX_TEXT - 3000):]
    before = float(llm.stats().get("usd", 0) or 0)
    out = await llm.chat([{"role": "user", "content": PROMPT.format(her=her, text=text)}], role="memory", use="review_standby",
                         effort=effort, json_mode=True, max_tokens=4000, temperature=0.2, background=True)
    d = parse_json(out, {}) or {}
    facts = [f for f in (d.get("facts") if isinstance(d, dict) else None) or [] if isinstance(f, dict)
             and str(f.get("op") or "") in ("add", "drop")][:40]
    sheet = {"gid": gid, "from_id": data.get("from_id"), "to_id": data.get("to_id"), "facts": facts,
             "note": "后备（DeepSeek 提的，没写进记忆）"}
    res = R.Applier(db, memory, gid, tz, self_id=self_id, dry=True, note="standby").run(sheet)
    chain = (getattr(llm, "routes", {}) or {}).get("memory") or (getattr(llm, "routes", {}) or {}).get("chat") or []
    model = getattr((getattr(llm, "profiles", {}) or {}).get(chain[0]), "model", "") if chain else ""
    cur = db.conn.execute(
        "INSERT INTO qq_mem_standby(group_id, day, ts, from_id, to_id, messages, sheet, n_ok, n_bad, rejected, model, usd) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (gid, f"{datetime.fromtimestamp(now, tz):%Y-%m-%d}", now, data.get("from_id"), data.get("to_id"), len(data.get("messages") or []),
         json.dumps(sheet, ensure_ascii=False), res["ok"], res["bad"], json.dumps(res["rejected"], ensure_ascii=False)[:8000],
         f"{model}（思考 {effort}）", round(float(llm.stats().get("usd", 0) or 0) - before, 5)))
    db.conn.commit()
    log.info("群 %s：今天正式的记忆复核没跑，后备提了 %d 条（校验过得了 %d 条），只存不写", gid, len(facts), res["ok"])
    return {"id": int(cur.lastrowid), "ok": res["ok"], "bad": res["bad"], "messages": len(data.get("messages") or [])}


def pending(db, gid: int, days: int = 7) -> list[dict]:
    """还没被看过的后备（最近 days 天），旧的在前。每条带上过得了校验的那些操作。"""
    ensure(db)
    out = []
    for r in db.conn.execute("SELECT * FROM qq_mem_standby WHERE group_id=? AND seen IS NULL AND ts>? ORDER BY id",
                             (gid, time.time() - days * 86400)).fetchall():
        try:
            sheet = json.loads(r["sheet"] or "{}")
            bad = json.loads(r["rejected"] or "[]")
        except ValueError:
            sheet, bad = {}, []
        bad_ops = [json.dumps(x.get("op"), ensure_ascii=False, sort_keys=True) for x in bad]
        good = [f for f in sheet.get("facts") or [] if json.dumps(f, ensure_ascii=False, sort_keys=True) not in bad_ops]
        out.append({"id": r["id"], "day": r["day"], "from_id": r["from_id"], "to_id": r["to_id"], "messages": r["messages"],
                    "model": r["model"], "ok": r["n_ok"], "bad": r["n_bad"], "facts": good,
                    "rejected": [{"op": x.get("op"), "why": x.get("why")} for x in bad][:10]})
    return out


def mark_seen(db, gid: int, upto_id: int | None = None) -> int:
    ensure(db)
    cur = db.conn.execute("UPDATE qq_mem_standby SET seen=? WHERE group_id=? AND seen IS NULL" + (" AND id<=?" if upto_id else ""),
                          (time.time(), gid) + ((int(upto_id),) if upto_id else ()))
    db.conn.commit()
    return int(cur.rowcount)

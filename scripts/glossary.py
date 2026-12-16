"""40.0 领域词表：一个圈子里的外号、简称、行话（选手的外号、战队的简称、游戏里的说法……），存进“群里的词”，聊到时她看得懂。

词表就是 qq_jargon 里确认过的词（status = ok）。每天傍晚的复核也会往里加；这个脚本是手动看、加、删，和按话题批量生成候选。

用法（在服务器上；改的是线上库，改之前先看一眼 list）：
    python scripts/glossary.py --home home/wechat list
    python scripts/glossary.py --home home/wechat add 某个外号 "指某某选手，某队的打野"
    python scripts/glossary.py --home home/wechat rm 某个外号
    python scripts/glossary.py --home home/wechat build "某个游戏 职业圈 选手和战队的外号、简称"          # 真去查，只打印候选
    python scripts/glossary.py --home home/wechat build "……" --save                                  # 看过没问题再存
build 用的是“认真查”那条道（几分钟，几十次搜索），生成的对照可能有错：先不带 --save 跑一遍，自己过一眼再存。
群友的名字、外号不会收（提示词里本来就不把名字当行话解释）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

EXTRACT = """下面是一份调研报告里的要点，题目是「{topic}」。从里面抽出“外号 / 简称 / 行话 → 指的是谁、什么意思”的对照。
只抽报告里明确写了对应关系的；拿不准的不要；一个词一条。
只输出 JSON：{{"terms": [{{"term": "外号或简称（1~12 个字）", "meaning": "指谁 / 什么意思（30 字以内）"}}]}}

{points}"""


def db_of(home: Path, write: bool = False):
    p = home / "data" / "group.db"
    c = sqlite3.connect(p if write else f"file:{p}?mode=ro", uri=not write, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def gid_of(c, gid: int | None) -> int:
    if gid:
        return gid
    r = c.execute("SELECT group_id, COUNT(*) n FROM qq_group_messages GROUP BY group_id ORDER BY n DESC LIMIT 1").fetchone()
    return int(r["group_id"]) if r else 0


def put(c, gid: int, term: str, meaning: str, src: str = "glossary"):
    now = time.time()
    cols = {r[1] for r in c.execute("PRAGMA table_info(qq_jargon)")}
    if "src" not in cols:
        c.execute("ALTER TABLE qq_jargon ADD COLUMN src TEXT NOT NULL DEFAULT ''")
    old = c.execute("SELECT id FROM qq_jargon WHERE group_id=? AND term=?", (gid, term)).fetchone()
    if old:
        c.execute("UPDATE qq_jargon SET meaning=?, src=?, is_jargon=1, status='ok', updated=? WHERE id=?", (meaning, src, now, old["id"]))
    else:
        c.execute("INSERT INTO qq_jargon(group_id, term, count, meaning, examples, is_jargon, status, src, created, updated) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?)", (gid, term, 1, meaning, "[]", 1, "ok", src, now, now))


async def build(home: Path, topic: str) -> list[dict]:
    """真去查一遍这个话题的外号对照（走认真查），再从报告里抽成对照表。只返回候选，不写库。"""
    os.environ["AIGROUP_HOME"] = str(home)
    from aigroup.agent.deep import DeepBudget
    from aigroup.brain import GroupBrain
    from aigroup.chat.group import GroupChat
    from aigroup.chat.plan import lenient_json
    from aigroup.core.config import load_config
    from aigroup.wechat.bot import WeChatBot
    cfg = load_config(home / "config.yaml")
    brain = GroupBrain(cfg)
    q = cfg.get("wechat") or {}
    ob = WeChatBot(dict(q), Path(cfg.root))

    async def nope(*a, **k):                               # 这个脚本不发任何消息
        return None
    ob.send_group, ob.call = nope, nope
    gc = GroupChat(cfg, brain, ob, 0, [ob.gid(g) for g in ob.groups], [])
    gid = sorted(gc.groups)[0]
    t0 = time.time()
    g = gc.gk(gid)
    budget = DeepBudget(searches=int(g.get("deep_searches", 60)), pages=int(g.get("deep_pages", 24)), deadline=t0 + 8 * 60)
    goal = f"{topic}：圈子里常用的外号、简称、行话，各指的是谁 / 什么意思（要有出处）"
    s = await gc._deep_work(gid, goal, "", goal, budget, t0)
    rep = (s or {}).get("report") or {}
    points = [p["text"] for sec in rep.get("sections") or [] for p in sec.get("points") or []] + list(rep.get("summary") or [])
    if not points:
        return []
    raw = await brain.llm.chat([{"role": "user", "content": EXTRACT.format(topic=topic, points="\n".join(f"- {x}" for x in points))}],
                               role="helper", temperature=0.0, max_tokens=1500, json_mode=True)
    d = lenient_json(raw or "") or {}
    out = []
    for t in d.get("terms") or []:
        term, meaning = str(t.get("term") or "").strip(), str(t.get("meaning") or "").strip()
        if 1 <= len(term) <= 12 and 2 <= len(meaning) <= 60 and not gc.learner._is_name(term):
            out.append({"term": term, "meaning": meaning})
    for task in list(getattr(gc, "_bg", []) or []):
        task.cancel()
    brain.db.conn.close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--gid", type=int, default=0)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("add")
    p.add_argument("term")
    p.add_argument("meaning")
    p = sub.add_parser("rm")
    p.add_argument("term")
    p = sub.add_parser("build")
    p.add_argument("topic")
    p.add_argument("--save", action="store_true")
    a = ap.parse_args()
    home = (ROOT / a.home) if not Path(a.home).is_absolute() else Path(a.home)
    if a.cmd == "list":
        c = db_of(home)
        gid = gid_of(c, a.gid)
        rows = c.execute("SELECT term, meaning, count FROM qq_jargon WHERE group_id=? AND status='ok' AND meaning!='' ORDER BY updated DESC",
                         (gid,)).fetchall()
        for r in rows:
            print(f"{r['term']}\t{r['meaning']}\t（群里出现 {r['count']} 次）")
        print(f"共 {len(rows)} 个")
        return 0
    if a.cmd in ("add", "rm"):
        c = db_of(home, write=True)
        gid = gid_of(c, a.gid)
        if a.cmd == "add":
            if not (1 <= len(a.term) <= 16 and 2 <= len(a.meaning) <= 60):
                print("词 1~16 个字，意思 2~60 个字")
                return 2
            put(c, gid, a.term, a.meaning)
            print(f"记下了：{a.term} → {a.meaning}")
        else:
            n = c.execute("UPDATE qq_jargon SET status='no', updated=? WHERE group_id=? AND term=?", (time.time(), gid, a.term)).rowcount
            print("删了" if n else "没有这个词")
        c.commit()
        return 0
    terms = asyncio.run(build(home, a.topic))
    print(json.dumps(terms, ensure_ascii=False, indent=1))
    if a.save and terms:
        c = db_of(home, write=True)
        gid = gid_of(c, a.gid)
        for t in terms:
            put(c, gid, t["term"], t["meaning"])
        c.commit()
        print(f"存了 {len(terms)} 个")
    elif terms:
        print("（只是候选，没存。看过没问题再加 --save）")
    return 0


if __name__ == "__main__":
    sys.exit(main())

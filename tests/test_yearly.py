"""41.0 年度回顾（eval/yearly.py）：数是照库里的记录数出来的；小屋里看、你点了才发。"""
import asyncio
import json
from datetime import datetime

from aigroup.eval.yearly import yearly, yearly_report

from conftest import FRIEND, FRIEND2, GROUP, _gc


def _fill(gc, tz):
    def at(mo, d, h, mi=0):
        return datetime(2026, mo, d, h, mi, tzinfo=tz).timestamp()
    ids = []
    for i in range(5):
        ids.append(gc._record(GROUP, FRIEND, "老张", f"三月的第 {i} 句", 100 + i, ts=at(3, 8, 20, i)))
    gc._record(GROUP, FRIEND2, "小王", "@你 帮我查个东西", 200, ts=at(3, 8, 21), to_her=True)
    gc._record(GROUP, 10001, "小满", "查到了", 201, role="assistant", ts=at(3, 8, 21, 1))
    gc._record(GROUP, FRIEND2, "小王", "还没睡", 300, ts=at(7, 2, 3, 40))
    gc._record(GROUP, FRIEND, "老张", "去年的话", 1, ts=datetime(2025, 12, 31, 23, tzinfo=tz).timestamp())
    gc.db.set(f"agent_n_{GROUP}_2026-03-08", 4)
    gc.db.set(f"agent_n_{GROUP}_2026-07-02", 2)
    gc.db.set(f"agent_n_{GROUP}_2025-12-31", 9)
    gc.db.conn.execute("INSERT INTO qq_episodes(group_id, a_id, b_id, a_ts, b_ts, speakers, lines, created) VALUES (?,?,?,?,?,?,?,?)",
                       (GROUP, ids[0], ids[-1], at(3, 8, 20), at(3, 8, 20, 4), "", json.dumps(
                           [{"t": "老张说三月要搬家", "ids": [ids[0], ids[1]]}, {"t": "一句带过的", "ids": [ids[2]]}], ensure_ascii=False), 0))
    gc.db.conn.commit()


def test_yearly_counts_only_that_year(cfg, brain):
    gc, _ = _gc(cfg, brain)
    tz = gc.cfg.tz
    _fill(gc, tz)
    s = yearly(gc.db, GROUP, 2026, tz, lambda uid, raw: {FRIEND: "张总"}.get(uid, raw), "小满")
    assert (s["total"], s["by_users"], s["by_her"], s["days"], s["called"]) == (8, 7, 1, 2, 1)
    assert s["top_day"] == {"day": "03-08", "n": 7} and s["busiest_month"] == {"month": 3, "n": 7}
    assert s["latest"] == {"time": "03:40", "day": "07-02", "who": "小王"}
    assert s["people"][0] == {"name": "张总", "n": 5} and s["looked_up"] == 6
    assert s["months"] == [{"month": 3, "line": "老张说三月要搬家"}]
    rep = yearly_report(s)
    assert rep["title"] == "2026 年这个群" and "一共说了 8 条话，有 2 天群里有人说话" in rep["summary"]
    heads = [x["h"] for x in rep["sections"]]
    assert heads == ["谁说得最多", "小满这一年", "每个月聊过的一件事"]             # 没有数据的块（认真查、群里的词）不画
    assert "替大家查了 6 次资料" in [p["text"] for p in rep["sections"][1]["points"]]
    empty = yearly_report(yearly(gc.db, GROUP, 2024, tz))
    assert empty["sections"] == [] and "没有聊天记录" in empty["verdict"]


def test_yearly_image_and_send_only_once(cfg, brain):
    from aigroup.agent.report_image import _fonts
    from aigroup.web.server import GroupHome as WebServer
    gc, ob = _gc(cfg, brain)
    _fill(gc, gc.cfg.tz)
    ws = WebServer.__new__(WebServer)
    ws.gc, ws.db, ws.cfg, ws.brain = gc, gc.db, gc.cfg, brain
    d = ws._yearly(GROUP, 2026, ws._yearly_names(GROUP))
    assert d["stats"]["total"] == 8 and d["report"]["summary"]
    if not _fonts(""):
        return                                                           # 这台机器没有中文字体：画不出图，下面的不测
    png = ws._yearly_png(GROUP, 2026, ws._yearly_names(GROUP))
    assert png and png[:4] == b"\x89PNG"

    class Req:
        def __init__(self, body):
            self._b, self.query = body, {}

        async def json(self):
            return self._b
    r = asyncio.run(ws.yearly_send(Req({"gid": GROUP, "year": 2026})))
    assert json.loads(r.text)["ok"] is True and len(ob.sent) == 2        # 一句话 + 一张图
    r = asyncio.run(ws.yearly_send(Req({"gid": GROUP, "year": 2026})))
    assert json.loads(r.text)["ok"] is False and len(ob.sent) == 2       # 发过了：不再发
    r = asyncio.run(ws.yearly_send(Req({"gid": GROUP, "year": 2026, "again": True})))
    assert json.loads(r.text)["ok"] is True and len(ob.sent) == 4

"""41.0 记忆复核的后备（memory/standby.py）：正式的复核没跑才跑；只存不写；校验过得了的列给 Claude 看。"""
import asyncio
import json
import time
from datetime import datetime

from aigroup.memory import review as R
from aigroup.memory import standby

from conftest import FRIEND, FRIEND2, GROUP, _gc


class _LLM:
    routes = {"memory": ["ds"]}
    profiles = {"ds": type("P", (), {"model": "deepseek-flash"})()}

    def __init__(self, reply):
        self.reply, self.calls, self._usd = reply, [], 0.0

    def stats(self):
        return {"usd": self._usd}

    async def chat(self, messages, **kw):
        self.calls.append((messages[-1]["content"], kw))
        self._usd += 0.002
        return self.reply


def _fill(gc, n=24):
    ids = [gc._record(GROUP, FRIEND, "小王", "我下个月21号考研，408 真的难")]
    for i in range(n):
        ids.append(gc._record(GROUP, FRIEND2, "老李", f"闲聊第 {i} 句"))
    return ids


def test_due_only_when_review_missing_and_late(cfg, brain):
    gc, _ = _gc(cfg, brain)
    tz = gc.cfg.tz
    _fill(gc)
    day = datetime.now(tz).replace(hour=22, minute=30, second=0, microsecond=0)
    assert standby.due(gc.db, GROUP, day.timestamp(), tz)
    assert not standby.due(gc.db, GROUP, day.replace(hour=20).timestamp(), tz)                  # 还没到 22 点
    gc.db.set(f"mem_review_last_{GROUP}", {"ts": day.replace(hour=18, minute=10).timestamp()})  # 今天 18 点正式的跑过了
    assert not standby.due(gc.db, GROUP, day.timestamp(), tz)
    gc.db.set(f"mem_review_last_{GROUP}", {"ts": day.timestamp() - 86400})                      # 昨天跑的：今天没跑
    assert standby.due(gc.db, GROUP, day.timestamp(), tz)
    gc.db.set(R.MARK.format(GROUP), 10 ** 9)                                                    # 没有没复核的消息
    assert not standby.due(gc.db, GROUP, day.timestamp(), tz)


def test_run_stores_and_writes_nothing(cfg, brain):
    gc, _ = _gc(cfg, brain)
    tz = gc.cfg.tz
    ids = _fill(gc)
    facts0 = gc.db.conn.execute("SELECT COUNT(*) c FROM qq_facts").fetchone()["c"]
    llm = _LLM(json.dumps({"facts": [
        {"op": "add", "about": FRIEND, "text": "小王 12 月 21 号考研", "kind": "event", "source": "self", "msg": ids[0],
         "quote": "下个月21号考研", "importance": 3},
        {"op": "add", "about": FRIEND, "text": "小王是清华的", "kind": "fact", "source": "self", "msg": ids[0], "quote": "我是清华的"},
        {"op": "score", "msg": 1, "score": 5}]}, ensure_ascii=False))
    res = asyncio.run(standby.run(gc.db, gc.memory, llm, GROUP, tz, her="小满"))
    assert res["ok"] == 1 and res["bad"] == 1                                # 原话对不上的那条被校验拦了；打分那条根本不收
    prompt, kw = llm.calls[0]
    assert "下个月21号考研" in prompt and "只输出 JSON" in prompt
    assert kw["effort"] == "high" and kw["use"] == "review_standby" and kw["role"] == "memory" and kw["background"] is True
    assert gc.db.conn.execute("SELECT COUNT(*) c FROM qq_facts").fetchone()["c"] == facts0       # 记忆一条没动
    assert gc.db.conn.execute("SELECT COUNT(*) c FROM qq_mem_runs").fetchone()["c"] == 0         # 没有留下“复核跑过”的记录
    assert not gc.db.get(f"mem_review_last_{GROUP}") and not gc.db.get(R.MARK.format(GROUP))     # 复核到哪了也没动
    day = datetime.now(tz).replace(hour=22, minute=30)
    assert not standby.due(gc.db, GROUP, day.timestamp(), tz)                                    # 今天跑过后备了：不再跑
    p = standby.pending(gc.db, GROUP)
    assert len(p) == 1 and p[0]["ok"] == 1 and [f["text"] for f in p[0]["facts"]] == ["小王 12 月 21 号考研"]
    assert p[0]["rejected"][0]["op"]["text"] == "小王是清华的" and "思考 high" in p[0]["model"]
    assert standby.mark_seen(gc.db, GROUP, p[0]["id"]) == 1 and standby.pending(gc.db, GROUP) == []


def test_ops_tick_runs_standby_in_background(cfg, brain, monkeypatch):
    gc, _ = _gc(cfg, brain, review_standby=True)
    _fill(gc)
    ran = []

    async def fake_run(db, memory, llm, gid, tz, **kw):
        ran.append((gid, kw.get("effort")))
        return {}
    monkeypatch.setattr(standby, "run", fake_run)
    monkeypatch.setattr(standby, "due", lambda *a, **k: True)

    async def go():
        gc._standby_tick(GROUP, object(), time.time())
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert ran == [(GROUP, "high")] and gc._standby_busy is False
    gc2, _ = _gc(cfg, brain, review_standby=False)
    ran.clear()
    asyncio.run(asyncio.sleep(0, gc2._standby_tick(GROUP, object(), time.time())))
    assert ran == []


def test_ops_tick_calls_standby_for_each_group(cfg, brain, monkeypatch):
    gc, _ = _gc(cfg, brain)
    seen = []
    monkeypatch.setattr(gc, "_standby_tick", lambda gid, llm, now: seen.append(gid))
    asyncio.run(gc.ops_tick(time.time()))
    assert seen == sorted(gc.groups)

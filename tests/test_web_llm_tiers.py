"""41.0 小屋“大模型”页：各用途的思考档能看能改；换版报警、对比结果、只有哪几家可以花钱都带出来。"""
import asyncio
import json
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from aigroup.llm.client import LLM
from aigroup.web.server import GroupHome

from conftest import _gc

DS = {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-1"}


def test_thinking_tiers_view_and_change(cfg, brain):
    gc, ob = _gc(cfg, brain)
    cfg["llm"] = {"profiles": {"ds": dict(DS), "sf": {"base_url": "https://api.siliconflow.cn/v1", "model": "x", "api_key": "k",
                                                      "price": [0.1, 0.1, 0.4]}},
                  "routes": {"chat": ["ds", "sf"], "judge": ["ds"]}, "paid_ok": ["deepseek"], "thinking": {"critic": "high"}}
    llm = LLM(cfg)
    llm.db = brain.db
    brain.llm = llm
    brain.db.set("llm_drift", {"checked": "2026-12-22", "msg": ""})
    d = Path(cfg.root) / "data" / "tier_compare"
    d.mkdir(parents=True, exist_ok=True)
    (d / "20261222-1400-judge.json").write_text(json.dumps({
        "ts": 1797915000, "use": "judge", "ver": "41.0.0", "tag": "", "scale": "topic",
        "efforts": {"off": [{"hit": 65, "total": 107}, {"hit": 67, "total": 107}], "low": [{"hit": 70, "total": 107}, {"hit": 72, "total": 107}]},
        "verdicts": {"low": {"on": True, "why": "每一遍都更高（67 → 70），每次慢 0.9 秒"}}}), encoding="utf-8")

    async def go():
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            h = await (await c.get("/api/llm/health")).json()
            assert h["thinking"] == {"critic": "high"} and h["paid_ok"] == ["deepseek"] and h["paid_off"] == ["sf"]
            assert h["drift"]["checked"] == "2026-12-22"
            assert h["tiers"][0]["use"] == "judge" and h["tiers"][0]["efforts"]["low"] == ["70/107", "72/107"]
            assert h["tiers"][0]["verdicts"]["low"]["on"] is True and h["tiers"][0]["scale"] == "topic"      # 43.1 用哪把尺子量的
            r = await (await c.post("/api/llm/thinking", json={"use": "room", "effort": "low"})).json()
            assert r["ok"] and r["effort"] == "low" and llm.effort_for("judge", "room") == "low"
            assert brain.db.get("llm_thinking")["room"] == "low"
            r = await (await c.post("/api/llm/thinking", json={"use": "room", "effort": "超级"})).json()
            assert r["ok"] is False
            r = await (await c.post("/api/llm/thinking", json={"use": "../etc", "effort": "low"})).json()
            assert r["ok"] is False and "不认识" in r["error"]
            r = await (await c.post("/api/llm/thinking", json={"use": "room", "effort": "off"})).json()
            assert r["ok"] and llm.effort_for("judge", "room") == "off"
    asyncio.run(go())


def test_runway_days(cfg, brain):
    """余额照最近几天的花法还能用几天：只算花过钱的整天，不含今天。"""
    from datetime import datetime, timedelta

    from aigroup.web.server import GroupHome
    gc, ob = _gc(cfg, brain)
    h = GroupHome(cfg, brain, ob, gc)
    assert h._runway() == {"avg_cny": None, "days": None, "n": 0}
    today = datetime.now(cfg.tz).date()
    rate = float(getattr(getattr(brain.llm, "budget", None), "rate", 7.2) or 7.2)
    for i, usd in ((0, 9.0), (1, 0.5), (2, 0.0), (3, 1.5)):                 # 今天的不算；没花钱的那天不算
        brain.db.set(f"llm_stats_{today - timedelta(days=i):%Y-%m-%d}", {"usd": usd})
    brain.db.set("llm_balance", {"cny": 55.14, "ts": 1, "ok": True})
    r = h._runway()
    assert r["n"] == 2 and r["avg_cny"] == round(1.0 * rate, 2) and r["days"] == int(55.14 / (1.0 * rate))

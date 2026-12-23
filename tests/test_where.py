"""4.4 群友在哪、那边天气（假的坐标和天气接口）。"""
import asyncio
import time

from conftest import FRIEND, GROUP, _gc, _msg, _run


def _fake_get(code_tomorrow=65):
    async def get(self, url, params):
        if "geocoding" in url:
            n = params["name"]
            if n == "珠海":
                return {"results": [{"latitude": 35.8, "longitude": 119.9, "feature_code": "PPL", "admin1": "山东"}]}
            if n == "珠海市":
                return {"results": [{"latitude": 22.27, "longitude": 113.57, "feature_code": "PPLA2", "population": 2207090,
                                     "admin1": "广东"}]}
            return {"results": []}
        return {"current": {"temperature_2m": 26, "weather_code": 2},
                "daily": {"weather_code": [2, code_tomorrow], "temperature_2m_max": [28, 25], "temperature_2m_min": [22, 21],
                          "precipitation_probability_max": [10, 90], "wind_speed_10m_max": [10, 20]}}
    return get


def test_geocode_picks_the_city(cfg, brain, monkeypatch):
    from aigroup.net.where import Where
    monkeypatch.setattr(Where, "_get", _fake_get())
    gc, ob = _gc(cfg, brain)
    g = asyncio.run(gc.where.geocode("珠海"))
    assert g["admin"] == "广东" and round(g["lat"]) == 22                    # 不是山东那个同名的村
    assert asyncio.run(gc.where.geocode("公司")) is None


def test_said_where_weather_note_and_care(cfg, brain, monkeypatch):
    from aigroup.net.where import Where
    monkeypatch.setattr(Where, "_get", _fake_get())
    gc, ob = _gc(cfg, brain, reply="珠海明天大雨，记得带伞", weather_bg=False)   # 29.0 后台查的另测（test_closed_topics）
    _run(gc, _msg(FRIEND, "小王", "我在珠海出差，酒店好贵", 1))
    p = gc.where.get(FRIEND)
    assert p and p["city"] == "珠海" and p["kind"] == "trip" and p["why"] == "出差"
    msgs = asyncio.run(gc.build_messages(GROUP, False, False, "小王", focus=[FRIEND]))
    assert "这几天在珠海出差" in msgs[1]["content"] and "明天大雨" in msgs[1]["content"]   # 24.0 天气每小时变：放 user
    monkeypatch.setattr(brain, "now", lambda: brain.__class__.now(brain).replace(hour=20))
    st = gc._st(GROUP)
    assert asyncio.run(gc.weather_tick(GROUP, st)) is True
    assert "那边明天大雨" in brain.llm.group_calls[-1][-1]["content"]
    gc.db.set(f"qq_wxcheck_{GROUP}", 0)
    assert asyncio.run(gc.weather_tick(GROUP, st)) is False                  # 一天一次
    assert gc.where_list()[0]["city"] == "珠海"


def test_where_from_digest_and_base(cfg, brain, monkeypatch):
    from aigroup.net.where import Where
    monkeypatch.setattr(Where, "_get", _fake_get(code_tomorrow=2))
    gc, ob = _gc(cfg, brain)
    _run(gc, _msg(FRIEND, "小王", "hi", 1))

    async def go():
        gc.digest_extra_apply(GROUP, [f"在|{FRIEND}|珠海|-|住"], [FRIEND])
        for _ in range(20):
            await asyncio.sleep(0.01)
    asyncio.run(go())
    p = gc.where.get(FRIEND)
    assert p and p["kind"] == "base" and p["until"] == 0
    asyncio.run(gc.where.set(FRIEND, "珠海", "旅游", time.time() - 10))       # 过期的旅行不算
    assert gc.where.get(FRIEND)["kind"] == "base"
    gc.where.delete(FRIEND)
    assert gc.where.get(FRIEND) is None


WX = {"current": {"temperature_2m": 26, "weather_code": 2},
      "daily": {"weather_code": [2, 65], "temperature_2m_max": [28, 25], "temperature_2m_min": [22, 21],
                "precipitation_probability_max": [10, 90], "wind_speed_10m_max": [10, 20]}}


def _where(monkeypatch, script):
    """script：每次请求依次返回的东西（异常就抛）。"""
    from aigroup.net.where import Where
    calls = []

    async def once(self, url, params):
        calls.append(url)
        r = script[min(len(calls), len(script)) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(Where, "_get_once", once)
    monkeypatch.setattr(Where, "RETRY_WAIT", 0)

    class W(Where):
        def __init__(self):
            self._geo, self._wx = {}, {}
    return W(), calls


def test_weather_retries_once(monkeypatch):
    """41.0 第一次超时，隔一会儿再试一次就查到了。"""
    w, calls = _where(monkeypatch, [TimeoutError("timed out"), WX])
    wx = asyncio.run(w.weather(22.27, 113.57))
    assert wx and wx["tomorrow"]["text"] == "大雨" and len(calls) == 2 and not wx.get("stale")


def test_weather_falls_back_to_last_good(monkeypatch):
    """41.0 两次都没查到：用上一次查到的，标上是几小时前的；简报里不说“现在”。"""
    from aigroup.net.where import Where
    w, calls = _where(monkeypatch, [WX, TimeoutError("x"), TimeoutError("x")])
    first = asyncio.run(w.weather(22.27, 113.57))
    assert first and "现在" in Where.brief(first)
    w._wx.clear()                                                   # 过了一小时：缓存没了，要重新查
    w._wx_good["22.27,113.57"]["ts"] = time.time() - 2 * 3600
    wx = asyncio.run(w.weather(22.27, 113.57))
    assert wx["stale"] and wx["age_h"] == 2.0 and len(calls) == 3
    b = Where.brief(wx)
    assert "2.0 小时前查的" in b and "现在" not in b and "明天大雨" in b
    w._wx.clear()
    w._wx_good["22.27,113.57"]["ts"] = time.time() - 7 * 3600       # 上一次是 7 小时前的：太旧，不用
    assert asyncio.run(w.weather(22.27, 113.57)) is None


def test_weather_4xx_not_retried(monkeypatch):
    import httpx
    req = httpx.Request("GET", "https://api.open-meteo.com/v1/forecast")
    err = httpx.HTTPStatusError("bad", request=req, response=httpx.Response(400, request=req))
    w, calls = _where(monkeypatch, [err, WX])
    assert asyncio.run(w.weather(1.0, 2.0)) is None and len(calls) == 1


def test_weather_tool_says_when_stale(monkeypatch):
    from aigroup.agent.tools import Toolbox as Tools
    w, _ = _where(monkeypatch, [{"results": [{"latitude": 22.27, "longitude": 113.57, "feature_code": "PPLA2",
                                              "population": 2207090, "admin1": "广东"}]},
                                {"results": []}, WX, TimeoutError("x"), TimeoutError("x")])
    t = Tools.__new__(Tools)
    t.where = w
    out = asyncio.run(t.t_weather({"city": "珠海"}))
    assert "现在 多云 26°C" in out
    w._wx.clear()
    w._wx_good["22.27,113.57"]["ts"] = time.time() - 3600
    out = asyncio.run(t.t_weather({"city": "珠海"}))
    assert "1.0 小时前查的" in out and "现在 " not in out and "明天 大雨" in out

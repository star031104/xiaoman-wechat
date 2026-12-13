"""39.0 候场接口（off / shadow / live）、陪跑调用、接口健康、每个接口的花费、json_schema 不认时退回、软时限。"""
import asyncio

from aigroup.llm.client import LLM


def _cfg(cfg, stage=None, gpt_key="sk-gpt"):
    cfg["llm"] = {"profiles": {
        "gpt": {"base_url": "https://api.openai.com/v1", "model": "gpt-6.2-sol", "api_key": gpt_key, "staged": True,
                "reasoning_effort": "low"},
        "gpt_fast": {"base_url": "https://api.openai.com/v1", "model": "gpt-6.2-sol", "api_key": gpt_key, "staged": True,
                     "reasoning_effort": "none"},
        "ds": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-ds"},
        "sf": {"base_url": "https://api.siliconflow.cn/v1", "model": "v32", "api_key": "sk-sf"}},
        "routes": {"chat": ["gpt", "ds", "sf"], "judge": ["gpt_fast", "ds", "sf"], "gate": ["ds", "sf"]}}
    if stage:
        cfg["llm"]["stage"] = stage
    return cfg


def test_shadow_is_default_and_keeps_gpt_out_of_live_routes(cfg):
    llm = LLM(_cfg(cfg))
    assert llm.stage == "shadow" and llm.routes["chat"] == ["ds", "sf"] and llm.routes["judge"] == ["ds", "sf"]
    assert [p.name for p in llm.shadow_chain("chat")] == ["gpt"]
    assert [p.name for p in llm.shadow_chain("judge")] == ["gpt_fast"]
    assert llm.staged_names() == ["gpt", "gpt_fast"]


def test_live_and_off(cfg):
    llm = LLM(_cfg(cfg, stage="live"))
    assert llm.routes["chat"] == ["gpt", "ds", "sf"] and llm.shadow_chain("chat") == []
    llm.set_stage("off", save=False)
    assert llm.routes["chat"] == ["ds", "sf"] and llm.shadow_chain("chat") == []
    llm.set_stage("shadow", save=False)
    assert llm.routes["chat"] == ["ds", "sf"] and llm.shadow_chain("chat")


def test_no_key_means_nothing_changes(cfg):
    """Key 还没填（现在线上就是这样）：GPT 本来就被拿掉，路线和 38.x 一样。"""
    llm = LLM(_cfg(cfg, gpt_key=""))
    assert llm.routes["chat"] == ["ds", "sf"] and llm.shadow_chain("chat") == [] and llm.staged_names() == []


def test_stage_saved_and_loaded_from_db(cfg, brain):
    llm = LLM(_cfg(cfg))
    llm.db = brain.db
    llm.set_stage("live")
    assert brain.db.get("llm_stage") == "live"
    llm2 = LLM(_cfg(cfg))
    assert llm2.routes["chat"] == ["ds", "sf"]
    llm2.db = brain.db                    # 挂上数据库时读小屋里切的状态
    assert llm2.stage == "live" and llm2.routes["chat"][0] == "gpt"


class _Resp:
    def __init__(self, text, usage=None):
        self.usage = usage
        self.choices = [type("c", (), {"message": type("m", (), {"content": text})()})()]


class _U:
    prompt_tokens, completion_tokens = 1000, 100
    prompt_tokens_details = type("d", (), {"cached_tokens": 800})()


def _fake_client(script):
    calls = []

    class Comp:
        @staticmethod
        async def create(**kw):
            calls.append(kw)
            r = script[min(len(calls), len(script)) - 1]
            if isinstance(r, Exception):
                raise r
            return r

    class Chat:
        completions = Comp
    return type("Cl", (), {"chat": Chat})(), calls


def test_schema_rejected_falls_back_to_json_object(cfg):
    from aigroup.llm.schemas import JUDGE
    llm = LLM(_cfg(cfg, stage="live"))
    p = llm.profiles["gpt_fast"]
    p.client, calls = _fake_client([RuntimeError("Error code: 400 - 'response_format' json_schema not supported"),
                                    _Resp('{"cands": [], "best": 0}', _U())])
    out = asyncio.run(llm.chat([{"role": "user", "content": "只输出 JSON"}], role="judge", json_mode=True, schema=JUDGE))
    assert out.startswith("{") and len(calls) == 2
    assert calls[0]["response_format"]["type"] == "json_schema" and calls[1]["response_format"] == {"type": "json_object"}
    assert p.schema_ok is False and p.cool_until == 0             # 不让接口冷却
    assert calls[0]["extra_body"]["prompt_cache_key"] == "xm-judge"
    st = llm.stats()["profiles"]["gpt_fast"]
    assert st["usd"] > 0 and st["tok_in"] == 1000 and st["tok_out"] == 100


def test_call_profile_is_shadow_accounting(cfg):
    llm = LLM(_cfg(cfg))
    p = llm.profiles["gpt"]
    p.client, calls = _fake_client([_Resp('{"act": "skip"}', _U())])
    r = asyncio.run(llm.call_profile(p, [{"role": "user", "content": "x"}], role="chat", json_mode=True))
    st = llm.stats()
    assert r["text"] == '{"act": "skip"}' and not r["error"] and r["usd"] > 0
    assert st.get("calls", 0) == 0 and st["shadow_calls"] == 1 and st["shadow_usd"] == st["usd"] > 0
    h = {x["name"]: x for x in llm.health()}
    assert h["gpt"]["staged"] and not h["gpt"]["live"] and h["gpt"]["last_ok"] and h["ds"]["live"]


def test_soft_deadline_cuts_only_earlier_profiles(cfg):
    llm = LLM(_cfg(cfg, stage="live"))
    llm.profiles["gpt"].client, c1 = _fake_client([_Resp("甲")])
    asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat", deadline=20))
    assert c1[0]["timeout"] <= 20                     # 前面的接口带上剩下的时间
    llm.profiles["ds"].client, c2 = _fake_client([_Resp("乙")])
    llm.profiles["gpt"].cool_until = 10 ** 12          # gpt 冷却中：链上只剩 ds → sf，ds 不是最后一个
    asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat", deadline=20))
    assert "timeout" in c2[0]
    llm.profiles["sf"].client, c3 = _fake_client([_Resp("丙")])
    llm.profiles["ds"].cool_until = 10 ** 12
    asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat", deadline=20))
    assert "timeout" not in c3[0]                      # 最后一个照它自己的超时


def test_custom_file_can_set_stage_and_deadline():
    from aigroup.llm.custom import merge_custom
    m = merge_custom({"llm": {"profiles": {"a": {}}, "routes": {"chat": ["a"]}}},
                     {"llm": {"profiles": {"g": {"staged": True}}, "routes": {"chat": ["g", "a"]}, "stage": "live",
                              "deadline": {"chat": 25}}})
    assert m["llm"]["stage"] == "live" and m["llm"]["deadline"] == {"chat": 25} and m["llm"]["profiles"]["g"]["staged"]


def test_timeout_does_not_cool(cfg):
    llm = LLM(_cfg(cfg, stage="live"))
    llm.profiles["gpt"].client, _ = _fake_client([RuntimeError("Request timed out.")])
    llm.profiles["ds"].client, _ = _fake_client([_Resp("好")])
    assert asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat", deadline=10)) == "好"
    assert llm.profiles["gpt"].cool_until == 0

"""41.0 大模型层：思考档按用途配、只有哪几家可以花钱、最后一个接口自己再试一次、按用途记账。"""
import asyncio

import pytest

from aigroup.llm.client import LLM, transient
from aigroup.llm.schemas import BOOL, INT, named, obj
from aigroup.llm.models import caps_for, is_free, norm_effort
from aigroup.llm.request import THINK_ROOM, build_kwargs

DS = {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-1"}


CRITIC = named("critic", obj({"bad": BOOL, "which": INT}))              # 随便一个结构：测的是严格模式怎么传


def _cfg(cfg, **llm):
    cfg["llm"] = {"profiles": {"ds": dict(DS),
                               "pro": {**DS, "model": "deepseek-v4-pro"},
                               "sf_paid": {"base_url": "https://api.siliconflow.cn/v1", "model": "a/b", "api_key": "k",
                                           "price": [0.1, 0.1, 0.4]},
                               "sf_unknown": {"base_url": "https://api.siliconflow.cn/v1", "model": "c/d", "api_key": "k"},
                               "sf_free": {"base_url": "https://api.siliconflow.cn/v1", "model": "BAAI/bge-m3", "api_key": "k",
                                           "free": True},
                               "img_paid": {"base_url": "https://api.siliconflow.cn/v1", "model": "z", "api_key": "k",
                                            "image_price": 0.005}},
                  "routes": {"chat": ["ds", "sf_paid"], "vision": ["ds", "sf_unknown"], "embed": ["sf_free"],
                             "image": ["img_paid"], "judge": ["ds"]},
                  **llm}
    return cfg


class _Resp:
    system_fingerprint = "fp_abc"

    def __init__(self, text, usage=None):
        self.usage = usage
        self.choices = [type("c", (), {"message": type("m", (), {"content": text})()})()]


class _U:
    prompt_cache_hit_tokens, prompt_cache_miss_tokens, completion_tokens = 900, 100, 60
    completion_tokens_details = type("d", (), {"reasoning_tokens": 40})()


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


def test_norm_effort_follows_official_mapping():
    assert [norm_effort(x) for x in ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")] == \
        ["low", "low", "high", "high", "high", "max", "max"]
    assert [norm_effort(x) for x in (None, "", "none", "off", False, "disabled", "瞎写")] == ["off"] * 7
    assert norm_effort(True) == "high"


@pytest.mark.parametrize("effort", ["low", "high", "max"])
def test_deepseek_effort_request(effort):
    caps = caps_for(DS)
    kw = build_kwargs(caps, model="deepseek-flash", extra_body={"thinking": {"type": "disabled"}}, prof_temperature=None,
                      prof_max_tokens=None, temperature=0.0, max_tokens=220, json_mode=True, effort=effort)
    assert kw["extra_body"] == {"thinking": {"type": "enabled"}, "reasoning_effort": effort}
    assert kw["max_tokens"] == 220 + THINK_ROOM[effort] and "temperature" not in kw      # 思考的 token 也算在 max_tokens 里
    assert kw["response_format"] == {"type": "json_object"}


def test_effort_none_is_byte_identical_and_off_forces_disabled():
    caps = caps_for(DS)
    eb = {"thinking": {"type": "disabled"}}
    base = dict(model="deepseek-flash", extra_body=eb, prof_temperature=None, prof_max_tokens=None, temperature=0.3,
                max_tokens=100)
    assert build_kwargs(caps, **base) == {"model": "deepseek-flash", "temperature": 0.3, "max_tokens": 100, "extra_body": eb}
    on = {"thinking": {"type": "enabled"}, "reasoning_effort": "max"}        # 接口自己开着思考，这一次指定关
    kw = build_kwargs(caps, **{**base, "extra_body": on}, effort="off")
    assert kw["extra_body"] == {"thinking": {"type": "disabled"}} and kw["temperature"] == 0.3
    other = caps_for({"base_url": "https://x/v1", "model": "m"})              # 别家的接口不认思考档：请求不变
    assert build_kwargs(other, **{**base, "extra_body": None}, effort="high") == \
        {"model": "deepseek-flash", "temperature": 0.3, "max_tokens": 100}


def test_thinking_by_use_then_role(cfg, brain):
    llm = LLM(_cfg(cfg, thinking={"judge": "low", "critic": "high", "memory": "medium", "bad": "瞎写"}))
    assert llm.effort_for("judge") == "low" and llm.effort_for("judge", "critic") == "high"
    assert llm.effort_for("judge", "room") == "off"                 # 给了 use 就只看它：给裁判开思考不连带读局面
    assert llm.effort_for("memory") == "high" and llm.effort_for("chat") == "off" and llm.effort_for("x", "bad") == "off"
    assert llm.extra_wait("judge", "critic") == 20 and llm.extra_wait("chat") == 0
    llm.db = brain.db
    llm.set_thinking("room", "max")
    assert brain.db.get("llm_thinking")["room"] == "max"
    with pytest.raises(ValueError):
        llm.set_thinking("room", "超级")
    llm2 = LLM(_cfg(cfg, thinking={"room": "low"}))
    llm2.db = brain.db                                             # 小屋里改过的盖过配置文件
    assert llm2.effort_for("judge", "room") == "max"
    llm2.set_thinking("room", "off")
    assert llm2.effort_for("judge", "room") == "off"


def test_chat_sends_effort_only_when_configured(cfg):
    llm = LLM(_cfg(cfg, thinking={"critic": "high"}))
    p = llm.profiles["ds"]
    p.client, calls = _fake_client([_Resp('{"bad": false}', _U())])
    msg = [{"role": "user", "content": "只输出 JSON"}]
    asyncio.run(llm.chat(msg, role="judge", use="room", max_tokens=200, temperature=0.0))
    assert calls[0]["extra_body"] == {"thinking": {"type": "disabled"}} and calls[0]["max_tokens"] == 200
    asyncio.run(llm.chat(msg, role="judge", use="critic", max_tokens=200, temperature=0.0))
    assert calls[1]["extra_body"]["reasoning_effort"] == "high" and calls[1]["max_tokens"] == 200 + THINK_ROOM["high"]
    asyncio.run(llm.chat(msg, role="judge", use="critic", max_tokens=200, effort="off"))     # 这一次指定不开
    assert calls[2]["extra_body"] == {"thinking": {"type": "disabled"}}
    asyncio.run(llm.chat(msg, role="judge", use="room", max_tokens=200, effort="low"))       # 对比脚本：这一次指定开
    assert calls[3]["extra_body"]["reasoning_effort"] == "low"
    uses = llm.stats()["uses"]
    assert uses["room"]["n"] == 2 and uses["critic"]["n"] == 2 and uses["critic"]["think"] == 80
    assert uses["critic"]["effort"] == "high" and uses["room"]["out"] == 120 and uses["room"]["in"] == 2000
    assert llm.stats()["profiles"]["ds"]["fp"] == ["fp_abc"]


def test_thinking_empty_reply_retries_once(cfg):
    """开了思考：偶尔一路想到上限、回来是空的 → 再问一次（12-22 实测 low 档出现过）。"""
    llm = LLM(_cfg(cfg, thinking={"room": "low"}))
    p = llm.profiles["ds"]
    p.client, calls = _fake_client([_Resp("", _U()), _Resp('{"to_whom": "大家"}', _U())])
    out = asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="judge", use="room", max_tokens=220))
    assert out.startswith("{") and len(calls) == 2 and p.cool_until == 0


def test_paid_ok_keeps_only_free_from_other_vendors(cfg):
    assert is_free({"free": True}) and is_free({"price": [0, 0, 0]}) and is_free({"image_price": 0})
    assert not is_free({}) and not is_free({"price": [0.1, 0, 0]}) and not is_free({"image_price": 0.005})
    llm = LLM(_cfg(cfg, paid_ok=["DeepSeek"]))
    assert llm.routes["chat"] == ["ds"] and llm.routes["vision"] == ["ds"]       # 没写价格的也不用：不知道就当要钱
    assert llm.routes["embed"] == ["sf_free"] and llm.routes["image"] == []
    assert set(llm.dropped_paid) == {"sf_paid", "sf_unknown", "img_paid"}
    h = {x["name"]: x for x in llm.health()}
    assert h["sf_paid"]["paid_off"] and not h["sf_paid"]["live"] and h["sf_free"]["free"] and h["ds"]["live"]
    llm = LLM(_cfg(cfg))                                                         # 不写 paid_ok：什么都不管
    assert llm.routes["chat"] == ["ds", "sf_paid"] and not llm.dropped_paid


def test_pro_has_its_own_price(cfg):
    llm = LLM(_cfg(cfg))
    assert llm.profiles["pro"].price[2] > llm.profiles["ds"].price[2] * 3
    assert llm.profiles["pro"].extra_body["thinking"] == {"type": "disabled"}


def test_last_profile_retries_transient_once(cfg, monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    llm = LLM(_cfg(cfg, paid_ok=["deepseek"]))
    p = llm.profiles["ds"]
    p.client, calls = _fake_client([RuntimeError("Connection error."), _Resp("好")])
    assert asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat")) == "好"
    assert len(calls) == 2 and p.cool_until == 0
    p.client, calls = _fake_client([RuntimeError("Connection error."), RuntimeError("Connection error.")])
    with pytest.raises(RuntimeError):
        asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat"))
    assert len(calls) == 2 and p.cool_until > 0                    # 试了两次还不行：才算失败、才冷却
    p.cool_until = 0
    p.client, calls = _fake_client([RuntimeError("Error code: 401 - Authentication failed"), _Resp("好")])
    with pytest.raises(RuntimeError):
        asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat"))
    assert len(calls) == 1                                         # 密钥不对：重试也没用


def test_not_last_profile_falls_back_without_retry(cfg, monkeypatch):
    async def no_sleep(_):
        return None
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    llm = LLM(_cfg(cfg))
    llm.profiles["ds"].client, c1 = _fake_client([RuntimeError("Connection error.")])
    llm.profiles["sf_paid"].client, c2 = _fake_client([_Resp("备用的")])
    assert asyncio.run(llm.chat([{"role": "user", "content": "x"}], role="chat")) == "备用的"
    assert len(c1) == 1 and len(c2) == 1                           # 后面有备用：照旧直接换，不多等


def test_transient():
    for s in ("Request timed out.", "Connection error.", "Error code: 429 - rate limit", "Error code: 503", "peer reset"):
        assert transient(RuntimeError(s)), s
    for s in ("Error code: 401 - Authentication failed", "Error code: 400 - bad request", "Insufficient Balance",
              "Error code: 402 - 余额不足", "返回了空内容"):
        assert not transient(RuntimeError(s)), s


def test_custom_file_can_set_thinking_and_paid_ok():
    from aigroup.llm.custom import merge_custom
    m = merge_custom({"llm": {"profiles": {"a": {}}, "routes": {"chat": ["a"]}}},
                     {"llm": {"thinking": {"critic": "high"}, "paid_ok": ["deepseek"], "retry_last": False}})
    assert m["llm"]["thinking"] == {"critic": "high"} and m["llm"]["paid_ok"] == ["deepseek"] and m["llm"]["retry_last"] is False


# ---------------- 41.0 llm.paid_ok 管到大模型路线之外：画图、向量、听写 ----------------
def test_paid_ok_also_covers_image_embed_and_asr(cfg):
    from aigroup.llm.models import pay_allowed
    from aigroup.memory.facts import embed_profile
    from aigroup.net.bili import ASR
    from aigroup.net.photo import ImageGen
    sf = "https://api.siliconflow.cn/v1"
    base = {"profiles": {"ds": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-ds"},
                         "zimg": {"base_url": sf, "model": "z", "api_key": "k", "image_price": 0.005},
                         "kolors": {"base_url": sf, "model": "k", "api_key": "k", "free": True},
                         "bge": {"base_url": sf, "model": "BAAI/bge-m3", "api_key": "k"}},
            "routes": {"chat": ["ds"], "image": ["zimg", "kolors"], "embed": ["bge"]}}
    assert pay_allowed({}, base["profiles"]["zimg"]) and not pay_allowed({"paid_ok": ["deepseek"]}, base["profiles"]["zimg"])
    cfg["llm"] = dict(base)                                               # 没开 paid_ok：和以前一样
    assert [p["name"] for p in ImageGen(cfg).chain] == ["zimg", "kolors"] and embed_profile(cfg)["model"] == "BAAI/bge-m3"
    a = ASR(cfg)
    assert a.provider == "openai" and a.enabled and "siliconflow" in a.base and not a.switched
    cfg["llm"] = dict(base, paid_ok=["deepseek"])                         # 开了：收费的不用，写明免费的留着
    assert [p["name"] for p in ImageGen(cfg).chain] == ["kolors"] and embed_profile(cfg) is None
    a = ASR(cfg)
    assert a.provider == "deepseek" and a.key == "sk-ds" and a.enabled and a.switched      # 听写改用 DeepSeek 自己的
    cfg["llm"] = dict(base, paid_ok=["deepseek"], profiles=dict(base["profiles"], bge=dict(base["profiles"]["bge"], free=True)))
    assert embed_profile(cfg)["model"] == "BAAI/bge-m3"
    cfg["net"] = dict(cfg.get("net") or {}, asr={"free": True})          # 你说这家的听写不收钱：照用
    a = ASR(cfg)
    assert a.provider == "openai" and a.enabled and not a.switched


# ---------------- 41.0 试验：严格模式的工具调用出 JSON ----------------
def test_strict_tools_request_shape():
    from aigroup.llm.models import caps_for
    from aigroup.llm.request import build_kwargs, strict_rejected
    ds = caps_for({"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash"})
    other = caps_for({"base_url": "https://api.siliconflow.cn/v1", "model": "x"})
    base = dict(model="m", extra_body=None, prof_temperature=None, prof_max_tokens=None, temperature=0.0, max_tokens=200)
    plain = build_kwargs(ds, **base, json_mode=True, schema=CRITIC)
    assert "tools" not in plain and plain["response_format"] == {"type": "json_object"}          # 默认：和以前一样
    kw = build_kwargs(ds, **base, json_mode=True, schema=CRITIC, strict_tools=True)
    fn = kw["tools"][0]["function"]
    assert fn["strict"] is True and fn["name"] == "critic" and fn["parameters"]["additionalProperties"] is False
    assert set(fn["parameters"]["required"]) == set(fn["parameters"]["properties"])
    assert kw["tool_choice"] == {"type": "function", "function": {"name": "critic"}} and "response_format" not in kw
    assert "tools" not in build_kwargs(other, **base, json_mode=True, schema=CRITIC, strict_tools=True)   # 别家的接口不动
    assert "tools" not in build_kwargs(ds, **base, json_mode=True, strict_tools=True)                      # 没给结构也不动
    assert strict_rejected(RuntimeError("Error code: 400 - strict mode: unsupported schema keyword"))
    assert not strict_rejected(RuntimeError("Error code: 429 - rate limit"))


def test_strict_tools_only_for_listed_use_and_falls_back(cfg):
    import asyncio
    from types import SimpleNamespace as NS

    from aigroup.llm.client import LLM
    cfg["llm"] = {"profiles": {"ds": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "k"}},
                  "routes": {"judge": ["ds"], "chat": ["ds"]}, "strict_tools": ["critic"]}
    llm = LLM(cfg)
    seen = []

    class Completions:
        def __init__(self, beta):
            self.beta = beta

        async def create(self, **kw):
            seen.append((self.beta, "tools" in kw))
            if "tools" in kw and getattr(llm, "_reject", False):
                raise RuntimeError("Error code: 400 - function strict mode is not supported")
            msg = (NS(content=None, tool_calls=[NS(function=NS(arguments='{"bad": false, "which": 0}'))]) if "tools" in kw
                   else NS(content='{"bad": false}', tool_calls=None))
            return NS(choices=[NS(message=msg, finish_reason="stop")], usage=None, model="deepseek-flash", system_fingerprint="fp")

    class Client:
        def __init__(self, beta=False):
            self.chat = NS(completions=Completions(beta))

        def with_options(self, base_url=None, **kw):
            return Client(beta="beta" in str(base_url))
    llm.profiles["ds"].client = Client()
    m = [{"role": "user", "content": "x"}]
    assert asyncio.run(llm.chat(m, role="judge", use="critic", schema=CRITIC)) == '{"bad": false, "which": 0}'
    assert seen == [(True, True)]                                        # 列了的用途：发到 beta 地址、带工具
    seen.clear()
    assert asyncio.run(llm.chat(m, role="judge", use="judge", schema=CRITIC)) == '{"bad": false}'
    assert seen == [(False, False)]                                      # 没列的用途：老办法
    seen.clear()
    llm._reject = True
    assert asyncio.run(llm.chat(m, role="judge", use="critic", schema=CRITIC)) == '{"bad": false}'
    assert seen == [(True, True), (False, False)] and llm.profiles["ds"].strict_ok is False      # 被拒：马上按老办法重发，以后不再试
    seen.clear()
    assert asyncio.run(llm.chat(m, role="judge", use="critic", schema=CRITIC)) == '{"bad": false}' and seen == [(False, False)]

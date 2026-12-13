"""39.0 拼请求（request.build_kwargs）：DeepSeek / 其他接口和 38.x 一个字节都不差；OpenAI 多了 json_schema、prompt_cache_key。"""
import json

import pytest

from aigroup.llm.client import Profile
from aigroup.llm.models import caps_for, caps_of
from aigroup.llm.request import build_kwargs, schema_rejected
from aigroup.llm.schemas import JUDGE, plan_schema


def old_kwargs(p, temperature, max_tokens, json_mode=False):
    """38.7 的 LLM._kwargs 原样抄过来，当对照。"""
    if getattr(p, "is_openai", False):
        want = p.max_tokens or max_tokens
        if (getattr(p, "reasoning_effort", None) or "") not in ("", "none"):
            want = max(int(want or 0), 1024)
        kw = dict(model=p.model, max_completion_tokens=want)
        if p.temperature is not None:
            kw["temperature"] = p.temperature
        if getattr(p, "reasoning_effort", None):
            kw["reasoning_effort"] = getattr(p, "reasoning_effort", None)
        if p.extra_body:
            kw["extra_body"] = p.extra_body
        if json_mode and p.json_mode:
            kw["response_format"] = {"type": "json_object"}
        return kw
    kw = dict(model=p.model, temperature=p.temperature if p.temperature is not None else temperature,
              max_tokens=p.max_tokens or max_tokens)
    if p.extra_body:
        kw["extra_body"] = p.extra_body
    if json_mode and p.json_mode:
        kw["response_format"] = {"type": "json_object"}
    return kw


PROFILES = {
    "ds": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "k"},
    "ds_think": {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "k", "thinking": True,
                 "temperature": 0.5, "max_tokens": 300},
    "sf": {"base_url": "https://api.siliconflow.cn/v1", "model": "deepseek-ai/DeepSeek-V3.2", "api_key": "k"},
    "sf_json": {"base_url": "https://api.siliconflow.cn/v1", "model": "x", "api_key": "k", "json_mode": True,
                "extra_body": {"enable_thinking": False}},
    "gpt": {"base_url": "https://api.openai.com/v1", "model": "gpt-6.2-sol", "api_key": "k", "reasoning_effort": "low",
            "timeout": 30},
    "gpt_fast": {"base_url": "https://api.openai.com/v1", "model": "gpt-6.2-sol", "api_key": "k", "reasoning_effort": "none"},
    "gpt_t": {"base_url": "https://api.openai.com/v1", "model": "gpt-x", "api_key": "k", "temperature": 0.7, "max_tokens": 2000},
}


@pytest.mark.parametrize("name", list(PROFILES))
@pytest.mark.parametrize("json_mode", [False, True])
@pytest.mark.parametrize("temp,mt", [(0.9, 800), (1.1, 300), (0.3, 1800)])
def test_same_as_38x_without_schema(name, json_mode, temp, mt):
    p = Profile(name, PROFILES[name], None)
    new = build_kwargs(caps_of(p), model=p.model, extra_body=p.extra_body, prof_temperature=p.temperature,
                       prof_max_tokens=p.max_tokens, temperature=temp, max_tokens=mt, json_mode=json_mode)
    assert json.dumps(new, ensure_ascii=False) == json.dumps(old_kwargs(p, temp, mt, json_mode), ensure_ascii=False)


@pytest.mark.parametrize("name", ["ds", "ds_think", "sf", "sf_json"])
def test_non_openai_ignores_schema_and_cache_key(name):
    p = Profile(name, PROFILES[name], None)
    kw = build_kwargs(caps_of(p), model=p.model, extra_body=p.extra_body, prof_temperature=p.temperature,
                      prof_max_tokens=p.max_tokens, temperature=0.9, max_tokens=800, json_mode=True,
                      schema=plan_schema(ncand=2), cache_key="xm-chat")
    assert json.dumps(kw, ensure_ascii=False) == json.dumps(old_kwargs(p, 0.9, 800, True), ensure_ascii=False)


def test_openai_gets_strict_schema_and_cache_key():
    p = Profile("gpt", PROFILES["gpt"], None)
    kw = build_kwargs(caps_of(p), model=p.model, extra_body=p.extra_body, prof_temperature=None, prof_max_tokens=None,
                      temperature=0.9, max_tokens=300, json_mode=True, schema=JUDGE, cache_key="xm-judge")
    assert kw["max_completion_tokens"] == 1024 and "temperature" not in kw and kw["reasoning_effort"] == "low"
    rf = kw["response_format"]
    assert rf["type"] == "json_schema" and rf["json_schema"]["strict"] is True and rf["json_schema"]["name"] == "choose"
    assert rf["json_schema"]["schema"]["additionalProperties"] is False
    assert kw["extra_body"] == {"prompt_cache_key": "xm-judge"}
    # 没要 JSON 就不带 response_format；没给 schema 就是 json_object
    kw2 = build_kwargs(caps_of(p), model=p.model, extra_body=None, prof_temperature=None, prof_max_tokens=None,
                       temperature=0.9, max_tokens=300, json_mode=True)
    assert kw2["response_format"] == {"type": "json_object"} and "extra_body" not in kw2


def test_provider_override_for_relay():
    """走中转站的 GPT：写 provider: openai 就按 OpenAI 的参数发。"""
    c = caps_for({"base_url": "https://relay.example.com/v1", "model": "gpt-6.2-sol", "provider": "openai",
                  "reasoning_effort": "low", "json_schema": False})
    assert c.is_openai and c.token_param == "max_completion_tokens" and c.reasoning and not c.json_schema
    assert caps_for({"base_url": "https://relay.example.com/v1", "model": "m"}).kind == "other"


def test_schema_rejected_detects_400():
    assert schema_rejected(RuntimeError("Error code: 400 - Invalid parameter: 'response_format' of type 'json_schema' is not supported"))
    assert not schema_rejected(RuntimeError("Error code: 429 - rate limit"))
    assert not schema_rejected(RuntimeError("Error code: 400 - image too large"))

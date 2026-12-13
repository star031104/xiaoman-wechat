"""39.0 每个接口能做什么（能力表）。

以前“是不是 DeepSeek / OpenAI、发 max_tokens 还是 max_completion_tokens、要不要 temperature、价格多少”
散在 client.py 各处用 base_url 判断；现在一个接口的能力在这里一次算好（Caps），拼请求（request.py）、
记账、挑工具调用的接口都只看它。

profile 里可以显式写，写了就以写的为准（方便走中转站的 GPT、自己部署的模型）：
    provider: openai | deepseek | other      # 不写就按 base_url 认（api.openai.com / api.deepseek.com）
    json_mode: true        # 支持 response_format=json_object
    json_schema: true      # 支持 response_format=json_schema（strict）：OpenAI 默认开
    prompt_cache_key: true # 支持 prompt_cache_key（同一个群的请求落到同一台机器，缓存命中高）：OpenAI 默认开
    tools: true            # 支持工具调用
    reasoning_effort: low  # 推理模型的思考量（none / minimal / low / medium / high）
    price: [命中缓存, 没命中, 输出]   # 每百万 token 美元
    staged: true           # 39.0 “候场”的接口：llm.stage=shadow 时只陪跑对比、不真用；=live 才上场
"""
from __future__ import annotations

from dataclasses import dataclass

PRICE_DEFAULT = {"deepseek": (0.003, 0.15, 0.6), "openai": (0.1, 2.0, 10.0), "other": (0.0, 0.0, 0.0)}


@dataclass(frozen=True)
class Caps:
    kind: str = "other"                   # deepseek / openai / other
    token_param: str = "max_tokens"       # OpenAI 用 max_completion_tokens
    effort: str | None = None             # reasoning_effort（原样发）
    reasoning: bool = False               # 会花推理 token：max_completion_tokens 至少给 1024，不然只想不说
    send_temperature: bool = True         # OpenAI 推理模型默认不发 temperature（profile 写了才发）
    json_object: bool = False
    json_schema: bool = False
    cache_key: bool = False
    tools: bool = False
    peak: bool = False                    # DeepSeek 高峰时段价格翻倍
    price: tuple = (0.0, 0.0, 0.0)

    @property
    def is_openai(self) -> bool:
        return self.kind == "openai"

    @property
    def is_deepseek(self) -> bool:
        return self.kind == "deepseek"


def provider_of(c: dict) -> str:
    p = str(c.get("provider") or "").strip().lower()
    if p in ("openai", "deepseek", "other"):
        return p
    url = str(c.get("base_url") or "").lower()
    if "api.deepseek.com" in url:            # 只认官方接口（魔搭、硅基上的 DeepSeek 参数不一样）
        return "deepseek"
    if "api.openai.com" in url:
        return "openai"
    return "other"


def caps_for(c: dict) -> Caps:
    """profile 配置 → 能力表。和 38.x 的行为一致：DeepSeek / OpenAI 默认开 JSON 模式和工具调用，其他接口默认都不开。"""
    kind = provider_of(c)
    known = kind in ("deepseek", "openai")
    effort = c.get("reasoning_effort")
    effort = str(effort) if effort not in (None, "") else None
    oa = kind == "openai"
    return Caps(
        kind=kind,
        token_param="max_completion_tokens" if oa else "max_tokens",
        effort=effort,
        reasoning=oa and (effort or "") not in ("", "none"),
        send_temperature=(not oa) or c.get("temperature") is not None,
        json_object=bool(c.get("json_mode", known)),
        json_schema=bool(c.get("json_schema", oa)),
        cache_key=bool(c.get("prompt_cache_key", oa)),
        tools=bool(c.get("tools", known)),
        peak=kind == "deepseek",
        price=tuple(c.get("price") or PRICE_DEFAULT[kind]),
    )


def caps_of(p) -> Caps:
    """Profile（或测试里的假 profile）→ Caps。假 profile 没有 caps 时按它身上有的属性凑一个。"""
    c = getattr(p, "caps", None)
    if isinstance(c, Caps):
        return c
    oa = bool(getattr(p, "is_openai", False))
    ds = bool(getattr(p, "is_deepseek", False))
    effort = getattr(p, "reasoning_effort", None)
    return Caps(kind="openai" if oa else "deepseek" if ds else "other",
                token_param="max_completion_tokens" if oa else "max_tokens",
                effort=effort, reasoning=oa and (effort or "") not in ("", "none"),
                send_temperature=(not oa) or getattr(p, "temperature", None) is not None,
                json_object=bool(getattr(p, "json_mode", False)), json_schema=False, cache_key=False,
                tools=bool(getattr(p, "tools", False)), peak=bool(getattr(p, "is_deepseek", True)),
                price=tuple(getattr(p, "price", None) or (0.0, 0.0, 0.0)))

"""39.0 拼一次 chat.completions 请求的参数（纯函数，好测）。

DeepSeek 和其他兼容接口：和 38.x 一个字节都不差（model / temperature / max_tokens / extra_body / json_object）。
OpenAI（GPT）：max_completion_tokens、reasoning_effort、默认不发 temperature；另外
  - schema：response_format=json_schema（strict），模型只能按结构写（给了 schema 就用，不用另外开 json_mode；
    其他接口忽略 schema，所以调用的地方加 schema 不会改 DeepSeek 的请求）；
  - cache_key：prompt_cache_key，同一个群的请求尽量落到同一台机器上，前缀缓存命中高（便宜、快）。
"""
from __future__ import annotations

from .models import Caps
from .schemas import strictify

# 41.0 DeepSeek 的思考档：思考的 token 也算在 max_tokens 里，所以在要的字数上面再留出这么多（给少了会只想不说）。
# 12-22 在线上接口实测：同一个 300 字的小问题，思考用掉的 token 一般 120～400 个，偶尔会一路想到上限——
# low 档给 1200 的那次全被思考用完，回来是空的（finish_reason=length）。所以留得宽一些；没用到的不花钱。
THINK_ROOM = {"low": 2048, "high": 6144, "max": 16384}


def build_kwargs(caps: Caps, *, model: str, extra_body: dict | None, prof_temperature, prof_max_tokens,
                 temperature, max_tokens, json_mode: bool = False, schema: dict | None = None,
                 cache_key: str | None = None, effort: str | None = None, strict_tools: bool = False) -> dict:
    """effort（41.0）：这一次调用的思考档（off / low / high / max），只对 DeepSeek 官方接口起作用；
    None = 照接口自己的设置（默认关着思考），请求和 40.x 一个字节都不差。
    strict_tools（41.0，试验）：DeepSeek 官方接口 + 给了 schema 时，不用 json_object，改成“只有一个工具、必须调它、严格按结构填参数”
    （工具调用的严格模式，Beta；要发到 /beta 那个地址，由调用方换）。结果在 tool_calls[0].function.arguments 里。"""
    if caps.is_openai:
        want = prof_max_tokens or max_tokens
        if caps.reasoning:
            want = max(int(want or 0), 1024)        # 推理 token 也算在里面，给少了会只想不说
        kw = dict(model=model, max_completion_tokens=want)
        if prof_temperature is not None:
            kw["temperature"] = prof_temperature
        if caps.effort:
            kw["reasoning_effort"] = caps.effort
        extra = dict(extra_body or {})
        if cache_key and caps.cache_key:
            extra["prompt_cache_key"] = str(cache_key)[:64]
        if extra:
            kw["extra_body"] = extra
        if schema and caps.json_schema:
            kw["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema.get("name") or "out", "schema": strictify(schema["schema"]), "strict": True}}
        elif json_mode and caps.json_object:
            kw["response_format"] = {"type": "json_object"}
        return kw
    kw = dict(model=model,
              temperature=prof_temperature if prof_temperature is not None else temperature,
              max_tokens=prof_max_tokens or max_tokens)
    if caps.is_deepseek and effort in THINK_ROOM:
        # 开思考：thinking 和 reasoning_effort 都放进 extra_body（官方文档的写法）；temperature 在思考模式下不生效，不发
        kw.pop("temperature", None)
        kw["max_tokens"] = int(kw["max_tokens"] or 0) + THINK_ROOM[effort]
        kw["extra_body"] = {**(extra_body or {}), "thinking": {"type": "enabled"}, "reasoning_effort": effort}
    elif caps.is_deepseek and effort == "off":
        eb = {k: v for k, v in (extra_body or {}).items() if k != "reasoning_effort"}
        kw["extra_body"] = {**eb, "thinking": {"type": "disabled"}}
    elif extra_body:
        kw["extra_body"] = extra_body
    if strict_tools and caps.is_deepseek and schema:
        name = str(schema.get("name") or "out")
        kw["tools"] = [{"type": "function", "function": {"name": name, "description": "按这个结构交结果", "strict": True,
                                                         "parameters": strictify(schema["schema"])}}]
        kw["tool_choice"] = {"type": "function", "function": {"name": name}}
    elif json_mode and caps.json_object:
        kw["response_format"] = {"type": "json_object"}
    return kw


DEEPSEEK_BETA = "https://api.deepseek.com/beta"       # 严格模式的工具调用只在这个地址上有


def strict_rejected(err: Exception) -> bool:
    """接口不认严格模式的工具调用（结构里有它不支持的写法、这个模型没开、和思考档不能一起用……）：400 / 422。
    这时这个接口以后不再试严格模式，马上按老办法（json_object）重发，不让接口冷却。"""
    s = str(err).lower()
    return ("400" in s or "422" in s) and any(x in s for x in ("strict", "tool", "function", "schema", "beta"))


def schema_rejected(err: Exception) -> bool:
    """接口不认 json_schema（老模型、中转站）：400 且说到 response_format / json_schema。这时退回 json_object 再试，不让接口冷却。"""
    s = str(err).lower()
    return "400" in s and ("json_schema" in s or "response_format" in s or "structured" in s)

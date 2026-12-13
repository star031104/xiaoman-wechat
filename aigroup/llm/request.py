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


def build_kwargs(caps: Caps, *, model: str, extra_body: dict | None, prof_temperature, prof_max_tokens,
                 temperature, max_tokens, json_mode: bool = False, schema: dict | None = None,
                 cache_key: str | None = None) -> dict:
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
    if extra_body:
        kw["extra_body"] = extra_body
    if json_mode and caps.json_object:
        kw["response_format"] = {"type": "json_object"}
    return kw


def schema_rejected(err: Exception) -> bool:
    """接口不认 json_schema（老模型、中转站）：400 且说到 response_format / json_schema。这时退回 json_object 再试，不让接口冷却。"""
    s = str(err).lower()
    return "400" in s and ("json_schema" in s or "response_format" in s or "structured" in s)

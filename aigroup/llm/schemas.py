"""39.0 每种 JSON 输出的结构（JSON Schema）。

用处有两个：
1. 发给支持 json_schema 的接口（OpenAI）：response_format=json_schema + strict，模型只能按这个结构写，不会再有半截 JSON、漏字段；
   DeepSeek 等接口照旧只用 json_object（请求一个字节都不变），结构靠提示词里的格式说明。
2. 本地校验（validate）：影子对比、回归测试里看模型写的 JSON 合不合格式。

结构和提示词里“只输出 JSON：……”那句一一对应（字段顺序也一样：think 写在最前面，模型先想再写）。
提示词改了字段，这里要跟着改；tests/group/test_llm_schemas.py 会对着提示词查。
"""
from __future__ import annotations

import copy

S = {"type": "string"}
INT = {"type": "integer"}
NUM = {"type": "number"}
BOOL = {"type": "boolean"}


def nullable(s: dict) -> dict:
    return {"anyOf": [s, {"type": "null"}]}


def obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def arr(items: dict) -> dict:
    return {"type": "array", "items": items}


def enum(*xs: str) -> dict:
    return {"type": "string", "enum": list(xs)}


def named(name: str, schema: dict) -> dict:
    return {"name": name, "schema": schema}


# ---------------- 说话：计划 JSON（prompt.py build_messages 里的 fmt） ----------------
REACTS = ("开心", "大笑", "喜欢", "惊讶", "无语", "哭", "得意")
MOVES = ("接住", "回答", "追问", "接梗", "损", "关心", "分享", "吐槽", "自嘲", "")


def plan_schema(*, can_react: bool = False, ncand: int = 1, sticker: bool = False, wenyan: bool = False,
                image: bool = False) -> dict:
    p: dict = {"think": S, "kind": enum("I1", "I2", "S1", "S2"),
               "act": enum("say", "skip", "react") if can_react else enum("say", "skip"),
               "to": nullable(INT), "len": enum("short", "mid", "long")}
    if can_react:
        p["react"] = nullable(enum(*REACTS))
    if wenyan:
        p["wy"] = nullable(S)
    p["say"] = arr(S)
    if ncand > 1:
        p["alt"] = arr(arr(S))
    if sticker:
        p["sticker"] = nullable(S)
    p["next"] = nullable(obj({"wait_for": INT, "timeout": NUM}))
    p["hold"] = nullable(S)
    p["move"] = enum(*MOVES)
    if image:
        p["image"] = nullable(obj({"is": S, "why": arr(obj({"guess": S, "conf": enum("高", "中", "低")})), "how": S}))
    return named("plan", obj(p))


# 提示词里这些原话出现了，计划 JSON 里就有对应的字段（从发出去的提示词认，保证和模型看到的格式说明一致）
_MARK = {"can_react": '"react": "react 时', "alt": '"alt": [[', "sticker": '"sticker": "想跟',
         "wenyan": '"wy": "（act 是 say', "image": '"image": {"is"'}


def plan_shape(messages: list[dict]) -> dict | None:
    """发给模型的消息 → plan_schema 的参数；提示词里没有计划 JSON 的格式说明（plan_json 关了）返回 None。"""
    text = "\n".join(m["content"] for m in messages if isinstance(m.get("content"), str))
    if '"act": "say" 或 "skip"' not in text:
        return None
    alt = _MARK["alt"] in text
    return {"can_react": _MARK["can_react"] in text, "ncand": (3 if '["第三种说法的原话"]' in text else 2) if alt else 1,
            "sticker": _MARK["sticker"] in text, "wenyan": _MARK["wenyan"] in text, "image": _MARK["image"] in text}


def plan_for(messages: list[dict]) -> dict | None:
    shape = plan_shape(messages)
    return plan_schema(**shape) if shape is not None else None


# ---------------- 读局面 / 挑句子 / 自检 / 拿不准时问一个字 / 听众 ----------------
ROOM = named("room", obj({"to_whom": S, "pair": S, "venting": S,
                          "about_her": enum("hush", "annoyed", "correct", "praise", "none"),
                          "open_ask": S, "ask_all": S, "mood": enum("笑", "得意", "烦", "难过", "平常"),
                          "mood_who": S, "why": S}))

JUDGE = named("choose", obj({"cands": arr(obj({"k": INT, "kind": enum("事实", "看法", "玩笑", "关心"), "bad": INT,
                                                "why": S, "score": INT})),
                             "best": INT}))

# 40.0 挑选多问一句排序：每句带了什么新东西，再从“群友最想接”排到“最不想接”（找毛病还是上面那一问）
JUDGE_RANK = named("choose_rank", obj({"cands": arr(obj({"k": INT, "adds": S})), "rank": arr(INT)}))

CRITIC = named("critic", obj({"kind": enum("事实", "看法", "玩笑", "关心"), "bad": BOOL, "which": INT, "why": S, "span": S}))
CRITIC_FIX = named("critic_fix", obj({"bad": BOOL, "which": INT, "why": S, "fix": S}))

LISTENER = named("listener", obj({"window": enum("now", "ok", "early", "never"), "until": S, "addressee": S,
                                  "issues": arr(S), "why": S}))


def quick_schema(acts) -> dict:
    return named("quick_judge", obj({"why": S, "act": enum(*acts)}))


# ---------------- strict 化、校验 ----------------
def strictify(schema: dict) -> dict:
    """OpenAI strict 模式的要求：每个 object 都 additionalProperties=false、所有字段都 required（可选的写成 | null）。"""
    s = copy.deepcopy(schema)

    def walk(x):
        if isinstance(x, dict):
            if x.get("type") == "object" and isinstance(x.get("properties"), dict):
                x.setdefault("additionalProperties", False)
                x["required"] = list(x["properties"])
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(s)
    return s


_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list,
          "null": type(None)}


def validate(v, schema: dict, path: str = "$") -> list[str]:
    """够用的 JSON Schema 校验（type / enum / properties / required / additionalProperties / items / anyOf）：返回毛病列表，空 = 合格。"""
    if "anyOf" in schema:
        errs = [validate(v, s, path) for s in schema["anyOf"]]
        return [] if any(not e for e in errs) else [f"{path}: 哪种都对不上（{errs[0][0] if errs[0] else ''}）"]
    t = schema.get("type")
    if t:
        ok = isinstance(v, _TYPES[t]) and not (t in ("integer", "number") and isinstance(v, bool))
        if not ok:
            return [f"{path}: 应该是 {t}，实际是 {type(v).__name__}"]
    if "enum" in schema and v not in schema["enum"]:
        return [f"{path}: {v!r} 不在 {schema['enum']} 里"]
    out: list[str] = []
    if t == "object":
        props = schema.get("properties") or {}
        for k in schema.get("required") or []:
            if k not in v:
                out.append(f"{path}.{k}: 缺了")
        if schema.get("additionalProperties") is False:
            out += [f"{path}.{k}: 多出来的" for k in v if k not in props]
        for k, s in props.items():
            if k in v:
                out += validate(v[k], s, f"{path}.{k}")
    elif t == "array" and "items" in schema:
        for i, x in enumerate(v):
            out += validate(x, schema["items"], f"{path}[{i}]")
    return out

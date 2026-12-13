"""39.0 JSON 结构（llm/schemas.py）和提示词里的格式说明对得上：提示词改了字段，这里会挂。"""
import json
import re

from aigroup.llm.schemas import (CRITIC, CRITIC_FIX, JUDGE, LISTENER, ROOM, plan_for, plan_schema, plan_shape,
                                 quick_schema, strictify, validate)

from conftest import FRIEND, _gc, _msg, _run


def _fields(fmt: str) -> list[str]:
    return re.findall(r'"([a-z_]+)":', fmt)


def test_plan_shape_matches_real_prompt(cfg, brain):
    gc, ob = _gc(cfg, brain, reply="哈哈哈真的假的", candidates=3, stickers=True)
    _run(gc, _msg(FRIEND, "阿王", "@满满 你周末干嘛去", 1, at=True))
    msgs = brain.llm.group_calls[-1]
    shape = plan_shape(msgs)
    assert shape == {"can_react": shape["can_react"], "ncand": 3, "sticker": True, "wenyan": False, "image": False}
    sch = plan_for(msgs)["schema"]
    text = "\n".join(m["content"] for m in msgs if isinstance(m.get("content"), str))
    fmt = text[text.index('{"think"'):text.index('"move"') + 7]
    assert [k for k in _fields(fmt) if k not in ("wait_for", "timeout")] == list(sch["properties"])
    # 听话的模型写出来的 JSON 合格式
    good = {"think": "他问我周末", "kind": "I1", "act": "say", "to": 1, "len": "short", "say": ["在家躺着"],
            "alt": [["睡觉"], ["不告诉你"]], "sticker": None, "next": None, "hold": None, "move": "回答"}
    if shape["can_react"]:
        good["react"] = None
    assert validate(good, strictify(sch)) == []
    bad = dict(good, act="maybe")
    assert validate(bad, sch)


def test_plan_shape_none_without_plan_json():
    assert plan_shape([{"role": "user", "content": "多条用 ||| 隔开"}]) is None


def test_plan_schema_variants_validate():
    sch = plan_schema(can_react=True, ncand=1, sticker=False, wenyan=True, image=True)["schema"]
    v = {"think": "", "kind": "S1", "act": "react", "to": None, "len": "short", "react": "大笑", "wy": None, "say": [],
         "next": {"wait_for": 3, "timeout": 60}, "hold": None, "move": "",
         "image": {"is": "一张猫图", "why": [{"guess": "炫耀", "conf": "高"}], "how": "夸猫"}}
    assert validate(v, sch) == []
    assert "alt" not in sch["properties"] and "sticker" not in sch["properties"]


def test_side_schemas_match_their_prompts():
    from aigroup.chat import checks, choose, listener, room

    def src(m):
        return open(m.__file__, encoding="utf-8").read().replace('\\"', '"')
    pairs = [(ROOM, room.ROOM_PROMPT), (LISTENER, src(listener)), (JUDGE, src(choose)), (CRITIC, src(checks)),
             (CRITIC_FIX, src(checks))]
    for sch, text in pairs:
        for k in sch["schema"]["properties"]:
            assert f'"{k}"' in text, (sch["name"], k)


def test_quick_schema_acts():
    from aigroup.chat.speak import JUDGE_ACTS
    sch = quick_schema(list(JUDGE_ACTS))["schema"]
    assert validate({"why": "在问", "act": "回答"}, sch) == [] and validate({"why": "", "act": "乱写"}, sch)


def test_strictify_requires_everything():
    s = strictify({"type": "object", "properties": {"a": {"type": "object", "properties": {"b": {"type": "string"}}}}})
    assert s["required"] == ["a"] and s["additionalProperties"] is False
    assert s["properties"]["a"]["required"] == ["b"] and s["properties"]["a"]["additionalProperties"] is False
    json.dumps(s)

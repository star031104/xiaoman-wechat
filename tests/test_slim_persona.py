"""43.1 瘦身版（persona_version = v4，默认不用）：系统提示真的短下来，字段、底线、“别碰”一样不少；不开的时候一个字不变。

12-24 量过：41.0 那版只收紧上限，8325 字只降到 6874——“怎么回”和“群里的人”两块一个字没少。
"""
import asyncio
import itertools
import json
from pathlib import Path

import pytest

from aigroup.chat import policy
from aigroup.chat.prompt import plan_format_slim
from aigroup.chat.social import tier_hint
from aigroup.llm import schemas
from aigroup.memory.people import _cut_recent, profile_line

from conftest import FRIEND, FRIEND2, GROUP, _gc

PERSONA = """---
name: 小满
ai_open: true
---

# 你是谁

{}

# 对话示例

## 被夸 | 厉害
他：小满厉害
小满：那可不
"""


def test_each_principle_has_a_short_way_to_say_it():
    long_, short = policy.speaker_text(), policy.speaker_text(short=True)
    assert len(short.splitlines()) == 4 and len(short) < 0.6 * len(long_)
    for k, p in enumerate(policy.PRINCIPLES):
        assert p["short"] and p["short"] in short.splitlines()[k] and p["speaker"] in long_.splitlines()[k]
    assert "带一样新东西" in short and "别揽功" in short and "一条只说一件事" in short
    assert policy.speaker_text("39", short=True) == policy.speaker_text("39")          # 39 版没有短的：照旧
    a, b = policy.skip_line(), policy.skip_line(short=True)
    assert len(b) < 0.75 * len(a) and "一定要回" in b and "有东西可加才说" in b and policy.skip_line("39", short=True) == policy.skip_line("39")


@pytest.mark.parametrize("ncand,stick", list(itertools.product((1, 2, 3), (True, False))))
def test_short_format_asks_for_the_same_fields(cfg, brain, ncand, stick):
    """字段是从提示词里的原话认的（schemas.plan_shape）：短的说明要认得出一样的字段，不然结构化输出会少一格。"""
    gc, ob = _gc(cfg, brain, candidates=ncand, stickers=stick)
    ob.can_react = False
    full = gc._plan_format(GROUP, brain.persona, True)
    slim = plan_format_slim(2, ncand, stick)
    shape = lambda t: schemas.plan_shape([{"role": "system", "content": t}])     # noqa: E731
    assert shape(slim) == shape(full) and len(slim) < 0.75 * len(full)
    keys = schemas.plan_schema(**shape(slim))
    names = json.dumps(keys, ensure_ascii=False)
    assert all(f'"{k}"' in slim for k in ("think", "kind", "act", "to", "len", "say", "next", "hold", "move")) and '"alt"' in (names if ncand > 1 else '"alt"')


def test_what_is_recent_survives_the_cut():
    v = "在学吹长笛，每周两节课；03-15 考过了四级；03-18 到 20 表妹来家里住；03-20 说要搬去顶楼、愁行李多；03-22 说想换个老师，问谁教得耐心"
    out = _cut_recent(v, 60)
    assert len(out) <= 62 and out.startswith("在学吹长笛") and "03-22" in out and "03-15" not in out and "…" in out
    assert _cut_recent("12-01 甲；12-02 乙；12-03 丙丙丙丙", 14) == "…；12-03 丙丙丙丙"              # 开头那句也是带日期的：不当总的留
    assert _cut_recent("短的不动；12-22 也不动", 60) == "短的不动；12-22 也不动" and _cut_recent("", 60) == ""
    long_last = _cut_recent("总的一句；12-22 " + "很长" * 60, 60)
    assert "12-22" in long_last and len(long_last) <= 64                                       # 最近那条自己就放不下：截短它


def test_lean_profile_keeps_the_no_go_list_whole():
    prof = {"印象": "嘴硬心软" * 30, "称呼": "王哥；同学叫他小王、阿星", "近况": "；".join(f"12-{d:02d} 做了一件挺长的事情" for d in range(1, 20)),
            "和你": "像损友：互相抬杠；" + "；".join(f"12-{d:02d} 你俩聊过一次" for d in range(1, 15)), "别碰": "感情；家里和钱；" + "某件不能提的事；" * 12}
    full = profile_line("小王", prof, "老朋友", "常在晚上出现")
    lean = profile_line("小王", prof, "老朋友", "常在晚上出现", lean=True)
    no_go = lambda t: t.split("别碰：")[1].split("；熟悉度")[0]                    # noqa: E731
    assert no_go(lean) == no_go(full) and len(lean) < 0.8 * len(full)
    assert "称呼：王哥；" in lean and "阿星" not in lean and "12-19" in lean and "熟悉度：老朋友" in lean
    assert profile_line("小王", prof, "老朋友", "") == profile_line("小王", dict(prof), "老朋友", "", lean=False)


def test_tier_hint_only_lists_what_is_there():
    assert tier_hint() == ("（熟悉度怎么相处：刚认识→客气点、多问两句；混熟了→可以开点小玩笑；挺熟→可以互损接梗；"
                           "很熟→随便损，也会主动关心；老朋友→最随便，也最在意他）")
    assert tier_hint(["- 甲：熟悉度：老朋友", "- 乙：不太熟（刚认识）"]) == "（熟悉度怎么相处：刚认识→客气点、多问两句；老朋友→最随便，也最在意他）"
    assert tier_hint(["- 甲：没写"]) == ""


def _system(cfg, brain, version):
    d = Path(cfg.root) / "persona"
    (d / "t.v2.md").write_text(PERSONA.format("原来那份。" + "说得很细。" * 60), encoding="utf-8")
    (d / "t.v4.md").write_text(PERSONA.format("瘦身的那份。"), encoding="utf-8")
    gc, _ = _gc(cfg, brain, max_bubbles=2, agent=False, persona_version=version, persona_v2_file="persona/t.v2.md", candidates=3)
    gc.ob.can_react = False                                                          # 微信不能给消息点表情
    gc._record(GROUP, FRIEND2, "小王", "周末去不去爬山", 5001)
    brain.db.conn.execute("UPDATE qq_profiles SET profile=? WHERE group_id=? AND user_id=?",
                          (json.dumps({"印象": "话少", "近况": "；".join(f"12-{x:02d} 忙一件事" for x in range(1, 25)), "别碰": "他的发际线"}, ensure_ascii=False),
                           GROUP, FRIEND2))
    brain.db.conn.commit()
    m = asyncio.run(gc.build_messages(GROUP, False, False, "小王", focus=[FRIEND]))
    return m, gc


def test_slim_version_is_really_shorter_and_keeps_the_floor(cfg, brain):
    from aigroup.chat.character import floor_text
    m2, _ = _system(cfg, brain, "v2")
    m4, gc = _system(cfg, brain, "v4")
    a, b = m2[0]["content"], m4[0]["content"]
    assert "原来那份" in a and "瘦身的那份" in b and gc.slim(GROUP)
    cut = lambda t: t.split("# 怎么看消息、怎么回")[1].split("# 关于")[0].split("# 日历")[0]      # noqa: E731
    assert len(cut(b)) < 0.72 * len(cut(a))                                          # 说明减了三成，字段一样多
    assert floor_text() in a and floor_text() in b                                   # 底线一个字不减
    assert "别碰：他的发际线" in a and "别碰：他的发际线" in b
    assert "12-24" in b.split("# 群里的人")[1] and policy.speaker_text() in a and policy.speaker_text(short=True) in b
    assert schemas.plan_shape(m2) == schemas.plan_shape(m4)                          # 两边要的字段一样


@pytest.mark.parametrize("version,plan,on", [("v2", {}, False), ("v2", {"slim_persona": "2999-01-01"}, False), ("v2", {"slim_persona": "2020-01-01"}, True),
                                             ("v2", {"slim_persona": True}, True), ("v1", {"slim_persona": True}, False), ("v4", {}, True)],
                         ids=["没排", "没到日子", "到日子了", "现在开", "旧人设不受影响", "自己选了 v4"])
def test_slim_version_can_wait_for_its_date(cfg, brain, version, plan, on):
    """排期 slim_persona：到日子自己换成短的那版；没到之前和现在一个字不差。"""
    base, _ = _system(cfg, brain, version)
    cfg["rollout"] = plan
    m, gc = _system(cfg, brain, version)
    assert gc.slim(GROUP) is on and gc.slim() is on
    assert ("瘦身的那份" in m[0]["content"]) is on
    if not on:
        assert m[0] == base[0]

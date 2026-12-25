"""45.0 群友说自己的事：他在场，比网上查到的准。

12-20 群友晒了刚考完那场的截图，没人问真假，她去“核实”，查的人把“2027 年度招生”和“2026 年 12 月考”当成两回事，
简报写着“前提不成立”“未查到明确辟谣”，程序又补一句“就说被辟谣了”，她说人家的截图是编的——其实是真的。"""
import asyncio

import pytest

from aigroup.agent import prompts as P
from aigroup.agent.mixin import brief_block, debunked

from conftest import FRIEND, GROUP, _gc
from test_tools_and_reminders import ToolLLM, call, msg

BASE = {"answer_points": ["该校从 2027 招生年度起改考统考"], "claims": [], "answer_short": "没查到原帖", "confidence": "high",
        "sources": [], "unknown": "", "conflict": [], "premise": "", "followups": [], "answerable": True, "verdict": {}}


@pytest.mark.parametrize("x,yes", [
    ("该校只从 2027 招生年度起才换成统考，两份卷子由不同单位命题；但未查到明确辟谣。", False),
    ("站内自承的局限（非第三方辟谣）：数据没有逐条核对过", False),
    ("官方未就“偷偷涨价”的争议公开回应，未经官方证实", False),
    ("有攻略称淡季 48 元、旺季 60 元，与官方公布的不符，以官方为准", False),
    ("目前没有发现“续航三天”的官方或第三方实测数据", False),
    ("推迟到明年是谣言", True),
    ("公司发言人否认了收购传闻", True),
    ("直播吧：俱乐部澄清，该选手没有退役", True),
])
def test_a_caveat_is_not_a_debunking(x, yes):
    """“反证”里真有人辟谣才让她说“被辟谣了”；保留意见另说一句别当成辟谣。"""
    d = {**BASE, "counter": [x]}
    assert debunked(d) is yes
    b = brief_block("这个说法是真的吗", d)
    assert ("就说被辟谣了" in b) is yes and ("辟谣 / 反证：" in b) is yes
    assert ("别说成“被辟谣了”" in b) is not yes


def test_his_own_business_is_his_to_tell():
    """每份简报都带着：他说的是自己的事就信他，对不上当好奇问一句；想一想那步也别为这种事去“核实”。"""
    b = brief_block("改考统考", BASE)
    assert "他在场" in b and "编的" in b
    r = P.ROUTER_SYSTEM
    assert "他自己的事" in r and "不去核实" in r
    assert "2027 年度" in P.RESEARCH_SYSTEM and "他自己的事" in P.RESEARCH_SYSTEM


@pytest.mark.parametrize("says,at,checks", [
    ("新卷子头一年，大家都在试水", False, False),
    ("这真的假的", False, True),
    ("你怎么看", True, True),
], ids=["没人问真假", "有人在问", "叫了她"])
def test_nobody_doubts_it_so_she_does_not_check(cfg, brain, says, at, checks):
    """没人叫她、也没人在问真假：想一想那步想去“核实”，也不去。截图里的字写着“真的假的”不算有人问。"""
    brain.llm = ToolLLM([msg(calls=[call("research", goal="核实这次大题是不是某校原题", type="source")])])
    gc, _ = _gc(cfg, brain, agent=True, agent_filler=False)
    went = []

    async def research(gid, goal, *a, **kw):
        went.append(goal)
        return "# 查到的资料"
    gc._agent_research = research
    gc._record(GROUP, FRIEND, "小王", "[图片：聊天截图：有人连发五条说这次大题是某校原题，底下问真的假的]", 1)
    gc._record(GROUP, FRIEND, "小王", says, 2)
    asyncio.run(gc.agent_think(GROUP, at, "小王", None))
    assert bool(went) is checks

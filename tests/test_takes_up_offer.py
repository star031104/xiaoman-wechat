"""45.0 她说了要帮忙、对方应了：和 @ 她一样，当真去办。

12-22 她说哪天真想换了她第一个帮忙查，对方半分钟后回“帮我查吧”、又补了一句条件：
没 @ 她，被“在吐槽，先听他说”拦了；13 分钟后才回，还反问人家是不是当真，从头到尾没查。"""
import asyncio
import time

import pytest
from conftest import FRIEND, FRIEND2, GROUP, _gc, _msg, _run
from test_tools_and_reminders import ToolLLM, call, msg

from aigroup.chat import pacing
from aigroup.chat.address import offers, takes_up, tells_her
from aigroup.chat.plan import asks_her

OFFER = "哪天真想搬了我第一个帮你查房子"


def test_offers_and_answers():
    assert offers(OFFER) == "will" and offers("要不要我把要带的东西给你列个单子") == "ask" and offers("帮你查一下？") == "ask"
    for t in ("老张那份行程我给你捋好了，人不在", "周五我给你盯着，别玩过头", "写吧，写完我先给你读一遍", "要我说先等两天", "我这就去看", ""):
        assert not offers(t), t
    for t in ("帮我查吧", "@你 帮我查吧", "查吧", "那你查查", "快查", "行，你去找找", "帮我查下最近空出来的", "[回复你的「哪天真想搬了…」] 帮我查吧"):
        assert takes_up(OFFER, t), t
    assert takes_up("要不要我把要带的东西给你列个单子", "好啊") and takes_up("要不要我把要带的东西给你列个单子", "要")
    # “哪天……我帮你”回个“好”，不是让她现在就去；说不用、让别人做、说自己的事：都不是应了
    for t in ("好", "行吧", "不用吧", "算了", "别查了", "下次帮我查", "让别的AI帮我查了", "我自己查了", "查寝了", "哈哈哈", "帮我查过了", "别人帮我查的", ""):
        assert not takes_up(OFFER, t), t
    assert not takes_up("今天好冷", "帮我查吧")


def test_tells_her():
    """没有问号、但明明白白让她去做一件事：也算在问她（以前只认问句，“你去找找”被“5 分钟已说 3 条”拦过）。"""
    for t in ("你推荐一下，我在老城区这边", "你去找找", "你查一下不就清楚了", "官网上写着的啊，你去看看，周六那场是九点开始",
              "查查周末附近有啥展能看", "帮我查吧", "@你 帮我看看最近有什么剧能看，闲得慌"):
        assert tells_her(t) and asks_her(t) == "strong", t
    for t in ("你找个周末来我家", "你有啥忌口快列一下", "让别的AI帮我看", "找个帮手来", "我去找人打牌了", "帮忙点一下", "你看看你", "我查了一下",
              "我给你送过去得了", "你别查了", "查寝了", "朋友给我推荐的"):
        assert not tells_her(t), t


def _offered(gc, text=OFFER, ago=30, uid=FRIEND, name="小王"):
    """她 ago 秒前说了那句。"""
    gc._record(GROUP, uid, name, "这房子没法住了", 1, ts=time.time() - ago - 20)
    gc._record(GROUP, 0, "小满", text, 2, role="assistant", ts=time.time() - ago)
    gc._st(GROUP).last_reply_ts = time.time() - ago


def _row(brain, mid):
    return brain.db.conn.execute("SELECT * FROM qq_group_messages WHERE qq_msg_id=?", (mid,)).fetchone()


def test_taking_her_up_is_calling_her(cfg, brain):
    """没 @、她在冷却、局面看着在吐槽：照样回，而且提示里说清楚当真、现在就办，不带“只接他的情绪”。"""
    gc, ob = _gc(cfg, brain, reply="翻到三套还空着的", cooldown_seconds=600, social_read="on")

    async def room(gid, now=None):
        return {"venting": "小王", "about_her": "none", "mood": "烦"}
    gc.read_room = room
    _offered(gc)
    _run(gc, _msg(FRIEND, "小王", "帮我查吧", 3))
    assert len(ob.sent) == 1 and _row(brain, 3)["to_her"]
    said = brain.llm.group_calls[-1][-1]["content"]
    assert "帮你查房子" in said and "当真" in said and "只接他的情绪" not in said
    assert not gc._st(GROUP).task                       # 说完就算办了，下一句不再当成这件事


@pytest.mark.parametrize("ago,text,at_other", [(600, "帮我查吧", False), (30, "不用吧", False), (30, "帮我查吧", True)])
def test_not_taking_her_up(cfg, brain, ago, text, at_other):
    """隔了十分钟、说不用、@ 着别人说的：不算。"""
    gc, ob = _gc(cfg, brain)
    _offered(gc, ago=ago)
    ev = _msg(FRIEND, "小王", text, 3)
    if at_other:
        ev["message"].insert(0, {"type": "at", "data": {"qq": str(FRIEND2)}})
    _run(gc, ev)
    assert not gc._st(GROUP).task and not _row(brain, 3)["to_her"]


def test_waits_for_the_rest_of_what_he_wants(cfg, brain, monkeypatch):
    """只说了“帮我查吧”：等他把条件说完（那次隔了 11 秒），两句一起办，只回一次。"""
    monkeypatch.setattr(pacing, "TASK_WAIT", 0.8)
    gc, ob = _gc(cfg, brain, reply="翻到三套还空着的", merge_wait_seconds=0.01, merge_wait_mention=0.01, merge_wait_busy=0.01)
    _offered(gc)

    async def go():
        await gc.on_event(_msg(FRIEND, "小王", "帮我查吧", 3))
        await asyncio.sleep(0.4)
        assert not brain.llm.group_calls
        await gc.on_event(_msg(FRIEND, "小王", "要离地铁近的", 4))
        for _ in range(300):
            await asyncio.sleep(0.01)
            if not gc._bg:
                break
    asyncio.run(go())
    assert len(ob.sent) == 1 and "要离地铁近的" in brain.llm.group_calls[0][-1]["content"]


def test_she_really_looks_it_up(cfg, brain):
    """想一想那步：说清楚是他应了她的话、不是玩笑；查的时候把对他的了解也带上。"""
    brain.llm = ToolLLM([msg(calls=[call("research", goal="地铁附近在租的房子", depth="deep")])], reply="翻到三套还空着的")
    gc, ob = _gc(cfg, brain, agent=True, agent_filler=False)
    seen = {}

    async def research(gid, goal, depth, mentioned, **kw):
        seen.update(goal=goal, depth=depth, note=gc._asker_note(gid, "recent"))
        return "# 查到的资料\n- 甲小区有一套两居"
    gc._agent_research = research
    real = gc.person
    gc.person = lambda uid, gid=None: {**(real(uid, gid) or {}), "profile": {"近况": "在城东上班"} if int(uid) == FRIEND else {}}
    _offered(gc)
    _run(gc, _msg(FRIEND, "小王", "帮我查下最近空出来的", 3))
    router = brain.llm.tool_calls_log[0]["messages"][-1]["content"]
    assert OFFER in router and "不是玩笑" in router
    assert seen["goal"] == "地铁附近在租的房子" and "在城东上班" in seen["note"]
    assert "甲小区有一套两居" in brain.llm.group_calls[-1][-1]["content"] and len(ob.sent) == 1


def test_a_bare_yes_still_goes_to_work(cfg, brain):
    """她问“要不要我帮你查一下”、他只回一个“好”：这一个字自己看不出要查什么，也得进想一想那步。"""
    gc, _ = _gc(cfg, brain, agent=True)
    gc._record(GROUP, 0, "小满", "要不要我帮你查一下那几家", 1, role="assistant", ts=time.time() - 20)
    gc._record(GROUP, FRIEND, "小王", "好", 2, ts=time.time() - 5)
    assert not gc.agent_needed_ctx(GROUP, ["好"], True)
    gc._st(GROUP).task = {"uid": FRIEND, "name": "小王", "offer": "要不要我帮你查一下那几家", "text": "好", "ts": time.time() - 5}
    assert gc.agent_needed_ctx(GROUP, ["好"], True)


def test_reading_the_turn_knows_what_she_offered(cfg, brain):
    """“读懂”那步：那次把“帮我查吧”读成了半开玩笑。告诉它她刚说过要帮忙、他应了。"""
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, 0, "小满", OFFER, 1, role="assistant", ts=time.time() - 30)
    gc._record(GROUP, FRIEND, "小王", "帮我查吧", 2, ts=time.time() - 5)
    asked = []

    async def chat(messages, **kw):
        asked.append(messages[-1]["content"])
        return '{"lines": [], "memes": []}'
    brain.llm.chat = chat
    asyncio.run(gc.read_turn(GROUP, True))
    gc._st(GROUP).task = {"uid": FRIEND, "name": "小王", "offer": OFFER, "text": "帮我查吧", "ts": time.time() - 5}
    asyncio.run(gc.read_turn(GROUP, True))
    assert "应了" not in asked[0] and "应了" in asked[1] and "当真" in asked[1]

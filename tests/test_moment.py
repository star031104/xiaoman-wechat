"""41.0 这一刻要哪种回应（chat/moment.py）：各种时候这一轮最多发几条。"""
import asyncio
import json
import time

from aigroup.chat.moment import CHAT_NOTE, KINDS, read
from aigroup.chat.turn import Turn

from conftest import FRIEND, GROUP, _gc


def test_kinds_and_caps():
    assert read(mentioned=False).kind == "chat" and read(mentioned=False).bubbles == 1
    assert read(mentioned=False).note == CHAT_NOTE
    assert read(mentioned=False, room={"venting": "老张"}) .kind == "comfort"
    assert read(mentioned=False, room={"mood": "难过"}).bubbles == 1
    assert read(mentioned=False, room={"mood": "笑"}).kind == "chat"
    m = read(mentioned=False, room={"ask_all": "你们觉得哪个好看"}, max_bubbles=3)
    assert (m.kind, m.bubbles, m.note) == ("open", 2, "")
    assert read(mentioned=False, asked=True, max_bubbles=1).bubbles == 1         # 不超过小屋里的“一次最多几条”
    assert read(mentioned=False, own=True, max_bubbles=3).kind == "own"
    assert read(mentioned=True, max_bubbles=3) == read(mentioned=True, max_bubbles=3, fresh=False)
    assert (read(mentioned=True, max_bubbles=3).kind, read(mentioned=True, max_bubbles=3).bubbles) == ("called", 2)
    m = read(mentioned=True, fresh=True, max_bubbles=2, answer_bubbles=3)
    assert (m.kind, m.bubbles) == ("asked", 3)
    assert read(mentioned=True, fresh=True, brief_asked=False, max_bubbles=2).kind == "called"
    assert read(mentioned=False, fresh=True, asked=True, max_bubbles=3).bubbles == 2    # 没 @ 她：查完也只给两条
    m = read(mentioned=False, deep=True, max_bubbles=2, deep_bubbles=4)
    assert (m.kind, m.bubbles) == ("deep", 4)
    assert read(mentioned=True, may_ignore=True, fresh=True).bubbles == 1
    assert set(KINDS) >= {read(mentioned=a, fresh=b, own=c).kind for a in (0, 1) for b in (0, 1) for c in (0, 1)}


def test_off_is_40x():
    """moment_caps 关掉：和 40.x 一样，只有被叫去查、交调研结果能多发。"""
    assert read(mentioned=False, on=False, max_bubbles=2) .bubbles == 2
    assert read(mentioned=False, on=False, max_bubbles=2).kind == ""
    assert read(mentioned=True, on=False, fresh=True, max_bubbles=2, answer_bubbles=3).bubbles == 3
    assert read(mentioned=True, on=False, fresh=True, brief_asked=False, max_bubbles=2).bubbles == 2
    assert read(mentioned=False, on=False, deep=True, max_bubbles=2, deep_bubbles=4).bubbles == 4
    assert read(mentioned=True, on=False, may_ignore=True, max_bubbles=3).bubbles == 1
    assert read(mentioned=False, on=False).note == ""


def _turn(gc, **kw):
    tn = Turn(gid=GROUP, mentioned=kw.pop("mentioned", False), owner_spoke=False, trigger=None, who="", **kw)
    tn.st = gc._st(GROUP)
    return tn


def test_moment_of_reads_room_cache(cfg, brain):
    gc, _ = _gc(cfg, brain, max_bubbles=3)
    assert gc.moment_of(_turn(gc)).kind == "chat"
    gc._st(GROUP).__dict__["room"] = {"last": 1, "d": {"ask_all": "有人懂吗"}, "ts": time.time()}
    assert gc.moment_of(_turn(gc)).kind == "open"
    gc._st(GROUP).__dict__["room"]["ts"] = time.time() - 600          # 局面判断是十分钟前的：不算数
    assert gc.moment_of(_turn(gc)).kind == "chat"
    assert gc.moment_of(_turn(gc, why="冒泡")).kind == "own"
    assert gc.moment_of(_turn(gc, must=True)).kind == "own"
    from aigroup.chat.speak import DEEP_BRIEF, FRESH_BRIEF
    assert gc.moment_of(_turn(gc, mentioned=True, web=f"# {FRESH_BRIEF}：x")).bubbles == 3
    assert gc.moment_of(_turn(gc, web=f"# {DEEP_BRIEF}：x")).kind == "deep"


def test_unprompted_reply_is_one_bubble(cfg, brain):
    """没人叫她：模型写了两条也只发一条（合成一条），提示词里有那句“只发一条”。"""
    gc, fake = _gc(cfg, brain, max_bubbles=3, moment_caps=True)
    brain.llm.reply = json.dumps({"act": "say", "kind": "I2", "len": "mid", "say": ["这家我去过", "汤头确实可以"]},
                                 ensure_ascii=False)
    gc._record(GROUP, FRIEND, "老张", "楼下新开的那家面馆还行", 1, ts=time.time() - 3)
    assert asyncio.run(gc.speak(GROUP, mentioned=False, owner_spoke=False, trigger=None, who="")) is True
    assert len(fake.sent) == 1 and "汤头" in str(fake.sent[0])
    assert CHAT_NOTE in brain.llm.group_calls[-1][-1]["content"]


def test_unprompted_two_bubbles_when_off(cfg, brain):
    gc, fake = _gc(cfg, brain, max_bubbles=3, moment_caps=False)
    brain.llm.reply = json.dumps({"act": "say", "kind": "I2", "len": "mid", "say": ["这家我去过", "汤头确实可以"]},
                                 ensure_ascii=False)
    gc._record(GROUP, FRIEND, "老张", "楼下新开的那家面馆还行", 1, ts=time.time() - 3)
    assert asyncio.run(gc.speak(GROUP, mentioned=False, owner_spoke=False, trigger=None, who="")) is True
    assert len(fake.sent) == 2
    assert CHAT_NOTE not in brain.llm.group_calls[-1][-1]["content"]

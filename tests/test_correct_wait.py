"""42.0 纠错先等（排期里的 correct_wait）：她自己想插进去纠正别人说错的事，先放进等等队列；有人先纠正了就不说，没人纠再说。
没到日子、被叫到、被问到，都和以前一样直接说。"""
import asyncio
import json
import time

import pytest

from conftest import FRIEND, FRIEND2, GROUP, _gc


def _plan(move, say):
    return json.dumps({"act": "say", "kind": "I2", "to": 1, "len": "short", "move": move, "say": [say]}, ensure_ascii=False)


def _setup(cfg, brain, plan):
    cfg["rollout"] = plan
    gc, ob = _gc(cfg, brain, cooldown_seconds=0, self_score=False, check_answered="off")
    gc._record(GROUP, FRIEND, "老张", "这游戏是暴雪做的吧", 1)
    return gc, ob


def _speak(gc, brain, move="纠正", say="不是暴雪，是拳头做的", **kw):
    brain.llm.reply = _plan(move, say)
    return asyncio.run(gc.speak(GROUP, mentioned=kw.pop("mentioned", False), owner_spoke=False, trigger=1, who="老张", **kw))


@pytest.mark.parametrize("plan", [{}, {"correct_wait": "2999-01-01"}], ids=["没排", "还没到日子"])
def test_before_the_date_she_corrects_right_away(cfg, brain, plan):
    gc, ob = _setup(cfg, brain, plan)
    assert _speak(gc, brain) and ob.sent and gc._st(GROUP).pitch is None


def test_after_the_date_an_unasked_correction_waits(cfg, brain):
    gc, ob = _setup(cfg, brain, {"correct_wait": True})
    assert not _speak(gc, brain) and not ob.sent
    pt = gc._st(GROUP).pitch
    assert pt and pt["correct"] and pt["say"] == ["不是暴雪，是拳头做的"] and "先等等看有没有人纠正" in pt["why"]
    assert gc.pitch_stats(GROUP).get("queued_correct") == 1


def test_called_or_other_moves_do_not_wait(cfg, brain):
    gc, ob = _setup(cfg, brain, {"correct_wait": True})
    assert _speak(gc, brain, mentioned=True) and ob.sent and gc._st(GROUP).pitch is None      # 被叫到：直接说
    gc2, ob2 = _setup(cfg, brain, {"correct_wait": True})
    assert _speak(gc2, brain, move="接梗", say="那会儿我还在上小学呢") and ob2.sent and gc2._st(GROUP).pitch is None


def test_someone_else_corrects_first_then_she_stays_quiet(cfg, brain):
    gc, ob = _setup(cfg, brain, {"correct_wait": True})
    assert not _speak(gc, brain)
    st = gc._st(GROUP)
    st.pitch["ts"] = time.time() - 90                                                        # 过了一分半
    gc._record(GROUP, FRIEND2, "小王", "不是吧，不是暴雪，是拳头做的啊", 2, ts=time.time() - 60)
    assert asyncio.run(gc.pitch_tick(GROUP, st)) is True and st.pitch is None and not ob.sent
    assert gc.pitch_stats(GROUP).get("dropped_taken") == 1


def test_nobody_corrects_so_she_says_it_later(cfg, brain):
    gc, ob = _setup(cfg, brain, {"correct_wait": True})
    assert not _speak(gc, brain)
    st = gc._st(GROUP)
    st.pitch["ts"] = time.time() - 90
    assert asyncio.run(gc.pitch_tick(GROUP, st)) is False and st.pitch            # 一分半、还没人说话：再等等（最多等到 3 分钟）
    st.pitch["ts"] = time.time() - 200
    brain.llm.reply = _plan("纠正", "不是暴雪，是拳头做的")
    asyncio.run(gc.pitch_tick(GROUP, st))
    assert st.pitch is None and ob.sent and "拳头" in str(ob.sent[-1])                        # 放着的那句再说时不会又被放回去

"""45.0 图（视频、链接、语音）还在看的时候，同一个人又说了话：等看完再接，一次说完。

12-24 09:19 发了张图、紧接着问“好看不”：文字先进来，她没看到图就接了一句不相干的，图看完 8 秒后又答了一遍。
11-28 13:32 问“这又是什么活动”，图 5 秒后才看完，她把一小时前别人那张图讲了一遍。"""
import asyncio
import time

import pytest
from conftest import FRIEND, FRIEND2, GROUP, _gc, _msg

from aigroup.chat import pacing


def _pic(uid, name, mid):
    return {"post_type": "message", "message_type": "group", "group_id": GROUP, "user_id": uid, "message_id": mid,
            "sender": {"card": name}, "message": [{"type": "image", "data": {"url": "https://x/a.jpg"}}]}


def _seeing(cfg, brain, secs=0.5, line="一件白色羽绒服", llm_secs=0.0, **g):
    """看一张图要 secs 秒；写一句要 llm_secs 秒。返回 (gc, ob, 她每次想的时候看到的提示词)。"""
    gc, ob = _gc(cfg, brain, reply="白的好看", see_images=True, critic_mode="off", **g)
    brain.llm.vision = True
    real = brain.llm.chat

    async def chat(messages, **kw):
        await asyncio.sleep(llm_secs)
        return await real(messages, **kw)
    brain.llm.chat = chat

    async def see(url, who="群友", gid=None, uid=None, ctx=None, quick=False):
        await asyncio.sleep(secs)
        return {"status": "ok", "line": line, "info": {"kind": "照片", "gist": line}, "hash": "h", "ocr": "", "layout": [], "thumb": False, "model": ""}
    gc._see = see
    return gc, ob, brain.llm.group_calls


def _play(gc, *steps):
    """像微信那边一样：每条消息各自处理（不等上一条看完图）。steps = [(第几秒, 消息), …]。"""
    async def go():
        t0 = time.time()
        for at, ev in steps:
            await asyncio.sleep(max(0.0, t0 + at - time.time()))
            gc._spawn(gc.on_event(ev))
        for _ in range(400):
            await asyncio.sleep(0.01)
            if not gc._bg:
                break
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
    asyncio.run(go())


def test_question_waits_for_his_own_picture(cfg, brain):
    """先发图、紧接着问“好看不”：等图看完再回，只回一次，回的时候看得到图。"""
    gc, ob, calls = _seeing(cfg, brain)
    _play(gc, (0, _pic(FRIEND, "小王", 1)), (0.05, _msg(FRIEND, "小王", "好看不", 2, at=True)))
    assert len(ob.sent) == 1 and len(calls) == 1
    assert "一件白色羽绒服" in calls[0][-1]["content"]


def test_not_called_also_waits(cfg, brain):
    """没 @ 她也一样（12-24 那次就没 @）：看完图之前不开口，不会一张图答两遍。"""
    gc, ob, calls = _seeing(cfg, brain, talkativeness=1.0, cooldown_seconds=0)
    _play(gc, (0, _pic(FRIEND, "小王", 1)), (0.05, _msg(FRIEND, "小王", "你们看好看不", 2)))
    assert all("一件白色羽绒服" in c[-1]["content"] for c in calls) and len(ob.sent) <= 1


@pytest.mark.parametrize("seen", ["写完之前", "写完之后"])
def test_picture_comes_while_she_is_writing(cfg, brain, seen):
    """先问、图过一会儿才发：她已经在写了。写完时图还没看完就等；已经看完了，也得带着图重新想——还是只回一次。"""
    gc, ob, calls = _seeing(cfg, brain)
    write = brain.llm.chat

    async def chat(messages, **kw):                      # 她刚开始写，图就到了
        if "最近的群聊记录" in messages[-1]["content"] and not calls:
            pic = gc._spawn(gc.on_event(_pic(FRIEND, "小王", 2)))
            await (pic if seen == "写完之前" else asyncio.sleep(0.01))
        return await write(messages, **kw)
    brain.llm.chat = chat
    _play(gc, (0, _msg(FRIEND, "小王", "你看这个好看不", 1, at=True)))
    assert len(ob.sent) == 1
    assert "一件白色羽绒服" in calls[-1][-1]["content"] and "一件白色羽绒服" not in calls[0][-1]["content"]


def test_short_question_about_someone_elses_picture_waits(cfg, brain):
    """老张发图、小王问“这是哪”：问的就是那张图，也等。"""
    gc, ob, calls = _seeing(cfg, brain, line="一座石桥")
    _play(gc, (0, _pic(FRIEND2, "老张", 1)), (0.05, _msg(FRIEND, "小王", "这是哪", 2, at=True)))
    assert len(ob.sent) == 1 and "一座石桥" in calls[0][-1]["content"]


def test_someone_elses_picture_does_not_delay_a_real_question(cfg, brain):
    """老张顺手发的图没看完，小王 @ 她问别的：不为那张图等。"""
    gc, ob, calls = _seeing(cfg, brain, secs=1.0)
    _play(gc, (0, _pic(FRIEND2, "老张", 1)), (0.05, _msg(FRIEND, "小王", "小满你昨天说的那家店几点关门来着我想带人过去", 2, at=True)))
    assert calls and "一件白色羽绒服" not in calls[0][-1]["content"]


def test_gives_up_when_it_takes_too_long(cfg, brain, monkeypatch):
    """图一直看不完：最多等这么久，照常回。"""
    monkeypatch.setattr(pacing, "LOOK_WAIT", 0.3)
    gc, ob, calls = _seeing(cfg, brain, secs=1.5)
    _play(gc, (0, _pic(FRIEND, "小王", 1)), (0.05, _msg(FRIEND, "小王", "好看不", 2, at=True)))
    assert calls and "一件白色羽绒服" not in calls[0][-1]["content"]


def test_nothing_left_behind(cfg, brain):
    """看完、没看成、空消息：都不留在“正在看”里。"""
    gc, ob, calls = _seeing(cfg, brain, secs=0.05)
    _play(gc, (0, _pic(FRIEND, "小王", 1)))
    assert not gc._st(GROUP).looking

    async def broken(*a, **k):
        raise RuntimeError("看不了")
    gc._see = broken
    _play(gc, (0, _pic(FRIEND, "小王", 2)))
    assert not gc._st(GROUP).looking
    gc._st(GROUP).looking["x"] = (FRIEND, time.time() - pacing.LOOK_WAIT - 1)          # 处理到一半断掉的：过了时间不算，下一张图来的时候清掉
    assert not gc.looking_at(GROUP, {FRIEND})
    _play(gc, (0, _pic(FRIEND, "小王", 3)))
    assert not gc._st(GROUP).looking


def test_several_pictures_one_answer(cfg, brain):
    """连着三张图再问一句：都看完了一起回，只回一次。"""
    gc, ob, calls = _seeing(cfg, brain, secs=0.4)
    _play(gc, (0, _pic(FRIEND, "小王", 1)), (0.1, _pic(FRIEND, "小王", 2)), (0.2, _pic(FRIEND, "小王", 3)),
          (0.25, _msg(FRIEND, "小王", "选哪件", 4, at=True)))
    assert len(ob.sent) == 1 and calls[-1][-1]["content"].count("一件白色羽绒服") >= 3


def test_points_at():
    for t in ("好看不", "@你 这是哪", "咋样", "看看", "[回复别人的「[图片]」] 这啥"):
        assert pacing.points_at(t), t
    for t in ("我到家了", "", "[图片]", "下周末要不要一起去那家新开的火锅店吃饭"):
        assert not pacing.points_at(t), t

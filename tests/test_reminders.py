"""42.1 提醒：都能看，只有设的人、被提醒的本人和管理员能取消。别人说“取消提醒”，她不动，也不说成已经取消了。"""
import asyncio
import time

import pytest

from conftest import FRIEND, FRIEND2, GROUP, OWNER, _gc, _msg, _run
from test_tools_and_reminders import ToolLLM, call, msg

THIRD = 77777


def _later(minutes):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + minutes * 60))


def _set(gc, what, who, uid, name, minutes=60, **kw):
    s = gc.remind_set(GROUP, {"when": _later(minutes), "what": what, "for_who": who, **kw}, uid, name)
    assert "记下了" in s, s
    return gc.plans(GROUP)[-1]["id"] if len(gc.plans(GROUP)) == 1 else max(p["id"] for p in gc.plans(GROUP))


@pytest.fixture
def gc(cfg, brain):
    g, _ = _gc(cfg, brain)
    for i, (u, n) in enumerate(((FRIEND, "小王"), (FRIEND2, "阿杰"), (THIRD, "老周"), (OWNER, "群主"))):
        g._record(GROUP, u, n, "在", i + 1)
    return g


def _open(gc):
    return {p["id"]: p["what"] for p in gc.plans(GROUP)}


def test_only_setter_target_and_admin_can_cancel(gc):
    pid = _set(gc, "交作业", "阿杰", FRIEND, "小王")                        # 小王让她提醒阿杰
    said = gc.remind_cancel(GROUP, {"id": pid}, THIRD)
    assert "没取消" in said and "小王" in said and "别说成已经取消" in said and pid in _open(gc)      # 老周说取消：不动
    assert "没取消" in gc.remind_cancel(GROUP, {"what": "作业"}, THIRD) and pid in _open(gc)          # 换个说法也一样
    assert "没取消" in gc.remind_cancel(GROUP, {"id": pid}, 0) and pid in _open(gc)                    # 不知道是谁说的：不动
    assert "取消了" in gc.remind_cancel(GROUP, {"id": pid}, FRIEND) and _open(gc) == {}                # 设的人
    for who in (FRIEND2, OWNER):                                                                       # 被提醒的本人、管理员
        pid = _set(gc, "交作业", "阿杰", FRIEND, "小王")
        assert "取消了" in gc.remind_cancel(GROUP, {"id": f"#{pid}"}, who) and _open(gc) == {}
    gc.g["admins"] = [THIRD]
    pid = _set(gc, "交作业", "阿杰", FRIEND, "小王")
    assert "取消了" in gc.remind_cancel(GROUP, {"id": pid}, THIRD)


def test_picks_the_one_he_may_cancel(gc):
    a = _set(gc, "开会", "我", FRIEND, "小王", 30)
    b = _set(gc, "开会", "我", FRIEND2, "阿杰", 90)
    assert "取消了" in gc.remind_cancel(GROUP, {"what": "开会"}, FRIEND2)       # 两条都叫“开会”：取消的是他自己那条，不是更早到点的小王那条
    assert _open(gc) == {a: "开会"} and b not in _open(gc)


def test_whole_group_reminder_belongs_to_the_setter(gc):
    pid = _set(gc, "开黑", "大家", FRIEND, "小王")
    assert "没取消" in gc.remind_cancel(GROUP, {"what": "开黑"}, FRIEND2) and pid in _open(gc)
    assert "取消了" in gc.remind_cancel(GROUP, {"what": "开黑"}, FRIEND)


def test_repeating_reminder_keeps_its_owner(gc):
    _set(gc, "吃药", "阿杰", FRIEND, "小王", repeat="daily")
    p = gc.plans(GROUP)[0]
    gc.set_plan(p["id"], "done")
    gc._plan_repeat({**p, "due": time.time() - 5})                          # 到点提醒过一次以后，自动排的下一次
    nxt = gc.plans(GROUP)[0]
    assert nxt["asker_uid"] == FRIEND and "没取消" in gc.remind_cancel(GROUP, {"what": "吃药"}, THIRD)
    assert "取消了" in gc.remind_cancel(GROUP, {"what": "吃药"}, FRIEND)


def test_old_rows_only_have_the_name(gc):
    """42.1 以前设的提醒只记了名字：名字对得上的算他设的。"""
    pid = _set(gc, "交作业", "阿杰", FRIEND, "小王")
    gc.db.conn.execute("UPDATE qq_plans SET asker_uid=NULL")
    assert "没取消" in gc.remind_cancel(GROUP, {"id": pid}, THIRD)
    assert "取消了" in gc.remind_cancel(GROUP, {"id": pid}, FRIEND)


def test_plans_picked_from_chat(gc):
    """从聊天里整理出来的约定没有谁“设”过：说的是大家的事，谁说不办了都算；说的是某个人的事，只有他自己和管理员。"""
    ins = "INSERT INTO qq_plans(group_id, user_id, who, what, due, created, source) VALUES (?,?,?,?,?,?,'digest')"
    t = time.time() + 3600
    a = gc.db.conn.execute(ins, (GROUP, 0, "", "周五打球", t, t)).lastrowid
    b = gc.db.conn.execute(ins, (GROUP, FRIEND, "小王", "周六面试", t, t)).lastrowid
    assert "取消了" in gc.remind_cancel(GROUP, {"id": a}, THIRD)
    said = gc.remind_cancel(GROUP, {"id": b}, THIRD)
    assert "没取消" in said and "小王自己的事" in said
    assert "取消了" in gc.remind_cancel(GROUP, {"id": b}, FRIEND)


def test_everyone_can_see_the_list(gc):
    _set(gc, "交作业", "阿杰", FRIEND, "小王")
    s = gc.remind_list(GROUP)
    assert "交作业" in s and "提醒阿杰" in s and "小王设的" in s


def test_end_to_end_the_asker_is_whoever_said_it(cfg, brain):
    """整条路走一遍：判断层想取消，按“这句话是谁说的”核对，不按模型说的算。"""
    gc, _ = _gc(cfg, brain, agent=True)
    _run(gc, _msg(FRIEND, "小王", "随便聊聊", 1))
    pid = _set(gc, "交作业", "我", FRIEND, "小王")
    brain.llm = ToolLLM([msg(calls=[call("reminder_cancel", what="交作业", id=pid)])])
    _run(gc, _msg(FRIEND2, "阿杰", "把小王那个提醒取消了吧", 2))
    block = asyncio.run(gc.agent_think(GROUP, True, "阿杰", 2))
    assert "没取消" in block and pid in _open(gc)
    brain.llm.script = [msg(calls=[call("reminder_cancel", what="交作业", id=pid)])]
    _run(gc, _msg(FRIEND, "小王", "提醒取消了吧", 3))
    block = asyncio.run(gc.agent_think(GROUP, True, "小王", 3))
    assert "取消了提醒" in block and _open(gc) == {}


def test_erasing_a_person_leaves_reminders_others_set(gc):
    from aigroup.memory.forget import forget_person
    _set(gc, "交作业", "阿杰", FRIEND, "小王")                                # 小王设的、提醒阿杰的
    forget_person(gc.db, FRIEND)
    p = gc.plans(GROUP)[0]
    assert (p["asker"], p["asker_uid"], p["who"]) == ("", None, "阿杰")       # 提醒留着（是阿杰的事），只是不记是谁设的
    assert "没取消" in gc.remind_cancel(GROUP, {"what": "交作业"}, THIRD) and "取消了" in gc.remind_cancel(GROUP, {"what": "交作业"}, FRIEND2)

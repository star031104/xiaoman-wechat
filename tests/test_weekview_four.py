"""41.0 周报的四个数、连发、口径换版以后均分怎么算（eval/weekview.py）；复核打分的校验。"""
import json
import time

from aigroup.eval import weekview as W

from conftest import FRIEND, GROUP, _gc


def _say(gc, text, ts, role="assistant", uid=0, to_her=False):
    return gc._record(GROUP, uid or (10001 if role == "assistant" else FRIEND), "她" if role == "assistant" else "老张", text,
                      int(ts) % 100000, role=role, ts=ts, to_her=to_her)


def _score(gc, mid, score, rubric, adds=None, tags=""):
    gc.db.conn.execute("INSERT INTO qq_human_score(trace, group_id, said, context, score, ts, src, tags, better, pick, msg_id, rubric, adds) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (f"msg:{mid}", GROUP, "x", "", score, time.time(), "claude-review", tags,
                                                               "", "", mid, rubric, adds))
    gc.db.conn.commit()


def test_quality_only_counts_latest_rubric(cfg, brain):
    from aigroup.memory.review import ensure_schema
    gc, _ = _gc(cfg, brain)
    ensure_schema(gc.db.conn)
    now = time.time()
    a, b, c = (_say(gc, f"第 {i} 句", now - 300 + i * 60) for i in range(3))
    _score(gc, a, 4, "39.0", 0)
    _score(gc, b, 3, "40.0", 0)
    _score(gc, c, 5, "40.0", 3)
    q = W.quality(gc.db, GROUP, now - 3600, now + 1)
    assert (q["rubric"], q["scored"], q["other"], q["avg"]) == ("40.0", 2, 1, 4.0)
    assert q["adds_avg"] == 1.5 and q["adds_zero"] == 1
    old = W.quality(gc.db, GROUP, now - 3600, now - 270)                 # 只有按旧口径打的那一句
    assert (old["rubric"], old["scored"], old["avg"]) == ("39.0", 1, 4.0)


def test_bursts_counts_runs(cfg, brain):
    gc, _ = _gc(cfg, brain)
    t = time.time() - 3000
    _say(gc, "在吗", t, role="user")
    for i, x in enumerate(("一", "二", "三")):                           # 连着三条
        _say(gc, x, t + 10 + i * 20)
    _say(gc, "哈哈", t + 100, role="user")
    _say(gc, "四", t + 110)                                              # 一条
    _say(gc, "五", t + 110 + 400)                                        # 隔了 400 秒：另一串
    _say(gc, "行", t + 600, role="user")
    _say(gc, "六", t + 610)
    _say(gc, "七", t + 630)                                              # 两条
    b = W.bursts(gc.db, GROUP, t - 1, t + 3000)
    assert b == {"runs": 4, "one": 2, "two": 1, "three_up": 1, "max": 3}


def test_early_means_he_was_still_typing(cfg, brain):
    from conftest import FRIEND2
    gc, _ = _gc(cfg, brain)
    t = time.time() - 9000
    _say(gc, "我跟你们说", t, role="user")
    a = _say(gc, "说啥", t + 5)                                          # 他还没说完：说早了
    _say(gc, "昨天那家店关门了", t + 8, role="user")
    _say(gc, "真的假的", t + 20)
    _say(gc, "真的", t + 40, role="user")                                # 20 秒后才接：是看完她的再回的
    _say(gc, "可惜了", t + 50)
    _say(gc, "我也路过了", t + 52, role="user", uid=FRIEND2)              # 别人插的话，不是她在接的那个人
    _say(gc, "下回换一家", t + 4000)                                     # 隔了一个多小时，不是在接谁的话
    _say(gc, "在", t + 4002, role="user", uid=FRIEND2)
    e = W.early(gc.db, GROUP, t - 1, t + 9000)
    assert e == {"n": 3, "early": 1, "ids": [e["ids"][0]]} and gc.db.conn.execute(
        "SELECT content FROM qq_group_messages WHERE id=?", (e["ids"][0],)).fetchone()[0] == "说啥" and a


def test_early_tag_is_allowed_and_does_not_change_the_ruler():
    from aigroup.memory.review import RUBRIC, SCORE_TAGS
    assert "说早了" in SCORE_TAGS and RUBRIC == "40.0"                    # 只记数，分照旧打：均分前后还能比


def test_four_numbers(cfg, brain):
    from aigroup.memory.review import ensure_schema
    gc, _ = _gc(cfg, brain)
    ensure_schema(gc.db.conn)
    now = time.time()
    _say(gc, "小满你觉得呢", now - 500, role="user", to_her=True)
    m = _say(gc, "我觉得第二个好", now - 480)
    _score(gc, m, 4, "40.0", 2)
    gc.db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, mentioned, done, score, direct) VALUES (?,?,?,?,?,?)",
                       (now - 480, GROUP, 0, 1, 0.8, 1))
    gc.tracer.add(trace="t1", gid=GROUP, gate_id=None, mentioned=False, why="", messages=[], raw="", plan={"moment": "open"},
                  sent=["我觉得第二个好"], quality=json.dumps({"cands": [{"k": 0, "adds": "她自己的看法"}], "chosen": 0}),
                  outcome="say", timing={})
    gc.tracer.add(trace="t2", gid=GROUP, gate_id=None, mentioned=False, why="", messages=[], raw="", plan={"moment": "chat"},
                  sent=["确实"], quality=json.dumps({"cands": [{"k": 0, "adds": "无"}], "chosen": 0}), outcome="say", timing={})
    f = W.four(gc.db, GROUP, now - 3600, now + 5)
    assert (f["main_good"], f["main_done"], f["main_rate"]) == (1, 1, 1.0)
    assert f["called"] == 1 and (f["empty"], f["judged"], f["empty_rate"]) == (1, 2, 0.5)
    assert f["adds_avg"] == 2.0 and f["rubric"] == "40.0" and f["bursts"]["runs"] == 1
    assert f["moments"] == {"open": 1, "chat": 1} and f["early"] == {"n": 1, "early": 0, "ids": []}

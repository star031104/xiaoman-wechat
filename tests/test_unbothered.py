"""45.0 没人接不当回事（排期 unbothered）：这个群本来就聊得乱，她主动说的没人接，不因此少说、不委屈、不改成只发表情包，
晚上重新学“什么时候开口”时也不再拿它当“不该说”。
（12-24 上午他们聊得正热，她因为半夜三句没人接，六次过了线都被“先收着”拦下。）"""
import asyncio
import time

import pytest
from conftest import FRIEND, GROUP, OWNER, _gc

from aigroup.chat.gate import WEIGHTS, labeled_rows, refit

ON = {"unbothered": True}


def _cold(gc, n=3, ago=600):
    """她最近主动说的 n 句，都没人接。"""
    now = time.time()
    for i in range(n):
        gc.db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, mentioned, done, score, her_ids, text) VALUES (?,?,0,1,0,'[]','今晚打球吗')",
                           (now - ago + i, GROUP))
    gc.db.conn.commit()


@pytest.mark.parametrize("plan", [{}, ON])
def test_nobody_answering_changes_nothing(cfg, brain, plan):
    cfg["rollout"] = plan
    gc, _ = _gc(cfg, brain, cold_streak_n=2)
    _cold(gc)
    for _ in range(3):
        gc._reach_update(GROUP, 0.0, time.time())
    calm = bool(plan)
    assert gc.ignored_count(GROUP) == (0 if calm else 3)
    assert (gc.reach_factor(GROUP) == 1.0) is calm and (gc.reach(GROUP)[1] == 0) is calm
    assert (gc.cold_gate(GROUP, 0.55, 0.5) == "") is calm
    m = asyncio.run(gc.build_messages(GROUP, False, False, ""))
    assert ("都没人接" in m[1]["content"]) is not calm


def test_mood_stays_put(cfg, brain):
    """算完“有没有人接”，心情不往下掉；数照记（周报里还看得到）。"""
    cfg["rollout"] = ON
    gc, _ = _gc(cfg, brain)
    now = time.time()
    gc.db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, mentioned, her_ids, text) VALUES (?,?,0,'[]','有人看今晚的比赛吗')", (now - 2000, GROUP))
    gc.db.conn.commit()
    before = gc.mood.get(GROUP, now)["v"]
    assert gc.evaluate_effects(now) == 1
    assert gc.mood.get(GROUP, now)["v"] == pytest.approx(before, abs=1e-6) and not gc.db.get(f"reach_{GROUP}")
    assert gc.db.conn.execute("SELECT score FROM qq_reply_effect").fetchone()["score"] == 0


@pytest.mark.parametrize("plan", [{}, ON])
def test_not_jealous_when_they_chat(cfg, brain, plan):
    """她偏心的那个人一直在跟别人聊、没理她，也算“没人接”的一种：到日子以后不再因为这个吃醋。"""
    from datetime import datetime
    cfg["rollout"] = plan
    gc, _ = _gc(cfg, brain, persona_version="v2")
    for i in range(5):
        gc._record(GROUP, OWNER, "老板", f"这把打得可以{i}", 10 + 2 * i)
        gc._record(GROUP, FRIEND, "阿王", f"确实{i}", 11 + 2 * i)
    gc._emo_triggers(GROUP, 0, datetime(2027, 1, 12, 15, 0))
    assert ((gc.db.get(f"v33_emo_{GROUP}") or {}).get("name") == "吃醋") is not bool(plan)


def test_does_not_chase_its_own_tail(cfg, brain):
    """不当回事，不等于自言自语：她上一句就是群里最后一句时，照旧不再追一句。"""
    cfg["rollout"] = ON
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, 0, "小满", "今晚打球吗", 1, role="assistant")
    assert gc.lonely_reason(GROUP)


def _moments(gc, n, feats, score):
    for _ in range(n):
        g = gc.gate.add(GROUP, False, 0.6, 0.5, True, feats)
        gc.gate.mark(g, spoke=True)
        gc.db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, gate_id, mentioned, done, score) VALUES (?,?,?,0,1,?)", (time.time(), GROUP, g, score))
    gc.db.conn.commit()


def test_learning_when_to_talk_ignores_it(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _moments(gc, 5, {"interest": 1.0}, 0.0)
    _moments(gc, 4, {"question": 1.0}, 0.6)
    assert sorted(y for _, y, _ in labeled_rows(brain.db)) == [0.0] * 5 + [1.0] * 4
    assert [y for _, y, _ in labeled_rows(brain.db, calm=True)] == [1.0] * 4


def test_first_calm_refit_starts_over(cfg, brain, monkeypatch):
    """第一次不拿“没人接”当错来学：从默认权重起步，不接着用混了“没人接”学出来的那套；学过一次以后才接着调。"""
    from aigroup.chat import gate
    monkeypatch.setattr(gate, "REFIT_MIN", 40)
    seen = []
    real = gate.fit
    monkeypatch.setattr(gate, "fit", lambda rows, prior=None, **kw: seen.append(dict(prior or {})) or real(rows, prior=prior, steps=60))
    gc, _ = _gc(cfg, brain)
    bad = {**WEIGHTS, "interest": -3.0}
    brain.db.set("gate_weights", {"weights": bad, "n": 1151, "day": "2026-12-11"})
    _moments(gc, 40, {"interest": 1.0}, 0.6)
    for _ in range(20):
        gc.gate.mark(gc.gate.add(GROUP, False, 0.6, 0.5, True, {"busy": 1.0}), llm_skip=True)
    assert refit(brain.db, "2027-01-12", calm=True)
    assert seen[0]["interest"] == WEIGHTS["interest"]
    got = brain.db.get("gate_weights")
    assert got["calm"] and got["weights"]["interest"] > 0
    seen.clear()
    refit(brain.db, "2027-01-13", calm=True)
    assert seen[0]["interest"] == got["weights"]["interest"]


def test_small_judge_ignores_it(cfg, brain):
    """小判断器同理：程序推的弱标签里，“没人接 → 不该插”那些不再算。"""
    from aigroup.eval.label import weak_labels
    gc, _ = _gc(cfg, brain)
    _moments(gc, 6, {"interest": 1.0}, 0.0)
    weak_labels(brain.db)
    assert gc.train_label_nb()["w0"] == 6
    cfg["rollout"] = ON
    assert gc.train_label_nb()["w0"] == 0

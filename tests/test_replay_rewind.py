"""43.1 回放工具：把钟拨回某一刻时，那以后才记下的状态也得退回去；没说的是被谁拦的要看得出来。

12-22、12-23 的四次回放里，库里记着“12-21 18:35 刚重新上线”，而回放的时刻都在那之前：“离现在不到一小时”这种判断对将来的时间永远成立，
十个时刻有七个被当成“你不在时的旧话”拦掉——比的其实是剩下那三成。
"""
import importlib.util
import json
import time
from pathlib import Path

import pytest

from aigroup.core.store import rewind_kv

from conftest import FRIEND, GROUP, _gc


def _script():
    root = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
    spec = importlib.util.spec_from_file_location("replay_pick_script", root / "scripts" / "replay_pick.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


NOW = 1_797_000_000.0
AT = NOW - 5 * 86400                         # 回放的那一刻：五天前
LATER, BEFORE = NOW - 3600, AT - 3600


@pytest.mark.parametrize("key,value,left", [
    ("qq_back_1", {"ts": LATER, "cut": LATER - 1800}, None),                      # 后来才重新上线的：那一刻没这回事
    ("qq_back_2", {"ts": BEFORE, "cut": BEFORE - 1800}, {"ts": BEFORE, "cut": BEFORE - 1800}),     # 那一刻之前的：还在
    ("qq_mood_1", {"v": 0.4, "ts": LATER}, None),
    ("qq_idle_1", LATER, None), ("qq_idle_2", BEFORE, BEFORE), ("qq_count", 41, 41), ("flag", True, True),
    ("qq_moves_1", [{"ts": BEFORE, "m": "接梗"}, {"ts": LATER, "m": "损"}], [{"ts": BEFORE, "m": "接梗"}]),
    ("fires", [BEFORE, LATER], [BEFORE]), ("only_later", [{"ts": LATER}], None), ("words", ["甲", "乙"], ["甲", "乙"]),
    ("qq_prefs", {"香菜": {"v": "讨厌", "ts": BEFORE}, "苦瓜": {"v": "想试", "ts": LATER}}, {"香菜": {"v": "讨厌", "ts": BEFORE}}),
    ("explored", {"球": LATER, "棋": BEFORE}, {"棋": BEFORE}),
    ("web_overrides", {"pace": 0, "stickers": False}, {"pace": 0, "stickers": False}),
    ("qq_spec_1_2", {"ts": LATER, "how": "站他这边"}, {"ts": LATER, "how": "站他这边"}),     # 每晚整理出来的，不是哪一刻的状态
])
def test_rewind_forgets_only_what_came_later(brain, key, value, left):
    brain.db.set(key, value)
    changed = rewind_kv(brain.db.conn, AT)
    assert brain.db.get(key) == left
    assert (key in changed) is (left != value)


def test_plain_text_values_are_left_alone(brain):
    brain.db.conn.execute("INSERT INTO kv(k, v) VALUES ('raw', '不是 JSON 的一段话')")
    assert rewind_kv(brain.db.conn, AT) == [] and brain.db.conn.execute("SELECT v FROM kv WHERE k='raw'").fetchone()[0] == "不是 JSON 的一段话"


def test_a_later_reconnect_no_longer_blocks_the_replayed_moment(cfg, brain):
    """这就是那四次回放踩的坑：不退回去，那一刻的每一句都被“你不在时的旧话”拦掉。"""
    gc, _ = _gc(cfg, brain)
    now = time.time()
    at = now - 3 * 86400
    gc.db.set(f"qq_back_{GROUP}", {"ts": now - 3600, "cut": now - 5400})
    row = {"role": "user", "uid": FRIEND, "ts": at - 5, "content": "那家店周一不开门"}
    assert "你不在时的旧话" in gc._old_backlog(GROUP, row, False, at)
    rewind_kv(gc.db.conn, at)
    assert gc._old_backlog(GROUP, row, False, at) == ""


def test_what_stopped_her_is_named():
    m = _script()
    c = lambda *hits, hard=(): {"hits": list(hits), "hard": list(hard)}     # noqa: E731
    back = {"said": "[不说]", "outcome": "blocked", "cands": [c("old_backlog：〔不说〕你回的那条", "挑选：没带新东西"), c("old_backlog：〔不说〕你回的那条")]}
    one = {"said": "[不说]", "outcome": "blocked", "cands": [c("copy：照抄了"), c("挑选：没带新东西")]}
    hard = {"said": "[不说]", "outcome": "blocked", "cands": [c(hard=["碰了雷区「某事」"])]}
    empty = {"said": "[不说]", "outcome": "blocked", "empty": True, "cands": [c()]}
    skip, spoke = {"said": "[不说]", "outcome": "skip", "cands": []}, {"said": "行", "cands": [c()]}
    assert [m.why_silent(x) for x in (back, one, hard, empty, skip, spoke)] == [
        "规则：old_backlog", "扣分太多或裁判说不说更好", "底线：碰了雷区「某事」", "都没带新东西", "skip", ""]
    t = m.silent_table([back] * 7 + [one, spoke, spoke])
    assert t == {"规则：old_backlog": 7, "扣分太多或裁判说不说更好": 1}
    assert m.odd_rules(t, 10) == ["规则：old_backlog"] and m.odd_rules({"规则：copy": 1, "都没带新东西": 8}, 10) == []


def test_several_settings_against_the_same_baseline():
    m = _script()
    v = m.parse_vs(["瘦身:persona_version=v4", "回忆:_rollout=recall_wide+-joke_topic,max_bubbles=1"], {"pace": 0})
    assert v == {"瘦身": {"pace": 0, "persona_version": "v4"}, "回忆": {"pace": 0, "_rollout": "recall_wide,-joke_topic", "max_bubbles": 1}}


def test_a_side_starts_from_what_is_live_now():
    """排期里已经开了的，两边都得开着；名字前面带减号的才关。"""
    m = _script()
    cfg = {"rollout": {"joke_topic": "2020-01-01", "recall_wide": "2999-01-01"}}
    live = m.rollout_of(cfg, [])
    assert live["joke_topic"] is True and live["recall_wide"] is False and live["side_persona"] is False
    assert m.rollout_of(cfg, ["recall_wide", "-joke_topic"]) == {**live, "recall_wide": True, "joke_topic": False}


def test_shards_are_put_back_together(tmp_path):
    m = _script()
    side = lambda said, j="平": {"said": said, "chars": 9000, "judge": j, "chosen": 0, "cands": [{"rule": 0, "hard": [], "score": 4.0, "hits": []}]}  # noqa: E731
    f1, f2 = tmp_path / "1.json", tmp_path / "2.json"
    f1.write_text(json.dumps({"summary": {"A": {"pace": 0}}, "items": [{"id": 7, "A": side("甲"), "V": {"_control": side("甲")}},
                                                                        {"id": 3, "A": side("乙"), "V": {"_control": side("丙", "B")}}]}), encoding="utf-8")
    f2.write_text(json.dumps({"summary": {"A": {"pace": 0}}, "items": [{"id": 7, "A": side("别的"), "V": {"瘦身": side("丁丁", "A")}}]}), encoding="utf-8")
    items, names, A = m.merge_items([f1, f2])
    assert [r["id"] for r in items] == [3, 7] and names == ["_control", "瘦身"] and A == {"pace": 0}
    assert items[1]["A"]["said"] == "甲" and set(items[1]["V"]) == {"_control", "瘦身"}
    t = m.ablate_table(items, names)
    assert t["_control"]["n"] == 2 and t["_control"]["drop_wins"] == 1 and t["瘦身"]["keep_wins"] == 1
    assert t["瘦身"]["marks_b"] == {"said": 1, "len": 2.0, "score": 4.0, "bad": 0, "cands": 1}

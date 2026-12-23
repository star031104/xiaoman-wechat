"""42.0 提示词一段一段去掉的口子（离线对比用；排期里的 prompt_slim 到日子以后按 config 里列的去）。平时一段都不去。"""
import asyncio
import importlib.util
import json
import time
from pathlib import Path

from aigroup.chat.prompt import DROPPABLE, Drop

from conftest import FRIEND, FRIEND2, GROUP, _gc


def test_drop_compares_like_the_old_string():
    d = Drop(["recall", "lore"])
    assert not (d != "recall") and d == "lore" and d != "today" and not (d == "today") and bool(d) and not Drop()
    assert Drop() != "recall" and len({Drop(["a"]), Drop(["a"])}) == 1
    assert {"recall", "examples", "person_card", "card_how"} <= set(DROPPABLE)


def _prompt(cfg, brain, plan=None, drop=None, slim_list=None):
    cfg["rollout"] = plan or {}
    if slim_list is not None:
        cfg["prompt_slim_drop"] = slim_list
    gc, _ = _gc(cfg, brain, max_bubbles=2, agent=False)
    if drop is not None:
        gc._prompt_drop = set(drop)
    t0 = time.time() - 86400 * 5
    gc._record(GROUP, FRIEND2, "小王", "湖边那家青柠民宿吧", 4002, ts=t0)
    for i in range(150):
        words = "".join(chr(0x5000 + i * 8 + k) for k in range(8))
        gc._record(GROUP, FRIEND2 if i % 2 else FRIEND, "小王" if i % 2 else "老张", words, 4100 + i, ts=t0 + 3600 + i * 60)
    gc._record(GROUP, FRIEND2, "小王", "@你 上次说的青柠民宿后来订了吗", 4900, to_her=True)
    brain.llm.reply = json.dumps({"act": "say", "kind": "I1", "len": "short", "move": "回答", "say": ["订了吧好像"]}, ensure_ascii=False)
    asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=4900, who="小王"))
    return "\n".join(str(m["content"]) for m in brain.llm.group_calls[-1]), gc


def test_nothing_is_dropped_by_default(cfg, brain):
    p, gc = _prompt(cfg, brain)
    assert "隐约想起来的" in p and "青柠民宿吧" in p.split("隐约想起来的")[1] and gc.prompt_drop() == Drop()


def test_script_can_drop_one_section(cfg, brain):
    p, gc = _prompt(cfg, brain, drop=["recall", "不存在的段"])
    assert "隐约想起来的" not in p and gc.prompt_drop() == Drop(["recall"])           # 不认识的名字不算
    assert "# 群里的人" in p and "上次说的青柠民宿后来订了吗" in p                      # 别的段、聊天记录都还在


def test_slim_list_waits_for_its_date(cfg, brain):
    p, _ = _prompt(cfg, brain, plan={"prompt_slim": "2999-01-01"}, slim_list=["recall"])
    assert "隐约想起来的" in p                                                      # 列了也没到日子：不去


def test_slim_list_applies_after_the_date(cfg, brain):
    p, _ = _prompt(cfg, brain, plan={"prompt_slim": True}, slim_list=["recall"])
    assert "隐约想起来的" not in p


def test_ablate_table_counts():
    root = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
    spec = importlib.util.spec_from_file_location("replay_pick_script", root / "scripts" / "replay_pick.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    out = [{"A": {"said": "甲", "chars": 9000}, "V": {"recall": {"said": "甲", "chars": 8600, "judge": "平"},
                                                      "lore": {"said": "乙", "chars": 9000, "judge": "A"}}},
           {"A": {"said": "[不说]", "chars": 9100}, "V": {"recall": {"said": "丙", "chars": 8900, "judge": "B"},
                                                         "lore": {"said": "[不说]", "chars": 8800, "judge": "平"}}}]
    t = m.ablate_table(out, ["recall", "lore", "today"])
    assert t["recall"] == {"n": 2, "saved_chars": 300, "shorter": 2, "longer": 0, "changed": 1, "silent_a": 1, "silent_b": 0,
                           "drop_wins": 1, "keep_wins": 0, "tie": 1}
    assert t["lore"]["saved_chars"] == 150 and t["lore"]["shorter"] == 1 and t["lore"]["keep_wins"] == 1 and "today" not in t
    # 对照：和 A 一模一样再跑一遍，排在最前面；它自己不带 _drop
    v = m.ablate_variants({"pace": 0}, ["recall", "lore"])
    assert list(v) == [m.CONTROL, "recall", "lore"] and v[m.CONTROL] == {"pace": 0} and v["lore"] == {"pace": 0, "_drop": "lore"}
    # 去掉等于没改的一段：变短和变长的时刻一样多，平均省的字接近 0
    noop = [{"A": {"said": "甲", "chars": 9000 + d}, "V": {"spec": {"said": "甲", "chars": 9000, "judge": "平"}}} for d in (40, -40, 0, 25, -25)]
    row = m.ablate_table(noop, ["spec"])["spec"]
    assert (row["shorter"], row["longer"], row["saved_chars"]) == (2, 2, 0)
    assert m.parse_kv(["_rollout=recall_wide,correct_wait", "pace=0"]) == {"_rollout": "recall_wide,correct_wait", "pace": 0}


def test_replay_script_does_not_import_the_package_before_the_home_is_set():
    """--ablate 那条路以前在设 AIGROUP_HOME 之前就 import 了 aigroup，结果认错了家（12-23 第一次在服务器上跑就挂了）。"""
    root = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
    src = (root / "scripts" / "replay_pick.py").read_text(encoding="utf-8")
    main = src[src.index("async def main():"):]
    first_import = main.index("from aigroup")
    assert main.index('os.environ["AIGROUP_HOME"] = str(tmp)') < first_import

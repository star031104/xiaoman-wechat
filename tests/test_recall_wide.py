"""42.0 回忆放开：索引装得下最早的聊天、想起来的那句带上前后两句；排期没到之前，平时说话那条路一点不变。"""
import asyncio
import json
import random
import time
from datetime import datetime, timedelta

import pytest

from aigroup.core import rollout
from aigroup.memory.facts import BM25, WIN_GAP

from conftest import FRIEND, FRIEND2, GROUP, _gc


def test_inverted_scores_equal_the_plain_formula():
    rnd = random.Random(42)
    words = [f"词{i}" for i in range(60)]
    docs = [[rnd.choice(words) for _ in range(rnd.randint(1, 30))] for _ in range(300)] + [[]]
    bm = BM25(docs)
    q = [rnd.choice(words) for _ in range(12)] + ["没出现过的词"]
    wts = {w: rnd.choice([0.25, 1.0, 1.6]) for w in q}
    for weights in (None, wts):
        qs = [w for w in set(q) if w in bm.idf]
        wt = {w: float((weights or {}).get(w, 1.0)) for w in qs}
        old = []
        for d, tf in zip(bm.docs, bm.tf):                       # 41.0 的写法：每条消息把查询词过一遍
            s, L = 0.0, len(d) or 1
            for w in qs:
                f = tf.get(w, 0)
                if f:
                    s += wt[w] * bm.idf[w] * f * (bm.k1 + 1) / (f + bm.k1 * (1 - bm.b + bm.b * L / (bm.avg or 1)))
            old.append(s)
        new = bm.scores(q, weights)
        assert len(new) == len(old) and all(abs(a - b) < 1e-9 for a, b in zip(new, old))


def _fill(gc, n=60, t0=None):
    """n 条闲聊，第 3 条里有个别处没有的词；每条隔 1 分钟。"""
    t0 = t0 or time.time() - 86400 * 20
    ids = []
    for i in range(n):
        text = "周末去爬香炉峰吧，听说缆车修好了" if i == 2 else f"今天第{i}件小事随便聊两句"
        ids.append(gc._record(GROUP, FRIEND if i % 2 else FRIEND2, "老张" if i % 2 else "小王", text, 1000 + i, ts=t0 + i * 60))
    return ids, t0


def test_narrow_index_forgets_the_oldest_wide_does_not(cfg, brain):
    gc, _ = _gc(cfg, brain)
    ids, _ = _fill(gc)
    narrow = gc.memory.recall(GROUP, "香炉峰的缆车", max_docs=40)
    assert narrow["messages"] == [] and "_win" not in narrow                       # 只装最近 40 条：最早那条想不起来
    wide = gc.memory.recall(GROUP, "香炉峰的缆车", wide=True)
    assert [m["id"] for m in wide["messages"]] == [ids[2]] and wide["_win"] == {"gid": GROUP, "skip": None}
    assert gc.memory.recall(GROUP, "香炉峰的缆车", max_docs=40)["messages"] == []     # 两种索引各存各的，放开的不顶掉没放开的


def test_windows_take_neighbours_from_the_same_stretch(cfg, brain):
    gc, _ = _gc(cfg, brain)
    t0 = time.time() - 86400 * 3
    say = lambda i, text, dt, **kw: gc._record(GROUP, FRIEND if i % 2 else FRIEND2, "老张" if i % 2 else "小王", text, 2000 + i, ts=t0 + dt, **kw)   # noqa: E731
    a = say(0, "很早以前的一句", 0)
    b = say(1, "订哪家呢", 3600)
    c = say(2, "湖边那家民宿吧", 3660)
    d = say(3, "那就这么定了", 3700)
    e = say(4, "行我来付定金", 3750)
    f = say(5, "对了发票记得要", 3800)
    g = say(6, "过了很久的另一句", 3800 + WIN_GAP + 5)
    hit = dict(gc.db.conn.execute("SELECT id, ts, name, role, content FROM qq_group_messages WHERE id=?", (d,)).fetchone())
    seg = gc.memory.windows(GROUP, [hit])
    assert [[r["id"] for r in s] for s in seg] == [[b, c, d, e, f]] and [r["hit"] for r in seg[0]] == [False, False, True, False, False]
    first = dict(gc.db.conn.execute("SELECT id, ts, name, role, content FROM qq_group_messages WHERE id=?", (b,)).fetchone())
    assert [r["id"] for r in gc.memory.windows(GROUP, [first])[0]] == [b, c, d]      # 前面那句隔了一小时：不带
    both = gc.memory.windows(GROUP, [hit, first])
    assert len(both) == 1 and [r["id"] for r in both[0]] == [b, c, d, e, f] and [r["hit"] for r in both[0]] == [True, False, True, False, False]
    assert [r["id"] for r in gc.memory.windows(GROUP, [hit], skip_after_id=e)[0]] == [b, c, d]   # 聊天记录窗口里已经有的不带
    assert a and g
    gc.message_recalled(GROUP, 2002)                                                  # 前一句被撤回了：到它那儿就停
    assert [r["id"] for r in gc.memory.windows(GROUP, [hit])[0]] == [d, e, f]


def test_prompt_block_shows_context_only_when_wide(cfg, brain):
    gc, _ = _gc(cfg, brain)
    t0 = time.time() - 86400 * 40
    gc._record(GROUP, FRIEND, "老张", "订哪家呢", 3001, ts=t0)
    gc._record(GROUP, FRIEND2, "小王", "湖边那家青柠民宿吧", 3002, ts=t0 + 30)
    gc._record(GROUP, 10001, "小满", "那家我看评价还行", 3003, role="assistant", ts=t0 + 60)
    for i in range(30):
        gc._record(GROUP, FRIEND, "老张", f"后来的第{i}句闲话", 3100 + i, ts=t0 + 86400 + i * 60)
    old = gc.memory.prompt_block(gc.memory.recall(GROUP, "青柠民宿怎么样"))
    assert "小王 说过：‹湖边那家青柠民宿吧›（很久以前的，印象有点模糊）" in old and "那一阵聊的" not in old       # 没放开：和以前一个样
    new = gc.memory.prompt_block(gc.memory.recall(GROUP, "青柠民宿怎么样", wide=True))
    assert "那一阵聊的（→ 是你想起来的那句，前后几句是当时的上下文）（很久以前的，印象有点模糊）" in new
    assert "  · 老张：‹订哪家呢›" in new and "  → 小王：‹湖边那家青柠民宿吧›" in new and "  · 你：那家我看评价还行" in new


def test_rollout_switch_reads_dates_and_flags():
    cn = rollout.CN
    day = datetime(2027, 1, 5, tzinfo=cn)
    cfg = {"rollout": {"recall_wide": "2027-01-05", "side_persona": True, "prompt_slim": False, "correct_wait": "下周", "typo_name": "2027-01-01"}}
    assert not rollout.on(cfg, "recall_wide", day - timedelta(seconds=1)) and rollout.on(cfg, "recall_wide", day)
    assert rollout.on(cfg, "side_persona", day) and not rollout.on(cfg, "prompt_slim", day)
    assert not rollout.on(cfg, "correct_wait", day) and not rollout.on(cfg, "没这一项", day) and not rollout.on({}, "recall_wide", day)
    st = {x["name"]: x for x in rollout.status(cfg, day)}
    assert st["recall_wide"]["on"] and st["recall_wide"]["when"] == "2027-01-05" and st["side_persona"]["on"] and st["prompt_slim"]["set"]
    assert not {x["name"]: x for x in rollout.status({}, day)}["recall_wide"]["set"]
    assert "写错名字" in st["typo_name"]["what"] and set(rollout.KNOWN) <= set(st)


@pytest.mark.parametrize("plan, wide", [({}, False), ({"recall_wide": "2999-01-01"}, False), ({"recall_wide": True}, True)],
                         ids=["没排", "还没到日子", "开了"])
def test_main_path_recall_changes_only_after_the_date(cfg, brain, plan, wide):
    cfg["rollout"] = plan
    gc, _ = _gc(cfg, brain, max_bubbles=2, agent=False)
    t0 = time.time() - 86400 * 5
    gc._record(GROUP, FRIEND, "老张", "订哪家呢", 4001, ts=t0)
    gc._record(GROUP, FRIEND2, "小王", "湖边那家青柠民宿吧", 4002, ts=t0 + 30)
    gc._record(GROUP, FRIEND, "老张", "行就它了", 4003, ts=t0 + 60)
    for i in range(150):                                 # 够多：老的那几句得掉出聊天记录窗口；每句用的字互不重复：想起来的只会是民宿那几句
        words = "".join(chr(0x5000 + i * 8 + k) for k in range(8))
        gc._record(GROUP, FRIEND2 if i % 2 else FRIEND, "小王" if i % 2 else "老张", words, 4100 + i, ts=t0 + 3600 + i * 60)
    gc._record(GROUP, FRIEND2, "小王", "@你 上次说的青柠民宿后来订了吗", 4900, to_her=True)
    brain.llm.reply = json.dumps({"act": "say", "kind": "I1", "len": "short", "move": "回答", "say": ["订了吧好像"]}, ensure_ascii=False)
    asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=4900, who="小王"))
    prompt = "\n".join(str(m["content"]) for m in brain.llm.group_calls[-1])
    assert "小王 说过：‹湖边那家青柠民宿吧›" in prompt or "  → 小王：‹湖边那家青柠民宿吧›" in prompt        # 开没开都想得起来
    assert ("那一阵聊的" in prompt) is wide                                                             # 带不带前后，看排期
    if wide:
        assert "  · 老张：‹订哪家呢›" in prompt and "  → 小王：‹湖边那家青柠民宿吧›" in prompt and "  · 老张：‹行就它了›" in prompt


def test_recall_eval_picks_both_halves_and_scores():
    import importlib.util
    from pathlib import Path
    root = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
    spec = importlib.util.spec_from_file_location("recall_eval_script", root / "scripts" / "recall_eval.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    rows = [{"id": i, "role": "user" if i % 5 else "assistant", "content": f"第{i}句话说了一件挺具体的事情" if i % 3 else "[图片：一张图]"}
            for i in range(1, 201)]
    got = m.pick(rows, cut_id=101, n=20)
    assert len(got) == 20 and sum(1 for r in got if r["old"]) == 10 and all(r["role"] == "user" and not r["content"].startswith("[") for r in got)
    assert all((r["id"] < 101) == r["old"] for r in got)
    s = m.score([{"old": True, "narrow": False, "wide": True, "wide_ctx": True}, {"old": True, "narrow": False, "wide": False, "wide_ctx": True},
                 {"old": False, "narrow": True, "wide": False, "wide_ctx": False}, {"old": False, "narrow": True, "wide": True, "wide_ctx": True}])
    assert s == {"n_old": 2, "n_new": 2, "old_narrow": 0.0, "old_wide": 0.5, "old_wide_ctx": 1.0, "new_narrow": 1.0, "new_wide": 0.5,
                 "new_wide_ctx": 0.5, "lost": 1}

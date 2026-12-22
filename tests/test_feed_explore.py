"""41.0 刷话题：留一个名额给新方向（探索槽）；连着没人接的话题先放一放。"""
import asyncio
import time

from conftest import FRIEND, GROUP, _gc


def _ints(gc, topics):
    gc.db.set(f"feed_interests_{GROUP}", [{"topic": t, "who": [], "w": round(1.0 - i * 0.05, 2)} for i, t in enumerate(topics)])


def test_rest_after_two_misses_and_reset_on_hit(cfg, brain):
    gc, _ = _gc(cfg, brain, feed=True)
    gc.learn_interest(GROUP, "足球", 0.0)
    assert not gc.topic_resting(GROUP, "足球") and gc.db.get(f"feed_miss_{GROUP}") == {"足球": 1}
    gc.learn_interest(GROUP, "足球", 0.9)                              # 有人接了：清零
    assert gc.db.get(f"feed_miss_{GROUP}") == {}
    gc.learn_interest(GROUP, "足球", 0.1)
    gc.learn_interest(GROUP, "足球", 0.4)                              # 不好不坏：不算没人接，也不清零
    assert gc.db.get(f"feed_miss_{GROUP}") == {"足球": 1}
    gc.learn_interest(GROUP, "足球", 0.0)                              # 第二次没人接：歇 7 天
    assert gc.topic_resting(GROUP, "足球") and gc.db.get(f"feed_miss_{GROUP}") == {}
    assert not gc.topic_resting(GROUP, "足球", time.time() + 8 * 86400)
    assert not gc.topic_resting(GROUP, "篮球")


def test_rest_off(cfg, brain, monkeypatch):
    monkeypatch.setattr("aigroup.chat.feed.REST_AFTER", 0)
    gc, _ = _gc(cfg, brain, feed=True)
    for _ in range(4):
        gc.learn_interest(GROUP, "足球", 0.0)
    assert not gc.topic_resting(GROUP, "足球")


def test_resting_topic_not_refreshed_not_shared_not_in_headlines(cfg, brain):
    gc, _ = _gc(cfg, brain, feed=True, feed_need_talk=False, feed_explore=False)
    _ints(gc, ["足球", "电影"])
    today = gc.brain.now().date().isoformat()
    asked = []

    async def fake(q, n=6, days=0, **kw):
        asked.append(q.split()[0])
        return [{"title": f"{q.split()[0]}今天的大新闻", "url": f"https://a.com/{len(asked)}", "snippet": "x", "date": today}], "DeepSeek"
    gc.web.agent_search = fake
    asyncio.run(gc.feed_refresh(GROUP, k=2))
    assert sorted(asked) == ["电影", "足球"]
    assert {c["topic"] for c in gc.feed_candidates(GROUP)} == {"足球", "电影"}
    gc.db.set(f"feed_rest_{GROUP}", {"足球": time.time() + 86400})
    assert {c["topic"] for c in gc.feed_candidates(GROUP)} == {"电影"}
    assert {r["topic"] for r in gc.headlines_rows(GROUP)} == {"电影"}
    asked.clear()
    asyncio.run(gc.feed_refresh(GROUP, k=2))
    assert set(asked) == {"电影"}                                       # 歇着的不刷


def test_explore_slot_takes_one_of_k(cfg, brain):
    gc, _ = _gc(cfg, brain, feed=True, headlines_topics=3)
    main = [f"主{i}" for i in range(6)]
    _ints(gc, main + ["冷门甲", "冷门乙"])
    asked = []

    async def fake(q, n=6, days=0, **kw):
        asked.append(q.split()[0])
        return [], "DeepSeek"
    gc.web.agent_search = fake
    asyncio.run(gc.feed_refresh(GROUP, k=3))
    assert len(asked) == 3 and asked[:2] == ["主0", "主1"] and asked[2] in ("冷门甲", "冷门乙")
    first = asked[2]
    asked.clear()
    asyncio.run(gc.feed_refresh(GROUP, k=3))
    assert asked[2] in ("冷门甲", "冷门乙") and asked[2] != first        # 轮着探：挑最久没探过的
    asked.clear()
    asyncio.run(gc.feed_refresh(GROUP, k=1))                           # 只刷一个的时候不占名额
    assert asked[0].startswith("主")


def test_explore_none_when_nothing_outside(cfg, brain):
    gc, _ = _gc(cfg, brain, feed=True)
    _ints(gc, ["足球", "电影", "猫"])
    assert gc.explore_topic(GROUP, set()) == ""                        # 兴趣表就这么几个，没有“以外的方向”


def test_explored_topic_that_landed_joins_interests(cfg, brain):
    gc, _ = _gc(cfg, brain, feed=True)
    gc._record(GROUP, FRIEND, "小王", "打瓦去", 1)
    gc._set_profile(FRIEND, GROUP, {"兴趣": "无畏契约"})
    gc.db.set(f"feed_w_{GROUP}", {"露营": 1.2, "钓鱼": 0.9})
    topics = [x["topic"] for x in gc.build_interests(GROUP)]
    assert "露营" in topics and "钓鱼" not in topics                    # 探到、有人接过的进兴趣表；没人接的不进

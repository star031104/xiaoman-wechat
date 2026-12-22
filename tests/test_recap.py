"""41.0 “刚才聊了啥”（chat/recap.py）：认出在问、定范围、翻原话 / 摘要、接进说话流程。"""
import asyncio
import json
import time
from datetime import datetime

from aigroup.chat.recap import HOWTO, RECAP_BRIEF, is_recap_ask, recap_range

from conftest import FRIEND, FRIEND2, GROUP, _gc


def test_is_recap_ask():
    for t in ("刚才聊了啥", "你们刚刚在说什么", "我错过了什么", "爬楼爬不动了", "今天群里聊了些什么", "昨晚说啥了",
              "这周群里发生啥了", "总结一下刚才的聊天", "聊到哪了", "@小满 刚才讲了什么", "[回复你的「好」] 上午聊了啥"):
        assert is_recap_ask(t), t
    for t in ("刚才那家店不错", "今天吃了什么", "你说什么", "昨天的比赛看了吗", "聊会儿天", "这周好忙", "",
              "我跟你们说今天老板在会上讲了什么你们绝对想不到真的离谱到家了我都不知道该怎么形容"):
        assert not is_recap_ask(t), t


def test_recap_range():
    now = datetime(2026, 12, 22, 15, 30)
    ts = now.timestamp()
    lab, t0, t1 = recap_range("这周群里有啥事", now, None)
    assert lab == "这 7 天" and datetime.fromtimestamp(t0) == datetime(2026, 12, 16) and t1 == ts
    lab, t0, t1 = recap_range("昨晚聊了啥", now, None)
    assert lab == "昨天" and datetime.fromtimestamp(t0) == datetime(2026, 12, 21) and datetime.fromtimestamp(t1) == datetime(2026, 12, 22)
    lab, t0, t1 = recap_range("今天群里聊了什么", now, None)
    assert lab == "今天" and datetime.fromtimestamp(t0) == datetime(2026, 12, 22)
    lab, t0, t1 = recap_range("刚才聊了啥", now, ts - 3 * 3600)             # 他 3 小时前说过话：从那以后
    assert "12:30" in lab and t0 == ts - 3 * 3600
    lab, t0, t1 = recap_range("刚才聊了啥", now, ts - 30 * 3600)            # 30 小时没说话：最多翻 12 小时
    assert t0 == ts - 12 * 3600
    lab, t0, t1 = recap_range("刚才聊了啥", now, ts - 300)                  # 5 分钟前刚说过话：看最近 2 小时
    assert lab == "最近两小时" and t0 == ts - 7200
    assert recap_range("错过了什么", now, None)[0] == "最近两小时"


def _fill(gc, now, n, start_ago, step=30, who=(FRIEND2, "小王")):
    for i in range(n):
        gc._record(GROUP, who[0], who[1], f"第 {i} 句：周六去爬山吗" if i % 7 == 0 else f"第 {i} 句闲聊", 1000 + i, ts=now - start_ago + i * step)


def test_recap_block_raw_since_last_seen(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    gc._record(GROUP, FRIEND, "老张", "我先去开会了", 1, ts=now - 4 * 3600)
    gc._record(GROUP, FRIEND2, "小王", "他走之前说的旧话", 2, ts=now - 5 * 3600)       # 在他上次说话之前：不翻
    _fill(gc, now, 10, 3600)
    gc._record(GROUP, FRIEND2, "小王", "老张回来记得交报告", 50, ts=now - 600)
    gc._record(GROUP, 10001, "小满", "周六我也想去", 51, role="assistant", ts=now - 500)
    gc._record(GROUP, FRIEND2, "小王", "[表情包：大笑]", 52, ts=now - 400)
    assert gc.recap_block(GROUP, now) == ""                                           # 还没人问
    gc._record(GROUP, FRIEND, "老张", "刚才聊了啥", 60, ts=now - 5)
    b = gc.recap_block(GROUP, now)
    assert b.startswith(f"# {RECAP_BRIEF}（从他上次说话") and "12 条消息" in b
    assert "他走之前说的旧话" not in b and "表情包" not in b and "刚才聊了啥" not in b
    assert "小王：第 0 句：周六去爬山吗" in b and "你（" in b and "周六我也想去" in b
    assert "这段时间有人提到过老张：" in b and "交报告" in b.split("这段时间有人提到过老张：")[1]
    assert b.endswith(HOWTO)


def test_recap_block_nothing_said(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    gc._record(GROUP, FRIEND, "老张", "我先去开会了", 1, ts=now - 4 * 3600)
    gc._record(GROUP, FRIEND, "老张", "我错过了什么", 2, ts=now - 5)
    b = gc.recap_block(GROUP, now)
    assert "0 条消息" in b and "没人说话" in b and "别编" in b


def test_recap_block_uses_episodes_when_long(cfg, brain):
    gc, _ = _gc(cfg, brain)
    # 42.0 钟固定在昨天 22 点：“今天聊了啥”只算当天零点以后的，凌晨跑这个测试时 6 小时前的话有一半落在前一天（以前凌晨会挂）
    from datetime import datetime, timedelta
    now = (datetime.now() - timedelta(days=1)).replace(hour=22, minute=0, second=0, microsecond=0).timestamp()
    _fill(gc, now, 90, 6 * 3600, step=200)                     # 6 小时里 90 条：太多，给摘要
    rows = gc._rows(GROUP, 200)
    a, b_ = rows[10], rows[40]
    gc.db.conn.execute("INSERT INTO qq_episodes(group_id, a_id, b_id, a_ts, b_ts, speakers, lines, created) VALUES (?,?,?,?,?,?,?,?)",
                       (GROUP, a["id"], b_["id"], a["ts"], b_["ts"], str(FRIEND2),
                        json.dumps([{"t": "小王约大家周六爬山，还没人答应", "ids": [rows[14]["id"]]}], ensure_ascii=False), now))
    gc.db.conn.commit()
    gc._record(GROUP, FRIEND, "老张", "今天群里聊了啥", 999, ts=now - 3)
    b = gc.recap_block(GROUP, now)
    assert "（今天，90 条消息）" in b or "条消息）" in b
    assert "摘要（每条后面是一句原话）：" in b and "小王约大家周六爬山，还没人答应（小王：「第 14 句：周六去爬山吗」）" in b
    assert "摘要之后又说的：" in b and "第 89 句闲聊" in b and "第 20 句闲聊" not in b     # 摘要之后的只给最后 25 条
    gc2, _ = _gc(cfg, brain, episodes=False)                   # 没有摘要可用：头尾各一段，中间略过的写明
    b2 = gc2.recap_block(GROUP, now)
    assert "（中间还有 30 条没列出来）" in b2 and "第 0 句" in b2 and "第 89 句闲聊" in b2


def test_recap_off(cfg, brain):
    gc, _ = _gc(cfg, brain, recap=False)
    gc._record(GROUP, FRIEND, "老张", "刚才聊了啥", 1, ts=time.time() - 2)
    assert gc.recap_block(GROUP) == ""


def test_speak_answers_recap_without_web_search(cfg, brain):
    """被叫到问“刚才聊了啥”：提示词里是翻出来的聊天记录，不去联网；这一轮按“回答”算（最多 3 条）。"""
    gc, ob = _gc(cfg, brain, max_bubbles=2, agent=True)
    now = time.time()
    gc._record(GROUP, FRIEND, "老张", "我先去开会了", 1, ts=now - 3 * 3600)
    _fill(gc, now, 8, 1800)
    gc._record(GROUP, FRIEND, "老张", "@你 刚才聊了啥", 77, ts=now - 2, to_her=True)
    called = []

    async def think(*a, **k):
        called.append("agent")
        return None
    gc.agent_think = think
    brain.llm.reply = json.dumps({"act": "say", "kind": "I1", "len": "long", "move": "回答",
                                  "say": ["小王在约周六爬山", "还没人答应", "别的都是闲聊"]}, ensure_ascii=False)
    assert asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=77, who="老张")) is True
    prompt = brain.llm.group_calls[-1][-1]["content"]
    assert RECAP_BRIEF in prompt and "周六去爬山吗" in prompt and not called
    assert len(ob.sent) == 3

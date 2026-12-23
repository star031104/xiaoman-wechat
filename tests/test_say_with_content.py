"""40.0 说话层：内容不被扔掉（长度按一轮算、回答不按闲聊卡、不再保送“最短的”）、三条误伤的检查、
拿自己是 AI 开玩笑不算说幕后、额度只看当天、黑话表不收人名、裁判看得到群里今天说过的数字。
都用假模型，不联网。名字都是编的（小王 / 老张）。"""
import asyncio
import json
import time

from conftest import FRIEND, FRIEND2, GROUP, J, _gc, noon


def _fill_chat(gc, n=24):
    """群里先有点聊天：群友单条 6 个字上下，连着发两三条才说完一件事。"""
    t0 = time.time() - 3600
    for i in range(n):
        uid = FRIEND if (i // 3) % 2 == 0 else FRIEND2
        gc.db.conn.execute("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts) VALUES (?,?,?,?,?,?)",
                           (GROUP, uid, "小王" if uid == FRIEND else "老张", "user", "今天真的好冷啊", t0 + i * 20))
    gc.db.conn.commit()


def _judge_equal(brain, n=3):
    orig = brain.llm.chat

    async def chat(messages, **kw):
        if "帮她挑一句最好的" in messages[-1]["content"]:
            return json.dumps({"cands": [{"k": k + 1, "score": 4} for k in range(n)], "best": 1})
        return await orig(messages, **kw)
    brain.llm.chat = chat


def _sent(ob):
    return "".join(s["data"].get("text", "") for _, segs in ob.sent for s in segs)


# ---------------- 长度：按一轮算，回答不按闲聊卡 ----------------
def test_turn_length_penalty_and_said_len():
    from aigroup.chat.choose import said_len, turn_length_penalty
    burst = {"med": 12, "p75": 20, "p90": 31}
    assert said_len(["这名字没见过 是啥", "[困]"]) == 8                       # 小表情不算字数
    assert said_len("第一条 / 第二条") == 6
    assert turn_length_penalty(18, burst, 8, mentioned=False, answer=False) == (0.0, 20)
    assert turn_length_penalty(28, burst, 8, mentioned=False, answer=False)[0] == 1.2      # 多出一条消息的量扣 1.2
    assert turn_length_penalty(60, burst, 8, mentioned=False, answer=False)[0] == 3.0      # 最多扣 3
    assert turn_length_penalty(31, burst, 8, mentioned=True, answer=False) == (0.0, 31)    # 被叫到：一口气的九成位
    assert turn_length_penalty(80, burst, 8, mentioned=True, answer=True) == (0.0, 90)     # 回答：90 字以内不扣
    assert turn_length_penalty(120, burst, 8, mentioned=True, answer=True)[0] == 3.0
    assert turn_length_penalty(25, {}, 0, mentioned=False, answer=False)[0] == 1.0         # 样本不够：按 20 字、单位 6


def test_burst_len_counts_runs_by_same_speaker(cfg, brain):
    gc, _ = _gc(cfg, brain)
    assert gc.burst_len(GROUP) == {}                                          # 样本不够
    _fill_chat(gc, 90)
    b = gc.burst_len(GROUP)
    assert b["n"] == 30 and b["med"] == 21 and b["p75"] == 21                 # 每三条（7 个字）连着发 = 一口气 21 个字
    assert gc.group_len(GROUP) == 7


def test_answer_keeps_the_sentence_with_content(cfg, brain):
    """被叫到问事：带数字的那句不再因为“比群友长”落选。老办法（len_unit=bubble）会挑最短最空的。"""
    long_ = "查了，口碑主要在代码这块，榜单上 83.3 分，比上一版高了两成多，科研题还是短板"
    for unit, want in (("turn", "83.3"), ("bubble", "还行吧")):
        gc, ob = _gc(cfg, brain, cooldown_seconds=0, len_unit=unit, length_match=True)
        brain.db.conn.execute("DELETE FROM qq_group_messages")
        brain.db.conn.execute("DELETE FROM kv WHERE k LIKE 'qq_grouplen%' OR k LIKE 'qq_burstlen%'")
        _fill_chat(gc, 30)
        gc._record(GROUP, FRIEND, "小王", "你帮我看看新出的那个模型大家评价怎么样", 1)
        _judge_equal(brain)
        brain.llm.reply = J(act="say", kind="I1", to=1, len="mid", say=[long_], alt=[["还行吧"], ["代码不错，科研一般"]], move="回答")
        assert asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=1, who="小王"))
        assert want in _sent(ob), (unit, _sent(ob))
        q = json.loads(brain.db.conn.execute("SELECT quality FROM qq_trace ORDER BY id DESC LIMIT 1").fetchone()[0])
        assert q["answer"] is True and q["cands"][0]["len"] == (0.0 if unit == "turn" else 3.0)


def test_answering_three_ways(cfg, brain):
    from aigroup.chat.speak import FRESH_BRIEF
    from aigroup.chat.turn import Turn
    from aigroup.agent.mixin import brief_block
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", "今天好冷", 1)
    gc._record(GROUP, FRIEND, "小王", "你觉得哪个好", 2)
    mk = lambda **kw: Turn(gid=GROUP, mentioned=False, owner_spoke=False, trigger=None, who="小王", **kw)  # noqa: E731
    assert FRESH_BRIEF in brief_block("某件事", {"answer_points": ["一条"], "answer_short": "结论"})       # 两边说法一致
    assert FRESH_BRIEF not in brief_block("某件事", {"answer_points": ["一条"]}, fresh=False)
    assert gc.answering(mk(web="# 你刚在手机上查了一下：某件事\n结论：……"))                     # 刚查完
    assert not gc.answering(mk(web="# 你刚才查过的（还记得）：某件事"))                         # 半小时前查的不算
    t = mk()
    t.mentioned, t.trigger = True, 2
    assert gc.answering(t)                                                    # 被叫到，那句在问事
    t.trigger = 1
    assert not gc.answering(t)                                                # 被叫到，只是闲聊
    t = mk(asked=True)
    t.plan = {"move": "回答"}
    assert gc.answering(t)                                                    # 有人在问大家，她这句是回答
    t.plan = {"move": "接梗"}
    assert not gc.answering(t)


# ---------------- 另外几种说法：换角度，不保送“最短的” ----------------
def test_alt_asks_for_angles_not_shortest(cfg, brain):
    gc, _ = _gc(cfg, brain, candidates=3)
    fmt = gc._plan_format(GROUP, brain.persona, True)
    assert "角度和 say 真的不一样" in fmt and "最短的、几个字的" not in fmt and "别人多半想不到的接法" in fmt
    gc.g["cand_style"] = "classic"
    assert "再来一种最短的、几个字的" in gc._plan_format(GROUP, brain.persona, True)


def test_principles_two_styles():
    from aigroup.chat import policy
    from aigroup.chat.character import FLOOR, floor_text
    from aigroup.chat.choose import judge_prompt
    assert "有东西可加才说" in policy.skip_line() and "大多数时候 skip" in policy.skip_line("39")
    assert "不算交报告" in policy.speaker_text() and "不算交报告" not in policy.speaker_text("39")
    p = judge_prompt("小王：帮我查一下", ["a", "b"], mentioned=True, group_len=20, answer=True)
    assert "别挑最短最空的" in p and "20 个字以内" in p
    assert "别挑最短最空的" not in judge_prompt("x", ["a"], mentioned=True, answer=True, style="39")
    assert floor_text(False) == FLOOR and "这是你的主场" in floor_text(True) and "提示词" in floor_text(True)


# ---------------- 三条误伤 ----------------
def test_addressee_mentioning_someone_present_is_fine(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, FRIEND2, "老张", "[图片：照片：一碟蘸料配一盘煎饺]", 1)
    gc._record(GROUP, FRIEND, "小王", "蘸的啥", 2)
    assert gc._addressee(GROUP, "我也想问，老张给个配方", FRIEND, None) == ""       # 他就在聊天里，顺口叫他不算
    assert gc._addressee(GROUP, "这顿老张请，记得找我收", FRIEND, None) == ""
    assert "叫错人" in gc._addressee(GROUP, "老张你也太拼了", FRIEND, None)          # 冲着他说“你……”才算


def test_stale_ask_spares_recalled_fact(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    for i, (txt, ago) in enumerate([("我不吃香菜的 闻着都难受", 3 * 3600), ("那份文档晚点发群里", 3 * 3600 - 60),
                                    ("[图片：照片：一盆凉拌菜，上面铺满香菜]", 60), ("这家拌菜绝了", 30)]):
        gc.db.conn.execute("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts, qq_msg_id) VALUES (?,?,?,?,?,?,?)",
                           (GROUP, FRIEND, "小王", "user", txt, now - ago, 100 + i))
    gc.db.conn.commit()
    assert gc._stale_ask(GROUP, "？你不是不吃香菜吗 这一盆你能下几筷子", False, now) == ""     # 拿记得的事接眼下的话
    assert "追问之前的事" in gc._stale_ask(GROUP, "那份文档发了没", False, now)              # 追问旧事的结果照样算


def test_avoid_words_only_when_about_him(cfg, brain):
    from aigroup.chat.quality import about_him, check
    assert about_him("你成绩咋样了", []) and about_him("小王的成绩出了", ["小王"]) and not about_him("这学长的成绩单挺离谱", ["小王"])
    s, h = check("这学长的成绩单挺离谱", avoid=["成绩"], about=["小王"])
    assert not any("雷区" in x for x in h)
    s, h = check("你成绩咋样了", avoid=["成绩"], about=["小王"])
    assert any("雷区" in x for x in h)
    s, h = check("这学长的成绩单挺离谱", avoid=["成绩"])                           # 没给名单 = 老办法
    assert any("雷区" in x for x in h)
    gc, _ = _gc(cfg, brain)
    gc.avoid_words = lambda gid, focus, target: ["成绩"]
    assert not gc.hard_issues(GROUP, ["我刚查了下，这学长的成绩单是他自己晒的"], [FRIEND])
    assert any("雷区" in x for x in gc.hard_issues(GROUP, ["你这成绩是认真的吗"], [FRIEND]))
    gc.g["avoid_about_only"] = False
    assert any("雷区" in x for x in gc.hard_issues(GROUP, ["我刚查了下，这学长的成绩单是他自己晒的"], [FRIEND]))


def test_ai_self_joke_is_not_backstage(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", "你也该升级一下了吧", 1)
    assert not gc.hard_issues(GROUP, ["行，我刚升级完，你没发现吗"], [FRIEND])       # 群里正聊升级：自嘲不算说幕后
    assert gc.hard_issues(GROUP, ["我的提示词里可没写这个"], [FRIEND])               # 真的幕后照样拦
    gc.g["ai_jokes"] = False
    assert gc.hard_issues(GROUP, ["行，我刚升级完，你没发现吗"], [FRIEND])
    gc2, _ = _gc(cfg, brain)
    gc2.db.conn.execute("DELETE FROM qq_group_messages")
    gc2._record(GROUP, FRIEND, "小王", "今天吃啥", 2)
    assert gc2.hard_issues(GROUP, ["行，我刚升级完，你没发现吗"], [FRIEND])          # 没人聊 AI：照旧


# ---------------- 额度、黑话表、裁判的上下文 ----------------
def test_budget_day_mode_has_no_window(cfg, brain):
    gc, _ = _gc(cfg, brain, unprompted_per_day=30)
    now = noon()
    for i in range(11):
        gc.db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, mentioned, text) VALUES (?,?,0,?)", (now - 600 - i, GROUP, "x"))
    gc.db.conn.commit()
    assert gc.budget_left(GROUP, now) == ""                                   # 40.0 默认只看当天
    gc.g["budget_mode"] = "soft"
    assert "4 小时主动额度用完" in gc.budget_left(GROUP, now)
    gc.g.update(budget_mode="day", unprompted_per_day=10)
    assert "当天主动额度用完" in gc.budget_left(GROUP, now)


def test_jargon_never_explains_names(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc.learner.blocked = {"老张", "满满"}
    for term, meaning in (("老张", "某游戏主播"), ("满满", "某短剧里的包间名"), ("开摆", "不干了，摆烂")):
        brain.db.conn.execute("INSERT INTO qq_jargon(group_id, term, count, meaning, is_jargon, status, users, by_user) "
                              "VALUES (?,?,?,?,?,?,?,?)", (GROUP, term, 5, meaning, 2, "ok", "[1]", "{}"))
    brain.db.conn.commit()
    got = {j["term"] for j in gc.learner.jargon_in(GROUP, "老张今天又开摆了，满满你说呢")}
    assert got == {"开摆"}
    assert {"满满", "小满"} <= gc.refresh_name_blocks()                        # 她自己的名字、外号也进名单


def test_said_numbers_finds_earlier_lines(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    gc.db.conn.execute("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts) VALUES (?,?,?,?,?,?)",
                       (GROUP, FRIEND, "小王", "user", "我跟他讲就当省了两三千块算了", now - 3 * 3600))
    for i in range(12):
        gc.db.conn.execute("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts) VALUES (?,?,?,?,?,?)",
                           (GROUP, FRIEND2, "老张", "user", f"别的话 {i}", now - 600 + i))
    gc.db.conn.commit()
    assert "省了两三千" in gc.said_numbers(GROUP, "省了两三千的运费")
    assert gc.said_numbers(GROUP, "这也太离谱了") == ""
    ctx, *_ = gc._critic_ctx(GROUP, "省了两三千的运费")
    assert "这些数字不算她编的" in ctx and "就当省了两三千" in ctx


# ---------------- 查完怎么说：被叫去查的，查到的要说出来 ----------------
def test_brief_asked_tells_her_to_say_what_she_found():
    from aigroup.agent.mixin import brief_block
    d = {"answer_short": "代码好、科研弱", "answer_points": ["榜单 83.3 分", "科研题还是短板"], "unknown": "国外论坛的评价没查到"}
    assert "把查到的说清楚" in brief_block("某模型的评价", d, asked=True)
    assert "把查到的说清楚" not in brief_block("某模型的评价", d)                     # 她自己顺手查的：照旧
    assert "把查到的说清楚" not in brief_block("某模型的评价", d, fresh=False, asked=True)
    assert "把查到的说清楚" not in brief_block("x", {"answer_points": [], "unknown": "没查到", "answerable": False}, asked=True)


def test_asked_research_may_use_three_bubbles(cfg, brain):
    from aigroup.agent.mixin import brief_block
    gc, ob = _gc(cfg, brain, cooldown_seconds=0)
    _fill_chat(gc, 30)
    gc._record(GROUP, FRIEND, "小王", "你帮我查查新出的那个模型大家评价怎么样", 1)
    _judge_equal(brain, 1)
    web = brief_block("某模型的评价", {"answer_short": "代码好、科研弱", "answer_points": ["榜单 83.3 分", "科研题还是短板"]}, asked=True)
    say = ["查了，代码这块口碑不错", "榜单上 83.3 分，比上一版高两成", "科研题还是短板，国外论坛的评价没查到"]
    brain.llm.reply = J(act="say", kind="I1", to=1, len="long", say=say, alt=[], move="回答")
    assert asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=1, who="小王", web=web))
    out = [s["data"].get("text", "") for _, segs in ob.sent for s in segs if s["type"] == "text"]
    assert len(out) == 3 and "83.3" in "".join(out), out


# ---------------- 提示词瘦身 ----------------
def test_slim_prompt_drops_made_up_schedule_and_stats(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", "今天吃啥", 1)
    gc.rel_graph_block = lambda gid: "# 群里谁和谁常聊（这两周的回复、@ 和接话数出来的）\n- 小王 和 老张：互相回复 3 次"
    gc.drift_rx_block = lambda: "# 上周你走样的地方（这周照着改）\n- 别这样"
    sys_slim = asyncio.run(gc.build_messages(GROUP, False, False, "小王", focus=[FRIEND]))[0]["content"]
    assert "你今天自己的安排" not in sys_slim and "谁和谁常聊" not in sys_slim and "上周你走样" not in sys_slim
    assert "# 日历（今天 " in sys_slim                                         # 今天几号还在
    gc.g["prompt_slim"] = False
    gc.__dict__.pop("_static_cache", None)
    sys_old = asyncio.run(gc.build_messages(GROUP, False, False, "小王", focus=[FRIEND]))[0]["content"]
    assert "你今天自己的安排" in sys_old and "谁和谁常聊" in sys_old and "上周你走样" in sys_old


def test_slim_person_line_is_shorter_but_keeps_must_fields(cfg, brain):
    from aigroup.memory.people import profile_line
    prof = {"印象": "爱吐槽的技术顾问", "称呼": "王哥", "性格": "自信" * 60, "说话风格": "短句" * 70, "兴趣": "打球" * 60,
            "近况": "在赶论文", "和你": "常互损", "别碰": "他的发际线", "记得的事": ["养了一只橘猫叫团子"] * 3}
    long_, short = profile_line("小王", prof, "很熟", ""), profile_line("小王", prof, "很熟", "", cap=450)
    assert len(short) < len(long_) and len(short) <= 470
    assert all(x in short for x in ("称呼：王哥", "近况：在赶论文", "和你：常互损", "别碰：他的发际线", "熟悉度：很熟"))


def test_sleepy_only_late_at_night():
    from datetime import datetime
    from aigroup.chat.body import body_line
    cyc = {"pressure": 50.0, "awake_h": 14.0}
    ten_pm, two_am = datetime(2026, 12, 16, 22, 6), datetime(2026, 12, 17, 2, 0)
    assert "困" not in body_line(ten_pm, cyc, sleepy_from=1) and "困" in body_line(two_am, cyc, sleepy_from=1)
    assert "困" in body_line(ten_pm, cyc) and "困" in body_line(ten_pm, cyc, sleepy_from=-1)        # 老办法：只看醒了多久
    assert "刚起床" in body_line(ten_pm, {"pressure": 0, "awake_h": 0.5}, sleepy_from=1)


def test_weather_only_when_talked_about(cfg, brain):
    gc, _ = _gc(cfg, brain)

    class W:
        def get(self, uid):
            return {"kind": "home", "city": "某地"}

        def note(self, uid, he="他"):
            return "（他在某地住，那边现在阴 12°C）"
    gc.where = W()
    gc._record(GROUP, FRIEND, "小王", "这新模型有点东西", 1)
    assert "那边现在" not in gc.focus_block(GROUP, [FRIEND])
    gc._record(GROUP, FRIEND, "小王", "明天出门要带伞吗", 2)
    assert "那边现在阴" in gc.focus_block(GROUP, [FRIEND])
    gc2, _ = _gc(cfg, brain, prompt_slim=False)
    gc2.where = W()
    gc2.db.conn.execute("DELETE FROM qq_group_messages")
    gc2._record(GROUP, FRIEND, "小王", "这新模型有点东西", 3)
    assert "那边现在阴" in gc2.focus_block(GROUP, [FRIEND])                    # 关掉瘦身：照旧每轮都带


def test_read_text_skips_trivial_and_names():
    from aigroup.chat.meme import read_text, trivial_text
    assert trivial_text("hhh") and trivial_text("哈哈哈哈") and trivial_text("？？") and trivial_text("[旺柴]") and not trivial_text("这是赶着去抢票吗")
    parsed = {"lines": [{"who": "小王", "text": "hhh", "means": "哈哈，觉得好笑", "tone": "玩笑"},
                        {"who": "小王", "text": "你不就能回答一下吗", "means": "是在说她其实能读链接", "tone": "追问"}],
              "memes": [{"term": "小", "means": "指群里的 AI 群友", "sure": 0.9, "kind": "外号"},
                        {"term": "满满", "means": "某部短剧里的包间名", "sure": 0.9, "kind": "外号"},
                        {"term": "开摆", "means": "不干了", "sure": 0.9, "kind": "网络梗"}]}
    txt, _ = read_text(parsed, {}, 0.7, slim=True, names=("满满", "小王"))
    assert "hhh" not in txt and "能读链接" in txt and "包间" not in txt and "「小」" not in txt and "开摆" in txt
    old, _ = read_text(parsed, {}, 0.7)
    assert "hhh" in old and "包间" in old


def test_slim_recall_keeps_only_close_or_recent():
    from aigroup.chat.prompt import slim_recall
    now = time.time()
    found = {"facts": [{"text": "五十天前别人的事", "t_valid": now - 50 * 86400, "_conf": 0.62},
                       {"text": "对得很准的旧事", "t_valid": now - 40 * 86400, "_conf": 0.93},
                       {"text": "上周的事", "t_valid": now - 5 * 86400, "_conf": 0.61},
                       {"text": "又一条上周的", "t_valid": now - 6 * 86400, "_conf": 0.61}],
             "messages": [{"content": f"m{i}"} for i in range(4)]}
    out = slim_recall(found, now)
    assert [f["text"] for f in out["facts"]] == ["对得很准的旧事", "上周的事"] and len(out["messages"]) == 2


def test_length_block_talks_about_a_turn(cfg, brain):
    gc, _ = _gc(cfg, brain, length_match=True)
    _fill_chat(gc, 90)
    blk = gc.length_block(GROUP)
    assert "连着发两三条" in blk and "不用硬缩" in blk and "能短就短" not in blk
    gc.g["len_unit"] = "bubble"
    assert "能短就短" in gc.length_block(GROUP)


def test_sore_spots_ignore_laughing_stickers_and_urls(cfg, brain):
    from aigroup.chat.empathy import DISTRESS_STICKER, _plain
    assert DISTRESS_STICKER.search("[表情包：委屈大哭]") and not DISTRESS_STICKER.search("[表情包：笑哭了]")
    assert not DISTRESS_STICKER.search("[表情包:调侃对方哭笑不得]")
    assert _plain("https://example.com/a?b=1 这地方有啥好玩的") == "这地方有啥好玩的"


def test_person_card_cuts_avoid_at_a_word(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", "今天吃啥", 1)
    gc.person = lambda uid, gid: {"name": "小王", "familiarity": "很熟",
                                  "profile": {"别碰": "公司、兼职、实习单位的任何事；感情上的事也别问；别拿他的发际线开玩笑", "和你": "常互损"}}
    card = gc.person_card(GROUP, FRIEND)
    assert "别碰：公司、兼职、实习单位的任何事…" in card and "；感" not in card


def test_good_examples_include_my_own_high_scores(cfg, brain):
    from aigroup.memory import review as R
    gc, _ = _gc(cfg, brain)
    now = time.time()
    ctx = "小王：这家自助餐人均四百\n老张：还叫穷鬼自助餐厅"
    rows = [("a1", "穷鬼自助人均四百，这是按富鬼算的吧", 4, "", ""),                     # 你自己打的 4 分：算
            ("a2", "人均四百的自助餐我请不起", 4, "claude-review", ""),                 # 复核 4 分没标“好”：不算
            ("a3", "这活本质是格式问题，丢一份别人写好的当模板，让它照那个结构往里填就行", 5, "", "")]     # 长一点的也收
    for tr, said, sc, src, tags in rows:
        gc.db.conn.execute("INSERT INTO qq_human_score(trace, group_id, said, context, score, ts, src, tags, better) VALUES (?,?,?,?,?,?,?,?,?)",
                           (tr, GROUP, said, ctx, sc, now - 9 * 86400, src, tags, ""))
    gc.db.conn.commit()
    got = [e["said"] for e in R.good_examples(gc.db, GROUP, ["小王：今天去吃的自助餐", "老张：人均要四百块"], k=5)]
    assert rows[0][1] in got and rows[2][1] in got and rows[1][1] not in got


# ---------------- 有东西可说：真标题、赛况 ----------------
def test_headlines_block_and_tick(cfg, brain, monkeypatch):
    gc, _ = _gc(cfg, brain, feed=True, feed_need_talk=False)
    gc._feed_init()
    today = f"{brain.now():%Y-%m-%d}"
    for i, (topic, title, date, ev) in enumerate([("羽毛球", "某站公开赛决赛今晚开打", today, 1), ("羽毛球", "某站公开赛决赛今晚开打（另一家）", today, 1),
                                                  ("新模型", "某公司发布新模型，价格不变", today, 2), ("旧闻", "一周前的旧闻", "2020-01-01", 3)]):
        gc.db.conn.execute("INSERT INTO qq_feed(group_id, topic, title, url, date, snippet, event_id, shared, ts) VALUES (?,?,?,?,?,?,?,0,?)",
                           (GROUP, topic, title, f"https://news.example.cn/{i}", date, "", ev, time.time()))
    gc.db.conn.commit()
    blk = gc.headlines_block(GROUP)
    assert "你今天刷到的" in blk and blk.count("\n- ") == 2 and "一周前" not in blk and "只看了标题" in blk
    assert blk.count("某站公开赛") == 1                                        # 同一件事两家都报了：只列一条
    user = asyncio.run(gc.build_messages(GROUP, False, False, "小王"))[1]["content"]
    assert "你今天刷到的" in user and "你最近在了解、感兴趣的东西" not in user
    gc.g["headlines"] = False
    assert gc.headlines_block(GROUP) == ""
    gc.g["headlines"] = True
    calls = []

    async def fake_refresh(gid, k=None):
        calls.append(k)
        return 0
    monkeypatch.setattr(gc, "feed_refresh", fake_refresh)
    monkeypatch.setattr(brain, "now", lambda: brain.__class__.now(brain).replace(hour=9))

    async def go():
        gc.headlines_tick(GROUP, time.time())
        gc.headlines_tick(GROUP, time.time())                                 # 同一个时段只刷一次
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
    asyncio.run(go())
    assert calls == [3]


def test_live_block_fetches_in_background_and_reuses(cfg, brain):
    gc, _ = _gc(cfg, brain, sports_live=True)
    n = []

    async def fake_brief(gid, text):
        n.append(text)
        return "# 赛程比分（赛事数据接口：某站；12-17 20:00 拉取）\n- 20:00 甲队 2:1 乙队（已结束）"
    gc.sports_brief = fake_brief

    async def go():
        first = gc.live_block(GROUP, "今晚 KPL 狼队打谁")                      # 第一句：后台去拉，这一轮还没有
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
        second = gc.live_block(GROUP, "KPL 这把狼队稳了")                       # 第二句：用刚拉到的，不重拉
        return first, second
    first, second = asyncio.run(go())
    assert first == "" and "甲队 2:1 乙队" in second and "别编" in second and len(n) == 1
    assert gc.live_block(GROUP, "今天吃啥") == ""                              # 没在聊比赛：不给
    gc.g["sports_live"] = False
    assert gc.live_block(GROUP, "KPL 这把狼队稳了") == ""


# ---------------- 裁判：排“群友最想接哪句” ----------------
def test_parse_rank_and_penalty():
    from aigroup.chat.choose import judge_penalty, judge_prompt_rank, parse_judge
    raw = json.dumps({"cands": [{"k": 1, "kind": "看法", "bad": 0, "adds": "无", "why": "只是附和"},
                                {"k": 2, "kind": "事实", "bad": 0, "adds": "榜单的数字", "why": "有内容"},
                                {"k": 3, "kind": "玩笑", "bad": 0, "adds": " ", "why": ""}], "rank": [2, 1], "best": 2})
    j = parse_judge(raw, 3)
    assert j["rank"] == [2, 1, 3] and j["cands"][2]["pos"] == 0 and j["cands"][1]["pos"] == 1 and j["cands"][3]["pos"] == 2
    assert j["cands"][1]["adds"] == "无" and j["cands"][3]["adds"] == "无" and j["cands"][2]["adds"] == "榜单的数字"
    assert "abs" not in j["cands"][2] and j["cands"][3]["score"] == 3.0                        # 这一问不打分
    assert judge_penalty(j["cands"][2]) == (0.0, [])
    pen, hits = judge_penalty(j["cands"][1])
    assert pen == 1.5 and hits == ["挑选：没带新东西"]                                          # 排第二 0.7 + 空话 0.8
    assert judge_penalty({"score": 3.0, "bad": 0})[0] == 1.6                                   # 没给排序：还按打分算
    p = judge_prompt_rank("小王：今天好冷", ["a", "b"], taste="# 口味\n- x")
    assert "帮她挑一句最好的" in p and "群友最想接" in p and "短不等于好" in p and "# 口味" in p
    assert "编的，不算新东西" in p and "毛病已经另外查过了" in p and "\"score\"" not in p and "best" not in p   # 只排序：不找毛病、不打分
    assert "排前面" in judge_prompt_rank("x", ["a"], answer=True)


def test_rank_keeps_a_floor_score():
    """排序只管谁比谁好；这句本身就不对（底分 ≤2）还得有一路能扣——几句都不行、只有一句时全靠它。
    找毛病和底分是 39.x 那一问，排序是另一问，merge_rank 合起来。"""
    from aigroup.chat.choose import judge_penalty, merge_rank, parse_judge
    fault = parse_judge(json.dumps({"cands": [{"k": 1, "kind": "看法", "bad": 0, "why": "接的不是眼下这句", "score": 2},
                                              {"k": 2, "kind": "事实", "bad": 5, "why": "日期是编的", "score": 4},
                                              {"k": 3, "kind": "玩笑", "bad": 0, "why": "", "score": 4}], "best": 3}), 3)
    order = parse_judge(json.dumps({"cands": [{"k": 1, "adds": "一个看法"}, {"k": 2, "adds": "一个日期"}, {"k": 3, "adds": "无"}],
                                    "rank": [2, 1, 3]}), 3)
    j = merge_rank(fault, order, 3)
    assert j["best"] == 3 and j["rank"] == [2, 1, 3]
    assert [j["cands"][k]["pos"] for k in (1, 2, 3)] == [1, 0, 2] and [j["cands"][k]["abs"] for k in (1, 2, 3)] == [2.0, 4.0, 4.0]
    assert j["cands"][3]["adds"] == "无" and j["cands"][2]["bad"] == 5
    pen, hits = judge_penalty(j["cands"][1])
    assert pen == 3.1 and hits == ["挑选打 2 分：接的不是眼下这句"]                # 排第二 0.7 + 底分 2 分（5-2）×0.8
    pen, hits = judge_penalty(j["cands"][2])
    assert pen == 4.0 and hits[0].startswith("挑选：")                           # 排第一也没用：编了日期照扣 4
    assert judge_penalty(j["cands"][3]) == (2.2, ["挑选：没带新东西"])            # 4 分不扣，只算名次 1.4 + 空话 0.8
    # 排序那一问没成：原样是 39.x 的打分
    only = parse_judge(json.dumps({"cands": [{"k": 1, "score": 4, "bad": 0}], "best": 1}), 1)
    assert merge_rank(only, parse_judge("坏了", 1), 1) is only and judge_penalty(only["cands"][1])[0] == 0.8
    # 找毛病那一问没成：只有名次，没有底分（默认的 3 分不当底分用）
    j2 = merge_rank({}, order, 3)
    assert "abs" not in j2["cands"][2] and judge_penalty(j2["cands"][1]) == (0.7, []) and j2["best"] is None


def test_rank_style_asks_two_questions(cfg, brain):
    """排序版一轮问两句（同时发）：找毛病那句和 39.x 一样，排序那句不带事故清单。"""
    gc, _ = _gc(cfg, brain)
    _fill_chat(gc, 30)
    seen = []
    orig = brain.llm.chat

    async def chat(messages, **kw):
        txt = messages[-1]["content"]
        if "帮她挑一句最好的" in txt:
            seen.append((txt, kw.get("schema") or {}))
            if "毛病已经另外查过了" in txt:
                return json.dumps({"cands": [{"k": 1, "adds": "无"}, {"k": 2, "adds": "一个数字"}], "rank": [2, 1]})
            return json.dumps({"cands": [{"k": 1, "kind": "看法", "bad": 0, "why": "", "score": 4},
                                         {"k": 2, "kind": "事实", "bad": 0, "why": "", "score": 2}], "best": 1})
        return await orig(messages, **kw)
    brain.llm.chat = chat
    gc.g["judge_shuffle"] = False
    j = asyncio.run(gc.judge_cands(GROUP, [["确实"], ["榜单上涨了 12 分"]], mentioned=True))
    assert len(seen) == 2 and "再按这 4 条给每句打 1~5 分" in seen[0][0] and "毛病已经另外查过了" in seen[1][0]
    assert "替别人回答" in seen[0][0] and "替别人回答" not in seen[1][0]            # 事故清单只在找毛病那一问里
    assert j["cands"][2]["pos"] == 0 and j["cands"][2]["abs"] == 2.0 and j["cands"][1]["adds"] == "无" and j["best"] == 1
    seen.clear()
    gc.g["judge_style"] = "score"
    j = asyncio.run(gc.judge_cands(GROUP, [["确实"], ["榜单上涨了 12 分"]], mentioned=True))
    assert len(seen) == 1 and "pos" not in j["cands"][1]                          # 打分版还是只问一句


def _rank_judge(brain, want: str, adds_none=False):
    """假裁判：哪句里有 want 就把它排第一。"""
    orig = brain.llm.chat
    seen = []

    async def chat(messages, **kw):
        txt = messages[-1]["content"]
        if "帮她挑一句最好的" in txt:
            seen.append(txt)
            lines = [ln for ln in txt.split("# 她想发的几种说法\n")[1].split("\n\n")[0].split("\n") if ln[:1].isdigit()]
            ks = [int(ln.split(". ", 1)[0]) for ln in lines]
            first = next((int(ln.split(". ", 1)[0]) for ln in lines if want in ln), ks[0])
            rank = [first] + [k for k in ks if k != first]
            return json.dumps({"cands": [{"k": k, "kind": "看法", "bad": 0, "adds": "无" if adds_none else "有", "why": ""} for k in ks],
                               "rank": rank, "best": first})
        return await orig(messages, **kw)
    brain.llm.chat = chat
    return seen


def test_rank_judge_with_shuffle_maps_back(cfg, brain):
    gc, ob = _gc(cfg, brain, cooldown_seconds=0, judge_shuffle=True, length_match=False)
    _fill_chat(gc, 30)
    gc._record(GROUP, FRIEND, "小王", "这新模型到底行不行", 1)
    seen = _rank_judge(brain, "榜单")
    alts = [["确实"], ["看榜单是涨了一截，写代码这块最明显"]]
    brain.llm.reply = J(act="say", kind="I1", to=1, len="short", say=["凑合吧"], alt=alts, move="回答")
    assert asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=1, who="小王"))
    assert "看榜单是涨了一截" in _sent(ob)                                    # 顺序打乱过，挑中的还是带内容的那句
    order = [ln.split(". ", 1)[1] for ln in seen[0].split("# 她想发的几种说法\n")[1].split("\n\n")[0].split("\n")]
    assert order == ["看榜单是涨了一截，写代码这块最明显", "确实", "凑合吧"]                  # 给裁判看的顺序打乱了（按内容定的，每次一样）
    q = json.loads(brain.db.conn.execute("SELECT quality FROM qq_trace ORDER BY id DESC LIMIT 1").fetchone()[0])
    assert [c["text"] for c in q["cands"] if c["judge"] == 0.0] == ["看榜单是涨了一截，写代码这块最明显"] and q["cands"][0].get("adds") == "有"


def test_skip_when_nothing_new_and_not_mentioned(cfg, brain):
    for mentioned, on, want in ((False, True, False), (True, True, True), (False, False, True)):
        gc, ob = _gc(cfg, brain, cooldown_seconds=0, skip_empty=on)
        brain.db.conn.execute("DELETE FROM qq_group_messages")
        _fill_chat(gc, 30)
        gc._record(GROUP, FRIEND, "小王", "今天真的好冷啊", 1)
        _rank_judge(brain, "确实", adds_none=True)
        brain.llm.reply = J(act="say", kind="I1", to=1, len="short", say=["确实冷"], alt=[["太真实了"]], move="附和")
        said = asyncio.run(gc.speak(GROUP, mentioned=mentioned, owner_spoke=False, trigger=1, who="小王"))
        assert bool(said) is want, (mentioned, on)
        if not want:
            q = json.loads(brain.db.conn.execute("SELECT quality FROM qq_trace ORDER BY id DESC LIMIT 1").fetchone()[0])
            assert q["empty"] is True and q["silence"] is True


def test_taste_block_uses_my_own_scores(cfg, brain):
    gc, _ = _gc(cfg, brain)
    assert gc.taste_block(GROUP) == ""                                        # 没打过分：不给
    now = time.time()
    rows = [("穷鬼自助人均四百，这是按富鬼算的吧", 5, ""), ("我一个 AI 都替你着急", 4, ""), ("这题我真会，先别急", 4, ""),
            ("确实", 1, ""), ("复核打的高分不算口味", 5, "claude-review")]
    for i, (said, sc, src) in enumerate(rows):
        gc.db.conn.execute("INSERT INTO qq_human_score(trace, group_id, said, context, score, ts, src) VALUES (?,?,?,?,?,?,?)",
                           (f"tt{i}", GROUP, said, "", sc, now - i, src))
    gc.db.conn.commit()
    blk = gc.taste_block(GROUP)
    assert "打过高分的几句" in blk and "富鬼" in blk and "给过低分的几句" in blk and "- 确实" in blk and "复核打的" not in blk
    gc.g["judge_style"] = "score"
    _fill_chat(gc, 30)
    seen = []
    orig = brain.llm.chat

    async def chat(messages, **kw):
        seen.append(messages[-1]["content"])
        return await orig(messages, **kw)
    brain.llm.chat = chat
    asyncio.run(gc.judge_cands(GROUP, [["还行吧"], ["确实"]], mentioned=True))
    assert "再按这 4 条给每句打 1~5 分" in seen[-1] and "打过高分" not in seen[-1]         # 39.x 的打分版还在
    gc.g["judge_style"] = "rank"
    asyncio.run(gc.judge_cands(GROUP, [["还行吧"], ["确实"]], mentioned=True))
    assert "把它们从“群友最想接”排到“最不想接”" in seen[-1] and "打过高分" in seen[-1] and "打过高分" not in seen[-2]


# ---------------- 尺子：有没有人想跟她说话、空话占多少 ----------------
def test_week_talk_counts_called_and_empty(cfg, brain):
    from aigroup.eval.weekview import talk
    gc, _ = _gc(cfg, brain)
    db, now = gc.db, time.time()
    for m in (1, 1, 0):
        db.conn.execute("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts, to_her) VALUES (?,?,?,?,?,?,?)",
                        (GROUP, FRIEND, "小王", "user", "在吗", now - 100, m))
    for d in (1, 0, 0):
        db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, mentioned, text, direct) VALUES (?,?,0,'x',?)", (now - 90, GROUP, d))

    def tr(outcome, q):
        db.conn.execute("INSERT INTO qq_trace(trace, ts, group_id, outcome, quality) VALUES (?,?,?,?,?)",
                        (f"t{time.time_ns()}", now - 80, GROUP, outcome, json.dumps(q, ensure_ascii=False)))
    tr("say", {"chosen": 1, "cands": [{"k": 0, "adds": "无"}, {"k": 1, "adds": "榜单的数字"}]})
    tr("say", {"chosen": 0, "cands": [{"k": 0, "adds": "无"}]})
    tr("say", {"chosen": 0, "cands": [{"k": 0}]})                             # 39.x 的记录没有这一项：不算进分母
    tr("skip", {"chosen": -1, "empty": True, "silence": True, "cands": [{"k": 0, "adds": "无"}]})
    db.conn.commit()
    t = talk(db, GROUP, now - 3600, now + 1)
    assert t == {"called": 2, "said": 3, "direct": 1, "judged": 2, "empty": 1, "held": 1, "empty_rate": 0.5}
    assert talk(db, GROUP, now - 9 * 86400, now - 8 * 86400)["empty_rate"] is None


def test_review_can_note_how_much_it_adds(cfg, brain):
    from aigroup.eval.weekview import quality
    from aigroup.memory import review as R
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", "这新模型到底行不行", 1)
    ids = []
    for i, said in enumerate(["看榜单是涨了一截", "确实", "还行吧"]):
        gc.db.conn.execute("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts) VALUES (?,?,?,?,?,?)",
                           (GROUP, 10001, "小满", "assistant", said, time.time() - 30 + i))
        ids.append(gc.db.conn.execute("SELECT last_insert_rowid()").fetchone()[0])
    gc.db.conn.commit()
    ap = R.Applier(gc.db, gc.memory, GROUP, gc.cfg.tz)
    ap.run({"gid": GROUP, "scores": [{"msg": ids[0], "score": 4, "adds": 2}, {"msg": ids[1], "score": 3, "adds": 0},
                                      {"msg": ids[2], "score": 3}, {"msg": ids[2], "score": 3, "adds": 7}]})
    rows = {r["msg_id"]: r for r in gc.db.conn.execute("SELECT msg_id, score, adds, rubric FROM qq_human_score").fetchall()}
    assert rows[ids[0]]["adds"] == 2 and rows[ids[1]]["adds"] == 0 and rows[ids[2]]["adds"] is None     # 不写也行；写错的那条没收
    assert rows[ids[0]]["rubric"] == R.RUBRIC == "40.0"                        # 41.0 口径和四条原则对齐，升到 40.0
    q = quality(gc.db, GROUP, time.time() - 3600, time.time() + 1)
    assert q["adds_n"] == 2 and q["adds_avg"] == 1.0 and q["adds_zero"] == 1 and q["avg"] == 3.33


def test_glossary_terms_show_up_when_talked_about(cfg, brain):
    import importlib.util
    spec = importlib.util.spec_from_file_location("glossary", str(cfg["code"] / "scripts" / "glossary.py"))
    gl = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gl)
    gc, _ = _gc(cfg, brain)
    gl.put(gc.db.conn, GROUP, "阿七", "某队的打野选手")
    gl.put(gc.db.conn, GROUP, "阿七", "某队的中单选手")                         # 再写一次 = 改意思
    gc.db.conn.commit()
    got = gc.learner.jargon_in(GROUP, "今晚阿七这把打得真好")
    assert got == [{"term": "阿七", "meaning": "某队的中单选手", "by": {}}]
    assert gc.learner.jargon_in(GROUP, "今天吃啥") == []


def test_empty_skip_never_drops_reminders_or_promises(cfg, brain):
    gc, ob = _gc(cfg, brain, cooldown_seconds=0)
    _fill_chat(gc, 30)
    gc._record(GROUP, FRIEND, "小王", "今天真的好冷啊", 1)
    _rank_judge(brain, "到点", adds_none=True)
    brain.llm.reply = J(act="say", kind="I1", to=1, len="short", say=["到点了，该交表了"], alt=[["交表"]], move="提醒")
    assert asyncio.run(gc.speak(GROUP, mentioned=False, owner_spoke=False, trigger=None, who="小王",
                                why="他让你 5 点提醒他交表，现在到点了", must=True))
    assert "该交表了" in _sent(ob)                                            # 她自己要说的事：裁判说“没带新东西”也照说


# ---------------- 演练里发现的两处 ----------------
def test_area_word_is_not_a_price():
    """“住老城那一块”的“一块”是地方，不是一块钱：以前会被当成没出处的价格，把整句一票否决。"""
    from aigroup.chat.restraint import price_mentions, unsourced_prices
    assert price_mentions("两天一夜照老城那一块住就行，这一块吃的也多，可以一块去") == []
    assert price_mentions("就一块钱，1 块也行，两块、三十块的都有") == ["一块钱", "1 块", "两块", "三十块"]
    assert unsourced_prices("住老城那一块，瘦西湖淡季 60 元", "瘦西湖 12 月淡季票价 60 元") == []
    assert unsourced_prices("住老城那一块，门票八十块", "瘦西湖 12 月淡季票价 60 元") == ["八十块"]


def test_alt_candidates_are_standalone(cfg, brain):
    """另外几种说法是“换一种说”，不是“接着说”：最后只发其中一种，写成“补一句……”“但……”的半截话单独发出去没头没尾。"""
    gc, _ = _gc(cfg, brain)
    fmt = gc._plan_format(GROUP, brain.persona, True)
    assert "能单独发出去的完整回复" in fmt and "最后只会发其中一种" in fmt and "换一个切入点" in fmt
    gc.g["cand_style"] = "classic"
    assert "能单独发出去的完整回复" not in gc._plan_format(GROUP, brain.persona, True)     # 39.x 的写法原样


def test_taste_pool_also_uses_pairs_and_weekly_audit(cfg, brain):
    """41.0 裁判的口味样本：打分之外，二选一选中的 / 没选的、每周改判里“打低了 / 打高了”的也算。"""
    import json as _json
    from aigroup.chat.trace import SCHEMA as TRACE_SCHEMA
    from aigroup.eval import audit, calib
    gc, _ = _gc(cfg, brain)
    c = gc.db.conn
    c.executescript(TRACE_SCHEMA)
    c.executescript(calib.SCHEMA)
    c.executescript(audit.SCHEMA)
    now = time.time()
    c.execute("INSERT INTO qq_human_score(trace, group_id, said, score, ts) VALUES ('s1', ?, '这把他那个闪光弹全队都瞎了', 5, ?)", (GROUP, now))
    # 二选一：选了 a（b 就是不喜欢的）；“都不好”两句都不喜欢；“差不多”不算；别的群的不算
    c.execute("INSERT INTO qq_trace(trace, ts, group_id) VALUES ('t1', ?, ?)", (now, GROUP))
    c.execute("INSERT INTO qq_trace(trace, ts, group_id) VALUES ('t2', ?, ?)", (now, GROUP + 1))
    for tr, a, b, ch in (("t1", ["他那波残局打得真稳"], ["哈哈哈确实"], 0), ("gone", ["你这个预算买二手更划算"], ["可以的"], 0),
                         ("t2", ["别的群里喜欢的一句话"], ["别的群里不喜欢的"], 0), ("t3", ["两句都不行的第一句"], ["两句都不行的第二句"], -1),
                         ("t4", ["差不多的一句话啊"], ["差不多的另一句"], 2)):
        c.execute("INSERT INTO qq_pairs(trace, a, b, sent, choice, ts) VALUES (?,?,?,?,?,?)",
                  (tr, _json.dumps(a, ensure_ascii=False), _json.dumps(b, ensure_ascii=False), 0, ch, now))
    c.execute("INSERT INTO qq_trace(trace, ts, group_id) VALUES ('t3', ?, ?)", (now, GROUP))
    c.execute("INSERT INTO qq_trace(trace, ts, group_id) VALUES ('t4', ?, ?)", (now, GROUP))
    # 每周改判：复核 3 分他说打低了 → 喜欢；复核 4 分他说打高了 → 不喜欢；复核 5 分他说差不多 → 喜欢
    for tr, said, sc, v in (("a1", "这图是把显示器调成护眼模式了吧", 3, "low"), ("a2", "嗯嗯有道理确实是这样", 4, "high"),
                            ("a3", "三块钱的面包敢卖三十", 5, "ok")):
        c.execute("INSERT INTO qq_audit(group_id, trace, said, claude, verdict, ts) VALUES (?,?,?,?,?,?)", (GROUP, tr, said, sc, v, now))
    c.commit()
    hi, lo, src = gc.taste_pool(GROUP)
    assert set(hi) == {"这把他那个闪光弹全队都瞎了", "他那波残局打得真稳", "你这个预算买二手更划算", "这图是把显示器调成护眼模式了吧", "三块钱的面包敢卖三十"}
    assert set(lo) == {"哈哈哈确实", "可以的", "两句都不行的第一句", "两句都不行的第二句", "嗯嗯有道理确实是这样"}
    assert src == {"score": [1, 0], "pairs": [2, 4], "audit": [2, 1]}
    blk = gc.taste_block(GROUP)
    assert blk.startswith("# 这个群的人以前给她打过高分的几句") and "给过低分的几句" in blk
    st = gc.taste_stats(GROUP)
    assert st["n"] == 1 and st["hi"] == 5 and st["lo"] == 5 and st["on"] and st["src"]["pairs"] == {"hi": 2, "lo": 4}
    gc.groups = {GROUP, GROUP + 1}                       # 有两个群：回放记录过期的那对不知道是哪个群的，不算
    assert "你这个预算买二手更划算" not in gc.taste_pool(GROUP)[0]

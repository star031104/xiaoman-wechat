"""38.6：内部格式不漏进群、弱信号不进安静期、额度用完时有人问大家、不支持展示的分享、群里的词由复核定、打分对轮次。"""
import json
import time
from datetime import datetime

from aigroup.chat.checks import FAILURE_MODES, PHRASE_FAMILIES
from aigroup.chat.plan import lenient_json, strip_label
from aigroup.chat.quality import HARD, check
from aigroup.chat.room import MEDIA_UNCLEAR, ROOM_PROMPT
from aigroup.memory import review as R
from aigroup.net.where import said_where

from conftest import FRIEND, FRIEND2, GROUP, SELF, _gc, noon


def _rec(gc, uid, name, text, ts, role="user"):
    cur = gc.db.conn.execute("INSERT INTO qq_group_messages(ts, group_id, user_id, name, role, content) VALUES(?,?,?,?,?,?)",
                             (ts, GROUP, uid, name, role, text))
    gc.db.conn.commit()
    return cur.lastrowid


def test_partial_json_only_takes_say():
    raw = ('{"think": "x", "act": "say", "say": ["第一句"], "alt": [["第二句"], ["第三句"]], "sticker": "大笑", '
           '"move": "接梗", "image": {"is": "一张截图", "how": "顺着说"')
    d = lenient_json(raw)
    assert d["_partial"] and d["say"] == ["第一句"]            # 以前会把 第二句 / 大笑 / 接梗 / 一张截图 全当成要发的话
    assert lenient_json('{"act": "say", "say": ["甲", "乙", "被截断的')["say"] == ["甲", "乙"]
    assert lenient_json('{"act": "skip", "say": [')["say"] == []


def test_draft_label_stripped_and_hard(cfg, brain):
    assert strip_label("最短：你人先别看") == "你人先别看"
    assert strip_label("换个说法：要不你去别处转转") == "要不你去别处转转"
    assert strip_label("人嫌拼图慢，猫：我就爱捣乱") == "人嫌拼图慢，猫：我就爱捣乱"
    for t in ("最短：你人先别看", "再一种：行吧", "贴张表情包笑一下"):
        sc, hits = check(t)
        assert sc >= HARD and "格式残留" in hits, t
    for t in ("答案：选C", "你怎么又发个表情包", "这也太离谱了"):
        assert check(t)[0] < HARD, t
    gc, _ = _gc(cfg, brain)
    p = gc.parse_plan(json.dumps({"act": "say", "say": ["你这一开机就送走一分"],
                                  "alt": [["换个说法：要不你去别处转转"], ["最短：你人先别看"]]}, ensure_ascii=False))
    assert p["cands"] == [["你这一开机就送走一分"], ["要不你去别处转转"], ["你人先别看"]]


def test_failure_modes_keep_their_numbers():
    assert len(FAILURE_MODES) == 25                            # 序号不变：回归集、critic_enforce、STYLE_IDX 都按序号引用
    assert "问的是那个人" in FAILURE_MODES[0] and "揪着同一个点" in FAILURE_MODES[5]
    assert "不懂" in FAILURE_MODES[8] and "照抄别人" not in FAILURE_MODES[13]
    assert "看图说明" in FAILURE_MODES[19] and "原样搬回去" in FAILURE_MODES[20]


def test_dont_know_family_once_a_day(cfg, brain, monkeypatch):
    rx = PHRASE_FAMILIES["不懂 / 超纲"]
    for t in ("石头哥是哪个 我有点跟不上", "nb是啥意思", "行吧这题超纲了", "小凯是谁 我记一下", "这梗又是啥 说给我听听"):
        assert rx.search(t), t
    for t in ("这课不讲这个讲啥 你当温习呗", "这总分榜看着真夸张", "这是啥汤啊", "就照实说是谁跟你讲过"):
        assert not rx.search(t), t
    gc, _ = _gc(cfg, brain)
    now = noon()                                                          # 一天从早上五点算起：五点刚过跑的时候，“一分钟前”是昨天的事
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setattr(brain, "now", lambda: datetime.fromtimestamp(now, cfg.tz))
    assert not gc._catchphrase(GROUP, "nb是啥意思 别又是拼音缩写啊")       # 问一次可以
    _rec(gc, SELF, "小满", "nb是啥意思 别又是拼音缩写啊", now - 60, role="assistant")
    assert "不懂" in gc._catchphrase(GROUP, "石头哥是哪个 我有点跟不上")       # 同一天换着说法再来就算
    assert not gc._catchphrase(GROUP, "这跟头确实离谱")


def test_weak_huh_skips_but_no_hush(cfg, brain):
    now = time.time()
    gc, _ = _gc(cfg, brain)                                    # 他自己上一句“维修吗”的后半截
    _rec(gc, FRIEND, "阿杰", "维修吗", now - 12)
    _rec(gc, SELF, "小满", "这表情是冲谁呢", now - 8, role="assistant")
    _rec(gc, FRIEND, "阿杰", "还是啥", now - 5)
    gc._st(GROUP).last_reply_ts = now - 8
    assert gc.hush_reply_guard(GROUP, [(3, FRIEND, "还是啥", {})], now) == ""
    gc2, _ = _gc(cfg, brain)                                   # 她说完以后别人先说过话：这个“？”是回那个人的
    _rec(gc2, SELF, "小满", "十二个人玩到四点，服了", now - 20, role="assistant")
    _rec(gc2, FRIEND2, "老张", "只能本人去", now - 10)
    _rec(gc2, FRIEND, "阿杰", "？", now - 3)
    gc2._st(GROUP).last_reply_ts = now - 20
    assert gc2.hush_reply_guard(GROUP, [(3, FRIEND, "？", {})], now) == ""
    gc3, _ = _gc(cfg, brain)                                   # 紧跟着她、没回别人：这一轮不接，但原因以“可能”开头（不进安静期）
    _rec(gc3, SELF, "小满", "这猫也太会了吧", now - 20, role="assistant")
    _rec(gc3, FRIEND, "阿杰", "何意味", now - 3)
    gc3._st(GROUP).last_reply_ts = now - 20
    assert gc3.hush_reply_guard(GROUP, [(2, FRIEND, "何意味", {})], now).startswith("可能")
    assert gc3.hush_reply_guard(GROUP, [(3, FRIEND, "你闭嘴", {})], now).startswith("在嫌你")      # 明说的照旧
    gc4, _ = _gc(cfg, brain)                                   # 回复别人的不算
    _rec(gc4, SELF, "小满", "校验码那半是老新闻", now - 20, role="assistant")
    _rec(gc4, FRIEND, "阿杰", "[回复别人的「好像是校验码」] ？", now - 3)
    gc4._st(GROUP).last_reply_ts = now - 20
    assert gc4.hush_reply_guard(GROUP, [(2, FRIEND, "[回复别人的「好像是校验码」] ？", {})], now) == ""


def test_huh_signal_only_counts_at_her(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    _rec(gc, SELF, "小满", "去搞吧，很快的", now - 40, role="assistant")
    _rec(gc, FRIEND2, "老张", "只能本人去", now - 10)
    gc._st(GROUP).last_reply_ts = now - 40
    assert not gc.huh_signal(GROUP, FRIEND, "？", now)
    assert not gc.huh_signal(GROUP, FRIEND, "？", now)
    assert not gc.hushed(GROUP)
    gc2, _ = _gc(cfg, brain)
    _rec(gc2, SELF, "小满", "去搞吧，很快的", now - 40, role="assistant")
    gc2._st(GROUP).last_reply_ts = now - 40
    assert not gc2.huh_signal(GROUP, FRIEND, "？", now, raw="[回复别人的「要用护照吧」] ？")
    assert not gc2.huh_signal(GROUP, FRIEND, "？", now)        # 紧跟着她的：记一次
    assert gc2.huh_signal(GROUP, FRIEND, "？？", now) and gc2.hushed(GROUP)


def test_ask_free_once_per_window(cfg, brain):
    gc, _ = _gc(cfg, brain, budget_ask_free=1, unprompted_window_hours=4)
    now = time.time()
    assert gc.ask_free_ok(GROUP, now) and not gc.ask_free_ok(GROUP, now + 60)
    assert gc.ask_free_ok(GROUP, now + 4 * 3600 + 1)
    gc2, _ = _gc(cfg, brain, budget_ask_free=0)
    assert not gc2.ask_free_ok(GROUP, now)


def test_room_prompt_and_unsupported_share(cfg, brain):
    p = ROOM_PROMPT.format(ctx="x", now="12:00:00", name="小满")
    assert "ask_all" in p and "别这么说" in p and "7. mood" in p
    share = "[分享：当前微信版本不支持展示该内容，请升级至最新版本。]"
    assert MEDIA_UNCLEAR.search(share)
    gc, _ = _gc(cfg, brain, media_first_comment=True, social_read="on")
    now = time.time()
    assert gc.media_gate(GROUP, [(1, FRIEND, share, {})], now)
    assert gc.media_gate(GROUP, [(1, FRIEND, share, {}), (2, FRIEND, "笑飞了", {})], now)
    d = {"to_whom": "大家", "pair": "", "venting": "", "about_her": "none", "open_ask": "", "ask_all": "你们觉得哪个颜色好看"}
    skip, note = gc.room_verdict(GROUP, d, mentioned=False, guess="", now=now)
    assert not skip and "在问大家" in note


def test_said_where_subject_is_him():
    assert said_where("到成都了") == ("成都", "")
    assert said_where("我在珠海出差") == ("珠海", "出差")
    assert said_where("来深圳了", "巡回赛") is None            # 12-11：来的是巡回赛
    assert said_where("我朋友来深圳了") is None
    assert said_where("到成都了", "哈哈") == ("成都", "")
    assert said_where("回佛山了", "终于")


def test_review_jargon_set_drop_undo(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", "阿虾是真不行啊")
    gc._record(GROUP, FRIEND, "小王", "旺财或者小灵呗")
    gc.db.conn.execute("INSERT INTO qq_jargon(group_id, term, count, meaning, is_jargon, status, created, updated) "
                       "VALUES (?,?,?,?,?,?,?,?)", (GROUP, "旺财", 3, "吃瓜群众", 2, "new", 0, 0))
    gc.db.conn.commit()
    ap = R.Applier(gc.db, gc.memory, GROUP, gc.cfg.tz)
    res = ap.run({"gid": GROUP, "jargon": [{"term": "阿虾", "meaning": "群里聊的比赛里的一个选手"},
                                           {"term": "没人说过的词", "meaning": "随便写的"},
                                           {"term": "旺财", "drop": True}]})
    assert res["ok"] == 2 and res["bad"] == 1 and "没说过" in res["rejected"][0]["why"]
    rows = {r["term"]: dict(r) for r in gc.db.conn.execute("SELECT * FROM qq_jargon WHERE group_id=?", (GROUP,))}
    assert rows["阿虾"]["src"] == "review" and rows["阿虾"]["status"] == "ok" and rows["阿虾"]["meaning"].startswith("群里")
    assert rows["旺财"]["meaning"] == "" and rows["旺财"]["src"] == "review-none"
    d = R.export(gc.db, GROUP, gc.cfg.tz, from_id=1)
    assert [j["term"] for j in d["jargon"]] == ["阿虾"] and "群里的词" in R.render_text(d)
    assert R.undo(gc.db, res["run"]) == 2
    rows = {r["term"]: dict(r) for r in gc.db.conn.execute("SELECT * FROM qq_jargon WHERE group_id=?", (GROUP,))}
    assert "阿虾" not in rows and rows["旺财"]["meaning"] == "吃瓜群众"


def test_her_turns_match_trace_written_after_sticker(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    m1 = _rec(gc, SELF, "小满", "这菜名谁顶得住", now - 20, role="assistant")
    m2 = _rec(gc, SELF, "小满", "[表情包:震惊无语发呆]", now - 13.9, role="assistant")
    gc.db.conn.execute("INSERT INTO qq_trace(trace, ts, group_id, sent, outcome) VALUES (?,?,?,?,?)",
                       ("t-1", now - 13.8, GROUP, json.dumps(["这菜名谁顶得住", "[表情包:无语]"], ensure_ascii=False), "say"))
    gc.db.conn.commit()
    rows = gc.db.conn.execute("SELECT * FROM qq_group_messages WHERE id IN (?,?) ORDER BY id", (m1, m2)).fetchall()
    turns = {t["msg"]: t["trace"] for t in R.her_turns(gc.db, GROUP, rows)}
    assert turns[m1] == "t-1" and turns[m2] == ""


def test_jargon_ascii_term_whole_word(cfg, brain):
    gc, _ = _gc(cfg, brain)
    learner = next(v for v in vars(gc).values() if type(v).__name__ == "Learner")
    for term, mean in (("ag", "一支战队"), ("阿虾", "一个选手")):
        gc.db.conn.execute("INSERT INTO qq_jargon(group_id, term, count, meaning, is_jargon, status, src, created, updated) "
                           "VALUES (?,?,?,?,?,?,?,?,?)", (GROUP, term, 5, mean, 1, "ok", "review", 0, 0))
    gc.db.conn.commit()
    got = lambda t: [j["term"] for j in learner.jargon_in(GROUP, t)]          # noqa: E731
    assert got("今晚 AG 打谁") == ["ag"] and got("ag赢了") == ["ag"]
    assert got("https://example.pages.dev/books 看看这个 package") == []      # 别的单词、链接里的不算
    assert got("阿虾今天状态行不行") == ["阿虾"]

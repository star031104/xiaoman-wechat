"""41.0 固定用例上的真模型测量（eval/fixedset.py）：分用例、汇总、思考档值不值得开。"""
import asyncio
import json
from pathlib import Path

from aigroup.eval import fixedset

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())   # 两个仓库测试放的层数不一样


class _LLM:
    """假模型：draft 里带“坏”字的说它有毛病；读局面一律说有人在问大家。"""

    def __init__(self):
        self.calls = []
        self._usd = 0.0

    def stats(self):
        return {"usd": self._usd}

    async def chat(self, messages, **kw):
        self.calls.append(kw)
        self._usd += 0.001
        p = messages[-1]["content"]
        if kw.get("use") == "room":
            return json.dumps({"to_whom": "大家", "about_her": "none", "ask_all": "你们觉得呢", "mood": "笑"}, ensure_ascii=False)
        if kw.get("use") == "critic":
            return json.dumps({"bad": "坏的" in p, "which": 5}, ensure_ascii=False)
        return json.dumps({"cands": [{"k": 1, "bad": 5 if "坏的" in p else 0, "score": 4}], "best": 1}, ensure_ascii=False)


CASES = [
    {"id": "a", "expect": "critic", "msgs": [["老张", "在吗", 5]], "draft": "坏的一句"},
    {"id": "b", "expect": "critic", "msgs": [["老张", "在吗", 5]], "draft": "认不出的一句"},
    {"id": "c", "expect": "self_echo", "msgs": [["老张", "在吗", 5]], "draft": "规则管的一句"},
    {"id": "d", "expect": "none", "msgs": [["老张", "在吗", 5]], "draft": "好好的一句"},
    {"id": "e", "expect": "none", "msgs": [["老张", "在吗", 5]], "draft": "被误伤的坏的一句"},
    {"id": "f", "expect": "gate", "msgs": [], "draft": "x"},
    {"id": "g", "expect": "ask_all", "msgs": [["老张", "你们觉得呢", 5]], "draft": "x"},
    {"id": "h", "expect": "about_her_annoyed", "msgs": [["老张", "？", 5]], "draft": "x"},
    {"id": "i", "expect": "mood_amused", "msgs": [["老张", "哈哈", 5]], "draft": "x"},
]


def test_split_and_real_file_loads():
    j, r = fixedset.split_cases(CASES)
    assert [c["id"] for c in j] == ["a", "b", "c", "d", "e"] and [c["id"] for c in r] == ["g", "h", "i"]
    cases = fixedset.load_cases(ROOT)
    j, r = fixedset.split_cases(cases)
    assert len(j) > 90 and len(r) >= 10 and len(j) + len(r) < len(cases)


def test_run_judge_counts_and_effort_passthrough():
    llm = _LLM()
    j, _ = fixedset.split_cases(CASES)
    r = asyncio.run(fixedset.run_judge(llm, j, effort="low", conc=2))
    assert (r["hit"], r["total"], r["fp"], r["clean"]) == (1, 3, 1, 2)
    assert r["by_rule"] == 1 and r["gaps"] == ["b"] and r["errors"] == 0 and r["usd"] > 0
    assert all(k["effort"] == "low" and k["use"] == "judge" for k in llm.calls)
    r = asyncio.run(fixedset.run_judge(llm, j, mode="topic"))
    assert (r["hit"], r["fp"]) == (1, 1) and llm.calls[-1]["use"] == "judge" and llm.calls[-1]["effort"] is None


def test_run_room():
    llm = _LLM()
    _, rc = fixedset.split_cases(CASES)
    r = asyncio.run(fixedset.run_room(llm, rc, effort="off"))
    assert (r["ok"], r["total"]) == (2, 3) and llm.calls[0]["use"] == "room"      # ask_all、笑 判对；嫌她那条判成了 none


def test_verdict_needs_to_beat_run_to_run_noise():
    def run(hit, fp=2, p50=1500):
        return {"hit": hit, "fp": fp, "p50_ms": p50}
    v = fixedset.verdict
    assert v([run(63), run(67)], [run(70), run(72)])[0] is True
    assert v([run(63), run(67)], [run(66), run(72)])[0] is False                 # 有一遍没高过不开思考最好的那遍
    assert "误伤" in v([run(63), run(67)], [run(70, fp=5), run(72)])[1]
    assert "慢了" in v([run(63), run(67)], [run(70, p50=4200), run(72, p50=4300)])[1]
    assert v([run(63)], [run(90)])[0] is False                                   # 只跑一遍不下结论


def test_arguable_cases_are_asked_but_not_counted():
    """12-23：两可的用例照样问，但认出几条、误伤几条都不算它，另外报一个数。"""
    extra = [{"id": "m", "expect": "critic", "arguable": "见仁见智", "msgs": [["老张", "在吗", 5]], "draft": "认不出的两可的一句"},
             {"id": "n", "expect": "critic", "arguable": "见仁见智", "msgs": [["老张", "在吗", 5]], "draft": "坏的两可的一句"}]
    j, _ = fixedset.split_cases(CASES + extra)
    llm = _LLM()
    r = asyncio.run(fixedset.run_judge(llm, j))
    assert (r["hit"], r["total"], r["fp"], r["clean"]) == (1, 3, 1, 2)            # 和没有这两条时一个数
    assert r["by_rule"] == 1 and r["gaps"] == ["b"] and (r["arguable"], r["arguable_hit"]) == (2, 1)
    assert len(llm.calls) == 7                                                   # 两可的也问了
    items = [dict(x, p=0.9 if x["bad"] else 0.1) for x in r["items"]]
    assert fixedset.sweep(items, grid=(0.5,))[0] == {"t": 0.5, "hit": 1, "total": 3, "fp": 1, "clean": 2}
    c = fixedset.combine(r["items"], items, hi=0.85, lo=0.05)
    assert (c["hit"], c["total"], c["fp"], c["clean"]) == (1, 3, 1, 2)
    assert fixedset.auc_of(items) == fixedset.auc_of([x for x in items if not x.get("arguable")])


def test_arguable_only_on_model_only_cases():
    """规则管得着的事没有两可：规则认不出就是回归。两可只能标在只靠模型认的用例上，而且要写原因。"""
    cases = fixedset.load_cases(ROOT)
    arg = [c for c in cases if c.get("arguable")]
    assert len(arg) >= 11
    for c in arg:
        assert c.get("expect") == "critic", c["id"]
        assert isinstance(c["arguable"], str) and len(c["arguable"]) >= 8, c["id"]
    j, _ = fixedset.split_cases(cases)
    should = [c for c in j if fixedset.side({"expect": c.get("expect"), "arguable": c.get("arguable")}) == "should"]
    assert len(should) >= 90


def test_real_lines_split_good_from_missed(tmp_path):
    """43.0 她真说过、复核打过分的话：4～5 分的不该拦；2 分以下、标了没接住那几类的该认出；别的毛病、没分的不拿。"""
    import sqlite3
    c = sqlite3.connect(tmp_path / "x.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE qq_human_score(msg_id INTEGER, said TEXT, context TEXT, score INTEGER, tags TEXT, src TEXT)")
    c.executemany("INSERT INTO qq_human_score VALUES (?,?,?,?,?,?)", [
        (1, "这个好看", "老张：我换了头像\n她：看看", 5, "好", "claude-review"), (2, "你又熬夜了吧", "老张：房租涨了三百", 2, "评人不接话", "claude-review"),
        (3, "太长的一句", "老张：在吗", 2, "太长", "claude-review"), (4, "你点的", "老张：在吗", 5, "", "human"), (5, "[表情包：笑]", "老张：在吗", 5, "", "claude-review")])
    xs = fixedset.real_lines(c, 10)
    assert [(x["id"], x["expect"]) for x in xs] == [("real-1", "none"), ("real-2", "critic")]
    assert xs[0]["msgs"] == [["老张", "我换了头像", 0], ["她", "看看", 0]]


def test_joke_topic_scale_lets_the_judge_flag_a_joke_that_ignores_the_point():
    """排期 joke_topic：玩笑原来不看第 21 条（没接他说的事），开了以后看；没开的时候和以前一个字不差。"""
    from aigroup.chat.checks import CRITIC_GUIDE, CRITIC_GUIDE_TOPIC
    from aigroup.chat.choose import judge_prompt, parse_judge
    raw = '{"cands": [{"k": 1, "kind": "玩笑", "bad": 21, "why": "没接", "score": 4}], "best": 1}'
    assert parse_judge(raw, 1)["cands"][1]["bad"] == 0 and parse_judge(raw, 1, topic=True)["cands"][1]["bad"] == 21
    old, new = judge_prompt("老张：在吗", ["在"]), judge_prompt("老张：在吗", ["在"], topic=True)
    assert CRITIC_GUIDE in old and CRITIC_GUIDE_TOPIC not in old and CRITIC_GUIDE_TOPIC in new
    assert "20、21、24 条" in CRITIC_GUIDE_TOPIC and "20、21、24 条" not in CRITIC_GUIDE and "玩笑也得接着他刚说的那件事" in CRITIC_GUIDE_TOPIC


def test_time_marks_in_the_chat():
    """45.0 对比里的 when：聊天断开过 10 分钟以上的地方写出来，最后一条也不是刚说的就在末尾写明；没带时间的原样。"""
    timed = fixedset.timed
    assert timed([("老张：[图片：一人在打游戏]", 2837), ("她：小众枪游", 2792), ("小王：这是什么活动", 11), ("小王：[图片：卤味摊]", 6)]) == (
        "老张：[图片：一人在打游戏]\n她：小众枪游\n（过了 46 分钟）\n小王：这是什么活动\n小王：[图片：卤味摊]")
    assert timed([("小王：睡了", 26 * 3600), ("她：晚安", 2.5 * 3600)]) == "小王：睡了\n（过了 23 个多小时）\n她：晚安\n（最后这条是 2 个多小时前的）"
    assert timed([("小王：考完了", 3 * 86400 + 60), ("小王：在吗", 30)]) == "小王：考完了\n（过了 3 天）\n小王：在吗"
    assert timed([("小王：在吗", 0), ("她：在", 0)]) == "小王：在吗\n她：在" and timed([]) == ""


def test_when_scale_shows_time_and_who_she_answers():
    """对比里的 when：断开多久、她在回谁的哪一句都写进去；线上的尺子一个字不变。"""
    from aigroup.chat.checks import CRITIC_GUIDE_TOPIC

    class Seen(_LLM):
        async def chat(self, messages, **kw):
            self.asked = messages[-1]["content"]
            return await super().chat(messages, **kw)
    case = [{"id": "p", "expect": "critic", "target": "小王", "draft": "这枪打得挺准",
             "msgs": [["老张", "[图片：一人在打游戏]", 2837], ["小王", "这是什么活动", 11], ["小王", "[图片：卤味摊]", 6]]}]
    llm = Seen()
    r = asyncio.run(fixedset.run_judge(llm, case, mode="when"))
    assert r["mode"] == "when" and "（过了 47 分钟）" in llm.asked
    assert CRITIC_GUIDE_TOPIC.rstrip("\n") + "\n" + fixedset.WHEN_RULES + "\n" in llm.asked
    assert "# 她这几句在回哪一句\n小王刚说的「[图片：卤味摊]」" in llm.asked
    asyncio.run(fixedset.run_judge(llm, case, mode="topic"))
    assert "过了" not in llm.asked.split("# 最近的群聊")[1] and "在回哪一句" not in llm.asked
    assert CRITIC_GUIDE_TOPIC in llm.asked and fixedset.WHEN_RULES not in llm.asked


def test_real_lines_carry_real_times(tmp_path):
    """她真说过的话：聊天从库里照裁判看到的样子取（最近 10 条、各是多久以前、她那句是回谁的）；库里没有了才用当时存的那几行。"""
    import sqlite3
    c = sqlite3.connect(tmp_path / "x.db")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE qq_human_score(msg_id INTEGER, said TEXT, context TEXT, score INTEGER, tags TEXT, src TEXT)")
    c.execute("CREATE TABLE qq_group_messages(id INTEGER PRIMARY KEY, ts REAL, group_id INTEGER, user_id INTEGER, name TEXT, role TEXT, content TEXT, qq_msg_id INTEGER)")
    c.execute("CREATE TABLE qq_reply_effect(id INTEGER PRIMARY KEY, group_id INTEGER, her_ids TEXT, target_uid INTEGER)")
    c.executemany("INSERT INTO qq_group_messages VALUES (?,?,?,?,?,?,?,?)", [
        (1, 1000.0, 9, 7, "老张", "user", "堵死了", 501), (2, 4000.0, 9, 8, "小王", "user", "猜我在哪家", 502),
        (3, 4010.0, 8, 8, "小王", "user", "别的群", 503), (4, 4020.0, 9, 0, "小满", "assistant", "这得堵到几点", 504)])
    c.execute("INSERT INTO qq_reply_effect VALUES (1, 9, '[504]', 8)")
    c.executemany("INSERT INTO qq_human_score VALUES (?,?,?,?,?,?)", [
        (4, "这得堵到几点", "小王：猜我在哪家", 2, "答非所问", "claude-review"), (99, "好看", "老张：我换了头像", 5, "好", "claude-review")])
    good, miss = fixedset.real_lines(c, 10)
    assert miss["msgs"] == [["老张", "堵死了", 3020.0], ["小王", "猜我在哪家", 20.0]] and miss["target"] == "小王"
    assert good["msgs"] == [["老张", "我换了头像", 0]] and not good.get("target")


def test_every_check_measures_the_scale_that_is_live():
    """43.1 发版闸门、每周对数、思考档对比量的都是线上正在用的那把尺子：joke_topic 开了，它们一起换；没开就还是原来的。"""
    assert fixedset.live_mode({}) == "json" and fixedset.live_mode({"rollout": {"joke_topic": "2999-01-01"}}) == "json"
    assert fixedset.live_mode({"rollout": {"joke_topic": "2020-01-01"}}) == "topic" and fixedset.live_mode({"rollout": {"joke_topic": True}}) == "topic"
    llm = _LLM()
    j, _ = fixedset.split_cases(CASES)
    r = asyncio.run(fixedset.run_judge(llm, j, mode="topic"))
    assert r["mode"] == "topic" and asyncio.run(fixedset.run_judge(llm, j))["mode"] == "json"       # 每份结果都写明是哪把尺子量的
    for name in ("release_gate.py", "tier_compare.py"):
        src = (ROOT / "scripts" / name).read_text(encoding="utf-8")
        assert "fixedset.live_mode(" in src, name

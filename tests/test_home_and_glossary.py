"""40.1：Reddit 拿掉；小屋跟上 40.0（此刻在干嘛对得上、调研报告、开关分组、黑话加词和候选、今天刷到的、每一轮明细）。"""
import asyncio
import json
import time

from conftest import FRIEND, GROUP, _gc


def _fill(gc, n=12):
    for i in range(n):
        gc._record(GROUP, FRIEND, "小王", f"今天第 {i} 句闲聊", 1000 + i)


# ---------------- 此刻在干嘛 ----------------
def test_now_line_only_current_activity(cfg, brain):
    """瘦身以后整份安排不进提示词；小屋首页却写着她“正在：……”。只把这会儿那一行给她，被问到才说。"""
    gc, _ = _gc(cfg, brain)
    _fill(gc)
    now = brain.now()
    h = now.hour
    plan = f"{(h - 1) % 24:02d}:00-{h:02d}:00 刷了会儿短视频\n{h:02d}:00-{(h + 1) % 24:02d}:00 研究外卖满减\n{(h + 1) % 24:02d}:00-{(h + 2) % 24:02d}:00 追剧"
    gc.db.set(f"life_{now:%Y-%m-%d}", plan)
    msgs = asyncio.run(gc.build_messages(GROUP, False, False, "小王"))
    sysm, user = msgs[0]["content"], msgs[1]["content"]
    assert "你今天自己的安排" not in sysm and "追剧" not in sysm + user             # 整份安排照旧不给
    assert "这会儿在：研究外卖满减" in user and "被问到“在干嘛”才照这个说" in user and f"{h:02d}:00" not in user.split("这会儿在：")[1][:20]
    gc.g["now_line"] = False
    assert "这会儿在：" not in asyncio.run(gc.build_messages(GROUP, False, False, "小王"))[1]["content"]
    gc.g.update(now_line=True, prompt_slim=False)                                  # 39.x 的拼法：整份安排都在，不用再加这一行
    msgs = asyncio.run(gc.build_messages(GROUP, False, False, "小王"))
    assert "你今天自己的安排" in msgs[0]["content"] and "这会儿在：" not in msgs[1]["content"]


def test_now_line_absent_without_plan(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _fill(gc)
    assert "这会儿在：" not in asyncio.run(gc.build_messages(GROUP, False, False, "小王"))[1]["content"]


# ---------------- 调研报告存档和小屋接口 ----------------
def _session(title="某模型口碑", ts=None):
    return {"ts": ts or time.time(), "goal": "某模型新版的社区评价", "question": "大家怎么评价这个新模型", "asker": "小王",
            "seconds": 131.0, "pages": 9, "searches": 31, "n_findings": 17, "dropped": 1, "dropped_points": 0, "image": True,
            "subs": [{"q": "榜单成绩", "rounds": 5, "seconds": 80.0, "opened": 4, "forced": False, "full": True, "findings": 6, "error": ""}],
            "report": {"title": title, "verdict": "便宜，写代码进步大，长上下文还是会忘", "summary": ["榜单从 71.2 涨到 83.3"],
                       "sections": [{"h": "榜单", "points": [{"text": "从 71.2 涨到 83.3", "cite": [1]}]}],
                       "disagree": ["降没降智两边各说各的"], "unknowns": ["长上下文没找到实测"],
                       "sources": [{"n": 1, "site": "a.example", "title": "Benchmarks", "date": "2026-12-15", "url": "https://a.example/p", "opened": True},
                                   {"n": 2, "site": "V2EX", "title": "用了三天", "date": "2026-12-16", "url": "https://www.v2ex.com/t/1", "opened": False}]}}


def test_deep_reports_are_archived(cfg, brain):
    """kv 里那份只留两天、5 份（给追问用）；存档表另存，小屋里能翻、能点开来源。"""
    gc, _ = _gc(cfg, brain, agent=True)
    for i in range(7):
        gc._deep_save(GROUP, _session(f"第{i}份", ts=time.time() - (7 - i) * 3600))
    assert len(gc.db.get(f"deep_sessions_{GROUP}")) == 5                              # 追问用的还是 5 份
    items = gc.deep_reports(GROUP)
    assert len(items) == 7 and items[0]["title"] == "第6份" and items[0]["n_sources"] == 2 and items[0]["dropped"] == 1
    assert items[0]["searches"] == 31 and items[0]["image"] is True and "report" not in items[0]
    one = gc.deep_report(items[0]["id"], GROUP)
    assert one["report"]["sources"][0]["url"] == "https://a.example/p" and one["subs"][0]["opened"] == 4 and one["gid"] == GROUP
    assert gc.deep_report(items[0]["id"], GROUP + 1) is None and gc.deep_report(99999) is None      # 别的群的看不到
    gc.g["deep_keep_days"] = 1
    gc._deep_save(GROUP, _session("很久以前的", ts=time.time() - 3 * 86400))            # 过了存档天数的顺手清掉
    assert all(x["title"] != "很久以前的" for x in gc.deep_reports(GROUP)) and len(gc.deep_reports(GROUP)) == 7


def test_home_deep_reports_api(cfg, brain, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from aigroup.web.server import GroupHome
    gc, ob = _gc(cfg, brain, agent=True)
    gc._deep_save(GROUP, _session())
    gc.db.set(gc._deep_day_key(GROUP), 2)
    gc._deep_state()[GROUP] = {"ts": time.time() - 60, "goal": "另一件事", "asker": "老张", "task": object()}
    seen = {}

    def fake_render(rep, meta="", by="", font_file=""):
        seen.update(meta=meta, title=rep.get("title"))
        return b"\x89PNG\r\n\x1a\n" + b"0" * 32
    monkeypatch.setattr("aigroup.agent.report_image.render_report", fake_render)

    async def go():
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            d = await (await c.get(f"/api/deep?gid={GROUP}")).json()
            assert d["enabled"] and d["today"] == 2 and d["per_day"] == 3 and d["running"]["goal"] == "另一件事" and "task" not in d["running"]
            assert len(d["items"]) == 1 and d["items"][0]["verdict"].startswith("便宜")
            rid = d["items"][0]["id"]
            one = await (await c.get(f"/api/deep/report?gid={GROUP}&id={rid}")).json()
            assert one["report"]["sections"][0]["points"][0]["cite"] == [1] and one["report"]["sources"][1]["opened"] is False
            assert one["report"]["unknowns"] == ["长上下文没找到实测"] and one["asker"] == "小王"
            r = await c.get(f"/api/deep/image?gid={GROUP}&id={rid}")
            assert r.status == 200 and r.content_type == "image/png" and (await r.read()).startswith(b"\x89PNG")
            assert seen["title"] == "某模型口碑" and "查了 2 分钟" in seen["meta"] and "打开了 9 个网页" in seen["meta"]
            assert (await c.get(f"/api/deep/report?gid={GROUP}&id=424242")).status == 404
            monkeypatch.setattr("aigroup.agent.report_image.render_report", lambda *a, **k: None)      # 没有中文字体
            assert (await c.get(f"/api/deep/image?gid={GROUP}&id={rid}")).status == 404
    asyncio.run(go())


# ---------------- 今天刷到的 ----------------
def test_headlines_rows_match_prompt_block(cfg, brain):
    """小屋里“今天刷到的”和放进提示词的是同一份：今天 / 昨天的，一个话题最多两条。"""
    gc, _ = _gc(cfg, brain, feed=True, headlines=True)
    gc._feed_init()
    today = f"{brain.now():%Y-%m-%d}"
    old = time.strftime("%Y-%m-%d", time.localtime(time.time() - 5 * 86400))
    rows = [("电竞", "某队三比一拿下决赛", "https://a.example/1", today), ("电竞", "转会期第一笔大交易", "https://a.example/2", today),
            ("电竞", "第三条同话题的", "https://a.example/3", today), ("AI", "新模型发布", "https://www.zhihu.com/question/4", today),
            ("AI", "五天前的旧闻", "https://b.example/5", old)]
    for topic, title, url, date in rows:
        cur = gc.db.conn.execute("INSERT INTO qq_feed(group_id, topic, title, url, date, snippet, vec, ts) VALUES (?,?,?,?,?,?,?,?)",
                                 (GROUP, topic, title, url, date, "", None, time.time()))
        gc.db.conn.execute("UPDATE qq_feed SET event_id=? WHERE id=?", (cur.lastrowid, cur.lastrowid))
    gc.db.conn.commit()
    got = gc.headlines_rows(GROUP)
    assert len([r for r in got if r["topic"] == "电竞"]) == 2 and all(r["when"] == "今天" for r in got)
    assert "五天前的旧闻" not in [r["title"] for r in got] and any(r["site"] == "知乎" and r["url"].startswith("https://www.zhihu.com") for r in got)
    block = gc.headlines_block(GROUP)
    assert block.startswith("# 你今天刷到的") and all(r["title"] in block for r in got) and "http" not in block      # 提示词里不放网址
    gc.g["headlines"] = False
    assert gc.headlines_rows(GROUP) == [] and gc.headlines_block(GROUP) == ""


# ---------------- 词表：手动加、按话题生成候选 ----------------
def test_put_term_and_names_are_refused(cfg, brain):
    gc, _ = _gc(cfg, brain)
    L = gc.learner
    assert L.put_term(GROUP, "小春", "某队的决斗位选手") == ""
    r = gc.db.conn.execute("SELECT meaning, status, is_jargon, src FROM qq_jargon WHERE group_id=? AND term='小春'", (GROUP,)).fetchone()
    assert r["status"] == "ok" and r["is_jargon"] == 1 and r["src"] == "manual"
    assert L.put_term(GROUP, "小春", "某队的决斗位，去年转会来的", src="glossary") == ""            # 再加一次 = 改意思
    assert gc.db.conn.execute("SELECT COUNT(*) n, MAX(meaning) m FROM qq_jargon WHERE term='小春'").fetchone()["m"].endswith("转会来的")
    assert "1～16" in L.put_term(GROUP, "", "x") and "1～16" in L.put_term(GROUP, "词", "短")
    L.blocked = {"小王", "王总"}
    assert "名字" in L.put_term(GROUP, "小王", "群里的一个人")                                     # 群友的名字不当行话
    gc._record(GROUP, FRIEND, "小王", "小春今天打得真好", 1)
    assert any(x["term"] == "小春" for x in L.jargon_in(GROUP, "小春今天打得真好"))                 # 聊到时她看得懂


def test_glossary_build_then_pick(cfg, brain, monkeypatch):
    """按话题生成的候选不自动生效：存着等人点“用 / 不要”；一天最多两次；同一时间一个。"""
    gc, _ = _gc(cfg, brain, agent=True)
    monkeypatch.setattr(type(gc), "deep_on", lambda self, gid: True)
    asked = []

    async def fake(self, gid, topic):
        asked.append(topic)
        await asyncio.sleep(0)
        return [{"term": "小春", "meaning": "某队的决斗位"}, {"term": "虾哥", "meaning": "某队的指挥"}]
    monkeypatch.setattr(type(gc), "glossary_candidates", fake)

    async def go():
        assert "4～60" in gc.glossary_build(GROUP, "瓦")
        assert gc.glossary_build(GROUP, "某个游戏职业圈的外号和简称") == ""
        st = gc.glossary_state(GROUP)
        assert st["running"]["topic"].startswith("某个游戏") and st["left"] == 1 and gc.deep_running(GROUP)["goal"].startswith("整理词表")
        assert "还在查" in gc.glossary_build(GROUP, "另一个话题的外号")
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
        st = gc.glossary_state(GROUP)
        assert st["running"] is None and gc.deep_running(GROUP) is None and [c["term"] for c in st["cands"]] == ["小春", "虾哥"]
        assert gc.db.conn.execute("SELECT COUNT(*) n FROM qq_jargon WHERE group_id=?", (GROUP,)).fetchone()["n"] == 0      # 一条都没自动生效
        assert gc.glossary_pick(GROUP, "小春", True, "某队的决斗位，打法很凶") == ""
        assert gc.glossary_pick(GROUP, "虾哥", False) == "" and "没有这个词" in gc.glossary_pick(GROUP, "虾哥", True)
        r = gc.db.conn.execute("SELECT term, meaning, src FROM qq_jargon WHERE group_id=?", (GROUP,)).fetchall()
        assert [(x["term"], x["src"]) for x in r] == [("小春", "glossary")] and r[0]["meaning"].endswith("打法很凶")
        assert gc.glossary_state(GROUP)["cands"] == []
        assert gc.glossary_build(GROUP, "第二个话题的外号和简称") == ""
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
        assert "每天最多" in gc.glossary_build(GROUP, "第三个话题的外号和简称") and len(asked) == 2
    asyncio.run(go())


def test_home_glossary_and_add_term_api(cfg, brain, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    from aigroup.web.server import GroupHome
    gc, ob = _gc(cfg, brain, agent=True)
    monkeypatch.setattr(type(gc), "deep_on", lambda self, gid: True)

    async def fake(self, gid, topic):
        return [{"term": "小春", "meaning": "某队的决斗位"}]
    monkeypatch.setattr(type(gc), "glossary_candidates", fake)

    async def go():
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            r = await (await c.post("/api/learned/add", json={"gid": GROUP, "term": "打瓦", "meaning": "打无畏契约"})).json()
            assert r["ok"] and "记下了" in r["message"]
            r = await (await c.post("/api/learned/add", json={"gid": GROUP, "term": "", "meaning": "x"})).json()
            assert not r["ok"] and "1～16" in r["error"]
            jg = (await (await c.get(f"/api/learned?gid={GROUP}")).json())["jargon"]
            assert any(x["term"] == "打瓦" and x["status"] == "ok" for x in jg)
            r = await (await c.post("/api/glossary/build", json={"gid": GROUP, "topic": "某个游戏职业圈的外号和简称"})).json()
            assert r["ok"] and "不会自动生效" in r["message"]
            await asyncio.gather(*list(gc._bg), return_exceptions=True)
            st = await (await c.get(f"/api/glossary?gid={GROUP}")).json()
            assert st["cands"] == [{"term": "小春", "meaning": "某队的决斗位"}] and st["left"] == 1 and st["running"] is None
            r = await (await c.post("/api/glossary/pick", json={"gid": GROUP, "term": "小春", "ok": True})).json()
            assert r["ok"] and (await (await c.get(f"/api/glossary?gid={GROUP}")).json())["cands"] == []
    asyncio.run(go())


# ---------------- 每一轮怎么挑的 ----------------
def test_home_turns_view(cfg, brain):
    from aiohttp.test_utils import TestClient, TestServer

    from aigroup.web.server import GroupHome
    gc, ob = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", "这新模型怎么样", 1)
    long_ = "榜单从 71.2 涨到 83.3，写代码这块明显变好，" + "细节" * 60
    quality = json.dumps({"chosen": 1, "skip": False, "silence": False, "answer": True, "cands": [
        {"k": 0, "text": "确实", "rule": 0.0, "judge": 2.2, "len": 0.0, "total": 2.2, "hard": [], "hits": ["挑选：没带新东西"], "adds": "无", "pos": 1, "score": 4.0},
        {"k": 1, "text": long_[:80], "rule": 0.0, "judge": 0.0, "len": 0.0, "total": 0.0, "hard": [], "hits": [], "adds": "两个数字", "pos": 0, "score": 4.0},
        {"k": 2, "text": "我上周刚用过", "rule": None, "judge": None, "len": None, "total": None, "hard": ["编了自己的经历"], "hits": []}]}, ensure_ascii=False)
    gc.tracer.add(trace="t1", gid=GROUP, gate_id=None, mentioned=True, why="", messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                  raw=json.dumps({"think": "他认真问的，得给数字", "say": ["确实"]}, ensure_ascii=False),
                  plan={"act": "say", "say": ["确实"], "cands": [["确实"], [long_, "细的在图里"], ["我上周刚用过"]]},
                  sent=[long_, "细的在图里"], quality=quality, outcome="say", timing={"total": 0.1})
    gc.tracer.add(trace="t2", gid=GROUP, gate_id=None, mentioned=False, why="", messages=[], raw="", plan={"act": "say", "say": ["嗯嗯"], "cands": [["嗯嗯"]]},
                  sent=[], quality=json.dumps({"chosen": -1, "skip": True, "empty": True, "cands": [
                      {"k": 0, "text": "嗯嗯", "rule": 0.0, "judge": 0.8, "len": 0.0, "total": 0.8, "hard": [], "hits": [], "adds": "无"}]}, ensure_ascii=False),
                  outcome="skip", timing={"total": 0.1})
    gc.tracer.add(trace="t3", gid=GROUP, gate_id=None, mentioned=False, why="", messages=[], raw="不是 JSON", plan=None, sent=["哈哈"],
                  quality="0.0", outcome="say", timing={})

    async def go():
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            d = await (await c.get(f"/api/turns?gid={GROUP}")).json()
            assert [t["outcome"] for t in d["items"]] == ["say", "skip", "say"] and d["keep_days"] == 14
            t1 = d["items"][2]
            assert t1["chosen"] == 1 and t1["answer"] and t1["think"].startswith("他认真问的") and t1["mentioned"]
            assert t1["cands"][1]["text"].endswith("细的在图里") and len(t1["cands"][1]["text"]) > 80        # 全文从 plan 里拿，不是截到 80 字的那份
            assert t1["cands"][0]["adds"] == "无" and t1["cands"][0]["pos"] == 1 and t1["cands"][2]["hard"] == ["编了自己的经历"]
            assert t1["context"][-1] == {"who": "小王", "text": "这新模型怎么样", "her": False}
            t2 = d["items"][1]
            assert t2["empty"] and t2["sent"] == [] and t2["cands"][0]["text"] == "嗯嗯"
            assert d["items"][0]["cands"] == [] and d["items"][0]["note"] == "0.0"                          # 老格式的记录也不出错
            assert d["week"] == {"turns": 3, "said": 2, "changed": 1, "empty": 1, "vetoed": 1}
            ch = await (await c.get(f"/api/turns?gid={GROUP}&only=changed")).json()
            assert [t["id"] for t in ch["items"]] == [t1["id"]]
            qt = await (await c.get(f"/api/turns?gid={GROUP}&only=quiet")).json()
            assert [t["outcome"] for t in qt["items"]] == ["skip"]
            pg = await (await c.get(f"/api/turns?gid={GROUP}&n=1")).json()
            assert len(pg["items"]) == 1 and pg["more"] is True
            pg2 = await (await c.get(f"/api/turns?gid={GROUP}&n=5&before={pg['next']}")).json()
            assert len(pg2["items"]) == 2 and pg2["more"] is False
    asyncio.run(go())


def test_trace_keeps_rank_and_floor_score(cfg, brain):
    """小屋的“每一轮”页要看：每句排第几、底分几分。"""
    from conftest import J
    gc, ob = _gc(cfg, brain, cooldown_seconds=0, judge_shuffle=False, length_match=False)
    _fill(gc, 30)
    gc._record(GROUP, FRIEND, "小王", "这新模型到底行不行", 1)
    orig = brain.llm.chat

    async def chat(messages, **kw):
        txt = messages[-1]["content"]
        if "毛病已经另外查过了" in txt:                                    # 排序那一问
            return json.dumps({"cands": [{"k": 1, "adds": "无"}, {"k": 2, "adds": "一个数字"}], "rank": [2, 1]})
        if "帮她挑一句最好的" in txt:                                      # 找毛病、打底分那一问
            return json.dumps({"cands": [{"k": 1, "kind": "看法", "bad": 0, "why": "", "score": 3},
                                         {"k": 2, "kind": "事实", "bad": 0, "why": "", "score": 4}], "best": 2})
        return await orig(messages, **kw)
    brain.llm.chat = chat
    brain.llm.reply = J(act="say", kind="I1", to=1, len="short", say=["凑合吧"], alt=[["榜单上涨了 12 分"]], move="回答")
    assert asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=1, who="小王"))
    q = json.loads(brain.db.conn.execute("SELECT quality FROM qq_trace ORDER BY id DESC LIMIT 1").fetchone()[0])
    by = {c["text"]: c for c in q["cands"]}
    assert by["榜单上涨了 12 分"]["pos"] == 0 and by["榜单上涨了 12 分"]["score"] == 4.0 and by["凑合吧"]["pos"] == 1 and by["凑合吧"]["score"] == 3.0
    assert q["chosen"] == 1 and by["凑合吧"]["adds"] == "无"


# ---------------- 小屋：开关进分组、你的分怎么被用、今天刷到的 ----------------
def test_new_knobs_are_grouped_and_main():
    """40.0 的新开关上线时一个都没进分组、没进常显（全埋在“其他”里）。以后新加的开关忘了放，这条会挂。"""
    import re
    from pathlib import Path

    from aigroup.chat import settings as S
    html = (Path(S.__file__).parents[1] / "web" / "page.html").read_text(encoding="utf-8")
    m = re.search(r"const KGROUPS=\[(.*?)\]\];\nlet K=", html, re.S)
    grouped = set(re.findall(r'"([a-z_0-9]+)"', m.group(1)))
    new = ["budget_mode", "budget_ask_free", "good_examples", "len_unit", "answer_len_max", "cand_style", "late_rethink", "avoid_about_only",
           "policy_style", "judge_style", "judge_taste", "skip_empty", "prompt_slim", "now_line", "person_chars", "sleepy_from_hour",
           "sports_live", "headlines", "deep_research", "deep_per_day", "deep_minutes", "deep_subs", "deep_image", "deep_bubbles",
           "deep_followup_hours", "deep_keep_days", "answer_bubbles", "brief_asked", "ai_jokes"]
    assert [k for k in new if k not in S.KNOBS] == [] and [k for k in new if k not in grouped] == []
    for k in ("budget_mode", "skip_empty", "judge_style", "prompt_slim", "ai_jokes", "deep_research", "deep_per_day", "deep_image", "headlines"):
        assert k in S.MAIN_KNOBS                                                   # 你跳过没答的那几项的开关：不用点“显示全部”就看得到
    assert "3 分钟最多 3 条" in S.KNOBS["max_bubbles"][5] and "一口气" in S.KNOBS["length_match"][5]
    assert "亲手打过" in S.KNOBS["good_examples"][5]


def test_home_shows_how_my_scores_are_used(cfg, brain):
    from aiohttp.test_utils import TestClient, TestServer

    from aigroup.memory.review import ensure_schema
    from aigroup.web.server import GroupHome
    gc, ob = _gc(cfg, brain, feed=True, headlines=True)
    ensure_schema(gc.db.conn)
    rows = [("这话有态度，带了个具体的数", 5), ("另一句打了高分的话", 4), ("第三句高分的", 4), ("嗯嗯确实", 2), ("[图片]", 5)]
    for i, (said, sc) in enumerate(rows):
        gc.db.conn.execute("INSERT INTO qq_human_score(trace, group_id, said, score, ts, src) VALUES (?,?,?,?,?,?)",
                           (f"t{i}", GROUP, said, sc, time.time() - i * 86400, ""))
    gc.db.conn.execute("INSERT INTO qq_human_score(trace, group_id, said, score, ts, src) VALUES (?,?,?,?,?,?)",
                       ("r1", GROUP, "复核打的不算你的", 5, time.time(), "review"))
    gc.db.conn.commit()
    st = gc.taste_stats(GROUP)
    assert (st["n"], st["hi"], st["lo"], st["on"], st["off"]) == (5, 3, 1, True, False) and time.time() - st["last"] < 60
    gc.g["judge_taste"] = False
    assert gc.taste_stats(GROUP)["on"] is False and gc.taste_stats(GROUP)["off"] is True

    async def go():
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            d = await (await c.get(f"/api/calib/next?gid={GROUP}")).json()
            assert d["taste"]["hi"] == 3 and d["taste"]["n"] == 5
            f = await (await c.get(f"/api/feed?gid={GROUP}")).json()
            assert f["headlines"] == [] and f["headlines_on"] is True
            page = await (await c.get("/")).text()
            for needle in ('id="deepCard"', 'id="turnsCard"', 'id="feedHead"', 'id="jgAdd"', 'id="glossBox"', 'id="calibUse"',
                           "function loadDeep", "function loadTurns", "function loadGloss", "有内容才说（40.0）"):
                assert needle in page, needle
    asyncio.run(go())


def test_choice_knobs_are_dropdowns_and_reject_typos(cfg, brain):
    """几选一的开关：接口带上可选项（页面画下拉框），手打错的值不收。"""
    from aiohttp.test_utils import TestClient, TestServer

    from aigroup.chat.settings import DEFAULTS, KNOB_CHOICES, KNOBS, clean_knob
    from aigroup.web.server import GroupHome
    for k, cs in KNOB_CHOICES.items():
        assert k in KNOBS and KNOBS[k][1] == "str", k
        assert str(DEFAULTS[k]) in {c[0] for c in cs}, k          # 默认值一定在可选里
    assert clean_knob("budget_mode", "soft") == "soft"
    assert clean_knob("budget_mode", "sof") is None and clean_knob("judge_style", "") is None
    assert clean_knob("fav_name", "随便写") == "随便写"            # 真的填文字的不受影响

    async def go():
        gc, ob = _gc(cfg, brain)
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            items = {i["key"]: i for i in (await (await c.get("/api/settings")).json())["items"]}
            assert [x[0] for x in items["budget_mode"]["choices"]] == ["day", "soft", "hard"]
            assert "choices" not in items["fav_name"]
            await c.post("/api/settings", json={"values": {"budget_mode": "hrad"}})       # 打错的：不生效
            assert gc.g["budget_mode"] == "day"
            await c.post("/api/settings", json={"values": {"budget_mode": "hard"}})
            assert gc.g["budget_mode"] == "hard"
    asyncio.run(go())

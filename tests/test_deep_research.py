"""40.0 认真查：接单 → 定题 → 几个研究员分头查 → 写报告 → 核对 → 群里说几句 + 长图 → 一天内追问直接用报告。
还有：看社区帖子的工具、国外站点先走代理、X 嵌入接口的校验串。都用假模型、假工具，不联网。名字都是编的。"""
import asyncio
import json
import time

from conftest import FRIEND, GROUP, FakeLLM, J, _gc, _msg, _run

PAGE = ('<资料 来源="example-bench.org" 日期="2026-12-14" 读法="直连">\n某模型新版发布说明\n'
        "新版在操作电脑的榜单上从 71.2 分涨到 83.3 分，终端任务 61%。价格没有变化。\n</资料>")
THREAD = ('<资料 网站="Hacker News" 日期="2026-12-15" 热度="412 分">\n新版值不值得换\n\nhttps://news.ycombinator.com/item?id=123\n\n'
          "热评（按热度）：\n- someone：重构大文件稳了很多，但是长上下文还是会忘前面的要求\n</资料>")
SEARCH = ('<资料 id="1" 网站="example-bench.org" 日期="2026-12-14">\n某模型新版发布说明\n榜单涨了\nhttps://example-bench.org/post\n</资料>')

FINDINGS = {"summary": "榜单涨了，社区说重构稳了",
            "findings": [
                {"text": "操作电脑的榜单从 71.2 涨到 83.3，终端任务 61%", "site": "example-bench.org", "title": "某模型新版发布说明",
                 "url": "https://example-bench.org/post", "date": "2026-12-14", "quote": "从 71.2 分涨到 83.3 分", "opened": True, "stance": "数据"},
                {"text": "Hacker News 热评说重构大文件稳了很多，长上下文还是会忘", "site": "Hacker News", "title": "新版值不值得换",
                 "url": "https://news.ycombinator.com/item?id=123", "date": "2026-12-15", "quote": "重构大文件稳了很多", "opened": True, "stance": "正面"},
                {"text": "某大 V 说它已经全面超过所有对手 99.9%", "site": "madeup.example", "title": "编的", "url": "https://madeup.example/x",
                 "date": "", "quote": "全面超过所有对手", "opened": True, "stance": "正面"}],
            "unknowns": ["中文社区的评价没查到"]}
REPORT = {"title": "某模型新版的评价", "verdict": "写代码这块明显变好，长上下文还是短板",
          "summary": ["操作电脑的榜单从 71.2 涨到 83.3", "Hacker News 热评说重构稳了很多", "还有人说它便宜了 45.6%"],
          "sections": [{"h": "数据", "points": [{"text": "榜单 71.2 → 83.3，终端任务 61%", "cite": [1]},
                                               {"text": "幻觉率降到了 12.7%", "cite": [1]},
                                               {"text": "没有出处的一条", "cite": [99]}]},
                       {"h": "社区", "points": [{"text": "重构大文件稳了很多，长上下文还是会忘", "cite": [2, 4]}]}],
          "disagree": [], "unknowns": ["中文社区的评价没查到"], "followups": ["具体哪个榜单"]}


def call(name, **args):
    return {"id": f"c{name}{abs(hash(json.dumps(args, sort_keys=True))) % 9999}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def msg(content="", calls=None):
    d = {"role": "assistant", "content": content, "_finish": "tool_calls" if calls else "stop"}
    if calls:
        d["tool_calls"] = calls
    return d


class DeepLLM(FakeLLM):
    """按“这是哪一步”回答，不按顺序（几个研究员是并行的）。"""

    def __init__(self, route=None, lazy=False, subs=2):
        super().__init__()
        self.route = route                 # 路由那一步回什么
        self.lazy = lazy                   # 研究员第一次想不打开原文就交卷
        self.subs = subs
        self.log = []

    def tool_profiles(self, role="helper"):
        return ["deepseek"]

    async def chat_tools(self, messages, tools, role="helper", thinking=False, tool_choice=None, max_tokens=4000, effort=None, **kw):
        names = [t["function"]["name"] for t in tools or []]
        first = str(messages[0].get("content") or "")
        if "research" in names:                                   # 路由
            self.log.append(("route", names))
            r, self.route = self.route, None
            return r or msg("无")
        if "研究小组里的一个研究员" in first:                       # 子研究员
            n_tool = sum(1 for m in messages if m.get("role") == "tool")
            nudged = any("摘要不算数" in str(m.get("content") or "") for m in messages if m.get("role") == "user")
            self.log.append(("sub", n_tool, names))
            if n_tool == 0:
                return msg("要查这几块", [call("web_search", query="某模型 新版 评测")])
            if n_tool == 1 and self.lazy and not nudged:
                return msg(json.dumps(FINDINGS, ensure_ascii=False))
            if n_tool == 1:
                return msg("记下：榜单涨了", [call("read_url", url="https://example-bench.org/post"),
                                             call("forum", source="hn", thread="hn:123")])
            return msg(json.dumps(FINDINGS, ensure_ascii=False))
        if tools is None and "几个研究员查完了" in first:            # 写报告
            self.log.append(("write", thinking))
            return msg(json.dumps(REPORT, ensure_ascii=False))
        return msg("无")

    async def chat(self, messages, helper=False, **kw):
        last = str(messages[-1]["content"])
        if "先把题目定清楚" in last:
            self.log.append(("scope",))
            return json.dumps({"title": "某模型新版的评价", "question": "某模型新版在社区里的测试和评价怎么样", "known": ["他知道已经发布了"],
                               "subs": [{"q": f"子问题{i + 1}", "where": "数据站", "done": "有数字"} for i in range(self.subs)],
                               "final": "数据和口碑"}, ensure_ascii=False)
        if "你是带队的研究员。几个研究员查完了" in last:                               # 写报告（43.0 起不开思考，走普通的问法）
            self.log.append(("write", "有人在等" if kw.get("asked") else "排队"))
            return json.dumps(REPORT, ensure_ascii=False)
        return await super().chat(messages, helper=helper, **kw)


class FakeTB:
    def __init__(self):
        self.calls = []

    async def run(self, name, args, recall=None):
        self.calls.append((name, args))
        if name == "web_search":
            return SEARCH
        if name == "read_url":
            return PAGE
        if name == "forum":
            return THREAD
        return "（没有）"


def _setup(cfg, brain, llm, **kw):
    gc, ob = _gc(cfg, brain, agent=True, cooldown_seconds=0, **kw)
    brain.llm = llm
    gc._toolbox = FakeTB()
    return gc, ob


def _texts(ob):
    return [s["data"].get("text", "") for _, segs in ob.sent for s in segs if s["type"] == "text"]


def _images(ob):
    return [s for _, segs in ob.sent for s in segs if s["type"] == "image"]


# ---------------- 整条路 ----------------
def _deep_once(cfg, brain):
    """有人让她认真查 → 后台查完 → 交付。返回 (gc, ob, 她先回那一句时拿到的提示, 假模型)。"""
    llm = DeepLLM(route=msg(calls=[call("research", goal="某模型新版的社区测试和评价", depth="report")]))
    gc, ob = _setup(cfg, brain, llm)
    _run(gc, _msg(FRIEND, "小王", "这新模型出了有两天了", 1))
    gc._record(GROUP, FRIEND, "小王", "你研究一下现在社区对这个新模型的测试和评价", 2)

    async def go():
        blk = await gc.agent_think(GROUP, True, "小王", 2)
        assert gc.deep_running(GROUP) is not None                       # 后台在跑，这一轮她先回一句
        llm.reply = J(act="say", kind="I1", to=1, len="mid", say=["榜单从 71.2 涨到 83.3，写代码这块明显变好", "长上下文还是会忘，细的都在图里"], alt=[], move="回答")
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
        return blk
    ob.sent.clear()
    return gc, ob, asyncio.run(go()), llm


def test_deep_research_end_to_end(cfg, brain, monkeypatch):
    # 真画长图要机器上有中文字体（GitHub 的机器上没有）：这条测的是整条路，图用假的；真画在 test_report_image 里（没字体时那条自己会让开）
    monkeypatch.setattr("aigroup.agent.report_image.render_report",
                        lambda rep, meta="", by="", font_file="": b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    gc, ob, block, llm = _deep_once(cfg, brain)
    assert "你接了个要认真查的活" in block and "先回他一句短的" in block and "别给结论" in block
    ss = gc.deep_sessions(GROUP)
    assert len(ss) == 1 and gc.deep_running(GROUP) is None
    rep = ss[0]["report"]
    # 核对：编的出处（madeup.example）那条发现被删；引了不存在的编号、数字对不上的要点被删
    assert ss[0]["n_findings"] == 4 and ss[0]["dropped"] == 2                # 两个研究员各交 3 条，各删 1 条
    assert [p["text"] for p in rep["sections"][0]["points"]] == ["榜单 71.2 → 83.3，终端任务 61%"]
    assert rep["summary"] == ["操作电脑的榜单从 71.2 涨到 83.3", "Hacker News 热评说重构稳了很多"]      # 45.6% 哪都没有：删
    assert ss[0]["dropped_points"] == 3
    assert [s["site"] for s in rep["sources"]] == ["example-bench.org", "Hacker News"] and all(s["opened"] for s in rep["sources"])
    assert rep["sections"][1]["points"][0]["cite"] == [2]                    # 发现的编号换成了来源的编号
    # 交付：她说了两句 + 一张图；图记进了聊天记录
    assert any("83.3" in t for t in _texts(ob)) and len(_images(ob)) == 1 and ss[0]["image"] is True
    last = gc.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? ORDER BY id DESC LIMIT 1", (GROUP,)).fetchone()
    assert "调研长图" in last["content"]
    assert gc.db.get("agent_log")[0]["depth"] == "report"
    kinds = [x[0] for x in llm.log]
    assert kinds.count("scope") == 1 and kinds.count("write") == 1 and ("write", "有人在等") in llm.log
    assert all("forum" in x[2] and "recall" not in x[2] for x in llm.log if x[0] == "sub")     # 子研究员有看帖子的工具


def test_deep_delivers_text_only_without_cjk_font(cfg, brain, monkeypatch):
    """机器上没有中文字体（Linux 没装 fonts-noto-cjk）：长图不画，结论照样说，记录里 image 是 False。"""
    monkeypatch.setattr("aigroup.agent.report_image._fonts", lambda prefer="": None)
    gc, ob, _, _ = _deep_once(cfg, brain)
    ss = gc.deep_sessions(GROUP)
    assert len(ss) == 1 and ss[0]["image"] is False and ss[0]["n_findings"] == 4
    assert any("83.3" in t for t in _texts(ob)) and not _images(ob)
    last = gc.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? ORDER BY id DESC LIMIT 1", (GROUP,)).fetchone()
    assert "调研长图" not in last["content"]


def test_deep_delivery_keeps_two_bubbles_after_ack(cfg, brain, monkeypatch):
    """两三分钟前先回的那两句（“这么早” / “行，我去查”）也算在“3 分钟最多 3 条”里：以前会把调研结果挤成一整段发出去。
    交调研结果至少留两条（结论一条、要点一条），多的并进后一条；平时的话照旧按 3 分钟 3 条卡。"""
    monkeypatch.setattr("aigroup.agent.report_image._fonts", lambda prefer="": None)
    llm = DeepLLM(route=msg(calls=[call("research", goal="某模型新版的社区测试和评价", depth="report")]))
    gc, ob = _setup(cfg, brain, llm)
    _run(gc, _msg(FRIEND, "小王", "这新模型出了有两天了", 1))
    gc._record(GROUP, FRIEND, "小王", "你研究一下现在社区对这个新模型的测试和评价", 2)

    async def go():
        await gc.agent_think(GROUP, True, "小王", 2)
        for i, t in enumerate(("啊这么早", "行，我去翻翻，几分钟回来")):              # 她先回的两句
            gc._record(GROUP, ob.self_id or 0, brain.persona.name, t, 700 + i, role="assistant")
        llm.reply = J(act="say", kind="I1", to=1, len="long",
                      say=["查完了，口碑偏正面", "榜单从 71.2 涨到 83.3", "长上下文还是会忘，细的都在图里"], alt=[], move="回答")
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
    ob.sent.clear()
    asyncio.run(go())
    texts = [t for t in _texts(ob) if t]
    assert texts[0] == "查完了，口碑偏正面" and len(texts) == 2 and "83.3" in texts[1] and "细的都在图里" in texts[1]


def test_sub_researcher_must_open_pages(cfg, brain):
    from aigroup.agent.deep import DeepBudget, sub_loop
    llm = DeepLLM(lazy=True)
    tb = FakeTB()
    budget = DeepBudget(searches=5, pages=5, deadline=time.time() + 300)

    async def ex(name, args):
        return budget.take(name, args) or await tb.run(name, args)
    msgs = [{"role": "system", "content": "你是研究小组里的一个研究员"}, {"role": "user", "content": "子问题"}]
    from aigroup.agent.tools import DEEP, schemas
    r = asyncio.run(sub_loop(llm, msgs, schemas(DEEP), ex, max_rounds=5, deadline_s=200, min_pages=2))
    assert any("摘要不算数" in str(m.get("content")) for m in msgs)           # 没打开原文就想交卷：叫回去一次
    assert len(r.opened) == 2 and budget.n_search == 1 and budget.n_page == 2 and not r.forced
    assert json.loads(r.text)["findings"]


def test_budget_stops_tools():
    from aigroup.agent.deep import DeepBudget, tool_kind
    b = DeepBudget(searches=1, pages=1, deadline=time.time() + 60)
    assert b.take("web_search", {"query": "a"}) == "" and "搜索次数用完了" in b.take("forum", {"source": "hn", "query": "b"})
    assert b.take("read_url", {"url": "https://a.example"}) == "" and "网页数用完了" in b.take("forum", {"source": "hn", "thread": "hn:1"})
    assert b.take("calc", {"expr": "1+1"}) == ""
    assert tool_kind("bili", {"action": "video"}) == "page" and tool_kind("bili", {"action": "search"}) == "search"
    fair = DeepBudget(searches=8, pages=4, deadline=time.time() + 60, subs=4)        # 4 个研究员：每人最多 3 次搜索、2 个网页
    assert [fair.take("web_search", {}, sub=0) == "" for _ in range(4)] == [True, True, True, False]
    assert fair.take("web_search", {}, sub=3) == "" and fair.take("read_url", {}, sub=3) == ""      # 后跑的还有自己那份
    assert [fair.take("read_url", {}, sub=1) == "" for _ in range(3)] == [True, True, False]
    assert "时间到了" in DeepBudget(deadline=time.time() - 1).take("web_search", {})


def test_verify_report_numbers_and_cites():
    from aigroup.agent.deep import verify_report
    fs = [{"n": 1, "text": "榜单 83.3 分", "quote": "涨到 83.3 分", "site": "a.example", "title": "t", "url": "https://a.example/1", "date": "", "opened": True},
          {"n": 2, "text": "同一页的另一条：终端任务 61%", "quote": "", "site": "a.example", "title": "t", "url": "https://a.example/1", "date": "", "opened": False}]
    rep = {"verdict": "涨到 99.9 分", "summary": ["榜单 83.3 分", "便宜了 3 块"],
           "sections": [{"h": "x", "points": [{"text": "83.3 分，终端 61%", "cite": [1, 2]}, "字符串要点没有引用"]}]}
    rep["unknowns"] = ["那个帖子 hn:50915266、hn:50888693 和 hn:50890044 的评论没读到"]
    out, bad = verify_report(rep, fs, "原文里还有 61%")
    assert out["unknowns"] == ["那个帖子 的评论没读到"]                         # 工具里的帖子编号不进报告
    assert out["verdict"] == "榜单 83.3 分" and bad == 2                      # 结论里的 99.9 对不上：换成第一条要点
    assert out["summary"] == ["榜单 83.3 分", "便宜了 3 块"]                  # 一位数不核
    assert out["sections"][0]["points"] == [{"text": "83.3 分，终端 61%", "cite": [1]}] and len(out["sources"]) == 1


def test_limits_fall_back_to_normal_research(cfg, brain):
    llm = DeepLLM()
    gc, ob = _setup(cfg, brain, llm, deep_per_day=1)
    _run(gc, _msg(FRIEND, "小王", "你研究一下这个新模型的评价", 1))
    asker = {"name": "小王", "user_id": FRIEND, "content": "你研究一下这个新模型的评价"}
    assert gc.deep_start(GROUP, "某模型的评价", asker, mentioned=False) is None        # 没人叫她：不接

    async def go():
        a = gc.deep_start(GROUP, "某模型 X9 的评价", asker, True)
        b = gc.deep_start(GROUP, "另一件事", asker, True)                      # 手上有一个在跑
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
        return a, b
    a, b = asyncio.run(go())
    assert "要认真查的活" in a and "手上有一个正在认真查的活" in b
    assert gc.deep_start(GROUP, "完全不同的另一件事要调研", asker, True) is None       # 今天到上限了：退回普通的查
    again = gc.deep_start(GROUP, "某模型 X9 的评价", asker, True)             # 几小时内同一个题目：直接用上一份
    assert "认真查过的" in again and "83.3" in again
    gc.g["deep_research"] = False
    assert gc.deep_start(GROUP, "又一件事", asker, True) is None


def test_followup_uses_report_without_new_search(cfg, brain):
    from aigroup.agent import prompts as P
    llm = DeepLLM()
    gc, ob = _setup(cfg, brain, llm)
    gc._deep_save(GROUP, {"ts": time.time() - 3600, "goal": "某模型 X9 的社区评价", "question": "X9 怎么样", "asker": "小王",
                          "report": {"title": "X9 的评价", "verdict": "写代码变好", "summary": ["榜单 83.3 分"],
                                     "sections": [{"h": "数据", "points": [{"text": "终端任务 61%", "cite": [1]}]}],
                                     "unknowns": [], "sources": [{"n": 1, "site": "a.example", "date": ""}]},
                          "seconds": 300, "pages": 6})
    _run(gc, _msg(FRIEND, "小王", "那个终端任务具体多少来着", 1))
    llm.route = msg(calls=[call("use_report", which=1)])
    blk = asyncio.run(gc.agent_think(GROUP, True, "小王", None))
    assert "认真查过的" in blk and "终端任务 61%" in blk and "直接用上面这些答" in blk
    assert llm.log[-1][0] == "route" and "use_report" in llm.log[-1][1]       # 有报告时路由才有这个工具
    assert gc._toolbox.calls == []                                            # 没有重新去搜
    # 路由说不用办事，但他话里提到了那个型号：报告也给她
    gc._record(GROUP, FRIEND, "小王", "x9 那个榜单是哪家的", 2)
    blk2 = asyncio.run(gc.agent_think(GROUP, True, "小王", 2))
    assert "认真查过的" in blk2
    assert gc.deep_match(GROUP, "今天吃啥") is None
    assert P.REPORT_TOOL["function"]["name"] == "use_report"
    gc.db.set(f"deep_sessions_{GROUP}", [])
    asyncio.run(gc.agent_think(GROUP, True, "小王", 2))
    assert "use_report" not in llm.log[-1][1]


def test_promise_tick_waits_for_deep(cfg, brain):
    gc, _ = _setup(cfg, brain, DeepLLM())
    gc._deep_state()[GROUP] = {"ts": time.time(), "goal": "x"}
    gc.db.conn.execute("INSERT INTO qq_promises(ts, group_id, target_uid, target_name, text, question, due) VALUES (?,?,?,?,?,?,?)",
                       (time.time() - 600, GROUP, FRIEND, "小王", "我去查查", "帮我研究一下", time.time() - 60))
    gc.db.conn.commit()
    assert asyncio.run(gc.promise_tick(GROUP, gc._st(GROUP))) is False
    assert gc.open_promises(GROUP)                                            # 没被当成“补过了”


def test_failed_deep_says_so(cfg, brain):
    llm = DeepLLM()
    gc, ob = _setup(cfg, brain, llm)

    class Empty(FakeTB):
        async def run(self, name, args, recall=None):
            return "（没搜到）"
    gc._toolbox = Empty()
    _run(gc, _msg(FRIEND, "小王", "你研究一下这个", 1))
    seen = []
    orig = llm.chat

    async def chat(messages, **kw):
        seen.append(str(messages[-1]["content"]))
        return await orig(messages, **kw)
    llm.chat = chat
    llm.reply = J(act="say", kind="I1", to=1, len="short", say=["刚才那个没查成，晚点我再试试"], alt=[], move="回答")
    out = asyncio.run(gc.deep_run(GROUP, "某件查不到的事", "小王", "你研究一下这个"))
    assert out is None and any("没查成" in t for t in _texts(ob)) and not _images(ob)
    assert any("结果没查成" in s and "别编结果" in s for s in seen)
    assert gc.deep_sessions(GROUP) == []


# ---------------- 长图 ----------------
def test_report_image_renders():
    from aigroup.agent.report_image import _fonts, render_report, wrap
    rep = {"title": "某模型新版的评价", "verdict": "写代码变好", "summary": ["榜单 83.3 分"],
           "sections": [{"h": "数据", "points": [{"text": "榜单 71.2 → 83.3", "cite": [1]}]}],
           "disagree": ["甲说降了，乙说没降"], "unknowns": ["中文社区没查到"],
           "sources": [{"n": 1, "site": "a.example", "title": "发布说明", "date": "2026-12-14", "opened": False}]}
    if _fonts() is None:
        assert render_report(rep) is None                                     # 没有中文字体：不画，调用方只发文字
        return
    png = render_report(rep, meta="2026-12-17 · 查了 5 分钟", by="小满")
    assert png[:4] == b"\x89PNG" and len(png) > 20000
    from PIL import Image, ImageDraw, ImageFont
    import io
    im = Image.open(io.BytesIO(png))
    assert im.size[0] == 1080 and 900 < im.size[1] < 4000
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(_fonts()[0], 30)
    lines = wrap(d, "Terminal-Bench 这个词不拆开，标点也不放行首，对吧。", f, 300)
    assert all(not ln.startswith(("，", "。")) for ln in lines) and any("Terminal-Bench" in ln for ln in lines)


# ---------------- 社区帖子、代理 ----------------
class FakeLinks:
    proxy = "http://127.0.0.1:7890"

    def __init__(self, pages):
        self.pages, self.asked = pages, []

    async def _get(self, url, headers=None, max_bytes=0, **kw):
        self.asked.append(url)
        for k, v in self.pages.items():
            if k in url:
                return None, json.dumps(v).encode(), url
        raise RuntimeError("404")


def test_forums_search_and_thread():
    from aigroup.net.forums import Forums, format_posts, format_thread
    links = FakeLinks({
        "hn.algolia.com/api/v1/search": {"hits": [{"title": "New model released", "url": "https://a.example/p", "objectID": "123",
                                                    "points": 412, "num_comments": 88, "created_at_i": 1765700000}]},
        "hn.algolia.com/api/v1/items/123": {"title": "New model released", "points": 412, "created_at_i": 1765700000,
                                            "children": [{"author": "bob", "text": "<p>refactoring is <i>much</i> better</p>", "children": []}]},
        "api.github.com/search/repositories": {"items": [{"full_name": "o/r", "html_url": "https://github.com/o/r", "stargazers_count": 999,
                                                           "description": "a repo", "pushed_at": "2026-12-10T00:00:00Z"}]},
        "api.github.com/search/issues": {"items": [{"title": "Bug", "html_url": "https://github.com/o/r/issues/7", "comments": 12,
                                                     "state": "closed", "created_at": "2026-12-11T00:00:00Z", "body": "it breaks"}]},
    })
    f = Forums(links)
    hn = asyncio.run(f.search("hn", "new model", days=7))
    assert hn[0]["thread"] == "hn:123" and hn[0]["score"] == 412 and "created_at_i>" in links.asked[0]
    txt = format_posts(hn, "hn")
    assert 'thread="hn:123"' in txt and "412 分" in txt and "88 条评论" in txt
    th = asyncio.run(f.thread("https://news.ycombinator.com/item?id=123"))
    assert "refactoring is much better" in format_thread(th) and "<p>" not in format_thread(th)
    assert asyncio.run(f.search("reddit", "new model")) == []                     # 40.1 Reddit 拿掉了（接不上）：不去试
    assert asyncio.run(f.thread("https://www.reddit.com/r/x/comments/abc/it/")) == {}
    gh = asyncio.run(f.search("github", "repo"))
    assert gh[0]["title"].endswith("（仓库）") and gh[1]["thread"] == "github:o/r#7" and "已关闭" in gh[1]["title"]
    assert asyncio.run(f.search("nope", "x")) == [] and "没搜到" in format_posts([], "v2ex")
    assert "没打开" in format_thread({})


def test_forum_tool_reports_failure_plainly(cfg):
    from aigroup.agent.tools import Toolbox

    class Down:
        proxy = None

        async def _get(self, *a, **kw):
            raise RuntimeError("连不上")
    tb = Toolbox(cfg, Down(), None)
    out = asyncio.run(tb.run("forum", {"source": "hn", "query": "x"}))
    assert "Hacker News 这次没打开" in out and "site=news.ycombinator.com" in out
    assert "source 只能是" in asyncio.run(tb.run("forum", {"source": "weibo", "query": "x"}))
    out = asyncio.run(tb.run("forum", {"source": "reddit", "query": "x"}))        # 40.1 模型照老习惯点了 Reddit：直接告诉它没有这个来源，不去连
    assert "source 只能是 hn / github / v2ex" in out


def test_tweet_token_and_reader():
    from aigroup.net.forums import Forums, _radix36, tweet_token
    assert _radix36(5117.5) == "3y5.i" and _radix36(36.0) == "10"
    # 和浏览器里 ((id / 1e15) * Math.PI).toString(36).replace(/(0+|\.)/g, '') 算出来的一样（用 Node 核过）
    assert tweet_token("1629307668568633344") == "3y6mctgwzxo" and tweet_token("20") == "6dq1a2xwd93"
    links = FakeLinks({"cdn.syndication.twimg.com/tweet-result": {"text": "big news", "favorite_count": 77, "created_at": "2026-12-15T01:02:03.000Z",
                                                                  "user": {"name": "Some One", "screen_name": "someone"}}})
    t = asyncio.run(Forums(links).tweet("https://x.com/someone/status/1629307668568633344"))
    assert t["text"] == "big news" and t["score"] == 77 and "token=3y6mctgwzxo" in links.asked[0]
    assert asyncio.run(Forums(links).tweet("https://x.com/someone")) == {}


def test_proxy_hosts_go_through_proxy_first(cfg, monkeypatch):
    import httpx

    from aigroup.net import links as L
    cfg["proxy"] = "http://127.0.0.1:7890"
    r = L.LinkReader(cfg)
    assert r.via_proxy("https://x.com/a/status/1") and r.via_proxy("https://news.ycombinator.com/item?id=1")
    assert not r.via_proxy("https://www.reddit.com/search.json")                 # 40.1 Reddit 不在名单里了
    assert not r.via_proxy("https://hn.algolia.com/api/v1/search?query=x")       # 搜索接口直连就通
    assert not r.via_proxy("https://www.bilibili.com/video/BV1xx") and not r.via_proxy("https://api.deepseek.com/v1")
    cfg2 = {**cfg, "net": {**(cfg.get("net") or {}), "proxy_hosts": []}}
    assert not L.LinkReader(cfg2).via_proxy("https://github.com/o/r")
    cfg3 = {**cfg, "proxy": ""}
    assert not L.LinkReader(cfg3).via_proxy("https://github.com/o/r")           # 没配代理：照旧直连
    order = []

    class Boom(httpx.AsyncClient):
        def __init__(self, *a, proxy=None, **kw):
            order.append(proxy)
            super().__init__(*a, **kw)

        def stream(self, *a, **kw):
            raise httpx.ConnectError("x")

    asked = []

    async def pub(url, proxy=None):
        asked.append(url)
        return "x.com" not in url                          # 被墙的域名：本机解析出来不是公网地址
    monkeypatch.setattr(L.httpx, "AsyncClient", Boom)
    monkeypatch.setattr(L, "is_public", pub)
    for url in ("https://x.com/a/status/1", "https://www.example.cn/a"):
        order.clear()
        try:
            asyncio.run(r._get(url))
        except RuntimeError:
            pass
        assert order == (["http://127.0.0.1:7890", None] if "x.com" in url else [None, "http://127.0.0.1:7890"])
    assert asked.count("https://x.com/a/status/1") == 1            # 走代理那一趟不看本机解析；直连那一趟照查（查出不是公网就不连）


# ---------------- 41.0 先问一句再查、追问补查 ----------------
def test_clarify_asks_once_then_runs(cfg, brain):
    """题目缺了查不下去的东西：这一轮只问一句、不开始查、不占今天的次数；同一个人 15 分钟里不再反问。"""
    from aigroup.agent.deep import DEEP_ACK, DEEP_ASK
    llm = DeepLLM()
    gc, ob = _setup(cfg, brain, llm)
    _run(gc, _msg(FRIEND, "小王", "@你 帮我好好调研一下那个手机", 1))
    llm.route = msg(calls=[call("research", goal="调研某手机的口碑", depth="report", ask="你说的是哪一款？")])
    blk = asyncio.run(gc.agent_think(GROUP, True, "小王", 1))
    assert DEEP_ASK in blk and "你说的是哪一款？" in blk and "不开始查" in blk
    assert gc.deep_running(GROUP) is None and not gc.db.get(gc._deep_day_key(GROUP))
    llm.route = msg(calls=[call("research", goal="调研某手机的口碑", depth="report", ask="你说的是哪一款？")])
    blk2 = asyncio.run(gc.agent_think(GROUP, True, "小王", 1))            # 又来一次（他没说清）：不再问，直接接活
    assert DEEP_ACK in blk2 and gc.db.get(gc._deep_day_key(GROUP)) == 1
    for t in list(getattr(gc, "_bg", []) or []):
        t.cancel()


def test_clarify_switch_off(cfg, brain):
    from aigroup.agent.deep import DEEP_ACK
    llm = DeepLLM()
    gc, ob = _setup(cfg, brain, llm, deep_clarify=False)
    _run(gc, _msg(FRIEND, "小王", "@你 帮我好好调研一下那个手机", 1))
    llm.route = msg(calls=[call("research", goal="调研某手机的口碑", depth="report", ask="你说的是哪一款？")])
    assert DEEP_ACK in asyncio.run(gc.agent_think(GROUP, True, "小王", 1))
    for t in list(getattr(gc, "_bg", []) or []):
        t.cancel()


def test_followup_supplement_gets_report_and_marked_goal(cfg, brain):
    """追问的那一点报告里没有：路由又要查 → 报告也给她，补查的题目里写明“报告里有的不用再查”。"""
    llm = DeepLLM()
    gc, ob = _setup(cfg, brain, llm)
    gc._deep_save(GROUP, {"ts": time.time() - 3600, "goal": "某模型 X9 的社区评价", "question": "X9 怎么样", "asker": "小王",
                          "report": {"title": "X9 的评价", "verdict": "写代码变好", "summary": ["榜单 83.3 分"],
                                     "sections": [], "unknowns": [], "sources": []}, "seconds": 300, "pages": 6})
    _run(gc, _msg(FRIEND, "小王", "@你 x9 现在多少钱", 1))
    goals = []

    async def research(gid, goal, depth, mentioned, **kw):
        goals.append((goal, depth))
        return "# 你刚在手机上查了一下：X9 的价格\n- 每百万输入 1 元"
    gc._agent_research = research
    llm.route = msg(calls=[call("research", goal="X9 现在的价格", depth="quick")])        # 路由只叫了再查，没叫用报告
    blk = asyncio.run(gc.agent_think(GROUP, True, "小王", 1))
    assert "认真查过的（报告还在" in blk and "榜单 83.3 分" in blk and "每百万输入 1 元" in blk
    assert goals and goals[0][1] == "quick" and "报告里已经有的不用再查" in goals[0][0] and "X9 的评价" in goals[0][0]
    goals.clear()
    _run(gc, _msg(FRIEND, "小王", "@你 今天深圳天气怎么样", 2))                              # 和那份报告没关系的：照旧
    llm.route = msg(calls=[call("research", goal="深圳今天的天气", depth="quick")])
    blk = asyncio.run(gc.agent_think(GROUP, True, "小王", 2))
    assert "认真查过的" not in blk and goals[0][0] == "深圳今天的天气"


def test_ask_then_nobody_answers_starts_with_what_we_have(cfg, brain, monkeypatch):
    """41.0 问了一句以后别干等：没人接 → 照现有的题目开查；他补了话（没叫到她）→ 带上那句开查；已经有人在查 → 不重复接。"""
    from aigroup.agent import deep
    monkeypatch.setattr(deep, "ASK_WAIT", 0)
    gc, ob = _setup(cfg, brain, DeepLLM())
    started = []

    async def fake_run(gid, goal, asker, question):
        started.append((goal, asker, question))
    gc.deep_run = fake_run
    asker = {"user_id": FRIEND, "name": "小王", "content": "帮我好好调研一下那个手机"}

    async def go(a):
        await gc.deep_ask_wait(GROUP, "调研某手机的口碑", a)
        await asyncio.sleep(0)
    asyncio.run(go(dict(asker)))
    assert started == [("调研某手机的口碑", "小王", "帮我好好调研一下那个手机")] and gc.db.get(gc._deep_day_key(GROUP)) == 1
    asyncio.run(go(dict(asker)))                                          # 手上已经有这个活：不再接一次
    assert len(started) == 1
    gc._deep_state().pop(GROUP, None)
    started.clear()

    async def go2():
        t = asyncio.ensure_future(gc.deep_ask_wait(GROUP, "调研某手机的口碑", dict(asker)))
        gc._record(GROUP, FRIEND, "小王", "就是那个 X200，预算三千", 77, ts=time.time() + 1)     # 他补了一句，没 @ 她
        await t
        await asyncio.sleep(0)
    monkeypatch.setattr(deep, "ASK_WAIT", 0.05)
    asyncio.run(go2())
    assert len(started) == 1 and "他补充：就是那个 X200，预算三千" in started[0][0] and "X200" in started[0][2]

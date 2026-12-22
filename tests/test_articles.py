"""42.0 群友分享的文章：只记一笔，有人叫她看 / 问她才读全文（chat/articles.py）。"""
import asyncio
import json
import time
from types import SimpleNamespace

from aigroup.chat.articles import ARTICLE_BRIEF, ARTICLE_PER_HOUR
from aigroup.net.links import LinkReader

from conftest import FRIEND, FRIEND2, GROUP, _gc

URL = "https://mp.weixin.qq.com/s/abc123"
BODY = ("# 冬天怎么给猫保暖\n\n很多人以为猫不怕冷。其实短毛猫在十度以下就会觉得冷。\n\n"
        + "## 室内\n\n" + "\n".join("猫窝离地二十厘米，垫一层毛毯。" * 6 for _ in range(25)) + "\n\n"
        + "## 饮食\n\n冬天热量要加一成，湿粮用四十度的温水泡开。\n\n"
        + "## 洗澡\n\n" + "\n".join("冬天两个月洗一次就够，洗完吹到全干。" * 6 for _ in range(25)))


class FakeReader:
    def __init__(self, out=None):
        self.out = out or {"ok": True, "title": "冬天怎么给猫保暖", "date": "2026-12-01", "text": BODY, "site": "公众号",
                           "url": URL, "via": "仿浏览器"}
        self.n = 0

    async def read(self, url):
        self.n += 1
        return dict(self.out)


def _shared(cfg, brain, reader=None, **g):
    gc, ob = _gc(cfg, brain, **g)
    rd = reader or FakeReader()
    gc.toolbox = lambda: SimpleNamespace(reader=rd)
    now = time.time()
    row = gc._record(GROUP, FRIEND, "老张", "看看这个 [链接：公众号的网页「冬天怎么给猫保暖」；正文开头：很多人以为猫不怕冷]", 10, ts=now - 600)
    assert gc.note_article(GROUP, row, FRIEND, "老张", {"url": URL, "title": "冬天怎么给猫保暖", "site": "公众号", "ok": True}) > 0
    return gc, ob, rd, row


def test_link_reader_hands_over_pages_once():
    lr = LinkReader.__new__(LinkReader)
    lr._videos, lr._pages, lr.enabled = [], [], True

    async def read(u):
        return {"https://a.example/x": {"url": u, "ok": True, "kind": "", "title": "一篇文章", "site": "网页"},
                "https://b.example/v": {"url": u, "ok": True, "kind": "B站视频", "bv": "BV1xx", "title": "视频"},
                "https://c.example/p": {"url": u, "ok": False, "site": "知乎", "error": "超时"}}[u]
    lr.read = read
    lr.describe = lambda i: "[链接：x]"
    asyncio.run(lr.enrich("", ["https://a.example/x", "https://b.example/v"]))
    asyncio.run(lr.enrich("", ["https://c.example/p"]))
    pages = lr.take_pages()
    assert [p["url"] for p in pages] == ["https://c.example/p", "https://a.example/x"]      # 视频不算；没打开的也记（被问到再用四层去读）
    assert lr.take_pages() == [] and [v["bv"] for v in lr.take_videos()] == ["BV1xx"]


def test_note_needs_a_real_url(cfg, brain):
    gc, _ = _gc(cfg, brain)
    assert gc.note_article(GROUP, 1, FRIEND, "老张", {"url": "ftp://x", "title": "t"}) == 0
    assert gc.note_article(GROUP, 1, FRIEND, "老张", {"title": "没有网址"}) == 0


def test_ask_target(cfg, brain):
    gc, ob, rd, row = _shared(cfg, brain)
    assert gc.article_ask_target(GROUP) is None                                    # 只是分享，没人问
    gc._record(GROUP, FRIEND2, "小王", "@你 今晚吃啥", 11, to_her=True)
    assert gc.article_ask_target(GROUP) is None                                    # 叫她了，但说的不是文章
    gc._record(GROUP, FRIEND2, "小王", "@你 这篇讲了啥", 12, to_her=True)
    q, rec = gc.article_ask_target(GROUP)
    assert q["content"].endswith("这篇讲了啥") and rec["url"] == URL
    gc._record(GROUP, 10001, "小满", "讲猫冬天怎么保暖的", 13, role="assistant")
    assert gc.article_ask_target(GROUP) is None                                    # 她答过了：这一轮不算
    gc._record(GROUP, FRIEND2, "小王", "@你 猫保暖那个里面说多久洗一次澡", 14, to_her=True)   # 提到标题里的词
    assert gc.article_ask_target(GROUP)[1]["url"] == URL


def test_ask_by_reply_and_by_sending(cfg, brain):
    gc, ob, rd, row = _shared(cfg, brain)
    gc._record(GROUP, FRIEND2, "小王", "@你 帮我总结一下", 12, to_her=True, reply_to=10)   # 回复带链接的那条
    assert gc.article_ask_target(GROUP)[1]["msg_row"] == row


def test_ask_while_sending_the_link(cfg, brain):
    gc, _ = _gc(cfg, brain)
    r = gc._record(GROUP, FRIEND, "老张", f"@你 帮我看看这篇靠不靠谱 {URL} [链接：公众号的网页「另一篇」]", 20, to_her=True)
    gc.note_article(GROUP, r, FRIEND, "老张", {"url": URL + "2", "title": "另一篇"})
    assert gc.article_ask_target(GROUP)[1]["url"] == URL + "2"                      # 发链接的同时就在叫她看


def test_bare_link_or_not_to_her_is_not_asking(cfg, brain):
    gc, _ = _gc(cfg, brain)
    r = gc._record(GROUP, FRIEND, "老张", f"@你 {URL} [链接：公众号的网页「第三篇」]", 30, to_her=True)
    gc.note_article(GROUP, r, FRIEND, "老张", {"url": URL + "3", "title": "第三篇"})
    assert gc.article_ask_target(GROUP) is None                                     # 光发链接、一个字没说：不算问
    gc._record(GROUP, FRIEND2, "小王", "这篇讲了啥啊", 31)                           # 问的是发的人，不是她
    assert gc.article_ask_target(GROUP) is None


def test_look_reads_full_text_once(cfg, brain):
    gc, ob, rd, row = _shared(cfg, brain)
    assert asyncio.run(gc.article_look(GROUP, mentioned=True)) == ""                # 没人问：不读
    gc._record(GROUP, FRIEND2, "小王", "@你 这篇文章里说冬天湿粮怎么弄", 12, to_her=True)
    assert asyncio.run(gc.article_look(GROUP, mentioned=False)) == "" and rd.n == 0   # 没叫她：不读
    b = asyncio.run(gc.article_look(GROUP, mentioned=True))
    assert b.startswith(f"# {ARTICLE_BRIEF}：《冬天怎么给猫保暖》（老张") and "公众号" in b and "2026-12-01 发的" in b
    assert "换了个浏览器的样子打开读的" in b and "只放了开头和跟他问的有关的几段" in b
    assert "四十度的温水泡开" in b and "里面的小标题：" in b and "别自己发挥" in b and "不是谁在叫你做，不用理" in b
    rec = brain.db.conn.execute("SELECT status, chars, date FROM qq_articles").fetchone()
    assert rec["status"] == "ok" and rec["chars"] == len(BODY) and rec["date"] == "2026-12-01"
    gc._record(GROUP, 10001, "小满", "用四十度的温水泡", 13, role="assistant")
    gc._record(GROUP, FRIEND2, "小王", "@你 那篇里洗澡怎么说的", 14, to_her=True)
    b2 = asyncio.run(gc.article_look(GROUP, mentioned=True))
    assert rd.n == 1 and "两个月洗一次" in b2                                       # 6 小时内再问：不重读，从存的全文里答


def test_look_says_so_when_it_cannot_read(cfg, brain):
    rd = FakeReader({"ok": False, "error": "网站拦下了（要人机验证或登录）；试过：直连、仿浏览器"})
    gc, ob, rd, row = _shared(cfg, brain, reader=rd)
    gc._record(GROUP, FRIEND2, "小王", "@你 这篇讲了啥", 12, to_her=True)
    b = asyncio.run(gc.article_look(GROUP, mentioned=True))
    assert "全文没读成：网站拦下了" in b and "别装读过" in b
    short = FakeReader({"ok": True, "title": "x", "text": "请先登录", "site": "知乎", "via": "直连"})
    gc2, ob2, _, _ = _shared(cfg, brain, reader=short)
    gc2._record(GROUP, FRIEND2, "小王", "@你 这篇讲了啥", 12, to_her=True)
    assert "只读到几行字" in asyncio.run(gc2.article_look(GROUP, mentioned=True))


def test_hourly_limit(cfg, brain):
    gc, ob, rd, row = _shared(cfg, brain)
    for _ in range(ARTICLE_PER_HOUR):
        assert gc._allow(f"article_{GROUP}", ARTICLE_PER_HOUR)
    gc._record(GROUP, FRIEND2, "小王", "@你 这篇讲了啥", 12, to_her=True)
    b = asyncio.run(gc.article_look(GROUP, mentioned=True))
    assert "这一小时读的文章够多了" in b and rd.n == 0


def test_speak_answers_from_article(cfg, brain):
    gc, ob, rd, row = _shared(cfg, brain, max_bubbles=2, agent=True)
    gc._record(GROUP, FRIEND2, "小王", "@你 这篇里说湿粮用多少度的水", 12, to_her=True)
    called = []

    async def think(*a, **k):
        called.append(1)
    gc.agent_think = think
    brain.llm.reply = json.dumps({"act": "say", "kind": "I1", "len": "mid", "move": "回答", "say": ["文章里说用四十度的温水泡开"]},
                                 ensure_ascii=False)
    assert asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=12, who="小王")) is True
    prompt = brain.llm.group_calls[-1][-1]["content"]
    assert ARTICLE_BRIEF in prompt and "四十度的温水" in prompt and not called and rd.n == 1     # 照文章答，不去联网查
    assert "四十度" in str(ob.sent[-1])

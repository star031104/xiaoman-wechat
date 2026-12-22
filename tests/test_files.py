"""41.0 看文件：被叫到才打开（chat/files.py）、读文件里的字（net/docread.py）、从微信本地目录取文件（wechat/bot.fetch_file）。"""
import asyncio
import io
import json
import time
import types
import zipfile

import pytest

from aigroup.chat.files import FILE_BRIEF, UNREAD, file_line
from aigroup.net import docread

from conftest import FRIEND, FRIEND2, GROUP, _gc, _run


# ---------------- 读文件里的字 ----------------
def _docx(paras):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("word/document.xml", '<w:document><w:body>' + "".join(
            f'<w:p><w:r><w:t xml:space="preserve">{p}</w:t></w:r></w:p>' for p in paras) + "</w:body></w:document>")
    return b.getvalue()


def _pptx(slides):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for i, lines in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", "<p:sld>" + "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in lines) + "</p:sld>")
    return b.getvalue()


def test_kind_of():
    assert docread.kind_of("笔记.md") == "text" and docread.kind_of("a.PY") == "text"
    assert docread.kind_of("报告.docx") == "docx" and docread.kind_of("x.pptx") == "pptx" and docread.kind_of("x.PDF") == "pdf"
    assert docread.kind_of("老文档.doc") == "ocr" and docread.kind_of("扫描.jpg") == "ocr"
    assert docread.kind_of("歌.mp3") == "" and docread.what_is("歌.mp3") == "音频" and docread.what_is("x.zip") == "压缩包"
    assert docread.kind_of("没后缀") == "" and docread.what_is("x.abc") == "这种文件"


def test_read_text_docx_pptx():
    r = docread.read_local("a.md", "# 标题\n正文第一段".encode("utf-8"))
    assert r["text"].startswith("# 标题") and r["pages"] == 0 and r["how"] == "本机读的"
    assert "中文" in docread.read_local("a.txt", "中文内容".encode("gb18030"))["text"]
    r = docread.read_local("a.docx", _docx(["第一段 A &amp; B", "第二段"]))
    assert r["text"] == "第一段 A & B\n第二段"
    r = docread.read_local("a.pptx", _pptx([["封面", "副标题"], ["第二页的要点"]] + [[f"第 {i} 页"] for i in range(3, 60)]), max_pages=40)
    assert r["text"].startswith("【第 1 页】封面 / 副标题\n【第 2 页】第二页的要点") and r["pages"] == 59 and r["seen"] == 40
    assert "【第 41 页】" not in r["text"]
    assert docread.read_local("坏的.docx", b"not a zip") is None
    assert docread.read_local("a.doc", b"\xd0\xcf\x11\xe0") is None           # 老格式：本机读不了，交给 OCR


def test_read_pdf_text_layer_and_scanned():
    pytest.importorskip("pypdf")
    rl = pytest.importorskip("reportlab.pdfgen.canvas")
    b = io.BytesIO()
    c = rl.Canvas(b)
    for i in range(3):
        c.drawString(72, 720, f"Page {i + 1}: quarterly revenue was {1200 + i} thousand, up from last year by a clear margin.")
        c.showPage()
    c.save()
    r = docread.read_local("r.pdf", b.getvalue(), max_pages=2)
    assert r["pages"] == 3 and r["seen"] == 2 and "【第 1 页】Page 1" in r["text"] and "Page 3" not in r["text"]
    assert docread.pdf_pages(b.getvalue()) == 3
    head = docread.pdf_head(b.getvalue(), 2)
    assert docread.pdf_pages(head) == 2
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(width=200, height=200)
    blank = io.BytesIO()
    w.write(blank)
    assert docread.read_local("scan.pdf", blank.getvalue()) is None           # 没有文字层：交给 OCR


def test_pick_and_outline():
    text = "# 总则\n" + "开头的话。" * 200 + "\n## 报销\n差旅报销每天上限 300 元，需要发票。\n" + "别的内容。\n" * 400 + "## 请假\n年假 5 天。"
    shown, part = docread.pick(text, {"报销", "上限"}, budget=2000, head=600)
    assert part and "差旅报销每天上限 300 元" in shown and len(shown) < 2300 and shown.startswith("# 总则")
    assert docread.pick("很短", set())[0:2] == ("很短", False)
    shown, part = docread.pick(text, set(), budget=2000, head=600)            # 问的词对不上：后面均匀挑几段
    assert part and "……" in shown
    assert docread.outline(text) == ["总则", "报销", "请假"]
    assert docread.outline("一、背景\n这是很长很长的一行正文不是标题不是标题不是标题不是标题不是标题不是标题不是标题不是标题\n2. 方法\n第三章 结论") == \
        ["一、背景", "2. 方法", "第三章 结论"]


def test_deepseek_ocr_request_and_errors(monkeypatch):
    import httpx
    seen = {}

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._b = code, body

        def json(self):
            return self._b

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, data=None, files=None):
            seen.update(url=url, auth=headers["Authorization"], data=data, fname=files["file"][0])
            return seen["resp"]
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    seen["resp"] = Resp(200, {"page_count": 2, "pages": [{"index": 0, "text": "第一页的字"}, {"index": 1, "text": "第二页的字"}]})
    r = asyncio.run(docread.deepseek_ocr("目录/扫描件.pdf", b"%PDF", "sk-x"))
    assert seen["url"].endswith("/v1/tools/ocr") and seen["auth"] == "Bearer sk-x" and seen["data"] == {"purpose": "text_recognition"}
    assert seen["fname"] == "扫描件.pdf"                                       # 只带文件名，不带目录
    assert r["text"] == "【第 1 页】第一页的字\n【第 2 页】第二页的字" and r["pages"] == 2 and r["how"] == "OCR 认的" and r["usd"] > 0
    seen["resp"] = Resp(200, {"error": {"message": "OCR did not finish in time"}})      # 状态码 200 也可能是出错
    with pytest.raises(RuntimeError, match="did not finish"):
        asyncio.run(docread.deepseek_ocr("a.pdf", b"x", "k"))
    seen["resp"] = Resp(413, {"error": {"message": "file too large"}})
    with pytest.raises(RuntimeError, match="413"):
        asyncio.run(docread.deepseek_ocr("a.pdf", b"x", "k"))


# ---------------- 微信本地的文件在哪 ----------------
def test_fetch_file_finds_in_month_dir(tmp_path):
    from aigroup.wechat.bot import WeChatBot
    ts = time.mktime((2026, 11, 27, 13, 51, 0, 0, 0, -1))
    d = tmp_path / "msg" / "file" / "2026-11"
    d.mkdir(parents=True)
    (d / "报告.pdf").write_bytes(b"old")
    (d / "报告(1).pdf").write_bytes(b"new")
    import os
    os.utime(d / "报告.pdf", (ts - 86400 * 5, ts - 86400 * 5))
    os.utime(d / "报告(1).pdf", (ts + 3, ts + 3))
    (d / "别的.pdf").write_bytes(b"x")
    bot = types.SimpleNamespace(data=types.SimpleNamespace(account_dir=tmp_path))
    got = asyncio.run(WeChatBot.fetch_file(bot, f"wxfile:{ts}:报告.pdf", wait=0))
    assert got.endswith("报告(1).pdf")                                         # 重名的：挑时间离这条消息最近的
    assert asyncio.run(WeChatBot.fetch_file(bot, f"wxfile:{ts}:没有这个.pdf", wait=0)) == ""
    assert asyncio.run(WeChatBot.fetch_file(bot, f"wxfile:{ts}:../../etc/passwd", wait=0)) == ""     # 不许带目录往外走
    assert asyncio.run(WeChatBot.fetch_file(bot, "wxfile:坏的", wait=0)) == ""


# ---------------- 被叫到才打开 ----------------
def _file_ev(mid, name="周报.md", uid=FRIEND, who="老张", url="wxfile:1:周报.md", size=1000):
    return {"post_type": "message", "message_type": "group", "group_id": GROUP, "user_id": uid, "message_id": mid,
            "sender": {"card": who}, "message": [{"type": "file", "data": {"name": name, "url": url, "size": size}}]}


def _with_file(cfg, brain, tmp_path, name="周报.md", body="# 本周\n完成了登录页改版，延期 2 天。\n# 下周\n做支付。", **g):
    gc, ob = _gc(cfg, brain, **g)
    p = tmp_path / name
    p.write_bytes(body if isinstance(body, bytes) else body.encode("utf-8"))

    async def fetch_file(url, wait=8.0):
        return str(p) if p.exists() else ""
    ob.fetch_file = fetch_file
    _run(gc, _file_ev(11, name=name, url=f"wxfile:1:{name}", size=p.stat().st_size))
    return gc, ob, p


def test_file_message_is_noted_not_read(cfg, brain, tmp_path):
    gc, ob, p = _with_file(cfg, brain, tmp_path)
    row = brain.db.conn.execute("SELECT id, content FROM qq_group_messages ORDER BY id DESC LIMIT 1").fetchone()
    assert row["content"] == f"[文件:周报.md{UNREAD}]"
    rec = gc.file_record(GROUP, row["id"])
    assert rec["status"] == "new" and rec["name"] == "周报.md" and rec["text"] == ""
    assert asyncio.run(gc.file_look(GROUP, mentioned=False)) == ""             # 没人叫她：不看
    assert gc.file_ask_target(GROUP) is None                                   # 也没人问
    # 没打开却说看过：规则拦
    assert "没打开看" in gc._link_unopened(GROUP, "我看了下，这份写得挺清楚", time.time())


def test_called_to_read_file(cfg, brain, tmp_path):
    gc, ob, p = _with_file(cfg, brain, tmp_path)
    gc._record(GROUP, FRIEND2, "小王", "@你 帮我看看这个文件讲了啥", 12, to_her=True)
    block = asyncio.run(gc.file_look(GROUP, mentioned=True))
    assert block.startswith(f"# {FILE_BRIEF}：《周报.md》（老张") and "完成了登录页改版，延期 2 天" in block
    assert "个字；本机读的。下面是全文" in block and "没看到的页" not in block
    row = brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE content LIKE '[文件:%'").fetchone()
    assert row["content"].startswith("[文件:周报.md（你打开看过，") and "开头是「# 本周" in row["content"]
    p.unlink()                                                                # 读过的存着：文件没了再问也答得上
    gc._record(GROUP, FRIEND2, "小王", "@你 周报里下周做什么", 13, to_her=True)
    assert "做支付" in asyncio.run(gc.file_look(GROUP, mentioned=True))


def test_reply_to_file_is_the_target(cfg, brain, tmp_path):
    gc, ob, p = _with_file(cfg, brain, tmp_path)
    _run(gc, _file_ev(21, name="别的.md", url="wxfile:1:别的.md"))             # 后来又发了一个：回复的是哪个就是哪个
    gc._record(GROUP, FRIEND2, "小王", "[回复别人的「[文件:周报.md（你没打开看）]」] @你 延期了几天", 22, to_her=True, reply_to=11)
    q, rec = gc.file_ask_target(GROUP)
    assert rec["name"] == "周报.md"
    gc._record(GROUP, 10001, "小满", "延期 2 天", 23, role="assistant")
    gc._record(GROUP, FRIEND2, "小王", "@你 中午吃啥", 24, to_her=True)        # 没提文件：不是在问文件
    assert gc.file_ask_target(GROUP) is None


def test_unsupported_too_big_and_missing(cfg, brain, tmp_path):
    gc, ob, p = _with_file(cfg, brain, tmp_path, name="歌.mp3", body=b"ID3")
    gc._record(GROUP, FRIEND2, "小王", "@你 听听这个文件", 12, to_her=True)
    b = asyncio.run(gc.file_look(GROUP, mentioned=True))
    assert "没看成：是个音频，你打不开这种" in b and "别装看过" in b
    gc._record(GROUP, 10001, "小满", "这个我听不了", 13, role="assistant")       # 她回过了：下面是新的一批


def test_too_big(cfg, brain, tmp_path, monkeypatch):
    monkeypatch.setattr("aigroup.chat.files.FILE_MAX_MB", 0.001)
    gc, ob, p = _with_file(cfg, brain, tmp_path, name="大文件.md", body="x" * 3000)
    gc._record(GROUP, FRIEND2, "小王", "@你 看看这个文档", 12, to_her=True)
    assert "太大了" in asyncio.run(gc.file_look(GROUP, mentioned=True))


def test_not_downloaded_yet(cfg, brain, tmp_path):
    gc, ob, p = _with_file(cfg, brain, tmp_path, name="没下完.md")
    p.unlink()
    gc._record(GROUP, FRIEND2, "小王", "@你 看看这个文档", 12, to_her=True)
    assert "文件还没下到本地" in asyncio.run(gc.file_look(GROUP, mentioned=True))


def test_scanned_pdf_goes_to_ocr_and_counts_cost(cfg, brain, tmp_path, monkeypatch):
    gc, ob, p = _with_file(cfg, brain, tmp_path, name="扫描件.doc", body=b"\xd0\xcf\x11\xe0binary")
    costs = []
    brain.llm.profiles = {"ds": types.SimpleNamespace(is_deepseek=True, client=types.SimpleNamespace(api_key="sk-x"))}
    brain.llm.budget = types.SimpleNamespace(check=lambda *a: None)
    brain.llm.stats = lambda: {"usd": 0}
    brain.llm._today = lambda: "2026-12-22"
    brain.llm.add_cost = lambda usd, what="x": costs.append((round(usd, 6), what))

    async def fake_ocr(name, data, key, **kw):
        assert key == "sk-x" and name == "扫描件.doc"
        return {"text": "【第 1 页】合同第一条\n【第 2 页】违约金 5000 元", "pages": 2, "seen": 2, "how": "OCR 认的", "usd": 0.000417}
    monkeypatch.setattr(docread, "deepseek_ocr", fake_ocr)
    gc._record(GROUP, FRIEND2, "小王", "@你 这份文件里违约金多少", 12, to_her=True)
    b = asyncio.run(gc.file_look(GROUP, mentioned=True))
    assert "一共 2 页，都看了；OCR 认的" in b and "违约金 5000 元" in b and "认出来的字可能有错" in b
    assert costs == [(0.000417, "ocr_pages")]


def test_ocr_switch_off(cfg, brain, tmp_path):
    gc, ob, p = _with_file(cfg, brain, tmp_path, name="扫描件2.doc", body=b"\xd0\xcf", file_ocr=False)
    gc._record(GROUP, FRIEND2, "小王", "@你 这份文件讲了啥", 12, to_her=True)
    assert "OCR 关着" in asyncio.run(gc.file_look(GROUP, mentioned=True))


def test_file_line():
    assert file_line("a.pdf") == f"[文件:a.pdf{UNREAD}]"
    assert file_line("a.pdf", {"status": "ok", "pages": 12, "seen": 12, "text": "【第 1 页】 年度  总结"}) == \
        "[文件:a.pdf（你打开看过，12 页，开头是「年度 总结」）]"
    assert file_line("a.mp3", {"status": "skip", "how": "是个音频，你打不开这种"}).startswith("[文件:a.mp3（你没打开看：是个音频")


def test_speak_answers_from_file(cfg, brain, tmp_path):
    gc, ob, p = _with_file(cfg, brain, tmp_path, max_bubbles=2, agent=True)
    gc._record(GROUP, FRIEND2, "小王", "@你 帮我看看这个文件，延期了几天", 12, to_her=True)
    called = []

    async def think(*a, **k):
        called.append(1)
    gc.agent_think = think
    brain.llm.reply = json.dumps({"act": "say", "kind": "I1", "len": "mid", "move": "回答", "say": ["登录页改版延期了 2 天"]},
                                 ensure_ascii=False)
    assert asyncio.run(gc.speak(GROUP, mentioned=True, owner_spoke=False, trigger=12, who="小王")) is True
    prompt = brain.llm.group_calls[-1][-1]["content"]
    assert FILE_BRIEF in prompt and "延期 2 天" in prompt and not called
    assert "延期了 2 天" in str(ob.sent[-1])

"""43.0 功能演练（scripts/feature_drill.py）查出来的几样：单个函数都测过，可线没接上，真走一遍才知道。"""
import json

from conftest import FRIEND, FRIEND2, GROUP, ROOT, _gc, _msg, _run

from aigroup.chat.restraint import unsourced_prices


# ---------------- 别理我：以前没有一个地方叫 opt_signal ----------------
def test_leave_me_alone_works_from_the_group(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _run(gc, _msg(FRIEND, "小王", "小满别理我", 1))
    assert gc.opted_out(GROUP, FRIEND) and not gc.opted_out(GROUP, FRIEND2)
    _run(gc, _msg(FRIEND, "小王", "小满理我", 2))
    assert not gc.opted_out(GROUP, FRIEND)


def test_leave_me_alone_said_to_someone_else_does_not_count(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _run(gc, _msg(FRIEND, "小王", "老张你别理我，我瞎说的", 1))
    assert not gc.opted_out(GROUP, FRIEND)


def test_leave_me_alone_while_she_was_offline(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc.heard(GROUP, FRIEND, "小满别理我", True, live=False)               # 补消息时也听
    assert gc.opted_out(GROUP, FRIEND)


# ---------------- 文件里写着的数，她敢报 ----------------
def test_prices_written_in_the_file_count_as_a_source(cfg, brain):
    assert unsourced_prices("场地费一场 1260 元", "Court fee per session: 1260 yuan") == []
    assert unsourced_prices("一共 1260 块", "合计 1,260 元") == [] and unsourced_prices("九十九美元，折成 700 块", "$99") == ["700 块"]
    gc, _ = _gc(cfg, brain)
    web = "你打开了群里的文件《报价单.xlsx》\n| 项目 | 单价 |\n| 羽毛球 | 128 |"
    assert not gc._price_src(GROUP, "羽毛球一桶 128 块", web)               # 表格里的单价常常不带“元”
    assert gc._price_src(GROUP, "羽毛球一桶 158 块", web)                   # 表里没有的照旧拦
    assert gc._price_src(GROUP, "羽毛球一桶 128 块", "")


# ---------------- 发完文件接着就问，没说“文件”两个字 ----------------
def _file(uid, name, mid):
    return {"post_type": "message", "message_type": "group", "group_id": GROUP, "user_id": uid, "message_id": mid, "sender": {"card": "小王"},
            "message": [{"type": "file", "data": {"name": name, "url": f"wxfile:0:{name}", "size": 60}}]}


def _files(gc, tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")

    async def fetch_file(url, wait=0):
        return str(tmp_path / url.split(":", 2)[2])
    gc.ob.fetch_file = fetch_file


def test_question_right_after_a_file_is_about_the_file(cfg, brain, tmp_path):
    gc, _ = _gc(cfg, brain)
    _files(gc, tmp_path, "报名.csv", "城市,报名,到场\n杭州,128,97\n成都,86,71\n")
    _run(gc, _file(FRIEND, "报名.csv", 1), _msg(FRIEND, "小王", "杭州那场到场多少人", 2, at=True))
    asked = "\n".join(json.dumps(m, ensure_ascii=False) for m in brain.llm.group_calls[-1])
    assert "杭州,128,97" in asked
    _run(gc, _msg(FRIEND, "小王", "那成都呢", 3, at=True))                    # 接着问下一个，也还是在问它
    assert "成都,86,71" in json.dumps(brain.llm.group_calls[-1], ensure_ascii=False)


def test_question_about_something_else_leaves_the_file_out(cfg, brain, tmp_path):
    gc, _ = _gc(cfg, brain)
    _files(gc, tmp_path, "报名.csv", "城市,报名,到场\n杭州,128,97\n")
    _run(gc, _file(FRIEND, "报名.csv", 1), _msg(FRIEND, "小王", "晚上吃啥", 2, at=True))
    assert "杭州,128,97" not in json.dumps(brain.llm.group_calls[-1], ensure_ascii=False)
    assert gc.db.conn.execute("SELECT status FROM qq_files").fetchone()["status"] == "new"      # 对不上就当没打开过
    _run(gc, _msg(FRIEND2, "老张", "杭州今天冷不冷啊", 3, at=True))          # 别人问的：不是在问他发的文件
    assert "杭州,128,97" not in json.dumps(brain.llm.group_calls[-1], ensure_ascii=False)


# ---------------- 再有一根线断了，这里先红 ----------------
ALLOWED = {
    "four": "周报的取数脚本（电脑上的 week.py）在用", "structure_problems": "注入演练的结构检查，测试里跑", "encrypt_page": "测试里造微信的加密页",
    "_aes_cbc_encrypt": "同上"}


def test_nothing_is_written_and_tested_but_never_called():
    """从入口走一遍，走不到的方法一个都不许有（“别理我”就是这么丢的：函数在、测试在，没人叫它）。真有理由留着的写进 ALLOWED。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("reach", ROOT / "scripts" / "reach.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    got = {n.split()[-1] for n in m.unreachable(ROOT)}
    assert got <= set(ALLOWED), f"没有一个地方叫得到：{sorted(got - set(ALLOWED))}"
    assert set(ALLOWED) <= got, f"已经有人叫了，从 ALLOWED 里拿掉：{sorted(set(ALLOWED) - got)}"


# ---------------- 先后发过几样：没点名的，指的是最近那一样 ----------------
def test_what_they_point_at_is_the_latest_thing_shared(cfg, brain):
    import time
    gc, _ = _gc(cfg, brain)
    now = time.time()
    gc.note_file(GROUP, 1, FRIEND, "小王", {"name": "报名.csv"})
    gc.db.conn.execute("UPDATE qq_files SET ts=?", (now - 3000,))
    assert gc.shared_kind(GROUP, "里面写了啥") == "file"
    gc.note_article(GROUP, 2, FRIEND, "小王", {"url": "https://example.com/a", "title": "小事"})
    gc.db.conn.execute("UPDATE qq_articles SET ts=?", (now - 1200,))
    assert gc.shared_kind(GROUP, "里面写了啥") == "article" and gc.shared_kind(GROUP, "那个文件里写了啥") == "file"
    gc.db.set(f"qq_videos_{GROUP}", [{"ts": now - 30, "bv": "BV1", "title": "x", "block": "x"}])
    assert gc.shared_kind(GROUP, "中间那段写了什么字没") == "video" and gc.shared_kind(GROUP, "那篇文章里写了啥") == "article"


def test_question_about_the_clip_does_not_open_an_old_article(cfg, brain):
    """看完视频追问“中间那段画面上是啥，写了什么字没”：以前会去翻开几小时前分享的一篇文章（“写了”算在问文章）。"""
    import time
    gc, _ = _gc(cfg, brain)
    link = gc._record(GROUP, FRIEND2, "老张", "[链接：《小事》]", 4)
    gc.note_article(GROUP, link, FRIEND2, "老张", {"url": "https://example.com/a", "title": "小事"})
    gc.db.set(f"qq_videos_{GROUP}", [{"ts": time.time(), "bv": "BV1", "title": "x", "block": "x"}])
    rid = gc._record(GROUP, FRIEND, "小王", "@你 中间那段画面上是啥，写了什么字没", 5)
    gc.db.conn.execute("UPDATE qq_group_messages SET to_her=1 WHERE id=?", (rid,))
    assert gc.article_ask_target(GROUP) is None
    rid = gc._record(GROUP, FRIEND, "小王", "@你 刚才那篇文章里怎么说的", 6)
    gc.db.conn.execute("UPDATE qq_group_messages SET to_her=1 WHERE id=?", (rid,))
    assert gc.article_ask_target(GROUP)[1]["url"] == "https://example.com/a"


# ---------------- 她看图认出来的号码，不当成编的 ----------------
def test_numbers_she_was_shown_are_not_made_up(cfg, brain):
    """问长截图最下面那行，她回去细看认出了号码；数字检查只认资料和聊天，把带号码的那句删了，剩一句“九点前取”。"""
    import asyncio
    gc, _ = _gc(cfg, brain)
    said, web = ["号码是 7-3082", "九点前取"], "# 资料\n明天 14 度"
    shown = [{"role": "system", "content": "人设 5-5555"}, {"role": "user", "content": "- 有人问「号码多少」，你又放大细看了一次：7-3082，九点前取走"}]
    check = lambda b: asyncio.run(gc._check_numbers(GROUP, b, web, shown, "", True, False))      # noqa: E731
    assert check(said) == said
    assert check(["号码是 6-1111", "九点前取"]) == ["九点前取"]                   # 哪儿都没有的照旧删
    assert check(["号码是 5-5555", "九点前取"]) == ["九点前取"]                   # 人设里的不算出处


def test_clip_length_when_the_header_does_not_know(tmp_path):
    """边转边写的 WAV（ffmpeg 往管道里写）头里没有真长度：以前 4 秒的语音写成“89478 秒”。"""
    import io
    import wave

    from aigroup.net.voice import wav_seconds
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\0\0" * 24000 * 4)
    x = bytearray(b.getvalue())
    assert round(wav_seconds(bytes(x))) == 4
    x[40:44] = b"\xff\xff\xff\xff"                                           # data 块的长度：不知道
    assert round(wav_seconds(bytes(x))) == 4


# ---------------- 仓库里落下的一个空库，不能当成她的库 ----------------
def test_a_stray_database_in_the_code_folder_is_ignored(tmp_path):
    """服务器上跑过的一个脚本在代码目录里落下了 data/group.db：新的家还没有库的时候，打开的就成了它（发版闸门上整套测试写到同一个文件里）。"""
    from aigroup.core.config import Cfg, resolve
    code, home = tmp_path / "code", tmp_path / "home"
    for d in (code / "data", code / "persona", home):
        d.mkdir(parents=True)
    (code / "data" / "group.db").write_bytes(b"x")
    (code / "persona" / "template.md").write_text("x", encoding="utf-8")
    cfg = Cfg({"root": home, "code": code})
    assert resolve(cfg, "data/group.db") == home / "data" / "group.db"
    assert resolve(cfg, "persona/template.md") == code / "persona" / "template.md"      # 自带的模板照旧从仓库里找


# ---------------- 演练走通的，要记到台账里的那一项上 ----------------
def test_every_drill_is_a_line_in_the_ledger():
    """叫停那一样在演练里叫 stop、台账里叫 control：走通了，“记进台账”记到一个没有的名字上，那一行一直空着。"""
    import importlib.util

    from aigroup.eval.usage import FEATURES
    spec = importlib.util.spec_from_file_location("feature_drill", ROOT / "scripts" / "feature_drill.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    ids = {f.id for f in FEATURES}
    used = {*m.ITEMS, *m.COUNTED, *m.NEEDS, *m.ALSO, *(x for v in m.ALSO.values() for x in v)}
    assert used <= ids, f"台账里没有这几项：{sorted(used - ids)}"
    assert all(hasattr(m.Drill, k) for k in m.ITEMS)


def test_the_two_by_name_drills_run(cfg, brain):
    """45.0 点了名才走的两样（图没看完就问、她说要帮忙他应了）：拿假模型走通一遍，免得上了服务器才发现演练自己是坏的。"""
    import asyncio
    import importlib.util
    from types import SimpleNamespace

    from test_tools_and_reminders import ToolLLM, call, msg
    spec = importlib.util.spec_from_file_location("feature_drill", ROOT / "scripts" / "feature_drill.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    brain.llm = ToolLLM([msg(calls=[call("research", goal="杭州地铁边在租的房子", depth="deep")])], reply="翻到三套空着的")
    brain.llm.vision = True
    gc, ob = _gc(cfg, brain, see_images=True, agent=True, agent_filler=False, critic_mode="off")
    sent = []

    async def send_group(gid, segs, **_):
        sent.append(segs)
        return 900 + len(sent)

    async def see(url, who="群友", gid=None, uid=None, ctx=None, quick=False):
        await ob.fetch_image(url)
        return {"status": "ok", "line": "简笔画：草地上一座红房子", "info": {"kind": "照片", "gist": "红房子"}, "hash": "h", "ocr": "", "layout": [], "thumb": False, "model": ""}

    async def research(gid, goal, depth, mentioned, **kw):
        return f"# 你刚在手机上查了一下：{goal}\n- 甲小区有一套空着"
    ob.send_group, gc._see, gc._agent_research = send_group, see, research
    d = m.Drill(gc, GROUP, sent, SimpleNamespace())

    async def go():
        real = asyncio.sleep
        asyncio.sleep = lambda s, *a: real(s * 0.05, *a)        # 演练里真等的几秒，这里一起缩成二十分之一（先后不变）
        try:
            return await d.look(), await d.offer()
        finally:
            asyncio.sleep = real
    (ok1, note1), (ok2, note2) = asyncio.run(go())
    assert ok1, note1
    assert ok2, note2
    assert set(m.BY_NAME) == {"look", "offer"} and not set(m.BY_NAME) & set(m.ITEMS)

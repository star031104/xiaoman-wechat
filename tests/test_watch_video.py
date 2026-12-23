"""39.1 看视频：入口（卡片里的链接、B 站新短链、视频号卡片、没看成写回、补消息时也点开）+ 看得更准
（听写到秒、小拼图、长视频用剧情图、回看放宽）。都用假的网络和假的看图模型，不联网。"""
import asyncio
import io
import json
import shutil
import subprocess
import time

import httpx
import pytest
from conftest import FRIEND, GROUP, SELF, _gc, _msg, _run
from PIL import Image

BV = "BV1xx411c7mD"
CARD_VIDEO = ("<msg><appmsg><title>一个测试视频</title><des>UP主：某某\n播放：1.2万</des><type>4</type>"
              "<url>https://b23.tv/AbCd123</url><appinfo><appname>哔哩哔哩</appname></appinfo></appmsg></msg>")
CARD_WEAPP = ("<msg><appmsg><title>小程序里的视频</title><type>33</type>"
              "<url>https://mp.weixin.qq.com/mp/waerrpage?appid=wx1&amp;type=upgrade</url>"
              f"<weappinfo><pagepath><![CDATA[pages/video/video.html?bvid={BV}&share=1]]></pagepath></weappinfo></appmsg></msg>")
CARD_FINDER = ("<msg><appmsg><title>当前微信版本不支持展示该内容，请升级至最新版本。</title><type>51</type>"
               "<url>https://support.weixin.qq.com/update/</url><finderFeed><objectId>123456</objectId>"
               "<feedType>4</feedType><nickname>某个博主</nickname><desc>小猫学开门\n第二行 [方括号] #话题</desc>"
               "<mediaList><media><thumbUrl><![CDATA[https://wxapp.tc.qq.com/251/20304/stodownload?k=1&amp;t=2]]></thumbUrl>"
               "<videoPlayDuration>34</videoPlayDuration><url>http://wxapp.tc.qq.com/251/20302/stodownload?x=1</url>"
               "</media></mediaList></finderFeed></appmsg></msg>")


def _wx(raw, t=49):
    from aigroup.wechat.wxdb import WxMsg, fill
    m = WxMsg(chat="1@chatroom", local_id=1, server_id=1, seq=1, ts=1, type=t, sub=0, sender="wxid_a", raw=raw)
    fill(m)
    return m


def _jpg(w=640, h=360, color=(90, 120, 200)) -> bytes:
    b = io.BytesIO()
    Image.new("RGB", (w, h), color).save(b, "JPEG")
    return b.getvalue()


# ---------------- 入口 1：卡片里的链接 ----------------
def test_cards_keep_their_links():
    m = _wx(CARD_VIDEO)                                   # B 站 App 分享出来的是“视频分享”卡片（类型 4）：以前只留标题
    assert m.text == "[分享：一个测试视频]" and m.link == "https://b23.tv/AbCd123"
    m = _wx(CARD_WEAPP)                                   # 小程序没有网页地址：从页面路径里认 BV 号
    assert m.text == "[小程序：小程序里的视频]" and m.link == f"https://www.bilibili.com/video/{BV}"
    assert _wx("<msg><appmsg><title>随便</title><type>33</type><weappinfo><pagepath>pages/index</pagepath></weappinfo>"
               "</appmsg></msg>").link == ""
    m = _wx("<msg><appmsg><title>一篇文章</title><type>5</type><url>https://mp.weixin.qq.com/s/abc</url></appmsg></msg>")
    assert m.link == "https://mp.weixin.qq.com/s/abc"     # 链接卡片照旧


def test_finder_card_text_and_cover():
    from aigroup.wechat.wxdb import finder_with_cover
    m = _wx(CARD_FINDER)
    assert m.text == ("[分享：视频号「某个博主」的视频《小猫学开门 第二行 （方括号） #话题》，时长 0:34。"
                      "你只看到了卡片上的文案，没看过视频本身]")
    assert m.cover == "https://wxapp.tc.qq.com/251/20304/stodownload?k=1&t=2" and m.card_id == "123456" and not m.link
    assert m.text.count("[") == 1 and m.text.count("]") == 1                  # 里面不能再有方括号（下游按一对括号认）
    t = finder_with_cover(m.text, "一只猫扒着门把手「开门」。")
    assert "；封面：一只猫扒着门把手「开门」。你只看到了卡片上的文案和封面，没看过视频本身]" in t
    assert finder_with_cover("别的话", "x") == "别的话"
    old = _wx("<msg><appmsg><title>当前微信版本不支持展示该内容，请升级至最新版本。</title><type>51</type>"
              "<url>https://support.weixin.qq.com/update/</url></appmsg></msg>")
    assert "不支持展示" in old.text and not old.link and not old.cover       # 卡片里什么都没有：照旧，不拿升级页当链接


def test_bot_passes_link_and_cover(tmp_path, monkeypatch):
    from test_wechat import FRIEND_W, ROOM, _account, _bot

    from aigroup.onebot import flatten
    acc = _account(tmp_path)
    b = _bot(tmp_path, acc, monkeypatch)
    b._init_blocking()
    b.connected.set()
    b._poll_locked()
    acc.add_msg(ROOM, FRIEND_W, CARD_VIDEO, mtype=49)
    acc.add_msg(ROOM, FRIEND_W, CARD_FINDER, mtype=49)
    evs = [e for e in b._poll_locked() if e.get("post_type") == "message"]
    f1, f2 = flatten(evs[0]["message"], b.self_id), flatten(evs[1]["message"], b.self_id)
    assert f1.text == "[分享：一个测试视频] https://b23.tv/AbCd123" and not f1.covers
    assert f2.text.startswith("[分享：视频号「某个博主」") and "http" not in f2.text
    assert f2.covers == [("https://wxapp.tc.qq.com/251/20304/stodownload?k=1&t=2", "123456")]


# ---------------- 入口 2：B 站短链 ----------------
def _reader(cfg, monkeypatch, handler):
    from aigroup.net import links as L

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            kw.pop("proxy", None)
            super().__init__(transport=httpx.MockTransport(handler), **kw)

    async def public(url, proxy=None):
        return True
    monkeypatch.setattr(L.httpx, "AsyncClient", Client)
    monkeypatch.setattr(L, "is_public", public)
    return L.LinkReader(cfg)


def test_short_link_stops_at_bv(cfg, monkeypatch):
    """短链只读每一跳的 Location，认出 BV 号就停：视频网页一次都不读（机房的 IP 读它会被 412 拦）。"""
    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        host = req.url.host
        if host == "bili2233.cn":
            return httpx.Response(302, headers={"location": "https://b23.tv/xyz?share=1"})
        if host == "b23.tv":
            return httpx.Response(302, headers={"location": f"https://www.bilibili.com/video/{BV}?p=2&share=1"})
        if host == "api.bilibili.com":
            return httpx.Response(200, json={"data": {"title": "猫", "owner": {"name": "某UP"}, "duration": 95, "tname": "动物"}})
        return httpx.Response(412, text="<html>拦了</html>")
    lr = _reader(cfg, monkeypatch, handler)
    info = asyncio.run(lr.read("https://bili2233.cn/AbCdEf1"))
    assert info["ok"] and info["bv"] == BV and info["p"] == 2 and info["site"] == "B站" and info["duration"] == "1:35"
    assert not any("www.bilibili.com" in u for u in seen)
    assert "你正在点开看" in lr.describe(info)


def test_short_link_other_site_refused(cfg, monkeypatch):
    def handler(req: httpx.Request):
        if req.url.host == "b23.tv":
            return httpx.Response(302, headers={"location": "https://example.org/landing"})
        return httpx.Response(200, text="<html><title>别的网站</title></html>", headers={"content-type": "text/html"})
    lr = _reader(cfg, monkeypatch, handler)
    info = asyncio.run(lr.read("https://b23.tv/abc"))
    assert not info["ok"] and "别的网站" in info["error"] and "没打开" in lr.describe(info)


def test_bili_hosts_and_urls():
    from aigroup.net.links import BILI_HOSTS, find_links, host_in, site_name
    assert all(host_in(h, BILI_HOSTS) for h in ("www.bilibili.com", "b23.tv", "bili2233.cn", "bili22.cn", "m.bilibili.com"))
    assert not host_in("notbilibili.com", BILI_HOSTS) and not host_in("bilibili.com.example.org", BILI_HOSTS)
    assert site_name("bili2233.cn") == "B站" and site_name("b23.wtf") == "B站"
    assert find_links("《https://bili2233.cn/AbCdEf1》看这个") == ["https://bili2233.cn/AbCdEf1"]      # 书名号、引号不算网址的一部分
    assert find_links("他说“https://b23.tv/abc”") == ["https://b23.tv/abc"]


class FakeLinks:
    def __init__(self, desc="[链接：某站的网页「标题」；正文开头：正文]", videos=()):
        self.calls, self.desc, self.videos = [], desc, list(videos)

    async def enrich(self, text, extra=None):
        self.calls.append((text, list(extra or [])))
        return self.desc

    def take_videos(self):
        out, self.videos = self.videos, []
        return out


def test_links_not_read_from_quote_prefix(cfg, brain):
    """引用前缀里那半截网址不是他发的：不去读（以前读了只会“没打开”）。"""
    gc, ob = _gc(cfg, brain)
    gc.links = FakeLinks()
    _run(gc, _msg(FRIEND, "小王", "看这个 https://example.org/a/very/long/path/that/gets/cut", 1))
    assert len(gc.links.calls) == 1
    ev = _msg(FRIEND, "老张", "好的", 2)
    ev["message"].insert(0, {"type": "reply", "data": {"id": "1"}})
    _run(gc, ev)
    row = brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=2").fetchone()
    assert row["content"].startswith("[回复别人的「") and "http" in row["content"]
    assert len(gc.links.calls) == 1                                           # 第二条没有再去读链接


# ---------------- 入口 3：视频号封面 ----------------
def test_finder_cover_goes_into_message(cfg, brain):
    gc, ob = _gc(cfg, brain)
    brain.llm.vision = True
    seen = []

    async def see(url, who="群友", gid=None, uid=None, ctx=None, quick=False):
        seen.append((url, ctx))
        return {"status": "ok", "line": "照片：一只猫扒着门把手", "info": {"kind": "照片", "gist": "一只猫扒着门把手", "text": ["开门"]}}
    gc._see = see
    text = _wx(CARD_FINDER).text
    cover = ("https://wxapp.tc.qq.com/251/20304/stodownload?k=1", "123456")
    ev = _msg(FRIEND, "小王", text, 1)
    ev["message"].append({"type": "cover", "data": {"url": cover[0], "id": cover[1]}})
    _run(gc, ev)
    row = brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=1").fetchone()["content"]
    assert "；封面：一只猫扒着门把手「开门」。你只看到了卡片上的文案和封面，没看过视频本身]" in row
    assert "视频号视频的封面" in seen[0][1]
    assert asyncio.run(gc._look_cover(cover, "小王", GROUP)) == "一只猫扒着门把手「开门」" and len(seen) == 1   # 同一条只看一次
    assert asyncio.run(gc._look_cover(("https://example.org/x.jpg", "9"), "小王", GROUP)) == "" and len(seen) == 1   # 不是腾讯图床的不下
    from aigroup.chat.room import MEDIA_UNCLEAR, is_media_only
    assert is_media_only(row) and not MEDIA_UNCLEAR.search(row)


def test_finder_card_cannot_be_claimed_watched(cfg, brain):
    """视频号只有卡片：说“看了 / 视频里……”要被拦（走的是 31.2 那条“分享只有标题”的规则）。"""
    gc, ob = _gc(cfg, brain)
    gc._record(GROUP, FRIEND, "小王", _wx(CARD_FINDER).text, 1)
    assert gc._link_unopened(GROUP, "看了，视频里那只猫开门那下太好笑了", time.time())
    assert not gc._link_unopened(GROUP, "猫都会自己开门了", time.time())


# ---------------- 入口 4：看完 / 没看成写回那条消息 ----------------
PENDING_ROW = "[分享：猫] https://b23.tv/x [链接：B站视频《猫》（UP主 某UP，时长 1:35），简介：一只猫，你正在点开看]"


def test_pending_marker_is_one_string():
    from aigroup.chat.checks import PENDING_VIDEO
    from aigroup.net.links import VIDEO_PENDING
    assert PENDING_VIDEO == VIDEO_PENDING


def test_video_failed_is_written_back(cfg, brain):
    gc, ob = _gc(cfg, brain)

    async def boom(url, headers=None):
        raise RuntimeError("Client error '412 Precondition Failed'")
    gc.links.fetch_bytes = boom
    gc._record(GROUP, FRIEND, "小王", PENDING_ROW, 5)
    assert gc._video_pending(GROUP, "这视频不错", time.time())                # 还在看：不让评
    assert asyncio.run(gc.watch_video(GROUP, {"bv": BV, "title": "猫"}, to_her=True, who="小王", mid=5)) is None
    row = brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=5").fetchone()["content"]
    assert "你正在点开看" not in row and row.endswith("你点开没看成（B 站这会儿拦着不让看），只看到了标题和简介，没看过视频本身]")
    assert not gc._video_pending(GROUP, "这视频不错", time.time())            # 不再挂着“正在看”
    assert gc._link_unopened(GROUP, "看完了，挺好笑的", time.time())           # 没看成却说看了：拦
    assert not brain.llm.group_calls                                          # 没看成不说话


def test_video_done_is_written_back(cfg, brain):
    from test_bili import _fake_fetch
    gc, ob = _gc(cfg, brain)
    gc.links.fetch_bytes = _fake_fetch()

    async def js(messages, default=None, role="helper", **_):
        return {"gist": "博主试玩新剧本，造船出海", "points": ["03:10 船开不动"], "keys": ["禁忌岛"], "seen": "full"}
    brain.llm.json = js
    gc._record(GROUP, FRIEND, "小王", PENDING_ROW, 5)
    res = asyncio.run(gc.watch_video(GROUP, {"bv": BV, "title": "猫"}, to_her=True, who="小王", mid=5, quiet=True))
    row = brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=5").fetchone()["content"]
    assert res and row.endswith("你点开看过了，讲的是：博主试玩新剧本，造船出海]") and "你正在点开看" not in row
    assert not gc._link_unopened(GROUP, "看完了，造船那段笑死", time.time())
    assert not brain.llm.group_calls                                          # quiet：只看不说
    gc._record(GROUP, FRIEND, "老张", PENDING_ROW, 6)                         # 第二个人又发了一遍：用缓存，也要写回
    asyncio.run(gc.watch_video(GROUP, {"bv": BV, "title": "猫"}, mid=6))
    assert "你点开看过了" in brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=6").fetchone()["content"]


def test_video_mark_long_row_and_rate_limit(cfg, brain):
    gc, ob = _gc(cfg, brain)
    long_row = "[分享：猫] https://b23.tv/x [链接：B站视频《猫》（UP主 某UP），简介：" + "很长的简介" * 90 + "，你正在点开看]"
    gc._record(GROUP, FRIEND, "小王", long_row[:500], 7)                       # 存的时候就被截到 500 字：标记可能已经没了
    gc._record(GROUP, FRIEND, "小王", "[链接：B站视频《猫》（UP主 某UP），简介：" + "简介" * 232 + "，你正在点开看]", 8)
    assert gc._video_mark(GROUP, 8, "猫", why="网络没连上")
    row = brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=8").fetchone()["content"]
    assert len(row) <= 500 and row.endswith("没看过视频本身]") and "简介" not in row.replace("标题和简介", "")
    assert not gc._video_mark(GROUP, 999, "猫", why="x") and not gc._video_mark(GROUP, None, "猫", why="x")
    gc._record(GROUP, FRIEND, "小王", PENDING_ROW, 9)
    gc._actions["video"] = [time.time()] * 10                                 # 这一小时看够 10 个了
    assert asyncio.run(gc.watch_video(GROUP, {"bv": "BV1yy411c7mE", "title": "猫"}, mid=9)) is None
    assert "你点开没看成（这会儿刷得太多，没点开）" in brain.db.conn.execute(
        "SELECT content FROM qq_group_messages WHERE qq_msg_id=9").fetchone()["content"]


def test_why_not_watched():
    from aigroup.net.knowledge import why_not_watched
    assert why_not_watched(RuntimeError("412 Precondition Failed")) == "B 站这会儿拦着不让看"
    assert why_not_watched(RuntimeError("拿不到视频信息")) == "视频可能删了或者不公开"
    assert why_not_watched(TimeoutError("timed out")) == "网络没连上" and why_not_watched(ValueError("x")) == "没点开"


# ---------------- 入口 5：补消息时也点开 ----------------
def test_catch_up_reads_links_quietly(cfg, brain):
    gc, ob = _gc(cfg, brain)
    brain.llm.vision = True
    now = time.time()
    hist = [{"message_id": 11, "message_seq": 11, "time": now - 3 * 3600, "user_id": FRIEND, "sender": {"card": "小王"},
             "message": [{"type": "text", "data": {"text": "[分享：一个测试视频] https://b23.tv/AbCd123"}}]},
            {"message_id": 12, "message_seq": 12, "time": now - 2 * 3600, "user_id": FRIEND, "sender": {"card": "小王"},
             "message": [{"type": "text", "data": {"text": _wx(CARD_FINDER).text}},
                         {"type": "cover", "data": {"url": "https://wxapp.tc.qq.com/c.jpg", "id": "77"}}]},
            {"message_id": 13, "message_seq": 13, "time": now - 20 * 3600, "user_id": FRIEND, "sender": {"card": "小王"},
             "message": [{"type": "text", "data": {"text": "很早以前的 https://example.org/old"}}]}]

    async def call(action, **kw):
        return {"messages": hist} if action == "get_group_msg_history" else {}
    ob.call = call
    ob.history_by_id = True
    gc.links = FakeLinks("[链接：B站视频《一个测试视频》（UP主 某某），你正在点开看]", [{"bv": BV, "title": "一个测试视频", "ok": True}])
    watched = []

    async def watch(gid, info, to_her=False, who="", mid=None, quiet=False):
        watched.append((info["bv"], to_her, mid, quiet))
    gc.watch_video = watch

    async def see(url, who="群友", gid=None, uid=None, ctx=None, quick=False):
        return {"status": "ok", "info": {"gist": "一个人站在舞台上"}}
    gc._see = see

    async def go():
        n = await gc._catch_up_group(GROUP)
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not gc._bg:
                break
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
        return n
    assert asyncio.run(go()) == 3
    rows = {r["qq_msg_id"]: r["content"] for r in brain.db.conn.execute("SELECT qq_msg_id, content FROM qq_group_messages")}
    assert rows[11].endswith("你正在点开看]") and gc.links.calls[0][0] == "[分享：一个测试视频] https://b23.tv/AbCd123"
    assert watched == [(BV, False, 11, True)]                                 # 排进“点开看”，只看不说
    assert "；封面：一个人站在舞台上。" in rows[12]
    assert rows[13] == "很早以前的 https://example.org/old" and len(gc.links.calls) == 1     # 12 小时以前的不补
    assert not ob.sent


# ---------------- 看得更准 1：听写到秒 ----------------
def test_cut_points_and_silence():
    from aigroup.net.bili import audio_seconds, cut_points, parse_silence, spoken
    log = ("[silencedetect @ 0x1] silence_start: 4.8\n[silencedetect @ 0x1] silence_end: 5.4 | silence_duration: 0.6\n"
           "silence_start: 18.9\nsilence_end: 19.6 | silence_duration: 0.7\nsilence_start: 44\nsilence_end: 45\n")
    sil = parse_silence(log)
    assert sil == [(4.8, 5.4), (18.9, 19.6), (44.0, 45.0)]
    assert cut_points(sil, 95) == [19.25, 44.5, 64.5, 84.5]      # 在停顿正中间下刀；后面没停顿就 20 秒一刀；剩下不到 30 秒不再切
    assert cut_points([], 95) == [20.0, 40.0, 60.0, 80.0] and cut_points([], 25) == []
    assert all(8 <= b - a <= 30 for a, b in zip([0, *cut_points(sil, 95)], [*cut_points(sil, 95), 95]))
    assert audio_seconds("  Duration: 00:03:12.05, start: 0.0") == pytest.approx(192.05) and audio_seconds("x") == 0
    assert spoken("大家好") and not spoken("う。") and not spoken(".") and not spoken("")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="没有 ffmpeg")
def test_transcribe_cuts_at_pauses(tmp_path):
    """一段 90 秒的声音（18 秒 + 停顿 + 21 秒 + 停顿 + 一直响的 49 秒）：每段话带上它从第几秒开始。"""
    from aigroup.net import bili as B
    src = tmp_path / "a.m4a"
    ins = []
    for spec in ("sine=f=440:d=18", "anullsrc=r=44100:cl=mono:d=1.2", "sine=f=660:d=21", "anullsrc=r=44100:cl=mono:d=0.8",
                 "sine=f=550:d=49"):
        ins += ["-f", "lavfi", "-i", spec]
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *ins, "-filter_complex", "[0][1][2][3][4]concat=n=5:v=0:a=1",
                    "-c:a", "aac", "-b:a", "64k", str(src)], check=True, timeout=120)
    asr = B.ASR({"llm": {"profiles": {"sf": {"base_url": "https://api.siliconflow.cn/v1", "api_key": "k"}}}})
    said = iter(["第一段说的话", "第二段说的话", "う。", "第四段说的话"])

    async def one(data, name="a.mp3", mime="audio/mpeg"):
        return next(said)
    asr.one = one
    out = asyncio.run(asr.transcribe(src.read_bytes(), 90))
    assert out.splitlines() == ["[00:00] 第一段说的话", "[00:18] 第二段说的话", "[01:00] 第四段说的话"]     # 不是话的那段不要

    async def junk(data, name="a.mp3", mime="audio/mpeg"):
        return "あ。"
    asr.one = junk
    assert asyncio.run(asr.transcribe(src.read_bytes(), 90)) == ""             # 全片没人说话


def test_lines_in_takes_only_its_share():
    from aigroup.net import storyboard as sb
    lines = "[00:00] " + "甲" * 30 + "\n[00:30] " + "乙" * 30 + "\n[01:00] 丙丙丙"
    a = sb.lines_in(lines, 0, 5, pad=0)
    assert a == "甲" * 5                                                       # 30 秒一行的话，5 秒的格子只拿六分之一
    assert sb.lines_in(lines, 28, 33, pad=0) == "甲甲，乙乙乙"
    assert sb.lines_in(lines, 60, 90, end=120, pad=0) == "丙丙丙" and sb.lines_in(lines, 60, 90, end=120) == "乙乙，丙丙丙"
    assert sb.lines_in(lines, 100, 110, end=120) == ""                         # 一行话最多算说了 30 秒：后面没人说话的地方不摊
    gap = "[00:00] 前面说的\n[02:00] 后面说的"
    assert sb.lines_in(gap, 60, 70) == "" and sb.lines_in(gap, 0, 10, pad=0) == "前面"
    assert sb.talk_from_lines(lines, end=70)[-1][0] == 69.0


# ---------------- 看得更准 2：小拼图 ----------------
def test_frame_budget():
    from aigroup.net.bili import frame_budget
    assert [frame_budget(d) for d in (0, 5, 20, 31, 90, 120, 3600)] == [0, 5, 6, 7, 18, 24, 24]
    assert frame_budget(90, cap=12) == 12 and frame_budget(90, cap=0) == 0


def test_sheets_layout_and_numbers():
    from aigroup.net import storyboard as sb
    shots = [(0, _jpg(640, 400), "")] + [(k, _jpg(), f"00:{k:02d}") for k in range(1, 19)]
    pages = sb.sheets(shots)
    assert [nums for _, nums in pages] == [[0, 1, 2, 3, 4], [5, 6, 7, 8, 9], [10, 11, 12, 13, 14], [15, 16, 17, 18]]   # 摊匀，不留 1 格的尾巴
    assert Image.open(io.BytesIO(pages[0][0])).size == (2 * 640 + 12, 3 * 360 + 16)
    tall = sb.sheets([(k, _jpg(360, 640), "") for k in range(1, 7)])
    assert Image.open(io.BytesIO(tall[0][0])).size == (3 * 360 + 16, 2 * 640 + 12)          # 竖屏视频：竖的格子
    small = sb.sheets([(k, _jpg(480, 270), "") for k in range(1, 5)])
    assert Image.open(io.BytesIO(small[0][0])).size == (2 * 480 + 12, 2 * 270 + 12)         # 剧情图的小图：不放大、不留黑边
    assert sb.sheets([]) == []


class SheetLLM:
    """假的看图模型：每张图都从 1 数（真的模型就爱这样），第二张回的 JSON 是坏的。"""
    vision = True

    def __init__(self):
        self.prompts = []

    async def chat(self, messages, role="chat", **kw):
        p = messages[-1]["content"][0]["text"]
        self.prompts.append(p)
        if "第 1 张" in p:
            return json.dumps({"frames": [{"cell": 0, "see": "封面上一只猫", "text": "猫猫日记"},
                                          {"cell": 1, "see": "猫在睡觉", "text": "00:03"},
                                          {"cell": 2, "see": "猫醒了", "text": "早上好 00:09"}]}, ensure_ascii=False)
        return ('```json\n{"frames": [{"cell": 1, "see": "猫跳上桌子", "text": "他说"别动"然后"}, {"cell": 2, "see": "杯子倒了"},'
                ' {"cell": 9, "see": "不存在的格子"}, {"cell": 3, "see": "写到一半')


def test_see_sheets_maps_cells(monkeypatch):
    from aigroup.net import bili as B
    from aigroup.net import storyboard as sb
    monkeypatch.setattr(sb, "SHEET_CELLS", 3)
    monkeypatch.setattr(sb.sheets, "__defaults__", (3,))
    cells = [{"cell": k, "a": (k - 1) * 6.0, "b": k * 6.0, "t": k * 6 - 3.0, "say": f"第{k}段的话", "jpg": _jpg()} for k in range(1, 6)]
    llm = SheetLLM()
    fr = asyncio.run(B.Bili(None, llm).see_sheets({"title": "猫", "author": "某UP", "dur": "00:30"}, cells, cover=_jpg(640, 400)))
    assert len(llm.prompts) == 2 and "编号 0 的那格是视频的封面" in llm.prompts[0] and "编号 0" not in llm.prompts[1]
    assert "第 1 格 00:12-00:18：第3段的话" in llm.prompts[1]                     # 第二张图里的第 1 格是全片的第 3 格
    assert fr[0] == {"t": "封面", "see": "封面上一只猫｜字：猫猫日记"}
    assert [(f["cell"], f["t"], f["span"], f["see"]) for f in fr[1:]] == [
        (1, "00:03", "00:00-00:06", "猫在睡觉"),                                  # 右下角烧的时间被抄成“画面上的字”：去掉
        (2, "00:09", "00:06-00:12", "猫醒了｜字：早上好"),
        (3, "00:15", "00:12-00:18", '猫跳上桌子｜字：他说"别动"然后'),              # JSON 坏了也一格一格救回来，按这张图里的第几格对回去
        (4, "00:21", "00:18-00:24", "杯子倒了")]


# ---------------- 看得更准 3：长视频用剧情图 ----------------
def _sprite(n=25, cols=10, w=160, h=90) -> bytes:
    from PIL import ImageDraw
    rows = -(-n // cols)
    sheet = Image.new("RGB", (cols * w, rows * h), (0, 0, 0))
    d = ImageDraw.Draw(sheet)
    for k in range(n):
        x, y = (k % cols) * w, (k // cols) * h
        d.rectangle([x, y, x + w - 1, y + h - 1], fill=(10 * k, 250 - 10 * k, 80))
        if k % 3 == 0:                                         # 每三张里有一张“清楚”的（有细线）
            for j in range(0, w, 8):
                d.line([x + j, y, x + j, y + h - 1], fill=(255, 255, 255))
    b = io.BytesIO()
    sheet.save(b, "JPEG", quality=90)
    return b.getvalue()


def test_cut_sheet_and_pick_tiles():
    from aigroup.net import storyboard as sb
    tiles = sb.cut_sheet(_sprite(), 25, 10, 10, 160, 90)                       # 说是 10×10，这张其实只有 3 行
    assert len(tiles) == 25 and Image.open(io.BytesIO(tiles[0][0])).size == (160, 90)
    sharp = [s for _, s in tiles]
    assert sharp[0] > 100 and sharp[1] < 1
    times = [k * 10.0 for k in range(25)]
    idx = sb.pick_tiles(times, sharp, 6, must=[125.0])
    assert len(idx) == 6 and all(k % 3 == 0 for k in idx if times[k] not in (120.0, 130.0))   # 每段挑清楚的
    assert any(abs(times[k] - 125) <= 5 for k in idx)                                        # 热闹的地方那一段挑离它最近的
    assert sb.pick_tiles(times[:4], sharp[:4], 6) == [0, 1, 2, 3]
    assert sb.spans_of([10.0, 30.0, 50.0], 60) == [(0.0, 20.0), (20.0, 40.0), (40.0, 60.0)]


def test_long_video_uses_videoshot(monkeypatch):
    """一个小时的片子扫不动：用 B 站的剧情图铺满全片（以前只均匀截 8 张）。时间表的第一个数是占位的。
    这条路不用 ffmpeg（只要 numpy 和 Pillow）：当成没装 ffmpeg 来测。"""
    from aigroup.net import bili as B
    from aigroup.net import storyboard as sb
    monkeypatch.setattr(B.shutil, "which", lambda x: None)
    monkeypatch.setattr(sb.shutil, "which", lambda x: None)
    assert sb.can_draw() and not sb.available()

    class Seer:
        vision = True

        async def chat(self, messages, role="chat", **kw):
            n = messages[-1]["content"][0]["text"].count("\n第 ")
            return json.dumps({"frames": [{"cell": k, "see": f"画面{k}"} for k in range(1, n + 1)]}, ensure_ascii=False)
    grabbed = []

    class Fake(B.Bili):
        async def view(self, bv):
            return {"aid": 1, "cid": 2, "duration": 3600, "title": "一小时的片子", "owner": {"name": "UP"}, "pic": ""}

        async def subtitles(self, bv, aid, cid):
            return "[00:10] 开头说的话\n[30:00] 中间说的话"

        async def danmaku(self, cid):
            return []

        async def comments(self, aid, bv, k=6):
            return []

        async def frames(self, bv, cid, times, **kw):
            grabbed.append(times)
            return []

    async def fetch(url, headers=None):
        if "videoshot" in url:
            return json.dumps({"data": {"image": ["//i0.example/shot-1.jpg"], "index": [0, *[k * 144 for k in range(25)]],
                                        "img_x_len": 10, "img_y_len": 10, "img_x_size": 160, "img_y_size": 90}}).encode()
        if "shot-1.jpg" in url:
            return _sprite()
        raise RuntimeError("没有")
    w = asyncio.run(Fake(fetch, Seer()).watch(BV, 1, 8))
    assert w["look"] == {"how": "shots", "n": 24, "gap": 150} and not grabbed        # 没去一张张截
    assert w["frames"][0]["cell"] == 1 and w["frames"][0]["t"] == "00:00" and w["frames"][-1]["see"].startswith("画面")
    d = B.Bili.describe(w, {"seen": "full", "gist": "讲了一小时"})
    assert "画面看了 24 个片段，隔得远，两格之间的没看到" in d


def test_summary_notes_gaps(monkeypatch):
    from aigroup.net import bili as B
    got = {}

    class L:
        async def json(self, messages, default=None, role="helper", **_):
            got["p"] = messages[-1]["content"]
            return {"gist": "x"}
    w = {"title": "t", "author": "a", "duration": "59:08", "category": "c", "desc": "", "heard": "[00:00] 话（后面没转）",
         "frames": [{"t": "00:05", "cell": 1, "span": "00:00-02:28", "see": "烤串｜字：招牌"}], "look": {"how": "shots", "n": 24, "gap": 148},
         "heard_to": 1200}
    asyncio.run(B.Bili(None, L()).summarize(w))
    assert "大约每 148 秒才有一格，两格之间发生的事没看到，不要补" in got["p"] and "第 1 格 00:00-02:28：烤串｜字：招牌" in got["p"]
    assert B.Bili.coverage(w) == "画面看了 24 个片段，隔得远，两格之间的没看到，声音只听了前 20 分钟"
    assert B.Bili.coverage({"frames": [{}], "look": {"n": 18, "gap": 5}}) == "画面看了 18 个片段"


# ---------------- 看得更准 4：回看放宽 ----------------
LINES = ("[00:00] 大家好今天来开箱一个新手机\n[00:20] 先看看包装盒里面有什么配件\n"
         "[00:41] 然后说一下退款的事情客服说七天无理由\n[01:02] 最后总结一下这个手机值不值得买")


def test_say_time():
    from aigroup.net.bili import say_time
    assert say_time("他说到退款那里画面上写的啥", LINES) == 41
    assert say_time("[回复你的「哈哈」] @小满 讲配件那里那个是什么东西", LINES) == 20
    assert say_time("画面上那个是谁", LINES) is None                              # 没有能对上的词：不猜
    assert say_time("这个手机怎么样", LINES) is None                              # 好几行都有“手机”：不猜


def test_video_zoom_without_time(cfg, brain):
    from aigroup.net import bili as B
    gc, ob = _gc(cfg, brain)
    gc.db.set("qq_video_BV1", {"title": "开箱视频", "block": "[你点开《开箱视频》看完了]", "keys": ["开箱"], "lines": LINES,
                               "frames": [{"t": "00:05", "see": "一个人对着镜头"}], "bv": "BV1", "cid": 2, "dur": 80})
    gc.db.set(f"qq_videos_{GROUP}", [{"ts": time.time(), "bv": "BV1", "key": "qq_video_BV1", "title": "开箱视频", "block": "x"}])
    asked = []

    async def zoom(self, bv, cid, t, dur, title="", q="", lines=""):
        asked.append((t, bool(lines)))
        return [{"t": "00:42", "see": "屏幕上是退款页面｜字：七天无理由", "zoom": True}]
    orig = B.Bili.zoom
    B.Bili.zoom = zoom
    try:
        assert asyncio.run(gc.video_zoom(GROUP, "视频里他说到退款那里画面上写的啥"))     # 没说时间：按内容找到 00:41
        assert not asyncio.run(gc.video_zoom(GROUP, "视频里那个人是谁"))               # 找不到是哪一段：不看
    finally:
        B.Bili.zoom = orig
    assert asked == [(41, True)]
    det = gc.video_detail(gc.db.get(f"qq_videos_{GROUP}"), "视频里他说到退款那里画面上写的啥")
    assert "00:41 附近" in det and "七天无理由" in det and "退款的事情" in det


def test_settings_for_391(cfg, brain):
    from aigroup.chat.settings import DEFAULTS
    assert DEFAULTS["video_frames_max"] == 24 and DEFAULTS["media_backfill_max"] == 6
    gc, ob = _gc(cfg, brain)
    assert SELF and gc.gk(GROUP)["media_backfill_max"] == 6


# ---------------- 被叫到看视频：先看完再回 ----------------
def _called_with_video(cfg, brain, fetch, **g):
    gc, ob = _gc(cfg, brain, reply="船那段太好笑了", **g)
    gc.links = FakeLinks("[链接：B站视频《猫》（UP主 某UP，时长 1:35），你正在点开看]", [{"bv": BV, "title": "猫", "ok": True}])
    gc.links.fetch_bytes = fetch

    async def js(messages, default=None, role="helper", **_):
        return {"gist": "博主试玩新剧本，造船出海", "points": ["03:10 船开不动"], "keys": ["禁忌岛"], "seen": "full"}
    brain.llm.json = js
    return gc, ob


def test_called_with_video_waits_and_replies_once(cfg, brain):
    """@她发来视频：等看完再回，只回一次，提示词里已经有看到的内容（以前先空回一句、看完再补一句）。"""
    from test_bili import _fake_fetch
    gc, ob = _called_with_video(cfg, brain, _fake_fetch(), agent_filler=False)
    _run(gc, _msg(FRIEND, "小王", "看这个 https://b23.tv/x", 1, at=True))
    assert len(brain.llm.group_calls) == 1 and len(ob.sent) == 1
    p = brain.llm.group_calls[0][-1]["content"]
    assert "刚点开看完" in p and "你点开看过了，讲的是：博主试玩新剧本，造船出海" in p and "你正在点开看" not in p
    assert "群里最近分享的视频" in p and "船开不动" in p


def test_called_with_video_failed_says_so(cfg, brain):
    async def boom(url, headers=None):
        raise RuntimeError("拿不到视频信息")
    gc, ob = _called_with_video(cfg, brain, boom, agent_filler=False)
    _run(gc, _msg(FRIEND, "小王", "看这个 https://b23.tv/x", 1, at=True))
    assert len(brain.llm.group_calls) == 1
    p = brain.llm.group_calls[0][-1]["content"]
    assert "你没看成" in p and "你点开没看成（视频可能删了或者不公开）" in p


def test_called_with_video_too_slow_replies_then_adds(cfg, brain):
    """看得太久（超过 video_wait_seconds）：先照常回，看完以后再补一句（原来的做法）；等的时候先回一句“我看看”。"""
    from test_bili import _fake_fetch
    fast = _fake_fetch()
    fillers = []

    async def slow(url, headers=None):
        if "web-interface/view" in url:
            await asyncio.sleep(0.6)
        return await fast(url, headers)
    gc, ob = _called_with_video(cfg, brain, slow, video_wait_seconds=0.3, agent_filler_after=0.1)

    async def filler(gid, goal=""):
        fillers.append(goal)
    gc._agent_filler = filler
    _run(gc, _msg(FRIEND, "小王", "看这个 https://b23.tv/x", 1, at=True))
    assert fillers == ["点开看小王发的视频《猫》"]
    assert len(brain.llm.group_calls) == 2
    first, second = (c[-1]["content"] for c in brain.llm.group_calls)
    assert "你正在点开看" in first and "刚点开看完" not in first             # 第一次回的时候还没看完
    assert "你刚看完" in second                                              # 看完以后补一句


def test_not_called_video_does_not_wait(cfg, brain):
    """没叫她：不等（看完也不说，只是记下来）。"""
    from test_bili import _fake_fetch
    gc, ob = _called_with_video(cfg, brain, _fake_fetch(), agent_filler=False)
    assert asyncio.run(gc.wait_videos(GROUP)) is False
    _run(gc, _msg(FRIEND, "小王", "看这个 https://b23.tv/x", 1))
    assert all("刚点开看完" not in c[-1]["content"] and "你刚看完" not in c[-1]["content"] for c in brain.llm.group_calls)
    assert "群里最近分享的视频" in gc.videos_block(GROUP)


def test_researcher_resolves_bili_short_link(cfg):
    """研究员自己去读 B 站短链：先认出 BV 号，走“看一个视频”，不去读会被拦的网页。"""
    from aigroup.agent.tools import Toolbox

    class Links:
        fetch_bytes = None

        async def read(self, url):
            return {"ok": True, "bv": BV, "title": "猫"}
    tb = Toolbox(cfg, Links(), None)
    got = []

    async def t_bili(a):
        got.append(a)
        return "视频内容"
    tb.t_bili = t_bili
    assert asyncio.run(tb.t_read_url({"url": "https://bili2233.cn/AbCdEf1", "find": "03:10"})) == "视频内容"
    assert got == [{"action": "video", "bv": f"https://www.bilibili.com/video/{BV}", "at": "03:10"}]


def test_video_sweep_after_restart(cfg, brain):
    gc, ob = _gc(cfg, brain)
    now = time.time()
    gc._record(GROUP, FRIEND, "小王", PENDING_ROW, 21, ts=now - 3600)          # 一小时前挂着“正在看”：上次重启时断的
    gc._record(GROUP, FRIEND, "小王", PENDING_ROW, 22, ts=now - 60)            # 刚发的：可能真在看，不动
    gc._record(GROUP, FRIEND, "小王", PENDING_ROW, 23, ts=now - 5 * 86400)     # 很久以前的：不动
    assert gc.video_sweep(GROUP, now) == 1
    rows = {r["qq_msg_id"]: r["content"] for r in brain.db.conn.execute("SELECT qq_msg_id, content FROM qq_group_messages")}
    assert rows[21].endswith("你点开没看成（中途断了），只看到了标题和简介，没看过视频本身]")
    assert rows[22] == PENDING_ROW and rows[23] == PENDING_ROW and gc.video_sweep(GROUP, now) == 0


def test_watch_gives_up_after_too_long(cfg, brain, monkeypatch):
    from aigroup.net import knowledge as K
    gc, ob = _gc(cfg, brain)
    monkeypatch.setattr(K, "WATCH_MAX", 0.2)

    async def hang(url, headers=None):
        await asyncio.sleep(5)
    gc.links.fetch_bytes = hang
    gc._record(GROUP, FRIEND, "小王", PENDING_ROW, 5)
    assert asyncio.run(gc.watch_video(GROUP, {"bv": BV, "title": "猫"}, mid=5)) is None
    assert "你点开没看成（太长了没看完）" in brain.db.conn.execute(
        "SELECT content FROM qq_group_messages WHERE qq_msg_id=5").fetchone()["content"]


def test_called_with_video_at_night_stays_quiet(cfg, brain):
    """免打扰时段被叫到看视频：不等、不先回一句，看完也不出声（早上补回）；知道的事里不留“正在点开看”。"""
    from datetime import timedelta
    from test_bili import _fake_fetch
    now = brain.now()                                        # 42.0 写死 "00:00-23:59" 时，23:59 这一分钟跑会挂：围着现在取一段
    cfg["quiet_hours"] = f"{now - timedelta(hours=2):%H:%M}-{now + timedelta(hours=2):%H:%M}"
    fillers = []
    gc, ob = _called_with_video(cfg, brain, _fake_fetch(), agent_filler_after=0.01)

    async def filler(gid, goal=""):
        fillers.append(goal)
    gc._agent_filler = filler
    _run(gc, _msg(FRIEND, "小王", "看这个 https://b23.tv/x", 1, at=True))
    assert not ob.sent and not fillers and not brain.llm.group_calls
    assert "你点开看过了" in brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=1").fetchone()["content"]
    assert all("正在点开看" not in e["summary"] for e in gc.knowledge.entries(GROUP))


def test_someone_elses_video_does_not_delay_a_question(cfg, brain):
    """小王顺手分享了个视频（没叫她），老张紧接着 @ 她问别的：不为那个视频等，马上回老张。"""
    from test_bili import _fake_fetch
    fast = _fake_fetch()

    async def slow(url, headers=None):
        if "web-interface/view" in url:
            await asyncio.sleep(2.0)
        return await fast(url, headers)
    gc, ob = _called_with_video(cfg, brain, slow, agent_filler=False, video_wait_seconds=30)
    t0 = time.time()

    async def go():
        await gc.on_event(_msg(FRIEND, "小王", "看这个 https://b23.tv/x", 1))
        gc.links.desc = ""                                   # 第二条没有链接
        await gc.on_event(_msg(66666, "老张", "小满今晚打球吗", 2, at=True))
        for _ in range(70):                                  # 她回话用不了 1 秒；视频要 2 秒以后才看完
            await asyncio.sleep(0.02)
            if ob.sent:
                break
        took = time.time() - t0
        await asyncio.gather(*list(gc._bg), return_exceptions=True)
        return took
    took = asyncio.run(go())
    assert ob.sent and took < 1.5, took
    assert "刚点开看完" not in brain.llm.group_calls[0][-1]["content"]


def test_judge_sees_watched_video(cfg, brain):
    """挑句子的裁判要看得到她看过的视频：聊天那行留住结尾的“你点开看过了，讲的是……”，资料里带上看到的内容。"""
    from aigroup.chat.checks import ctx_cut
    gc, ob = _gc(cfg, brain)
    row = PENDING_ROW.replace("你正在点开看", "你点开看过了，讲的是：博主试玩新剧本，造船出海")
    long_row = row.replace("简介：一只猫", "简介：" + "很长的简介" * 30)
    assert len(long_row) > 200 and ctx_cut(long_row).endswith("你点开看过了，讲的是：博主试玩新剧本，造船出海]") and len(ctx_cut(long_row)) < 200
    assert ctx_cut("普通的话" * 60) == ("普通的话" * 60)[:100] and len(ctx_cut("[图片：" + "图" * 400)) == 240
    gc._record(GROUP, FRIEND, "小王", long_row, 1)
    gc.db.set(f"qq_videos_{GROUP}", [{"ts": time.time(), "bv": BV, "key": f"qq_video_{BV}", "title": "猫", "who": "小王",
                                      "block": "[你点开《猫》看完了（画面看了 18 个片段）。讲的是：造船出海。要点：00:40 船刚下水就翻了]"}])
    ctx, brief, *_ = gc._critic_ctx(GROUP, "船刚下水就翻那段笑死")
    assert "你点开看过了" in ctx and "船刚下水就翻了" in brief
    gc2, _ = _gc(cfg, brain)
    gc2.db.conn.execute("DELETE FROM qq_group_messages")
    gc2._record(GROUP, FRIEND, "小王", "今晚吃什么", 2)
    assert "船刚下水" not in gc2._critic_ctx(GROUP, "吃火锅吧")[1]              # 没在聊视频：不带

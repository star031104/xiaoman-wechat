"""42.0 视频回看跟着“他问的”走：按画面描述找是哪一段、放大看直接回答、不够再挪一步、没听过的那段补听。"""
import asyncio
import shutil
import subprocess
import time

import pytest

from aigroup.net import bili as B
from aigroup.net.bili import Looked, merge_lines, see_time

from conftest import GROUP, _gc

LINES = "[00:00] 大家好今天聊聊装机\n[00:30] 先说主板怎么挑\n[19:40] 这一段讲电源\n（后面没转）"
FRAMES = [{"t": "00:10", "see": "一个男的坐在桌子前"}, {"t": "05:20", "see": "白板上画着一张电路图"},
          {"t": "12:00", "see": "桌上放着一台红色机箱"}]


def _video(gc, **kw):
    cache = {"title": "装机视频", "block": "[你点开《装机视频》看完了]", "keys": ["装机"], "lines": LINES, "frames": list(FRAMES),
             "bv": "BV9", "cid": 7, "dur": 2400, "heard_to": 1200, **kw}
    gc.db.set("qq_video_BV9", cache)
    gc.db.set(f"qq_videos_{GROUP}", [{"ts": time.time(), "bv": "BV9", "key": "qq_video_BV9", "title": "装机视频", "block": "x"}])


class Patch:
    """把 Bili.zoom / speech_window 换成假的，出了 with 换回来。"""

    def __init__(self, zoom=None, listen=None):
        self.new, self.old = {"zoom": zoom, "speech_window": listen}, {}

    def __enter__(self):
        for k, f in self.new.items():
            if f is not None:
                self.old[k] = getattr(B.Bili, k)
                setattr(B.Bili, k, f)
        return self

    def __exit__(self, *a):
        for k, f in self.old.items():
            setattr(B.Bili, k, f)


def test_see_time_and_merge_lines():
    assert see_time("白板上那个电路图画的啥", FRAMES) == 320            # 台词里没有，画面描述里有
    assert see_time("那个红色机箱是什么牌子", FRAMES) == 720
    assert see_time("那个人是谁", FRAMES) is None and see_time("电路图", FRAMES[:1]) is None      # 对不上 / 只有一格：不猜
    got = merge_lines(LINES, "[20:05] 再说显卡\n[19:40] 这一段讲电源怎么选\n没时间的一行")
    assert got.splitlines() == ["[00:00] 大家好今天聊聊装机", "[00:30] 先说主板怎么挑", "[19:40] 这一段讲电源怎么选", "[20:05] 再说显卡"]


def test_relook_by_what_she_saw_and_answers(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _video(gc)
    asked = []

    async def zoom(self, bv, cid, t, dur, title="", q="", lines=""):
        asked.append(t)
        out = Looked([{"t": "05:21", "see": "白板｜字：12V 转 5V", "zoom": True}])
        out.answer, out.enough = "画的是 12V 转 5V 的降压电路", True
        return out
    with Patch(zoom=zoom):
        assert asyncio.run(gc.video_zoom(GROUP, "视频里白板上那个电路图画的是什么"))
        assert not asyncio.run(gc.video_zoom(GROUP, "视频里白板上那个电路图画的是什么"))      # 同一句同一段：不重看
        assert asyncio.run(gc.video_zoom(GROUP, "视频里白板上那个电路图右下角写的字是啥"))     # 换了个问题：再看
    assert asked == [320, 320]
    det = gc.video_detail(gc.db.get(f"qq_videos_{GROUP}"), "视频里白板上那个电路图画的是什么")
    assert "05:20 附近" in det and "你为他这句话回去看了 05:20 前后几秒：画的是 12V 转 5V 的降压电路" in det and "12V 转 5V" in det


def test_relook_second_round_when_not_enough(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _video(gc)
    asked = []

    async def zoom(self, bv, cid, t, dur, title="", q="", lines=""):
        asked.append(t)
        out = Looked([{"t": f"{t // 60:02d}:{t % 60:02d}", "see": "机箱侧面" if len(asked) == 1 else "机箱正面｜字：ABC", "zoom": True}])
        out.answer, out.enough, out.where = ("", False, "after") if len(asked) == 1 else ("牌子是 ABC", True, "")
        return out
    with Patch(zoom=zoom):
        assert asyncio.run(gc.video_zoom(GROUP, "视频里那个红色机箱是什么牌子"))
    assert asked == [720, 727]                                           # 第一轮不够、说在后面：往后挪 7 秒再看一次；最多两轮
    c = gc.db.get("qq_video_BV9")
    assert [a["t"] for a in c["asks"]] == [720, 727] and c["asks"][-1]["a"] == "牌子是 ABC" and len(c["frames"]) == 5
    assert "回去看了 12:07 前后几秒：牌子是 ABC" in gc.video_detail(gc.db.get(f"qq_videos_{GROUP}"), "视频里那个红色机箱是什么牌子")

    gc2, _ = _gc(cfg, brain)
    _video(gc2)
    n = []

    async def blind(self, bv, cid, t, dur, title="", q="", lines=""):
        n.append(t)
        out = Looked([{"t": "12:00", "see": "看不清", "zoom": True}])
        out.answer, out.enough, out.where = "", False, ""
        return out
    with Patch(zoom=blind):
        asyncio.run(gc2.video_zoom(GROUP, "视频里那个红色机箱是什么牌子"))
    assert n == [720]                                                    # 说不出往哪挪：不瞎试
    assert "没看出来（照实说没看清，别编）" in gc2.video_detail(gc2.db.get(f"qq_videos_{GROUP}"), "视频里那个红色机箱是什么牌子")


def test_unheard_part_is_listened_when_asked(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _video(gc)
    heard = []

    async def listen(self, bv, cid, start, length=180):
        heard.append((int(start), int(length)))
        return "[30:10] 这里说到散热要留风道\n[31:00] 然后是走线"
    with Patch(listen=listen):
        assert asyncio.run(gc.video_zoom(GROUP, "视频 30:20 那里说了啥"))
        assert not asyncio.run(gc.video_zoom(GROUP, "视频 30:40 那里在讲什么"))               # 那一段补听过了
        assert not asyncio.run(gc.video_zoom(GROUP, "视频 3:00 那里说了啥"))                  # 前 20 分钟本来就听过
    assert heard == [(1760, 180)]
    det = gc.video_detail(gc.db.get(f"qq_videos_{GROUP}"), "视频 30:20 那里说了啥")
    assert "散热要留风道" in det and "声音你只听了前 20 分钟，后来又补听了 29:20–32:20" in det and "别猜" in det
    assert "后面没转" not in gc.db.get("qq_video_BV9")["lines"]


def test_asking_about_the_end_listens_to_the_real_end(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _video(gc)
    heard = []

    async def listen(self, bv, cid, start, length=180):
        heard.append(int(start))
        return "[39:30] 好了今天就到这里下期见"
    with Patch(listen=listen):
        assert asyncio.run(gc.video_zoom(GROUP, "这个视频最后说了啥"))
    assert heard == [2180]                                               # 片尾前 160 秒起，不是“听到的最后一句”（19:40）
    assert "下期见" in gc.video_detail(gc.db.get(f"qq_videos_{GROUP}"), "这个视频最后说了啥")


def test_rest_is_listened_in_background(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _video(gc)
    heard = []

    async def listen(self, bv, cid, start, length=180):
        heard.append((int(start), int(length)))
        return f"[{int(start) // 60:02d}:05] 第 {len(heard)} 段补听到的话"

    async def go():
        with Patch(listen=listen):
            assert not await gc.video_zoom(GROUP, "视频里他后面有没有提到显示器")      # 说不出是哪一段：这一回不看，后台补听
            assert "剩下的正在补听" in gc.video_detail(gc.db.get(f"qq_videos_{GROUP}"), "视频里他后面有没有提到显示器")
            await asyncio.gather(*list(gc._bg))
            assert not await gc.video_zoom(GROUP, "视频里他后面有没有提到键盘")        # 补过了：不再补
    asyncio.run(go())
    assert heard == [(1200, 1200)]
    c = gc.db.get("qq_video_BV9")
    assert c["rest"] == "done" and c["heard_to"] == 0 and "补听到的话" in c["lines"]
    assert "只听了前" not in gc.video_detail(gc.db.get(f"qq_videos_{GROUP}"), "视频里说了啥")


def test_short_or_fully_heard_videos_do_not_listen(cfg, brain):
    gc, _ = _gc(cfg, brain)
    _video(gc, heard_to=0)
    assert not gc.video_listen_rest(GROUP, "qq_video_BV9")
    _video(gc, dur=3 * 3600)
    assert not gc.video_listen_rest(GROUP, "qq_video_BV9")               # 90 分钟以上的不补


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="没有 ffmpeg")
def test_transcribe_a_window(tmp_path):
    src = tmp_path / "a.m4a"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=100", "-c:a", "aac", "-b:a", "64k",
                    str(src)], check=True, timeout=120)
    asr = B.ASR({"llm": {"profiles": {"sf": {"base_url": "https://api.siliconflow.cn/v1", "api_key": "k"}}}})
    n = []

    async def one(data, name="a.mp3", mime="audio/mpeg"):
        n.append(name)
        return f"这是第{len(n)}段说的话"
    asr.one = one
    out = asyncio.run(asr.transcribe(src.read_bytes(), 40, start=50, length=40)).splitlines()
    assert out[0].startswith("[00:50] ") and all(50 <= B.line_time(x) < 90 for x in out) and "后面没转" not in "".join(out)

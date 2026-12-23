"""42.1 功能台账（eval/usage.py）：每项功能都数得到——拿它自己真会留下的痕迹试；两周没动静的标得出来；痕迹过期以后总数不掉。"""
import asyncio
import json
import time
from datetime import datetime, timedelta

import pytest
from aiohttp.test_utils import TestClient, TestServer

from aigroup.eval import usage
from aigroup.web.server import GroupHome

from conftest import FRIEND, GROUP, GROUP2, _gc, _msg, _run
from test_tables import _full

DAY = 86400


@pytest.fixture
def gc(cfg, brain):
    return _full(_gc(cfg, brain)[0])


def _row(gc, name, **kw):
    gc.db.conn.execute(f"INSERT INTO {name}({', '.join(kw)}) VALUES ({', '.join('?' * len(kw))})", list(kw.values()))
    gc.db.conn.commit()


def _say(gc, text, ts=None):
    return gc._record(GROUP, FRIEND, "小王", text, int(time.time() * 1000) % 10**9, ts=ts)


def _to_her(gc, text):
    rid = _say(gc, text)
    gc.db.conn.execute("UPDATE qq_group_messages SET to_her=1 WHERE id=?", (rid,))


# 每一项：用它真会走的那段代码（能走的话）留一条痕迹
def _file(gc):
    rid = _say(gc, "[文件:周报.pdf（你没打开看）]")
    fid = gc.note_file(GROUP, rid, FRIEND, "小王", {"name": "周报.pdf"})
    gc.db.conn.execute("UPDATE qq_files SET status='ok', read_ts=? WHERE id=?", (time.time(), fid))


def _article(gc):
    aid = gc.note_article(GROUP, _say(gc, "看这个"), FRIEND, "小王", {"url": "https://a.example/1", "title": "t"})
    gc.db.conn.execute("UPDATE qq_articles SET status='ok', read_ts=? WHERE id=?", (time.time(), aid))


def _image(gc, **info):
    gc._img_save(GROUP, {"status": "ok", "info": {"gist": "一张图", **info}, "line": "一张图"}, _say(gc, "[图片：一张图]"), "u", "小王")


def _recap(gc):
    from aigroup.chat.recap import RECAP_BRIEF
    gc.tracer.add(trace="t", gid=GROUP, gate_id=None, mentioned=True, why="", messages=[{"role": "user", "content": f"# {RECAP_BRIEF}（最近两小时，3 条消息）\n…"}],
                  raw="", plan=None, sent=[], quality="", outcome="say")


def _finder(gc):
    from aigroup.wechat.wxdb import finder_text
    _say(gc, finder_text({"nick": "某号", "desc": "一条视频", "seconds": 30}))


def _voice(gc):
    from aigroup.net.voice import voice_text
    _say(gc, voice_text("我到了", ["带笑"], 3.2))


def _link(gc, ok=True):
    from aigroup.net.links import LinkReader
    _say(gc, "看看 " + LinkReader.describe({"ok": ok, "site": "公众号", "title": "一篇文章", "text": "开头"}))


def _video(gc, **more):
    gc.db.set("qq_video_BV1xx411c7mD", {"title": "x", "ts": time.time(), **more})
    gc.db.set(f"qq_videos_{GROUP}", [{"ts": time.time(), "bv": "BV1xx411c7mD", "p": 1, "key": "qq_video_BV1xx411c7mD", "title": "x", "block": "", "who": "小王"}])


def _erase(gc):
    from aigroup.core import chatlog
    chatlog.note_wiped(gc.db, FRIEND, time.time())


def _today(gc):
    return f"{datetime.now(gc.cfg.tz):%Y-%m-%d}"


MAKE = {
    "called": lambda gc: gc.note_effect(GROUP, None, True, FRIEND, [1], "在", time.time()),
    "join": lambda gc: gc.note_effect(GROUP, None, False, FRIEND, [1], "在", time.time()),
    "sticker": lambda gc: gc._action(GROUP, "sticker", "", True),
    "hush": lambda gc: gc.hush(GROUP, "有人嫌话多"),
    "optout": lambda gc: _to_her(gc, "小满别理我"),
    "image": _image,
    "tall": lambda gc: _image(gc, tall=True),
    "link": _link,
    "article": _article,
    "video": lambda gc: _video(gc),
    "relook": lambda gc: _video(gc, asks=[{"k": "画面", "t": 60, "a": "白板", "ok": True, "ts": time.time()}]),
    "finder": _finder,
    "file": _file,
    "voice": _voice,
    "lookup": lambda gc: gc.db.set(f"agent_n_{GROUP}_{_today(gc)}", 3),
    "deep": lambda gc: _row(gc, "qq_deep_reports", group_id=GROUP, ts=time.time(), goal="g", session="{}"),
    "news": lambda gc: gc._note_share(GROUP, "news", "某新闻", "球"),
    "facts": lambda gc: gc.memory.add_fact(GROUP, "小王养了一只猫", subject=FRIEND),
    "jargon": lambda gc: gc.learner.save_meaning(GROUP, "开摆", "躺平不干了", "web"),
    "recall": lambda gc: (gc.memory.add_fact(GROUP, "小王养了一只橘猫叫团子", subject=FRIEND), gc.memory.recall(GROUP, "小王养的橘猫团子")),
    "unsend": lambda gc: _say(gc, "[撤回了一条消息]"),
    "mine": lambda gc: _say(gc, "/我的记录"),
    "erase": _erase,
    "plans": lambda gc: _row(gc, "qq_plans", group_id=GROUP, user_id=FRIEND, what="面试", due=time.time(), created=time.time(), fired=time.time(), status="done"),
    "remind": lambda gc: gc.remind_set(GROUP, {"when": time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 3600)), "what": "开会", "for_who": "我"}, FRIEND, "小王"),
    "care": lambda gc: gc.db.set(f"qq_wxcare_n_{GROUP}_{_today(gc)}", True),
    "recap": _recap,
    "yearly": lambda gc: gc.db.set(f"yearly_sent_{GROUP}_2026", time.time()),
    "control": lambda gc: gc.stop_now(GROUP, 5, by="群主"),
    "home": lambda gc: usage.note(gc.db, 0, "home", every=3600),
    "review": lambda gc: _row(gc, "qq_mem_runs", group_id=GROUP, ts=time.time()),
    "weekly": lambda gc: usage.note(gc.db, 0, "weekly"),
}


def test_every_feature_has_a_trace_to_try():
    ids = [f.id for f in usage.FEATURES]
    assert len(ids) == len(set(ids)) == 33 and set(MAKE) == set(ids) - {"release"}


@pytest.mark.parametrize("fid", sorted(MAKE))
def test_each_feature_is_counted(gc, fid):
    before = {r["id"]: r["total"] for r in usage.view(gc.db, GROUP, gc.cfg.tz)}
    MAKE[fid](gc)
    r = next(x for x in usage.view(gc.db, GROUP, gc.cfg.tz) if x["id"] == fid)
    assert r["total"] > before[fid] and r["recent"] and r["state"] == "在用" and r["last"] == _today(gc)
    other = next(x for x in usage.view(gc.db, GROUP2, gc.cfg.tz) if x["id"] == fid)
    if fid not in ("home", "weekly", "erase"):                      # 这几项本来就不分群
        assert other["total"] == 0, "别的群的也算进来了"


def test_failures_do_not_count(gc):
    _link(gc, ok=False)
    _say(gc, "[语音 3 秒，没听清]")
    gc._action(GROUP, "sticker", "", False, "静音")
    gc.note_file(GROUP, _say(gc, "[文件:a.pdf（你没打开看）]"), FRIEND, "小王", {"name": "a.pdf"})
    got = {r["id"]: r["total"] for r in usage.view(gc.db, GROUP, gc.cfg.tz)}
    assert (got["link"], got["voice"], got["sticker"], got["file"]) == (0, 0, 0, 0)


def test_real_commands_leave_traces(cfg, brain):
    """叫停、看状态、我的记录、别理我：真从群里发命令走一遍。"""
    gc, ob = _gc(cfg, brain)
    from conftest import OWNER
    _run(gc, _msg(OWNER, "群主", "/stop 5", 1), _msg(OWNER, "群主", "/go", 2), _msg(OWNER, "群主", "/状态", 3), _msg(FRIEND, "小王", "/我的记录", 4),
         _msg(FRIEND, "小王", "小满别理我", 5))
    got = {r["id"]: r["total"] for r in usage.view(gc.db, GROUP, gc.cfg.tz)}
    assert got["control"] >= 3 and got["mine"] == 1 and got["optout"] == 1


def test_quiet_for_two_weeks_is_flagged(gc):
    now = time.time()
    _say(gc, "/我的记录", ts=now - 20 * DAY)
    st = {r["id"]: r for r in usage.view(gc.db, GROUP, gc.cfg.tz, now)}
    assert st["mine"]["state"] == "两周没动静" and st["mine"]["total"] == 1 and st["mine"]["recent"] == 0
    assert st["control"]["state"] == "没人用过"
    new = next(f for f in usage.FEATURES if f.since)
    at = datetime.strptime(new.since, "%Y-%m-%d").timestamp()
    st = {r["id"]: r["state"] for r in usage.view(gc.db, GROUP, gc.cfg.tz, at + 3 * DAY)}
    assert st[new.id] == "刚上线"                                         # 上线三天没人用：先不标
    st = {r["id"]: r["state"] for r in usage.view(gc.db, GROUP, gc.cfg.tz, at + 20 * DAY)}
    assert st[new.id] == "没人用过"
    at = datetime.strptime("2026-12-23", "%Y-%m-%d").timestamp()
    st = {r["id"]: r["state"] for r in usage.view(gc.db, GROUP2, gc.cfg.tz, at + 3 * DAY)}
    assert st["home"] == st["weekly"] == "刚开始记" and st["mine"] == "没人用过"      # 早就有、刚开始记的：别说成没人用过
    s = usage.summary(usage.view(gc.db, GROUP, gc.cfg.tz, now))
    assert s.startswith("33 项功能，近两周用过") and "两周没动静的 1 项" in s


def test_switched_off_is_not_the_same_as_nobody_uses_it(gc):
    """43.0 小屋里关掉的写“关着”：语音条没人用，是因为开关关着，不是没人想用。"""
    st = lambda: {r["id"]: r["state"] for r in usage.view(gc.db, GROUP, gc.cfg.tz, time.time() + 30 * DAY)}      # noqa: E731
    assert st()["voice"] == "没人用过"
    gc.db.set("web_overrides", {"hear_voice": False})
    assert st()["voice"] == "关着" and "关着的 1 项" in usage.summary(usage.view(gc.db, GROUP, gc.cfg.tz, time.time() + 30 * DAY))
    from aigroup.chat.settings import group_key
    gc.db.set(group_key(GROUP), {"hear_voice": True})                     # 这个群单独打开了
    assert st()["voice"] == "没人用过"


def test_every_switch_named_in_the_ledger_exists():
    from aigroup.chat.settings import DEFAULTS
    assert {f.switch for f in usage.FEATURES if f.switch} <= set(DEFAULTS)


def test_totals_survive_pruned_traces(gc):
    """调研报告只留 30 天、回放只留 14 天：每晚记下来，痕迹清掉以后“一共几次”不掉，也不重复算。"""
    now = time.time()
    for k in range(3):
        _row(gc, "qq_deep_reports", group_id=GROUP, ts=now - 20 * DAY, goal=f"g{k}", session="{}")
    _row(gc, "qq_deep_reports", group_id=GROUP, ts=now - 1 * DAY, goal="g9", session="{}")
    get = lambda t: next(r for r in usage.view(gc.db, GROUP, gc.cfg.tz, t) if r["id"] == "deep")      # noqa: E731
    for _ in range(2):
        usage.update(gc.db, GROUP, gc.cfg.tz, now)
    assert (get(now)["total"], get(now)["recent"]) == (4, 1)
    gc.db.conn.execute("DELETE FROM qq_deep_reports WHERE ts<?", (now - 10 * DAY,))
    assert get(now)["total"] == 4 and get(now)["last"] == f"{datetime.fromtimestamp(now - DAY, gc.cfg.tz):%Y-%m-%d}"
    for d in (30, 80, 81):                                               # 很久以后：按天的数并成一个总数，还是 4
        usage.update(gc.db, GROUP, gc.cfg.tz, now + d * DAY)
        assert get(now + d * DAY)["total"] == 4, d
    saved = gc.db.get(f"usage_{GROUP}")["deep"]
    assert saved["old"] == 4 and saved["days"] == {} and get(now + 81 * DAY)["last"]
    gc.db.conn.execute("DELETE FROM qq_deep_reports")
    assert get(now + 81 * DAY)["total"] == 4


def test_a_day_that_lost_some_traces_keeps_its_count(gc):
    """同一天三份，记过以后清掉两份：还是三份。"""
    t = datetime.now(gc.cfg.tz).replace(hour=1, minute=0).timestamp() - 3 * DAY
    for k in range(3):
        _row(gc, "qq_deep_reports", group_id=GROUP, ts=t + k * 60, goal=f"g{k}", session="{}")
    usage.update(gc.db, GROUP, gc.cfg.tz)
    gc.db.conn.execute("DELETE FROM qq_deep_reports WHERE ts>?", (t + 30,))
    usage.update(gc.db, GROUP, gc.cfg.tz)
    assert next(r for r in usage.view(gc.db, GROUP, gc.cfg.tz) if r["id"] == "deep")["total"] == 3


def test_last_time_columns_do_not_shrink_the_total(gc):
    """“想起以前的聊天”只记得最近一次：昨晚记过 1 次，今天又想起同一件事，昨天那次还算。"""
    now = time.time()
    gc.memory.add_fact(GROUP, "小王养了一只橘猫叫团子", subject=FRIEND, now=now - 3 * DAY)
    gc.db.conn.execute("UPDATE qq_facts SET last_hit=?", (now - DAY,))
    usage.update(gc.db, GROUP, gc.cfg.tz, now - DAY + 60)
    gc.db.conn.execute("UPDATE qq_facts SET last_hit=?", (now,))
    r = next(x for x in usage.view(gc.db, GROUP, gc.cfg.tz, now) if x["id"] == "recall")
    assert r["total"] == 2


def test_nightly_writes_it_and_page_reads_it(cfg, brain):
    from aigroup.eval.daily import run_daily
    gc, _ = _gc(cfg, brain)
    _full(gc)
    _say(gc, "/我的记录")
    run_daily(gc, brain.now() - timedelta(days=1))
    assert gc.db.get(f"usage_{GROUP}")["mine"]["days"] == {_today(gc): 1}
    home = GroupHome(cfg, brain, gc.ob, gc)

    async def go():
        async with TestClient(TestServer(home.app())) as c:
            robot = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/148 Safari/537.36"
            for h in ({}, {"User-Agent": robot}):                        # 看门狗、巡检脚本打的（上线后还会拿无头浏览器把每一页开一遍）：不算
                assert (await c.get("/", headers=h)).status == 200
            assert gc.db.conn.execute("SELECT COUNT(*) FROM qq_events WHERE kind='use'").fetchone()[0] == 0
            for _ in range(2):                                           # 一小时里开几次都只记一笔
                assert (await c.get("/", headers={"User-Agent": "Mozilla/5.0"})).status == 200
            d = await (await c.get(f"/api/usage?gid={GROUP}")).json()
            got = {r["id"]: r for r in d["rows"]}
            assert len(d["rows"]) == 33 and got["mine"]["total"] == 1 and got["home"]["total"] == 1 and d["say"].startswith("33 项功能")
            json.dumps(d, ensure_ascii=False)
    asyncio.run(go())


def test_text_table_for_the_weekly_report(gc):
    _say(gc, "/我的记录")
    t = usage.text(usage.view(gc.db, GROUP, gc.cfg.tz))
    assert len(t.splitlines()) == 2 + 33 and "| 记 | 看自己的记录 | 1 | 1 |" in t and "没人用过" in t


def test_drilled_features_say_so_until_someone_uses_them(gc):
    """43.0 演练走通过的，台账里写明；真群里用过了就只写用过几次。"""
    usage.drilled(gc.db, ["tall", "called"], now=time.mktime((2026, 12, 24, 3, 0, 0, 0, 0, -1)))
    usage.drilled(gc.db, ["file"], now=time.mktime((2026, 12, 25, 3, 0, 0, 0, 0, -1)))
    d = {r["id"]: r for r in usage.view(gc.db, GROUP)}
    assert (d["tall"]["drill"], d["file"]["drill"], d["voice"]["drill"]) == ("2026-12-24", "2026-12-25", "")
    assert "演练过 12-24" in next(ln for ln in usage.text(list(d.values())).splitlines() if d["tall"]["name"] in ln)


def test_forgetting_a_group_forgets_its_ledger(gc):
    from aigroup.memory.forget import forget_group
    _say(gc, "/我的记录")
    usage.update(gc.db, GROUP, gc.cfg.tz)
    forget_group(gc.db, GROUP)
    assert gc.db.get(f"usage_{GROUP}") is None

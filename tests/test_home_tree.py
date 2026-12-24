"""44.0「一棵树」：背景那棵树的文件、按真实日期算的节气、数据页的年轮、灯的盏数和每周改判的句数对得上。"""
import asyncio
import json
import re
import shutil
import subprocess
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import FRIEND, GROUP, ROOT, SELF, _gc

from aigroup.eval import audit
from aigroup.web.server import RING_DOTS, GroupHome

WEB = ROOT / "aigroup" / "web"
UI = WEB / "ui"
SCENE = (UI / "scene.js").read_text(encoding="utf-8")
PAGE = (WEB / "page.html").read_text(encoding="utf-8")


def _home(cfg, brain):
    gc, ob = _gc(cfg, brain)
    return GroupHome(cfg, brain, ob, gc), gc


def test_ui_files_are_served_and_nothing_else(cfg, brain):
    home, _ = _home(cfg, brain)

    async def go():
        async with TestClient(TestServer(home.app())) as c:
            for f in sorted(UI.iterdir()):
                r = await c.get(f"/ui/{f.name}")
                if f.suffix in (".md", ".txt"):                      # 字体和图的出处说明：留在仓库里，不往外发
                    assert r.status == 404, f.name
                    continue
                assert r.status == 200 and "octet-stream" not in r.headers["Content-Type"], f.name
                want = "no-cache" if f.suffix in (".js", ".css") else "max-age"
                assert want in r.headers["Cache-Control"], f.name    # 脚本每次问一句改没改；图和字体放一个月
            for bad in ("..%2Fserver.py", "server.py", "nope.js", "..%2F..%2F..%2Fconfig.yaml", ".env"):
                assert (await c.get(f"/ui/{bad}")).status == 404, bad
            tag = (await c.get("/ui/scene.js")).headers["ETag"]
            assert (await c.get("/ui/scene.js", headers={"If-None-Match": tag})).status == 304
    asyncio.run(go())


def test_every_file_is_used_and_every_name_exists():
    names = {f.name for f in UI.iterdir() if f.suffix not in (".md", ".txt")}
    css = (UI / "song.css").read_text(encoding="utf-8")
    plates = {f"tree_{k}.webp" for k in re.search(r"const FILE = \[([^\]]+)\]", SCENE).group(1).replace('"', "").replace(" ", "").split(",")}
    used = set(re.findall(r"url\(([\w.-]+)\)", css)) | plates | {"tree_aux.png"} | set(re.findall(r'(?:src|href)="ui/([\w.-]+)"', PAGE))
    assert used == names, f"少了 / 多了：{sorted(used ^ names)}"
    assert sum(f.stat().st_size for f in UI.iterdir()) < 6_000_000                # 仓库里别越放越大


def test_one_lantern_for_each_line_of_the_week():
    n = len(re.findall(r"\[[\d.]+, [\d.]+\]", re.search(r"const LAMPS = (\[\[.*?\]\]);", SCENE, re.S).group(1)))
    assert n == audit.QUOTA                                                       # “看一句，树上亮一盏灯”：一周几句就有几盏
    assert f"uniform vec3 L[{n}]" in SCENE and f"i<{n}" in SCENE


def test_no_theme_switch_left():
    assert "gtheme" not in PAGE and 'id="theme"' not in PAGE and "data-tod" not in PAGE


NODE = """global.matchMedia=()=>({matches:false});global.window={};global.document={body:{dataset:{},classList:{add(){}}}};
require(%s);const S=window.Scene,o={now:S.todayAt(Date.parse(%s))};for(const y of [2025,2026,2027]){S.now={y,i:0,n:1,md:[2,4]};o[y]=S.TERMS.map((t,i)=>t+S.whenKey(i))}
console.log(JSON.stringify(o))"""


def test_solar_terms_fall_on_the_right_day():
    """节气是页面自己算的：拿三年里容易差一天的几个对一遍（日期照万年历）。"""
    if not shutil.which("node"):
        pytest.skip("没装 node")
    js = NODE % (json.dumps(str(UI / "scene.js")), json.dumps("2026-12-24T19:00:00+08:00"))
    r = subprocess.run(["node", "-e", js], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[:500]
    d = json.loads(r.stdout)
    assert d["now"]["i"] == 21 and d["now"]["n"] == 3 and d["now"]["md"] == [12, 24]          # 冬至第三天
    want = {"2025": ["立春02-03", "清明04-04", "小满05-21", "立秋08-07", "冬至12-21", "大寒01-20"],
            "2026": ["立春02-04", "清明04-05", "小满05-21", "立秋08-07", "冬至12-22", "小寒01-05"],
            "2027": ["立春02-04", "春分03-21", "小满05-21", "立秋08-08", "冬至12-22", "小寒01-06"]}
    for y, ts in want.items():
        assert not [t for t in ts if t not in d[y]], (y, d[y])


def test_rings_put_every_line_at_its_own_minute(cfg, brain):
    home, gc = _home(cfg, brain)
    t0 = home._day_start()
    rows = [(t0 - 86400 + 9 * 3600 + 30 * 60, FRIEND, "user"), (t0 - 86400 + 9 * 3600 + 31 * 60, SELF, "assistant"),
            (t0 - 13 * 86400 + 60, FRIEND, "user"), (t0 - 20 * 86400, FRIEND, "user")]
    rows += [(t0 - 3 * 86400 + i * 60, FRIEND, "user") for i in range(RING_DOTS + 200)] + [(t0 - 3 * 86400 + 30 + i * 3600, SELF, "assistant") for i in range(5)]
    gc.db.conn.executemany("INSERT INTO qq_group_messages(ts, group_id, user_id, role, content) VALUES (?,?,?,?,'x')", [(t, GROUP, u, r) for t, u, r in rows])
    gc.db.conn.commit()

    async def go():
        async with TestClient(TestServer(home.app())) as c:
            for q in (f"?gid={GROUP}", ""):
                days = (await (await c.get(f"/api/rings{q}")).json())["days"]
                assert len(days) == 14 and [d["msgs"] for d in days[:2]] == [1, 0]             # 14 天以前的不算
                assert days[12]["msgs"] == 2 and days[12]["her"] == 1 and days[12]["dots"] == [[570, 0], [571, 1]]
                busy = days[10]
                assert busy["msgs"] == RING_DOTS + 205 and len(busy["dots"]) == RING_DOTS      # 太多就抽着画，数还是全的
                assert sum(h for _, h in busy["dots"]) == 5                                    # 她说的一句不少
            assert (await c.get("/api/rings?gid=1")).status == 400
    asyncio.run(go())


def test_state_says_when_she_spoke_and_to_whom(cfg, brain):
    home, gc = _home(cfg, brain)
    now, t0 = time.time(), home._day_start()
    ts = max(t0 + 1, now - 30)
    c = gc.db.conn
    c.execute("INSERT INTO qq_group_messages(ts, group_id, user_id, role, content) VALUES (?,?,?,'assistant','早')", (ts, GROUP, SELF))
    c.execute("INSERT OR REPLACE INTO qq_people(user_id, name, msgs) VALUES (?,'小李',3)", (FRIEND,))
    c.execute("INSERT INTO qq_reply_effect(ts, group_id, target_uid, text) VALUES (?,?,?,'早')", (ts + 1, GROUP, FRIEND))
    c.commit()

    async def go():
        async with TestClient(TestServer(home.app())) as cl:
            d = await (await cl.get("/api/state")).json()
            lt = time.localtime(ts)
            assert d["recent_her"][0]["to"] == "小李" and d["her_at"] == [lt.tm_hour * 60 + lt.tm_min]
    asyncio.run(go())


def test_package_ships_the_tree():
    assert '"web/ui/*"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_grids_do_not_stretch():
    """上线前拿真数据量出来的：群友页的近况很长又不换行，格子没写列宽，整页撑出去两千多像素。没写列、或者写成光秃秃 1fr 的格子都会这样。"""
    css = (WEB / "tokens.css").read_text(encoding="utf-8") + "".join(re.findall(r"<style>(.*?)</style>", PAGE, re.S))
    may = {"#cur", ".iconbtn", ".kbd", ".tk"}                    # 只居中一个图标，或者格子里只有两个字
    bad = []
    for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        if re.search(r"display:(inline-)?grid", body) and sel.strip().split(",")[0].split()[-1] not in may:
            cols = re.search(r"grid-template-columns:([^;]+)", body)
            if not cols or re.search(r"(^|[\s(,])1fr", cols[1].replace(",1fr)", ",")):
                bad.append((sel.strip(), cols[1] if cols else "没写列"))
    assert not bad, bad

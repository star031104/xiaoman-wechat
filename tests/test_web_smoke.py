"""41.0 小屋巡检：页面和后端对得上；每个只读接口在一个空群上都不报错。"""
import asyncio
import importlib.util
import re
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from aigroup.web.server import GroupHome

from conftest import GROUP, _gc

CODE = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())   # 两个仓库测试放的层数不一样
PAGE = (Path(CODE) / "aigroup" / "web" / "page.html").read_text(encoding="utf-8")
SERVER = (Path(CODE) / "aigroup" / "web" / "server.py").read_text(encoding="utf-8")


def _smoke():
    spec = importlib.util.spec_from_file_location("home_smoke", Path(CODE) / "scripts" / "home_smoke.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_page_and_server_agree():
    ids = set(re.findall(r'id="([A-Za-z0-9_\-]+)"', PAGE))
    used = set(re.findall(r'\$\("([A-Za-z0-9_\-]+)"\)', PAGE))
    assert not sorted(used - ids), f"页面里用到了不存在的元素：{sorted(used - ids)}"
    routes = set(re.findall(r'r\.add_(?:get|post)\("([^"]+)"', SERVER))
    called = {u if u.startswith("/") else "/" + u for u in re.findall(r'["`\'](/?api/[A-Za-z0-9_/]+)', PAGE)}
    assert not sorted(called - routes), f"页面调了后端没有的接口：{sorted(called - routes)}"
    assert not sorted(r for r in routes if r.startswith("/api") and r not in called), "后端有页面没用到的接口"


def test_smoke_list_covers_every_get_route():
    m = _smoke()
    gets = set(re.findall(r'r\.add_get\("([^"]+)"', SERVER))
    assert gets == set(m.PLAIN) | set(m.NEEDS), f"巡检清单和后端对不上：{sorted(gets ^ (set(m.PLAIN) | set(m.NEEDS)))}"
    assert not set(m.PLAIN) & set(m.NEEDS)


def test_browser_smoke_knows_every_page():
    m = _smoke()
    assert [f"p-{p}" for p in m.PAGES] == re.findall(r'id="(p-[a-z]+)"', PAGE)
    rows = [{"p": "home", "size": "电脑", "errs": [], "over": 0, "cards": 9, "junk": [], "page": "p-home"},
            {"p": "llm", "size": "手机", "errs": [], "over": 31, "cards": 3, "junk": [], "page": "p-llm"},
            {"p": "data", "size": "电脑", "errs": ["TypeError: x is undefined"], "over": 0, "cards": 5, "junk": [], "page": "p-data"},
            {"p": "log", "size": "电脑", "errs": [], "over": 0, "cards": 1, "junk": ["余额 ¥undefined"], "page": "p-log"}]
    assert [r["p"] for r in m.browse_bad(rows)] == ["llm", "data", "log"]


def test_long_words_cannot_push_the_phone_page_wide():
    """43.1 手机上排成一列的地方写 1fr，里面有一个长的下拉选项就会把整页撑出屏幕（“人设版本”那项写长了，撑出去 203 像素）；要写 minmax(0,1fr)。"""
    from aigroup.chat.settings import KNOB_CHOICES
    assert not re.findall(r"[^{};]*\{grid-template-columns:1fr\}", PAGE)
    assert not [t[1] for v in KNOB_CHOICES.values() for t in v if len(t[1]) > 22]        # 选项写短，细说放到旁边的说明里


def test_every_plain_endpoint_answers_on_an_empty_group(cfg, brain):
    m = _smoke()
    gc, ob = _gc(cfg, brain)

    async def go():
        bad = []
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            for p in m.PLAIN:
                r = await c.get(p + (f"?gid={GROUP}" if p.startswith("/api/") else ""))
                if r.status >= 500:
                    bad.append((p, r.status, (await r.text())[:120]))
        assert not bad, bad
    asyncio.run(go())

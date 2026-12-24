"""43.0 别的线程里碰库。小屋的“数据”页偶尔空一块，就是从这儿来的。

程序里大家共用一个库连接。两个线程同时在用它，出错的种类会串：“表还没建”本来报 OperationalError，接得住；
读错误码之前别的线程正好读到一行，就成了 DatabaseError“another row available”，接不住，那个请求整个 500。
所以：只读的活另开一个只读连接（db.reader()）；要写的几处登记在 WRITERS，写明为什么没事；接“表还没建”一律接 DatabaseError。"""
import ast
import asyncio
import re
import sqlite3
import threading
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer
from conftest import GROUP, ROOT, _gc

from aigroup.eval import usage
from aigroup.eval import yearly as yearly_mod
from aigroup.web.server import GroupHome

READERS = {"_usage", "_yearly", "_yearly_png", "_rings"}                       # 只读：自己另开连接
WRITERS = {                                                          # 要写库、又用大家那个连接的：这些表启动时就建好了，不会有“表还没建”这种错
    "refit": "每晚一次：读几千条标注算发言门槛，最后写两格 kv",
    "refresh_presence": "每晚一次：最近几天的事重新算当时谁在",
    "embed_pending": "给消息补向量：时间都花在问接口上，读一次、写一次",
    "weak_labels": "每晚一次：程序推得出来的弱标签",
    "train_label_nb": "每晚一次：小判断器，最后写一格 kv",
    "forget_person": "删一个人的记录：几秒钟；要删哪些表先查过在不在",
}


def test_page_jobs_get_their_own_connection(cfg, brain, monkeypatch):
    gc, _ = _gc(cfg, brain)
    home, seen = GroupHome(cfg, brain, gc.ob, gc), {}

    def spy(name, real):
        def f(db, *a, **k):
            seen[name] = (threading.current_thread() is threading.main_thread(), db.conn is gc.db.conn)
            with pytest.raises(sqlite3.OperationalError):
                db.set("x", 1)                                       # 只读：想写也写不进去
            return real(db, *a, **k)
        return f
    monkeypatch.setattr(usage, "view", spy("usage", usage.view))
    monkeypatch.setattr(yearly_mod, "yearly", spy("yearly", yearly_mod.yearly))

    async def go():
        async with TestClient(TestServer(home.app())) as c:
            for path in ("/api/usage", "/api/yearly"):
                assert (await c.get(f"{path}?gid={GROUP}")).status == 200, path
    asyncio.run(go())
    assert seen == {"usage": (False, False), "yearly": (False, False)}


def test_ledger_survives_a_busy_main_thread(cfg, brain):
    """真撞一下：主线程一刻不停地查，另一个线程数台账（好几张表还没建）。共用一个连接时，跑几遍就错几遍。"""
    gc, _ = _gc(cfg, brain)
    now = time.time()
    gc.db.conn.executemany("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts) VALUES (?,?,?,?,?,?)",
                           [(GROUP, 1, "小王", "user", "今天吃什么" * 20, now - i) for i in range(2000)])
    gc.db.conn.execute("DROP TABLE IF EXISTS qq_files")
    gc.db.conn.commit()
    bad, stop, runs = [], [False], [0]

    def count():
        while not stop[0]:
            try:
                with gc.db.reader() as db:
                    assert len(usage.view(db, GROUP, gc.cfg.tz)) == 33
                runs[0] += 1
            except Exception as e:  # noqa: BLE001
                bad.append(f"{type(e).__name__}: {e}")
    t = threading.Thread(target=count)
    t.start()
    end = time.monotonic() + 1.0
    while time.monotonic() < end:
        gc.db.conn.execute("SELECT * FROM qq_group_messages WHERE group_id=? ORDER BY ts DESC LIMIT 200", (GROUP,)).fetchall()
    stop[0] = True
    t.join()
    assert not bad and runs[0] > 0, bad[:3]


def _off_thread() -> dict[str, str]:
    """源码里每一处 to_thread(某个函数, …)：这个函数（或者交给它的东西）碰不碰她的库。返回 {函数名: 哪个文件}。"""
    trees = {f: ast.parse(f.read_text(encoding="utf-8")) for f in (ROOT / "aigroup").rglob("*.py")}
    body: dict[str, str] = {}
    for n in (n for t in trees.values() for n in ast.walk(t) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        body[n.name] = body.get(n.name, "") + ast.unparse(n)         # 重名的算在一起：宁可多登记一处
    touches = {k for k, v in body.items() if re.search(r"\bself\.db\b", v)}
    touches |= {k for k, v in body.items() if set(re.findall(r"\bself\.(\w+)\(", v)) & touches}      # 自己不碰、叫的那个碰
    out = {}
    for f, t in trees.items():
        rel = f.relative_to(ROOT).as_posix()
        if rel.startswith("aigroup/wechat/"):                        # 微信自己的库：另一套连接，只在那个线程里用
            continue
        for n in ast.walk(t):
            if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("to_thread") and n.args:
                fn, given = ast.unparse(n.args[0]), " ".join(ast.unparse(a) for a in n.args[1:])
                name = fn.split(".")[-1]
                if (name in touches and fn.startswith("self.")) or re.search(r"\.db\b", given) or ".db." in fn:
                    out[name] = rel
    return out


def test_every_job_off_the_main_thread_is_known():
    got = _off_thread()
    assert got.pop("backup", "") == "aigroup/app.py"                 # 备份：Store.backup 自己另开两个连接
    assert set(got) == READERS | set(WRITERS), f"多了 / 少了：{set(got) ^ (READERS | set(WRITERS))}。只读的走 db.reader()；要写的想清楚再登记"
    src = (ROOT / "aigroup/web/server.py").read_text(encoding="utf-8")
    for name in ("_usage", "_yearly", "_rings"):
        body = src.split(f"def {name}(", 1)[1].split("\n    def ", 1)[0].split("\n    async def ", 1)[0]
        assert "self.db.reader()" in body, name


def test_missing_table_is_caught_whatever_it_is_called():
    narrow = [f"{f.relative_to(ROOT).as_posix()}:{i}" for f in (ROOT / "aigroup").rglob("*.py")
              for i, ln in enumerate(f.read_text(encoding="utf-8").splitlines(), 1) if re.search(r"except\b.*OperationalError", ln)]
    assert not narrow, f"接 sqlite3.DatabaseError（别的线程也在用这个连接时，“表还没建”会报成它）：{narrow}"

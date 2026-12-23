"""42.0 演练用的“沙盒”：拿她的家（config.yaml、.env、人设）和库的一份临时副本搭一个 GroupChat，说的话只记不发。

scripts/inject_eval.py 用它（认真查的演练 scripts/deep_eval.py 里也是这一套，写得早，没挪过来）。线上的库、微信、小屋都不碰。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path


_REAL_TIME = time.time

def batch_before(rows: list, i: int, gap: float = 30, most: int = 5) -> list:
    """她在第 i 条开口之前，线上会当成“这一批”的那几条：连着的、挨着不超过 gap 秒的群友消息（回放、量回忆都照这个凑，别只拿最后一句）。"""
    j = i - 1
    while j > 0 and i - j < most and rows[j - 1]["role"] == "user" and float(rows[j]["ts"]) - float(rows[j - 1]["ts"]) <= gap:
        j -= 1
    return rows[j:i]


def open_sandbox(home: Path, at_hour: int | None = None, **knobs):
    """→ (gc, gid, sent, close)。sent：她“发出去”的每一条（一条一个 segs 列表）；用完调 close() 删临时目录。
    knobs：临时改的开关（只在这个副本里生效）。
    at_hour：把钟拨到最近一次的这个钟点（只在这个进程里；close() 拨回来）。演练多半在半夜跑（白天模型双倍价），
    不拨的话她看到的是凌晨四点：困、不想看文件、“明天再说”，测不到白天的样子。"""
    tmp = Path(tempfile.mkdtemp(prefix="sandbox_"))
    if at_hour is not None:
        real = datetime.fromtimestamp(_REAL_TIME())
        want = real.replace(hour=int(at_hour), minute=0, second=0, microsecond=0)
        if want > real:
            want -= timedelta(days=1)
        back = _REAL_TIME() - want.timestamp()
        time.time = lambda: _REAL_TIME() - back
    for name in ("config.yaml", "config.llm.yaml", ".env"):
        if (home / name).exists():
            shutil.copy(home / name, tmp / name)
    if (home / "persona").exists():
        shutil.copytree(home / "persona", tmp / "persona")
    (tmp / "data").mkdir()
    db = home / "data" / "group.db"
    if db.exists():
        src = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        with sqlite3.connect(tmp / "data" / "group.db") as dst:
            src.backup(dst)
            if at_hour is not None and dst.execute("SELECT 1 FROM sqlite_master WHERE name='kv'").fetchone():
                from aigroup.core.store import rewind_kv
                rewind_kv(dst, time.time())                # 钟拨回去了：那以后才记下的状态当没发生过
        src.close()
    ids = home / "data" / "wechat" / "ids.db"
    if ids.is_file():                                     # “微信号 ↔ 编号”的对照表：不拷的话群号、人的编号是从头新编的，对不上聊天记录
        (tmp / "data" / "wechat").mkdir(parents=True, exist_ok=True)   # （密钥不拷，沙盒不读微信的库）
        src = sqlite3.connect(f"file:{ids}?mode=ro", uri=True)
        with sqlite3.connect(tmp / "data" / "wechat" / "ids.db") as dst:
            src.backup(dst)
        src.close()
    os.environ["AIGROUP_HOME"] = str(tmp)
    os.environ.setdefault("AIGROUP_CHANNEL", "wechat")
    from aigroup.brain import GroupBrain
    from aigroup.chat.group import GroupChat
    from aigroup.core.config import load_config
    from aigroup.wechat.bot import WeChatBot
    cfg = load_config(tmp / "config.yaml")
    brain = GroupBrain(cfg)
    if at_hour is not None:
        brain.now = lambda: datetime.fromtimestamp(time.time(), cfg.tz)

    class Quiet(WeChatBot):                               # 43.0 “接上了”的样子：叫停的回执、到点的提醒这些要看微信在不在
        ready = True
    ob = Quiet(dict(cfg.get("wechat") or {}), Path(cfg.root))
    her = brain.db.conn.execute("SELECT user_id FROM qq_group_messages WHERE role='assistant' AND user_id>0 ORDER BY id DESC LIMIT 1").fetchone()
    ob.self_id = getattr(ob, "self_id", None) or (int(her[0]) if her else 990001)      # 不然 @ 她认不出来
    sent: list = []

    async def send_group(gid, segs, **_):                 # 只记不发
        sent.append(segs)
        return 900000000 + len(sent)

    async def call(action, **p):
        return []
    ob.send_group, ob.call = send_group, call
    gc = GroupChat(cfg, brain, ob, 0, [ob.gid(g) for g in ob.groups], [])
    gid = sorted(gc.groups)[0]
    kv = {"pace": 0, **knobs}
    gc.g.update(kv)
    for o in gc.gover.values():
        o.update(kv)

    def close():
        for task in list(getattr(gc, "_bg", []) or []):
            task.cancel()
        time.time = _REAL_TIME
        shutil.rmtree(tmp, ignore_errors=True)
    return gc, gid, sent, close


def texts_of(sent: list) -> list[str]:
    return [str(x["data"].get("text", "")) for segs in sent for x in segs if x.get("type") == "text"]

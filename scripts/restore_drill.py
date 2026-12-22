"""42.0 恢复演练：拿一份备份，在临时目录里解开，看它是不是真的能把她救回来。只读备份、不碰线上。

    python scripts/restore_drill.py                         # 用 ~/ailife/backups/latest.tar.gz
    python scripts/restore_drill.py --tar /path/ailife-2026-12-22.tar.gz --home home/wechat
    python scripts/restore_drill.py --boot                  # 再多做一步：用解出来的这份把她起一遍（不连微信、不发群、不问模型）

查这几样（每样一行，✓ / ✗）：
  1. 压缩包打得开，里面有这个家的 config.yaml 和数据库
  2. 每个数据库完整（PRAGMA integrity_check）
  3. 聊天记录是新的（最后一条消息离备份时间不超过 26 小时；群里一天没人说话的话这条会 ✗，看一眼就行）
  4. 微信号 ↔ 编号的对照表在（data/wechat/ids.db），聊天记录里的群和人在表里都查得到——丢了它，恢复以后全对不上人
  5. 人设文件在（persona/local_*.md，或者 config.yaml 里写的那个）
  6. 钥匙缓存在不在（data/wechat/keys.json；不在只提醒：微信还登着的话能重新取）
  7. --boot：解出来的这份起得来（读配置、开库、建起 GroupChat）
备份里没有、要自己另外留的：.env（各家的 API 钥匙）、微信的 Docker 镜像（docker save）、服务器的登录钥匙。
结果写进 <home>/data/restore_drill.json（小屋和周报能看到上次演练是哪天、过没过）。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def find_home(stage: Path, name: str) -> Path | None:
    """解开的备份里，这个家在哪（ailife-日期/<目录>/config.yaml；目录名可能是 home 名也可能是老的名字）。"""
    hits = [p.parent for p in stage.rglob("config.yaml")]
    for h in hits:
        if h.name == name:
            return h
    return hits[0] if len(hits) == 1 else None


def check_db(path: Path) -> tuple[bool, str]:
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        r = c.execute("PRAGMA integrity_check").fetchone()[0]
        c.close()
        return r == "ok", str(r)[:80]
    except sqlite3.Error as e:
        return False, str(e)[:80]


def drill(tar_path: Path, home_name: str, stage: Path, now: float | None = None) -> dict:
    """→ {"ok", "backup", "checks": [{"name", "ok", "note", "warn"}]}。warn=True 的不算不过，只提醒。"""
    now = now or time.time()
    checks: list[dict] = []

    def add(name: str, ok: bool, note: str = "", warn: bool = False):
        checks.append({"name": name, "ok": bool(ok), "note": note, "warn": warn})
    try:
        with tarfile.open(tar_path) as t:
            try:
                t.extractall(stage, filter="data")
            except TypeError:                               # 老一点的 Python 没有 filter 这个参数
                t.extractall(stage)
    except Exception as e:  # noqa: BLE001
        add("压缩包打得开", False, str(e)[:80])
        return {"ok": False, "backup": tar_path.name, "ts": now, "checks": checks}
    home = find_home(stage, home_name)
    db = (home / "data" / "group.db") if home else None
    add("压缩包打得开，有这个家的配置和数据库", bool(home and db.exists()), str(home.relative_to(stage)) if home else "没找到 config.yaml")
    if not home or not db.exists():
        return {"ok": False, "backup": tar_path.name, "ts": now, "checks": checks}
    dbs = sorted((home / "data").glob("*.db")) + sorted((home / "data" / "wechat").glob("*.db"))
    bad = [f"{p.name}: {why}" for p, (ok, why) in ((p, check_db(p)) for p in dbs) if not ok]
    add(f"{len(dbs)} 个数据库都完整", not bad, "；".join(bad) or "、".join(p.name for p in dbs))
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    n, last = c.execute("SELECT COUNT(*), MAX(ts) FROM qq_group_messages").fetchone()
    facts = c.execute("SELECT COUNT(*) FROM qq_facts").fetchone()[0] if c.execute(
        "SELECT 1 FROM sqlite_master WHERE name='qq_facts'").fetchone() else 0
    made = tar_path.stat().st_mtime
    age_h = (made - float(last or 0)) / 3600
    add("聊天记录是新的", bool(last) and age_h <= 26, f"{n} 条消息、{facts} 条记下的事；最后一条消息在备份前 {age_h:.1f} 小时", warn=bool(last) and age_h > 26)
    ids = home / "data" / "wechat" / "ids.db"
    if ids.exists():
        ic = sqlite3.connect(f"file:{ids}?mode=ro", uri=True)
        have = {r[0] for r in ic.execute("SELECT id FROM ids")}
        ic.close()
        since = float(last or 0) - 14 * 86400
        gids = {r[0] for r in c.execute("SELECT DISTINCT group_id FROM qq_group_messages WHERE ts>?", (since,))}
        uids = {r[0] for r in c.execute("SELECT DISTINCT user_id FROM qq_group_messages WHERE ts>? AND role='user' AND user_id>0", (since,))}
        miss = [x for x in gids | uids if x not in have]
        add("微信号和编号的对照表在，近两周的群和人都查得到", not miss, f"表里 {len(have)} 个编号；" + (f"{len(miss)} 个查不到" if miss else f"{len(gids)} 个群、{len(uids)} 个人都在"))
    else:
        add("微信号和编号的对照表在", False, "备份里没有 data/wechat/ids.db：恢复以后人和群的编号会从头新编，记的事对不上人（42.0 起备份会带上它）")
    c.close()
    per = sorted(p.name for p in (home / "persona").glob("*.md")) if (home / "persona").exists() else []
    add("人设文件在", bool(per), "、".join(per) or "persona/ 下没有 .md")
    keys = home / "data" / "wechat" / "keys.json"
    add("微信数据库的钥匙缓存在", keys.exists(), "在" if keys.exists() else "不在（微信还登着的话启动时能重新取；换机器 / 重装容器前先确认）", warn=not keys.exists())
    ok = all(x["ok"] or x["warn"] for x in checks)
    return {"ok": ok, "backup": tar_path.name, "ts": now, "home": str(home), "checks": checks}


def boot(home: Path) -> tuple[bool, str]:
    """用解出来的这份把她起一遍：读配置、开库、建 GroupChat。不连微信、不发群、不问模型。"""
    os.environ["AIGROUP_HOME"] = str(home)
    os.environ.setdefault("AIGROUP_CHANNEL", "wechat")
    try:
        from aigroup.brain import GroupBrain
        from aigroup.chat.group import GroupChat
        from aigroup.core.config import load_config
        from aigroup.wechat.bot import WeChatBot
        cfg = load_config(home / "config.yaml")
        brain = GroupBrain(cfg)
        ob = WeChatBot(dict(cfg.get("wechat") or {}), Path(cfg.root))
        gc = GroupChat(cfg, brain, ob, 0, [ob.gid(g) for g in ob.groups], [])
        n = brain.db.conn.execute("SELECT COUNT(*) FROM qq_group_messages").fetchone()[0]
        return True, f"起来了：{len(gc.groups)} 个群，库里 {n} 条消息，人设是「{brain.persona.name}」"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"[:160]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tar", default="", help="哪份备份；不写 = ~/ailife/backups/latest.tar.gz")
    ap.add_argument("--home", default="home/wechat", help="演练哪个家（结果也写回这个家的 data/）")
    ap.add_argument("--boot", action="store_true", help="再用解出来的这份把她起一遍")
    a = ap.parse_args()
    tar_path = Path(a.tar) if a.tar else Path(os.environ.get("AILIFE_BACKUPS") or Path.home() / "ailife" / "backups") / "latest.tar.gz"
    if not tar_path.exists():
        print(f"没有这份备份：{tar_path}")
        return 2
    tar_path = tar_path.resolve()
    live = (ROOT / a.home) if not Path(a.home).is_absolute() else Path(a.home)
    stage = Path(tempfile.mkdtemp(prefix="restore_drill_"))
    try:
        res = drill(tar_path, live.name, stage)
        if a.boot and res.get("home"):
            h = Path(res["home"])
            if (live / ".env").exists():                    # 备份里不带 .env：演练时借线上的（只读着用）
                shutil.copy(live / ".env", h / ".env")
            for extra in (live / "persona").glob("*.md") if (live / "persona").exists() else []:
                if not (h / "persona" / extra.name).exists():   # 仓库里自带的人设模板不在备份里：照线上的补上再起
                    (h / "persona").mkdir(exist_ok=True)
                    shutil.copy(extra, h / "persona" / extra.name)
            ok, note = boot(h)
            res["checks"].append({"name": "解出来的这份起得来", "ok": ok, "note": note, "warn": False})
            res["ok"] = res["ok"] and ok
        res.pop("home", None)
        size = tar_path.stat().st_size / 1e6
        print(f"恢复演练：{tar_path.name}（{size:.1f} MB，{time.strftime('%m-%d %H:%M', time.localtime(tar_path.stat().st_mtime))} 做的）")
        for x in res["checks"]:
            print(f"  {'✓' if x['ok'] else ('!' if x['warn'] else '✗')} {x['name']}　{x['note']}")
        print("过了" if res["ok"] else "没过：上面打 ✗ 的要补")
        print("备份里没有、要自己另外留的：.env（API 钥匙）、微信的 Docker 镜像、服务器的登录钥匙")
        try:
            (live / "data").mkdir(parents=True, exist_ok=True)
            (live / "data" / "restore_drill.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as e:
            print(f"（结果没写成：{e}）")
        return 0 if res["ok"] else 1
    finally:
        shutil.rmtree(stage, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

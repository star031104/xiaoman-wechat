"""42.0 恢复演练：备份解得开、库完整、对照表在不在、人设在不在。"""
import importlib.util
import sqlite3
import tarfile
import time
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())


def _load():
    spec = importlib.util.spec_from_file_location("restore_drill_script", ROOT / "scripts" / "restore_drill.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _backup(tmp: Path, ids=True, persona=True, keys=True, fresh=True, unknown_user=False) -> Path:
    home = tmp / "src" / "ailife-2026-12-23" / "wechat"
    (home / "data" / "wechat").mkdir(parents=True)
    (home / "config.yaml").write_text("channel: wechat\n", encoding="utf-8")
    c = sqlite3.connect(home / "data" / "group.db")
    c.execute("CREATE TABLE qq_group_messages(id INTEGER PRIMARY KEY, ts REAL, group_id INTEGER, user_id INTEGER, role TEXT, content TEXT)")
    c.execute("CREATE TABLE qq_facts(id INTEGER PRIMARY KEY, text TEXT)")
    now = time.time()
    last = now - (3600 if fresh else 50 * 3600)
    c.executemany("INSERT INTO qq_group_messages(ts, group_id, user_id, role, content) VALUES (?,?,?,?,?)",
                  [(last - 60, 10001, 10002, "user", "在吗"), (last, 10001, 10099 if unknown_user else 10003, "user", "在")])
    c.execute("INSERT INTO qq_facts(text) VALUES ('x')")
    c.commit()
    c.close()
    if ids:
        ic = sqlite3.connect(home / "data" / "wechat" / "ids.db")
        ic.execute("CREATE TABLE ids(id INTEGER PRIMARY KEY AUTOINCREMENT, wxid TEXT UNIQUE)")
        ic.executemany("INSERT INTO ids(id, wxid) VALUES (?,?)", [(10001, "g@chatroom"), (10002, "wxid_a"), (10003, "wxid_b")])
        ic.commit()
        ic.close()
    if persona:
        (home / "persona").mkdir()
        (home / "persona" / "local_x.md").write_text("# 她是谁\n", encoding="utf-8")
    if keys:
        (home / "data" / "wechat" / "keys.json").write_text("{}", encoding="utf-8")
    tar = tmp / "ailife-2026-12-23.tar.gz"
    with tarfile.open(tar, "w:gz") as t:
        t.add(tmp / "src" / "ailife-2026-12-23", arcname="ailife-2026-12-23")
    return tar


def _run(tmp_path, **kw):
    m = _load()
    tar = _backup(tmp_path, **kw)
    stage = tmp_path / "stage"
    stage.mkdir()
    res = m.drill(tar, "wechat", stage)
    return res, {x["name"]: x for x in res["checks"]}


def test_a_good_backup_passes(tmp_path):
    res, by = _run(tmp_path)
    assert res["ok"] and all(x["ok"] for x in res["checks"]) and len(res["checks"]) == 6
    assert "2 条消息、1 条记下的事" in by["聊天记录是新的"]["note"] and "1 个群、2 个人都在" in by["微信号和编号的对照表在，近两周的群和人都查得到"]["note"]


def test_missing_id_map_fails(tmp_path):
    res, by = _run(tmp_path, ids=False)
    assert not res["ok"] and not by["微信号和编号的对照表在"]["ok"] and "从头新编" in by["微信号和编号的对照表在"]["note"]


def test_people_missing_from_the_map_fail(tmp_path):
    res, by = _run(tmp_path, unknown_user=True)
    assert not res["ok"] and "1 个查不到" in by["微信号和编号的对照表在，近两周的群和人都查得到"]["note"]


def test_stale_chat_and_missing_keys_only_warn(tmp_path):
    res, by = _run(tmp_path, fresh=False, keys=False)
    assert res["ok"] and by["聊天记录是新的"]["warn"] and by["微信数据库的钥匙缓存在"]["warn"] and not by["微信数据库的钥匙缓存在"]["ok"]


def test_missing_persona_fails_and_bad_tar_is_reported(tmp_path):
    res, by = _run(tmp_path, persona=False)
    assert not res["ok"] and not by["人设文件在"]["ok"]
    m = _load()
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(b"not a tar")
    (tmp_path / "s2").mkdir()
    r = m.drill(bad, "wechat", tmp_path / "s2")
    assert not r["ok"] and r["checks"][0]["name"] == "压缩包打得开"


def test_backup_script_takes_the_id_map_and_keys():
    f = ROOT / "deploy" / "server" / "ops.py"
    if not f.exists():
        import pytest
        pytest.skip("这个仓库里没有服务器上的运维脚本")
    src = f.read_text(encoding="utf-8")
    assert '(d / "data" / "wechat").glob("*.db")' in src and '"data/wechat/keys.json"' in src

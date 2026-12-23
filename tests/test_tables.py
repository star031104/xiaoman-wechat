"""42.1 数据清单（core/tables.py）和删干净（memory/forget.py）。

- 代码里建的每张表都登记了主人、留多久、删人删群怎么办；新加的表、新加的列没登记，这里会红。
- 把 42 张表每张都放上一个人的东西，删完整个库、整个 data 文件夹里翻不到他的编号和名字。
"""
import asyncio
import json
import logging
import re
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from aigroup.core.modules import NAMES
from aigroup.core.tables import MSG, PERSON, PLAIN, TABLES
from aigroup.memory import forget as F

from conftest import FRIEND, FRIEND2, GROUP, GROUP2, _gc, _msg, _run

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
NAME, NICK, CALL = "柳树下的猫", "阿柳", "柳哥"           # 他的群名片、外号、称呼
OTHER = "柳树下的猫薄荷"                                  # 另一个人的名字里正好含着他的名字
UID, UID2 = FRIEND, FRIEND2


def _full(gc):
    """GroupChat 开机时建了三十来张，剩下的用到才建：都建出来。"""
    from aigroup.agent.deep import REPORTS_SCHEMA
    from aigroup.chat import vision
    from aigroup.chat.articles import SCHEMA as ART
    from aigroup.chat.feed import SCHEMA as FEED
    from aigroup.chat.files import SCHEMA as FILES
    from aigroup.eval import audit, calib
    from aigroup.memory import ledger, standby
    c = gc.db.conn
    for s in (REPORTS_SCHEMA, ART, FEED, FILES, ledger.SCHEMA):
        c.executescript(s)
    vision.ensure_schema(c)
    audit.ensure(gc.db)
    calib.ensure(gc.db)
    standby.ensure(gc.db)
    c.commit()
    return gc


def _cols(db, t):
    return {r[1]: (r[2] or "").upper() for r in db.conn.execute(f"PRAGMA table_info({t})")}


def _in_code():
    out = set()
    for p in (ROOT / "aigroup").rglob("*.py"):
        out |= set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", p.read_text(encoding="utf-8")))
    return out


@pytest.fixture
def gc(cfg, brain):
    return _full(_gc(cfg, brain)[0])


# ---------------- 清单本身 ----------------
def test_every_table_is_registered(gc):
    assert _in_code() == set(TABLES), "新加的表要在 core/tables.py 登记：谁的、存什么、留多久、删人删群怎么办"
    have = {r[0] for r in gc.db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert have == set(TABLES) - {"ids"}, "测试里没把表建全：新表也加进 _full()"
    assert all(t.owner in NAMES and t.what and t.keep for t in TABLES.values())


def test_every_column_says_what_happens(gc):
    """看着像人的列（编号、名字）和装着一段话的列，都得说清楚删人时怎么办；写在清单里的列也得真有。"""
    bad = []
    for name, t in TABLES.items():
        cols = {"id": "INTEGER", "wxid": "TEXT"} if name == "ids" else _cols(gc.db, name)
        said = {*t.own, *t.asked, t.via, t.among, *t.only, *t.trim, *t.blank, *t.cut, *t.words, *t.said, *t.other, t.theirs.partition("=")[0]} - {""}
        bad += [f"{name}.{c} 写在清单里，表上没有" for c in said - set(cols)]
        for c, ty in cols.items():
            if c in said:
                continue
            if c in PERSON:
                bad.append(f"{name}.{c} 看着像人，没说删人时怎么办")
            elif ("TEXT" in ty or not ty) and c not in PLAIN and name != "kv":
                bad.append(f"{name}.{c} 是一段字，没说删人时怎么办（不会有人名和原话就加进 PLAIN）")
        if "group_id" not in cols and not t.group and not t.via and name != "kv":
            bad.append(f"{name} 没有群号，没说删群时怎么办")
    assert not bad, "\n".join(bad)


def test_docs_are_current():
    import importlib.util
    spec = importlib.util.spec_from_file_location("data_map", ROOT / "scripts" / "data_map.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.render() == (ROOT / "docs" / "数据清单.md").read_text(encoding="utf-8"), "跑一下 python scripts/data_map.py --write"


# ---------------- 删一个人 ----------------
SAMPLES = (f"{NAME}：我周六去面试", f"#12 [21:00] {CALL}（{NAME}）：‹我周六去面试›\n#13 [21:01] {OTHER}：‹加油›\n#14 [21:02] 你：{NICK}稳的",
           f"{NAME}最近在投简历。大家周五打球。", json.dumps([f"{NAME}：在吗", "她：在"], ensure_ascii=False),
           json.dumps({"who": NAME, "t": "面试"}, ensure_ascii=False), json.dumps([{"uid": UID, "x": "面试"}, {"uid": UID2, "x": "打球"}], ensure_ascii=False))


def _fill(gc, gid=GROUP):
    """每张表放两行他的（或者提到他的）、一行别人的。看着像人的列填上他，装着一段话的列轮着填各种写法。"""
    db, now = gc.db, time.time()
    c = db.conn
    gc._record(gid, UID, NAME, "我周六去面试，紧张", 501)
    gc._record(gid, UID2, OTHER, f"[回复别人的「我周六去面试」] {NICK}加油", 502, reply_to=501)
    gc._record(gid, 0, "小满", f"{NICK}稳的", 503, role="assistant")
    mine, theirs = (c.execute(f"SELECT id FROM {MSG} WHERE qq_msg_id=? AND group_id=?", (m, gid)).fetchone()[0] for m in (501, 502))
    gc.set_aliases(UID, [NICK])
    gc._set_profile(UID, gid, {"称呼": CALL, "近况": "在投简历"})
    gc._set_profile(UID2, gid, {"称呼": "小薄荷", "群里关系": f"和{NAME}是同学；爱打球"})
    lists = {"among", "only", "trim"}
    c.execute("INSERT INTO qq_mem_runs(group_id, ts) VALUES (?,?)", (gid, now))
    for name, t in TABLES.items():
        if name in ("kv", "ids", MSG, "qq_people", "qq_profiles"):
            continue
        cols = _cols(db, name)
        kind = {**{x: "own" for x in t.own}, **{x: "asked" for x in t.asked}, **{x: "blank" for x in t.blank}, t.via: "via", t.among: "among",
                **{x: "only" for x in t.only}, **{x: "trim" for x in t.trim}, **{x: "cut" for x in t.cut}, **{x: "words" for x in t.words}, **{x: "words" for x in t.said}}
        for k in range(len(SAMPLES) + 1):
            his = k < len(SAMPLES)
            row = {}
            for i, (col, ty) in enumerate(cols.items()):
                how = kind.get(col, "")
                if col == "id":
                    continue
                if col == "group_id":
                    row[col] = gid
                elif how == "via":
                    row[col] = (mine if his else theirs) if name != "qq_embed" else (mine if k == 0 else theirs if k == 1 else 90000 + k)
                elif how in ("own", "blank") and "INT" in ty:
                    row[col] = UID if his else UID2
                elif how in ("asked", "blank"):
                    row[col] = NAME if his else OTHER
                elif how in lists:
                    ids = [UID] if k == 0 else [UID, UID2] if his else [UID2]
                    row[col] = ",".join(map(str, ids)) if col in ("speakers", "heard_by") else json.dumps(ids)
                elif how in ("cut", "words"):
                    row[col] = SAMPLES[(k + i) % len(SAMPLES)] if his else "大家周五打球"
                elif col in t.other and col not in ("msg_id", "her_ids"):
                    row[col] = "别人的东西"
                elif "BLOB" in ty:
                    row[col] = b"x"
                elif "TEXT" in ty or not ty:
                    row[col] = json.dumps([gid]) if col == "groups" else "[]" if col == "her_ids" else f"{gid % 10000:04d}-{k}-{i}-{name}"
                elif col == "run_id":
                    row[col] = c.execute("SELECT MAX(id) FROM qq_mem_runs").fetchone()[0]
                else:
                    row[col] = now
            try:
                c.execute(f"INSERT INTO {name}({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
            except Exception as e:  # noqa: BLE001
                if "UNIQUE" not in str(e):                    # 一个人一行的表（画像、城市）：放一行就够
                    raise
    for k, v in {f"qq_state_{gid}_{UID}": {"mood": "紧张"}, f"qq_group_notes_{gid}": f"- {NAME}在投简历\n- 周五打球",
                 f"qq_self_notes_{gid}": "我养了猫", f"qq_members_{gid}": {str(UID): NAME, str(UID2): OTHER}, "qq_birthdays": {str(UID): "03-01", str(UID2): "04-02"},
                 f"qq_reltone_{gid}": {"ts": now, "pairs": {f"{UID}-{UID2}": {"tone": "熟", "a": NAME, "b": OTHER}}},
                 f"qq_bids_{gid}": [{"who": NAME, "her": "在"}, {"who": OTHER, "her": "在"}], f"feed_interests_{gid}": [{"topic": "球", "who": [NAME, OTHER], "w": 1.0}],
                 f"qq_daily_{gid}_2026-12-20": {"day": "2026-12-20", "top": [[NAME, 12], [OTHER, 3]], "highlights": [f"{NICK}说要面试"]},
                 f"qq_talkmult_{gid}": {"mult": 0.5, "until": now, "by": UID, "ts": now}, f"qq_optout_{gid}": [UID], f"qq_seeded_{gid}": [UID, UID2],
                 "qq_img_abc": f"聊天截图，{NAME}说面试"}.items():
        db.set(k, v)
    data = Path(db.path).parent
    (data / "mem_review").mkdir(exist_ok=True)
    (data / "mem_review" / "export-1.json").write_text(json.dumps({
        "members": {str(UID): {"name": NAME}, str(UID2): {"name": OTHER}}, "messages": [[1, "12-20 21:00", UID, "我周六去面试"], [2, "12-20 21:01", UID2, "打球"]],
        "facts": [{"id": 3, "about": UID, "text": "在投简历"}, {"id": 4, "about": UID2, "text": "爱打球"}]}, ensure_ascii=False), encoding="utf-8")
    (data / "mem_review" / "export-1.txt").write_text(f"1 12-20 21:00 {NAME}：我周六去面试\n2 12-20 21:01 {OTHER}：打球\n", encoding="utf-8")
    c.commit()


def _dump(db) -> str:
    """整个库里的字，一格一行：表.列｜内容。"""
    out = []
    for name in TABLES:
        if name == "ids":
            continue
        for r in db.conn.execute(f"SELECT * FROM {name}"):
            out += [f"{name}.{k}｜{r[k]}" for k in r.keys() if isinstance(r[k], (str, int)) and not isinstance(r[k], bool)]
    return "\n".join(out)


def _mentions(text: str) -> list[str]:
    """哪几格里还有他：名字（别人的长名字里含着的不算）、外号、称呼、编号。"""
    t = text.replace(OTHER, "〇")
    return [ln for ln in t.split("\n") if any(x in ln for x in (NAME, NICK, CALL, str(UID)))]


def test_forget_person_leaves_nothing(gc):
    _fill(gc)
    db = gc.db
    assert len({ln.split(".")[0] for ln in _mentions(_dump(db))}) > 35, "样例没放满：每张表都该有他"
    n = F.forget_person(db, UID, keep=gc.aliases)
    left = _mentions(_dump(db))
    ok = (f"{MSG}.content｜[回复别人的「…」]", f"kv.k｜qq_optout_{GROUP}", f"kv.v｜[{UID}", 'kv.v｜{"' + str(UID))      # 别人自己说的话；别理我；种子灌过的记号；删过的记号
    assert [ln for ln in left if not ln.startswith(ok)] == []
    assert db.get(f"qq_optout_{GROUP}") == [UID] and db.get(f"qq_seeded_{GROUP}") == [UID, UID2]
    assert "我周六去面试" not in _dump(db) and "投简历" not in _dump(db), "他的原话、记的关于他的事还在"
    # 别人的都还在：每张表里别人那一行没被误删
    for name in TABLES:
        if name not in ("ids", "kv", "qq_episodes", "qq_embed", "qq_prompt"):
            assert db.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] >= 1, name
    assert db.get(f"qq_members_{GROUP}") == {str(UID2): OTHER} and db.get("qq_birthdays") == {str(UID2): "04-02"}
    assert db.get(f"qq_bids_{GROUP}") == [{"who": OTHER, "her": "在"}] and db.get(f"feed_interests_{GROUP}")[0]["who"] == [OTHER]
    assert db.get(f"qq_daily_{GROUP}_2026-12-20")["top"] == [[OTHER, 3]]
    assert "周五打球" in db.get(f"qq_group_notes_{GROUP}") and db.get(f"qq_self_notes_{GROUP}") == "我养了猫"
    assert db.get(f"qq_talkmult_{GROUP}")["mult"] == 0.5, "有人让她少说点：还算数，只是不记是谁说的"
    prof = json.loads(db.conn.execute("SELECT profile FROM qq_profiles WHERE user_id=?", (UID2,)).fetchone()[0])
    assert prof["群里关系"] == "爱打球" and prof["称呼"] == "小薄荷"
    said = db.conn.execute(f"SELECT content FROM {MSG} WHERE user_id=?", (UID2,)).fetchone()[0]
    assert said == f"[回复别人的「…」] {NICK}加油"                       # 别人自己的话不动，引用他的那几个字抹掉
    assert n[MSG] == 1 and n["kv"] >= 6
    d = json.loads((Path(db.path).parent / "mem_review" / "export-1.json").read_text(encoding="utf-8"))
    assert d == {"members": {str(UID2): {"name": OTHER}}, "messages": [[2, "12-20 21:01", UID2, "打球"]], "facts": [{"id": 4, "about": UID2, "text": "爱打球"}]}
    assert (Path(db.path).parent / "mem_review" / "export-1.txt").read_text(encoding="utf-8") == f"2 12-20 21:01 {OTHER}：打球\n"
    raw = b"".join(p.read_bytes() for p in Path(db.path).parent.glob(Path(db.path).name + "*"))
    assert "我周六去面试".encode() not in raw, "库文件的空档里还留着删掉的字"


def test_old_deletions_are_wiped_from_the_file(gc):
    """以前到期清掉的行（那时候没抹零），字还躺在库文件的空档里：删他的时候一起整理掉。"""
    c = gc.db.conn
    c.execute("PRAGMA secure_delete=OFF").fetchall()
    c.executemany("INSERT INTO qq_events(ts, group_id, kind, note) VALUES (1, ?, 'x', ?)", [(GROUP, f"{NAME}上个月说的老话{k}" * 20) for k in range(200)])
    c.commit()
    c.execute("DELETE FROM qq_events")
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    raw = lambda: b"".join(p.read_bytes() for p in Path(gc.db.path).parent.glob(Path(gc.db.path).name + "*"))         # noqa: E731
    assert "上个月说的老话".encode() in raw(), "没留下空档，没测到东西"
    gc._record(GROUP, UID, NAME, "在吗", 1)
    F.forget_person(gc.db, UID)
    assert "上个月说的老话".encode() not in raw()


def test_forget_person_twice_and_unknown(gc):
    _fill(gc)
    F.forget_person(gc.db, UID)
    again = F.forget_person(gc.db, UID)
    assert {k: v for k, v in again.items() if v} == {}
    assert {k: v for k, v in F.forget_person(gc.db, 12345678).items() if v} == {}


def test_export_is_exactly_what_gets_deleted(gc):
    _fill(gc)
    d, n = F.export_person(gc.db, UID), F.count_person(gc.db, UID)
    assert d["messages"][0]["content"] == "我周六去面试，紧张" and NAME in d["names"]
    for k in ("people", "profiles", "facts", "plans", "where", "closeness", "files", "articles", "images", "promises", "asks", "deep_reports"):
        assert len(d[k]) == n[MSG if k == "messages" else f"qq_{k}"] >= 1, k
    assert f"qq_state_{GROUP}_{UID}" in d["notes"] and "episodes" not in d
    assert "打球" not in json.dumps(d["images"] + d["files"], ensure_ascii=False)
    json.dumps(d, ensure_ascii=False, default=str)
    F.forget_person(gc.db, UID)
    assert not any(v for k, v in F.export_person(gc.db, UID).items() if k not in ("user_id",))


def test_same_name_as_someone_else_is_not_masked(gc):
    """和别人重名：只按编号删，不在字里乱抹。"""
    gc._record(GROUP, UID, "小张", "我来了", 1)
    gc._record(GROUP, UID2, "小张", "我也是小张", 2)
    gc.db.set(f"qq_group_notes_{GROUP}", "小张爱打球")
    F.forget_person(gc.db, UID, keep=gc.aliases)
    assert gc.db.get(f"qq_group_notes_{GROUP}") == "小张爱打球"
    assert gc.db.conn.execute(f"SELECT COUNT(*) FROM {MSG}").fetchone()[0] == 1


def test_eraser_on_text():
    e = F.Eraser(10003, ["小王", "AK"], ["小王子", "小李"])
    assert e.text("小王子来了。小王来了。") == "小王子来了。" and e.text("BAKE 好吃") == "BAKE 好吃" and e.text("ak 也在") == ""
    assert e.text("#3 [12-20 21:00] 小王：‹在›\n#4 [21:01] 小李：‹在›") == "#4 [21:01] 小李：‹在›"
    assert e.text("- 小李：好 / 小王：不好 → 该接") == "- 小李：好"
    assert e.text("小王爱打球。小李爱唱歌；AK 也去了。") == "小李爱唱歌；"
    assert e.text("和谁都没关系\n\n第二段") == "和谁都没关系\n\n第二段"
    assert e.value({"10003-10009": 1, "10009": 2}) == {"10009": 2}
    assert e.value([{"msg_id": 10003, "text": "在"}]) == [{"msg_id": 10003, "text": "在"}]       # 消息编号碰巧和他的编号一样：不算他
    assert e.value([{"uid": 10003, "text": "在"}, {"uid": 10009, "by": 10003, "text": "好"}]) == []
    assert e.value({"uid": 10009, "ids": [10003, 5]}) == {"uid": 10009, "ids": [10003, 5]}
    assert e.value({"编了小王的事": {"n": 3}, "太长": {"n": 1}}) == {"太长": {"n": 1}}
    assert e.cell('{"a": "天气好；小王来了；半截的 JSON') == '{"a": "天气好；半截的 JSON'
    assert e.cell('{"who": "小王", "t": "面试"}') == "" and e.cell("[1, 2]") == "[1, 2]"
    assert e.text("profile:10003") == "" and e.text("fact:10003") == "fact:10003"


def test_log_lines_are_removed(gc):
    log = Path(gc.db.path).parent / "logs"
    log.mkdir(exist_ok=True)
    p = log / "group.log"
    h = RotatingFileHandler(p, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s | %(message)s", "%m-%d %H:%M:%S"))
    root = logging.getLogger()
    root.addHandler(h)
    try:
        gc._record(GROUP, UID, NAME, "在", 1)
        lg = logging.getLogger("aigroup.text.group")
        lg.warning("群：收到「我周六去面试」\n第二行也是原话")
        logging.getLogger("aigroup.group").warning("%s 的熟悉度变了", NAME)
        logging.getLogger("aigroup.group").warning("微信连上了")
        F.forget_person(gc.db, UID)
        logging.getLogger("aigroup.group").warning("删完接着写")
        h.flush()
    finally:
        root.removeHandler(h)
        h.close()
    got = p.read_text(encoding="utf-8")
    assert "微信连上了" in got and "删完接着写" in got
    assert NAME not in got and "面试" not in got and "第二行" not in got and "\x00" not in got


def test_sticker_file_goes_with_him(gc):
    from aigroup.core.store import Store  # noqa: F401
    d = Path(gc.db.path).parent / "stickers"
    d.mkdir(exist_ok=True)
    for k, users in (("a" * 32, [UID]), ("b" * 32, [UID, UID2])):
        (d / f"{k}.jpg").write_bytes(b"x")
        gc.db.conn.execute("INSERT INTO qq_stickers(key, path, groups, users) VALUES (?,?,?,?)", (k, f"{k}.jpg", json.dumps([GROUP]), json.dumps(users)))
    gc._record(GROUP, UID, NAME, "在", 1)
    F.forget_person(gc.db, UID)
    assert sorted(p.name[0] for p in d.iterdir()) == ["b"]
    assert [json.loads(r[0]) for r in gc.db.conn.execute("SELECT users FROM qq_stickers")] == [[UID2]]


# ---------------- 删完不会自己回来 ----------------
def test_catch_up_does_not_bring_it_back(cfg, brain):
    """接上微信会从本地库补最近几十条：他删之前说的话不在她库里，不能当成“没见过的”又补回来。"""
    gc, ob = _gc(cfg, brain)
    now = time.time()
    old = [{"message_id": 1, "user_id": UID, "time": now - 600, "sender": {"card": NAME}, "message": [{"type": "text", "data": {"text": "我周六去面试"}}]},
           {"message_id": 2, "user_id": UID2, "time": now - 500, "sender": {"card": "阿杰"}, "message": [{"type": "text", "data": {"text": "加油"}}]}]
    new = {"message_id": 3, "user_id": UID, "time": now + 5, "sender": {"card": NAME}, "message": [{"type": "text", "data": {"text": "删完以后说的"}}]}
    hist = {"messages": list(old)}
    ob.history_by_id = True
    orig = ob.call

    async def call(action, **kw):
        return hist if action == "get_group_msg_history" else await orig(action, **kw)
    ob.call = call
    asyncio.run(gc._catch_up_group(GROUP))
    says = lambda: [r[0] for r in gc.db.conn.execute(f"SELECT content FROM {MSG} WHERE role='user' ORDER BY id")]      # noqa: E731
    assert says() == ["我周六去面试", "加油"]
    F.forget_person(gc.db, UID)
    hist["messages"].append(new)
    asyncio.run(gc._catch_up_group(GROUP))
    assert says() == ["加油", "删完以后说的"]
    F.forget_group(gc.db, GROUP)
    hist["messages"] = list(old)
    asyncio.run(gc._catch_up_group(GROUP))
    assert says() == []


def test_old_event_replayed_after_erase_is_ignored(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc._record(GROUP, UID, NAME, "在", 1)
    F.forget_person(gc.db, UID)
    ev = _msg(UID, NAME, "我周六去面试", 7)
    ev["time"] = time.time() - 60
    _run(gc, ev)
    assert gc.db.conn.execute(f"SELECT COUNT(*) FROM {MSG} WHERE user_id=?", (UID,)).fetchone()[0] == 0


# ---------------- 群友自己发命令 ----------------
def _say(ob):
    return [str(s["data"].get("text", "")) for _, segs in ob.sent for s in segs if s.get("type") == "text"]


def test_records_command_tells_the_truth(cfg, brain):
    gc, ob = _gc(cfg, brain)
    _full(gc)
    rid = gc._record(GROUP, UID, NAME, "[文件:简历.pdf（你没打开看）]", 1)
    gc.note_file(GROUP, rid, UID, NAME, {"name": "简历.pdf"})
    gc.memory.recall(GROUP, "简历 文件")                                   # 让回忆的索引先建好
    _run(gc, _msg(UID, NAME, "/我的记录", 2))
    assert "1 个文件" in _say(ob)[-1] and "2 条聊天" in _say(ob)[-1]
    _run(gc, _msg(UID, NAME, "/删除我的记录", 3))
    assert "确认" in _say(ob)[-1] and "备份" in _say(ob)[-1]
    assert gc.db.conn.execute("SELECT COUNT(*) FROM qq_files").fetchone()[0] == 1, "没说确认就不删"
    _run(gc, _msg(UID, NAME, "/删除我的记录 确认", 4))
    said = _say(ob)[-1]
    assert "备份" in said and "别人" in said and NAME not in said          # 说清还剩什么；这句回话自己也会记下来，不带他的名字
    assert gc.db.conn.execute("SELECT COUNT(*) FROM qq_files").fetchone()[0] == 0
    assert [ln for ln in _mentions(_dump(gc.db)) if not ln.startswith("kv.v｜{")] == []
    assert "简历" not in json.dumps(gc.memory.recall(GROUP, "简历 文件")["messages"], ensure_ascii=False, default=str), "回忆的索引里还有他的话"


def test_only_your_own_records(cfg, brain):
    gc, ob = _gc(cfg, brain)
    gc._record(GROUP, UID2, "阿杰", "我也是", 1)
    _run(gc, _msg(UID, NAME, "/删除我的记录 确认", 2))
    assert gc.db.conn.execute(f"SELECT COUNT(*) FROM {MSG} WHERE user_id=?", (UID2,)).fetchone()[0] == 1


# ---------------- 删一个群 ----------------
HIS = "周六那场面试紧张得睡不着觉，咋办"                       # 他的原话。下面这些地方都没写是谁说的
ALSO = "今天晚上到底吃什么好呢"                               # 他和别人都说过的一句：分不清是谁的，不动
THEIRS = "周五一起去球馆打球不去的是小狗"


def _unsigned(gc):
    """把他的原话放进不写名字的地方。12-23 在线上库的副本上真删，剩下的就是这些：例句、说话样子、查过的话、日志、导出文件里的引用。"""
    db, c, now = gc.db, gc.db.conn, time.time()
    for k, (u, n, t) in enumerate(((UID, NAME, HIS), (UID, NAME, "开摆"), (UID, NAME, ALSO), (UID2, OTHER, ALSO), (UID2, OTHER, THEIRS),
                                   (UID2, OTHER, f"[回复别人的「{HIS[:12]}」] 稳的"),
                                   (UID, NAME, "看看这个 https://his-blog.example.net/2026/a"), (UID2, OTHER, "https://github.com/x/y"))):
        gc._record(GROUP, u, n, t, 600 + k)

    def put(tbl, **kw):
        c.execute(f"INSERT INTO {tbl}({', '.join(kw)}) VALUES ({', '.join('?' * len(kw))})", list(kw.values()))
    js = lambda v: json.dumps(v, ensure_ascii=False)                                                                    # noqa: E731
    for term, who in (("开摆", [UID, UID2]), ("打球", [UID2])):                    # 他用过的词；他没用过、但例句里夹着他的话的词（例句是前后几条连成一句的）
        put("qq_jargon", group_id=GROUP, term=term, meaning="某个意思", examples=js([f"在吗 {HIS} 没毛病", "开摆", THEIRS]), users=js(who), created=now, updated=now)
    put("qq_stickers", key="k1", url="u", groups=js([GROUP]), users=js([UID2]), seen=2, contexts=js([["开摆", THEIRS], [HIS]]), created=now, updated=now)
    put("qq_trace", trace="0001-x", group_id=GROUP, ts=now, messages=js([{"role": "system", "content": f"群友平时这么说话：\n- {HIS}\n- {THEIRS}\n- {ALSO}\n刚才 {HIS} 哈哈"}]))
    put("qq_check_log", group_id=GROUP, ts=now, name="self_echo", text="", detail=f"和「{HIS[:14]}」说的是一件事")
    put("qq_plans", group_id=GROUP, user_id=0, who="", what=f"{NAME}周六面试", due=now, created=now, source="digest")
    put("qq_plans", group_id=GROUP, user_id=UID2, who=OTHER, what=f"给{NAME}打电话", due=now, created=now, source="tool")
    put("qq_promises", group_id=GROUP, ts=now, target_uid=UID2, target_name=OTHER, text="我去看看", question=f"{NAME}面试在哪", due=now)
    db.set("agent_log", [{"gid": GROUP, "goal": HIS, "n": 1}, {"gid": GROUP, "goal": THEIRS, "n": 2}])
    db.set("qq_link_note", "读过 https://his-blog.example.net/2026/a 和 https://github.com/x/y")
    data = Path(db.path).parent
    (data / "mem_review").mkdir(exist_ok=True)
    (data / "mem_review" / "export-9.txt").write_text(f"7 12-20 21:01 {OTHER}：[回复别人的「{HIS[:12]}」] 稳的\n8 12-20 21:02 {OTHER}：{THEIRS}\n", encoding="utf-8")
    (data / "logs").mkdir(exist_ok=True)
    (data / "logs" / "old.log").write_text(f"12-20 21:00:00 INFO aigroup.agent | 要查的：{HIS}\n12-20 21:00:01 INFO aigroup.agent | 要查的：{THEIRS}\n", encoding="utf-8")
    c.commit()


def test_his_words_go_even_without_his_name(gc):
    _unsigned(gc)
    F.forget_person(gc.db, UID)
    one = lambda q: gc.db.conn.execute(q).fetchone()[0]                                                                  # noqa: E731
    everything = _dump(gc.db) + "".join(f.read_text(encoding="utf-8") for f in Path(gc.db.path).parent.rglob("*") if f.suffix in (".txt", ".json", ".log"))
    assert HIS[:10] not in everything
    assert dict(gc.db.conn.execute("SELECT term, examples FROM qq_jargon").fetchall()) == {"开摆": "[]", "打球": json.dumps([THEIRS], ensure_ascii=False)}
    assert json.loads(one("SELECT contexts FROM qq_stickers")) == [[THEIRS], []]
    assert json.loads(one("SELECT messages FROM qq_trace"))[0]["content"] == f"群友平时这么说话：\n- {THEIRS}\n- {ALSO}\n刚才 … 哈哈"
    assert one("SELECT detail FROM qq_check_log") == "和「…」说的是一件事"
    assert [r[0] for r in gc.db.conn.execute("SELECT what FROM qq_plans")] == [f"给{NAME}打电话"], "她记的约定里提到他的删掉；别人自己设的提醒不动"
    assert one("SELECT COUNT(*) FROM qq_promises") == 0
    assert [r[0] for r in gc.db.conn.execute(f"SELECT content FROM {MSG} ORDER BY id")] == [ALSO, THEIRS, "[回复别人的「…」] 稳的", "https://github.com/x/y"]
    assert gc.db.get("qq_link_note") == "读过 … 和 https://github.com/x/y"
    assert gc.db.get("agent_log") == [{"gid": GROUP, "goal": THEIRS, "n": 2}]          # 整条都是他的话：这一项不要了
    data = Path(gc.db.path).parent
    assert (data / "mem_review" / "export-9.txt").read_text(encoding="utf-8") == f"7 12-20 21:01 {OTHER}：[回复别人的「…」] 稳的\n8 12-20 21:02 {OTHER}：{THEIRS}\n"
    assert (data / "logs" / "old.log").read_text(encoding="utf-8") == f"12-20 21:00:01 INFO aigroup.agent | 要查的：{THEIRS}\n"


def test_forget_group_cleans_the_shared_notes(gc):
    """几个群合着记的单子（评测、基线、日志）：这个群的那几项、这个群里说过的话去掉，别的群的留着。"""
    _unsigned(gc)
    gc._record(GROUP2, UID2, OTHER, "隔壁群的人都在聊装修的事情", 900)
    keep = {"metrics_baseline": {str(GROUP2): {"a": 1}}, "feed_learned": [f"{GROUP2}:瓦"], "eval_hist": [{"week": "W51", "avg": 80, "worst": [{"gid": GROUP2, "said": "嗯"}]}],
            "numcheck_log": [{"gid": GROUP2, "bad": ["3"]}]}
    for k, v in {"metrics_baseline": {str(GROUP): {"a": 2}, **keep["metrics_baseline"]}, "feed_learned": [f"{GROUP}:球", *keep["feed_learned"]],
                 "eval_hist": [{"week": "W51", "avg": 80, "worst": [{"gid": GROUP, "said": "哈"}, {"gid": GROUP2, "said": "嗯"}]}],
                 "numcheck_log": [{"gid": GROUP, "bad": ["2"]}, *keep["numcheck_log"]], "long_judge_last": {"gid": GROUP, "worst": "话多"},
                 "judge_note": f"她把「{THEIRS}」当真了"}.items():
        gc.db.set(k, v)
    F.forget_group(gc.db, GROUP)
    assert {k: gc.db.get(k) for k in keep} == keep and gc.db.get("long_judge_last") is None and gc.db.get("agent_log") is None
    assert gc.db.get("judge_note") == "她把「…」当真了"
    log = (Path(gc.db.path).parent / "logs" / "old.log").read_text(encoding="utf-8")
    assert log == "" and not (Path(gc.db.path).parent / "mem_review" / "export-9.txt").exists()
    assert "隔壁群的人都在聊装修的事情" in _dump(gc.db)


def test_forget_group_leaves_nothing(gc):
    _fill(gc)
    _fill(gc, GROUP2)
    gc.db.set("qq_shares", [{"gid": GROUP, "text": "a"}, {"gid": GROUP2, "text": "b"}])
    F.forget_group(gc.db, GROUP)
    c = gc.db.conn
    for name in TABLES:
        if name != "ids" and "group_id" in _cols(gc.db, name):
            assert c.execute(f"SELECT COUNT(*) FROM {name} WHERE group_id=?", (GROUP,)).fetchone()[0] == 0, name
            assert c.execute(f"SELECT COUNT(*) FROM {name} WHERE group_id=?", (GROUP2,)).fetchone()[0] >= 1, f"{name}：别的群的也删了"
    assert not [k for (k,) in c.execute("SELECT k FROM kv") if str(GROUP) in k]
    assert gc.db.get("qq_shares") == [{"gid": GROUP2, "text": "b"}]
    assert c.execute("SELECT COUNT(*) FROM qq_people").fetchone()[0] == 2                 # 他们在另一个群也说过话：人留着
    assert c.execute("SELECT COUNT(*) FROM qq_embed WHERE msg_id NOT IN (SELECT id FROM qq_group_messages) AND msg_id<90000").fetchone()[0] == 0
    F.forget_group(gc.db, GROUP2)
    left = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES if t not in ("ids", "kv", "qq_embed")}
    assert not {t: k for t, k in left.items() if k}, "最后一个群也删了：一行不剩"


def test_keep_days_takes_the_attachments_too(gc):
    now = time.time()
    a = gc._record(GROUP, UID, NAME, "[文件:老的.pdf]", 1, ts=now - 40 * 86400)
    b = gc._record(GROUP, UID, NAME, "[文件:新的.pdf]", 2)
    for rid, nm in ((a, "老的.pdf"), (b, "新的.pdf")):
        gc.note_file(GROUP, rid, UID, NAME, {"name": nm})
    gc.memory.add_fact(GROUP, "柳树下的猫在投简历", subject=UID, msg_id=a)
    gc.g["keep_days"] = 30
    gc.prune()
    assert [r[0] for r in gc.db.conn.execute("SELECT name FROM qq_files")] == ["新的.pdf"]
    assert gc.db.conn.execute("SELECT COUNT(*) FROM qq_facts").fetchone()[0] == 1          # 记的事不受影响


def test_files_it_cannot_touch_are_named(gc):
    """服务用 root 跑、命令行用别的用户删：擦不动的日志要说出来，不能不吭声。"""
    logs = Path(gc.db.path).parent / "logs"
    (logs / "cannot.log").mkdir(parents=True)                       # 打不开、也写不了
    gc._record(GROUP, UID, NAME, "在吗", 1)
    got = F.forget_person(gc.db, UID)
    assert got["没擦掉的文件"] == ["logs/cannot.log"] and "没权限改的文件 1 个" in F.leftovers(gc.db, got)[0]
    assert F.forget_group(gc.db, GROUP)["没擦掉的文件"] == ["logs/cannot.log"]


def test_leftovers_are_named(gc):
    d = Path(gc.db.path).parent / "backup"
    d.mkdir(exist_ok=True)
    for f in ("group-20261221.db", "before-mem-review-1.db"):
        (d / f).write_bytes(b"x")
    s = "\n".join(F.leftovers(gc.db))
    assert "自动备份 1 份" in s and "复核、升级前留的备份 1 份" in s and "人设" in s and "微信自己的聊天记录" in s


def test_her_lines_to_him_go_too(cfg, brain):
    """她回他的话、她说的话里提到他的，也去掉；消息编号留着，补消息时不会又补回来。她跟别人说的不动。"""
    gc = _full(_gc(cfg, brain)[0])
    now = time.time()
    gc._record(GROUP, UID, NAME, "我周六去面试", 1)
    a = gc._record(GROUP, 0, "小满", "面试加油，别紧张", 11, role="assistant")
    b = gc._record(GROUP, 0, "小满", f"{NAME}真去面试了。明天降温。", 12, role="assistant")
    d = gc._record(GROUP, 0, "小满", "你俩周五打球吗", 13, role="assistant")
    gc.note_effect(GROUP, None, True, UID, [11], "面试加油，别紧张", now)
    gc.note_effect(GROUP, None, False, UID2, [13], "你俩周五打球吗", now)
    gc._action(GROUP, "text", "面试加油，别紧张", True, "", 11)
    F.forget_person(gc.db, UID, keep=gc.aliases)
    got = {r["id"]: (r["content"], r["qq_msg_id"]) for r in gc.db.conn.execute(f"SELECT id, content, qq_msg_id FROM {MSG}")}
    assert got == {a: ("[这条删掉了]", 11), b: ("明天降温。", 12), d: ("你俩周五打球吗", 13)}
    assert "面试" not in _dump(gc.db)
    assert [r[0] for r in gc.db.conn.execute("SELECT text FROM qq_reply_effect ORDER BY id")] == ["", "你俩周五打球吗"]
    assert gc.memory.recall(GROUP, "删掉 这条")["messages"] == []


def test_review_exports_are_kept_for_thirty_runs(gc, tmp_path, monkeypatch, capsys):
    """每天复核导出的文件里是原话，用完就没用了：只留最近 30 次的（上线前翻服务器，从 11-24 攒到现在 67 个没清过）。"""
    import runpy
    import shutil
    import sys
    home = tmp_path / "home1"
    (home / "data" / "mem_review").mkdir(parents=True)
    gc._record(GROUP, FRIEND, "小王", "今天去爬山了", 1)
    gc.db.conn.commit()
    gc.db.conn.execute("VACUUM INTO ?", (str(home / "data" / "group.db"),))
    d = home / "data" / "mem_review"
    for k in range(35):
        for ext in ("json", "txt"):
            (d / f"export-202611{k % 28 + 1:02d}-{k:06d}.{ext}").write_text("{}", encoding="utf-8")
    (d / "ops-20261101.json").write_text("{}", encoding="utf-8")
    script = ROOT / "scripts" / "mem_review.py"
    monkeypatch.setattr(sys, "argv", [str(script), "export", "--home", str(home)])
    runpy.run_path(str(script), run_name="__main__")
    assert '"messages": 1' in capsys.readouterr().out
    left = sorted(p.name for p in d.glob("export-*.json"))
    assert len(left) == len(list(d.glob("export-*.txt"))) == 30 and (d / "ops-20261101.json").exists()
    assert json.loads((d / left[-1]).read_text(encoding="utf-8"))["messages"]          # 刚导出的这份在
    shutil.rmtree(home)

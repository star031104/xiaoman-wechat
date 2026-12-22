"""42.0 撤回的话不接、不记：微信库里就地换成系统提示 → 单独扫出来 → 她库里那条只剩“[撤回了一条消息]”。"""
import asyncio
import time

from aigroup.chat.ingest import RECALLED
from aigroup.wechat.wxdb import WeChatData

from conftest import FRIEND, FRIEND2, GROUP, _gc
from test_wechat import FRIEND_W, OWNER_W, ROOM, _account, _bot


def test_wxdb_finds_in_place_revokes(tmp_path):
    acc = _account(tmp_path)
    d = WeChatData(acc.acc, acc.keys, tmp_path / "work")
    d.refresh_all()
    a = acc.add_msg(ROOM, FRIEND_W, "这句发错群了")
    b = acc.add_msg(ROOM, OWNER_W, "这句留着")
    acc.add_msg(ROOM, FRIEND_W, '"阿A"邀请"小c"加入了群聊', mtype=10000, prefix=False)      # 别的系统提示不算
    d.refresh_all()
    assert d.revoked(ROOM) == []
    acc.revoke(ROOM, a)
    d.refresh_all()
    got = d.revoked(ROOM)
    assert [g["mid"] for g in got] == [a] and got[0]["sender"] == FRIEND_W and b not in [g["mid"] for g in got]
    assert d.revoked(ROOM, since_ts=time.time() + 3600) == []                              # 只看最近发的


def test_bot_reports_recall_once(tmp_path, monkeypatch):
    acc = _account(tmp_path)
    b = _bot(tmp_path, acc, monkeypatch)
    b._init_blocking()
    b.connected.set()
    assert b._poll_locked() == []
    sid = acc.add_msg(ROOM, FRIEND_W, "手滑了")
    evs = b._poll_locked()
    assert [e["post_type"] for e in evs] == ["message"] and evs[0]["message_id"] == sid
    acc.revoke(ROOM, sid)
    evs = b._poll_locked()
    assert len(evs) == 1 and evs[0]["notice_type"] == "group_recall" and evs[0]["message_id"] == sid
    assert evs[0]["group_id"] == b.gid(ROOM) and evs[0]["user_id"] == b.ids.id(FRIEND_W)
    acc.add_msg(ROOM, OWNER_W, "后面的话")
    evs = b._poll_locked()
    assert [e["post_type"] for e in evs] == ["message"]                                   # 同一条撤回只报一次


def test_bot_first_sweep_covers_old_revokes(tmp_path, monkeypatch):
    acc = _account(tmp_path)
    sid = acc.add_msg(ROOM, FRIEND_W, "她没上线时发了又撤回的", ts=int(time.time()) - 86400)
    acc.revoke(ROOM, sid)
    b = _bot(tmp_path, acc, monkeypatch)
    b._init_blocking()
    b.connected.set()
    evs = b._poll_locked()                                                                # 启动后第一轮：全扫一遍
    assert [e.get("notice_type") for e in evs] == ["group_recall"] and evs[0]["message_id"] == sid
    assert b._poll_locked() == []


def test_recalled_message_is_forgotten(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    row = gc._record(GROUP, FRIEND, "小王", "我其实下个月要离职了", 5, ts=now - 30)
    keep = gc._record(GROUP, FRIEND2, "阿杰", "周六打球吗", 6, ts=now - 20)
    fid = gc.memory.add_fact(GROUP, "小王下个月要离职", speaker=FRIEND, subject=FRIEND, msg_id=row, source="self")
    fid2 = gc.memory.add_fact(GROUP, "阿杰周六想打球", speaker=FRIEND2, subject=FRIEND2, msg_id=keep, source="self")
    assert gc.memory.recall(GROUP, "离职")["messages"] or True                              # 建一次索引
    assert gc.message_recalled(GROUP, 5) is True
    c = brain.db.conn
    assert c.execute("SELECT content FROM qq_group_messages WHERE id=?", (row,)).fetchone()["content"] == RECALLED
    assert c.execute("SELECT t_invalid FROM qq_facts WHERE id=?", (fid,)).fetchone()["t_invalid"] is not None
    assert c.execute("SELECT t_invalid FROM qq_facts WHERE id=?", (fid2,)).fetchone()["t_invalid"] is None
    found = gc.memory.recall(GROUP, "离职")
    assert not any("离职" in m["content"] for m in found["messages"]) and not any("离职" in f["text"] for f in found["facts"])
    assert gc.message_recalled(GROUP, 5) is False                                           # 重复通知不重复处理
    assert gc.message_recalled(GROUP, 999) is False and gc.message_recalled(GROUP, None) is False


def test_recall_drops_pending_reply_when_batch_is_only_that_message(cfg, brain):
    gc, _ = _gc(cfg, brain)

    async def go():
        gc._record(GROUP, FRIEND, "小王", "@你 帮我查个事", 7)
        st = gc._st(GROUP)
        st.batch_texts = [(7, FRIEND, "@你 帮我查个事", {})]
        st.batch_trigger, st.batch_mentioned, st.batch_who = 7, True, "小王"
        st.batch_callers, st.mentioned_since = [("小王", "帮我查个事")], time.time()
        st.pending = asyncio.ensure_future(asyncio.sleep(30))
        task = st.pending
        await gc.on_event({"post_type": "notice", "notice_type": "group_recall", "group_id": GROUP, "user_id": FRIEND,
                           "message_id": 7})
        await asyncio.sleep(0)
        assert task.cancelled() and st.pending is None
        assert not st.batch_texts and st.batch_trigger is None and not st.batch_mentioned and not st.batch_callers
        assert st.mentioned_since == 0.0
    asyncio.run(go())


def test_recall_keeps_rest_of_batch(cfg, brain):
    gc, _ = _gc(cfg, brain)

    async def go():
        gc._record(GROUP, FRIEND, "小王", "发错了", 8)
        gc._record(GROUP, FRIEND2, "阿杰", "@你 晚上吃啥", 9)
        st = gc._st(GROUP)
        st.batch_texts = [(8, FRIEND, "发错了", {}), (9, FRIEND2, "@你 晚上吃啥", {})]
        st.batch_trigger, st.batch_mentioned = 9, True
        st.pending = asyncio.ensure_future(asyncio.sleep(30))
        task = st.pending
        assert gc.message_recalled(GROUP, 8)
        await asyncio.sleep(0)
        assert not task.cancelled() and st.pending is task and st.batch_mentioned and st.batch_trigger == 9
        assert [t[0] for t in st.batch_texts] == [9]
        task.cancel()
    asyncio.run(go())

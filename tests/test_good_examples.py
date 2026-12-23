"""38.7：例子库、同一个意思不说两遍、人设口头禅、问句不算答应、冲她说的不被吞、一轮别多发、写入定时提交、小屋首页两块和改判。"""
import time

from aigroup.chat.checks import common_segments
from aigroup.chat.plan import admit_trim, burst_room
from aigroup.memory.promises import is_promise
from aigroup.eval import audit
from aigroup.eval.weekview import quality, silence, why_kind
from aigroup.memory import review as R

from conftest import FRIEND, FRIEND2, GROUP, SELF, _gc
from test_web import _client


def _rec(gc, uid, name, text, ts, role="user"):
    cur = gc.db.conn.execute("INSERT INTO qq_group_messages(ts, group_id, user_id, name, role, content) VALUES(?,?,?,?,?,?)",
                             (ts, GROUP, uid, name, role, text))
    gc.db.conn.commit()
    return cur.lastrowid


def _score(gc, mid, said, ctx, score, tags="", better=""):
    gc.db.conn.execute("INSERT INTO qq_human_score(trace, group_id, said, context, score, ts, src, tags, better, msg_id) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?)", (f"t{mid}", GROUP, said, ctx, score, time.time(), "claude-review", tags, better, mid))
    gc.db.conn.commit()


def test_persona_catchphrase_is_hers_once_a_day(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc._persona_catchphrases = lambda: ["哦牛批"]
    now = time.time()
    assert not gc._catchphrase(GROUP, "哦牛批 这也行")                       # 当天第一次：不算毛病
    _rec(gc, FRIEND, "小王", "哦牛批", now - 5)
    assert "学舌" in gc._catchphrase(GROUP, "哦牛批 可以的")                 # 别人刚说完她紧跟着说
    _rec(gc, SELF, "小满", "哦牛批 这也行", now - 3, role="assistant")
    assert "口头禅" in gc._catchphrase(GROUP, "哦牛批 真的假的")             # 同一天第二次


def test_persona_catchphrases_come_from_the_persona_that_has_them(cfg, brain):
    brain.persona.catchphrases = ["神了", "x"]
    gc, _ = _gc(cfg, brain)
    if hasattr(gc, "v2_persona"):
        gc.v2_persona = lambda: None
    assert gc._persona_catchphrases() == ["神了"]                           # 一个字的不算


OLD = "有的 子孙满堂 《安石榴赋》里那句千子如一就是在说它"
DRAFT = "《安石榴赋》里拿它比子孙多 古人觉得它一肚子全是籽"


def test_same_point_again_after_minutes(cfg, brain):
    assert common_segments("《安石榴赋》里拿它比子孙多", {"榴赋", "子孙"}) == (2, 2)
    assert common_segments("考场镜子全是雾", {"全是", "是雾"}) == (1, 3)
    gc, _ = _gc(cfg, brain)
    now = time.time()
    _rec(gc, FRIEND, "小王", "这花有什么说法吗", now - 300)
    _rec(gc, SELF, "小满", OLD, now - 280, role="assistant")
    _rec(gc, FRIEND2, "老张", "上午就去拍毕业照吗", now - 30)
    _rec(gc, FRIEND, "小王", "对", now - 5)
    assert "说过" in gc._self_echo(GROUP, DRAFT, False, now)                 # 话题都转走了，她又讲一遍
    assert gc._self_echo(GROUP, "毕业照一般不都是下午拍吗", False, now) == ""   # 说别的不拦
    assert gc._self_echo(GROUP, DRAFT, True, now) == ""                      # 被叫到再讲一遍是在答他，不按这条算


def test_same_point_is_fine_when_chased(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    _rec(gc, SELF, "小满", OLD, now - 200, role="assistant")
    _rec(gc, FRIEND, "小王", "哪句呢？", now - 150)                            # 她刚说完一分半钟内有人追问
    assert gc._self_echo(GROUP, DRAFT, False, now) == ""


def test_same_short_question_twice(cfg, brain):
    gc, _ = _gc(cfg, brain)
    now = time.time()
    _rec(gc, SELF, "小满", "别墅那个梗是啥意思", now - 200, role="assistant")
    _rec(gc, FRIEND, "小王", "哈哈哈", now - 100)
    assert gc._self_echo(GROUP, "别墅那个梗是啥意思啊", False, now)           # 隔三分钟同一句又问一遍


def test_self_echo_minutes_off_keeps_old_window(cfg, brain):
    gc, _ = _gc(cfg, brain, self_echo_minutes=0)
    now = time.time()
    _rec(gc, SELF, "小满", OLD, now - 280, role="assistant")
    _rec(gc, FRIEND, "小王", "对", now - 5)
    assert gc._self_echo(GROUP, DRAFT, False, now) == ""                     # 关掉就回到只看 2 分钟


def test_question_is_not_her_promise():
    for t in ("这说明会，你是打算去看看？", "去看看？", "你先查查再说", "要不要去看看吗"):
        assert not is_promise(t), t
    for t in ("我去看看", "等我查一下，晚点告诉你", "这个我去查查吧？", "行，我这就去看"):
        assert is_promise(t), t


def test_to_her_and_one_bubble(cfg, brain):
    gc, _ = _gc(cfg, brain)
    assert gc.room_to_her({"to_whom": "她"}) and gc.room_to_her({"to_whom": brain.persona.name})
    assert not gc.room_to_her({"to_whom": "大家"}) and not gc.room_to_her({"to_whom": "小王"}) and not gc.room_to_her({})
    assert admit_trim(["啊我看错了", "去搞吧"], True, False) == ["啊我看错了"]      # 刚认过错：只发第一条
    assert admit_trim(["a", "b"], True, True) == ["a", "b"] and admit_trim(["a", "b"], False, False) == ["a", "b"]
    assert burst_room(2, 2, False, 3) == 1                                      # 3 分钟里已经 2 条：这一轮只剩 1 条


def test_good_examples_by_situation(cfg, brain):
    assert R.situation_of(["小王：@你 这个怎么看"]) == "ask" and R.situation_of(["小王：随便聊聊"], mentioned=True) == "ask"
    assert R.situation_of(["小王：[图片：一张截图，看不清"]) == "media" and R.situation_of(["小王：今天真的崩溃了"]) == "down"
    assert R.situation_of(["小王：这家自助餐人均四百"]) == "chat" and R.situation_of([]) == "chat"
    gc, _ = _gc(cfg, brain)
    now = time.time()
    ctx = "小王：这家自助餐人均四百\n老张：还叫穷鬼自助餐厅"
    said = "穷鬼自助人均四百，这是按富鬼算的吧"
    m1 = _rec(gc, SELF, "小满", said, now - 5 * 86400, role="assistant")
    _score(gc, m1, said, ctx, 4, "好")
    m2 = _rec(gc, SELF, "小满", "自助餐四百确实贵", now - 3600, role="assistant")          # 太新：不给
    _score(gc, m2, "自助餐四百确实贵", ctx, 5, "好")
    m3 = _rec(gc, SELF, "小满", "自助餐嘛就那样", now - 6 * 86400, role="assistant")       # 分低：不给
    _score(gc, m3, "自助餐嘛就那样", ctx, 2, "硬接")
    m4 = _rec(gc, SELF, "小满", "人均四百的自助餐我请不起", now - 7 * 86400, role="assistant")   # 4 分但没标“好”：不给
    _score(gc, m4, "人均四百的自助餐我请不起", ctx, 4, "")
    m5 = _rec(gc, SELF, "小满", "挑毛病跟真有毛病是两回事", now - 8 * 86400, role="assistant")   # 另一种局面（在难受）
    _score(gc, m5, "挑毛病跟真有毛病是两回事", "小王：写了一周\n小王：我真的崩溃了", 4, "好")
    m6 = _rec(gc, SELF, "小满", "那会儿还没这说法", now - 9 * 86400, role="assistant")          # 同是闲聊，说的不是一件事
    _score(gc, m6, "那会儿还没这说法", "小王：夏商周算不算\n老张：应该算吧", 4, "好")
    exs = R.good_examples(gc.db, GROUP, ["小王：今天去吃的自助餐", "老张：人均要四百块"], k=2)
    assert [e["said"] for e in exs][0] == said and len(exs) == 2 and exs[0]["sim"] > exs[1]["sim"] == 0   # 说的是一件事的排前面
    assert [e["said"] for e in R.good_examples(gc.db, GROUP, ["小王：论文被拒了 好烦"], k=2)] == ["挑毛病跟真有毛病是两回事"]
    assert R.good_examples(gc.db, GROUP, ["小王：[图片：一张截图"], k=2) == []                # 这种局面还没有例子：不给
    _rec(gc, FRIEND, "小王", "今天去吃的自助餐人均要四百块", now - 5)
    assert "富鬼" in gc.good_examples_block(GROUP)                                         # 40.0 默认给 3 条
    gc.g["good_examples"] = 2
    blk = gc.good_examples_block(GROUP)
    assert "接得好" in blk and "富鬼" in blk and "别照搬" in blk
    gc.g["good_examples"] = 0
    assert gc.good_examples_block(GROUP) == ""


def test_store_settle_releases_write_lock(brain):
    db = brain.db
    db.conn.execute("INSERT INTO kv(k, v) VALUES ('x387', '1')")
    assert db.conn.in_transaction
    assert db.settle() and not db.conn.in_transaction
    assert not db.settle(checkpoint=True)
    assert db.get("x387") == 1


def test_weekview_and_audit(cfg, brain):
    gc, ob = _gc(cfg, brain)
    now = time.time()
    assert why_kind("这 4 小时主动额度用完（6/6）") == "额度" and why_kind("局面：小王,老张 在一问一答，没提你") == "局面判断"
    assert why_kind("先安静会儿（在嫌你）") == "安静期" and why_kind("他俩在聊比赛，我不插嘴") == "她自己选了不说"
    for ago, men, spoke, why in ((9, 0, 0, "这 4 小时主动额度用完（6/6）"), (8, 0, 0, "冷却中"), (7, 0, 1, "插话（0.60 ≥ 阈值 0.50）"),
                                 (6, 1, 1, "")):
        gc.db.conn.execute("INSERT INTO qq_gate_log(ts, group_id, mentioned, p, threshold, passed, spoke, why) VALUES (?,?,?,?,?,?,?,?)",
                           (now - ago, GROUP, men, 0.5, 0.5, 1, spoke, why))
    s = silence(gc.db, GROUP, now - 60, now + 1)
    assert s["moments"] == 3 and s["spoke"] == 1 and dict(s["reasons"]) == {"额度": 1, "冷却 / 刚说过": 1}
    m1 = _rec(gc, SELF, "小满", "这句接得好", now - 30, role="assistant")
    m2 = _rec(gc, SELF, "小满", "这句又说了一遍", now - 20, role="assistant")
    _rec(gc, SELF, "小满", "这句还没打分", now - 10, role="assistant")
    _score(gc, m1, "这句接得好", "小王：前文", 4, "好")
    _score(gc, m2, "这句又说了一遍", "小王：前文", 2, "复读", "换个新的角度")
    q = quality(gc.db, GROUP, now - 60, now + 1)
    assert (q["said"], q["scored"], q["avg"], q["low"]) == (3, 2, 3.0, 1) and q["tags"] == [("复读", 1)]
    assert q["best"][0]["said"] == "这句接得好" and q["worst"][0]["better"] == "换个新的角度"
    d = audit.next_items(gc.db, GROUP, brain.now())
    assert d["left"] == 2 and d["items"][0]["score"] == 2                      # 低分的先看
    low = d["items"][0]["trace"]
    assert audit.answer(gc.db, GROUP, low, "high")
    assert not audit.answer(gc.db, GROUP, "没有这条", "ok") and not audit.answer(gc.db, GROUP, f"t{m1}", "乱填")
    st = audit.stats(gc.db, GROUP, brain.now())
    assert (st["n"], st["agree"], st["done_week"], st["high"]) == (1, 0.0, 1, 1)
    assert audit.for_review(gc.db, GROUP)[0]["verdict"] == "high"
    data = R.export(gc.db, GROUP, gc.cfg.tz, from_id=1)
    assert data["audit"] and "改判过的" in R.render_text(data) and "打高了" in R.render_text(data)

    async def go():
        async with _client(cfg, brain, gc, ob) as c:
            v = await (await c.get(f"/api/weekview?gid={GROUP}")).json()
            assert v["today"]["moments"] == 3 and v["quality"]["scored"] == 2 and v["prev"]["avg"] is None
            a = await (await c.get(f"/api/audit/next?gid={GROUP}")).json()
            assert a["left"] == 1 and a["stats"]["done_week"] == 1
            r = await c.post("/api/audit/answer", json={"gid": GROUP, "trace": a["items"][0]["trace"], "verdict": "ok"})
            assert (await r.json())["stats"]["n"] == 2
            r = await c.post("/api/audit/answer", json={"gid": GROUP, "trace": "x", "verdict": "ok"})
            assert r.status == 400
            page = await (await c.get("/")).text()
            assert all(x in page for x in ("auditCard", "whyBody", "weekBody", "downBar", "loadWeekview"))
    import asyncio
    asyncio.run(go())

"""42.0 周报里的“干净度”（她和群友并排）和“复核 vs 改判”的一致率。只看字面和已有的记录，不问模型。"""
import time

from aigroup.eval import audit
from aigroup.eval.weekview import _style, audit_agree, clean

from conftest import FRIEND, FRIEND2, GROUP, _gc


def test_style_numbers():
    t = 1000.0
    s = _style([(t, "今天好冷啊。"), (t + 10, "哈哈"), (t + 20, "[图片：一只猫] 可爱"), (t + 300, "😂"), (t + 310, "[表情包]")])
    assert s == {"n": 4, "end_punct": 0.25, "avg_len": 2.8, "one_char": 0.75, "emoji_only": 0.25, "per_burst": 2.0}
    assert _style([])["n"] == 0 and _style([])["end_punct"] is None


def test_her_and_friends_side_by_side(cfg, brain):
    gc, _ = _gc(cfg, brain)
    t0 = time.time() - 3600
    for i in range(24):
        gc._record(GROUP, FRIEND, "老张", "随便说一句" if i % 4 else "嗯", 100 + i, ts=t0 + i * 30)
    for i in range(5):                                        # 这个人不到 20 句：不算进中位数
        gc._record(GROUP, FRIEND2, "小王", "我觉得这个事情应该这样看。", 200 + i, ts=t0 + i * 31)
    for i in range(6):
        gc._record(GROUP, 10001, "小满", "我觉得可以的。" if i % 2 else "行", 300 + i, role="assistant", ts=t0 + i * 200)
    c = clean(brain.db, GROUP, t0 - 10, time.time())
    assert c["her"]["n"] == 6 and c["her"]["end_punct"] == 0.5 and c["her"]["per_burst"] == 1.0
    assert c["friends"]["people"] == 1 and c["friends"]["n"] == 24 and c["friends"]["end_punct"] == 0.0 and c["friends"]["one_char"] == 0.25


def test_audit_agreement_by_score(cfg, brain):
    audit.ensure(brain.db)
    now = time.time()
    for k, (score, verdict) in enumerate([(4, "ok"), (4, "ok"), (4, "high"), (2, "low"), (5, "high"), (3, "ok")]):
        brain.db.conn.execute("INSERT INTO qq_audit(group_id, trace, msg_id, said, claude, verdict, ts) VALUES (?,?,?,?,?,?,?)",
                              (GROUP, f"t{k}", k, "x", score, verdict, now - k * 86400))
    brain.db.conn.commit()
    a = audit_agree(brain.db, GROUP)
    assert a["n"] == 6 and a["agree"] == 0.5 and a["high"] == 2 and a["low"] == 1
    assert a["by_score"]["4"] == {"n": 3, "ok": 2, "high": 1, "low": 0} and a["by_score"]["2"]["low"] == 1
    assert audit_agree(brain.db, GROUP, now - 2.5 * 86400)["n"] == 3 and audit_agree(brain.db, 999)["agree"] is None

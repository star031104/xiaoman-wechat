"""39.0 评测和运维的小工具：符号检验、主指标、金标准、影子对比、软额度、对比例子、运维体检、四条原则只写一份。"""
import asyncio
import json
import time

from conftest import FRIEND, GROUP, _gc, _msg, _run


# ---------------- 统计 ----------------
def test_sign_test_and_wilson():
    from aigroup.eval.stats import pairs_needed, sign_test, summarize, wilson
    assert sign_test(0, 0) == 1.0
    assert abs(sign_test(15, 5) - 0.0414) < 0.001            # 20 对里 15:5，双侧 p≈0.041
    assert sign_test(12, 8) > 0.3                             # 12:8 看不出差别
    lo, hi = wilson(60, 100)
    assert 0.50 < lo < 0.51 and 0.69 < hi < 0.70
    assert 150 < pairs_needed(0.6) < 250
    s = summarize(15, 5, 3)
    assert s["n"] == 20 and "先别下结论" in s["verdict"]
    s2 = summarize(70, 40, 10)
    assert s2["verdict"].startswith("B 更好") and s2["p"] < 0.01


# ---------------- 主指标 ----------------
def test_main_metric_counts_engaged_and_not_disliked(cfg, brain):
    from aigroup.eval.metrics import log_event, main_metric
    gc, _ = _gc(cfg, brain)
    db = brain.db
    t0 = time.time() - 3600
    rows = [(t0 + 10, 1.0), (t0 + 700, 0.6), (t0 + 1400, 0.0), (t0 + 2100, 1.0)]
    for ts, sc in rows:
        db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, gate_id, mentioned, target_uid, her_ids, text, done, followups, "
                        "direct, score) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (ts, GROUP, None, 0, None, "[]", "x", 1, 1, 1, sc))
    db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, gate_id, mentioned, target_uid, her_ids, text, done, followups, "
                    "direct, score) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (t0 + 50, GROUP, None, 1, None, "[]", "叫到的不算", 1, 1, 1, 1.0))
    db.conn.commit()
    log_event(db, GROUP, "hush", "有人嫌话多", ts=t0 + 2100 + 120)       # 第 4 句之后 2 分钟被嫌
    log_event(db, GROUP, "hush", "她自己说了先不说", ts=t0 + 700 + 60)   # 她自己说的不算
    m = main_metric(db, GROUP, t0, time.time())
    assert m["done"] == 4 and m["engaged"] == 3 and m["disliked"] == 1 and m["good"] == 2 and m["rate"] == 0.5


def test_unanswered_lines_are_counted_by_kind(cfg, brain):
    """45.0 没人接的分开数：大家在聊别的、当时没人说话——不当好坏。"""
    from aigroup.eval.metrics import main_metric
    _gc(cfg, brain)
    db, t0 = brain.db, time.time() - 3600
    for k, (sc, direct) in enumerate([(1.0, 1), (0.6, 0), (0.6, 0), (0.2, 0), (0.0, 0), (0.0, 0)]):
        db.conn.execute("INSERT INTO qq_reply_effect(ts, group_id, mentioned, her_ids, text, done, followups, direct, score) "
                        "VALUES (?,?,0,'[]','x',1,1,?,?)", (t0 + 60 * k, GROUP, direct, sc))
    db.conn.commit()
    m = main_metric(db, GROUP, t0, time.time())
    assert (m["done"], m["engaged"], m["direct"], m["passed_by"], m["alone"]) == (6, 3, 1, 1, 2)


def test_hush_writes_event(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc.hush(GROUP, "有人叫她闭嘴")
    n = brain.db.conn.execute("SELECT COUNT(*) n FROM qq_events WHERE kind='hush' AND group_id=?", (GROUP,)).fetchone()["n"]
    assert n == 1


# ---------------- 金标准 ----------------
def test_gold_sample_freezes_and_gate_training_skips(cfg, brain):
    from aigroup.chat.gate import labeled_rows
    from aigroup.eval import gold
    gc, _ = _gc(cfg, brain)
    db = brain.db
    now = time.time()
    for i in range(30):
        gid_ = db.conn.execute("INSERT INTO qq_gate_log(ts, group_id, mentioned, p, threshold, passed, spoke, llm_skip, feats) "
                               "VALUES (?,?,?,?,?,?,?,?,?)", (now - 3600 * i, GROUP, 0, 0.2 + 0.02 * i, 0.4, int(i % 2), int(i % 3 == 0),
                                                              0, json.dumps({"bias": 1}))).lastrowid
        db.conn.execute("UPDATE qq_gate_log SET human=?, why=? WHERE id=?", (int(i % 2), "不太想插话" if i % 2 else "冷却中", gid_))
    db.conn.commit()
    before = len(labeled_rows(db))
    assert gold.sample(db, n=10) == 10 and gold.sample(db, n=10) == 10 and len(gold.gold_ids(db)) == 20
    assert len(labeled_rows(db)) < before                 # 金标准里的不再拿去训练门槛
    ev = gold.evaluate(db)
    assert ev["n"] == 20 and 0 <= ev["pipeline"]["agree"] <= 1 and ev["gate"]["auc"] is not None


# ---------------- 影子对比 ----------------
class _ShadowLLM:
    """假的大模型：主模型照常答；陪跑接口单独记下来。"""

    def __init__(self, base):
        self.base, self.calls, self.stage = base, [], "shadow"
        self.last_used = {"chat": "ds"}
        self.p = type("P", (), {"name": "gpt", "staged": True, "available": lambda s: True})()

    def __getattr__(self, k):
        return getattr(self.base, k)

    async def chat(self, messages, **kw):
        return await self.base.chat(messages, **kw)

    def shadow_chain(self, role):
        return [self.p] if role == "chat" else []

    def stats(self):
        return {}

    async def call_profile(self, p, messages, **kw):
        self.calls.append((p.name, kw.get("schema")))
        return {"text": json.dumps({"think": "", "kind": "I1", "act": "say", "to": None, "len": "short", "react": None,
                                    "say": ["陪跑写的"], "alt": [["另一种"]], "sticker": None, "next": None, "hold": None,
                                    "move": "回答"}, ensure_ascii=False),
                "ms": 1200, "usd": 0.001, "error": ""}


def test_shadow_runs_but_never_sends(cfg, brain):
    gc, ob = _gc(cfg, brain, reply="主模型写的")
    brain.llm = _ShadowLLM(brain.llm)
    gc.brain.llm = brain.llm
    _run(gc, _msg(FRIEND, "阿王", "@满满 在吗", 1, at=True))
    sent = [s["data"]["text"] for _, segs in ob.sent for s in segs if s["type"] == "text"]
    assert any("主模型写的" in t for t in sent) and not any("陪跑写的" in t for t in sent)
    r = brain.db.conn.execute("SELECT * FROM qq_shadow").fetchone()
    assert r is not None and r["shadow_profile"] == "gpt" and r["parse_ok"] == 1 and r["shadow_act"] == "say"
    assert r["main_act"] == "say" and r["schema_errs"] == ""
    assert brain.llm.calls and brain.llm.calls[0][1] is not None        # 陪跑也带着计划的结构
    s = gc.shadow_summary(0)
    assert s["n"] == 1 and s["parse_ok"] == 1.0 and s["same_act"] == 1.0


def test_shadow_respects_daily_cap(cfg, brain):
    gc, _ = _gc(cfg, brain, shadow_daily_usd=0.5)
    llm = _ShadowLLM(brain.llm)
    llm.stats = lambda: {"shadow_usd": 0.6}
    gc.brain.llm = llm
    assert gc.shadow_after(GROUP, "chat", [{"role": "user", "content": "x"}], "{}") is None


# ---------------- 软额度 ----------------
def test_budget_soft_only_for_window_and_strong(cfg, brain):
    gc, _ = _gc(cfg, brain, budget_mode="soft")
    now = time.time()
    win = "这 4 小时主动额度用完（6/6）"
    assert gc.budget_soft(GROUP, "当天主动额度用完（15/15）", p=0.9, thr=0.3, now=now) == ""     # 当天的总额度是硬的
    assert gc.budget_soft(GROUP, win, p=0.35, thr=0.3, now=now) == ""                       # 不够想说
    assert gc.budget_soft(GROUP, win, p=0.6, thr=0.3, now=now).startswith("额度软放行")
    assert gc.budget_soft(GROUP, win, p=0.9, thr=0.3, now=now + 60) == ""                   # 一个时段只放一句
    assert gc.budget_soft(GROUP, win, p=0.9, thr=0.3, now=now + 5 * 3600)                  # 下个时段又能放
    gc.g["budget_mode"] = "hard"
    assert gc.budget_soft(GROUP, win, p=0.9, thr=0.3, guess="to:阿王", now=now + 10 * 3600) == ""


# ---------------- 对比例子 ----------------
def test_contrast_block(cfg, brain):
    from aigroup.memory.review import ensure_schema
    gc, _ = _gc(cfg, brain, contrast_examples=2)
    db = brain.db
    ensure_schema(db.conn)
    old = time.time() - 5 * 86400
    for i, (said, better) in enumerate([("讲得挺顺啊你今天", "那家店几点开门"), ("根据官网公告核心是真的", "真的，官网发了")]):
        mid = db.conn.execute("INSERT INTO qq_group_messages(group_id, user_id, name, role, content, ts) VALUES (?,?,?,?,?,?)",
                              (GROUP, 0, "她", "assistant", said, old + i)).lastrowid
        db.conn.execute("INSERT INTO qq_human_score(trace, group_id, said, context, score, ts, src, tags, better, pick, msg_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (f"t{i}", GROUP, said, "阿王：今天好累啊", 2, old, "claude-review",
                                                           "评人不接话", better, "", mid))
    db.conn.commit()
    _run(gc, _msg(FRIEND, "阿王", "今天上班好累", 1))
    blk = gc.contrast_block(GROUP)
    assert "更好" in blk and "→" in blk
    gc.g["contrast_examples"] = 0
    assert gc.contrast_block(GROUP) == ""


# ---------------- 运维体检 ----------------
def test_ops_review_and_llm_issues(cfg, brain):
    from aigroup.eval.ops import llm_issues, review_issue
    from aigroup.memory.review import ensure_schema
    gc, _ = _gc(cfg, brain)
    db = brain.db
    ensure_schema(db.conn)
    now = time.time()
    assert review_issue(db, now) == ""                       # 从没复核过：不提
    db.conn.execute("INSERT INTO qq_mem_runs(group_id, ts, n_ok, n_bad) VALUES (?,?,?,?)", (GROUP, now - 50 * 3600, 3, 0))
    db.conn.commit()
    assert "没有复核成功" in review_issue(db, now)
    db.conn.execute("INSERT INTO qq_mem_runs(group_id, ts, n_ok, n_bad) VALUES (?,?,?,?)", (GROUP, now - 3600, 2, 0))
    db.conn.commit()
    assert review_issue(db, now) == ""

    class P:
        last_ok, last_err, last_msg, cool_until = now - 600, now - 60, "Error code: 503", now + 30

    class L:
        profiles = {"ds": P()}
        routes = {"chat": ["ds"]}
        stage = "off"
    assert "冷却" in llm_issues(L(), now)["接口 ds"]
    P.last_ok = now
    assert llm_issues(L(), now) == {}
    asyncio.run(gc.ops_tick(now))                             # 跑一遍不出错，复核没问题就不挂横条
    assert "记忆复核" not in gc.health_issues()


# ---------------- 四条原则只写一份 ----------------
def test_policy_single_source(cfg, brain):
    from aigroup.chat import choose, policy
    assert choose.PRINCIPLES == policy.judge_list() and len(policy.PRINCIPLES) == 4
    for style, ps in (("40", policy.PRINCIPLES), ("39", policy.PRINCIPLES_39)):
        assert len(ps) == 4 and "{L}" in ps[2]["judge"]
        assert policy.speaker_text(style).splitlines()[0].startswith("  1. 接话题本身")
    for p in policy.PRINCIPLES_39:                          # 39.x 的原文一字没动
        assert p["speaker"].startswith(p["name"]) and p["judge"].startswith(p["name"])
    assert "带一样新东西" in policy.speaker_text() and "带一样新东西" not in policy.speaker_text("39")

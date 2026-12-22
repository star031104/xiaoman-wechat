"""41.0 换版报警（eval/ops.drift_issue）：昨天各用途的输出 token、耗时和之前同一版的几天比。"""
from aigroup.eval.ops import DRIFT, DRIFT_FP, drift_issue


def _day(out=60, ms=900, n=100, ver="41.0.0", effort=None, models=("deepseek-flash",), use="room"):
    u = {"n": n, "fail": 0, "ms": ms * n, "in": 2000 * n, "out": out * n, "think": 0, "usd": 0.0}
    if effort:
        u["effort"] = effort
    return {"ver": ver, "uses": {use: u}, "profiles": {"ds": {"ok": n, "fail": 0, "ms": ms * n, "models": list(models)}}}


def _get(days: dict):
    return lambda d: days.get(d) or {}


BASE = {f"2026-12-{d:02d}": _day() for d in range(14, 21)}          # 12-14 ～ 12-20 都一样


def test_quiet_when_nothing_moved():
    msg, det = drift_issue(_get({**BASE, "2026-12-21": _day(out=63, ms=1000)}), "2026-12-22")
    assert msg == "" and det["uses"]["room"]["base_days"] == 7 and det["day"] == "2026-12-21"


def test_output_tokens_jump_alerts():
    msg, det = drift_issue(_get({**BASE, "2026-12-21": _day(out=85)}), "2026-12-22")
    assert "读局面每次输出 60 → 85 个 token（+42%）" in msg and "12-21" in msg and det["uses"]["room"]["d_out"] == 0.42
    msg, _ = drift_issue(_get({**BASE, "2026-12-21": _day(out=35)}), "2026-12-22")
    assert "-42%" in msg                                               # 变少也算


def test_latency_alone_needs_two_uses():
    slow = _day(ms=1500)
    assert drift_issue(_get({**BASE, "2026-12-21": slow}), "2026-12-22")[0] == ""     # 只有一个用途变慢：多半是高峰
    days = {k: {**v, "uses": {**v["uses"], "judge": dict(v["uses"]["room"])}} for k, v in BASE.items()}
    y = _day(ms=1500)
    y["uses"]["judge"] = dict(y["uses"]["room"])
    msg, _ = drift_issue(_get({**days, "2026-12-21": y}), "2026-12-22")
    assert "读局面每次 0.9 → 1.5 秒" in msg and "挑句子每次" in msg


def test_only_same_version_same_effort_and_enough_calls():
    y = _day(out=85)
    old = {k: {**v, "ver": "40.1.0"} for k, v in BASE.items()}          # 之前是上一版程序：提示词不一样，不比
    assert drift_issue(_get({**old, "2026-12-21": y}), "2026-12-22")[0] == ""
    assert drift_issue(_get({**BASE, "2026-12-21": _day(out=85, effort="low")}), "2026-12-22")[0] == ""   # 开了思考：不比
    assert drift_issue(_get({**BASE, "2026-12-21": _day(out=85, n=5)}), "2026-12-22")[0] == ""            # 昨天才调了 5 次
    two = {k: BASE[k] for k in list(BASE)[-2:]}                          # 之前只有两天的数：不够
    assert drift_issue(_get({**two, "2026-12-21": y}), "2026-12-22")[0] == ""


def test_new_model_name_alerts():
    y = _day(models=("deepseek-v4.2-flash",))
    msg, det = drift_issue(_get({**BASE, "2026-12-21": y}), "2026-12-22")
    assert "回的型号变成了 deepseek-v4.2-flash" in msg and det["models"]["ds"] == ["deepseek-v4.2-flash"]


def test_ops_tick_writes_banner_once_a_day(cfg, brain):
    from conftest import _gc
    gc, _ = _gc(cfg, brain)

    class L:
        profiles = {}

        def _today(self):
            return "2026-12-22"

        def stats(self):
            return {}
    for d, v in {**BASE, "2026-12-21": _day(out=85)}.items():
        gc.db.set(f"llm_stats_{d}", v)
    gc._drift_tick(L())
    assert DRIFT in gc.health_issues() and gc.db.get("llm_drift")["checked"] == "2026-12-22"
    gc.clear_health(DRIFT)
    gc._drift_tick(L())                                                  # 同一天不再算第二遍
    assert DRIFT not in gc.health_issues()


def test_new_fingerprint_alerts_then_expires(cfg, brain):
    from conftest import _gc
    gc, _ = _gc(cfg, brain)

    class L:
        profiles = {"ds": type("P", (), {"model": "deepseek-flash"})()}
        st = {"profiles": {"ds": {"fp": ["aaaa1111"]}}}

        def stats(self):
            return self.st
    llm = L()
    gc._fp_tick(llm, 1000.0)
    assert DRIFT_FP not in gc.health_issues()                          # 第一次见到指纹：只记
    assert gc.db.get("llm_fp_seen")["ds"] == {"aaaa1111": 1000.0}
    gc._fp_tick(llm, 2000.0)
    assert DRIFT_FP not in gc.health_issues()
    llm.st = {"profiles": {"ds": {"fp": ["aaaa1111", "bbbb2222"]}}}
    gc._fp_tick(llm, 3000.0)
    msg = gc.health_issues()[DRIFT_FP]
    assert "deepseek-flash" in str(msg) and "aaaa1111 变成了 bbbb2222" in str(msg)
    gc._fp_tick(llm, 3000.0 + 86400)
    assert DRIFT_FP in gc.health_issues()                              # 一天后还挂着
    gc._fp_tick(llm, 3000.0 + 4 * 86400)
    assert DRIFT_FP not in gc.health_issues()                          # 3 天后自己消失

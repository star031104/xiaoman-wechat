"""41.0 “认真查”的题库（tests/group/deep_questions.yaml）和 scripts/deep_eval.py 的汇总。"""
import importlib.util
from pathlib import Path

import yaml

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())   # 两个仓库测试放的层数不一样


def _load():
    spec = importlib.util.spec_from_file_location("deep_eval_script", ROOT / "scripts" / "deep_eval.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_bank_file_has_20_questions_in_4_kinds():
    here = Path(__file__).parent
    qs = yaml.safe_load((here / "deep_questions.yaml").read_text(encoding="utf-8"))
    assert len(qs) == 20 and len({q["id"] for q in qs}) == 20
    kinds = {}
    for q in qs:
        kinds[q["kind"]] = kinds.get(q["kind"], 0) + 1
        assert 12 <= len(q["q"]) <= 60
    assert kinds == {"评价": 5, "对比": 5, "来龙去脉": 5, "数字": 5}


def test_bank_row_and_summary():
    m = _load()
    B = type("B", (), {"n_search": 20, "n_page": 9})()
    s = {"pages": 7, "n_findings": 12, "dropped": 3, "dropped_points": 1,
         "report": {"title": "某某的评价", "summary": ["a"], "sections": [{"points": [{}, {}]}, {"points": [{}]}],
                    "sources": [{}, {}, {}, {}], "unknowns": ["x"], "disagree": []}}
    r = m.bank_row("eval-1", "评价", s, B, 181.4)
    old = {"id": "eval-1", "kind": "评价", "ok": True, "seconds": 181, "searches": 20, "opens": 9, "pages": 7, "findings": 12,
           "dropped": 3, "dropped_points": 1, "points": 3, "sources": 4, "unknowns": 1, "disagree": 0, "title": "某某的评价"}
    assert {k: r[k] for k in old} == old                                # 41.0 的那些数一个没变
    assert (r["must"], r["covered"], r["missed"], r["gap_subs"], r["gap_findings"], r["sites"], r["multi"]) == (0, 0, [], 0, 0, 0, 0)
    bad = m.bank_row("cmp-1", "对比", None, B, 480)
    assert bad["ok"] is False and bad["pages"] == 0
    thin = m.bank_row("num-1", "数字", {"pages": 2, "n_findings": 3, "dropped": 0, "report": {"summary": ["a"], "sources": [{}]}}, B, 90)
    summ = m.bank_summary([r, bad, thin])
    assert summ["n"] == 3 and summ["ok"] == 2 and summ["dropped_rate"] == round(3 / 18, 3)
    assert summ["with_unknowns"] == 1 and summ["thin"] == ["num-1"]


def test_bank_must_points_are_checkable():
    """42.0 每道题写了“好报告该提到的点”：3~6 个，每个给 1~5 种写法；题目自己的字不能当“该提到的点”（那等于白送）。"""
    here = Path(__file__).parent
    qs = yaml.safe_load((here / "deep_questions.yaml").read_text(encoding="utf-8"))
    for q in qs:
        must = q.get("must")
        assert isinstance(must, list) and 3 <= len(must) <= 6, q["id"]
        for alts in must:
            assert isinstance(alts, list) and 1 <= len(alts) <= 5 and all(isinstance(a, str) and len(a) >= 2 for a in alts), (q["id"], alts)
            assert not any(a.lower() in q["q"].lower() for a in alts), (q["id"], alts)


def test_must_cover_gap_numbers_and_summary():
    m = _load()
    rep = {"title": "xz 后门", "verdict": "微软工程师发现的", "summary": ["CVE-2024-3094，影响 5.6.0 和 5.6.1"],
           "sections": [{"h": "经过", "points": [{"text": "Jia Tan 潜伏两年拿到维护权", "cite": [1, 2]}, {"text": "只影响 sshd", "cite": [3]}]}],
           "sources": [{"site": "Openwall"}, {"site": "LWN"}, {"site": "Openwall"}], "unknowns": [], "disagree": ["A 说……，B 说……"]}
    text = m.report_text(rep)
    assert "Jia Tan" in text and "## 经过" in text and "说法不一样的：" in text and "没查到的" not in text
    must = [["Andres Freund", "微软工程师"], ["Jia Tan", "JiaT75"], ["cve-2024-3094"], ["Debian", "Fedora"]]
    assert m.must_cover(text, must) == (3, ["Debian"]) and m.must_cover(text, None) == (0, [])
    B = type("B", (), {"n_search": 20, "n_page": 9})()
    r = m.bank_row("evt-1", "来龙去脉", {"pages": 7, "n_findings": 9, "dropped": 1, "dropped_points": 1, "gap_subs": 2, "gap_findings": 3,
                                        "report": rep}, B, 300, must)
    assert (r["must"], r["covered"], r["missed"], r["gap_subs"], r["gap_findings"], r["sites"], r["multi"]) == (4, 3, ["Debian"], 2, 3, 2, 1)
    bad = m.bank_row("evt-2", "来龙去脉", None, B, 480, [["Falcon"], ["291"]])
    summ = m.bank_summary([r, bad])
    assert summ["coverage"] == round(3 / 6, 3) and summ["gap_runs"] == 1 and summ["gap_findings"] == 3     # 没交报告的题：该提到的全算没提到
    assert summ["multi_rate"] == 0.5 and summ["dropped_points_rate"] == round(1 / 3, 3) and summ["sites"] == 2
    lines = m.side_by_side({"summary": {**summ, "coverage": 0.4}}, {"summary": summ})
    assert any("该提到的点提到了" in x and "40%" in x and "50%" in x for x in lines)


def test_tally_counts_only_agreed_wins():
    m = _load()
    t = m.tally([{"overall": "b", "cover": "b", "concrete": "tie", "honest": "a", "useful": "b"},
                 {"overall": "tie", "cover": "b", "concrete": "tie", "honest": "tie", "useful": "a"}])
    assert t["overall"] == {"win": 1, "tie": 1, "lose": 0} and t["cover"]["win"] == 2 and t["honest"]["lose"] == 1

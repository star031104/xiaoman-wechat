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
    assert r == {"id": "eval-1", "kind": "评价", "ok": True, "seconds": 181, "searches": 20, "opens": 9, "pages": 7, "findings": 12,
                 "dropped": 3, "dropped_points": 1, "points": 3, "sources": 4, "unknowns": 1, "disagree": 0, "title": "某某的评价"}
    bad = m.bank_row("cmp-1", "对比", None, B, 480)
    assert bad["ok"] is False and bad["pages"] == 0
    thin = m.bank_row("num-1", "数字", {"pages": 2, "n_findings": 3, "dropped": 0, "report": {"summary": ["a"], "sources": [{}]}}, B, 90)
    summ = m.bank_summary([r, bad, thin])
    assert summ["n"] == 3 and summ["ok"] == 2 and summ["dropped_rate"] == round(3 / 18, 3)
    assert summ["with_unknowns"] == 1 and summ["thin"] == ["num-1"]

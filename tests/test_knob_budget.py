"""41.0 开关预算：开关只减不增。

40.1 有 404 个设置、208 个能在小屋里改的。41.0 加了 9 个（回应分五种、刚才聊了啥、看文件两个、探索槽、先问一句、
复核后备、长截图切块、视频一帧一张），同时并掉了 11 个从来没人关过的旧开关、把 7 个数写成了常量——合起来比 40.1 少。
43.0 又少了 6 个：点表情、拍回去、按安排改签名（微信上都做不到），还有三个早就没有代码在读的。
以后要加一个开关，先删一个（或者把一个没人调过的数改成常量），再改这里的数。
"""
from aigroup.chat.settings import DEFAULTS, KNOBS

MAX_DEFAULTS = 396
MAX_KNOBS = 207

GONE = ("v33_emotions", "lore_v2", "admit_one_bubble", "typo_fix_chance", "label_nb_min_acc", "tier_close_calls", "empty_pen",
        "example_k", "critic_v2", "rewrite_minimal", "hard_rules")


def test_knobs_do_not_grow():
    assert len(DEFAULTS) <= MAX_DEFAULTS, f"设置有 {len(DEFAULTS)} 个，超过 {MAX_DEFAULTS}：要加开关先删一个"
    assert len(KNOBS) <= MAX_KNOBS, f"小屋里能改的有 {len(KNOBS)} 个，超过 {MAX_KNOBS}：要加先删一个"
    assert all(k in DEFAULTS for k in KNOBS)


def test_merged_knobs_stay_gone():
    assert not [k for k in GONE if k in DEFAULTS or k in KNOBS]


def test_overview_numbers_are_current():
    """docs/机制总览.md 里那行数是脚本生成的：代码变了没重新生成，这里会红（跑 python scripts/overview_numbers.py --write）。"""
    import importlib.util
    from pathlib import Path
    root = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
    spec = importlib.util.spec_from_file_location("overview_numbers", root / "scripts" / "overview_numbers.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.line() in (root / "docs" / "机制总览.md").read_text(encoding="utf-8")


def test_slim_persona_version_v4(cfg, brain, tmp_path):
    """41.0 瘦身版（persona_version = v4，默认不用）：人设换成同目录的 .v4.md；几块的字数上限收紧，但你单独调过的不动。"""
    from aigroup.chat.character import SLIM_CAPS
    from conftest import GROUP, _gc
    from pathlib import Path
    gc, _ = _gc(cfg, brain)
    assert not gc.slim(GROUP) and gc.cap(GROUP, "mem_self_chars", 1800) == DEFAULTS["mem_self_chars"]
    gc.g["persona_version"] = "v4"
    assert gc.slim(GROUP)
    assert {k: gc.cap(GROUP, k, 0) for k in SLIM_CAPS} == SLIM_CAPS
    gc.g["roster_chars"] = 2000                                   # 单独调过的：照你的来
    assert gc.cap(GROUP, "roster_chars", 4800) == 2000 and gc.cap(GROUP, "person_chars", 450) == SLIM_CAPS["person_chars"]
    assert all(v < DEFAULTS[k] for k, v in SLIM_CAPS.items())
    # 人设文件：有 .v4.md 就用它，没有就还用原来那份
    d = Path(cfg.root) / "persona"
    d.mkdir(parents=True, exist_ok=True)
    body = "---\nname: 小满\n---\n\n# 你是谁\n\n{}\n"
    (d / "t.v2.md").write_text(body.format("原来那份"), encoding="utf-8")
    gc.g["persona_v2_file"] = "persona/t.v2.md"
    assert "原来那份" in gc.v2_persona().body and gc.v2(GROUP)
    (d / "t.v4.md").write_text(body.format("瘦身的那份"), encoding="utf-8")
    assert "瘦身的那份" in gc.v2_persona().body
    gc.g["persona_version"] = "v2"
    assert "原来那份" in gc.v2_persona().body and gc.v2(GROUP) and not gc.slim(GROUP)

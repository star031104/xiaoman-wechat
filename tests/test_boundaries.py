"""42.1 边界只减不增：反着叫的调用、太复杂的函数、外人写的表。和开关预算（test_knob_budget）一个办法——
做少了就把 scripts/boundaries.py 里的上限改小；超了先想办法减，别把上限改大。"""
import ast
import importlib.util
from pathlib import Path

from aigroup.core.modules import CALLS, NAMES, module_of
from aigroup.core.tables import TABLES

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
_spec = importlib.util.spec_from_file_location("boundaries", ROOT / "scripts" / "boundaries.py")
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
SRC = B.sources(ROOT)


def test_every_file_belongs_to_a_module():
    lost = [r for r in SRC if not module_of(r)]
    assert not lost, f"这几个文件没写归哪个模块（aigroup/core/modules.py）：{lost}"
    assert {module_of(r) for r in SRC} - {"-"} == set(NAMES)


def test_only_shrink():
    n = B.numbers(SRC)
    over = {k: (n[k], B.MAX[k]) for k in B.MAX if n[k] > B.MAX[k]}
    assert not over, f"超了（现在, 上限）：{over}。python scripts/boundaries.py --list 看是谁"
    slack = {k: (n[k], B.MAX[k]) for k in B.MAX if n[k] < B.MAX[k]}
    assert not slack, f"比上限少了：把 scripts/boundaries.py 里 MAX 的数改小，免得又涨回来：{slack}"


def test_outside_writers_are_the_registered_ones():
    got = {(t, m) for t, v in B.outside_writers(SRC).items() for m in v}
    assert got == {(t.name, m) for t in TABLES.values() for m in t.also}, "别的模块要写这张表：叫主人的函数；真要直接写，在 core/tables.py 的 also 里登记原因"


def test_base_calls_nobody():
    """底座（chat/common.py）谁都能叫，它自己不叫业务模块的方法——人名册（memory/people.person）和说话那边给的 own_lines 除外。"""
    cls = next(c for c in ast.parse(SRC["chat/common.py"]).body if isinstance(c, ast.ClassDef))
    own = {f.name for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    names = {x.attr for x in ast.walk(cls) if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "self"}
    mixins = {f.name for r, s in SRC.items() if module_of(r) in CALLS for c in ast.parse(s).body if isinstance(c, ast.ClassDef) and c.name.endswith("Mixin")
              for f in c.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert (names - own) & mixins == {"person", "own_lines"}


def test_the_counter_itself():
    src = {"chat/speak.py": "class SpeakMixin:\n    def say(self):\n        self.idle_tick(); self.see()\n",
           "chat/idle.py": "class IdleMixin:\n    def idle_tick(self):\n        self.say()\n", "chat/ingest.py": "class IngestMixin:\n    def see(self):\n        pass\n"}
    assert dict(B.reverse_calls(src)) == {("M4", "M8", "chat/speak.py", "idle_tick"): 1} and sum(B.cross_calls(src).values()) == 3
    f = ast.parse("def f(a, b):\n    if a and b or a:\n        return [x for x in a if x]\n    for i in a:\n        pass\n    else:\n        pass\n"
                  "    try:\n        assert a\n    except ValueError:\n        pass\n    def g():\n        if a:\n            pass\n    return 1 if a else 2\n").body[0]
    assert B.complexity(f) == 1 + 1 + 2 + 2 + 2 + 1 + 1 + 1
    assert B.outside_writers({"web/server.py": 'x = "UPDATE qq_people SET a=1"', "memory/people.py": 'x = "UPDATE qq_people SET a=1"'}) == {"qq_people": {"M11": {"web/server.py"}}}

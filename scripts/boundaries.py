"""42.1 边界：三样“只减不增”的东西，数一遍（上限在下面 MAX；tests/group/test_boundaries.py 守着，发版闸门里会打印）。

    python scripts/boundaries.py            # 三个数和上限
    python scripts/boundaries.py --list     # 连哪些函数太复杂、谁反着叫了谁、哪张表有外人在写一起列出来

- 反着叫的调用：八个业务模块（M1～M8）之间只能顺着 core/modules.CALLS 的方向叫。只数 GroupChat 的 Mixin 里 self.方法() 跨模块的
- 太复杂的函数：圈复杂度超过 40（和 radon 一个数法；这里自己数，不用另装东西）
- 外人写的表：一张表只有主人能直接写（core/tables.py），别的模块要写就叫主人的函数
"""
from __future__ import annotations

import ast
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TOO_COMPLEX = 40
MAX = {"reverse": 6, "complex": 48, "writers": 0}       # 只减不增：做少了就把这里的数改小，别往大改（42.0 是 89、58、26；42.1 是 60、57、4）
WRITE_RX = re.compile(r"(?:INSERT(?: OR \w+)? INTO|UPDATE(?: OR \w+)?|DELETE FROM)\s+(qq_\w+|kv|ids)\b")
NOT_COUNTED = ("memory/forget.py",             # 删干净：照 core/tables.py 写的规则跑的
               "eval/inject.py")               # 注入演练：只往临时复制出来的库里埋材料，碰不到线上的


def sources(root: Path = ROOT) -> dict[str, str]:
    base = Path(root) / "aigroup"
    return {p.relative_to(base).as_posix(): p.read_text(encoding="utf-8") for p in sorted(base.rglob("*.py"))}


def complexity(fn) -> int:
    n, todo = 1, list(fn.body)
    while todo:
        x = todo.pop()
        if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue                           # 套在里面的小函数单独算，不算在外面这个头上
        if isinstance(x, ast.Try):
            n += len(x.handlers) + bool(x.orelse)
        elif isinstance(x, ast.BoolOp):
            n += len(x.values) - 1
        elif isinstance(x, (ast.If, ast.IfExp, ast.Assert)):
            n += 1
        elif isinstance(x, (ast.For, ast.AsyncFor, ast.While)):
            n += 1 + bool(x.orelse)
        elif isinstance(x, ast.comprehension):
            n += 1 + len(x.ifs)
        todo += ast.iter_child_nodes(x)
    return n


def complex_functions(src: dict[str, str], limit: int = TOO_COMPLEX) -> list[tuple[int, str, str]]:
    out = []
    for rel, text in src.items():
        for top in ast.parse(text).body:
            for f in ([top] if not isinstance(top, ast.ClassDef) else top.body):
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    c = complexity(f)
                    if c > limit:
                        out.append((c, rel, f.name))
    return sorted(out, reverse=True)


def cross_calls(src: dict[str, str]) -> Counter:
    """(哪个模块, 叫了哪个模块, 哪个文件, 叫的方法) → 几处。只算 M1～M8 之间的。"""
    from aigroup.core.modules import CALLS, module_of
    defs, users = defaultdict(set), []
    for rel, text in src.items():
        for c in ast.parse(text).body:
            if isinstance(c, ast.ClassDef) and (c.name.endswith("Mixin") or c.name == "GroupChat"):
                users.append((rel, c))
                for f in c.body:
                    if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        defs[f.name].add(rel)
    got: Counter = Counter()
    for rel, c in users:
        a = module_of(rel)
        for x in ast.walk(c):
            if (isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "self"
                    and x.attr in defs and rel not in defs[x.attr]):
                for d in defs[x.attr]:
                    b = module_of(d)
                    if a != b and a in CALLS and b in CALLS:
                        got[(a, b, rel, x.attr)] += 1
    return got


def reverse_calls(src: dict[str, str]) -> Counter:
    from aigroup.core.modules import CALLS
    return Counter({k: n for k, n in cross_calls(src).items() if k[1] not in CALLS[k[0]]})


def outside_writers(src: dict[str, str]) -> dict[str, dict[str, set]]:
    """表 → {不是主人的模块: 在哪些文件里直接写了它}。"""
    from aigroup.core.modules import module_of
    from aigroup.core.tables import TABLES
    out: dict = defaultdict(lambda: defaultdict(set))
    for rel, text in src.items():
        if rel in NOT_COUNTED:
            continue
        for t in set(WRITE_RX.findall(text)):
            m = module_of(rel)
            if t not in TABLES or m != TABLES[t].owner:
                out[t][m].add(rel)
    return {t: dict(v) for t, v in sorted(out.items())}


def numbers(src: dict[str, str] | None = None) -> dict:
    src = src or sources()
    return {"reverse": sum(reverse_calls(src).values()), "cross": sum(cross_calls(src).values()),
            "complex": len(complex_functions(src)), "writers": sum(len(v) for v in outside_writers(src).values())}


def main():
    src = sources()
    n = numbers(src)
    print(f"反着叫的调用 {n['reverse']} 处（上限 {MAX['reverse']}；M1～M8 之间一共 {n['cross']} 处）；太复杂的函数 {n['complex']} 个（上限 {MAX['complex']}）；"
          f"外人写的表 {n['writers']} 处（上限 {MAX['writers']}）")
    over = [k for k in MAX if n[k] > MAX[k]]
    if over:
        print(f"超了：{'、'.join(over)}（加 --list 看是谁）")
    if "--list" not in sys.argv:
        sys.exit(1 if over else 0)
    print("\n太复杂的：")
    for c, rel, name in complex_functions(src):
        print(f"  {c:4d}  {rel} {name}")
    print("\n反着叫的：")
    by = defaultdict(list)
    for (a, b, rel, m), k in reverse_calls(src).items():
        by[(a, b)].append((k, f"{m}←{rel}" + (f"×{k}" if k > 1 else "")))
    for (a, b), xs in sorted(by.items(), key=lambda x: -sum(k for k, _ in x[1])):
        print(f"  {a}→{b} {sum(k for k, _ in xs)}：" + "、".join(t for _, t in sorted(xs, reverse=True)))
    print("\n外人写的表：")
    for t, v in outside_writers(src).items():
        print(f"  {t}：" + "；".join(f"{m}（{'、'.join(sorted(fs))}）" for m, fs in sorted(v.items())))


if __name__ == "__main__":
    main()

"""43.0 从入口走一遍：哪些方法一个地方都叫不到。

    python scripts/reach.py            列出来（几行、在哪个文件）；有就返回 1

为什么要有：“别理我”这条规矩，函数写了、单个测试也过了，可拆主流程的时候叫它的那一行丢了，线上从来没生效过，几个月没人发现。
单测只证明“这个函数对”，证明不了“有人叫它”。tests/group/test_drill_findings.py 守着：走不到的一个都不许有，真有理由留着的写进名单。

怎么走：入口 = 每个文件最外层跑到的代码、类里的常量、run.py、scripts/ 里的工具；一个方法里出现过的名字都算它可能叫到的
（字符串里的也算：getattr、登记表）。所以它只会漏报，不会冤枉：报出来的就是真没人叫。
"""
from __future__ import annotations

import ast
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
DYNAMIC = re.compile(r"^(t_|_s_|handle_|__)")             # 按名字拼出来叫的：工具箱的 t_xxx、社区的 _s_xxx、HTMLParser 的 handle_xxx
LIBRARY = {"HTMLParser", "Filter", "Handler"}             # 继承自这些的：由库来叫


def _names(node) -> set[str]:
    out = set()
    for x in ast.walk(node):
        if isinstance(x, ast.Name):
            out.add(x.id)
        elif isinstance(x, ast.Attribute):
            out.add(x.attr)
        elif isinstance(x, ast.Constant) and isinstance(x.value, str) and WORD.fullmatch(x.value):
            out.add(x.value)
        elif isinstance(x, (ast.Import, ast.ImportFrom)):
            out |= {a.name.split(".")[-1] for a in x.names}
    return out


def unreachable(root: Path = ROOT) -> list[str]:
    """→ ["几行 文件 名字", …]，长的在前。"""
    root = Path(root)
    where, uses, start, forced = defaultdict(list), {}, set(), set()
    func = (ast.FunctionDef, ast.AsyncFunctionDef)
    for p in sorted((root / "aigroup").rglob("*.py")):
        rel = p.relative_to(root / "aigroup").as_posix()
        for n in ast.parse(p.read_text(encoding="utf-8")).body:
            if isinstance(n, ast.ClassDef):
                lib = any(getattr(b, "id", getattr(b, "attr", "")) in LIBRARY for b in n.bases)
                for f in n.body:
                    if isinstance(f, func):
                        k = (rel, n.name, f.name)
                        where[f.name].append(k)
                        uses[k] = (_names(f), f.end_lineno - f.lineno + 1)
                        if lib or DYNAMIC.match(f.name):
                            forced.add(k)
                    else:
                        start |= _names(f)
            elif isinstance(n, func):
                k = (rel, "", n.name)
                where[n.name].append(k)
                uses[k] = (_names(n), n.end_lineno - n.lineno + 1)
            elif not isinstance(n, (ast.Import, ast.ImportFrom)):
                start |= _names(n)
    for p in [root / "run.py", *(root / "scripts").glob("*.py")]:
        if p.name != "reach.py":
            start |= _names(ast.parse(p.read_text(encoding="utf-8")))
    seen, todo = set(), [k for n in start for k in where.get(n, [])] + list(forced)
    while todo:
        k = todo.pop()
        if k not in seen:
            seen.add(k)
            todo += [x for n in uses[k][0] for x in where.get(n, []) if x not in seen]
    left = sorted(((uses[k][1], k) for k in uses if k not in seen), key=lambda x: (-x[0], x[1]))
    return [f"{n} {rel} {(c + '.') if c else ''}{name}".replace(f"{c}.{name}", name) for n, (rel, c, name) in left]


def main() -> int:
    xs = unreachable()
    print("\n".join(xs) or "没有走不到的")
    return 1 if xs else 0


if __name__ == "__main__":
    sys.exit(main())

"""41.0 docs/机制总览.md 里那行“现在的数”是这个脚本生成的（以前是手写的，早就对不上了）。

    python scripts/overview_numbers.py            # 只打印
    python scripts/overview_numbers.py --write    # 写进 docs/机制总览.md 的 <!-- numbers:start --> … <!-- numbers:end --> 之间
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DOC = ROOT / "docs" / "机制总览.md"
RX = re.compile(r"(<!-- numbers:start -->\n).*?(\n<!-- numbers:end -->)", re.S)


def numbers() -> dict:
    from aigroup.chat import layers
    from aigroup.chat.checks import CHECKS, FAILURE_MODES
    from aigroup.chat.group import GroupChat
    from aigroup.chat.settings import DEFAULTS, KNOBS
    mixins = [c for c in GroupChat.__mro__ if c.__name__.endswith("Mixin")]
    return {"mixins": len(mixins), "layers": len([n for n in dir(layers) if not n.startswith("_") and isinstance(getattr(layers, n), type)
                                                  and getattr(layers, n).__module__ == layers.__name__]),
            "defaults": len(DEFAULTS), "knobs": len(KNOBS), "checks": len(CHECKS), "modes": len(FAILURE_MODES)}


def line(n: dict | None = None) -> str:
    n = n or numbers()
    return (f"现在的数（`python scripts/overview_numbers.py --write` 生成，别手改）：GroupChat 由 {n['mixins']} 个 Mixin 拼成；"
            f"设置 {n['defaults']} 个，其中 {n['knobs']} 个在小屋能改；发前检查 {n['checks']} 个；自检清单 {n['modes']} 条。")


def main():
    s = DOC.read_text(encoding="utf-8")
    new = line()
    print(new)
    if "--write" in sys.argv:
        if not RX.search(s):
            sys.exit("docs/机制总览.md 里没找到 <!-- numbers:start --> 标记")
        DOC.write_text(RX.sub(lambda m: m.group(1) + new + m.group(2), s), encoding="utf-8")
        print("写进 docs/机制总览.md 了")


if __name__ == "__main__":
    main()

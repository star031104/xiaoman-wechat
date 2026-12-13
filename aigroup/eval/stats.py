"""39.0 比两个版本 / 两个模型时用的统计（纯函数，只用标准库）。

以前回放对比 20~24 对就下结论：差一两对就翻盘。这里给出
  - 符号检验（sign test）：只看分出胜负的对，A 赢 k 次、B 赢 n-k 次，如果两边其实一样好，出现这么偏的概率（双侧 p）；
  - Wilson 区间：胜率的 95% 区间（样本少时比“胜率 ± 2 倍标准误”靠谱）；
  - 至少要多少对：想看出“胜率 60% vs 50%”这种差别，大概要多少对分出胜负的。
"""
from __future__ import annotations

import math

MIN_PAIRS = 100              # 分出胜负的对少于这个数，只报数字，不下“谁更好”的结论


def sign_test(wins: int, losses: int) -> float:
    """双侧精确二项检验（p=0.5）。平局不算。"""
    n = int(wins) + int(losses)
    if n == 0:
        return 1.0
    k = min(int(wins), int(losses))
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (max(0.0, (c - r) / d), min(1.0, (c + r) / d))


def pairs_needed(rate: float = 0.6, alpha: float = 0.05, power: float = 0.8) -> int:
    """想以 power 的把握看出真实胜率 rate（对 0.5），大概要多少对分出胜负的（正态近似）。"""
    za, zb = 1.959964, {0.8: 0.841621, 0.9: 1.281552}.get(power, 0.841621)
    if not 0.5 < rate < 1:
        raise ValueError("rate 要在 0.5 和 1 之间")
    n = ((za * 0.5 + zb * math.sqrt(rate * (1 - rate))) / (rate - 0.5)) ** 2
    return int(math.ceil(n))


def summarize(wins: int, losses: int, ties: int = 0, a: str = "A", b: str = "B", min_pairs: int = MIN_PAIRS) -> dict:
    """wins = B 赢的对数，losses = A 赢的对数。返回数字 + 一句结论。"""
    n = wins + losses
    p = sign_test(wins, losses)
    lo, hi = wilson(wins, n)
    if n < min_pairs:
        verdict = f"分出胜负的只有 {n} 对（不到 {min_pairs}），先别下结论"
    elif p >= 0.05:
        verdict = f"看不出 {a} 和 {b} 谁更好（p={p:.2f}）"
    else:
        verdict = f"{b} 更好" if wins > losses else f"{a} 更好"
        verdict += f"（p={p:.3f}）"
    return {"n": n, "wins": wins, "losses": losses, "ties": ties, "rate": round(wins / n, 3) if n else None,
            "ci": (round(lo, 3), round(hi, 3)), "p": round(p, 4), "verdict": verdict}

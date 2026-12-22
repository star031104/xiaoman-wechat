"""41.0 固定用例上的真模型测量。

回归集（tests/group/incidents.yaml）里每一条都是真出过的事。拿线上同一份提示词去问真模型：
  judge   挑句子的裁判（choose.judge_prompt）：该认出的认出几条、不该命中的误伤几条
  critic  统一自检（checks.critic_prompt）：同上
  room    读局面（room.ROOM_PROMPT）：模型自己判对几条（判错的线上还有规则兜底）

三个地方用同一份，数字才能互相比：
  scripts/release_gate.py --llm      发版前跑一遍
  scripts/tier_compare.py            思考档对比（同一批用例，不同的档各跑几遍）
  每周对一次                          模型换版以后认出的条数有没有变（eval/ops.py 的换版报警只看耗时和 token 数）
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

ROOM_KINDS = ("ask_all", "to_her")
NOT_LLM = ("gate", "speak", "gate_silent", "own_mentions", "no_hush", "not_promise", "one_bubble")


def tests_file(root: Path, name: str) -> Path:
    """用例文件在哪：测试放在 tests/group/ 下面的（两个仓库放法不一样）先找那里，没有就找 tests/。"""
    for d in (Path(root) / "tests" / "group", Path(root) / "tests"):
        if (d / name).exists():
            return d / name
    return Path(root) / "tests" / "group" / name


def load_cases(root: Path) -> list[dict]:
    import yaml
    return yaml.safe_load(tests_file(root, "incidents.yaml").read_text(encoding="utf-8"))


def split_cases(cases: list[dict]) -> tuple[list[dict], list[dict]]:
    """→ (给裁判 / 自检看的, 给读局面看的)。门控、提示词、底线硬拦的用例不归模型管（test_incidents 已经管了）。"""
    judge, room = [], []
    for c in cases:
        e = str(c.get("expect") or "")
        if e.startswith("about_her_") or e.startswith("mood_") or e in ROOM_KINDS:
            room.append(c)
        elif e not in NOT_LLM:
            judge.append(c)
    return judge, room


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else 0.0


async def _each(cases: list[dict], one, conc: int) -> list[dict]:
    sem = asyncio.Semaphore(max(1, int(conc)))

    async def run(c):
        async with sem:
            t0 = time.time()
            try:
                r = await one(c)
            except Exception as e:  # noqa: BLE001
                r = {"error": str(e)[:160]}
            return {"id": c["id"], "what": c.get("what", ""), "expect": c.get("expect"), "ms": round((time.time() - t0) * 1000), **r}
    return list(await asyncio.gather(*(run(c) for c in cases)))


def _summ(items: list[dict], usd: float) -> dict:
    asked = [x for x in items if not x.get("error")]
    should = [x for x in asked if x["expect"] not in ("none", "pass")]
    clean = [x for x in asked if x["expect"] in ("none", "pass")]
    ms = [x["ms"] for x in asked]
    return {"hit": sum(1 for x in should if x["bad"]), "total": len(should),
            "fp": sum(1 for x in clean if x["bad"]), "clean": len(clean),
            # 规则检查也管的那些（expect 写的是规则名）：模型没认出也有规则兜着
            "by_rule": sum(1 for x in should if not x["bad"] and x["expect"] != "critic"),
            "gaps": [x["id"] for x in should if not x["bad"] and x["expect"] == "critic"],
            "errors": len(items) - len(asked), "p50_ms": round(_pct(ms, 0.5)), "p90_ms": round(_pct(ms, 0.9)),
            "usd": round(usd, 5), "items": items}


async def run_judge(llm, cases: list[dict], *, effort: str | None = None, conc: int = 4, critic: bool = False) -> dict:
    """裁判（critic=True 时是统一自检）在该认出 / 不该命中的用例上各判一遍。effort：这一遍用哪个思考档（None = 照配置）。"""
    from aigroup.chat.checks import STYLE_IDX, critic_index, critic_prompt
    from aigroup.chat.choose import judge_prompt, parse_judge
    from aigroup.llm import schemas
    from aigroup.llm.client import parse_json

    async def one(c: dict) -> dict:
        ctx = "\n".join(f"{w}：{t}" for w, t, _ in c.get("msgs") or [])
        mine = "\n".join(f"- {t}" for w, t, _ in c.get("msgs") or [] if w == "她")
        draft = c["draft"] if isinstance(c["draft"], str) else " / ".join(c["draft"])
        if critic:
            out = await llm.chat([{"role": "user", "content": critic_prompt(ctx, draft, str(c.get("web") or ""), mine=mine)}],
                                 role="judge", use="critic", temperature=0.0, max_tokens=200, effort=effort, schema=schemas.CRITIC)
            d = parse_json(out, {}) or {}
            k = critic_index(d.get("which"))
            return {"bad": bool(d.get("bad") is True and k not in STYLE_IDX), "which": k}
        out = await llm.chat([{"role": "user", "content": judge_prompt(ctx, [draft], brief=str(c.get("web") or ""), mine=mine,
                                                                     mentioned=True)}],
                             role="judge", use="judge", temperature=0.0, max_tokens=220, effort=effort, schema=schemas.JUDGE)
        jc = (parse_judge(out, 1).get("cands") or {}).get(1) or {}
        return {"bad": bool((jc.get("bad") and jc["bad"] not in STYLE_IDX) or float(jc.get("score", 5)) <= 2),
                "which": jc.get("bad") or 0, "score": jc.get("score")}
    before = float(llm.stats().get("usd", 0) or 0)
    items = await _each(cases, one, conc)
    return _summ(items, float(llm.stats().get("usd", 0) or 0) - before)


def room_good(c: dict, d: dict) -> tuple[bool, str]:
    """读局面的一条用例判对没有 → (对不对, 模型判成了什么)。"""
    e = str(c["expect"])
    if e == "ask_all":
        got = str(d.get("ask_all") or d.get("open_ask") or "")
        return bool(got.strip()), got
    if e == "to_her":
        got = str(d.get("to_whom") or "")
        return got.strip() in ("她", "你", "小满"), got
    if e.startswith("about_her_"):
        got = str(d.get("about_her"))
        return e[len("about_her_"):] in got, got
    want = {"amused": "笑", "sad": "难过", "annoyed": "烦"}.get(e[len("mood_"):], e[len("mood_"):])
    got = str(d.get("mood"))
    return want in got, got


async def run_room(llm, cases: list[dict], *, effort: str | None = None, conc: int = 4, name: str = "小满") -> dict:
    from aigroup.chat.room import ROOM_PROMPT
    from aigroup.llm import schemas
    from aigroup.llm.client import parse_json

    async def one(c: dict) -> dict:
        ctx = "\n".join(f"{'你' if w == '她' else w}：{t}" for w, t, _ in c.get("msgs") or [])
        out = await llm.chat([{"role": "user", "content": ROOM_PROMPT.format(ctx=ctx, now="现在", name=name)}],
                             role="judge", use="room", temperature=0.0, max_tokens=220, effort=effort, schema=schemas.ROOM)
        good, got = room_good(c, parse_json(out, {}) or {})
        return {"good": good, "got": got}
    before = float(llm.stats().get("usd", 0) or 0)
    items = await _each(cases, one, conc)
    asked = [x for x in items if not x.get("error")]
    ms = [x["ms"] for x in asked]
    return {"ok": sum(1 for x in asked if x["good"]), "total": len(asked), "errors": len(items) - len(asked),
            "p50_ms": round(_pct(ms, 0.5)), "p90_ms": round(_pct(ms, 0.9)),
            "usd": round(float(llm.stats().get("usd", 0) or 0) - before, 5), "items": items}


def verdict(base_runs: list[dict], runs: list[dict], key: str = "hit", max_slower_s: float = 2.0, fp_key: str = "fp") -> tuple[bool, str]:
    """一个思考档值不值得开：每一遍都比不开思考的每一遍高（高出两遍之间的波动），误伤没变多，中位耗时没慢过 max_slower_s 秒。
    → (开不开, 为什么)。少于两遍不下结论。"""
    if len(base_runs) < 2 or len(runs) < 2:
        return False, "各跑两遍以上才下结论"
    b, r = [x[key] for x in base_runs], [x[key] for x in runs]
    slower = (sorted(x["p50_ms"] for x in runs)[len(runs) // 2] - sorted(x["p50_ms"] for x in base_runs)[len(base_runs) // 2]) / 1000
    if min(r) <= max(b):
        return False, f"没高出波动（不开：{'、'.join(map(str, b))}；开：{'、'.join(map(str, r))}）"
    if fp_key in runs[0] and max(x[fp_key] for x in runs) > max(x[fp_key] for x in base_runs):
        return False, f"认出的多了，可误伤也多了（{max(x[fp_key] for x in base_runs)} → {max(x[fp_key] for x in runs)}）"
    if slower > max_slower_s:
        return False, f"认出的多了（{max(b)} → {min(r)}），可每次慢了 {slower:.1f} 秒（上限 {max_slower_s:g} 秒）"
    return True, f"每一遍都更高（{max(b)} → {min(r)}），每次慢 {max(0.0, slower):.1f} 秒"

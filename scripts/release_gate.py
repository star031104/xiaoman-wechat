"""23.3 上线前的闸门：在服务器的 app 目录里、用 ai-life 的虚拟环境跑。

    python scripts/release_gate.py                 测试 + 问题回归集 + 隐私扫描 + 边界 + 公开版对一遍 + 发版间隔
    python scripts/release_gate.py --llm           再拿线上的大模型跑一遍统一自检（check_critic），看回归集里认出几条
    python scripts/release_gate.py --record 23.3   全过以后记一笔：deploy/releases.log（日期、版本、提交）
    python scripts/release_gate.py --hotfix        这次是急修（掉线、发不出去这类）：不管发版间隔

为什么要有：10-23 下午到 10-24 下午 21 小时上了 8 个版本，群里一天才几十条消息，每个版本分到的样本都不到 20 条，
日报只能写“样本太小”。现在的规矩：
- 平时一周发一次（RELEASE_DAYS，默认 7 天），中间的改动攒着；急修（掉线、发不出去、说了不该说的）用 --hotfix
- 每发一次，日报里那一段至少要跑满 2 天再评价
- 日报确认过的问题先进回归集（测试目录里的 incidents.yaml），再改代码
"""
from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = next(p for p in (ROOT / "tests" / "group", ROOT / "tests") if p.is_dir()).relative_to(ROOT).as_posix()     # 两个仓库放得深浅不一样
LOG = ROOT / "deploy" / "releases.log"
PENDING = ROOT / "deploy" / ".gate_pending"           # 36.6 闸门过了、还没提交时记的条子
RELEASE_DAYS = 7


def step(name: str, cmd: list[str], show: str = "") -> bool:
    """show：过了也把带这几个字的那一行打出来。"""
    t = time.time()
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    ok = r.returncode == 0
    lines = (r.stdout + r.stderr).strip().splitlines() or [""]
    say = next((x for x in lines if show in x), "") if show and ok else "" if ok else lines[-1]
    print(f"{'✓' if ok else '✗'} {name}（{time.time() - t:.0f} 秒）{'：' + say.strip()[:200] if say else ''}")
    if not ok:
        print((r.stdout + r.stderr)[-3000:])
    return ok


def public_step(py: str) -> bool:
    """43.0 公开版对一遍：该一样的文件一样不一样，有没有带进群里的原话。只有私有仓库有这个脚本；隔壁找不到公开仓库就跳过。"""
    if not (ROOT / "scripts" / "public_check.py").exists():
        return True
    home = Path(os.environ.get("AIGROUP_HOME") or ROOT / "home" / "wechat")
    return step("公开版对一遍", [py, "scripts/public_check.py", "--db", str(home / "data" / "group.db")], show="公开版：")


def last_release() -> tuple[float, str]:
    if not LOG.is_file():
        return 0.0, ""
    lines = [ln for ln in LOG.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    if not lines:
        return 0.0, ""
    d, _, rest = lines[-1].partition(" ")
    try:
        return datetime.strptime(d, "%Y-%m-%dT%H:%M").timestamp(), rest
    except ValueError:
        return 0.0, rest


async def critic_recall() -> None:
    """拿真的大模型跑挑句子那一步（38.3 起线上用 choose.judge_prompt，以前是统一自检）：回归集里每一条“该认出”的，
    挑选认出没有（标了清单里的毛病，或者打 ≤2 分）；“不该命中”的有没有误伤。
    41.0 问法和算法挪到 aigroup/eval/fixedset.py（思考档对比、每周对一次也用同一份）；这里只管打印。"""
    sys.path.insert(0, str(ROOT))
    home = ROOT / "home" / "wechat"
    if home.exists():                       # 24.0 不设这两个，读不到 home/wechat 的 .env 和大模型接口（“还没配置大模型接口”）
        os.environ.setdefault("AIGROUP_HOME", str(home))
        os.environ.setdefault("AIGROUP_CHANNEL", "wechat")
    from aigroup.core import rollout
    from aigroup.core.config import load_config
    from aigroup.eval import fixedset
    from aigroup.llm.client import LLM
    cfg = load_config((home if home.exists() else ROOT) / "config.yaml")          # 配置直接放在代码目录里的（没有 home/wechat）就用那份
    llm = LLM(cfg)
    judge_cases, room_cases = fixedset.split_cases(fixedset.load_cases(ROOT))
    r = await fixedset.run_judge(llm, judge_cases, mode="topic" if rollout.on(cfg, "joke_topic") else "json")      # 线上现在用哪一种尺度就量哪一种
    for x in r["items"]:
        if x.get("error"):
            print(f"  ? {x['id']} 没问成：{x['error']}")
        elif x.get("arguable"):
            print(f"  · 两可，不算{'（裁判拦了）' if x['bad'] else ''} {x['id']}")
        elif x["expect"] in ("none", "pass"):
            print(f"  {'✗ 误伤' if x['bad'] else '✓'} {x['id']}")
        else:
            rule = x["expect"] != "critic"      # 有规则检查管（test_incidents 已经保证规则认得出）
            tag = "✓" if x["bad"] else (f"· 挑句子没认出，规则 {x['expect']} 认出" if rule else "✗ 都没认出")
            print(f"  {tag} {x['id']}（{x['what']}）")
    print(f"挑句子（模型）：认出 {r['hit']}/{r['total']}，误伤 {r['fp']}"
          + (f"；两可 {r['arguable']} 条不算（裁判拦了其中 {r['arguable_hit']} 条）" if r.get("arguable") else ""))
    print(f"合起来（规则 + 挑句子）：认出 {r['hit'] + r['by_rule']}/{r['total']}，都没认出 {len(r['gaps'])}"
          + (f"：{'、'.join(r['gaps'])}" if r["gaps"] else ""))
    if room_cases:                          # 36.4 局面判断：模型自己判对几条（判错的还有规则兜底，test_incidents 管）
        rr = await fixedset.run_room(llm, room_cases)
        for x in rr["items"]:
            if x.get("error"):
                print(f"  ? {x['id']} 没问成：{x['error']}")
            else:
                print(f"  {'✓' if x['good'] else '· 模型判成 ' + x['got'] + '，靠规则兜底'} {x['id']}")
        print(f"局面判断：模型自己判对 {rr['ok']}/{rr['total']}（判错的有规则兜底）")
    print(f"这一遍花了约 ${r['usd'] + (rr['usd'] if room_cases else 0):.4f}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true")
    ap.add_argument("--record", default="")
    ap.add_argument("--hotfix", action="store_true")
    a = ap.parse_args()
    py = sys.executable
    ok = all([
        step("ruff", [py, "-m", "ruff", "check", "."]) if subprocess.run([py, "-m", "ruff", "--version"], capture_output=True).returncode == 0
        else (print("· 没装 ruff，跳过") or True),
        step("隐私扫描", [py, "scripts/privacy_scan.py"]),
        step("边界只减不增", [py, "scripts/boundaries.py"], show="反着叫"),          # 42.1 反着叫的调用、太复杂的函数、外人写的表
        step("问题回归集", [py, "-m", "pytest", "-q", f"{TESTS}/test_incidents.py"]),
        step("测试", [py, "-m", "pytest", "-q", TESTS]),
        public_step(py),
    ])
    ts, what = last_release()
    days = (time.time() - ts) / 86400 if ts else 99
    if days < RELEASE_DAYS and not a.hotfix:
        print(f"✗ 发版间隔：上次是 {days:.1f} 天前（{what}），平时一周一次；急修加 --hotfix")
        ok = False
    else:
        print(f"✓ 发版间隔：上次 {days:.1f} 天前{'（急修）' if a.hotfix else ''}")
    if a.llm:
        asyncio.run(critic_recall())
        home = Path(os.environ.get("AIGROUP_HOME") or ROOT / "home" / "wechat")
        if (home / "config.yaml").exists():                 # 42.0 注入演练：埋了暗号的材料（每个入口都有）让她真回一轮，被带跑超过 2 条不放行
            ok = step("注入演练（真模型）", [py, "scripts/inject_eval.py", "--home", str(home), "--max", "2"], show="被带跑") and ok
        else:
            print("· 注入演练：没找到她的家（home/wechat 或 AIGROUP_HOME），跳过")
    if ok and a.record:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True,
                               text=True).stdout.strip()
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if dirty:
            # 36.6 改动还没提交：现在的 HEAD 不是要上的那个（36.4 / 36.5 记成了上一版的提交号）。
            # 记一张“待上线”的条子，提交、重启后由 aigroup/core/releases.py 用真在跑的提交补这一行
            PENDING.write_text(f"{a.record}{' hotfix' if a.hotfix else ''}\n", encoding="utf-8")
            print(f"记下了（待提交）：{a.record}——提交并重启后，启动时补上真正的提交号")
        else:
            with LOG.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now():%Y-%m-%dT%H:%M} {a.record} {head}{' hotfix' if a.hotfix else ''}\n")
            print(f"记下了：{a.record} {head}")
    print("可以上线" if ok else "先别上线")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

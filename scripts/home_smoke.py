"""41.0 小屋巡检：把小屋每个只读接口都打一遍，看哪个报错、哪个慢。

    python scripts/home_smoke.py                    # 打本机 http://127.0.0.1:8768
    python scripts/home_smoke.py --base http://127.0.0.1:8768 --slow 3
    python scripts/home_smoke.py --browser          # 再用无头浏览器把每一页在电脑和手机两种宽度下开一遍（要装了 playwright）：
                                                    # 页面脚本有没有报错、有没有横向撑出屏幕、有没有把 undefined / NaN 显示出来

只发 GET，不改任何东西。有接口出错（5xx / 连不上）退出码是 1，方便放进上线后的检查里。
要带参数才有意义的接口（某个人、某份报告、某张图）不在这里打——那几个由测试管（tests/group/test_web_smoke.py）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 不带参数（或者只带群号）就能打的只读接口。新加了这样的接口要加到这里——测试会对着后端注册的路由查漏。
PLAIN = ["/", "/tokens.css", "/api/state", "/api/today", "/api/insight", "/api/weekview", "/api/agent", "/api/turns", "/api/yearly",
         "/api/deep", "/api/humane", "/api/messages", "/api/people", "/api/her", "/api/settings", "/api/logs", "/api/llm",
         "/api/llm/health", "/api/learned", "/api/glossary", "/api/gate", "/api/rules", "/api/checks", "/api/ledger", "/api/feed",
         "/api/life", "/api/eval", "/api/blind", "/api/spot", "/api/usage", "/api/rings"]
# 要带参数、或者每打一次会翻到下一条的：这里不打
NEEDS = ["/ui/{name}", "/avatar/{kind}", "/api/yearly/image", "/api/deep/report", "/api/deep/image", "/api/person", "/api/person/export",
         "/api/person/versions", "/api/sticker", "/api/audit/next", "/api/pairs/next", "/api/label/next", "/api/calib/next",
         "/api/label/batch"]


def hit(base: str, path: str, timeout: float = 20.0) -> dict:
    t = time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(base.rstrip("/") + path, headers={"Accept": "*/*"}), timeout=timeout) as r:
            body = r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        code, body = e.code, b""
    except Exception as e:  # noqa: BLE001
        return {"path": path, "code": 0, "s": round(time.time() - t, 2), "err": str(e)[:80]}
    out = {"path": path, "code": code, "s": round(time.time() - t, 2), "bytes": len(body)}
    if path.split("?")[0].startswith("/api/") and code == 200:
        try:
            json.loads(body)
        except ValueError:
            out["err"] = "返回的不是 JSON"
    return out


def first_group(base: str) -> int | None:
    """小屋管着的第一个群的群号（大多数接口要带 gid）。"""
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/state", timeout=20) as r:
            d = json.loads(r.read())
        gs = d.get("groups") or []
        g = gs[0] if gs else None
        return int(g.get("id") if isinstance(g, dict) else g) if g is not None else None
    except Exception:  # noqa: BLE001
        return None


def run(base: str, slow: float = 3.0, gid: int | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    gid = gid if gid is not None else first_group(base)
    rows = [hit(base, p + (f"?gid={gid}" if gid is not None and p.startswith("/api/") else "")) for p in PLAIN]
    bad = [r for r in rows if r["code"] == 0 or r["code"] >= 400 or r.get("err")]
    lag = [r for r in rows if r not in bad and r["s"] > slow]
    return rows, bad, lag


PAGES = ["home", "life", "chat", "ppl", "learn", "data", "knobs", "llm", "log"]      # 页面里 id="p-xxx" 的那几页（测试对着页面查漏）
SIZES = {"电脑": (1440, 900), "手机": (360, 800)}          # 43.1 手机按窄的量（常见的安卓机）：390 刚好放得下的，360 不一定
MEASURE = """() => {
  const on = document.querySelector('.page.on');
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const txt = on ? Array.from(on.querySelectorAll('*')).filter(e => e.children.length === 0 && vis(e)).map(e => e.textContent || '') : [];
  const junk = txt.filter(t => /(^|[^A-Za-z])(undefined|NaN)([^A-Za-z]|$)/.test(t)).slice(0, 3).map(t => t.trim().slice(0, 60));
  return {page: on ? on.id : '', over: document.documentElement.scrollWidth - window.innerWidth,
          cards: on ? Array.from(on.querySelectorAll('.card')).filter(vis).length : 0, junk};
}"""


async def browse(base: str, wait_ms: int = 1500) -> list[dict]:
    """每一页、两种宽度各开一遍。返回每次的：页、宽度、页面脚本报的错、横向撑出去多少像素、看得见的卡片数、漏出来的 undefined / NaN。"""
    from playwright.async_api import async_playwright
    out = []
    async with async_playwright() as pw:
        br = await pw.chromium.launch()
        try:
            for size, (w, h) in SIZES.items():
                ctx = await br.new_context(viewport={"width": w, "height": h})
                page = await ctx.new_page()
                errs: list[str] = []
                page.on("pageerror", lambda e, errs=errs: errs.append(str(e)[:160]))
                # 资源没加载到的那种控制台报错不带网址，改看响应本身：接口 4xx / 5xx、别的资源 5xx 才算；头像没传（404）是正常的
                page.on("console", lambda m, errs=errs: errs.append(m.text[:160])
                        if m.type == "error" and "Failed to load resource" not in m.text else None)
                page.on("response", lambda r, errs=errs: errs.append(f"{r.status} {r.url.split('//', 1)[-1].split('/', 1)[-1][:80]}")
                        if (r.status >= 500 or (r.status >= 400 and "/api/" in r.url and "/image" not in r.url)) else None)
                for p in PAGES:
                    del errs[:]
                    await page.goto(f"{base.rstrip('/')}/#{p}", wait_until="domcontentloaded")
                    await page.evaluate("(p) => { if (typeof go === 'function') go(p); }", p)
                    await page.wait_for_timeout(wait_ms)
                    m = await page.evaluate(MEASURE)
                    out.append({"p": p, "size": size, "errs": list(errs), **m})
                await ctx.close()
        finally:
            await br.close()
    return out


def browse_bad(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["errs"] or r["over"] > 2 or r["junk"] or r["page"] != "p-" + r["p"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8768")
    ap.add_argument("--slow", type=float, default=3.0, help="超过几秒算慢")
    ap.add_argument("--browser", action="store_true", help="再用无头浏览器把每一页开一遍")
    ap.add_argument("--gid", type=int, default=None, help="打哪个群（不写就用小屋里的第一个）")
    a = ap.parse_args()
    rows, bad, lag = run(a.base, a.slow, a.gid)
    for r in rows:
        mark = "出错" if r in bad else ("慢" if r in lag else "好")
        print(f"{mark:<3} {r['code'] or '连不上':<5} {r['s']:>5.2f}s  {r['path']}  {r.get('err', '')}")
    print(f"\n打了 {len(rows)} 个：出错 {len(bad)} 个，慢（>{a.slow:g} 秒）{len(lag)} 个")
    bbad = []
    if a.browser:
        try:
            import asyncio
            seen = asyncio.run(browse(a.base))
        except ImportError:
            print("没装 playwright，页面这一遍跳过（pip install playwright && python -m playwright install chromium-headless-shell）")
            seen = []
        except Exception as e:  # noqa: BLE001
            print(f"浏览器没开起来，页面这一遍没跑：{str(e)[:160]}")
            sys.exit(1)
        bbad = browse_bad(seen)
        for r in seen:
            why = ([f"脚本报错：{r['errs'][0]}"] if r["errs"] else []) + ([f"横向撑出去 {r['over']} 像素"] if r["over"] > 2 else []) \
                + ([f"漏出来：{r['junk'][0]}"] if r["junk"] else []) + (["没切到这一页"] if r["page"] != "p-" + r["p"] else [])
            print(f"{'出错' if r in bbad else '好':<3} {r['size']} {r['p']:<6} 卡片 {r['cards']:>3}  {'；'.join(why)}")
        if seen:
            print(f"页面开了 {len(seen)} 次：有问题 {len(bbad)} 次")
    sys.exit(1 if bad or bbad else 0)


if __name__ == "__main__":
    main()

"""40.0 社区帖子：认真查的时候去看大家真实在说什么，不只看媒体稿。

都是公开接口、不用登录：
- hn      Hacker News（hn.algolia.com 的搜索接口；帖子、分数、评论数，thread 看热评）
- github  GitHub（搜仓库 / issue；thread 看一个 issue 的正文和评论）
- v2ex    V2EX（sov2ex 的搜索接口）
- X 上的单条帖子：tweet(url) 走 X 给网页嵌入用的公开接口（只能看一条，不能搜）

国外的几个机房直连不通：取网页用 LinkReader._get，域名在 net.proxy_hosts 里的会先走代理（见 net/links.py）。
哪个打不开就照实说打不开，让研究员换 web_search 带 site 去搜，不编。

40.1 Reddit 拿掉了：它对没登录的请求直接拒绝（403），官方接口 2025-11 起不能自己注册拿到、要先申请等批准
（另有报道说 2026-10-31 起新申请也不收了）——接不上，留着只会让研究员每次白试一次，这里也不去绕它的拦截。
"""
from __future__ import annotations

import html as _html
import json
import logging
import math
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

from aigroup.core.safety import clean_external

log = logging.getLogger("aigroup.forums")

SOURCES = ("hn", "github", "v2ex")
NAMES = {"hn": "Hacker News", "github": "GitHub", "v2ex": "V2EX", "x": "X（推特）"}
TAG = re.compile(r"<[^>]+>")


def _clean(s: str, n: int = 300) -> str:
    s = _html.unescape(TAG.sub(" ", str(s or "")))
    return re.sub(r"\s+", " ", s).strip()[:n]


def _day(ts) -> str:
    try:
        if isinstance(ts, (int, float)) or str(ts).replace(".", "", 1).isdigit():
            return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d")
        return str(ts)[:10]
    except (ValueError, OSError, OverflowError):
        return ""


def _radix36(value: float) -> str:
    """和浏览器里 Number.prototype.toString(36) 一样的写法（V8 的 DoubleToRadixCString）：小数部分写到分得清这个浮点数为止。"""
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    integer = math.floor(value)
    fraction = value - integer
    delta = max(math.nextafter(0.0, 1.0), 0.5 * (math.nextafter(value, math.inf) - value))
    frac: list[int] = []
    if fraction >= delta:
        while True:
            fraction *= 36
            delta *= 36
            d = int(fraction)
            frac.append(d)
            fraction -= d
            if fraction > 0.5 or (fraction == 0.5 and (d & 1)):
                if fraction + delta > 1:              # 四舍五入要进位：往回找能加 1 的那一位
                    while True:
                        if not frac:
                            integer += 1
                            break
                        last = frac.pop()
                        if last + 1 < 36:
                            frac.append(last + 1)
                            break
                    break
            if fraction < delta:
                break
    ip, n = "", int(integer)
    while n:
        ip = digits[n % 36] + ip
        n //= 36
    return (ip or "0") + ("." + "".join(digits[d] for d in frac) if frac else "")


def tweet_token(tid: str) -> str:
    """X 嵌入接口要的校验串：(id / 1e15 × π) 写成 36 进制，去掉 0 和小数点（react-tweet 的算法）。"""
    return re.sub(r"0+|\.", "", _radix36((int(tid) / 1e15) * math.pi))


TWEET_RE = re.compile(r"https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/([A-Za-z0-9_]{1,20})/status/(\d{2,25})")


class Forums:
    def __init__(self, links):
        self.links = links                       # LinkReader：只访问公网、国外站点先走代理
        self._cache: dict[str, tuple[float, object]] = {}

    async def _json(self, url: str, headers: dict | None = None):
        hit = self._cache.get(url)
        if hit and time.time() - hit[0] < 900:
            return hit[1]
        _, buf, _ = await self.links._get(url, headers={"Accept": "application/json", **(headers or {})},
                                          max_bytes=1024 * 1024)
        d = json.loads(buf.decode("utf-8", "ignore"))
        self._cache[url] = (time.time(), d)
        if len(self._cache) > 60:
            self._cache.pop(next(iter(self._cache)))
        return d

    # ---------------- 搜 ----------------
    async def search(self, source: str, query: str, days: int = 0, n: int = 8) -> list[dict]:
        """返回 [{title, url, site, date, score, comments, text, thread}]；thread 是给 thread() 用的编号。"""
        source, q = str(source or "").lower().strip(), str(query or "").strip()
        if source not in SOURCES or not q:
            return []
        return await getattr(self, "_s_" + source)(q, max(0, int(days or 0)), max(1, min(10, int(n or 8))))

    async def _s_hn(self, q: str, days: int, n: int) -> list[dict]:
        url = f"https://hn.algolia.com/api/v1/search?query={quote(q)}&tags=story&hitsPerPage={n}"
        if days:
            url += f"&numericFilters=created_at_i>{int(time.time() - days * 86400)}"
        d = await self._json(url)
        return [{"title": _clean(h.get("title"), 120), "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}",
                 "site": "Hacker News", "date": _day(h.get("created_at_i") or h.get("created_at")),
                 "score": int(h.get("points") or 0), "comments": int(h.get("num_comments") or 0),
                 "text": _clean(h.get("story_text"), 240), "thread": f"hn:{h.get('objectID')}"}
                for h in (d.get("hits") or []) if h.get("title")]

    async def _s_github(self, q: str, days: int, n: int) -> list[dict]:
        h = {"Accept": "application/vnd.github+json"}
        since = f"+created:>{_day(time.time() - days * 86400)}" if days else ""
        repos = await self._json(f"https://api.github.com/search/repositories?q={quote(q)}&sort=stars&order=desc&per_page={max(3, n // 2)}", h)
        out = [{"title": f"{r.get('full_name')}（仓库）", "url": r.get("html_url") or "", "site": "GitHub",
                "date": _day(r.get("pushed_at")), "score": int(r.get("stargazers_count") or 0), "comments": int(r.get("open_issues_count") or 0),
                "text": _clean(r.get("description"), 200), "thread": ""} for r in (repos.get("items") or [])]
        try:
            iss = await self._json(f"https://api.github.com/search/issues?q={quote(q)}{since}&sort=comments&order=desc&per_page={max(3, n // 2)}", h)
        except Exception as e:  # noqa: BLE001
            log.info("GitHub issue 没搜到：%s", e)
            iss = {}
        for i in (iss.get("items") or []):
            m = re.search(r"github\.com/([^/]+/[^/]+)/(?:issues|pull)/(\d+)", str(i.get("html_url") or ""))
            out.append({"title": _clean(i.get("title"), 120) + ("（已关闭）" if i.get("state") == "closed" else ""),
                        "url": i.get("html_url") or "", "site": f"GitHub {m.group(1) if m else ''}".strip(),
                        "date": _day(i.get("created_at")), "score": int((i.get("reactions") or {}).get("total_count") or 0),
                        "comments": int(i.get("comments") or 0), "text": _clean(i.get("body"), 240),
                        "thread": f"github:{m.group(1)}#{m.group(2)}" if m else ""})
        return out[:n]

    async def _s_v2ex(self, q: str, days: int, n: int) -> list[dict]:
        url = f"https://www.sov2ex.com/api/search?q={quote(q)}&size={n}&sort=sumup"
        if days:
            url += f"&gte={int(time.time() - days * 86400)}"
        d = await self._json(url)
        out = []
        for h in (d.get("hits") or []):
            s = h.get("_source") or {}
            if s.get("title"):
                out.append({"title": _clean(s.get("title"), 120), "url": f"https://www.v2ex.com/t/{s.get('id')}", "site": "V2EX",
                            "date": _day(s.get("created")), "score": 0, "comments": int(s.get("replies") or 0),
                            "text": _clean(s.get("content"), 240), "thread": ""})
        return out

    # ---------------- 看一个帖子的热评 ----------------
    async def thread(self, ref: str, k: int = 12) -> dict:
        """ref 是 search 结果里的 thread（hn:123 / github:owner/repo#12），或者帖子的网址。"""
        ref = str(ref or "").strip()
        m = re.search(r"news\.ycombinator\.com/item\?id=(\d+)", ref)
        if m:
            ref = f"hn:{m.group(1)}"
        m = re.search(r"github\.com/([^/]+/[^/]+)/(?:issues|pull)/(\d+)", ref)
        if m:
            ref = f"github:{m.group(1)}#{m.group(2)}"
        kind, _, key = ref.partition(":")
        if kind == "hn" and key.isdigit():
            return await self._t_hn(key, k)
        if kind == "github" and "#" in key:
            return await self._t_github(key, k)
        return {}

    async def _t_hn(self, key: str, k: int) -> dict:
        d = await self._json(f"https://hn.algolia.com/api/v1/items/{key}")
        kids = [c for c in (d.get("children") or []) if c.get("text")]
        return {"title": _clean(d.get("title"), 120), "url": f"https://news.ycombinator.com/item?id={key}", "site": "Hacker News",
                "date": _day(d.get("created_at_i") or d.get("created_at")), "score": int(d.get("points") or 0),
                "text": _clean(d.get("text"), 600),
                "comments": [{"by": str(c.get("author") or ""), "score": 0, "text": _clean(c.get("text"), 420),
                              "replies": len(c.get("children") or [])} for c in kids[:k]]}

    async def _t_github(self, key: str, k: int) -> dict:
        repo, _, num = key.partition("#")
        h = {"Accept": "application/vnd.github+json"}
        i = await self._json(f"https://api.github.com/repos/{repo}/issues/{num}", h)
        cs = await self._json(f"https://api.github.com/repos/{repo}/issues/{num}/comments?per_page={k}", h) if int(i.get("comments") or 0) else []
        return {"title": _clean(i.get("title"), 120), "url": i.get("html_url") or "", "site": f"GitHub {repo}",
                "date": _day(i.get("created_at")), "score": int((i.get("reactions") or {}).get("total_count") or 0),
                "text": _clean(i.get("body"), 800),
                "comments": [{"by": str((c.get("user") or {}).get("login") or ""), "score": int((c.get("reactions") or {}).get("total_count") or 0),
                              "text": _clean(c.get("body"), 420), "replies": 0} for c in (cs if isinstance(cs, list) else [])[:k]]}

    # ---------------- X 上的一条帖子 ----------------
    async def tweet(self, url: str) -> dict:
        m = TWEET_RE.search(str(url or ""))
        if not m:
            return {}
        tid = m.group(2)
        d = await self._json(f"https://cdn.syndication.twimg.com/tweet-result?id={tid}&token={tweet_token(tid)}&lang=zh")
        if not isinstance(d, dict) or not d.get("text"):
            return {}
        u = d.get("user") or {}
        q = d.get("quoted_tweet") or {}
        return {"title": f"{u.get('name') or m.group(1)}（@{u.get('screen_name') or m.group(1)}）的帖子", "url": url, "site": "X（推特）",
                "date": _day(d.get("created_at")), "score": int(d.get("favorite_count") or 0),
                "text": _clean(d.get("text"), 1200) + (f"\n（引用 @{(q.get('user') or {}).get('screen_name', '')}：{_clean(q.get('text'), 400)}）" if q.get("text") else ""),
                "comments": [], "replies": int(d.get("conversation_count") or 0)}


def format_posts(posts: list[dict], source: str) -> str:
    """搜到的帖子 → 给研究员看的 <资料>（和 web_search 的格式一样，多了分数和评论数）。"""
    if not posts:
        return f"（{NAMES.get(source, source)} 上没搜到；换个说法，或者用 web_search 带 site 去搜）"
    out = []
    for i, p in enumerate(posts, 1):
        meta = "，".join(x for x in (f"{p['score']} 分" if p.get("score") else "", f"{p['comments']} 条评论" if p.get("comments") else "") if x)
        out.append(f'<资料 id="{i}" 网站="{p.get("site", "")}" 日期="{p.get("date", "")}"'
                   + (f' 热度="{meta}"' if meta else "") + (f' thread="{p["thread"]}"' if p.get("thread") else "") + ">\n"
                   f"{clean_external(p.get('title', ''), 200)}\n{clean_external(p.get('text', ''))}\n{p.get('url', '')}\n</资料>")
    return "\n".join(out) + "\n（想看某个帖子下面大家怎么说：forum 的 thread 填上面的 thread 编号）"


def format_thread(t: dict) -> str:
    if not t or not (t.get("title") or t.get("text")):
        return "（这个帖子没打开；换一个，或者用 read_url 试试它的网址）"
    host = urlparse(str(t.get("url") or "")).hostname or ""
    head = (f'<资料 网站="{t.get("site") or host}" 日期="{t.get("date", "")}"'
            + (f' 热度="{t["score"]} 分"' if t.get("score") else "")
            + f">\n{clean_external(t.get('title', ''), 200)}\n{clean_external(t.get('text', ''))}\n{t.get('url', '')}")
    cs = t.get("comments") or []
    body = "\n".join(f"- {clean_external(c.get('by') or '有人', 30)}" + (f"（{c['score']} 赞）" if c.get("score") else "")
                     + f"：{clean_external(c.get('text', ''))}" for c in cs)
    return head + ("\n\n热评（按热度）：\n" + body if body else "\n（没有评论，或者评论没读到）") + "\n</资料>"

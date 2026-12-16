"""40.0 社区帖子：认真查的时候去看大家真实在说什么，不只看媒体稿。

都是公开接口、不用登录：
- hn      Hacker News（hn.algolia.com 的搜索接口；帖子、分数、评论数，thread 看热评）
- reddit  Reddit（帖子、分数、评论数，thread 看热评）。Reddit 对机房 / 代理出口的未登录请求多半直接拒绝（403）：
          正规的办法是在 reddit.com/prefs/apps 注册一个应用，把 client id / secret 写进 config.yaml 的 net.reddit_id / net.reddit_secret，
          这里就改走它的官方接口（oauth.reddit.com，只读、应用身份）。没填就试公开的 search.json，被拒绝就照实说。不去绕它的拦截。
- github  GitHub（搜仓库 / issue；thread 看一个 issue 的正文和评论）
- v2ex    V2EX（sov2ex 的搜索接口）
- X 上的单条帖子：tweet(url) 走 X 给网页嵌入用的公开接口（只能看一条，不能搜）

国外的几个机房直连不通：取网页用 LinkReader._get，域名在 net.proxy_hosts 里的会先走代理（见 net/links.py）。
哪个打不开就照实说打不开，让研究员换 web_search 带 site 去搜，不编。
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

log = logging.getLogger("aigroup.forums")

SOURCES = ("hn", "reddit", "github", "v2ex")
NAMES = {"hn": "Hacker News", "reddit": "Reddit", "github": "GitHub", "v2ex": "V2EX", "x": "X（推特）"}
TAG = re.compile(r"<[^>]+>")
REDDIT_UA = "linux:aigroup-research:40.0 (read-only search for a private chat assistant)"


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
    def __init__(self, links, reddit: tuple[str, str] | None = None):
        self.links = links                       # LinkReader：只访问公网、国外站点先走代理
        self._cache: dict[str, tuple[float, object]] = {}
        self.reddit_id, self.reddit_secret = (str(x or "").strip() for x in (reddit or ("", "")))
        self._reddit_tok: tuple[float, str] = (0.0, "")

    async def _reddit_token(self) -> str:
        """Reddit 官方接口的应用令牌（client_credentials，只读）；没配 id / secret 返回空串。"""
        if not (self.reddit_id and self.reddit_secret):
            return ""
        if self._reddit_tok[1] and time.time() < self._reddit_tok[0]:
            return self._reddit_tok[1]
        import httpx
        px = getattr(self.links, "proxy", None) or None
        async with httpx.AsyncClient(proxy=px, timeout=12, headers={"User-Agent": REDDIT_UA}) as c:
            r = await c.post("https://www.reddit.com/api/v1/access_token", auth=(self.reddit_id, self.reddit_secret),
                             data={"grant_type": "client_credentials"})
            r.raise_for_status()
            d = r.json()
        tok = str(d.get("access_token") or "")
        self._reddit_tok = (time.time() + max(60, int(d.get("expires_in") or 3600) - 120), tok)
        return tok

    async def _reddit_json(self, path: str):
        """path 形如 /search?q=…：配了应用就走官方接口，没配就试公开的 .json。"""
        tok = await self._reddit_token()
        if tok:
            return await self._json("https://oauth.reddit.com" + path, {"Authorization": f"bearer {tok}", "User-Agent": REDDIT_UA})
        base, _, qs = path.partition("?")
        try:
            return await self._json(f"https://www.reddit.com{base}.json?{qs}")
        except Exception as e:  # noqa: BLE001
            if "403" in str(e) or "429" in str(e):
                raise RuntimeError("Reddit 拒绝了没登录的请求（要在 config.yaml 的 net 里填 reddit_id / reddit_secret 走它的官方接口）") from e
            raise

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

    async def _s_reddit(self, q: str, days: int, n: int) -> list[dict]:
        t = "week" if 0 < days <= 7 else "month" if 0 < days <= 31 else "year" if 0 < days <= 366 else "all"
        d = await self._reddit_json(f"/search?q={quote(q)}&sort=relevance&t={t}&limit={n}&raw_json=1")
        out = []
        for c in ((d.get("data") or {}).get("children") or []):
            x = c.get("data") or {}
            if not x.get("title"):
                continue
            out.append({"title": _clean(x.get("title"), 120), "url": "https://www.reddit.com" + str(x.get("permalink") or ""),
                        "site": f"Reddit r/{x.get('subreddit') or ''}", "date": _day(x.get("created_utc")),
                        "score": int(x.get("score") or 0), "comments": int(x.get("num_comments") or 0),
                        "text": _clean(x.get("selftext"), 240), "thread": f"reddit:{x.get('id')}"})
        return out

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
        """ref 是 search 结果里的 thread（hn:123 / reddit:abc / github:owner/repo#12），或者帖子的网址。"""
        ref = str(ref or "").strip()
        m = re.search(r"news\.ycombinator\.com/item\?id=(\d+)", ref)
        if m:
            ref = f"hn:{m.group(1)}"
        m = re.search(r"reddit\.com/(?:r/[^/]+/)?comments/([a-z0-9]+)", ref)
        if m:
            ref = f"reddit:{m.group(1)}"
        m = re.search(r"github\.com/([^/]+/[^/]+)/(?:issues|pull)/(\d+)", ref)
        if m:
            ref = f"github:{m.group(1)}#{m.group(2)}"
        kind, _, key = ref.partition(":")
        if kind == "hn" and key.isdigit():
            return await self._t_hn(key, k)
        if kind == "reddit" and re.fullmatch(r"[a-z0-9]+", key):
            return await self._t_reddit(key, k)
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

    async def _t_reddit(self, key: str, k: int) -> dict:
        d = await self._reddit_json(f"/comments/{key}?limit={k + 6}&sort=top&raw_json=1")
        post = (((d[0].get("data") or {}).get("children") or [{}])[0].get("data") or {}) if isinstance(d, list) and d else {}
        kids = [c.get("data") or {} for c in (((d[1].get("data") or {}).get("children")) or [])] if isinstance(d, list) and len(d) > 1 else []
        return {"title": _clean(post.get("title"), 120), "url": "https://www.reddit.com" + str(post.get("permalink") or ""),
                "site": f"Reddit r/{post.get('subreddit') or ''}", "date": _day(post.get("created_utc")),
                "score": int(post.get("score") or 0), "text": _clean(post.get("selftext"), 600),
                "comments": [{"by": str(c.get("author") or ""), "score": int(c.get("score") or 0), "text": _clean(c.get("body"), 420),
                              "replies": 0} for c in kids if c.get("body")][:k]}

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
                   f"{p.get('title', '')}\n{p.get('text', '')}\n{p.get('url', '')}\n</资料>")
    return "\n".join(out) + "\n（想看某个帖子下面大家怎么说：forum 的 thread 填上面的 thread 编号）"


def format_thread(t: dict) -> str:
    if not t or not (t.get("title") or t.get("text")):
        return "（这个帖子没打开；换一个，或者用 read_url 试试它的网址）"
    host = urlparse(str(t.get("url") or "")).hostname or ""
    head = (f'<资料 网站="{t.get("site") or host}" 日期="{t.get("date", "")}"'
            + (f' 热度="{t["score"]} 分"' if t.get("score") else "") + f">\n{t.get('title', '')}\n{t.get('text', '')}\n{t.get('url', '')}")
    cs = t.get("comments") or []
    body = "\n".join(f"- {c.get('by') or '有人'}" + (f"（{c['score']} 赞）" if c.get("score") else "") + f"：{c.get('text', '')}" for c in cs)
    return head + ("\n\n热评（按热度）：\n" + body if body else "\n（没有评论，或者评论没读到）") + "\n</资料>"

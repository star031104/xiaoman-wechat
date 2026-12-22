"""她从网上看来、记住的东西（4.0）：群友发的链接点开看、被问到不知道的事先搜一搜，然后把要点记下来。

- 读链接：群友发的网址 / B 站等分享卡片 → 标题、简介、正文开头写进那条消息（她能接着聊，不用假装看过）
- 搜一搜：被叫到、有人在问“××是什么 / 谁 / 讲了什么 / 怎么样 / 最新”这类她可能不知道的事，先让后台模型判断
  “要不要查、查什么”，要查就搜（net/search.py），把搜到的几条摘要给她看
- 记下来：每次搜完让后台模型把要点写成一条“知道的事”（话题、关键词、一两句话），存在 qq_knowledge 表里；
  以后聊到关键词就想起来（像群梗词条一样按关键词命中），常被用到的会变成她的兴趣和谈资——人物就这样一点点长出来
- 每周一回想一遍（weekly_reflect）：这一周学到的、群里聊的、她自己说过的 → 写几句“这一周的我”（兴趣、口味、心态的小变化），
  放进提示词，人物就跟着经历慢慢变，又不会忘了自己是谁
- 小屋“学到的”页能看到、能删
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from aigroup.core.safety import clean_external
from aigroup.memory.lore import key_hit

log = logging.getLogger("aigroup.net")

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_knowledge (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    topic TEXT NOT NULL,
    keys TEXT NOT NULL DEFAULT '[]',
    summary TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'search',
    query TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,
    hits INTEGER NOT NULL DEFAULT 0,
    last_used REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS qq_knowledge_g ON qq_knowledge(group_id, ts);
"""

# 看起来是在问一件“可以查到”的事（先用它粗筛，真要不要查再让后台模型判断）
ASK_RE = re.compile(r"(是什么|是啥|啥是|什么是|是谁|谁是|什么意思|啥意思|讲了什么|讲的什么|讲什么|讲啥|说的是什么|"
                    r"好看吗|好玩吗|值得|怎么样|咋样|多少钱|几号|哪天|什么时候|啥时候|上线|发售|更新了|最新|新闻|比分|"
                    r"赛程|结果|攻略|配置|推荐|介绍一下|科普|总结一下|查一下|查查|搜一下|搜搜|百度一下|知道.{1,12}吗|听说过)")

DECIDE_PROMPT = """你帮一个在群里聊天的人判断：下面这几句里，有没有她需要先上网查一下才能接得住的事
（作品、游戏、比赛、新闻、人物、地点、概念、书讲了什么、某样东西多少钱 / 什么时候出……）。
闲聊、问她自己的事、问群里某个人的事、表情和玩笑都不用查。
只输出 JSON：{"need": true 或 false, "query": "要搜的关键词（6~20 个字，像在搜索框里打的）"}

群聊：
"""

LEARN_PROMPT = """把下面搜到的内容整理成一条“她记住的知识”，以后聊到时能用。只写确定的事实，别编，别写网址。
只输出 JSON：{"topic": "话题（2~12 个字）", "keys": ["聊到时会出现的关键词", "…（2~5 个，越具体越好）"],
"summary": "一两句话说清楚（不超过 90 个字）"}

搜的是：%s
搜到的：
%s"""


MOOD_LINE = re.compile(r"心情|情绪|开心|难过|低落|郁闷|烦躁|心态|比翻书还快|变得太快")
REFLECT_PROMPT = """你是%s。下面是你这一周在群里的经历。用第一人称写 3~5 句“这一周的我”：
最近迷上 / 了解了什么、口味和看法有什么小变化、和群里谁走得更近了、接下来想做什么。
要和你的人设一致（只是一点点自然的变化，不要变成另一个人），只写这一周真的发生过的，不编。每句一行，开头用“- ”。
（24.0）不写心情和情绪（“心情挺亮的”这种），也不评判自己（“立场变得比翻书还快”这种）：心情是一时的，写进来会一直跟着你。

你本来是什么样的人：
%s

上一周你写的（可能没有）：
%s

这一周记住的东西：
%s

群里这一周的事：
%s

你这一周在群里说过的话（节选）：
%s"""


class Knowledge:
    def __init__(self, db):
        self.db = db
        db.conn.executescript(SCHEMA)
        db.conn.commit()

    def add(self, gid: int, topic: str, keys: list[str], summary: str, source: str = "search", query: str = "") -> int:
        topic, summary = (topic or "").strip()[:20], (summary or "").strip()[:160]
        keys = [k.strip()[:16] for k in keys or [] if isinstance(k, str) and 2 <= len(k.strip()) <= 16][:6]
        if not topic or not summary:
            return 0
        if topic not in keys:
            keys.insert(0, topic)
        row = self.db.conn.execute("SELECT id FROM qq_knowledge WHERE group_id=? AND topic=?", (gid, topic)).fetchone()
        now = time.time()
        if row:                                        # 同一个话题：用新的覆盖（新闻、版本这类会变）
            self.db.conn.execute("UPDATE qq_knowledge SET keys=?, summary=?, source=?, query=?, ts=? WHERE id=?",
                                 (json.dumps(keys, ensure_ascii=False), summary, source, query, now, row["id"]))
            kid = row["id"]
        else:
            kid = self.db.conn.execute(
                "INSERT INTO qq_knowledge(group_id, topic, keys, summary, source, query, ts) VALUES (?,?,?,?,?,?,?)",
                (gid, topic, json.dumps(keys, ensure_ascii=False), summary, source, query, now)).lastrowid
        self.db.conn.commit()
        return int(kid)

    def entries(self, gid: int, limit: int = 200) -> list[dict]:
        rows = self.db.conn.execute("SELECT * FROM qq_knowledge WHERE group_id=? ORDER BY ts DESC LIMIT ?",
                                    (gid, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["keys"] = json.loads(d["keys"] or "[]")
            except ValueError:
                d["keys"] = []
            out.append(d)
        return out

    def update(self, kid: int, summary: str | None = None, topic: str | None = None, keys: list | None = None,
               source: str | None = None):
        """改一条（小屋里改、被群友纠正了改）。"""
        sets, args = [], []
        if summary is not None:
            sets.append("summary=?")
            args.append(str(summary).strip()[:160])
        if topic is not None and str(topic).strip():
            sets.append("topic=?")
            args.append(str(topic).strip()[:20])
        if keys is not None:
            ks = [k.strip()[:16] for k in keys if isinstance(k, str) and 2 <= len(k.strip()) <= 16][:6]
            sets.append("keys=?")
            args.append(json.dumps(ks, ensure_ascii=False))
        if source:
            sets.append("source=?")
            args.append(source)
        if not sets:
            return
        sets.append("ts=?")
        args.append(time.time())
        self.db.conn.execute(f"UPDATE qq_knowledge SET {', '.join(sets)} WHERE id=?", (*args, int(kid)))
        self.db.conn.commit()

    def delete(self, kid: int):
        self.db.conn.execute("DELETE FROM qq_knowledge WHERE id=?", (int(kid),))
        self.db.conn.commit()

    def recall(self, gid: int, text: str, k: int = 3) -> list[dict]:
        """最近聊天里提到了哪些她知道的事（关键词命中），最多 k 条；命中算一次“用到”。"""
        if not text:
            return []
        hits = [e for e in self.entries(gid) if any(key_hit(x, text) for x in e["keys"])]
        hits.sort(key=lambda e: (-sum(1 for x in e["keys"] if key_hit(x, text)), -e["ts"]))
        now = time.time()
        for e in hits[:k]:
            if now - float(e["last_used"] or 0) > 600:
                self.db.conn.execute("UPDATE qq_knowledge SET hits=hits+1, last_used=? WHERE id=?", (now, e["id"]))
        self.db.conn.commit()
        return hits[:k]

    def prompt_block(self, gid: int, text: str) -> str:
        es = self.recall(gid, text)
        if not es:
            return ""
        return "# 你知道的（之前看过、了解过的；聊到了就自然地用，别背出来）\n" + "\n".join(
            f"- {e['topic']}：{e['summary']}" for e in es)

    def interests_block(self, gid: int, n: int = 6) -> str:
        """她最近常想起来的东西：变成她的谈资和兴趣（人物慢慢长出来的那一部分）。"""
        rows = self.db.conn.execute(
            "SELECT topic, summary FROM qq_knowledge WHERE group_id=? ORDER BY (hits * 2 + (ts > ?)) DESC, ts DESC LIMIT ?",
            (gid, time.time() - 7 * 86400, n)).fetchall()
        if not rows:
            return ""
        return ("# 你最近在了解、感兴趣的东西（你的谈资，可以偶尔主动聊起，也会影响你的口味）\n"
                + "、".join(r["topic"] for r in rows))


WATCH_MAX = 600.0           # 39.1 看一个视频最多花这么多秒（每一步自己都有时限，这是最后一道）
ZOOM_STEP = 7               # 42.0 放大看一次看 6 秒；不够、要往前 / 往后挪的时候挪这么多秒
LATER_RX = re.compile(r"后面|后来|后半|最后|结尾|结局|有没有(?:说|讲|提)|提到|讲没讲|说没说|全片|整个视频|通篇")


def ask_key(q: str) -> str:
    """一句问话的“指纹”：去掉方括号里的注解、@、标点和空白，留最后 40 个字——同一句话在同一段问两次不重看。"""
    return re.sub(r"\[[^\]]*\]|@\S+|[^\u4e00-\u9fffA-Za-z0-9]", "", q or "")[-40:]


ZOOM_RX = re.compile(r"画面|镜头|看到|那里|那段|那个|这个|是谁|谁啊|是啥|是什么|什么东西|图|字|写的|写着|穿的|穿着|拿着|手里|背景|"
                     r"长什么样|长啥样|什么颜色|哪个|截图|屏幕")


def why_not_watched(e) -> str:
    """39.1 视频没看成的原因，写成给她看的一句短话（写进那条消息里，她就不会以为自己看过）。"""
    s = str(e or "")
    if re.search(r"412|风控|-352|-412|-403", s):
        return "B 站这会儿拦着不让看"
    if re.search(r"time(d)? ?out|超时|connect|connection|network|name or service|temporary failure", s, re.I):
        return "网络没连上"
    if re.search(r"拿不到视频信息|-404|啥都木有|稿件不可见", s):
        return "视频可能删了或者不公开"
    return "没点开"


VIDEO_SEEN_NOTE = ("（他发给你看的视频你刚点开看完，看到的内容在下面“群里最近分享的视频”里：像朋友那样说说感想，"
                   "可以提到具体哪一段、哪个梗，一两句；没看到的别编。）")
VIDEO_FAIL_NOTE = "（他发给你看的视频你没看成，那条消息后面写着原因：照实说没点开，可以就着标题聊一句，或者让他说说讲了啥。）"


def clean_query(text: str, names: list[str]) -> str:
    t = re.sub(r"\[[^\]]*\]", " ", text or "")
    t = re.sub(r"@\S+", " ", t)
    for n in sorted(names or [], key=len, reverse=True):
        if n:
            t = t.replace(n, " ")
    t = re.sub(r"(你知道|你听说过|有人知道|谁知道|请问|问一下|话说|那个|就是|吗|呢|啊|呀|吧|哈+|？|\?|！|!|，|,|。)", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:30]


class NetMixin:
    """挂在 GroupChat 上：读链接、搜一搜、记下来。用到 self.links / self.web / self.knowledge（在 __init__ 里建）。"""

    async def read_links(self, text: str, links: list[str] | None = None) -> str:
        if not self.g.get("read_links", True) or getattr(self, "links", None) is None:
            return ""
        try:
            return await self.links.enrich(text, links)
        except Exception as e:  # noqa: BLE001
            log.info("读链接出错：%s", e)
            return ""

    async def web_block(self, gid: int, texts: list[str], mentioned: bool) -> str:
        """这一批消息里有她得先查一下的事：搜一搜，返回给她看的一段（不用查就是空）。"""
        if not self.g.get("web_search", True) or getattr(self, "web", None) is None or not self.web.enabled:
            return ""
        recent = [t for t in texts if t][-4:]
        joined = "\n".join(recent)
        if not ASK_RE.search(joined):
            return ""
        if not self._allow("search", int(self.g.get("search_per_hour", 12))):
            log.info("群 %s：这小时搜得够多了，先不搜", gid)
            return ""
        query = ""
        try:
            raw = await self.brain.llm.chat([{"role": "user", "content": DECIDE_PROMPT + joined[-600:]}],
                                            role="helper", json_mode=True, max_tokens=80, temperature=0.2)
            from aigroup.chat.plan import lenient_json
            d = lenient_json(raw) or {}
            if not d.get("need"):
                return ""
            query = str(d.get("query") or "").strip()[:40]
        except Exception as e:  # noqa: BLE001
            log.info("判断要不要搜失败：%s", e)
        if not query:
            query = clean_query(recent[-1], list(self.aliases))
        if len(query) < 2:
            return ""
        res = await self.web.search(query)
        if not res:
            return ""
        if self.g.get("remember_web", True):
            self._spawn(self.learn(gid, query, res))
        return self.web.block(query, res)

    async def learn(self, gid: int, query: str, results: list[dict]):
        """把搜到的整理成一条“知道的事”存起来。"""
        if getattr(self, "knowledge", None) is None:
            return
        body = "\n".join(f"- {r['title']}：{r['snippet']}" for r in results[:5])
        try:
            raw = await self.brain.llm.chat([{"role": "user", "content": LEARN_PROMPT % (query, body)}],
                                            role="helper", json_mode=True, max_tokens=200, temperature=0.2,
                                            background=True)
            from aigroup.chat.plan import lenient_json
            d = lenient_json(raw) or {}
            kid = self.knowledge.add(gid, str(d.get("topic") or query), list(d.get("keys") or []),
                                     str(d.get("summary") or ""), "search", query)
            if kid:
                log.info("群 %s：记住了「%s」", gid, d.get("topic") or query)
        except Exception as e:  # noqa: BLE001
            log.info("整理搜到的东西失败：%s", e)

    def note_watching(self, gid: int, info: dict, task, mid, who: str = "", to_her: bool = True) -> None:
        """39.1 记下正在点开看的视频是哪条消息带来的：有人叫她看这个视频时，回话那边等看完再回（wait_videos）。
        to_her：那条消息是不是冲她发的（@她 / 回她 / 叫她）。不是冲她发的不用等——别人顺手分享的视频不能耽误她回别人的话。"""
        bv = str((info or {}).get("bv") or "")
        if not bv or mid is None:
            return
        book = self.__dict__.setdefault("_watching", {}).setdefault(gid, {})
        for k in [k for k, w in book.items() if w["task"].done() and time.time() - w["at"] > 600]:
            book.pop(k, None)                              # 早就看完、也没人等的：清掉
        book[bv] = {"task": task, "mid": mid, "title": str(info.get("title") or ""), "who": who, "at": time.time(),
                    "to_her": bool(to_her)}

    def _silent_now(self, gid: int) -> bool:
        """现在是不是不该出声：小屋里让这个群先别说话，或者在免打扰时段（半夜被叫到是早上再回）。"""
        from aigroup.core.schedule import in_quiet
        return bool((hasattr(self, "muted") and self.muted(gid)) or in_quiet(self.brain.now(), self.cfg.get("quiet_hours")))

    async def wait_videos(self, gid: int) -> bool:
        """39.1 被叫到、这一批消息里有正在点开看的视频：先看完再回，最多等 video_wait_seconds 秒；等了 agent_filler_after 秒
        还没看完，先用她的口气回一句（“我点开看看”，和要查资料时先回一句是同一套：10 分钟一次、3 分钟里已经说了 2 条就不发）。
        以前是马上回——视频还没看完，只能空说“这就去看”，或者研究员自己去开短链、开不了就说“打不开”——看完再补一句，一来一回三四条。
        看完了（或者没看成）返回 True，并在这次回话的提示里加一句“刚看完 / 没看成”；
        没有要等的、等到点还没看完返回 False（照常回，看完以后 watch_video 再补一句）。"""
        st, g = self._st(gid), self.gk(gid)
        secs = float(g.get("video_wait_seconds", 75) or 0)
        book = self.__dict__.get("_watching", {}).get(gid) or {}
        if not st.batch_mentioned or secs <= 0 or not book or self._silent_now(gid):
            return False                                   # 静音 / 半夜：这一批本来就不回，不用等，更不能先回一句
        mids = {t[0] for t in st.batch_texts}
        mine = {bv: w for bv, w in book.items() if w["mid"] in mids and w["to_her"]}
        if not mine:
            return False
        tasks = [w["task"] for w in mine.values()]
        if any(not t.done() for t in tasks):
            w0 = next(iter(mine.values()))
            log.info("群 %s：%s 叫她看视频《%s》，先看完再回（最多等 %d 秒）", gid, w0["who"] or "有人", w0["title"][:20], secs)
            first = float(g.get("agent_filler_after", 8) or 0)
            if (g.get("agent_filler", True) and hasattr(self, "_agent_filler") and 0 < first < secs
                    and not (hasattr(self, "hushed") and self.hushed(gid))):
                _, pending = await asyncio.wait(tasks, timeout=first)
                if pending:
                    await self._agent_filler(gid, f"点开看{w0['who'] or '他'}发的视频《{w0['title'][:24]}》")
                    secs -= first
            _, pending = await asyncio.wait(tasks, timeout=max(0.05, secs))
            if pending:
                log.info("群 %s：等到点了视频还没看完，先回", gid)
                return False
        ok = any(not t.cancelled() and t.exception() is None and t.result() for t in tasks)
        st.talk_note = (getattr(st, "talk_note", "") or "") + (VIDEO_SEEN_NOTE if ok else VIDEO_FAIL_NOTE)
        for bv in mine:
            book.pop(bv, None)
        return True

    def _video_mark(self, gid: int, mid, title: str = "", gist: str = "", why: str = "") -> bool:
        """39.1 把那条消息后面的“你正在点开看”换成结果：看完了写讲的是什么；没看成写原因，并说清楚没看过视频本身。
        以前没看成什么都不改，那条消息就一直挂着“正在点开看”。mid：那条消息的编号（qq_msg_id）。"""
        from aigroup.net.links import VIDEO_PENDING
        if mid is None:
            return False
        row = self.db.conn.execute("SELECT id, content FROM qq_group_messages WHERE group_id=? AND qq_msg_id=? "
                                   "ORDER BY id DESC LIMIT 1", (gid, mid)).fetchone()
        old = str(row["content"] or "") if row else ""
        if VIDEO_PENDING not in old:
            return False
        say = re.sub(r"[\[\]\s]+", " ", str(gist or "")).strip(" 。")[:60]
        new = (f"你点开看过了，讲的是：{say}" if say else
               f"你点开没看成（{str(why or '没点开')[:24]}），只看到了标题和简介，没看过视频本身")
        k = old.find(f"《{title[:16]}") if title else -1          # 一条消息里有两个视频：换这个视频后面的那一处
        k = old.find(VIDEO_PENDING, max(0, k))
        if k < 0:
            k = old.find(VIDEO_PENDING)
        text = old[:k] + new + old[k + len(VIDEO_PENDING):]
        if len(text) > 500:                                      # 一条消息最多存 500 字：先把简介去掉，免得结尾被截掉
            text = re.sub(r"，简介：[^\]]*?(?=，你点开)", "", text)
        self.db.conn.execute("UPDATE qq_group_messages SET content=? WHERE id=?", (text[:500], row["id"]))
        self.db.conn.commit()
        return True

    def video_sweep(self, gid: int, now: float | None = None) -> int:
        """39.1 程序重启时正看到一半的视频：那条消息会一直挂着“你正在点开看”。启动补消息时把 15 分钟以前、两天以内还挂着的
        改成“没看成（中途断了）”。返回改了几条。"""
        from aigroup.net.links import VIDEO_PENDING
        now = now or time.time()
        busy = {w["mid"] for w in (self.__dict__.get("_watching", {}).get(gid) or {}).values() if not w["task"].done()}
        rows = self.db.conn.execute("SELECT id, qq_msg_id, content FROM qq_group_messages WHERE group_id=? AND role='user' "
                                    "AND ts>? AND ts<? AND content LIKE ?",
                                    (gid, now - 2 * 86400, now - 900, f"%{VIDEO_PENDING}%")).fetchall()
        n = 0
        for r in rows:
            if r["qq_msg_id"] in busy:
                continue
            new = str(r["content"]).replace(VIDEO_PENDING, "你点开没看成（中途断了），只看到了标题和简介，没看过视频本身")
            self.db.conn.execute("UPDATE qq_group_messages SET content=? WHERE id=?", (new[:500], r["id"]))
            n += 1
        if n:
            self.db.conn.commit()
            log.info("群 %s：%d 条消息里的视频上次没看完（程序重启了），标成没看成", gid, n)
        return n

    async def watch_video(self, gid: int, info: dict, to_her: bool = False, who: str = "", mid=None, quiet: bool = False):
        """4.4 群友发了 B 站视频：点开“看”——字幕、弹幕、热评整理成要点，以后聊到就能接；
        是发给她看的（@她 / 回她）就看完说两句感想。
        39.1 mid：是哪条消息带来的（看完 / 没看成以后把那条消息里的“正在点开看”换掉）；quiet：只看不说（她不在时别人发的）。"""
        bv = info.get("bv")
        if not bv or getattr(self, "links", None) is None:
            return None
        ttl = str(info.get("title") or "")
        if not self.g.get("watch_videos", True):
            self._video_mark(gid, mid, ttl, why="没点开")
            return None
        part = int(info.get("p") or 1)
        ckey = f"qq_video_{bv}" + (f"_p{part}" if part > 1 else "")
        cache = self.db.get(ckey)
        if cache and "lines" not in cache and int(self.g.get("video_frames", 8) or 0) > 0:
            cache = None                                   # 15.0 以前看过的只有要点：重新看一遍（这次带画面和原话）
        if not cache:
            if not self._allow("video", 10):
                log.info("群 %s：这一小时看的视频够多了，%s 先不看", gid, bv)
                self._video_mark(gid, mid, ttl, why="这会儿刷得太多，没点开")
                return None
            from aigroup.net.bili import ASR, FRAMES_MAX, LINES_KEEP, Bili
            b = Bili(self.links.fetch_bytes, self.brain.llm, ASR(self.cfg), grid=bool(self.g.get("video_grid", True)))
            t0 = time.time()
            try:
                w = await asyncio.wait_for(b.watch(bv, part, int(self.g.get("video_frames", 8) or 0),
                                                   int(self.g.get("video_frames_max", FRAMES_MAX) or FRAMES_MAX)), WATCH_MAX)
                s = await b.summarize(w)
            except Exception as e:  # noqa: BLE001
                log.info("视频 %s 没看成：%s", bv, repr(e) if isinstance(e, asyncio.TimeoutError) else e)
                self._video_mark(gid, mid, ttl, why="太长了没看完" if isinstance(e, asyncio.TimeoutError) else why_not_watched(e))
                return None
            if not s.get("gist"):
                log.info("视频 %s 没看成：没整理出讲了什么", bv)
                self._video_mark(gid, mid, ttl, why="没看明白讲了什么")
                return None
            look = w.get("look") or {}
            cache = {"title": w["title"], "block": Bili.describe(w, s), "gist": str(s["gist"])[:80],
                     "keys": [k for k in (s.get("keys") or []) if isinstance(k, str)][:5],
                     "points": [str(x) for x in (s.get("points") or [])][:6], "subtitle": bool(w.get("subtitle") or w.get("heard")),
                     "lines": str(w.get("subtitle") or w.get("heard") or "")[:LINES_KEEP],  # 15.0 原话（带时间），追问时翻（42.0 留 3 万字，以前 6000）
                     "frames": list(w.get("frames") or [])[:30], "author": w.get("author", ""), "ts": time.time(),
                     "bv": bv, "cid": w.get("cid"), "dur": w.get("dur"),                 # 31.0 追问时放大看要用
                     "look": look, "heard_to": w.get("heard_to") or 0}                   # 39.1 画面怎么看的、看了几格、声音听到哪
            self.db.set(ckey, cache)
            log.info("群 %s：看了视频《%s》（%s，%s，画面 %d 格%s，用了 %d 秒）", gid, cache["title"][:30], w.get("duration") or "?",
                     "有字幕或语音" if cache["subtitle"] else "没听到内容", int(look.get("n") or 0),
                     {"scan": "·按切点截图", "shots": "·剧情图", "even": "·均匀截图"}.get(look.get("how"), ""), time.time() - t0)
        self._video_mark(gid, mid, ttl or cache["title"], gist=cache["gist"])
        vids = [v for v in (self.db.get(f"qq_videos_{gid}") or []) if v.get("bv") != bv]
        vids.append({"ts": time.time(), "bv": bv, "p": part, "key": ckey, "title": cache["title"], "block": cache["block"],
                     "who": who})
        self.db.set(f"qq_videos_{gid}", vids[-10:])
        kn = getattr(self, "knowledge", None)
        if kn is not None and self.g.get("remember_web", True):
            summary = cache["gist"] + ("；" + "；".join(cache["points"][:2]) if cache["points"] else "")
            kn.add(gid, cache["title"][:20], [cache["title"][:16], *cache["keys"]], summary[:160], "video")
        about = (not to_her and self.g.get("video_about_her", True) and self.video_about_her(gid, cache)
                 and not (hasattr(self, "hushed") and self.hushed(gid)))
        if to_her and mid is not None and any(t[0] == mid for t in self._st(gid).batch_texts):
            to_her = False                                 # 39.1 那条消息还没轮到回（回话那边在等看完，见 wait_videos）：回的时候自然带上看到的，这里不另说一遍
        if (to_her or about) and not quiet and not self._silent_now(gid):     # 39.1 半夜看完的不出声（早上补回时已经知道内容了）
            st = self._st(gid)
            why = (f"{who or '有人'}发了个视频给你看，你刚看完（下面“群里最近分享的视频”里有你看到的内容）。"
                   "像朋友那样说说感想，可以提到具体哪一段、哪个梗，一两句话；没看到的画面别编")
            if about:                                      # 23.2 视频讲的就是她 / 这个群（10-23 群友做的讲她的视频）
                why = (f"{who or '有人'}发的视频讲的是你 / 这个群，你刚看完（下面“群里最近分享的视频”里有你看到的内容）。"
                       "说说你看到哪一点最有感觉，具体到哪一段或哪句话，一两句；没看到的画面别编，别说“去看”")
                log.info("群 %s：视频《%s》讲的是她，看完说两句", gid, cache["title"][:30])
            async with st.lock:
                try:
                    await self.speak(gid, mentioned=True, owner_spoke=False, trigger=None, who=who, why=why)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s 看完视频没说成：%s", gid, e)
        return cache

    def video_about_her(self, gid: int, cache: dict) -> bool:
        """23.2 视频讲的是不是她 / 这个群：标题、要点里有她的名字，或者“AI 群友 / 我们群 / 这个群”。"""
        text = " ".join([str(cache.get("title") or ""), str(cache.get("gist") or ""), " ".join(cache.get("keys") or [])])
        names = [a for a in (getattr(self, "aliases", None) or []) if a and len(a) >= 2]
        return bool(any(n in text for n in names) or re.search(r"AI ?群友|群里的 ?AI|我们群|这个群|微信群.{0,6}AI", text, re.I))

    def videos_block(self, gid: int, hours: float = 6, query: str = "") -> str:
        vids = [v for v in (self.db.get(f"qq_videos_{gid}") or []) if time.time() - float(v.get("ts") or 0) < hours * 3600]
        if not vids:
            return ""
        out = "# 群里最近分享的视频（你点开看过了）\n" + "\n".join(
            (f"{v['who']}发的：" if v.get("who") else "") + v["block"] for v in vids[-2:])
        det = self.video_detail(vids, query) if query else ""
        return out + ("\n\n" + det if det else "")

    def _video_hit(self, vids: list, query: str) -> dict | None:
        asks = bool(re.search(r"视频|那段|那里|片段|分钟|开头|结尾|最后|后面|前面|画面|镜头|UP|up主|博主|弹幕|讲了|说了|\d{1,2}[:：]\d{2}", query))
        for v in reversed(vids[-2:]):
            c = self.db.get(v.get("key") or f"qq_video_{v.get('bv')}") or {}
            words = [c.get("title", "")[:6], *(c.get("keys") or [])]
            if asks or any(w and len(w) >= 2 and w in query for w in words):
                return dict(c, _key=v.get("key") or f"qq_video_{v.get('bv')}")
        return None

    async def video_zoom(self, gid: int, query: str) -> bool:
        """31.0 有人问视频某个时间“画面上 / 那个镜头 / 那里是啥”：对那几秒截 4 张拼一张 2×2 放大看一次，记进这个视频的画面里
        （video_detail 会翻出来）。39.1 没说时间、说的是内容（“他说到退款那里画面上写的啥”）也行：去台词里找是哪一段。
        42.0 回看跟着“他问的”走（学 Deep Video Discovery 的三档：全片要点 → 片段 → 一格画面，被问到才往细里走）：
          ① 找是哪一段：他说的时间 → 他话里的词在台词里 → 在她看过的画面描述里（以前只找台词，问画面上的东西找不到）；
          ② 那一段的声音还没听（长视频平时只听前 20 分钟）：把那两三分钟补听了；
          ③ 放大看的时候让看图模型直接回答他问的，并说够不够；不够又说得出该往前还是往后，就挪一步再看一次（最多两轮）；
          ④ 同一句话在同一段问过就不再看（以前是“那附近看过就不看”，换个问题也不看）；一个群一小时最多放大看 6 次、补听 4 次。
        认不准是哪一段就不看（不瞎猜）；问的是后面的内容又没听过，就在后台把剩下的听完（video_listen_rest），下回再问就有了。"""
        if not query or getattr(self, "links", None) is None:
            return False
        from aigroup.net.bili import ASR, LINES_KEEP, LISTEN_WINDOW, Bili, ask_time, merge_lines, say_time, see_time
        vids = [v for v in (self.db.get(f"qq_videos_{gid}") or []) if time.time() - float(v.get("ts") or 0) < 6 * 3600]
        hit = self._video_hit(vids, query) if vids else None
        if not hit or not hit.get("cid") or not hit.get("bv"):
            return False
        key = hit.pop("_key")
        bv, cid, dur = str(hit["bv"]), int(hit["cid"]), int(hit.get("dur") or 0)
        lines, heard_to = str(hit.get("lines") or ""), int(hit.get("heard_to") or 0)
        unheard = bool(heard_to and dur > heard_to + 30)
        t = ask_time(query, lines)
        if unheard and re.search(r"最后|结尾|末尾|结局", query):
            t = max(heard_to, dur - LISTEN_WINDOW + 20)         # “最后说了啥”：台词只到前 20 分钟，真的结尾在片尾
        if t is None:
            t = say_time(query, lines)
        if t is None:
            t = see_time(query, hit.get("frames") or [])
        if t is None:
            if unheard and LATER_RX.search(query):
                self.video_listen_rest(gid, key)                 # 问的是后面讲没讲什么，而后面没听：后台把剩下的听完
            return False
        t = int(min(t, dur - 1)) if dur else int(t)
        b = Bili(self.links.fetch_bytes, self.brain.llm, ASR(self.cfg))
        done = {"any": False}

        def save(**kw):                                          # 补听和放大看同时跑，各存各的字段，不互相盖
            cur = self.db.get(key) or {}
            cur.update(kw)
            self.db.set(key, cur)
            done["any"] = True

        async def listen():
            if not unheard or t < heard_to - 5 or any(a - 2 <= t <= z for a, z in (hit.get("heard_more") or [])):
                return
            if not self._allow(f"video_listen_{gid}", 4):
                return
            a = max(float(heard_to), t - 60.0)
            more = await b.speech_window(bv, cid, a, LISTEN_WINDOW)
            cur = self.db.get(key) or {}
            save(lines=merge_lines(str(cur.get("lines") or ""), more)[:LINES_KEEP] if more else str(cur.get("lines") or ""),
                 heard_more=[*(cur.get("heard_more") or []), [int(a), int(min(a + LISTEN_WINDOW, dur or a + LISTEN_WINDOW))]][-12:])
            log.info("群 %s：补听了《%s》%02d:%02d 起 %d 秒（%s）", gid, hit.get("title", "")[:20], int(a) // 60, int(a) % 60,
                     LISTEN_WINDOW, f"{len(more)} 字" if more else "没听到话")

        async def look():
            if not ZOOM_RX.search(query) or int(self.g.get("video_frames", 8) or 0) <= 0:
                return
            qk = ask_key(query)
            if any(a.get("k") == qk and abs(int(a.get("t") or -999) - t) <= 20 for a in (hit.get("asks") or [])):
                return                                           # 这句话在这一段问过了
            at = t
            for rnd in (1, 2):
                if not self._allow(f"video_zoom_{gid}", 6):
                    return
                try:
                    got = await b.zoom(bv, cid, at, dur, hit.get("title", ""), query, lines)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：视频放大看没成：%s", gid, e)
                    return
                if not got:
                    return
                ans, enough = str(getattr(got, "answer", "") or ""), bool(getattr(got, "enough", True))
                where = str(getattr(got, "where", "") or "")
                cur = self.db.get(key) or {}
                save(frames=(list(cur.get("frames") or []) + list(got))[-40:],
                     asks=[*(cur.get("asks") or []), {"k": qk, "t": int(at), "a": ans[:80], "ok": enough, "ts": time.time()}][-8:])
                log.info("群 %s：放大看了《%s》%02d:%02d 附近 %d 张（第 %d 轮%s）", gid, hit.get("title", "")[:20], at // 60, at % 60,
                         len(got), rnd, "，看出来了" if ans and enough else "，没看出来" if not ans else "")
                nxt = max(0, at - ZOOM_STEP) if where == "before" else min((dur - 1) if dur else at + ZOOM_STEP, at + ZOOM_STEP)
                if enough or where not in ("before", "after") or nxt == at:
                    return
                at = int(nxt)

        await asyncio.gather(listen(), look())                   # 回话那边等不及会取消：看到哪算哪（每一步都已经存了）
        return done["any"]

    def video_listen_rest(self, gid: int, key: str) -> bool:
        """42.0 长视频平时只听前 20 分钟。有人问到后面的内容、又说不出是哪一段：在后台把剩下的听完（一段段补，90 分钟以内的才听），
        听到的并进这个视频的台词里——这一回她照实说“只听了前面”，下回再问就答得上。一个视频只补一次，一小时最多补 2 个。"""
        cur = self.db.get(key) or {}
        if cur.get("rest") or not cur.get("bv") or not cur.get("cid") or getattr(self, "links", None) is None:
            return False
        dur, heard_to = int(cur.get("dur") or 0), int(cur.get("heard_to") or 0)
        if not heard_to or dur <= heard_to + 30 or dur > 90 * 60 or not self._allow("video_listen_rest", 2):
            return False
        cur["rest"] = "doing"
        self.db.set(key, cur)

        async def go():
            from aigroup.net.bili import ASR, LINES_KEEP, Bili, merge_lines
            asr = ASR(self.cfg)
            b = Bili(self.links.fetch_bytes, self.brain.llm, asr)
            step, a, got, t0 = max(300, int(asr.max_minutes) * 60), float(heard_to), 0, time.time()
            try:
                while a < dur - 5:
                    more = await b.speech_window(str(cur["bv"]), int(cur["cid"]), a, min(step, dur - a))
                    now = self.db.get(key) or {}
                    now["lines"] = merge_lines(str(now.get("lines") or ""), more)[:LINES_KEEP] if more else str(now.get("lines") or "")
                    now["heard_more"] = [*(now.get("heard_more") or []), [int(a), int(min(a + step, dur))]][-12:]
                    self.db.set(key, now)
                    got += len(more)
                    a += step
                now = self.db.get(key) or {}
                now.update(rest="done", heard_to=0)                # 全听完了：以后不再提“只听了前面”
                self.db.set(key, now)
                log.info("群 %s：把《%s》剩下的听完了（多了 %d 字，用了 %d 秒）", gid, str(cur.get("title") or "")[:20], got, time.time() - t0)
            except Exception as e:  # noqa: BLE001
                now = self.db.get(key) or {}
                now["rest"] = "fail"
                self.db.set(key, now)
                log.info("群 %s：补听《%s》剩下的没成：%s", gid, str(cur.get("title") or "")[:20], e)
        if hasattr(self, "_spawn"):
            self._spawn(go())
        else:
            asyncio.ensure_future(go())
        return True

    def video_detail(self, vids: list, query: str) -> str:
        """15.0 有人追问视频里的内容（“第 3 分钟那段”“最后说了啥”“画面上那个是谁”）：翻出那附近的原话和画面。
        42.0 为这句话回去看过的，把看出来的答案放最前面；那一段的声音没听过就照实写（别拿前面听到的去猜后面）。"""
        from aigroup.net.bili import ask_time, line_time, say_time, see_time
        hit = self._video_hit(vids, query)
        if not hit or not (hit.get("lines") or hit.get("frames")):
            return ""
        lines_all = str(hit.get("lines") or "")
        dur, heard_to = int(hit.get("dur") or 0), int(hit.get("heard_to") or 0)
        unheard = bool(heard_to and dur > heard_to + 30)
        t = ask_time(query, lines_all)
        if unheard and re.search(r"最后|结尾|末尾|结局", query) and (hit.get("heard_more") or []):
            t = max(z for _, z in hit["heard_more"]) - 30
        if t is None:
            t = say_time(query, lines_all)
        if t is None:
            t = see_time(query, hit.get("frames") or [])
        lines = [ln for ln in clean_external(lines_all).replace("（后面没转）", "").splitlines() if ln.strip()]
        fr = list(hit.get("frames") or [])
        ear = ""
        if unheard:
            got = "、".join(f"{a // 60:02d}:{a % 60:02d}–{z // 60:02d}:{z % 60:02d}" for a, z in (hit.get("heard_more") or [])[-4:])
            ear = (f"\n（声音你只听了前 {heard_to // 60} 分钟" + (f"，后来又补听了 {got}" if got else "")
                   + ("，剩下的正在补听" if hit.get("rest") == "doing" else "") + "；没听的那些讲了什么你不知道，被问到就照实说没听到那儿，别猜）")
        if t is not None:
            qk = ask_key(query)
            mine = [a for a in (hit.get("asks") or []) if abs(int(a.get("t") or -999) - t) <= 30]
            mine.sort(key=lambda a: (0 if a.get("k") == qk else 1, -float(a.get("ts") or 0)))
            looked = ""
            if mine and mine[0].get("k") == qk:
                a0 = mine[0]
                looked = (f"\n你为他这句话回去看了 {int(a0['t']) // 60:02d}:{int(a0['t']) % 60:02d} 前后几秒："
                          + (f"{a0['a']}" + ("" if a0.get("ok") else "（只看出这些，不太确定）") if a0.get("a")
                             else "没看出来（照实说没看清，别编）"))
            near = [ln for ln in lines if (lt := line_time(ln)) is not None and abs(lt - t) <= 45]
            fnear = [f for f in fr if (ft := line_time(f"[{f.get('t')}]")) is not None and abs(ft - t) <= 90]
            body = "\n".join(near[:8]) or "（那附近没有原话）"
            fnear.sort(key=lambda f: (0 if f.get("zoom") else 1, abs((line_time(f"[{f.get('t')}]") or 0) - t)))
            fb = "；".join(f"{f['t']} {f['see']}" for f in fnear[:4])
            return (f"# 《{hit.get('title', '')}》{t // 60:02d}:{t % 60:02d} 附近（你看的时候记下的）{looked}\n{body}"
                    + (f"\n画面：{fb}" if fb else "") + ear + "\n（只说这里有的，没有的就说没注意到）")
        body = "\n".join(lines)
        if len(body) > 1600:                                       # 太长：头、中、尾各留一点
            body = body[:700] + "\n……\n" + body[len(body) // 2: len(body) // 2 + 400] + "\n……\n" + body[-500:]
        step = max(1, -(-len(fr) // 10))
        fb = "\n".join(f"- {f['t']}：{f['see']}" for f in fr[::step][:10])
        return (f"# 《{hit.get('title', '')}》里说的话（你看的时候记下的，带时间）\n{body or '（没听到内容）'}"
                + (f"\n# 你看到的画面\n{fb}" if fb else "") + ear + "\n（只说这里有的，没有的就说没注意到）")

    def learn_link(self, gid: int, desc: str):
        """群友发的链接读到了内容：也记一条（标题当话题）。"""
        if getattr(self, "knowledge", None) is None or not desc or "没打开" in desc:
            return
        m = re.search(r"《([^》]{2,30})》|「([^」]{2,30})」", desc)
        title = (m.group(1) or m.group(2)) if m else ""
        if not title:
            return
        summary = re.sub(r"^\[链接：|\]$", "", desc).strip()[:150]
        summary = re.sub(r"[，,]?\s*你正在点开看", "", summary)          # 39.1 “正在点开看”是那一刻的事，不记进知道的事里
        self.knowledge.add(gid, title[:20], [title[:16]], summary, "link")

    async def weekly_reflect(self, force: bool = False) -> int:
        """每周一次：回想这一周，写几句“这一周的我”（存 qq_reflect_{群}，提示词里会带上）。返回写了几个群。"""
        now = self.brain.now()
        week = f"{now:%G-W%V}"
        n = 0
        for gid in sorted(self.groups):
            key = f"qq_reflect_week_{gid}"
            if self.db.get(key) == week and not force:
                continue
            since = time.time() - 7 * 86400
            kn = getattr(self, "knowledge", None)
            learned = "\n".join(f"- {e['topic']}：{e['summary']}" for e in (kn.entries(gid, 40) if kn else [])
                                if e["ts"] > since)[:1200] or "（没有）"
            mine = [r["content"] for r in self.db.conn.execute(
                "SELECT content FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts>? "
                "ORDER BY id DESC LIMIT 40", (gid, since)).fetchall()]
            if len(mine) < 3 and learned == "（没有）":
                self.db.set(key, week)
                continue
            p = self.brain.persona
            prompt = REFLECT_PROMPT % (p.name, p.body[:1500], self.db.get(f"qq_reflect_{gid}") or "（没有）", learned,
                                       (self.db.get(f"qq_group_notes_{gid}") or "（没有）")[:800],
                                       "\n".join(reversed(mine))[:1000] or "（很少说话）")
            try:
                raw = await self.brain.llm.chat([{"role": "user", "content": prompt}], role="helper", max_tokens=300,
                                                temperature=0.6, background=True)
            except Exception as e:  # noqa: BLE001
                log.info("群 %s 每周回想失败：%s", gid, e)
                continue
            lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip().startswith("-")
                     and not MOOD_LINE.search(ln)][:5]                    # 24.0 心情不进长期的“这一周的我”
            if lines:
                self.db.set(f"qq_reflect_{gid}", "\n".join(lines)[:600])
                hist = [h for h in (self.db.get(f"qq_reflect_hist_{gid}") or []) if h.get("week") != week]
                self.db.set(f"qq_reflect_hist_{gid}", (hist + [{"week": week, "text": "\n".join(lines)[:600]}])[-16:])
                self.db.set(key, week)
                log.info("群 %s：她回想了这一周（%d 句）", gid, len(lines))
                n += 1
        return n

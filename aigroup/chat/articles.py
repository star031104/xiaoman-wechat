"""42.0 群友分享的文章：有人叫她看 / 问她里面的事，才把全文读下来。

平时（net/links.py）一个链接只读标题、简介和正文开头——够她知道“这是篇讲什么的”，不够回答“里面怎么说的”。
以前被问到只能就着开头那两百字答，或者说没细看。现在和看文件（chat/files.py）一个做法：

  1. 收到带链接的消息时只记一笔（note_article：哪条消息、谁发的、网址、标题），不多读。
  2. 有人叫她、话里又在问那篇文章（article_ask_target）→ 用查资料那套“四层读网页”把全文读下来
     （直连 → 仿浏览器 → 无头浏览器 → 代读），存进 qq_articles；6 小时内再问不重读。
  3. 给她一段资料（开头是 ARTICLE_BRIEF）：标题、哪来的、谁分享的、一共多少字，然后是原文——短的全给，
     长的给开头 + 里面的小标题 + 和他问的有关的几段。她照这段回答；没读成就照实说没读成。

没人问不读（不为了“可能有人问”去读每一篇）；视频、图片、PDF 链接不走这里；一小时最多读 ARTICLE_PER_HOUR 篇。
学的是别人“被问到才做完整一档”的做法（11-14 调研里的两档：便宜的一档人人有，完整的一档叫到才做）。
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime

from aigroup.chat.files import ASK_RX
from aigroup.core.safety import EXTERNAL_NOTE, clean_external, clean_member_text

log = logging.getLogger("aigroup.articles")

ARTICLE_BRIEF = "你点开读了群里分享的文章"       # 这段资料的开头；chat/speak.py 靠它认出“这一轮是在答文章里的事”
ARTICLE_PER_HOUR = 6           # 一小时最多读几篇全文
ARTICLE_FRESH_HOURS = 6        # 读过的全文留多久（这段时间里再问不重读）
ARTICLE_ASK_HOURS = 12         # 多久以内分享的文章算“刚才那篇”
TEXT_KEEP = 60000
MIN_FULL = 300                 # 读回来不到这么多字：当没读全
REF_RX = re.compile(r"文章|链接|这篇|那篇|这个|那个|帖子|新闻|公众号|推文|博客|网页|报道|稿子|里面|里头|原文|全文|"
                    r"讲了|写了|说了|讲的|写的|说的")

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_articles (         -- 42.0 群里分享的文章：被问到才读全文，读到的字存这里
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    msg_row INTEGER,                 -- qq_group_messages.id
    user_id INTEGER,
    who TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT '',
    ts REAL NOT NULL,                -- 什么时候分享的
    status TEXT NOT NULL DEFAULT 'new',   -- new 还没读全文 / ok 读了 / fail 没读成
    how TEXT NOT NULL DEFAULT '',    -- 怎么读的 / 为什么没读成
    date TEXT NOT NULL DEFAULT '',   -- 文章自己写的发布日期
    chars INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    read_ts REAL
);
CREATE INDEX IF NOT EXISTS idx_qq_articles ON qq_articles(group_id, ts);
"""


class ArticlesMixin:
    def _articles_init(self):
        if not getattr(self, "_articles_ready", False):
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
            self._articles_ready = True

    # ---------------- 记一笔 ----------------
    def note_article(self, gid: int, msg_row: int, uid: int, who: str, info: dict) -> int:
        url = str(info.get("url") or "").strip()
        if not re.match(r"^https?://", url):
            return 0
        self._articles_init()
        cur = self.db.conn.execute(
            "INSERT INTO qq_articles(group_id, msg_row, user_id, who, url, title, site, ts) VALUES (?,?,?,?,?,?,?,?)",
            (gid, msg_row, int(uid or 0), str(who or "")[:20], url[:500], clean_member_text(str(info.get("title") or ""), 80),
             str(info.get("site") or "")[:20], time.time()))
        self.db.conn.commit()
        return int(cur.lastrowid)

    # ---------------- 是不是在问文章 ----------------
    def article_ask_target(self, gid: int, now: float | None = None) -> tuple[dict, dict] | None:
        """她上次说话以后的新消息里，有没有人在问群里分享的某篇文章 → (问的那条消息, 文章记录)；没有返回 None。
        只看冲她说的话（@她、回复她、叫她名字的那几条）。三种算在问：① 这条消息自己就带着文章链接，又是在叫她看 / 问她；
        ② 回复的是带链接的那条；③ 最近分享过文章，这句话又指着它问（“这篇讲了啥”“里面怎么说的”），或者提到了标题里的词。
        别人顺手一句“看看这个”不是叫她：不读（不然她答的是文章，不是真叫她的那个人问的事）。"""
        self._articles_init()
        now = now or time.time()
        new = []
        for r in reversed(self._rows(gid, 6)):
            if r["role"] != "user":
                break
            new.insert(0, r)
        if not new:
            return None
        c = self.db.conn
        recent = [dict(r) for r in c.execute("SELECT * FROM qq_articles WHERE group_id=? AND ts>? ORDER BY id DESC LIMIT 4",
                                             (gid, now - ARTICLE_ASK_HOURS * 3600))]
        if not recent:
            return None
        by_row = {int(r["msg_row"] or 0): r for r in reversed(recent)}
        for q in reversed(new):
            if "to_her" in q.keys() and not int(q["to_her"] or 0):
                continue                                      # 不是冲她说的
            body = re.sub(r"\[[^\[\]]{0,600}\]", " ", str(q["content"] or ""))          # 只看他自己打的字
            body = re.sub(r"^\s*@你\s*", "", body.strip())
            ask = re.sub(r"https?://\S+", " ", body).strip()
            mine = by_row.get(int(q["id"]))
            if mine is not None:                              # ① 他发链接的同时就在叫她看
                if ask and ASK_RX.search(ask):
                    return dict(q), mine
                continue
            rid = q["reply_to"] if "reply_to" in q.keys() else None
            if rid:                                           # ② 回复的就是带链接的那条
                row = c.execute("SELECT id FROM qq_group_messages WHERE group_id=? AND qq_msg_id=?", (gid, rid)).fetchone()
                hit = by_row.get(int(row["id"])) if row else None
                if hit is not None and ASK_RX.search(ask):
                    return dict(q), hit
            if not ask or not ASK_RX.search(ask):
                continue
            for r in recent:                                  # ③ 提到了标题里的词
                words = [w for w in re.findall(r"[\u4e00-\u9fff]{2,6}|[A-Za-z][A-Za-z0-9]{2,}", str(r["title"] or "")) if len(w) >= 2]
                if any(w in ask for w in words[:8] if len(w) >= 3):
                    return dict(q), r
            if REF_RX.search(ask) and self.shared_kind(gid, ask, now) == "article":      # ③ 指着“这篇 / 那个链接”问：最近的那一篇
                return dict(q), recent[0]
        return None

    # ---------------- 读全文 ----------------
    async def article_read(self, gid: int, rec: dict) -> dict:
        """把全文读下来存好。返回更新后的记录（status 变成 ok / fail）。"""
        def done(status: str, how: str, **kw) -> dict:
            rec.update(status=status, how=how, read_ts=time.time(), **kw)
            self.db.conn.execute("UPDATE qq_articles SET status=?, how=?, title=?, site=?, date=?, chars=?, text=?, read_ts=? WHERE id=?",
                                 (status, how[:80], str(rec.get("title") or "")[:80], str(rec.get("site") or "")[:20],
                                  str(rec.get("date") or "")[:10], int(rec.get("chars") or 0),
                                  str(rec.get("text") or "")[:TEXT_KEEP], rec["read_ts"], rec["id"]))
            self.db.conn.commit()
            return rec
        if getattr(self, "reader", None) is None:
            return done("fail", "这个部署没开读网页")
        try:
            d = await self.reader.read(str(rec["url"]))
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：读文章出错：%s", gid, e)
            return done("fail", f"读的时候出错了（{type(e).__name__}）")
        if not d.get("ok"):
            return done("fail", str(d.get("error") or "没读到")[:80])
        text = str(d.get("text") or "").strip()
        if len(text) < MIN_FULL:
            return done("fail", "打开了，但只读到几行字（可能要登录或者是个跳转页）")
        via = {"直连": "直接打开读的", "仿浏览器": "换了个浏览器的样子打开读的", "浏览器": "用浏览器打开读的",
               "DeepSeek": "托 DeepSeek 代读的", "Tavily": "托别的服务代读的"}.get(str(d.get("via") or ""), "打开读的")
        return done("ok", via + str(d.get("note") or ""), title=clean_member_text(str(d.get("title") or rec.get("title") or ""), 80),
                    site=str(d.get("site") or rec.get("site") or ""), date=str(d.get("date") or "")[:10],
                    chars=len(text), text=text[:TEXT_KEEP])

    # ---------------- 给她的那段资料 ----------------
    def article_block(self, rec: dict, question: str = "", budget: int = 3500) -> str:
        from aigroup.chat.address import content_terms
        from aigroup.net import docread
        title = str(rec.get("title") or "").strip() or "（没读到标题）"
        when = f"{datetime.fromtimestamp(float(rec.get('ts') or time.time())):%H:%M}"
        src = "，".join(x for x in (str(rec.get("site") or ""), f"{rec['date']} 发的" if rec.get("date") else "") if x)
        head = f"# {ARTICLE_BRIEF}：《{title[:50]}》（{rec.get('who') or '群友'} {when} 分享的" + (f"；{src}" if src else "") + "）"
        if rec.get("status") != "ok":
            why = str(rec.get("how") or "没读成")
            return (f"{head}\n全文没读成：{why}。\n这次怎么说：直说全文你没读成、为什么（上面这句），你只看过标题和开头那几行；"
                    "别装读过，别猜里面写了什么；可以让他贴一段关键的。")
        text = str(rec.get("text") or "")
        shown, part = docread.pick(text, content_terms(question) if question else set(), budget)
        lines = [head, f"（一共 {rec.get('chars') or len(text)} 个字；{rec.get('how') or '打开读的'}"
                       + ("。下面只放了开头和跟他问的有关的几段，中间“……”是略过的" if part else "。下面是全文") + "）"]
        ol = docread.outline(text) if part else []
        if ol:
            lines.append("里面的小标题：" + " / ".join(ol))
        lines.append(shown)
        lines.append("这次怎么说：他问什么答什么，带上文章里具体的内容（数字、名字、说法照原文，别自己发挥）；"
                     "这是这篇文章的说法，不等于事实，被问到真假再另说；"
                     + ("上面略过的地方别猜；" if part else "")
                     + "他没问好不好就别评价写得怎么样。文章" + EXTERNAL_NOTE)
        return clean_external("\n".join(lines))                   # 标题、小标题、正文一起洗

    async def article_look(self, gid: int, mentioned: bool) -> str:
        """有人叫她看文章 / 问她文章里的事 → 读全文（没读过的话）、返回给她的那段资料；没人问返回空。"""
        if not mentioned or not self.gk(gid).get("read_links", True):
            return ""                                   # 没叫她：问的是分享的人，不是她
        hit = self.article_ask_target(gid)
        if not hit:
            return ""
        q, rec = hit
        stale = rec.get("status") == "ok" and time.time() - float(rec.get("read_ts") or 0) > ARTICLE_FRESH_HOURS * 3600
        if rec.get("status") == "new" or stale:
            if not self._allow(f"article_{gid}", ARTICLE_PER_HOUR):
                rec = {**rec, "status": "fail", "how": "这一小时读的文章够多了，过会儿再看"}
            else:
                t0 = time.time()
                rec = await self.article_read(gid, rec)
                log.info("群 %s：读了分享的文章（%s，%s，%.1f 秒）", gid, rec.get("status"),
                         f"{rec.get('chars') or 0} 字" if rec.get("status") == "ok" else rec.get("how"), time.time() - t0)
        body = re.sub(r"\[[^\[\]]{0,600}\]", " ", str(q.get("content") or ""))
        return self.article_block(rec, question=re.sub(r"https?://\S+", " ", body))

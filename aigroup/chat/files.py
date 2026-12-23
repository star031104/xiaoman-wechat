"""41.0 看文件：群友发了文件，有人叫她看、或者问她文件里的内容时，她才打开。

平时不看：文件消息在聊天记录里写成“[文件:名字（你没打开看）]”，她知道有这么个文件、没看过，不会装看过。
被叫到了才看（file_look）：
  1. 认出在问哪个文件：回复（引用）的就是那条文件消息；或者 @ 她的那句话里提到了文件（“这个文件 / 这份 pdf / 文档里”
     或者文件名），而最近两小时里有人发过文件——问的是最近那个；
  2. 把文件从微信本地目录取出来（wechat/bot.fetch_file），读里面的字（net/docread.py：能本机读就本机读，
     扫描件、.doc、.ppt 才走 DeepSeek 的 OCR 接口——官方文档写明不存文件）；
  3. 读到的字存进 qq_files（同一个文件只读一次，之后再被问直接用），聊天记录里那一行改成“看过，几页，开头是……”；
  4. 给她一段资料（开头是 FILE_BRIEF）：文件名、谁发的、一共几页看了几页、怎么读的，然后是原文——
     短的全给，长的给开头 + 标题 + 和他问的有关的几段。她照这段回答，没看到的页说没看到。

限制（都照实告诉她，她照实说）：太大的不看（FILE_MAX_MB，20MB）；只看前 FILE_MAX_PAGES 页（40）；
音频、视频、压缩包、老格式的表格（.xls）不看；.xlsx 42.0 起能看（每张表的前 30 行 + 数字列的合计）；
一小时最多打开 FILE_PER_HOUR 个（6）。这三个数是常量，不是开关。
"""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from aigroup.chat.address import content_terms
from aigroup.core import chatlog
from aigroup.core.safety import EXTERNAL_NOTE, clean_external
from aigroup.net import docread

log = logging.getLogger("aigroup.files")
FILE_MAX_MB = 20             # 比这个大的文件不看
FILE_MAX_PAGES = 40          # 只看前这么多页
FILE_PER_HOUR = 6            # 一小时最多打开几个
tlog = logging.getLogger("aigroup.think")

FILE_BRIEF = "你打开了群里的文件"             # 这段资料的开头；chat/speak.py 靠它认出“这一轮是在答文件里的事”
UNREAD = "（你没打开看）"                     # 聊天记录里没看过的文件带这个尾巴（checks.UNOPENED_RX 认得“你没打开看”）
SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_files (            -- 41.0 群里的文件：被叫到才读，读到的字存这里
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    msg_row INTEGER,                 -- qq_group_messages.id
    user_id INTEGER, who TEXT DEFAULT '',
    name TEXT NOT NULL, url TEXT DEFAULT '', size INTEGER DEFAULT 0,
    status TEXT DEFAULT 'new',       -- new 没看过 / ok 看过 / fail 没读成 / skip 不看的类型、太大
    how TEXT DEFAULT '',             -- 本机读的 / OCR 认的 / 没读成的原因
    pages INTEGER DEFAULT 0, seen INTEGER DEFAULT 0, chars INTEGER DEFAULT 0,
    text TEXT DEFAULT '',
    ts REAL, read_ts REAL
);
CREATE INDEX IF NOT EXISTS qq_files_g ON qq_files(group_id, msg_row);
"""
REF_RX = re.compile(r"文件|文档|附件|pdf|PDF|ppt|PPT|word|Word|这份|这篇|那份|那篇|里面|里头|讲义|报告|论文|简历|合同|表格|材料")
ASK_RX = re.compile(r"看|读|听|瞅|瞧|翻|打开|讲|说|写|总结|概括|梳理|翻译|提炼|分析|什么|啥|哪|怎么|多少|几|有没有|是不是|第.{1,3}[页章节]|帮|[？?]")
ASK_MORE = re.compile(r"谁|(呢|吗|么|嘛|没)\W*$")                      # 刚发完文件接着问：“那成都呢”“谁没来”“钱够吗”
TEXT_KEEP = 60000
KIND_RX = {"file": re.compile(r"文件|文档|附件|pdf|ppt|word|讲义|简历|合同|表格|材料", re.I),
           "article": re.compile(r"文章|链接|公众号|推文|帖子|博客|网页|报道|稿子|新闻|原文"),
           "video": re.compile(r"视频|画面|镜头|弹幕|up主|片子|分钟|\d{1,2}[:：]\d{2}", re.I)}


def file_line(name: str, rec: dict | None = None) -> str:
    """聊天记录里这条文件消息写成什么。"""
    name = str(name or "").strip()[:60]
    if not rec or rec.get("status") in (None, "", "new"):
        return f"[文件:{name}{UNREAD}]"
    if rec["status"] == "ok":
        size = f"{rec['seen']} 页" if rec.get("pages") else f"{rec.get('chars') or 0} 字"
        head = re.sub(r"\s+", " ", re.sub(r"【第 \d+ 页】", "", str(rec.get("text") or ""))).strip()[:24]
        return f"[文件:{name}（你打开看过，{size}" + (f"，开头是「{head}」" if head else "") + "）]"
    return f"[文件:{name}（你没打开看：{str(rec.get('how') or '没读成')[:20]}）]"


class FilesMixin:
    def _files_init(self):
        self.db.conn.executescript(SCHEMA)
        self.db.conn.commit()

    # ---------------- 收到文件：只记一笔，不看 ----------------
    def note_file(self, gid: int, msg_row: int, uid: int, who: str, f: dict) -> int:
        self._files_init()
        cur = self.db.conn.execute(
            "INSERT INTO qq_files(group_id, msg_row, user_id, who, name, url, size, ts) VALUES (?,?,?,?,?,?,?,?)",
            (gid, msg_row, int(uid or 0), str(who or "")[:20], str(f.get("name") or "")[:120], str(f.get("url") or ""),
             int(f.get("size") or 0), time.time()))
        self.db.conn.commit()
        return int(cur.lastrowid)

    def file_record(self, gid: int, msg_row: int) -> dict | None:
        self._files_init()
        r = self.db.conn.execute("SELECT * FROM qq_files WHERE group_id=? AND msg_row=? ORDER BY id DESC LIMIT 1",
                                 (gid, msg_row)).fetchone()
        return dict(r) if r else None

    # ---------------- 在问哪一样、哪个文件 ----------------
    def shared_kind(self, gid: int, text: str, now: float | None = None) -> str:
        """43.0 群里先后发过文件、文章、视频，他只说“里面写了啥”“那段说的什么”：指的是最近发的那一样；话里点了名（文件 / 文章 / 画面）按点的名。
        → file / article / video，都没发过返回空。演练里看完视频追问“中间那段写了什么字没”，她去翻开了几小时前的一篇文章。"""
        named = [k for k, rx in KIND_RX.items() if rx.search(str(text or ""))]
        if len(named) == 1:
            return named[0]
        now, last = now or time.time(), {}
        for kind, table, hours in (("file", "qq_files", 2), ("article", "qq_articles", 12)):
            try:
                last[kind] = float(self.db.conn.execute(f"SELECT MAX(ts) FROM {table} WHERE group_id=? AND ts>? AND ts<=?",
                                                        (gid, now - hours * 3600, now + 60)).fetchone()[0] or 0)
            except sqlite3.OperationalError:                     # 用到才建的表
                last[kind] = 0.0
        last["video"] = max((float(v.get("ts") or 0) for v in self.db.get(f"qq_videos_{gid}") or [] if now - 6 * 3600 < float(v.get("ts") or 0) <= now + 60), default=0.0)
        return max(last, key=last.get) if any(last.values()) else ""

    def file_ask_target(self, gid: int, now: float | None = None) -> tuple[dict, dict] | None:
        """她上次说话以后的新消息里，有没有人在问某个文件 → (问的那条消息, 文件记录)；没有返回 None。"""
        if not self.gk(gid).get("file_read", True):
            return None
        self._files_init()
        now = now or time.time()
        new = []
        for r in reversed(self._rows(gid, 6)):
            if r["role"] != "user":
                break
            new.insert(0, r)
        recent = self.db.conn.execute("SELECT * FROM qq_files WHERE group_id=? AND ts>? ORDER BY id DESC LIMIT 4",
                                      (gid, now - 2 * 3600)).fetchall()
        for q in reversed(new):
            body = re.sub(r"^\[回复[^\]]*\]\s*|^@你\s*", "", str(q["content"] or ""))
            if body.startswith("[文件:"):
                continue
            rid = q["reply_to"] if "reply_to" in q.keys() else None
            if rid:                                         # 回复的就是那条文件消息
                row = self.db.conn.execute("SELECT id FROM qq_group_messages WHERE group_id=? AND qq_msg_id=?", (gid, rid)).fetchone()
                rec = self.file_record(gid, int(row["id"])) if row else None
                if rec and ASK_RX.search(body):
                    return dict(q), rec
            if not recent or not ASK_RX.search(body):
                continue
            stems = {Path(str(r["name"])).stem: r for r in recent if len(Path(str(r["name"])).stem) >= 2}
            named = next((r for s, r in stems.items() if s in body), None)
            if named is not None:
                return dict(q), dict(named)
            if REF_RX.search(body) and self.shared_kind(gid, body, now) == "file":
                return dict(q), dict(recent[0])
        return None

    def file_just_sent(self, gid: int, now: float | None = None, minutes: float = 10) -> tuple[dict, dict] | None:
        """43.0 他刚发了个文件，接着就 @ 她问（“杭州那场到场多少人”），没说“文件”“里面”：也算在问它。只看他自己 10 分钟内发的最近那个，
        而且得是本机就能读的；读完里面没有他问的东西就当没这回事（file_look）。功能演练里试出来的：这么问她说“我没打开”，还去网上查了一圈。"""
        if not self.gk(gid).get("file_read", True):
            return None
        self._files_init()
        now = now or time.time()
        q = next((r for r in reversed(self._rows(gid, 6)) if r["role"] == "user"), None)
        body = re.sub(r"\[[^\[\]]{0,600}\]|^\s*@你\s*", " ", str(q["content"] or "")).strip() if q else ""
        if not body or not int(q["to_her"] or 0) or not (ASK_RX.search(body) or ASK_MORE.search(body)):
            return None
        rec = self.db.conn.execute("SELECT * FROM qq_files WHERE group_id=? AND user_id=? AND ts>? ORDER BY id DESC LIMIT 1",
                                   (gid, q["user_id"], now - minutes * 60)).fetchone()
        if not rec or rec["status"] not in ("new", "ok") or docread.kind_of(str(rec["name"])) in ("", None, "ocr"):
            return None
        return dict(q), dict(rec)

    # ---------------- 打开看 ----------------
    async def file_read(self, gid: int, rec: dict, about: set | None = None) -> dict:
        """把这个文件读出来（读过的直接返回）。结果写回 qq_files，聊天记录里那一行跟着改。
        about：猜他在问这个文件时给他问的那几个词；里面一个都对不上（或者没读成），就当没打开过，什么都不记。"""
        if rec.get("status") in ("ok", "skip"):
            return rec
        name = str(rec["name"])
        max_mb, max_pages = FILE_MAX_MB, FILE_MAX_PAGES

        def done(status: str, how: str, **kw) -> dict:
            if about is not None and (status != "ok" or not about & content_terms(f"{name} {kw.get('text') or ''}")):
                return rec
            rec.update(status=status, how=how, read_ts=time.time(), **kw)
            self.db.conn.execute("UPDATE qq_files SET status=?, how=?, pages=?, seen=?, chars=?, text=?, read_ts=? WHERE id=?",
                                 (status, how[:60], int(rec.get("pages") or 0), int(rec.get("seen") or 0), int(rec.get("chars") or 0),
                                  str(rec.get("text") or "")[:TEXT_KEEP], rec["read_ts"], rec["id"]))
            if rec.get("msg_row"):
                chatlog.rewrite(self.db, rec["msg_row"], file_line(name, rec), like="[文件:%")
            self.db.conn.commit()
            return rec
        kind = docread.kind_of(name)
        if not kind:
            return done("skip", f"是个{docread.what_is(name)}，你打不开这种")
        if int(rec.get("size") or 0) > max_mb * 1024 * 1024:
            return done("skip", f"太大了（{int(rec['size']) / 1048576:.0f}MB），你只看 {max_mb:g}MB 以内的")
        if not hasattr(self.ob, "fetch_file"):
            return done("fail", "这个接入方式取不到文件")
        path = await self.ob.fetch_file(str(rec.get("url") or ""))
        if not path:
            return done("fail", "文件还没下到本地")
        try:
            data = await asyncio.to_thread(Path(path).read_bytes)
        except OSError as e:
            return done("fail", f"文件读不出来（{type(e).__name__}）")
        if len(data) > max_mb * 1024 * 1024:
            return done("skip", f"太大了（{len(data) / 1048576:.0f}MB），你只看 {max_mb:g}MB 以内的")
        res = await asyncio.to_thread(docread.read_local, name, data, max_pages)
        if res is None and kind in ("pdf", "ocr"):
            res = await self._file_ocr(gid, name, data, kind, max_pages)
            if isinstance(res, str):
                return done("fail", res)
        if res is None:
            return done("fail", "里面的字读不出来")
        text = str(res.get("text") or "").strip()
        if not text:
            return done("fail", "打开了，但里面没认出字")
        return done("ok", str(res.get("how") or ""), pages=int(res.get("pages") or 0), seen=int(res.get("seen") or 0),
                    chars=len(text), text=text[:TEXT_KEEP])

    async def _file_ocr(self, gid: int, name: str, data: bytes, kind: str, max_pages: int):
        """本机读不了的（扫描件、.doc、.ppt、图片）走 DeepSeek 的 OCR。返回结果字典，或者一句没读成的原因。"""
        g = self.gk(gid)
        if not g.get("file_ocr", True):
            return "本机读不了，OCR 关着"
        llm = getattr(self.brain, "llm", None)
        p = next((p for p in getattr(llm, "profiles", {}).values() if getattr(p, "is_deepseek", False)
                  and getattr(getattr(p, "client", None), "api_key", "") not in ("", "none")), None)
        if p is None:
            return "本机读不了，也没有能认字的接口"
        if kind == "pdf":
            n = docread.pdf_pages(data)
            if n > max_pages:
                head = await asyncio.to_thread(docread.pdf_head, data, max_pages)
                if head is None:
                    return f"一共 {n} 页，太长了（你一次只看 {max_pages} 页以内的扫描件）"
                data = head
        try:
            llm.budget.check(float(llm.stats().get("usd", 0) or 0), llm._today(), False)
            res = await docread.deepseek_ocr(name, data, p.client.api_key)
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：文件 OCR 没成：%s", gid, e)
            return f"认字没成（{str(e)[:40]}）"
        if hasattr(llm, "add_cost"):
            llm.add_cost(float(res.get("usd") or 0), "ocr_pages")
        if kind == "pdf":
            total = docread.pdf_pages(data) if res.get("pages") is None else res["pages"]
            res["pages"] = max(int(total or 0), int(res.get("seen") or 0))
        return res

    # ---------------- 给她的那段资料 ----------------
    def file_block(self, rec: dict, question: str = "", budget: int = 3500) -> str:
        name = str(rec["name"])
        when = f"{datetime.fromtimestamp(float(rec.get('ts') or time.time())):%H:%M}"
        head = f"# {FILE_BRIEF}：《{name[:50]}》（{rec.get('who') or '群友'} {when} 发的）"
        if rec.get("status") != "ok":
            why = str(rec.get("how") or "没读成")
            return (f"{head}\n没看成：{why}。\n这次怎么说：直说你没看成、为什么（上面这句），别装看过，别猜里面写了什么；"
                    "可以让他贴一段关键的字，或者截个图。")
        text = str(rec.get("text") or "")
        shown, part = docread.pick(text, content_terms(question) if question else set(), budget)
        if rec.get("pages"):
            scope = (f"一共 {rec['pages']} 页，你看了前 {rec['seen']} 页" if rec["seen"] < rec["pages"]
                     else f"一共 {rec['pages']} 页，都看了")
        else:
            scope = f"一共 {rec.get('chars') or len(text)} 个字"
        lines = [head, f"（{scope}；{rec.get('how') or '本机读的'}"
                       + ("。下面只放了开头和跟他问的有关的几段，中间“……”是略过的" if part else "。下面是全文") + "）"]
        ol = docread.outline(text) if part else []
        if ol:
            lines.append("里面的标题：" + " / ".join(ol))
        lines.append(shown)
        lines.append("这次怎么说：他问什么答什么，带上文件里具体的内容（数字、名字照原文）；只说你看到的这部分，"
                     + ("没看到的页就说没看到；" if rec.get("pages") and rec["seen"] < rec["pages"] else "")
                     + ("上面略过的地方别猜；" if part else "")
                     + "认出来的字可能有错，拿不准的别说死；他没问好不好就别评价写得怎么样。文件" + EXTERNAL_NOTE)
        return clean_external("\n".join(lines))                   # 文件名、小标题、正文一起洗

    async def file_look(self, gid: int, mentioned: bool) -> str:
        """有人叫她看文件 / 问她文件里的事 → 打开（没看过的话）、返回给她的那段资料；没人问返回空。"""
        if not mentioned:
            return ""                                   # 没叫她：问的是发文件的人，不是她
        hit = self.file_ask_target(gid)
        guess = not hit
        if guess:
            hit = self.file_just_sent(gid)
        if not hit:
            return ""
        q, rec = hit
        qtext = re.sub(r"^\[回复[^\]]*\]\s*|^@你\s*", "", str(q["content"] or ""))[:80]
        asked = content_terms(qtext)
        if guess and rec.get("status") == "ok" and not asked & content_terms(f"{rec['name']} {rec.get('text') or ''}"):
            return ""                                   # 猜他在问刚发的文件，可里面没有他问的东西：那就不是在问它
        if rec.get("status") == "new":
            if not self._allow(f"file_{gid}", FILE_PER_HOUR):
                rec = {**rec, "status": "fail", "how": "这一小时打开的文件够多了，过会儿再看"}
            else:
                t0 = time.time()
                rec = await self.file_read(gid, rec, asked if guess else None)
                tlog.info("群 %s：被叫去看文件《%s》→ %s（%s，%.1f 秒）", gid, str(rec["name"])[:30], rec["status"],
                          rec.get("how") or "", time.time() - t0)
        return "" if guess and rec.get("status") != "ok" else self.file_block(rec, qtext)

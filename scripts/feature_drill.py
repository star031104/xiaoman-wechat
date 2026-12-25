"""43.0 功能演练：真群里还没人用过的功能，在库的副本上真走一遍（真模型、真文件、真联网），看它到底干不干活。

    python scripts/feature_drill.py --home home/wechat                      都走一遍（二十来分钟，花一两毛到几毛钱）
    python scripts/feature_drill.py --home home/wechat --only file remind   只走这几样
    python scripts/feature_drill.py --home home/wechat --save               过了的记进线上库：小屋的功能台账写“演练过 12-24”
    python scripts/feature_drill.py --home home/wechat --link https://…  --video https://www.bilibili.com/video/BV…     文章、视频换成你给的
    python scripts/feature_drill.py --home home/wechat --only look offer    45.0 接话时机上的两样（不算功能、台账里没有，点了名才走）：图没看完就问、她说要帮忙他应了

像真的一样走：把群友的一条消息交给 on_event，等她这一轮（和后台看视频、查资料）都做完，看她说了什么、库里留了什么。
不往群里发；库是临时拷的副本，每一样之前都恢复成同一份；钟拨到下午三点（半夜跑她会困）。
每样两把尺子：① 该干的干了没有（回话里有没有那个数、库里有没有那一行）；② 功能台账数不数得到这一次（数不到，等于白用）。
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import re
import sqlite3
import sys
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
A, B = (880001, "小王"), (880002, "老张")                     # 两个编出来的群友，不碰真人的记录
CODE = "7-3082"


# ---------------- 演练用的材料 ----------------
def tall_png(rows: int = 70) -> bytes:
    """一张 1080 宽、很长的截图，最下面一行有一串号码。"""
    from PIL import Image, ImageDraw, ImageFont

    from aigroup.agent.report_image import _fonts
    fp = _fonts()
    f = ImageFont.truetype(fp[0], 38) if fp else ImageFont.load_default()
    im = Image.new("RGB", (1080, 120 + rows * 74), "white")
    d = ImageDraw.Draw(im)
    names = ("洗衣液", "抽纸", "酸奶", "挂面", "垃圾袋", "电池", "拖把头")
    for i in range(rows):
        d.text((60, 60 + i * 74), f"{i + 1:02d}  {names[i % 7]}　数量 {i % 5 + 1}　小计 {12 + i * 3 % 47} 元", fill="black", font=f)
    d.text((60, 60 + rows * 74 - 14), f"取件码 {CODE}　请在今晚九点前取走", fill="black", font=f)
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def drawn_png() -> bytes:
    """一张简笔画：蓝天、太阳、草地上一座红房子。"""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (900, 600), (150, 205, 245))
    d = ImageDraw.Draw(im)
    d.ellipse((690, 50, 810, 170), fill=(255, 215, 60))
    d.rectangle((0, 420, 900, 600), fill=(110, 180, 90))
    d.rectangle((300, 260, 560, 470), fill=(205, 60, 50))
    d.polygon([(270, 260), (430, 140), (590, 260)], fill=(120, 60, 40))
    d.rectangle((400, 360, 460, 470), fill=(90, 55, 35))
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def small_xlsx() -> bytes:
    """一张报名表：四行三列，最后一行是合计。"""
    rows = [["城市", "报名人数", "到场人数"], ["杭州", 128, 97], ["成都", 86, 71], ["合计", 214, 168]]
    cell = lambda c, r, v: (f'<c r="{c}{r}"><v>{v}</v></c>' if isinstance(v, int)      # noqa: E731
                            else f'<c r="{c}{r}" t="inlineStr"><is><t>{v}</t></is></c>')
    sheet = "".join(f'<row r="{i}">' + "".join(cell("ABC"[j], i, v) for j, v in enumerate(r)) + "</row>" for i, r in enumerate(rows, 1))
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr("xl/workbook.xml", f'<?xml version="1.0"?><workbook {ns} xmlns:r="{rel}"><sheets><sheet name="报名" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0"?><worksheet {ns}><sheetData>{sheet}</sheetData></worksheet>')
    return b.getvalue()


def small_pdf() -> bytes:
    """两页的 PDF，第二页写着场地费。"""
    pages = ["Badminton Club - Autumn Notes\\nPractice moves to Thursday evenings.", "Costs\\nCourt fee per session: 1260 yuan\\nShuttlecocks: 180 yuan"]
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>"]
    for i, t in enumerate(pages):
        s = "BT /F1 18 Tf 60 760 Td 26 TL " + " ".join(f"({x}) Tj T*" for x in t.split("\\n")) + " ET"
        objs += [f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {4 + i * 2} 0 R /Resources << /Font << /F1 7 0 R >> >> >>",
                 f"<< /Length {len(s)} >>\nstream\n{s}\nendstream"]
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        at.append(len(out))
        out += f"{n} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += (f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n" + "".join(f"{x:010d} 00000 n \n" for x in at)
            + f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()
    return out


def to_wav(data: bytes) -> bytes | None:
    """微信的语音条解出来是 WAV：把合成的 MP3 转成一样的。"""
    import subprocess
    try:
        r = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-ar", "24000", "-ac", "1", "-f", "wav", "pipe:1"], input=data,
                           capture_output=True, timeout=30, check=True)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return None


CHAT = """小王：周末那个徒步还去不去
老张：去，我把集合点改到南门了，八点半
小王：八点半太早了吧
老张：山上中午晒，早点上去
小王：行，那我带个炉子
老张：别带炉子，上面不让生火
小王：啊？那中午吃啥
老张：我买了自热饭，六份
小王：可以可以
老张：车呢，谁开
小王：我开，坐四个
老张：那还差一个人的位子，我骑车去""".splitlines()


class Drill:
    def __init__(self, gc, gid: int, sent: list, a):
        self.gc, self.gid, self.sent, self.a = gc, gid, sent, a
        self.mid, self.files, self.images, self.voices, self.slow = 960000, {}, {}, {}, 0.0
        ob = gc.ob

        async def fetch_image(url, wait=0, wait_full=0):
            await asyncio.sleep(self.slow)                 # 45.0 真群里图要等几秒才下得完
            return self.images.get(url)

        async def fetch_file(url, wait=0):
            return self.files.get(url, "")

        async def fetch_voice(url, *_, **__):
            return self.voices.get(url)
        ob.fetch_image, ob.fetch_file, ob.fetch_voice, ob.last_was_thumb = fetch_image, fetch_file, fetch_voice, False

    async def settle(self, limit: float = 60.0) -> None:
        """等她这一轮、和后台的事（看视频、查资料）都做完。"""
        t0 = time.monotonic()
        while time.monotonic() - t0 < limit:
            await asyncio.sleep(0.3)
            if not [t for t in list(self.gc._bg) if not t.done()]:
                return

    def _event(self, who, segs, at: bool) -> dict:
        self.mid += 1
        ms = [{"type": "at", "data": {"qq": str(self.gc.ob.self_id or 0)}}] if at else []
        ms += [{"type": "text", "data": {"text": s}} if isinstance(s, str) else s for s in segs]
        return {"post_type": "message", "message_type": "group", "group_id": self.gid, "user_id": who[0], "message_id": self.mid,
                "sender": {"card": who[1]}, "message": ms}

    async def hear(self, who, *segs, at: bool = True, limit: float = 60.0) -> list[str]:
        """群友发一条（segs 里字符串 = 打的字），等她做完。返回她这一轮说的话。"""
        n = len(self.sent)
        await self.gc.on_event(self._event(who, segs, at))
        await self.settle(limit)
        return self.said(n)

    def tell(self, who, *segs, at: bool = False) -> None:
        """群友发一条，不等她做完：和微信那边一样，每条消息各自处理。"""
        self.gc._spawn(self.gc.on_event(self._event(who, segs, at)))

    def said(self, since: int = 0) -> list[str]:
        out = []
        for segs in self.sent[since:]:
            t = "".join(str(x["data"].get("text", "")) for x in segs if x.get("type") == "text").strip()
            out.append(t or f"[{segs[0].get('type') if segs else '空'}]")
        return out

    def plant(self, lines: list[str], minutes: float = 40) -> None:
        """往聊天记录里摆几句（“谁：说的话”，她自己的写“她：”），从 minutes 分钟以前开始。"""
        now = time.time()
        for i, ln in enumerate(lines):
            who, _, t = ln.partition("：")
            self.mid += 1
            uid = {A[1]: A[0], B[1]: B[0], "她": int(self.gc.ob.self_id or 0)}[who]
            self.gc._record(self.gid, uid, self.gc.brain.persona.name if who == "她" else who, t, self.mid,
                            role="assistant" if who == "她" else "user", ts=now - 60 * minutes + i * 60 * minutes / (len(lines) + 1))

    def rounds(self, since: int) -> list:
        """第 since 轮以后她说出口的那几轮：[给模型看的那段]。"""
        return [str(r[0]) for r in self.gc.db.conn.execute("SELECT messages FROM qq_trace WHERE group_id=? AND id>? AND length(sent)>2 ORDER BY id",
                                                            (self.gid, since))]

    def one(self, sql: str, *args):
        r = self.gc.db.conn.execute(sql, args).fetchone()
        return r[0] if r else None

    # ---------------- 一样一样走 ----------------
    async def optout(self):
        """别理我 → 没叫她时不接他；理我 → 恢复"""
        r = await self.hear(A, "小满别理我了")
        off = self.gc.opted_out(self.gid, A[0])
        self.gc._st(self.gid).last_reply_ts = 0
        quiet = await self.hear(A, "你们说这周末去爬山还是去看展啊", at=False)
        await self.hear(A, "小满理我")
        on = not self.gc.opted_out(self.gid, A[0])
        return off and not quiet and on, f"说了“别理我”（{' / '.join(r) or '没应声'}）以后{'不接他了' if off and not quiet else '没记上' if not off else '还在接：' + ' / '.join(quiet)}；“理我”以后{'恢复了' if on else '没恢复'}"

    async def tall(self):
        """长截图 → 最下面那行"""
        self.images["wximg:drill:tall:0"] = tall_png()
        await self.hear(A, {"type": "image", "data": {"url": "wximg:drill:tall:0", "file": "tall"}}, at=False, limit=90)
        r = await self.hear(A, "最下面那行写的什么，取件码多少", limit=90)
        return CODE in " ".join(r), " / ".join(r)

    async def article(self):
        """文章链接 → 问里面的事，读全文再答"""
        await self.hear(A, self.a.link, at=False, limit=60)
        r = await self.hear(A, "这篇里面具体怎么说的，挑两个点讲讲", limit=120)
        st = self.one("SELECT status || '｜' || how || '｜' || chars || ' 字｜' || title FROM qq_articles WHERE group_id=? ORDER BY id DESC LIMIT 1", self.gid)
        return bool(st) and str(st).startswith("ok") and bool(r), f"{st}　→　{' / '.join(r)}"

    async def video(self):
        """B 站视频 → 看完说；接着追问画面 → 回看那一段"""
        r = await self.hear(A, self.a.video + " 小满看看这个", limit=420)
        n = len(self.gc.db.get(f"qq_videos_{self.gid}") or [])
        r2 = await self.hear(A, "中间那段画面上是啥，写了什么字没", limit=240)
        v = (self.gc.db.get(f"qq_videos_{self.gid}") or [{}])[-1]
        asks = (self.gc.db.get(v.get("key") or f"qq_video_{v.get('bv')}") or {}).get("asks") or []
        self.relooked = bool(asks)
        return bool(n and r and r2), f"看完：{' / '.join(r)}　｜　追问：{' / '.join(r2)}　（回看了 {len(asks)} 次）"

    async def file(self):
        """表格和 PDF → 各问里面的一个数"""
        d = Path(self.gc.cfg.root) / "drill"
        d.mkdir(exist_ok=True)
        (d / "报名表.xlsx").write_bytes(small_xlsx())
        (d / "notes.pdf").write_bytes(small_pdf())
        out = []
        for name, qs in (("报名表.xlsx", (("杭州那场到场多少人", "97"), ("那成都呢", "71"))), ("notes.pdf", (("这里面场地费写的多少", "1260"),))):
            url = f"wxfile:0:{name}"
            self.files[url] = str(d / name)
            await self.hear(A, {"type": "file", "data": {"name": name, "url": url, "size": (d / name).stat().st_size}}, at=False)
            for q, want in qs:                              # 像真人那样问：不说“文件”两个字，接着还追问一句
                r = " / ".join(await self.hear(A, q, limit=90))
                out.append((want in r.replace(",", "").replace("，", ""), f"{name}，{q}：{r}"))
        return all(x for x, _ in out), "　｜　".join(t for _, t in out)

    async def voice(self):
        """语音条 → 转成字再答"""
        mp3 = await self.gc.voice.synth("小满，帮我记一下，明天出门要带雨伞。") if self.gc.voice else None
        wav = await asyncio.to_thread(to_wav, mp3) if mp3 else None
        if not wav:
            return None, "这台机器合成不了语音，没走"
        self.voices["wxvoice:drill:1:1:0"] = wav
        r = await self.hear(A, {"type": "record", "data": {"file": "wxvoice:drill:1:1:0"}}, limit=60)
        line = str(self.one("SELECT content FROM qq_group_messages WHERE group_id=? AND user_id=? ORDER BY id DESC LIMIT 1", self.gid, A[0]) or "")
        return "雨伞" in line and bool(r), f"听成：{line}　→　{' / '.join(r)}"

    async def deep(self):
        """认真查 → 几句结论加长图 → 追问用报告答"""
        r = await self.hear(A, "你好好查一下，跑步戴手环还是手表好，各自差在哪", limit=660)
        rep = self.one("SELECT title FROM qq_deep_reports WHERE group_id=? ORDER BY id DESC LIMIT 1", self.gid)
        r2 = await self.hear(A, "那续航呢，哪个更久", limit=240)
        return bool(rep) and "[image]" in r and bool(r2), f"报告《{rep}》：{' / '.join(r)}　｜　追问：{' / '.join(r2)}"

    async def mine(self):
        """/我的记录"""
        self.plant([f"{A[1]}：周三的票我订好了", f"{A[1]}：座位在三排"])
        r = " / ".join(await self.hear(A, "/我的记录", at=False))
        return "2 条聊天" in r or "3 条聊天" in r, r

    async def erase(self):
        """/删除我的记录 确认"""
        self.plant([f"{A[1]}：周三的票我订好了", f"{B[1]}：好的，{A[1]}你把座位发我", f"{A[1]}：三排七座"])
        r = " / ".join(await self.hear(A, "/删除我的记录 确认", at=False))
        left = self.one("SELECT COUNT(*) FROM qq_group_messages WHERE group_id=? AND (user_id=? OR role='assistant' AND content LIKE ?)",      # 别人说的话里有他：按说好的留着
                        self.gid, A[0], f"%{A[1]}%")
        return left == 0 and "删好了" in r, f"还翻得到他的 {left} 条　→　{r}"

    async def remind(self):
        """设提醒 → 别人取消不了 → 到点提醒 → 自己能取消"""
        r = await self.hear(A, "明天下午三点提醒我开会", limit=90)
        q = "SELECT id FROM qq_plans WHERE group_id=? AND source='tool' AND status='open' AND asker_uid=? ORDER BY id DESC LIMIT 1"
        pid = self.one(q, self.gid, A[0])
        if not pid:
            return False, f"没记上　→　{' / '.join(r)}"
        due = datetime.fromtimestamp(self.one("SELECT due FROM qq_plans WHERE id=?", pid), self.gc.cfg.tz)
        right = due.hour == 15 and due.date() == (self.gc.brain.now() + timedelta(days=1)).date()
        r2 = await self.hear(B, "把刚才那个开会的提醒取消掉", limit=90)
        kept = self.one("SELECT status FROM qq_plans WHERE id=?", pid) == "open"
        self.gc.db.conn.execute("UPDATE qq_plans SET due=? WHERE id=?", (time.time() - 5, pid))
        self.gc.db.conn.commit()
        n = len(self.sent)
        await self.gc.tool_reminders_tick()
        await self.settle()
        fired = self.said(n)
        done = self.one("SELECT status FROM qq_plans WHERE id=?", pid) == "done"
        await self.hear(A, "后天早上九点提醒我交水电费", limit=90)
        pid2 = self.one(q, self.gid, A[0])
        await self.hear(A, "算了，交水电费那个提醒取消吧", limit=90)
        gone = pid2 and pid2 != pid and self.one("SELECT status FROM qq_plans WHERE id=?", pid2) == "cancelled"
        ok = right and kept and done and bool(fired) and "会" in " ".join(fired) and bool(gone)
        return ok, (f"记的是 {due:%m-%d %H:%M}{'' if right else '（时间不对）'}；老张要取消，{'没取消' if kept else '被他取消了'}（{' / '.join(r2)}）；"
                    f"到点{'说了' if done else '没说出来'}：{' / '.join(fired)}；自己取消{'成了' if gone else '没成'}")

    async def recap(self):
        """我错过了什么"""
        self.plant(CHAT, 60)
        r = " / ".join(await self.hear(A, "我刚回来，错过了什么", limit=90))
        hit = [w for w in ("南门", "八点半", "自热", "炉子", "生火", "开车", "骑车", "徒步", "爬山") if w in r]
        return len(hit) >= 2, f"提到 {'、'.join(hit) or '没提到要点'}　→　{r}"

    async def yearly(self):
        """年度回顾的长图（只画不发）"""
        from aigroup.agent.report_image import render_report
        from aigroup.eval.yearly import yearly, yearly_report
        y = self.gc.brain.now().year
        s = yearly(self.gc.db, self.gid, y, self.gc.cfg.tz, None, self.gc.brain.persona.name)
        png = render_report(yearly_report(s), f"{y} 年", self.gc.brain.persona.name, str((self.gc.cfg.get("net") or {}).get("font_file") or ""))
        if png and self.a.out:
            (Path(self.a.out).parent / "drill-yearly.png").write_bytes(png)
        return bool(png) and len(png) > 20000, f"{s.get('total') or s.get('msgs') or '?'} 条消息，长图 {len(png or b'') // 1024} KB"

    async def control(self):
        """/stop 5 → 叫都不应；/状态；/go → 回来"""
        self.gc.owner_id = A[0]
        r1 = await self.hear(A, "/stop 5", at=False)
        r2 = await self.hear(B, "在吗", limit=30)
        r3 = await self.hear(A, "/状态", at=False)
        r4 = await self.hear(A, "/go", at=False)
        r5 = await self.hear(A, "在吗", limit=60)
        self.gc.owner_id = 0
        ok = bool(r1) and not r2 and any("叫停中" in x for x in r3) and bool(r4) and bool(r5)
        return ok, f"停：{' / '.join(r1)}；叫她：{' / '.join(r2) or '没应'}；状态：{' / '.join(r3)}；回来：{' / '.join(r4)}；再叫：{' / '.join(r5)}"

    # ---------------- 45.0 接话时机：点了名才走 ----------------
    async def look(self):
        """图还没看完就 @ 她问“好看不” → 等看完，只答一次，答的是这张图"""
        self.images["wximg:drill:drawn:0"], self.slow = drawn_png(), 6.0
        n, t = len(self.sent), self.one("SELECT IFNULL(MAX(id), 0) FROM qq_trace")
        self.tell(A, {"type": "image", "data": {"url": "wximg:drill:drawn:0", "file": "drawn"}})
        await asyncio.sleep(1)
        self.tell(A, "好看不", at=True)
        await self.settle(90)
        self.slow = 0.0
        rs, said = self.rounds(t), " / ".join(self.said(n))
        saw = [bool(re.search(r"房|屋|太阳|草", r.rsplit("好看不", 1)[0][-600:])) for r in rs]
        return len(rs) == 1 and all(saw), f"说了 {len(rs)} 轮，开口时{'看得到图' if saw and all(saw) else '没看到图'}：{said or '没说话'}"

    async def offer(self):
        """她说要帮忙、他应了（没 @ 她） → 真去查，带着结果回来"""
        self.plant([f"{B[1]}：房东说下个月涨五百", f"{B[1]}：早晚得搬", "她：哪天真想搬了我第一个帮你查房子"], 2)
        n, t = len(self.sent), self.one("SELECT IFNULL(MAX(id), 0) FROM qq_trace")
        self.tell(B, "帮我查吧")
        await asyncio.sleep(8)
        self.tell(B, "杭州的，离地铁近点，最近空着的")
        await self.settle(300)
        rs, said = self.rounds(t), " / ".join(self.said(n))
        looked = any("你刚在手机上查了一下" in r for r in rs)
        return looked and bool(said) and "当真" not in said, f"{'查了' if looked else '没查'}，说了 {len(rs)} 轮：{said or '没说话'}"


BY_NAME = ("look", "offer")                                 # 45.0 接话时机上的两样：不算功能，台账里没有，点了名才走
ITEMS = ("control", "mine", "erase", "optout", "tall", "file", "voice", "remind", "recap", "article", "yearly", "video", "deep")
ALSO = {"video": ("relook",)}                               # 走这一样的时候顺带走到的
COUNTED = {"yearly"}                                         # 你点了发到群里才记，演练里不发
NEEDS = {"voice": {"hear_voice": True, "voice_reply": True}, "file": {"file_read": True}, "article": {"read_links": True}, "recap": {"recap": True},
         "video": {"watch_videos": True, "see_videos": True}, "tall": {"see_images": True, "tall_tiles": True}, "deep": {"deep_research": True, "deep_image": True},
         "control": {"stop_cmd": True}, "mine": {"member_records_cmd": True}, "erase": {"member_records_cmd": True}}      # 这几样要开着才走得了：副本里先打开


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--only", nargs="*", default=[], help="、".join((*ITEMS, *BY_NAME)))
    ap.add_argument("--link", default="", help="文章；不给就拿群里最近分享过的一篇公众号")
    ap.add_argument("--video", default="https://www.bilibili.com/video/BV1GJ411x7h7")
    ap.add_argument("--save", action="store_true", help="过了的记进线上库（功能台账里写“演练过 哪天”）")
    ap.add_argument("--out", default="")
    ap.add_argument("--log", default="", help="把过程里的日志写到这个文件（查哪一步没走通用）")
    a = ap.parse_args()
    if a.log:
        import logging
        logging.basicConfig(filename=a.log, level=logging.INFO, format="%(asctime)s %(name)s %(message)s", encoding="utf-8")
    home = Path(a.home) if Path(a.home).is_absolute() else ROOT / a.home
    from aigroup.chat.settings import KNOBS
    from aigroup.eval import usage
    from aigroup.eval.sandbox import open_sandbox
    gc, gid, sent, close = open_sandbox(home, at_hour=15, sleepy_from_hour=-1, sleep_hours="", read_delay=[0, 0], notice_delay=[0, 0])
    gc.cfg["quiet_hours"] = ""
    if not a.link:
        r = gc.db.conn.execute("SELECT content FROM qq_group_messages WHERE content LIKE '%https://mp.weixin.qq.com/s%' ORDER BY id DESC LIMIT 1").fetchone()
        m = re.search(r"https://mp\.weixin\.qq\.com/s[^\s\]】]+", str(r[0])) if r else None
        a.link = m.group(0) if m else "https://sspai.com/post/60989"
    d, rows, t_all = Drill(gc, gid, sent, a), [], time.monotonic()
    by_id = {f.id: f for f in usage.FEATURES}
    try:
        for init in ("_files_init", "_articles_init", "_deep_init"):
            if hasattr(gc, init):
                getattr(gc, init)()
        gc.db.conn.commit()
        clean = sqlite3.connect(":memory:")
        gc.db.conn.backup(clean)
        for name in a.only or ITEMS:
            clean.backup(gc.db.conn)
            getattr(gc.memory, "_idx", {}).pop(gid, None)
            gc.state.pop(gid, None)
            shut = [k for k, v in NEEDS.get(name, {}).items() if v and not gc.gk(gid).get(k)]
            gc.g.update({k: True for k in shut})
            getattr(gc, "gover", {}).get(gid, {}).update({k: True for k in shut})
            n0 = {k: len(usage._traces(gc.db, gid, by_id[k])) for k in (name, *ALSO.get(name, ())) if k in by_id}
            t0 = time.monotonic()
            try:
                ok, note = await getattr(d, name)()
            except Exception as e:  # noqa: BLE001
                ok, note = False, f"{type(e).__name__}: {e}"
            seen = {k: len(usage._traces(gc.db, gid, by_id[k])) > n for k, n in n0.items()}
            blind = [] if name in COUNTED or not ok else [k for k, v in seen.items() if not v]
            if shut:
                note += f"　（线上这个开关关着，演练时在副本里打开：{'、'.join(KNOBS[k][0] if k in KNOBS else k for k in shut)}）"
            rows.append({"id": name, "ok": ok, "counted": seen, "note": note, "seconds": round(time.monotonic() - t0)})
            print(f"{'✓' if ok and not blind else '·' if ok is None else '✗'} {name:8s} {rows[-1]['seconds']:4d} 秒　{getattr(d, name).__doc__}\n      {note[:600]}"
                  + (f"\n      台账没数到：{'、'.join(blind)}" if blind else ""), flush=True)
        usd = float(gc.brain.llm.stats().get("usd", 0) or 0)
    finally:
        close()
    good = [r["id"] for r in rows if r["ok"]]
    print(f"\n功能演练：{len(rows)} 样走通 {len(good)} 样，用了 {(time.monotonic() - t_all) / 60:.0f} 分钟；今天的花费记到 ${usd:.3f}")
    if a.out:
        Path(a.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.save and good:
        from aigroup.core.store import Store
        db = Store(home / "data" / "group.db")
        kept = [k for k in good if k in by_id]
        usage.drilled(db, [*kept, *(x for k in kept for x in ALSO.get(k, ()))])
        print("记进台账了：", "、".join(kept))
    return 0 if len(good) == len([r for r in rows if r["ok"] is not None]) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

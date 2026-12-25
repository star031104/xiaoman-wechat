"""节奏：攒一批再回、说多了收着、看群里直接发的视频、群友查 / 删自己的记录（原 v35.py）。

35.0 几样小机制（都能在小屋里单独关）：

- 时机：攒一批再回（MaiBot natural 档的思路）——被叫到 1 秒、平时 2 秒、群里正热闹 5 秒，一批从第一条算起最多等 8 秒
  （以前固定 2 秒、每来一条都重新计时，一直有人说话就一直不回）
- 此刻：她这一小时说得太多（占比超过 share_hint_ratio）就在提示词里提醒多听（真人群聊里一个人很少占到四分之一）
- 视频：群友直接发的视频（微信）——有 mp4 就均匀截 4 帧拼一张 2×2 看；只有封面就看封面
- 39.1 视频号卡片的封面看一眼（_look_cover）；她不在时别人发的链接 / 视频 / 视频号，补消息后在后台点开看（media_backfill）
- 群友的记录：/我的记录 看她记了自己多少东西；/删除我的记录 确认 → 删掉自己的聊天记录、画像、记的事
  （参考《人工智能拟人化互动服务管理暂行办法》第 16 条：交互数据可复制、可删除；小屋里管理员还能导出）
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import shutil
import time
from urllib.parse import urlparse

from aigroup.chat.state import GroupState
from aigroup.core import chatlog

log = logging.getLogger("aigroup.pacing")

MY_RX = re.compile(r"^\s*[/／]\s*我的记录\s*$")
DEL_RX = re.compile(r"^\s*[/／]\s*删除我的记录\s*(确认)?\s*$")

COVER_HOSTS = (".qq.com", ".qpic.cn", ".qlogo.cn")          # 视频号封面只从腾讯的图床下
COVER_CTX = "（这不是群友自己拍的图，是他分享的一条视频号视频的封面。只写封面上看得到的，别猜视频里讲了什么。）"

# 45.0 图、视频、链接、语音要看几秒才知道是什么（平时 5～12 秒）：这几秒里同一个人又说了话，等看完再接
LOOK_WAIT = 20.0                                            # 一样东西最多等它这么久（从开始看算起）
LOOK_ALL = 30.0                                             # 连着发好几张：从这一批第一条算起一共最多等这么久
LOOK_ASK = re.compile(r"[?？这那啥哪谁瞅]|什么|好看|可爱|怎么样|咋样|如何|像不像|锐评|评价|点评|看看")

TASK_WAIT = 15.0                                            # 45.0 他只说了“帮我查吧”：等他把条件说完（12-22 那次隔了 11 秒）

VIDEO_PROMPT = ("这是群友{who}在群聊里发的一段视频的{what}。用一两句话说清视频里大概是什么（场景、人在干什么、有没有字幕 / 图上的字），"
                "60 字以内；看不清的别猜，别写人名。只输出这段描述。")


def points_at(text: str) -> bool:
    """一句短短的、指着什么问的话（“好看不”“这是哪”“咋样”）：旁边正好有张图没看完，问的多半就是它。"""
    body = re.sub(r"\[[^\]]*\]|@\S+", "", str(text or "")).strip()
    return 0 < len(body) <= 14 and bool(LOOK_ASK.search(body))


class PacingMixin:
    # ---------------- 时机：攒一批再回 ----------------
    def merge_wait(self, gid: int) -> float:
        g = self.gk(gid)
        base = float(g.get("merge_wait_seconds", 2) or 0)
        if not g.get("merge_adaptive", True) or base <= 0:          # merge_wait_seconds = 0：不等（测试、演练）
            return base
        st = self._st(gid)
        now = time.time()
        task = st.taking(now)
        if task and len(task["text"]) <= 10 and sum(1 for t in st.batch_texts if t[1] == task["uid"]) <= 1:
            return max(0.3, task["ts"] + TASK_WAIT - now)
        if st.batch_mentioned:
            w = float(g.get("merge_wait_mention", 1))
        else:
            lively = self.db.conn.execute(
                "SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>?",
                (gid, now - 30)).fetchone()["n"]
            w = float(g.get("merge_wait_busy", 5)) if lively >= 4 else base
        first = float(getattr(st, "batch_first_ts", 0) or 0) or now
        left = first + float(g.get("merge_wait_max", 8)) - now      # 一批最多等这么久：一直有人说也得看一眼
        return max(0.3, min(w, left))

    # ---------------- 45.0 他说的那样东西还没看完：先等等 ----------------
    def look_start(self, gid: int, uid: int, f, text: str):
        """这条消息里有要看几秒的东西：记下谁发的、什么时候开始看的，返回记号（看完从 st.looking 里拿掉）；没有返回 None。
        每条消息是各自处理的：图还在看，后发的那句话已经先记进来、先轮到她接了。"""
        if not (f.images or f.record or f.links or getattr(f, "videos", None) or getattr(f, "covers", None) or "http" in text or "BV" in text):
            return None
        looking, key = self._st(gid).looking, object()
        for k in [k for k, (_, t) in looking.items() if time.time() - t > LOOK_WAIT]:
            looking.pop(k)                                  # 没人会再等它了（处理到一半断掉的也在这儿清）
        looking[key] = (uid, time.time())
        return key

    def looking_at(self, gid: int, uids=None) -> int:
        """这些人（None = 不管谁）发的东西里还有几样没看完。看得太久的不算。"""
        now = time.time()
        return sum(1 for u, t in self._st(gid).looking.values() if now - t < LOOK_WAIT and (uids is None or u in uids))

    def look_who(self, gid: int):
        """这一批该等谁发的东西：叫她的那个人（没人叫就是多半在跟她说的、再不然是说话的每个人）；短短一句指着东西问的，谁的图都算（None）。
        别人顺手发的图不能耽误她回别人的正事。"""
        st = self._st(gid)
        if st.batch_texts and points_at(st.batch_texts[-1][2]):
            return None
        mine = [t for t in st.batch_texts if (t[0] == st.batch_trigger if st.batch_mentioned else t[3].get("guess"))]
        return {t[1] for t in mine or st.batch_texts}

    async def wait_looking(self, gid: int, uids=None, since: float = 0.0) -> bool:
        """等这些人发的东西看完，最多到 since（没给就是现在）之后 LOOK_ALL 秒。等过返回 True。
        等的时候那条消息记进来了，on_event 会把这一轮取消、连同那条重新来一轮：两条合成一批，只接一次。
        12-24 发了图紧接着问“好看不”，她没看到图先答了一句，图看完又答了一遍；11-28 图没看完，她讲的是一小时前别人的图。"""
        t0 = time.time()
        n = self.looking_at(gid, uids)
        if not n:
            return False
        while self.looking_at(gid, uids) and time.time() < (since or t0) + LOOK_ALL:
            await asyncio.sleep(0.2)
        log.info("群 %s：他发的东西还没看完（%d 样），等了 %.1f 秒", gid, n, time.time() - t0)
        return True

    # ---------------- 此刻：说多了提醒多听 ----------------
    def v35_state(self, gid: int, *, mentioned: bool) -> list[str]:
        g = self.gk(gid)
        ratio = float(g.get("share_hint_ratio", 0.25) or 0)
        if not ratio:
            return []
        rows = self.db.conn.execute("SELECT role FROM qq_group_messages WHERE group_id=? AND ts>?",
                                    (gid, time.time() - 3600)).fetchall()
        n = len(rows)
        her = sum(1 for r in rows if r["role"] == "assistant")
        if n < 8 or her / n <= ratio:
            return []
        pct = round(her * 100 / n)
        if mentioned:
            return [f"这一小时群里 {n} 条里你说了 {her} 条（{pct}%），有点多了：这次被叫到就好好回，但短一点，一条说完"]
        return [f"这一小时群里 {n} 条里你说了 {her} 条（{pct}%），比一般群友多很多：多听少说，没被叫到可以不接（[跳过]）"]

    # ---------------- 视频 ----------------
    async def _look_video(self, url: str, who: str = "群友", gid: int | None = None) -> str:
        if not hasattr(self.ob, "fetch_video"):
            return ""
        thumb, mp4 = await self.ob.fetch_video(url)
        key = "qq_vid_" + re.sub(r"\W", "", url.split(":")[2] if url.count(":") >= 2 else url)[:32]
        old = self.db.get(key)
        if old and (not mp4 or str(old).startswith("[mp4]")):
            return str(old).removeprefix("[mp4]")
        data, what = b"", "封面（视频本身还没下下来，只看得到封面）"
        frames: list[bytes] = []
        if mp4:
            try:
                if self.gk(gid).get("video_per_frame", True) and hasattr(self.brain.llm, "describe_images"):
                    # 41.0 一帧一张：以前把 4 帧（每帧缩到 480 宽）拼成一张 2×2 再给模型，画面上的字基本看不清；
                    # 现在每帧 960 宽、一张一张给（一张图最多 1024 个 token，4 张也就几厘钱）
                    frames = await self._video_frames(mp4)
                    what = f"{len(frames)} 张截图（按时间先后）"
                if not frames:
                    data = await self._video_grid(mp4)
                    what = "4 张截图（按时间从左到右、从上到下）"
            except Exception as e:  # noqa: BLE001
                log.info("视频截图没成：%s", e)
        if not data and not frames:
            data = thumb or b""
            mp4 = ""
        if not data and not frames:
            return ""
        try:
            if frames:
                desc = await self.brain.llm.describe_images([base64.b64encode(x).decode() for x in frames],
                                                            prompt=VIDEO_PROMPT.format(who=who, what=what))
            else:
                desc = await self.brain.llm.describe_image(base64.b64encode(data).decode(), "",
                                                           prompt=VIDEO_PROMPT.format(who=who, what=what))
        except Exception as e:  # noqa: BLE001
            log.info("群视频没看成：%s", e)
            return ""
        desc = re.sub(r"\s+", " ", str(desc or "")).strip(" 。")[:80]
        if not desc:
            return ""
        if not mp4:
            desc += "（只看了封面）"
        self.db.set(key, ("[mp4]" if mp4 else "") + desc)
        return desc

    async def _look_cover(self, cover, who: str = "群友", gid: int | None = None, uid=None) -> str:
        """39.1 视频号卡片的封面上是什么（视频本身要登录态才给，拿不到）。cover：(封面地址, 这条内容的编号)，同一条只看一次。
        用看图 2.0 那一套（OCR 对得上的字才留），但不记进“刚有人发了图”——它不是群友发的图。看不了返回空。"""
        url, cid = (tuple(cover) + ("",))[:2] if isinstance(cover, (tuple, list)) else (str(cover), "")
        if not (urlparse(str(url)).hostname or "").lower().endswith(COVER_HOSTS) or not hasattr(self, "_see"):
            return ""
        key = "qq_vid_f" + (re.sub(r"\W", "", str(cid))[:32] or hashlib.md5(str(url).encode()).hexdigest()[:16])
        old = self.db.get(key)
        if old:
            return str(old)
        if gid is not None and not self._allow(f"cover_{gid}", 20):
            return ""
        rec = await self._see(str(url), who, gid, uid=uid, ctx=COVER_CTX, quick=True)
        info = rec.get("info") or {}
        if rec.get("status") != "ok" or not info.get("gist"):
            return ""
        desc = str(info["gist"])
        words = [t for t in info.get("text") or [] if len(t) <= 16][:3]
        if words and not info.get("sensitive"):
            desc += "".join(f"「{t}」" for t in words)
        desc = re.sub(r"\s+", " ", desc).strip(" 。")[:90]
        if desc:
            self.db.set(key, desc)
        return desc

    async def media_backfill(self, gid: int, items: list[dict]):
        """39.1 她不在时别人发的链接 / 视频 / 视频号（catch_up 补进来的）：以前只剩一个标题或 [视频]，不读也不看。
        补完消息后在后台一条条点开，把看到的写回那条消息；B 站视频排进“点开看”（每小时 10 个的限制照旧）。
        只看不说：不拿这些旧消息去接话。items：[{row, mid, own, links, videos, covers, name, uid, ts}]。"""
        n = 0
        for it in items:
            try:
                n += bool(await self._backfill_one(gid, it))
            except Exception as e:  # noqa: BLE001
                log.info("群 %s：补看链接 / 视频没成：%s", gid, e)
        if n:
            log.info("群 %s：她不在时的 %d 条链接 / 视频补看了", gid, n)

    async def _backfill_one(self, gid: int, it: dict) -> bool:
        from aigroup.core.safety import clean_member_text
        row = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE id=?", (int(it["row"]),)).fetchone()
        if not row:
            return False
        old = text = str(row["content"] or "")
        g, own, name = self.gk(gid), str(it.get("own") or ""), str(it.get("name") or "群友")
        can_see = bool(g.get("see_videos", True) and self.brain.llm.vision)
        if it.get("covers") and can_see:
            c = await asyncio.wait_for(self._look_cover(it["covers"][0], name, gid, uid=it.get("uid")), 40)
            if c:
                from aigroup.wechat.wxdb import finder_with_cover
                text = finder_with_cover(text, clean_member_text(c, 100))
        if it.get("videos") and can_see and "[视频]" in text:
            v = await asyncio.wait_for(self._look_video(it["videos"][0], name, gid), 45)
            if v:
                text = text.replace("[视频]", f"[视频：{clean_member_text(v, 90)}]", 1)
        vids = []
        if (it.get("links") or "http" in own or "BV" in own) and hasattr(self, "read_links"):
            desc = await self.read_links(own, list(it.get("links") or []))
            if hasattr(getattr(self, "links", None), "take_videos"):
                vids = self.links.take_videos()
            if hasattr(self, "note_article") and hasattr(getattr(self, "links", None), "take_pages"):
                for pg in self.links.take_pages():                               # 42.0 补消息时读到的文章也记一笔
                    self.note_article(gid, int(it["row"]), int(it.get("uid") or 0), name, pg)
            if desc and desc not in text:
                text = f"{text}{self.work_note(gid, own, it.get('links'))} {desc}"
                if self.g.get("remember_web", True) and hasattr(self, "learn_link"):
                    self.learn_link(gid, desc)
        if text != old:
            chatlog.rewrite(self.db, int(it["row"]), text)
            self.db.conn.commit()
        for v in vids:
            if hasattr(self, "watch_video"):               # 一个一个看：一下子补进来好几条时，同时看会把机器占满
                await self.watch_video(gid, v, False, name, mid=it.get("mid"), quiet=True)
        return text != old

    async def _video_frames(self, path: str, width: int = 960) -> list[bytes]:
        """41.0 均匀截 4 帧，每帧单独一张 JPEG（960 宽）。没有 ffmpeg / 截不出来返回空（调用方退回 2×2 拼图）。"""
        ff, fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not ff or not fp:
            return []
        p = await asyncio.create_subprocess_exec(fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(p.communicate(), 15)
        dur = float((out or b"0").decode().strip() or 0)
        if dur <= 0:
            return []
        shots = []
        for frac in (0.1, 0.37, 0.63, 0.9):
            q = await asyncio.create_subprocess_exec(ff, "-v", "error", "-ss", f"{dur * frac:.2f}", "-i", path, "-frames:v", "1",
                                                     "-vf", f"scale='min({width},iw)':-2", "-q:v", "4", "-f", "image2pipe",
                                                     "-vcodec", "mjpeg", "-", stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.DEVNULL)
            jpg, _ = await asyncio.wait_for(q.communicate(), 20)
            if jpg:
                shots.append(jpg)
        return shots

    async def _video_grid(self, path: str) -> bytes:
        ff, fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not ff or not fp:
            return b""
        p = await asyncio.create_subprocess_exec(fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path,
                                                 stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(p.communicate(), 15)
        dur = float((out or b"0").decode().strip() or 0)
        if dur <= 0:
            return b""
        shots = []
        for k, frac in enumerate((0.1, 0.37, 0.63, 0.9)):
            t = dur * frac
            q = await asyncio.create_subprocess_exec(ff, "-v", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
                                                     "-vf", "scale=480:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "-",
                                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            jpg, _ = await asyncio.wait_for(q.communicate(), 20)
            if jpg:
                shots.append((k + 1, jpg, f"{int(t) // 60}:{int(t) % 60:02d}"))
        if not shots:
            return b""
        from aigroup.net import storyboard as sb
        return sb.compose(shots, cols=2, cell_w=480, cell_h=270)

    # ---------------- 群友自己的记录 ----------------
    def member_counts(self, uid: int) -> dict:
        """她这边有他多少东西：照数据清单数（和“删他的时候会删掉多少”是同一把尺子）。"""
        from aigroup.memory.forget import count_person
        n = count_person(self.db, uid)
        prof = self.db.conn.execute("SELECT COUNT(*) FROM qq_people WHERE user_id=? AND profile!=''", (uid,)).fetchone()[0]
        return {"messages": n.get("qq_group_messages", 0), "facts": n.get("qq_facts", 0), "profile": bool(prof), "plans": n.get("qq_plans", 0),
                "images": n.get("qq_images", 0), "files": n.get("qq_files", 0), "articles": n.get("qq_articles", 0)}

    async def records_cmd(self, gid: int, uid: int, name: str, text: str, mid=None) -> bool:
        """/我的记录、/删除我的记录 确认：只管发命令的这个人自己的记录。"""
        if not self.gk(gid).get("member_records_cmd", True):
            return False
        my, de = MY_RX.match(text or ""), DEL_RX.match(text or "")
        if not my and not de:
            return False
        self._record(gid, uid, name, text, mid)
        n = self.member_counts(uid)
        if my:
            more = [f"{n[k]} {unit}" for k, unit in (("plans", "个约定"), ("images", "张图"), ("files", "个文件"), ("articles", "篇文章")) if n[k]]
            reply = (f"{name}：我这边记着你 {n['messages']} 条聊天、{n['facts']} 件和你有关的事" + ("、一段画像" if n["profile"] else "")
                     + "".join(f"、{x}" for x in more) + "。想要一份找管理员导出，想全删就发：/删除我的记录 确认")
        elif not de.group(1):
            reply = ("要删的话发：/删除我的记录 确认。你说过的话、发的图和文件、我记的关于你的事都会删，删了找不回来。"
                     "删不到的有两处：别人说的话、发的图里有你的；备份（自动的过两三周清掉，另存的要管理员手动删）")
        else:
            got = await self.erase_member(uid)
            log.info("群 %s：有人让她删掉自己的记录", gid)
            # 这句回话自己也会记进聊天记录：不写他的名字
            reply = (f"删好了：你说过的 {got.get('qq_group_messages', 0)} 条话、发的图和文件、我记的关于你的事都没了。"
                     "还剩两处：别人说的话、发的图里有你的；备份里的，自动备份过两三周清掉，另存的要管理员手动删")
        from aigroup.onebot import text_seg
        try:
            sid = await self.ob.send_group(gid, [text_seg(reply)], _control=True)
            self._record(gid, self.ob.self_id or 0, self.brain.persona.name, reply, sid, role="assistant")
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：记录命令的回复没发出去：%s", gid, e)
        return True

    # ================= 不在的时候有人叫过她：回来补一句（半夜、掉线、重启） =================
    async def _night_catch_up(self, gid: int, st: GroupState, now: float, wait: float = 0) -> bool:
        night = self.db.get(f"qq_night_{gid}")
        if isinstance(night, dict):                        # 老格式：只记了一个人
            night = [night]
        if not night:
            return False
        # 23.3 微信刚登回来时补消息比“接上”早几秒，那时发不出去（10-24 13:18:05“群消息没发出去：微信没在运行”），
        # 这一句就丢了：先等到能发，没发出去就留着下次再补
        for _ in range(int(wait / 2)):
            if getattr(self.ob, "ready", True):
                break
            await asyncio.sleep(2)
        if not getattr(self.ob, "ready", True):
            log.info("群 %s：微信还没接上，补回先放着", gid)
            return False
        before = self.db.conn.execute("SELECT COALESCE(MAX(id), 0) m FROM qq_group_messages WHERE group_id=? AND role='assistant'",
                                      (gid,)).fetchone()["m"]
        self.db.set(f"qq_night_{gid}", None)
        night = [x for x in night if now - float(x.get("ts") or 0) < 12 * 3600]
        if not night:
            return False
        whos = list(dict.fromkeys(x.get("who") or "有人" for x in night))
        who = "、".join(whos)
        last = night[-1]
        if all(x.get("kind") == "pending" for x in night):
            why = (f"{who}刚才叫你的话你还没回（刚才手机卡了一下）。看聊天记录里他说了什么，直接回应他，"
                   "不用解释为什么慢，也别说“才看到”")
        elif all(x.get("kind") in ("offline", "pending") for x in night):
            busy = ("没顾上看群" if getattr(self.brain.persona, "ai_open", False) else "没看手机（在忙 / 手机没电）")
            why = (f"你刚才有一阵子{busy}，这期间{who}叫过你，你现在才看到。"
                   "看看聊天记录里他们说了什么，回应一下（可以带一句“才看到”之类的，自然一点，别解释为什么不在）")
        else:
            why = (f"昨晚你睡着以后{who}叫过你，你刚醒才看到。回应一下他说的事"
                   "（可以带一句“才看到”之类的，自然一点）")
        ch = [x for x in night if x.get("challenge")]
        if ch:                                             # 31.2 掉线时有人引着她原话质疑：回来第一句先正面回那句
            why += (f"其中{ch[-1].get('who') or '有人'}引着你说过的话在质疑你（「{str(ch[-1].get('text') or '')[:40]}」）："
                    "先正面回那句——要是没核实就说的、或者说错了，第一句就认；别问“哪个”，别说“我再看看”。")
            st.__dict__["admit_ts"] = now
        old_bits = [x for x in night if x.get("kind") == "offline" and now - float(x.get("ts") or now) > 1800]
        if old_bits:                                       # 31.2 半小时以前的旧话：只回在问你的，别补夸奖、起哄
            why += "（半小时以前的旧消息只回在问你事情的那几条；夸你、起哄、接梗的旧话不用回，也别说“才看到 xx 夸我”。）"
        async with st.lock:
            try:
                await self.speak(gid, mentioned=True, owner_spoke=False, trigger=last.get("mid"), who=who, why=why)
            except Exception as e:  # noqa: BLE001
                log.info("群 %s 早上补回失败：%s", gid, e)
        after = self.db.conn.execute("SELECT COALESCE(MAX(id), 0) m FROM qq_group_messages WHERE group_id=? AND role='assistant'",
                                     (gid,)).fetchone()["m"]
        if after == before and not any(x.get("retry") for x in night):
            self.db.set(f"qq_night_{gid}", [{**x, "retry": 1} for x in night])      # 23.3 没发出去：留着，下一轮再补一次
            log.info("群 %s：补回没发出去，留着下次再补", gid)
        return True

    async def notebook_cmd(self, gid, uid: int, name: str, text: str, mid=None) -> bool:
        m = re.match(r"^\s*(?:@\S+\s*)?[/／]小本本\s*(.*)$", str(text or ""))
        if not m or not self.v2(gid):
            return False
        q = m.group(1).strip()
        self._record(gid, uid, name, text, mid)
        nb = list(self.db.get(f"v33_notebook_{gid}") or [])
        hits = [x for x in nb if not q or q in str(x.get("text") or "") or q in str(x.get("who") or "")][-5:]
        from datetime import datetime
        if hits:
            reply = "小本本上记着：\n" + "\n".join(
                f"{datetime.fromtimestamp(float(x['ts']), self.cfg.tz):%m-%d} {x['text']}" for x in hits)
        else:
            reply = f"小本本上还没记{q + '的' if q else ''}事，有啥要记的跟我说“记小本本”"
        from aigroup.onebot import text_seg
        try:
            sid = await self.ob.send_group(gid, [text_seg(reply)])
            self._record(gid, self.ob.self_id or 0, self.brain.persona.name, reply, sid, role="assistant")
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：小本本没发出去：%s", gid, e)
        return True

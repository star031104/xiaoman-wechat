"""42.1 群聊的底座：读最近的聊天记录、认称呼、记一条消息。

这几个小函数谁都要用，以前散在 prompt / speak / checks / ingest 里，记忆、查资料、身份那几块为了用它们得反过来叫说话那边。
挪到这里以后谁叫都算顺着叫；这个文件自己不叫业务模块（要什么由对方给，见 transcript 的 own_lines）。
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime

from aigroup.chat.address import CJK, TAG, content_terms
from aigroup.core import chatlog
from aigroup.core.safety import clean_member_text, clean_name, mask_pii, quote_member
from aigroup.memory import people

log = logging.getLogger("aigroup.group")


# 31.2 她当天说过的“判断 / 押注 / 比分 / 结果”：给统一自检和研究员对着看，别前后矛盾
CLAIM_LINE_RX = re.compile(r"押|看好|稳赢|会赢|能赢|拿下|[0-3]\s*[-:：比]\s*[0-3]|赢了|输了|被.{0,4}(扫|淘汰|翻)|晋级|出局|淘汰|没查到|"
                           r"冠军|第一|最差|最强|我选|我觉得|我倾向|肯定是|就是")


TOPIC_CLOSE_RX = re.compile(r"别(?:再)?提(.{1,8}?)了|别(?:再)?问(.{1,8}?)了|(.{1,8}?)(?:的事)?(?:能)?别(?:再)?提了|不想(?:聊|说|提)(.{1,8})")
# 30.0 “压力很大”单独说只是在倾诉，不是让她别提（29.0 误把它当成“别提了”，会把她上一句的词封 7 天）
CLOSE_ONLY_RX = re.compile(r"别(再)?提了|别(再)?问了|别说了|换个话题|能不能不(说|提|问)|"
                           r"很久以前|好久以前|很久之前|好久之前|过去好久|都过去了|翻旧账")   # 36.2 嫌她翻旧账：她刚说的那件事也封几天


class CommonMixin:
    # ---------------- 记一条 ----------------
    def _record(self, gid: int, uid: int, name: str, text: str, mid=None, role: str = "user",
                to_her: bool = False, reply_to: int | None = None, ts: float | None = None) -> int:
        now = float(ts) if ts else time.time()
        if role == "user" and self.g.get("mask_pii", True):        # 13.0 入库即脱敏（手机号、证件号、卡号、验证码、邮箱）
            text = mask_pii(text)
        row_id = chatlog.add(self.db, gid, uid, name, role, text, now, mid, to_her, reply_to)
        if role == "user":
            people.seen(self.db, uid, gid, name, now, datetime.fromtimestamp(now, self.cfg.tz).hour)
        self.db.conn.commit()
        return row_id

    def heard(self, gid: int, uid: int, text: str, to_her: bool, live: bool = True) -> None:
        """43.0 群友说了一句（已经记进库里）：挨个告诉要听的（chat/layers.HEARD 那张表）。live=False 是补她不在时的消息。"""
        for _, backlog, tell in self.HEARD:
            if live or backlog:
                tell(self, gid, uid, text, to_her)

    # ---------------- 最近的聊天记录 ----------------
    def _rows(self, gid: int, n: int):
        return list(reversed(self.db.conn.execute(
            "SELECT * FROM qq_group_messages WHERE group_id=? ORDER BY id DESC LIMIT ?", (gid, n)).fetchall()))

    def _rows_chunked(self, gid: int, n: int, chunk: int):
        """25.0 分块滑窗（B 站《大肥鱼的权利与能力清单》里“滑动硬截断伤缓存”那条）：
        以前每来一条消息，带给模型的 30 条就整体往后挪一格，聊天记录这段的开头每轮都变，缓存命不中。
        现在从一个“锚点”开始带，每满 chunk 条才把锚点往后挪一次：实际带 n ~ n+chunk-1 条，相邻几轮开头不变。"""
        total = int(self.db.conn.execute("SELECT COUNT(*) c FROM qq_group_messages WHERE group_id=?", (gid,)).fetchone()["c"])
        if total <= n:
            return self._rows(gid, n)
        start = ((total - n) // chunk) * chunk
        return list(self.db.conn.execute("SELECT * FROM qq_group_messages WHERE group_id=? ORDER BY id LIMIT ? OFFSET ?",
                                         (gid, total - start, start)).fetchall())

    def transcript(self, gid: int, n: int | None = None, numbered: bool = False, quoted: bool = True) -> str:
        """群聊记录。numbered：每条前面带编号 #1、#2……（编号 → 消息记在 self._tmap[gid]，大模型说“回 #3”时用）。
        quoted：群友的话用 ‹ › 包起来（Spotlighting），换行等伪造记录的手段在入库时已经洗掉，这里再洗一遍老数据。
        n 不给就是“说话时带的那一段”：她自己以前的话照说话那边给的样子写（own_lines，38.4 别跟着自己学）。"""
        main = n is None
        n = n or int(self.gk(gid)["context_messages"])
        chunk = int(self.gk(gid).get("context_chunk", 15) or 0) if main else 0
        rows = self._rows_chunked(gid, n, chunk) if chunk > 0 else self._rows(gid, n)
        label = self._speaker_labels(gid, rows)
        own = self.own_lines(gid, rows) if main and hasattr(self, "own_lines") else {}
        lines, prev, tmap = [], None, {}
        now_dt = datetime.fromtimestamp(time.time(), self.cfg.tz)
        for i, r in enumerate(rows, 1):
            t = datetime.fromtimestamp(r["ts"], self.cfg.tz)
            if prev and r["ts"] - prev > 3600:                     # 13.0 隔了一小时以上就写出来（以前是 3 小时）
                gap = r["ts"] - prev
                lines.append(f"（……过了 {int(gap / 3600)} 个多小时）" if gap >= 2 * 3600 else "（……过了一个多小时）")
            prev = r["ts"]
            stamp = f"{t:%H:%M}" if t.date() == now_dt.date() else f"{t:%m-%d %H:%M}"   # 不是今天的带上日期
            if r["role"] == "assistant":
                who, content = "你", own.get(int(r["id"]), r["content"])
            else:
                who = label.get(int(r["user_id"] or 0)) or clean_name(r["name"])
                content = clean_member_text(r["content"])
                if quoted:
                    content = quote_member(content)
            age = time.time() - float(r["ts"])
            ago = (f"（{int(age / 3600)} 小时前）" if age >= 2 * 3600 and self.gk(gid).get("check_time_sense", "shadow") != "off"
                   else "")                                       # 22.0 时间感：几个小时前的话别说成“刚才”
            if numbered:
                tmap[i] = {"mid": r["qq_msg_id"], "uid": r["user_id"], "name": r["name"], "role": r["role"],
                           "last": i == len(rows), "id": r["id"], "ts": r["ts"], "content": r["content"]}
                lines.append(f"#{i} [{stamp}] {who}：{content}{ago}")
            else:
                lines.append(f"[{stamp}] {who}：{content}{ago}")
        if rows and time.time() - rows[-1]["ts"] > 30 * 60:              # 最后一条已经是一阵子以前的了：别说成“刚才”
            ago = time.time() - rows[-1]["ts"]
            lines.append(f"（最后这条是 {int(ago / 3600)} 个多小时以前的了）" if ago >= 3600
                         else f"（最后这条是 {int(ago / 60)} 分钟以前的了）")
        if numbered:
            self._tmap[gid] = tmap
        return "\n".join(lines)

    # ---------------- 认称呼 ----------------
    async def group_name(self, gid: int) -> str:
        st = self._st(gid)
        if not st.name:
            try:
                info = await self.ob.call("get_group_info", group_id=gid)
                st.name = str(info.get("group_name") or "")
            except Exception:  # noqa: BLE001
                st.name = ""
        return st.name or str(gid)

    def member_names(self, gid: int) -> list[str]:
        """这个群里群友的名字、外号、称呼（“小王 / 王哥”拆开）。"""
        out: list[str] = []
        for uid, nm in list(self.names(gid).items())[:40]:
            out.append(str(nm))
            p = self.person(int(uid), gid) if str(uid).isdigit() else None
            if p:
                out += [str(a) for a in p.get("aliases") or []]
                out += people.call_names((p.get("profile") or {}).get("称呼"))
        return [w.strip("“”\"' ") for w in dict.fromkeys(out) if 2 <= len(w.strip("“”\"' ")) <= 12]

    def names_of(self, gid: int, uid: int) -> list[str]:
        """这个人在群里的名字、外号、称呼（她点名时会用的）。"""
        out = [str(self.names(gid).get(str(uid)) or "")]
        p = self.person(int(uid), gid) or {}
        out += [str(a) for a in p.get("aliases") or []]
        call = str((p.get("profile") or {}).get("称呼") or "")
        out += [w for w in re.split(r"[；;，,/、（()）\s]+|大家都这么叫|外号", call) if w]
        return [w.strip("“”\"' ") for w in dict.fromkeys(out) if len(w.strip("“”\"' ")) >= 2]

    def names_off(self, gid: int) -> bool:
        """5.0 这个群不叫名字吗：小屋 / 配置里明确设了 call_names 就听设的；没设就看群友自己的习惯——
        最近 300 句里（不算 @），提到群友名字、外号、称呼的不到 4%，就当这个群“平时不喊名字”（call_names_auto）。"""
        from aigroup.core.config import chan_group
        if "call_names" in (self.gover.get(int(gid)) or {}) or "call_names" in (chan_group(self.cfg) or {}):
            return not self.gk(gid).get("call_names", True)
        if not self.gk(gid).get("call_names_auto", True):
            return False
        cache = self.__dict__.setdefault("_names_habit", {})
        hit = cache.get(gid)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        rows = [r["content"] for r in self.db.conn.execute(
            "SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' ORDER BY id DESC LIMIT 300", (gid,))]
        off = False
        if len(rows) >= 150:
            names = [n for n in self.member_names(gid) if len(n) >= 2]
            said = sum(1 for t in rows if any(n in re.sub(r"@\S+|\[回复[^\]]*\]", "", t) for n in names))
            off = said / len(rows) < 0.04
            if off:
                log.info("群 %s：群友之间很少叫名字（%d/%d），她也不叫", gid, said, len(rows))
        cache[gid] = (time.time(), off)
        return off

    def call_name(self, gid: int, uid) -> str:
        """平时怎么叫他：画像里的“称呼”第一个，没有就用群名片（太长、带符号的不叫）。"""
        p = self.person(int(uid), gid) or {}
        call = str((p.get("profile") or {}).get("称呼") or "")
        call = re.split(r"[；;，,/（(、\s]", call)[0].strip("“”\"' ") if call else ""
        if not call:
            call = clean_name(self.names(gid).get(str(uid), ""))
        return call if 1 < len(call) <= 6 and CJK.fullmatch(call) else ""

    def work_note(self, gid: int, text: str, links=None) -> str:
        """45.0 群友发的链接是谁自己做的（画像“作品”一栏）：写在链接后面。没登记的个人小站提一句别去网上查作者。没有返回空。"""
        urls = re.findall(r"https?://[^\s\[\]（）()，。]+", str(text or "")) + [str(x) for x in links or []]
        if not urls:
            return ""
        made = {}
        for r in self.db.conn.execute("SELECT user_id, profile FROM qq_profiles WHERE group_id=? AND profile LIKE '%作品%'", (gid,)):
            try:
                made[int(r["user_id"])] = (json.loads(r["profile"]) or {}).get("作品") or ""
            except (ValueError, AttributeError):
                continue
        for u in urls:
            hit = people.whose(made, u)
            if hit:
                who = self.call_name(gid, hit[0]) or clean_name(self.names(gid).get(str(hit[0]), "")) or "群友"
                return f"（这是{who}自己做的：{hit[1]}）"
        return "（个人搭的小站，没说是谁做的：可能就是他自己做的，想知道就问他一句，别去网上查作者）" if any(map(people.homemade, urls)) else ""

    def _speaker_labels(self, gid: int, rows) -> dict[int, str]:
        """25.0 聊天记录每一行写“称呼（群名片）”：以前只写群名片，她嘴里叫的是称呼，
        两边对不上，10-26 把 A 说的“正常体温”安到了 B 头上。不叫名字的群不写称呼。"""
        if not self.gk(gid).get("speaker_call", True):
            return {}
        try:
            if self.names_off(gid):
                return {}
        except Exception:  # noqa: BLE001
            return {}
        out: dict[int, str] = {}
        for r in rows:
            uid = int(r["user_id"] or 0)
            if r["role"] != "user" or uid <= 0 or uid in out:
                continue
            name = clean_name(r["name"])
            try:
                call = self.call_name(gid, uid)
            except Exception:  # noqa: BLE001
                call = ""
            out[uid] = f"{call}（{name}）" if call and call != name and call not in name else name
        return out

    def _name_terms(self, gid: int) -> set[str]:
        """31.2 群友的名字 / 称呼拆成的两字片段：不算“说的是哪件事”（10-29 19:14 问同一个人两件不相干的事，只撞了他的称呼就被拦）。"""
        out: set[str] = set()
        try:
            names = list(self.names(gid).values())
            for uid in list(self.names(gid).keys()):
                try:
                    names += list(self.names_of(gid, int(uid)))
                except (TypeError, ValueError):
                    pass
        except Exception:  # noqa: BLE001
            return out
        for n in names:
            for run in CJK.findall(str(n or "")):
                out |= {run[i:i + 2] for i in range(len(run) - 1)}
            out |= {w.lower() for w in re.findall(r"[A-Za-z][A-Za-z0-9]{1,11}", str(n or ""))}
        return out

    # ================= 后台出了什么问题（小屋首页的横条） =================
    # 24.0 后台出错要让人知道（10-26 向量接口 401 了一整天，语义召回悄悄退化成只用关键词，没人发现）
    def note_health(self, name: str, msg: str):
        d = dict(self.db.get("health_issues") or {})
        old = d.get(name) or {}
        d[name] = {"msg": str(msg)[:160], "since": old.get("since") or time.time(), "ts": time.time(),
                   "n": int(old.get("n") or 0) + 1}
        self.db.set("health_issues", d)
        if not old:
            log.warning("出问题了（%s）：%s", name, str(msg)[:160])

    def clear_health(self, name: str):
        d = dict(self.db.get("health_issues") or {})
        if name in d:
            log.info("好了（%s）：之前的问题没再出现", name)
            d.pop(name, None)
            self.db.set("health_issues", d)

    def health_issues(self) -> dict:
        return dict(self.db.get("health_issues") or {})

    # ================= 她今天说过的话 =================
    def her_today(self, gid: int | None = None, now=None) -> list[dict]:
        """她今天说过的话（gid 为空：所有群一起，人是同一个）。"""
        now = now or self.brain.now()
        # 30.2 “今天”从早上 5 点算（夜里聊到一两点还是同一天；以前 0 点一过梗和叮嘱就清零，23:50 说过的 0:05 又来一遍）
        h = int(self.gk(gid).get("day_start_hour", 5) if gid is not None else 5)
        start = now.replace(hour=h, minute=0, second=0, microsecond=0)
        if now < start:
            from datetime import timedelta
            start -= timedelta(days=1)
        t0 = start.timestamp()
        q = "SELECT id, ts, group_id, content FROM qq_group_messages WHERE role='assistant' AND ts>=?"
        args: list = [t0]
        if gid is not None:
            q += " AND group_id=?"
            args.append(gid)
        return [dict(r) for r in self.db.conn.execute(q + " ORDER BY id", args).fetchall()]

    def today_lines(self, gid: int | None = None) -> list[str]:
        return [str(r["content"] or "") for r in self.her_today(gid) if r["content"] and not str(r["content"]).startswith("[表情包")]

    def claims_today(self, gid: int, limit: int = 12) -> list[str]:
        """她今天说过的判断 / 押注 / 比分 / 结果（带时间），给统一自检和研究员对着看。"""
        try:
            rows = self.her_today(gid) if hasattr(self, "her_today") else []
        except Exception:  # noqa: BLE001
            return []
        out = []
        for r in rows:
            c = TAG.sub("", str(r["content"] or "")).strip()
            if c and not c.startswith("[") and CLAIM_LINE_RX.search(c):
                out.append(f"{time.strftime('%H:%M', time.localtime(float(r['ts'])))} {c[:60]}")
        return out[-limit:]

    # ================= 谁是管理员 =================
    def is_admin(self, gid: int, uid: int) -> bool:
        admins = set()
        for x in self.gk(gid).get("admins") or []:
            try:
                admins.add(int(x))
            except (TypeError, ValueError):
                pass
        return bool(uid) and (uid == self.owner_id or uid in admins)

    # ================= 群友说过别再提的事 =================
    def closed_topics(self, gid: int, now: float | None = None) -> list[dict]:
        """29.0 群友说过“别提 X 了 / 别问了 / 压力很大”的事：这几天谁都别提（不只是她问过的）。
        10-27 11:39 群友说“别提答辩了好吗我真的慌”，第二天的主动问候也不该再说答辩。每分钟算一次。"""
        now = now or time.time()
        ck = self.__dict__.setdefault("_closed_cache", {})
        hit = ck.get(gid)
        if hit and now - hit[0] < 60:
            return hit[1]
        days = float(self.gk(gid).get("ask_closed_days", 7) or 7)
        out = []
        rows = self.db.conn.execute("SELECT id, ts, user_id, content FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>? "
                                    "AND (content LIKE '%别%' OR content LIKE '%不想%' OR content LIKE '%换个话题%' OR content LIKE '%能不能不%' "
                                    "OR content LIKE '%久%' OR content LIKE '%过去%' OR content LIKE '%旧账%') "
                                    "ORDER BY id DESC LIMIT 40", (gid, now - days * 86400)).fetchall()
        for r in rows:
            t = TAG.sub("", str(r["content"] or ""))
            m = TOPIC_CLOSE_RX.search(t)
            if not m and not CLOSE_ONLY_RX.search(t):
                continue
            topic = (next((g for g in m.groups() if g), "") if m else "").strip("的事 ")
            terms = content_terms(topic) if topic else set()
            if not terms:                                # “别提了 / 压力很大”：说的是她刚说的那件事
                stale = bool(re.search(r"很久|好久|过去|旧账", t))         # 36.2 嫌她翻旧账：她这几句提的那件事都算
                hers = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts<? "
                                            "AND ts>? ORDER BY id DESC LIMIT ?", (gid, r["ts"], r["ts"] - 600, 3 if stale else 1)).fetchall()
                her = hers[-1] if hers else None
                terms = set()
                for h in hers:
                    ts_ = content_terms(str(h["content"] or ""))
                    terms |= (ts_ - self._name_terms(gid)) if stale else set(sorted(ts_, key=lambda w: -len(w))[:3])
                topic = str(her["content"] or "")[:16] if her else ""        # 30.0 只取她那句里最多 3 个词，别一封一大片
            if terms:
                out.append({"ts": float(r["ts"]), "uid": r["user_id"], "topic": topic, "terms": terms})
        ck[gid] = (now, out)
        return out

    def _closed_hit(self, gid: int, text: str, now: float) -> str:
        terms = content_terms(text)
        for c in self.closed_topics(gid, now):
            common = terms & c["terms"]
            if common and (len(common) >= 2 or len(c["terms"]) <= 3):
                who = self.names(gid).get(str(c["uid"]), "群友")
                return f"{who}说过别再提「{c['topic'][:12]}」（{int((now - c['ts']) / 3600)} 小时前）：这几天别再提这件事，换个话题或者不说"
        return ""

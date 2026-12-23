"""42.1 群聊的底座：读最近的聊天记录、认称呼、记一条消息。

这几个小函数谁都要用，以前散在 prompt / speak / checks / ingest 里，记忆、查资料、身份那几块为了用它们得反过来叫说话那边。
挪到这里以后谁叫都算顺着叫；这个文件自己不叫业务模块（要什么由对方给，见 transcript 的 own_lines）。
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime

from aigroup.chat.address import CJK
from aigroup.core import chatlog
from aigroup.core.safety import clean_member_text, clean_name, mask_pii, quote_member
from aigroup.memory import people

log = logging.getLogger("aigroup.group")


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

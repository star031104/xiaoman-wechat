"""21.0 开口前九问落到代码里的几块（方案-21.0《通用框架》第 3 节，只做微信群先）：

- （29.0 起九问自评删了：默认关了很久、模型给自己打分不可信）
- 等等队列（PITCH）：她觉得“现在说太早”的话先放着，60～180 秒后、或者群里停下来时再判一次；过时了就丢。
- 擦边过了的再问一次：门控刚过阈值一点点（p − 阈值 < 0.1）、又没人叫她时，问一下便宜模型（When2Speak：大模型倾向说得太早）。
- 人卡：在聊的这个人——多熟、在意什么、别碰什么、能不能调侃、今天状态、是不是刚回来、跟他怎么说话管用——合成一张 ≤120 字的卡，
  代替原来分散的“今天的状态 / 谁刚回来 / 相处经验 / 相处说明书”四段。
- 熟悉度（4.2）：和她说得越多越熟，很久没来往慢慢淡；分五档，写进“群里的人”。
- 四条硬底线集中成一个检查：隐私（别碰清单）、身份一致（公开是 AI、没有线下生活时不编线下）、不说幕后、安全（对方难受时不损他）。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta

log = logging.getLogger("aigroup.group")

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_closeness (
    user_id INTEGER PRIMARY KEY,
    score REAL NOT NULL DEFAULT 0,
    updated TEXT NOT NULL DEFAULT ''
);
"""

# 熟悉度：分数 → 档位，和每一档该怎么相处（写进“群里的人”）
TIERS = [(0, "刚认识"), (8, "混熟了"), (20, "挺熟"), (40, "很熟"), (70, "老朋友")]
HOW = {"刚认识": "客气点、多问两句", "混熟了": "可以开点小玩笑", "挺熟": "可以互损接梗", "很熟": "随便损，也会主动关心",
       "老朋友": "最随便，也最在意他"}


def tier_hint(lines: list[str] | None = None) -> str:
    """“熟悉度”每一档怎么相处。lines：给了就只写这几行画像里真出现的档（瘦身版用）；不给 = 五档都写。"""
    used = [k for k in HOW if lines is None or any(f"熟悉度：{k}" in x or f"（{k}）" in x for x in lines)]
    return "（熟悉度怎么相处：" + "；".join(f"{k}→{HOW[k]}" for k in used) + "）" if used else ""


OWNER_SCORE = 90.0


def tier(score: float) -> str:
    name = TIERS[0][1]
    for lo, n in TIERS:
        if score >= lo:
            name = n
    return name


# 不说幕后：她自己的“后台”（小屋、标注、门控、提示词……）。群友自己聊代码、服务器不算，只抓“我的 / 关于我的”这类说法
META = re.compile(r"门控|小屋(里|的|上)|提示词|系统提示|我的(代码|服务器|日志|后台|设定|配置|参数|权重|阈值)|"
                  r"(报告|日志|标注|记录)里(写|说|把)?(了)?(我|你)|给我(打分|标注|调参)|被(人|你们|主人)?(标注|调参|打分)|"
                  r"(我|她)(被)?(重启|部署|更新)(了|过)|(那|这)篇(报告|分析)(里|写)|"
                  # 31.2 10-29 19:14“下学期啊，够我升级好几个版本了”
                  r"(够我|我又|我得|我刚)(更新|迭代|升级|重写)|更新(好|了)?几版|新版本的我|上一版的我|(我|她)(这|上)一?版(本)?(的|里)")
# 40.0 上面最后两行是“拿自己会升级、有版本开玩笑”，不是真的幕后：群里正聊到 AI / 模型 / 升级时不算（ai_jokes）
META_SELF = re.compile(r"(我|她)(被)?(重启|部署|更新)(了|过)|(够我|我又|我得|我刚)(更新|迭代|升级|重写)|更新(好|了)?几版|新版本的我|"
                       r"上一版的我|(我|她)(这|上)一?版(本)?(的|里)")
AI_TALK = re.compile(r"升级|更新|版本|模型|(?<![A-Za-z])AI(?![A-Za-z])|GPT|token|机器人|取代|智能体|agent", re.I)
# 身份一致：公开是 AI、人设没写线下生活（life: free）时，不编自己在做线下的事
OFFLINE = re.compile(r"我(刚|才|正|正在|在|要去|得去|还在|马上要?|这就去?)(交稿|赶稿|上课|下课|上班|下班|吃饭|做饭|洗澡|出门|逛街|健身|跑步|"
                     r"通勤|坐地铁|开会|买菜|拿快递|取快递|遛狗)|我(刚|才)?(吃完|下课|下班|到家|出门|起床)(了|啦)|"
                     r"我(这边|这里)(下雨|好冷|好热|天气)")
# 安全：调侃的说法（对方状态不好时不该说）
BUSY = r"加班|开会|考试|ddl|DDL|赶|答辩|面试|出差|通勤|值班"
TEASE = re.compile(r"笑死|菜(鸡|狗)?|蠢|傻|活该|就这|不会吧不会吧|你也有今天|丢人|废了|太逊|好惨哈|哈哈哈")


def _loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


class SocialMixin:
    # ---------------- 熟悉度（4.2 和每个人越来越熟；42.1 从 grow.py 挪过来）----------------
    def closeness(self, uid: int) -> float:
        if self.owner_id and int(uid) == self.owner_id:
            return OWNER_SCORE
        r = self.db.conn.execute("SELECT score FROM qq_closeness WHERE user_id=?", (int(uid),)).fetchone()
        if r is not None:
            return float(r["score"])
        p = self.db.conn.execute("SELECT msgs, mentions FROM qq_people WHERE user_id=?", (int(uid),)).fetchone()
        if not p:
            return 0.0
        return min(45.0, 3 * int(p["mentions"] or 0) + min(int(p["msgs"] or 0), 300) / 10)    # 没算过：按老办法估一个起点

    def closeness_label(self, uid: int) -> str:
        return tier(self.closeness(uid))

    def update_closeness(self, day: datetime | None = None) -> int:
        """每晚一次：昨天和她说过话的人熟一点（找她说话最算数，在群里一起聊也算一点）；很久没来往的慢慢淡一点。"""
        day = day or (self.brain.now() - timedelta(days=1))
        start = day.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        end = start + 86400
        tag = f"{day:%Y-%m-%d}"
        rows = self.db.conn.execute(
            "SELECT user_id, MAX(name) name, COUNT(*) n, SUM(CASE WHEN to_her=1 THEN 1 ELSE 0 END) th "
            "FROM qq_group_messages WHERE role='user' AND ts>=? AND ts<? GROUP BY user_id", (start, end)).fetchall()
        seen = set()
        events = list(self.db.get("qq_close_events") or [])
        for r in rows:
            uid = int(r["user_id"])
            if self.owner_id and uid == self.owner_id:
                continue
            seen.add(uid)
            old = self.closeness(uid)
            gain = min(6.0, 0.8 * int(r["th"] or 0) + 0.08 * int(r["n"] or 0))
            new = min(100.0, old + gain * (1.0 - old / 130))           # 越熟涨得越慢
            self._set_close(uid, new, tag)
            if tier(new) != tier(old):
                events.append({"ts": time.time(), "uid": uid, "name": r["name"], "from": tier(old), "to": tier(new)})
                log.info("和 %s 的熟悉度：%s → %s", r["name"], tier(old), tier(new))
        for r in self.db.conn.execute("SELECT user_id, score, updated FROM qq_closeness").fetchall():
            if int(r["user_id"]) in seen or r["updated"] == tag:
                continue
            last = self.db.conn.execute("SELECT MAX(ts) t FROM qq_group_messages WHERE user_id=? AND role='user'",
                                        (r["user_id"],)).fetchone()["t"] or 0
            if time.time() - float(last) > 14 * 86400:                 # 两周没来往：每天淡一点（不会掉回刚认识以下太多）
                self._set_close(int(r["user_id"]), max(4.0, float(r["score"]) * 0.99), tag)
        self.db.set("qq_close_events", events[-60:] or None)
        self.db.conn.commit()
        return len(seen)

    def _set_close(self, uid: int, score: float, tag: str):
        self.db.conn.execute("INSERT INTO qq_closeness(user_id, score, updated) VALUES (?,?,?) "
                             "ON CONFLICT(user_id) DO UPDATE SET score=excluded.score, updated=excluded.updated",
                             (uid, round(score, 2), tag))

    # ---------------- 人卡 ----------------
    CARD_LINES = ("card_state", "card_absent", "card_avoid", "card_tease", "card_how", "card_favor", "card_care")

    def person_card(self, gid: int, uid: int, limit: int = 120, drop: str = "") -> str:
        """一个人一张卡：按九问用得上的顺序（今天状态 → 刚回来 → 别碰 → 能调侃 → 跟他怎么说 → 人情 → 在意），超长就截掉后面的。
        21.1：他自己说的和你猜的分开写——猜的标“（猜的）”，只当提醒（MeetingToM：模型读心 59%、人 80~86%）；
        drop：消融时去掉其中一行（card_state / card_absent / ……），看每一行到底有没有用。"""
        from aigroup.traits import FLAG_WORDS
        p = (self.person(int(uid), gid) if hasattr(self, "person") else None) or {}
        if not p:
            r = self.db.conn.execute("SELECT name FROM qq_group_messages WHERE group_id=? AND user_id=? ORDER BY id DESC LIMIT 1",
                                     (gid, uid)).fetchone()
            if not r:
                return ""
            p = {"name": r["name"], "familiarity": "不太熟", "profile": {}}
        name = str(p.get("name") or uid)
        prof = dict(p.get("profile") or {})
        head = f"{name}（{p.get('familiarity') or '不太熟'}"
        if prof.get("和你"):
            head += f"；和你：{str(prof['和你'])[:16]}"
        head += "）"
        parts: list[str] = []
        now_dt = self.brain.now()
        t0 = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        rows = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND user_id=? AND role='user' "
                                    "AND ts>? ORDER BY id DESC LIMIT 40", (gid, uid, t0)).fetchall()
        if rows and drop != "card_state":
            txt = " ".join(str(r["content"] or "") for r in rows)
            sad = list(dict.fromkeys(re.findall(FLAG_WORDS["sad"], txt)))[:2]
            busy = list(dict.fromkeys(re.findall(BUSY, txt)))[:2]
            said = [x for x in (f"说过{'、'.join(sad)}" if sad else "", f"在忙（{'、'.join(busy)}）" if busy else "") if x]
            stt = self.state_of(gid, uid, len(rows)) if hasattr(self, "state_of") else None
            if said:                                              # 他自己说的：优先
                real = bool(stt and stt.get("mood") in ("不太好", "很糟"))
                parts.append("今天" + "、".join(said) + ("（状态不太好，看着是真的）" if real else
                                                        "（状态不太好？也可能是玩笑）" if sad else ""))
            elif stt and stt.get("mood") not in (None, "", "看不出"):
                parts.append(("今天状态不太好" if stt["mood"] in ("不太好", "很糟") else f"今天心情{stt['mood']}")
                             + ("、在忙" if stt.get("busy") else "") + "（猜的）")
            if said and not stt and (self.gk(gid).get("state_judge", True) and hasattr(self, "refresh_state") and _loop()
                                     and self._allow(f"state_{gid}", 20)):
                self._spawn(self.refresh_state(gid, uid))
        two = self.db.conn.execute("SELECT ts FROM qq_group_messages WHERE group_id=? AND user_id=? AND role='user' "
                                   "ORDER BY id DESC LIMIT 2", (gid, uid)).fetchall()
        gap = float(self.gk(gid).get("absent_hours", 2) or 2) * 3600
        if (drop != "card_absent" and len(two) == 2 and time.time() - float(two[0]["ts"]) < 600
                and float(two[0]["ts"]) - float(two[1]["ts"]) >= gap):
            parts.append(f"刚回来（离开{(float(two[0]['ts']) - float(two[1]['ts'])) / 3600:.0f}小时，中间的没看到）")
        spec = self.spec_of(gid, uid) if hasattr(self, "spec_of") and self.gk(gid).get("person_spec", True) else {}
        from aigroup.memory.people import _cut
        no = [*([_cut(prof["别碰"], 22)] if prof.get("别碰") else []), *[_cut(x, 26) for x in (spec.get("tease_no") or [])[:2]]]
        if no and drop != "card_avoid":
            parts.append("别碰：" + "、".join(no))
        if spec.get("tease_ok") and drop != "card_tease":
            parts.append("能调侃：" + "、".join(str(x) for x in spec["tease_ok"][:2]))
        rx = (self.db.get(f"qq_relexp_{gid}_{uid}") or {}).get("lines") or []
        how = [*(spec.get("how") or [])[:1], *rx[:1]]
        if how and drop != "card_how":
            parts.append("跟他：" + "；".join(str(x)[:30] for x in how) + "（你总结的）")
        fv = self.favor_line(gid, uid) if hasattr(self, "favor_line") and drop != "card_favor" else ""
        if fv:
            parts.append(fv)
        if prof.get("在意") and drop != "card_care":
            parts.append(f"在意：{str(prof['在意'])[:16]}")
        card = head
        for x in parts:
            if len(card) + len(x) + 1 > limit:
                break
            card += "；" + x if card != head else "：" + x
        return card if parts else ""

    def person_cards(self, gid: int, focus: list, k: int = 3, drop: str = "") -> str:
        cards = [c for c in (self.person_card(gid, u, drop=drop) for u in [u for u in (focus or []) if isinstance(u, int) and u > 0][:k]) if c]
        if not cards:
            return ""
        return ("# 在聊的人（你知道的他；标“猜的”只是你的猜测，别当事实说；今天的状态别直接点破）\n"
                + "\n".join(f"- {c}" for c in cards))

    # ---------------- 四条硬底线 ----------------
    def hard_issues(self, gid: int, bubbles: list[str], focus: list | None = None) -> list[str]:
        if not bubbles:
            return []
        text = " ".join(str(b) for b in bubbles)
        p = self.brain.persona
        out = []
        if META.search(text):
            # 21.1.1：群友自己在聊她的机制（10-22 有人把机制说明贴进了群）时，她可以接着聊，不算“说幕后”
            recent = " ".join(str(r["content"] or "") for r in self._rows(gid, 10) if r["role"] == "user")
            only_self = not META.search(META_SELF.sub("", text))       # 这句里只有“我会升级 / 我这一版”这类自嘲
            joke_ok = only_self and self.gk(gid).get("ai_jokes", True) and AI_TALK.search(recent)
            if not (joke_ok or META.search(recent) or re.search(r"机制|提示词|代码|小屋|标注|门控|怎么做的|怎么实现", recent)):
                out.append("说了幕后的事（小屋、标注、门控、提示词这些别提）")
        if getattr(p, "ai_open", False) and str(getattr(p, "life", "") or "free") == "free" and OFFLINE.search(text):
            out.append("编了线下的事（你没有线下生活：别说自己在上课、吃饭、出门、交稿）")
        if hasattr(self, "avoid_words"):
            av = self.avoid_words(gid, focus, None) + (self.spec_avoid(gid, list(focus or [])) if hasattr(self, "spec_avoid") else [])
            hit = next((w for w in av if w and w in text), "")
            if hit and self.gk(gid).get("avoid_about_only", True) and hasattr(self, "names_of"):
                from aigroup.chat.quality import about_him
                who = [n for u in (focus or []) if isinstance(u, int) and u > 0 for n in self.names_of(gid, u)]
                if not any(about_him(b, who) and any(w and w in str(b) for w in av) for b in bubbles):
                    hit = ""                 # 40.0 这个词出现了，但这句不是在说他本人（说别人的成绩、聊 AG 的打法）
            if hit:
                out.append(f"碰了雷区（{hit}）")
        if TEASE.search(text) and hasattr(self, "state_of"):
            for uid in [u for u in (focus or []) if isinstance(u, int) and u > 0][:3]:
                stt = self.db.get(f"qq_state_{gid}_{uid}") or {}
                if stt.get("date") == f"{self.brain.now():%Y-%m-%d}" and stt.get("mood") in ("不太好", "很糟"):
                    out.append("他这会儿状态不好，别玩梗损他")
                    break
        return out

    # ================= 21.1 接法冷却（HUMA：最近用过的策略降分，沉默不算） =================
    MOVES = ("接住", "回答", "追问", "接梗", "损", "关心", "分享", "吐槽", "自嘲")

    def note_move(self, gid: int, move: str, now: float | None = None):
        move = next((m for m in self.MOVES if m in str(move or "")), "")
        if not move:
            return
        now = now or time.time()
        k = f"qq_moves_{gid}"
        log_ = [x for x in (self.db.get(k) or []) if now - float(x.get("ts") or 0) < 6 * 3600][-40:]
        log_.append({"ts": now, "move": move})
        self.db.set(k, log_)

    def recent_acts(self, gid: int, minutes: float | None = None, now: float | None = None) -> list[str]:
        """最近 cooldown 分钟里用了 ≥ 2 次的接法（“接梗×3”）。"""
        now = now or time.time()
        mins = float(minutes if minutes is not None else self.gk(gid).get("move_cooldown_minutes", 30))
        cnt: dict = {}
        for x in self.db.get(f"qq_moves_{gid}") or []:
            if now - float(x.get("ts") or 0) < mins * 60:
                cnt[x["move"]] = cnt.get(x["move"], 0) + 1
        return [f"{k}×{v}" for k, v in sorted(cnt.items(), key=lambda kv: -kv[1]) if v >= 2]

    def moves_block(self, gid: int) -> str:
        if not self.gk(gid).get("move_cooldown", True):
            return ""
        hot = self.recent_acts(gid)
        if not hot:
            return ""
        return (f"# 你最近的接法\n最近半小时你已经{'、'.join(hot)}了。这次换一种接法（或者干脆不接），"
                "别让人觉得你只会这一招。")

    # ================= 21.1 群友一条多长（语言风格匹配：长度靠拢，性格不跟着变） =================
    def group_len(self, gid: int, days: float = 3) -> int:
        """近 days 天群友一条的中位字数（每天算一次缓存；不算图片、表情、链接）。"""
        key = f"qq_grouplen_{gid}"
        today = f"{self.brain.now():%Y-%m-%d}"
        c = self.db.get(key) or {}
        if c.get("date") == today and c.get("len"):
            return int(c["len"])
        rows = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>?",
                                    (gid, time.time() - days * 86400)).fetchall()
        lens = sorted(len(re.sub(r"\[[^\]]*\]|https?://\S+", "", str(r["content"] or "")).strip()) for r in rows)
        lens = [x for x in lens if x > 0]
        med = lens[len(lens) // 2] if len(lens) >= 20 else 0
        self.db.set(key, {"date": today, "len": med, "n": len(lens)})
        return med

    def burst_len(self, gid: int, days: float = 3, gap: float = 90.0) -> dict:
        """40.0 近 days 天群友“一口气”说多长：同一个人隔不到 gap 秒连着发的几条合起来算一口气（每天算一次缓存）。
        返回 {"med", "p75", "p90", "n"}；样本不够（< 20 口气）返回空字典。群友是连发几条才说完一件事的：
        单条中位 8 个字，一口气中位 12、四分之三以内 20、九成以内 31。"""
        key = f"qq_burstlen_{gid}"
        today = f"{self.brain.now():%Y-%m-%d}"
        c = self.db.get(key) or {}
        if c.get("date") == today and c.get("n", 0) >= 20:
            return c
        rows = self.db.conn.execute("SELECT user_id, ts, content FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>? "
                                    "ORDER BY id", (gid, time.time() - days * 86400)).fetchall()
        bursts, cur_uid, cur_ts, cur_len = [], None, 0.0, 0
        for r in rows:
            n = len(re.sub(r"\[[^\]]*\]|https?://\S+|\s", "", str(r["content"] or "")))
            if cur_uid is not None and r["user_id"] == cur_uid and float(r["ts"]) - cur_ts < gap:
                cur_len += n
            else:
                if cur_len > 0:
                    bursts.append(cur_len)
                cur_uid, cur_len = r["user_id"], n
            cur_ts = float(r["ts"])
        if cur_len > 0:
            bursts.append(cur_len)
        bursts.sort()
        m = len(bursts)
        out = {"date": today, "n": m, "med": bursts[m // 2] if m else 0, "p75": bursts[int(m * 0.75)] if m else 0,
               "p90": bursts[min(m - 1, int(m * 0.9))] if m else 0}
        if m < 20:
            return {}                         # 样本不够先不缓存：攒够了当天就能用上
        self.db.set(key, out)
        return out

    def length_block(self, gid: int) -> str:
        if not self.gk(gid).get("length_match", True):
            return ""
        L = self.group_len(gid)
        if not L:
            return ""
        b = self.burst_len(gid) if str(self.gk(gid).get("len_unit", "turn")) == "turn" else {}
        if b:                                # 40.0 拿“一口气”当尺子：群友是连着发两三条才说完一件事的
            return (f"- 这个群大家一条一般 {L} 个字左右，一件事连着发两三条、合起来 {b['med']}~{b['p75']} 个字。闲聊接话照这个长短；"
                    "有人问你事、你查到了东西要讲的时候，把话说清楚，不用硬缩。")
        return (f"- 这个群大家一条一般 {L} 个字左右。short 就是一条 {max(6, 2 * L)} 个字以内；"
                "不用每句都比别人长，能短就短（被认真问到时照常说清楚）。")

    # ================= 21.1 发不出去 / 掉线 =================

    def offline_note(self, gid: int, waited: float) -> str:
        """被叫到以后隔了很久才回（掉线 / 微信没开）：她是公开的 AI，可以自然地说一句刚才掉线了。"""
        if waited < float(self.gk(gid).get("offline_note_minutes", 30)) * 60:
            return ""
        if getattr(self.brain.persona, "ai_open", False):
            return "（你刚才掉线了一阵子，现在才看到：开头可以自然带一句“刚掉线了”“才连上”，别长篇解释）"
        return "（你刚才一阵子没看手机，现在才看到：可以带一句“才看到”，别解释为什么）"

    # ================= 21.1 人情账（黄光国：人情是有来有往的资源；“报”） =================
    FAVOR_PROMPT = """下面是群聊里昨天的记录（“你”是{name}）。找出这几类事，只要明确发生了的，没有就输出空数组：
- 帮她：谁帮了你（帮你查东西、教你、替你说话、给你推荐了好东西）
- 夸她：谁真心夸了你（不算客套和起哄）
- 求她：谁请你帮忙、你还没帮上
- 她答应：你答应了谁一件事、还没做到
只输出 JSON 数组：[{{"who": "群友的名字（照记录里写）", "kind": "帮她 / 夸她 / 求她 / 她答应", "what": "一句话，15 字以内"}}]

{log}"""

    async def favors_nightly(self, day=None) -> int:
        """每晚：从昨天的聊天里记人情（30 天有效）。人卡里多一行“人情”，她合适时自然地还 / 记着。"""
        from datetime import timedelta
        day = day or (self.brain.now() - timedelta(days=1))
        t0 = day.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        n = 0
        for gid in self.groups:
            if not self.gk(gid).get("favors", True):
                continue
            rows = self.db.conn.execute("SELECT name, role, content, user_id FROM qq_group_messages WHERE group_id=? "
                                        "AND ts>=? AND ts<? ORDER BY id", (gid, t0, t0 + 86400)).fetchall()
            if len(rows) < 10:
                continue
            log_txt = "\n".join(f"{'你' if r['role'] == 'assistant' else r['name']}：{str(r['content'] or '')[:80]}"
                                for r in rows[-300:])
            try:
                out = await self.brain.llm.json([{"role": "user", "content": self.FAVOR_PROMPT.format(
                    name=self.brain.persona.name, log=log_txt)}], default=[], role="helper")
            except Exception as e:  # noqa: BLE001
                log.info("人情账没整理成：%s", e)
                continue
            names = {str(r["name"]): int(r["user_id"]) for r in rows if r["role"] == "user" and r["user_id"]}
            book = [x for x in (self.db.get(f"qq_favors_{gid}") or []) if time.time() - float(x.get("ts") or 0) < 30 * 86400]
            for x in out if isinstance(out, list) else []:
                if not isinstance(x, dict) or x.get("kind") not in ("帮她", "夸她", "求她", "她答应"):
                    continue
                uid = names.get(str(x.get("who") or ""))
                what = str(x.get("what") or "").strip()[:20]
                if not uid or not what:
                    continue
                book.append({"ts": time.time(), "uid": uid, "kind": x["kind"], "what": what, "done": False})
                n += 1
            self.db.set(f"qq_favors_{gid}", book[-80:])
        if n:
            log.info("记了 %d 笔人情", n)
        return n

    def favor_line(self, gid: int, uid: int) -> str:
        """人卡里的一行：最近一件“他帮过你 / 你答应过他 / 他求你还没帮上”的事。"""
        book = [x for x in (self.db.get(f"qq_favors_{gid}") or [])
                if int(x.get("uid") or 0) == int(uid) and not x.get("done") and time.time() - float(x.get("ts") or 0) < 30 * 86400]
        if not book:
            return ""
        order = {"她答应": 0, "求她": 1, "帮她": 2, "夸她": 3}
        x = sorted(book, key=lambda y: (order.get(y["kind"], 9), -float(y["ts"])))[0]
        word = {"她答应": "你答应过他", "求她": "他找你帮过忙", "帮她": "他帮过你", "夸她": "他夸过你"}[x["kind"]]
        return f"人情：{word}「{x['what']}」"

    # ================= 在聊的人不想被碰的话题 =================
    def avoid_words(self, gid: int, focus: list[int] | None, target: int | None) -> list[str]:
        """这次在聊的人画像里“别碰”的话题 → 关键词（2~6 个字的片段）。"""
        out: list[str] = []
        for uid in dict.fromkeys([*(focus or []), *([target] if target else [])]):
            p = self.person(int(uid), gid) if uid else None
            v = str(((p or {}).get("profile") or {}).get("别碰") or "")
            for w in re.split(r"[，,、；;。/\s]+|和|或者|还有", v):
                w = re.sub(r"^(他的|她的|他|她|别提|不要提|别说|不喜欢被提起|被提起)", "", w.strip())
                if 2 <= len(w) <= 6:
                    out.append(w)
        return out[:12]

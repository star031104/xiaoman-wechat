"""收着说：安静期全路不说、拦过的意思不再发、在跟别人说不接、主动额度按时段摊、价格出处、占位话、追问已说的事（原 v352.py）。

35.2 按 11-03 日报 P1～P8 补的几样（都能在小屋里单独关）：

- P1 安静期一律不主动：hush 不只拦接话，提醒、跟进、想念、分享、等等再说也拦，发出前再查一次（小屋手动点的除外）；
  发前检查判过“不说”的那个意思，15 分钟内换个说法、加个称呼也不说（11-03 10:44 被拦 6 秒后在前面加了个称呼照发）
- P2 群里当着别人别叫昵称（偏心的称呼留给想念 @、半夜被叫醒）；表情包也算一条
- P3 写稿那几十秒里她在回的人又说了话：发出前重新看；他已经说了还问“说来听听”（check_ask_told）
- P4 @ 别人 / 回复别人的这一批不接；紧跟别人 @ 的短回应（“好”）算回那个人
- P5 报的价格要有出处（check_price_src）
- P7 只有占位、不带内容的话（check_filler）；查资料先回的那句不再说“手机”
- P8 主动开口额度按时段摊（4 小时最多三分之一），用完了门控日志里写明“额度用完”
"""
from __future__ import annotations

import logging
import math
import re
import time

from aigroup.core.safety import own_words

log = logging.getLogger("aigroup.restraint")

# P7 只有占位、不带内容（“我翻翻看，等我一下”“我翻翻手机哈”“稍等”）
FILLER_RX = re.compile(r"^\s*(好+[，,]?|行+[，,]?|嗯+[，,]?)?(我|让我)?(先|再|去)?(找找|查查|翻翻|搜搜|看看|瞅瞅|找一?下|查一?下|翻一?下|搜一?下|看一?下|问问)"
                       r"(看|手机|哈|啊|呀|哦)?[，,。~～!！]*(等我(一下|一会儿?|下|会儿)?|稍等(一下)?|马上(回来)?)?[哈啊呀哦嘛~～。!！]*\s*$|"
                       r"^\s*(等我(一下|一会儿?|下|会儿)|稍等(一下)?|马上(回来)?)[哈啊呀哦嘛~～。!！，,]*\s*$")
# P3 让对方“说说”：他已经说了还这么问，就是没看到刚进来的话
ASK_TOLD_RX = re.compile(r"说来听听|说说看|展开(说说|讲讲)|细说|快说|别吊(我)?胃口|然后呢|后来呢|咋了|怎么了|啥情况|什么情况|讲讲|"
                         r"(又|是)?(干|做|搞|弄|整)(了)?(啥|什么|嘛)了?|出(啥|什么)事|发生(了)?(啥|什么)")   # 36.4 “这师傅又干啥了”
# P2 问的是群里的人自己（“你们……一般干啥”“大家平时……”）
ASK_HUMANS_RX = re.compile(r"(你们|大家|各位|有没有人).{0,16}(一般|平时|都|通常|会).{0,10}(干啥|干嘛|做什么|干什么|在干|怎么(过|打发)|玩什么|看什么)")
SELF_REPORT_RX = re.compile(r"^\s*(我|俺|本人)(就|一般|平时|都|也|嘛|呢|啊)?")
# P5 价格
CN = "零一二两三四五六七八九十百千万几"
PRICE_RX = re.compile(rf"([0-9.]+|[{CN}]{{1,6}})\s*(块钱?|元|rmb|RMB)|[￥¥]\s*[0-9.]+|"
                      rf"([0-9.]+|[{CN}]{{1,6}})\s*(上下|左右|出头)|([{CN}]{{0,4}}[百千])(?=$|[，,。！!？?~～\s吧啊呀哈的])")
PRICE_CTX = re.compile(r"价|块|元|钱|￥|¥|入手|拿下|便宜|贵|买|下单|双1[12]|旗舰店|链接|页面|优惠|券|性价比|平价|牌子")
SRC_PRICE = re.compile(r"[0-9]+(\.[0-9]+)?\s*(元|块|rmb|RMB|yuan|Yuan|CNY|美元|美金|刀|USD|usd|dollars?)|[￥¥$]\s*[0-9]+|价格?[:：]?\s*[0-9]+")
_COMMA = re.compile(r"(?<=\d)[,，](?=\d{3}(?!\d))")                # 1,260 → 1260
_D = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_values(s: str) -> set[int]:
    """“八十”→{80}、“六七十”→{60, 70}、“两三百”→{200, 300}、“120”→{120}；认不出返回空集。"""
    s = (s or "").strip()
    if re.fullmatch(r"[0-9.]+", s):
        try:
            return {int(float(s))}
        except ValueError:
            return set()
    unit = 1
    for u, v in (("万", 10000), ("千", 1000), ("百", 100), ("十", 10)):
        if s.endswith(u):
            unit, s = v, s[:-1]
            break
    if not s:
        return {unit}
    if all(c in _D for c in s) and len(s) <= 2:
        return {_D[c] * unit for c in s}
    if "十" in s:                                        # 二十五、十五
        a, _, b = s.partition("十")
        if all(c in _D for c in a + b) and len(b) <= 1:
            return {((_D[a] if a else 1) * 10 + (_D[b] if b else 0)) * unit}
    if "百" in s:
        a, _, b = s.partition("百")
        if len(a) == 1 and a in _D:
            rest = cn_values(b) if b else {0}
            return {(_D[a] * 100 + r) * unit for r in rest} if rest else set()
    return set()


def price_mentions(text: str, ctx: str = "") -> list[str]:
    """她话里的价格说法（“六七十块”“三十毫升八十上下”“两三百”“¥99”）。没带“块 / 元”的那种要在她这句或最近聊天里像在聊买东西。"""
    out = []
    shop = bool(PRICE_CTX.search(text or "") or PRICE_CTX.search(ctx or ""))
    for m in PRICE_RX.finditer(text or ""):
        if (m.group(3) or m.group(5)) and not shop:
            continue
        if m.group(1) == "一" and m.group(2) == "块":
            continue            # 40.0 “老城那一块”“这一块”“一块去”说的是地方、一起，不是一块钱（说价钱会写“一块钱”“1 块”）
        out.append(m.group(0).strip())
    return out


def unsourced_prices(text: str, src: str, ctx: str = "") -> list[str]:
    """价格在资料 / 聊天 / 图上的字里都对不上。资料里一个价格都没有 → 她报的全算没出处。"""
    text, src = _COMMA.sub("", str(text or "")), _COMMA.sub("", str(src or ""))
    pm = price_mentions(text, ctx)
    if not pm:
        return []
    have = {int(float(x)) for x in re.findall(r"[0-9]+(?:\.[0-9]+)?", " ".join(m.group(0) for m in SRC_PRICE.finditer(src or "")))}
    bad = []
    for p in pm:
        num = re.sub(r"\s*(块钱?|元|rmb|RMB|上下|左右|出头|[￥¥])\s*", "", p)
        vals = cn_values(num)
        if not have or not vals:
            bad.append(p)
            continue
        if not any(any(abs(v - h) <= max(2, 0.08 * h) for h in have) for v in vals):
            bad.append(p)
    return bad


def is_filler(bubble: str) -> bool:
    t = re.sub(r"\[[^\]]*\]", "", str(bubble or "")).strip()
    return bool(t) and bool(FILLER_RX.match(t))


class RestraintMixin:
    # ---------------- P1 安静期 ----------------

    def preflight(self, gid: int, bubbles: list[str], *, mentioned: bool, manual: bool, now: float | None = None) -> str:
        """发出前最后一道：安静期没叫到她的一律不说。返回不说的原因（"" = 照发）。"""
        if mentioned or manual or not bubbles:
            return ""
        now = now or time.time()
        st = self._st(gid)
        if now - float(st.__dict__.get("admit_ts") or 0) < 120:
            return ""                                    # 被纠正后认错那一句不拦
        if self.gk(gid).get("hush_all_paths", True) and hasattr(self, "hushed"):
            h = self.hushed(gid, now)
            if h:
                return f"安静中（{h}）"
        return ""

    # ---------------- P2 当众别叫昵称 ----------------
    def public_names(self, gid: int, bubbles: list[str], *, must: bool, now: float | None = None) -> list[str]:
        g = self.gk(gid)
        if g.get("fav_name_public", False) or must or not bubbles or not hasattr(self, "fav_name"):
            return bubbles
        pet = self.fav_name(gid)
        if not pet or not any(pet in b for b in bubbles):
            return bubbles
        now = now or time.time()
        fav = self.fav_uid(gid) if hasattr(self, "fav_uid") else 0
        others = self.db.conn.execute("SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND role='user' AND user_id!=? "
                                      "AND ts>?", (gid, fav, now - 600)).fetchone()["n"]
        if not others:                                   # 只有他俩在聊：照叫
            return bubbles
        call = self.call_name(gid, fav) if (fav and hasattr(self, "call_name")) else ""
        out = []
        for b in bubbles:
            b2 = b.replace(pet + "，", call + "，" if call else "").replace(pet, call)
            b2 = re.sub(r"^[，,\s]+", "", b2)
            if b2.strip():
                out.append(b2)
        log.info("群 %s：群里还有别人，「%s」改叫「%s」", gid, pet, call or "（不叫）")
        return out or bubbles

    # ---------------- P3 写稿时又来了话 ----------------
    def late_news(self, gid: int, last_id: int, people: list) -> list[dict]:
        """她开始写以后，她在回的那几个人又说的话。"""
        ids = [int(u) for u in people or [] if isinstance(u, int) and u > 0]
        if not ids or not self.gk(gid).get("late_news_check", True):
            return []
        q = ",".join("?" * len(ids))
        return [dict(r) for r in self.db.conn.execute(
            f"SELECT id, user_id, content, ts FROM qq_group_messages WHERE group_id=? AND role='user' AND id>? AND user_id IN ({q})",
            (gid, int(last_id), *ids)).fetchall()]

    # ---------------- P4 在跟别人说 ----------------
    def note_at(self, gid: int, uid: int, targets: list, now: float | None = None):
        if not targets:
            return
        st = self._st(gid)
        d = {k: v for k, v in st.__dict__.get("last_at", {}).items() if (now or time.time()) - v[1] < 300}
        for t in targets:
            try:
                d[int(t)] = (int(uid), now or time.time())
            except (TypeError, ValueError):
                continue
        st.__dict__["last_at"] = d

    def answers_at(self, gid: int, uid: int, text: str, now: float | None = None) -> bool:
        """他 2 分钟内刚被别人 @，这句又是“好 / 行 / 收到”这种短回应：是在回那个人。"""
        from aigroup.chat.plan import BARE_ANSWER
        if not self.gk(gid).get("at_other_skip", True):
            return False
        hit = self._st(gid).__dict__.get("last_at", {}).get(int(uid))
        if not hit or (now or time.time()) - hit[1] > 120:
            return False
        t = re.sub(r"\[[^\]]*\]", "", str(text or "")).strip()
        return bool(t) and (bool(BARE_ANSWER.match(t)) or len(t) <= 3)

    def to_others(self, gid: int, texts: list) -> bool:
        """这一批每条都是 @ 别人 / 回复别人的。"""
        if not texts or not self.gk(gid).get("at_other_skip", True):
            return False
        metas = [t[3] if len(t) > 3 and isinstance(t[3], dict) else {} for t in texts]
        return all(m.get("at_other") or m.get("reply_other") for m in metas)

    # ---------------- P8 主动额度按时段摊 ----------------
    def budget_left(self, gid: int, now: float | None = None) -> str:
        """主动开口额度用完了返回原因（写进门控日志），没用完返回 ""。"""
        g = self.gk(gid)
        cap = int(g.get("unprompted_per_day", 0) or 0)
        if not cap:
            return ""
        used = self.unprompted_today(gid) if hasattr(self, "unprompted_today") else 0
        if used >= cap:
            return f"当天主动额度用完（{used}/{cap}）"
        hrs = float(g.get("unprompted_window_hours", 4) or 0)
        share = float(g.get("unprompted_window_share", 0.34) or 0)
        if str(g.get("budget_mode", "day")) == "day":
            return ""                        # 40.0 只看当天总额度，不再按时段摊
        if hrs > 0 and 0 < share < 1:
            now = now or time.time()
            lim = max(1, math.ceil(cap * share))
            n = int(self.db.conn.execute("SELECT COUNT(*) n FROM qq_reply_effect WHERE group_id=? AND mentioned=0 AND ts>=?",
                                         (gid, now - hrs * 3600)).fetchone()["n"])
            if n >= lim:
                return f"这 {hrs:g} 小时主动额度用完（{n}/{lim}）"
        return ""

    def budget_soft(self, gid: int, reason: str, *, p: float, thr: float, guess: str = "", now: float | None = None) -> str:
        """39.0 软额度：只是这个时段的份额用完了（当天的总额度还没到），这一刻又很想说（p 比阈值高 budget_soft_margin，
        或者多半在冲她说）：每个时段再放行 budget_soft_extra 句。当天的总额度（unprompted_per_day）照样是硬的。
        返回放行的理由（写进门控日志）；不放行返回 ""。budget_mode=hard 时和 38.x 一样不放。"""
        g = self.gk(gid)
        if str(g.get("budget_mode", "day")) != "soft" or not str(reason).startswith("这 "):
            return ""
        n = int(g.get("budget_soft_extra", 1) or 0)
        strong = bool(guess) or p >= thr + float(g.get("budget_soft_margin", 0.2) or 0)
        if n <= 0 or not strong:
            return ""
        now = now or time.time()
        hrs = float(g.get("unprompted_window_hours", 4) or 4)
        st = self._st(gid)
        used = [x for x in st.__dict__.get("budget_soft", []) if now - x < hrs * 3600]
        if len(used) >= n:
            st.__dict__["budget_soft"] = used
            return ""
        st.__dict__["budget_soft"] = used + [now]
        return f"额度软放行：{reason}，但这句很想说（{p:.2f} / 阈值 {thr:.2f}{'，多半冲她说的' if guess else ''}）"

    def ask_free_ok(self, gid: int, now: float | None = None) -> bool:
        """38.6 主动额度用完时，有人在问大家 / 接着她的话问她：每个时段（unprompted_window_hours）还能额外接 budget_ask_free 句。
        12-06～12-12 她因为额度没接的“你们觉得带鱼煎还是做汤”“哪个颜色好看”“有啥推荐的吗”都是这种。"""
        g = self.gk(gid)
        n = int(g.get("budget_ask_free", 1) or 0)
        if n <= 0:
            return False
        now = now or time.time()
        hrs = float(g.get("unprompted_window_hours", 4) or 4)
        st = self._st(gid)
        used = [x for x in st.__dict__.get("ask_free", []) if now - x < hrs * 3600]
        st.__dict__["ask_free"] = used
        if len(used) >= n:
            return False
        used.append(now)
        return True

    # ---------------- 发前检查（规则） ----------------
    def _price_src(self, gid: int, text: str, web: str) -> str:
        src = (web or "") + "\n" + " ".join(str(r["content"] or "") for r in self._rows(gid, 30))
        ctx = " ".join(str(r["content"] or "") for r in self._rows(gid, 6) if r["role"] == "user")
        bad = unsourced_prices(text, src, ctx)
        if bad and web:                                  # 43.0 打开的文件、查到的资料里有一模一样的数：表格里的单价常常不带“元”（一个数都没有的照旧拦）
            seen = {x for x in re.findall(r"\d+(?:\.\d+)?", _COMMA.sub("", web))}
            bad = [p for p in bad if not (set(re.findall(r"\d+(?:\.\d+)?", _COMMA.sub("", p))) & seen)]
        if not bad:
            return ""
        return (f"价格「{'、'.join(bad[:3])}」查到的资料、图上的字、聊天里都没有：别报具体价格，"
                "说“价格以页面为准 / 你点进去看下现价”，或者只说贵不贵")

    def _ask_told(self, gid: int, text: str, target_uid, mentioned: bool, now: float) -> str:
        from aigroup.chat.checks import DROP
        t = re.sub(r"\[[^\]]*\]", "", text or "")
        if not ASK_TOLD_RX.search(t) or len(t) > 24:
            return ""
        rows = [r for r in self._rows(gid, 8)]
        her = max([float(r["ts"]) for r in rows if r["role"] == "assistant"] or [0.0])
        uid = target_uid
        if uid is None:
            us = [r for r in rows if r["role"] == "user"]
            uid = int(us[-1]["user_id"]) if us else None
        if uid is None:
            return ""
        mine = [r for r in rows if r["role"] == "user" and int(r["user_id"] or 0) == int(uid)
                and float(r["ts"]) > her and now - float(r["ts"]) < 300]
        if len(mine) < 2:
            return ""
        body = [re.sub(r"\[[^\]]*\]", "", str(r["content"] or "")).strip() for r in mine[1:]]
        if sum(len(b) for b in body) < 6:
            return ""
        told = "」「".join(b[:16] for b in body[-2:])
        return (("" if mentioned else DROP) + f"他已经接着说了「{told}」：别再让他“说说 / 然后呢”，直接接他说的")

    def _filler(self, gid: int, bubbles: list, mentioned: bool) -> str:
        from aigroup.chat.checks import DROP
        parts = [str(p) for p in bubbles or [] if str(p).strip() and not str(p).startswith("[表情包")]
        if not parts or not all(is_filler(p) for p in parts):
            return ""
        if mentioned:
            return "只说了“等我一下 / 我找找看”，没内容：直接回答他问的，知道多少说多少，不知道就直说"
        return f"{DROP}只有“等我一下 / 我找找看”这种占位话，没内容：没人叫你就不说"

    def _ask_humans(self, gid: int, text: str, target_row: dict | None, mentioned: bool) -> str:
        from aigroup.chat.checks import DROP
        if mentioned:
            return ""
        q = str((target_row or {}).get("content") or "")
        if not q:
            us = [r for r in self._rows(gid, 4) if r["role"] == "user"]
            q = str(us[-1]["content"] or "") if us else ""
        if "你" in re.sub(r"你们", "", q) or not ASK_HUMANS_RX.search(q):
            return ""
        if not SELF_REPORT_RX.match(re.sub(r"\[[^\]]*\]", "", text or "")):
            return ""
        return f"{DROP}他问的是群里的人自己平时怎么样（“{q[:20]}”），没叫你：别拿自己当答案抢着答"

    # ================= 被嫌就安静、一句话调话量、别占太多（43.0 从 social.py 挪来：都是“现在该不该说”） =================
    QUIET = re.compile(r"(少说(点|几句|两句)|安静(点|会儿|一会)|闭嘴|别说了|别插嘴|话(好|太|真)多|太吵|消停|别刷屏|"
                       r"(回答|回|说)了?(两|三)(次|遍)|说两遍|又说一遍|别抢|别接话|"
                       r"(这个)?话题跳过|跳过了|换个话题|别聊这个|别(再)?提.{1,6}了好(吗|不好|嘛)?|"
                       r"小?嘴巴?.{0,3}闭(起来|上|住)|(把|你)嘴闭|嘴给?我?闭)")      # 35.2 11-03“你的嘴 先闭上”      # 31.2 “别提答辩了好吗我真的慌”              # 23.2 “行了行了话题跳过”
    # 23.1 嫌她 / 看不懂她：她说完 60 秒内有人回这些，10 分钟里两次就先安静会儿
    HUH = re.compile(r"^[？?]{1,4}$|^[？?]?何意味|^啥意思|^什么鬼|你为什么|你在说啥|你在干嘛|答非所问|我求你了|求求你|"
                     r"我问你|一天问|天天问|每天都要问|又问|话题跳过|跳过了|换个话题|"
                     r"催命鬼|听君一席话.{0,2}如听一席话|说了等于没说|废话文学|"
                     r"^神了[.。…]+|^(你)?还发表情包?|^[^\s，,。]{1,3}(啥|什么)[？?]*$|"
                     r"别太荒谬|^这不是.{1,6}[吗嘛][？?]*$|你说我知不知道|太皮了|管管你|控制你|学了(些|点)啥|高情商|^[^\s，,。]{1,6}是什么[？?]*$")   # 35.2 11-03“神了……”“还发表情包”“部署啥”（只在她说完 60 秒内算）                # 31.2 10-27 确认不满里 hush 认不出的       # 23.2 “这是门票吗我问你”“一天问八百遍谁受得了”
    SELF_HUSH = re.compile(r"闭嘴|闭麦|不说了|少说两句|我先不说|潜水了|安静了")

    def hush(self, gid: int, why: str, minutes: float | None = None, now: float | None = None):
        now = now or time.time()
        m = float(self.gk(gid).get("hush_minutes", 10) if minutes is None else minutes)
        if m <= 0:
            return
        self.db.set(f"qq_hush_{gid}", {"until": now + m * 60, "why": why[:30], "ts": now})
        log.info("群 %s：先安静 %d 分钟（%s），只回叫到她的", gid, m, why)
        try:
            from aigroup.eval.metrics import log_event
            log_event(self.db, gid, "hush", why[:30], ts=now)       # 39.0 主指标里的“被嫌”从这里看
        except Exception as e:  # noqa: BLE001
            log.debug("记安静期事件没成：%s", e)

    def hushed(self, gid: int, now: float | None = None) -> str:
        d = self.db.get(f"qq_hush_{gid}") or {}
        return str(d.get("why") or "有人嫌话多") if float(d.get("until") or 0) > (now or time.time()) else ""

    def huh_signal(self, gid: int, uid: int, text: str, now: float | None = None, raw: str = "") -> bool:
        """群友在她说完 60 秒内回了“？”“你为什么……”：记一次；10 分钟里两次（或者一句就是“你为什么说两遍啊”这种）→ 安静。"""
        if not self.gk(gid).get("hush_minutes", 10):
            return False
        t = re.sub(r"\[[^\]]*\]\s*", "", str(text or "")).strip()
        now = now or time.time()
        st = self._st(gid)
        echo = bool(t) and self.echoes_her(gid, t, now)
        j = ""
        if t and len(t) <= 4 and hasattr(self, "_rows"):         # 36.0 拆成几条发的“小嘴巴”“闭起来”拼起来认
            from aigroup.chat.room import joined_short
            j = joined_short(self._rows(gid, 8), uid, now)
            if not j.endswith(t):
                j += t
        quiet = bool(t and (self.QUIET.search(t) or (j and self.QUIET.search(j))))
        if not t or not (self.HUH.search(t) or echo or quiet):
            return False
        if not st.last_reply_ts or now - st.last_reply_ts > (180 if quiet else 60):
            return False
        if (not quiet and not echo and hasattr(self, "_weak_huh_for_her") and hasattr(self, "_rows")
                and not self._weak_huh_for_her(self._rows(gid, 12), int(uid or 0), str(raw or ""), t, now, recorded=False)):
            return False                    # 38.6 回别人的、别人插过话以后的、他自己上一句后半截的“？”：不是嫌她
        sig = [x for x in st.__dict__.setdefault("huh", []) if now - x < 600] + [now]
        st.huh = sig
        if len(sig) >= 2 or quiet or echo:
            self.hush(gid, f"{t[:12]}", now=now)
            return True
        return False

    def echoes_her(self, gid: int, text: str, now: float | None = None) -> bool:
        """31.2 群友 1 分钟内把她刚说的话原样复读一遍（10-29 17:59“这锅闻着真香，我也想吃”被原样复读）：是在嘲她套话，当嫌她处理。"""
        if not self.gk(gid).get("hush_echo", True):
            return False
        norm = re.sub(r"[\s，,。.！!？?~～…]", "", str(text or ""))
        if len(norm) < 5:
            return False
        now = now or time.time()
        row = self.db.conn.execute("SELECT ts, content FROM qq_group_messages WHERE group_id=? AND role='assistant' "
                                   "ORDER BY id DESC LIMIT 1", (gid,)).fetchone()
        if not row or now - float(row["ts"]) > 60:
            return False
        return re.sub(r"[\s，,。.！!？?~～…]", "", re.sub(r"\[[^\]]*\]", "", str(row["content"] or ""))) == norm

    MORE = re.compile(r"(多说(点|几句|两句)|怎么不说话|出来说(句)?话|冒个泡|别潜水|活跃(点|一下))")

    def talk_control(self, gid: int, uid: int, text: str, to_her: bool, now: float | None = None) -> str:
        """有人冲她说“少说点 / 多说点”：接下来 3 小时（群主说的到明早）话痨度 ×0.5 / ×1.5。返回给她的一句提示。"""
        if not to_her or not self.gk(gid).get("talk_control", True):
            return ""
        t = own_words(text)                     # 45.0 只认他自己打的字：网页正文、引用的她的话里有“闭嘴”不算
        mult = 0.5 if self.QUIET.search(t) else (1.5 if self.MORE.search(t) else 0)
        if not mult:
            return ""
        now = now or time.time()
        hours = float(self.gk(gid).get("talk_control_hours", 3))
        until = now + hours * 3600
        if uid == getattr(self, "owner_id", None):
            nd = self.brain.now()
            from datetime import timedelta
            tomorrow = (nd + timedelta(days=1)).replace(hour=6, minute=0, second=0, microsecond=0)
            until = max(until, tomorrow.timestamp())
        self.db.set(f"qq_talkmult_{gid}", {"mult": mult, "until": until, "by": uid, "ts": now})
        log.info("群 %s：有人让她%s（×%.1f，到 %s）", gid, "少说点" if mult < 1 else "多说点", mult,
                 time.strftime("%H:%M", time.localtime(until)))
        return ("（他让你少说点。你接下来确实会少说：回一句很短的认了就行，比如“行我闭麦”，别解释、别委屈）" if mult < 1 else
                "（他让你多说点。回一句短的，接下来会多参与一些，但别一下子刷屏）")

    def talk_mult(self, gid: int, now: float | None = None) -> float:
        d = self.db.get(f"qq_talkmult_{gid}") or {}
        return float(d.get("mult") or 1.0) if float(d.get("until") or 0) > (now or time.time()) else 1.0

    def share_info(self, gid: int, days: float = 3) -> dict:
        """她的消息份额 vs 活跃群友的平均份额（活跃 = 这几天说过 ≥ 10 条）。"""
        rows = self.db.conn.execute("SELECT role, IFNULL(user_id,0) u, COUNT(*) n FROM qq_group_messages WHERE group_id=? "
                                    "AND ts>? GROUP BY role, u", (gid, time.time() - days * 86400)).fetchall()
        total = sum(int(r["n"]) for r in rows)
        her = sum(int(r["n"]) for r in rows if r["role"] == "assistant")
        active = [int(r["n"]) for r in rows if r["role"] == "user" and int(r["n"]) >= 10]
        if not total or not active:
            return {"share": 0.0, "fair": 0.0, "ratio": 0.0, "active": len(active)}
        fair = 1.0 / (len(active) + 1)
        share = her / total
        return {"share": round(share, 3), "fair": round(fair, 3), "ratio": round(share / fair, 2), "active": len(active)}

    def share_factor(self, gid: int) -> float:
        """份额超了目标（平均份额 × share_target）就按比例收紧话痨度（只收紧，最低 0.4）。"""
        tgt = float(self.gk(gid).get("share_target", 0.8) or 0)
        if tgt <= 0:
            return 1.0
        k = f"qq_share_{gid}"
        c = self.db.get(k) or {}
        if time.time() - float(c.get("ts") or 0) > 600:
            c = {"ts": time.time(), **self.share_info(gid)}
            self.db.set(k, c)
        r = float(c.get("ratio") or 0)
        return max(0.4, min(1.0, tgt / r)) if r > tgt else 1.0

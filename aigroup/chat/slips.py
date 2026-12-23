"""36.6 读错局面、话多的几类毛病（以前只靠统一自检，回放里自检常认不出；都能在小屋里单独关）。

两个检查名：
- social_slip（读错人 / 读错情绪）
  1 截图当成发图的人自己说的：群友转来一张聊天截图，她说“自己发问候自己问啥意思”（11-07）
  2 被叫闭嘴还回嘴：“你闭嘴”→“哎哟，这就急眼了”（11-07）
  3 笑着说的读成气：“哈哈直接放假了”→“最气人”（11-10）
  4 不接他说的事、挑他拼写顶他：“oldtwon 都没拼对还嫌人家不好逛”（11-06）
  5 好消息揽功：“买了已经”→“这回听劝，我记一笔”（11-10）
- overtalk（没由头、话多）
  6 没人在聊、主动报比分 / 新闻（11-07 群里 3 小时没人说话，她报“JDG 4:2 WB”）
  7 突然 @ 一个没在聊的人（11-07 大家在聊立冬群发，她 @ 阿杰“明天两场都给我顶住”）
  8 话题已经往下走了，回头只点评那张图（11-07 阿杰晒火锅，两个人问了他别的，她只说“漏勺里那几片看着嫩”）
  9 3 分钟里已经说了 3 条以上，又把刚说过的判断 / 比分说一遍（11-07“GEN 3:1”说两遍，3 分钟 5 条）
"""
from __future__ import annotations

import re
import time
from difflib import SequenceMatcher

from aigroup.chat.address import CJK, TAG
from aigroup.memory.promises import DONE_RX, found_something, is_bare_promise

SHOT_IMG = re.compile(r"\[图片[：:][^\]]*(截图|聊天记录|对话|朋友圈|微博|帖子|评论区|群聊)")
SHOT_OWN = re.compile(r"自己(发|写|问|说|群发)|你(自己)?(发的|写的|说的|群发)|你给.{0,6}发|你还(发|写)")
QUIET_AT_HER = re.compile(r"闭嘴|别说了|少说(点|几句|两句)|安静(点|会儿)|别插嘴|话(好|太|真)多|太吵|消停|住口|你先别说|别吵|"
                          r"催命鬼|太皮了|学了(些|点)啥|这ai|这个ai")
ADMIT = re.compile(r"^(好|行|嗯|收到|ok|OK|闭麦|我闭麦|不说了|我不说了|我少说|少说点|抱歉|对不起|错了|我错了|是我|知道了|"
                   r"好的|好吧|行吧)")
LAUGH = re.compile(r"哈哈|h{3,}|笑死|xswl|笑不活|绷不住|没绷住|233|😂|🤣|\[(捂脸|破涕为笑|笑哭|偷笑|呲牙)\]|乐死", re.I)
NEG_READ = re.compile(r"(最|真|太|好|也太)?(气人|气死|惨|窝火|憋屈|崩溃|破防|难受|心疼|郁闷|委屈)")
NITPICK = re.compile(r"没拼对|拼错|拼写|错别字|(字|名字|单词)(都)?(写|打|拼)错|不会拼|(写|打)错(字|了)")
GOOD_NEWS = re.compile(r"买了|拿到了?|考过|过了|上岸|中了|赢了|成功|搞定|录取|收到了|到手|下单了|offer|涨薪|升职", re.I)
SELF_CREDIT = re.compile(r"听劝|听我的|我说对|我就说|我说什么来着|多亏我|还得是我|没白说|我记一笔|算我|我功劳|我推荐的|"
                         r"我的眼光|不愧是我|看吧我说")
NEWS = re.compile(r"\d+\s*[:：比-]\s*\d+|连胜|夺冠|冠军|决赛|晋级|淘汰|官宣|爆料|转会|首发|赛程|开赛|比分")
SCORE = re.compile(r"(\d+)\s*[:：比-]\s*(\d+)")
AT_NAME = re.compile(r"\[@([^\]]{1,16})\]|@(\S{1,12})")
IMG = re.compile(r"\[(图片|视频|位置|分享)[^\]]*\]")


def _plain(t: str) -> str:
    return re.sub(r"\[[^\]]*\]", " ", str(t or "")).strip()


FAKE_PAST_RX = re.compile(r"我(们)?(上学|读书|念书|上大学|读大学|上高中|读高中|上初中|上小学)(那会儿?|那时候?|的时候|那阵子?)|"
                          r"我(们)?(小时候|当年|年轻(的)?时候|那个年代|那一届|以前上学|以前读书)|"
                          r"我(们)?那(会儿?|时候?)(上学|读书|念书)|想当年我|我(的)?(高中|初中|小学|大学)(那会儿?|时候|同学|老师|班主任)")
UNCLEAR_RX = re.compile(r"看不清|缩略图|模糊|字迹模糊|看不出|没有清晰|没下完|没加载出来|只看了封面")
IMG_RX = re.compile(r"^\s*(\[回复[^\]]*\]\s*)?\[(图片|视频)[：:]")
LATIN_RX = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9\-]{1,15}(?![A-Za-z0-9])")
BRAND_CN_RX = re.compile(r"([一-鿿]{2,6})(牌|家的|款|系列|型号)")
BRAND_CLAIM = r"(就是|应该是|是不是|估计是|看着像|像是|一看就是|这是|那是|这款是|那款是|用的是|用的)"
LATIN_OK = {"ok", "hh", "hhh", "ai", "app", "vs", "pk", "mvp", "bug", "emo", "ip", "id", "qq", "wx", "pdf", "ppt", "url"}


def longest_common(a: str, b: str) -> str:
    sm = SequenceMatcher(None, a, b, autojunk=False)
    m = sm.find_longest_match(0, len(a), 0, len(b))
    return a[m.a:m.a + m.size]


def _strip_quotes(t: str) -> str:
    return re.sub(r"[“\"「『][^”\"」』]{0,60}[”\"」』]", "", t)


class SlipsMixin:
    def _recent(self, gid: int, seconds: float, now: float, role: str | None = None) -> list:
        q = "SELECT * FROM qq_group_messages WHERE group_id=? AND ts>?" + (" AND role=?" if role else "") + " ORDER BY id"
        args = (gid, now - seconds) + ((role,) if role else ())
        return [dict(r) for r in self.db.conn.execute(q, args).fetchall()]

    # ================= social_slip =================
    def _social_slip(self, gid: int, text: str, target_uid, target_row: dict | None, mentioned: bool,
                     now: float | None = None) -> str:
        from aigroup.chat.checks import DROP
        now = now or time.time()
        g = self.gk(gid)
        body = _plain(text)
        users = self._recent(gid, 600, now, "user")
        tgt = [r for r in users if target_uid and int(r["user_id"] or 0) == int(target_uid)]
        # 1 截图当成他自己说的
        if SHOT_OWN.search(body):
            pool = tgt or users
            if any(SHOT_IMG.search(str(r["content"] or "")) for r in pool if now - float(r["ts"]) < 300):
                return ("他发的是一张截图（别人发给他 / 转来的），里面的话不是他自己说的：别当成他发的去损他；"
                        "想接就问一句“这谁发你的”，或者接截图里那件事")
        # 2 被叫闭嘴还回嘴
        last2 = [r for r in users if now - float(r["ts"]) < 120]
        if last2 and g.get("slip_hush_talkback", True):
            hs = [r for r in last2 if QUIET_AT_HER.search(_plain(r["content"])) and "你们" not in str(r["content"] or "")]
            her = self._recent(gid, 300, now, "assistant")
            if hs and her and float(her[-1]["ts"]) < float(hs[-1]["ts"]) and not ADMIT.match(body):
                return (DROP + f"他刚叫你闭嘴 / 嫌你（「{_plain(hs[-1]['content'])[:10]}」）：不回嘴、不逗他；"
                        "要说只说一句认了的（“行，我闭麦”），不说最好")
        # 3 笑着说的读成气 / 惨
        if tgt and NEG_READ.search(body) and not re.search(r"别|不(气|惨)|没(那么)?(气|惨)", body):
            mine = [str(r["content"] or "") for r in tgt if now - float(r["ts"]) < 120]
            if any(LAUGH.search(x) for x in mine) and not any(NEG_READ.search(_plain(x)) for x in mine):
                return "他是笑着说的（带“哈哈 / 笑死”），你把他的事说成“气人 / 惨”：跟着乐，别替他难受，也别补他没说的细节"
        # 4 挑拼写顶人
        if NITPICK.search(body):
            q = " ".join(_plain(r["content"]) for r in (tgt or users[-3:]))
            if not re.search(r"怎么(拼|写)|拼写|错别字|是不是写错|对吗", q):
                return "他在说那件事，你挑他拼写 / 错字去顶他：接他说的事（好不好玩、怎么样），别挑字眼"
        # 5 好消息揽功
        if SELF_CREDIT.search(body):
            mine = [_plain(r["content"]) for r in (tgt or users[-2:]) if now - float(r["ts"]) < 600]
            if any(GOOD_NEWS.search(x) for x in mine):
                return "他说的是他自己的好消息：夸他、问他（好用吗 / 怎么样），别把功劳揽到自己身上（“听劝”“我说对了吧”）"
        return ""

    # ================= overtalk =================
    def _overtalk(self, gid: int, text: str, target_uid, target_row: dict | None, mentioned: bool,
                  now: float | None = None, web: str = "") -> str:
        from aigroup.chat.address import content_terms
        from aigroup.chat.checks import DROP
        now = now or time.time()
        body = _plain(text)
        names = self._name_terms(gid) if hasattr(self, "_name_terms") else set()
        terms = content_terms(body) - names
        her = self._recent(gid, 600, now, "assistant")
        # 9 3 分钟里已经说了 3 条以上，又把刚说过的判断 / 比分说一遍（被叫到也算）
        her3 = [r for r in her if now - float(r["ts"]) < 180]
        if len(her3) >= 3:
            sc = {m.group(1) + ":" + m.group(2) for m in SCORE.finditer(body)}
            for r in her:
                old = _plain(r["content"])
                osc = {m.group(1) + ":" + m.group(2) for m in SCORE.finditer(old)}
                common = terms & (content_terms(old) - names)
                if (sc and sc & osc) or (len(common) >= 3 and len(common) >= 0.5 * max(1, len(terms))):
                    return (DROP + f"这 3 分钟你已经说了 {len(her3)} 条，「{old[:16]}」刚说过：别再说一遍；"
                            "他接着问就补一点新的，没有就不说")
        if mentioned:
            return ""
        users = self._recent(gid, 6 * 3600, now, "user")
        recent_txt = " ".join(_plain(r["content"]) for r in users)
        # 6 没人在聊、主动报比分 / 新闻（有人刚问过她、或者她这次是查了资料来答的，不算）
        asked = any(("@你" in str(r["content"] or "") or "[回复你" in str(r["content"] or "")
                     or re.search(r"[?？吗呢]|几(点|比)|谁|啥|什么|怎么", _plain(r["content"])))
                    for r in users if now - float(r["ts"]) < 600)
        if NEWS.search(body) and not web and not asked and not (
                target_row and target_row.get("role") == "user" and now - float(target_row.get("ts") or 0) < 600):
            if terms and not (terms & (content_terms(recent_txt) - names)):
                return DROP + "这几个小时群里没人聊这件事、也没人问你：别主动报比分 / 新闻；有人提起再说"
        # 7 突然 @ 一个没在聊的人
        ats = [a or b for a, b in AT_NAME.findall(text or "")]
        if ats:
            live = {str(r["name"] or "") for r in users if now - float(r["ts"]) < 900}
            last10 = " ".join(_plain(r["content"]) for r in users[-10:])
            for a in ats:
                a = a.strip()
                if a and not any(a in n or n in a for n in live if n) and not ((terms - {a}) & content_terms(last10)):
                    return DROP + f"{a} 这一刻没在聊，大家也没在说这件事：别突然 @ 他起个新话题"
        # 8 话题已经往下走了，回头只点评那张图
        if target_row and IMG.search(str(target_row.get("content") or "")):
            t0 = float(target_row.get("ts") or 0)
            after = [r for r in users if float(r["ts"]) > t0 + 1 and not IMG.search(str(r["content"] or ""))]
            if now - t0 > 60 and len(after) >= 2:
                desc = re.sub(r"^\s*\[[^：:\]]*[：:]|\]\s*$", "", str(target_row.get("content") or ""))
                img_terms = content_terms(desc) - names
                new_terms = content_terms(" ".join(_plain(r["content"]) for r in after)) - names
                if terms & img_terms and not (terms & new_terms):
                    said = "」「".join(_plain(r["content"])[:10] for r in after[-2:])
                    return (DROP + f"那张图之后大家已经接着聊了（「{said}」）：别回头只点评图，"
                            "要说就接他们刚问的")
        return ""

    # ================= 编自己的过去、认看不清的图 =================
    def _fake_past(self, gid: int, text: str) -> str:
        m = FAKE_PAST_RX.search(re.sub(r"[“\"「][^”\"」]*[”\"」]", "", str(text or "")))       # 引号里转述别人的不算
        if not m:
            return ""
        return (f"「{m.group(0)}」是在编你自己的过去：你没上过学、没有小时候和当年，别拿自己的经历比；"
                "要接就接他的事（“九天也太爽了”），或者不说")

    def _brand_unseen(self, gid: int, text: str, now: float | None = None) -> str:
        now = now or time.time()
        rows = self.db.conn.execute("SELECT ts, role, content FROM qq_group_messages WHERE group_id=? AND ts>? ORDER BY id",
                                    (gid, now - 30 * 60)).fetchall()
        imgs = [str(r["content"] or "") for r in rows if r["role"] == "user" and IMG_RX.search(str(r["content"] or ""))]
        if not imgs or not UNCLEAR_RX.search(imgs[-1]):
            return ""
        ctx = " ".join(str(r["content"] or "") for r in rows).lower()
        persona = ""
        try:
            persona = (self.persona_sources() if hasattr(self, "persona_sources") else "").lower()
        except Exception:  # noqa: BLE001
            persona = ""
        new = [w for w in LATIN_RX.findall(text) if w.lower() not in LATIN_OK and w.lower() not in ctx and w.lower() not in persona]
        new += [m.group(0) for m in BRAND_CN_RX.finditer(text) if m.group(1) not in ctx]
        # 要是“认出来”的说法：“就是 / 应该是 / 看着像……X”（同一小句里，X 前 12 个字以内）；“CS 我平时看得少”这种不算
        new = [w for w in new if re.search(BRAND_CLAIM + r"[^，。！？,.!?\s]{0,12}" + re.escape(w), text)]
        if not new:
            return ""
        return (f"图说明里写着看不清，聊天里也没人提过「{new[0]}」：别认图里东西的牌子、型号、名字；"
                "看不清就直说看不清，或者问他一句是啥")

    # ================= 说查到了却没查过、照抄给她看的原话、接错人（25.0，从 promise.py 挪来） =================
    def _promise_check(self, gid: int, text: str, web: str, now: float) -> str:
        from aigroup.chat.checks import DROP
        t = TAG.sub("", text).strip()
        if DONE_RX.search(t) and not found_something(web):
            m = DONE_RX.search(t).group(0)
            return (f"你说「{m}」，可这次你并没有查到资料（查资料记录是空的 / 什么都没查到）：别说查到了，"
                    "也别报具体的时间、赛制、比分；知道的就照实说“我记得……”，不知道就直说没查到，或者问他具体是哪几个")
        if is_bare_promise(t):
            op = self.pending_promise(gid, now)
            if op:
                ago = int((now - float(op["ts"])) / 60)
                return (f"{DROP}你{ago if ago else '刚'}{'分钟前' if ago else '才'}已经说了「{op['text'][:20]}」，还没给结果："
                        "别再说一遍“我去看 / 还没核完”，有结果就直接说，没有就别说")
        return ""

    def note_shown(self, gid: int, lines: list[str]):
        """这次放进提示词给她看的原句（真人接法参考、想起来的事）：发前查照抄用。"""
        d = self.__dict__.setdefault("_shown_src", {})
        d[gid] = [str(x) for x in lines if x and len(str(x)) >= 6][:30]

    def _copied(self, gid: int, text: str) -> str:
        src = (self.__dict__.get("_shown_src") or {}).get(gid) or []
        if not src:
            return ""
        t = "".join(CJK.findall(_strip_quotes(TAG.sub("", text))))
        if len(t) < 6:
            return ""
        for s in src:
            s2 = "".join(CJK.findall(s))
            if len(s2) < 6:
                continue
            c = longest_common(t, s2)
            if len(c) < 4:
                continue
            if len(c) >= 10 or (len(c) >= 6 and len(c) >= 0.8 * len(s2)):
                return f"照抄了给你参考的原话（「{c[:16]}」）：那些只是学口吻的，用你自己的话说"
        return ""

    def _misattrib(self, gid: int, text: str, now: float) -> str:
        """点名“X 你……”，话里的关键说法却是另一个人十分钟内刚说的、X 没说过。"""
        if not hasattr(self, "names_of"):
            return ""
        rows = [r for r in self._rows(gid, 14) if r["role"] == "user" and now - float(r["ts"]) < 600]
        if len(rows) < 2:
            return ""
        by_uid: dict[int, str] = {}
        for r in rows:
            by_uid[int(r["user_id"])] = by_uid.get(int(r["user_id"]), "") + " " + str(r["content"] or "")
        t = TAG.sub("", text)
        for uid in by_uid:
            mine = by_uid[uid]
            for n in self.names_of(gid, uid):
                if len(n) < 2:
                    continue
                for clause in re.split(r"[。！!？?；;\n]", t):
                    i = clause.find(n)
                    if i < 0 or "你" not in clause[i + len(n):i + len(n) + 4]:
                        continue
                    seg = "".join(CJK.findall(clause[i + len(n):]))
                    for other, said in by_uid.items():
                        if other == uid:
                            continue
                        long = longest_common(seg, "".join(CJK.findall(said)))   # 四个字以上的共同说法（“正常体温”）
                        if len(long) >= 4 and long not in mine:
                            oname = self.call_name(gid, other) if hasattr(self, "call_name") else ""
                            oname = oname or self.names(gid).get(str(other), "别人")
                            return (f"接错人了：「{long}」是{oname}说的，不是{n}说的（{n}说的是「{mine.strip()[:20]}」）。"
                                    f"要接的是{oname}就冲{oname}说；先对一遍原话是谁说的")
        return ""

"""读局面：局面判断（谁在跟谁说、吐槽、嫌她、纠正她）+ 规则兜底、被嫌不回嘴、冷场和图的门槛、别理我、聊太久（原 v36.py）。

36.0 按 11-04～11-08 日报和《11-04～11-06 日报复盘与下一步》做的（都能在小屋里单独关）：

- A1 局面判断（read_room）：每批消息先用便宜模型看一眼“谁在跟谁说、有没有人在吐槽 / 纠正她 / 嫌她 / 追问她”，
  代码按结果硬管：嫌她 → 安静期；两个群友一问一答、没提她 → 不插；有人吐槽 → 提示先站他那边；有她没答的追问 → 先答。
  只会让她少说的直接生效（social_read=on）；会让她多说的（被纠正、被追问时放行）先只记录（social_read_speak=shadow）。
  以前这些靠 HUH / QUIET 正则一条条加词，11-04～11-06 九次确认不满里四次正则认不出。
- 被叫闭嘴 / 被嫌的那一句本身 @ 了她：只许不说（问了正经问题才短短认一句），不回嘴（11-07“你闭嘴”→“哎哟，这就急眼了”、
  11-08“催命鬼又来了”→“催命鬼也得认”）
- A4 冷场：没人问她时，群友发的图 / 位置 / 视频 / 链接一小时最多主动点评一次、看不清的不点评（media_first_comment）；
  她主动说的连着 2 次没人接，门槛 +0.15，有人接住就清零（cold_streak）
- B5 每周“别再说”：她一周里开头最常用的几个字（“哟”）、高频词，自动列进提示词
- B7 合规：群友说“小满别理我 / 别 @ 我”→ 不主动接他、不 @ 他（说“小满理我”恢复）；同一个人和她连着聊满 2 小时提醒一句；
  群里有未成年人（has_minor）时关掉偏心
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter

from aigroup.chat.address import shared_terms, takes_up
from aigroup.core import rollout
from aigroup.core.safety import own_words
from aigroup.llm import schemas

log = logging.getLogger("aigroup.room")

MEDIA_ONLY = re.compile(r"^\s*(\[(图片|位置|视频|链接|分享|文件|小程序|卡片|聊天记录)[^\]]*\]\s*)+$")
MEDIA_UNCLEAR = re.compile(r"看不清|缩略图|模糊|没下完|没加载出来|只看了封面|不支持展示")     # 38.6 微信显示不了的分享也是没看见
OPT_OUT = re.compile(r"(小满|你)\s*(别|不要|少)\s*(理|@|艾特|搭理|回)我|别\s*@\s*我了?")
OPT_IN = re.compile(r"(小满|你)\s*(可以|能)?\s*(理|@|搭理)我了?$|小满理我")
# 冲着她、不看她刚说没说都算嫌她的（“催命鬼又来了”离她上一句 23 分钟）
HUH_STRONG = re.compile(r"催命鬼|太皮了|管管你|控制你|学了(些|点)啥|高情商|别太荒谬|你说我知不知道|这ai|这个ai")
# 36.4 局面判断的规则兜底（模型 11-10 / 11-11 判成 none / 平常的几种，规则一看就知道）
BARE_HUH = re.compile(r"^\s*([？?]+|[。.…]{2,}|啊[？?]+|嗯[？?]+|\?{1,}\s*\?*)\s*$")
OLD_NEWS = re.compile(r"很久以前|好久以前|老早(以前|就)|早就(过去|结束|完|不)|翻旧账|老黄历|都过去(了|多久|好久)|那都(是)?(啥时候|多久|哪年)|"
                      r"多久(以前|之前)的事|上辈子的事")
LAUGH = re.compile(r"哈哈|h{3,}|笑死|xswl|笑不活|绷不住|没绷住|233|😂|🤣|\[(捂脸|破涕为笑|笑哭|偷笑|奸笑|呲牙)\]|乐死|蚌埠住", re.I)
SHORT_REACT = re.compile(r"^.{0,8}$")
# 41.0 “你别说 / 还真别说”是“还真是”的意思，不是叫她别说（后面带“了 / 话”的才是）
AGREE_IDIOM = re.compile(r"(你|您|还真|真)别说(?![了话啦])")
STOPWORDS = set("的了是我你他她吗呢吧啊哈嘛呀哦嗯就也都还又在有和这那个一不没很太好")

ROOM_PROMPT = """你在旁边看一个微信朋友群（熟人小群）。群里有个 AI 成员叫“{name}”（下面记作“你”）。只根据聊天记录判断，别猜。
看最后这一小段（最后几条最新），回答：
1. to_whom：最后这几条是在跟谁说？“她”（{name}）/ 某个群友的称呼 / “大家”
2. pair：最近 3 分钟是不是两个群友在一问一答、一来一回，而且没提{name}？是的话写这两个人的称呼（如 "小王,老张"），不是写 ""
3. venting：有没有人在吐槽、抱怨、发牢骚（作业、通勤、室友、打呼噜……）？有写那个人，没有写 ""
4. about_her：有没有人在说{name}本人？hush（叫她闭嘴 / 别说了 / 嫌她话多、嫌她吵、说她“太皮”“催命鬼”，哪怕拆成几条短消息发）/
   annoyed（嫌她答非所问、看不懂她在说啥、她刚说完就只回一个“？”、“这 ai 学了些啥”）/
   correct（指出她说错了，包括说她提的是“很久以前的事”、在翻旧账；或者对她刚说的话反问、质疑，比如“绝对值压吗”“你确定？”）/ praise（夸她）/ none
   群友用“回复你的”对她说“别这么说”“我要告老师了”，哪怕带着玩笑，也是让她别往下说了 → annoyed。
   “？”“何意味”“啥意思”接在别人发的链接、图、别人的话后面，问的是那个东西、那个人，不是嫌她 → none。
   “你别说”“还真别说”是“还真是”的意思（后面多半接着说他自己的事），不是叫她别说 → none。
5. open_ask：有没有群友接着{name}的话问了她问题、她还没答？有写那句原话，没有写 ""
6. ask_all：最近 3 分钟有没有群友在问大家、还没人答（“你们觉得哪个好看”“有啥推荐的吗”“有人懂吗”“有人一起吗”）？有写那句原话；
   问的是某一个人、已经有人答了、只是感叹（“这谁顶得住”），都写 ""
注意：群友之间互损、开玩笑不算嫌她；只有冲着{name}的才算。about_her、open_ask、ask_all、venting 只看最近 3 分钟里的消息（更早的已经过去了）。

# 聊天记录（现在 {now}）
{ctx}

7. mood：最后说话的那个群友此刻什么情绪：笑（在乐、在自嘲、说“哈哈”）/ 得意 / 烦 / 难过 / 平常；mood_who 写他的称呼
只输出 JSON：{{"to_whom": "", "pair": "", "venting": "", "about_her": "none", "open_ask": "", "ask_all": "", "mood": "平常", "mood_who": "", "why": "一句话"}}"""


def is_media_only(text: str) -> bool:
    return bool(MEDIA_ONLY.match(str(text or "")))


def joined_short(rows: list, uid: int, now: float, window: float = 30.0, max_len: int = 4) -> str:
    """同一个人 30 秒内连发的短消息（每条 ≤4 个字）拼起来（11-06“你”“小嘴女”“小嘴巴”“闭起来”拆成 4 条发）。"""
    out = []
    for r in reversed(rows):
        if r["role"] != "user" or int(r["user_id"] or 0) != int(uid) or now - float(r["ts"]) > window:
            break
        t = re.sub(r"\[[^\]]*\]", "", str(r["content"] or "")).strip()
        if len(t) > max_len:
            break
        out.append(t)
    return "".join(reversed(out))


def lead_words(lines: list[str], k: int = 3, min_n: int = 3) -> list[str]:
    """一周里她开头最常用的字（“哟”“行”）和高频二字词，次数够多的。"""
    heads = Counter()
    grams = Counter()
    for s in lines:
        t = re.sub(r"\[[^\]]*\]|@\S+", "", str(s or "")).strip()
        if not t:
            continue
        h = re.match(r"^[一-鿿]{1,2}[，,！!。~～]?", t)
        if h and len(h.group(0).rstrip("，,！!。~～")) == 1:
            heads[h.group(0)[0]] += 1
        for i in range(len(t) - 1):
            g = t[i:i + 2]
            if re.fullmatch(r"[一-鿿]{2}", g) and not (set(g) & STOPWORDS):
                grams[g] += 1
    out = [f"开头的「{h}」" for h, n in heads.most_common(k) if n >= min_n]
    out += [f"「{g}」" for g, n in grams.most_common(k) if n >= min_n * 2]
    return out


# 21.0 她问大家的一句（没点名）：某一小句以问号或“啥 / 什么 / 吗 / 没 / 呢 / 哪 / 咋 / 多少”结尾
_Q_END = re.compile(r"([？?]|啥|什么|吗|嘛|没|呢|几点|哪|哪儿|哪里|怎么样|咋样|咋了|多少|几个)$")


# (编号, 触发, 情绪, 给她的提示)
BUTTONS = (
    ("rude", re.compile(r"人机|人工智障|智障|破\s*[aA][iI]|垃圾\s*[aA][iI]|机器人"), "炸毛",
     "有人叫你“{w}”——你的雷点。炸毛一下（“？你再说一遍”这种），可以说当场记一笔；一两句就收，别真生气、别讲道理；用自己的话，别照抄示例"),
    ("chatty", re.compile(r"话痨|话(好|真|太|也太)多|话怎么这么多|少说两句|你怎么又(说|来)了"), "委屈",
     "有人嫌你话多——你的雷点。委屈，话变短（“哦”“行吧”这种），等人哄一句；用自己的话，别照抄示例"),
    ("note", re.compile(r"记(到|在|上)?(你的)?小本本|小本本(上)?记|记下来|记一下|记一笔|给我记住"), "得意",
     "有人让你记小本本：认真记下，回一句“记了”之类；这件事你真的记住了，以后能翻出来"),
)


class _OpenQ:
    @staticmethod
    def search(text: str) -> bool:
        t = re.sub(r"\[[^\]]*\]", "", str(text or ""))
        return any(_Q_END.search(c.strip()) for c in re.split(r"[，,。！!～~\s]+", t) if c.strip())


OPEN_Q = _OpenQ()


class RoomMixin:
    # ================= A1 局面判断 =================
    def _room_ctx(self, gid: int, n: int = 15) -> str:
        rows = self._rows(gid, n)
        names = self.names(gid)
        lab = self._speaker_labels(gid, rows) if hasattr(self, "_speaker_labels") else {}
        out = []
        for r in rows:
            who = "你" if r["role"] == "assistant" else (lab.get(int(r["user_id"] or 0)) or names.get(str(r["user_id"]), r["name"]))
            out.append(f"{time.strftime('%H:%M:%S', time.localtime(float(r['ts'])))} {who}：{str(r['content'] or '')[:100]}")
        return "\n".join(out)

    def _my_name(self) -> str:
        try:
            return str(self.v2_persona().name or "她") if hasattr(self, "v2_persona") else "她"
        except Exception:  # noqa: BLE001
            return "她"

    async def read_room(self, gid: int, now: float | None = None) -> dict:
        """一批消息一次：同一条最新消息只问一次（缓存在状态里）。拿不到就返回 {}，什么都不改。"""
        g = self.gk(gid)
        if str(g.get("social_read", "on")) == "off" or not getattr(self, "brain", None):
            return {}
        now = now or time.time()
        st = self._st(gid)
        last = self.db.conn.execute("SELECT MAX(id) m FROM qq_group_messages WHERE group_id=?", (gid,)).fetchone()["m"] or 0
        c = st.__dict__.get("room") or {}
        if c.get("last") == last:
            return c.get("d") or {}
        if not self._allow(f"room_{gid}", int(g.get("social_read_per_hour", 60) or 0)):
            return {}
        try:
            out = await asyncio.wait_for(self.brain.llm.chat([{"role": "user", "content": ROOM_PROMPT.format(ctx=self._room_ctx(gid), now=time.strftime("%H:%M:%S", time.localtime(now)),
                                                name=self._my_name())}],
                                                             role="judge", temperature=0.0, max_tokens=220,
                                                             schema=schemas.ROOM, use="room"),
                                         8 + self._think_wait("judge", "room"))
            d = json.loads(re.search(r"\{.*\}", out or "", re.S).group(0))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return {}
        if not isinstance(d, dict):
            return {}
        d = {k: str(d.get(k) or "").strip()[:60] for k in ("to_whom", "pair", "venting", "about_her", "open_ask", "ask_all", "mood", "mood_who", "why")}
        d = self.room_rules(gid, d, now)
        st.__dict__["room"] = {"last": last, "d": d, "ts": now}
        self.check_log(gid, "social_read", str(g.get("social_read", "on")), "", json.dumps(d, ensure_ascii=False))
        return d

    def _think_wait(self, role: str, use: str) -> float:
        """41.0 这个用途开了思考档就多等几秒（没开是 0）。"""
        llm = getattr(getattr(self, "brain", None), "llm", None)
        return float(llm.extra_wait(role, use)) if hasattr(llm, "extra_wait") else 0.0

    def room_to_her(self, d: dict | None) -> bool:
        """38.7 局面判断说最后这几条是在跟她说。"""
        who = str((d or {}).get("to_whom") or "").strip()
        return bool(who) and (who in ("她", "你") or who == str(self.brain.persona.name))

    def room_rules(self, gid: int, d: dict, now: float | None = None) -> dict:
        """36.4 模型判完再用规则补几种它常漏的（只往“更该注意”的方向改，不把模型判出来的改没）：
        - 她刚说完 30 秒内，有人只回一个“？”/“。。。” → about_her=annoyed（11-11 阿杰 6 秒后一个“？”，模型判 none）
        - 她刚说完 90 秒内，有人说“这都好久以前的事了 / 翻旧账” → about_her=correct（11-10，模型判 none）
        - 最后说话的人最近一分钟带“哈哈 / 笑死 / 没绷住” → mood=笑（11-10“哈哈直接放假了”）
        41.0 只有一种往回改：模型判成嫌她 / 叫她闭嘴，可她说完以后群友的话里只有“你别说 / 还真别说”这句俗话、
        没有一句真在嫌她的 → 改回 none（12-15 一句“你别说”让她安静了 10 分钟）。"""
        if not self.gk(gid).get("room_rules", True):
            return d
        d = dict(d or {})
        now = now or time.time()
        rows = self._rows(gid, 8)
        her = max([float(r["ts"]) for r in rows if r["role"] == "assistant"] or [0.0])
        after = [r for r in rows if r["role"] == "user" and float(r["ts"]) >= her]
        about = str(d.get("about_her") or "none")
        if about in ("hush", "annoyed") and after:
            said = [re.sub(r"\[[^\]]*\]", "", str(r["content"] or "")).strip() for r in after]
            if (any(AGREE_IDIOM.search(x) for x in said)
                    and not any(self.QUIET.search(x) or HUH_STRONG.search(x) or BARE_HUH.match(x or "x") for x in said)):
                d["about_her"], d["why"], d["src"] = "none", "“你别说”是“还真是”的意思，不是叫她别说", "rule"
                about = "none"
        if her and after and about in ("", "none"):
            last = after[-1]
            body = re.sub(r"\[[^\]]*\]", "", str(last["content"] or "")).strip()
            name = str(last["name"] or "")
            raw = str(last["content"] or "")
            to_other = (raw.startswith("[回复") and not raw.startswith("[回复你")) or bool(re.search(r"@\S|\[@", raw))
            others_between = {int(r["user_id"] or 0) for r in after[:-1]} - {int(last["user_id"] or 0)}
            if (BARE_HUH.match(body or "x") and float(last["ts"]) - her <= 30 and now - float(last["ts"]) <= 120
                    and not to_other and not others_between):
                # 36.6 只算紧跟在她后面、没引用 / @ 别人、中间也没别人插话的“？”（回别人的“？”不算嫌她）
                d["about_her"], d["why"], d["src"] = "annoyed", f"{name}在你刚说完就只回了个「{body[:4]}」", "rule"
            elif any(OLD_NEWS.search(own_words(r["content"])) and float(r["ts"]) - her <= 90 for r in after):
                d["about_her"], d["why"] = "correct", f"{name}说你提的是很久以前的事（翻旧账）"
        us = [r for r in rows if r["role"] == "user"]
        if us and str(d.get("mood") or "平常") in ("", "平常", "烦"):
            last_uid = int(us[-1]["user_id"] or 0)
            recent = [str(r["content"] or "") for r in us if int(r["user_id"] or 0) == last_uid and now - float(r["ts"]) <= 60]
            if any(LAUGH.search(x) for x in recent) and not d.get("venting"):
                d["mood"], d["mood_who"] = "笑", str(us[-1]["name"] or d.get("mood_who") or "")
        return d

    def room_verdict(self, gid: int, d: dict, *, mentioned: bool, guess: str, now: float | None = None,
                     asked: bool = False) -> tuple[str, str]:
        """局面 → (不说的原因, 给她的一句做法)。原因为空 = 不拦。"""
        if not d:
            return "", ""
        g = self.gk(gid)
        on = str(g.get("social_read", "on")) == "on"
        now = now or time.time()
        about = d.get("about_her", "none")
        skip, note = "", ""
        h = self.db.get(f"qq_hush_{gid}") or {}
        now_h = bool(hasattr(self, "hushed") and self.hushed(gid, now))
        stale = not now_h and now - float(h.get("ts") or 0) < 1800    # 刚安静完：模型看到的多半还是那几句旧的“闭嘴”，别再安静一轮
        if about == "annoyed" and d.get("src") == "rule" and on:
            # 36.6 规则认出的“？”只是弱信号：这一轮别接（被叫到就短短问一句他哪里没看懂），不进安静期
            if not mentioned:
                skip = "局面：你刚说完被回了个“？”，先别接"
            else:
                note = "（36.6）你刚说完他回了个“？”：多半没看懂或觉得你答偏了，短短问一句哪里没说清，或者换个说法一句话说清，别回嘴"
        elif about in ("hush", "annoyed") and on and not stale:
            if hasattr(self, "hush") and not now_h:
                self.hush(gid, f"局面：{d.get('why') or about}"[:30], now=now)
            if not mentioned:
                skip = "局面：有人嫌你 / 叫你别说，先安静"
            else:
                note = ("（36.0）刚才这句是在嫌你 / 叫你闭嘴：不回嘴、不解释、不逗他。他要是还问了正经问题，"
                        "就只认一句再答（“好，我少说点”），别的不说")
        elif d.get("pair") and not mentioned and not guess and d.get("to_whom") not in ("她", "你", "小满", "大家") and on:
            skip = f"局面：{d['pair']} 在一问一答，没提你"
        if d.get("venting") and on:
            if (not skip and not mentioned and not asked and g.get("venting_one_reply", True)
                    and now - float(self._st(gid).last_reply_ts or 0) < 180):
                # 36.2 I 有人在吐槽、她 3 分钟里已经接过一句：先听他说（11-09 13:32 小王吐槽，她 39 秒说了 4 条）
                skip = f"局面：{d['venting']} 在吐槽，你刚接过一句，先听他说"
            note += (f"（36.0）{d['venting']} 在吐槽：只接他的情绪，或者不说——站他那边（“这确实烦”“换我也受不了”），"
                     "不劝、不讲道理、不替他领导催他回去干活（“会该开还得开”“接着开会去吧”），不拿他的事开玩笑、不挑他的字眼；"
                     "他一连说好几句，回一句就够")
        if d.get("mood") and on and not d.get("venting") and hasattr(self, "mood_note"):
            note += self.mood_note(d)                     # 36.3 先读情绪（“哈哈直接放假了”→ 别说“最气人”）
        if d.get("open_ask") and on:
            note += f"（36.0）群友接着你的话问过你「{d['open_ask'][:40]}」，你还没答：先答这一句，别回嘴、别翻旧账"
        elif d.get("ask_all") and on and not skip:
            note += f"（38.6）有人在问大家「{d['ask_all'][:40]}」：你也是群里的一员，直接给你的答案，一句就够，别反问、别替别人答"
        if about == "correct" and on:
            note += "（36.0）有人在指出你说错了：第一句先认（错了就说错了），别反问、别挑他字眼"
        return skip, note

    def room_speak_ok(self, gid: int, d: dict) -> bool:
        """被纠正 / 有她没答的追问时，没过门槛也放行（会让她多说，默认只记录）。"""
        if not d or d.get("about_her") not in ("correct",) and not d.get("open_ask"):
            return False
        mode = str(self.gk(gid).get("social_read_speak", "shadow"))
        if mode == "shadow":
            self.check_log(gid, "social_read_speak", "shadow", "", f"会放行：{json.dumps(d, ensure_ascii=False)[:200]}")
        return mode == "on"

    # ================= 被嫌的那句本身叫了她 =================
    def hush_reply_guard(self, gid: int, texts: list, now: float | None = None) -> str:
        """这一批里冲她来的是“闭嘴 / 嫌她”（拆开发也算）：返回原因 → 不回嘴。正经问了问题（带问号、不是嫌她）照答。
        38.6 分强弱：明说的（闭嘴、话多、催命鬼）原因以“在嫌你”开头，调用的地方会进安静期；
        只是“？”“何意味”“X 啥”这类弱信号，原因以“可能在嫌你”开头——这一轮不接，但不进安静期，
        而且要真是冲她的才算（_weak_huh_for_her）。11-22 群友一句“还是啥”让她安静了 12 分钟，其实那是他自己上一句“团建吗”的后半截。"""
        if not self.gk(gid).get("hush_no_retort", True) or not texts:
            return ""
        now = now or time.time()
        rows = self._rows(gid, 12)
        fresh = now - float(self._st(gid).last_reply_ts or 0) <= 90          # 她刚说完：“？”“你在说啥”才算嫌她
        weak = ""
        for t in texts[-4:]:
            uid, raw = int(t[1] or 0), str(t[2] or "")
            body = re.sub(r"\[[^\]]*\]", "", raw).strip()
            joined = joined_short(rows, uid, now) or body
            for s in (body, joined):
                if s and (self.QUIET.search(s) or HUH_STRONG.search(s)):
                    return f"在嫌你 / 叫你闭嘴（「{s[:12]}」），不回嘴"
            if weak or not fresh:
                continue
            s = next((x for x in (body, joined) if x and len(x) <= 12 and self.HUH.search(x)), "")
            if s and self._weak_huh_for_her(rows, uid, raw, body, now):
                weak = f"可能在嫌你（「{s[:12]}」），这一轮先不接"
        return weak

    def _weak_huh_for_her(self, rows: list, uid: int, raw: str, body: str, now: float, recorded: bool = True) -> bool:
        """38.6 弱信号（“？”“何意味”“X 啥”）是不是冲她：回复 / @ 别人的不算；她说完以后别人先插过话的不算（多半是回那个人）；
        是他自己 30 秒内上一句的后半截（“团建吗”“还是啥”）也不算。rows 是最近的聊天（旧 → 新）；
        recorded=False 表示这条还没记进库（ingest 里先判再记）。分不清的照旧算冲她。"""
        def to_other(x: str) -> bool:
            return (x.startswith("[回复") and not x.startswith("[回复你")) or bool(re.search(r"@(?!你)\S|\[@", x))

        def plain(x) -> str:
            return re.sub(r"\[[^\]]*\]", "", str(x or "")).strip()
        if to_other(raw or ""):
            return False
        me_i, me_ts = len(rows), now
        if recorded:
            found = [i for i, r in enumerate(rows) if r["role"] == "user" and int(r["user_id"] or 0) == uid
                     and plain(r["content"]) == body]
            if not found:
                return True
            me_i, me_ts = found[-1], float(rows[found[-1]]["ts"])
            if to_other(str(rows[me_i]["content"] or "")):
                return False
        her = [i for i, r in enumerate(rows[:me_i]) if r["role"] == "assistant"]
        if not her:
            return True
        if any(r["role"] == "user" and int(r["user_id"] or 0) != uid for r in rows[her[-1] + 1:me_i]):
            return False
        prev = next((r for r in reversed(rows[:me_i]) if r["role"] == "user" and int(r["user_id"] or 0) == uid), None)
        if prev is not None and me_ts - float(prev["ts"]) <= 30:
            pt = plain(prev["content"])
            if pt and not self.HUH.search(pt) and not self.HUH.search(pt + body):
                return False
        return True

    # ================= A4 冷场 =================
    def cold_streak(self, gid: int, now: float | None = None, hours: float = 6) -> int:
        """她最近主动说的（没被叫到）从最近一条往回数，连着几次没人接（效果分 < 0.2）。"""
        now = now or time.time()
        n = 0
        for r in self.db.conn.execute("SELECT score FROM qq_reply_effect WHERE group_id=? AND mentioned=0 AND done=1 AND ts>? "
                                      "ORDER BY id DESC LIMIT 6", (gid, now - hours * 3600)).fetchall():
            if r["score"] is not None and float(r["score"]) < 0.2:
                n += 1
            else:
                break
        return n

    def media_gate(self, gid: int, texts: list, now: float | None = None) -> str:
        """群友发图 / 位置 / 视频 / 链接、没配文字也没问她：看不清的不点评；一小时最多主动点评一次。"""
        g = self.gk(gid)
        if not g.get("media_first_comment", True) or not texts:
            return ""
        bodies = [str(t[2] or "") for t in texts]
        media = [b for b in bodies if is_media_only(b)]
        rest = [re.sub(r"\[[^\]]*\]", "", b).strip() for b in bodies if not is_media_only(b) and not str(b).startswith("[表情包")]
        if (media and any(MEDIA_UNCLEAR.search(b) for b in media) and rest
                and all(SHORT_REACT.match(x) and not re.search(r"[？?吗呢]|你", x) for x in rest)):
            # 36.4 看不清的图 + 一句短反应（“没绷住”）：他在乐自己的，没问你，你又看不清，别点评（11-11“图糊成雪花了还乐得出来”）
            return "图看不清，他配的只是一句反应、没问你：不点评这张图"
        if not all(is_media_only(b) or str(b).startswith("[表情包") for b in bodies) or not media:
            return ""
        if any(MEDIA_UNCLEAR.search(b) for b in bodies):
            return "图 / 视频看不清，没人问你就不点评"
        now = now or time.time()
        last = float(self._st(gid).__dict__.get("media_comment_ts") or 0)
        if now - last < float(g.get("media_comment_minutes", 60)) * 60:
            return "这一小时已经主动点评过一次图 / 位置了"
        return ""

    def note_media_comment(self, gid: int, texts: list, now: float | None = None):
        if texts and all(is_media_only(str(t[2] or "")) or str(t[2] or "").startswith("[表情包") for t in texts):
            self._st(gid).__dict__["media_comment_ts"] = now or time.time()

    def cold_gate(self, gid: int, p: float, thr: float, now: float | None = None) -> str:
        g = self.gk(gid)
        k = int(g.get("cold_streak_n", 2) or 0)
        if not k or rollout.on(self.cfg, "unbothered"):       # 45.0 排期：没人接不当回事，不因此抬门槛
            return ""
        n = self.cold_streak(gid, now)
        bump = float(g.get("cold_streak_bump", 0.15) or 0)
        if n >= k and p < thr + bump:
            return f"主动说的连着 {n} 次没人接，先收着（{p:.2f} < {thr + bump:.2f}）"
        return ""

    # ================= B5 每周“别再说” =================
    def avoid_line(self, gid: int) -> str:
        if not self.gk(gid).get("avoid_weekly", True):
            return ""
        key = f"qq_avoid_{gid}"
        d = self.db.get(key) or {}
        if time.time() - float(d.get("ts") or 0) > 86400:
            rows = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts>?",
                                        (gid, time.time() - 7 * 86400)).fetchall()
            d = {"ts": time.time(), "words": lead_words([str(r["content"] or "") for r in rows])}
            self.db.set(key, d)
        w = d.get("words") or []
        return ("- 你这周最常用的说法：" + "、".join(w) + "。这几天少用，换个说法或者干脆不用") if w else ""

    # ================= B7 合规 =================
    def opt_signal(self, gid: int, uid: int, text: str) -> str:
        t = str(text or "").strip()
        key = f"qq_optout_{gid}"
        cur = set(int(x) for x in (self.db.get(key) or []))
        if OPT_OUT.search(t):
            cur.add(int(uid))
            self.db.set(key, sorted(cur))
            return "out"
        if OPT_IN.search(t) and int(uid) in cur:
            cur.discard(int(uid))
            self.db.set(key, sorted(cur) or None)
            return "in"
        return ""

    def opted_out(self, gid: int, uid) -> bool:
        try:
            return int(uid) in set(int(x) for x in (self.db.get(f"qq_optout_{gid}") or []))
        except (TypeError, ValueError):
            return False

    def long_chat_note(self, gid: int, uid, now: float | None = None) -> str:
        """同一个人和她连着聊满 2 小时（中间没断过 20 分钟）：提醒一句，一天一次。"""
        hrs = float(self.gk(gid).get("long_chat_hours", 2) or 0)
        if not hrs or not uid:
            return ""
        now = now or time.time()
        key = f"qq_longchat_{gid}_{uid}_{time.strftime('%Y%m%d', time.localtime(now))}"
        if self.db.get(key):
            return ""
        rows = self.db.conn.execute("SELECT ts FROM qq_group_messages WHERE group_id=? AND (user_id=? OR role='assistant') AND ts>? "
                                    "ORDER BY id DESC", (gid, int(uid), now - hrs * 3600 - 1200)).fetchall()
        ts = [float(r["ts"]) for r in rows]
        if not ts or now - ts[-1] < hrs * 3600:
            return ""
        start = ts[0]
        for t in ts[1:]:
            if start - t > 1200:
                return ""
            start = t
        if now - start < hrs * 3600:
            return ""
        self.db.set(key, True)
        return "（36.0）你们已经连着聊了两个多小时：这次顺口提醒一句歇会儿、喝口水，一句就够，别说教"

    # ================= 他是不是在接她的话（19.1 搭话） =================
    def bid_from(self, gid: int, uid: int, text: str, *, at_other: bool = False, reply_other: bool = False,
                 now: float | None = None) -> str:
        """这句是不是在接她的话（“搭话”）：
        1) 她这几个小时里点过他（叫了他的名字、@ 他、回的就是他），这是他之后说的第一句；
        2) 或者这句接了她刚说过的词（≥ 4 个字的共同片段），而且是这几个小时里第一次接；
        3) 21.0 她刚问了大家一句（“中午吃啥”“赢了没”），这是 open_question_minutes 分钟里他说的第一句——在回答她。
        返回她那句话的原文（是搭话）或 ""。@ 了别人、回复别人的不算。"""
        g = self.gk(gid)
        if not g.get("bids", True) or at_other or reply_other or not text or not str(text).strip():
            return ""
        if not re.sub(r"\[[^\]]*\]", "", str(text)).strip():
            return ""          # 22.2 只发了一张图 / 一个表情包：不算在接她的话（10-23 一张价目表被当成接她，逼得她硬猜）
        now = now or time.time()
        hours = float(g.get("bid_hours", 3) or 3)
        hers = self.db.conn.execute(
            "SELECT id, ts, content FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts>? "
            "ORDER BY id DESC LIMIT 8", (gid, now - hours * 3600)).fetchall()
        if not hers:
            return ""
        st = self._st(gid)
        done = st.__dict__.setdefault("bid_done", set())
        names = self.names_of(gid, uid)
        targeted = {round(float(r["ts"])) for r in self.db.conn.execute(
            "SELECT ts FROM qq_reply_effect WHERE group_id=? AND target_uid=? AND ts>?",
            (gid, uid, now - hours * 3600)).fetchall()}
        for h in hers:
            if h["id"] in done:
                continue
            content = str(h["content"] or "")
            if content.startswith("[") and "：" not in content[:6]:
                continue
            said_since = int(self.db.conn.execute(
                "SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND user_id=? AND role='user' AND ts>?",
                (gid, uid, h["ts"])).fetchone()["n"])
            called = any(n in content for n in names) or any(abs(t - float(h["ts"])) <= 120 for t in targeted)
            if called and said_since == 0:
                done.add(h["id"])
                return content
            if (said_since == 0 and now - float(h["ts"]) <= float(g.get("open_question_minutes", 10)) * 60
                    and OPEN_Q.search(content)):
                done.add(h["id"])
                return content
            if said_since <= 2 and len(re.sub(r"\s", "", text)) >= 3:
                common = [w for w in shared_terms(text, [content], n=4)]
                if common:
                    done.add(h["id"])
                    return content
        return ""

    def takes_offer(self, gid: int, text: str, now: float | None = None) -> str:
        """45.0 她刚说过要帮忙（最近两句、5 分钟内），他这句是不是应了：返回她那句（不是就空）。应了 = 在叫她，不过冷却、不看局面，当真去办。
        光一个“好 / 要”得紧跟着她那句（中间没别人说话），免得把他回别人的“行”算进来。"""
        if not self.gk(gid).get("bids", True) or not text:
            return ""
        now = now or time.time()
        rows = self.db.conn.execute("SELECT role, content FROM qq_group_messages WHERE group_id=? AND ts>? ORDER BY id DESC LIMIT 30",
                                    (gid, now - 300)).fetchall()
        for k, r in [(k, r) for k, r in enumerate(rows) if r["role"] == "assistant"][:2]:
            how = takes_up(r["content"], text)
            if how == "do" or (how == "ok" and k == 0):
                return str(r["content"])
        return ""

    def note_bid(self, gid: int, who: str, her: str, answered: bool | None = None):
        """记一次搭话（小屋“像人的指标”里算接住率）；answered=None 表示刚记下，说完以后补成 True / False。"""
        log_ = list(self.db.get(f"qq_bids_{gid}") or [])
        if answered is None:
            log_.append({"ts": time.time(), "who": who, "her": str(her)[:40], "answered": False})
        elif log_:
            log_[-1]["answered"] = bool(answered)
        self.db.set(f"qq_bids_{gid}", log_[-200:])

    # ================= 按钮梗被按了：一定有反应 =================
    def button_hit(self, gid, uid: int, text: str, *, to_her: bool):
        if not (self.v2(gid) and self.gk(gid).get("buttons", True)) or not text:
            return None
        now = time.time()
        her_last = self.db.conn.execute("SELECT MAX(ts) t FROM qq_group_messages WHERE group_id=? AND role='assistant'",
                                        (gid,)).fetchone()
        near = bool(her_last and her_last["t"] and now - float(her_last["t"]) < 180)
        aimed = to_her or "小满" in text
        for bid, rx, emo, hint in BUTTONS:
            m = rx.search(text)
            if not m:
                continue
            if not (aimed or (bid == "rude" and near)):
                continue
            if now - float(self.db.get(f"v33_btn_u_{gid}_{uid}") or 0) < 600:
                return None
            if bid != "note" and now - float(self.db.get(f"v33_btn_g_{gid}") or 0) < 1800:
                return None
            self.db.set(f"v33_btn_u_{gid}_{uid}", now)
            if bid != "note":
                self.db.set(f"v33_btn_g_{gid}", now)
            if bid == "note":
                self.notebook_add(gid, uid, text)
            self.db.set(f"v33_btn_{gid}", {"ts": now, "id": bid, "hint": hint.format(w=m.group(0)), "uid": uid})
            self.emo_set(gid, emo, {"rude": "刚被叫人机", "chatty": "刚被嫌话多", "note": "被托付记小本本"}[bid])
            dk = f"v33_btn_n_{gid}_{self.brain.now():%Y-%m-%d}"
            self.db.set(dk, int(self.db.get(dk, 0) or 0) + 1)
            log.info("群 %s：按钮梗 %s 被按了（%s）", gid, bid, text[:30])
            return bid
        return None

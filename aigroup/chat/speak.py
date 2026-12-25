"""说话：一批消息到了以后，要不要开口、说什么、怎么发。

_after_wait（等连发说完 → 算特征和概率 → decide）→ speak（拼提示词 → 问大模型 → 解析计划 → 质检挑一条 → 打字、发）。
还有复读、点表情、引用、像真人的回复延迟。
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from difflib import SequenceMatcher

from aigroup.llm import schemas
from aigroup.chat.gate import likelihood, talk_factor, threshold_ex
from aigroup.chat.articles import ARTICLE_BRIEF
from aigroup.chat.files import FILE_BRIEF
from aigroup.core import rollout
from aigroup.core.safety import own_words
from aigroup.chat.moment import Moment, read as read_moment
from aigroup.chat.mood import Mood, turn_memory
from aigroup.chat.pacing import points_at
from aigroup.chat.plan import (
    admit_trim,
    AT_RE,
    EMOJI_ONLY_RE,
    REACT_RE,
    TAG_RE,
    asks_her,
    batch_features,
    burst_room,
    decide,
    parse_group_reply,
    to_segments,
)
from aigroup.chat.quality import make_typo
from aigroup.chat.recap import RECAP_BRIEF
from aigroup.chat.trace import new_trace
from aigroup.chat.turn import Batch, Turn
from aigroup.onebot import face_for, image_seg, reply_seg, text_seg

log = logging.getLogger("aigroup.group")
TYPO_FIX_CHANCE = 0.5        # 打错字以后补一句“*正确的字”的概率（41.0 起是常量；打不打错字还是开关 typo_rate）
tlog = logging.getLogger("aigroup.text.group")       # 13.0 带聊天正文的：只进她家里的日志文件，不进控制台
# 27.0 群友让她别提、别问、说压力大：还没发出去的那句要重新想
STOP_RX = re.compile(r"别(再)?提(了|.{1,6}了)|别说了|别问了|闭嘴|压力(很|好|太)?大|不想(聊|说|提)|换个话题|能不能不(说|提)")
# 40.0 这一刻是不是在“回答”（挑句子时长度不按闲聊卡）：她刚查完资料 / 叫她的那句在问事、让她办事
FRESH_BRIEF = "你刚在手机上查了一下"
DEEP_BRIEF = "你认真查完了"                    # 40.0 认真查的结果要交付时那段资料的开头（agent/deep.py）        # agent/mixin.brief_block 里刚查完那段的开头（测试管着两边一致）
ASKING_RX = re.compile(r"[？?]|吗|什么|啥|怎么|咋|多少|几[点号个天岁]|哪|谁|是不是|有没有|能不能|会不会|查|搜|研究|调研|分析|对比|"
                       r"整理|总结|推荐|帮我|帮忙|讲讲|说说|评价|看看|科普|介绍")


# 20.0 拿不准时问出来的动作：名字 → (什么时候选, 对应 say / wait / skip, 给她的一句做法)
# 38.6 主动额度用完时，这一批里像是有人在问（问大家 / 问她）才去看一眼局面，省得每批都多问一次模型
ASK_HINT = re.compile(r"[？?]|吗|呢|你们|大家|家人们|有(没有)?人|谁|推荐|怎么样|咋样|哪个")

JUDGE_ACTS = {
    "不说": ("两个人在说只跟他们有关的私事 / 正事（约时间、对工作），或者你确实没什么可接的", "skip", ""),
    "等": ("话还没说完、在等别人回", "wait", ""),
    "接住": ("有人在接你的话、损你、提到你", "say", "接住就好，一两句、可以就一个表情，别把刚才的话再说一遍"),
    "回答": ("有人在问、你知道答案", "say", "直接给具体答案，别反问回去"),
    "追问": ("话没说完、指代不清、你想知道后续", "say", "短短问一句就行（“哪个？”“然后呢”），别自己猜着答"),
    "接梗": ("气氛轻松、你有好玩的话", "say", "一句就够，梗要接得上原意"),
    "纠错": ("有人说错了事实、你有把握", "say", "一句话指出哪里不对、给个台阶，别说教；没把握就别纠"),
    "补充": ("大家缺一个你知道的信息", "say", "只补最关键的一点，最多两句"),
    "关心": ("有人累了、难过、遇到事", "say", "先接住情绪，别急着给建议，也别连着追问"),
    "捧场": ("有人在晒照片、截图、视频、成果，大家在起哄", "say", "跟着起哄、夸一句或吐槽一句，短一点，只说图上看得见的"),
}


def parse_judge(out: str) -> tuple[str, str]:
    """{"why": .., "act": ..}；模型不听话只回了一个字（老格式“说 / 等 / 不”）也认。"""
    import json as _json
    import re as _re
    s = (out or "").strip()
    m = _re.search(r"\{.*\}", s, _re.S)
    act, why = "", ""
    if m:
        try:
            d = _json.loads(m.group(0))
            act, why = str(d.get("act") or "").strip(), str(d.get("why") or "").strip()
        except ValueError:
            pass
    if act not in JUDGE_ACTS:
        hit = next((k for k in JUDGE_ACTS if k in (act or s)), "")
        if not hit:
            hit = "等" if s.startswith("等") else "不说" if s.startswith("不") else "接住" if s.startswith("说") else "不说"
        act = hit
    return act, why[:80]


def judge_examples(db, gid: int, tz=None, k: int = 3) -> str:
    """你在小屋判过的这个群的例子：该接、可接可不接、不该插各最多 k 条，每条只带那一刻的最后 3 句。"""
    out = []
    try:
        for lab, word in ((1, "该接"), (2, "可以接（接了不突兀）"), (0, "不该插")):   # 23.0 “可接可不接”也给她看
            rows = db.conn.execute("SELECT ts, act FROM qq_gate_log WHERE group_id=? AND human=? AND mentioned=0 "
                                   "AND NOT (human=0 AND IFNULL(human_why,'')='说的不对') "
                                   "ORDER BY id DESC LIMIT ?", (gid, lab, k)).fetchall()
            for r in rows:
                ctx = list(reversed(db.conn.execute(
                    "SELECT name, role, content FROM qq_group_messages WHERE group_id=? AND ts<=? ORDER BY id DESC LIMIT 3",
                    (gid, r["ts"] + 1)).fetchall()))
                if not ctx:
                    continue
                lines = " / ".join(f"{'你' if c['role'] == 'assistant' else c['name']}：{str(c['content'])[:40]}" for c in ctx)
                out.append(f"- {lines} → {word}")
    except Exception:  # noqa: BLE001        # 老库没有 act 列
        return ""
    return "\n".join(out)


FILLERS = ["等我查查", "我看看", "等下 我搜一下", "我查一下哈", "稍等 我翻翻"]      # 要查一会儿时先回的那句，现写没写出来就用这几句


def filler_prompt(name: str, identity: str, goal: str, chat: str, used: list[str], voice: str = "") -> str:
    """要查一会儿时先回的那一句，怎么问便宜模型（线上和 scripts/side_eval.py 用同一份）。voice：排期 side_persona 到了日子才带的那句人设。"""
    return (f"你是群聊里的{name}（{identity[:40]}）。有人问你一件事，你要去查一下：{goal[:60]}。\n"
            f"最近的聊天：\n{chat}\n\n"
            "先在群里回他一句很短的话（4~12 个字），用你平时的口气，表示你去查 / 去看看；不要说结论、不要问问题、不要引号。"
            + (f"别和这些一样：{'、'.join(used)}。" if used else "") + "只输出这一句。" + (f"\n{voice}" if voice else ""))


def filler_clean(out: str) -> str:
    """模型写的那一句能不能用：2～20 个字、不是反问、不编“查查手机”；不能用返回空（换成现成的）。"""
    out = re.sub(r"^[“\"']|[”\"']$", "", (out or "").strip().splitlines()[0] if (out or "").strip() else "")
    return out if 2 <= len(out) <= 20 and not re.search(r"[？?]|作为|AI|助手|手机|相册", out) else ""      # 35.2 P7


class SpeakMixin:
    def stale_phrases(self, gid: int) -> list[str]:
        """5.0 她这几个小时已经用过的口头禅、招牌梗（所有群一起算：人是同一个）。"""
        from aigroup.chat.address import her_phrases
        hours = float(self.gk(gid).get("stale_hours", 3) or 0)
        if hours <= 0:
            return []
        now = time.time()
        rows = self.db.conn.execute("SELECT ts, content FROM qq_group_messages WHERE role='assistant' AND ts>? "
                                    "ORDER BY id DESC LIMIT 80", (now - 86400,)).fetchall()
        day = [r["content"] for r in rows]
        recent = [r["content"] for r in rows if now - r["ts"] < hours * 3600]
        if not recent:
            return []
        others = [r["content"] for r in self.db.conn.execute(
            "SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' ORDER BY id DESC LIMIT 40", (gid,))]
        p = self.brain.persona
        names = [p.name, getattr(p, "formal_name", "") or "", *self.aliases]
        for g in self.groups:                                   # 所有群的群友名字都不算“梗”（她在别的群叫过的称呼也是）
            names += self.member_names(g)
        out = her_phrases(recent, day, others, list(p.catchphrases or []), names=names)
        gd = float(self.gk(gid).get("gag_days", 3) or 0)
        if gd > 0:                                              # 20.0 她自己的梗连着几天都在用：也先歇一歇
            rows3 = [r["content"] for r in self.db.conn.execute(
                "SELECT content FROM qq_group_messages WHERE role='assistant' AND ts>? ORDER BY id DESC LIMIT 200",
                (now - gd * 86400,)).fetchall()]
            last24 = [r["content"] for r in rows if now - r["ts"] < 86400]
            for w in her_phrases(last24, rows3, others, [], limit=4, names=names):
                if w not in out and not any(w in x or x in w for x in out):
                    out.append(w)
        return out[:10]

    def recent_sizes(self, gid: int, n: int = 3) -> list[int]:
        """她最近几次开口各发了几条（看 qq_reply_effect 里记的消息 id 数）。"""
        out = []
        for r in self.db.conn.execute("SELECT her_ids FROM qq_reply_effect WHERE group_id=? ORDER BY id DESC LIMIT ?",
                                      (gid, n)).fetchall():
            try:
                out.append(len(json.loads(r["her_ids"] or "[]")) or 1)
            except ValueError:
                out.append(1)
        return out

    def recent_her(self, gid: int, n: int = 15, hours: float = 6) -> list[str]:
        return [r["content"] for r in self.db.conn.execute(
            "SELECT content FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts>? ORDER BY id DESC LIMIT ?",
            (gid, time.time() - hours * 3600, n)).fetchall()]

    def too_similar(self, gid: int, text: str) -> bool:
        t = re.sub(r"\s+", "", text)
        if len(t) < 4:
            return False
        th = float(self.gk(gid).get("similar_threshold", 0.75))
        return any(SequenceMatcher(None, t, re.sub(r"\s+", "", r)).ratio() >= th for r in self.recent_her(gid))

    async def react(self, mid, emotion: str = "") -> bool:
        """给一条群消息点个表情（NapCat 的 set_msg_emoji_like）。"""
        fid = face_for(emotion) if emotion else random.choice([76, 13, 66, 182, 178])
        if not mid or fid is None:
            return False
        try:
            await self.ob.call("set_msg_emoji_like", message_id=int(mid), emoji_id=str(fid))
            return True
        except Exception as e:  # noqa: BLE001
            log.debug("点表情失败：%s", e)
            return False

    async def maybe_repeat(self, gid: int) -> bool:
        """群里两个以上的人在复读同一句（短句）：她偶尔也跟一句。不过大模型。"""
        rows = self.db.conn.execute(
            "SELECT user_id, role, content FROM qq_group_messages WHERE group_id=? ORDER BY id DESC LIMIT 3",
            (gid,)).fetchall()
        if len(rows) < 2 or any(r["role"] != "user" for r in rows[:2]):
            return False
        a, b = rows[0], rows[1]
        text = a["content"].strip()
        st = self._st(gid)
        if (text != b["content"].strip() or a["user_id"] == b["user_id"] or not text or len(text) > 15
                or "@" in text or text.startswith("[") or st.last_repeat == text or "http" in text):
            return False
        st.last_repeat = text
        if random.random() >= float(self.gk(gid).get("repeat_chance", 0)):
            return False
        await asyncio.sleep(self.secs("read_delay", gid))
        try:
            mid = await self.ob.send_group(gid, [text_seg(text)])
        except Exception as e:  # noqa: BLE001
            log.info("复读没发出去：%s", e)
            return False
        self._record(gid, self.ob.self_id or 0, self.brain.persona.name, text, mid, role="assistant")
        st.last_reply_ts = time.time()
        st.replies.append(st.last_reply_ts)
        tlog.info("群 %s：跟着复读了「%s」", gid, text)
        return True

    async def _fail_reply(self, gid: int, trigger=None):
        """35.2 P6 所有聊天接口都失败、被叫到的：回一句短的（10 分钟最多一次），别像没听见。"""
        k = f"fail_reply_{gid}"
        if time.time() - float(self.db.get(k, 0) or 0) < 600:
            return
        self.db.set(k, time.time())
        text = random.choice(["脑子卡了一下，等我缓缓再回你", "刚卡住了，一会儿再说", "我这边卡了，稍后回你"])
        try:
            q = [reply_seg(trigger)] if (trigger and getattr(self.ob, "can_quote", True)) else []
            mid = await self.ob.send_group(gid, q + [text_seg(text)])
            self._record(gid, self.ob.self_id or 0, self.brain.persona.name, text, mid, role="assistant")
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：卡住那句也没发出去：%s", gid, e)

    def human_delay(self, gid: int, key: str, scale: float) -> float:
        """她“看到消息”要多久：有 50 个以上的样本时，从这个群群友自己的回复间隔里抽一个（乘 scale，限制在 2~90 秒）；
        不够就用配置里的区间。"""
        if self.gk(gid).get("instant", True):
            return 0.0                                   # 23.0 看到就处理
        lat = self.latency_stats(gid) if self.gk(gid).get("human_latency", True) else {}
        if lat.get("n", 0) >= 50 and lat.get("q"):
            v = random.choice(lat["q"]) * scale * random.uniform(0.8, 1.2)
            return max(2.0, min(90.0, v)) * float(self.gk(gid).get("pace", 1.0))
        return self.secs(key, gid)

    async def _after_wait(self, gid: int):
        """攒了一小会儿的这一批消息：要不要说、等多久、带什么提示，然后说。
        39.0 拆成几段（每段返回 None = 接着往下，返回 False = 这一批就到这）：
        收批 → 先挡（静音 / 复读 / 半夜 / 安静）→ 门控打分 → 拿不准问一下 → 两人快聊 / 在跟别人说 / 额度
        → 读局面 → 记门控日志 → 等一会儿（像人看到消息）→ 拼提示 → 说。"""
        try:                                             # 35.0 被叫到 1 秒、平时 2 秒、热闹 5 秒，一批最多 8 秒
            await asyncio.sleep(self.merge_wait(gid) if hasattr(self, "merge_wait")
                                else float(self.gk(gid)["merge_wait_seconds"]))
            await self.wait_looking(gid, self.look_who(gid), self._st(gid).batch_first_ts)     # 45.0 他发的图还没看完：看完一起接
            if hasattr(self, "wait_videos"):
                await self.wait_videos(gid)                  # 39.1 被叫到、这一批里有正在点开看的视频：先看完再回
        except asyncio.CancelledError:
            return
        bt = self._batch_take(gid)
        for stage in (self._batch_early, self._batch_gate, self._batch_judge, self._batch_quick_room, self._batch_room,
                      self._batch_log, self._batch_delay):
            r = stage(bt)
            if asyncio.iscoroutine(r):
                r = await r
            if r is not None:
                return
        note, may_ignore = self._batch_note(bt)
        await self._batch_speak(bt, note, may_ignore)

    def _batch_take(self, gid: int) -> Batch:
        """把群状态里攒的这一批拿出来（拿完清空）。"""
        st = self._st(gid)
        bt = Batch(gid=gid, st=st, mentioned=st.batch_mentioned, owner=st.batch_owner, trigger=st.batch_trigger,
                   who=st.batch_who, texts=list(st.batch_texts), guess="" if st.batch_mentioned else st.batch_guess,
                   callers=list(st.batch_callers))
        st.batch_guess, st.batch_callers = "", []
        st.batch_mentioned = st.batch_owner = False
        st.batch_trigger, st.batch_who, st.batch_texts = None, "", []
        return bt

    def _requeue(self, bt: Batch, keep_mention: bool = False):
        """这一批还没处理完就被新消息打断了：放回群状态，留给下一轮（以前这四行在四个地方各抄了一遍）。
        keep_mention：等着回的时候被打断，“被叫到”、谁叫的也要留下。"""
        st = bt.st
        if keep_mention:
            st.batch_mentioned = st.batch_mentioned or bt.mentioned
            if bt.mentioned and not st.batch_trigger:
                st.batch_trigger, st.batch_who = bt.trigger, bt.who
        st.batch_texts = bt.texts + st.batch_texts
        st.batch_owner = st.batch_owner or bt.owner
        st.batch_callers = bt.callers + st.batch_callers
        st.batch_guess = st.batch_guess or bt.guess      # 22.0 修：等的时候来了新消息，“多半在跟她说”别丢了

    async def _batch_early(self, bt: Batch) -> bool | None:
        """静音、复读、半夜被叫到（早上再回）、安静时段不主动：这一批就不往下走了。"""
        gid = bt.gid
        if self.muted(gid):                              # 小屋里让这个群先别说话：只记消息
            return False
        if not bt.mentioned and await self.maybe_repeat(gid):
            return False
        bt.now = time.time()
        from aigroup.core.schedule import in_quiet
        bt.quiet = in_quiet(self.brain.now(), self.cfg.get("quiet_hours"))
        if bt.quiet and bt.mentioned and self.gk(gid).get("night_catch_up", True):
            old = self.db.get(f"qq_night_{gid}") or []
            old = [old] if isinstance(old, dict) else list(old)
            self.db.set(f"qq_night_{gid}", (old + [{"who": bt.who, "mid": bt.trigger, "ts": bt.now}])[-6:])
            log.info("群 %s：%s 半夜叫她，她睡了，早上再回", gid, bt.who or "有人")
            return False
        if not bt.mentioned and not bt.guess and bt.texts and self._quiet_for_unprompted(gid, bt.now):
            return False

    def _batch_gate(self, bt: Batch) -> None:
        """门控：这一批的特征 → 想说的概率 p、阈值 thr；冷却、刷屏、安静期、被纠正、问她……合起来先判一次 ok / why。"""
        gid, st = bt.gid, bt.st
        bt.activity = self.her_activity()
        bt.busy = self.busy(bt.activity)
        bt.joined = " ".join(t[2] for t in bt.texts)
        words = self.interests()
        bt.interest = bool(words) and any(w in bt.joined for w in words)
        n10 = sum(1 for t in st.replies if bt.now - t < 600)
        bt.recent = [(r["ts"], r["role"]) for r in self.db.conn.execute(
            "SELECT ts, role FROM qq_group_messages WHERE group_id=? AND ts>?", (gid, bt.now - 300)).fetchall()]
        att = max([st.attention.get(t[1], bt.now) for t in bt.texts] or [0.0])
        bt.waited = bool(st.wait and bt.now < st.wait.get("until", 0) and any(t[1] == st.wait.get("uid") for t in bt.texts))
        if st.wait and (bt.waited or bt.now >= st.wait.get("until", 0)):
            st.wait = None
        bt.waited = bt.waited or bool(bt.guess)                 # 5.0 多半是冲她说的：和“等的人开口了”一样，不受冷却和阈值限制
        ignored = self.ignored_count(gid, bt.now)
        moodf = Mood.feature(self.mood.get(gid, bt.now)) if self.mood is not None else 0.0
        if self.mood is not None:
            self.mood.on_lively(gid, len(bt.recent))
        bt.feats = batch_features(bt.texts, now=bt.now, last_reply_ts=st.last_reply_ts, prev_msg_ts=st.batch_start_prev_ts,
                               recent=bt.recent, owner_spoke=bt.owner, interest=bt.interest, busy=bt.busy, attention=att,
                               energy=st.energy.get(bt.now), cold_minutes=float(self.gk(gid).get("cold_minutes", 15)),
                               ignored=ignored, waited=bt.waited, turns=turn_memory(self.turns_since_her(gid)),
                               mood=moodf)
        bt.p = 1.0 if bt.mentioned else likelihood(bt.feats, self.weights)
        probs, spoke = self.gate.window(gid, bt.now)
        bt.talk = float(self.gk(gid).get("talkativeness", 0.3)) * talk_factor(self.gk(gid).get("talk_curve"), f"{self.brain.now():%H:%M}")
        if hasattr(self, "talk_mult"):                    # 21.1 群里有人让她少说 / 多说；份额超了收紧
            bt.talk *= self.talk_mult(gid, bt.now) * self.share_factor(gid)
        if hasattr(self, "reach_factor"):                 # 31.0 她主动说的话最近有没有人接（0.29~1.43 倍）
            bt.talk *= self.reach_factor(gid, bt.now)
        bt.thr, keep, bt.tie = threshold_ex(probs, min(1.0, bt.talk), spoke)
        bt.burst = sum(1 for r in bt.recent if r[1] == "assistant")      # 23.1 她最近 5 分钟发了几条
        bt.hush = self.hushed(gid, bt.now) if hasattr(self, "hushed") else ""
        # 30.1 被 @ 着纠正（“别当真？？官方声明都出来了”）也要先认一句，以前只在没被叫到时看
        bt.corrected = bool(hasattr(self, "corrected_now") and self.corrected_now(gid, bt.texts, bt.now))
        ask_kinds = {asks_her(str(t[2])) for t in bt.texts[-2:]} - {""}
        bt.asked = bool(bt.guess and bt.guess.split(":")[0] in ("to", "bid") and self.gk(gid).get("asked_bypass", True) and ask_kinds)
        bt.ok, bt.why = decide(mentioned=bt.mentioned, now=bt.now, last_reply_ts=st.last_reply_ts, replies_10min=n10, quiet=bt.quiet,
                         g=self.gk(gid), p=bt.p, thr=bt.thr, backoff_wait=st.backoff.waiting(bt.now), pending=len(bt.texts), tie=bt.tie,
                         rand=random.random(), waited=bt.waited, burst=bt.burst, hush=bt.hush, corrected=bt.corrected,
                         asked=bt.asked, asked_weak=bt.asked and "strong" not in ask_kinds,
                         waited_recent=bt.now - float(st.__dict__.get("waited_free_ts") or 0)
                         < float(self.gk(gid).get("waited_gap_seconds", 180) or 0))
        if bt.ok and bt.why == "等的人开口了":
            st.__dict__["waited_free_ts"] = bt.now           # 36.2 记下这一轮已经免过一次冷却
        if bt.corrected and bt.ok:
            qc = self.quoted_challenge(bt.texts) if hasattr(self, "quoted_challenge") else ""
            if qc:                                     # 31.2 引着她原话质疑：引用就在眼前，别问“哪个”，别许诺“再看看”
                st.talk_note = (st.talk_note or "") + (f"（31.2）他引着你说过的「{qc[:40]}」在质疑你。先正面回这一句："
                                                         "这句要是你没核实就说的、或者说错了，第一句就认（“那句是我没核实就说了”“我说错了，是 X”）；"
                                                         "有依据就直接把依据说出来。别问“哪个”，别说“我再看看 / 再瞅瞅”，一句就够")
            else:
                st.talk_note = (st.talk_note or "") + ("（23.3）刚才有人指出你说错了：先认一句（“啊我看错了”“记错了，是 X”），"
                                                         "一句就够，别辩解、别找补、别开玩笑带过；他说得对不对拿不准就问他来源")
            st.__dict__["admit_ts"] = bt.now
        bt.explore = False
        if (not bt.ok and not bt.mentioned and not bt.quiet and bt.why.startswith("不太想插话") and bt.talk > 0
                and random.random() < float(self.gk(gid).get("explore_rate", 0.02))):
            bt.ok, bt.explore, bt.why = True, True, f"随机试一次（{bt.why}）"      # 少量放行本该拦下的：以后重新拟合时不偏

    async def _batch_judge(self, bt: Batch) -> bool | None:
        """拿不准的：先问你标注训练的小判断器，再问便宜模型“说 / 等 / 不”；刚过阈值一点点的也再问一下。"""
        gid, st = bt.gid, bt.st
        bt.judged = ""
        bt.judge_act = bt.judge_why = ""
        nb = None
        if (not bt.ok and not bt.mentioned and not bt.quiet and bt.why.startswith("不太想插话") and bt.talk > 0 and bt.texts
                and self.gk(gid).get("label_nb", True) and hasattr(self, "label_prob")
                and bt.p >= bt.thr - float(self.gk(gid).get("gate_judge_band", 0.15))):
            nb = self.label_prob(gid, bt.feats, bt.now)                 # 16.0 你判过的标注训练的小判断器：有把握就不用再问大模型
            if nb is not None and nb >= 0.85:
                bt.judged, bt.ok, bt.explore, bt.why = "say", True, True, f"小判断器说该说（{nb:.2f}）"
            elif nb is not None and nb <= 0.15:
                bt.judged = "skip"
        if (not bt.ok and not bt.judged and not bt.mentioned and not bt.quiet and bt.why.startswith("不太想插话") and bt.talk > 0 and bt.texts
                and self.gk(gid).get("gate_judge", True) and bt.p >= bt.thr - float(self.gk(gid).get("gate_judge_band", 0.15))
                and self._allow(f"judge_{gid}", int(self.gk(gid).get("gate_judge_per_hour", 20)))):
            try:
                bt.judged = await self.quick_judge(gid)       # 13.0 拿不准：问一下便宜模型“说 / 等 / 不”
            except asyncio.CancelledError:                 # 问的时候又来了新消息：这批留给下一轮
                self._requeue(bt)
                return False
            jd = (getattr(self, "_judged", {}) or {}).pop(gid, None) or {}
            bt.judge_act, bt.judge_why = jd.get("act", ""), jd.get("why", "")
            if bt.judged == "say":
                bt.ok, bt.explore, bt.why = True, True, f"拿不准，问了一下：{bt.judge_act or '说'}（{bt.p:.2f} / 阈值 {bt.thr:.2f}）"
            elif bt.judged == "wait" and bt.texts:
                st.wait = {"uid": int(bt.texts[-1][1]), "until": bt.now + 150}
                log.info("群 %s：拿不准，先等等看 %s 还说不说", gid, bt.texts[-1][1])
        if (bt.ok and bt.texts and hasattr(self, "borderline")
                and self.borderline(gid, p=bt.p, thr=bt.thr, mentioned=bt.mentioned, explore=bt.explore, judged=bt.judged, quiet=bt.quiet)
                and not bt.waited and self._allow(f"judge_{gid}", int(self.gk(gid).get("gate_judge_per_hour", 20)))):
            try:                                           # 21.0 刚过阈值一点点：再问一下（大模型倾向说得太早）
                bt.judged = await self.quick_judge(gid)
            except asyncio.CancelledError:
                self._requeue(bt)
                return False
            jd = (getattr(self, "_judged", {}) or {}).pop(gid, None) or {}
            bt.judge_act, bt.judge_why = jd.get("act", ""), jd.get("why", "")
            if bt.judged != "say":
                bt.ok, bt.why = False, f"刚过阈值（{bt.p:.2f} / {bt.thr:.2f}），再问了一下：{bt.judge_act or '不说'}"
                if bt.judged == "wait":
                    st.wait = {"uid": int(bt.texts[-1][1]), "until": bt.now + 150}

    def _batch_quick_room(self, bt: Batch) -> None:
        """两个人正聊得快、在跟别人说（@ / 回复别人）、主动额度用完：先不插。"""
        gid = bt.gid
        if bt.ok and not bt.mentioned and not bt.guess and bt.texts and hasattr(self, "room_hot"):
            rm = self.check_mode(gid, "room_read")
            hot = self.room_hot(gid, bt.now) if rm != "off" else ""
            if hot:                                        # 22.3 两个人正聊得快、跟她无关：别插
                self.check_log(gid, "room_read", rm, "", hot)
                if rm == "on":
                    bt.ok, bt.why = False, f"{hot}，先不插"
        if bt.ok and not bt.mentioned and not bt.corrected and not bt.asked and bt.texts:
            if not bt.guess and hasattr(self, "to_others") and self.to_others(gid, bt.texts):
                bt.ok, bt.why = False, "在跟别人说（@ / 回复别人的）"           # 35.2 P4 有人 @ 别人“蹲到告诉我”，她接“你要蹲啥”
            elif hasattr(self, "budget_left"):
                bl = self.budget_left(gid, bt.now)
                soft = (self.budget_soft(gid, bl, p=bt.p, thr=bt.thr, guess=bt.guess, now=bt.now)
                        if bl and hasattr(self, "budget_soft") else "")
                if soft:
                    bt.why = soft                                       # 39.0 时段份额用完、这句又很想说：软放行（一个时段一句）
                    log.info("群 %s：%s", gid, soft)
                elif bl:
                    bt.ok, bt.why = False, bl                           # 35.2 P8 门控日志里看得到“额度用完”

    async def _batch_room(self, bt: Batch) -> bool | None:
        """36.0 局面判断：说过别理他、被嫌那句不回嘴、问大家 / 追问她、冷却中他接着跟她说、冷场和图、聊久了……"""
        st = bt.st
        # ---- 36.0 局面判断（A1）/ 被嫌那句不回嘴 / 冷场和图（A4）/ 别理我、聊久了（B7） ----
        bt.rnote = ""
        bt.room = {}
        if bt.texts and not bt.quiet and hasattr(self, "read_room"):
            self._room_guard(bt)
            r = await self._room_read(bt)
            if r is not None:
                return r
            self._room_tail(bt)
        if bt.ok and bt.rnote:
            st.talk_note = (st.talk_note or "") + bt.rnote

    def _room_guard(self, bt: Batch) -> None:
        """说过别理他；被嫌那句（闭嘴 / 催命鬼 / “？”）不回嘴，叫到她时只认一句。"""
        gid = bt.gid
        if bt.ok and not bt.mentioned and all(self.opted_out(gid, t[1]) for t in bt.texts):
            bt.ok, bt.why = False, "他说过别理他（36.0）"
        if bt.ok and (bt.mentioned or bt.guess):
            hr = self.hush_reply_guard(gid, bt.texts, bt.now)
            realq = any(re.search(r"[？?]", str(t[2])) and len(re.sub(r"\[[^\]]*\]|@\S+", "", str(t[2])).strip()) > 6
                        and not self.HUH.search(str(t[2])) for t in bt.texts[-2:])
            if hr and not bt.mentioned and not realq:
                bt.ok, bt.why = False, hr                       # 没 @ 她、多半冲她说的“闭嘴 / 催命鬼”：不接（11-07、11-08）
                if hasattr(self, "hush") and not self.hushed(gid, bt.now) and not hr.startswith("可能"):
                    self.hush(gid, hr[:30], now=bt.now)      # 38.6 “？”“何意味”这类弱信号只这一轮不接，不进安静期
            elif hr and hr.startswith("可能"):
                bt.rnote += "（38.6）他刚回了个“？”这类的话：多半没看懂、或者觉得你答偏了，换个说法一句话说清，别回嘴"
            elif hr:
                bt.rnote += ("（36.0）他刚嫌你 / 叫你少说：只回一句认了（“行我闭麦”“好，不催了”），不回嘴、不解释、不逗他；"
                          "他还问了正经问题就认一句再答")

    async def _room_read(self, bt: Batch) -> bool | None:
        """读局面（便宜模型）：和她无关的别插；有人在问大家 / 追问她，额度用完也接一句；她刚答完对方接着冲她说，冷却中也接一句。"""
        gid, st = bt.gid, bt.st
        her_recent = bt.now - float(st.last_reply_ts or 0) < 300
        quota_ask = (not bt.ok and not bt.mentioned and "额度用完" in bt.why and bool(self.gk(gid).get("budget_ask_free", 1))
                     and any(ASK_HINT.search(str(t[2] or "")) for t in bt.texts[-3:]))     # 38.6 额度用完时有人在问：看一眼局面
        if (bt.ok and not bt.mentioned) or her_recent or (not bt.ok and bt.why.startswith("不太想插话")) or quota_ask:
            try:
                bt.room = await self.read_room(gid, bt.now)
            except asyncio.CancelledError:
                self._requeue(bt)
                return False
            if st.taking(bt.now):
                bt.room = {**bt.room, "venting": ""}       # 45.0 他应了她要帮的忙：这会儿要的是结果，不是安慰
            rs, rn = self.room_verdict(gid, bt.room, mentioned=bt.mentioned, guess=bt.guess, now=bt.now, asked=bt.asked)
            if bt.ok and rs and not bt.corrected:
                bt.ok, bt.why = False, rs
            bt.rnote += rn
            if not bt.ok and not bt.mentioned and bt.why.startswith("不太想插话") and self.room_speak_ok(gid, bt.room):
                bt.ok, bt.why = True, "局面：被纠正 / 有你没答的追问，放行（36.0）"
            if (quota_ask and not bt.ok and not rs and (bt.room.get("ask_all") or bt.room.get("open_ask"))
                    and hasattr(self, "ask_free_ok") and self.ask_free_ok(gid, bt.now)):
                bt.ok, bt.why = True, "局面：有人在问大家 / 在问你，额度用完也接一句（38.6）"
            if (not bt.ok and not bt.mentioned and bt.why == "冷却中" and not rs and not bt.hush and self.room_to_her(bt.room)
                    and self.gk(gid).get("cooldown_to_her", True) and bt.now - float(st.last_reply_ts or 0) < 90
                    and bt.burst < int(self.gk(gid).get("burst_max", 4) or 4)
                    and bt.now - float(st.__dict__.get("to_her_free_ts") or 0)
                    > float(self.gk(gid).get("waited_gap_seconds", 180) or 0)):
                # 38.7 她刚答完，对方紧接着冲她说（推荐完他回“不要这么火的”）：冷却中也接一句，一轮只一次
                # （11-20 这句被冷却吞了，冷却过了也没补，18 分钟后别人替她答的）
                st.__dict__["to_her_free_ts"] = bt.now
                bt.ok, bt.why = True, "局面：接着你刚说的话在跟你说，冷却中也接一句（38.7）"
                bt.rnote += "（38.7）他在接你刚说的那句：就回这一件事，一句"

    def _room_tail(self, bt: Batch) -> None:
        """冷场和图的闸（局面说冲她说的就不拦）；聊久了、问她推荐先接他自己提过的。"""
        gid = bt.gid
        if bt.ok and not bt.mentioned and not bt.guess and not bt.corrected and not bt.asked:
            # 38.7 局面判断说这几句是冲她说的（隔了很久才有人回她那句）：冷场那道闸不拦
            # （11-16 52 分钟后有人接她的话，被“连着没人接，先收着”拦了两次）
            mg = self.media_gate(gid, bt.texts, bt.now) or ("" if self.room_to_her(bt.room) else self.cold_gate(gid, bt.p, bt.thr, bt.now))
            if mg:
                bt.ok, bt.why = False, mg
        if bt.ok and (bt.mentioned or bt.guess):
            bt.rnote += self.long_chat_note(gid, bt.texts[-1][1], bt.now)
        if bt.ok and (bt.mentioned or bt.guess or bt.asked) and hasattr(self, "own_mentions_note"):
            bt.rnote += self.own_mentions_note(gid, bt.texts, bt.now)       # 36.3 问她推荐 / 看法：先接他自己刚提过的
    async def _batch_log(self, bt: Batch) -> bool | None:
        """记门控日志。"""
        gid = bt.gid
        bt.gate_id = None
        if bt.texts and not bt.quiet:
            bt.gate_id = self.gate.add(gid, bt.mentioned, bt.p, bt.thr, bt.ok, bt.feats, explore=bt.explore, judge=bt.judged,
                                    act=bt.judge_act, why=bt.judge_why or ("" if bt.mentioned else bt.why))
        if not bt.ok:
            log.debug("群 %s：不说话（%s）", gid, bt.why)
            return False

    async def _batch_delay(self, bt: Batch) -> bool | None:
        """像人一样过一会儿再看到：被叫到回得快（最多拖 mention_read_cap 秒），忙的时候慢；等的时候来了新消息就留给下一轮。"""
        gid, st = bt.gid, bt.st
        log.info("群 %s：%s", gid, bt.why)
        if bt.mentioned:
            delay = self.secs("busy_delay_minutes", gid) * 60 if bt.busy else self.human_delay(gid, "read_delay", 0.5)
            if not bt.busy:                                 # 21.1 被叫到：回得快 = 有连接感（Templeton 2022），看到消息最多拖这么久
                delay = min(delay, float(self.gk(gid).get("mention_read_cap", 20)))
        else:
            delay = self.human_delay(gid, "notice_delay", 1.0)
        if st.mention_due and bt.now - st.mention_due > 120:
            st.mentioned_since = st.mention_due = 0.0    # 上次定的时刻早过了（中间没回成）：这次重新算
        if bt.mentioned and st.mention_due:
            delay = max(0.0, st.mention_due - bt.now)       # 18.1 已经定好什么时候回：新消息不让她重新等
        if bt.mentioned and st.mentioned_since and bt.now - st.mentioned_since > 600:
            delay = 0                                    # 叫她已经等了 10 分钟（中间一直有新消息）：别再拖
        st.last_wait = delay + (bt.now - st.mentioned_since if bt.mentioned and st.mentioned_since else 0)
        if delay > 0:
            if bt.mentioned and not st.mentioned_since:
                st.mentioned_since = bt.now
            if bt.mentioned and not st.mention_due:
                st.mention_due = bt.now + delay
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                # 等着回的时候群里又来了新消息：把“被叫到”这些留给下一轮，别丢了
                self._requeue(bt, keep_mention=True)
                self.gate.drop(bt.gate_id)
                return False
        bt.waited_for = (bt.now - st.mentioned_since) if (bt.mentioned and st.mentioned_since) else 0.0
        st.mentioned_since = st.mention_due = 0.0

    def _batch_note(self, bt: Batch) -> tuple[str, bool]:
        """这次说话带的提示：有人让她少说点、掉线回来、正在忙、好几个人叫她、被同一个人连着叫、问过的别再问、判断选的动作、多半冲她说的。"""
        gid, st = bt.gid, bt.st
        note = ""
        if getattr(st, "talk_note", ""):                 # 21.1 有人让她少说点 / 多说点
            note += st.talk_note
            st.talk_note = ""
        if bt.waited_for and hasattr(self, "offline_note"):
            note += self.offline_note(gid, bt.waited_for)
        if bt.busy and bt.activity:
            note = f"你现在正在：{bt.activity}。" + ("偷空看了眼手机，回一句就好。" if bt.mentioned else "抽空看了眼群。")
        task = st.taking(bt.now)
        if task:
            note += (f"（45.0）你刚说过「{task['offer']}」，{task['name']}应了：「{task['text']}」。当真，现在就办，别当玩笑带过，也别反问他是不是当真："
                     "把查到的直接给他（具体到名字、时间、去哪看），一两条说完；条件没说全就照你对他的了解先给几个，末尾问一句合不合适；"
                     "没查到就照实说查了什么、没有合适的。别再许诺一遍“我帮你查”。")
        many = list(dict.fromkeys(n for n, _ in bt.callers))
        if len(many) >= 2:
            note += ("这一批里好几个人在叫你：" + "；".join(f"{n}：「{t}」" for n, t in bt.callers[-4:])
                     + "。每个人都回应到（一条里一起回、或者分两条都行），别只回一个。")
        may_ignore = False
        if bt.mentioned and bt.texts:
            cu = next((t[1] for t in bt.texts if t[0] == bt.trigger), bt.texts[-1][1])
            calls, answered = self.pester_count(gid, cu, bt.now)
            lim = int(self.gk(gid).get("pester_calls", 4) or 0)
            if lim and calls >= lim:
                # 13.2 同一个人一会儿工夫叫了她好几次：多半在逗她 / 刷屏，回得越来越短，可以不回
                may_ignore = True
                note += (f"{bt.who or '他'}这 15 分钟里已经叫了你 {calls} 次（你回了 {answered} 次）。"
                         "要是他在逗你、刷屏、绕圈子、想让你说你不想说的话：这次可以不回（act 写 skip），"
                         "要回就一条、几个字，别接他的茬往下聊，也别再追问你问过的事；他要是正经在问事情，就照常好好回。")
                log.info("群 %s：%s 15 分钟里叫了她 %d 次，降温", gid, bt.who or cu, calls)
            her_q = self.her_questions(gid, bt.now)
            if her_q:
                note += ("你刚才已经问过：" + "；".join(f"「{q}」" for q in her_q)
                         + "。对方没正面回答就算了，别再问一遍同样的问题。")
        if bt.judge_act and bt.judge_act in JUDGE_ACTS and JUDGE_ACTS[bt.judge_act][2]:
            note += f"（这次适合「{bt.judge_act}」：{JUDGE_ACTS[bt.judge_act][2]}）"     # 20.0 判断时选的动作 → 一句做法
        if bt.guess:
            how, _, gname = bt.guess.partition(":")
            if how == "bid":
                gname, _, her_line = gname.partition(":")
                note += (f"{gname}刚才那句在接你之前对他说的话（你说的是「{her_line}」）。接住他：回一句，哪怕很短、哪怕只是笑一下、"
                         "认个怂、怼回去；别装没看见，也别把你那句再说一遍。真的是在跟别人说，才 skip。")
            elif how == "about":
                note += (f"{gname}刚才在说你（“它”“机器人”说的是你）。想回就回一句（被说不聪明可以不服气地怼回去、被夸就得意一下），"
                         "当成群里的梗，别解释自己是怎么做的；没什么好说的就 skip。")
            else:
                note += (f"{gname}刚才那句没 @ 你，但多半是冲你说的（你刚说完话，他接着说）：是的话就接住、给个具体的回答；"
                         "要是其实在跟别人说，就 skip。")
            bt.who = bt.who or gname
        return note, may_ignore

    async def _batch_speak(self, bt: Batch, note: str, may_ignore: bool) -> None:
        """拿着锁说；说完（或者没说成）看看说话时群里又来的新消息。"""
        gid, st = bt.gid, bt.st
        st.speaking = True                               # 从这里开始不会被新消息打断
        try:
            async with st.lock:
                try:
                    said = await self.speak(gid, mentioned=bt.mentioned, owner_spoke=bt.owner, trigger=bt.trigger, who=bt.who,
                                     note=note, interest=bt.interest, gate_id=bt.gate_id, focus=list(dict.fromkeys([t[1] for t in bt.texts] + self.alias_hits(bt.joined))),
                                     query=bt.joined, last_is_sticker=bool(bt.texts and bt.texts[-1][3].get("sticker")),
                                     may_ignore=may_ignore, bid=bt.guess.startswith("bid:"),
                                     asked=bool(bt.asked or (bt.room or {}).get("ask_all")))
                    if said:
                        st.task = {}                                    # 45.0 应了的那件事办过了
                    if said and not bt.mentioned and hasattr(self, "note_media_comment"):
                        self.note_media_comment(gid, bt.texts)          # 36.0 A4 图 / 位置一小时主动点评一次
                    if bt.guess.startswith("bid:") and hasattr(self, "note_bid"):
                        self.note_bid(gid, "", "", answered=bool(said))
                except Exception as e:  # noqa: BLE001
                    log.warning("群 %s 回复失败：%s", gid, e)
                    if bt.mentioned and "接口都失败" in str(e) and self.gk(gid).get("chat_fail_reply", True):
                        await self._fail_reply(gid, bt.trigger)       # 35.2 P6 叫到她却没想出来：回一句短的
        finally:
            st.speaking = False
            if st.batch_texts and (not st.pending or st.pending.done() or st.pending is asyncio.current_task()):
                st.pending = self._spawn(self._after_wait(gid))      # 她说话时群里来的新消息：接着看

    async def speak(self, gid: int, mentioned: bool, owner_spoke: bool, trigger: int | None, who: str,
                    why: str | None = None, note: str = "", interest: bool = False, gate_id: int | None = None,
                    focus: list[int] | None = None, query: str = "", last_is_sticker: bool = False, web: str = "",
                    must: bool = False, _rethink: int = 0, may_ignore: bool = False, pitch: bool = False,
                    bid: bool = False, manual: bool = False, may_rewrite: bool = False, asked: bool = False) -> bool:
        """问大模型、质检、发。why 为空 = 在接群友的话（跳过时才算进退避）；冒泡、欢迎新人、小屋 nudge 会给 why。
        must：生日、约好的事、打气这类“这次一定要说”的，不受每天主动开口的预算限制，新消息来了也照样说（会重新想）。
        may_rewrite（37.1）：发前检查说有毛病时，能不能让她改写一次。只有被叫到、你在小屋点的、群友让她设的提醒、
        她答应过的事、生日过节才改写；想念、打气、跟进这些主动的 must 只在她写的两个说法里挑，都不行就不说
        （11-11 想念 @ 被拦了一句像查岗的，改写成“一天没冒泡了 出来吱一声”又发了）。"""
        tn = Turn(gid=gid, mentioned=mentioned, owner_spoke=owner_spoke, trigger=trigger, who=who, why=why, note=note,
                  interest=interest, gate_id=gate_id, focus=focus, query=query, last_is_sticker=last_is_sticker, web=web,
                  must=must, rethink=_rethink, may_ignore=may_ignore, pitch=pitch, bid=bid, manual=manual,
                  may_rewrite=may_rewrite, asked=asked)
        st = tn.st = self._st(gid)
        tn.start = time.time()
        tn.trace = new_trace(gid)
        tn.tm = {"wait": round(float(getattr(st, "last_wait", 0) or 0), 1)}   # 21.1 每一段花了几秒（小屋回放里看慢在哪）
        st.last_wait = 0.0
        tn.replying = why is None and not mentioned
        # 39.0 一次说话分成几段（每段返回 None = 接着往下，返回 True / False = 这次就到这）：
        #   拦一下 → 写稿（问大模型）→ 新消息重想 → 读计划 → 挑句子 → 整理（表情包 / 刹车 / 出口）→ 发
        for stage in (self._speak_gates, self._speak_draft, self._speak_fresh, self._speak_plan, self._speak_pick,
                      self._shape_content, self._shape_guard, self._shape_final):
            r = stage(tn)
            if asyncio.iscoroutine(r):
                r = await r
            if r is not None:
                return bool(r)
        return await self._speak_send(tn)

    async def _speak_again(self, tn: Turn, **change) -> bool:
        """同一次说话带着新情况重新来一遍（想好了还没发群里又来了话、写稿时他又说了）。"""
        kw = dict(mentioned=tn.mentioned, owner_spoke=tn.owner_spoke, trigger=tn.trigger, who=tn.who, why=tn.why,
                  note=tn.note, interest=tn.interest, gate_id=tn.gate_id, focus=tn.focus, query=tn.query,
                  last_is_sticker=tn.last_is_sticker, web=tn.web, must=tn.must, _rethink=tn.rethink + 1,
                  may_ignore=tn.may_ignore, pitch=tn.pitch, bid=tn.bid, manual=tn.manual, may_rewrite=tn.may_rewrite,
                  asked=tn.asked)
        kw.update(change)
        return await self.speak(tn.gid, **kw)

    def _speak_gates(self, tn: Turn) -> bool | None:
        """没被叫到时先看：今天主动额度、这个时段的额度、安静期、说完没人接 / 深夜。拦下返回 False。"""
        gid, st = tn.gid, tn.st
        cap = int(self.gk(gid).get("unprompted_per_day", 0) or 0)
        if not tn.mentioned and not tn.must and cap and self.unprompted_today(gid) >= cap:      # 13.0 每天主动开口的总预算（插话、冒泡、分享共用）
            log.info("群 %s：今天主动说的够多了（%d 次），这次不说", gid, cap)
            self.gate.mark(tn.gate_id, spoke=False)
            return False
        if not tn.mentioned and not tn.must and tn.why is not None and hasattr(self, "budget_left"):
            bl = self.budget_left(gid)                       # 35.2 P8 冒泡、分享、等等再说：额度按时段摊（接话在门控里算过）
            if bl:
                log.info("群 %s：%s，这次不说", gid, bl)
                self.gate.mark(tn.gate_id, spoke=False)
                return False
        if (not tn.mentioned and not tn.manual and hasattr(self, "preflight") and self.gk(gid).get("hush_all_paths", True)
                and self.hushed(gid) and time.time() - float(st.__dict__.get("admit_ts") or 0) > 120):
            # 35.2 P1 安静期：提醒、跟进、想念、分享这些 must 的也先不说（提醒会顺延再试；11-03 10:44 被叫闭嘴 6 分钟就去催“说好的部署”）
            log.info("群 %s：安静中（%s），主动的这句先不说", gid, self.hushed(gid))
            self.gate.mark(tn.gate_id, spoke=False)
            return False
        if tn.why is not None and not tn.mentioned and not tn.must and hasattr(self, "lonely_reason"):
            lonely = self.lonely_reason(gid)                 # 19.1 说完没人接不追发、深夜没人不主动
            if lonely:
                log.info("群 %s：%s，这次不主动说", gid, lonely)
                self.gate.mark(tn.gate_id, spoke=False)
                return False

    async def _speak_draft(self, tn: Turn) -> None:
        """拼提示词、问大模型写稿（计划 JSON：想法、对谁、说什么、另外几种说法……）。"""
        gid, b = tn.gid, self.brain
        tn.last_id = int(self.db.conn.execute("SELECT IFNULL(MAX(id), 0) m FROM qq_group_messages WHERE group_id=?",
                                           (gid,)).fetchone()["m"])
        tn.web = await self._prepare(gid, tn.mentioned, tn.who, tn.trigger, tn.why, tn.web, tn.tm)
        if hasattr(self, "pointer_missing"):
            last_u = [(r["qq_msg_id"], r["user_id"], str(r["content"] or "")) for r in self._rows(gid, 3) if r["role"] == "user"][-1:]
            if last_u and self.pointer_missing(gid, last_u, time.time()):
                tn.note += ("（30.2）他说“在这 / 看这个”，可你这边根本没收到（聊天里没有图、链接、文件）：先回一句“没刷出来，你再发一下？”，"
                         "别说“我看了 / 回头看”；你自己查到的可以补一句，说清是“我自己查的”。")
        t_b = time.time()
        tn.messages = await self.build_messages(gid, tn.mentioned, tn.owner_spoke, tn.who, tn.why,
                                             note=tn.note + self.moment_of(tn).note, interest=tn.interest,
                                             query=tn.query, focus=tn.focus, web=tn.web,
                                             flags={"pestered"} if tn.may_ignore else None)
        if tn.gate_id:                                      # 20.1 这次去掉了哪段 / 加没加锚点：周报里比被接率
            self.gate.note_drift(tn.gate_id, (getattr(self, "_drift", {}) or {}).get(gid, ""))
        t_l = time.time()
        tn.tm["prompt"] = round(t_l - t_b, 1)                # 29.0 拼提示词（召回、画像、天气……）
        v2t = (float(self.gk(gid).get("chat_temperature", 1.1) or 1.1)
               if hasattr(self, "v2") and self.v2(gid) else None)              # 33.0 v2 温度高一点（默认 0.9 太像客服）
        tn.raw = await b.llm.chat(tn.messages, role=str(self.gk(gid).get("route") or "chat"),
                               json_mode=bool(self.gk(gid).get("plan_json", True)), temperature=v2t,
                               schema=schemas.plan_for(tn.messages))
        tn.tm["llm"] = round(time.time() - t_l, 1)
        tlog.info("群 %s 原文：%s", gid, tn.raw)
        if hasattr(self, "shadow_after"):                # 39.0 候场模型（GPT）陪跑：同一份提示词也问它，只存不发、不等它
            self.shadow_after(gid, str(self.gk(gid).get("route") or "chat"), tn.messages, tn.raw,
                              json_mode=bool(self.gk(gid).get("plan_json", True)), temperature=v2t, trace=tn.trace)

    async def _speak_fresh(self, tn: Turn) -> bool | None:
        """写稿的时候群里又来了话：冒泡 / 分享就不说了；接话的带上新消息重新想（最多 rethink_max 次）。"""
        gid, st = tn.gid, tn.st
        # 45.0 先说了话、图后发的：她写的时候图正在看，等看完带着图重新想，别没看到图就答、看完又答一遍
        late = tn.why is None and await self.wait_looking(gid, None if points_at(tn.query) else set(tn.focus or []))
        fresh = self.db.conn.execute("SELECT COUNT(*) n, IFNULL(MAX(to_her), 0) h FROM qq_group_messages "
                                     "WHERE group_id=? AND role='user' AND id>?", (gid, tn.last_id)).fetchone()
        # 27.0 想的时候有人说了“别提了 / 压力很大 / 别问了”（10-27 11:39：“别提答辩了好吗我真的慌”之后她还是发了“祝你答辩老师温柔点”）：
        # 不管 rethink_max，重新想一次
        stop_new = bool(fresh["n"]) and self.gk(gid).get("rethink_on_stop", True) and any(
            STOP_RX.search(own_words(r["content"])) for r in self.db.conn.execute(
                "SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' AND id>?", (gid, tn.last_id)))
        if fresh["n"] and (fresh["h"] or stop_new or late or fresh["n"] >= int(self.gk(gid).get("rethink_min_new", 2))):
            if tn.why is not None and not tn.mentioned and not tn.must:  # 冒泡、分享时群里突然热闹了：这句不说了，照常看新消息
                log.info("群 %s：想说的时候群里来了 %d 条新消息，这句先不说", gid, fresh["n"])
                self.gate.mark(tn.gate_id, spoke=False)
                return False
            if tn.rethink < max(int(self.gk(gid).get("rethink_max", 2)), 1 if stop_new or late else 0):
                # 13.0 想好了还没发、群里又说了几句（或者有人叫她）：带上新消息重新想（MaiBot 的“新消息打断重想”）
                log.info("群 %s：还没发出去就来了 %d 条新消息，重新想一遍", gid, fresh["n"])
                if st.batch_mentioned:
                    tn.mentioned, tn.who = True, tn.who or st.batch_who
                    tn.trigger = tn.trigger or st.batch_trigger
                tn.owner_spoke = tn.owner_spoke or st.batch_owner
                if st.batch_callers:
                    tn.note += ("（刚才又有人叫你：" + "；".join(f"{n}：「{t}」" for n, t in st.batch_callers[-4:])
                             + "，都回应到）")
                st.batch_mentioned = st.batch_owner = False
                st.batch_trigger, st.batch_who, st.batch_texts, st.batch_callers, st.batch_guess = None, "", [], [], ""
                new = [int(r["user_id"]) for r in self.db.conn.execute(
                    "SELECT user_id FROM qq_group_messages WHERE group_id=? AND role='user' AND id>?", (gid, tn.last_id))]
                return await self._speak_again(tn, focus=list(dict.fromkeys([*(tn.focus or []), *new])),
                                               query=self._recent_text(gid))

    async def _speak_plan(self, tn: Turn) -> bool | None:
        """读大模型写的计划：解析不了就不发原文；按计划点表情 / 不说 / 拿出几种说法和引用哪条。"""
        gid, st, b = tn.gid, tn.st, self.brain
        mo = self.moment_of(tn)                    # 41.0 先分清这一刻要哪种回应，再定这一轮最多几条（chat/moment.py）
        tn.moment, tn.mb = mo.kind, mo.bubbles
        if time.time() - float(st.__dict__.get("admit_ts") or 0) < 120:
            tn.mb = 1                                         # 23.3 被纠正后认错：一句就够
        tn.use_plan = bool(self.gk(gid).get("plan_json", True))
        tn.tmap = self._tmap.get(gid, {}) if tn.use_plan else {}
        tn.plan = self.parse_plan(tn.raw) if tn.use_plan else None
        if tn.plan is not None and tn.moment:
            tn.plan["moment"] = tn.moment              # 存进回放：小屋“每一轮”、周报按种类看
        tn.quote, tn.target_uid = (tn.trigger if tn.mentioned else None), None
        tn.cands = []
        tn.sticker = ""
        tn.kind = ""
        tn.far_dist, tn.tgt_row = 0, None        # 22.0 回的是几条以前的话（微信不能引用时要点名）、回的那条
        tn.listen_task = None                 # 23.0 听者和发前检查同时跑

        if tn.use_plan and tn.plan is None:
            # 解析失败：绝不把原文发出去（1.4 会把 {"think": …} 当成普通回复发进群）
            log.warning("群 %s：大模型没按格式输出，这次不发原文", gid)
            if not tn.mentioned:
                return self._turn_skip(tn, "parse_fail")
            looks_json = "{" in (tn.raw or "") or re.search(r'"(think|act|say)"', tn.raw or "")
            fb = None if looks_json else parse_group_reply(tn.raw, b.persona.name, tn.mb)
            tn.cands = [fb] if fb else [[random.choice(["？", "嗯？", "在呢"])]]
        elif tn.plan is not None:
            r = await self._plan_follow(tn)
            if r is not None:
                return r
        else:
            r = await self._plan_text(tn)
            if r is not None:
                return r
        if self.names_off(gid):     # 5.0 不叫名字的群：[@名字] 也不用，靠引用
            tn.cands = [c2 for c2 in ([b2 for b2 in (AT_RE.sub("", x).strip() for x in c) if b2] for c in tn.cands) if c2]

    async def _plan_follow(self, tn: Turn) -> bool | None:
        """计划 JSON 里写了什么就照着办：先记下想法 / 看图 / 憋着的话 / 等谁，再看对谁、做什么（说 / 点表情 / 不说），最后拿出几种说法。"""
        self._plan_notes(tn)
        tgt = tn.tmap.get(tn.plan["to"]) if tn.plan["to"] else None
        if tgt and tgt["role"] == "user":
            tn.target_uid = int(tgt["uid"])
            tn.tgt_row = tgt
            tn.far_dist = sum(1 for k, v in tn.tmap.items() if k > tn.plan["to"] and v["role"] == "user")
        r = await self._plan_act(tn, tgt)
        if r is not None:
            return r
        await self._plan_cands(tn, tgt)

    def _plan_notes(self, tn: Turn) -> None:
        """想法、看图三步、憋着的话（hold）、等某个人开口（next）：只记下来，不决定说不说。"""
        gid, st = tn.gid, tn.st
        tn.kind = tn.plan["kind"]
        if tn.plan["think"]:
            tlog.info("群 %s 她想（%s）：%s", gid, tn.kind or "-", tn.plan["think"])
        if tn.plan.get("image"):                          # 22.4 看图三步
            im = tn.plan["image"]
            tlog.info("群 %s 看图：是「%s」；为什么发：%s；打算：%s", gid, im.get("is", ""),
                      "、".join(f"{w['guess']}（{w['conf']}）" for w in im.get("why") or []) or "没写", im.get("how", ""))
        if tn.plan.get("hold") and self.gk(gid).get("hold_thoughts", True):
            self.hold_thought(gid, tn.plan["hold"], tn.plan.get("think", ""))
        nxt = tn.plan.get("next")
        if nxt and isinstance(nxt, dict):
            try:
                wt = tn.tmap.get(int(str(nxt.get("wait_for")).lstrip("#")))
            except (TypeError, ValueError):
                wt = None
            if wt and wt["role"] == "user":
                try:
                    want = float(re.sub(r"[^\d.]", "", str(nxt.get("timeout") or "")) or 180)
                except ValueError:                       # “3分钟”这种：按 180 秒
                    want = 180.0
                if "分" in str(nxt.get("timeout") or ""):
                    want *= 60
                secs = min(float(self.gk(gid).get("wait_max_seconds", 600)), max(30.0, want))
                st.wait = {"uid": int(wt["uid"]), "until": time.time() + secs}
                log.info("群 %s：她在等 %s 开口（%d 秒内）", gid, wt["name"], secs)

    async def _plan_act(self, tn: Turn, tgt: dict | None) -> bool | None:
        """和她无关就不说；要不要先问听者；点表情（微信点不了就改成说）；计划写了不说就不说。"""
        gid, st = tn.gid, tn.st
        if tn.replying and tn.plan["act"] == "say" and tn.kind in ("S1", "S2"):     # 只管接群友话；冒泡、欢迎、nudge 不管
            log.info("群 %s：她判断这和她无关（%s），不说", gid, tn.kind)
            tn.plan["act"] = "skip"
        if (tn.plan["act"] == "say" and not tn.mentioned and not tn.must and not tn.bid and (tn.replying or tn.pitch)
                and hasattr(self, "listen") and str(self.gk(gid).get("listener_mode", "auto")) != "off"):
            # 21.1 独立的听者判时机（她自己的自评不可信）；影子模式只记不拦
            # 23.0 先发出去问，和下面的发前检查同时跑，检查完再看听者怎么说
            tn.listen_task = asyncio.ensure_future(self.listen(gid, tn.plan["say"]))
        if tn.plan["act"] == "react" and not getattr(self.ob, "can_react", True):
            tn.plan["act"] = "say" if tn.plan["cands"] else "skip"          # 微信点不了表情：有话就说，没话就算了
        if tn.plan["act"] == "react":
            mid = (tgt or {}).get("mid") or tn.trigger or self._last_user_mid(gid)
            await self.react(mid, tn.plan["react"] or "开心")
            self.gate.mark(tn.gate_id, spoke=False, llm_skip=not tn.mentioned, kind=tn.kind)
            st.backoff.spoke()
            self._turn_done(tn, "react")
            if tn.mentioned:                                  # 被叫到、点了表情就算回应了，不再补一句“嗯？”
                st.last_reply_ts = time.time()
                return True
            return False
        if tn.plan["act"] == "skip" and (not tn.mentioned or tn.may_ignore):
            if tn.mentioned:
                log.info("群 %s：被同一个人连着叫，这次不回", gid)
            return self._turn_skip(tn)

    async def _plan_cands(self, tn: Turn, tgt: dict | None) -> None:
        """把计划里的几种说法拆成气泡；文言那句；表情包；引用哪条。"""
        gid, b = tn.gid, self.brain
        cap = {"short": 1, "mid": min(2, tn.mb), "long": tn.mb}.get(tn.plan["len"], tn.mb)
        for c in tn.plan["cands"][:max(1, int(self.gk(gid).get("candidates", 2)))]:
            # len 只是提示：模型写了两条（比如分别回两个人）就照两条发，别硬拼成一条
            bb = parse_group_reply("|||".join(c), b.persona.name, max(1, min(tn.mb, max(cap, len(c)))))
            if bb:
                tn.cands.append(bb)
        if tn.cands and tn.plan.get("wy") and self.gk(gid).get("wenyan_cand", False) and hasattr(self, "wenyan_cand"):
            # 38.4 多一句“文言 → 白话”的说法，和另外几句一起挑（挑不挑它由 choose 说了算）
            t_y = time.time()
            wtxt = await self.wenyan_cand(gid, tn.plan["wy"], str((tgt or {}).get("content") or "") if tgt else "")
            tn.tm["wenyan"] = round(time.time() - t_y, 1)
            wb = parse_group_reply(wtxt, b.persona.name, max(1, min(tn.mb, max(cap, 1)))) if wtxt else []
            if wb and wb not in tn.cands:
                tn.cands.append(wb)
                tn.plan["wy_k"] = len(tn.cands) - 1
        tn.sticker = tn.plan.get("sticker") or ""
        tn.quote = None
        no_names = self.names_off(gid)
        if tgt and tgt.get("mid") and tgt["role"] == "user":
            idx = tn.plan["to"]
            distance = sum(1 for k, v in tn.tmap.items() if k > idx and v["role"] == "user")
            if self.want_quote(mentioned=tn.mentioned, target_is_trigger=bool(tn.trigger) and tgt["mid"] == tn.trigger,
                               target_last=bool(tgt.get("last")), distance=distance, rand=random.random()):
                tn.quote = tgt["mid"]
            elif no_names and not tgt.get("last"):
                tn.quote = tgt["mid"]                 # 5.0 不叫名字的群：回的不是最新那条，就引用他那条（不然不知道在回谁）
        elif tn.mentioned and tn.trigger and self.want_quote(mentioned=True, target_is_trigger=True, target_last=True,
                                                        distance=0, rand=random.random()):
            tn.quote = tn.trigger

    async def _plan_text(self, tn: Turn) -> bool | None:
        """没开计划 JSON（plan_json 关了）：老格式，[回应:表情] 和 ||| 分条。"""
        gid, b = tn.gid, self.brain
        m = REACT_RE.search(tn.raw or "")
        if m:                                  # [回应:表情]：给最新那条（或叫她的那条）点个表情
            await self.react(tn.trigger or self._last_user_mid(gid), m.group(1))
            tn.raw = REACT_RE.sub("", tn.raw)
            if not tn.mentioned and len(TAG_RE.sub("", tn.raw).strip()) < 2:
                self.gate.mark(tn.gate_id, spoke=False, llm_skip=True)
                self._turn_done(tn, "react")
                return False
        bb = parse_group_reply(tn.raw, b.persona.name, tn.mb)
        if bb:
            tn.cands = [bb]

    def moment_of(self, tn: Turn) -> Moment:
        """41.0 这一刻要哪种回应（chat/moment.py）：看有没有被叫到、是不是刚查完、是不是她自己要说的、局面判断怎么说。"""
        g = self.gk(tn.gid)
        room = (tn.st.__dict__.get("room") or {}) if tn.st is not None else {}
        fresh_room = room.get("d") if time.time() - float(room.get("ts") or 0) < 180 else None
        return read_moment(mentioned=bool(tn.mentioned), may_ignore=bool(tn.may_ignore),
                           fresh=bool(tn.web and any(k in tn.web for k in (FRESH_BRIEF, RECAP_BRIEF, FILE_BRIEF, ARTICLE_BRIEF))),
                           deep=bool(tn.web and DEEP_BRIEF in tn.web),
                           own=bool(tn.why is not None or tn.must or tn.manual), asked=bool(tn.asked), room=fresh_room,
                           max_bubbles=int(g["max_bubbles"]), answer_bubbles=int(g.get("answer_bubbles", 3) or 0),
                           deep_bubbles=int(g.get("deep_bubbles", 4) or 0), brief_asked=bool(g.get("brief_asked", True)),
                           on=bool(g.get("moment_caps", True)))

    def answering(self, tn: Turn) -> bool:
        """40.0 这一刻要的是内容还是一句闲聊（决定挑句子时长度怎么算）。算“在回答”的三种情况：
        - 她这一轮刚查过资料（提示词里有“你刚在手机上查了一下”那段）；
        - 被叫到，而且叫她的那句是在问事 / 让她办事；
        - 这一批里有人在问她 / 问大家，她这句的接法又是回答、判断、纠正、补充。
        12-15 被叫到“研究一下社区对新模型的评价”，带数字的首选被“太长”扣满 3 分，发出去的是最短最空的那句。"""
        if tn.web and any(k in tn.web for k in (FRESH_BRIEF, DEEP_BRIEF, RECAP_BRIEF, FILE_BRIEF, ARTICLE_BRIEF)):
            return True
        move = str((tn.plan or {}).get("move") or "")
        if tn.mentioned and (ASKING_RX.search(self._trigger_text(tn)) or move in ("回答", "判断", "纠正")):
            return True
        return bool(tn.asked and move in ("回答", "判断", "纠正", "补充"))

    def _trigger_text(self, tn: Turn) -> str:
        """叫她的那条（没有就是这一批连起来的文字）。"""
        if tn.trigger:
            r = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND qq_msg_id=? ORDER BY id DESC LIMIT 1",
                                     (tn.gid, tn.trigger)).fetchone()
            if r and r["content"]:
                return str(r["content"])
        return str(tn.query or "")

    async def _speak_pick(self, tn: Turn) -> bool | None:
        """发之前检查：几种说法过规则、挑最好的一句（choose），不行的改写一次；听者说太早 / 别说就不说。"""
        gid, b = tn.gid, self.brain
        # ---- 发之前检查：挑最像群友的那条 ----
        recent = self.recent_her(gid)
        tn.qtxt = ""
        if self.gk(gid).get("quality_check", True):
            stale = self.stale_phrases(gid)
            no_names = self.member_names(gid) if self.names_off(gid) else []
            others_txt = " ".join(str(r["content"] or "") for r in self._rows(gid, 8) if r["role"] == "user")
            echo = ((lambda t: self.echo_of(gid, t, others_txt)) if hasattr(self, "echo_of") else None)
            avoid = self.avoid_words(gid, tn.focus, tn.target_uid)
            if hasattr(self, "spec_avoid"):               # 19.1 相处说明书里“别拿来开玩笑的”
                avoid += self.spec_avoid(gid, list(dict.fromkeys([*(tn.focus or []), *([tn.target_uid] if tn.target_uid else [])])))
            serious = bool(tn.mentioned or tn.web or (tn.plan and tn.plan.get("move") in ("回答", "判断", "纠正")))
            about = None
            if self.gk(gid).get("avoid_about_only", True) and hasattr(self, "names_of"):
                # 40.0 “别碰”的词只在这句是在说他本人时才算碰雷区
                about = [n for u in dict.fromkeys([*(tn.focus or []), *([tn.target_uid] if tn.target_uid else [])])
                         if isinstance(u, int) and u > 0 for n in self.names_of(gid, u)]
            qargs = dict(avoid=avoid, about=about, detector=self.detector,
                         ai_open=bool(getattr(b.persona, "ai_open", False)), stale=stale, no_names=no_names, echo=echo,
                         count_penalty=not (serious and self.gk(gid).get("serious_keep_full", True)))
            sim = float(self.gk(gid).get("similar_threshold", 0.75))
            from aigroup.chat import quality as _q
            _q.OFF = set(self.gk(gid).get("rules_off") or [])           # 21.1 小屋里关掉的规则
            # 38.3 多写几句、挑最好的一句（chat/choose.py）：除了底线都只扣分，不再拦下来改写
            t_c = time.time()
            ckw = dict(recent=recent, sim=sim, qargs=qargs, focus=tn.focus, target_uid=tn.target_uid, target_row=tn.tgt_row,
                       mentioned=tn.mentioned, web=tn.web or "", answer=self.answering(tn),
                       answer_max=(float(self.gk(gid).get("deep_len_max", 220) or 220) if tn.web and DEEP_BRIEF in tn.web
                                   # 41.0 补课要把几件事说清楚：比平常的回答宽一些（1.5 倍）
                                   else float(self.gk(gid).get("answer_len_max", 90) or 90) * 1.5
                                   if tn.web and any(k in tn.web for k in (RECAP_BRIEF, FILE_BRIEF, ARTICLE_BRIEF))
                                   else None),
                       empty_skip=bool(tn.why is None and not tn.must and not tn.manual))   # 提醒、答应过的事、冒泡不按“没带新东西”拦
            res = await self.choose(gid, tn.cands, **ckw) if tn.cands else {"i": -1, "score": 0.0, "hits": [], "skip": True,
                                                                      "hard_all": False, "table": [], "rows": []}
            tn.tm["checks"] = round(time.time() - t_c, 1)
            rewrote = False
            can_fix = bool(tn.mentioned or tn.manual or (tn.must and tn.may_rewrite))
            if tn.cands and can_fix and tn.use_plan and (res.get("hard_all") or (res.get("skip") and not tn.mentioned)):
                # 几句全撞了底线（被叫到 / 小屋手动 / 答应过的事），或者答应过的事、小屋手动的几句都不及格：
                # 重新写一批（只一次），和原来的一起挑；被叫到时不及格的照发最好的那句，不为这个多等一轮
                t_w = time.time()
                why_ = res.get("hard_reasons") if res.get("hard_all") else res.get("hits")
                fix = await self._rewrite(tn.messages, tn.raw, list(why_ or ["不太对"]), gid)
                tn.tm["rewrite"] = round(time.time() - t_w, 1)
                if fix:
                    res2 = await self.choose(gid, fix, **ckw)
                    if res2["i"] >= 0 and (res["i"] < 0 or float(res2["score"]) < float(res["score"])):
                        tn.cands, res, rewrote = fix, res2, True
            if tn.must and tn.may_rewrite and res["i"] >= 0:
                res["skip"] = False                        # 答应过的事、提醒、生日：重写过还不及格也照发最好的那句
            i, score, hits = res["i"], float(res.get("score") or 0.0), list(res.get("hits") or [])
            if i >= 0 and res.get("skip") and not (tn.mentioned or tn.manual):
                log.info("群 %s：几句里最好的也不行（%.1f 分%s），没被叫到就不说", gid, score,
                         "，挑选说不说更好" if res.get("silence") else "")
                i = -1
            self.choose_log(gid, res, tn.gate_id, i, "重写" if rewrote else "")
            if tn.plan and tn.plan.get("wy_k") is not None and not rewrote:
                res["wy_k"], res["wy"] = tn.plan["wy_k"], tn.plan.get("wy", "")
            tn.qtxt = self.choose_summary(res, i)
            if len(tn.cands) > 1 or hits:
                tlog.info("群 %s 挑句子：%s", gid, " ｜ ".join(
                    f"{'→' if r['k'] == i else ''}{r['text'][:30]}（{'底线' if r['hard'] else r['total']}）" for r in res.get("table") or []))
            lv = await self._turn_listen(tn)
            if lv:
                return self._turn_skip(tn, lv if lv == "defer" else "skip", tn.qtxt)
            tn.bubbles = tn.cands[i] if i >= 0 else None
        else:
            lv = await self._turn_listen(tn)
            if lv:
                return self._turn_skip(tn, lv if lv == "defer" else "skip")
            tn.bubbles = [x for x in (tn.cands[0] if tn.cands else []) if not self.too_similar(gid, x)]

    async def _shape_content(self, tn: Turn) -> bool | None:
        """数字再核一遍；表情包跟不跟（短反应才跟、没人接时只发表情包）；没东西可发就不说（被叫到给个最短的回应）。"""
        gid = tn.gid
        if tn.bubbles and tn.web and self.gk(gid).get("number_check", True):
            t_n = time.time()
            tn.bubbles = await self._check_numbers(gid, tn.bubbles, tn.web, tn.messages, tn.raw, tn.mentioned, tn.use_plan)
            tn.tm["numbers"] = round(time.time() - t_n, 1)
        if (not tn.sticker and tn.plan and tn.bubbles and not tn.web and not tn.mentioned and self.gk(gid).get("stickers", True)
                and random.random() < float(self.gk(gid).get("sticker_auto_prob", 0.2) or 0)
                and len("".join(tn.bubbles)) <= 30 and not any(("?" in x or "？" in x) for x in tn.bubbles)):
            # 34.0 没写表情包：短的、不是在问问题、不是认真答事实的话，按意思配一张（astrbot_plugin_stealer：0.2）
            lu = next((str(r["content"] or "") for r in reversed(self._rows(gid, 4)) if r["role"] == "user"), "")
            if self.stickers.match(gid, " ".join(tn.bubbles) + " " + lu, 0.35):
                tn.sticker = "auto:" + " ".join(tn.bubbles) + " " + lu
                log.info("群 %s：按意思配了一张表情包", gid)
        stx = int(self.gk(gid).get("sticker_text_max", 8) or 0)
        if tn.sticker and tn.bubbles and stx:
            # 38.7 文字后面再跟表情包，只在这句本身就是个短反应时（“离谱”“笑死”）；一句正经话 + 一张表情包，复核里都标成了“连发”
            body = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", "".join(tn.bubbles))
            if len(tn.bubbles) > 1 or len(body) > stx or any(("?" in x or "？" in x) for x in tn.bubbles):
                log.info("群 %s：这句不是短反应，表情包不跟了", gid)
                tn.sticker = ""
        # 30.0 别人刚发表情包时也可以回表情包（只抽一次，发的时候照这个来）
        tn.sticker_ok = bool(tn.sticker) and (not tn.last_is_sticker or random.random() < float(self.gk(gid).get("sticker_on_sticker", 0.5)))
        if (tn.bubbles and tn.sticker_ok and not tn.mentioned and not tn.must and tn.why is None and self.gk(gid).get("cold_sticker", True)
                and hasattr(self, "ignored_count") and self.ignored_count(gid) >= 2 and self.stickers.choose(gid, tn.sticker)):
            # 30.0 她刚才主动说的几句都没人接：这次只发表情包，不再硬聊
            log.info("群 %s：前面几句都没人接，这次只发表情包", gid)
            tn.bubbles = []
        sticker_only = bool(not tn.bubbles and tn.sticker_ok and tn.plan and tn.plan["act"] == "say" and self.stickers.choose(gid, tn.sticker))
        if not tn.bubbles and not sticker_only:
            if tn.mentioned and not tn.may_ignore:  # 被叫到却没有能发的：给一个最短的回应
                tn.bubbles = [random.choice(["？", "嗯？", "在呢"])]
            else:
                return self._turn_skip(tn, "blocked" if tn.cands else "skip", tn.qtxt)

    async def _shape_guard(self, tn: Turn) -> bool | None:
        """发出前最后一道：去掉占位话、表情包算一条、安静中不说、写稿时他又说了（被叫到重想，没被叫到不发）。"""
        gid = tn.gid
        tn.bubbles = list(tn.bubbles or [])
        if len(tn.bubbles) >= 2 and hasattr(self, "_filler"):
            from aigroup.chat.restraint import is_filler
            keep_ = [x for x in tn.bubbles if not is_filler(x)]
            if keep_ and len(keep_) < len(tn.bubbles):           # 35.2 P7 有内容的话旁边那句“等我一下 / 我找找看”：去掉
                log.info("群 %s：去掉占位话：%s", gid, " / ".join(x for x in tn.bubbles if is_filler(x))[:40])
                tn.bubbles = keep_
        if (tn.sticker_ok and tn.bubbles and self.gk(gid).get("sticker_in_bubbles", True)
                and len(tn.bubbles) >= (1 if tn.may_ignore else int(self.gk(gid)["max_bubbles"]))):
            tn.sticker_ok = False                                 # 35.2 P2 表情包也算一条（11-03 14:45 17 秒 3 条）
        if hasattr(self, "preflight"):
            pf = self.preflight(gid, tn.bubbles or ["[表情包]"], mentioned=tn.mentioned, manual=tn.manual)
            if pf:                                             # 35.2 P1 发出前最后再看一眼：安静中
                log.info("群 %s：%s，不发了", gid, pf)
                return self._turn_skip(tn, "blocked", pf)
            late = [r for r in self.late_news(gid, tn.last_id, [tn.target_uid] if tn.target_uid else list(tn.focus or [])[:3])
                    if not EMOJI_ONLY_RE.match(str(r["content"] or ""))] if tn.bubbles and not tn.must else []
            if late:                                           # 35.2 P3 写的时候他又说了：被叫到就重想一次，没被叫到这句不发
                lt = "；".join(str(r["content"] or "")[:20] for r in late[-2:])
                if tn.mentioned and tn.rethink == 0:
                    log.info("群 %s：写稿时他又说了（%s），重新想", gid, lt)
                    return await self._speak_again(tn, note=tn.note + f"（写的时候他又说了：{lt}。接他最新说的）",
                                                   query=self._recent_text(gid))
                if not tn.mentioned and tn.rethink == 0 and tn.why is None and self.gk(gid).get("late_rethink", True):
                    # 40.0 没被叫到也带着他新说的重想一次（以前这句直接作废：12-02～12-16 167 轮里 28 轮）
                    log.info("群 %s：写稿时他又说了（%s），带着新的重想一次", gid, lt)
                    return await self._speak_again(tn, note=tn.note + f"（写的时候他又说了：{lt}。接他最新说的；没什么可接的就 skip）",
                                                   query=self._recent_text(gid))
                if not tn.mentioned:
                    log.info("群 %s：写稿时他又说了（%s），这句不发，接着看新的", gid, lt)
                    return self._turn_skip(tn, "late", "写稿时又来了话")

    def _shape_final(self, tn: Turn) -> bool | None:
        """认错只一句、3 分钟刷屏刹车、短的合成一条、出口（句号套话）、当着别人别叫昵称、偶尔打错字、隔得远点名。"""
        gid, st = tn.gid, tn.st
        # 38.7 “被纠正，认一句”就一句：这条路不过刷屏刹车，后面再跟一个气泡就成了两分钟 5 条（11-23）
        tn.bubbles = admit_trim(tn.bubbles, time.time() - float(st.__dict__.get("admit_ts") or 0) <= 120, bool(tn.mentioned))
        if tn.bubbles and self.gk(gid).get("burst_send_check", True) and time.time() - float(st.__dict__.get("admit_ts") or 0) > 120:
            # 31.2 发之前再数一遍她最近 3 分钟发了几条（含“我去看看”这种先回的）：合起来别超过 3 条。
            # 想的那几十秒里她可能已经发了别的；先回一句 + 两条答案也会凑成 3 条以上（10-29 一问三条、9 分钟 7 条）
            h3 = int(self.db.conn.execute("SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts>?",
                                          (gid, time.time() - 180)).fetchone()["n"])
            # 35.2 表情包按一条算：房间不够先丢它
            room = burst_room(h3, len(tn.bubbles) + (1 if tn.sticker_ok and self.gk(gid).get("sticker_in_bubbles", True) else 0),
                              bool(tn.mentioned or tn.must),
                              self.v33_burst_cap(gid, tn.owner_spoke and bool(tn.mentioned or tn.must)) if hasattr(self, "v33_burst_cap")
                              else int(self.gk(gid).get("burst_3min_cap", 3) or 3))     # 33.0 对老大可以多发几条；38.7 只在他叫到她时
            if tn.sticker_ok and self.gk(gid).get("sticker_in_bubbles", True) and room < len(tn.bubbles) + 1:
                tn.sticker_ok = False
                room = min(room, len(tn.bubbles))
            if tn.web and DEEP_BRIEF in tn.web:
                # 40.0 交调研结果：几分钟前先回的那一两句（“行，我去查”）也在这 3 分钟里，会把结果挤成一整段。
                # 至少留两条——结论一条、要点一条；再多的照旧并进后一条
                room = max(room, min(2, int(self.gk(gid).get("deep_bubbles", 4) or 1), len(tn.bubbles)))
            if room < len(tn.bubbles):
                log.info("群 %s：最近 3 分钟已经说了 %d 条，这次只发 %d 条", gid, h3, room)
                if room <= 0:
                    return self._turn_skip(tn, "burst", f"3 分钟已 {h3} 条")
                tn.bubbles = tn.bubbles[:room - 1] + [" ".join(tn.bubbles[room - 1:])] if room >= 1 else []
        if len(tn.bubbles) >= 2 and self.gk(gid).get("merge_bubbles", True):     # 5.0 大多数时候一条：两条都短、或者最近老是分两条发，就合成一条
            from aigroup.chat.address import shape_bubbles
            tn.bubbles = shape_bubbles(tn.bubbles, self.recent_sizes(gid), random.random(),
                                    long=bool(tn.plan and tn.plan.get("len") == "long"))
        if tn.bubbles and hasattr(self, "v2") and self.v2(gid):     # 33.0 出口层：句末句号、套话
            from aigroup.chat.character import exit_clean
            tn.bubbles = [x for x in (exit_clean(b_) for b_ in tn.bubbles) if x]
        if tn.bubbles and hasattr(self, "public_names"):
            tn.bubbles = self.public_names(gid, tn.bubbles, must=tn.must)     # 35.2 P2 当着别人别叫昵称
        # ---- 偶尔打错一个字，再补一句“*正确的字” ----
        if tn.bubbles and not (tn.mentioned or tn.web) and random.random() < float(self.gk(gid).get("typo_rate", 0)):   # 30.1 认真答事实时不打错字
            j = random.randrange(len(tn.bubbles))
            ty = make_typo(tn.bubbles[j])
            if ty:
                tn.bubbles[j] = ty[0]
                if random.random() < TYPO_FIX_CHANCE:
                    tn.bubbles.insert(j + 1, ty[1])
        if (tn.bubbles and tn.far_dist >= int(self.gk(gid).get("far_name_distance", 3) or 0) > 0 and tn.target_uid
                and not getattr(self.ob, "can_quote", True) and not self.names_off(gid) and self.gk(gid).get("far_name", True)
                and not tn.bubbles[0].startswith("*")):
            call = self.call_name(gid, tn.target_uid) if hasattr(self, "call_name") else ""
            if call and not any(n in " ".join(tn.bubbles) for n in ([call] + (self.names_of(gid, tn.target_uid) if hasattr(self, "names_of") else []))):
                tn.bubbles[0] = f"{call}，{tn.bubbles[0]}"       # 22.3 回的是好几条以前的话、又不能引用：点个名，别人才知道在接谁
        if tn.target_uid is None and tn.mentioned and tn.trigger:
            row = self.db.conn.execute("SELECT user_id FROM qq_group_messages WHERE group_id=? AND qq_msg_id=? "
                                       "ORDER BY id DESC LIMIT 1", (gid, tn.trigger)).fetchone()
            tn.target_uid = int(row["user_id"]) if row else None

    async def _send_bubbles(self, tn: Turn) -> bool | None:
        """一条一条发（中间留一点空）；说到一半有人找她就停；主动的那句还在“打字”群里话题已经走远就不发。"""
        gid, st, b = tn.gid, tn.st, self.brain
        name_to_qq = {v: int(k) for k, v in self.names(gid).items()}
        cps = float(self.gk(gid).get("typing_chars_per_sec", 6))
        tn.sent_ids = []
        tn.sent_txt = []
        tn.interrupted = False
        pace = float(self.gk(gid).get("pace", 1.0))
        for i, text in enumerate(tn.bubbles):
            if self.gk(gid).get("instant", True):        # 23.0 不模拟打字；连着几条之间留一点，别一下全冒出来
                await asyncio.sleep(random.uniform(0.5, 1.0) if i else 0)
            else:
                await asyncio.sleep((min(6.0, len(text) / max(1.0, cps)) * random.uniform(0.6, 1.1) + (0.8 if i else 0))
                                    * min(1.0, pace) if pace else 0)
            if i and st.to_her_ts > tn.start and not text.startswith("*"):
                log.info("群 %s：说到一半有人找她，剩下的先不发", gid)
                tn.interrupted = True
                break
            if (i == 0 and not tn.mentioned and not tn.must and self.gk(gid).get("typing_abort", True)
                    and self._typed_over(gid, tn.last_id)):
                # 20.0（HUMA）：她主动想说的这句还在“打字”，群里话题已经往前走了几条：这句不发了，照常看新消息
                log.info("群 %s：打字的时候群里又说了好几句，这句不发了", gid)
                self.gate.mark(tn.gate_id, spoke=False)
                return False
            segs = to_segments(text, name_to_qq)
            if i == 0 and tn.quote:
                segs = [reply_seg(tn.quote)] + segs
            mid = None
            try:
                if mid is None:
                    mid = await self.ob.send_group(gid, segs)
            except Exception as e:  # noqa: BLE001
                from aigroup.chat.outbox import DryRun
                if not isinstance(e, DryRun):              # 24.0 演练：没真发，也不算发不出去
                    log.warning("群消息没发出去：%s", e)
                break
            plain = AT_RE.sub(lambda m: "@" + m.group(1), text)
            self._record(gid, self.ob.self_id or 0, b.persona.name, plain, mid, role="assistant")
            tn.sent_ids.append(mid)
            tn.sent_txt.append(plain)

    async def _send_voice(self, tn: Turn) -> None:
        """13.0 有人让她“发语音 / 说句话听听”（或者他自己发的是语音）：第一句也发成语音。"""
        gid, b = tn.gid, self.brain
        # ---- 13.0 有人让她“发语音 / 说句话听听”：把第一句也发成语音（本地合成，固定的合成音色） ----
        vo = getattr(self, "voice", None)
        if (tn.sent_txt and tn.mentioned and not tn.interrupted and vo is not None and getattr(self.ob, "can_voice", True)
                and self.gk(gid).get("voice_reply", True)):
            from aigroup.net.voice import ASK_VOICE
            vkey = f"qq_voice_{self.brain.now():%Y-%m-%d}"
            # 36.6 他自己发的是语音、叫了她：偶尔也回一条语音（voice_back_chance），一天合起来不超过 per_day
            back = ("[语音" in str(tn.query or "") and random.random() < float(self.gk(gid).get("voice_back_chance", 0.3) or 0))
            if (ASK_VOICE.search(tn.query or "") or back) and vo.ready and int(self.db.get(vkey, 0) or 0) < vo.per_day:
                audio = await vo.synth(tn.sent_txt[0])
                if audio:
                    from aigroup.onebot import record_seg
                    try:
                        mid = await self.ob.send_group(gid, [record_seg(audio)])
                        self._record(gid, self.ob.self_id or 0, b.persona.name, f"[语音：{tn.sent_txt[0]}]", mid,
                                     role="assistant")
                        self.db.set(vkey, int(self.db.get(vkey, 0) or 0) + 1)
                        tn.sent_ids.append(mid)
                    except Exception as e:  # noqa: BLE001
                        log.info("语音没发出去：%s", e)

    async def _send_sticker(self, tn: Turn) -> None:
        """表情包跟在文字后面（一次最多一张）；被叫到、只想发表情包却没发出去：至少回一句。"""
        gid, b = tn.gid, self.brain
        pace = float(self.gk(gid).get("pace", 1.0))
        # ---- 表情包：跟在文字后面，一次最多一张；别人刚发表情包时不拿表情包回 ----
        if (tn.sticker_ok and self.gk(gid).get("stickers", True) and not tn.interrupted
                and (tn.sent_ids or not tn.bubbles)):
            pick_s = self.stickers.choose(gid, tn.sticker)
            if pick_s:
                try:
                    await asyncio.sleep(random.uniform(0.5, 1.5) * min(1.0, pace) if pace else 0)
                    mid = await self.ob.send_group(gid, [image_seg(pick_s["file"].read_bytes(), sticker=True)])
                    self._record(gid, self.ob.self_id or 0, b.persona.name,
                                 f"[表情包:{pick_s.get('meaning') or pick_s['emotion']}]", mid, role="assistant")
                    self.stickers.used(pick_s["id"])
                    tn.sent_ids.append(mid)
                    tn.sent_txt.append(f"[表情包:{pick_s['emotion']}]")
                except Exception as e:  # noqa: BLE001
                    log.info("表情包没发出去：%s", e)
        if not tn.sent_ids and tn.mentioned and not tn.bubbles:          # 被叫到、只想发表情包却没发出去：至少回一句
            try:
                fb = random.choice(["？", "嗯？", "在呢"])
                mid = await self.ob.send_group(gid, [text_seg(fb)])
                self._record(gid, self.ob.self_id or 0, b.persona.name, fb, mid, role="assistant")
                tn.sent_ids.append(mid)
                tn.sent_txt.append(fb)
            except Exception as e:  # noqa: BLE001
                log.warning("群消息没发出去：%s", e)

    async def _speak_send(self, tn: Turn) -> bool:
        """发出去、记账、存回放。"""
        gid, st = tn.gid, tn.st
        t_send = time.time()
        r = await self._send_bubbles(tn)
        if r is not None:
            return r
        await self._send_voice(tn)
        await self._send_sticker(tn)
        tn.tm["send"] = round(time.time() - t_send, 1)        # 38.7 装作打字 + 发出去（以前没记：一次回复中位 9 秒，有 4 秒多在这）
        if tn.sent_ids:
            self._after_sent(gid, st, tn.sent_ids, tn.sent_txt, target_uid=tn.target_uid, tgt_row=tn.tgt_row, query=tn.query,
                             mentioned=tn.mentioned, gate_id=tn.gate_id, kind=tn.kind, plan=tn.plan)
            self._turn_done(tn, "say", tn.sent_txt, tn.qtxt)
        else:
            if hasattr(self, "send_failed"):
                self.send_failed(gid)                            # 21.1 连着发不出去：小屋 / 小管家提醒
            self._turn_done(tn, "send_fail", [], tn.qtxt)
        return bool(tn.sent_ids)

    def side_line_ok(self, gid: int, text: str) -> bool:
        """42.0 不走整条说话流程的短话（被叫到先回的那一句）也过一遍发前检查里的规则：踩了底线的（带链接、自称 AI、说幕后……）不发。
        只看规则，不问模型。底线是安全上的事，不等排期，现在就生效；带不带她的口气才等 side_persona。"""
        from aigroup.chat.quality import HARD, check_bubbles
        from aigroup.core.safety import looks_like_order
        try:
            score, _ = check_bubbles([str(text)], count_penalty=False)
        except Exception:  # noqa: BLE001
            return True
        return score < HARD and not looks_like_order(text)

    async def _turn_listen(self, tn: Turn) -> str:
        """等听者的结果、照它办：返回 "" 照常、"skip" 不说、"defer" 先放着；它挑的毛病并进 fix_notes。"""
        gid, st = tn.gid, tn.st
        if tn.listen_task is None:
            return ""
        t, tn.listen_task = tn.listen_task, None
        try:
            res = await t
        except Exception as e:  # noqa: BLE001
            log.info("听者没判成：%s", e)
            return ""
        enforced = bool(res) and self.listener_enforced(gid)
        self.listener_log(tn.gate_id, res, enforced)
        if res:
            tlog.info("群 %s 听者：%s（%s）%s%s", gid, res["window"], res.get("why", ""),
                      "；毛病：" + "、".join(res["issues"]) if res.get("issues") else "", "" if enforced else "【只记录】")
        if enforced and res.get("window") == "never":
            return "skip"
        if enforced and res.get("window") == "early" and not tn.pitch:
            # 23.0 只有“太早”才先放着；“可以”就说。放着的那句再判时只要不是“别说”就发（以前再判成“可以”会被丢掉）
            if not self.gk(gid).get("pitch_queue", True):
                return "skip"
            st.pitch = {"say": list(tn.plan["say"])[:3], "ts": time.time(), "last_id": tn.last_id,
                        "think": tn.plan.get("think", ""), "why": res.get("why", ""), "until": res.get("until", ""),
                        "gate_id": tn.gate_id}
            log.info("群 %s：听者说太早（等到：%s），先放着", gid, res.get("until") or "群里停一下")
            self._pitch_outcome(gid, "queued", tn.plan["say"])
            return "defer"
        return ""

    def _turn_done(self, tn: Turn, outcome: str, sent: list | None = None, quality: str = ""):
        """存这次说话的回放（提示词、原文、计划、发了什么、质检、每段用时）。"""
        gid = tn.gid
        if self.gk(gid).get("trace", True):
            try:
                tn.tm["total"] = round(time.time() - tn.start, 1)
                self.tracer.add(trace=tn.trace, gid=gid, gate_id=tn.gate_id, mentioned=tn.mentioned, why=tn.why or "",
                                messages=tn.messages, raw=tn.raw, plan=tn.plan, sent=sent or [], quality=quality,
                                outcome=outcome, timing=tn.tm)
            except Exception as e:  # noqa: BLE001
                log.debug("存回放失败：%s", e)

    def _turn_skip(self, tn: Turn, outcome: str = "skip", quality: str = "") -> bool:
        """这次不说：门控记一笔、接话的算进退避、存回放。"""
        gid, st = tn.gid, tn.st
        if tn.listen_task is not None:
            tn.listen_task.cancel()
        self.gate.mark(tn.gate_id, spoke=False, llm_skip=True, kind=tn.kind)
        if tn.replying:
            st.backoff.skipped()
            log.info("群 %s：她想了想没说（连续 %d 次）", gid, st.backoff.n)
        self._turn_done(tn, outcome, quality=quality)
        return False

    def _after_sent(self, gid: int, st, sent_ids: list, sent_txt: list[str], *, target_uid, tgt_row, query: str,
                    mentioned: bool, gate_id, kind: str, plan) -> None:
        """30.0 回复流水线最后一步：发出去以后记账（回过了、答应了、问过了、接法、被接率、精力、门控）。"""
        now = time.time()
        st.last_reply_ts = now
        st.replies.append(now)
        if hasattr(self, "note_answered") and tgt_row:
            self.note_answered(gid, tgt_row.get("id"), now)           # 23.1 这条回过了
        if hasattr(self, "note_sent"):                                  # 25.0 承诺对账：答应了记一笔，给了结果就销账
            try:
                self.note_sent(gid, sent_txt, target_uid,
                               question=str((tgt_row or {}).get("content") or (query if mentioned else "") or "")[:160],
                               now=now)
            except Exception as e:  # noqa: BLE001
                log.info("群 %s 记答应的事出错：%s", gid, e)
        if hasattr(self, "hush") and self.SELF_HUSH.search(" ".join(sent_txt)):
            self.hush(gid, "她自己说了先不说", now=now)
        st.last_msg_ts = now
        st.backoff.spoke()
        if not mentioned:
            st.energy.spend(now)
        everyone = [int(r["user_id"]) for r in self.db.conn.execute(
            "SELECT DISTINCT user_id FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>?",
            (gid, now - 1800)).fetchall()]
        st.attention.talked_to(target_uid, everyone, now)
        self.gate.mark(gate_id, spoke=True, kind=kind)
        effect_id = self.note_effect(gid, gate_id, mentioned, target_uid, sent_ids, " ".join(sent_txt), now)
        sigs = (getattr(self, "_last_sigs", None) or {}).get(gid) if isinstance(getattr(self, "_last_sigs", None), dict) else None
        if sigs:                                        # 15.0 记下这次用了哪几条人格签名，每周看哪条老是冷场
            log_ = list(self.db.get("sig_log") or [])
            log_.append({"id": effect_id, "gid": gid, "sigs": sigs, "ts": now})
            self.db.set("sig_log", log_[-600:])
        self.use_thoughts(gid, " ".join(sent_txt))
        if hasattr(self, "note_asks"):
            try:                                         # 22.0 问过账
                self.note_asks(gid, sent_txt, target_uid, now)
            except Exception as e:  # noqa: BLE001
                log.debug("记问过的事失败：%s", e)
        if plan and plan.get("move") and hasattr(self, "note_move"):
            self.note_move(gid, plan["move"], now)           # 21.1 接法冷却：记下这次怎么接的
        if hasattr(self, "send_ok"):
            self.send_ok(gid)

    async def _check_numbers(self, gid: int, bubbles: list[str], web: str, messages: list[dict], raw: str,
                             mentioned: bool, use_plan: bool) -> list[str]:
        """20.1 转述走样检查：她说的数字要在简报 / 最近聊天 / 想起来的事里出现过。对不上 → 重写一次 → 还不行就删掉那几句。"""
        from aigroup.chat.quality import unsupported_claims, unsupported_numbers
        # 43.0 这一轮给她看的全算出处（除了人设和规则那一半）：以前只算资料和最近 20 条聊天，她回去细看图认出来的号码也被当成编的，答案删掉只剩一句“九点前取”
        src = "\n".join([web, *(str(r["content"] or "") for r in self._rows(gid, 20)),
                         *(str(m.get("content") or "") for m in messages or [] if m.get("role") == "user")])

        def bad_of(t: str) -> list[str]:          # 21.0 数字 + 重大说法（退役、转会、去世……）
            return unsupported_numbers(t, src) + [f"说法“{w}”" for w in unsupported_claims(t, src)]
        bad = bad_of(" ".join(bubbles))
        if not bad:
            return bubbles
        log.info("群 %s：她说的简报里没有：%s", gid, "、".join(bad))
        fixed = False
        if use_plan:
            fix = await self._rewrite(messages, raw, [f"数字对不上 / 说法没依据：{'、'.join(bad)}（简报里没有这些数和说法，照简报原样说，没有的别说）"], gid)
            for c in fix:
                if not bad_of(" ".join(c)):
                    bubbles, fixed = c, True
                    break
        if not fixed:
            keep = [x for x in bubbles if not bad_of(x)]
            bubbles = keep if keep else ([] if not mentioned else bubbles)
        nl = list(self.db.get("numcheck_log") or [])[-199:]
        nl.append({"ts": time.time(), "gid": gid, "bad": bad[:4], "fixed": fixed})
        self.db.set("numcheck_log", nl)
        return bubbles

    async def _prepare(self, gid: int, mentioned: bool, who: str, trigger, why, web: str, tm: dict) -> str:
        """28.0 回复流水线第 1 步（准备）：接群友的话时，同时做“想一想”（要不要查资料 / 设提醒）和“读懂”（实际意思、梗），
        返回放进提示词的资料段。后面几步：想好说什么（build_messages + 主模型，带几个说法）→ 几句各过一遍规则、便宜模型挑一句（38.3 chat/choose.py）→ 发。每一步的秒数记在 qq_trace.timing。"""
        if why is None and not web:                                   # 接群友话时：有她得先查一下的事就搜一搜
            texts = []
            for r in reversed(list(self._rows(gid, 6))):     # 只看她上次说话以后的新消息（问过的不再重复搜）
                if r["role"] != "user":
                    break
                texts.insert(0, r["content"])
            web = None
            read_task = None
            if hasattr(self, "read_turn") and self.gk(gid).get("read_turn", True):
                read_task = asyncio.ensure_future(self.read_turn(gid, mentioned))   # 26.0 先读懂：字面 / 实际意思、梗（和“想一想”一起跑）
            img_task = None
            if hasattr(self, "image_zoom_wait") and texts:
                img_task = asyncio.ensure_future(self.image_zoom_wait(gid, who))   # 38.2 有人问刚才那张图：拿原图再细看（最多等 15 秒）
            zoom_task = None
            if hasattr(self, "video_zoom") and texts:
                zoom_task = asyncio.ensure_future(self.video_zoom(gid, " ".join(str(x or "") for x in texts[-3:])))   # 31.0 追问视频某个时间：放大看
            if hasattr(self, "file_look") and texts and mentioned:
                # 41.0 有人叫她看文件 / 问她文件里的事：打开（最多等 200 秒的 OCR），照文件答，不去联网查
                try:
                    t_f = time.time()
                    web = await self.file_look(gid, mentioned) or None
                    if web:
                        tm["file"] = round(time.time() - t_f, 1)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：看文件没成：%s", gid, e)
                    web = None
            if not web and hasattr(self, "article_look") and texts and mentioned:
                # 42.0 有人问她群里分享的那篇文章：把全文读下来（平时只读了开头），照文章答，不去联网查
                try:
                    t_a = time.time()
                    web = await self.article_look(gid, mentioned) or None
                    if web:
                        tm["article"] = round(time.time() - t_a, 1)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：读文章没成：%s", gid, e)
                    web = None
            if not web and hasattr(self, "recap_block") and texts:
                # 41.0 有人问“刚才聊了啥 / 错过了什么”：翻聊天记录和现成的摘要给她，不去联网查
                try:
                    web = self.recap_block(gid) or None
                    if web:
                        tm["recap"] = 0.0
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：翻聊天记录没成：%s", gid, e)
                    web = None
            if web:
                pass
            elif hasattr(self, "agent_on") and self.agent_on(gid):      # 19.0 先想一想：要不要查、要不要设提醒
                if hasattr(self, "agent_needed_ctx") and not self.agent_needed_ctx(gid, texts, mentioned):
                    web = self.agent_skip_block(gid)                    # 24.0 规则看着不像要查 / 设提醒：不调“想一想”
                    tm["think"] = 0.0
                else:
                    try:
                        t_a = time.time()
                        web = await self.agent_think(gid, mentioned, who, trigger)
                        tm["think"] = round(time.time() - t_a, 1)
                    except Exception as e:  # noqa: BLE001
                        log.warning("群 %s：想一想出错，退回只搜一次：%s", gid, e)
                        web = None
            if web is None:
                web = await self.web_block(gid, texts, mentioned)
            if hasattr(self, "live_block") and "赛程比分" not in (web or ""):
                live = self.live_block(gid, self._recent_text(gid, 8, users_only=True))   # 40.0 在聊比赛：带上赛况
                if live:
                    web = ((web or "") + "\n\n" + live).strip()
            if read_task is not None:
                try:
                    t_r = time.time()
                    await asyncio.wait_for(read_task, 6)
                    tm["read"] = round(time.time() - t_r, 1)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：读懂这几句没成：%s", gid, e)
            if img_task is not None:
                try:
                    t_i = time.time()
                    await asyncio.wait_for(img_task, 17)
                    tm["img_zoom"] = round(time.time() - t_i, 1)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：细看图没赶上：%s", gid, e)
            if zoom_task is not None:
                try:
                    await asyncio.wait_for(zoom_task, 25)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：视频放大看没赶上：%s", gid, e)
        elif hasattr(self, "_read_txt"):
            self._read_txt.pop(gid, None)
        return web

    async def _rewrite(self, messages: list[dict], raw: str, hits: list[str], gid: int) -> list[list[str]]:
        """质检毛病很大时重写一次：把她刚写的和毛病告诉她。返回新的候选。"""
        why = "、".join(hits[:4]) or "不太对"
        tip = {"推回去": "直接给一个具体答案", "假装在场": "你人不在那，别说得像真在现场", "说了幕后的事": "别提测试、代码、服务器这些",
               "叫了名字": "这个群不叫名字，直接说",
               "今天说过": "这个意思你今天已经说过了，换个角度、换个梗，或者只回一句很短的", "碰了雷区": "别提这个"}
        extra = "；".join(v for k, v in tip.items() if any(h.startswith(k) for h in hits))
        m2 = messages + [{"role": "assistant", "content": raw or ""},
                         {"role": "user", "content": (
                             f"（系统：这句有问题：{why}。{extra}。重写，但只改有问题的那几个字：保留你原来的意思、接法、语气、玩笑和长短，"
                             "别改成解释、道歉、“我这边看不到……”这种说明，也别换成另一件事；实在改不了就 act 写 skip。还是只输出同样格式的 JSON。）")}]
        try:
            raw2 = await self.brain.llm.chat(m2, role=str(self.gk(gid).get("route") or "chat"), json_mode=True,
                                             schema=schemas.plan_for(m2))
        except Exception as e:  # noqa: BLE001
            log.info("重写失败：%s", e)
            return []
        plan = self.parse_plan(raw2) or {}
        mb = int(self.gk(gid)["max_bubbles"])
        out = []
        for c in plan.get("cands") or []:
            bb = parse_group_reply("|||".join(c), self.brain.persona.name, mb)
            if bb and self.names_off(gid):
                bb = [x for x in (AT_RE.sub("", y).strip() for y in bb) if x]
            if bb:
                out.append(bb)
        tlog.info("群 %s 重写：%s", gid, raw2)
        return out

    def _quiet_for_unprompted(self, gid: int, now: float) -> bool:
        """13.1 没人叫她时先不插话的两种情况：这批最新的一条已经是好一会儿以前的了（补进来的旧消息）；
        不在这个群的 unprompted_hours 里（比如深夜）。"""
        g = self.gk(gid)
        row = self.db.conn.execute("SELECT MAX(ts) t FROM qq_group_messages WHERE group_id=? AND role='user'",
                                   (gid,)).fetchone()
        stale = float(g.get("stale_batch_minutes", 30) or 0)
        if stale and row and row["t"] and now - float(row["t"]) > stale * 60:
            log.info("群 %s：最新的消息已经是 %d 分钟以前的了，不插话", gid, (now - float(row["t"])) / 60)
            return True
        hrs = str(g.get("unprompted_hours") or "").strip()
        if hrs:
            from datetime import timedelta

            from aigroup.core.schedule import parse_range
            nd = self.brain.now()
            inside = False
            for base in (nd, nd - timedelta(days=1)):               # 跨午夜的时段（08:30-00:30）
                r = parse_range(hrs, base)
                inside = inside or bool(r and r[0] <= nd < r[1])
            if not inside:
                log.debug("群 %s：不在主动开口的时段（%s），不插话", gid, hrs)
                return True
        return False

    # ---------------- 15.0 想法池：想说但时机不对的话先留着（Inner Thoughts, Liu et al. 2025） ----------------
    def hold_thought(self, gid: int, text: str, why: str = "", now: float | None = None):
        text = re.sub(r"\s+", " ", str(text or "")).strip()[:80]
        if len(text) < 4:
            return
        from aigroup.chat.plan import bigram_overlap
        now = now or time.time()
        pool = [x for x in (self.db.get(f"qq_thoughts_{gid}") or []) if now - float(x.get("ts") or 0) < 6 * 3600]
        if any(bigram_overlap(x["text"], text) >= 0.6 for x in pool):
            return
        pool.append({"ts": now, "text": text, "why": str(why or "")[:80]})
        self.db.set(f"qq_thoughts_{gid}", pool[-5:])
        log.info("群 %s：她先憋着一句：%s", gid, text)

    def held_thoughts(self, gid: int, text: str, idle: bool = False, now: float | None = None) -> list[str]:
        """和现在聊的有关（字面重合）、或者群里冷了：拿出来给她考虑；一次最多两句。"""
        from aigroup.chat.plan import bigram_overlap
        now = now or time.time()
        pool = [x for x in (self.db.get(f"qq_thoughts_{gid}") or []) if now - float(x.get("ts") or 0) < 6 * 3600]
        if not pool or not self.gk(gid).get("hold_thoughts", True):
            return []
        hit = [x for x in pool if idle or bigram_overlap(x["text"], text or "") >= 0.2]
        return [f"{x['text']}（{int((now - x['ts']) // 60)} 分钟前想到的）" for x in hit[-2:]]

    def use_thoughts(self, gid: int, said: str):
        """她说出口的话和池子里的某句很像：那句算说过了。"""
        from aigroup.chat.plan import bigram_overlap
        pool = list(self.db.get(f"qq_thoughts_{gid}") or [])
        keep = [x for x in pool if bigram_overlap(x["text"], said or "") < 0.35]
        if len(keep) != len(pool):
            self.db.set(f"qq_thoughts_{gid}", keep)

    # ---------------- 15.0 在聊的人今天怎么样（短期的心智推测） ----------------
    def people_today(self, gid: int, focus: list, k: int = 3) -> str:
        """这几个人今天说过的话里有没有“累 / 崩溃 / 忙 / 考试 / 开心”之类：给她一句提醒，免得在人家状态差的时候还去损。"""
        from aigroup.traits import FLAG_WORDS
        if not focus:
            return ""
        now = self.brain.now()
        t0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        busy = r"加班|开会|考试|ddl|DDL|赶|答辩|面试|出差|通勤|值班"
        happy = r"哈哈哈|太好了|开心|爽|赢了|上分|过了|拿到了|offer"
        lines = []
        for uid in [u for u in focus if isinstance(u, int) and u > 0][:k]:
            rows = self.db.conn.execute("SELECT name, content FROM qq_group_messages WHERE group_id=? AND user_id=? "
                                        "AND role='user' AND ts>? ORDER BY id DESC LIMIT 40", (gid, uid, t0)).fetchall()
            if not rows:
                continue
            txt = " ".join(str(r["content"] or "") for r in rows)
            words = []
            for name, pat in (("状态不太好", FLAG_WORDS["sad"]), ("在忙", busy), ("心情不错", happy)):
                hits = list(dict.fromkeys(re.findall(pat, txt)))[:3]
                if hits:
                    words.append(f"{name}（说过：{'、'.join(hits)}）")
            if not words:
                continue
            st = self.state_of(gid, uid, len(rows)) if hasattr(self, "state_of") else None
            if st:                                        # 16.0 便宜模型看过他今天的话：分得清玩笑和真的
                bad = st["mood"] in ("不太好", "很糟")
                if st["mood"] in ("看不出",) and not st.get("busy"):
                    continue
                desc = ("状态不太好" if bad else f"心情{st['mood']}") + ("，在忙" if st.get("busy") else "")
                lines.append(f"- {rows[0]['name']}今天：{desc}（{st.get('why') or '从他今天的话看出来的'}）")
                continue
            if self.gk(gid).get("state_judge", True) and hasattr(self, "refresh_state") and self._allow(f"state_{gid}", 20):
                self._spawn(self.refresh_state(gid, uid))     # 先按关键词说一句，模型的判断下一轮就用上
            lines.append(f"- {rows[0]['name']}今天：{'；'.join(words)}（只是关键词，可能是玩笑）")
        if not lines:
            return ""
        return "# 在聊的这几个人今天怎么样（从他们今天的话里看出来的，别直接点破）\n" + "\n".join(lines)

    def pester_count(self, gid: int, uid, now: float, minutes: float = 15) -> tuple[int, int]:
        """13.2 这个人最近 minutes 分钟里叫了她几次（@ 她 / 冲她说）、她这段时间说了几句。"""
        t0 = now - minutes * 60
        calls = int(self.db.conn.execute("SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND user_id=? "
                                         "AND role='user' AND to_her=1 AND ts>?", (gid, uid, t0)).fetchone()["n"])
        said = int(self.db.conn.execute("SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND role='assistant' "
                                        "AND ts>?", (gid, t0)).fetchone()["n"])
        return calls, said

    def her_questions(self, gid: int, now: float, minutes: float = 20, k: int = 3) -> list[str]:
        """13.2 她最近问过的问题（带问号的），提醒她别追问第二遍。"""
        rows = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts>? "
                                    "ORDER BY id DESC LIMIT 12", (gid, now - minutes * 60)).fetchall()
        out = []
        for r in rows:
            for part in re.split(r"(?<=[？?])", str(r["content"] or "")):
                part = part.strip()
                if part.endswith(("？", "?")) and 3 <= len(part) <= 40 and part not in out:
                    out.append(part)
        return out[:k]

    def _typed_over(self, gid: int, last_id: int) -> bool:
        """想好以后到真发出去之间（打字的那几秒），群友又说了 rethink_min_new 条以上，或者有人在叫她。"""
        try:
            r = self.db.conn.execute("SELECT COUNT(*) n, IFNULL(MAX(to_her), 0) h FROM qq_group_messages "
                                     "WHERE group_id=? AND role='user' AND id>?", (gid, int(last_id or 0))).fetchone()
        except Exception:  # noqa: BLE001
            return False
        return bool(r["n"] >= int(self.gk(gid).get("rethink_min_new", 2)) + 1 and not r["h"])

    def unprompted_today(self, gid: int) -> int:
        """今天她在这个群主动开口了几次（插话、冒泡、分享；被叫到的不算）。"""
        now = self.brain.now()
        t0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return int(self.db.conn.execute("SELECT COUNT(*) n FROM qq_reply_effect WHERE group_id=? AND mentioned=0 AND ts>=?",
                                        (gid, t0)).fetchone()["n"])

    async def quick_judge(self, gid: int) -> str:
        """本地门控拿不准时问一下便宜模型。20.0：先写一句理由、再选一个动作（GroupGPT 的 6 类 + 等 / 追问），
        few-shot 用你在小屋判过的这个群的例子（纠正模型“爱插嘴”的偏向）。返回 say / wait / skip（出错按 skip）；
        动作和理由放在 self._judged[gid]，记进门控日志、也会变成给她的一句提示。"""
        p = self.brain.persona
        hist = self.transcript(gid, 14)
        acts = "、".join(f"{k}（{v[0]}）" for k, v in JUDGE_ACTS.items())
        shots = judge_examples(self.db, gid, self.cfg.tz)
        prompt = (f"下面是{p.name}所在的群最近的聊天（“你”是{p.name}）。最后几句之后，{p.name}要不要接一句？\n"
                  "站在群里其他人的角度想：你是这个群里的熟人，大家喜欢你接话。别人在闲聊、晒东西、起哄、吐槽、问问题，"
                  "你有一句能接的（捧场、接梗、吐槽、问一句、补一句）就接；“别人在互相聊”不是不说的理由，群聊本来就是大家一起聊。"
                  "只有两个人在说只跟他们有关的私事 / 正事、或者你确实没东西可接，才不说。\n"
                  f"动作只能选一个：{acts}。\n"
                  "先用一句话写理由（谁在跟谁说、你插进去会怎样），再选动作。只输出 JSON："
                  '{"why": "一句理由", "act": "动作"}\n'
                  + (f"\n你的主人以前判过的例子（照这个标准）：\n{shots}\n" if shots else "")
                  + "\n现在的聊天：\n" + hist)
        try:
            out = await self.brain.llm.chat([{"role": "user", "content": prompt}], role="gate", temperature=0.0,
                                            max_tokens=120, schema=schemas.quick_schema(list(JUDGE_ACTS)))
        except Exception as e:  # noqa: BLE001
            log.info("问要不要说失败：%s", e)
            return "skip"
        act, why = parse_judge(out)
        if not hasattr(self, "_judged"):
            self._judged = {}
        self._judged[gid] = {"act": act, "why": why}
        verdict = JUDGE_ACTS.get(act, ("", "skip"))[1]
        log.info("群 %s：拿不准，问了一下 → %s（%s）", gid, act, why[:40])
        return verdict

    def _last_user_mid(self, gid: int):
        last = self.db.conn.execute("SELECT qq_msg_id FROM qq_group_messages WHERE group_id=? AND role='user' "
                                    "AND qq_msg_id IS NOT NULL ORDER BY id DESC LIMIT 1", (gid,)).fetchone()
        return last["qq_msg_id"] if last else None

    def turns_since_her(self, gid: int) -> int:
        r = self.db.conn.execute("SELECT MAX(id) m FROM qq_group_messages WHERE group_id=? AND role='assistant'",
                                 (gid,)).fetchone()
        last = int(r["m"] or 0)
        if not last:
            return 99
        return int(self.db.conn.execute("SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND role='user' AND id>?",
                                        (gid, last)).fetchone()["n"])

    # ================= 要查一会儿：先回一句 =================
    async def _agent_filler(self, gid: int, goal: str = ""):
        """要查一会儿：先短回一句（每个群 10 分钟最多一次）。21.1：用她自己的口气现写一句，不是固定那几句；写不出来再用固定的。"""
        k = f"agent_filler_{gid}"
        if time.time() - float(self.db.get(k, 0) or 0) < 600:
            return
        if hasattr(self, "open_promises") and self.open_promises(gid):
            return                                   # 25.0 刚答应过还没给：别再来一句“我去看看”
        h3 = int(self.db.conn.execute("SELECT COUNT(*) n FROM qq_group_messages WHERE group_id=? AND role='assistant' AND ts>?",
                                      (gid, time.time() - 180)).fetchone()["n"])
        if h3 >= 2:
            return                                   # 35.2 P7 3 分钟里已经说了 2 条：占位这句不发（11-03 两次刷屏里都有它）
        self.db.set(k, time.time())
        text = ""
        if self.gk(gid).get("agent_filler_gen", True) and goal:
            used = list(self.db.get("agent_fillers_used") or [])[-6:]
            p = self.brain.persona
            side = rollout.on(self.cfg, "side_persona")          # 42.0 排期：旁路上说的话也带她的口气（到日子才带）
            voice = (self.v2_anchor(gid) if hasattr(self, "v2") and self.v2(gid) else self.anchor()) if side and hasattr(self, "anchor") else ""
            prompt = filler_prompt(p.name, p.identity or "", goal, self.transcript(gid, 4), used, voice)
            try:
                out = await asyncio.wait_for(self.brain.llm.chat([{"role": "user", "content": prompt}], role="gate",
                                                                 temperature=0.9, max_tokens=30), 6)
                text = filler_clean(out)
                if text and hasattr(self, "side_line_ok") and not self.side_line_ok(gid, text):   # 42.0 底线规则现在就过（链接、自称 AI……）
                    log.info("群 %s：先回的那句没过发前检查，换成现成的（%s）", gid, text)
                    text = ""
            except Exception as e:  # noqa: BLE001
                log.info("先回一句没写出来：%s", e)
            if text:
                self.db.set("agent_fillers_used", (used + [text])[-6:])
        text = text or random.choice(FILLERS)
        try:
            from aigroup.onebot import text_seg
            mid = await self.ob.send_group(gid, [text_seg(text)])
            self._record(gid, self.ob.self_id or 0, self.brain.persona.name, text, mid, role="assistant")
            if hasattr(self, "note_sent"):               # 25.0 先回的这句也是答应：记一笔，查完给了结果就销账
                self.note_sent(gid, [text], question=goal)
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：“等我看看”没发出去：%s", gid, e)

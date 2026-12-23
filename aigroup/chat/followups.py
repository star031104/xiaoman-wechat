"""约定和跟进：记约定要有原话依据、打气只给考试比赛这类事、有结果就作废、翻旧账关话题（原 v362.py）。

36.2 按《复盘 11-10 突然翻旧账》和 11-09 日报 P1～P4 做的（都能在小屋里单独关）：

- A 翻旧账（约定 qq_plans）：
  · 整理时记约定，日期要在原话里找得到依据（今天 / 明天 / 周四 / 11.8 / 晚上八点……），而且算出来的那天要对得上；
    找不到就不记（聊推荐杯子，没人说日期，整理编了个一周以后，到点“@小王 榨汁杯那款，直接下单”→“这都好久以前聊的了吧”）
  · 同一批记的同一件事不按人各记一条（眼霜给小王、老板各记了一条）
  · 事前打气只给考试、面试、自己打的比赛这类事，记下超过 3 天的不打气，人不在不打气
  · 打气 / 事后问之前：这事记下以后群里已经有了结果（买了、考完、发了截图……）就作废；有人说过“很久以前 / 翻旧账”也作废
- B 刷屏：“等的人开口了”（含“多半在跟她说”）一轮只免一次冷却（11-09 13:32 39 秒 4 条、18:14 42 秒 3 条都是这条路）
- D 编自己的过去（“我上学那会儿”“我当年”）：规则直接拦（记在 check_life_done 名下，和“打算说成做过”同属编经历）
- E 看不清的图认出牌子、型号（“就是那个银黑配色的DL入门款吧”，图说明里写着看不清）：规则直接拦（记在 check_price_src 名下，同属“具体说法没出处”）
- C 吐槽时说风凉话：critic_enforce 加第 19 条（自检整体是影子时这条照样拦）
- F 一句一回：B 收紧以后，再加 I“有人吐槽只接一句”
- G “刷到的”：只分享群里最近真聊过的项目、当天的新闻
- I 局面判断看到有人吐槽：提示只接情绪、不劝不催；没人叫她时 3 分钟里只接一句
- K FAILURE_MODES 第 23 条“主动开口没由头”（自检影子记录）
- H 主动的事（提醒、天气、刷到的、打气）不搭在有人刚问她、她还没回的那一轮里说
- J 每天的安排只照最近 3 天定下 / 有结果的事写（眼霜被写进 11-09 的安排，她更理直气壮地去提）
"""
from __future__ import annotations

import logging
import random
import re
import time

log = logging.getLogger("aigroup.followups")


# ---------------- A 打气 / 事后问之前 ----------------
# 值得事前打个气的事：自己要上场、要被考、要出发
CHEER_RX = re.compile(r"考试|考研|考公|笔试|面试|一面|二面|三面|终面|复试|答辩|比赛|决赛|半决赛|擂台|单打|双打|打球|上场|首发|"
                      r"体检|看病|手术|拔牙|出发|飞机|航班|高铁|报到|入职|上岸|演出|表演|汇报|述职|路演|驾照|科目[一二三四]|"
                      r"论文|交稿|截止|deadline|ddl|DDL|马拉松|跑步|考级|雅思|托福|四级|六级|期中|期末|开题|中期|presentation|pre\b")
# 记下以后群里已经有了结果（“买了”“考完了”“到了”“发了”……）
RESULT_RX = re.compile(r"买了|买到|下单|拍了|入手|到货|到了|收到|搞定|弄好|弄完|做完|干完|写完|交了|提交了|考完|面完|考过|过了|没过|"
                       r"上岸|结束了|结果出|出结果|出分|赢了|输了|拿到|拿了|完成了|去过了|回来了|发过了|用了|试了|"
                       r"效果|好用|不好用|还行|一般般")
# 有人说这是旧事、在翻旧账（“这都好久以前聊的了吧”）
STALE_RX = re.compile(r"很久以前|好久以前|很久之前|好久之前|老早|早就|过去好久|过去很久|都过去了|翻旧账|旧账|上辈子|多久(以前|之前)的事|"
                      r"几百年前|陈年旧事")

# ---------------- G 刷到的：话题在群里怎么叫 ----------------
TOPIC_ALIASES = {
    "LOL": ("lol", "英雄联盟", "s赛", "s16", "lpl", "lck", "msi", "世界赛", "瑞士轮"),
    "英雄联盟": ("lol", "英雄联盟", "s赛", "s16", "lpl", "lck", "msi", "世界赛"),
    "KPL": ("kpl", "王者", "荣耀"),
    "王者": ("kpl", "王者", "荣耀"),
    "王者荣耀": ("kpl", "王者", "荣耀"),
    "无畏契约": ("瓦", "无畏", "vct", "valorant", "瓦罗兰特"),
    "瓦": ("瓦", "无畏", "vct", "valorant"),
    "羽毛球": ("羽毛球", "打球", "单打", "双打", "球拍", "国羽", "羽球"),
    "足球": ("足球", "球赛", "欧冠", "英超", "世界杯", "国足"),
    "奶茶": ("奶茶", "茶颜", "喜茶", "霸王茶姬", "蜜雪"),
    "AI": ("ai", "大模型", "gpt", "claude", "deepseek", "智能体"),
}


def topic_words(topic: str) -> tuple[str, ...]:
    t = str(topic or "").strip()
    for k, v in TOPIC_ALIASES.items():
        if t.lower() == k.lower() or t.lower().startswith(k.lower()):
            return tuple({t.lower(), *v})
    return (t.lower(),)


class FollowupsMixin:
    # ================= A 约定 =================

    def plan_resolved(self, gid: int, p: dict, now: float | None = None) -> str:
        """记下这件事以后，群里已经有了结果 / 有人说这是旧事 / 有人说别提了：返回原因（作废），没有返回空字符串。"""
        if not self.gk(gid).get("plans_check_result", True):
            return ""
        now = now or time.time()
        from aigroup.chat.address import TAG, content_terms
        names = self._name_terms(gid) if hasattr(self, "_name_terms") else set()
        terms = content_terms(str(p.get("what") or "")) - names
        if not terms:
            return ""
        created = float(p.get("created") or 0)
        rows = self.db.conn.execute("SELECT ts, user_id, role, content FROM qq_group_messages WHERE group_id=? AND ts>? AND ts<=? "
                                    "ORDER BY id LIMIT 600", (gid, created + 60, now)).fetchall()
        uid = int(p.get("user_id") or 0)
        # 结果只看临近那天的（due 前 1 天起）：一个月后的考试，今天说“我已经复习一半了”不算考完
        res_from = max(created + 60, float(p.get("due") or 0) - 86400)
        prev_her = ""
        for r in rows:
            c = TAG.sub("", str(r["content"] or ""))
            if r["role"] == "assistant":
                prev_her = c
                continue
            if STALE_RX.search(c) and (terms & content_terms(prev_her + c)):
                return f"有人说这是旧事（「{c[:16]}」）"
            if not (terms & content_terms(str(r["content"] or ""))):
                continue
            if float(r["ts"]) >= res_from and (not uid or int(r["user_id"] or 0) == uid) and RESULT_RX.search(c):
                return f"记下以后已经有了结果（「{c[:16]}」）"
        if hasattr(self, "_closed_hit"):
            w = self._closed_hit(gid, str(p.get("what") or ""), now)
            if w:
                return w[:40]
        return ""

    def plan_cheer_ok(self, gid: int, p: dict, now: float | None = None) -> str:
        """事前打气能不能说：返回不说的原因，空字符串 = 可以说。"""
        g = self.gk(gid)
        now = now or time.time()
        what = str(p.get("what") or "")
        if g.get("plans_cheer_only_events", True) and not CHEER_RX.search(what):
            return f"「{what[:12]}」不是考试 / 面试 / 比赛这类事，不打气"
        days = float(g.get("plans_cheer_max_days", 3) or 0)
        if days and now - float(p.get("created") or now) > days * 86400:
            return f"「{what[:12]}」是 {int((now - float(p.get('created') or now)) / 86400)} 天前记的，不打气"
        return ""

    def person_present(self, gid: int, uid: int, now: float | None = None, minutes: float = 30) -> bool:
        now = now or time.time()
        r = self.db.conn.execute("SELECT MAX(ts) t FROM qq_group_messages WHERE group_id=? AND user_id=?", (gid, int(uid))).fetchone()
        return bool(r and r["t"] and now - float(r["t"]) <= minutes * 60)

    # ================= H 有人刚问她、她还没回 =================
    def pending_to_her(self, gid: int, now: float | None = None, minutes: float = 10) -> str:
        """最近 minutes 分钟里有冲她来的话（@ 她 / 回复她），在她最后一句之后、还没回：返回那句（主动的事先别说）。"""
        if not self.gk(gid).get("proactive_wait_reply", True):
            return ""
        now = now or time.time()
        her = self.db.conn.execute("SELECT MAX(ts) t FROM qq_group_messages WHERE group_id=? AND role='assistant'", (gid,)).fetchone()
        since = max(now - minutes * 60, float((her["t"] if her else 0) or 0))
        r = self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' AND to_her=1 AND ts>? "
                                 "ORDER BY id DESC LIMIT 1", (gid, since)).fetchone()
        return str(r["content"] or "")[:30] if r else ""

    # ================= G 刷到的：群里最近真聊过这个项目 =================
    def topic_talked(self, gid: int, topic: str, days: float = 14, now: float | None = None) -> int:
        now = now or time.time()
        ck = self.__dict__.setdefault("_topic_talk_cache", {})
        key = (gid, topic)
        hit = ck.get(key)
        if hit and now - hit[0] < 3600:
            return hit[1]
        words = topic_words(topic)
        n = 0
        for r in self.db.conn.execute("SELECT content FROM qq_group_messages WHERE group_id=? AND role='user' AND ts>?",
                                      (gid, now - days * 86400)).fetchall():
            c = str(r["content"] or "").lower()
            if any(w and w in c for w in words):
                n += 1
        ck[key] = (now, n)
        return n

    # ================= 想念：一整天没见到他，带一件具体的事找他一次（33.0） =================
    async def longing_tick(self, gid, st) -> bool:
        """老大一整天没在群里说话：白天 @ 他一次（可以连发两三条短的）。连续 3 次没理就歇 7 天。"""
        if not (self.v2(gid) and self.gk(gid).get("longing", True)):
            return False
        fav = self.fav_uid(gid)
        now_dt, now = self.brain.now(), time.time()
        if not fav or not (10 <= now_dt.hour < 22) or now < float(self.db.get(f"v33_long_pause_{gid}") or 0):
            return False
        r = self.db.conn.execute("SELECT MAX(ts) t FROM qq_group_messages WHERE group_id=? AND role='user' AND user_id=?",
                                 (gid, fav)).fetchone()
        last = float(r["t"] or 0) if r else 0.0
        if not last or now - last < 24 * 3600:
            return False
        day = f"v33_long_fire_{gid}_{now_dt:%Y-%m-%d}"
        if self.db.get(day):
            return False
        fires = list(self.db.get(f"v33_long_fires_{gid}") or [])
        gap = float(self.gk(gid).get("longing_every_days", 7) or 0)
        if gap and fires and now - float(fires[-1]) < gap * 86400:
            return False                               # 38.7 隔这么多天才再找他一次（以前天天 @，像查岗）
        if len(fires) >= 3:
            ign = 0
            for ts in fires[-3:]:
                hit = self.db.conn.execute("SELECT 1 FROM qq_group_messages WHERE group_id=? AND role='user' AND user_id=? "
                                           "AND ts>? AND ts<? LIMIT 1", (gid, fav, ts, ts + 6 * 3600)).fetchone()
                ign = 0 if hit else ign + 1
            if ign >= 3:
                self.db.set(f"v33_long_pause_{gid}", now + 7 * 86400)
                log.info("群 %s：想念 @ 连着 3 次没人理，歇 7 天", gid)
                return False
        if random.random() > 0.01:                    # 一分钟一次：大概 10 点以后一两个小时里的某个时候
            return False
        self.db.set(day, now)
        name = self.fav_name(gid)
        why = (f"{name}已经一整天多没在群里说话了，你有点想他。@他一下（写 [@{name}] 不行就直接叫“{name}”），"
               "带一件具体的事来找他：他前几天提过的事后来怎么样了，或者你今天看到一个他会感兴趣的东西。一条就够，短。"
               "别只喊人，别说“跑哪去了”“怎么不回我”这种像查岗的话，别说“想念值”")
        said = False
        async with st.lock:
            try:
                said = bool(await self.speak(gid, mentioned=False, owner_spoke=True, trigger=None, who=name, why=why,
                                             must=True))
            except Exception as e:  # noqa: BLE001
                log.info("群 %s 想念 @ 出错：%s", gid, e)
        if said:
            self.db.set(f"v33_long_fires_{gid}", (fires + [now])[-10:])
        return said

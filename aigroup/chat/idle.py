"""空闲时：群里安静太久自己冒个泡、到点了补回半夜叫过她的（补回那句在 pacing.py）。idle_tick 每分钟被调一次。"""
from __future__ import annotations

import logging
import random
import time

log = logging.getLogger("aigroup.group")


class IdleMixin:
    async def idle_tick(self, step_minutes: float = 1.0):
        """每分钟调一次。"""
        try:                                                    # 21.1.1 有地方写了数据库没提交：写锁一直占着，
            if getattr(self.db.conn, "in_transaction", False):  # 小管家 / 回放脚本会报 database is locked。每分钟兜底提交一次
                self.db.conn.commit()
                self.db.set("open_txn_fixed", int(self.db.get("open_txn_fixed", 0) or 0) + 1)
        except Exception:  # noqa: BLE001
            pass
        from aigroup.core.schedule import in_quiet, parse_range
        try:
            self.evaluate_effects()
        except Exception as e:  # noqa: BLE001
            log.info("统计接话效果出错：%s", e)
        if hasattr(self, "ops_tick"):                          # 39.0 运维体检：复核停了、接口坏了、余额不够 → 小屋横条
            try:
                await self.ops_tick()
            except Exception as e:  # noqa: BLE001
                log.info("运维体检出错：%s", e)
        if hasattr(self, "tool_reminders_tick"):               # 19.0 当面要的提醒：到点就发（免打扰、活跃时段都不管）
            try:
                await self.tool_reminders_tick()
            except Exception as e:  # noqa: BLE001
                log.warning("到点提醒出错：%s", e)
        now_dt = self.brain.now()
        if in_quiet(now_dt, self.cfg.get("quiet_hours")):
            return
        now = time.time()
        for gid in self.groups:
            g = self.gk(gid)                                    # 2.2 每个群可以有自己的冒泡时段、冒泡概率
            r = parse_range(str(g.get("active_hours") or ""), now_dt)
            in_active = not r or (r[0] <= now_dt < r[1])
            st = self._st(gid)
            if st.lock.locked() or st.speaking or (st.pending and not st.pending.done()) or self.muted(gid):
                continue
            # 半夜有人叫她：醒了（免打扰时段一过）就补一句，不用等到冒泡时段
            if await self._night_catch_up(gid, st, now):
                continue
            if hasattr(self, "pitch_tick"):                      # 21.0 刚才觉得“再等等”的那句：到时候了再判一次
                try:
                    if await self.pitch_tick(gid, st, now):
                        continue
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s 等等再说出错：%s", gid, e)
            if hasattr(self, "promise_tick"):                    # 25.0 答应了要给的结果：到点还没给就补
                try:
                    if await self.promise_tick(gid, st, now):
                        continue
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s 补答应的事出错：%s", gid, e)
            if hasattr(self, "episodes_tick") and hasattr(self, "_spawn") and self.episodes_due(gid, now):
                self._spawn(self.episodes_tick(gid))             # 35.0 攒够一段：后台写带出处的摘要
            if not in_active:
                continue
            if hasattr(self, "celebrate_tick") and await self.celebrate_tick(gid, st):   # 生日、节日：说一声
                continue
            if hasattr(self, "weather_tick") and await self.weather_tick(gid, st):     # 4.4 在外地的群友那边要变天
                continue
            if hasattr(self, "longing_tick") and await self.longing_tick(gid, st):    # 33.0 一整天没见老大：@ 他一次
                continue
            if hasattr(self, "plans_tick") and await self.plans_tick(gid, st):     # 约好的事：到点提醒 / 事后问
                continue
            if hasattr(self, "feed_tick"):                       # 20.2 后台攒“刷到的”候选（不调大模型）
                try:
                    self.feed_tick(gid, now)
                    if hasattr(self, "headlines_tick"):          # 40.0 每天两次刷真标题当谈资
                        self.headlines_tick(gid, now)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s 刷候选出错：%s", gid, e)
            if (hasattr(self, "topic_watch") and self.gk(gid).get("topic_watch", True) and now_dt.hour >= 10
                    and not self.db.get(f"topic_watch_{gid}_{now_dt:%Y-%m-%d}_go") and hasattr(self, "_spawn")):
                self.db.set(f"topic_watch_{gid}_{now_dt:%Y-%m-%d}_go", True)
                self._spawn(self.topic_watch(gid))               # 30.0 群里一直在聊的事：每天跟进一次（后台查，不挡着聊天）
            if hasattr(self, "share_due") and self.share_due(gid, now, step_minutes):  # 偶尔分享刷到的东西
                try:
                    await self.share(gid, st)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s 分享出错：%s", gid, e)
                continue
            topic = self.bubble_due(gid, now)
            if not topic:
                continue
            last = self.db.conn.execute(
                "SELECT ts FROM qq_group_messages WHERE group_id=? ORDER BY id DESC LIMIT 1", (gid,)).fetchone()
            hours = (now - float(last["ts"])) / 3600
            self.db.set(f"qq_idle_{gid}", now)
            if topic == "feed":                                 # 话题是刷到的东西：走分享（有评分卡和衰减）
                try:
                    await self.share(gid, st)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s 冒泡（分享）出错：%s", gid, e)
                continue
            why = (f"群里已经安静了 {hours:.0f} 个多小时。你心里一直有句话想说：{topic}。现在随口说出来，"
                   "一两句话，自然一点，别说“大家好”“怎么没人说话”这种。"
                   f"聊天记录里最后那些话已经是 {hours:.0f} 个多小时以前的了，提到时别说成“刚才”“刚说”")
            async with st.lock:
                try:
                    if await self.speak(gid, mentioned=False, owner_spoke=False, trigger=None, who="", why=why):
                        self.use_thoughts(gid, topic)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s 冒泡失败：%s", gid, e)

    def bubble_due(self, gid: int, now: float) -> str:
        """24.0 冒泡重做（dsh-speak-up 的零成本骰子 + 必须有话题）：
        群里静了 idle_hours 以上、最后一句不是她、隔上次冒泡 idle_gap_hours 以上、没被连着冷落，才每 30 分钟掷一次骰子
        （基础 idle_chance / 2，连着没中每次 +10%、最多 40%；静了 6 小时以上 ×1.5）。中了还要有话题：
        她憋着的一句（想法池）或者够格的刷到的；都没有就不冒（以前没话题也让模型硬找，7 天一次都没触发过）。
        返回话题（想法池里的一句 / "feed"），不冒泡返回空。"""
        g = self.gk(gid)
        last = self.db.conn.execute(
            "SELECT ts, role FROM qq_group_messages WHERE group_id=? ORDER BY id DESC LIMIT 1", (gid,)).fetchone()
        if not last or last["role"] == "assistant":        # 群里从没人说过话 / 最后一句就是她：不自言自语
            return ""
        quiet = now - float(last["ts"])
        if quiet < float(g["idle_hours"]) * 3600 or quiet > 3 * 86400:
            return ""
        streak = self.reach(gid, now)[1] if hasattr(self, "reach") and g.get("reach_gate", True) else 0
        from aigroup.chat.feedback import reach_gap_mult
        if now - float(self.db.get(f"qq_idle_{gid}", 0) or 0) < float(g["idle_gap_hours"]) * 3600 * reach_gap_mult(streak):
            return ""
        if self.ignored_count(gid, now) >= 2:              # 刚被冷落过：先别冒泡
            return ""
        key = f"qq_bubble_roll_{gid}"
        roll = self.db.get(key) or {}
        if now - float(roll.get("ts") or 0) < 30 * 60:
            return ""
        misses = int(roll.get("misses") or 0)
        p = min(0.4, float(g["idle_chance"]) / 2 + 0.1 * misses) * (1.5 if quiet > 6 * 3600 else 1.0)
        if hasattr(self, "reach_factor"):                  # 31.0 主动说的最近有没有人接
            p *= self.reach_factor(gid, now)
        if random.random() >= p:
            self.db.set(key, {"ts": now, "misses": misses + 1})
            return ""
        self.db.set(key, {"ts": now, "misses": 0})
        pool = [x for x in (self.db.get(f"qq_thoughts_{gid}") or []) if now - float(x.get("ts") or 0) < 6 * 3600]
        if pool:
            return str(pool[-1].get("text") or "")
        try:
            if (hasattr(self, "feed_candidates") and not (self.share_pause(gid, now) if hasattr(self, "share_pause") else "")
                    and any(c["score"] >= float(g.get("feed_min", 0.25)) for c in self.feed_candidates(gid))):
                return "feed"
        except Exception:  # noqa: BLE001
            pass
        log.info("群 %s：想冒个泡，但没什么想说的，算了", gid)
        return ""

    # ---------------- 30.0 并进来的：原来的 LifeMixin（life.py） ----------------

    def _clean_interests(self):
        """1.3 之前自动整理的兴趣词里混着性格词：缓存里有就洗掉（以前只在读的时候过滤，缓存一直是脏的）。"""
        cur = self.db.get("qq_interests")
        if isinstance(cur, list):
            clean = self.interests_from(cur)
            if clean != cur:
                self.db.set("qq_interests", clean)
                log.info("兴趣词里去掉了性格词：%s", "、".join(w for w in cur if w not in clean))

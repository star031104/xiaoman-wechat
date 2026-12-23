"""答应了要给结果的，到点还没给：补上（25.0；M8 主动）。

她说“我去看看 / 我翻翻赛程 / 等我核一下 / 晚点告诉你”时记一笔（memory/promises.py：答应了谁、他问的是什么、多久内给）。
之后她说了有内容的话就算兑现；到点还没兑现 → 空闲检查里补上：再查一次，查到就说，查不到就认一句“刚才说去看，没看成”。
以前是“我这就去查一下”→ 一分钟后“还没查完”→ 25 分钟没下文，群友催“结果呢”+ 戳一戳。
说话前查的那几样（说查到了却没查过、又答应一遍、照抄给她看的原话、接错人）在 chat/slips.py。
"""
from __future__ import annotations

import logging
import time

from aigroup.memory.promises import found_something

log = logging.getLogger("aigroup.group")


class PromiseMixin:
    async def promise_tick(self, gid: int, st, now: float | None = None) -> bool:
        """空闲检查里调：答应了的到点还没给 → 再查一次，查到就说，查不到就认一句。补过一次就不再补。"""
        if not self.gk(gid).get("promise_ledger", True):
            return False
        now = now or time.time()
        if hasattr(self, "deep_running") and self.deep_running(gid):
            return False                             # 40.0 她正在认真查（要几分钟），查完自己会交：别半路再补一次
        due = [p for p in self.open_promises(gid, now, hours=6) if float(p["due"]) <= now]
        if not due:
            return False
        p = due[0]
        late = (now - float(p["ts"])) / 60
        if late > float(self.gk(gid).get("promise_expire_minutes", 90) or 90):
            self.promise_mark(p["id"], "expired")
            return False
        self.promise_mark(p["id"], "followed", now)
        web = ""
        if p["question"] and hasattr(self, "_agent_research") and getattr(self, "agent_on", lambda g: False)(gid):
            try:
                web = await self._agent_research(gid, str(p["question"])[:120], "quick", False,
                                                 question=str(p["question"])[:128]) or ""
            except Exception as e:  # noqa: BLE001
                log.info("群 %s：补答应的事时查资料出错：%s", gid, e)
        who = p["target_name"] or "他"
        found = found_something(web)
        why = (f"你 {late:.0f} 分钟前答应了{who}（他问的是「{str(p['question'])[:40]}」），说的是「{p['text'][:24]}」，"
               "到现在还没给结果。" + ("现在把你查到的直接告诉他，一两句，别再说“我去看看”。" if found else
                                  "你还是没查到：直说没查到、认一句（“刚才说去翻，结果没翻到靠谱的”），别编，也别再说“我再看看”。"))
        log.info("群 %s：答应%s的事 %.0f 分钟了还没给，补上（%s）", gid, who, late, "查到了" if found else "没查到")
        async with st.lock:
            try:
                return bool(await self.speak(gid, mentioned=False, owner_spoke=False, trigger=None, who=who, why=why,
                                             web=web or "", must=True, may_rewrite=True))   # 37.1 答应过的事
            except Exception as e:  # noqa: BLE001
                log.info("群 %s 补答应的事出错：%s", gid, e)
                return False

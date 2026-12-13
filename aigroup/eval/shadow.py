"""39.0 影子对比：换模型之前，先让新模型“陪跑”。

她每次要说话时，主模型（现在是 DeepSeek）照常写、照常发；同一时刻、同一份提示词也发给候场的接口
（config.llm.yaml 里标了 staged: true 的，比如 GPT），它写的只存进 qq_shadow，绝不发到群里。
攒够了用 scripts/compare.py 两两比（交换顺序判两次、可以两个裁判一起判），符号检验 + 区间，
够 100 对分出胜负、而且新模型明显更好，再到小屋“大模型”页把候场状态切到 live。

花费：陪跑的钱算进当天总账（llm_stats 的 usd），另外单独记 shadow_usd；每天最多花 shadow_daily_usd（默认 0.5 美元），
到了就停；同一个群同一种用途一次只陪跑一个。Key 没填 / 没有候场接口 / 候场状态不是 shadow 时这里什么都不做。
"""
from __future__ import annotations

import json
import logging
import random
import time

from aigroup.eval.metrics import EVENTS_SCHEMA
from aigroup.llm.schemas import plan_for, validate

log = logging.getLogger("aigroup.shadow")

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_shadow (           -- 39.0 候场模型陪跑写的（从不发出去）
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    group_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'chat',
    trace TEXT NOT NULL DEFAULT '',
    main_profile TEXT NOT NULL DEFAULT '',
    main_raw TEXT NOT NULL DEFAULT '',
    shadow_profile TEXT NOT NULL DEFAULT '',
    shadow_raw TEXT NOT NULL DEFAULT '',
    ms INTEGER,
    usd REAL,
    parse_ok INTEGER NOT NULL DEFAULT 0,      -- 写出来的计划能不能解析
    schema_errs TEXT NOT NULL DEFAULT '',     -- 不合结构的地方（json_schema 生效时应该总是空）
    main_act TEXT NOT NULL DEFAULT '',
    shadow_act TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL DEFAULT '',         -- scripts/compare.py 判的：main / shadow / tie
    judge_note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_qq_shadow ON qq_shadow(group_id, ts);
"""


def plan_brief(raw: str) -> tuple[bool, str, str]:
    """计划 JSON → (能不能解析, act, 说的话)。"""
    from aigroup.chat.prompt import PromptMixin
    d = PromptMixin.parse_plan_text(raw or "")
    if not d:
        return False, "", ""
    return True, d["act"], " / ".join(d["say"])


class ShadowMixin:
    """GroupChat 里的影子对比（Tools 层）。"""

    def _shadow_init(self):
        from aigroup.eval.gold import GOLD_SCHEMA
        self.db.conn.executescript(SCHEMA + EVENTS_SCHEMA + GOLD_SCHEMA)
        self.db.conn.commit()
        self._shadow_busy: set[str] = set()

    def shadow_after(self, gid: int, role: str, messages: list[dict], main_raw: str, *, json_mode: bool = False,
                     temperature: float | None = None, trace: str = ""):
        """主模型刚写完：要陪跑就起一个后台任务（不等它、它出错也不影响她说话）。返回任务或 None。"""
        llm = getattr(getattr(self, "brain", None), "llm", None)
        chain = llm.shadow_chain(role) if hasattr(llm, "shadow_chain") else []
        if not chain:
            return None
        g = self.gk(gid)
        rate = float(g.get("shadow_rate", 1.0) or 0)
        if rate <= 0 or random.random() > rate:
            return None
        cap = float(g.get("shadow_daily_usd", 0.5) or 0)
        if cap > 0 and float(llm.stats().get("shadow_usd", 0) or 0) >= cap:
            return None
        busy = self.__dict__.setdefault("_shadow_busy", set())
        key = f"{gid}:{role}"
        if key in busy:
            return None
        busy.add(key)
        main = (getattr(llm, "last_used", None) or {}).get(role, "")
        return self._spawn(self._shadow_run(gid, role, chain[0], list(messages), main_raw, main, json_mode,
                                            temperature, trace, key))

    async def _shadow_run(self, gid, role, p, messages, main_raw, main_profile, json_mode, temperature, trace, key):
        llm = self.brain.llm
        try:
            schema = plan_for(messages) if role == "chat" else None
            r = await llm.call_profile(p, messages, role=role, temperature=temperature, json_mode=json_mode, schema=schema)
            ok, act, _ = plan_brief(r["text"]) if r["text"] else (False, "", "")
            errs = ""
            if r["text"] and schema:
                try:
                    errs = "；".join(validate(json.loads(r["text"]), schema["schema"])[:5])
                except ValueError as e:
                    errs = f"不是 JSON：{e}"[:200]
            _, main_act, _ = plan_brief(main_raw)
            self.db.conn.execute(
                "INSERT INTO qq_shadow(ts, group_id, role, trace, main_profile, main_raw, shadow_profile, shadow_raw, ms, usd, "
                "parse_ok, schema_errs, main_act, shadow_act, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), gid, role, trace or "", main_profile, (main_raw or "")[:4000], p.name, (r["text"] or "")[:4000],
                 r["ms"], r["usd"], int(ok), errs, main_act, act, r["error"]))
            self.db.conn.commit()
            log.info("群 %s：%s 陪跑完（%s，%d ms）：%s → %s", gid, p.name, role, r["ms"], main_act or "?",
                     act or ("出错：" + r["error"][:60] if r["error"] else "解析不了"))
        except Exception as e:  # noqa: BLE001
            log.info("群 %s：陪跑没成：%s", gid, e)
        finally:
            self.__dict__.setdefault("_shadow_busy", set()).discard(key)

    def shadow_summary(self, since: float, gid: int | None = None) -> dict:
        """小屋“大模型”页：陪跑了几次、能解析的比例、和主模型说 / 不说一致的比例、判过的胜负。"""
        sql = "SELECT * FROM qq_shadow WHERE ts>=?" + (" AND group_id=?" if gid else "")
        rows = self.db.conn.execute(sql, (since, gid) if gid else (since,)).fetchall()
        n = len(rows)
        ok = sum(1 for r in rows if r["parse_ok"])
        both = [r for r in rows if r["parse_ok"] and r["main_act"]]
        same = sum(1 for r in both if (r["main_act"] == "say") == (r["shadow_act"] == "say"))
        v = {k: sum(1 for r in rows if r["verdict"] == k) for k in ("main", "shadow", "tie")}
        ms = sorted(int(r["ms"] or 0) for r in rows if r["parse_ok"])
        return {"n": n, "parse_ok": round(ok / n, 3) if n else None, "errors": sum(1 for r in rows if r["error"]),
                "same_act": round(same / len(both), 3) if both else None, "verdicts": v,
                "ms_p50": ms[len(ms) // 2] if ms else None, "ms_p90": ms[int(len(ms) * 0.9)] if ms else None,
                "usd": round(sum(float(r["usd"] or 0) for r in rows), 4)}

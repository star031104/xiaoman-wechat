"""39.0 运维体检（每 10 分钟一次，出问题挂到小屋首页的横条上，好了自己消失）。

  - 记忆复核：超过 review_stale_hours（默认 36）小时没有一次复核成功 → 18 点的复核任务多半停了；
  - 外部接口：她正在用的接口最近一次是出错（而且在冷却），陪跑的接口连着出错也提一句；
  - DeepSeek 余额：每小时查一次（官方 /user/balance），低于 balance_warn_cny（默认 ¥10）就提醒充值。
  - 41.0 模型换版：deepseek-flash 是滚动的别名，官方换版当天直接生效、锁不住旧版（12-14 那次是事后才发现的）。
    每天比一次：昨天各用途“每次输出多少 token”“每次多少毫秒”，和之前同一版程序、同一思考档的几天比，
    跳了三成以上就挂横条；接口回的型号名变了也挂。
    另外每 10 分钟看一眼版本指纹（system_fingerprint）：接口回的型号名一直是别名本身（12-22 实测回的是 deepseek-flash），
    换版时变的是这个指纹。出现没见过的指纹就挂横条，3 天后自己消失。

都用 social.note_health / clear_health（小屋首页本来就会把它们显示成横条）。
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("aigroup.ops")

REVIEW = "记忆复核"
BALANCE = "DeepSeek 余额"
DRIFT = "模型可能换版了"
DRIFT_FP = "模型的版本指纹变了"
USE_NAMES = {"chat": "写稿", "room": "读局面", "judge": "挑句子", "critic": "统一自检", "gate": "门控", "listener": "听者",
             "digest": "记忆整理", "memory": "记忆", "helper": "杂活", "night": "夜里的活", "vision": "看图", "tools": "查资料",
             "deep_plan": "认真查·定题", "deep_write": "认真查·写报告", "wenyan": "文言"}


def review_issue(db, now: float, stale_hours: float = 36.0) -> str:
    """最近一次成功（有操作成功、没撤销）的复核离现在太久：返回提醒的话；没问题 / 从没复核过返回 ""。"""
    try:
        last = db.conn.execute("SELECT MAX(ts) t FROM qq_mem_runs WHERE n_ok>0 AND undone=0").fetchone()["t"]
        any_run = db.conn.execute("SELECT COUNT(*) n FROM qq_mem_runs").fetchone()["n"]
    except Exception:  # noqa: BLE001           还没有复核的表
        return ""
    if not any_run:
        return ""
    if not last:
        return "复核跑过，但一次都没成功写进去：看看复核的输出"
    h = (now - float(last)) / 3600
    if h <= stale_hours:
        return ""
    return (f"已经 {h:.0f} 小时没有复核成功了（上次 {time.strftime('%m-%d %H:%M', time.localtime(float(last)))}）："
            "看看每天 18 点的复核任务是不是停了")


def llm_issues(llm, now: float) -> dict[str, str]:
    """{名字: 问题}：在用的接口最近一次是出错而且在冷却；陪跑的接口最近一小时只有出错。"""
    out: dict[str, str] = {}
    if not hasattr(llm, "profiles"):
        return out
    live = {n for v in (getattr(llm, "routes", None) or {}).values() for n in v}
    shadow = set(llm.staged_names()) if getattr(llm, "stage", "") == "shadow" and hasattr(llm, "staged_names") else set()
    for n, p in llm.profiles.items():
        ok, err = float(getattr(p, "last_ok", 0) or 0), float(getattr(p, "last_err", 0) or 0)
        if not err or ok >= err or now - err > 3600:
            continue
        msg = str(getattr(p, "last_msg", "") or "出错了")[:120]
        if n in live and getattr(p, "cool_until", 0) > now:
            out[f"接口 {n}"] = f"最近一次调用出错，正在冷却（会自动换备用的）：{msg}"
        elif n in shadow and (not ok or now - ok > 3600):
            out[f"陪跑接口 {n}"] = f"一小时里只有出错（陪跑不影响她说话）：{msg}"
    return out


def _days_before(day: str, n: int) -> list[str]:
    from datetime import datetime, timedelta
    d = datetime.strptime(day, "%Y-%m-%d")
    return [(d - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(1, n + 1)]


def drift_issue(get_stats, today: str, days: int = 7, min_n: int = 20, jump: float = 0.3, min_days: int = 3) -> tuple[str, dict]:
    """换版报警 → (横条上的话, 细节)。没事返回 ("", 细节)。
    get_stats(day) 给那一天的 llm_stats。拿昨天（完整的一天）和再往前 days 天里“同一版程序、同一思考档、调用次数够”的日子比：
    每次输出多少 token、每次多少毫秒，和那几天的中位数比，变了 jump（默认三成）以上的算一条。
    固定格式的用途（读局面、挑句子、自检）输出的 token 数很稳，模型一换版就会动；耗时受高峰影响大，单独变不算，
    要“输出也变了”或者“两个以上的用途耗时一起变”才算。接口回的型号名和之前不一样，直接算。"""
    prev = _days_before(today, days + 1)
    yday, base_days = prev[0], prev[1:]
    y = get_stats(yday) or {}
    detail: dict = {"day": yday, "uses": {}, "models": {}}
    moved_out, moved_ms = [], []
    for use, u in (y.get("uses") or {}).items():
        n = int(u.get("n") or 0)
        if n < min_n:
            continue
        outs, mss = [], []
        for d in base_days:
            s = get_stats(d) or {}
            b = (s.get("uses") or {}).get(use) or {}
            if (int(b.get("n") or 0) >= min_n and s.get("ver") == y.get("ver")
                    and str(b.get("effort") or "") == str(u.get("effort") or "")):
                outs.append(float(b.get("out") or 0) / b["n"])
                mss.append(float(b.get("ms") or 0) / b["n"])
        if len(outs) < min_days:
            continue
        outs.sort()
        mss.sort()
        b_out, b_ms = outs[len(outs) // 2], mss[len(mss) // 2]
        o, m = float(u.get("out") or 0) / n, float(u.get("ms") or 0) / n
        d_out = (o - b_out) / b_out if b_out > 0 else 0.0
        d_ms = (m - b_ms) / b_ms if b_ms > 0 else 0.0
        detail["uses"][use] = {"n": n, "out": round(o, 1), "out_base": round(b_out, 1), "ms": round(m), "ms_base": round(b_ms),
                               "d_out": round(d_out, 2), "d_ms": round(d_ms, 2), "base_days": len(outs)}
        name = USE_NAMES.get(use, use)
        if abs(d_out) >= jump:
            moved_out.append(f"{name}每次输出 {b_out:.0f} → {o:.0f} 个 token（{d_out:+.0%}）")
        if abs(d_ms) >= jump:
            moved_ms.append(f"{name}每次 {b_ms / 1000:.1f} → {m / 1000:.1f} 秒（{d_ms:+.0%}）")
    new_models = []
    for prof, pp in (y.get("profiles") or {}).items():
        now_m = [x for x in pp.get("models") or [] if x]
        if not now_m:
            continue
        seen = {x for d in base_days for x in (((get_stats(d) or {}).get("profiles") or {}).get(prof) or {}).get("models") or []}
        if seen and set(now_m) - seen:
            new_models.append(f"{prof} 回的型号变成了 {'、'.join(sorted(set(now_m) - seen))}（之前是 {'、'.join(sorted(seen))}）")
        detail["models"][prof] = now_m
    parts = new_models + moved_out + (moved_ms if (moved_out or new_models or len(moved_ms) >= 2) else [])
    if not parts:
        return "", detail
    detail["parts"] = parts                       # 横条只放得下 160 个字：全的在这里，小屋“大模型”页看
    return "；".join(parts[:3]) + f"（{yday[5:]} 比之前几天）。留意她说话有没有变样", detail


async def deepseek_balance(llm, timeout: float = 10.0) -> float | None:
    """官方接口查余额（人民币）；没有 DeepSeek 官方接口、查不到返回 None。"""
    import httpx
    p = next((p for p in getattr(llm, "profiles", {}).values() if getattr(p, "is_deepseek", False)
              and getattr(getattr(p, "client", None), "api_key", "") not in ("", "none")), None)
    if p is None:
        return None
    async with httpx.AsyncClient(timeout=timeout) as c:
        r = await c.get("https://api.deepseek.com/user/balance", headers={"Authorization": f"Bearer {p.client.api_key}",
                                                                          "Accept": "application/json"})
        r.raise_for_status()
        d = r.json()
    for b in d.get("balance_infos") or []:
        if str(b.get("currency") or "").upper() == "CNY":
            return float(b.get("total_balance") or 0)
    return None


class OpsMixin:
    """GroupChat 里的运维体检（Tools 层）。"""

    def _standby_tick(self, gid: int, llm, now: float) -> None:
        """41.0 记忆复核的后备：今天正式的复核（Claude）没跑，到 22 点用 DeepSeek 开思考提一遍，只存不写（memory/standby.py）。"""
        g = self.gk(gid)
        if not g.get("review_standby", True) or llm is None or getattr(self, "_standby_busy", False):
            return
        try:
            from aigroup.memory import standby
            if not standby.due(self.db, gid, now, self.brain.cfg.tz, standby.HOUR):
                return
            mem = getattr(self, "memory", None)
            if mem is None:
                return
            self._standby_busy = True

            async def go():
                try:
                    await standby.run(self.db, mem, llm, gid, self.brain.cfg.tz, self_id=getattr(self.ob, "self_id", None),
                                      her=self.brain.persona.name, effort=standby.EFFORT)
                except Exception as e:  # noqa: BLE001
                    log.info("群 %s：记忆复核的后备没跑成：%s", gid, e)
                finally:
                    self._standby_busy = False
            self._spawn(go())
        except Exception as e:  # noqa: BLE001
            self._standby_busy = False
            log.info("群 %s：记忆复核的后备没起来：%s", gid, e)

    def _fp_tick(self, llm, now: float) -> None:
        """41.0 版本指纹：见过的记在 kv 的 llm_fp_seen 里（{接口: {指纹: 第一次见到的时间}}）。
        某个接口以前有过指纹、现在出现了一个没见过的 → 挂横条（3 天后自己消失）。第一次见到指纹只记不报。"""
        if llm is None or not hasattr(llm, "stats"):
            return
        try:
            profs = (llm.stats() or {}).get("profiles") or {}
            seen = self.db.get("llm_fp_seen") or {}
            dirty = False
            for prof, pp in profs.items():
                known = seen.setdefault(prof, {})
                for fp in pp.get("fp") or []:
                    if fp in known:
                        continue
                    if known:
                        old = max(known, key=lambda k: known[k])
                        model = getattr((getattr(llm, "profiles", None) or {}).get(prof), "model", "") or prof
                        self.db.set("llm_fp_alert", {"ts": now, "profile": prof, "old": old, "new": fp})
                        self.note_health(DRIFT_FP, f"{model} 的版本指纹从 {old[:8]} 变成了 {fp[:8]}：官方多半换了模型版本。"
                                                   "这几天留意她说话有没有变样；要对一下就跑 "
                                                   "scripts/tier_compare.py --use judge --efforts off --tag 换版")
                        log.warning("接口 %s 的版本指纹变了：%s → %s", prof, old, fp)
                    known[fp] = now
                    dirty = True
            if dirty:
                self.db.set("llm_fp_seen", seen)
            a = self.db.get("llm_fp_alert") or {}
            if a and now - float(a.get("ts") or 0) > 3 * 86400 and DRIFT_FP in self.health_issues():
                self.clear_health(DRIFT_FP)
        except Exception as e:  # noqa: BLE001
            log.info("版本指纹没看成：%s", e)

    def _drift_tick(self, llm) -> None:
        """41.0 换版报警：一天比一次（存在 kv 的 llm_drift 里，小屋“大模型”页也看它）。"""
        if llm is None or not hasattr(llm, "stats") or not hasattr(llm, "_today"):
            return
        try:
            today = llm._today()
            last = self.db.get("llm_drift") or {}
            if last.get("checked") == today:
                return
            msg, detail = drift_issue(lambda d: self.db.get(f"llm_stats_{d}") or {}, today)
            self.db.set("llm_drift", {"checked": today, "msg": msg, **detail})
            if msg:
                self.note_health(DRIFT, msg)
            else:
                self.clear_health(DRIFT)
        except Exception as e:  # noqa: BLE001
            log.info("换版报警没算成：%s", e)

    async def ops_tick(self, now: float | None = None):
        now = now or time.time()
        if now - float(self.__dict__.get("_ops_ts") or 0) < 600:
            return
        self._ops_ts = now
        g = self.g if isinstance(getattr(self, "g", None), dict) else {}
        if not hasattr(self, "note_health"):
            return
        msg = review_issue(self.db, now, float(g.get("review_stale_hours", 36) or 36))
        if msg:
            self.note_health(REVIEW, msg)
        else:
            self.clear_health(REVIEW)
        llm = getattr(self.brain, "llm", None)
        bad = llm_issues(llm, now)
        for k, v in bad.items():
            self.note_health(k, v)
        for k in list(self.health_issues()):
            if (k.startswith("接口 ") or k.startswith("陪跑接口 ")) and k not in bad:
                self.clear_health(k)
        self._drift_tick(llm)
        self._fp_tick(llm, now)
        for gid in sorted(getattr(self, "groups", None) or []):
            self._standby_tick(gid, llm, now)
        warn = float(g.get("balance_warn_cny", 10) or 0)
        last = self.db.get("llm_balance") or {}
        if warn > 0 and now - float(last.get("ts") or 0) >= 3600:
            try:
                cny = await deepseek_balance(llm)
            except Exception as e:  # noqa: BLE001
                self.db.set("llm_balance", {"ts": now, "cny": last.get("cny"), "ok": False, "err": str(e)[:120]})
                log.info("查 DeepSeek 余额没成：%s", e)
                return
            if cny is None:
                return
            self.db.set("llm_balance", {"ts": now, "cny": round(cny, 2), "ok": True})
            if cny < warn:
                self.note_health(BALANCE, f"只剩 ¥{cny:.2f} 了（低于 ¥{warn:g}）：到 DeepSeek 开放平台充值，没钱了她就说不了话")
            else:
                self.clear_health(BALANCE)

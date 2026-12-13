"""39.0 运维体检（每 10 分钟一次，出问题挂到小屋首页的横条上，好了自己消失）。

  - 记忆复核：超过 review_stale_hours（默认 36）小时没有一次复核成功 → 18 点的复核任务多半停了；
  - 外部接口：她正在用的接口最近一次是出错（而且在冷却），陪跑的接口连着出错也提一句；
  - DeepSeek 余额：每小时查一次（官方 /user/balance），低于 balance_warn_cny（默认 ¥10）就提醒充值。

都用 social.note_health / clear_health（小屋首页本来就会把它们显示成横条）。
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("aigroup.ops")

REVIEW = "记忆复核"
BALANCE = "DeepSeek 余额"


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

"""大模型调用：多个免费接口按用途分组，按顺序自动兜底。

config.yaml 里：
    llm.profiles   各个接口（base_url / api_key / model / extra_body ...）
    llm.routes     每种用途按顺序用哪些接口：chat（聊天）、helper（记忆/日记）、vision（看图）
某个接口报错（限流、并发超限、超时、5xx），会自动换下一个，并让它“冷却”一会儿。

41.0：
    llm.thinking   DeepSeek 的思考档按用途配：{用途: off / low / high / max}。用途是调用时给的 use
                   （room 读局面、critic 统一自检……），没给就是路线名（judge、memory……）。不写 = 都不开，和 40.x 一样。
                   小屋“大模型”页能改（存在 kv 的 llm_thinking 里，盖过配置文件）。
    llm.paid_ok    只有这几家可以花钱，比如 [deepseek]；别家的接口要明说不花钱（free: true，或者价格写成全 0）才进路线。
                   不写 = 不管。
    路线里最后一个接口（后面没有备用了）遇到一时的毛病（超时、断线、限流）会自己再试一次。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time

import httpx
from openai import AsyncOpenAI

from .models import EFFORTS, caps_for, caps_of, is_free, norm_effort
from .request import DEEPSEEK_BETA, build_kwargs, schema_rejected, strict_rejected

log = logging.getLogger("aigroup.llm")
STAGES = ("off", "shadow", "live")           # 39.0 候场接口（staged: true）的三种状态：不用 / 只陪跑对比 / 上场


class Profile:
    def __init__(self, name: str, c: dict, proxy: str | None, keys: dict | None = None):
        self.name = name
        api_key = c.get("api_key") or (keys or {}).get(c.get("key") or "", "")
        self.model = c["model"]
        self.extra_body = dict(c.get("extra_body") or {})
        self.base_url = str(c.get("base_url") or "")
        # 39.0 能力表（models.py）：是哪家、发什么参数、价格……都在这里一次算好；下面几个属性留着给老代码和测试用
        self.caps = caps_for(c)
        self.is_deepseek = self.caps.is_deepseek
        self.is_openai = self.caps.is_openai           # 38.5 GPT-6.x 是推理模型：max_completion_tokens、reasoning_effort，默认不传 temperature
        self.reasoning_effort = c.get("reasoning_effort")
        # DeepSeek 的新模型默认开着“思考”：每次多出几十上百个推理 token、慢一倍，而且 temperature 不生效。
        # 计划 JSON 里已经有 think 字段，所以默认关掉（profile 里写 thinking: true 可以再打开）
        if self.is_deepseek and not c.get("thinking") and "thinking" not in self.extra_body:
            self.extra_body["thinking"] = {"type": "disabled"}
        self.json_mode = self.caps.json_object         # 支持 response_format=json_object
        self.tools = self.caps.tools                   # 19.0 支持工具调用（function calling）
        # 每百万 token 的价格（命中缓存, 没命中, 输出），用来估算花费；DeepSeek flash 默认值见官方定价页
        self.price = list(self.caps.price)
        self.temperature = c.get("temperature")
        self.max_tokens = c.get("max_tokens")
        self.staged = bool(c.get("staged"))            # 39.0 候场：llm.stage=shadow 时只陪跑对比
        self.free = is_free(c)                         # 41.0 明说了不花钱（llm.paid_ok 开着时别家的接口要这个才进路线）
        self.timeout = float(c.get("timeout", 90) or 90)
        self.schema_ok = True                          # 接口说不认 json_schema 就记下来，以后只用 json_object
        self.last_ok = 0.0
        self.last_err = 0.0
        self.last_msg = ""
        http_client = None
        if c.get("use_proxy") and proxy:
            http_client = httpx.AsyncClient(proxy=proxy, timeout=c.get("timeout", 90))
        self.client = AsyncOpenAI(base_url=c["base_url"], api_key=api_key or "none",
                                  http_client=http_client, timeout=c.get("timeout", 90), max_retries=0)
        self.cool_until = 0.0

    def available(self) -> bool:
        return time.time() >= self.cool_until

    def cool(self, err: Exception):
        msg = str(err)
        secs = 60.0
        if "429" in msg or "rate" in msg.lower() or "1302" in msg or "1305" in msg:
            secs = 30.0
        if "quota" in msg.lower() or "insufficient" in msg.lower() or "余额" in msg or "额度" in msg:
            secs = 3600.0
        low = msg.lower()
        if ("401" in msg or "403" in msg or "authentication" in low or "unauthorized" in low
                or "invalid api key" in low or "invalid_api_key" in low):
            secs = 6 * 3600.0                 # 密钥不对：重试也没用，6 小时内别再撞
        self.cool_until = time.time() + secs
        log.warning("接口 %s 出错，冷却 %.0f 秒：%s", self.name, secs, msg[:200])


def _mark(p, err: Exception | None):
    """39.0 记这个接口最近一次成功 / 出错的时间（测试里的假 profile 也能记）。"""
    try:
        if err is None:
            p.last_ok = time.time()
        else:
            p.last_err, p.last_msg = time.time(), str(err)[:300]
    except Exception:  # noqa: BLE001
        pass


NO_LLM = "还没配置大模型接口：双击 scripts\\llm.bat，或者打开小屋（http://127.0.0.1:8768）的“大模型”页加一个，然后重启"


def tokens_of(usage) -> tuple[int, int, int]:
    """这次调用的 token：（输入里命中缓存的, 没命中的, 输出）。各家字段不一样：DeepSeek 直接给两个数，OpenAI 给总数和其中命中的。"""
    hit = int(getattr(usage, "prompt_cache_hit_tokens", 0) or 0)
    miss = int(getattr(usage, "prompt_cache_miss_tokens", 0) or 0)
    if not hit and not miss:
        pt = int(getattr(usage, "prompt_tokens", 0) or 0)
        det = getattr(usage, "prompt_tokens_details", None)
        hit = min(pt, int(getattr(det, "cached_tokens", 0) or 0)) if det is not None else 0
        miss = pt - hit
    return hit, miss, int(getattr(usage, "completion_tokens", 0) or 0)


class LLM:
    def __init__(self, cfg):
        c = cfg.llm
        self.temperature = float(c.get("temperature", 0.9))
        self.max_tokens = int(c.get("max_tokens", 800))
        keys = dict(cfg.get("keys") or {})
        self.profiles = {n: Profile(n, dict(p), cfg.proxy, keys)
                         for n, p in (c.get("profiles") or {}).items()}
        self.routes: dict[str, list[str]] = {k: list(v or []) for k, v in (c.get("routes") or {}).items()}
        for role, names in self.routes.items():
            for n in names:
                if n not in self.profiles:
                    raise ValueError(f"llm.routes.{role} 里的 {n} 不在 llm.profiles 里")
        # 没填 Key 的云端接口：从路线里拿掉，免得每次启动先撞一次 401；本机的接口（Ollama 等）不用 Key
        self.skipped: list[str] = []
        for role, names in list(self.routes.items()):
            keep = [n for n in names if self._has_key(n, dict((c.get("profiles") or {}).get(n) or {}), keys)]
            if role == "chat" and not keep:
                continue
            self.skipped += [n for n in names if n not in keep and n not in self.skipped]
            self.routes[role] = keep           # 空了就按 night/memory → helper → chat 往回找
        if self.skipped:
            log.info("这些接口没填 Key，先不用：%s", "、".join(self.skipped))
        # 41.0 只有 paid_ok 里的几家可以花钱；别家的接口没明说免费的，从路线里拿掉（聊天的路线拿空了她就不说话，日志里写明）
        self.paid_ok = [str(x).strip().lower() for x in (c.get("paid_ok") or []) if str(x).strip()]
        self.dropped_paid: list[str] = []
        if self.paid_ok:
            for role, names in list(self.routes.items()):
                keep = [n for n in names if self.profiles[n].caps.kind in self.paid_ok or self.profiles[n].free]
                self.dropped_paid += [n for n in names if n not in keep and n not in self.dropped_paid]
                self.routes[role] = keep
            if self.dropped_paid:
                log.warning("这些接口不是 %s 的、又没写明免费（free: true），按 llm.paid_ok 不用：%s",
                            " / ".join(self.paid_ok), "、".join(self.dropped_paid))
        # 41.0 思考档按用途配（只对 DeepSeek 官方接口起作用）
        self.thinking = {str(k): norm_effort(v) for k, v in dict(c.get("thinking") or {}).items()}
        self.retry_last = bool(c.get("retry_last", True))     # 最后一个接口遇到一时的毛病再试一次
        # 41.0 试验：哪些用途用“严格模式的工具调用”出 JSON（DeepSeek 的 Beta 功能，比 json_object 守结构）。默认一个都不用；
        # scripts/tier_compare.py --strict 比过再说。接口拒绝一次以后这个接口就不再试。
        self.strict_tools = {str(x).strip() for x in (c.get("strict_tools") or []) if str(x).strip()}
        # 39.0 候场：profile 写了 staged: true 的接口，llm.stage（小屋“大模型”页能切）是 live 才进路线；
        # shadow（默认）时只拿来陪跑对比（eval/shadow.py），off 时完全不用。没有候场接口时这一段什么都不改。
        self._base_routes = {k: list(v) for k, v in self.routes.items()}
        self.stage = str(c.get("stage") or "shadow").lower()
        self.stage = self.stage if self.stage in STAGES else "shadow"
        self.deadlines = {str(k): float(v) for k, v in dict(c.get("deadline") or {}).items() if v}
        self._apply_stage()
        log.info("大模型路线：%s", "；".join(f"{k}={'→'.join(v) or ('（同 helper）' if k in ('night', 'memory') else '（同 chat）' if k != 'vision' else '（不看图）')}" for k, v in self.routes.items()))
        if self.staged_names():
            log.info("候场的接口：%s（现在：%s）", "、".join(self.staged_names()), self.stage)
        if not self.ready:                     # 还没配接口：程序照样跑起来（小屋能打开、能加接口），只是她不说话
            log.warning(NO_LLM)
        # 聊天优先：后台的活（整理记忆、日记、独白……）一次只跑一个，而且他在聊天时先让一让
        self._bg_sem = asyncio.Semaphore(1)
        self._fg_active = 0
        self._fg_last = 0.0
        self.yield_seconds = float(c.get("background_yield_seconds", 25))
        self.retry_5xx = bool(c.get("retry_5xx", True))      # 35.2 P6 5xx 先等 2 秒重试一次
        self._db = None
        self.db = None                     # Brain 会把数据库挂上来，用来记每天的调用统计（挂上时读小屋里切的候场状态）
        self.tz = cfg.get("tz")
        self._stats: dict = {}
        from .budget import Budget
        self.budget = Budget(cfg)                 # 每天的花费上限（llm.budget）

    # ---------------- 39.0 候场接口：off / shadow / live ----------------
    @property
    def db(self):
        return getattr(self, "_db", None)

    @db.setter
    def db(self, v):
        self._db = v
        if v is None:
            return
        try:
            saved = v.get("llm_stage")
        except Exception:  # noqa: BLE001
            saved = None
        if saved and str(saved) in STAGES and str(saved) != getattr(self, "stage", ""):
            self.set_stage(str(saved), save=False)
        try:
            th = v.get("llm_thinking")
        except Exception:  # noqa: BLE001
            th = None
        if isinstance(th, dict):                 # 41.0 小屋里改过的思考档盖过配置文件
            self.thinking = {**getattr(self, "thinking", {}), **{str(k): norm_effort(x) for k, x in th.items()}}

    # ---------------- 41.0 思考档 ----------------
    def effort_for(self, role: str, use: str | None = None) -> str:
        """这个用途现在是哪一档。调用时给了 use（room / critic / …）就只看它——同一条路线上的几种用途各配各的，
        给读局面开了思考不会连带把自检也开了；没给 use 才看路线名。没配就是 off。"""
        th = getattr(self, "thinking", None) or {}
        return th.get(str(use)) or "off" if use else th.get(str(role or "")) or "off"

    def set_thinking(self, use: str, effort: str, save: bool = True) -> str:
        eff = norm_effort(effort)
        if str(effort or "").strip().lower() not in ("", "off", "none", "false") and eff == "off":
            raise ValueError(f"思考档只能是 {' / '.join(EFFORTS)}")
        self.thinking = {**(getattr(self, "thinking", None) or {}), str(use): eff}
        if save and self.db is not None:
            self.db.set("llm_thinking", dict(self.thinking))
        log.info("思考档：%s → %s", use, eff)
        return eff

    def extra_wait(self, role: str, use: str | None = None) -> float:
        """开了思考以后这个用途多等几秒（调用的地方本来有自己的时限：读局面 8 秒、挑句子 10 秒……）。"""
        return {"low": 6.0, "high": 20.0, "max": 60.0}.get(self.effort_for(role, use), 0.0)

    def staged_names(self) -> list[str]:
        """配置里标了 staged、而且填了 Key 的接口。"""
        return [n for n, p in self.profiles.items() if getattr(p, "staged", False) and n not in self.skipped]

    def _apply_stage(self):
        base = getattr(self, "_base_routes", None) or {k: list(v) for k, v in self.routes.items()}
        live = self.stage == "live"
        self.routes = {k: [n for n in v if live or not getattr(self.profiles.get(n), "staged", False)]
                       for k, v in base.items()}
        self.ready = bool(self.routes.get("chat"))

    def set_stage(self, stage: str, save: bool = True) -> str:
        stage = str(stage or "").lower()
        if stage not in STAGES:
            raise ValueError(f"候场状态只能是 {'/'.join(STAGES)}")
        self.stage = stage
        self._apply_stage()
        if save and self.db is not None:
            self.db.set("llm_stage", stage)
        log.info("候场接口（%s）切到 %s；现在 chat=%s", "、".join(self.staged_names()) or "无", stage,
                 "→".join(self.routes.get("chat") or []))
        return stage

    def shadow_chain(self, role: str) -> list[Profile]:
        """陪跑用的接口：这个用途（或它兜底的用途）配置的路线里标了 staged 的、没在冷却的。stage 不是 shadow 就是空。"""
        if self.stage != "shadow":
            return []
        base = getattr(self, "_base_routes", {})
        names = base.get(role) or (base.get("helper") if role in ("night", "memory") else None) \
            or (base.get("gate") if role == "judge" else None) or base.get("chat") or []
        return [self.profiles[n] for n in names if getattr(self.profiles[n], "staged", False)
                and self.profiles[n].available()]

    def health(self) -> list[dict]:
        """39.0 小屋“外部接口”：每个接口最近一次成功 / 出错、在不在冷却、今天调了几次花了多少。"""
        now = time.time()
        st = (self.stats().get("profiles") or {}) if hasattr(self, "_stats") else {}
        roles = {}
        for k, v in (getattr(self, "_base_routes", None) or self.routes).items():
            for n in v:
                roles.setdefault(n, []).append(k)
        out = []
        for n, p in self.profiles.items():
            d = st.get(n) or {}
            out.append({"name": n, "model": p.model, "kind": caps_of(p).kind, "staged": bool(getattr(p, "staged", False)),
                        "nokey": n in self.skipped, "roles": roles.get(n, []), "free": bool(getattr(p, "free", False)),
                        "paid_off": n in getattr(self, "dropped_paid", []),
                        "live": any(n in v for v in self.routes.values()),
                        "cooling": max(0, round(p.cool_until - now)), "last_ok": getattr(p, "last_ok", 0.0) or None,
                        "last_err": getattr(p, "last_err", 0.0) or None, "msg": getattr(p, "last_msg", "")[:160],
                        "ok": int(d.get("ok", 0)), "fail": int(d.get("fail", 0)),
                        "ms": round(float(d.get("ms", 0)) / max(1, int(d.get("ok", 0)))) if d.get("ok") else None,
                        "usd": round(float(d.get("usd", 0) or 0), 4)})
        return out

    @staticmethod
    def _has_key(name: str, c: dict, keys: dict) -> bool:
        key = c.get("api_key") or (keys or {}).get(c.get("key") or "", "")
        if key and str(key).strip() not in ("none", "${}", ""):
            return True
        url = str(c.get("base_url") or "")
        return any(h in url for h in ("127.0.0.1", "localhost", "0.0.0.0", "::1", "192.168.", "10.0."))

    FOREGROUND = ("chat", "vision", "gate", "judge")  # gate：13.0 拿不准时问一个字（要快，不排队）；judge：38.5 读局面 / 挑句子 / 自检
    pronoun_note = ""                      # 角色 / 用户不是默认性别时，Brain 会设成一句代词说明

    def _with_note(self, messages: list[dict]) -> list[dict]:
        """把代词说明加在第一条文字消息前面（提示词里默认“她”=角色、“他”=你）。"""
        if not self.pronoun_note or not messages:
            return messages
        out = list(messages)
        for i, m in enumerate(out):
            if isinstance(m.get("content"), str) and m.get("role") in ("system", "user"):
                if self.pronoun_note not in m["content"]:
                    out[i] = {**m, "content": self.pronoun_note + "\n" + m["content"]}
                break
        return out

    # ---------------- 用量统计 ----------------
    def _today(self) -> str:
        from datetime import datetime
        return datetime.now(self.tz).strftime("%Y-%m-%d")          # 按配置时区（手机的 proot 里系统时间常是 UTC）

    def _record(self, role: str, profile: str | None, ok: bool, limited: bool = False, ms: float = 0.0,
                fallback: bool = False, usage=None, price=None, peak: bool = True, shadow: bool = False,
                use: str | None = None, fp: str | None = None, effort: str | None = None, model: str | None = None):
        day = self._today()
        st = self._stats.get(day)
        if st is None:
            st = (self.db.get(f"llm_stats_{day}") if self.db is not None else None) or {}
            self._stats = {day: st}
        if "ver" not in st:
            try:
                from aigroup import __version__ as _v
                st["ver"] = str(_v)                  # 41.0 这一天跑的是哪一版（换版报警只和同一版的日子比）
            except Exception:  # noqa: BLE001
                pass
        if shadow:                                   # 39.0 陪跑：不算进她的调用次数（小屋的数字不变），钱照样算进总账
            st["shadow_calls"] = st.get("shadow_calls", 0) + 1
            st["shadow_ok"] = st.get("shadow_ok", 0) + (1 if ok else 0)
        else:
            st["calls"] = st.get("calls", 0) + 1
            st["ok"] = st.get("ok", 0) + (1 if ok else 0)
            st["limited"] = st.get("limited", 0) + (1 if limited else 0)
            st["fallback"] = st.get("fallback", 0) + (1 if fallback else 0)
            kind = "fg" if role in self.FOREGROUND else "bg"
            st[kind] = st.get(kind, 0) + 1
        cost = 0.0
        if usage is not None:                                    # 缓存命中、输出 token、估算花费（美元）
            hit, miss, out = tokens_of(usage)
            st["tok_hit"] = st.get("tok_hit", 0) + hit
            st["tok_miss"] = st.get("tok_miss", 0) + miss
            st["tok_out"] = st.get("tok_out", 0) + out
            if price:
                peak = peak_factor(self.tz) if peak else 1.0
                cost = peak * (hit * price[0] + miss * price[1] + out * price[2]) / 1e6
                st["usd"] = round(st.get("usd", 0.0) + cost, 6)
                if shadow:
                    st["shadow_usd"] = round(st.get("shadow_usd", 0.0) + cost, 6)
        if profile:
            pp = st.setdefault("profiles", {}).setdefault(profile, {"ok": 0, "fail": 0, "ms": 0.0})
            pp["ok" if ok else "fail"] += 1
            if ok:
                pp["ms"] += ms
            if usage is not None:                    # 39.0 每个接口自己的花费和 token：换模型时对着看
                pp["usd"] = round(pp.get("usd", 0.0) + cost, 6)
                pp["tok_in"] = pp.get("tok_in", 0) + hit + miss
                pp["tok_out"] = pp.get("tok_out", 0) + out
            if fp and fp not in pp.setdefault("fp", []):
                pp["fp"] = (pp["fp"] + [str(fp)[:60]])[-6:]      # 41.0 这个接口今天返回过的版本指纹（换版报警用）
            if model and model not in pp.setdefault("models", []):
                pp["models"] = (pp["models"] + [str(model)[:60]])[-6:]   # 接口实际回的型号（滚动别名换版时会变）
        if not shadow:
            # 41.0 按用途记：次数、耗时、输入输出、思考用掉的 token。换版报警（eval/ops.py）和小屋“大模型”页看这个
            uu = st.setdefault("uses", {}).setdefault(str(use or role), {"n": 0, "fail": 0, "ms": 0.0, "in": 0, "out": 0,
                                                                        "think": 0, "usd": 0.0})
            if ok:
                uu["n"] += 1
                uu["ms"] = round(uu["ms"] + ms, 1)
                if usage is not None:
                    det = getattr(usage, "completion_tokens_details", None)
                    uu["in"] += hit + miss
                    uu["hit"] = uu.get("hit", 0) + hit       # 42.0 这个用途的输入里命中缓存的（看哪个用途在破坏前缀）
                    uu["out"] += out
                    uu["think"] += int(getattr(det, "reasoning_tokens", 0) or 0) if det is not None else 0
                    uu["usd"] = round(uu["usd"] + cost, 6)
            else:
                uu["fail"] += 1
            if effort and effort != "off":
                uu["effort"] = effort
        if self.db is not None:
            try:
                self.db.set(f"llm_stats_{day}", st)
            except Exception:  # noqa: BLE001
                pass

    def add_cost(self, usd: float, what: str = "image"):
        """不是聊天的花费（画图按张算）也记进今天的账。"""
        day = self._today()
        st = self._stats.get(day)
        if st is None:
            st = (self.db.get(f"llm_stats_{day}") if self.db is not None else None) or {}
            self._stats = {day: st}
        st["usd"] = round(st.get("usd", 0.0) + float(usd), 6)
        st[what] = st.get(what, 0) + 1
        if self.db is not None:
            try:
                self.db.set(f"llm_stats_{day}", st)
            except Exception:  # noqa: BLE001
                pass

    def stats(self, day: str | None = None) -> dict:
        day = day or self._today()
        if day in self._stats:
            return self._stats[day]
        return (self.db.get(f"llm_stats_{day}") if self.db is not None else None) or {}

    async def _wait_turn(self, role: str):
        """后台调用：等前台（聊天）空闲一会儿再开始，最多等 2 分钟。"""
        t_end = time.time() + 120
        while time.time() < t_end and (self._fg_active or time.time() - self._fg_last < self.yield_seconds):
            await asyncio.sleep(2)

    @property
    def vision(self) -> bool:
        return bool(self.routes.get("vision"))

    def _chain(self, role: str) -> list[Profile]:
        if not self.routes.get("chat"):
            raise RuntimeError(NO_LLM)
        # night（日记/日程/周信）、memory（整理记忆）没单独配置时，用 helper 的设置
        names = self.routes.get(role) or (self.routes.get("helper") if role in ("night", "memory") else None) \
            or (self.routes.get("gate") if role == "judge" else None) or self.routes.get("chat") or []
        chain = [self.profiles[n] for n in names]
        ok = [p for p in chain if p.available()]
        return ok or chain           # 全在冷却就硬着头皮按顺序再试

    def _kwargs(self, p: Profile, temperature, max_tokens, json_mode: bool = False, schema: dict | None = None,
                cache_key: str | None = None, effort: str | None = None, strict_tools: bool = False):
        """39.0 拼请求挪到 request.build_kwargs（纯函数）：DeepSeek 不变；OpenAI 多了 json_schema、prompt_cache_key。
        41.0 effort：这一次的思考档（只对 DeepSeek 起作用；None = 照接口自己的设置）。"""
        return build_kwargs(caps_of(p), model=p.model, extra_body=p.extra_body, prof_temperature=p.temperature,
                            prof_max_tokens=p.max_tokens, temperature=temperature, max_tokens=max_tokens,
                            json_mode=json_mode, schema=schema if getattr(p, "schema_ok", True) else None,
                            cache_key=cache_key, effort=effort, strict_tools=strict_tools)

    def _strict(self, p: Profile, role: str, use: str | None, schema: dict | None) -> bool:
        """41.0 试验：这次要不要用“严格模式的工具调用”出 JSON（llm.strict_tools 里列了这个用途、是 DeepSeek 官方接口、给了结构、
        这个接口之前没拒绝过）。默认谁都不列。"""
        return bool(schema and (use or role) in (getattr(self, "strict_tools", None) or ()) and caps_of(p).is_deepseek
                    and getattr(p, "strict_ok", True))

    async def chat(self, messages: list[dict], helper: bool = False, role: str | None = None,
                   temperature: float | None = None, max_tokens: int | None = None, background: bool = False,
                   json_mode: bool = False, schema: dict | None = None, cache_key: str | None = None,
                   deadline: float | None = None, use: str | None = None, effort: str | None = None, asked: bool = False) -> str:
        """asked（43.0）：有人正等着这个结果（追问视频里的画面、@ 她看的视频、让她认真查）——不排后台的队，也不等群里静下来。
        后台的活原来都要等前台空 25 秒才开始（最多等 2 分钟）；这几样夹在她说话中间，等于每次都先白等 25 秒，回看视频从来没赶上过。
        schema（39.0）：llm/schemas.py 里的结构；支持 json_schema 的接口（OpenAI）按结构写，其他接口照旧 json_object。
        cache_key：OpenAI 的 prompt_cache_key（不给就用 xm-用途）。deadline：整条兜底链的软时限（秒），
        只截前面的接口（慢了就换下一个），最后一个照它自己的超时；不给就看 llm.deadline.<用途>，都没有就不限。
        use（41.0）：这次调用是干什么的（room / critic / …），思考档和记账按它分；不给就是路线名。
        effort（41.0）：这一次指定思考档（对比脚本用）；不给就看 llm.thinking。"""
        role = role or ("helper" if helper else "chat")
        self.budget.check(float(self.stats().get("usd", 0) or 0), self._today(), role in self.FOREGROUND and not background)
        deadline = deadline if deadline is not None else (getattr(self, "deadlines", None) or {}).get(role)
        eff = norm_effort(effort) if effort is not None else self.effort_for(role, use)
        eff = eff if (eff != "off" or effort is not None) else None      # 没配、也没指定：请求和 40.x 一样
        args = (messages, role, temperature, max_tokens, json_mode, schema, cache_key or f"xm-{role}", deadline, use, eff)
        if asked or (role in self.FOREGROUND and not background):
            self._fg_active += 1
            try:
                return await self._chat(*args)
            finally:
                self._fg_active -= 1
                self._fg_last = time.time()
        async with self._bg_sem:
            await self._wait_turn(role)
            return await self._chat(*args)

    async def _chat(self, messages: list[dict], role: str, temperature: float | None,
                    max_tokens: int | None, json_mode: bool = False, schema: dict | None = None,
                    cache_key: str | None = None, deadline: float | None = None, use: str | None = None,
                    effort: str | None = None) -> str:
        temperature = self.temperature if temperature is None else temperature
        max_tokens = max_tokens or self.max_tokens
        messages = self._with_note(messages)
        last: Exception | None = None
        # 后台的活（整理记忆、日记）不赶时间：首选模型限流时等几秒再试一次，尽量用好模型
        patient = role in ("memory", "night")
        chain = self._chain(role)
        t_start = time.time()
        for i, p in enumerate(chain):
            timeout = None
            if deadline and i < len(chain) - 1:          # 39.0 软时限：前面的接口最多用到剩下的时间，最后一个不截
                left = deadline - (time.time() - t_start)
                if left < 1.5:
                    log.info("%s 跳过：这次的时限（%.0f 秒）快用完了，直接用后面的", p.name, deadline)
                    continue
                timeout = min(float(getattr(p, "timeout", 90) or 90), left)
            for attempt in range(3 if (patient or json_mode or self.retry_5xx) else 1):
                if attempt == 2 and not (schema and not getattr(p, "schema_ok", True)):
                    break                                # 第三次只留给“接口不认 json_schema，退回 json_object 再试”
                kw: dict = {}
                try:
                    t0 = time.time()
                    strict = self._strict(p, role, use, schema)
                    kw = self._kwargs(p, temperature, max_tokens, json_mode, schema=schema, cache_key=cache_key,
                                      effort=effort, strict_tools=strict)
                    if timeout:
                        kw["timeout"] = timeout
                    cli = p.client.with_options(base_url=DEEPSEEK_BETA) if strict else p.client
                    resp = await cli.chat.completions.create(messages=messages, **kw)
                    tcs = getattr(resp.choices[0].message, "tool_calls", None) if strict else None
                    text = (str(tcs[0].function.arguments or "") if tcs else strip_think(resp.choices[0].message.content or ""))
                    if not text:
                        # DeepSeek 的 JSON 模式偶尔返回空：再试一次。41.0 开了思考也会（偶尔一路想到 max_tokens，没来得及说）
                        if attempt == 0 and (json_mode or effort not in (None, "off")):
                            continue
                        raise RuntimeError("返回了空内容")
                    log.debug("%s 用时 %.1fs", p.name, time.time() - t0)
                    chain0 = self.routes.get(role) or []
                    fb = bool(chain0 and p.name != chain0[0])
                    if fb:
                        log.info("这次由备用接口 %s 回答（%s）", p.name, role)
                    _mark(p, None)
                    self.__dict__.setdefault("last_used", {})[role] = p.name
                    self._record(role, p.name, True, ms=(time.time() - t0) * 1000, fallback=fb,
                                 usage=getattr(resp, "usage", None), price=p.price, peak=caps_of(p).peak,
                                 use=use, fp=getattr(resp, "system_fingerprint", None), effort=effort,
                                 model=getattr(resp, "model", None))
                    return text
                except Exception as e:  # noqa: BLE001
                    last = e
                    busy = any(x in str(e) for x in ("429", "1305", "1302", "rate"))
                    self._record(role, p.name, False, limited=busy, use=use)
                    _mark(p, e)
                    if kw.get("tools") and strict_rejected(e):
                        p.strict_ok = False                    # 41.0 这个接口不认严格模式的工具调用：以后照老办法，马上再试
                        log.warning("接口 %s 不认严格模式的工具调用，退回 json_object：%s", p.name, str(e)[:160])
                        continue
                    if (kw.get("response_format") or {}).get("type") == "json_schema" and schema_rejected(e):
                        p.schema_ok = False                    # 39.0 这个接口不认 json_schema：以后只用 json_object，马上再试
                        log.warning("接口 %s 不认 json_schema，改用 json_object：%s", p.name, str(e)[:160])
                        continue
                    if patient and attempt == 0 and busy:
                        await asyncio.sleep(6)
                        continue
                    if attempt == 0 and re.search(r"\b50[234]\b|overload|Service Unavailable", str(e)) and self.retry_5xx:
                        await asyncio.sleep(2)                 # 35.2 P6 服务器那边一时忙（11-03 17:43 503 ×14）：等 2 秒再试一次再换备用
                        continue
                    if (attempt == 0 and i == len(chain) - 1 and getattr(self, "retry_last", True) and transient(e)
                            and time.time() - t0 < 20):
                        # 41.0 后面没有备用了：一时的毛病（断线、很快就报的超时、限流）自己再试一次，还不行才算失败。
                        # 等了 20 秒以上才失败的不重试——再等一轮，话也过时了
                        log.info("%s 一时出错（%s），没有备用接口，%s 秒后再试一次", p.name, str(e)[:80], 3 if busy else 1.5)
                        await asyncio.sleep(3 if busy else 1.5)
                        continue
                    bad_img = role == "vision" and "400" in str(e) and "image" in str(e).lower()
                    timed_out = timeout is not None and "timed out" in str(e).lower()
                    if not (role in ("gate", "judge") and "空内容" in str(e)) and not bad_img and not timed_out:
                        p.cool(e)       # 问一个字没问出来、这张图本身不行、被软时限截掉，都不算接口坏了（别让聊天的模型冷却）
                    break
        raise RuntimeError(f"所有 {role} 接口都失败了：{last}")

    async def first_token(self, messages: list[dict], role: str = "judge", use: str | None = None, max_tokens: int = 2) -> dict:
        """42.0 只要回答的第一个字，连同它的概率（logprobs / top_logprobs）。做“有 / 没有”这种一个字的判断时，
        拿“有”的概率当把握，比让模型自己报一个分数稳，也能挑门槛（OpenAI Cookbook 用 logprobs 做分类的做法）。
        返回 {"text": 回答, "probs": {字: 概率（前 20 个候选）}, "ms": 用时}。只问这条路线的第一个接口、不兜底不重试；
        接口不支持 logprobs（或者开着思考）会报错，调用的地方自己兜。DeepSeek：不开思考时支持，top_logprobs 最多 20。"""
        import math
        self.budget.check(float(self.stats().get("usd", 0) or 0), self._today(), False)
        p = self._chain(role)[0]
        kw = self._kwargs(p, 0.0, max_tokens, cache_key=f"xm-{role}", effort="off")
        kw.update(logprobs=True, top_logprobs=20)
        t0 = time.time()
        try:
            resp = await p.client.chat.completions.create(messages=self._with_note(messages), **kw)
        except Exception:
            self._record(role, p.name, False, use=use)
            raise
        self._record(role, p.name, True, ms=(time.time() - t0) * 1000, usage=getattr(resp, "usage", None), price=p.price,
                     peak=caps_of(p).peak, use=use)
        ch = resp.choices[0]
        lp = getattr(ch, "logprobs", None)
        first = (getattr(lp, "content", None) or [None])[0] if lp is not None else None
        probs: dict[str, float] = {}
        for t in (getattr(first, "top_logprobs", None) or []):
            tok = str(getattr(t, "token", "") or "").strip()
            if tok:
                probs[tok] = probs.get(tok, 0.0) + math.exp(float(getattr(t, "logprob", -99.0)))
        return {"text": strip_think(ch.message.content or ""), "probs": probs, "ms": round((time.time() - t0) * 1000)}

    async def call_profile(self, p: Profile, messages: list[dict], role: str = "chat", temperature: float | None = None,
                           max_tokens: int | None = None, json_mode: bool = False, schema: dict | None = None,
                           cache_key: str | None = None) -> dict:
        """39.0 陪跑用：只问这一个接口一次，不兜底、不重试、不让它冷却；返回 {text, ms, usd, error}。不进她的调用次数。"""
        self.budget.check(float(self.stats().get("usd", 0) or 0), self._today(), False)
        t0 = time.time()
        before = float(self.stats().get("usd", 0) or 0)
        try:
            resp = await p.client.chat.completions.create(
                messages=self._with_note(messages),
                **self._kwargs(p, self.temperature if temperature is None else temperature, max_tokens or self.max_tokens,
                               json_mode, schema=schema, cache_key=cache_key or f"xm-{role}"))
            text = strip_think(resp.choices[0].message.content or "")
            _mark(p, None)
            self._record(role, p.name, True, ms=(time.time() - t0) * 1000, usage=getattr(resp, "usage", None),
                         price=p.price, peak=caps_of(p).peak, shadow=True)
            return {"text": text, "ms": round((time.time() - t0) * 1000),
                    "usd": round(float(self.stats().get("usd", 0) or 0) - before, 6), "error": ""}
        except Exception as e:  # noqa: BLE001
            _mark(p, e)
            if schema and getattr(p, "schema_ok", True) and schema_rejected(e):
                p.schema_ok = False
            self._record(role, p.name, False, shadow=True)
            return {"text": "", "ms": round((time.time() - t0) * 1000), "usd": 0.0, "error": str(e)[:300]}

    # ---------------- 19.0 工具调用（查资料、设提醒） ----------------
    def tool_profiles(self, role: str = "helper") -> list[Profile]:
        """这个用途里能做工具调用的接口：DeepSeek 官方接口，或 profile 里写了 tools: true 的。"""
        try:
            chain = self._chain(role)
        except RuntimeError:
            return []
        return [p for p in chain if p.tools]

    async def chat_tools(self, messages: list[dict], tools: list[dict] | None, role: str = "helper",
                         thinking: bool = False, tool_choice: str | None = None, max_tokens: int = 4000,
                         effort: str | None = None, use: str | None = None) -> dict:
        """带工具问一次。返回整条 assistant 消息（dict：content / reasoning_content / tool_calls），
        外加 _finish（stop / tool_calls / length）。思考模式下这条消息要原样追加回 messages（DeepSeek 要求回传 reasoning_content）。
        同一次对话里思考模式要一直开或一直关，不能中途切换。"""
        self.budget.check(float(self.stats().get("usd", 0) or 0), self._today(), False)
        ps = self.tool_profiles(role)
        if not ps:
            raise RuntimeError("没有能做工具调用的模型")
        last: Exception | None = None
        for p in ps:
            extra = {k: v for k, v in p.extra_body.items() if k != "thinking"}
            if p.is_deepseek:
                extra["thinking"] = {"type": "enabled" if thinking else "disabled"}
                if thinking and effort:
                    extra["reasoning_effort"] = effort
            if getattr(p, "is_openai", False):
                msgs = [{k: v for k, v in m.items() if k != "reasoning_content"} for m in messages]
                kw = dict(model=p.model, messages=msgs, max_completion_tokens=max(max_tokens, 1024))
                eff = (effort or "medium") if thinking else getattr(p, "reasoning_effort", None)
                if eff:
                    kw["reasoning_effort"] = eff
            else:
                kw = dict(model=p.model, messages=messages, max_tokens=max_tokens)
            if tools:
                kw["tools"] = tools
                if tool_choice:
                    kw["tool_choice"] = tool_choice
            if not thinking and not getattr(p, "is_openai", False):
                kw["temperature"] = 0.3
            if extra:
                kw["extra_body"] = extra
            try:
                t0 = time.time()
                resp = await p.client.chat.completions.create(**kw)
                ch = resp.choices[0]
                m = ch.message
                d = {"role": "assistant", "content": m.content or ""}
                rc = getattr(m, "reasoning_content", None) or (getattr(m, "model_extra", None) or {}).get("reasoning_content")
                if rc:
                    d["reasoning_content"] = rc
                if m.tool_calls:
                    d["tool_calls"] = [{"id": tc.id, "type": "function",
                                        "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
                                       for tc in m.tool_calls]
                d["_finish"] = ch.finish_reason or ""
                _mark(p, None)
                self._record(role, p.name, True, ms=(time.time() - t0) * 1000,
                             usage=getattr(resp, "usage", None), price=p.price, peak=getattr(p, "is_deepseek", True),
                             use=use or "tools", fp=getattr(resp, "system_fingerprint", None),
                             effort=(effort or "high") if thinking else None, model=getattr(resp, "model", None))
                return d
            except Exception as e:  # noqa: BLE001
                last = e
                _mark(p, e)
                self._record(role, p.name, False, limited=any(x in str(e) for x in ("429", "rate")), use=use or "tools")
                if "400" not in str(e):                   # 400 多半是我们自己的请求不对，别让接口冷却
                    p.cool(e)
        raise RuntimeError(f"工具调用失败：{last}")

    async def json(self, messages: list[dict], default=None, role: str = "helper", use: str | None = None, asked: bool = False):
        """让模型输出 JSON，并尽量容错地解析。"""
        try:
            text = await self.chat(messages, role=role, temperature=0.3, max_tokens=1800, background=True,
                                   json_mode="json" in str(messages[-1].get("content", "")).lower(), use=use, asked=asked)
        except Exception as e:  # noqa: BLE001
            log.warning("json 调用失败: %s", e)
            return default
        return parse_json(text, default)

    async def describe_image(self, image_b64: str, hint: str = "", prompt: str = "") -> str:
        """用看图模型把图片变成文字描述，再交给聊天模型。prompt：换一种问法（群聊里的图用 GROUP_IMAGE_PROMPT）。"""
        image_b64, mime = image_payload(image_b64)
        msgs = [{"role": "user", "content": [
            {"type": "text", "text": (prompt or "用中文简洁描述这张图片的内容（人物、场景、文字、氛围），80 字以内。")
                                     + (f"发图的人附言：{hint}" if hint else "")},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
        ]}]
        return await self.chat(msgs, role="vision", temperature=0.3, max_tokens=700)   # 38.2 群图要写 JSON，300 会截断

    async def describe_images(self, images_b64: list[str], prompt: str) -> str:
        """41.0 几张图一起看（竖长的截图切成的几段，按顺序）。"""
        content: list[dict] = [{"type": "text", "text": prompt}]
        for b in images_b64[:8]:
            b64, mime = image_payload(b)
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        return await self.chat([{"role": "user", "content": content}], role="vision", temperature=0.3, max_tokens=900)


# 13.0 群里的图：一张只看一次，结果存成文字；要分清是截图 / 表情包 / 照片，图里的字摘出来，
# 是不是在说群里的某个人要给把握（把握低时她只问不接，免得认错人）
GROUP_IMAGE_PROMPT = ("这是群聊里{who}发的一张图。用中文写一段，150 字以内，按这个顺序：\n"
                      "1) 是什么：截图 / 表情包 / 照片 / 梗图 / 文件，再说它是个什么东西、一般拿来干嘛（比如“店里贴的羽毛球价目表”）；看不出用途就写“看不出是干嘛的”；\n"
                      "2) 图里的字：照原样摘最关键的 3~6 处放在「」里（繁体就写繁体，看不清的不写）；\n"
                      "3) 数字：只抄看得清的，并写明是什么（“羽毛球每筒 120~780 港币”）；图里没有日期就别写日期；\n"
                      "4) 如果明显是在拍 / 在说群里的某个人（群里有：{names}），写“像在说某某（把握高）”或“（把握低）”，看不出来就不写。\n"
                      "不要推测发图的人想干嘛，不要编图里没有的东西。")


def image_payload(image_b64: str) -> tuple[str, str]:
    """17.1 看图前先把图换成接口都认的格式：PNG / JPEG / WebP 原样（mime 照实写），GIF、BMP 这些转成第一帧 PNG；
    Pillow 也打不开的（比如微信自己的 wxgf 动图、加密的 .dat）直接报错，不发给接口——发了只会 400，还会让聊天模型冷却。"""
    raw = base64.b64decode(image_b64 or "")
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return image_b64, "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return image_b64, "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return image_b64, "image/webp"
    try:
        import io

        from PIL import Image
        im = Image.open(io.BytesIO(raw))
        im.seek(0)
        im = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
        b = io.BytesIO()
        im.save(b, "PNG")
        return base64.b64encode(b.getvalue()).decode(), "image/png"
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"这张图的格式看不了（开头是 {raw[:4]!r}）") from e


def peak_factor(tz=None) -> float:
    """DeepSeek 高峰时段（北京时间工作日 09:00-12:00、14:00-18:00）价格翻倍；周末全天闲时（法定节假日这里不算）。"""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc) + timedelta(hours=8)
    if now.weekday() >= 5:
        return 1.0
    h = now.hour
    return 2.0 if (9 <= h < 12 or 14 <= h < 18) else 1.0


def transient(err: Exception) -> bool:
    """41.0 一时的毛病：超时、断线、限流、对面一时忙。密钥不对、余额不够、请求本身不对（4xx）不算。"""
    s = str(err).lower()
    if any(x in s for x in ("401", "403", "invalid api key", "invalid_api_key", "insufficient", "quota", "余额", "额度")):
        return False
    if re.search(r"\b400\b|\b404\b|\b422\b", s):
        return False
    return bool(re.search(r"timed out|timeout|connection|connect|reset|eof|protocol|temporar|\b429\b|rate|\b50[0234]\b|overload",
                          s))


def strip_think(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    if "</think>" in text:                  # 有的接口只返回结尾标签
        text = text.split("</think>", 1)[1]
    return text.strip()


def parse_json(text: str, default=None):
    text = strip_think(text)
    m = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if m:
        text = m.group(1)
    pairs = [("[", "]"), ("{", "}")]
    pairs.sort(key=lambda p: (text.find(p[0]) if text.find(p[0]) != -1 else 10**9))
    for opener, closer in pairs:
        i, j = text.find(opener), text.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except json.JSONDecodeError:
                continue
    return default

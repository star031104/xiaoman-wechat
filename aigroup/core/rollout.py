"""42.0 排期：碰“她在群里怎么说话”的改动，写好了先不生效，到日子才开；一次只开一个，好知道是谁起的作用。

为什么不用群开关（settings.KNOBS）：开关只减不增（test_knob_budget），而且开关是“长期可调的旋钮”，排期是“一次性的上线计划”，
开稳了就把名字从这里拿掉、代码里的分支删掉。写在 config.yaml 里：

    rollout:
      recall_wide: "2027-01-05"     # 到这天零点起生效（北京时间）
      side_persona: true            # 现在就开
      prompt_slim: false            # 不开（不写也是不开）

没写的一律不开。小屋的“大模型”页会列出每一项现在开没开、哪天开（/api/llm/health 的 rollout）。
每一项是什么、凭什么排在这天，见 docs/排期.md。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

CN = timezone(timedelta(hours=8))
KNOWN = {
    "recall_wide": "回忆放开：刚才这句和哪句老话对得很准，就把那一阵的原话翻出来给她看（最早的聊天也翻得到）",
    "prompt_slim": "提示词瘦身：对比里去掉也不变差的几段不再带",
    "side_persona": "旁路补人设：先回的那一句、反问、交结果这些话也带上她的口气",
    "joke_topic": "玩笑也得接住眼前这句：裁判不再放过“不接他说的事、只拿他这个人打趣”的话",
    "unbothered": "没人接不当回事：她主动说的没人接，不因此少说、不委屈、不吃醋、不改成只发表情包；晚上重新学什么时候开口，也不再拿它当错",
    "slim_persona": "精简人设：人设、怎么回、群里的人都换成短的那版，系统提示短三成多",
}


def _when(v) -> datetime | None:
    try:
        return datetime.strptime(str(v).strip()[:10], "%Y-%m-%d").replace(tzinfo=CN)
    except (TypeError, ValueError):
        return None


def on(cfg, name: str, now: datetime | None = None) -> bool:
    """这一项现在生效没有。cfg：整份配置（dict）；没配、写的不是日期也不是 true 的都算没开。"""
    v = ((cfg or {}).get("rollout") or {}).get(name) if isinstance(cfg, dict) or hasattr(cfg, "get") else None
    if v is True:
        return True
    if not v or isinstance(v, bool):
        return False
    d = _when(v)
    return bool(d and (now or datetime.now(CN)).astimezone(CN) >= d)


def status(cfg, now: datetime | None = None) -> list[dict]:
    """每一项：名字、是什么、现在开没开、哪天开（没排的 when 是空）。给小屋和周报看。"""
    plan = ((cfg or {}).get("rollout") or {}) if hasattr(cfg, "get") else {}
    out = []
    for name, what in KNOWN.items():
        v = plan.get(name)
        out.append({"name": name, "what": what, "on": on(cfg, name, now),
                    "when": "" if v in (None, False, True) else str(v)[:10], "set": v is not None})
    for name in plan:
        if name not in KNOWN:
            out.append({"name": name, "what": "（代码里没有这一项，写错名字了？）", "on": False, "when": str(plan[name])[:10], "set": True})
    return out

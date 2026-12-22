"""41.0 这一刻要哪种回应：先分清，再定这一轮最多发几条。

以前只分“回答”和“闲聊”两种，没被叫到的接话和被叫去查资料共用一个条数上限（max_bubbles）。
12-13～12-19 那一周复核里最多的毛病是连发（15 句低分里 7 句）：有人随口说一句，她接两三条。
现在按这一刻分开，各有上限（只管条数；长度照旧由 choose.turn_length_penalty 按“回答 / 闲聊”算）：

    种类        这一刻                                        最多几条
    deep        在交认真查的结果                               deep_bubbles（默认 4）
    asked       被叫去查、刚查完（@ 她 / 回复她）              answer_bubbles（默认 3）
    called      被叫到，没查资料（问一句、逗她、接她的话）     2
    open        没叫她：有人在问大家，或者接着她的话问了她     2
    own         她自己要说的（提醒、约好的事、刷到的）         2
    comfort     没叫她：有人在吐槽、在难过                     1
    chat        没叫她：她接一句（补一句、接梗）               1
    pestered    同一个人一会儿叫了她好几次                     1

除了 deep / asked，都不超过小屋里的“一次最多几条”（max_bubbles）。
moment_caps 关掉 = 40.x 的算法（kind 是空的）。
"""
from __future__ import annotations

from dataclasses import dataclass

KINDS = {
    "deep": "交调研结果", "asked": "被叫去查", "called": "被叫到", "open": "有人在问",
    "own": "她自己要说的", "comfort": "有人在吐槽 / 难过", "chat": "接一句", "pestered": "被连着叫",
}
LOW_MOODS = ("难过", "烦")
# 写稿时多给的一句（只有“没人叫她、接一句”这种给：别的几种，局面判断和查资料那段已经写了怎么回）
CHAT_NOTE = "（没人叫你：这次想接就只发一条、一句话；没有新东西可加就 skip）"


@dataclass(frozen=True)
class Moment:
    kind: str          # KINDS 里的一种；空 = 没分（moment_caps 关着）
    bubbles: int       # 这一轮最多发几条
    note: str = ""     # 拼提示词时跟在“这次为什么说”后面的一句

    @property
    def label(self) -> str:
        return KINDS.get(self.kind, "")


def read(*, mentioned: bool, may_ignore: bool = False, fresh: bool = False, deep: bool = False, own: bool = False,
         asked: bool = False, room: dict | None = None, max_bubbles: int = 2, answer_bubbles: int = 3,
         deep_bubbles: int = 4, brief_asked: bool = True, on: bool = True) -> Moment:
    """mentioned：被 @ / 叫名字 / 回复；fresh：这一轮刚查过资料；deep：在交认真查的结果；own：不是在接群友的话
    （提醒、约好的事、冒泡、刷到的）；asked：这一批里有人在问她 / 问大家；room：局面判断的结果。"""
    mb = max(1, int(max_bubbles or 1))
    ab = max(mb, int(answer_bubbles or mb))
    db = max(mb, int(deep_bubbles or mb))
    if not on:                                   # 40.x：只有“被叫去查、刚查完”和“交调研结果”能多发
        n = 1 if may_ignore else mb
        if mentioned and not may_ignore and fresh and brief_asked:
            n = max(n, ab)
        if deep:
            n = max(n, db)
        return Moment("", n)
    if deep:
        return Moment("deep", db)
    if may_ignore:
        return Moment("pestered", 1)
    if mentioned:
        if fresh and brief_asked:
            return Moment("asked", ab)
        return Moment("called", min(mb, 2))
    if own:
        return Moment("own", min(mb, 2))
    room = room or {}
    if asked or room.get("ask_all") or room.get("open_ask"):
        return Moment("open", min(mb, 2))
    if room.get("venting") or any(m in str(room.get("mood") or "") for m in LOW_MOODS):
        return Moment("comfort", 1)
    return Moment("chat", 1, CHAT_NOTE)

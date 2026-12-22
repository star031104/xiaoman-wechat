"""39.0 一批消息（_after_wait）和一次说话（speak）从头到尾的状态。

以前 speak() 是一个 530 行的函数（圈复杂度 408），几十个局部变量从头传到尾，中间还有三个闭包；
现在拆成几段方法（speak.py：拦一下 → 写稿 → 新消息重想 → 读计划 → 挑句子 → 整理 → 发），
每段只读写这张表上的字段。字段名和以前的局部变量一样，方便对着老代码看。
_after_wait()（316 行，圈复杂度 287）同样拆成 Batch + 几段（收批 → 先挡 → 门控 → 拿不准问一下 → 读局面 → 记日志 → 等 → 说）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Turn:
    # ---- 调用参数（speak 的签名） ----
    gid: int
    mentioned: bool
    owner_spoke: bool
    trigger: Any
    who: str
    why: str | None = None
    note: str = ""
    interest: bool = False
    gate_id: int | None = None
    focus: list | None = None
    query: str = ""
    last_is_sticker: bool = False
    web: str = ""
    must: bool = False
    rethink: int = 0                       # 以前的 _rethink：这是第几次重想
    may_ignore: bool = False
    pitch: bool = False
    bid: bool = False
    manual: bool = False
    may_rewrite: bool = False
    asked: bool = False                    # 40.0 这一批里有人在问她 / 问大家（门控和局面判断看出来的）
    # ---- 一路上算出来的 ----
    st: Any = None                         # 这个群的运行时状态（GroupState）
    start: float = 0.0
    trace: str = ""
    tm: dict = field(default_factory=dict)             # 每一段花了几秒
    replying: bool = False                 # 在接群友的话（没被叫到、也不是冒泡 / 分享）
    last_id: int = 0                       # 写稿前群里最后一条消息的 id（之后来的算“新消息”）
    messages: list | None = None           # 发给大模型的提示词
    raw: str = ""                          # 大模型原文
    plan: dict | None = None               # 解析出来的计划
    use_plan: bool = True
    tmap: dict = field(default_factory=dict)           # 提示词里的消息编号 → 那条消息
    mb: int = 1                            # 这次最多发几条
    moment: str = ""                       # 41.0 这一刻是哪种回应（chat/moment.py）
    quote: Any = None                      # 引用哪条
    target_uid: int | None = None          # 在接谁
    tgt_row: dict | None = None            # 接的那条
    far_dist: int = 0                      # 接的那条往回隔了几条
    cands: list = field(default_factory=list)          # 几种说法（每种是几条气泡）
    sticker: str = ""
    sticker_ok: bool = False
    kind: str = ""                         # I1 / I2 / S1 / S2
    listen_task: Any = None                # 听者（和发前检查同时跑）
    qtxt: str = ""                         # 挑句子的摘要（存回放）
    bubbles: list | None = None            # 最后要发的几条
    sent_ids: list = field(default_factory=list)
    sent_txt: list = field(default_factory=list)
    interrupted: bool = False


@dataclass
class Batch:
    """攒了一小会儿的一批群消息：要不要说、为什么。"""
    gid: int
    st: Any
    mentioned: bool = False
    owner: bool = False                    # 这批里你（主人）说话了
    trigger: Any = None                    # 叫她的那条
    who: str = ""
    texts: list = field(default_factory=list)          # [(消息 id, 群友 id, 文字, 附加信息)]
    guess: str = ""                        # 没 @ 她但多半冲她说的（to: / bid: / about:）
    callers: list = field(default_factory=list)        # 这批里叫她的人和原话
    now: float = 0.0
    quiet: bool = False                    # 在安静时段（半夜）
    activity: str = ""                     # 她此刻在干嘛（日程）
    busy: bool = False
    joined: str = ""                       # 这批的文字连起来
    interest: bool = False                 # 说到她感兴趣的
    recent: list = field(default_factory=list)         # 最近 5 分钟的 (时间, 谁)
    waited: bool = False                   # 她在等的人开口了 / 多半冲她说的
    feats: dict = field(default_factory=dict)          # 门控特征
    p: float = 0.0                         # 想说的概率
    thr: float = 0.0                       # 阈值
    tie: Any = None
    talk: float = 0.0                      # 话多不多（talkativeness × 时段 × 份额 × 有没有人接）
    burst: int = 0                         # 她最近 5 分钟发了几条
    hush: str = ""                         # 安静期的原因
    corrected: bool = False                # 有人指出她说错了
    asked: bool = False                    # 在问她
    ok: bool = False                       # 现在判的：说不说
    why: str = ""
    explore: bool = False                  # 本该拦下、放行试一次（以后重新拟合不偏）
    judged: str = ""                       # 小判断器 / 便宜模型判的：say / wait / skip
    judge_act: str = ""
    judge_why: str = ""
    room: dict = field(default_factory=dict)           # 局面判断的结果
    rnote: str = ""                        # 局面判断给这次说话的提示
    gate_id: int | None = None
    waited_for: float = 0.0                # 被叫到后等了多久才回

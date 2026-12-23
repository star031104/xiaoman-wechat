"""42.1 十二个模块：哪个文件归谁、谁可以叫谁。

只是一张表，运行时不用它。scripts/boundaries.py 照它数两样“只减不增”的东西（反着叫的调用、太复杂的函数），
core/tables.py 照它写每张表的主人。新加一个文件没写进来，tests/group/test_boundaries.py 会红——先想好它是哪个模块的。
每个模块收什么、交什么、不许做什么，见 docs/机制总览.md。
"""
from __future__ import annotations

NAMES = {"M1": "接入", "M2": "看到", "M3": "时机", "M4": "说话", "M5": "身份和关系", "M6": "记忆", "M7": "查资料", "M8": "主动",
         "M9": "大模型层", "M10": "评测", "M11": "小屋", "M12": "底座"}

DIRS = {"wechat": "M1", "memory": "M6", "agent": "M7", "llm": "M9", "eval": "M10", "web": "M11", "core": "M12"}      # 整个文件夹归它

FILES = {                                        # chat/、net/、最外面这几处是混着放的：一个个写
    "M1": "onebot chat/outbox",
    "M2": "chat/ingest chat/vision chat/files chat/articles net/links net/bili net/storyboard net/knowledge net/ocr net/docread net/voice",
    "M3": "chat/pacing chat/room chat/gate chat/plan chat/restraint chat/listener chat/address",
    "M4": "chat/prompt chat/speak chat/turn chat/moment chat/policy chat/choose chat/checks chat/slips chat/quality chat/detector "
          "chat/meme chat/rulebook chat/rules chat/rule_audit chat/trace",
    "M5": "chat/character chat/social chat/insight chat/humane chat/mood chat/body chat/empathy memory/autobio persona traits brain",
    "M6": "chat/recap seed",
    "M7": "net/search net/fetch net/sports net/forums net/sites net/where",
    "M8": "chat/idle chat/followups chat/feed chat/grow chat/promise net/photo net/overlay",
    "M10": "chat/feedback",
    "M12": "app cli wizard onboard __main__ chat/group chat/layers chat/settings chat/state chat/common",
}
_OF = {f + ".py": m for m, fs in FILES.items() for f in fs.split()}

# 谁可以叫谁（顺着一条消息走的方向）。M9 大模型层和 M12 底座谁都能用；M10、M11 只看不插手，不在里面。
CALLS = {"M1": {"M2"}, "M2": {"M1", "M3", "M4"}, "M3": {"M2", "M4", "M5", "M6"}, "M4": {"M1", "M2", "M3", "M5", "M6", "M7"},
         "M5": {"M6"}, "M6": set(), "M7": {"M6"}, "M8": {"M1", "M2", "M3", "M4", "M5", "M6", "M7"}}


def module_of(rel: str) -> str:
    """aigroup/ 下的一个文件（“chat/speak.py”）归哪个模块；没登记返回空，__init__.py 不算。"""
    rel = str(rel).replace("\\", "/")
    if rel.endswith("__init__.py"):
        return "-"
    return _OF.get(rel) or DIRS.get(rel.split("/")[0] if "/" in rel else "", "")

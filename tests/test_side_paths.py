"""42.0 旁路盘点：不走整条说话流程（写几句 → 挑 → 24 条检查）就往群里发东西的地方，一共就下面这些，每一处是什么都写明白。
以后谁再加一处直接发群的，这个测试会红——先想清楚它带不带她的口气、过不过检查，再把它写进这张表。
另外测排期里的 side_persona：先回的那一句带上人设锚点、过一遍规则检查。"""
import asyncio
import re
from pathlib import Path

from conftest import GROUP, _gc

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())

# 文件 :: 函数 → 发的是什么、话是谁写的、有没有她的口气、过不过检查
SIDE_PATHS = {
    "aigroup/chat/speak.py::_send_bubbles": "主流程：写几句 → 挑 → 24 条检查以后发字（这才是“她说话”）",
    "aigroup/chat/speak.py::_send_voice": "主流程：同一句话的语音",
    "aigroup/chat/speak.py::_send_sticker": "主流程：跟在短反应后面的表情包；发不出时的一句现成的字",
    "aigroup/chat/speak.py::maybe_repeat": "跟着复读：照抄群友刚说的短句，不过模型",
    "aigroup/chat/speak.py::_fail_reply": "接口全挂、被叫到：一句现成的话（10 分钟最多一次）",
    "aigroup/agent/mixin.py::_agent_filler": "被叫到先回一句“我去查查”：便宜模型写，只有名字和一句身份；42.0 起过底线规则（带链接、自称 AI 的不发）；排期 side_persona 开了以后带人设锚点",
    "aigroup/agent/deep.py::_deep_deliver": "认真查的结果：先走主流程说结论；主流程没说出来才发一句现成的 + 长图",
    "aigroup/chat/grow.py::_fire_tool_reminder": "到点提醒：先走主流程说；试了两次没说出来才发固定的一句“到点了：……”",
    "aigroup/chat/grow.py::_share_photo": "随手拍：模型写画面和一句配文（提示词里有人设；配文过“像不像命令”那一道）",
    "aigroup/chat/grow.py::birthday_card": "生日卡：一张图，祝福的字由程序叠在图上，不另外说话",
    "aigroup/chat/character.py::notebook_cmd": "/小本本 命令的回执：程序拼的，不是聊天",
    "aigroup/chat/pacing.py::records_cmd": "/我的记录 命令的回执：程序拼的，不是聊天",
    "aigroup/chat/outbox.py::control_cmd": "/stop /go /状态 的回执：程序拼的，不是聊天",
    "aigroup/web/server.py::group_say": "管理的人在小屋里替她发的话（人自己写的）",
}


def _senders() -> set[str]:
    found = set()
    for f in sorted((ROOT / "aigroup").rglob("*.py")):
        rel = f.relative_to(ROOT).as_posix()
        if rel.startswith(("aigroup/wechat/", "aigroup/onebot", "aigroup/qq")):
            continue                                    # 发送口自己的实现不算
        fn = ""
        for ln in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\s*(?:async )?def (\w+)\(", ln)
            if m and (len(ln) - len(ln.lstrip())) <= 4:  # 只认类里的方法和模块里的函数（里面套的小函数算它外面那个）
                fn = m.group(1)
            if re.search(r"\bself\.ob\.send_group\(", ln) and not ln.lstrip().startswith("#"):
                found.add(f"{rel}::{fn}")
    return found


def test_every_direct_sender_is_in_the_inventory():
    got = _senders()
    assert got == set(SIDE_PATHS), f"多出来的：{sorted(got - set(SIDE_PATHS))}；表里有、代码里没了的：{sorted(set(SIDE_PATHS) - got)}"


def _filler(cfg, brain, plan, reply):
    cfg["rollout"] = plan
    gc, ob = _gc(cfg, brain, agent=True, agent_filler=True, agent_filler_gen=True)
    seen = []
    orig = brain.llm.chat

    async def chat(messages, **kw):
        if "先在群里回他一句很短的话" in messages[-1]["content"]:
            seen.append(messages[-1]["content"])
            return reply
        return await orig(messages, **kw)
    brain.llm.chat = chat
    asyncio.run(gc._agent_filler(GROUP, "某个游戏哪年出的"))
    return seen, [str(x["data"].get("text", "")) for _, segs in ob.sent for x in segs if x.get("type") == "text"]


def test_filler_is_unchanged_before_the_date(cfg, brain):
    seen, sent = _filler(cfg, brain, {"side_persona": "2999-01-01"}, "我去翻翻")
    assert len(seen) == 1 and "记住：你是" not in seen[0] and sent == ["我去翻翻"]


def test_filler_carries_the_persona_after_the_date(cfg, brain):
    seen, sent = _filler(cfg, brain, {"side_persona": True}, "我去翻翻")
    assert "记住：你是" in seen[0] and sent == ["我去翻翻"]


def test_filler_that_breaks_a_rule_falls_back_to_a_stock_line(cfg, brain):
    from aigroup.agent import prompts as P
    seen, sent = _filler(cfg, brain, {"side_persona": True}, "看这个 http://a.b")       # 带链接：发前检查的底线
    assert len(sent) == 1 and "http" not in sent[0] and sent[0] in P.FILLERS


def test_bottom_line_rules_do_not_wait_for_the_date(cfg, brain):
    from aigroup.agent import prompts as P
    seen, sent = _filler(cfg, brain, {}, "看这个 http://a.b")
    assert len(sent) == 1 and "http" not in sent[0] and sent[0] in P.FILLERS        # 41.0 这句会原样发出去；底线不等排期

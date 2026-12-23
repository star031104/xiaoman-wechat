"""43.0 有人正等着的模型调用，不排后台的队。

后台的活（整理记忆、日记……）一次只跑一个，而且要等群里 25 秒没有前台调用才开始，最多等 2 分钟。
功能演练查出来：回去放大看视频、看 @ 她的视频、认真查的定题和查漏，也走的是这条队——她刚应了一声“我去看看”，后面这一步就先白等 25 秒；
回看视频外面只等 25 秒，所以从写好那天起，一次都没赶上过。单测用的是假模型，看不出来。"""
import ast
import asyncio
import time

import pytest

from aigroup.core.config import Cfg
from aigroup.llm.client import LLM

from conftest import ROOT

MSGS = [{"role": "user", "content": "在吗"}]
# 走后台那条队的，都登记在这里：谁也没在等它。有人在等的要写 asked=True
NOBODY_WAITS = {
    "agent/mixin.py::topic_watch": "每天跟进群里在聊的事", "agent/mixin.py::learn": "查完记一条，回话已经发了",
    "brain.py::life_banned": "排明天的安排", "brain.py::plan_life": "排明天的安排", "chat/character.py::learn_interests": "启动时从人设里记兴趣",
    "chat/grow.py::fix_knowledge": "被纠正以后改账本，回话不等它", "chat/grow.py::share": "刷新闻", "chat/grow.py::_share_photo": "刷新闻",
    "chat/grow.py::monthly_self": "每月一次", "chat/humane.py::long_judge": "每周评测", "chat/humane.py::build_specs": "夜里写相处说明",
    "chat/insight.py::refresh_state": "先按关键词说，模型的判断下一轮才用", "chat/insight.py::run_probes": "每周测人格",
    "chat/insight.py::rel_tone": "夜里", "chat/insight.py::rel_experience": "夜里", "chat/meme.py::meme_weekly": "每周",
    "chat/meme.py::meme_lookup": "这一轮先照读懂的说，查到的下回用", "chat/social.py::favors_nightly": "夜里",
    "eval/inject.py::second_look": "注入演练", "eval/replay.py::judge_one": "回放", "eval/replay.py::replay_llm": "回放",
    "eval/traits.py::trait_check": "评测", "eval/traits.py::qa_consistency": "评测", "eval/traits.py::pair_sycophancy": "评测",
    "eval/weekly.py::compare": "每周评测", "memory/autobio.py::make_drift_rx": "人设变了才跑一次", "memory/digest.py::_digest_one": "整理记忆",
    "memory/digest.py::_profile_group": "整理记忆", "memory/digest.py::daily_report": "整理记忆", "memory/episodes.py::_episode_write": "整理记忆",
    "memory/learn.py::learn": "学群里的说法", "memory/learn.py::infer_jargon": "学群里的说法", "memory/standby.py::run": "22 点的后备复核",
    "memory/stickers.py::label": "给表情包写标签", "net/knowledge.py::weekly_reflect": "每周回想", "onboard.py::build_seed": "装机时导入聊天记录",
    "chat/listener.py::listen": "路线名是变量：gate / listener2，都是前台", "chat/speak.py::_speak_draft": "路线名是变量：默认 chat，前台",
    "chat/speak.py::_rewrite": "同上",
}


def _llm():
    llm = LLM(Cfg({"llm": {"profiles": {"a": {"base_url": "https://x.invalid/v1", "api_key": "k", "model": "m"}},
                           "routes": {"chat": ["a"], "helper": ["a"], "vision": ["a"]}}, "proxy": "", "tz": None}))

    async def fake(*a, **k):
        return "好"
    llm._chat = fake
    return llm


@pytest.mark.parametrize("role", ["helper", "vision"])
def test_asked_calls_do_not_wait_for_the_chat_to_go_quiet(role):
    llm = _llm()

    async def go():
        await llm.chat(MSGS, role="chat")                                    # 她刚说过一句
        t0 = time.monotonic()
        assert await asyncio.wait_for(llm.chat(MSGS, role=role, background=True, asked=True), 1) == "好"
        assert time.monotonic() - t0 < 0.5
        with pytest.raises(asyncio.TimeoutError):                            # 没人等的照旧让路
            await asyncio.wait_for(llm.chat(MSGS, role=role, background=True), 0.3)
    asyncio.run(go())


def test_asked_calls_do_not_queue_behind_the_nightly_work():
    llm = _llm()

    async def go():
        async with llm._bg_sem:                                              # 整理记忆正占着后台
            assert await asyncio.wait_for(llm.json(MSGS, default={}, asked=True), 1) == {}
    asyncio.run(go())


def _calls():
    """aigroup/ 里每一处问模型的：(文件::函数, 是不是走后台的队, 写没写 asked=True)。"""
    front = LLM.FOREGROUND
    for p in sorted((ROOT / "aigroup").rglob("*.py")):
        tree, up = ast.parse(p.read_text(encoding="utf-8")), {}
        for n in ast.walk(tree):
            for c in ast.iter_child_nodes(n):
                up[c] = n
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("chat", "json")
                    and "llm" in ast.unparse(n.func.value)):
                continue
            kw = {k.arg: ast.unparse(k.value) for k in n.keywords}
            role = kw.get("role", "'helper'" if n.func.attr == "json" or "helper" in kw else "'chat'").strip("'")
            f = n
            while f in up and not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                f = up[f]
            yield (f"{p.relative_to(ROOT / 'aigroup').as_posix()}::{getattr(f, 'name', '')}",
                   n.func.attr == "json" or kw.get("background") == "True" or role not in front, kw.get("asked") == "True")


def test_every_queued_call_says_who_is_waiting():
    queued = {where for where, bg, asked in _calls() if bg and not asked}
    assert queued <= set(NOBODY_WAITS), f"走后台队的，没写有没有人在等：{sorted(queued - set(NOBODY_WAITS))}"
    assert set(NOBODY_WAITS) <= queued, f"已经不在了，从名单里拿掉：{sorted(set(NOBODY_WAITS) - queued)}"


def test_looking_again_and_deep_research_are_marked_as_waited_for():
    asked = {where for where, _bg, a in _calls() if a}
    assert {"net/bili.py::zoom", "net/bili.py::one", "net/bili.py::summarize", "agent/deep.py::_deep_scope", "agent/deep.py::_deep_gaps",
            "agent/deep.py::_deep_work"} <= asked

"""42.0 缓存命中拆到用途、说话提示词各段字数，小屋“大模型”页能看。"""
import asyncio
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from aigroup.llm.client import LLM
from aigroup.web.server import GroupHome

from conftest import GROUP, _gc

DS = {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-1"}


def _usage(hit, miss, out):
    return SimpleNamespace(prompt_cache_hit_tokens=hit, prompt_cache_miss_tokens=miss, completion_tokens=out,
                           prompt_tokens=hit + miss, completion_tokens_details=None, prompt_tokens_details=None)


def test_cache_hit_is_counted_per_use(cfg, brain):
    cfg["llm"] = {"profiles": {"ds": dict(DS)}, "routes": {"chat": ["ds"], "judge": ["ds"]}}
    llm = LLM(cfg)
    llm.db = brain.db
    llm._record("chat", "ds", True, ms=900, usage=_usage(6000, 2000, 100), price=(0.003, 0.14, 0.56), use="chat")
    llm._record("chat", "ds", True, ms=800, usage=_usage(7000, 1000, 90), price=(0.003, 0.14, 0.56), use="chat")
    llm._record("judge", "ds", True, ms=500, usage=_usage(0, 2000, 60), price=(0.003, 0.14, 0.56), use="judge")
    llm._record("judge", "ds", False, use="judge")
    u = llm.stats()["uses"]
    assert u["chat"]["n"] == 2 and u["chat"]["in"] == 16000 and u["chat"]["hit"] == 13000
    assert u["judge"]["in"] == 2000 and u["judge"]["hit"] == 0 and u["judge"]["fail"] == 1
    st = llm.stats()
    assert st["tok_hit"] == 13000 and st["tok_miss"] == 5000                       # 全天的数照旧


def test_prompt_sizes_recorded_and_served(cfg, brain):
    gc, ob = _gc(cfg, brain)
    assert gc.prompt_sizes() == {}
    gc._record(GROUP, 20001, "小王", "今晚吃啥", 1)
    msgs = asyncio.run(gc.build_messages(GROUP, False, False, "小王"))
    z = gc.prompt_sizes(GROUP)
    assert z["system_total"] == sum(n for _, n in z["system"]) > 0 and z["user_total"] > 0
    assert abs(z["system_total"] - len(msgs[0]["content"])) <= 2 * len(z["system"])    # 只差块之间的空行
    assert any("最近的群聊记录" in name for name, _ in z["user"]) and any(name == "此刻" for name, _ in z["user"])
    assert gc.prompt_sizes() == z                                                  # 不给群号：最近说话的那个群

    async def go():
        async with TestClient(TestServer(GroupHome(cfg, brain, ob, gc).app())) as c:
            h = await (await c.get("/api/llm/health")).json()
            assert h["prompt"]["system_total"] == z["system_total"] and h["prompt"]["user"]
    asyncio.run(go())

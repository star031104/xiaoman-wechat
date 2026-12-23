"""42.0 认真查：第一轮查完对着题目看缺什么，缺得要紧才补查一轮（不缺、没时间、没额度都直接写）；清单题的拆法和写法。"""
import asyncio
import json
import time

from aigroup.agent import deep as D
from aigroup.agent.deep import DeepBudget

from conftest import GROUP
from test_deep_research import DeepLLM, _setup


class GapLLM(DeepLLM):
    def __init__(self, reflect, **kw):
        super().__init__(**kw)
        self.reflect = reflect             # 看缺什么那一步回什么
        self.prompts = {}

    async def chat(self, messages, helper=False, **kw):
        last = str(messages[-1]["content"])
        if "只够再补查一轮" in last:
            self.log.append(("reflect",))
            self.prompts["reflect"] = last
            return self.reflect if isinstance(self.reflect, str) else json.dumps(self.reflect, ensure_ascii=False)
        if "你是带队的研究员。几个研究员查完了" in last:
            self.prompts["write"] = last
        return await super().chat(messages, helper=helper, **kw)

    async def chat_tools(self, messages, tools, **kw):
        first = str(messages[0].get("content") or "")
        if tools is None and "几个研究员查完了" in first:
            self.prompts["write"] = first
        if "研究小组里的一个研究员" in first:
            self.prompts.setdefault("subs", []).append(str(messages[1].get("content") or ""))
        return await super().chat_tools(messages, tools, **kw)


def _work(cfg, brain, llm, minutes=8.0, **budget):
    gc, ob = _setup(cfg, brain, llm)
    t0 = time.time()
    b = DeepBudget(deadline=t0 + minutes * 60, **budget)
    s = asyncio.run(gc._deep_work(GROUP, "某模型新版的社区测试和评价", "小王", "你研究一下", b, t0))
    return s, b


def test_enough_means_no_second_round(cfg, brain):
    llm = GapLLM({"enough": True, "gaps": [{"q": "多余的", "where": "", "done": ""}]})
    s, _ = _work(cfg, brain, llm)
    assert s["gap_subs"] == 0 and len(s["subs"]) == 2 and [x[0] for x in llm.log].count("reflect") == 1
    assert "后来补查过一轮" not in llm.prompts["write"]


def test_gaps_send_out_more_researchers_once(cfg, brain):
    llm = GapLLM({"enough": False, "gaps": [{"q": "某模型新版 长上下文 实测 数字", "where": "数据站", "done": "有具体数字"},
                                            {"q": "子问题1", "where": "", "done": ""},                 # 和第一轮一样的：不要
                                            {"q": "海外社区的负面反馈", "where": "Hacker News", "done": "有原话"},
                                            {"q": "第三个", "where": "", "done": ""}]})              # 最多补两个
    s, b = _work(cfg, brain, llm)
    assert s["gap_subs"] == 2 and [x["gap"] for x in s["subs"]] == [False, False, True, True]
    assert [x["q"] for x in s["subs"][2:]] == ["某模型新版 长上下文 实测 数字", "海外社区的负面反馈"]
    assert [x[0] for x in llm.log].count("reflect") == 1 and [x[0] for x in llm.log].count("write") == 1      # 只补一轮
    assert "子问题1：" in llm.prompts["reflect"] and "条" in llm.prompts["reflect"] and "某模型新版在社区里的测试和评价怎么样" in llm.prompts["reflect"]
    assert "后来补查过一轮" in llm.prompts["write"]
    assert any("海外社区的负面反馈" in p for p in llm.prompts["subs"])
    assert s["gap_findings"] >= 1 and s["n_findings"] > s["gap_findings"] and s["report"]["summary"]


def test_no_second_round_without_time_or_budget(cfg, brain):
    gaps = {"enough": False, "gaps": [{"q": "要补的", "where": "", "done": ""}]}
    llm = GapLLM(gaps)
    s, _ = _work(cfg, brain, llm, minutes=2.0)                    # 2 分钟 - 留给写报告的 70 秒 = 50 秒 < 75 秒：不补
    assert s["gap_subs"] == 0 and ("reflect",) not in llm.log
    llm = GapLLM(gaps)
    s, _ = _work(cfg, brain, llm, pages=5)                        # 网页额度第一轮用得只剩不到 3 个：不补
    assert s["gap_subs"] == 0 and ("reflect",) not in llm.log


def test_switching_gap_round_off_and_bad_answers(cfg, brain, monkeypatch):
    llm = GapLLM("我觉得还行")                                     # 不是 JSON：当成不缺
    s, _ = _work(cfg, brain, llm)
    assert s["gap_subs"] == 0
    monkeypatch.setattr(D, "GAP_SUBS", 0)                          # scripts/deep_eval.py --no-gap
    llm = GapLLM({"enough": False, "gaps": [{"q": "要补的", "where": "", "done": ""}]})
    s, _ = _work(cfg, brain, llm)
    assert s["gap_subs"] == 0 and ("reflect",) not in llm.log


def test_list_questions_have_their_own_rules():
    assert "要一份清单" in D.SCOPE_PROMPT and "去哪几类地方才找得全" in D.SCOPE_PROMPT
    assert "题目要的是一份清单" in D.WRITE_PROMPT and "没核实到的别拿来凑数" in D.WRITE_PROMPT
    assert "有一大类一个都没列到" in D.REFLECT_PROMPT and "不要为了“更全一点”再查" in D.REFLECT_PROMPT

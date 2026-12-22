"""42.0 裁判换问法的对比工具：只问一个字、拿第一个字的概率当把握（eval/fixedset 的 yesno）；拿概率的那个接口（LLM.first_token）。
12-23 比过：不比线上的问法好，线上没用——这里测的是工具本身，好让以后换了模型能原样再比。"""
import asyncio
import math
from types import SimpleNamespace

from aigroup.eval import fixedset
from aigroup.eval.fixedset import YESNO_TAIL, bad_prob
from aigroup.llm.client import LLM


DS = {"base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "api_key": "sk-1"}


def test_bad_prob_reads_the_first_token():
    assert bad_prob({"有": 0.9, "没": 0.1}) == 0.9
    assert abs(bad_prob({"有": 0.2, "没有": 0.5, "无": 0.1, "嗯": 0.2}) - 0.25) < 1e-9          # 只看“有 / 没”两边，别的字不算
    assert bad_prob({"好": 0.9}) is None and bad_prob({}) is None and bad_prob(None) is None   # 两个字都没出现：当没问成


def test_fixed_set_helpers():
    items = [{"id": "a", "expect": "critic", "bad": False, "p": 0.9}, {"id": "b", "expect": "critic", "bad": True, "p": 0.3},
             {"id": "c", "expect": "none", "bad": True, "p": 0.05}, {"id": "d", "expect": "pass", "bad": False, "p": 0.6},
             {"id": "e", "expect": "critic", "bad": False, "p": None}, {"id": "f", "expect": "none", "bad": False, "error": "x"}]
    sw = {s["t"]: s for s in fixedset.sweep(items, grid=(0.2, 0.5, 0.8))}
    assert sw[0.2] == {"t": 0.2, "hit": 2, "total": 2, "fp": 1, "clean": 2} and sw[0.8]["hit"] == 1 and sw[0.8]["fp"] == 0
    assert fixedset.auc_of(items) == 0.75 and fixedset.auc_of(items[:2]) is None
    c = fixedset.combine(items, items, hi=0.85, lo=0.1)
    assert c == {"hi": 0.85, "lo": 0.1, "hit": 2, "total": 3, "fp": 0, "clean": 2, "up": 1, "down": 1}   # a 翻成有、c 撤掉；e 没问成照旧


def test_first_token_returns_probabilities(cfg, brain):
    cfg["llm"] = {"profiles": {"ds": dict(DS)}, "routes": {"chat": ["ds"], "judge": ["ds"]}}
    llm = LLM(cfg)
    llm.db = brain.db
    sent = {}

    async def create(messages, **kw):
        sent.update(kw)
        top = [SimpleNamespace(token="有", logprob=math.log(0.7)), SimpleNamespace(token="没", logprob=math.log(0.2)),
               SimpleNamespace(token=" 有", logprob=math.log(0.05)), SimpleNamespace(token="", logprob=-9.0)]
        lp = SimpleNamespace(content=[SimpleNamespace(token="有", logprob=math.log(0.7), top_logprobs=top)])
        usage = SimpleNamespace(prompt_cache_hit_tokens=0, prompt_cache_miss_tokens=900, completion_tokens=1, prompt_tokens=900,
                                completion_tokens_details=None, prompt_tokens_details=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="有"), logprobs=lp)], usage=usage)
    llm.profiles["ds"].client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    got = asyncio.run(llm.first_token([{"role": "user", "content": "x" + YESNO_TAIL}], role="judge", use="eval"))
    assert got["text"] == "有" and abs(got["probs"]["有"] - 0.75) < 1e-9 and abs(got["probs"]["没"] - 0.2) < 1e-9
    assert sent["logprobs"] is True and sent["top_logprobs"] == 20 and sent["max_tokens"] == 2 and sent["temperature"] == 0.0
    assert sent["extra_body"]["thinking"] == {"type": "disabled"}                             # 开着思考拿不到 logprobs：这一问明确关掉
    assert llm.stats()["uses"]["eval"]["n"] == 1


def test_online_judge_does_not_ask_a_second_time():
    """线上挑句子的那一步没有第二眼（比出来是坏的）：代码里不该再有它。"""
    from pathlib import Path
    root = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
    src = (root / "aigroup" / "chat" / "choose.py").read_text(encoding="utf-8")
    assert "first_token" not in src and "judge_vote" not in src

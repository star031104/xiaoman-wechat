"""41.0 听写的两种接法（net/bili.ASR）和对比脚本里“两家有多少字一样”的算法。"""
import asyncio
import importlib.util
from pathlib import Path

import pytest

from aigroup.net import bili

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())   # 两个仓库测试放的层数不一样


def _cfg(asr=None, profiles=None):
    return {"net": {"asr": asr or {}}, "llm": {"profiles": profiles or {}}}


PROFILES = {"ds": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-ds"},
            "sf": {"base_url": "https://api.siliconflow.cn/v1", "api_key": "sk-sf"}}


def test_provider_and_key_selection():
    a = bili.ASR(_cfg(profiles=PROFILES))
    assert a.provider == "openai" and a.key == "sk-sf" and a.model == "FunAudioLLM/SenseVoiceSmall" and a.enabled
    d = bili.ASR(_cfg({"provider": "deepseek"}, PROFILES))
    assert d.provider == "deepseek" and d.key == "sk-ds" and d.enabled             # 借大模型接口里 DeepSeek 的 Key
    assert bili.ASR(_cfg({"base_url": "https://api.deepseek.com/v1", "api_key": "k"})).provider == "deepseek"
    assert not bili.ASR(_cfg({"provider": "deepseek"}, {"sf": PROFILES["sf"]})).key == "sk-ds"


def test_deepseek_asr_converts_and_posts(monkeypatch):
    import httpx
    seen = {}

    class Resp:
        status_code = 200
        headers = {"content-type": "application/json"}
        text = ""

        def json(self):
            return seen.get("body", {"text": "今天天气不错", "duration_ms": 2100})

    class Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, files=None, data=None):
            seen.update(url=url, auth=headers["Authorization"], file=files["file"], data=data)
            return Resp()

    async def fake_wav(data):
        seen["converted"] = len(data)
        return b"RIFFxxxxWAVE"
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.setattr(bili, "to_wav16k", fake_wav)
    a = bili.ASR(_cfg({"provider": "deepseek"}, PROFILES))
    assert asyncio.run(a.one(b"mp3-bytes", "s001.mp3")) == "今天天气不错"
    assert seen["url"] == bili.DS_ASR_URL and seen["auth"] == "Bearer sk-ds" and seen["converted"] == 9
    assert seen["file"][0] == "a.wav" and seen["file"][1] == b"RIFFxxxxWAVE" and seen["data"] is None     # 只有 file 一个字段
    seen.pop("converted")
    asyncio.run(a.one(b"RIFF....", "x.wav", "audio/wav"))                          # 本来就是 WAV：不转
    assert "converted" not in seen and seen["file"][0] == "x.wav"
    seen["body"] = {"error": {"message": "audio too long"}}
    with pytest.raises(RuntimeError, match="audio too long"):
        asyncio.run(a.one(b"x", "a.wav"))


def test_agree_ratio():
    spec = importlib.util.spec_from_file_location("asr_compare_script", ROOT / "scripts" / "asr_compare.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.agree("[00:00] 今天，天气不错。\n[00:20] 我们去爬山", "[00:01] 今天天气不错\n[00:19] 我们去爬山！") == 1.0
    assert 0.5 < m.agree("今天天气不错我们去爬山", "今天天气真好我们去爬山吧") < 1.0
    assert m.agree("", "有字") == 0.0 and m.plain("[03:12] Hello，世界（后面没转）") == "hello世界"

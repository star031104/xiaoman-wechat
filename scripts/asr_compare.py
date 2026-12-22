"""41.0 两家听写比一次：同一段声音，硅基流动的 SenseVoice 和 DeepSeek 自己的听写各转一遍，看差多少。

    python scripts/asr_compare.py --home home/wechat --bv BV1xxxxxxxxx              # 一个 B 站视频的前 3 分钟
    python scripts/asr_compare.py --home home/wechat --file /tmp/a.mp3 --seconds 120

没有标准答案（没人逐字听写过），所以看三样：两家转出来的字有多少是一样的（一样的多，说明哪家都行）、
各自转出了多少字（少一大截的那家多半漏了）、各用了多久；再把两家每一段并排打出来，人看一眼哪家错字少。
只读，不发群、不写库。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def plain(text: str) -> str:
    """只留字（去掉时间标记、标点、空格），比两家转的字用。"""
    return re.sub(r"\[[\d:]+\]|（后面没转）|[\s，。！？、,.!?…~·\-—:：;；\"'“”‘’()（）]", "", str(text or "")).lower()


def agree(a: str, b: str) -> float:
    """两段文字有多少是一样的（0～1）。"""
    a, b = plain(a), plain(b)
    return round(SequenceMatcher(None, a, b, autojunk=False).ratio(), 3) if a and b else 0.0


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--bv", default="")
    ap.add_argument("--file", default="")
    ap.add_argument("--seconds", type=int, default=180)
    a = ap.parse_args()
    home = (ROOT / a.home) if not Path(a.home).is_absolute() else Path(a.home)
    os.environ.setdefault("AIGROUP_HOME", str(home))
    os.environ.setdefault("AIGROUP_CHANNEL", "wechat")
    from aigroup.core.config import load_config
    from aigroup.net.bili import ASR, Bili
    cfg = load_config(home / "config.yaml")
    if a.file:
        audio, secs = Path(a.file).read_bytes(), a.seconds
    elif a.bv:
        from aigroup.net.links import LinkReader
        b = Bili(LinkReader(cfg).fetch_bytes)
        v = await b.view(a.bv)
        cid = int((v.get("pages") or [{}])[0].get("cid") or v.get("cid") or 0)
        audio = await b.audio(a.bv, cid)
        secs = min(a.seconds, int(v.get("duration") or a.seconds))
        print(f"视频：{str(v.get('title') or '')[:40]}（全长 {int(v.get('duration') or 0)} 秒，比前 {secs} 秒）")
    else:
        print("要写 --bv 或者 --file")
        return 2
    if not audio:
        print("声音没拿到")
        return 1
    out = {}
    for prov in ("openai", "deepseek"):
        c2 = dict(cfg)
        net = dict(c2.get("net") or {})
        net["asr"] = {**dict(net.get("asr") or {}), "provider": prov, "max_minutes": max(1, secs // 60)}
        if prov == "deepseek":
            net["asr"].pop("api_key", None)
            net["asr"].pop("base_url", None)
        c2["net"] = net
        asr = ASR(c2)
        name = "DeepSeek 听写" if prov == "deepseek" else f"{asr.model}（{asr.base.split('//')[-1].split('/')[0]}）"
        if not asr.enabled:
            print(f"{name}：没有可用的 Key，跳过")
            continue
        t0 = time.time()
        try:
            text = await asr.transcribe(audio, secs)
        except Exception as e:  # noqa: BLE001
            print(f"{name}：出错 {e}")
            continue
        out[name] = (text, time.time() - t0)
        print(f"{name}：{len(plain(text))} 个字，{len(text.splitlines())} 段，{time.time() - t0:.0f} 秒")
    if len(out) == 2:
        (n1, (t1, _)), (n2, (t2, _)) = out.items()
        print(f"\n两家转出来的字一样的比例：{agree(t1, t2):.0%}（九成以上 = 哪家都行；差得多就看下面哪家错字少）\n")
        l1, l2 = t1.splitlines(), t2.splitlines()
        for i in range(max(len(l1), len(l2))):
            print(f"  甲 {l1[i] if i < len(l1) else '（没有）'}")
            print(f"  乙 {l2[i] if i < len(l2) else '（没有）'}\n")
        print(f"甲 = {n1}；乙 = {n2}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

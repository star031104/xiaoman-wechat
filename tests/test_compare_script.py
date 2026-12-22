"""41.0 scripts/compare.py：裁判的回答怎么读；回放要带上系统提示。"""
import importlib.util
import json
import sqlite3
from pathlib import Path

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())   # 两个仓库测试放的层数不一样


def _load():
    spec = importlib.util.spec_from_file_location("compare_script", ROOT / "scripts" / "compare.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_verdict_of():
    v = _load().verdict_of
    assert [v(x) for x in ("A", "B", "平", " b ".upper(), "**B**", "答：A", "Ｂ")] == ["A", "B", "平", "B", "B", "A", "B"]
    assert v("AI 腔太重的是第一句，所以选 B") == "B"          # “AI”里的 A 不算
    assert v("两句都一般，平") == "平" and v("") == "" and v("不知道") == ""
    assert v("A 更自然，B 有点长") == "A"                      # 开头就是答案


def test_trace_messages_puts_system_prompt_back(tmp_path):
    from aigroup.chat.trace import trace_messages
    db = sqlite3.connect(tmp_path / "g.db")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE qq_prompt(hash TEXT PRIMARY KEY, text TEXT)")
    db.execute("INSERT INTO qq_prompt VALUES('h1', '你是小满')")
    row = {"messages": json.dumps([{"role": "user", "content": "# 最近的群聊记录\n老张：在吗"}]), "prompt_hash": "h1"}
    msgs = trace_messages(type("DB", (), {"conn": db})(), row)
    assert [m["role"] for m in msgs] == ["system", "user"] and msgs[0]["content"] == "你是小满"
    row["prompt_hash"] = "没有这个"
    assert trace_messages(type("DB", (), {"conn": db})(), row)[0]["role"] == "user"     # 找不到：脚本会跳过这条，不拿半截提示词去比

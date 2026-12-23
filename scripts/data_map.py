"""42.1 docs/数据清单.md 是这个脚本照 aigroup/core/tables.py 生成的。

    python scripts/data_map.py            # 只打印
    python scripts/data_map.py --write    # 写进 docs/数据清单.md
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DOC = ROOT / "docs" / "数据清单.md"

HEAD = """# 数据清单

`python scripts/data_map.py --write` 照 `aigroup/core/tables.py` 生成的，别手改。加一张表、加一列，先在那里登记；没登记，`tests/group/test_tables.py` 会红。

- **主人**：只有它能直接写这张表，别的模块要写就叫它的函数。括号里是还在直接写的外人，只减不增。
- **删一个人**：群友发“/删除我的记录 确认”、小屋里点“彻底删掉”、命令行 `forget-person`，走的是同一个函数（`memory/forget.py`）。
- **删一个群**：命令行 `forget-group`。带群号的表全清，下面只写不带群号的怎么办。

| 表 | 存什么 | 主人 | 留多久 | 删一个人 | 不带群号的，删群时 |
| --- | --- | --- | --- | --- | --- |
"""
TAIL = """
## 表以外的地方

| 在哪 | 有什么 | 删一个人时 |
| --- | --- | --- |
| `data/logs/` | 运行日志，写满 2 MB 换一份，最多 4 份 | 提到他的行、写聊天正文的那几类行都去掉 |
| `data/stickers/` | 存下来的表情包 | 只有他一个人发过的，图片一起删 |
| `data/mem_review/`、`replay_pairs/`、`tier_compare/`、`deep_eval/` 和几份评测用的 JSON | 复核、对比测试的中间文件 | 里面他的那几条去掉 |
| `data/backup/` | 每天一份、留 3 天；每天复核前一份、留最近 14 份；每次升级前一份、留 14 天 | **删不到**，到期自己清 |
| 你另存的备份 | 服务器上每天打的包、拷到电脑上的那份 | **删不到**，要手动删；拿旧备份恢复以后得再删一次 |
| `persona/`、`config.yaml`、种子文件 | 你自己写的设定 | **不动**，写到他的地方要你自己改 |
| `data/wechat/cache/` | 微信本地库解出来的副本 | **不动**：微信里还在，删了也会再解出来 |

删完不会自己回来：她记着“谁、什么时候删过”（`kv` 的 `qq_wiped`），接上微信补消息时，那之前他说的话不再补进来。
他之后再说话，从那一刻起重新记。“别理我”照旧算数。
"""


def _person(t) -> str:
    if t.name == "kv":
        return "键里带他编号的整条删；值里他的那一项、提到他的句子、他的原话去掉"
    parts = []
    if t.own or t.asked or t.via:
        parts.append("他的行删掉")
    if t.among:
        parts.append("有他在的整行删")
    if t.only:
        parts.append("名单里去掉他，只有他的整行删")
    if t.trim:
        parts.append("名单里去掉他")
    if t.blank:
        parts.append("编号抹掉")
    if t.said:
        parts.append("例句清空")
    if t.cut:
        parts.append("提到他的句子、他的原话去掉，没剩下的整行删")
    if t.words:
        parts.append("他说的行、提到他的句子、他的原话去掉")
    if t.theirs:
        parts.append("别人自己设的不动")
    return "；".join(parts) or "不带人"


def _group(t) -> str:
    if t.name == "kv":
        return "键里带群号的删；值里这个群的那几项、群里说过的话去掉"
    if t.group.startswith("first"):
        return "跟着这个群的记录删"
    if t.group.startswith("last"):
        return "没人要了的删"
    if t.group.startswith("list"):
        return "只在这个群见过的删"
    if t.group == "keep":
        return "留着"
    return "跟着这个群的聊天删" if t.via and t.name == "qq_embed" else ""


def render() -> str:
    from aigroup.core.modules import NAMES
    from aigroup.core.tables import TABLES
    rows = []
    for t in TABLES.values():
        who = f"{t.owner} {NAMES[t.owner]}" + (f"（{'、'.join(t.also)}）" if t.also else "")
        what = t.what + (f"。{t.note}" if t.note else "")
        person = "留着" if t.group == "keep" else _person(t)
        rows.append(f"| `{t.name}` | {what} | {who} | {t.keep} | {person} | {_group(t)} |")
    return HEAD + "\n".join(rows) + "\n" + TAIL


def main():
    s = render()
    if "--write" in sys.argv:
        DOC.write_text(s, encoding="utf-8")
        print(f"写进 {DOC.relative_to(ROOT)} 了")
    else:
        print(s)


if __name__ == "__main__":
    main()

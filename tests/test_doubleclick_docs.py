"""文档里“双击”后面只能是一个存在的文件：双击带不上参数。

12-23：部署说明写“双击 scripts\\pull_backup.bat install”，照做只拷了一次备份，“每天自动拉”并没有装上。
"""
import re
from pathlib import Path

import pytest

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "aigroup" / "__init__.py").exists())
EXT = r"\.(?:bat|cmd|vbs|ps1)"
# “双击”后面十来个字以内的一段反引号
TARGET = re.compile(r"双击[^`\n]{0,12}`([^`\n]*?" + EXT + r")`")
WITH_ARGS = re.compile(r"双击[^`\n]{0,12}`[^`\n]*?" + EXT + r"[ \t]+[^`\n]+`")


def docs():
    files = [ROOT / "README.md"]
    for d in ("docs", "deploy"):
        if (ROOT / d).is_dir():
            files += sorted((ROOT / d).rglob("*.md"))
    for p in files:
        if p.is_file() and not p.name.upper().startswith("CHANGELOG"):      # 更新记录是历史，不回头改
            yield p.relative_to(ROOT).as_posix(), p.read_text(encoding="utf-8", errors="replace")


def test_regex_catches_the_mistake():
    assert WITH_ARGS.search("电脑上双击 `scripts\\pull_backup.bat install`，以后每天自动拉")
    assert WITH_ARGS.search("要换就双击 **`scripts\\llm.bat wechat`**")
    assert not WITH_ARGS.search("双击 `scripts\\check.bat` 看哪一项是 ❌（或 `python run.py wechat check`）")
    assert TARGET.search("双击 **`start.vbs`**").group(1) == "start.vbs"


def test_no_doc_says_double_click_with_arguments():
    bad = [f"{rel}: {m.group(0)}" for rel, text in docs() for m in WITH_ARGS.finditer(text)]
    assert not bad, "双击带不上参数：给一个不用参数的文件，或者写成一条命令：\n" + "\n".join(bad)


def test_double_click_targets_exist():
    missing = []
    for rel, text in docs():
        for m in TARGET.finditer(text):
            if not (ROOT / m.group(1).replace("\\", "/")).is_file():
                missing.append(f"{rel}: {m.group(1)}")
    assert not missing, "文档让人双击的文件不存在：\n" + "\n".join(missing)


def test_backup_install_wrapper_passes_install():
    main = ROOT / "scripts" / "pull_backup.bat"
    if not main.is_file():
        pytest.skip("这个仓库不带从服务器拉备份的脚本")
    text = (ROOT / "scripts" / "pull_backup_install.bat").read_text(encoding="ascii")
    assert re.search(r'^call\s+"%~dp0pull_backup\.bat"\s+install\s*$', text, re.M)
    body = main.read_text(encoding="ascii")
    assert '"%~1"=="install"' in body and "schtasks /Create" in body

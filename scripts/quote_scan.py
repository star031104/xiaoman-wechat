"""43.0 原话扫描：仓库里有没有群里真出现过的话——一字不差的，和只改了一两个字的。

隐私扫描（privacy_scan.py）拦的是名字、外号、群号、钥匙；没带名字的原话它认不出来，得拿聊天库对着看。
要推到公开仓库的那一份，推之前跑一遍（发版闸门里也有这一步，找得到公开仓库就跑）。

    python scripts/quote_scan.py --db home/wechat/data/group.db --root ../xiaoman-wechat
    python scripts/quote_scan.py --db … --root … --show      # 连是哪一句一起列出来（只在自己机器上看，别贴出去）

对四样：群友打的字、群友发的图上认出来的字、群友分享的标题、她自己说过的话。
- 前三样有一句就不过；她自己说过的只列出来（多半是规则要认的那几个说法），加 --strict 才拦
- 去掉标点和空格，剩 MIN 个字以上的才算一句
- 谁都会说的话不算：三个以上的人说过，或者说过五次以上（“我也不知道啊”“早上好”）；一串“哈哈哈”“呜呜呜”也不算
- 差不多的：仓库里一句话和库里某一句像到 NEAR 以上（改了一两个字的）
- 确实是误报的行，行尾写 `quote: ok`
"""
from __future__ import annotations

import argparse
import difflib
import re
import sqlite3
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
MIN = 7                          # 去掉标点以后至少几个字
NEAR = 0.82                      # 像到多少算“差不多就是那句”
COMMON_PEOPLE, COMMON_TIMES = 3, 5
OK = "quote: ok"
SKIP_EXT = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".zip", ".whl", ".pyc", ".db", ".ttc", ".ttf", ".woff", ".woff2", ".pdf"}
KINDS = ("群友", "图上的字", "分享的标题", "她")
OWN_PAGE = ("aigroup/web/page.html", "aigroup/chat/settings.py")      # 小屋页面上的字：有人把小屋截图发到群里过，认出来的是仓库自己的字，不算
LINK = re.compile(r"https?://\S+")
SHARED = re.compile(r"\[分享[：:]([^\[\]]{4,120})\]")
ON_PIC = re.compile(r"「([^「」]{4,200})」")
_CUT = re.compile(r"[\"'“”‘’\[\]{}|<>`#]|,\s|:\s|\s/\s|\\n")          # 一行里分出一句一句：引号、yaml 的括号和逗号、“ / ”


def norm(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", str(s or "")).lower() if c.isalnum())


def said(db_path: str | Path) -> dict[str, dict]:
    """库里真出现过的话 → {去掉标点的一句: {kind, raw, people, times}}；谁都会说的不算。"""
    from aigroup.memory.facts import own_words
    con = sqlite3.connect(f"file:{Path(db_path).resolve().as_posix()}?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT user_id, role, content FROM qq_group_messages").fetchall()
        has_img = con.execute("SELECT 1 FROM sqlite_master WHERE name='qq_images'").fetchone()
        ocr = con.execute("SELECT ocr FROM qq_images WHERE ocr IS NOT NULL AND ocr!=''").fetchall() if has_img else []
    finally:
        con.close()
    out: dict[str, dict] = {}

    def add(kind: str, who, text: str):
        for piece in re.split(r"[\n\r]+|\s/\s", LINK.sub(" ", str(text or ""))):
            k = norm(piece)
            if len(k) < MIN or k.isascii() and len(k) < 2 * MIN or len(set(k)) < 3:      # 43.1 一串“哈哈哈”谁都会打
                continue
            x = out.setdefault(k, {"kind": kind, "raw": piece.strip(), "people": set(), "times": 0})
            x["people"].add(who)
            x["times"] += 1
            if KINDS.index(kind) < KINDS.index(x["kind"]):
                x["kind"] = kind                            # 她学了群友的话：算群友的
    for uid, role, content in rows:
        c = str(content or "")
        add("她" if role == "assistant" else "群友", uid, own_words(c))
        if role != "assistant":
            for t in SHARED.findall(c):
                add("分享的标题", uid, t)
            for t in ON_PIC.findall(c):
                add("图上的字", uid, t)
    for (t,) in ocr:
        add("图上的字", 0, t)
    return {k: x for k, x in out.items() if len(x["people"]) < COMMON_PEOPLE and x["times"] < COMMON_TIMES}


def files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=root, capture_output=True, text=True, check=True).stdout
        fs = [root / f for f in out.splitlines() if f.strip()]
    except (OSError, subprocess.CalledProcessError):
        fs = [p for p in root.rglob("*") if ".git" not in p.parts]
    return [f for f in fs if f.is_file() and f.suffix.lower() not in SKIP_EXT and f.name != ".privacy-words"]


class Finder:
    def __init__(self, lines: dict[str, dict]):
        self.lines = lines
        self.head = defaultdict(list)                       # 一句的头几个字 → 哪几句
        self.grams = defaultdict(list)                      # 两个字 → 哪几句（找“差不多的”）
        for k in lines:
            self.head[k[:MIN]].append(k)
            for g in {k[i:i + 2] for i in range(len(k) - 1)}:
                self.grams[g].append(k)

    def exact(self, line: str) -> list[str]:
        t, out = norm(line), []
        for i in range(len(t) - MIN + 1):
            out += [k for k in self.head.get(t[i:i + MIN], ()) if t.startswith(k, i)]
        return [k for k in dict.fromkeys(out) if not any(k != x and k in x for x in out)]      # 长的包着短的，只报长的

    def near(self, line: str) -> list[tuple[str, float]]:
        out = []
        for seg in _CUT.split(line):
            s = norm(seg)
            if len(s) < MIN + 1 or s.isascii():
                continue
            votes = Counter(k for g in {s[i:i + 2] for i in range(len(s) - 1)} for k in self.grams.get(g, ()))
            for k, n in votes.most_common(8):
                if n < 0.5 * (len(s) - 1) and n < 0.5 * (len(k) - 1):
                    break
                r = difflib.SequenceMatcher(None, s, k, autojunk=False).ratio()
                if r >= NEAR:
                    out.append((k, round(r, 2)))
                    break
        return out


def scan(root: Path, lines: dict[str, dict], paths: list[Path] | None = None, near: bool = True) -> list[dict]:
    """→ [{file, line, how: 一字不差 / 差不多, kind, raw, sim}]。"""
    fd, hits = Finder(lines), []
    for f in paths if paths is not None else files(root):
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if OK in line:
                continue
            line = LINK.sub(" ", line)
            got = fd.exact(line)
            hits += [{"file": f.relative_to(root).as_posix(), "line": i, "how": "一字不差", "kind": lines[k]["kind"],
                      "raw": lines[k]["raw"], "sim": 1.0} for k in got]
            if near:
                hits += [{"file": f.relative_to(root).as_posix(), "line": i, "how": "差不多", "kind": lines[k]["kind"],
                          "raw": lines[k]["raw"], "sim": r} for k, r in fd.near(line) if not any(k in g or g in k for g in got)]
    return [h for h in hits if not (h["kind"] == "图上的字" and h["file"] in OWN_PAGE)]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--show", action="store_true", help="连是哪一句一起列出来")
    ap.add_argument("--exact", action="store_true", help="只报一字不差的")
    ap.add_argument("--strict", action="store_true", help="她自己说过的话也拦")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    hits = scan(root, said(a.db), near=not a.exact)
    hits.sort(key=lambda h: (KINDS.index(h["kind"]), h["file"], h["line"]))
    for h in hits:
        print(f"{h['file']}:{h['line']}  {h['kind']}  {h['how']}" + (f"（{h['sim']}）" if h["sim"] < 1 else "")
              + (f"：{h['raw'][:60]}" if a.show else ""))
    n = Counter((h["kind"], h["how"]) for h in hits)
    print("原话扫描：" + "；".join(f"{k} {n[(k, '一字不差')]} 句一字不差、{n[(k, '差不多')]} 句差不多" for k in KINDS))
    return 1 if any(h["kind"] != "她" or a.strict for h in hits) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

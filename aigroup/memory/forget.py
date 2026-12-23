"""13.0 彻底忘掉一个人 / 一个群；35.0 把一个人的记录导出来。

42.1 起照 core/tables.py 的数据清单做，不再自己写名单：每张表哪一列是他、哪几格字里可能提到他，清单上都写着。
- forget_person：他说的话、发的图和文件、她记的关于他的事、她回他的话都删；笔记、日志、打分里他说的那几行、提到他的句子、
  他的原话（没带名字的也认，照他说过的话一句一句对）去掉；data/ 里的日志和复核、评测用的中间文件一起擦。别人自己说的话不动。
- export_person：删他的时候会整行删掉的那些，就是“关于他的记录”，两边永远对得上。
- forget_group：带群号的表全清；不带的照清单上写的条件。
- leftovers：删不到的地方（备份、人设、微信自己的聊天记录），照实说。
删完整理一遍库文件（secure_delete + VACUUM），删掉的字不会留在文件的空档里。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aigroup.core import chatlog
from aigroup.core.tables import KV_KEEP, MSG, PLAIN, TABLES, rule
from aigroup.memory.facts import own_words
from aigroup.memory.people import call_names

OWN_COLS = ("user_id", "uid", "target_uid", "subject_id", "speaker_id")       # 没登记的表：这几列是编号，按“整行是他的”办
PERSON_KEY = re.compile(r"(^|_)(uids?|user(_id)?s?|u[ab]?|by|who|about|subject(_id)?|speaker(_id)?s?|heard_by|target_uid|asker_uid)$")
# 一行字的开头：编号、日期、时间、项目符号；后面第一个冒号前是说话的人
LINE_HEAD = re.compile(r"^[\s\-·*•>]*(?:#?\d+\s+|\[[^\]\n]{0,24}\]\s*|(?:\d{4}-)?\d{1,2}-\d{1,2}[ T]+|\d{1,2}:\d{2}(?::\d{2})?\s+)*([^：:\n]{1,40}?)[：:]")
SENTENCE = re.compile(r"(?<=[。；;！!？?\n])")
WORK = ("mem_review", "replay_pairs", "tier_compare", "deep_eval", "vision_eval", "recall_eval.json", "memory_eval.json", "memory_questions.json",
        "memory_eval_runs.jsonl", "auto_label_cache.json", "auto_label_report.json")      # data/ 里复核、评测留下的中间文件
CUTS = re.compile(r"[^\n「」『』‹›“”\"\[\]【】|/：:]+")      # 找原话时，一段字按换行、引号、括号、冒号、斜杠切成一截一截
EDGE = " \t\r\u3000-·*•>#…。.，,、~～!！?？)）(（;；"      # 一截两头的符号不算
STOPS = re.escape(EDGE + "\n「」『』‹›“”\"[]【】|/：:")
START = re.compile(rf"(?:^|(?<=[{STOPS}]))[^{STOPS}]")   # 一句话可能从这儿起头
STOP = re.compile(rf"[{STOPS}]|$")
LINK = re.compile(r"https?://[^\s「」『』‹›“”\"\[\]【】|，。、）)》]{6,}")
QUOTED = re.compile(r"(\[回复[^「\]]*「)([^」]*)(」\])")
LOG_HEAD = re.compile(r"\d\d-\d\d \d\d:\d\d:\d\d ")
LOG_TEXT = re.compile(r"^\S+ \S+ \w+ aigroup\.(text|think)\b")


# ---------------- 从字里把一个人拿掉 ----------------
def pieces(text: str) -> set[str]:
    """一段话切成一截一截的，太短的不要（“我也想去”谁都会说）；网址不切，整条算一截（切开就只剩网站名了）。"""
    got = {m.group().strip(EDGE) for m in CUTS.finditer(LINK.sub("\n", text))}
    return {p for p in got if len(p) >= 12 or (len(p) >= 6 and sum("一" <= c <= "鿿" for c in p) >= 4)} | {u.rstrip(EDGE) for u in LINK.findall(text)}


class Eraser:
    """mine / others：他的、别人的名字。said / heard：他说过的、别人说过的话（整条消息）；两边都说过的不算他的。"""

    def __init__(self, uid: int, mine: list[str], others: list[str], said=(), heard=()):
        self.uid = int(uid)
        self.typed = {w for w in (own_words(x).strip(EDGE) for x in said) if w}
        self.words = {p for x in said for p in pieces(QUOTED.sub(" ", x))} - {p for x in heard for p in pieces(x)}
        self.index: dict[str, list[str]] = {}                    # 开头六个字 → 他这样开头的话（长的在前）
        for p in sorted(self.words, key=len, reverse=True):
            self.index.setdefault(p[:6], []).append(p)
        self.mine = {n.lower() for n in mine}
        guard = [o for o in others if any(n in o.lower() and n != o.lower() for n in self.mine)]      # 别人的长名字里含着他的短名字：先认长的
        words = sorted({*mine, *guard}, key=len, reverse=True)
        self.rx = re.compile("|".join(rf"(?<![A-Za-z0-9_]){re.escape(w)}(?![A-Za-z0-9_])" if w.isascii() else re.escape(w)
                                      for w in words), re.I) if words else None
        self.uid_rx = re.compile(rf"(?:profile|person|uid|user|qq|@)[:=_ ]{{0,2}}{self.uid}(?!\d)")

    def hits(self, s: str) -> bool:
        return bool(self.rx and any(m.group(0).lower() in self.mine for m in self.rx.finditer(s))) or bool(self.uid_rx.search(s))

    def said(self, line: str) -> bool:
        """这一行是他说的（“#12 [21:00] 小王：……”“- 小王：……”）。"""
        m = LINE_HEAD.match(line)
        return bool(m and self.hits(m.group(1)))

    def quote(self, s: str, i: int = 0) -> int:
        """s 从第 i 个字起是不是他的原话。是的话返回到哪儿为止，不是返回 0。
        短的（不到十个字）后面得断开才算；引用常常只带前几十个字，够十个字的开头也算。"""
        for w in self.index.get(s[i:i + 6], ()):
            e = i + len(w)
            if s.startswith(w, i) and (len(w) >= 10 or STOP.match(s, e)):
                return e
            cut = CUTS.match(s, i)
            p = cut.group().rstrip(EDGE) if cut else ""
            if len(p) >= 10 and w.startswith(p):
                return cut.end()
        return 0

    def _dots(self, ln: str) -> str:
        out, at = [], 0
        for m in START.finditer(ln):
            e = self.quote(ln, m.start()) if m.start() >= at else 0
            if e:
                out.append(ln[at:m.start()])
                at = e
        return re.sub(r"…(?:\s*…)+", "…", "…".join([*out, ln[at:]])) if out else ln

    def unsay(self, s: str) -> str:
        """没带他名字的地方，他的原话换成“…”；一行里只剩这个的，整行去掉。"""
        if not self.words or not s:
            return s
        out, hit = [], False
        for ln in s.split("\n"):
            new = self._dots(ln)
            hit = hit or new != ln
            if new == ln or re.sub(r"[\s\d\-·*•#….:：\[\]()（）‹›「」“”\"/|]", "", new):
                out.append(new)
        return "\n".join(out) if hit else s

    def quotes(self, raw: str) -> str:
        """一格里是一串原话（例句，常常是前后几条连成一句）：他说过的、里面夹着他的话的，整句去掉。"""
        def his(x) -> bool:
            return isinstance(x, str) and (x.strip(EDGE) in self.typed or self.hits(x) or self.unsay(x) != x)

        def go(v):
            return [go(x) for x in v if not his(x)] if isinstance(v, list) else v
        try:
            v = json.loads(raw)
        except ValueError:
            return raw
        new = go(v)
        return raw if new == v else json.dumps(new, ensure_ascii=False)

    def text(self, s: str) -> str:
        """一段字：他说的那几行整行去掉，别处提到他的句子、他的原话去掉。没有他就原样。"""
        return self.unsay(self._unname(s))

    def _unname(self, s: str) -> str:
        if not s or not self.hits(s):
            return s
        out = []
        for ln in s.split("\n"):
            if self.hits(ln):
                ln = " / ".join(p for p in ln.split(" / ") if not self.said(p))
                ln = "".join(p for p in SENTENCE.split(ln) if not self.hits(p))
                if not re.sub(r"[\s\-·*•#]", "", ln):
                    continue                                 # 整行都是他的：这一行不要了
            out.append(ln)
        return "\n".join(out)

    def _is(self, v, key: str = "") -> bool:
        """这个数 / 这个词就是他。数字只在看着像人的键下面才算（消息编号也可能长得和他的编号一样）。"""
        if isinstance(v, str):
            return v.strip().lower() in self.mine or bool(v == str(self.uid) and PERSON_KEY.search(key))
        return isinstance(v, int) and not isinstance(v, bool) and v == self.uid and bool(PERSON_KEY.search(key))

    def about(self, v, key: str = "") -> bool:
        """这一项整个是他的：{"uid": 他, …}、{"who": "小王", …}、["小王", 12]、[编号, 时间, 他, "原话"]。"""
        if isinstance(v, dict):
            return any(self._is(x, str(k)) for k, x in v.items())
        if isinstance(v, list):
            words = any(isinstance(x, str) for x in v)
            return len(v) > 1 and not all(isinstance(x, str) for x in v) and any(self._is(x) or (words and x == self.uid) for x in v)
        return self._is(v, key)

    def key(self, k: str) -> bool:
        return str(self.uid) in re.split(r"\D+", k) if re.fullmatch(r"[\d\-_,:]+", k) else self.hits(k)

    def value(self, v, key: str = ""):
        """JSON 里的一个值：他的那几项去掉，剩下的字走 text。"""
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, list):
            out = []
            for x in v:
                if self.about(x, key):
                    continue
                y = self.value(x, key)
                if not _empty(y) or _empty(x):               # 整条都是他的话 / 都在说他：这一项也去掉
                    out.append(y)
            return out
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if self.key(str(k)) or (isinstance(x, (dict, list)) and self.about(x, str(k))):
                    continue
                out[k] = None if self._is(x, str(k)) else self.value(x, str(k))
            return out
        return v

    def cell(self, raw: str) -> str:
        """表里的一格：JSON 就按结构走，不是（或者截断了）就当一段字。整格都是他的返回空。"""
        if raw[:1] in "[{":
            try:
                v = json.loads(raw)
            except ValueError:
                return self.text(raw)
            if isinstance(v, dict) and self.about(v):
                return ""
            new = self.value(v)
            return raw if new == v else "" if _empty(new) else json.dumps(new, ensure_ascii=False)
        return self.text(raw)


def _empty(v) -> bool:
    """里面一个字都没有（只剩数字、编号也算没有）。"""
    if isinstance(v, (dict, list)):
        return all(_empty(x) for x in (v.values() if isinstance(v, dict) else v))
    return not (isinstance(v, str) and v.strip())


# ---------------- 库 ----------------
def _tables(db) -> dict[str, dict[str, str]]:
    """库里真有的表 → {列: 类型}。"""
    names = [r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    return {t: {r[1]: str(r[2] or "").upper() for r in db.conn.execute(f"PRAGMA table_info({t})")} for t in names}


def _names(db, uid: int, keep=()) -> tuple[list[str], list[str]]:
    """（他用过的名字、外号、称呼，别人的）。和别人重名的、她自己的名字、太短的不算——宁可少抹也别抹错人。"""
    got: dict[int, set] = {}

    def add(u, *names):
        got.setdefault(int(u), set()).update(str(n).strip() for n in names if n)
    t = _tables(db)
    if "qq_people" in t:
        col = {c: (c if c in t["qq_people"] else "''") for c in ("name", "aliases", "profile")}
        for r in db.conn.execute(f"SELECT user_id, {col['name']}, {col['aliases']}, {col['profile']} FROM qq_people"):
            try:
                call = json.loads(r[3] or "{}").get("称呼")
            except (ValueError, AttributeError):
                call = ""
            add(r[0], r[1], *re.split(r"[,，、/\s]+", str(r[2] or "")), *(w.strip("“”\"' ") for w in call_names(call)))
    if MSG in t:
        for u, n in db.conn.execute(f"SELECT DISTINCT user_id, name FROM {MSG} WHERE role='user'"):
            add(u, n)
    others = {n for u, s in got.items() if u != uid for n in s} | {str(k) for k in keep}
    ok = [n for n in got.get(uid, ()) if len(n) >= 2 and n not in others and not (n.isdigit() and len(n) < 5)]
    return ok, [n for n in others if len(n) >= 2]


def _said(db, t: dict, col: str, who: int) -> tuple[list[str], list[str]]:
    """（他 / 这个群说过的话，别人 / 别的群说过的话）：没带名字的地方靠它认。"""
    if MSG not in t:
        return [], []
    rows = db.conn.execute(f"SELECT {col}=?, content FROM {MSG}" + (" WHERE role='user'" if col == "user_id" else ""), (who,)).fetchall()
    return [str(r[1]) for r in rows if r[0]], [str(r[1]) for r in rows if not r[0]]


def _where(t: str, cols: dict, uid: int, names: list[str], mids: str) -> tuple[str, list]:
    """这张表里哪几行整行是他的。"""
    r = rule(t)
    own = [c for c in (r.own if t in TABLES else OWN_COLS) if c in cols]
    parts, args = [f"{c}=?" for c in own], [uid] * len(own)
    for c in r.asked:
        if c in cols and names:
            parts.append(f"{c} IN ({','.join('?' * len(names))})")
            args += names
    if r.via in cols and mids:
        parts.append(f"{r.via} IN ({mids})")
        args.append(uid)
    if r.among in cols:
        parts.append(f"',' || {r.among} || ',' LIKE ?")
        args.append(f"%,{uid},%")
    return " OR ".join(parts), args


def _mids(t: dict) -> str:
    return f"SELECT id FROM {MSG} WHERE user_id=? AND role='user'" if MSG in t else ""


def _trim(db, t: str, cols: dict, uid: int, n: dict):
    """名单列把他拿掉（JSON 或逗号隔开的都认）；only 的拿掉以后没人了，整行删，还有别人的话留着行、例句清空——
    例句是前后几条连成的，他的短句混在里面认不出来，往后再攒。"""
    r = rule(t)
    for c in (*r.only, *r.trim):
        if c not in cols:
            continue
        for rid, raw in db.conn.execute(f"SELECT rowid, {c} FROM {t} WHERE {c} LIKE ?", (f"%{uid}%",)).fetchall():
            js = str(raw).startswith("[")
            ids = [int(x) for x in re.findall(r"\d+", str(raw))]
            left = [x for x in ids if x != uid]
            if len(left) == len(ids):
                continue
            if not left and c in r.only:
                db.conn.execute(f"DELETE FROM {t} WHERE rowid=?", (rid,))
            else:
                more = "".join(f", {x}='[]'" for x in r.said if x in cols and c in r.only)
                db.conn.execute(f"UPDATE {t} SET {c}=?{more} WHERE rowid=?", (json.dumps(left) if js else ",".join(map(str, left)), rid))
            n[t] = n.get(t, 0) + 1


def _scrub(db, t: str, cols: dict, er: Eraser, n: dict):
    r = rule(t)
    skip = {*r.own, *r.asked, *r.only, *r.trim, *r.blank, *r.other, r.via, r.among}
    text = [c for c, ty in cols.items() if ("TEXT" in ty or not ty) and c not in skip and (c in r.cut or c in r.words or c in r.said or c not in PLAIN)]
    if not text:
        return
    where = f"NOT ({r.theirs})" if r.theirs and r.theirs.partition("=")[0] in cols else "1"
    for row in db.conn.execute(f"SELECT rowid AS _r, {', '.join(text)} FROM {t} WHERE {where}").fetchall():
        new, dead = {}, False
        for c in text:
            old = row[c]
            if not isinstance(old, str) or not old:
                continue
            v = er.cell(er.quotes(old) if c in r.said else old)
            if v != old:
                new[c] = v
                dead = dead or (c in r.cut and not v)
        if dead:
            db.conn.execute(f"DELETE FROM {t} WHERE rowid=?", (row["_r"],))
        elif new:
            try:
                db.conn.execute(f"UPDATE {t} SET {', '.join(f'{c}=?' for c in new)} WHERE rowid=?", (*new.values(), row["_r"]))
            except sqlite3.IntegrityError:                    # 去掉那几句以后和别的行撞成一样的了
                db.conn.execute(f"DELETE FROM {t} WHERE rowid=?", (row["_r"],))
        if dead or new:
            n[t] = n.get(t, 0) + 1


def _scrub_kv(db, er: Eraser, n: dict):
    k = 0
    token = re.compile(rf"(^|_){er.uid}($|_)")
    for key, raw in db.conn.execute("SELECT k, v FROM kv").fetchall():
        if key.startswith(KV_KEEP):
            continue
        if token.search(key) or er.hits(key):
            db.conn.execute("DELETE FROM kv WHERE k=?", (key,))
            k += 1
        elif raw:
            try:
                old = json.loads(raw)
            except ValueError:
                continue
            new = er.value(old)
            if new != old:
                if _empty(new) and not _empty(old):
                    db.conn.execute("DELETE FROM kv WHERE k=?", (key,))
                else:
                    db.conn.execute("UPDATE kv SET v=? WHERE k=?", (json.dumps(new, ensure_ascii=False), key))
                k += 1
    n["kv"] = k


def _her_lines(db, t: dict, uid: int, er: Eraser):
    """她回他的话、她说的话里提到他的句子：她自己也不该留着。整条都没了的换成一句“[这条删掉了]”——
    消息编号留着，不然接上微信补消息时会当成没见过的，又补回来。"""
    to_him: set[str] = set()
    if "qq_reply_effect" in t:
        for (ids,) in db.conn.execute("SELECT her_ids FROM qq_reply_effect WHERE target_uid=?", (uid,)).fetchall():
            to_him |= set(re.findall(r"-?\d+", ids or ""))
        db.conn.execute("UPDATE qq_reply_effect SET text='' WHERE target_uid=?", (uid,))
    if "qq_actions" in t and to_him:
        for rid, mid in db.conn.execute("SELECT id, mid FROM qq_actions WHERE mid!='' AND text!=''").fetchall():
            if str(mid) in to_him:
                db.conn.execute("UPDATE qq_actions SET text='' WHERE id=?", (rid,))
    for rid, mid, text in db.conn.execute(f"SELECT id, qq_msg_id, content FROM {MSG} WHERE role='assistant'").fetchall():
        new = "" if str(mid) in to_him else er.text(text)
        if new != text:
            chatlog.rewrite(db, rid, new or chatlog.ERASED)
            if "qq_embed" in t:
                db.conn.execute("DELETE FROM qq_embed WHERE msg_id=?", (rid,))


def _unquote(db, uid: int, er: Eraser):
    """别人引用他的话时带的那几个字（“[回复别人的「……」]”）：人家自己的话留着，引用的部分抹掉。"""
    his = {r[0] for r in db.conn.execute(f"SELECT qq_msg_id FROM {MSG} WHERE user_id=? AND role='user' AND qq_msg_id IS NOT NULL", (uid,))}
    for r in db.conn.execute(f"SELECT id, content, reply_to FROM {MSG} WHERE content LIKE '%[回复%'").fetchall():
        new = QUOTED.sub(lambda m, ref=r["reply_to"]: f"{m[1]}…{m[3]}" if ref in his or er.unsay(m[2]) != m[2] else m[0], r["content"], count=1)
        if new != r["content"]:
            chatlog.rewrite(db, r["id"], new)


def _data(db) -> Path | None:
    """她的 data/ 文件夹（库文件所在的地方）。"""
    p = getattr(db, "path", None)
    return Path(p).resolve().parent if p else None


def _stickers(db, dead: list[str]):
    data = _data(db)
    for p in dead:
        if data and p:
            (data / "stickers" / Path(p).name).unlink(missing_ok=True)


def _compact(db):
    """删掉的内容别留在文件里：整理库、把 wal 清空。正好有别的语句在跑就等一下再试；一直不行也没关系，secure_delete 已经把删掉的页抹成零了。"""
    for _ in range(5):
        try:
            db.conn.commit()
            db.conn.execute("VACUUM")
            db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            return
        except sqlite3.OperationalError:
            time.sleep(0.3)


# ---------------- 日志和中间文件 ----------------
def _work_files(data: Path) -> list[Path]:
    got = [f for name in WORK for f in ([data / name] if (data / name).is_file() else sorted((data / name).rglob("*")))]
    return [f for f in got if f.suffix in (".json", ".jsonl", ".txt")]


def _scrub_files(db, er: Eraser) -> tuple[int, list[str]]:
    """（擦了几个，没权限擦的是哪几个）。服务常常用 root 跑，日志归 root：换个人在命令行里删，就擦不动它写的日志。"""
    data, n, bad = _data(db), 0, []
    if data:
        for f in _work_files(data):
            try:
                raw = f.read_text(encoding="utf-8")
                old = json.loads(raw) if f.suffix == ".json" else raw
                new = er.value(old) if f.suffix == ".json" else er.text(old)
                if new == old:
                    continue
                f.write_text(json.dumps(new, ensure_ascii=False) if f.suffix == ".json" else new, encoding="utf-8")
            except (OSError, ValueError):                     # 坏掉的、读不了的：整个删，别留着
                if not _remove(f):
                    bad.append(str(f.relative_to(data)))
                    continue
            n += 1
        for f in sorted((data / "logs").glob("*.log*")):
            k = _scrub_log(f, er)
            n += k > 0
            bad += [str(f.relative_to(data))] if k < 0 else []
    return n, bad


def _remove(f: Path) -> bool:
    try:
        f.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _scrub_log(path: Path, er: Eraser | None = None) -> int:
    """日志：提到他的、带着他原话的去掉；写聊天正文的那几类（aigroup.text、aigroup.think）分不清是谁的话，一起去掉。
    正在写的那份原地改（写日志的是追加模式，改完接着往后写）。返回 1 改了、0 没有要改的、-1 没权限改。"""
    hs = [h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler) and Path(h.baseFilename).resolve() == path]
    for h in hs:
        h.acquire()
    try:
        with open(path, "r+", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
            kept, drop = [], False
            for x in lines:
                his = bool(er and (er.hits(x) or er.unsay(x) != x))
                if LOG_HEAD.match(x):                        # 一条日志可能有好几行：后面几行跟着开头那行走
                    drop = his or bool(LOG_TEXT.search(x))
                if not drop and not his:
                    kept.append(x)
            if len(kept) == len(lines):
                return 0
            f.seek(0)
            f.writelines(kept)
            f.truncate()
        return 1
    except OSError:
        return -1
    finally:
        for h in hs:
            h.release()


# ---------------- 三件事：删一个人、导出一个人、删一个群 ----------------
def forget_person(db, uid: int, keep=()) -> dict:
    """keep：她自己的名字（和他重名时别把她抹掉）。返回每张表动了几行。"""
    uid, t, n = int(uid), _tables(db), {}
    names, others = _names(db, uid, keep)
    er, mids = Eraser(uid, names, others, *_said(db, t, "user_id", uid)), _mids(t)
    db.conn.execute("PRAGMA secure_delete=ON").fetchall()
    if MSG in t:
        _unquote(db, uid, er)
        _her_lines(db, t, uid, er)
    pics = [r[0] for r in db.conn.execute("SELECT path FROM qq_stickers WHERE path!=''")] if "qq_stickers" in t else []
    for name in sorted(t, key=lambda x: x == MSG):                                       # 聊天记录最后删：别的表要靠它认“哪条是他说的”
        if name == "kv":
            continue
        where, args = _where(name, t[name], uid, names, mids if name != MSG else "")
        if where:
            n[name] = int(db.conn.execute(f"DELETE FROM {name} WHERE {where}", args).rowcount or 0)
        for c in rule(name).blank:
            if c in t[name]:
                num = "INT" in t[name][c]
                hit = [uid] if num else names
                if hit:
                    db.conn.execute(f"UPDATE {name} SET {c}={'NULL' if num else repr('')} WHERE {c} IN ({','.join('?' * len(hit))})", hit)
        _trim(db, name, t[name], uid, n)
        _scrub(db, name, t[name], er, n)
    if "kv" in t:
        _scrub_kv(db, er, n)
    chatlog.note_wiped(db, uid, time.time())
    if pics:
        left = {r[0] for r in db.conn.execute("SELECT path FROM qq_stickers WHERE path!=''")}
        _stickers(db, [p for p in pics if p not in left])
    db.conn.commit()
    files, bad = _scrub_files(db, er)
    if files:
        n["文件"] = files
    if bad:
        n["没擦掉的文件"] = bad
    _compact(db)
    return n


def count_person(db, uid: int) -> dict:
    """关于他的记录一共多少：每张表整行是他的有几行。"""
    uid, t = int(uid), _tables(db)
    names, _ = _names(db, uid)
    out = {}
    for name, cols in t.items():
        where, args = _where(name, cols, uid, names, _mids(t) if name != MSG else "")
        if where and rule(name).among == "":
            out[name] = int(db.conn.execute(f"SELECT COUNT(*) FROM {name} WHERE {where}", args).fetchone()[0])
    return out


def export_person(db, uid: int) -> dict:
    """35.0 把关于一个人的记录导出来（给本人看 / 留底）：删他的时候会整行删掉的那些。
    几个人的话混在一起的（聊天摘要）不给：里面有别人说的。"""
    uid, t = int(uid), _tables(db)
    names, _ = _names(db, uid)
    out: dict = {"user_id": uid, "names": names}
    for name, cols in sorted(t.items()):
        where, args = _where(name, cols, uid, names, _mids(t) if name != MSG else "")
        if not where or rule(name).among:
            continue
        keep = [c for c, ty in cols.items() if "BLOB" not in ty]
        key = "messages" if name == MSG else name.removeprefix("qq_")
        if keep and name != "qq_embed":
            out[key] = [dict(r) for r in db.conn.execute(f"SELECT {', '.join(keep)} FROM {name} WHERE {where} ORDER BY rowid", args).fetchall()]
    token = re.compile(rf"(^|_){uid}($|_)")
    out["notes"] = {k: json.loads(v) for k, v in db.conn.execute("SELECT k, v FROM kv").fetchall() if token.search(k)} if "kv" in t else {}
    return out


GONE = object()


def _ungroup(v, gid: int):
    """几个群合着记的一个值：这个群的那几项去掉（{"gid": 群, …}、{"群": …}、"群:话题"）。整个都是它的返回 GONE。"""
    def its(x) -> bool:
        return isinstance(x, str) and bool(re.fullmatch(rf"g?{gid}([-_:：|/].*)?", x, re.S))
    if isinstance(v, dict):
        if any(k in ("gid", "group_id", "group") and x in (gid, str(gid)) for k, x in v.items()):
            return GONE
        new = {k: _ungroup(x, gid) for k, x in v.items() if not its(str(k))}
        return {k: x for k, x in new.items() if x is not GONE}
    if isinstance(v, list):
        return [y for y in (_ungroup(x, gid) for x in v) if y is not GONE]
    return GONE if its(v) else v


def forget_group(db, gid: int) -> dict:
    gid, t, n = int(gid), _tables(db), {}
    er = Eraser(gid, [], [], *_said(db, t, "group_id", gid))
    er.uid_rx = re.compile(rf"(?<!\d){gid}(?!\d)")                                        # 日志里写着这个群号的行
    db.conn.execute("PRAGMA secure_delete=ON").fetchall()

    def run(name: str, where: str):
        n[name] = n.get(name, 0) + int(db.conn.execute(f"DELETE FROM {name} WHERE {where}", {"g": gid} if ":g" in where else {}).rowcount or 0)
    todo = {name: rule(name).group.partition(" ") for name in t}
    for name, cols in t.items():                                                          # 自己不带群号、要靠别的表认的：先删
        how, _, cond = todo[name]
        if how == "first":
            run(name, cond)
        elif "group_id" not in cols and rule(name).via:
            run(name, f"{rule(name).via} IN (SELECT id FROM {MSG} WHERE group_id=:g)")
        elif how == "list":
            for rid, raw, p in db.conn.execute(f"SELECT rowid, {cond}, path FROM {name} WHERE {cond} LIKE ?", (f"%{gid}%",)).fetchall():
                ids = json.loads(raw or "[]")
                if gid not in ids:
                    continue
                if len(ids) == 1:
                    run(name, f"rowid={int(rid)}")
                    _stickers(db, [p])
                else:
                    db.conn.execute(f"UPDATE {name} SET {cond}=? WHERE rowid=?", (json.dumps([x for x in ids if x != gid]), rid))
    for name, cols in t.items():
        if "group_id" in cols:
            run(name, "group_id=:g")
    k = 0
    for key, raw in db.conn.execute("SELECT k, v FROM kv").fetchall() if "kv" in t else []:
        mine = bool(re.search(rf"_g?{gid}($|_|-)", key))
        if key.startswith(("qq_wiped", "web_overrides", "persona_versions")) and not mine:
            continue
        try:
            old = json.loads(raw)
        except (TypeError, ValueError):
            old = raw
        new = GONE if mine else _ungroup(old, gid)
        new = er.value(new) if new is not GONE else GONE                                   # 这个群里说过的话，在别处留着的也去掉
        if new is GONE or (new != old and _empty(new) and not _empty(old)):
            db.conn.execute("DELETE FROM kv WHERE k=?", (key,))
        elif new != old:
            db.conn.execute("UPDATE kv SET v=? WHERE k=?", (json.dumps(new, ensure_ascii=False), key))
        k += new is GONE or new != old
    n["kv"] = k
    for name in sorted(t, key=lambda x: x != "qq_people"):                                # 只在这个群出现过的人；没有哪一轮在用的底稿
        how, _, cond = todo[name]
        if how == "last":
            run(name, cond)
        if name not in ("kv", MSG):
            _scrub(db, name, t[name], er, {})
    chatlog.note_wiped(db, f"g{gid}", time.time())
    db.conn.commit()
    data = _data(db)
    if data:                                                                              # 中间文件和日志分不清是哪个群的：全清
        bad = [str(f.relative_to(data)) for f in _work_files(data) if not _remove(f)]
        bad += [str(f.relative_to(data)) for f in sorted((data / "logs").glob("*.log*")) if _scrub_log(f, er) < 0]
        if bad:
            n["没擦掉的文件"] = bad
    _compact(db)
    return n


def drop_old(db, ts: float) -> int:
    """keep_days：早于 ts 的原始消息清掉，挂在它们上面的图、文件、文章、向量一起清（记的事和画像不受影响）。返回清了几条消息。"""
    for name, cols in _tables(db).items():
        if rule(name).via in cols and name != "qq_facts":
            db.conn.execute(f"DELETE FROM {name} WHERE {rule(name).via} IN (SELECT id FROM {MSG} WHERE ts<?)", (ts,))
    return chatlog.drop_before(db, ts)


# ---------------- 删不到的，照实说 ----------------
def leftovers(db, got: dict | None = None) -> list[str]:
    """给管理的人看的：删完以后，这台机器上还有哪里可能有他。got：刚才那次删除返回的。"""
    data, out = _data(db) or Path("/nonexistent"), []
    bad = (got or {}).get("没擦掉的文件") or []
    if bad:
        out.append(f"没权限改的文件 {len(bad)} 个（data/ 里的 {'、'.join(bad[:6])}）：换成跑服务的那个用户再删一次，或者手动删")
    daily, before = sorted((data / "backup").glob("group-*.db")), [p for p in sorted((data / "backup").glob("*.db")) if not p.name.startswith("group-")]
    if daily:
        out.append(f"每天的自动备份 {len(daily)} 份（data/backup，三天后自己清掉）")
    if before:
        out.append(f"复核、升级前留的备份 {len(before)} 份（data/backup；复核前的留最近 14 份，其余的要手动删）")
    out.append("你另存的备份：服务器上每天打的包、拷到电脑上的那份（要手动删；拿旧备份恢复以后，得再删一次）")
    out.append("你自己写的人设、配置、种子文件里写到他的地方")
    if (data / "vision_eval" / "imgs").is_dir():
        out.append("data/vision_eval 里评测用的图（看不出是谁发的）")
    out.append("微信自己的聊天记录（不归她管）")
    return out

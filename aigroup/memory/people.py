"""群里的人：每个群友的计数、画像（按群分开）、别名（真名 / 外号）、群成员列表。

- qq_people：跨群按 QQ 号的计数、最新一份画像、别名（小屋看的是这一份）
- qq_profiles：她在每个群里对这个人的了解（在 A 群知道的事不会在 B 群说）
- 画像怎么写在 memory/digest.py；画像怎么放进提示词在 chat/prompt.py 的 roster()
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from aigroup.core.safety import clean_name

log = logging.getLogger("aigroup.group")


# 12.1 画像写得更细：每个字段最多多少字、记得几件事（以前是 100 字、6 件）
PROFILE_CHARS = 160
IMPRESSION_CHARS = 50
PROFILE_MEMORIES = 8
MEMORY_CHARS = 80

WORKS_CHARS = 400              # 45.0 “作品”一栏带网址，比别的长

PROFILE_FIELDS = ["称呼", "性格", "说话风格", "口头禅", "兴趣", "作品", "看法", "近况", "群里关系", "和你", "怎么聊", "他的反应", "在意",
                  "别碰", "记得的事"]      # 14.0 加了“他的反应”（他的 if-then）和“在意”（他在群里图什么）


def field_chars(k: str) -> int:
    """画像里这一栏最多存多少字。"""
    return IMPRESSION_CHARS if k == "印象" else WORKS_CHARS if k == "作品" else PROFILE_CHARS


# ---------------- 45.0 自己做的东西：画像“作品”一栏，写成“名字（说明 网址）；名字（网址、网址）” ----------------
SITE_RX = re.compile(r"(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[\w.\-]+)*)/?", re.I)
HOMEMADE_RX = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:pages\.dev|github\.io|vercel\.app|netlify\.app|workers\.dev|streamlit\.app|hf\.space)(?:/|$)")


def _site(url) -> str:
    """网址 → 比较用的样子：不带 https://、www.、问号后面的。"""
    return re.sub(r"^www\.", "", re.sub(r"^https?://", "", str(url or "").strip().lower())).split("?")[0].split("#")[0].rstrip("/")


def works(v) -> list[tuple[str, str]]:
    """“作品”一栏 → [(名字, 网址)]；一样东西几个网址就几行，没写网址的网址是空的。"""
    out = []
    for part in re.split(r"[；;\n]", str(v or "")):
        name = re.split(r"[（(：:]", part.strip())[0].strip()
        urls = [_site(u) for u in SITE_RX.findall(part)]
        out += [(name or u, u) for u in urls or ([""] if name else [])]
    return out


def whose(made: dict, url: str) -> tuple[int, str] | None:
    """这个网址是谁做的、叫什么。made：{群友编号: “作品”一栏}。写到仓库主人（github.com/某人）的，他名下的仓库都算；几条都对得上取最细的。"""
    s, best = _site(url), None
    for uid, v in made.items():
        for name, u in works(v):
            if u and (s == u or s.startswith(u + "/")) and (best is None or len(u) > best[0]):
                best = (len(u), int(uid), name)
    return best[1:] if best else None


def homemade(url: str) -> bool:
    """像是个人搭的站（pages.dev、github.io 这些）：没登记是谁做的，也别去网上查作者。"""
    return bool(HOMEMADE_RX.match(_site(url)))


def made_line(v) -> str:
    """给她看的那一行：去掉网址，只留名字和说明。"""
    t = re.sub(r"[、，,\s]*" + SITE_RX.pattern, "", str(v or ""), flags=re.I)
    return _cut(re.sub(r"[（(][、，,\s]*[）)]", "", t).strip("；; "), FIELD_CHARS)


def familiarity(msgs: int, mentions: int) -> str:
    """她和这个人有多熟：主要看他找她的次数，其次看他在群里多活跃。"""
    score = 3 * int(mentions or 0) + min(int(msgs or 0), 300) / 10
    return "很熟" if score >= 40 else "挺熟" if score >= 12 else "刚认识"


def active_time(hours: list[int]) -> str:
    """从 24 小时的发言分布看他什么时候常出现。"""
    if not hours or sum(hours) < 15:
        return ""
    buckets = {"早上": range(6, 11), "中午": range(11, 14), "下午": range(14, 18), "晚上": range(18, 23),
               "深夜": [23, 0, 1, 2, 3, 4, 5]}
    tot = sum(hours)
    top = max(buckets, key=lambda k: sum(hours[h] for h in buckets[k]))
    share = sum(hours[h] for h in buckets[top]) / tot
    return f"常在{top}出现" if share >= 0.4 else ""


FIELD_CHARS = 160      # 28.0 画像里每一项最多多少字（口头禅、兴趣、说话风格常常一项就三四百字）
PERSON_CHARS = 800     # 28.0 一个人的画像最多多少字（以前 3 个人就 6000 字，占 system 三分之一多）（33.0 1300 → 800：人设里已经写了三个人）


def _cut(v, n: int = FIELD_CHARS) -> str:
    v = str(v)
    if len(v) <= n:
        return v
    head = v[:n]
    k = max(head.rfind("；"), head.rfind("、"), head.rfind("，"), head.rfind("/"))
    return (head[:k] if k > n // 2 else head).rstrip("；、，/ ") + "…"


DATED = re.compile(r"\s*(\d{4}-)?\d{1,2}[-/月]\d{1,2}")


def _cut_recent(v, n: int) -> str:
    """“近况”“和你”是按日子一条条往后记的，“；”隔开：留开头那句总的，再从最近的往回留，放不下的用“…”带过。
    （_cut 是从头留，最近的几件正好被截掉。）"""
    v = str(v or "").strip()
    parts = [x.strip() for x in re.split(r"[；;]", v) if x.strip()]
    if len(v) <= n or len(parts) < 2:
        return _cut(v, n)
    head = "" if DATED.match(parts[0]) else _cut(parts[0], n // 2)
    rest = parts[1:] if head else parts
    keep: list[str] = []
    room = n - len(head) - 2
    for x in reversed(rest):
        if len(x) + 1 > room:
            break
        keep.insert(0, x)
        room -= len(x) + 1
    if not keep:                                      # 最近那一条本身就放不下：截短它，不退回去给旧的
        keep = [_cut(rest[-1], max(20, room))]
    return "；".join([x for x in (head, "…" if len(keep) < len(rest) else "") if x] + keep)


LEAN = {"印象": 45, "近况": 90, "和你": 80}             # 43.1 瘦身版每一项最多多少字（别碰照旧 240：少写一条就可能踩到）


def profile_line(name: str, prof: dict, fam: str, when: str, owner_note: str = "",
                 cap: int = PERSON_CHARS, lean: bool = False) -> str:
    """一个人的画像拼成一行，给提示词用。28.0：每项、每个人都有上限；称呼、别碰、熟悉度一定留着。
    lean（43.1，瘦身版）：近况、和你留最近的；称呼只写一个（别的叫法名字后面已经有了）；别碰不减。"""
    p = dict(prof or {})
    if lean:
        for k, n in LEAN.items():
            if p.get(k):
                p[k] = (_cut_recent if k != "印象" else _cut)(p[k], n)
        if call_names(p.get("称呼")):
            p["称呼"] = call_names(p["称呼"])[0]
    bits: list[tuple[bool, str]] = []                 # (一定要留, 内容)
    if owner_note:
        bits.append((True, owner_note))
    if p.get("印象"):
        bits.append((True, _cut(p["印象"])))
    if p.get("作品"):
        bits.append((True, "自己做的：" + made_line(p["作品"])))
    for k in ("称呼", "性格", "说话风格", "口头禅", "兴趣", "看法", "近况", "群里关系", "和你", "怎么聊", "他的反应", "在意"):
        if p.get(k):
            bits.append((k in ("称呼", "近况", "和你"), f"{k}：{_cut(p[k])}"))
    if p.get("记得的事"):
        v = p["记得的事"]
        mem = "；".join(_cut(x, 60) for x in v[:PROFILE_MEMORIES]) if isinstance(v, list) else _cut(v, 300)
        bits.append((False, "记得：" + _cut(mem, 360)))
    if p.get("别碰"):
        bits.append((True, f"别碰：{_cut(p['别碰'], 240)}"))
    bits.append((True, f"熟悉度：{fam}" + (f"，{when}" if when else "")))
    room = cap - sum(len(t) + 1 for must, t in bits if must)
    keep = []
    for must, t in bits:
        if must:
            keep.append(t)
        elif len(t) + 1 <= room:
            keep.append(t)
            room -= len(t) + 1
    return f"- {name}：" + "；".join(keep)


PROFILE_KEYS = ["印象"] + PROFILE_FIELDS   # 小屋里能改的画像字段

SCHEMA = """
CREATE TABLE IF NOT EXISTS qq_people (     -- 群友（跨群按 QQ 号）：计数、最新一份画像（只给小屋看）
    user_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    msgs INTEGER NOT NULL DEFAULT 0,
    last_seen REAL
);
CREATE TABLE IF NOT EXISTS qq_profiles (   -- 2.0：她心里每个人的样子，按群分开（在 A 群知道的事不会在 B 群说）
    user_id INTEGER NOT NULL,
    group_id INTEGER NOT NULL,
    profile TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    msgs INTEGER NOT NULL DEFAULT 0,
    since_update INTEGER NOT NULL DEFAULT 0,
    last_seen REAL,
    updated REAL,
    PRIMARY KEY (user_id, group_id)
);
"""
PEOPLE_COLUMNS = {
    "profile": "TEXT NOT NULL DEFAULT ''",
    "mentions": "INTEGER NOT NULL DEFAULT 0",     # 这个人找她（@她、回复她、叫她、戳她）的次数
    "hours": "TEXT NOT NULL DEFAULT ''",          # 24 个小时各说了多少句（JSON 列表）
    "since_update": "INTEGER NOT NULL DEFAULT 0",
    "updated": "REAL",
    "aliases": "TEXT NOT NULL DEFAULT ''",        # 3.0.3：大家还怎么叫他（真名、外号），“、”隔开；只有你在小屋 / 配置里填的才有
}


def call_names(v) -> list[str]:
    """画像里的“称呼”拆成一个个叫法（“小王 / 王哥（外号）”）。"""
    return [w for w in re.split(r"[；;，,/、（()）\s]+|她爱自称|大家都这么叫|外号", str(v or "")) if w]


# ---------------- 42.1 人名册（qq_people）和画像（qq_profiles）的写入口：别的模块要改，都叫这几个。都不自己提交 ----------------
def seen(db, uid: int, gid: int, name: str, now: float, hour: int):
    """他在群里说了一句：名字、条数、最后一次、几点爱说话。"""
    db.conn.execute("INSERT INTO qq_people(user_id, name, msgs, last_seen, since_update) VALUES (?,?,1,?,1) "
                    "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name, msgs=msgs+1, last_seen=excluded.last_seen, "
                    "since_update=since_update+1", (uid, name, now))
    db.conn.execute("INSERT INTO qq_profiles(user_id, group_id, msgs, since_update, last_seen) VALUES (?,?,1,1,?) "
                    "ON CONFLICT(user_id, group_id) DO UPDATE SET msgs=msgs+1, since_update=since_update+1, "
                    "last_seen=excluded.last_seen", (uid, gid, now))
    row = db.conn.execute("SELECT hours FROM qq_people WHERE user_id=?", (uid,)).fetchone()
    try:
        hours = json.loads(row["hours"]) if row and row["hours"] else [0] * 24
    except ValueError:
        hours = [0] * 24
    hours[hour] += 1
    db.conn.execute("UPDATE qq_people SET hours=? WHERE user_id=?", (json.dumps(hours), uid))


def write_profile(db, uid: int, gids, prof: dict, now: float | None = None):
    """人手写的一份画像（小屋里改的、种子文件灌的）：整份换掉。gids：换哪几个群的；最新那份（qq_people）一起换。"""
    now = now or time.time()
    js, note = json.dumps(prof, ensure_ascii=False), str(prof.get("印象") or "")[:80]
    db.conn.execute("UPDATE qq_people SET profile=?, note=?, updated=? WHERE user_id=?", (js, note, now, uid))
    for g in gids:
        db.conn.execute(
            "INSERT INTO qq_profiles(user_id, group_id, profile, note, since_update, updated) VALUES (?,?,?,?,0,?) "
            "ON CONFLICT(user_id, group_id) DO UPDATE SET profile=excluded.profile, note=excluded.note, "
            "updated=excluded.updated", (uid, int(g), js, note, now))


def clear_profile(db, uid: int, gid: int | None = None):
    """画像清空（人还在，她重新认识他）。gid：只清一个群里的；不给就每个群的和最新那份都清。"""
    blank = "SET profile='', note='', since_update=0, updated=NULL WHERE user_id=?"
    if gid is not None:
        db.conn.execute(f"UPDATE qq_profiles {blank} AND group_id=?", (uid, int(gid)))
        return
    db.conn.execute(f"UPDATE qq_people {blank}", (uid,))
    db.conn.execute(f"UPDATE qq_profiles {blank}", (uid,))


def split_by_group(db):
    """2.0 升级老数据：以前全局一份的画像，复制到这个人说过话的每个群。只在升级那次跑。"""
    for r in db.conn.execute("SELECT q.user_id, q.profile, q.note, q.since_update, m.group_id, COUNT(*) n, MAX(m.ts) last FROM qq_people q "
                             "JOIN qq_group_messages m ON m.user_id=q.user_id AND m.role='user' GROUP BY q.user_id, m.group_id").fetchall():
        db.conn.execute("INSERT OR IGNORE INTO qq_profiles(user_id, group_id, profile, note, msgs, since_update, last_seen) "
                        "VALUES (?,?,?,?,?,?,?)", (r["user_id"], r["group_id"], r["profile"] or "", r["note"] or "", r["n"],
                                                   r["since_update"] or 0, r["last"]))


class PeopleMixin:
    @staticmethod
    def split_aliases(v) -> list[str]:
        items = v if isinstance(v, (list, tuple)) else re.split(r"[,，、/\s]+", str(v or ""))
        out = []
        for a in items:
            a = str(a).strip()[:12]
            if len(a) >= 2 and a not in out:
                out.append(a)
        return out[:6]

    def aliases_of(self, uid: int) -> list[str]:
        r = self.db.conn.execute("SELECT aliases FROM qq_people WHERE user_id=?", (uid,)).fetchone()
        return self.split_aliases(r["aliases"]) if r else []

    def set_aliases(self, uid: int, aliases, name: str = "") -> list[str]:
        al = self.split_aliases(aliases)
        self.db.conn.execute("INSERT OR IGNORE INTO qq_people(user_id, name) VALUES (?, ?)", (uid, name or str(uid)))
        self.db.conn.execute("UPDATE qq_people SET aliases=? WHERE user_id=?", ("、".join(al), uid))
        self.db.conn.commit()
        self._alias_cache = None
        return al

    def alias_map(self) -> dict[str, int]:
        """别名 → QQ 号（她自己的名字不算；两个人填了同一个别名就都不认，免得认错人）。"""
        if getattr(self, "_alias_cache", None) is not None:
            return self._alias_cache
        seen: dict[str, int] = {}
        dup: set[str] = set()
        for r in self.db.conn.execute("SELECT user_id, aliases FROM qq_people WHERE aliases!=''").fetchall():
            for a in self.split_aliases(r["aliases"]):
                if a in self.aliases:
                    continue
                if a in seen and seen[a] != int(r["user_id"]):
                    dup.add(a)
                seen[a] = int(r["user_id"])
        self._alias_cache = {a: u for a, u in seen.items() if a not in dup}
        return self._alias_cache

    def alias_hits(self, text: str) -> list[int]:
        """一段话里用真名 / 外号提到了谁（英文别名按整词、不分大小写）。"""
        t = text or ""
        low = t.lower()
        out = []
        for a, uid in self.alias_map().items():
            if re.fullmatch(r"[A-Za-z0-9_]+", a):
                hit = re.search(rf"(?<![A-Za-z0-9_]){re.escape(a.lower())}(?![A-Za-z0-9_])", low)
            else:
                hit = a in t
            if hit and uid not in out:
                out.append(uid)
        return out

    async def refresh_members(self):
        """3.0.3：连上 QQ 后拉一遍群成员：群名片记下来（没说过话的人也知道叫什么，@ 他不再显示成 QQ 号）；
        配置里 people_aliases（“群名片或昵称: 别名、别名”）里新写的别名补进去（配置没变就不动）。"""
        seeds = self.g.get("people_aliases") or {}
        for gid in self.groups:
            try:
                ms = await self.ob.call("get_group_member_list", group_id=gid)
            except Exception as e:  # noqa: BLE001
                log.info("群 %s 拉成员列表失败：%s", gid, e)
                continue
            if not isinstance(ms, list):
                continue
            names = {}
            for m in ms:
                try:
                    uid = int(m.get("user_id") or 0)
                except (TypeError, ValueError):
                    continue
                if not uid or uid == (self.ob.self_id or 0):
                    continue
                card, nick = str(m.get("card") or "").strip(), str(m.get("nickname") or "").strip()
                name = clean_name(card or nick or str(uid))
                names[str(uid)] = name
                self.db.conn.execute("INSERT OR IGNORE INTO qq_people(user_id, name) VALUES (?, ?)", (uid, name))
                self.db.conn.execute("UPDATE qq_people SET name=? WHERE user_id=?", (name, uid))
                if isinstance(seeds, dict):
                    for k, v in seeds.items():
                        if str(k).strip() not in {card, nick, str(uid)}:
                            continue
                        seed = "、".join(self.split_aliases(v))
                        if self.db.get(f"qq_alias_seed_{uid}") == seed:
                            continue                          # 配置没变：不动（小屋里删掉的不会又冒出来）
                        have = self.aliases_of(uid)
                        add = [a for a in self.split_aliases(v) if a not in have]
                        if add:
                            self.set_aliases(uid, have + add)
                            log.info("群 %s：给 %s 加上了别名 %s", gid, name, "、".join(add))
                        self.db.set(f"qq_alias_seed_{uid}", seed)
            self.db.set(f"qq_members_{gid}", names)
            self.db.conn.commit()
        self._alias_cache = None

    def note_mention(self, uid: int):
        self.db.conn.execute("UPDATE qq_people SET mentions=mentions+1 WHERE user_id=?", (uid,))
        self.db.conn.commit()

    def person(self, uid: int, gid: int | None = None) -> dict | None:
        """一个人。gid：用她在这个群里对他的了解（画像按群分开）；不给 gid 是小屋里看的那份（最新的）。"""
        r = self.db.conn.execute("SELECT * FROM qq_people WHERE user_id=?", (uid,)).fetchone()
        if not r:
            return None
        prof_raw, note = r["profile"], r["note"]
        if gid is not None:
            pg = self.db.conn.execute("SELECT profile, note FROM qq_profiles WHERE user_id=? AND group_id=?",
                                      (uid, gid)).fetchone()
            prof_raw, note = (pg["profile"], pg["note"]) if pg else ("", "")
        try:
            prof = json.loads(prof_raw) if prof_raw else {}
        except ValueError:
            prof = {}
        try:
            hours = json.loads(r["hours"]) if r["hours"] else []
        except ValueError:
            hours = []
        if hasattr(self, "closeness_label"):                    # 熟悉度是慢慢涨的分数（chat/grow.py）
            fam = self.closeness_label(int(r["user_id"]))
        else:
            fam = "很熟" if self.owner_id and int(r["user_id"]) == self.owner_id else familiarity(r["msgs"], r["mentions"])
        return {"user_id": r["user_id"], "name": r["name"], "note": note, "msgs": r["msgs"],
                "mentions": r["mentions"], "profile": prof, "familiarity": fam,
                "when": active_time(hours), "last_seen": r["last_seen"],
                "aliases": self.split_aliases(r["aliases"] if "aliases" in r.keys() else "")}

    async def erase_member(self, uid: int) -> dict:
        """彻底删掉一个人的记录（群里 /删除我的记录 确认、小屋里“彻底删掉”都走这里）：库和文件按数据清单删，
        程序手里攒着的（回忆的索引、聊天记录编号对照、还没回的这一批）也清掉——不然删完她还想得起来。"""
        from aigroup.memory.forget import forget_person
        got = await asyncio.to_thread(forget_person, self.db, int(uid), tuple(self.aliases))
        for st in self.state.values():
            st.batch_texts = [t for t in st.batch_texts if t[1] != int(uid)]
            st.batch_callers = []
        for attr in ("_tmap", "_hx_cache", "_ep_cache", "_names_habit", "_recent_text"):
            v = getattr(self, attr, None)
            if isinstance(v, dict):
                v.clear()
        self.memory._idx.clear()
        self._alias_cache = None
        try:
            self.refresh_name_blocks()
        except Exception:  # noqa: BLE001
            pass
        log.info("按他自己（或管理员）的意思，删掉了一个群友的记录：%s", {k: v for k, v in got.items() if v})
        if getattr(self.ob, "ready", False):
            self._spawn(self.refresh_members())                # 他还在群里：群成员名单重新拉一份，@ 他不会变成一串编号
        return got

    def groups_of(self, uid: int) -> list[int]:
        return [int(r["group_id"]) for r in self.db.conn.execute(
            "SELECT group_id FROM qq_profiles WHERE user_id=?", (uid,)).fetchall()]

    def _set_profile(self, uid: int, gid: int, prof: dict, source: str = ""):
        if hasattr(self, "save_profile_version"):              # 13.0 改之前存一份旧的（小屋里能看、能退回）
            try:
                self.save_profile_version(uid, gid, source)
            except Exception:  # noqa: BLE001
                pass
        js = json.dumps(prof, ensure_ascii=False)
        note = str(prof.get("印象") or "")[:80]
        now = time.time()
        self.db.conn.execute(
            "INSERT INTO qq_profiles(user_id, group_id, profile, note, since_update, updated) VALUES (?,?,?,?,0,?) "
            "ON CONFLICT(user_id, group_id) DO UPDATE SET profile=excluded.profile, "
            "note=CASE WHEN excluded.note!='' THEN excluded.note ELSE note END, since_update=0, updated=excluded.updated",
            (uid, gid, js, note, now))
        self.db.conn.execute("UPDATE qq_people SET profile=?, note=CASE WHEN ?!='' THEN ? ELSE note END, since_update=0, "
                             "updated=? WHERE user_id=?", (js, note, note, now, uid))

    def _set_note(self, uid: int, gid: int, note: str):
        self.db.conn.execute(
            "INSERT INTO qq_profiles(user_id, group_id, note) VALUES (?,?,?) "
            "ON CONFLICT(user_id, group_id) DO UPDATE SET note=excluded.note", (uid, gid, note))
        self.db.conn.execute("UPDATE qq_people SET note=? WHERE user_id=?", (note, uid))

    # ================= 她说过的自己的事 =================
    def self_notes(self, gid: int) -> str:
        """她在这个群说过的自己的事；再加上在别的群说过的（人是同一个，自己的事要前后一致）——
        提到别的群里的人的那几条不带过来（两个群的事不串）。"""
        from aigroup.memory.review import notes_text
        own = notes_text(self.db, "self_notes", gid)
        others = []
        for g in sorted(self.groups):
            if g == gid:
                continue
            txt = self.db.get(f"qq_self_notes_{g}") or ""
            if not txt:
                continue
            names = self.member_names(g) if hasattr(self, "member_names") else []
            for ln in txt.splitlines():
                ln = ln.strip()
                if ln and ln not in own and not any(n in ln for n in names):
                    others.append(ln if ln.startswith("-") else f"- {ln}")
        if others:
            own = (own + "\n" if own else "") + "（在别的地方说过的自己的事，只用来前后一致，别提在哪说的）\n" + "\n".join(others[:6])
        return own

    def wrong_fields(self, uid: int, gid: int, since: float = 0) -> list[str]:
        return [x["field"] for x in (self.db.get("profile_checks") or [])
                if x.get("uid") == uid and x.get("gid") == gid and not x.get("ok") and float(x.get("ts") or 0) > since]

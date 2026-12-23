"""40.0 新旧两套“说话层”设置在同一批历史时刻上走完整流程再比（真模型，不发群）。发版前跑。

和 replay_pair.py 的区别：那个只比“第一句写成什么”；这个把写几句、过规则、裁判挑、要不要说整条流程都走完，
比的是最后真会发出去的那一轮（或者不说）。发送口换成了只记不发的假的，库是临时拷的副本，线上什么都不动。

用法（在服务器上，--home 是她的家）：
    python scripts/replay_pick.py --home home/wechat --n 30 --days 12 --judge
    python scripts/replay_pick.py --a judge_style=score --b judge_style=rank --n 20     # 只比一个开关
    python scripts/replay_pick.py --a --b _rollout=recall_wide --n 60 --judge           # 42.0 排期里的一项：开和不开比（A 不写 = 家里现在的设置）
    python scripts/replay_pick.py --a --ablate --n 100 --judge --shard 1/3              # 42.0 提示词一段一段去掉，各和不去的比（分 3 份并着跑）
    python scripts/replay_pick.py --a --vs 瘦身:persona_version=v4 --vs 回忆:_rollout=recall_wide --n 130 --judge   # 43.1 几种设置各和 A 比
    python scripts/replay_pick.py --merge 份1.json 份2.json 份3.json                      # 43.1 分开跑的几份合起来重算（不调模型）
42.0 多了两个不是开关的写法（只在这个脚本里认）：_rollout=名字,-名字（排期里的这几项当成开了 / 前面加减号当成没开；没写的照线上现在的）、
_drop=段名,段名（提示词里不带这几段）；--ablate [段名 ...]：不写段名 = 每一段各来一遍；A 那边每个时刻只跑一次，各段共用。每边还会记这一轮提示词有多少字。
  --ablate、--vs 每次还会自动多跑一行对照 _control（和 A 一模一样再跑一遍）：它的数就是“两次跑之间本来差多少”，哪一行和它分不开就是没看出差别。
43.1 钟拨回去的时候，库里那以后才记下的状态也一起退回去（core/store.rewind_kv）；跑完会列“没说的都是被谁拦的”——
  同一条规则拦掉两成以上的时刻，多半是回放环境的毛病，不是她真会这样（12-22、12-23 四次回放七成时刻被“你不在时的旧话”拦掉，当时没看出来）。
默认 A = 39.x 的那套，B = 40.0 的默认。两边都关掉额度、冷却（只比“这一刻会说什么”，不比“这一刻让不让说”），也都不联网查资料。
输出每个时刻：真实发的、A、B，各自几句候选、挑中哪句；汇总：说了几次、平均字数、被挑中的是不是最短那句的比例、评委胜负。
明细存 data/replay_pairs/pick-时间.json。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_REAL_TIME = time.time

OLD = {"len_unit": "bubble", "cand_style": "classic", "policy_style": "39", "judge_style": "score", "judge_taste": False,
       "prompt_slim": False, "good_examples": 0, "ai_jokes": False, "skip_empty": False, "sleepy_from_hour": -1,
       "late_rethink": False, "avoid_about_only": False, "headlines": False}
NEW = {"len_unit": "turn", "cand_style": "angles", "policy_style": "40", "judge_style": "rank", "judge_taste": True,
       "prompt_slim": True, "good_examples": 3, "ai_jokes": True, "skip_empty": True, "sleepy_from_hour": 1,
       "late_rethink": True, "avoid_about_only": True}          # 40.0 的默认（写明白：家里的设置钉过旧值也照这套比）
COMMON = {"cooldown_seconds": 0, "unprompted_per_day": 999, "budget_mode": "day", "agent": False, "feed": False,
          "pace": 0, "typing": False, "stickers": False, "sports_live": False, "critic_per_hour": 9999,
          "max_per_10min": 99}
JUDGE = """朋友群里，AI 群友“{name}”在下面这段聊天之后要接话。两个候选（“[不说]”表示这一刻不说话）：
A：{a}
B：{b}

最近的聊天：
{ctx}

哪个更像群里一个有个性、有内容的真人朋友会做的（该不说就不说也算好）？看：接得对不对、有没有带点东西（信息、看法、梗）、自然不自然、有没有编东西。
只输出 A 或 B 或 平。"""


def parse_kv(xs):
    out = {}
    for x in xs or []:
        k, _, v = x.partition("=")
        v2 = {"true": True, "false": False}.get(v.lower(), v)
        try:
            v2 = float(v) if "." in v else int(v)
        except ValueError:
            pass
        out[k.strip()] = v2
    return out


def rollout_of(cfg, names: list[str]) -> dict:
    """这一边排期里哪几项算开着：线上现在开着的照开，写了名字的也开，前面带减号的不开。"""
    from aigroup.core import rollout
    out = {k: rollout.on(cfg, k) for k in rollout.KNOWN}
    out.update({n.lstrip("-"): not n.startswith("-") for n in names})
    return out


def said_len(text: str) -> int:
    from aigroup.chat.choose import said_len as _sl
    return _sl(text)


def copy_ids(home: Path, tmp: Path):
    """把“微信号 ↔ 编号”的对照表也拷进临时环境。不拷的话群号、人的编号在临时环境里是从头新编的，
    对不上聊天记录里的编号：她看不到这个群以前的聊天、每个人的档案，这个群单独调过的开关也不生效。"""
    ids = home / "data" / "wechat" / "ids.db"
    if not ids.is_file():
        return
    (tmp / "data" / "wechat").mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f"file:{ids}?mode=ro", uri=True)
    with sqlite3.connect(tmp / "data" / "wechat" / "ids.db") as dst:
        src.backup(dst)
    src.close()


async def one_side(tmp: Path, base: Path, u: dict, kv: dict) -> dict:
    """在“只到 u 这条消息为止”的库副本上，让她按 kv 这套设置走一遍完整流程。返回 {said, cands, chosen, outcome}。"""
    for ext in ("", "-wal", "-shm"):
        (tmp / "data" / f"group.db{ext}").unlink(missing_ok=True)
    shutil.copy(base, tmp / "data" / "group.db")
    c = sqlite3.connect(tmp / "data" / "group.db")
    c.execute("DELETE FROM qq_group_messages WHERE id>?", (u["id"],))
    c.execute("DELETE FROM qq_trace")
    # 钟要拨回那一刻（见下面），所以那一刻以后才发生的状态得清掉：后来的安静期、后来说的话的效果、后来的门控记录……
    # 不清的话，“三天后才开始的安静期”在拨回去的钟里看起来还没结束，没被叫到的全被拦掉
    c.execute("DELETE FROM kv WHERE k LIKE 'qq_hush_%'")
    from aigroup.core.store import rewind_kv
    rewind_kv(c, float(u["ts"]) + 1)                       # 43.1 刚重新上线、心情、最近的接法……那一刻以后才记的都不算
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('kv', 'qq_group_messages')").fetchall():
        if "ts" in {r[1] for r in c.execute(f"PRAGMA table_info({t})")}:
            try:
                c.execute(f"DELETE FROM {t} WHERE typeof(ts) IN ('real', 'integer') AND ts > ?", (float(u["ts"]) + 1,))
            except sqlite3.Error:
                pass
    c.commit()
    c.close()
    from aigroup.brain import GroupBrain
    from aigroup.chat.group import GroupChat
    from aigroup.core.config import load_config
    from aigroup.wechat.bot import WeChatBot
    cfg = load_config(tmp / "config.yaml")
    kv = dict(kv)
    names = lambda v: [x.strip() for x in str(v or "").replace("，", ",").split(",") if x.strip()]   # noqa: E731
    roll, drops = names(kv.pop("_rollout", "")), names(kv.pop("_drop", ""))
    cfg["rollout"] = rollout_of(cfg, roll)
    # 把钟拨回“他刚说完这句”的那一刻（只在这个脚本的进程里）：不拨的话聊天记录里全是几天前的时间，
    # 她会当成在回旧话（“最后这条是 60 个多小时以前的了”），规则也会按回旧话扣分；钟点（晚上十点还是凌晨五点）也对不上
    back = _REAL_TIME() - (float(u["ts"]) + 6)
    time.time = lambda: _REAL_TIME() - back
    brain = GroupBrain(cfg)
    brain.now = lambda: datetime.fromtimestamp(time.time(), cfg.tz)
    q = cfg.get("wechat") or {}
    ob = WeChatBot(dict(q), Path(cfg.root))
    sent: list = []

    async def send_group(gid, segs):                       # 只记不发
        sent.append([s["data"].get("text", "") for s in segs if s.get("type") == "text"])
        return 900000000 + len(sent)

    async def call(action, **p):
        return []
    ob.send_group, ob.call = send_group, call
    gc = GroupChat(cfg, brain, ob, ob.ids.id(str(q.get("owner") or "")) if q.get("owner") else 0,
                   [ob.gid(g) for g in ob.groups], [])
    gid = int(u["group_id"])
    gc._prompt_drop = set(drops)                           # 空的 = 一段都不去掉（排期里的 prompt_slim 在这个脚本里不自动生效）
    gc.g.update({**COMMON, **kv})
    for o in gc.gover.values():                            # 这个群单独调过的开关盖在全局上面：一起改
        o.update({**COMMON, **kv})
    out = {"said": "[不说]", "cands": [], "chosen": -1, "outcome": ""}
    try:
        b = u.get("batch") or [u]                          # 43.1 照线上的走法：这一批的文字、说话的人都给（以前没给，回忆是拿最近四百字去找的）
        await asyncio.wait_for(gc.speak(gid, mentioned=bool(u["to_her"]), owner_spoke=int(u["user_id"]) == gc.owner_id,
                                        trigger=u["qq_msg_id"], who=u["name"], query=" ".join(str(x["content"] or "") for x in b),
                                        focus=list(dict.fromkeys(int(x["user_id"]) for x in b))), 90)
    except Exception as e:  # noqa: BLE001
        out["outcome"] = f"出错：{str(e)[:60]}"
    texts = [t for b in sent for t in b if t]
    if texts:
        out["said"] = " / ".join(texts)
    try:
        ps = gc.prompt_sizes(gid) or {}
        out["chars"] = int(ps.get("system_total") or 0) + int(ps.get("user_total") or 0)
        out["system"] = int(ps.get("system_total") or 0)
    except Exception:  # noqa: BLE001
        out["chars"] = 0
    r = brain.db.conn.execute("SELECT quality, outcome FROM qq_trace ORDER BY id DESC LIMIT 1").fetchone()
    if r:
        out["outcome"] = out["outcome"] or str(r["outcome"] or "")
        try:
            ql = json.loads(r["quality"] or "{}")
            out["cands"] = [{k: c.get(k) for k in ("text", "rule", "judge", "len", "total", "adds", "hard", "hits", "score")} for c in ql.get("cands") or []]
            out["chosen"], out["empty"] = ql.get("chosen", -1), bool(ql.get("empty"))
        except (TypeError, ValueError):
            pass
    for task in list(getattr(gc, "_bg", []) or []):
        task.cancel()
    try:
        brain.db.conn.close()
    except Exception:  # noqa: BLE001
        pass
    time.time = _REAL_TIME
    return out


def shortest_picked(side: dict) -> bool | None:
    """这一轮有两句以上能用的候选时：挑中的是不是最短的那句。"""
    ok = [c for c in side.get("cands") or [] if not c.get("hard") and c.get("text")]
    if len(ok) < 2 or side["said"] == "[不说]":
        return None
    ls = sorted(said_len(c["text"]) for c in ok)
    return said_len(side["said"]) <= ls[0] and ls[0] < ls[-1]


def why_silent(side: dict) -> str:
    """这一刻没说话，是被谁拦的：规则名 / 底线 / 都没带新东西 / 裁判 / 她自己不想说。说了的返回空。"""
    if side.get("said") != "[不说]":
        return ""
    cs = side.get("cands") or []
    if side.get("outcome", "").startswith("出错") or not cs:
        return str(side.get("outcome") or "没写稿")
    if side.get("empty"):
        return "都没带新东西"
    if all(c.get("hard") for c in cs):
        return "底线：" + str((cs[0].get("hard") or ["？"])[0])[:16]
    # 没撞底线的每一句都命中的那条规则（规则名是英文的，“挑选：”开头的是裁判说的）：只有个别句命中的不算“拦了这一刻”
    left = [{str(h).split("：", 1)[0] for h in c.get("hits") or [] if "：" in str(h)} for c in cs if not c.get("hard")]
    every = sorted(n for n in set.intersection(*left) if re.fullmatch(r"[a-z_]+", n))
    return "规则：" + every[0] if every else "扣分太多或裁判说不说更好"


def silent_table(sides: list[dict]) -> dict:
    """没说的都是被谁拦的 → {原因: 几个时刻}；同一条规则拦了两成以上，多半是回放环境的毛病。"""
    n: dict[str, int] = {}
    for x in sides:
        w = why_silent(x)
        if w:
            n[w] = n.get(w, 0) + 1
    return dict(sorted(n.items(), key=lambda kv: -kv[1]))


def odd_rules(table: dict, total: int, share: float = 0.2) -> list[str]:
    return [k for k, v in table.items() if k.startswith(("规则：", "底线：")) and v >= max(3, share * total)]


CONTROL = "_control"            # 对照：什么都不去，同一套设置再跑一遍


def ablate_variants(A: dict, names: list[str]) -> dict:
    """--ablate 要跑的各边：先是对照（和 A 一模一样再跑一遍），再是一段一段去掉的。
    12-23 头一回跑没有对照，差点把“两次跑本来就不一样”读成了某一段的作用。"""
    return {CONTROL: dict(A), **{n: {**A, "_drop": n} for n in names}}


def parse_vs(xs: list[str], A: dict) -> dict:
    """--vs 名字:k=v,k=v → {名字: A 的设置再改这几样}。_rollout、_drop 里自己带逗号的，用 + 连：_rollout=recall_wide+side_persona。"""
    out = {}
    for x in xs or []:
        name, _, body = x.partition(":")
        kv = parse_kv([y for y in body.split(",") if y.strip()])
        out[name.strip()] = {**A, **{k: (str(v).replace("+", ",") if k in ("_rollout", "_drop") else v) for k, v in kv.items()}}
    return out


def ablate_table(out: list[dict], names: list[str]) -> dict:
    """一段一段去掉的结果：每段省了多少字、去掉以后话变没变、评委觉得谁好（A = 不去掉，B = 去掉）。
    每一行都要和 _control 那一行比：对照什么都没改，它的“话变了”和评委胜负就是两次跑之间本来的差别。
    shorter / longer = 提示词变短 / 变长了的时刻数：两个数差不多，说明这一段在现在的设置下去掉等于没改（本来就不进提示词，或者是空的）。
    “去掉也不变差”= 评委判去掉输的（A 赢）不比对照那一行多出明显一截；结论要看 n 够不够（见 docs/排期.md 的门槛）。"""
    res = {}

    def marks(sides: list[dict]) -> dict:
        """不用评委的几个数：说的话平均几个字、裁判给发出去那句的底分、写的稿子里命中毛病规则的占多少。"""
        said = [x for x in sides if x.get("said") not in (None, "[不说]")]
        cs = [c for x in sides for c in x.get("cands") or []]
        sc = [float(x["cands"][x["chosen"]]["score"]) for x in said if x.get("cands") and 0 <= int(x.get("chosen", -1)) < len(x["cands"])
              and x["cands"][int(x["chosen"])].get("score") is not None]
        bad = sum(1 for c in cs if c.get("hard") or float(c.get("rule") or 0) >= 1)
        return {"said": len(said), "len": round(sum(said_len(x["said"]) for x in said) / max(1, len(said)), 1),
                "score": round(sum(sc) / len(sc), 2) if sc else None, "bad": bad, "cands": len(cs)}
    for n in names:
        rows = [r for r in out if n in (r.get("V") or {})]
        if not rows:
            continue
        saved = [int(r["A"].get("chars") or 0) - int(r["V"][n].get("chars") or 0) for r in rows]
        res[n] = {"n": len(rows), "saved_chars": round(sum(saved) / len(rows)),
                  "shorter": sum(1 for s in saved if s > 0), "longer": sum(1 for s in saved if s < 0),
                  "changed": sum(1 for r in rows if r["V"][n]["said"] != r["A"]["said"]),
                  "silent_a": sum(1 for r in rows if r["A"]["said"] == "[不说]"), "silent_b": sum(1 for r in rows if r["V"][n]["said"] == "[不说]"),
                  "drop_wins": sum(1 for r in rows if r["V"][n].get("judge") == "B"), "keep_wins": sum(1 for r in rows if r["V"][n].get("judge") == "A"),
                  "tie": sum(1 for r in rows if r["V"][n].get("judge") == "平")}
        if any(r["V"][n].get("cands") for r in rows):
            res[n].update({"marks_a": marks([r["A"] for r in rows]), "marks_b": marks([r["V"][n] for r in rows]),
                           "silent_why": silent_table([r["V"][n] for r in rows])})
    return res


def merge_items(files: list[Path]) -> tuple[list[dict], list[str], dict]:
    """分几份跑的结果合起来：同一个时刻在几份里都有时，A 用第一份的，各边并在一起。→ (时刻, 有哪几边, A 的设置)"""
    items: dict[int, dict] = {}
    names: list[str] = []
    A: dict = {}
    for f in files:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        A = A or (d.get("summary") or {}).get("A") or {}
        for r in d.get("items") or []:
            cur = items.setdefault(int(r["id"]), {**r, "V": {}})
            cur["V"].update(r.get("V") or {})
            names += [n for n in r.get("V") or {} if n not in names]
    return [items[k] for k in sorted(items)], names, A


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", default="home/wechat")
    ap.add_argument("--a", nargs="*", default=None, help="A 这边的设置（k=v）；不写 = 39.x 那套")
    ap.add_argument("--b", nargs="*", default=None, help="B 这边的设置；不写 = 40.0 默认")
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--days", type=float, default=10)
    ap.add_argument("--judge", action="store_true", help="便宜模型当评委，正反各判一次，两次一致才算赢")
    ap.add_argument("--mentioned", choices=["all", "yes", "no"], default="all", help="只要被叫到的 / 没被叫到的时刻")
    ap.add_argument("--ablate", nargs="*", default=None, help="42.0 提示词一段一段去掉，各和 A 比（不写段名 = 每段都来）")
    ap.add_argument("--vs", action="append", default=None, metavar="名字:k=v,k=v", help="43.1 一种设置，和 A 比；可以写几个，A 只跑一次")
    ap.add_argument("--merge", nargs="*", default=None, help="43.1 把分几份跑的结果文件合起来重算，不调模型")
    ap.add_argument("--shard", default="", help="i/k：把时刻分成 k 份只跑第 i 份（几个进程并着跑）")
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    if a.merge:
        items, names, A = merge_items([Path(x) for x in a.merge])
        print(json.dumps({"n": len(items), "A": A, "silent_why_a": silent_table([r["A"] for r in items]), "ablate": ablate_table(items, names)},
                         ensure_ascii=False, indent=1))
        return
    home = (ROOT / a.home) if not Path(a.home).is_absolute() else Path(a.home)
    A = OLD if a.a is None else parse_kv(a.a)
    B = NEW if a.b is None else parse_kv(a.b)
    variants = None                                        # --ablate 的各段在下面设好 AIGROUP_HOME 以后再定（先 import aigroup 会认错家）
    src = sqlite3.connect(f"file:{home / 'data' / 'group.db'}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    rows = src.execute("SELECT id, group_id, user_id, name, content, role, to_her, qq_msg_id, ts FROM qq_group_messages WHERE ts>? ORDER BY id",
                       (time.time() - a.days * 86400,)).fetchall()
    pts = [(rows[i - 1], rows[i]) for i in range(1, len(rows))
           if rows[i]["role"] == "assistant" and rows[i - 1]["role"] == "user" and not str(rows[i - 1]["content"] or "").startswith("/")
           and not str(rows[i]["content"] or "").startswith("[")]
    if a.mentioned != "all":
        pts = [p for p in pts if bool(p[0]["to_her"]) == (a.mentioned == "yes")]
    step = max(1, len(pts) // max(1, a.n))
    pts = pts[::step][-a.n:]
    if a.shard:
        i, k = (int(x) for x in a.shard.split("/"))
        pts = pts[i - 1::k]
    tmp = Path(tempfile.mkdtemp(prefix="pick_"))
    out = []
    try:
        for name in ("config.yaml", "config.llm.yaml", ".env"):
            if (home / name).exists():
                shutil.copy(home / name, tmp / name)
        shutil.copytree(home / "persona", tmp / "persona")
        (tmp / "data").mkdir()
        base = tmp / "base.db"
        with sqlite3.connect(base) as dst:                 # 线上库开着 WAL：用 backup 拿一份一致的
            src.backup(dst)
        copy_ids(home, tmp)
        os.environ["AIGROUP_HOME"] = str(tmp)
        from aigroup.core.config import load_config
        from aigroup.llm.client import LLM
        llm = LLM(load_config(tmp / "config.yaml"))
        if a.ablate is not None:
            from aigroup.chat.prompt import DROPPABLE
            bad = [x for x in a.ablate if x not in DROPPABLE]
            if bad:
                print(f"没有这几段：{bad}；能去掉的：{', '.join(DROPPABLE)}")
                return
            variants = ablate_variants(A, a.ablate or list(DROPPABLE))
        elif a.vs:
            variants = {CONTROL: dict(A), **parse_vs(a.vs, A)}
        from aigroup.eval.sandbox import batch_before
        at = {r["id"]: i for i, r in enumerate(rows)}
        for u, her in pts:
            u = {**dict(u), "batch": [dict(x) for x in batch_before(rows, at[u["id"]] + 1)]}
            ctx = "\n".join(("她" if r["role"] == "assistant" else r["name"]) + "：" + str(r["content"] or "")[:70]
                            for r in src.execute("SELECT name, role, content FROM qq_group_messages WHERE group_id=? AND id<=? "
                                                 "ORDER BY id DESC LIMIT 8", (u["group_id"], u["id"])).fetchall()[::-1])
            rec = {"id": u["id"], "ctx": ctx, "real": her["content"], "to_her": int(u["to_her"] or 0)}

            async def vote(x: str, y: str) -> str:
                if not a.judge or x == y:
                    return "平"
                votes = []
                for p, q in ((x, y), (y, x)):
                    v = await llm.chat([{"role": "user", "content": JUDGE.format(name="她", a=p, b=q, ctx=ctx)}],
                                       role="helper", temperature=0.0, max_tokens=5, use="eval")
                    votes.append(str(v or "").strip()[:1])
                first = {"A": "A", "B": "B"}.get(votes[0], "平")
                second = {"A": "B", "B": "A"}.get(votes[1], "平")
                return first if first == second else "平"
            rec["A"] = await one_side(tmp, base, dict(u), A)
            if variants is not None:                       # 42.0 一段一段去掉：A 只跑这一次，各段共用
                rec["V"] = {}
                for name, kv in variants.items():
                    side = await one_side(tmp, base, dict(u), kv)
                    side["judge"] = await vote(rec["A"]["said"], side["said"])
                    rec["V"][name] = {k: side.get(k) for k in ("said", "chars", "system", "outcome", "judge", "cands", "chosen", "empty")}
                out.append(rec)
                print(json.dumps({"id": rec["id"], "A": rec["A"]["said"][:50],
                                  "变了的": {n: v["said"][:40] for n, v in rec["V"].items() if v["said"] != rec["A"]["said"]}},
                                 ensure_ascii=False), flush=True)
                continue
            rec["B"] = await one_side(tmp, base, dict(u), B)
            if a.judge:
                rec["judge"] = await vote(rec["A"]["said"], rec["B"]["said"])
            out.append(rec)
            print(json.dumps({"id": rec["id"], "叫她": rec["to_her"], "真实": rec["real"][:60], "A": rec["A"]["said"][:90],
                              "B": rec["B"]["said"][:90], "评委": rec.get("judge", "")}, ensure_ascii=False), flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    d = home / "data" / "replay_pairs"
    d.mkdir(exist_ok=True)
    tag = (f"-{a.tag}" if a.tag else "") + (f"-{a.shard.replace('/', 'of')}" if a.shard else "")
    if variants is not None:
        sil = silent_table([r["A"] for r in out])
        summ = {"ts": time.strftime("%Y-%m-%d %H:%M"), "n": len(out), "A": A, "silent_why_a": sil, "ablate": ablate_table(out, list(variants))}
        print(json.dumps(summ, ensure_ascii=False, indent=1))
        for k in odd_rules(sil, len(out)):
            print(f"注意：{len(out)} 个时刻里有 {sil[k]} 个被同一条拦掉（{k}）——先查是不是回放环境的毛病，别急着读胜负", flush=True)
        (d / f"{'vs' if a.vs else 'ablate'}-{time.strftime('%Y%m%d-%H%M')}{tag}.json").write_text(json.dumps({"summary": summ, "items": out}, ensure_ascii=False,
                                                                                indent=1), encoding="utf-8")
        return

    def stat(side):
        said = [r[side]["said"] for r in out if r[side]["said"] != "[不说]"]
        sp = [x for x in (shortest_picked(r[side]) for r in out) if x is not None]
        return {"said": len(said), "avg_len": round(sum(said_len(x) for x in said) / max(1, len(said)), 1),
                "picked_shortest": f"{sum(sp)}/{len(sp)}", "empty_skips": sum(1 for r in out if r[side].get("empty"))}
    summ = {"ts": time.strftime("%Y-%m-%d %H:%M"), "n": len(out), "A": A, "B": B, "A_stat": stat("A"), "B_stat": stat("B"),
            "chars": {s: round(sum(int(r[s].get("chars") or 0) for r in out) / max(1, len(out))) for s in ("A", "B")},
            "silent_why": {s: silent_table([r[s] for r in out]) for s in ("A", "B")}}
    for k in odd_rules(summ["silent_why"]["A"], len(out)):
        print(f"注意：{len(out)} 个时刻里有 {summ['silent_why']['A'][k]} 个被同一条拦掉（{k}）——先查是不是回放环境的毛病，别急着读胜负", flush=True)
    if a.judge:
        summ["judge"] = {k: sum(1 for r in out if r.get("judge") == k) for k in ("A", "B", "平")}
        from aigroup.eval.stats import summarize
        summ["stats"] = summarize(summ["judge"]["B"], summ["judge"]["A"], summ["judge"]["平"], a="A", b="B")
    print(json.dumps(summ, ensure_ascii=False, indent=1))
    (d / f"pick-{time.strftime('%Y%m%d-%H%M')}{tag}.json").write_text(json.dumps({"summary": summ, "items": out}, ensure_ascii=False, indent=1),
                                                                 encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())

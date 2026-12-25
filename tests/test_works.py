"""45.0 每个人自己做的东西（画像“作品”一栏）：有人发链接时认得出是谁做的。

12-23 群友发自己做的网站，她去网上查作者，夸完补一句“谁做的倒是没查出来”；12-21 做她的人发她自己的仓库，她当成嫌她话多，回“行我闭麦”——
仓库说明里有一句讲她什么时候闭嘴，网页正文里的字被当成了他说的。"""
import json
import time

import pytest
from conftest import FRIEND, FRIEND2, GROUP, _gc, _msg, _run

from aigroup.memory.people import PROFILE_KEYS, homemade, profile_line, whose, works, write_profile

MADE = ("唐诗地图（看诗的网站 poem-map.example.dev）；日记本（日记应用，没公开）；"
        "小满也就是你（github.com/xiaowang/xiaoman、github.com/xiaowang/old-bot）；别的仓库（github.com/xiaowang）")


class Links:
    async def enrich(self, text, extra=None):
        return "[链接：某个网页「标题」；简介：讲了点东西；正文开头：" + "很长的正文" * 40 + "]"


def _know(gc, uid=FRIEND, made=MADE):
    gc._record(GROUP, uid, "小王", "早", 90)
    write_profile(gc.db, uid, [GROUP], {"称呼": "王总", "作品": made})
    gc.db.conn.commit()


def test_reads_the_list():
    assert "作品" in PROFILE_KEYS
    got = works(MADE)
    assert ("唐诗地图", "poem-map.example.dev") in got and ("小满也就是你", "github.com/xiaowang/old-bot") in got
    assert ("日记本", "") in got
    made = {FRIEND: MADE}
    assert whose(made, "https://poem-map.example.dev/poems/?from=wx") == (FRIEND, "唐诗地图")
    assert whose(made, "https://github.com/XiaoWang/xiaoman/tree/main") == (FRIEND, "小满也就是你")
    assert whose(made, "https://github.com/xiaowang/voice") == (FRIEND, "别的仓库")        # 仓库主人对得上就是他的
    for u in ("https://github.com/xiaowang2/voice", "https://map.example.dev/", "https://www.bilibili.com/video/BV1x"):
        assert whose(made, u) is None, u


def test_homemade_sites():
    assert homemade("https://some-thing.pages.dev/") and homemade("https://abc.github.io/demo")
    for u in ("https://github.com/langgenius/dify", "https://www.bilibili.com/video/BV1x", "https://pages.dev/", "https://mp.weixin.qq.com/s/x"):
        assert not homemade(u), u


def test_the_link_says_whose_it_is(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc.links = Links()
    _know(gc)
    _run(gc, _msg(FRIEND, "小王", "https://poem-map.example.dev/ 好看不", 1, at=True))
    shown = brain.llm.group_calls[-1][-1]["content"]
    assert "王总自己做的：唐诗地图" in shown                     # 写在正文开头前面：正文长也不会被截掉
    _run(gc, _msg(FRIEND2, "老张", "看这个 https://github.com/xiaowang/xiaoman", 2, at=True))
    assert "王总自己做的：小满也就是你" in brain.llm.group_calls[-1][-1]["content"]      # 别人转他的也认得
    row = brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=1").fetchone()
    assert "王总自己做的：唐诗地图" in row["content"]


def test_unknown_homemade_site_asks_instead_of_searching(cfg, brain):
    gc, _ = _gc(cfg, brain)
    gc.links = Links()
    _know(gc)
    _run(gc, _msg(FRIEND, "小王", "https://new-toy.pages.dev/", 1, at=True))
    shown = brain.llm.group_calls[-1][-1]["content"]
    assert "没说是谁做的" in shown and "自己做的：" not in shown.split("new-toy")[1][:60]
    _run(gc, _msg(FRIEND, "小王", "https://www.bilibili.com/video/BV1x 看", 2, at=True))
    assert "没说是谁做的" not in brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE qq_msg_id=2").fetchone()["content"]


def test_she_knows_it_without_the_addresses(cfg, brain):
    """群里的人那一段：写他做过什么，不写网址（她不会念网址）；字数再紧也留着。"""
    line = profile_line("小王", {"作品": MADE, "兴趣": "聊" * 150, "性格": "好" * 150, "说话风格": "短" * 150}, "很熟", "", cap=300)
    assert "自己做的：唐诗地图（看诗的网站）；日记本（日记应用，没公开）；小满也就是你；别的仓库" in line
    assert "example.dev" not in line and "github" not in line


def test_the_list_survives_saving_and_reviewing(cfg, brain):
    """小屋里存、复核时改：比别的字段长（网址占地方），不截到一半。"""
    from aigroup.memory.people import field_chars
    from aigroup.memory.review import PROFILE_KEYS as REVIEW_KEYS
    long = "；".join(f"第{i}个（site-{i}.example.dev）" for i in range(12))
    assert "作品" in REVIEW_KEYS and field_chars("作品") >= len(long) > field_chars("兴趣")
    assert json.dumps(works(long)).count("example.dev") == 12


# ---------------- 网页里的字不是他说的 ----------------
class Page:
    """点开看到的正文里正好有“闭嘴”“少说两句”；long：正文长到存不下（库里一条最多 500 字）。"""
    def __init__(self, long: bool):
        self.body = "一个会聊天的机器人，也知道什么时候该闭嘴、什么时候少说两句。" + "后面还有很多介绍" * (120 if long else 1)

    async def enrich(self, text, extra=None):
        return f"[链接：某个网页「会聊天的机器人」；简介：讲了点东西；正文开头：{self.body}]"


@pytest.mark.parametrize("long", [False, True])
def test_a_page_that_says_shut_up_is_not_him_saying_it(cfg, brain, long):
    gc, ob = _gc(cfg, brain)
    gc.links = Page(long)
    gc._record(GROUP, 0, "小满", "你们聊，我听着", 80, role="assistant", ts=time.time() - 20)
    gc._st(GROUP).last_reply_ts = time.time() - 20
    brain.llm.reply = json.dumps({"act": "say", "kind": "I2", "to": 1, "len": "short", "say": ["这不就是我吗"], "alt": []}, ensure_ascii=False)
    _run(gc, _msg(FRIEND, "小王", "https://robot.example.dev/ 你看看", 1, at=True))
    assert gc.talk_mult(GROUP) == 1.0 and not gc.hushed(GROUP)
    assert "他让你少说点" not in brain.llm.group_calls[-1][-1]["content"]
    assert ob.sent, "正文里的“闭嘴”被当成他叫她闭嘴，回话被拦掉了"


def test_quoting_her_is_not_telling_her(cfg, brain):
    """他引用她说过的“我少说点”笑一句：不是又让她少说。"""
    gc, _ = _gc(cfg, brain)
    gc.talk_control(GROUP, FRIEND, "[回复你的「好，那我少说点」] 哈哈哈", True)
    assert gc.talk_mult(GROUP) == 1.0
    gc.talk_control(GROUP, FRIEND, "[回复你的「好，那我少说点」] 你安静点", True)
    assert gc.talk_mult(GROUP) == 0.5


def test_a_cut_message_keeps_its_bracket_closed(cfg, brain):
    """一条最多存 500 字：截在方括号里就补上收尾，不然后面每一处“去掉方括号”的判断都会把正文当成他打的字。"""
    from aigroup.core import chatlog
    _gc(cfg, brain)
    for text in ("看这个 [链接：某个网页「标题」；正文开头：" + "很长的正文" * 200 + "]", "[图片：一张图] " + "他自己打的长长一段" * 80):
        row = gc_row(brain, chatlog.add(brain.db, GROUP, FRIEND, "小王", "user", text, time.time()))
        assert len(row) == chatlog.MAX_CHARS and row.count("[") == row.count("]") == 1
    n = chatlog.add(brain.db, GROUP, FRIEND, "小王", "user", "[图片]", time.time())
    chatlog.rewrite(brain.db, n, "[图片：" + "看到的东西" * 200 + "]")
    assert gc_row(brain, n).endswith("]") and len(gc_row(brain, n)) == chatlog.MAX_CHARS


def gc_row(brain, n) -> str:
    return brain.db.conn.execute("SELECT content FROM qq_group_messages WHERE id=?", (n,)).fetchone()["content"]

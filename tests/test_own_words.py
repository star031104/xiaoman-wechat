"""42.0 记事核对“原话”只认他自己打的字（memory/facts.own_words）：方括号里她看到的图、链接、文件、引用不算。"""
from aigroup.memory.facts import find_quote, own_words, vet_fact

from conftest import FRIEND, FRIEND2


def test_own_words_strips_what_she_saw():
    assert own_words("我也想去 [图片：聊天截图：两个人在约饭「周六去吃火锅」]") == "我也想去"
    assert own_words("[分享：视频号「某某」的视频《教你三步学会滑雪》，时长 0:28；封面：雪场。你只看到了卡片上的文案和封面，没看过视频本身]") == ""
    assert own_words("看这个 [链接：B站视频《搬家记》，UP 某某，你点开看过了，讲的是：博主上个月搬到了成都]") == "看这个"
    assert own_words("[回复你的「你上周不是去北京了吗」] 没有啊") == "没有啊"
    assert own_words("[文件:年终总结.pdf（你打开看过：全年完成 12 个项目）] 帮我看看") == "帮我看看"
    assert own_words("哈哈哈[旺柴][表情包：大笑]") == "哈哈哈"


def test_own_words_keeps_voice_transcript():
    assert own_words("[语音 8 秒，带笑，听起来挺开心：我下周一入职新公司]") == "我下周一入职新公司"
    assert own_words("[语音：到家了]") == "到家了"
    assert own_words("[语音]") == ""


def test_own_words_unclosed_tail():
    # 一条消息最多存 500 字：结尾可能是半截方括号
    assert own_words("我明天请假 [链接：公众号《某公司宣布裁员》正文开头：据悉该公司将在下月") == "我明天请假"
    assert own_words("普通的话，带个 [ 没闭合的括号") == "普通的话，带个 [ 没闭合的括号"


def _rows(*items):
    return [{"id": i + 1, "role": "user", "user_id": uid, "content": c} for i, (uid, c) in enumerate(items)]


def test_quote_inside_note_is_not_his_words():
    rows = _rows((FRIEND, "[图片：朋友圈截图「我下个月去日本留学」]"),
                 (FRIEND, "看这个 [链接：B站视频《搬家记》，你点开看过了，讲的是：博主上个月搬到了成都]"),
                 (FRIEND2, "[回复你的「我在腾讯实习」] 真的假的"))
    assert find_quote("我下个月去日本留学", rows) is None
    assert find_quote("我下个月去日本留学", rows, own=False)["id"] == 1
    v = vet_fact("下个月去日本留学", "我下个月去日本留学", FRIEND, "self", rows)
    assert v["src"] == "guess" and "不是他自己说的" in v["why"] and v["row"]["id"] == 1      # 留着门牌，但只算猜
    v = vet_fact("上个月搬到了成都", "博主上个月搬到了成都", FRIEND, "self", rows)
    assert v["src"] == "guess"
    v = vet_fact("在腾讯实习", "我在腾讯实习", FRIEND2, "self", rows)                        # 引用的是她的话，不是他说的
    assert v["src"] == "guess"


def test_quote_in_own_words_still_works():
    rows = _rows((FRIEND, "我下个月去日本留学 [图片：机票截图「东京 成田」]"),
                 (FRIEND, "[语音 5 秒：我养了一只橘猫]"))
    v = vet_fact("下个月去日本留学", "我下个月去日本留学", FRIEND, "self", rows)
    assert v["src"] == "self" and v["row"]["id"] == 1
    v = vet_fact("养了一只橘猫", "我养了一只橘猫", FRIEND, "self", rows)
    assert v["src"] == "self" and v["row"]["id"] == 2


def test_intent_and_joke_only_read_own_words():
    # 链接概括里的“打算”不该让他的事两周后过期；图上的 doge 不该把他的话当玩笑
    rows = _rows((FRIEND, "我在学滑雪 [链接：公众号《新手指南》正文开头：打算入门的朋友可以先准备装备]"),
                 (FRIEND, "我养了只柯基 [表情包：doge 狗头]"))
    v = vet_fact("在学滑雪", "我在学滑雪", FRIEND, "self", rows)
    assert v["src"] == "self" and v["until_days"] == 0
    v = vet_fact("养了只柯基", "我养了只柯基", FRIEND, "self", rows)
    assert v["src"] == "self"


def test_daily_review_rejects_quotes_from_brackets(cfg, brain):
    """42.0 每天的复核也守同一条：来源写“本人说的”，引文就得是他自己打的字；方括号里的图 / 截图 / 链接 / 引用不算。"""
    from aigroup.memory import review as R

    from conftest import FRIEND, GROUP, _gc
    gc, _ = _gc(cfg, brain)
    m1 = gc._record(GROUP, FRIEND, "小王", "看看这个 [图片：一张海报｜字：周六晚上八点羽毛球馆见]")
    m2 = gc._record(GROUP, FRIEND, "小王", "[语音转文字：我周六晚上去打羽毛球] 你们来不来")
    ap = R.Applier(gc.db, gc.memory, GROUP, gc.cfg.tz, dry=True)
    res = ap.run({"gid": GROUP, "to_id": m2, "facts": [
        {"op": "add", "about": FRIEND, "source": "self", "importance": 2, "text": "周六晚上八点去羽毛球馆", "msg": m1, "quote": "周六晚上八点羽毛球馆见"},
        {"op": "add", "about": FRIEND, "source": "self", "importance": 2, "text": "周六晚上去打羽毛球", "msg": m2, "quote": "我周六晚上去打羽毛球"},
        {"op": "add", "about": FRIEND, "source": "guess", "importance": 1, "text": "发过一张羽毛球活动的海报", "msg": m1, "quote": "一张海报"},
    ]})
    whys = [str(x.get("why")) for x in res.get("rejected") or []]
    assert len(whys) == 1 and "引文在方括号里" in whys[0], whys                        # 图里的字不算他说的；语音转写算；写成“猜的”可以引

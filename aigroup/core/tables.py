"""42.1 数据清单：库里每一张表归谁管、存什么、留多久、删一个人 / 删一个群的时候怎么办。

- memory/forget.py 照这张清单删，不再自己写名单（以前手写的名单漏了 23 张表里的东西）。
- 只有主人能直接写自己的表，别的模块要写就叫主人的函数；还在直接写的外人登记在 also 里，只减不增。
- docs/数据清单.md 是照它生成的（python scripts/data_map.py --write）。
- 加一张表、加一列：在这里登记。没登记，或者哪一列看着像人（编号、名字、一段话）却没说怎么办，tests/group/test_tables.py 会红。

删一个人时，一张表里的列分这几种：
  own    这一列是他的编号：整行是他的，删
  asked  这一列只写了名字：是他的名字，整行删
  via    这一列指着一条聊天（qq_group_messages.id）：那条是他说的，整行跟着删
  among  名单，几个人的话混在一行里：有他，整行删
  only   名单，谁说过 / 谁发过：把他拿掉；拿掉以后没人了，整行删
  trim   名单：只把他拿掉
  blank  只是个编号：抹掉，行留着（算数用）
  cut    她记的东西：他说的那几行、提到他的句子去掉；整格都没了，整行删
  words  日志、打分：一样去掉，行留着（上面的数字算数用）
  said   一串原话（例句、表情包前面那几句）：他用过这个词、发过这张图的，整格清空；没有的，夹着他的话的那几句去掉
  other  不动的字：别人自己说的话、别人发的图和文件、公开的新闻和网页
  theirs 不是列，是条件：符合的行是别人自己说的（别人设的提醒），不动
cut、words 里除了提到他的句子，他的原话也去掉——没带名字也认得出（和他说过的一字不差、够长、别人没说过）。
没列出来又不在 PLAIN 里的文字列，运行时按 words 办（宁可多去掉几句），测试会让你补登记。
"""
from __future__ import annotations

from dataclasses import dataclass

MSG = "qq_group_messages"
HERS = "是她自己的那条"                        # msg_id / her_ids 指的是她说的话，不是群友的


@dataclass(frozen=True)
class Table:
    name: str
    owner: str
    what: str
    keep: str = "一直"
    own: tuple = ()
    asked: tuple = ()
    via: str = ""
    among: str = ""
    only: tuple = ()
    trim: tuple = ()
    blank: tuple = ()
    cut: tuple = ()
    words: tuple = ()
    said: tuple = ()
    other: tuple = ()
    theirs: str = ""
    also: tuple = ()                            # 除了主人，还有哪几个模块在直接写（只减不增）
    group: str = ""                             # 删一个群时（没有 group_id 这一列的才写）：first / last 开头是条件，list 开头是名单列，keep 是留着
    note: str = ""


# 这些列里不会有人的名字和原话：类型、状态、编号、网址、时间这些
PLAIN = frozenset(("ablated aliases act as_of attr claude city date day descr drift emotion engine feats groups hash hours how human_act human_src judge "
                   "key kind layout main_act main_profile mid mode model outcome path prompt_hash role rubric schema_errs shadow_act shadow_profile site source "
                   "source_site src state status stratum style_src repeat tags timing topic_id trace updated url usage valid_to wxid").split())
# 看着像人的列：每一处都得说清楚怎么办
PERSON = frozenset("user_id uid target_uid subject_id speaker_id speakers users heard_by who asker asker_uid by_user target_name msg_row msg_id".split())

_T = (
    # ---- M1 接入 ----
    Table("ids", "M1", "微信号和编号的对照（在 data/wechat/ids.db）", group="keep", other=("wxid",),
          note="删人时留着：没有它，他再说一句话就成了新的人，“别理我”和“删过记录”都认不出来了"),
    Table("qq_actions", "M1", "她往外发的每一条的账", words=("text", "why")),
    # ---- M2 看到 ----
    Table("qq_images", "M2", "图的描述和认出来的字", "跟着那条聊天", via="msg_row", asked=("who",), other=("gist", "line", "ocr", "info", "deep"), also=("M6",),
          note="每天复核会改认错的描述（能整次退回）"),
    Table("qq_files", "M2", "被叫到看过的文件正文", "跟着那条聊天", own=("user_id",), via="msg_row", other=("who", "name", "text")),
    Table("qq_articles", "M2", "被问到读过的文章全文", "跟着那条聊天", own=("user_id",), via="msg_row", other=("who", "title", "text")),
    # ---- M3 时机 ----
    Table("qq_gate_log", "M3", "每次要不要说的判断", "90 天", words=("why", "appraise", "human_why", "listener"), also=("M10",), note="标注（该接 / 不该插）写在这张表上"),
    # ---- M4 说话 ----
    Table("qq_trace", "M4", "每一轮的完整记录：给模型看的、模型写的、发出去的", "14 天", words=("why", "messages", "raw", "plan", "sent", "quality")),
    Table("qq_prompt", "M4", "系统提示的底稿（同一份只存一次）", "跟着上一张", words=("text",), group="last hash NOT IN (SELECT prompt_hash FROM qq_trace)"),
    Table("qq_check_log", "M4", "发前检查命中了哪条", other=("name",), words=("text", "detail")),
    Table("qq_asks", "M4", "问过谁、什么事别再问", own=("target_uid",), words=("text", "terms")),
    # ---- M5 身份和关系 ----
    Table("qq_closeness", "M5", "和每个人多熟", own=("user_id",), group="last user_id NOT IN (SELECT user_id FROM qq_people)"),
    # ---- M6 记忆 ----
    Table("qq_people", "M6", "人名册：名字、外号、说了多少、最新那份画像", own=("user_id",), other=("name",), cut=("note", "profile"),
          group="last user_id NOT IN (SELECT user_id FROM qq_profiles) AND user_id NOT IN (SELECT user_id FROM qq_group_messages)"),
    Table("qq_profiles", "M6", "每个人在每个群的画像", own=("user_id",), cut=("note", "profile")),
    Table("qq_profile_versions", "M6", "画像的旧版", "最近 20 版", own=("user_id",), cut=("profile",)),
    Table("qq_facts", "M6", "记下的事", "一直，慢慢变淡", own=("subject_id", "speaker_id"), via="msg_id", trim=("heard_by",), cut=("text",), words=("quote", "review")),
    Table("qq_embed", "M6", "聊天的向量", "跟着那条聊天", via="msg_id"),
    Table("qq_episodes", "M6", "带出处的聊天摘要", among="speakers", cut=("lines",)),
    Table("qq_expressions", "M6", "学到的说法", only=("users",), words=("situation", "style")),
    Table("qq_jargon", "M6", "黑话、外号和例句", only=("users",), cut=("term", "meaning"), words=("guess", "by_user"), said=("examples",)),
    Table("qq_lore", "M6", "群里的梗", cut=("keys", "content"), words=("exclude",)),
    Table("qq_stickers", "M6", "表情包、谁发过、在什么话后面发", only=("users",), said=("contexts",), other=("meaning", "text_on"), group="list groups",
          note="只有他一个人发过的，图片文件一起删"),
    Table("qq_forgotten", "M6", "删掉的事留个指纹，免得又学回来", cut=("text", "keys")),
    Table("qq_knowledge", "M6", "查过、看来的知识", cut=("topic", "summary"), words=("keys", "query")),
    Table("qq_ledger", "M6", "查证过的事实", words=("entity", "value")),
    Table("qq_mem_runs", "M6", "每次复核的记录", words=("note",)),
    Table("qq_mem_ops", "M6", "复核每一步改前改后（退回用）", cut=("op", "why", "target", "before", "after"),
          group="first run_id IN (SELECT id FROM qq_mem_runs WHERE group_id=:g)"),
    Table("qq_mem_standby", "M6", "后备复核的操作单", cut=("sheet",), words=("rejected",)),
    # ---- M7 查资料 ----
    Table("qq_deep_reports", "M7", "认真查的报告", "30 天", asked=("asker",), words=("goal", "title", "verdict", "session")),
    Table("qq_where", "M7", "谁在哪个城市", own=("user_id",), words=("why",), group="last user_id NOT IN (SELECT user_id FROM qq_people)"),
    # ---- M8 主动 ----
    Table("qq_plans", "M8", "约好的事和提醒", own=("user_id",), asked=("who",), blank=("asker", "asker_uid"), cut=("what",), theirs="source='tool'", also=("M6",),
          note="每天复核会取消、改日子（能整次退回）。别人设的提醒里提到他的不动"),
    Table("qq_promises", "M8", "她答应要做的事", own=("target_uid",), asked=("target_name",), cut=("text", "question"), words=("note",)),
    Table("qq_feed", "M8", "刷到的新闻", "20 天", other=("topic", "title", "snippet")),
    # ---- M10 评测 ----
    Table("qq_reply_effect", "M10", "她说完有没有人接", "180 天", blank=("target_uid",), other=("her_ids",), words=("text",)),
    Table("qq_events", "M10", "进安静期、用过哪个功能这类小事", words=("note",)),
    Table("qq_human_score", "M10", "打分和当时的前几句", trim=(), other=("msg_id",), words=("said", "context", "better", "pick"), also=("M6",), note="每天复核往里打分（能整次退回）"),
    Table("qq_audit", "M10", "你的改判", other=("msg_id",), words=("said", "verdict")),
    Table("qq_gold", "M10", "冻结的考题", other=("label",)),
    Table("qq_pairs", "M10", "二选一", words=("a", "b"), group="first substr(trace, 1, 4) = printf('%04d', :g % 10000)"),
    Table("qq_shadow", "M10", "陪跑模型写的", words=("main_raw", "shadow_raw", "error", "verdict", "judge_note")),
    Table("qq_spot", "M10", "每天抽查的对错", words=("note",)),
    # ---- M12 底座 ----
    Table(MSG, "M12", "聊天记录", "一直（小屋里能设只留几天）", own=("user_id",), other=("name", "role", "content"),
          note="写在 core/chatlog.py。她回他的话、她的话里提到他的也去掉；别人的话不动，只抹掉引用他的那几个字"),
    Table("kv", "M12", "零碎：群笔记、心情、安静期、统计、看过的图的缓存", "统计 60 天，其余一直", cut=("v",), other=("k",),
          note="键里带他编号的整条删；值里提到他的，照 cut 办"),
)
TABLES = {t.name: t for t in _T}

# kv 里删人时不动的：他自己的意思（别理我）、免得又被灌回来的记号、你自己写的设定
KV_KEEP = ("qq_optout_", "qq_seeded_", "qq_wiped", "web_overrides", "persona_versions", "persona_proposals", "mem_review_to_")


def rule(name: str) -> Table:
    """没登记的表（测试会红，但线上不能因此漏删）：只登记名字，列由 forget 按名字认。"""
    return TABLES.get(name) or Table(name, "", "（没登记）")

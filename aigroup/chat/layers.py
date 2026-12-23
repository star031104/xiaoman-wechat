"""GroupChat 的 Mixin 按“她怎么过一天”分成 7 层，外加一个底座（35.0 起；37.0 把按版本号起名的六个文件改成按功能起名）。

  看到   Senses     收消息、补历史、看图看视频听语音、点开链接、刷到的东西、被叫到才打开的文件（ingest、feed、vision、files）
  时机   Timing     攒一批 → 读局面 → 算该不该说 → 冷场冒泡、等等再说、说多了收着
                    （idle、listener、pacing 攒批、restraint 安静期和额度、room 局面判断、followups 约定和打气、empathy 读情绪）
  说话   Voice      拼提示词 → 问大模型（写 3 句）→ 每句过规则、挑一句 → 发出去、记账（prompt、speak、checks、choose、slips、outbox、promise、meme）
  身份   Identity   人设 v2、关系四档、按钮梗、情绪、想念（character）+ 她自己的经历（autobio）+ 人物慢慢长（grow）
  关系   Social     群友画像、熟悉度、关系网、像人指标（people、social、insight、humane）
  记忆   Recall     整理印象 / 记的事、带出处的摘要、说话风格、“刚才聊了啥”（digest、episodes、style、recap），
                    约好的事和提醒、答应过的事（plans、promises，43.0 起在这里记，到点去做还在 grow、followups、promise）
  工具   Tools      联网查资料、研究员、看效果、每周评测、影子对比、运维体检（net、agent、feedback、eval、shadow、ops）
  底座   Common     读最近的聊天记录、认称呼、记一条消息（common，42.1）：谁都能叫，它不叫别人

37.0 改名对照（只改名字，方法一个没动）：v33 → character、v35 → pacing、v352 → restraint、v36 → room、
v362 → followups、v363 → empathy；对应的测试 test_v330 / v350 / v352 / v36 / v362 / v363 / v364 / v366 →
test_character / pacing_layers / restraint / room / followups / empathy / ocr / slips_voice。

43.0 群友说了一句以后谁要听，写在下面的 HEARD 表里：看到那边只管看，不用知道记忆、查资料那几块谁要用。

规则：Mixin 之间不许有同名方法（tests/test_pacing_layers.py 会查），所以分组的先后不影响行为。
"""
from __future__ import annotations

from aigroup.agent.deep import DeepMixin
from aigroup.agent.mixin import AgentMixin
from aigroup.chat.character import CharacterMixin
from aigroup.chat.checks import ChecksMixin
from aigroup.chat.choose import ChooseMixin
from aigroup.chat.common import CommonMixin
from aigroup.chat.empathy import EmpathyMixin
from aigroup.chat.feed import FeedMixin
from aigroup.chat.feedback import FeedbackMixin
from aigroup.chat.articles import ArticlesMixin
from aigroup.chat.files import FilesMixin
from aigroup.chat.followups import FollowupsMixin
from aigroup.chat.grow import GrowMixin
from aigroup.chat.humane import HumaneMixin
from aigroup.chat.idle import IdleMixin
from aigroup.chat.ingest import IngestMixin
from aigroup.chat.insight import InsightMixin
from aigroup.chat.listener import ListenerMixin
from aigroup.chat.meme import MemeMixin
from aigroup.chat.outbox import OutboxMixin
from aigroup.chat.pacing import PacingMixin
from aigroup.chat.prompt import PromptMixin
from aigroup.chat.promise import PromiseMixin
from aigroup.chat.recap import RecapMixin
from aigroup.chat.restraint import RestraintMixin
from aigroup.chat.room import RoomMixin
from aigroup.chat.slips import SlipsMixin
from aigroup.chat.social import SocialMixin
from aigroup.chat.speak import SpeakMixin
from aigroup.chat.vision import VisionMixin
from aigroup.eval.ops import OpsMixin
from aigroup.eval.shadow import ShadowMixin
from aigroup.eval.weekly import EvalMixin
from aigroup.memory.autobio import AutobioMixin
from aigroup.memory.digest import DigestMixin
from aigroup.memory.episodes import EpisodesMixin
from aigroup.memory.people import PeopleMixin
from aigroup.memory.plans import PlanBookMixin
from aigroup.memory.promises import PromiseBookMixin
from aigroup.memory.style import StyleMixin
from aigroup.net.knowledge import NetMixin


# 43.0 群友说了一句（已经记进库里）以后，谁要听：(名字, 补消息时要不要也听, 做什么)。
# 想在每条消息后面做点事，在这里加一行；看到那边（ingest）只叫 heard()，不认识这里的任何一个。
HEARD = (
    ("叫过她几次", True, lambda gc, gid, uid, text, to_her: gc.note_mention(uid) if to_her else None),
    ("他说别理我 / 理我", True, lambda gc, gid, uid, text, to_her: gc.opt_signal(gid, uid, text) if to_her else None),   # 36.0 的规矩，中间断过线
    ("攒够了就整理印象", False, lambda gc, gid, uid, text, to_her: gc._count_for_digest(gid)),
    ("他在哪个城市", False, lambda gc, gid, uid, text, to_her: gc.maybe_where(gid, uid, text)),       # 4.4 “我在珠海出差”
    ("纠正了她记的知识", False, lambda gc, gid, uid, text, to_her: gc.maybe_fix(gid, uid, text)),
)


class Senses(FeedMixin, IngestMixin, VisionMixin, FilesMixin, ArticlesMixin):
    """看到：收消息（ingest）、刷到的候选（feed）、看图（vision，38.2）、被叫到才打开的文件（files，41.0）。"""


class Timing(IdleMixin, ListenerMixin, PacingMixin, RestraintMixin, RoomMixin, FollowupsMixin, EmpathyMixin):
    """时机：冷场冒泡 / 等等再说（idle）、旁听判断（listener）、攒一批再回和说多了收着（pacing）、
    安静期 / 拦过的意思 / 额度按时段摊（restraint）、局面判断（room）、约定和打气（followups）、痛点和情绪（empathy）。"""


class Voice(SpeakMixin, PromptMixin, ChecksMixin, ChooseMixin, SlipsMixin, OutboxMixin, PromiseMixin, MemeMixin):
    """说话：说（speak）、提示词（prompt）、发前检查（checks、slips）、多写几句挑一句（choose，38.3）、发件箱和叫停（outbox）、答应的事（promise）、梗（meme）。"""


class Identity(CharacterMixin, AutobioMixin, GrowMixin):
    """身份：v2 人设和关系四档等（character）、她自己的经历（autobio）、人物慢慢长（grow）。"""


class Social(PeopleMixin, SocialMixin, InsightMixin, HumaneMixin):
    """关系：群友画像（people）、熟悉度（social）、关系网（insight）、像人指标（humane）。"""


class Recall(DigestMixin, EpisodesMixin, StyleMixin, RecapMixin, PlanBookMixin, PromiseBookMixin):
    """记忆：整理印象和记的事（digest）、带出处的摘要（episodes）、说话风格（style）、有人问错过了什么时翻给她看（recap，41.0）。"""


class Tools(NetMixin, AgentMixin, DeepMixin, FeedbackMixin, EvalMixin, ShadowMixin, OpsMixin):
    """工具：联网（net）、研究员（agent）、看效果（feedback）、每周评测（eval）、换模型前的影子对比（shadow）和运维体检（ops）（39.0）。"""


class Common(CommonMixin):
    """底座：读最近的聊天记录、认称呼、记一条消息（common，42.1）。不算一层：每一层都用它。"""
    HEARD = HEARD


LAYERS = (Senses, Timing, Voice, Identity, Social, Recall, Tools)

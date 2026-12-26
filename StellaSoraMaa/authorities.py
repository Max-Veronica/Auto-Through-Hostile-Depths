"""开局「魔王权能」七选一。

名称、技能和效果均按游戏内「魔王权能」选择界面核对。
本模块只提供可选项、说明和输入解析，不发送任何输入。
"""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class AuthorityInfo:
    index: int
    name: str
    skill: str
    kind: str
    effect: str
    short: str
    style: str


AUTHORITIES: tuple[AuthorityInfo, ...] = (
    AuthorityInfo(
        1, "均衡之国的魔王", "和谐天平", "备战·被动",
        "初始额外获得6贤才金币和1个随机的3费成员，3个节点后再获得6金币。",
        "开局多6金+随机3费，3个节点后再得6金",
        "前期经济与战力兼顾",
    ),
    AuthorityInfo(
        2, "本性天真的魔王", "混沌巧舌", "备战·被动",
        "每次进入新节点时，获得1次免费商店刷新；进入第2、第3阶段时，额外获得2次免费商店刷新。",
        "每节点1次免费刷新，进2/3阶段额外2次",
        "免费刷新找牌、追升星",
    ),
    AuthorityInfo(
        3, "指引胜利的魔王", "稳健复盘", "备战·被动",
        "每次进入新节点时，获得2点魔王经验。",
        "每节点多2点魔王经验",
        "稳步升级、提高人口",
    ),
    AuthorityInfo(
        4, "心怀宏伟的魔王", "直觉投资", "备战·被动",
        "贤才金币的利息上限额外+2；进入第2、第3阶段时，额外获得15贤才金币。",
        "利息上限+2，进2/3阶段额外得15金",
        "利息滚雪球；也是原默认选项",
    ),
    AuthorityInfo(
        5, "冠冕附身的魔王", "魔王炫音", "战场·被动",
        "战斗开始第6秒后发动，眩晕全体敌方3秒；我方每有1名3星成员在场，眩晕时间+2秒，敌方眩晕期间受到伤害提升50%；此眩晕结束15秒后再次触发。",
        "开战6秒群晕，3星越多控越久且增伤",
        "3星成型后的群体控制",
    ),
    AuthorityInfo(
        6, "积攒智慧的魔王", "天降正义", "战场·被动",
        "我方成员每累计施放6次技能，对全体敌方造成12%当前生命值的真实伤害，此伤害最高不超出我方全员总攻击力的100%。",
        "全队每放6次技能，对群造成12%当前生命真伤",
        "技能释放频繁的阵容",
    ),
    AuthorityInfo(
        7, "尝试理解的魔王", "绝境鼓舞", "战场·被动",
        "战斗中，首个被击倒的成员立即以当前魔王等级*10%的生命值复活，并获得攻击速度与充能速度+100%。",
        "首个倒下的成员复活，并获得双速+100%",
        "提高容错、防主战减员",
    ),
)

DEFAULT_AUTHORITY = "心怀宏伟的魔王"
ASK_AUTHORITY = "ask"
_BY_NAME = {a.name: a for a in AUTHORITIES}
_BY_INDEX = {a.index: a for a in AUTHORITIES}


def normalize_authority_text(text: str) -> str:
    return re.sub(r"[\s·•,，。.!！:：;；\"“”'‘’()（）\[\]【】]", "", str(text))


def authority_by_name(text: str) -> AuthorityInfo | None:
    """严格按完整官方名称或编号匹配（用于 OCR token → 权能）。"""
    raw = str(text or "").strip()
    if raw in _BY_NAME:
        return _BY_NAME[raw]
    compact = normalize_authority_text(raw)
    if compact in _BY_NAME:
        return _BY_NAME[compact]
    if compact.isdigit() and int(compact) in _BY_INDEX:
        return _BY_INDEX[int(compact)]
    return None


def resolve_authority(value: object) -> AuthorityInfo | None:
    """解析 TOML/CLI/交互输入：1–7、完整官方名、唯一简称。

    ``ask`` 不是权能名称，由启动入口单独处理。无匹配或姓氏不唯一返回 None。
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return _BY_INDEX.get(value)
    raw = normalize_authority_text(str(value))
    if not raw:
        return None
    if raw.isdigit():
        return _BY_INDEX.get(int(raw))
    if raw in _BY_NAME:
        return _BY_NAME[raw]
    # 允许输入唯一简称，例如“冠冕附身”或“自在……”。必须至少2个字；
    # 输入“魔王”会匹配7个，明确判为不唯一，不能随便挑一个。
    if len(raw) >= 2:
        hits = [a for a in AUTHORITIES if raw in a.name or a.name in raw]
        if len(hits) == 1:
            return hits[0]
    return None


def authority_menu() -> str:
    lines = ["可选的7种开局魔王权能："]
    for a in AUTHORITIES:
        lines.append(f"  {a.index}. {a.name}｜{a.skill}：{a.short}")
    return "\n".join(lines)

"""攻略驱动的经营路线（v0.9）。

本模块只承载从《尖兵陷阵全期攻略》、三局通关战报和用户游戏内导入的
「3花令旅团 3骑士精神」v1.0.0 收藏阵容中提炼的确定性规则，不访问网络、
不发送输入，便于离线单测和后续自迭代替换数值。

v0.9 的核心变化：
* 终盘目标是游戏内真实导入的九人阵容，而不只是松散的“攻略好牌集合”。
  见到目标成员即优先纳入；同名可升星时积极购入（本地最多跟踪 9 张）。
* 每个节点都有明确的金币目标 `GOLD_TARGETS[node]`。超过目标的部分用于
  买牌、升星、买经验和付费刷新；低于目标时，关键升星/人口投资仍可破例。
* 免费/限定刷新游戏给多少就用多少，不再人为限制每店 1~2 次。
* 3-7 是最终决战前的冲刺节点：只为预设九人补员/升星、买经验扩人口和
  刷新目标牌花钱，不再买无关牌凑数；余额低于 5 金即停止消费去决战。

这里的“copies/已买”是本地账本从游戏画面证实的购买次数，不是对隐藏库存
或真实星级的假称；开局赠送/事件赠牌可能不在计数中，因此目标牌的前几张
始终给予破例，而不是只在计数恰好 % 3 == 2 时才允许购买。
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from .bonds_data import (
    BOND_DEFINITIONS,
    BOND_DESCRIPTIONS,
    BOND_MEMBERS,
    CHARACTER_BONDS,
    HEROES,
    HERO_ALIASES,
)


# 攻略明示的早期过渡与中后期核心。优先级是经营权重，不是角色绝对强度。
DRAGON_CORE: dict[str, int] = {
    "璟麟": 130,
    "师渺": 124,
    "赤霞": 122,
    "多娜": 108,  # 前期缺前排时很好用；后期属于可被替换的过渡前排
}

BLANK_CORE: dict[str, int] = {
    "尘沙": 152,  # 普通尘沙仍是强力中期前排；源初版本见 TARGET_LINEUP
    "琥珀": 138,
    "鸢尾": 124,
}

# 兼容旧导入/文档；这些牌现在同时属于用户导入的目标九人阵容。
MUST_SUPPORTS: dict[str, int] = {
    "近卫之法": 148,
    "格蕾霍恩": 144,
}

LUXURY_SUPPORTS: dict[str, int] = {
    "缇莉娅": 118,   # 小骑士，激活沐浴恩典 / 骑士精神
    "冬香": 116,     # 花令旅团辅助
    "夏花": 112,     # 花令旅团前排
    "艾蕾": 110,
    "小禾": 108,
    "夏洛克": 104,
}

# 前期没有核心时只允许一张低费占位牌，不追星、不重复买体系外牌。
EARLY_FILLERS: dict[str, int] = {
    "火爆轰炸鸡": 66,
    "风影": 62,
    "卫队侍从": 58,
    "犰鱼": 50,
    "灵巧技工": 50,
    "健壮球手": 48,
    "吸毛毛猫猫": 48,
    "疲惫种业员工": 44,
    "赤砂剑士": 44,
    "卫队骑士": 44,
    "树树鼠战士": 44,
}


# 推荐使用的「组队策略 → 收藏」预设阵容；角色名均按游戏内图鉴核对。
TARGET_LINEUP_NAME = "3花令旅团 3骑士精神"
TARGET_LINEUP_VERSION = "1.0.0"
TARGET_LINEUP_MAIN: tuple[str, ...] = ("尘沙（源初）", "格蕾霍恩", "夏花")
TARGET_LINEUP_SUPPORT: tuple[str, ...] = ("缇莉娅", "近卫之法", "艾蕾", "冬香", "小禾", "夏洛克")
TARGET_LINEUP_MEMBERS: tuple[str, ...] = TARGET_LINEUP_MAIN + TARGET_LINEUP_SUPPORT

# 阵容内优先级：输出/2★必需辅助 > 其余羁绊件。第一张和冲星会再获加权。
TARGET_PRIORITY: dict[str, int] = {
    "尘沙（源初）": 540,  # 视频明示：源初尘沙是最高价值在场输出，抽到即可替换原版
    "近卫之法": 470,
    "格蕾霍恩": 460,
    "缇莉娅": 438,
    "冬香": 426,
    "夏花": 418,
    "艾蕾": 412,
    "小禾": 406,
    "夏洛克": 392,
}

BANK_TARGET = 50  # 旧常量仅保留给旧回放/文档；新经营按 GOLD_TARGETS 分节点预算
THREE_STAR_COPIES = 9
MAX_USEFUL_COPIES = THREE_STAR_COPIES
PAID_REFRESH_COST = 2  # 真机 paid 按钮角标为 2 金；不根据余额臆测成功率
FINAL_CLEAR_NODE = "3-7"
FINAL_CLEAR_EXPLORE_FLOOR = 5

# “进入节点时”希望保有的金币。值不是永远不动的硬下限：关键阵容牌、可升星牌
# 和冲人口仍允许破例；但超出目标的钱必须积极花在发育上，不能无意义滚雪球。
# 前期逐步抬高到约20、中期约30，3-1冲8人口前和第3面后段逐步降低，3-7归零。
GOLD_TARGETS: dict[str, int] = {
    "1-1": 8, "1-2": 10, "1-3": 12, "1-4": 14, "1-5": 16, "1-6": 18, "1-7": 18,
    "2-1": 12, "2-2": 18, "2-3": 24, "2-4": 28, "2-5": 30, "2-6": 30, "2-7": 20,
    "3-1": 12, "3-2": 18, "3-3": 24, "3-4": 24, "3-5": 20, "3-6": 10, "3-7": 0,
}

# 攻略给出的关键人口节点；中间节点平滑外推，最终在 3-7 前达到 9。
LEVEL_SCHEDULE: dict[str, int] = {
    "1-1": 3, "1-2": 3, "1-3": 4, "1-4": 4, "1-5": 5, "1-6": 5, "1-7": 5,
    "2-1": 6, "2-2": 6, "2-3": 6, "2-4": 7, "2-5": 7, "2-6": 7, "2-7": 8,
    "3-1": 8, "3-2": 8, "3-3": 8, "3-4": 8, "3-5": 8, "3-6": 9, "3-7": 9,
}


def stage_of(node: str | None) -> int | None:
    m = re.match(r"\s*([1-3])\s*[-—–]", node or "")
    return int(m.group(1)) if m else None


def phase_of(node: str | None) -> str:
    stage = stage_of(node)
    if stage == 1:
        return "dragon"
    if stage == 2:
        return "blank_transition"
    if stage == 3:
        return "blank_final"
    return "legacy"


def phase_label(node: str | None) -> str:
    return {
        "dragon": "第一面·龙裔开荒与终盘预定",
        "blank_transition": "第二面·转目标阵容",
        "blank_final": "第三面·目标阵容补星与清仓",
        "legacy": "未定位阶段·兼容旧逻辑",
    }[phase_of(node)]


def target_level(node: str | None) -> int | None:
    return LEVEL_SCHEDULE.get(node or "")


def gold_target(node: str | None) -> int:
    """该节点要保留的目标金币；最终决战前 3-7 为 0（清空）。"""
    return int(GOLD_TARGETS.get(node or "", 0))


def is_final_clear(node: str | None) -> bool:
    return node == FINAL_CLEAR_NODE


def final_clear_explore_ready(node: str | None, gold: int | None) -> bool:
    """3-7 是否停止消费直接进决战；只认当前帧实际金币 < 5。"""
    return is_final_clear(node) and gold is not None and gold < FINAL_CLEAR_EXPLORE_FLOOR


def lineup_member(name: str | None, raw_name: str = "") -> str | None:
    """返回该牌对应的导入阵容成员名（源初尘沙单独识别）。

    只把真正带“源初”的尘沙算作终盘目标；普通尘沙仍可作中期空白/百步核心。
    OCR 可能返回全角/半角括号、空格或把前后缀拆开，这里统一去掉分隔符。
    """
    def compact(x: str | None) -> str:
        return re.sub(r"[\s·•,，。.!！:：;；()（）\[\]【】'\"“”‘’]", "", x or "")

    n = compact(name)
    r = compact(raw_name)
    if "尘沙" in n or "尘沙" in r:
        if "源初" in n or "源初" in r:
            return "尘沙（源初）"
    for member in TARGET_LINEUP_MEMBERS:
        if member == "尘沙（源初）":
            continue
        key = compact(member)
        if key and (key == n or key == r or key in n or key in r):
            return member
    return None


def lineup_role(name: str | None, raw_name: str = "") -> str | None:
    member = lineup_member(name, raw_name)
    if member in TARGET_LINEUP_MAIN:
        return "main"
    if member in TARGET_LINEUP_SUPPORT:
        return "support"
    return None


# v1.0：官方 CN 表里全部 37 个羁绊的“价值权重”。权重只表达本程序在经营
# 中的偏好（不是隐藏战斗公式）：终盘九人互相咬合的骑士/花令/沐浴/绮丽最高，
# 前期龙裔、中期空白/百步也高；其余羁绊保留较低基础权重，保证任何可用组合
# 都能被评估，而不是永远只认导入阵容里的九张。
BOND_WEIGHTS: dict[str, int] = {
    "空白旅团": 108, "万送屋": 38, "花令旅团": 96, "恩赐意志": 46,
    "齿轮转转": 44, "帝国卫队": 58, "地理协会": 12, "自由旅人": 18,
    "灰风俱乐部": 62, "联合种业": 42, "森林朋友": 28, "夏洛克": 50,
    "生存达人": 42, "沐浴恩典": 78, "百步穿杨": 86, "巅峰战士": 34,
    "魅力满溢": 38, "人多势众": 42, "摸鱼高手": 24, "龙裔": 92,
    "白猫剧团": 36, "沙蝎佣兵团": 58, "黎明近卫": 40, "航海专家": 32,
    "王牌特工": 42, "指挥官": 48, "绮丽魔法": 62, "火力压制": 72,
    "学富五车": 34, "美食鉴赏家": 32, "骑士精神": 98, "武器大师": 30,
    "守夜人": 68, "搞个大新闻": 14, "千变忍者": 18, "忍道传承": 24,
    "本尊驾到": 62,
}
if set(BOND_WEIGHTS) != set(BOND_DEFINITIONS):
    raise RuntimeError("BOND_WEIGHTS 必须覆盖官方表的全部羁绊")


def canonical_hero_name(name: str | None, raw_name: str = "") -> str:
    """将 OCR 别名/旧译名映射到官方 CN 表的角色名（源初单独保留）。"""
    member = lineup_member(name, raw_name)
    if member:
        return member
    for candidate in (name, raw_name):
        if not candidate:
            continue
        text = re.sub(r"[\s·•,，。.!！:：;；'\"“”‘’]", "", str(candidate))
        text = text.replace("(", "（").replace(")", "）")
        if text in HEROES:
            return text
        if text in HERO_ALIASES:
            return HERO_ALIASES[text]
    return str(name or "").strip()


def hero_bonds(name: str | None, raw_name: str = "") -> tuple[str, ...]:
    """角色的全部羁绊；未知角色返回空元组，不猜。"""
    return CHARACTER_BONDS.get(canonical_hero_name(name, raw_name), ())


def bond_counts(names: list[str] | tuple[str, ...] | set[str]) -> dict[str, int]:
    """场上不同角色触发的羁绊人数。同名只算一次（同角色不能出场两次）。"""
    counts: dict[str, int] = {}
    seen: set[str] = set()
    for raw in names:
        name = canonical_hero_name(raw)
        if not name or name in seen:
            continue
        seen.add(name)
        for bond in CHARACTER_BONDS.get(name, ()):
            counts[bond] = counts.get(bond, 0) + 1
    return counts


def bond_breakdown(names: list[str] | tuple[str, ...] | set[str]) -> list[dict[str, Any]]:
    """按游戏左侧羁绊面板的口径列出人数、已激活档位及下一档。"""
    rows: list[dict[str, Any]] = []
    for bond, count in bond_counts(names).items():
        thresholds = BOND_DEFINITIONS.get(bond, ())
        active = [t for t in thresholds if count >= t]
        upcoming = [t for t in thresholds if count < t]
        rows.append({
            "bond": bond, "count": count, "thresholds": list(thresholds),
            "active_threshold": active[-1] if active else None,
            "next_threshold": upcoming[0] if upcoming else None,
            "next_needed": (upcoming[0] - count) if upcoming else None,
            "weight": BOND_WEIGHTS.get(bond, 30),
        })
    return sorted(rows, key=lambda r: (-(r["active_threshold"] or 0), -(r["next_threshold"] or 99), r["bond"]))


def bond_synergy(names: list[str] | tuple[str, ...] | set[str]) -> int:
    """队伍羁绊综合分。

    每有 1 名成员先得一份基础权重；每跨过一个激活门槛再奖 2 份，因此
    “2/2 即将成型”的增量明显高于再拿一个不相干 1/4 的单卡。它只用于比较
    上阵/换人前后的相对收益，不是对实际伤害的数值宣称。
    """
    total = 0
    for bond, count in bond_counts(names).items():
        thresholds = BOND_DEFINITIONS.get(bond, ())
        active = sum(1 for t in thresholds if count >= t)
        total += BOND_WEIGHTS.get(bond, 30) * (count + 2 * active)
    return total


@dataclass(frozen=True)
class OfferDecision:
    """对一张可购买商店牌的攻略判断。"""
    allowed: bool
    score: int
    reason: str
    copies: int = 0
    next_star: bool = False
    max_copies: int = 3
    lineup: bool = False
    gold_target: int = 0


def _guide_table(phase: str) -> dict[str, int]:
    if phase == "dragon":
        return {**TARGET_PRIORITY, **DRAGON_CORE, **EARLY_FILLERS}
    return {**TARGET_PRIORITY, **BLANK_CORE, **EARLY_FILLERS}


def guide_names() -> set[str]:
    return set(DRAGON_CORE) | set(BLANK_CORE) | set(MUST_SUPPORTS) | set(LUXURY_SUPPORTS) | set(EARLY_FILLERS) | set(TARGET_PRIORITY)


def assess_offer(
    name: str | None,
    raw_name: str,
    *,
    node: str | None,
    copies: int,
    gold: int,
    cost: int,
    roster_filled: int = 0,
    roster_cap: int | None = None,
    trial: bool = False,
    on_field: bool = False,
    observed_copies: int = 0,
) -> OfferDecision:
    """按 v0.9 金币目标与导入阵容判断一张牌是否购买、为什么。

    `copies` 是本地账本已证实的购买次数（不含开局/事件赠牌）。目标成员的
    前九张均视为向 2★/3★ 成长；3-7 只买预设九人补星/买经验，不再买
    非目标牌凑数；当前金币低于 5 时停止消费。
    """
    phase = phase_of(node)
    target = gold_target(node)
    member = lineup_member(name, raw_name)
    # 购买次数不是当前持有量：开局/事件赠牌、主动卖牌都会让它偏离真实星级。
    # 真机观测到的同名牌数量用于判断“下一张是否正好升星”；取二者较大值，
    # 既兼容未探测身份的回放，也不会因已卖出的旧购买一直误报差一张升星。
    held = max(int(copies or 0), int(observed_copies or 0))

    if phase == "legacy":
        return OfferDecision(False, 0, "未定位阶段", gold_target=target)
    if trial or not name or cost <= 0 or gold < cost:
        return OfferDecision(False, 0, "试用水牌/未识别/金币不足", gold_target=target)
    if is_final_clear(node) and final_clear_explore_ready(node, gold):
        return OfferDecision(False, 0, f"3-7余额{gold}金低于{FINAL_CLEAR_EXPLORE_FLOOR}金：停止买牌，去决战", gold_target=target)

    # 已在主战/后援位置上、且再买一张就会升星的人，是可见的即时战力提升。
    # 放在最前（仅低于3-7低金停手）可跨过中期“不再投资旧龙裔”的一般规则，
    # 且分数高于其它新牌/刷新，不再为了利息让过渡核心卡在差一张。
    if on_field and held > 0 and held % 3 == 2 and held < MAX_USEFUL_COPIES and phase != "legacy":
        base = (
            TARGET_PRIORITY.get(member or "", 0)
            or DRAGON_CORE.get(name, 0)
            or BLANK_CORE.get(name, 0)
            or LUXURY_SUPPORTS.get(name, 0)
            or EARLY_FILLERS.get(name, 0)
            or 60
        )
        return OfferDecision(
            True, 2000 + base,
            f"在场升星优先：{name}已持有{held}张，下一张即升星，直接提升当前上场战力；高于吃利息/刷新",
            held, True, MAX_USEFUL_COPIES, bool(member), target,
        )

    # 3-7 决战前冲刺：钱必须转化为预设九人的升星或买经验扩人口。任何
    # 不在九人里的牌即使能买得起也不买，避免把11金刷成一手无关牌。
    if is_final_clear(node):
        if member:
            base = TARGET_PRIORITY.get(member, 350)
            next_star = held > 0 and held % 3 == 2
            max_copies = MAX_USEFUL_COPIES
            if held >= max_copies:
                return OfferDecision(False, 0, f"3-7决战前冲刺：{member}已持有/买满{max_copies}张，不再重复投入；不买无关牌", held, False, max_copies, True, target)
            score = base + (45 if held == 0 else 0) + (160 if next_star else 0) + (20 if on_field else 0)
            return OfferDecision(True, score, f"3-7决战前冲刺：买入预设阵容{member}提升星级/战力", held, next_star, max_copies, True, target)
        return OfferDecision(False, 0, "3-7决战前冲刺：只买预设九人补星或买经验，不买无关牌凑数", gold_target=target)

    table = _guide_table(phase)
    if member is None and name not in table:
        return OfferDecision(False, 0, "不属于攻略/导入阵容目标", gold_target=target)
    if member is None:
        # table only contains regular (non-source) cards here.
        if name not in table:
            return OfferDecision(False, 0, "不属于攻略/导入阵容目标", gold_target=target)
    base = TARGET_PRIORITY.get(member, 0) if member else table[name]
    next_star = held > 0 and held % 3 == 2
    surplus_ok = gold - cost >= target

    if member is not None:
        # 目标九人：遇到就拿，并积极把同名从1★推到2★；本地跟踪到9张（3★素材量）。
        # 不因“保留50金”看着第二/第三张同名牌离开。2★后的继续追星也以打法优先，
        # 当余额已很低且棋池/人口有压力时仍由“先补新阵员”的分数自然排序。
        max_copies = MAX_USEFUL_COPIES
        if held >= max_copies:
            return OfferDecision(False, 0, f"已收{held}张{member}，达到本地跟踪上限", held, False, max_copies, True, target)
        new_bonus = 48 if held == 0 else 0
        star_bonus = 160 if next_star else 0
        if on_field:
            star_bonus += 20
        # 越缺的阵容成员越优先；仍保留攻略的成员权重次序。
        score = base + new_bonus + star_bonus
        why = "导入阵容核心，优先纳入并主动升星" if held else "导入阵容新成员，立刻纳入培养"
        return OfferDecision(True, score, why, held, next_star, max_copies, True, target)

    if phase == "dragon":
        if name in EARLY_FILLERS:
            underfilled = roster_cap is not None and roster_filled < roster_cap
            ok = copies == 0 and underfilled and gold - cost >= 0
            return OfferDecision(ok, base, "仅补空位的一张低费过渡" if ok else "过渡牌已有/已满员，不追买", copies, False, 1, False, target)
        max_copies = 3  # 过渡龙裔只追第一张2★，不拿它们追3★
        if held >= max_copies:
            return OfferDecision(False, 0, f"过渡龙裔已收{held}张，不继续投入", held, False, max_copies, False, target)
        # 第一面前期允许主动凑龙裔2★；不在资金尚可时机械攒钱导致空场。
        allowed = surplus_ok or copies < max_copies
        score = base + (30 if next_star else 0) + (12 if held == 0 else 0)
        why = "前期龙裔过渡/冲刺2★" if allowed else f"保留{target}金"
        return OfferDecision(allowed, score, why, held, next_star, max_copies, False, target)

    # 第二/三面：不再买前期龙裔；普通尘沙/琥珀/鸢尾作为目标阵员未到齐时的过渡核心。
    # 它们也允许主动凑2★，但权重低于导入阵容成员。
    if name in DRAGON_CORE or name in EARLY_FILLERS:
        return OfferDecision(False, 0, "进入转型期，不再投资旧龙裔/低费过渡", copies, False, 1, False, target)
    if name not in BLANK_CORE:
        return OfferDecision(False, 0, "不在当前转型目标", gold_target=target)
    underfilled = roster_cap is None or roster_filled < roster_cap
    max_copies = 3
    if held >= max_copies:
        return OfferDecision(False, 0, f"过渡核心已收{held}张，不再追加", held, False, max_copies, False, target)
    allowed = underfilled or held < 2
    score = base + (30 if next_star else 0) + (10 if held == 0 else 0)
    why = "转型期普通尘沙/琥珀/鸢尾，补位并冲2★" if allowed else f"阵容已满，保留{target}金等目标牌"
    return OfferDecision(allowed, score, why, held, next_star, max_copies, False, target)


def refresh_allowance(kind: str | None, node: str | None, used: int, gold: int | None,
                      *, paid_enabled: bool) -> tuple[bool, str]:
    """刷新策略（v0.9）。

    * 限定/免费：只要游戏画面仍显示这一按钮就一直用，不人为设每店 1~2 次上限。
    * 付费：花的是目标金币之上的盈余；3-7 可用余钱找预设阵容升星，但
      当前金币低于 5 就停止刷新/消费，保留余额进决战。
    * `used` 仅用于说明，可作为同节点已点击次数；不再用硬上限阻挡高金发育。
    """
    if not kind:
        return False, "当前没有刷新按钮"
    phase = phase_of(node)
    target = gold_target(node)
    if final_clear_explore_ready(node, gold):
        return False, f"3-7余额{gold}金低于{FINAL_CLEAR_EXPLORE_FLOOR}金：停止刷新/消费，直接去决战"
    if kind in {"limited", "free"}:
        if phase == "legacy":
            return True, "旧逻辑兼容：使用免费/限定刷新"
        return True, f"{phase_label(node)}：使用免费{kind}刷新（本节点已点{used}次）；不消耗金币"
    if kind == "paid":
        if not paid_enabled:
            return False, "未开启盈余刷新"
        if phase == "legacy":
            return (gold is not None and gold >= PAID_REFRESH_COST), "旧逻辑付费刷新需够2金"
        if gold is None or gold < PAID_REFRESH_COST:
            return False, "金币不足2，无法付费刷新"
        if is_final_clear(node):
            return True, f"3-7决战前冲刺：用付费刷新寻找预设九人补星，当前{gold}金，低于{FINAL_CLEAR_EXPLORE_FLOOR}金停手"
        if gold - PAID_REFRESH_COST >= target:
            return True, f"花{target}金目标之上的盈余刷新（当前{gold}金，留{target}）"
        return False, f"刷新后会低于节点目标{target}金；仅保留目标金，不硬刷"
    return False, "未知刷新类型"


# v0.8 站位（来自实际运行 + 攻略参考）：只有上排三个“主战”会实际出场；
# 下排是后台施法的后援。这里只给站位/装备顺序打分，不声称拥有角色的隐藏数值。
FRONT_PRIORITY: dict[str, int] = {
    "尘沙": 220,       # 源初/普通尘沙都是强力在场输出，优先前排
    "格蕾霍恩": 185,
    "多娜": 175,
    "夏花": 165,
    "赤霞": 150,
    "璟麟": 145,
    "师渺": 140,
    "特丽莎": 118,
    "风影": 105,
    "火爆轰炸鸡": 88,
    "卫队侍从": 88,
    "健壮球手": 82,
    "灵巧技工": 78,
    "树树鼠战士": 78,
    "吸毛毛猫猫": 76,
    "疲惫种业员工": 66,
    "犰鱼": 60,
}

BACK_PRIORITY: dict[str, int] = {
    "近卫之法": 220,
    "琥珀": 210,
    "缇莉娅": 185,
    "冬香": 175,
    "格蕾霍恩": 170,
    "艾蕾": 160,
    "鸢尾": 155,
    "小禾": 145,
    "夏洛克": 140,
    "荒漠之眼": 135,
    "犰鱼": 115,
    "卫队侍从": 105,
    "吸毛毛猫猫": 100,
}


def _plain_member_name(name: str | None, raw_name: str = "") -> str:
    """把详情 OCR 的“尘沙（源初）”等规范化，用于站位/装备分数。"""
    member = lineup_member(name, raw_name)
    if member == "尘沙（源初）":
        return "尘沙"
    return name or ""


def _non_target_power(name: str, node: str | None) -> int:
    """非九人目标的基础战力代理：费用/品质为主，攻略桥接牌只按阶段加分。

    v0.9.1 的“OCR 类型一票否决”会把 3 费平衡型尘沙压到 1 费承伤白牌之下；
    反之旧名单又让后援型赤霞永远换不下 1 费白板。这里用静止的官方费用/
    品质做粗粒度强度，再叠加当前阶段真正需要的体系权重，位置类型只做乘区。
    """
    canonical = canonical_hero_name(name)
    n = _plain_member_name(name)
    meta = HEROES.get(canonical)
    if meta:
        power = int(meta["cost"]) * 28 + int(meta["rarity"]) * 9 + 12
    else:
        power = 82 if (n in FRONT_PRIORITY or n in BACK_PRIORITY or n in EARLY_FILLERS) else 70
    phase = phase_of(node)
    if phase == "dragon":
        power += DRAGON_CORE.get(n, 0)
        if n in BLANK_CORE:
            power += BLANK_CORE[n] * 3 // 10
    elif phase in {"blank_transition", "blank_final"}:
        power += BLANK_CORE.get(n, 0)
        if phase == "blank_transition" and n in DRAGON_CORE:
            # 二面前段仍有少量旧龙裔余温；后段会被目标/空白自然淘汰。
            power += max(0, DRAGON_CORE[n] - 55) // 2
    return power


def _role_affinity(archetype: str, *, front: bool, name: str = "") -> float:
    """站位适配乘区。

    百分比的底来自实机详情 OCR 的中文定位；官方表 Type=3“平衡型”只作为
    中性底，不直接等价于“该放前排”。攻略明确点名的桥接牌再做小幅人工
    偏好：琥珀/鸢尾放后排，尘沙/多娜/格蕾霍恩放前排，璟麟/师渺偏前。
    """
    if "后援" in archetype or "支援" in archetype:
        affinity = 0.65 if front else 1.18
    elif "承伤" in archetype or "主战型" in archetype:
        affinity = 1.10 if front else 0.82
    else:
        affinity = 1.0
    if name in {"琥珀", "鸢尾"}:
        # 攻略明示“前排尘沙、后排琥珀”；二者同为平衡型，仅靠 OCR 类型
        # 分不出站位，必须给这类牌明确的阵型倾向，避免把核心后排塞上排。
        affinity *= 0.45 if front else 1.18
    elif name in {"尘沙", "多娜", "格蕾霍恩"}:
        affinity *= 1.25 if front else 0.68
    elif name in {"璟麟", "师渺"}:
        affinity *= 1.12 if front else 0.85
    return affinity


def main_score(name: str | None, archetype: str = "", node: str | None = None) -> int:
    """上排三格适配分（v1.0）：目标主战 > 三费/四费桥接核心 > 低费过渡。

    只有上排三格实际出场。官方费用/品质先决定基础战力，再乘 OCR 的定位
    适配；导入阵容的九人仍由角色权重明确区分，不把纯后援塞进主战。
    """
    member = lineup_member(name)
    n = _plain_member_name(name)
    if member in TARGET_LINEUP_MAIN:
        return 600 + FRONT_PRIORITY.get(n, 0)
    if member in TARGET_LINEUP_SUPPORT:
        return 55
    return round(_non_target_power(name or "", node) * _role_affinity(archetype, front=True, name=n))


def back_score(name: str | None, archetype: str = "", node: str | None = None) -> int:
    """下排六格适配分（v1.0）：目标后援最高；高费桥接/赤霞等可替换白板。"""
    member = lineup_member(name)
    n = _plain_member_name(name)
    if member in TARGET_LINEUP_SUPPORT:
        return 480 + BACK_PRIORITY.get(n, 100) + TARGET_PRIORITY.get(member, 0) // 20
    if member in TARGET_LINEUP_MAIN:
        return 55
    return round(_non_target_power(name or "", node) * _role_affinity(archetype, front=False, name=n))


def equipment_owner_score(name: str | None, node: str | None = None) -> int:
    """装备优先给最可能在战斗里打输出的角色；纯后援不能抢主 C 的装备。

    源初尘沙与普通尘沙同样按最高输出优先级；实际顺延由 policy._equip_target
    的每人3件上限和已装备计数完成。
    """
    member = lineup_member(name)
    n = _plain_member_name(name)
    if member == "尘沙（源初）" or n == "尘沙":
        return 300
    if member in TARGET_LINEUP_MAIN:
        return 220 + FRONT_PRIORITY.get(n, 0) // 20
    if n in {"多娜", "夏花"}:
        return 200 + FRONT_PRIORITY.get(n, 0) // 20
    if n in FRONT_PRIORITY:
        return 100 + FRONT_PRIORITY[n] // 10
    if n in BACK_PRIORITY:
        return 40
    return 70


def bench_keep_score(name: str | None, node: str | None = None) -> int:
    """满板凳时保留哪些牌的优先级；分数越低越先出售。

    未知/非体系牌最低；前期的龙裔过渡次之；目标阵容成员最高，永不优先卖。
    """
    member = lineup_member(name)
    n = _plain_member_name(name)
    phase = phase_of(node)
    if member:
        return 1000 + TARGET_PRIORITY.get(member, 0)
    if phase == "dragon" and n in DRAGON_CORE:
        return 620 + DRAGON_CORE[n]
    if phase != "dragon" and n in BLANK_CORE:
        return 560 + BLANK_CORE[n]
    if n in EARLY_FILLERS:
        return 200 + EARLY_FILLERS[n]
    if n in CARDS_FALLBACK:
        return 120
    return 80


# 只为 bench_keep_score 的“已知但低价值”判断留常量；名单直接取官方图鉴，
# 避免 strategy 导入 catalog 造成循环，也杜绝早期 OCR 错名再次混入策略。
CARDS_FALLBACK = set(HEROES)


def describe_strategy(node: str | None) -> dict[str, Any]:
    """给 CLI / 日志 / 自迭代摘要使用的只读说明。"""
    phase = phase_of(node)
    return {
        "version": "v0.9.1",
        "source": "攻略视频《尖兵陷阵全期攻略》+ 用户导入阵容「3花令旅团 3骑士精神」v1.0.0",
        "node": node,
        "phase": phase,
        "phase_label": phase_label(node),
        "bank_target": BANK_TARGET,
        "gold_target": gold_target(node),
        "final_clear": is_final_clear(node),
        "level_target": target_level(node),
        "lineup_name": TARGET_LINEUP_NAME,
        "lineup_version": TARGET_LINEUP_VERSION,
        "lineup_main": list(TARGET_LINEUP_MAIN),
        "lineup_support": list(TARGET_LINEUP_SUPPORT),
        "priority": _guide_table(phase),
    }

"""尖兵陷阵祝福手册（只收录有截图/视频依据的条目）。

这张表有两个用途：
1. 给程序一个比“底色越贵越好”更可靠的取舍：有些金祝福带明显负面效果。
2. 给日志/维护者查账：某个祝福的文字效果是什么，风险在哪里。

程序并不靠这张表去“猜”按钮是否能点。即使 OCR 把卡名认错，商店当前帧
读到「禁止刷新」或在多次刷新后金币/报价均未变化，仍会停止刷新。
未收录的新祝福按原规则处理；未知不等于安全，也不等于有害。
"""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class BlessingInfo:
    name: str
    seen_quality: str
    tier: str
    effect: str
    risk: str
    source: str
    avoid: bool = False


_LIVE = "游戏画面核对"
_VIDEO = "攻略参考"


BLESSING_BOOK: tuple[BlessingInfo, ...] = (
    # —— 实机/用户反馈确认带限制的条目 ——
    BlessingInfo(
        "封闭建设", "金色", "避免",
        "进入新节点时获得4点经验，但接下来3个节点内商店禁止刷新。",
        "商店右上角变成「禁止刷新」；任何刷新点击都无效。用一点经验换三轮商店冻结，通常得不偿失，优先刷新掉。",
        "游戏画面核对",
        avoid=True,
    ),
    # —— 实机祝福选择画面里实际读到的条目 ——
    BlessingInfo("即刻补给", "铜色", "前期可用", "立即获得1件装备素材。", "一次性收益；装备素材需要再拖给角色并选择铸造方向。", _LIVE),
    BlessingInfo("批量学习", "蓝色", "经济成长", "每合成1个成员，有概率获得2贤才金币。", "需要多次合成才回本，早期收益有延迟。", _LIVE),
    BlessingInfo("魅力征召", "铜色", "即时经济", "立即获得5次商店免费刷新。", "免费次数用完就结束，不直接提升战力。", _LIVE),
    BlessingInfo("荣光：恩赐意志", "金色", "羁绊装备", "获得1个恩赐意志徽章。", "需要上阵合适角色并占装备位才发挥作用。", _LIVE),
    BlessingInfo("连战连捷", "铜色", "条件经济", "接下来首次达成3连胜，获得12贤才金币。", "连败/转场中断会拿不到；当前连胜时价值更高。", _LIVE),
    BlessingInfo("额外犒赏", "铜色", "稳定经济", "战斗胜利时，额外获得1贤才金币。", "无直接负面；收益需靠后续胜场累积。", _LIVE),
    BlessingInfo("额外刷新", "蓝色", "经验联动", "每次购买经验，有概率获得1次免费刷新。", "概率收益，需要持续买经验才触发。", _LIVE),
    BlessingInfo("人才培养", "蓝色", "转生成长", "接下来每当合成2星2费成员，随机获得1个2费成员。", "限定2费成员，需追低费三星才稳定回本。", _LIVE),
    BlessingInfo("精英计划", "蓝色", "经济成长", "接下来每当合成2星3费成员，获得3金币。", "需合成3费2星；前期拿不到立刻收益。", _LIVE),
    BlessingInfo("预制食品技术", "蓝色", "商店倾向", "接下来商店中联合种业成员出现概率提升，获得资深种业员工。", "偏向特定羁绊，偏离主阵容时价值有限。", _LIVE),
    BlessingInfo("危阵重组", "金色", "条件防御", "接下来进入新节点时理智首次小于10，获得2件羁绊装备。", "只有理智跌破10才给装备；接近濒死时是保险，状态健康时可能整局不触发。", _LIVE),
    BlessingInfo("以神之名", "金色", "特定羁绊", "恩赐意志羁绊达成计数+1。", "只对已有/计划中的恩赐意志阵容有价值。", _LIVE),
    BlessingInfo("命运赌约", "蓝色", "理智换经济", "理智变为20，获得30金币。", "若当前理智高于20，会把理智压到20换金币；低理智/临近强敌时要谨慎。", _LIVE),
    # —— 实机未再出现，但攻略视频拍到了完整效果的高风险/条件条目 ——
    BlessingInfo("狡黠的献祭", "金色", "T0/条件高风险", "立即获得5贤才金币，随后交换当前理智值和贤才金币值。", "交换会把理智与金币对调：适合早期低金高理智滚雪球，后期可能把高理智换没；不是纯白赚。", _VIDEO),
    BlessingInfo("超风险财富", "金色", "T1/高风险", "理智变为1，当前拥有的贤才金币变为2倍。", "理智直接变1，容错归零；需要靠高经济迅速成型/有回复手段。", _VIDEO),
    BlessingInfo("狂赌的深渊", "金色", "T1/高风险", "理智立刻变为1，获得50金币。", "理智归1换50金，后续输一场可能终盘；不适合稳定流或低容错局面。", _VIDEO),
    BlessingInfo("再刷一轮", "橙色", "T0/概率联动", "刷新商店时，有概率获得1次免费刷新。", "概率回馈，需持续刷新；本身不直接给战力。", _VIDEO),
    BlessingInfo("偶见稀客", "蓝色可出", "T0/商店质量", "商店有概率出现1个2星成员。", "概率收益；蓝底也要保留，不能只看颜色。", _VIDEO),
    BlessingInfo("熟客折扣", "金色", "T1/长期暖机", "累计刷新20次后，刷新的费用永久-1。", "前20次刷新没有折扣，回本慢；短局/少刷新时价值低。", _VIDEO),
    BlessingInfo("灵光一闪", "金色", "T1/经验成长", "每次刷新商店，有概率获得2经验。", "需多次刷新，前期不直接提升战力。", _VIDEO),
)

_BY_NORMALIZED = {re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", b.name): b for b in BLESSING_BOOK}

# OCR/日志里的常见漏字、冒号、空格变体。只做保守映射，不猜完全无关的名字。
_ALIASES = {
    "荣光恩赐意志": "荣光：恩赐意志",
}

# 这些是“直接让某类操作不可用”的文字证据。即使卡名 OCR 错，也能识别危险卡。
_ABILITY_LOCK_PHRASES = (
    "禁止刷新", "无法刷新", "不能刷新", "不可刷新",
    "禁止出售", "无法出售", "不能出售",
    "禁止上阵", "无法上阵", "不能上阵",
)


def normalize_blessing_name(name: str) -> str:
    return re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", name or "")


def lookup_blessing(name: str) -> BlessingInfo | None:
    key = normalize_blessing_name(name)
    alias = _ALIASES.get(key)
    if alias:
        key = normalize_blessing_name(alias)
    info = _BY_NORMALIZED.get(key)
    if info:
        return info
    # 允许漏掉一个前缀（如「荣光」），但短名不做宽泛包含匹配。
    if len(key) >= 5:
        for full, item in _BY_NORMALIZED.items():
            if key in full or full in key:
                return item
    return None


def ability_lock_from_text(text: str) -> str | None:
    compact = re.sub(r"\s+", "", text or "")
    for phrase in _ABILITY_LOCK_PHRASES:
        if phrase in compact:
            return phrase
    return None


def is_harmful_blessing(name: str, effect_text: str = "") -> bool:
    info = lookup_blessing(name)
    return bool((info and info.avoid) or ability_lock_from_text(effect_text))


def risk_note(name: str, effect_text: str = "") -> str:
    info = lookup_blessing(name)
    if info:
        return info.risk
    phrase = ability_lock_from_text(effect_text)
    if phrase:
        return f"卡面描述出现「{phrase}」，可能让后续操作不可用，应避开。"
    return ""

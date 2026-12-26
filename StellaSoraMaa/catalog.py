"""已记录成员/费用与 OCR 别名。只服务于尖兵陷阵本地策略。

v1.6.1：角色名单只认 `bonds_data.HEROES` 的 64 名游戏内图鉴印字。
早期 OCR 把“犰鱼”认成轨鱼/独鱼，也混入过紫粼/绯红/露露等不存在的条目；
人工顺眼改写的“狐鱼/瑰麟”同样不是游戏文本，只留作输入别名。
费用也全部取官方表，避免旧的 2 费特丽莎/3 费夏洛克等错价影响经营。
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re

from .bonds_data import HERO_ALIASES, HEROES


@dataclass(frozen=True)
class CardInfo:
    name: str
    cost: int
    value: int
    max_copies: int = 3
    why: str = ""


# 经营偏好：只写权重/主动购买上限，不回写角色名与费用。value=0 表示
# 官方名单里存在、可识别，但本地策略不主动购买。2★需同名三张，核心牌可追9张。
_PREFERENCE: dict[str, tuple[int, int, str]] = {
    "尘沙（源初）": (0, 9, "导入阵容核心：源初尘沙，高在场输出；本地跟踪到3★素材量"),
    "尘沙": (100, 3, "空白/百步平衡输出，三费核心"),
    "琥珀": (96, 3, "空白/百步，团队输出与恢复"),
    "多娜": (94, 3, "万送屋/百步，低成本输出"),
    "荒漠之眼": (90, 3, "沙蝎/百步，后援输出"),
    "璟麟": (88, 3, "龙裔/美食，一费核心，前期打工"),
    "格蕾霍恩": (84, 3, "导入阵容：帝国卫队承伤/支援"),
    "近卫之法": (82, 3, "导入阵容：强后援，优先补星"),
    "师渺": (78, 3, "龙裔/学富五车，低费过渡"),
    "岭川": (74, 3, "美食/联合种业，过渡成员"),
    "鸢尾": (68, 3, "导入/空白旅团/沐浴恩典"),
    "特丽莎": (58, 3, "一费万送屋，前期可用"),
    "风影": (56, 3, "一费前期打工，后期可替换"),
    "卫队侍从": (46, 2, "早期低费承伤/补位"),
    "花铃": (45, 1, "百步/航海，四费过渡"),
    "火爆轰炸鸡": (42, 1, "一费早期补位，后期卖"),
    "夏花": (38, 1, "导入阵容；四费，遇到必收"),
    "赤霞": (35, 1, "前期龙裔补位，后期可下阵"),
    "密涅瓦": (35, 1, "四费过渡，不优先"),
    "满月": (32, 1, "二费便宜补位"),
    "卡娜丝": (30, 1, "五费橙卡，遇到高优先；平时不追"),
    "乙叶": (30, 2, "五费橙卡，不主动追张"),
    "犰鱼": (28, 1, "一费早期凑龙裔/人数；名字以图鉴“犰鱼”为准"),
    "雾语": (28, 1, "五费，不主动追张"),
    "斯帕克拉": (26, 1, "二费备用补位"),
    "毛毛号猫机长": (22, 1, "二费备用补位"),
    "冬香": (0, 0, "导入阵容核心：花令旅团；遇到即优先纳入"),
    "小禾": (0, 0, "导入阵容核心：最后补三花令"),
    "夏洛克": (0, 0, "导入阵容核心：替换功能位并给随机金币"),
}

_CARDS: list[CardInfo] = []
for _name, _meta in HEROES.items():
    _value, _max_copies, _why = _PREFERENCE.get(
        _name, (0, 0, "官方图鉴成员；非当前优先体系，只用于准确认名/记费")
    )
    _CARDS.append(CardInfo(_name, int(_meta["cost"]), _value, _max_copies, _why))


# 官方拆包 raw 名（如犰鱼/璟麟）→ 游戏图鉴展示名；再并入历史上 OCR 常见
# 错字。错字只能作为“输入→规范名”，不能被当成额外英雄。
ALIASES: dict[str, str] = {name: name for name in HEROES}
ALIASES.update(HERO_ALIASES)
ALIASES.update({
    "轨鱼": "犰鱼", "独鱼": "犰鱼", "浊鱼": "犰鱼", "狐鱼": "犰鱼", "狐魚": "犰鱼", "犰魚": "犰鱼",
    "师淼": "师渺", "师妙": "师渺",
    "瑰麟": "璟麟", "瑰鳞": "璟麟", "魄麟": "璟麟", "璟鳞": "璟麟",
    "格蕾霍思": "格蕾霍恩", "尘砂": "尘沙", "近卫之泫": "近卫之法",
    "火鸡": "火爆轰炸鸡", "火爆鸡": "火爆轰炸鸡",
    "荒漠": "荒漠之眼",
})

CARDS: dict[str, CardInfo] = {c.name: c for c in _CARDS}
if set(CARDS) != set(HEROES):
    raise RuntimeError("catalog 名单必须与 bonds_data.HEROES 的官方图鉴完全一致")
if not set(HERO_ALIASES.values()) <= set(CARDS):
    raise RuntimeError("角色别名必须指向官方图鉴中的规范名")


def clean_ocr(text: str) -> str:
    return re.sub(r"[\s·•,，。.!！:：;；\"“”'‘’()（）\[\]【】]", "", text)


def resolve_card(raw: str) -> CardInfo | None:
    """把 OCR 卡名解析成已知官方成员；严格到宁可不买也不买错。"""
    s = clean_ocr(raw).replace("之跟", "之眼").replace("（", "").replace("）", "")
    if not s or s == "装备":
        return None
    compact_aliases = {clean_ocr(k): v for k, v in ALIASES.items()}
    if s in compact_aliases:
        return CARDS.get(compact_aliases[s])
    # OCR 常把前后缀粘上，只允许足够长的完整子串。
    candidates = []
    for name, info in CARDS.items():
        cname = clean_ocr(name)
        if len(cname) >= 3 and (cname in s or s in cname):
            candidates.append((len(cname), info))
    if candidates:
        return max(candidates, key=lambda x: x[0])[1]
    # 高阈值模糊匹配，主要为四字卡名偶发错一个字。
    best, score = None, 0.0
    for name in set(compact_aliases):
        r = SequenceMatcher(None, s, name).ratio()
        if r > score:
            best, score = name, r
    if best and score >= 0.73 and (len(best) >= 4 or len(s) >= 3):
        return CARDS.get(compact_aliases[best])
    return None


def known_cost(name: str) -> int | None:
    info = CARDS.get(name)
    return info.cost if info else None

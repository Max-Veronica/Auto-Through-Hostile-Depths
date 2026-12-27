"""感知层：后台截帧 → RapidOCR → 可执行的场景/数值/商店卡牌结构。

坐标一律是 1280×720 后台截图像素；MaaFramework 负责换算到设备原始坐标。
这里只做只读感知，不发送任何输入。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import re
import sys
from pathlib import Path
from typing import Any

import numpy as np

from .catalog import CardInfo, clean_ocr, known_cost, resolve_card
from .blessings import is_harmful_blessing
from .config import ROOT

if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))
import jbxz_vision as base_vision  # noqa: E402

Token = base_vision.Token
SHOP_CENTERS = (290, 460, 630, 800, 960)
BENCH_ESTIMATE = (296, 382, 467, 552, 637, 723, 808, 894, 979)
# 用 run3 真实稳定棋盘帧的卡片外轮廓校准到卡片几何中心（拖拽手势参数与
# 占用检测共用；原前手点目标略偏右下但仍在卡内，因此两者都可用）。
MAIN_SLOTS = ((538, 285), (638, 285), (738, 285))
SUPPORT_SLOTS = ((390, 438), (489, 438), (590, 438), (690, 438), (792, 438), (893, 438))


def _compact(tokens: list[Token]) -> str:
    return re.sub(r"\s+", "", "".join(t.text for t in tokens))


def _int(s: str) -> int | None:
    m = re.search(r"\d+", s.replace("O", "0").replace("l", "1"))
    return int(m.group(0)) if m else None


def normalize_frame(frame: Any) -> np.ndarray:
    """把接近 1280×720 的真机截帧归一到策略坐标系。

    游戏内容仍保持 1280×720 的几何比例，但部分 DPI/窗口边框组合下
    MaaFramework FramePool 会返回 1279×720（其余桌面会话曾返回 1280×720）。
    v1.10 起的棋盘、事件、装备识别都以 1280×720 为准；宽差 1 像素曾被
    整帧拒绝，表现就是板凳/主战/后援永远为空，只买人却不上阵。这里只在
    原图紧邻标准尺寸时补最后一行/列或裁掉多余边缘，不做缩放、不移动窗口、
    不改变任何策略阈值。明显不同的画面尺寸保持原样，交给上层判为不支持。
    """
    a = np.asarray(frame)
    if a.ndim not in (2, 3):
        return a
    h, w = a.shape[:2]
    if h == 720 and w == 1280:
        return a
    if abs(h - 720) > 2 or abs(w - 1280) > 2:
        return a
    shape = (720, 1280) + a.shape[2:]
    out = np.empty(shape, dtype=a.dtype)
    hh, ww = min(h, 720), min(w, 1280)
    out[:hh, :ww] = a[:hh, :ww]
    if hh < 720:
        out[hh:, :ww] = out[hh - 1:hh, :ww]
    if ww < 1280:
        out[:, ww:] = out[:, ww - 1:ww]
    return np.ascontiguousarray(out)


@dataclass
class Offer:
    slot: int
    center_x: int
    raw_name: str
    known_name: str | None
    cost: int | None
    trial: bool
    value: int
    max_copies: int

    @property
    def click_x(self) -> int:
        return self.center_x

    @property
    def click_y(self) -> int:
        return 100


@dataclass
class Snapshot:
    label: str
    screen: str
    tokens: list[Token]
    text: str
    signals: list[str] = field(default_factory=list)
    node: str | None = None
    # 仅主页左下角显示的“调查等级 Lv.xx”（不是局内的魔王等级）。
    investigation_level: int | None = None
    # v1.1：不要写死账号调查等级上限。达到当前开放上限时，左下角会从
    # “下一奖励”变成“待扩充”；以后开放新上限时这个角标自然消失，程序会
    # 继续刷，而不是仍把 Lv.80 当作满级。
    investigation_expandable: bool | None = None
    gold: int | None = None
    level: int | None = None
    xp: int | None = None
    xp_max: int | None = None
    roster_text: str | None = None
    offers: list[dict[str, Any]] = field(default_factory=list)
    refresh_kind: str | None = None
    # v1.5：祝福「封闭建设」等效果会把商店右上角变成灰色「禁止刷新」。
    # 这不是“付费刷新”，而是按钮不可用；必须单独记录，策略不得点击。
    refresh_banned: bool = False
    title: str | None = None
    # 深度选择界面里，OCR 同时能看到多行深度；只有当前高亮行的亮度接近纯白。
    # depth_checked=True 表示已经对真实画面做过亮度判定，depth_value=None 就是“不确定”，
    # 策略层不得再用 OCR 顺序或几何位置去猜。手工构造的 Snapshot 仍可走几何兼容逻辑。
    depth_value: int | None = None
    depth_checked: bool = False
    # 右侧素材/道具栏的可见图标（像素检测，仅 board/shop 稳定帧填写）。
    # 每项: x,y,top,bottom,sig；sig 是图标指纹，用来跨帧记住“已查看但非装备素材”。
    inventory_items: list[dict[str, Any]] = field(default_factory=list)
    # v1.2：「祝福选择」三张卡（quality=gold/blue/bronze，name=卡面标题）。
    blessing_cards: list[dict[str, Any]] = field(default_factory=list)
    blessing_selected_slot: int | None = None
    # v1.3：普通契机事件的选项行。perception 用真实像素判断灰锁，策略层
    # 不能只凭 OCR 文本推断“条件是否满足”。每项含 index/top/bottom/
    # click_y/text/requirement/disabled；手工快照留空时仍兼容旧路径。
    event_rows: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["tokens"] = [asdict(t) for t in self.tokens]
        return d


def _override_screen(base: str, tokens: list[Token]) -> str:
    s = _compact(tokens)
    # 只认屏幕顶部的页眉。v1.2 真机教训：契机挑战橙卡说明里也有“获得一次
    # 祝福选择”，全文包含会把它误分成祝福页，从而狂点无效圆钮。
    blessing_title = any(
        "祝福选择" in t.text.replace(" ", "") and t.y < 100
        for t in tokens
    )
    if blessing_title:
        return "blessing_select"
    if "铸造方向" in s or "请选择稀有装备" in s:
        return "equip_forge"
    # v0.6.1 live: clicking the top right-bar material pouch opens a four-card
    # *drawer*, not an item detail.  It shows several "装备素材" labels plus
    # "收起".  Selecting one card closes the drawer and puts that material in
    # the ordinary right bar (handled by the normal drag → forge flow).
    if "收起" in s and s.count("装备素材") >= 2:
        return "inventory_drawer"
    # Right-side inventory detail popups.  Besides craftable equipment
    # materials ("装备素材"), the bar can contain bond equipment
    # ("羁绊装备", e.g. 火力压制徽章 / 装配者成为…).  Both are read-only
    # detail overlays over the shop/board; policy only drags the former and
    # must still recognise the latter so it closes it instead of clicking
    # behind the popup forever.
    if (("装备素材" in s and ("成员装配后" in s or "装备预览" in s))
            or ("羁绊装备" in s and ("装配者成为" in s or "装备预览" in s))):
        return "equip_info"
    # v1.1：右侧库存不只素材，还有已铸成的稀有装备（紫/金）。
    # 真机这类详情覆盖层与素材同样是右侧白底详情，但正文没有“装备素材/
    # 成员装配后”，而是直接展示属性或效果。只在右侧竖栏位置有物品名，
    # 并且出现装备属性词时补认；策略层仅在“刚点了右栏图标”的 pending
    # 上下文里把它当作现成装备，不会把普通弹窗误拖。
    right_title = any(
        t.x > 770 and t.y < 105 and 2 <= len(re.sub(r"\s+", "", t.text)) <= 14
        for t in tokens
    )
    equip_stat = any(k in s for k in (
        "装备效果", "装备属性", "攻击力", "防御力", "生命值", "暴击率",
        "暴击伤害", "伤害加成", "治疗效果", "装备后", "已装备",
    ))
    if right_title and equip_stat and "装备素材" not in s and "羁绊装备" not in s:
        return "equip_info"
    if "战斗失败" in s or "行动失败" in s:
        return "defeat"
    if "增援补给" in s and base in {"board", "shop"}:
        return "reinforcement_overlay"
    # 真机补充：限定/免费次数用完后，商店右上角只剩「刷新」两字（前面带快捷键 D，
    # 角标是金币价格）。旧 classify 只在有「限定刷新/免费刷新」时认作 shop，于是会把
    # 正在营业的商店误判成 board，再去点右下角反而把它关掉。商店同时具有贤才商店
    # 按钮和右上角的刷新按钮，据此补认；不靠某一帧的卡名/金币 OCR 是否齐全。
    top_refresh = any(
        "刷新" in t.text.replace(" ", "") and t.x > 900 and t.y < 320 for t in tokens
    )
    if base in {"board", "unknown"} and "贤才商店" in s and top_refresh:
        return "shop"
    if any(x in s for x in ("投掷", "最终点数", "检定成功", "大成功")):
        if "战斗胜利" not in s and "终盘胜利" not in s:
            # 实机投掷前画面的说明标题也写着「最终点数≥7 检定成功」。
            # 是否还有「投掷」按钮才是可操作状态；结果页没有该按钮，才有「点击空白处继续」。
            if "投掷" in s:
                return "dice_roll"
            if "最终点数" in s or "大成功" in s or ("点击空白处继续" in s and "成功" in s):
                return "dice_result"
    if "继续" in s and "战报" in s and "确认" in s:
        return "report"
    if base == "unknown" and any(x in s for x in ("装备推荐", "主战技", "后援技")) and any(
        x in s for x in ("平衡型", "后援型", "主战型", "支援型", "输出型", "承伤型", "近战型", "远程型")
    ):
        return "unit_detail"
    if "返回备战" in s and ("契機" in s or "契机" in s or "事件" in s):
        # 仅作为极简补充：选项页/剧情一般已被 base_vision 命中。
        pass
    return base


def _locate_title(screen: str, tokens: list[Token]) -> str | None:
    if screen == "event_story" or screen == "event_options":
        # 大标题通常在右侧 y<180；取最靠上的长中文文本。
        cand = [
            t for t in tokens
            if t.x > 620 and t.y < 190 and len(clean_ocr(t.text)) >= 3
            and not any(x in t.text for x in ("返回", "备战", "点击继续"))
        ]
        if cand:
            return min(cand, key=lambda t: t.y).text
    return None


def _read_hud(tokens: list[Token], snap: Snapshot) -> None:
    for t in tokens:
        txt = t.text.strip()
        if snap.screen == "home":
            if "待扩充" in txt:
                snap.investigation_expandable = True
            elif "下一奖励" in txt and snap.investigation_expandable is None:
                snap.investigation_expandable = False
        if snap.screen == "home" and snap.investigation_level is None:
            # 实机（1280x720）token 是独立一行 "Lv. 74"（x≈36,y≈634）；OCR
            # 偶尔会把 v 识别成大写，或把点/逗号混在一起，因此只约束左下角
            # 的位置和数值范围，不依赖某个固定格式。
            if t.x < 300 and t.y > 570:
                m = re.search(r"(?:[Ll][vV][.,，]?|等级)\s*(\d{1,3})", txt)
                if m:
                    v = int(m.group(1))
                    if 1 <= v <= 100:
                        snap.investigation_level = v
        if not snap.node:
            m = re.search(r"(?<!\d)([1-3])\s*[-—–]\s*([1-7])(?!\d)", txt.replace("O", "0"))
            if m and t.y < 80:
                snap.node = f"{m.group(1)}-{m.group(2)}"
        if snap.level is None:
            m = re.search(r"等级\s*[Ll]?(\d+)", txt)
            if m and t.y > 540 and t.x < 260:
                snap.level = int(m.group(1))
        if snap.xp is None:
            m = re.search(r"(\d{1,2})\s*/\s*(\d{1,3})", txt)
            if m and t.y > 600 and t.x < 250:
                snap.xp, snap.xp_max = int(m.group(1)), int(m.group(2))
        if snap.gold is None and snap.screen in {"shop", "board", "battle", "victory", "qiji_choice"}:
            if t.x > 1050 and t.y > 620:
                v = _int(txt)
                if v is not None and v <= 999:
                    snap.gold = v
        if snap.gold is None and snap.screen in {"event_options", "event_story"}:
            if t.x > 1000 and t.y < 95 and re.fullmatch(r"\d{1,3}", txt.strip()):
                snap.gold = int(txt.strip())
        if snap.roster_text is None and 200 < t.y < 280 and 540 < t.x < 730:
            if "/" in txt or "／" in txt:
                snap.roster_text = txt
    # OCR sometimes merges "2万送屋" etc. Do not mistake those for gold.
    if snap.screen == "home" and snap.investigation_level is None:
        # 新号实机（v1.11.2）上，左下角会被 OCR 拆成相邻两个框：
        # "Lv."@(39,645,w64,h31) 和 "6"@(100,646,w22,h23)。
        # 单 token 正则永远读不到数字，预检会一直以为“读数未完整”。
        # 只在主页左下角把同一行、紧邻标签右侧的纯数字拼回等级。
        label_re = re.compile(r"(?:(?:[Ll][vV])[.,，]?|等级)[:：]?")
        for lab in tokens:
            if lab.x >= 300 or lab.y <= 570 or not label_re.fullmatch(lab.text.strip()):
                continue
            cy = lab.y + lab.h / 2.0
            right_limit = lab.x + lab.w + 50
            digits: list[tuple[int, int]] = []
            for t in tokens:
                if t is lab or t.x < lab.x or t.x >= 300 or t.x > right_limit:
                    continue
                if abs((t.y + t.h / 2.0) - cy) > max(14.0, lab.h * 0.65):
                    continue
                s = "".join(t.text.split())
                if re.fullmatch(r"\d{1,3}", s):
                    digits.append((t.x, int(s)))
            if digits:
                v = min(digits)[1]
                if 1 <= v <= 100:
                    snap.investigation_level = v
                    break


def _refresh_is_banned(tokens: list[Token]) -> bool:
    """商店右上角的刷新按钮是否被祝福/其他效果禁用。"""
    for t in tokens:
        s = t.text.replace(" ", "")
        if "刷新" in s and any(x in s for x in ("禁止", "禁用", "无法", "不可", "不能")):
            return True
    return False


def _parse_refresh(tokens: list[Token]) -> str | None:
    if _refresh_is_banned(tokens):
        return None
    for t in tokens:
        s = t.text.replace(" ", "")
        if "刷新" not in s:
            continue
        if any(x in s for x in ("禁止", "禁用", "无法", "不可", "不能")):
            continue
        if "限定" in s:
            return "limited"
        if "免费" in s:
            return "free"
        # 真机截图 run4_after_agentc：限定次数用尽后按钮显示锁图标 + 「D 刷新」，
        # 右上角气泡为金币×2，没有“免费”字样。旧的按坐标猜 free 的兜底会把
        # 付费刷新误当免费；只有明确读到“免费”才返回 free，其余按付费处理。
        return "paid"
    return None


def _offer_from_tokens(tokens: list[Token], slot: int, center: int) -> dict[str, Any]:
    # 卡名在 y≈160–195 的第一行/第二行区域，费用在卡右下。
    reg = [t for t in tokens if center - 88 <= t.x <= center + 94 and 150 <= t.y <= 205]
    name_cands = []
    for t in reg:
        txt = clean_ocr(t.text)
        if len(txt) >= 2 and re.search(r"[\u4e00-\u9fff]", txt) and re.search(r"[\u4e00-\u9fff]{2}", txt):
            # 排除羁绊/标签类高频词
            if txt in {"试用"}:  # 试用是角标，不是卡名
                continue
            name_cands.append((t.y, t.x, txt))
    # 取最靠下的一行中文（角色名通常在这些卡的底部）
    raw = ""
    if name_cands:
        raw = max(name_cands, key=lambda z: z[0])[2]
    info: CardInfo | None = resolve_card(raw) if raw else None
    cost: int | None = None
    for t in reg:
        if t.x > center + 15:
            v = _int(t.text)
            if v is not None and 1 <= v <= 6 and len(re.sub(r"\D", "", t.text)) <= 2:
                cost = v
                break
    if info is not None and cost is None:
        cost = info.cost if info.value > 0 else None
    trial = any("试用" in t.text for t in tokens if center - 95 <= t.x <= center + 100 and 45 <= t.y <= 150)
    return {
        "slot": slot,
        "center_x": center,
        "raw_name": raw,
        "known_name": info.name if info else None,
        "cost": cost,
        "trial": trial,
        "value": info.value if info else 0,
        "max_copies": info.max_copies if info else 0,
    }


BLESSING_CENTERS = (298, 640, 985)


def blessing_quality_from_bgr(mean_bgr: tuple[float, float, float] | list[float]) -> str:
    """按实机卡面渐变区分祝福品质；输入为 BGR 均值。"""
    b, g, r = (float(x) for x in mean_bgr[:3])
    if r >= 236 and g >= 190 and b <= 180 and r - b >= 70:
        return "gold"
    if b >= r + 8:
        return "blue"
    return "bronze"


def _blessing_cards(frame: np.ndarray, tokens: list[Token]) -> list[dict[str, Any]]:
    """读三张祝福卡的名字和颜色品质；只描述可见卡面，不猜效果。"""
    cards: list[dict[str, Any]] = []
    h, w = frame.shape[:2]
    for slot, cx in enumerate(BLESSING_CENTERS):
        names: list[tuple[int, str]] = []
        effect_parts: list[str] = []
        for t in tokens:
            txt = clean_ocr(t.text)
            if (225 <= t.y <= 420 and abs((t.x + t.w / 2) - cx) <= 155
                    and txt and txt not in {"祝福选择", "返回备战", "增援补给"}):
                # 仅保存卡面可见文字用于识别限制效果；不把 OCR 猜字写进手册。
                effect_parts.append(t.text.strip())
            if not (225 <= t.y <= 305 and abs((t.x + t.w / 2) - cx) <= 140):
                continue
            if not (2 <= len(txt) <= 9 and t.w <= 190):
                continue
            if any(word in txt for word in ("祝福选择", "返回备战", "选择", "增援补给")):
                continue
            if re.search(r"[\u4e00-\u9fff]", txt):
                names.append((t.y, txt))
        name = min(names, key=lambda z: z[0])[1] if names else f"祝福{slot + 1}"
        x0, x1 = max(0, cx - 92), min(w, cx - 56)
        y0, y1 = max(0, 210), min(h, 250)
        patch = frame[y0:y1, x0:x1, :3]
        mean_bgr = patch.reshape(-1, 3).astype(float).mean(axis=0) if patch.size else (0, 0, 0)
        effect_text = "".join(effect_parts)
        cards.append({
            "slot": slot,
            "center_x": cx,
            "name": name,
            "quality": blessing_quality_from_bgr(mean_bgr),
            "effect_text": effect_text,
            "harmful": is_harmful_blessing(name, effect_text),
        })
    return cards


def _blessing_selected_slot(tokens: list[Token], cards: list[dict[str, Any]]) -> int | None:
    """选中/悬停的卡会升起并在下方出现「选择」按钮。"""
    for t in tokens:
        txt = clean_ocr(t.text)
        if t.y >= 555 and 1 <= len(txt) <= 4 and "选择" in txt:
            cx = t.x + t.w / 2
            return min(cards, key=lambda c: abs(float(c["center_x"]) - cx))["slot"] if cards else None
    return None


# 1280×720 真机契机事件的三条宽横条（含标题/条件徽章的边界）。锁定的横条
# 被半透明深色遮罩压暗：实测可用行核心亮度中位数≈245，锁定行≈110；阈值取
# 175 留出大幅余量。只采无字/图标较少的右半段，避免文字笔画拉低中位数。
_EVENT_OPTION_BANDS = ((282, 360), (409, 491), (542, 624))
_EVENT_ROW_TEXT_XMAX = 1090


def _event_option_rows(frame: np.ndarray, tokens: list[Token]) -> list[dict[str, Any]]:
    """读取事件选项的文本、条件标签与“灰锁/可用”视觉状态。

    有些选项的属性要求高于当前权能（例如仅有 B 的分析却要求 B+）；OCR
    仍能读到条件文字，但灰色遮罩只有像素能可靠区分，不能把文字误当可点。
    """
    rows: list[dict[str, Any]] = []
    if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[0] < 630 or frame.shape[1] < 1220:
        return rows
    for idx, (top, bottom) in enumerate(_EVENT_OPTION_BANDS):
        text_tokens: list[Token] = []
        req_tokens: list[Token] = []
        for t in tokens:
            cy = t.y + t.h / 2
            cx = t.x + t.w / 2
            if not (top - 6 <= cy <= bottom + 6 and 750 <= cx < 1200):
                continue
            txt = clean_ocr(t.text)
            if not txt:
                continue
            if t.x >= _EVENT_ROW_TEXT_XMAX or any(k in txt for k in ("需要", "达到", "≥", "≥")):
                req_tokens.append(t)
            elif t.x + t.w <= _EVENT_ROW_TEXT_XMAX + 8 and cx < 1092:
                text_tokens.append(t)
        text_tokens.sort(key=lambda t: (t.y, t.x))
        req_tokens.sort(key=lambda t: (t.y, t.x))
        text = re.sub(r"\s+", "", "".join(t.text for t in text_tokens))
        req = re.sub(r"\s+", "", "".join(t.text for t in req_tokens))
        if not text:
            continue  # 少于三条选项的其他剧情版式，不为空行制造假按钮。
        try:
            patch = np.asarray(frame)[top + 6:bottom - 6, 720:1220, :3].astype(np.float32)
            # BGR/RGB 通道次序对亮度中位数影响可忽略；用算术平均即可。
            luma = float(np.median(patch.mean(axis=2))) if patch.size else 0.0
        except Exception:
            luma = 0.0
        rows.append({
            "index": idx,
            "top": top,
            "bottom": bottom,
            "click_y": (top + bottom) // 2,
            "text": text,
            "requirement": req,
            "median_luma": round(luma, 1),
            "disabled": luma < 175.0,
        })
    return rows


def analyze_frame(frame: np.ndarray, *, label: str = "<live>", deep_ocr: bool = True) -> Snapshot:
    """识别一帧。deep_ocr=True 时对商店未读出的卡位做放大重试。"""
    frame = normalize_frame(frame)
    tokens = base_vision.recognize(frame)
    base, hits = base_vision.classify(tokens)
    screen = _override_screen(base, tokens)
    snap = Snapshot(label=label, screen=screen, tokens=tokens, text=_compact(tokens), signals=list(hits))
    if screen == "depth_select":
        snap.depth_value = _selected_depth(frame, tokens)
        snap.depth_checked = True
    _read_hud(tokens, snap)
    if snap.gold is None and screen in {"shop", "board"}:
        # 右下角金币数字很小，偶尔会把 0 读成 "?："。整帧 OCR 漏掉时，
        # 只放大这一小块重读一次；仍读不到就保持 None，让策略宁可保守也不乱花钱。
        try:
            import cv2

            x0, y0, x1, y1 = 1050, 610, 1200, 690
            crop = frame[y0:y1, x0:x1]
            if crop.size:
                up = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                for t in base_vision.recognize(up):
                    mx, my = int(t.x / 3 + x0), int(t.y / 3 + y0)
                    if mx < 1080 or my < 625:
                        continue
                    digits = t.text.strip().replace("O", "0").replace("o", "0")
                    if re.fullmatch(r"\d{1,3}", digits):
                        snap.gold = int(digits)
                        break
        except Exception:
            pass
    snap.title = _locate_title(screen, tokens)
    if screen == "blessing_select":
        snap.blessing_cards = _blessing_cards(frame, tokens)
        snap.blessing_selected_slot = _blessing_selected_slot(tokens, snap.blessing_cards)
    if screen == "event_options":
        snap.event_rows = _event_option_rows(frame, tokens)
    if screen == "shop":
        snap.refresh_banned = _refresh_is_banned(tokens)
        snap.refresh_kind = None if snap.refresh_banned else _parse_refresh(tokens)
        offers: list[dict[str, Any]] = []
        for i, c in enumerate(SHOP_CENTERS):
            off = _offer_from_tokens(tokens, i, c)
            # 个别金底卡名整行漏识别；只对该卡位做一次放大重试。
            if deep_ocr and not off["known_name"]:
                try:
                    import cv2

                    x0, x1 = max(0, c - 92), min(frame.shape[1], c + 94)
                    crop = frame[52:210, x0:x1]
                    up = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                    tt = base_vision.recognize(up)
                    mapped = [
                        Token(t.text, t.score, int(t.x / 3 + x0), int(t.y / 3 + 52), int(t.w / 3), int(t.h / 3))
                        for t in tt
                    ]
                    off2 = _offer_from_tokens(mapped, i, c)
                    if off2["known_name"]:
                        off = off2
                except Exception:
                    pass
            offers.append(off)
        snap.offers = offers
    if screen in {"board", "shop"}:
        snap.inventory_items = detect_inventory_items(frame)
    return snap


def _selected_depth(frame: np.ndarray, tokens: list[Token]) -> int | None:
    """读取深度选择界面当前被选中的一行，而不是 OCR 结果里的第一行。

    真机 1280×720 截图里，当前行是白底，未选中行是灰底：对每个“深度N”的
    文字中心，取右侧信息区同一水平带做灰度均值。实测高亮约 254，未高亮
    约 169；用 225 作为亮行阈值，并要求与次亮行至少差 25，避免转场期间
    两行都在渐变时误判。OCR 只读得到可见的 4–6 行，所以只在这些候选中选。
    """
    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[0] < 700 or arr.shape[1] < 1000:
        return None
    by_depth: dict[int, float] = {}
    for t in tokens:
        m = re.fullmatch(r"深度\s*(\d{1,2})", re.sub(r"\s+", "", t.text))
        if not m or not (80 <= t.y <= 620):
            continue
        d = int(m.group(1))
        if not 1 <= d <= 30:
            continue
        cy = int(t.y + t.h / 2)
        y0, y1 = max(0, cy - 7), min(arr.shape[0], cy + 8)
        # 只取高亮框内的信息/空白区，不混入左侧角色立绘和右侧装饰。
        roi = arr[y0:y1, 520:980]
        if roi.size == 0:
            continue
        bright = float(roi.mean())
        if d not in by_depth or bright > by_depth[d]:
            by_depth[d] = bright
    if not by_depth:
        return None
    ranked = sorted(by_depth.items(), key=lambda kv: kv[1], reverse=True)
    depth, best = ranked[0]
    if best < 225.0:
        return None
    if len(ranked) > 1 and best - ranked[1][1] < 25.0:
        return None
    return depth


def analyze_path(path: str | Path, *, deep_ocr: bool = True) -> Snapshot:
    from PIL import Image

    p = Path(path)
    if not p.exists():
        p = ROOT / "data" / "debug" / f"{path}.png"
    arr = np.asarray(Image.open(p).convert("RGB"))[:, :, ::-1].copy()
    return analyze_frame(arr, label=p.name, deep_ocr=deep_ocr)


def detect_inventory_items(frame: Any) -> list[dict[str, Any]]:
    """Detect visible tiles in the right-hand inventory/material column.

    The column is at x≈1140..1193. Each tile has two strong horizontal borders
    roughly 50 px apart. We use the row gradient in the stable interior strip
    (x=1150..1184), cluster adjacent edge rows, then greedily pair top/bottom
    borders 44–56 px apart. This was validated on live 1280×720 frames (one
    equipment material) and archived run3/run4 frames (1–5 items, lit board and
    dimmed shop). No OCR is needed: many icons have no readable text.
    """
    if frame is None:
        return []
    a = normalize_frame(frame)
    if a.ndim != 3 or a.shape[0] != 720 or a.shape[1] != 1280:
        return []
    try:
        import cv2

        gray = cv2.cvtColor(np.ascontiguousarray(a), cv2.COLOR_BGR2GRAY).astype(np.float32)
        dy = np.abs(np.diff(gray[:, 1150:1184], axis=0)).mean(axis=1)
        raw = [int(y) for y in range(68, 478) if float(dy[y]) >= 60.0]
        clusters: list[list[int]] = []
        for y in raw:
            if clusters and y - clusters[-1][-1] <= 2:
                clusters[-1].append(y)
            else:
                clusters.append([y])
        edges = [max(c, key=lambda y: float(dy[y])) for c in clusters]
        out: list[dict[str, Any]] = []
        i = 0
        while i < len(edges):
            if i + 1 < len(edges) and 44 <= edges[i + 1] - edges[i] <= 56:
                top, bottom = int(edges[i]), int(edges[i + 1])
                crop = a[top + 2 : bottom - 1, 1143:1193]
                if crop.size:
                    g = cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_BGR2GRAY)
                    small = cv2.resize(g, (12, 12), interpolation=cv2.INTER_AREA)
                    sig = hashlib.sha1(small.tobytes()).hexdigest()[:10]
                    out.append({
                        "x": 1167,
                        "y": (top + bottom) // 2,
                        "top": top,
                        "bottom": bottom,
                        "sig": sig,
                    })
                i += 2
            else:
                i += 1
        return out
    except Exception:
        return []


def occupancy(frame: np.ndarray) -> dict[str, Any]:
    """用卡片内区的边缘密度 + 拉普拉斯方差检测当前棋盘/板凳的已占槽位。

    仅用灰阶标准差会误把空槽上的地图纹样当成卡牌；在 run3 标注截图上，
    已占卡片的 Canny 边缘占比≈22%–32%、Laplacian≈2300–6700，空槽则≈3%–13% /
    50–1400，区分非常干净。仅在稳定 1280×720 棋盘上使用。返回槽位坐标而非身份。
    """
    if frame is None:
        return {"bench": [], "main": [], "support": []}
    a = normalize_frame(frame)
    if a.ndim != 3 or a.shape[0] != 720 or a.shape[1] != 1280:
        return {"bench": [], "main": [], "support": []}
    import cv2

    # BGR/RGB 对灰度都等价；去掉色彩方向影响用均值即可。
    gray = cv2.cvtColor(np.ascontiguousarray(a), cv2.COLOR_BGR2GRAY)
    # 商店打开时棋盘会被半透明压暗；先做自适应局部对比度归一化。
    # 这样同一套阈值同时适用于明亮棋盘与暗色商店背景。
    eq = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)

    def occupied(center: tuple[int, int]) -> bool:
        x, y = center
        # 取卡片中央内区，避免把外框/背景高光算进去。
        crop = eq[y - 30:y + 30, x - 25:x + 25]
        if crop.size == 0:
            return False
        edge = float((cv2.Canny(crop, 40, 120) > 0).mean() * 100.0)
        lap = float(cv2.Laplacian(crop.astype(np.float32), cv2.CV_32F).var())
        # 实测（含压暗的商店帧）：空槽 lap 最高 ≈1630；已占 lap ≥2556。
        # 但 v0.7 真机 1-1 的右主战是深色角色立绘：edge 仅 11.6，lap 却
        # 3861。旧 AND(edge≥13.2) 把它误认成空位，导致满员后仍反复拖拽。
        # 拉普拉斯本身已有极高区分度；edge 只用于辅助边缘清晰但纹理较少的
        # 普通卡（lap≥1800）。
        return lap >= 2500.0 or (edge >= 13.2 and lap >= 1800.0)

    # 板凳是 9 张窄卡，按行里每一列的纵向对比度找出连续亮区。
    band = gray[590:680]
    colstd = band.std(axis=0)
    mask = colstd > 22
    runs: list[tuple[int, int]] = []
    start: int | None = None
    for x in range(240, 1025):
        if mask[x] and start is None:
            start = x
        if start is not None and (not mask[x] or x == 1024):
            end = x - 1 if not mask[x] else x
            if end - start >= 40:
                runs.append((start, end))
            start = None
    bench = [int((a + b) / 2) for a, b in runs]
    # 对齐到最近的标准槽（避免边框把中心带偏几像素）
    bench = [min(BENCH_ESTIMATE, key=lambda c: abs(c - b)) for b in bench]
    main = [c for c in MAIN_SLOTS if occupied(c)]
    support = [c for c in SUPPORT_SLOTS if occupied(c)]
    return {"bench": bench, "main": main, "support": support}


def describe(snap: Snapshot) -> str:
    bits = [snap.screen]
    if snap.node:
        bits.append(f"node={snap.node}")
    if snap.level is not None:
        bits.append(f"Lv{snap.level}")
    if snap.xp is not None and snap.xp_max is not None:
        bits.append(f"xp={snap.xp}/{snap.xp_max}")
    if snap.gold is not None:
        bits.append(f"gold={snap.gold}")
    if snap.refresh_kind:
        bits.append(f"refresh={snap.refresh_kind}")
    return " ".join(bits)

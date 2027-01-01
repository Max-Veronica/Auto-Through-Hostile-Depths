"""尖兵陷阵本地决策器（v0.3）。

原则：
* 已记录的确定性页面 → 本地直接给坐标动作，完全离线。
* 商店按卡表 + 金币 + OCR 已购次数自动买、升经验、上阵、用免费/限定刷新。
* 未记录的选项 → Action(kind="fallback")，执行当前画面事实允许的本地安全兜底。
* 任何动作只写一个原子输入；重新截图确认后再走下一条。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import re
from typing import Any

from .catalog import CARDS, CardInfo, clean_ocr, resolve_card
from .blessings import is_harmful_blessing, lookup_blessing, risk_note
from .authorities import ASK_AUTHORITY, AUTHORITIES, DEFAULT_AUTHORITY, authority_by_name, normalize_authority_text
from .ledger import RunLedger
from . import strategy
from .perception import (
    BENCH_ESTIMATE,
    MAIN_SLOTS,
    SUPPORT_SLOTS,
    Snapshot,
    Token,
)

CONTINUE = (1140, 520)
SHOP_BUTTON = (1120, 640)
CONTINUE_VICTORY = (635, 657)
XP_BUTTON = (150, 640)


@dataclass
class Action:
    kind: str  # click | drag | wait | fallback | stop
    label: str
    reason: str = ""
    source: str = "local"
    x: int | None = None
    y: int | None = None
    x2: int | None = None
    y2: int | None = None
    duration_ms: int = 700
    seconds: float = 1.2
    expect: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any], *, source: str | None = None) -> "Action":
        allowed = {k for k in cls.__dataclass_fields__}
        payload = {k: v for k, v in (d or {}).items() if k in allowed}
        a = cls(**payload)
        if source:
            a.source = source
        return a

    @property
    def mutates(self) -> bool:
        return self.kind in {"click", "drag"}


def _click(label: str, reason: str, x: int, y: int, *, wait: float = 1.2, expect: str = "", **meta: Any) -> Action:
    return Action("click", label, reason, x=int(x), y=int(y), seconds=wait, expect=expect, meta=meta)


def _drag(label: str, reason: str, x1: int, y1: int, x2: int, y2: int, *, wait: float = 1.1, expect: str = "", **meta: Any) -> Action:
    return Action("drag", label, reason, x=int(x1), y=int(y1), x2=int(x2), y2=int(y2), seconds=wait, expect=expect, meta=meta)


def _wait(label: str, seconds: float, reason: str, *, expect: str = "", **meta: Any) -> Action:
    return Action("wait", label, reason, seconds=seconds, expect=expect, meta=meta)


def _find(tokens: list[Token], needle: str, *, ymin: int = 0, ymax: int = 720, xmin: int = 0, xmax: int = 1280) -> Token | None:
    needle = needle.replace(" ", "")
    cand = [
        t for t in tokens
        if needle in t.text.replace(" ", "")
        and ymin <= t.y <= ymax and xmin <= t.x <= xmax
    ]
    return min(cand, key=lambda t: (t.y, t.x)) if cand else None


def _click_token(label: str, reason: str, t: Token | None, fallback: tuple[int, int] | None, *, wait: float = 1.0, expect: str = "", **meta: Any) -> Action | None:
    if t is not None:
        return _click(label, reason, t.x + t.w // 2, t.y + t.h // 2, wait=wait, expect=expect, **meta)
    if fallback is not None:
        return _click(label, reason + "（OCR未定位，用校准坐标）", fallback[0], fallback[1], wait=wait, expect=expect, **meta)
    return None


def _depth(snap: Snapshot) -> int | None:
    if snap.depth_value is not None:
        return snap.depth_value
    if getattr(snap, "depth_checked", False):
        # 实机画面已做过高亮亮度判定但不唯一；不要退回“第一行/最近中心”去猜。
        return None
    # 兼容手工构造的 Snapshot：按竖排列表当前行靠近屏幕中部的几何先验估计。
    cand: list[tuple[int, int]] = []
    for t in snap.tokens:
        m = re.fullmatch(r"深度\s*(\d{1,2})", re.sub(r"\s+", "", t.text))
        if m:
            d = int(m.group(1))
            if 1 <= d <= 30 and 80 <= t.y <= 620:
                cand.append((abs((t.y + t.h // 2) - 330), d))
    return min(cand)[1] if cand else None


def _event_row(snap: Snapshot, word: str, *, fallback_y: int | None = None) -> Action | None:
    t = _find(snap.tokens, word, ymin=220)
    if t is not None:
        # 选项是宽横条，点在文字同高的宽条空白处避免点中下划线/图标。
        return _click(f"{word}", f"事件选项：{word}", 1000, t.y + min(18, t.h // 2), wait=1.3)
    if fallback_y is not None:
        return _click(word, f"事件选项（校准行）：{word}", 1000, fallback_y, wait=1.3)
    return None


# v1.3：事件选项的视觉/行为守卫。真正能否点是画面事实，不再交给文字推断。
_EVENT_LOCAL_SOURCES = {"learned-rule", "offline-fallback"}
_EVENT_LUCKY_WORDS = (
    "骰", "掷", "运气", "幸运", "概率", "检定", "挑战", "尝试", "赌", "冒险",
    "许愿", "祈愿", "抽取", "随机", "机遇", "真话", "假话", "勇气", "直觉", "灵感",
)
_EVENT_CONSERVATIVE_WORDS = (
    "什么都不", "什么都不做", "不提交", "不买", "算了", "作罢", "放弃", "离开", "结束办理",
)


def event_signature(snap: Snapshot) -> str:
    """同一事件的稳定指纹：只取节点、标题与可见选项文本，不含金币/数字。"""
    rows = list(getattr(snap, "event_rows", []) or [])
    if rows:
        basis = "|".join(f"{r.get('text','')}/{r.get('requirement','')}" for r in rows)
    else:
        basis = snap.text or "".join(t.text for t in snap.tokens)
    raw = f"{snap.node or ''}|{snap.title or ''}|{re.sub(r'[0-9０-９]+', '#', basis)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _event_row_enabled(row: dict[str, Any], led: RunLedger, signature: str) -> bool:
    return (not bool(row.get("disabled"))) and int(row.get("index", -1)) not in set(
        (getattr(led, "event_blocked", {}) or {}).get(signature, [])
    )


def _event_row_score(row: dict[str, Any]) -> int:
    """离线/防错时的进取偏好：可选的运气/检定项优先于保守离开/固定小钱。"""
    text = str(row.get("text") or "")
    req = str(row.get("requirement") or "")
    score = 0
    if any(w in text for w in _EVENT_LUCKY_WORDS):
        score += 90
    # “需要 B+”“需要 ≥12”是游戏自己的属性/资源检定；灰色锁定项不会进入候选。
    if req or "需要" in text:
        score += 55
    if any(w in text for w in ("祝福", "稀有装备", "获得", "提升", "奖励")):
        score += 15
    if any(w in text for w in _EVENT_CONSERVATIVE_WORDS):
        score -= 80
    return score


def _event_guarded_click(row: dict[str, Any], led: RunLedger, signature: str, *, source: str = "event-guard", reason: str = "") -> Action:
    text = str(row.get("text") or f"第{int(row.get('index', 0)) + 1}项")
    a = _click(
        text if len(text) <= 22 else text[:21] + "…",
        reason or f"事件选项『{text}』当前可用，点击宽横条空白处",
        1000, int(row.get("click_y") or 315), wait=1.3, expect="event_options",
        event_signature=signature, event_row=int(row.get("index", -1)), event_label=text,
        event_guard_generated=True,
    )
    a.source = source
    return a


def _event_choose_from_rows(snap: Snapshot, led: RunLedger, *, reason: str, source: str = "event-guard") -> Action | None:
    rows = list(getattr(snap, "event_rows", []) or [])
    sig = event_signature(snap)
    available = [r for r in rows if _event_row_enabled(r, led, sig)]
    if not available:
        return None
    # 分数相同保留靠上的原始顺序；不会因为固定点击位置而一直撞灰锁。
    best = max(enumerate(available), key=lambda z: (_event_row_score(z[1]), -int(z[1].get("index", z[0]))))[1]
    score = _event_row_score(best)
    detail = f"{reason}；选择可用选项『{best.get('text')}』（{best.get('requirement') or '无条件/资源标签'}，进取评分{score}）"
    return _event_guarded_click(best, led, sig, source=source, reason=detail)


def _event_fallback(snap: Snapshot, rows: list[tuple[str, int]], led: RunLedger | None = None) -> Action:
    led = led if led is not None else RunLedger()
    visual_rows = list(getattr(snap, "event_rows", []) or [])
    if visual_rows:
        sig = event_signature(snap)
        blocked = set((getattr(led, "event_blocked", {}) or {}).get(sig, []))
        options = [
            {
                "index": int(r["index"]), "text": r["text"], "requirement": r.get("requirement") or "",
                "available": not bool(r.get("disabled")) and int(r["index"]) not in blocked,
                "click_x": 1000, "click_y": int(r["click_y"]),
            }
            for r in visual_rows
        ]
        fallback = _event_choose_from_rows(snap, led, reason="离线保底：优先可用幸运或检定项")
        if fallback is None:
            fallback = _wait("等待事件选项", 0.45, "事件选项均灰锁/已尝试，等待界面变化")
    else:
        options = [t.text for t in snap.tokens if t.x > 730 and t.y > 270 and t.y < 660]
        first = rows[0][0] if rows else "未知选项"
        fallback = _click(first, "离线未识别事件：按本地顺序尝试第一项", 1000, rows[0][1] if rows else 315, wait=1.3, offline_fallback=True)
    a = Action("fallback", "离线安全兜底：未记录的契机事件选项", "本地没有该事件/变体的专用规则，使用当前画面事实允许的兜底", seconds=0.0, meta={"screen":"event_options", "title":snap.title, "options":options, "fallback":fallback.to_dict()})
    return a


def guard_event_action(snap: Snapshot, led: RunLedger, action: Action) -> Action:
    """执行前最后一层事件守卫：灰锁、已证无效、保守旧规则一律本地拦住。"""
    rows = list(getattr(snap, "event_rows", []) or [])
    if snap.screen != "event_options" or not rows:
        return action
    sig = event_signature(snap)
    # 刚点过一个实际可用的选项，但下一帧仍停在同一事件：先给一帧生效缓冲，
    # 连续两帧仍未离开才把该行记作本轮无效，绝不发 24 次同一点击。
    pending = getattr(led, "pending_event_attempt", None)
    if pending and pending.get("signature") == sig:
        led.event_wait_count = int(getattr(led, "event_wait_count", 0)) + 1
        if led.event_wait_count <= 1:
            return _wait("确认事件选择生效", 0.35, "事件选项已点击一次，先复检是否进入下一段，避免连点/重复扣费")
        idx = int(pending.get("row", -1))
        blocked = led.event_blocked.setdefault(sig, [])
        if idx >= 0 and idx not in blocked:
            blocked.append(idx)
        led.pending_event_attempt = None
        led.event_wait_count = 0
        alt = _event_choose_from_rows(snap, led, reason="上次点击后界面未变化，改点另一可用选项")
        if alt is not None:
            return alt
        return _wait("确认事件选项", 0.45, "当前无其他可用选项，等待转场")
    if getattr(action.meta, "get", lambda *_: None)("event_guard_generated"):
        return action
    chosen: dict[str, Any] | None = None
    if action.kind == "click" and action.y is not None:
        chosen = next((r for r in rows if int(r["top"]) <= int(action.y) <= int(r["bottom"])), None)
    if action.kind == "click":
        if chosen is None:
            alt = _event_choose_from_rows(snap, led, reason="原点击位置不在任何事件选项卡上，改为可用选项")
            return alt or _wait("重选事件选项", 0.4, "原动作不是有效事件选项，等待界面稳定")
        if not _event_row_enabled(chosen, led, sig):
            why = "原选项被游戏灰锁，当前权能/资源不可选"
            if not bool(chosen.get("disabled")):
                why = "原选项已被验证点击后无效"
            alt = _event_choose_from_rows(snap, led, reason=why)
            return alt or _wait("重选可用事件选项", 0.4, f"{why}，等待其他可用项")
        # 旧经验选了一个可点的保守项时，若另有可点的幸运/检定项，
        # 自动改选后者：避免又回到“稳定2块钱”而错过有条件但有明显收益的骰子。
        if action.source in _EVENT_LOCAL_SOURCES:
            alt = _event_choose_from_rows(snap, led, reason="优先可用幸运/检定项，不走保守固定小收益")
            if alt is not None and int(alt.meta.get("event_row", -1)) != int(chosen.get("index", -2)):
                if _event_row_score(next(r for r in rows if int(r["index"]) == int(alt.meta["event_row"]))) > _event_row_score(chosen):
                    alt.source = action.source
                    return alt
        # 保留原坐标保护栏之外的选择结果，但补上完整事件指纹/选项全文，账本才能
        # 在下一帧判断“这次点击是否生效”。
        text = str(chosen.get("text") or action.label)
        chosen_action = Action(
            "click", action.label or text, action.reason, source=action.source,
            x=1000, y=int(chosen.get("click_y") or action.y), seconds=action.seconds,
            expect="event_options", meta={
                **(action.meta or {}), "event_signature": sig, "event_row": int(chosen["index"]),
                "event_label": text,
            },
        )
        return chosen_action
    if action.kind in {"wait", "fallback", "stop"}:
        return action
    alt = _event_choose_from_rows(snap, led, reason="事件页不接受拖拽/其他输入，改为点击可用选项")
    return alt or action


def choose_event_option(snap: Snapshot, led: RunLedger) -> Action:
    """先按已知事件表；未知内容使用本地规则与画面安全的离线兜底。"""
    s = snap.text
    gold = led.gold if led.gold is not None else snap.gold
    # —— 升职树树鼠：选项随金币/进程解锁，逐级读当前页 ——
    if "不提交任何申请" in s and "申请成为合作伙伴" in s:
        if gold is not None and gold >= 5 and "申请人员支援" in s:
            return _event_row(snap, "申请人员支援", fallback_y=590) or _event_fallback(snap, [("不提交任何申请", 315)], led)
        return _event_row(snap, "不提交任何申请", fallback_y=315) or _event_fallback(snap, [], led)
    if "申请追加人员支援" in s and "支援已经足够" in s:
        if gold is not None and gold >= 10:
            return _event_row(snap, "申请追加人员支援", fallback_y=450) or _event_fallback(snap, [("支援已经足够", 315)], led)
        return _event_row(snap, "支援已经足够", fallback_y=315) or _event_fallback(snap, [], led)
    if "付费升级" in s and "结束办理" in s:
        # 付费升级具体商品价高且收益未完整验证；有钱但版本未验证时仍以稳为主。
        # 对应 run3：付费档需要≥15金，此处不冒险购买无法验证的昂贵升级。
        return _event_row(snap, "结束办理", fallback_y=315) or _event_fallback(snap, [("结束办理", 315)], led)
    # —— 谁在呼救：run1/run3 均为无掉理智的安全项 ——
    if "带上同伴离开" in s:
        return _event_row(snap, "带上同伴离开", fallback_y=315) or _event_fallback(snap, [], led)
    # —— 真实之口：直觉项，骰子成功率高 ——
    if "真实之口" in s or "承认自己有所求" in s or "有所求" in s:
        a = _event_row(snap, "有所求")
        if a:
            return a
        # 没有标题OCR时按已记录的2/3号选项文本走，否则使用本地兜底。
    # —— 怪奇行李箱：有“提起行李箱”就选；否则交给本地兜底 ——
    if "怪奇行李箱" in s:
        a = _event_row(snap, "提起行李箱")
        if a:
            return a
    # —— 人偶的发型：第三项直觉骰，出现“忘记”关键词才选 ——
    if "人偶的发型" in s or "人偶" in s and "发型" in s:
        a = _event_row(snap, "忘记")
        if a:
            return a
    # —— 已知但只记录过安全选项的事件 ——
    # 未记录：由离线兜底按画面可用项评分选择。
    return _event_fallback(snap, [("第一项", 315), ("第二项", 450), ("第三项", 590)], led)


# 祝福三选一：按卡面颜色、效果和游戏内实际文字综合判断。
# 颜色差/效果弱的可先用该卡自带刷新圆钮；每张卡每屏只用一次。
BLESSING_GOOD_NAMES: dict[str, int] = {
    # 视频 T0：遇到直接保留；偶见稀客即使显示为普通蓝底也是顶级选项。
    "偶见稀客": 180,
    "再刷一轮": 170,
    "狡黠的献祭": 165,
    # 视频 T1：暖机类，颜色不是金色时也值得留作可选项。
    "超风险财富": 110,
    "熟客折扣": 105,
    "狂赌的深渊": 100,
    "灵光一闪": 95,
}
_BLESSING_QUALITY_RANK = {"gold": 3, "blue": 2, "bronze": 1}
_BLESSING_QUALITY_LABEL = {"gold": "金色", "blue": "蓝色", "bronze": "铜色"}


def _blessing_name_rank(name: str) -> int:
    txt = clean_ocr(name)
    for good, bonus in BLESSING_GOOD_NAMES.items():
        if good == txt or (len(good) >= 4 and good in txt):
            return bonus
    return 0


def _blessing_score(card: dict[str, Any]) -> int:
    name = str(card.get("name") or "")
    effect_text = str(card.get("effect_text") or "")
    if card.get("harmful") or is_harmful_blessing(name, effect_text):
        # 带操作封锁/已知明显负面的祝福排在任何普通卡之后。真正只剩它时才
        # 会选择，运行时仍会根据商店的实际按钮状态兜底。
        return -100_000 + _BLESSING_QUALITY_RANK.get(str(card.get("quality") or ""), 0)
    q = str(card.get("quality") or "bronze")
    return _BLESSING_QUALITY_RANK.get(q, 0) * 1000 + _blessing_name_rank(name)


def _blessing_should_refresh(card: dict[str, Any]) -> bool:
    q = str(card.get("quality") or "bronze")
    name = str(card.get("name") or "")
    if card.get("harmful") or is_harmful_blessing(name, str(card.get("effect_text") or "")):
        return True  # 金底「封闭建设」也应当优先换掉，不能只看品质
    if _blessing_name_rank(name) >= 150:
        return False  # T0 不因底色普通而丢掉
    if q == "gold":
        return False
    if q == "blue":
        return _blessing_name_rank(name) == 0
    return True


def _blessing_action(snap: Snapshot, led: RunLedger) -> Action:
    """祝福页：先刷新差卡，再点目标卡本体选中，最后点下方「选择」确认。

    旧版把页面归为事件选项并直接点文字坐标；祝福页必须经蓝色确认按钮才会
    生效，否则会永远停在同一页。选中时卡会上升≈40px，确认按钮跟着移到卡下。
    """
    cards = list(snap.blessing_cards or [])
    if not cards:
        return _wait("识别祝福卡", 0.45, "祝福选择：等待三张卡的名字与品质稳定")
    node = led.node or snap.node
    tried = led.blessing_rerolls.setdefault(str(node or "?"), [])
    for card in cards:
        slot = int(card.get("slot", 0))
        if slot in tried or not _blessing_should_refresh(card):
            continue
        qlabel = _BLESSING_QUALITY_LABEL.get(str(card.get("quality")), "普通")
        y = 537 if snap.blessing_selected_slot == slot else 572
        return _click(
            "刷新品质较差的祝福",
            f"祝福选择：{card.get('name')}是{qlabel}品质且非优先祝福，点卡片自带刷新圆钮换一张再选",
            int(card.get("center_x", 298)), y, wait=0.9, expect="blessing_select",
            blessing_refresh=slot, blessing_name=str(card.get("name") or ""), blessing_quality=str(card.get("quality") or ""),
        )
    desired = max(cards, key=lambda c: (_blessing_score(c), -int(c.get("slot", 0))))
    slot = int(desired.get("slot", 0))
    qlabel = _BLESSING_QUALITY_LABEL.get(str(desired.get("quality")), "普通")
    name = str(desired.get("name") or f"祝福{slot + 1}")
    if snap.blessing_selected_slot != slot:
        return _click(
            "选择祝福卡",
            f"祝福选择：选{qlabel}『{name}』；先点卡片身体选中，下一帧再点蓝色『选择』确认",
            int(desired.get("center_x", 640)), 380, wait=0.65, expect="blessing_select",
            blessing_pick=slot, blessing_name=name, blessing_quality=str(desired.get("quality") or ""),
            blessing_effect_text=str(desired.get("effect_text") or ""),
            blessing_harmful=bool(desired.get("harmful")),
        )
    t = next((t for t in snap.tokens if t.y >= 555 and "选择" in clean_ocr(t.text) and len(clean_ocr(t.text)) <= 4), None)
    x = int(t.x + t.w // 2) if t is not None else int(desired.get("center_x", 640))
    y = int(t.y + t.h // 2) if t is not None else 610
    return _click(
        "确认祝福",
        f"祝福选择：{qlabel}『{name}』已选中，点其下方『选择』按钮确认生效",
        x, y, wait=1.3, expect="blessing_select",
        blessing_choice=name, blessing_quality=str(desired.get("quality") or ""), blessing_slot=slot,
        blessing_effect_text=str(desired.get("effect_text") or ""),
        blessing_harmful=bool(desired.get("harmful")),
    )


def _shop_purchase(snap: Snapshot, led: RunLedger, occ: dict[str, Any] | None) -> Action | None:
    # 商店消费必须以“当前帧”读到的金币为准；账本中的旧余额只用于日志/事件，
    # 不能用上一幕的余额在这里冒险买牌。
    gold = snap.gold
    if gold is None:
        return None
    bench_count = len((occ or {}).get("bench") or [])
    # 棋盘边栏有 9 个板凳位；8 张时仍可安全再买 1 张。
    # 已满时由 decide_shop 先尝试上阵/出售非目标冗余；这里不冒险买第10张。
    if bench_count >= len(BENCH_ESTIMATE):
        return None
    node = led.node or snap.node
    # 商店界面会盖住顶部节点条；异常重启时若账本还是空的，就别把 None
    # 当成“旧开局”去乱买/付费刷新。先不消费，下一帧棋盘读到节点再接管。
    if node is None:
        return None
    phase = strategy.phase_of(node)
    if phase != "legacy":
        if strategy.final_clear_explore_ready(node, gold):
            # 3-7 的最后几块钱很难换成有效战力：不买无关牌，留给角色等级/
            # 装备等既有成长，立即进入上阵与继续探索的收尾路径。
            return None
        # v0.9：按节点金币预算 + 导入目标九人阵容 + 主动追星判断。
        # 上阵人口只算主战+后援；判断“是否还需要补占位牌”连板凳一起算。
        filled = (
            len((occ or {}).get("main") or [])
            + len((occ or {}).get("support") or [])
            + len((occ or {}).get("bench") or [])
        )
        cap: int | None = None
        if snap.roster_text:
            mm = re.search(r"/\s*(\d+)", snap.roster_text)
            if mm and 1 <= int(mm.group(1)) <= 9:
                cap = int(mm.group(1))
        if cap is None:
            lv = snap.level if snap.level is not None else led.level
            if lv is not None and 1 <= int(lv) <= 9:
                cap = int(lv)
        # 真实持有量/在场身份来自已辨认的槽位；购买次数会漏掉赠送或残留已售
        # 的数量，因此仅用来兜底。Main/Support 的 y<550，板凳是 y=632。
        observed_counts: dict[str, int] = {}
        field_names: set[str] = set()
        for key, info in (led.unit_info or {}).items():
            if not isinstance(info, dict):
                continue
            who = strategy.canonical_hero_name(info.get("name"), str(info.get("raw_name") or ""))
            if not who:
                continue
            observed_counts[who] = observed_counts.get(who, 0) + 1
            try:
                key_xy = str(key).split(",")
                if int(key_xy[-1]) != 632:
                    field_names.add(who)
            except (TypeError, ValueError):
                pass
        candidates: list[tuple[int, int, dict[str, Any], str, int, CardInfo | None, strategy.OfferDecision]] = []
        final_clear = strategy.is_final_clear(node)
        for off in snap.offers:
            if off.get("trial"):
                continue
            name = str(off.get("known_name") or "")
            raw = str(off.get("raw_name") or "")
            info: CardInfo | None = CARDS.get(name)
            if not name:
                info2 = resolve_card(raw)
                if info2:
                    name, info = info2.name, info2
            cost = int(off.get("cost") or (info.cost if info else 0))
            if not name or cost <= 0:
                continue
            dec = strategy.assess_offer(
                name, raw, node=node, copies=led.spent(name), gold=gold, cost=cost,
                roster_filled=filled, roster_cap=cap, trial=bool(off.get("trial")),
                on_field=strategy.canonical_hero_name(name, raw) in field_names,
                observed_copies=observed_counts.get(strategy.canonical_hero_name(name, raw), 0),
            )
            if not dec.allowed:
                continue
            candidates.append((dec.score, -cost, off, name, cost, info, dec))
        if not candidates:
            return None
        _, _, off, name, cost, info, dec = max(candidates, key=lambda z: (z[0], z[1]))
        star_txt = "（下一张冲星）" if dec.next_star else ""
        return _click(
            f"购买{name}",
            f"攻略{strategy.phase_label(node)}：{name}{star_txt}是当前最值得的牌；"
            f"{dec.reason}；已记录购买{dec.copies}/{dec.max_copies}，当前{gold}金，"
            f"节点目标保留{dec.gold_target}金，3-7决战冲刺={final_clear}",
            int(off["center_x"]), 100,
            wait=1.25,
            purchase=True, name=name, cost=cost,
            guide_buy=True, guide_phase=phase, guide_score=dec.score,
            copies_before=dec.copies, next_star=dec.next_star,
            lineup_buy=dec.lineup,
        )
    candidates: list[tuple[int, int, dict[str, Any], CardInfo]] = []
    for off in snap.offers:
        name = off.get("known_name")
        if not name or off.get("trial"):
            continue
        info = CARDS.get(name)
        if info is None or info.value <= 0 or info.max_copies <= 0:
            continue
        cost = int(off.get("cost") or info.cost)
        if cost <= 0 or cost > gold:
            continue
        if led.spent(name) >= info.max_copies:
            continue
        candidates.append((info.value, -cost, off, info))
    if not candidates:
        return None
    _, _, off, info = max(candidates, key=lambda z: (z[0], z[1]))
    return _click(
        f"购买{info.name}",
        f"商店：{info.name}（价值{info.value}，{off.get('cost')}金）为当前可买池最高优先；已买{led.spent(info.name)}/{info.max_copies}",
        int(off["center_x"]), 100,
        wait=1.6,
        purchase=True, name=info.name, cost=int(off.get("cost") or info.cost),
    )


def _xp_candidate(snap: Snapshot, led: RunLedger) -> Action | None:
    gold = snap.gold
    level = led.level if led.level is not None else snap.level
    if gold is None or level is None or level >= 9:
        return None
    node = led.node or snap.node
    if node is None:
        return None
    if strategy.phase_of(node) != "legacy":
        # v0.9：低于人口表的目标等级时优先升级；已经达标后，余额超过本节点
        # 金币目标的部分继续转为经验/人口。3-7 只在余额>=5且未到Lv9时
        # 买到升级；其余钱留在手里直接去决战，不再为了清零反复付费刷新。
        target = strategy.target_level(node)
        if target is None or int(level) >= 9:
            return None
        if strategy.final_clear_explore_ready(node, gold):
            return None
        if gold < 4:
            return None
        if led.xp is not None and led.xp_max is not None and led.xp >= led.xp_max:
            # 等级已经可升，先重新截图让 OCR/账本确认新等级，不重复购买溢出。
            return None
        reserve = strategy.gold_target(node)
        scheduled = int(level) < target
        has_surplus = gold - 4 >= reserve
        if not (scheduled or has_surplus):
            return None
        why = (
            f"人口表：{node}目标Lv{target}，当前Lv{level}；低于目标时优先买经验扩人口"
            if scheduled
            else f"发育预算：当前{gold}金高于{node}金币目标{reserve}，把盈余投入经验/人口"
        )
        return _click(
            "购买经验",
            f"{why}；买1次经验(4金)，当前{gold}金，目标保留{reserve}金"
            + (f"，3-7余额低于{strategy.FINAL_CLEAR_EXPLORE_FLOOR}金即停止" if strategy.is_final_clear(node) else ""),
            XP_BUTTON[0], XP_BUTTON[1], wait=0.65, xp_purchase=True,
            guide_xp=True, level_target=target, gold_target=reserve,
        )
    # 保留 8 金底仓/利息循环，同时让前期每次尽量升一级扩人口。
    if gold < 12:
        return None
    if led.xp is not None and led.xp_max is not None and led.xp >= led.xp_max:
        return None
    # 若只差 4 的倍数可以马上升级，优先；否则只在富余时投入。
    need = (led.xp_max - led.xp) if (led.xp is not None and led.xp_max is not None) else 0
    if need > 0 and gold < need + 8 and gold < 24:
        return None
    return _click(
        "购买经验", f"商店：金币{gold}、Lv{level}，买1次经验(4金)扩人口/提战力；余额由下一帧OCR校正",
        XP_BUTTON[0], XP_BUTTON[1], wait=0.75, xp_purchase=True,
    )


def _unit_identity(snap: Snapshot) -> dict[str, str] | None:
    """从只读角色详情侧栏抽取名字与泛化定位（v0.8）。

    真机 1280x720：名字约在 (128,177)，类型如“后援型/平衡型”约在
    (130,218)。只认真实中文短词，不读取或猜测隐藏数值。
    """
    name = ""
    archetype = ""
    for t in snap.tokens:
        text = re.sub(r"\s+", "", t.text or "")
        if not text:
            continue
        if 158 <= t.y <= 205 and t.x <= 360 and re.fullmatch(
            r"[\u4e00-\u9fff]{2,8}(?:[（(][\u4e00-\u9fff]{1,4}[）)])?", text
        ):
            # 导入阵容真机 OCR 为“尘沙 (源初)”；去空格后仍须保留括号后缀，
            # 旧版只接受纯中文会把收益最高的源初尘沙整张忽略。
            name = text
        elif 205 <= t.y <= 246 and t.x <= 380 and any(
            k in text for k in ("型", "承伤", "后援", "主战", "支援", "输出", "平衡")
        ):
            archetype = text
    if not name:
        return None
    raw = name
    # v1.6.1：统一走游戏内图鉴规范名/别名表（狐鱼/瑰麟只是旧输入别名），
    # 不再在各处维护一份容易漂移的手写 OCR 名单。
    canonical = strategy.canonical_hero_name(name, raw)
    return {"name": canonical, "raw_name": raw, "archetype": archetype}


def _probe_unit_action(snap: Snapshot, led: RunLedger, src: int) -> Action:
    """点击板凳牌打开只读详情，识别它是谁后再决定放主战/后援/不上场。"""
    return _click(
        "查看板凳成员", f"站位：只读查看板凳槽({src},632)的成员名称与类型，用于按攻略决定站位",
        int(src), 632, wait=0.32, expect="unit_detail", probe_src=int(src),
    )


def _deployment_info(led: RunLedger, src: int) -> dict[str, str]:
    info = led.unit_info.get(f"{int(src)},632") if isinstance(led.unit_info, dict) else None
    return dict(info or {})


def _deploy_action(snap: Snapshot, led: RunLedger, occ: dict[str, Any] | None) -> Action | None:
    if not occ:
        return None
    occupied_main = {tuple(p) for p in occ.get("main") or []}
    occupied_supp = {tuple(p) for p in occ.get("support") or []}
    # 等级同时是上阵容量（Lv3=3…Lv9=9）。优先用 HUD 的“x/y”分母。
    cap: int | None = None
    if snap.roster_text:
        m = re.search(r"/\s*(\d+)", snap.roster_text)
        if m and 1 <= int(m.group(1)) <= 9:
            cap = int(m.group(1))
    if cap is None:
        level = snap.level if snap.level is not None else led.level
        if level is not None and 1 <= int(level) <= 9:
            cap = int(level)
    blocked = set(int(x) for x in getattr(led, "blocked_deploy_src", []) or [])
    bench_all = [int(x) for x in (occ.get("bench") or [])]
    bench = [x for x in bench_all if x not in blocked]
    if not bench:
        return None

    # 真机 OCR 帧先逐张只读查看板凳；合成、新购入或实际位置移动后会出现
    # 新槽位，所以只复用仍存在槽位的身份；探针失败最多一次，不改回盲拖。
    if snap.tokens:
        failed = set(int(x) for x in getattr(led, "probe_failed_slots", []) or [])
        for src in sorted(bench, reverse=True):
            if not _deployment_info(led, src) and src not in failed:
                return _probe_unit_action(snap, led, src)

    node = snap.node or led.node
    total = len(occupied_main) + len(occupied_supp)

    def identity(src: int) -> dict[str, str]:
        return _deployment_info(led, src)

    def info_at(point: Any) -> dict[str, Any]:
        p = tuple(point)
        return dict((led.unit_info or {}).get(f"{p[0]},{p[1]}", {}) or {})

    def name_of(info: dict[str, Any] | None) -> str:
        if not info or not info.get("name"):
            return ""
        return strategy.canonical_hero_name(info.get("name"), info.get("raw_name", ""))

    def role_score(info: dict[str, Any] | None, front: bool) -> int:
        info = info or {}
        name = info.get("name") or ""
        arch = info.get("archetype", "")
        return (strategy.main_score(name, arch, node) if front
                else strategy.back_score(name, arch, node))

    # 当前真正上场/后台六人的身份（来自只读探针或已结算的拖拽）。未知不猜。
    main_items = [(tuple(p), info_at(p)) for p in sorted(occupied_main)]
    supp_items = [(tuple(p), info_at(p)) for p in sorted(occupied_supp)]
    known_on = {name_of(i) for _, i in main_items + supp_items if name_of(i)}
    role_base = sum(role_score(i, True) for _, i in main_items)
    role_base += sum(role_score(i, False) for _, i in supp_items)
    base_synergy = strategy.bond_synergy(sorted(known_on))

    def project_add(info: dict[str, Any] | None, front: bool) -> int:
        name = name_of(info)
        names = set(known_on)
        if name:
            names.add(name)
        return role_base + role_score(info, front) + strategy.bond_synergy(sorted(names)) - base_synergy

    def allowed_in_slot(info: dict[str, Any] | None, front: bool) -> bool:
        """按实时站位分选位，而不是只看费用/羁绊。

        前排三格是真出场位：目标辅助和“后援场景分更高”的牌（如琥珀、
        赤霞）不直接占前排；只有实在无人可上时才允许临时占位。目标主战
        也不被塞去后台。换人始终用严格规则，避免把核心后援换到前排。
        """
        if not info or not info.get("name"):
            return True  # 旧回放无身份帧：保留兼容的保守盲拖/同名提示学习
        name = name_of(info)
        if front:
            return name not in strategy.TARGET_LINEUP_SUPPORT and role_score(info, True) >= role_score(info, False)
        return name not in strategy.TARGET_LINEUP_MAIN

    # 换人：评估所有 新候选×旧位置，目标函数 = 站位适配分差 + 全队羁绊
    # 协同分差。仅总评明显上涨且不降低站位适配才换；确定性总分递增避免
    # 来回抖动。前排满员后即使后援仍有空位，也先做前排纠错，防止多娜
    # 这类主战牌因为“还能填后援”而被放错位置。
    MIN_SWAP_GAIN = 8

    def best_replacement(front: bool) -> Action | None:
        items = main_items if front else supp_items
        best_key: tuple[int, int, int, int, int] | None = None
        best_payload: tuple[tuple[int, int], dict[str, Any], dict[str, Any], int, int, int] | None = None
        for wp, old_info in items:
            old_name = name_of(old_info)
            if not old_name:
                continue
            old_role = role_score(old_info, front)
            for src in bench:
                new_info = identity(src)
                new_name = name_of(new_info)
                if not new_name or new_name in known_on or new_name == old_name:
                    continue
                if not allowed_in_slot(new_info, front):
                    continue
                new_role = role_score(new_info, front)
                role_delta = new_role - old_role
                if role_delta < 0:
                    continue
                new_names = set(known_on)
                new_names.discard(old_name)
                new_names.add(new_name)
                synergy_delta = strategy.bond_synergy(sorted(new_names)) - base_synergy
                gain = role_delta + synergy_delta
                if gain < MIN_SWAP_GAIN:
                    continue
                key = (gain, role_delta, synergy_delta, wp[0], src)
                if best_key is None or key > best_key:
                    best_key = key
                    best_payload = (wp, new_info, old_info, gain, role_delta, synergy_delta)
        if best_payload is None:
            return None
        wp, new_info, old_info, gain, role_delta, synergy_delta = best_payload
        new_name, old_name = name_of(new_info), name_of(old_info)
        what = "主战" if front else "后援"
        src = best_key[4]
        return _drag(
            "上阵",
            f"站位换人（全羁绊评估）：{new_name}替换{what}位{old_name}，"
            f"总评+{gain}＝站位{role_delta:+d}+羁绊{synergy_delta:+d}；"
            f"低价值或与目标体系不搭的{old_name}回板凳。",
            src, 632, wp[0], wp[1], wait=0.05, expect="board",
            deploy_target=list(wp), deploy_info=new_info, deploy_replace=True,
        )

    def fill_slot(front: bool, empties: list[tuple[int, int]]) -> Action | None:
        if not empties:
            return None
        choices: list[tuple[int, int, dict[str, str]]] = []
        for src in bench:
            info = identity(src)
            name = name_of(info)
            if name and name in known_on:
                continue
            if not allowed_in_slot(info, front):
                continue
            choices.append((project_add(info, front), src, info))
        if not choices:
            # 开荒期可能只拿到后援型/琥珀这类牌；宁可临时放上前排，也不要
            # 让真出场位空着。已有目标主战/后援严格优先，这里仅作降级兜底。
            for src in bench:
                info = identity(src)
                name = name_of(info)
                if name and (name in known_on or (front and name in strategy.TARGET_LINEUP_SUPPORT)):
                    continue
                choices.append((project_add(info, front), src, info))
        if not choices:
            return None
        _, src, chosen = max(choices, key=lambda z: (z[0], z[1]))
        target = empties[0]
        what = chosen.get("name") or "未识别角色"
        return _drag(
            "上阵",
            f"站位：把{what}放到{'主战' if front else '后援'}空位{target}；"
            f"{len(occupied_main)}主战/{len(occupied_supp)}后援，容量{cap}，"
            f"全队评估{project_add(chosen, front)}分",
            src, 632, target[0], target[1], wait=0.05, expect="board",
            deploy_target=list(target), deploy_info=chosen,
        )

    # 1) 未满：先补主战空位；主战满后先做前排纠错，再补后援空位。
    # 2) 满员或仍是半队：后援也做同样的全队评估纠错。
    empty_main = [p for p in ((638, 285), (538, 285), (738, 285)) if p not in occupied_main]
    empty_supp = [p for p in SUPPORT_SLOTS if p not in occupied_supp]
    if cap is None or total < cap:
        action = fill_slot(True, empty_main)
        if action is not None:
            return action
    action = best_replacement(True)
    if action is not None:
        return action
    if cap is None or total < cap:
        action = fill_slot(False, empty_supp)
        if action is not None:
            return action
    return best_replacement(False)


def _roster_overcap(snap: Snapshot, occ: dict[str, Any] | None) -> bool:
    """检测 HUD 的部署人数 ``x/y`` 是否超过容量。

    真机 OCR 会把人数前的双人图标识别成前导 ``1``：合法 2/3 读成 ``12/3``，
    合法 9/9 读成 ``19/9``；3-4 增援挤入第10人后 10/9 读成 ``110/9``。
    结合棋盘占用槽数消歧：真实人数应等于已占槽数，或额外增援挤入时比
    槽数多1。仅凭 transient toast「规模超出上限」会因它约1秒后消失而漏检，
    所以超员必须也能直接从 HUD 数字确认。
    """
    text = (snap.roster_text or "").replace(" ", "")
    m = re.search(r"(\d{1,3})\s*[/／]\s*(\d{1,2})", text)
    if not m:
        return False
    raw, cap = int(m.group(1)), int(m.group(2))
    if not (1 <= cap <= 9):
        return False
    candidates = {raw}
    if len(str(raw)) > 1 and str(raw).startswith("1"):
        candidates.add(int(str(raw)[1:]))
    if occ:
        slots = len(occ.get("main") or []) + len(occ.get("support") or [])
        return any(c > cap and c in {slots, slots + 1} for c in candidates)
    # 无 occupancy 的纯策略单测/极端降级：若有前导图标1则先去掉再比较。
    normalized = int(str(raw)[1:]) if raw > 9 and str(raw).startswith("1") else raw
    return normalized > cap


# ── v0.5 自动装备（全部来自真实 1280×720 后台实机取证） ─────────────────
# 已看过的稀有装备方向：优先强化输出的通用方向；套装里出现其他装备时，
# 若名字不在表内，再按 OCR 描述关键词打分，完全离线。
FORGE_PRIORITY: dict[str, int] = {
    # v0.6.1 live observations (探险工具包 / 猎人弯弓 / 更多素材的随机方向)
    "许愿扭蛋": 1050,   # 开战随机获得2件稀有装备，整队即时收益最高
    "战术目镜": 900,    # 星级越高属性加成越高；稳定但需高星
    "魔导法杖": 980,
    "蓄力长弓": 970,
    "狩猎飞刀": 950,
    "共鸣双戒": 900,
    "引魂提灯": 860,
    "协奏连弩": 840,
    "狙击弩炮": 800,
    "充能挂坠": 760,
    "突袭滑翔翼": 650,  # 开战瞬移到最远敌人身后，位移效果，输出装里优先级较低
    "嘀嗒蹦蹦玩偶箱": 300,  # 阵亡才生效；开荒稳定存活时不优先
}


def _equip_target(
    occ: dict[str, Any] | None,
    led: RunLedger | None = None,
    node: str | None = None,
) -> tuple[int, int] | None:
    """Already-deployed main fighter preferred: center, then left, then right.

    Equipment materials belong on the three main battle slots, never on a
    support slot.  During a purchase animation ``occupancy`` can briefly
    report a transient support-like blob; returning ``None`` here lets the
    normal deploy flow finish first and keeps the pending material for the
    next observation instead of wasting a drag (and possibly a material).
    """
    if not occ:
        return None
    mains = [tuple(p) for p in (occ.get("main") or [])]
    fallback_order = [(638, 285), (538, 285), (738, 285)]
    mains.sort(key=lambda p: fallback_order.index(p) if p in fallback_order else 99)
    counts: dict[tuple[int, int], int] = {}
    if led is not None:
        for item in led.equipped_items or []:
            t = item.get("target") if isinstance(item, dict) else None
            if isinstance(t, (list, tuple)) and len(t) == 2:
                tp = (int(t[0]), int(t[1]))
                counts[tp] = counts.get(tp, 0) + 1

    def rank(p: tuple[int, int]) -> int:
        if led is not None:
            info = dict((led.unit_info or {}).get(f"{p[0]},{p[1]}", {}) or {})
            if info.get("name"):
                return strategy.equipment_owner_score(info.get("name"), node)
        # 未识别身份的已上场单位按稳健默认分；仍优先原来的中路。
        return 70

    ordered = sorted(mains, key=lambda p: (-rank(p), fallback_order.index(p) if p in fallback_order else 99))
    for p in ordered:
        if counts.get(p, 0) < 3:
            return p
    return None


def _forge_choice(snap: Snapshot) -> tuple[str, int, int] | None:
    """Pick one forged-equipment direction from the four-option overlay.

    OCR returns the option name as e.g. ``'魔导法杖'`` at x≈764,y≈273; the
    whole-clickable box is left/right column × upper/lower row. Prefer a
    verified attack-oriented name, otherwise use the visible effect sentence.
    """
    cjk = re.compile(r"^[\u4e00-\u9fff]{2,8}$")
    names: list[Token] = []
    for t in snap.tokens:
        txt = t.text.strip()
        if not cjk.fullmatch(txt):
            continue
        if not (180 <= t.y <= 335 and 320 <= t.x <= 960):
            continue
        if txt in {"请选择", "稀有装备", "铸造方向"}:
            continue
        names.append(t)
    if not names:
        return None
    best: tuple[int, str, int, int] | None = None
    for t in names:
        txt = t.text.strip()
        if txt in FORGE_PRIORITY:
            score = FORGE_PRIORITY[txt]
        else:
            # Effect descriptions sit directly below the direction and stay
            # in the same column.
            left_col = t.x < 640
            desc_parts: list[str] = []
            for d in snap.tokens:
                if d is t:
                    continue
                dy = d.y - t.y
                if 10 <= dy <= 62 and (d.x < 640) == left_col:
                    desc_parts.append(d.text.strip())
            desc = "".join(desc_parts)
            score = 0
            for kw, pts in (
                ("暴击", 70), ("攻击", 60), ("增伤", 55), ("伤害", 45),
                ("穿透", 40), ("返还", 25), ("叠加", 25), ("充能", 16),
                ("回能", 12), ("能量", 10), ("恢复", 8),
                ("衰减", -25), ("阵亡", -15),
            ):
                if kw in desc:
                    score += pts
        x = 470 if t.x < 640 else 820
        y = 225 if t.y < 240 else 298
        if best is None or score > best[0]:
            best = (score, txt, x, y)
    assert best is not None
    return best[1], best[2], best[3]


def _inventory_slot_key(item: dict[str, Any]) -> str:
    """Stable logical row of a right-column inventory tile.

    Pixel ``sig`` changes on breathing/shine animations (live v0.6.1 saw a
    crystal badge cycle through fresh hashes forever).  The column's rows are
    61 px apart with the top row centered at y=100, so bucket by row index.
    """
    try:
        y = float(item.get("y", 100))
        return f"slot:{int(round((y - 100.0) / 61.0))}"
    except (TypeError, ValueError):
        return "slot:?"


def _remember_ignored_inventory(led: RunLedger, item: dict[str, Any]) -> None:
    """Remember both the frame fingerprint (legacy) and the animation-proof slot."""
    for key in (str(item.get("sig", "")), _inventory_slot_key(item)):
        if key and key not in led.inventory_ignored:
            led.inventory_ignored.append(key)


def _popup_item_name(snap: Snapshot) -> str:
    """Read the item name from the right-hand detail card header."""
    blocked = {"装备素材", "羁绊装备", "装备预览", "装备效果", "稀有装备"}
    # OCR sometimes returns a ready-made gear title together with its tier or
    # punctuation (for example ``·``/``+1``/Latin letters).  The old strict
    # CJK-only regex silently rejected it and fell back to the generic
    # "装备", so both the ledger and the human-readable summary lost the real
    # item name.  Accept any compact OCR line in the right popup header, but
    # still exclude the type labels that explain the popup rather than name
    # the item.
    for t in sorted(snap.tokens, key=lambda t: (t.y, t.x)):
        txt = re.sub(r"\s+", "", t.text)
        if not (780 < t.x and 34 <= t.y < 105 and 2 <= len(txt) <= 14):
            continue
        if txt in blocked or any(word in txt for word in blocked):
            continue
        if re.search(r"[A-Za-z0-9\u4e00-\u9fff]", txt):
            return txt
    return next(
        (
            t.text.strip() for t in snap.tokens
            if t.x > 780 and t.y < 105 and 2 <= len(t.text.strip()) <= 12
            and t.text.strip() not in blocked
            and not any(word in t.text.strip() for word in blocked)
        ),
        "装备",
    )


def _looks_like_ready_equipment(snap: Snapshot) -> bool:
    """Distinguish a ready-made purple/gold item from a material or bond badge.

    Equipment materials say 装备素材/成员装配后 and bond badges say 羁绊装备/
    装配者成为.  Ready-made gear has no forge-direction prompt: once dragged to a
    deployed main it equips immediately.  Its detail popup shows attributes or
    effects; we only treat a popup as ready gear when it is an ``equip_info``
    or carries those stat words (never a random unknown dialogue).
    """
    text = snap.text or ""
    if any(k in text for k in ("装备素材", "成员装配后", "羁绊装备", "装配者成为")):
        return False
    if snap.screen == "equip_info":
        return True
    return any(k in text for k in (
        "装备效果", "装备属性", "攻击力", "防御力", "生命值", "暴击率",
        "暴击伤害", "伤害加成", "治疗效果", "已装备",
    ))


def _equipment_action(
    snap: Snapshot, led: RunLedger, occ: dict[str, Any] | None, cfg: Any,
) -> Action | None:
    """One atomic step of inspect → remember → drag → forge → log.

    Called before the normal board/shop policy. It probes one right-column
    inventory icon at a time by clicking (popup is read-only), remembers the
    non-material fingerprints so they are not clicked again, and for an
    ``装备素材`` drags the exact same icon to an already-deployed main fighter.
    """
    if not getattr(cfg, "auto_equip", True):
        return None
    s = snap.screen

    # v1.1：现成紫/金装备不弹铸造四选一。拖拽后的下一帧直接看右栏：
    # 同一图标/逻辑槽消失且目标主战仍在 → 确认已装备；若意外出现铸造
    # 界面，则转到普通素材分支继续选择方向（兼容详情误判）。
    if led.pending_ready_check:
        payload = dict(led.pending_ready_check)
        if s == "equip_forge":
            led.pending_equip = payload
            led.pending_ready_check = None
            led.ready_wait_count = 0
        elif s in {"board", "shop"}:
            slot = _inventory_slot_key(payload)
            still_there = any(
                str(it.get("sig", "")) == str(payload.get("sig", "")) and it.get("sig")
                or _inventory_slot_key(it) == slot
                for it in (snap.inventory_items or [])
            )
            if still_there:
                led.ready_wait_count += 1
                if led.ready_wait_count <= 2:
                    return _wait("确认现成装备生效", 0.25, "现成装备已拖给主战，等待库存图标消失后核验生效")
                _remember_ignored_inventory(led, payload)
                led.pending_ready_check = None
                led.ready_wait_count = 0
                return _wait("现成装备拖拽未生效", 0.25, "两次复检库存仍在：不记作已装备，避免占满三件限额")
            item = dict(payload)
            item["choice"] = "现成装备（直接生效）"
            item["kind"] = "ready"
            # 防御动画短暂重影导致同一件被重复确认。
            already = any(
                str(x.get("sig", "")) == str(item.get("sig", ""))
                and x.get("target") == item.get("target")
                for x in (led.equipped_items or [])
            )
            if not already:
                led.equipped_items.append(item)
            led.pending_ready_check = None
            led.ready_wait_count = 0
        elif s not in {"battle", "overlimit_battle"}:
            return _wait("确认现成装备生效", 0.25, "等待库存面板恢复后核验现成装备是否已生效")

    # v0.7.1/0.8 真机首件素材漏装：1-1 入场宝箱白光先让占用=0；0.45s 后
    # 手牌已出现，但白光仍会吞掉第一次点击。因此一旦在无牌帧看见库存，
    # 无论下一帧是否已经发牌，都累计等两段 0.65s 再开始点素材。
    if s == "board" and isinstance(occ, dict) and snap.inventory_items:
        main_n = len(occ.get("main") or [])
        support_n = len(occ.get("support") or [])
        bench_n = len(occ.get("bench") or [])
        total_n = main_n + support_n + bench_n
        intro_waits = int(led.equip_intro_waits)
        if intro_waits < 2 and (intro_waits > 0 or total_n == 0):
            led.equip_intro_waits = intro_waits + 1
            return _wait(
                "等待棋盘入场动画",
                0.65,
                "棋盘仍在开箱/发牌白光中（或刚完成发牌），先等动画收尾再识别右栏素材，避免首击被吞后误忽略",
                expect="board",
            )
        if intro_waits >= 2:
            led.equip_intro_waits = 0

    # 1) 无论是否由本程序触发，只要当前是铸造界面就选一个最优方向。
    if s == "equip_forge":
        choice = _forge_choice(snap)
        if choice is not None:
            name, x, y = choice
            target = None
            if led.pending_equip:
                target = led.pending_equip.get("target")
            return _click(
                f"铸造{name}", f"装备：从四方向中选{name}（输出优先）",
                x, y, wait=0.55, expect="board", equip_choice=name, equip_target=target,
            )
        # 真机 v0.7：点击素材后的第一帧可能只读出标题，四张方向牌还在
        # 渐入动画中（OCR 空框）。此时绝不能把空卡牌名写进账本！
        # 本地等待半秒重截，通常第二帧就能读到四个装备名。
        return _wait(
            "等待铸造方向选项",
            0.5,
            "装备：铸造界面已出现但四张方向牌仍在动画中，等待重截后再本地选",
            expect="equip_forge",
        )

    # v0.6.1 live: the right-bar material pouch opens a four-card drawer.
    # It is NOT a detail overlay: clicking blank does not equip anything.
    # Pick the first craftable card; the same click closes the drawer and
    # places that material in the ordinary bottom inventory slot.  Never call
    # this a drag or use the placeholder text "装备素材" as a material name.
    if s == "inventory_drawer":
        led.pending_inspect_item = None
        led.inspect_wait_count = 0
        led.inspect_retry_count = 0
        return _click(
            "从素材抽屉取出一件素材",
            "右栏展开了多件装备素材：点击第一张材料卡（约326,115），收起抽屉并把该素材放入右栏底部供自动拖拽铸造",
            326, 115, wait=0.45, expect="board/shop", drawer_pick=True,
        )

    # 2) 查看弹层加载中（旧分类 unknown：显示装备素材/预览也兼容）。
    pending_inspect = led.pending_inspect_item
    if pending_inspect:
        # 右栏详情弹层不只有“装备素材”，也可能出现“羁绊装备”（例如
        # 火力压制徽章）。不能把这类弹层当作普通商店继续点右栏，否则会
        # 永远处于 识别素材→等待详情→再次识别 的循环。以屏幕文字作为
        # 第二道保险，分类器漂移时仍能正常关闭它并记下指纹跳过。
        inventory_detail = (
            s == "equip_info"
            or "装备预览" in snap.text
            or "成员装配后" in snap.text
            or "装配者成为" in snap.text
            or "羁绊装备" in snap.text
        )
        if inventory_detail:
            item = dict(pending_inspect)
            if _looks_like_ready_equipment(snap):
                item["name"] = _popup_item_name(snap)
                item["kind"] = "ready"
                led.pending_ready_equip = item
            elif "装备素材" in snap.text:
                title = _popup_item_name(snap)
                item["name"] = title
                led.pending_material = item
                led.equip_retry_count = 0
            else:
                _remember_ignored_inventory(led, item)
            led.pending_inspect_item = None
            led.inspect_wait_count = 0
            led.inspect_retry_count = 0
            return _click("关闭素材详情", "素材详情已读取，点空白关闭弹层回到棋盘", 330, 220, wait=0.30, expect="board/shop")
        if s in {"board", "shop"}:
            led.inspect_wait_count += 1
            if led.inspect_wait_count <= 2:
                return _wait("等待素材详情", 0.25, "点击库存图标后等待右侧详情出现")
            # 三次都还是普通棋盘/商店（可能点击未生效，或遇到尚未识别的
            # 弹层）：如果尚未重试过，先重新点同一个仍在右栏的图标一次。
            # 真机 1-1 开箱白光曾吞掉首击；一次有界重试避免永久忽略真素材。
            if int(led.inspect_retry_count) < 1:
                led.inspect_retry_count += 1
                led.inspect_wait_count = 0
                return _click(
                    "重试识别右侧素材",
                    f"库存({pending_inspect.get('x', 1167)},{pending_inspect.get('y', 100)})详情尚未出现，仍在右栏，重试点击一次",
                    int(pending_inspect.get("x", 1167)), int(pending_inspect.get("y", 100)), wait=0.45,
                    inventory_click=str(pending_inspect.get("sig", "")),
                )
            # 再失败就按指纹跳过并点空白关闭，绝不再点同一个图标形成死循环。
            _remember_ignored_inventory(led, pending_inspect)
            led.pending_inspect_item = None
            led.inspect_wait_count = 0
            led.inspect_retry_count = 0
            return _click("关闭未识别库存详情", "库存详情等待超时：记录指纹并点空白关闭，继续正常流程", 330, 220, wait=0.30)
        elif s == "unknown" and len(snap.tokens) >= 2:
            item = dict(pending_inspect)
            if _looks_like_ready_equipment(snap):
                # 分类器偶尔只给到 unknown，但已点开的是右栏库存；若文字
                # 明确是装备属性/效果，同样收为现成装备候选。
                item["name"] = _popup_item_name(snap)
                item["kind"] = "ready"
                led.pending_ready_equip = item
            else:
                # 其他道具/卷轴：记指纹跳过并关闭，不消耗它。
                _remember_ignored_inventory(led, item)
            led.pending_inspect_item = None
            led.inspect_wait_count = 0
            led.inspect_retry_count = 0
            return _click("关闭库存详情", "库存详情已读取：现成装备待拖给主战；羁绊徽章/其他道具记录指纹后跳过", 330, 220, wait=0.30)

    # 3) 素材已拖出：等弹窗出现；短暂重试，避免画面延迟时重复拖动。
    if led.pending_equip and s in {"board", "shop"}:
        led.equip_wait_count += 1
        if led.equip_wait_count <= 2:
            return _wait("等待铸造方向", 0.25, "装备素材已拖主力，等待四方向选择界面")
        if int(led.equip_retry_count) < 1:
            # 真机 v1.11：素材拖拽偶发未被游戏接收（库存仍在、界面仍是棋盘/
            # 商店）。保留同一份素材载荷，下一帧按仍在右栏的位置再拖一次。
            # 只在未离开 board/shop 时重试；若已经出现 equip_forge 会在上面的
            # 分支直接选方向，绝不会重复拖动造成二次消耗。
            led.equip_retry_count += 1
            led.pending_material = dict(led.pending_equip)
            led.pending_equip = None
            led.equip_wait_count = 0
            return _wait("重试拖拽装备素材", 0.20, "首拖后未出现铸造方向，素材仍在右栏：准备有界重试一次")
        _remember_ignored_inventory(led, led.pending_equip)
        led.pending_equip = None
        led.equip_wait_count = 0
        led.equip_retry_count = 0
        return _wait("跳过未生效素材", 0.25, "两次等待未出现铸造界面：记入忽略并继续")

    if s not in {"board", "shop"}:
        return None

    # 4) 明细已确认是装备素材：立刻拖到已上场主力（优先主战中心）。
    if led.pending_material:
        iteminfo = dict(led.pending_material)
        sig = str(iteminfo.get("sig", ""))
        current = next((it for it in (snap.inventory_items or []) if it.get("sig") == sig), None)
        if current is None:
            # 图像指纹可能随数量变化/动画变化；仍保留一次“重查同一位置”。
            current = next((it for it in (snap.inventory_items or []) if it.get("y") == iteminfo.get("y")), None)
        if current is None:
            led.pending_material = None
            return None
        target = _equip_target(occ, led, snap.node or led.node)
        if target is None:
            # 本节点还没上阵：等正常商店流程先上阵再处理。若三名主战都已
            # 满3件（9件总容量），则把当前素材记入已忽略，不死循环重试。
            if isinstance(occ, dict) and (occ.get("main") or []):
                _remember_ignored_inventory(led, current)
                led.pending_material = None
            return None
        payload = dict(current)
        payload["sig"] = sig or current.get("sig", "")
        payload["name"] = iteminfo.get("name", "装备素材")
        payload["target"] = list(target)
        led.pending_material = None
        return _drag(
            f"装备素材→主力{payload['name']}",
            f"从右栏({current['x']},{current['y']})拖到主力槽{target}，触发稀有装备铸造；下一帧核对四方向界面",
            int(current["x"]), int(current["y"]), int(target[0]), int(target[1]),
            wait=0.55, expect="equip_forge", equip_material=payload["sig"], equip_payload=payload,
        )

    # 4b) 明细确认是现成紫/金装备：直接拖给已上场主战，不经过铸造选择。
    if led.pending_ready_equip:
        iteminfo = dict(led.pending_ready_equip)
        sig = str(iteminfo.get("sig", ""))
        current = next((it for it in (snap.inventory_items or []) if it.get("sig") == sig), None)
        if current is None:
            current = next((it for it in (snap.inventory_items or []) if it.get("y") == iteminfo.get("y")), None)
        if current is None:
            led.pending_ready_equip = None
            return None
        target = _equip_target(occ, led, snap.node or led.node)
        if target is None:
            if isinstance(occ, dict) and (occ.get("main") or []):
                _remember_ignored_inventory(led, current)
                led.pending_ready_equip = None
            return None
        payload = dict(current)
        payload["sig"] = sig or current.get("sig", "")
        payload["name"] = iteminfo.get("name", "现成装备")
        payload["target"] = list(target)
        payload["kind"] = "ready"
        led.pending_ready_equip = None
        return _drag(
            f"现成装备→主力{payload['name']}",
            f"从右栏({current['x']},{current['y']})直接拖给主力槽{target}；现成装备应立刻生效，下一帧用库存图标减少核验",
            int(current["x"]), int(current["y"]), int(target[0]), int(target[1]),
            wait=0.55, expect="board/shop", equip_ready=payload["sig"], equip_payload=payload,
        )

    # 5) 扫描右侧库存：只点还没看过的图标。已标明是装备素材的会在上一步拖走。
    ignored = set(str(x) for x in (led.inventory_ignored or []))
    # v0.6.1 live: real craftable materials sit at the bottom of the column;
    # top icons are often bound/relic badges with a breathing animation that
    # changes their pixel fingerprint every frame.  Scan bottom-up so a
    # material is processed first instead of looping on those animations.
    for it in reversed(snap.inventory_items or []):
        sig = str(it.get("sig", ""))
        if not sig or sig in ignored or _inventory_slot_key(it) in ignored:
            continue
        led.pending_inspect_item = dict(it)
        led.inspect_wait_count = 0
        led.inspect_retry_count = 0
        return _click(
            "识别右侧素材", f"库存({it['x']},{it['y']})：点开只读详情，若是装备素材下一步自动拖给主力",
            int(it["x"]), int(it["y"]), wait=0.35, inventory_click=sig,
        )
    return None


def _bench_cull_action(snap: Snapshot, led: RunLedger, occ: dict[str, Any] | None, node: str | None) -> Action | None:
    """v0.9：板凳已满9张时，出售已识别的低优先级冗余，给目标牌/升星腾位置。

    只卖 OCR 已确认身份、且不属于导入九人阵容/当前转型核心的牌；未知身份
    不盲卖。目标牌即使重复也保留用于冲星，宁可暂缓购买也不误清核心。
    """
    bench = [int(x) for x in ((occ or {}).get("bench") or [])]
    if len(bench) < len(BENCH_ESTIMATE) or not node:
        return None
    known: list[tuple[int, int, str]] = []
    for src in bench:
        info = _deployment_info(led, src)
        name = str(info.get("name") or "")
        if name:
            known.append((strategy.bench_keep_score(name, node), src, name))
    if not known:
        return None
    score, src, name = min(known, key=lambda z: (z[0], z[1]))
    if score >= 1000:
        # 全是导入阵容/升星素材：不卖核心，等待合成或先上场再购买。
        return None
    led.unit_info.pop(f"{src},632", None)
    return _drag(
        "出售冗余成员",
        f"板凳满{len(bench)}/9：按经营保留分出售最低优先的已知牌{name}（{score}分）"
        "腾出棋池，避免因多余旧牌堵死目标阵容的购买/升星",
        src, 632, 1120, 640, wait=1.5, expect="shop", cull_bench=True,
        cull_name=name, cull_score=score,
    )


def _final_clear_liquidation_action(
    snap: Snapshot, led: RunLedger, occ: dict[str, Any] | None, node: str | None,
) -> Action | None:
    """3-7 低金清仓：卖掉既不能上场、也帮不到在场升星的闲置板凳，换钱刷新。

    只卖 OCR 已确认、非预设九人、且场上没有同名本体的牌。目标九人即使暂时
    在板凳（等待换人或凑星）也一律不卖；未知身份更不盲卖。每卖一张下一帧
    重新读金币/星级和新商店，避免一次误卖多张核心。
    """
    if not strategy.is_final_clear(node) or snap.gold is None or snap.gold >= strategy.FINAL_CLEAR_EXPLORE_FLOOR:
        return None
    bench = [int(x) for x in ((occ or {}).get("bench") or [])]
    if not bench:
        return None
    field_names: set[str] = set()
    for key, info in (led.unit_info or {}).items():
        if not isinstance(info, dict):
            continue
        try:
            if int(str(key).split(",")[-1]) == 632:
                continue
        except (TypeError, ValueError):
            continue
        who = strategy.canonical_hero_name(info.get("name"), str(info.get("raw_name") or ""))
        if who:
            field_names.add(who)
    known: list[tuple[int, int, str, int]] = []
    for src in bench:
        info = _deployment_info(led, src)
        name = str(info.get("name") or "")
        if not name:
            continue
        canon = strategy.canonical_hero_name(name, str(info.get("raw_name") or ""))
        if not canon or strategy.lineup_member(canon) or canon in field_names:
            continue
        score = strategy.bench_keep_score(canon, node)
        if score >= 1000:
            continue
        card = CARDS.get(canon)
        price = int(card.cost) if card is not None else 0
        known.append((score, src, canon, price))
    if not known:
        return None
    score, src, name, price = min(known, key=lambda z: (z[0], z[1]))
    led.unit_info.pop(f"{src},632", None)
    return _drag(
        "出售冗余成员",
        f"3-7余额{snap.gold}金不足{strategy.FINAL_CLEAR_EXPLORE_FLOOR}金：出售不能上场且升星无望的闲置{name}"
        f"（约+{price}金，原价返还），换钱继续刷新寻找金品质/预设九人提升战力；核心与在场角色不动",
        src, 632, 1120, 640, wait=1.5, expect="shop", cull_bench=True,
        cull_name=name, cull_score=score, cull_price=price, liquidate_bench=True,
    )


def decide_shop(snap: Snapshot, led: RunLedger, cfg: Any, occ: dict[str, Any] | None) -> Action:
    # 0) 超员警告：必须卖一张闲牌（优先左端最低价值/最老）或升级，本地先卖一张。
    if "规模超出上限" in snap.text or _roster_overcap(snap, occ):
        bench = list((occ or {}).get("bench") or [])
        if bench and getattr(cfg, "allow_sell_when_overcap", True):
            return _drag("出售冗余成员", "超员提示：把最左（最老/通常最低价值）板凳牌拖向贤才商店出售，腾出人口", bench[0], 632, 1120, 640, wait=1.5, expect="shop")
        return Action("stop", "超员但未识别到可出售板凳", "本地规则无法确定出售对象；为保护阵容，停止并保留现场", meta={"screen":"shop", "options":["出售最低价值板凳","购买经验升级"]})
    # 0.5) v0.9：满板凳时先上阵/换下弱牌，再把冗余低价值牌卖给贤才商店腾格。
    #      不再因为 bench_count>=9 就整店停止购买，导致一直无法升星。
    node = snap.node or led.node
    if node is not None and strategy.phase_of(node) != "legacy":
        bench_now = list((occ or {}).get("bench") or [])
        if len(bench_now) >= len(BENCH_ESTIMATE):
            a = _deploy_action(snap, led, occ)
            if a:
                return a
            a = _bench_cull_action(snap, led, occ, node)
            if a:
                return a
    # 1) 优先买本帧能负担的最高价值核心。
    a = _shop_purchase(snap, led, occ)
    if a:
        return a
    # 2) 买经验（只在富余、且未满级时；随等级扩人口给新核上场）。
    a = _xp_candidate(snap, led)
    if a:
        return a
    # 3) 有免费的刷新就用（限定优先，其次免费）；付费默认关。
    kind = snap.refresh_kind
    cap = 8
    gold = snap.gold
    node_key = str(node or "?")
    phase = strategy.phase_of(node) if node is not None else "unknown"
    refresh_banned = bool(getattr(snap, "refresh_banned", False)) or "禁止刷新" in snap.text
    if refresh_banned:
        # v1.5 真机：金祝福「封闭建设」让接下来3节点商店按钮变成「禁止刷新」。
        # 这不是付费刷新，点多少次都不会有结果；直接走买牌/升星/上阵/继续。
        can_refresh, why_refresh, paid_limit_ok = False, "祝福效果使商店当前禁止刷新，跳过刷新", True
    elif node_key in (getattr(led, "refresh_blocked_nodes", None) or []):
        can_refresh, why_refresh, paid_limit_ok = False, "连续刷新未使金币/报价变化，已停止无效刷新", True
    elif node is None:
        # 与 _shop_purchase 同上：未知阶段只能上阵/继续，不做刷新赌博。
        can_refresh, why_refresh, paid_limit_ok, phase = False, "节点未知：不刷新", True, "unknown"
    elif phase != "legacy":
        can_refresh, why_refresh = strategy.refresh_allowance(
            kind, node, led.refreshes(snap.node), gold,
            paid_enabled=bool(getattr(cfg, "allow_paid_refresh", False)),
        )
        paid_limit_ok = True
    else:
        can_refresh = kind in {"limited", "free"}
        if getattr(cfg, "allow_paid_refresh", False) and kind == "paid":
            can_refresh = bool(gold is not None and gold >= 4)
        why_refresh = "旧逻辑：免费/限定刷新" if can_refresh else "当前不适用免费刷新"
        paid_limit_ok = led.refreshes(snap.node) < cap
    if can_refresh and paid_limit_ok and (phase != "legacy" or led.refreshes(snap.node) < cap):
        labels = {"limited": "限定刷新", "free": "免费刷新", "paid": "刷新（付费）"}
        return _click(
            labels.get(kind or "", "刷新"),
            f"商店：买完当前可买池，用{labels.get(kind or '', kind)}继续找核心/升星；{why_refresh}"
            f"（本节点第{led.refreshes(snap.node)+1}次）",
            1020, 253, wait=0.85, refresh=kind, guide_refresh=(phase != "legacy"),
        )
    # 4) 上阵：把最新可用的板凳牌填到空位（等级扩张后立即生效）。
    a = _deploy_action(snap, led, occ)
    if a:
        return a
    # 4.5) v1.2：3-7余额低于5时，如果板凳还有无法上场、升星无望的闲置牌，
    #      先卖掉换刷新/买强牌的钱；每卖一张都重新读商店，核心与在场牌不动。
    if node is not None:
        a = _final_clear_liquidation_action(snap, led, occ, node)
        if a:
            return a
    # 5) 离开商店。
    t = _find(snap.tokens, "继续探索")
    out = _click_token("继续探索", "商店：购买/刷新/上阵完成，继续探索", t, CONTINUE, wait=1.8, expect="battle/event/victory")
    return out or _click("继续探索", "商店完成（OCR缺失，校准）", CONTINUE[0], CONTINUE[1], wait=1.8)


def decide(snap: Snapshot, led: RunLedger, cfg: Any, *, occ: dict[str, Any] | None = None) -> Action:
    """给当前一帧返回恰好一个原子动作。"""
    s = snap.screen
    if s == "resume_confirm":
        # 不破坏玩家已有调查：只接受独立按钮文字「继续调查」，不能点到
        # 正文的“是否继续调查”，也不能误选红色「放弃」导致进度清空。
        resume = next(
            (t for t in snap.tokens
             if re.sub(r"\s+", "", t.text) == "继续调查" and t.y >= 350),
            None,
        )
        return _click_token(
            "继续已有调查",
            "发现进行中的深度调查：点继续调查保留已有进度，不放弃已有收获",
            resume, (781, 507), wait=1.5, expect="board/shop/event/battle",
        )
    if s == "underfilled_confirm":
        # 固定模态提示「出战人数未满，是否确认探索」：右下角「确认」继续
        # 当前探索，左下角「取消」会留在原页并可能循环。正文里有“是否确认
        # 探索”，不能拿第一个包含“确认”的 OCR 框；只接受独立按钮文字。
        confirm = [
            t for t in snap.tokens
            if t.y >= 350 and t.x >= 420
            and re.sub(r"\s+", "", t.text) in {"确认", "Space确认", "空格确认"}
        ]
        button = min(confirm, key=lambda t: (t.y, t.x)) if confirm else None
        return _click_token(
            "确认出战人数未满",
            "出战人数未满弹窗：点确认继续当前探索，不选取消也不终止本局",
            button, (796, 508), wait=1.2, expect="board/shop/event",
        )
    if s != "event_options":
        led.pending_event_attempt = None
        led.event_wait_count = 0
    equip_action = _equipment_action(snap, led, occ, cfg)
    if equip_action is not None:
        return equip_action
    # v0.8 只读定位：点开板凳牌后先保存名字/类型，再关闭详情回到商店决策。
    if getattr(led, "pending_probe", None):
        src = int(led.pending_probe.get("src", 0))
        if s == "unit_detail":
            info = _unit_identity(snap)
            if info and src:
                led.unit_info[f"{src},632"] = info
            elif src and src not in led.probe_failed_slots:
                led.probe_failed_slots.append(src)
            led.pending_probe = None
            led.probe_wait_count = 0
            return _click("关闭成员详情", "站位：已识别档位/类型，点空白回到商店继续上阵", 1000, 300, wait=0.35, expect="board/shop")
        if s in {"board", "shop"}:
            led.probe_wait_count = int(getattr(led, "probe_wait_count", 0)) + 1
            if led.probe_wait_count <= 3:
                return _wait("等待成员详情", 0.25, "站位：点击手牌后等待只读角色详情侧栏")
            # 三拍仍没出现详情：可能是点击被动画吞掉。此槽后续直接按未知
            # 角色处理，不反复点同一张；下个节点仍可重新探测。
            if src and src not in led.probe_failed_slots:
                led.probe_failed_slots.append(src)
            led.pending_probe = None
            led.probe_wait_count = 0
            return _wait("跳过未读成员", 0.25, "站位：成员详情未出现，本节点按保守默认分处理")
    if s == "home":
        t = _find(snap.tokens, "调查开始")
        return _click_token("调查开始", "主页：一键自动开始新一局尖兵陷阵", t, (1100, 625), wait=1.5, expect="depth_select") or _click("调查开始", "主页（校准）", 1100, 625)
    if s == "depth_select":
        cur = _depth(snap)
        if cur is None:
            # OCR 偶尔漏了当前深度，先等待而不盲拖。
            return _wait("认定深度", 0.8, "深度选择：未读到当前深度，等待后重截")
        requested = getattr(cfg, "target_depth", None)
        requested = int(requested) if requested is not None else None
        fallback_from: int | None = None
        # 实机（v1.6）：向上拖到未解锁档后，右上角会出现“返回最高深度”。
        # 点它一次即可回到已解锁最高；旧版向上探测既没必要，又会在未解锁
        # 的24/25/…反复撞墙、误以为30是最高。
        return_highest = _find(snap.tokens, "返回最高深度", ymax=140)
        if return_highest is None:
            return_highest = _find(snap.tokens, "最高深度", ymax=140)
        if requested is None:
            if return_highest is not None and led.depth_return_clicks < 1:
                return _click_token(
                    "返回最高深度",
                    f"深度选择：当前停在深度{cur}，点击右上角“返回最高深度”回到当前已解锁最高档",
                    return_highest, None, wait=1.0, expect="depth_select", depth_return=True,
                )
            if return_highest is not None and led.depth_return_waits < 2:
                # 已点过一次“返回最高深度”：给滚动/OCR 一点时间，绝不再次
                # 向上拖或点击按钮刷屏。最多等两拍，之后按当前高亮直接开始。
                led.depth_return_waits += 1
                return _wait("确认最高难度", 0.4, f"深度选择：正在回到当前已解锁最高难度（界面暂显示深度{cur}）")
            led.depth_effective = cur
            why = f"深度选择：使用当前可选的最高已解锁深度{cur}，开始行动"
            return (
                _click_token(
                    "开始行动", why, _find(snap.tokens, "开始行动"), (1160, 650), wait=1.8,
                    expect="authority/opening", depth_effective=cur, depth_auto=True,
                )
                or _click(
                    "开始行动", why + "（OCR未定位，用校准坐标）", 1160, 650, wait=1.8,
                    depth_effective=cur, depth_auto=True,
                )
            )
        target = requested
        if target > cur:
            if return_highest is not None and led.depth_return_clicks < 1:
                # 当前高亮可能在较低/未解锁行；先按界面提供的正规入口回最高，
                # 再由下一帧的真实最高值判断目标是否尚未解锁。
                return _click_token(
                    "返回最高深度",
                    f"深度选择：目标{target}高于当前高亮{cur}，先点右上角“返回最高深度”确认已解锁最高档",
                    return_highest, None, wait=1.0, expect="depth_select", depth_return=True,
                )
            # 当前就是已解锁最高（或已点过返回最高）：绝不向上拖到未解锁档。
            fallback_from = target
            target = cur
        if cur != target:
            delta = cur - target
            step = max(-3, min(3, delta))
            y2 = max(120, min(650, 500 - step * 100))
            return _drag(
                "调整深度",
                f"深度选择：当前深度{cur}，目标{target}，向下拖动{step}档",
                900, 500, 900, y2, duration_ms=600, wait=0.65, expect="depth_select",
                depth_fallback_from=fallback_from, depth_target=target,
            )
        t = _find(snap.tokens, "开始行动")
        if fallback_from is not None:
            why = f"深度选择：所选深度{fallback_from}尚未解锁，已顺延到当前可选的最高已解锁深度{cur}，开始行动"
        elif requested is None:
            why = f"深度选择：使用当前可选的最高已解锁深度{cur}，开始行动"
        else:
            why = f"深度选择：当前高亮深度={cur}，开始行动"
        led.depth_effective = cur
        return (
            _click_token(
                "开始行动", why, t, (1160, 650), wait=1.8, expect="authority/opening",
                depth_effective=cur, depth_fallback_from=fallback_from, depth_auto=requested is None,
            )
            or _click(
                "开始行动", why + "（校准）", 1160, 650, wait=1.8,
                depth_effective=cur, depth_fallback_from=fallback_from, depth_auto=requested is None,
            )
        )
    if s in {"authority_select", "authority_confirm"}:
        # v1.8：七种权能自由选择。卡面是横向轮播：初始视口是1–4，
        # 向左拖一次后视口是4–7。用 OCR 的真实标题定位，不按“第几列”
        # 猜名字；选择后按钮出现在所选卡正下方，确认坐标也随卡片水平居中。
        requested = str(getattr(cfg, "authority", DEFAULT_AUTHORITY) or DEFAULT_AUTHORITY).strip()
        target = authority_by_name(requested)
        if target is None or requested.lower() == ASK_AUTHORITY:
            target = authority_by_name(DEFAULT_AUTHORITY)
            assert target is not None
        desired = target.name
        seen: dict[str, Token] = {}
        for tok in snap.tokens:
            compact = normalize_authority_text(tok.text)
            for info in AUTHORITIES:
                if compact in {normalize_authority_text(info.name), normalize_authority_text(info.skill)}:
                    # 标题/技能名取最高处那张，避免下方说明文字偶然同名。
                    if info.name not in seen or tok.y < seen[info.name].y:
                        seen[info.name] = tok
        hit = seen.get(desired)
        if s == "authority_confirm":
            selected = led.authority_selected or desired
            # 确认按钮在所选卡底部中央；优先用它自己的OCR框中心。
            tx = _find(snap.tokens, "确认")
            fallback_x = int(led.authority_choice_x or (hit.x + hit.w // 2 if hit else 640))
            return (
                _click_token(
                    "确认权能", f"权能确认：{selected}；点击所选卡下方的确认按钮",
                    tx, (fallback_x, 600), wait=1.8, expect="stage_intro/1-1",
                    authority_confirm=selected,
                )
                or _click(
                    "确认权能", f"权能确认：{selected}（校准）", fallback_x, 600, wait=1.8,
                    expect="stage_intro/1-1", authority_confirm=selected,
                )
            )
        # 少数情况下已选中、确认按钮已出现但OCR漏了“确认”两个字，
        # 此时标题会从 y≈200 上移到 y≈160；直接点同一张卡下方按钮。
        if led.authority_selected == desired and hit is not None and hit.y < 185:
            cx = hit.x + hit.w // 2
            return _click(
                "确认权能", f"权能确认：{desired}；已选中且标题上移，点击卡下确认按钮",
                cx, 600, wait=1.8, expect="stage_intro/1-1",
                authority_confirm=desired, authority_x=cx,
            )
        if hit is not None:
            cx = hit.x + hit.w // 2
            return _click(
                f"选择{desired}",
                f"权能选择：按配置选择{target.index}.{desired}（{target.skill}：{target.short}）",
                cx, 395, wait=1.05, expect="authority_confirm",
                authority_choice=desired, authority_x=cx,
            )
        if target.index <= 4:
            # OCR异常时保留旧版第四张的已测坐标；其余档不用盲点。
            if target.index == 4 and not seen:
                return _click(
                    f"选择{desired}", f"权能选择：{desired}（OCR未定位，校准第4张）",
                    1060, 420, wait=1.05, expect="authority_confirm",
                    authority_choice=desired, authority_x=1060,
                )
            return _drag(
                "权能回看左侧", f"目标是1–4号{desired}但当前视口未定位；先向左回看",
                300, 390, 900, 390, duration_ms=650, wait=0.65,
                expect="authority_select", authority_scroll="left_retry",
            )
        # 目标在5–7号，向左拖看右侧；最多尝试三次，实际拖动仅在
        # OCR仍未看到目标时发生，绝不盲点未知卡片。
        pos = led.authority_scroll_pos
        if pos not in {"right", "right_retry", "right_final"}:
            return _drag(
                "权能向右翻页", f"目标是{target.index}号{desired}，在初始视口右侧；向左拖动权能卡列",
                1000, 390, 470, 390, duration_ms=700, wait=1.05,
                expect="authority_select", authority_scroll="right",
            )
        if pos == "right":
            return _drag(
                "权能向右翻页（重试）", f"{desired}仍未被OCR定位，再拖一次向右看5–7号",
                1000, 390, 470, 390, duration_ms=700, wait=1.05,
                expect="authority_select", authority_scroll="right_retry",
            )
        if pos == "right_retry":
            return _drag(
                "权能向右翻页（第二次重试）", f"{desired}仍未被OCR定位，最后一档拖动",
                1000, 390, 440, 390, duration_ms=700, wait=1.05,
                expect="authority_select", authority_scroll="right_final",
            )
        # 已确认看到右视口的4–7号，但目标标题单独漏识别：仅此时按右侧
        # 四列实测中心校准；若一个右视口名字也没有，则等待OCR重读。
        if any(info.name in seen for info in AUTHORITIES[3:]):
            calibrated = {4: 285, 5: 565, 6: 852, 7: 1140}.get(target.index)
            if calibrated is not None:
                return _click(
                    f"选择{desired}", f"权能选择：右视口已定位，{desired}标题漏读，用实测列中心校准",
                    calibrated, 395, wait=1.05, expect="authority_confirm",
                    authority_choice=desired, authority_x=calibrated,
                )
        return _wait("权能OCR重读", 0.45, f"权能视口已向右翻动，等待重读{desired}标题")
    if s == "stage_intro":
        return _click("过场继续", "阶段开场：点空白/中心继续", 640, 600, wait=1.3)
    if s == "stage_clear":
        # 找下一阶段圆圈或回退校准坐标。
        cur_stage = 1
        if led.node:
            m = re.match(r"(\d)", led.node)
            if m:
                cur_stage = int(m.group(1))
        nxt = cur_stage + 1
        target = None
        for t in snap.tokens:
            if t.text.strip() == str(nxt) and 220 <= t.y <= 390:
                target = t
                break
        if target is not None:
            return _click("选择下一阶段", f"阶段结算：进入阶段{nxt}", target.x + target.w // 2, target.y + target.h // 2, wait=1.8)
        fallback_x = {2: 640, 3: 1000}.get(nxt)
        if fallback_x:
            return _click("选择下一阶段", f"阶段结算：进入阶段{nxt}（校准）", fallback_x, 320, wait=1.8)
        return _wait("阶段结算", 1.0, "阶段结算：等待新阶段画面")
    if s == "qiji_choice":
        risk = getattr(cfg, "risk", "balanced")
        # v1.1：玩家要求难度/契机至少紫色档。默认 balanced 不再在第一
        # 阶段退回“稳妥推进”，而是所有节点优先选紫色“深入险境”；
        # 只有玩家显式 --risk safe 才用低档，--risk bold 才冲最高档。
        # 若 OCR 界面缺少紫色字样但存在更高档，按已知校准抓取。
        if risk == "bold":
            word = "背水一战"
        elif risk == "safe":
            word = "稳妥推进"
        else:
            word = "深入险境"
        t = _find(snap.tokens, word)
        if t is None:
            # some OCR returns each word in separate tokens; use calibration by chosen name.
            xmap = {"稳妥推进": 300, "深入险境": 643, "背水一战": 960}
            a = _click(word, f"契机挑战：选{word}（无OCR框，校准）", xmap[word], 510, wait=1.8)
        else:
            a = _click(word, f"契机挑战：选{word}（风险档={risk}）", t.x + 100, 510, wait=1.8)
        led.qiji_choices.append({"node": led.node, "word": word, "risk": risk})
        return a
    if s == "victory":
        t = _find(snap.tokens, "继续探索")
        return _click_token("继续探索", "战斗胜利：继续探索（首击偶被吞会在下一帧重试）", t, CONTINUE_VICTORY, wait=1.8, expect="board/event") or _click("继续探索", "战斗胜利（校准）", 635, 657)
    if s in {"event_story", "story"}:
        t = _find(snap.tokens, "点击继续")
        return _click_token("事件翻页", "事件/剧情文本：点击继续", t, (1150, 660), wait=1.1)
    if s == "blessing_select":
        return _blessing_action(snap, led)
    if s == "event_options":
        return guard_event_action(snap, led, choose_event_option(snap, led))
    if s == "dice_roll":
        t = _find(snap.tokens, "投掷")
        return _click_token("投掷骰子", "记录过的事件骰：投掷，等待约3秒结果", t, (640, 650), wait=3.2) or _click("投掷骰子", "骰子（校准）", 640, 650, wait=3.2)
    if s == "dice_result":
        t = _find(snap.tokens, "点击空白处继续") or _find(snap.tokens, "点击继续")
        return _click_token("骰子结果继续", "骰子判定已出，点空白/继续收下结果", t, (640, 520), wait=1.3)
    if s == "reinforcement_overlay":
        return _click("关闭增援补给", "奖励/增援浮层：点空白收下并回棋盘", 1000, 300, wait=1.2)
    if s == "overlimit_title":
        return _click("进入超限之战", "终局后标题：点空白继续", 1000, 300, wait=1.5)
    if s == "overlimit_comic":
        return _wait("超限加载等待", 4.0, "超限加载漫画《关怀备至》：等它自动进入战斗")
    if s in {"battle", "overlimit_battle"}:
        return _wait("战斗等待", 22.0 if s == "battle" else 12.0, "战斗：自动战斗已开，只读等待下一次截帧")
    if s == "ending_story":
        t = _find(snap.tokens, "点击继续")
        return _click_token("结局继续", "超限战后结局文本：点击继续", t, (1150, 660), wait=1.4)
    if s == "final_score":
        if "结束调查" in snap.text:
            t = _find(snap.tokens, "结束调查")
            return _click_token("结束调查", "终盘失败结算：点结束调查回到尖兵陷阵主页", t, (640, 660), wait=1.8)
        t = _find(snap.tokens, "查看战报")
        return _click_token("查看战报", "终盘胜利：查看完整战报", t, (640, 660), wait=1.4)
    if s == "report":
        t = _find(snap.tokens, "确认")
        return _click_token("战报确认", "终盘战报：确认并回主页", t, (640, 660), wait=1.8)
    if s == "board":
        t = _find(snap.tokens, "贤才商店")
        # 按钮上沿的文字中心实测点不中（被吞多次）；使用整按钮校准中心。
        # OCR仍用于确认当前确实是board画面。
        if t is not None:
            return _click("打开贤才商店", "棋盘：点校准按钮中心打开商店；首击若被吞下一帧会重试", SHOP_BUTTON[0], SHOP_BUTTON[1], wait=1.2, expect="shop")
        return _click("打开贤才商店", "棋盘（校准）", SHOP_BUTTON[0], SHOP_BUTTON[1], wait=1.2)
    if s == "shop":
        return decide_shop(snap, led, cfg, occ)
    if s == "unit_detail":
        # 普通模式下只由探测流程打开；误入时点空白关闭。
        return _click("关闭单位详情", "单位详情：只读查看后返回棋盘", 1000, 300, wait=1.0)
    if s == "defeat":
        # 真机 v0.8 用户录像/截图：道中「战斗失败」先显示一张只有标题与
        # 理智扣分的短动画（没有按钮）；等约一秒后才进入带「继续探索」的
        # 失败结算页。那种过场不是真正终局，绝不能立刻终止进程。
        t = _find(snap.tokens, "继续探索")
        if t is not None:
            return _click_token(
                "战败继续", "战斗失败但本局仍可继续：点继续探索并保留失败结算证据",
                t, (635, 657), wait=1.8, expect="board/event",
            )
        # 无按钮的短暂失败动画：等待自然过渡。
        # 不点击、不退出，让游戏自然过渡到带继续入口的结算页。
        if "理智" in snap.text or "战斗失败" in snap.text or "行动失败" in snap.text:
            return _wait("等待战败结算", 1.0, "道中战败过场：等待游戏进入结算页；仍可继续探索，不终止流程")
        return _wait("等待战败结算", 1.0, "失败画面：等待后续结算/继续入口，不立即终止整局")
    if s == "unknown":
        return Action("wait", "等待画面稳定", "未知/转场：先短暂等待重截，连续多次未知再使用本地兜底", seconds=0.8, expect="stable")
    return Action("stop", f"本地策略未覆盖画面 {s}", "没有经过验证的安全动作；停止并保留现场，不随机点击", meta={"screen":s})

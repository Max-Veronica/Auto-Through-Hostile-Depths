"""开局预检：先从任意大厅画面回到尖兵陷阵主页，再读取调查等级。

这一步必须在任何“是否刷取调查等级”的提问之前执行。后台启动时常见的情况
是游戏停在主界面（``出发/任务/商城``），此时主页的账号等级/待扩充角标
根本不在截图里；如果直接探测就会得到“未知”，让满级账号仍被询问是否要刷。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Callable

from .perception import Snapshot, analyze_frame


@dataclass
class StartupProbe:
    """一次启动预检的结果。"""

    ok: bool
    state: dict[str, Any] | None
    screen: str
    trail: list[str] = field(default_factory=list)
    navigated: bool = False
    reason: str = ""


def _norm(text: Any) -> str:
    return "".join(str(text or "").split())


def _token(tokens: list[Any], label: str) -> Any | None:
    """优先精确匹配按钮字，再接受 OCR 带装饰符号的包含匹配。"""
    exact = [t for t in tokens if _norm(t.text) == label]
    if exact:
        return max(exact, key=lambda t: t.w * t.h)
    partial = [t for t in tokens if label in _norm(t.text) and len(_norm(t.text)) <= len(label) + 4]
    return max(partial, key=lambda t: t.w * t.h) if partial else None


def _click_token(driver: Any, token: Any | None, fallback: tuple[int, int]) -> tuple[int, int]:
    if token is None:
        x, y = fallback
    else:
        x, y = int(token.x + token.w // 2), int(token.y + token.h // 2)
    driver.click(x, y)
    return x, y


def home_investigation_state(snap: Snapshot) -> dict[str, Any] | None:
    """仅当画面是尖兵陷阵主页且读到等级/满级徽记时返回状态。"""
    if snap.screen != "home":
        return None
    if snap.investigation_level is None and not snap.investigation_expandable:
        return None
    return {
        "level": snap.investigation_level,
        "expandable": snap.investigation_expandable,
    }


def ensure_event_home(
    driver: Any,
    *,
    log: Callable[[str], None] = print,
    analyze: Callable[..., Snapshot] = analyze_frame,
    sleep: Callable[[float], Any] = time.sleep,
    max_actions: int = 8,
) -> StartupProbe:
    """从主界面/玩法菜单/图鉴/深度选择回到尖兵陷阵主页并读取调查等级。

    只点击已实机验证过的正规界面入口；未知画面绝不盲点。已经有主页读数时
    零操作立即返回。导航成功后 ``state`` 即为首页探测值，可直接交给问答和
    批量计划。
    """
    trail: list[str] = []
    clicked = False
    for turn in range(max_actions + 1):
        try:
            frame = driver.screenshot()
            if frame is None:
                return StartupProbe(False, None, "unknown", trail, clicked, "后台截图为空")
            snap = analyze(frame, label=f"startup-{turn}", deep_ocr=True)
        except Exception as exc:  # 启动预检不能因一帧暂时失败误点别的界面
            return StartupProbe(False, None, "unknown", trail, clicked, f"读取/OCR失败：{type(exc).__name__}: {exc}")
        state = home_investigation_state(snap)
        if state is not None:
            state_txt = "调查等级已满级" if state.get("expandable") is True else "调查等级尚未满级"
            level_txt = f"Lv.{state['level']}" if state.get("level") is not None else "等级未读清"
            if trail:
                log(f"[开局检查] 自动导航完成：已在尖兵陷阵主页，{level_txt}，{state_txt}。")
            else:
                log(f"[开局检查] 当前已在尖兵陷阵主页：{level_txt}，{state_txt}。")
            return StartupProbe(True, state, snap.screen, trail, clicked)

        tokens = list(snap.tokens)
        texts = [_norm(t.text) for t in tokens]
        joined = " ".join(texts)
        is_event_home = snap.screen == "home" or any(
            k in texts for k in ("调查等级", "调查开始", "继续调查")
        ) or "调查等级" in joined
        if is_event_home:
            # 已在正确页面但 OCR 偶尔漏读数/角标：只等待重拍，绝不误点出发。
            trail.append("尖兵陷阵主页读数未完整，等待重读")
            sleep(0.6)
            continue

        # 不把识别绑定到玩家昵称或某一张看板娘立绘。新账号/换看板娘后，
        # 右下角艺术字「出发」可能整词 OCR 不到；顶部两排固定功能入口仍在。
        left_entries = [k for k in ("活动", "商城", "基金", "待办") if any(k in s for s in texts)]
        right_entries = [k for k in ("任务", "心链", "采购", "委托") if any(k in s for s in texts)]
        lobby_by_layout = len(left_entries) >= 2 and len(right_entries) >= 2
        in_main_lobby = (
            snap.screen == "main_lobby"
            or (any("出发" in s for s in texts) and (any(k in texts for k in ("任务", "商城", "魔王之塔", "旅")) or lobby_by_layout))
            or lobby_by_layout
        )
        sortie_modes = ("星塔探索", "悬赏试炼", "心危擂台", "真格挑战", "灾变防线", "联合讨伐", "猎影合围")
        mode_hits = [k for k in sortie_modes if any(k in s for s in texts)]
        gap_token = _token(tokens, "尖兵陷阵")
        in_sortie_menu = snap.screen == "sortie_menu" or (gap_token is not None and bool(mode_hits)) or len(mode_hits) >= 3
        in_depth = "深度选择" in texts or ("开始行动" in texts and any("深度" in s for s in texts))
        in_codex = "图鉴" in joined and any(k in texts for k in ("结局", "成员", "羁绊", "祝福", "装备", "魔王权能"))
        if in_main_lobby:
            x, y = _click_token(driver, _token(tokens, "出发"), (1154, 674))
            why = f"主界面→点击「出发」@({x},{y})"
            trail.append(why)
            log(f"[开局检查] 当前不在尖兵陷阵主页，自动导航：{why}")
            clicked = True
            sleep(1.4)
            continue
        if in_sortie_menu:
            x, y = _click_token(driver, gap_token, (966, 518))
            why = f"玩法选择→点击「尖兵陷阵」@({x},{y})"
            trail.append(why)
            log(f"[开局检查] 自动导航：{why}")
            clicked = True
            sleep(1.8)
            continue
        if in_depth:
            driver.click(48, 42)
            why = "深度选择→点击左上返回"
            trail.append(why)
            log(f"[开局检查] 自动导航：{why}")
            clicked = True
            sleep(1.2)
            continue
        if in_codex:
            driver.click(52, 45)
            why = "图鉴→点击左上返回"
            trail.append(why)
            log(f"[开局检查] 自动导航：{why}")
            clicked = True
            sleep(1.1)
            continue
        if clicked and sum("等待重读" in x for x in trail) < 3:
            # 转场/淡入时的一两张中间帧可能既不是大厅也不是目标页。
            # 已经点过正规入口时只重拍，不再盲点；连续几帧都未知才失败。
            trail.append("导航后画面未稳定，等待重读")
            sleep(0.5)
            continue
        return StartupProbe(
            False, None, snap.screen, trail, clicked,
            "当前画面未识别为可自动返回的主界面/玩法菜单/图鉴/深度选择；为免误点已停止导航",
        )
    return StartupProbe(False, None, "unknown", trail, clicked, f"自动导航在{max_actions}步内未回到尖兵陷阵主页")

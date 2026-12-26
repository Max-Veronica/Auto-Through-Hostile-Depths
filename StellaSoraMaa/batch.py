"""连续探索的交互问答与批量调度。

批处理只负责“一局接一局”的编排；每一局仍由独立的
``AutomationAgent`` 完成并写自己的 run 目录。这样上一局的
``report_seen`` 状态不会污染下一局，同时 LearningStore 可以跨局复用。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any, Callable

from .perception import analyze_frame


MAX_BATCH_RUNS = 200


@dataclass
class BatchPlan:
    mode: str  # "farm"（刷到调查等级满级）或 "count"（固定次数）
    # None=自动以主页“待扩充”角标判断当前开放上限，不写死80。
    target_level: int | None = None
    runs: int | None = None


@dataclass
class BatchOutcome:
    ok: bool
    code: str
    reason: str
    mode: str
    completed_runs: int
    target_level: int | None
    final_level: int | None
    runs: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_yes_no(raw: Any) -> bool | None:
    """Parse common Chinese/English answers. None means ask again."""
    text = str(raw).strip().lower()
    if text in {"y", "yes", "是", "是的", "好", "好的", "嗯", "要", "刷", "刷取", "1"}:
        return True
    if text in {"n", "no", "否", "不是", "不", "不要", "不用", "不刷", "0"}:
        return False
    return None


def parse_run_count(raw: Any) -> int | None:
    m = re.fullmatch(r"\s*(\d+)\s*次?\s*", str(raw))
    if not m:
        return None
    n = int(m.group(1))
    return n if n > 0 else None


def ask_batch_plan(
    target_level: int | None = None,
    *,
    current_level: int | None = None,
    current_expandable: bool | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> BatchPlan:
    """交互问答。EOF 向外抛，由 CLI 决定非交互环境的默认行为。

    若启动前读到的主页调查等级已经达到当前满级，不再问“是否刷到满级”
    （答案显然是 0 局），直接询问要执行几次探索。定位仍以 ``farm`` 模式
    的数值理解为准：账号已满级时刷取没有额外收益，但用户仍可能手动跑几局。
    """
    auto_cap = target_level is None
    already_capped = bool(current_expandable is True) or (
        target_level is not None and current_level is not None and int(current_level) >= int(target_level)
    )
    if already_capped:
        if current_expandable is True:
            output_fn(
                f"检测到调查等级 Lv.{current_level}，调查等级已满级，"
                "跳过是否刷取的问题，直接询问探索次数。"
            )
        else:
            output_fn(
                f"检测到调查等级 Lv.{int(current_level)} 已达手动设定的上限 Lv.{int(target_level)}，"
                "跳过是否刷取的问题，直接询问探索次数。"
            )
    else:
        while True:
            goal = "直到游戏主页显示调查等级为满级" if auto_cap else f"直到达到 Lv.{target_level}"
            raw = input_fn(f"是否刷取调查等级，{goal}？[y/n] ")
            yes = parse_yes_no(raw)
            if yes is True:
                return BatchPlan(mode="farm", target_level=target_level)
            if yes is False:
                break
            output_fn("请输入 y/yes/是，或 n/no/否。")
    while True:
        raw = input_fn("要执行几次探索？请输入正整数（次）：")
        n = parse_run_count(raw)
        if n is not None:
            return BatchPlan(mode="count", target_level=target_level, runs=n)
        output_fn("请输入大于 0 的整数，例如：1、3、10。")


def probe_investigation_level(driver: Any) -> int | None:
    """截当前后台帧并读取主页左下角的调查等级；不在主页/识别失败返回 None。"""
    state = probe_investigation_state(driver)
    return state.get("level") if state else None


def probe_investigation_state(driver: Any) -> dict[str, Any] | None:
    """读取主页调查等级及动态上限证据（“待扩充”角标）。

    返回 ``{"level": int|None, "expandable": bool|None}``；不在主页/失败返回 None。
    """
    try:
        frame = driver.screenshot()
        if frame is None or getattr(frame, "ndim", 0) != 3:
            return None
        snap = analyze_frame(frame, label="batch-probe", deep_ocr=True)
        if snap.screen != "home":
            return None
        if snap.investigation_level is None and not snap.investigation_expandable:
            return None
        return {
            "level": snap.investigation_level,
            "expandable": snap.investigation_expandable,
        }
    except Exception:
        return None


def _investigation_state(value: Any) -> tuple[int | None, bool | None]:
    """兼容旧 int 返回、新 dict 返回以及 AgentResult 账本里的两个字段。"""
    if isinstance(value, dict):
        # probe_investigation_state() 返回短键 {level, expandable}；而
        # AgentResult.ledger 是 RunLedger.to_dict()，使用 investigation_*。
        # 两种形状都要能读，否则真机每局结束后都会被误判为 level_unknown。
        lv = value.get("level", value.get("investigation_level"))
        exp = value.get("expandable", value.get("investigation_expandable"))
        return (int(lv) if lv is not None else None), exp
    return (int(value) if value is not None else None), None


def run_batch(
    plan: BatchPlan,
    *,
    initial_level: int | None,
    run_once: Callable[[int], Any],
    get_level: Callable[[], int | None] | None = None,
    log: Callable[[str], None] = print,
    safety_max_runs: int = MAX_BATCH_RUNS,
) -> BatchOutcome:
    """执行批量计划。

    ``run_once(index)`` 返回带 ok/code/reason/ledger/final_metrics 的
    AgentResult。任何一局没有走到“终盘战报→主页”都会立刻停止，不
    尝试在未知/中途状态重开。只有完整结束且主页读数仍低于上限才续局。
    """
    target = int(plan.target_level) if plan.target_level is not None else None
    level, expandable = _investigation_state(initial_level)
    records: list[dict[str, Any]] = []
    if plan.mode == "farm":
        if level is None:
            log("[batch] 暂未读到主页调查等级（可能在局内或转场）；先完成下一局，再以主页读数为准；不写死满级数值。")
        else:
            if expandable is True:
                log(f"[batch] 当前调查等级 Lv.{level}，调查等级已满级。")
            elif target is not None:
                log(f"[batch] 当前调查等级 Lv.{level}，目标 Lv.{target}。")
            else:
                log(f"[batch] 当前调查等级 Lv.{level}，调查等级尚未满级；将连续探索，直到游戏主页显示调查等级为满级。")
        capped_now = expandable is True or (target is not None and level is not None and level >= target)
        if capped_now:
            log(f"[batch] 调查等级 Lv.{level} 已满级，无需继续探索。")
            return BatchOutcome(True, "already_at_cap", "当前调查等级已达上限", "farm", 0, target or level, level, [])
    elif plan.mode == "count":
        if plan.runs is None or int(plan.runs) <= 0:
            return BatchOutcome(False, "bad_count", "探索次数必须是正整数", "count", 0, target, level, [])
        log(f"[batch] 计划执行 {int(plan.runs)} 次探索。")
    else:
        return BatchOutcome(False, "bad_plan", f"未知批处理模式：{plan.mode}", str(plan.mode), 0, target, level, [])

    limit = int(plan.runs) if plan.mode == "count" else int(safety_max_runs)
    for index in range(1, limit + 1):
        if plan.mode == "farm" and (expandable is True or (target is not None and level is not None and level >= target)):
            break
        log(f"[batch] ===== 第 {index} 次探索开始 =====")
        result = run_once(index)
        ok = bool(getattr(result, "ok", False))
        code = str(getattr(result, "code", ""))
        ledger = dict(getattr(result, "ledger", {}) or {})
        metrics = dict(getattr(result, "final_metrics", {}) or {})
        new_level, new_expandable = _investigation_state(ledger)
        if new_expandable is None:
            new_expandable = ledger.get("investigation_expandable")
        if new_level is None:
            new_level = metrics.get("investigation_level")
        if new_expandable is None and isinstance(metrics.get("investigation_expandable"), bool):
            new_expandable = metrics.get("investigation_expandable")
        if (new_level is None or new_expandable is None) and get_level is not None:
            try:
                probed = get_level()
                gl, ge = _investigation_state(probed)
                if new_level is None and gl is not None:
                    new_level = gl
                if new_expandable is None and ge is not None:
                    new_expandable = ge
            except Exception:
                pass
        if new_level is not None:
            new_level = int(new_level)
        if new_expandable is not None:
            expandable = bool(new_expandable)
        record = {
            "index": index,
            "ok": ok,
            "code": code,
            "reason": str(getattr(result, "reason", "")),
            "steps": int(getattr(result, "steps", 0) or 0),
            "run_dir": str(getattr(result, "run_dir", "")),
            "metrics": metrics,
            "timing": dict(getattr(result, "timing", {}) or {}),
            "investigation_level_before": level,
            "investigation_level_after": new_level,
            "investigation_expandable_after": expandable,
        }
        records.append(record)
        if ok and code == "complete":
            if new_level is not None:
                log(f"[batch] 第 {index} 次探索完成：调查等级 Lv.{level} → Lv.{new_level}，得分 {metrics.get('score')}，结局 {metrics.get('ending')}。")
                level = new_level
            else:
                log(f"[batch] 第 {index} 次探索完成，但未能读取新的调查等级。")
        else:
            log(f"[batch] 第 {index} 次探索未完整结束：code={code} reason={getattr(result, 'reason', '')}")
            return BatchOutcome(False, "run_failed", f"第 {index} 次探索未完整结束：{code}", plan.mode, len(records) - 1, (target or level) if plan.mode == 'farm' else None, level, records)

        if plan.mode == "farm":
            if new_level is None or level is None:
                return BatchOutcome(False, "level_unknown", "探索结束后仍无法读取调查等级，停止以免重复刷取", "farm", len(records), target, None, records)
            reached_fixed = target is not None and level >= target
            reached_dynamic = target is None and expandable is True
            if reached_fixed or reached_dynamic:
                if reached_dynamic:
                    log(f"[batch] 已到达满级 Lv.{level}，停止。")
                else:
                    log(f"[batch] 已到达调查等级上限 Lv.{level}（目标 Lv.{target}），停止。")
                return BatchOutcome(True, "target_reached", f"调查等级达到 Lv.{level}", "farm", len(records), target or level, level, records)
        elif len(records) >= int(plan.runs):
            log(f"[batch] 已完成计划的 {len(records)} 次探索。")
            return BatchOutcome(True, "runs_completed", f"完成 {len(records)} 次探索", "count", len(records), None, level, records)

    if plan.mode == "farm":
        return BatchOutcome(False, "max_runs", f"达到安全上限 {safety_max_runs} 次，调查等级仍为 Lv.{level}，停止", "farm", len(records), target or level, level, records)
    return BatchOutcome(False, "max_runs", "批量循环异常结束", plan.mode, len(records), None, level, records)

"""StellaSoraMaa 主循环：截图→OCR→账本→本地策略→原子动作→复检→经验沉淀。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .config import ROOT, RunConfig, RunPaths
from .driver import MaaBackgroundDriver, ReplayDriver, sleep_seconds
from .learning import LearningStore, scene_signature
from .ledger import RunLedger
from .narrative import RunNarrator
from .perception import Snapshot, analyze_frame, describe, occupancy
from .policy import Action, decide, guard_event_action


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _frame_to_png(frame: Any, path: Path) -> None:
    try:
        from PIL import Image

        rgb = np.asarray(frame)[:, :, ::-1]
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb).save(path)
    except Exception:
        pass


_UID_RE = re.compile(r"UID\s*[:：]?\s*\d+", re.IGNORECASE)


def meaningful_unknown_text(snap: Snapshot) -> str:
    """取未知画面的有效文字，剔除水印与纯符号/数字，避免把过场白屏误当新场景。"""
    text = _UID_RE.sub("", snap.text or "")
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", text, flags=re.UNICODE)


@dataclass
class AgentResult:
    ok: bool
    reason: str
    code: str
    steps: int
    run_dir: str
    ledger: dict[str, Any]
    final_metrics: dict[str, Any]
    timing: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AutomationAgent:
    def __init__(
        self,
        driver: Any,
        cfg: RunConfig,
        paths: RunPaths,
        *,
        log: Callable[[str], None] | None = None,
        learning: LearningStore | None = None,
    ):
        self.driver = driver
        self.cfg = cfg
        self.paths = paths
        self.log = log or (lambda s: print(s, flush=True))
        self.ledger = RunLedger()
        self.learning = learning or LearningStore()
        # 配置是总开关：即使注入了已启用 Store，--no-self-evolve 也整局不读不写经验。
        self.learning.enabled = bool(self.cfg.self_evolve) and bool(self.learning.enabled)
        self._run_recorded = False
        self.events_path = paths.events
        self.events_path.parent.mkdir(parents=True, exist_ok=True)
        # 每个 run 记录哪些屏幕已留图，避免每一帧都写一秒磁盘。
        self._saved_screens: set[str] = set()
        self._saved_unknown = 0
        self._saved_fallback = 0
        self._timings: list[dict[str, float]] = []
        # v1.1：命令行只显示玩家懂的节点行为，详细轮询仍完整写 events.jsonl。
        self.narrator = RunNarrator()

    def _event(self, step: int, screen: str, event: str, **kw: Any) -> None:
        rec = {"at": _now(), "step": step, "screen": screen, "event": event, **kw}
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

    def _say(self, s: str) -> None:
        self.log(s)

    def _maybe_evidence(self, frame: Any, snap: Snapshot, step: int, *, force: bool = False) -> str | None:
        important = False
        tag = snap.screen
        if snap.screen not in self._saved_screens and snap.screen not in {"unknown", "battle", "overlimit_battle"}:
            important = True
            self._saved_screens.add(snap.screen)
        if snap.screen == "unknown" and self._saved_unknown < 8:
            important = True
            self._saved_unknown += 1
        if self.cfg.screenshot_every_action:
            important = True
        if force:
            important = True
        if not important:
            return None
        # 证据关键帧复制到 data/evidence/<run>/，其余都在 run/screens。
        name = f"{step:04d}_{tag.replace('/', '_')}.png"
        p = self.paths.evidence / name
        _frame_to_png(frame, p)
        return str(p)

    def _apply_offline_fallback(self, snap: Snapshot, action: Action, frame: Any, step: int) -> Action:
        """只查本地经验或基于当前截图的安全兜底；整个流程不联网。"""
        # 学习规则只适用于明确识别为事件选项的画面。未知画面可能只是
        # 战斗开场漫画或结算动画，不能按相似文字/布局去点历史坐标。
        learned = self.learning.suggest(snap) if snap.screen not in {"unknown", "battle", "victory"} else None
        if learned is not None:
            self._event(step, snap.screen, "learned_rule_used", action=learned.to_dict())
            return learned
        fb = action.meta.get("fallback") if isinstance(action.meta, dict) else None
        if fb:
            f = Action.from_dict(fb, source="offline-fallback")
            self._event(step, snap.screen, "offline_fallback", action=f.to_dict())
            return f
        why = action.reason or action.label or "本地规则没有安全兜底"
        self._event(step, snap.screen, "offline_stop", detail=why)
        return Action("stop", "本地规则未覆盖且无安全兜底", why, source="guard")

    def run(self) -> AgentResult:
        cfg = self.cfg
        led = self.ledger
        started = time.monotonic()
        step = 0
        unknown_streak = 0
        transition_streak = 0
        last_screen = None
        depth_label = cfg.target_depth if cfg.target_depth is not None else "当前已解锁最高"
        self._say(f"[start] window={cfg.window_title} depth={depth_label} risk={cfg.risk} dry_run={cfg.dry_run} self_evolve={'on' if self.learning.enabled else 'off'} mode=offline dir={self.paths.run_dir}")
        self._say(f"[pace] auto_equip={'on' if getattr(cfg,'auto_equip',True) else 'off'} fast={'on' if getattr(cfg,'fast',True) else 'off'} settle_cap={getattr(cfg,'fast_settle',0.65)}s wait_cap={getattr(cfg,'fast_wait',2.2)}s")
        while cfg.max_steps is None or step < cfg.max_steps:
            cycle_started = time.monotonic()
            capture_ms = ocr_ms = policy_ms = 0.0
            # 默认不按实际耗时终止单局；仅当调用方显式设置正数分钟数时作为
            # 调试/测试预算。正常结束由真实结算/报告驱动，不靠墙钟截断。
            if cfg.max_minutes is not None and cfg.max_minutes > 0 and time.monotonic() - started > cfg.max_minutes * 60:
                return self._finish(False, "超过 max_minutes", "timeout")
            try:
                frame = self.driver.screenshot()
            except Exception as e:
                self._event(step, "capture", "screenshot_error", error=f"{type(e).__name__}: {e}")
                return self._finish(False, f"后台截图失败：{type(e).__name__}: {e}", "capture_error")
            if frame is None or getattr(frame, "ndim", 0) != 3:
                return self._finish(False, "截图返回空或维度异常", "capture_error")
            capture_ms = (time.monotonic() - cycle_started) * 1000.0
            label = f"live-{step:04d}"
            try:
                ocr_started = time.monotonic()
                snap = analyze_frame(frame, label=label, deep_ocr=bool(cfg.dry_run or cfg.max_steps is None or step < cfg.max_steps))
            except Exception as e:
                self._event(step, "ocr", "ocr_error", error=f"{type(e).__name__}: {e}")
                return self._finish(False, f"OCR失败：{type(e).__name__}: {e}", "ocr_error")
            ocr_ms = (time.monotonic() - ocr_started) * 1000.0
            prev_node = led.node
            led.observe(snap)
            for line in self.narrator.observe(snap, led, prev_node=prev_node):
                self._say(line)
            # 战报结构化读数（只从OCR确认）。
            if snap.screen == "report":
                try:
                    import jbxz_vision as bv
                    led.final_metrics.update(bv.parse_report(snap.tokens))
                except Exception:
                    pass
                if snap.node and not led.report_node:
                    led.report_node = snap.node
            confirmed = self.learning.confirm_if_passed(led)
            if confirmed:
                for p in confirmed:
                    self._event(step, snap.screen, "learned_confirmed", signature=p.get("signature"), node=p.get("node"), via_node=led.node)
                self._say(f"[learn] 节点 {confirmed[0].get('node')}→{led.node}，已把 {len(confirmed)} 条候选动作升为已确认经验并立即用于后续决策")
            # 完成判定：必须亲历终盘战报，并确认回到主页（不能提前把回主页当结束）。
            if led.report_seen and snap.screen == "home":
                led.home_after_report = True
                if led.investigation_level is not None:
                    led.final_metrics["investigation_level"] = led.investigation_level
                if led.investigation_expandable is not None:
                    led.final_metrics["investigation_expandable"] = led.investigation_expandable
                self._maybe_evidence(frame, snap, step, force=True)
                self._event(step, snap.screen, "run_complete", ledger=led.to_dict(), final_metrics=led.final_metrics)
                self._say(f"[done] 终盘战报确认并已回到主页；分数={led.final_metrics.get('score')} 结局={led.final_metrics.get('ending')} 节点={led.node}")
                return self._finish(True, "终盘胜利→战报→主页，已确认", "complete")
            if cfg.stop_at_screen and snap.screen == cfg.stop_at_screen:
                self._maybe_evidence(frame, snap, step, force=True)
                return self._finish(True, f"按配置 stop_at_screen={cfg.stop_at_screen} 停下", "stop_screen")
            if cfg.stop_after_victories is not None and len(led.victory_nodes) >= cfg.stop_after_victories:
                self._maybe_evidence(frame, snap, step, force=True)
                return self._finish(True, f"按配置 stop_after_victories={cfg.stop_after_victories} 停下", "stop_victories")
            occ = occupancy(frame) if snap.screen in {"shop", "board"} else None
            # v0.7.1：结算上一次上阵拖拽。真机同名拒绝的 toast 会被拖拽高亮
            # 挡到 OCR 读不清，但下一帧已识别棋盘的人口不会增加；按事实封存
            # 源槽并换下一张，不能只等不可靠的提示文字。
            if occ is not None:
                led.observe_occupancy(occ)
            try:
                policy_started = time.monotonic()
                action = decide(snap, led, cfg, occ=occ)
            except Exception as e:
                self._event(step, snap.screen, "policy_error", error=f"{type(e).__name__}: {e}", text=snap.text[:400])
                return self._finish(False, f"本地决策异常：{type(e).__name__}: {e}", "policy_error")
            policy_ms = (time.monotonic() - policy_started) * 1000.0
            # 未知画面连续出现：短暂等待以吸收转场、胜利动画或战斗开场漫画。
            # v1.11.7 的教训：旧本地规则曾把持续几秒的“水温测试”漫画按
            # unknown 签名误当成事件，点击历史坐标后触发 guard_stop。未知
            # 画面绝不复用点击经验；耐心等待游戏自身进入可识别画面。
            if snap.screen == "unknown":
                visible_text = meaningful_unknown_text(snap)
                # 白屏/淡入淡出常只剩水印；这是过场，不是新场景。
                if len(visible_text) >= 4:
                    unknown_streak += 1
                    transition_streak = 0
                else:
                    transition_streak += 1
                    unknown_streak = 0
                if transition_streak >= 45:
                    return self._finish(False, "连续45帧白屏/转场（无有效文字），停止保留截图", "transition_timeout")
                elif unknown_streak >= 40:
                    return self._finish(False, "连续40帧 unknown（未识别画面/转场），停止保留截图", "unknown_stuck")
            else:
                unknown_streak = 0
                transition_streak = 0
            # 离线学习规则/安全兜底解析。
            if action.kind == "fallback":
                # 本地已沉淀规则优先，其次执行当前界面事实允许的安全兜底。
                learned = self.learning.suggest(snap) if snap.screen == "event_options" else None
                if learned is not None:
                    action = learned
                    self._event(step, snap.screen, "learned_rule_used", action=action.to_dict())
                else:
                    action = self._apply_offline_fallback(snap, action, frame, step)
            # 所有事件点击都要过同一道事件守卫：灰锁、连续无效点击或
            # 保守小收益在真实像素/账本允许时由本地规则改选幸运/检定项。
            if snap.screen == "event_options":
                action = guard_event_action(snap, led, action)
            # 保存关键帧证据。
            shot = self._maybe_evidence(frame, snap, step, force=(action.source == "offline-fallback" or action.kind in {"stop", "fallback"}))
            if action.kind == "stop":
                self._event(step, snap.screen, "guard_stop", action=action.to_dict(), ledger=led.to_dict())
                return self._finish(False, action.reason or action.label, "guard_stop")
            # 每次输入前把决定写盘，崩了也能复盘。
            rec = {"at": _now(), "step": step, "screen": snap.screen, "summary": describe(snap), "node": led.node,
                   "gold": led.gold, "level": led.level, "xp": led.xp, "xp_max": led.xp_max,
                   "action": action.to_dict(), "tokens": [t.text for t in snap.tokens], "offers": snap.offers,
                   "occupancy": occ, "shot": shot}
            self._event(step, snap.screen, "decision", **{k: rec[k] for k in ("summary","node","gold","level","xp","xp_max","action","offers","occupancy","shot")})
            # v1.1：不把逐帧轮询/等待刷到 cmd。只有关键选择（难度/权能）
            # 即时显示；成功的节点动作在执行后由 narrator 打印人话日志。
            if action.kind != "wait" and snap.screen == "depth_select":
                self._say(f"[难度] {action.label}：{action.reason}")
            elif action.kind != "wait" and snap.screen in {"authority_select", "authority_confirm"}:
                self._say(f"[开局] {action.label}")
            elif action.kind != "wait" and snap.screen == "dice_result":
                self._say(f"[骰子] {action.label}")
            if cfg.dry_run:
                self._say(json.dumps({"screen":snap.screen,"action":action.to_dict(),"offers":snap.offers,"occupancy":occ}, ensure_ascii=False))
                self._event(step, snap.screen, "dry_run_stop", action=action.to_dict())
                led.save(self.paths.state)
                return self._finish(True, "dry-run：只观察并给出下一步，不发送输入", "dry_run")
            # 执行原子动作。
            if action.kind == "wait":
                pass
            elif action.kind == "click":
                if action.x is None or action.y is None:
                    return self._finish(False, f"动作缺坐标：{action.label}", "bad_action")
                try:
                    ok = self.driver.click(int(action.x), int(action.y))
                except Exception as e:
                    self._event(step, snap.screen, "input_error", error=f"{type(e).__name__}: {e}", action=action.to_dict())
                    return self._finish(False, f"后台点击异常：{type(e).__name__}: {e}", "input_error")
                if ok is False:
                    return self._finish(False, "MaaFramework 后台点击返回失败", "input_failed")
            elif action.kind == "drag":
                if None in (action.x, action.y, action.x2, action.y2):
                    return self._finish(False, f"拖拽缺坐标：{action.label}", "bad_action")
                try:
                    ok = self.driver.drag(int(action.x), int(action.y), int(action.x2), int(action.y2), int(action.duration_ms))
                except Exception as e:
                    self._event(step, snap.screen, "input_error", error=f"{type(e).__name__}: {e}", action=action.to_dict())
                    return self._finish(False, f"后台拖拽异常：{type(e).__name__}: {e}", "input_error")
                if ok is False:
                    return self._finish(False, "MaaFramework 后台拖拽返回失败", "input_failed")
            else:
                return self._finish(False, f"执行层拒绝未支持的动作：{action.kind}", "bad_action")
            led.apply_action(action, snap, occ=occ)
            for line in self.narrator.on_action(snap, action, led):
                self._say(line)
            if action.source in {"offline-fallback", "learned-rule"}:
                self.learning.remember_candidate(snap, action, led.node)
            led.save(self.paths.state)
            decision_step = step
            step += 1
            # v0.5 快速节奏：战斗等长等待由下一帧截图/OCR决定是否结束，固定
            # sleep 只保留极短稳定窗口。RunConfig.fast=False 可恢复原节奏。
            raw_wait = max(0.0, float(action.seconds))
            wait_s = raw_wait
            if getattr(cfg, "fast", True):
                if action.kind in {"click", "drag"}:
                    wait_s = min(wait_s, float(getattr(cfg, "fast_settle", 0.65)))
                elif action.kind == "wait":
                    wait_s = min(wait_s, float(getattr(cfg, "fast_wait", 2.2)))
            sleep_started = time.monotonic()
            sleep_seconds(wait_s)
            sleep_ms = (time.monotonic() - sleep_started) * 1000.0
            dispatch_ms = (sleep_started - cycle_started) * 1000.0 - capture_ms - ocr_ms - policy_ms
            cycle_ms = (time.monotonic() - cycle_started) * 1000.0
            timing = {
                "capture_ms": round(capture_ms, 1), "ocr_ms": round(ocr_ms, 1),
                "policy_ms": round(policy_ms, 1), "dispatch_ms": round(max(0.0, dispatch_ms), 1),
                "sleep_ms": round(sleep_ms, 1), "cycle_ms": round(cycle_ms, 1),
                "wait_s": round(wait_s, 3), "raw_wait_s": round(raw_wait, 3), "kind": action.kind,
            }
            self._timings.append({k: float(v) for k, v in timing.items() if isinstance(v, (int, float)) and k != "raw_wait_s"})
            self._event(decision_step, snap.screen, "step_timing", **timing)
            # 如果执行动作后同一屏/动作长循环，交给 max_steps/max_minutes 与 unknown 守卫兜底；日志可复盘。
            last_screen = snap.screen
        return self._finish(False, "达到 max_steps 仍未完成", "max_steps")

    def _timing_summary(self) -> dict[str, Any]:
        if not self._timings:
            return {}
        def stat(key: str) -> dict[str, float]:
            vals = sorted(float(t.get(key, 0.0)) for t in self._timings)
            if not vals:
                return {}
            n = len(vals)
            return {
                "mean_ms": round(sum(vals) / n, 1),
                "p95_ms": round(vals[min(n - 1, int(n * 0.95))], 1),
                "max_ms": round(vals[-1], 1),
            }
        return {"actions_timed": len(self._timings), **{k: stat(k) for k in ("cycle_ms", "capture_ms", "ocr_ms", "policy_ms", "dispatch_ms", "sleep_ms")}}

    def _finish(self, ok: bool, reason: str, code: str) -> AgentResult:
        recap = self.narrator.finish(self.ledger)
        if recap:
            self._say("\n【本局节点总结】")
            for line in recap:
                self._say(line)
        self.ledger.save(self.paths.state)
        res = AgentResult(ok, reason, code, self.ledger.actions_taken, str(self.paths.run_dir), self.ledger.to_dict(), self.ledger.final_metrics, self._timing_summary())
        (self.paths.run_dir / "result.json").write_text(json.dumps(res.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        self._event(self.ledger.actions_taken, "final", "finished", ok=ok, reason=reason, code=code)
        if not self._run_recorded and code not in {"dry_run", "stop_screen", "stop_victories"}:
            self._run_recorded = True
            try:
                self.learning.record_run(
                    ok=ok,
                    code=code,
                    steps=self.ledger.actions_taken,
                    node=self.ledger.node,
                    target_depth=self.cfg.target_depth,
                    reason=reason,
                    metrics=self.ledger.final_metrics,
                )
            except Exception as e:
                # 经验账本写失败不能让已经打完的一局失去结果文件。
                self._event(self.ledger.actions_taken, "learning", "record_run_error", error=f"{type(e).__name__}: {e}")
        return res


def replay_decisions(frames: list[str | Path], cfg: RunConfig | None = None) -> list[dict[str, Any]]:
    """离线对每张截图返回本地策略动作；不执行点击。"""
    cfg = cfg or RunConfig.from_env()
    led = RunLedger()
    out: list[dict[str, Any]] = []
    for f in frames:
        p = Path(f)
        if not p.is_absolute():
            p = ROOT / "data" / "debug" / p
            if p.suffix == "":
                p = p.with_suffix(".png")
        from PIL import Image
        arr = np.asarray(Image.open(p).convert("RGB"))[:, :, ::-1].copy()
        snap = analyze_frame(arr, label=p.name)
        led.observe(snap)
        occ = occupancy(arr) if snap.screen in {"shop", "board"} else None
        a = decide(snap, led, cfg, occ=occ)
        out.append({"file": str(p), "screen": snap.screen, "title": snap.title, "summary": describe(snap), "action": a.to_dict(), "offers": snap.offers, "occupancy": occ})
        if a.kind in {"click", "drag"}:
            led.apply_action(a, snap)
    return out

"""通过节点后的离线经验沉淀：只把实际执行并越过该节点的本地兜底升为规则。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any

from .config import LEARNED_FILE, LEARNED_MARKDOWN
from .ledger import RunLedger
from .perception import Snapshot
from .policy import Action


# 随包携带的旧版实战验证经验。它只包含游戏画面签名、点击位置和成功/失败次数；
# 不包含账号、UID、截图、机器路径或任何联网配置。首次运行后新确认的规则只写入
# 本机 data/learned_rules.json，不修改这份只读种子。
BUNDLED_EXPERIENCE = Path(__file__).with_name("learned_experience_seed.json")
# 只有文字明确可核对的契机选项才允许复用经验坐标。未知画面可能只是
# 胜利结算/加载漫画/转场，绝不能凭旧规则的模糊签名去点一个历史坐标。
LEARNABLE_SCREENS = frozenset({"event_options"})


def scene_signature(snap: Snapshot) -> str:
    """事件文本中的金币/数字常变化；用屏幕+标题+折叠数字后的文本做稳定键。"""
    option_text = "".join(t.text for t in snap.tokens if t.x > 700 and t.y > 250)
    raw = "|".join([snap.screen, snap.title or "", re.sub(r"\d+", "#", option_text) or re.sub(r"\d+", "#", snap.text)])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


class LearningStore:
    def __init__(self, path: Path | None = None, markdown_path: Path | None = None, *, enabled: bool = True):
        self.path = path or LEARNED_FILE
        self.markdown_path = markdown_path or LEARNED_MARKDOWN
        self.enabled = bool(enabled)
        self.data: dict[str, Any] = {"version": 2, "updated_at": None, "rules": [], "milestones": [], "runs": []}
        source = self.path if self.path.is_file() else BUNDLED_EXPERIENCE
        if self.enabled and source.is_file():
            try:
                loaded = json.loads(source.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and isinstance(loaded.get("rules"), list):
                    # 旧版运行库可能仍存有 screen=unknown 的历史坐标规则；
                    # 加载时直接剔除，下一次 save 会把清理后的表写回。
                    loaded["rules"] = [
                        r for r in loaded["rules"]
                        if isinstance(r, dict)
                        and r.get("screen") in LEARNABLE_SCREENS
                        and isinstance(r.get("action"), dict)
                        and r["action"].get("kind") in {"click", "drag"}
                    ]
                    self.data = loaded
                    self.data.setdefault("milestones", [])
                    self.data.setdefault("runs", [])
                    self.data["version"] = 2
            except Exception:
                pass
        self.pending: list[dict[str, Any]] = []

    def save(self) -> None:
        if not self.enabled:
            return
        self.data["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        self._write_markdown()

    def _find(self, sig: str) -> dict[str, Any] | None:
        for r in self.data.get("rules", []):
            if r.get("signature") == sig:
                return r
        return None

    def suggest(self, snap: Snapshot) -> Action | None:
        if not self.enabled:
            return None
        if snap.screen not in LEARNABLE_SCREENS:
            return None
        sig = scene_signature(snap)
        r = self._find(sig)
        if (not r or r.get("screen") != snap.screen
                or int(r.get("success_count", 0)) <= 0
                or int(r.get("fail_count", 0)) > int(r.get("success_count", 0))):
            return None
        try:
            a = Action.from_dict(r["action"], source="learned-rule")
            return a
        except Exception:
            return None

    def remember_candidate(self, snap: Snapshot, action: Action, node: str | None) -> None:
        """新经验候选已准备执行：先挂起，等看到节点真的越过才计入成功。"""
        if not self.enabled:
            return
        if action.kind not in {"click", "drag", "wait"}:
            return
        if action.kind == "wait" or snap.screen not in LEARNABLE_SCREENS:
            return
        sig = scene_signature(snap)
        self.pending.append({
            "signature": sig,
            "screen": snap.screen,
            "title": snap.title,
            "node": node,
            "learn_source": action.source,
            "action": {"kind": action.kind, "label": action.label, "reason": action.reason,
                       "x": action.x, "y": action.y, "x2": action.x2, "y2": action.y2,
                       "duration_ms": action.duration_ms, "seconds": action.seconds, "expect": action.expect},
            "at": time.time(),
        })

    def confirm_if_passed(self, led: RunLedger) -> list[dict[str, Any]]:
        """节点变化或胜利确认 → 之前本地兜底动作越过该节点，提升为已确认规则。"""
        confirmed: list[dict[str, Any]] = []
        keep: list[dict[str, Any]] = []
        for p in self.pending:
            passed = False
            if p.get("node") and led.node:
                passed = led.node != p["node"] or led.node in led.victory_nodes
            if passed:
                self._promote(p)
                confirmed.append(p)
            else:
                keep.append(p)
        self.pending = keep
        if confirmed:
            self.save()
        return confirmed

    def _promote(self, p: dict[str, Any]) -> None:
        r = self._find(p["signature"])
        source = p.get("learn_source") or "offline-fallback"
        if r is None:
            r = {
                "signature": p["signature"],
                "screen": p.get("screen"),
                "title": p.get("title"),
                "action": p["action"],
                "source": source,
                "success_count": 0,
                "fail_count": 0,
                "first_seen": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "nodes": [],
            }
            self.data["rules"].append(r)
        r["success_count"] = int(r.get("success_count", 0)) + 1
        r["last_success"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        if p.get("node") and p["node"] not in r.setdefault("nodes", []):
            r["nodes"].append(p["node"])
        self.data.setdefault("milestones", []).append({
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "node": p.get("node"), "passed_to": None,
            "screen": p.get("screen"), "source": source,
        })

    def mark_failure(self, signature: str) -> None:
        if not self.enabled:
            return
        r = self._find(signature)
        if r:
            r["fail_count"] = int(r.get("fail_count", 0)) + 1
            r["last_fail"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            self.save()

    def record_run(
        self,
        *,
        ok: bool,
        code: str,
        steps: int,
        node: str | None = None,
        target_depth: int | None = None,
        reason: str = "",
        metrics: dict[str, Any] | None = None,
    ) -> None:
        """追加一局的可审计运行摘要；不保存截图、凭据或临时状态。

        这是“运行中自我迭代”的账本：规则即时晋升负责改进决策，本摘要负责保留
        每局结果，便于下一轮比较策略是否真的有效。调试性停在 stop_at_screen/
        dry_run 等不会调用本方法。
        """
        if not self.enabled:
            return
        runs = self.data.setdefault("runs", [])
        runs.append({
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "ok": bool(ok),
            "code": code,
            "steps": int(steps),
            "node": node,
            "target_depth": target_depth,
            "reason": reason[:200],
            "metrics": metrics or {},
            "rules_total": len(self.data.get("rules", [])),
        })
        self.data["runs"] = runs[-200:]
        self.save()

    def _write_markdown(self) -> None:
        self.markdown_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# 11 · StellaSoraMaa 自动程序现场经验",
            "",
            "> 本文件由 `StellaSoraMaa.learning` 自动维护。程序自带旧版实战确认的离线经验种子；新场景先用本地保守兜底，执行后**实际越过该节点**才晋升为已确认规则并写盘。后续同签名优先复用，重复成功会累加成功次数。",
            "",
            f"- 更新时间：{self.data.get('updated_at')}",
            f"- 规则数：{len(self.data.get('rules', []))}",
            "",
            "## 自动收敛的规则",
            "",
            "| 屏幕/事件 | 动作 | 成功次数 | 失败次数 | 来源 | 节点 |",
            "|---|---|---:|---:|---|---|",
        ]
        for r in self.data.get("rules", []):
            if int(r.get("success_count", 0)) <= 0:
                continue
            a = r.get("action", {})
            action = f"{a.get('kind')} ({a.get('x')},{a.get('y')})" if a.get("x") is not None else str(a.get("kind"))
            title = str(r.get("title") or r.get("screen") or "").replace("|", "/")
            lines.append(f"| {title} | {action} — {a.get('label','')} | {r.get('success_count',0)} | {r.get('fail_count',0)} | {r.get('source','offline-fallback')} | {','.join(r.get('nodes') or [])} |")
        if not any(int(r.get("success_count", 0)) > 0 for r in self.data.get("rules", [])):
            lines.append("| （尚无实战确认规则） | — | 0 | 0 | — | — |")
        runs = self.data.get("runs", [])
        if runs:
            lines += [
                "",
                "## 自动程序运行轨迹",
                "",
                "| 时间 | 结果 | 步数 | 到达节点 | 目标深度 | 分数 | 理智 | 规则总数 |",
                "|---|---|---:|---|---:|---:|---:|---:|",
            ]
            for run in runs[-20:]:
                m = run.get("metrics") or {}
                lines.append(
                    f"| {run.get('at','')} | {run.get('code','')} | {run.get('steps',0)} | "
                    f"{run.get('node') or '—'} | {run.get('target_depth') or '—'} | "
                    f"{m.get('score','—')} | {m.get('sanity','—')} | {run.get('rules_total',0)} |"
                )
        lines += [
            "",
            "## 说明",
            "",
            "- 首次启动读取随包的旧版实战验证经验；之后这里追加程序新确认并经实际运行检验的规则。",
            "- 同一屏幕签名若之后失败次数超过成功次数，本地会撤回优先使用并回落到基础策略。",
            "- `--no-self-evolve` 或 `STELLASORAMAA_SELF_EVOLVE=0` 可整局关闭经验读取、晋升与轨迹记录。",
            "- 证据截图与结构化事件流分别在 `data/evidence/<run>` 与 `data/runs/<run>/events.jsonl`。",
            "",
        ]
        self.markdown_path.write_text("\n".join(lines), encoding="utf-8")

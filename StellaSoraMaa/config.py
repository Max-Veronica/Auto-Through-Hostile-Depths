"""运行配置、路径与本地环境。

本发布版只使用离线规则和本地 OCR，不读取任何网络服务或访问凭据。
配置优先级：内置默认 → ``stella_sora_options.toml`` → 本次命令行参数。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import time
from typing import Any

from .options import DEFAULT_OPTIONS_FILE, OptionsBundle, OptionsError, load_options_file
from .authorities import ASK_AUTHORITY, DEFAULT_AUTHORITY, resolve_authority

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
RUNS_DIR = DATA_DIR / "runs"
LEARNED_FILE = DATA_DIR / "learned_rules.json"
LEARNED_MARKDOWN = DATA_DIR / "自动程序现场经验.md"
EVIDENCE_DIR = DATA_DIR / "evidence"


@dataclass
class RunConfig:
    window_title: str = "xtlr"
    # None=启动时询问，直接回车使用当前已解锁最高难度；也可固定1–30。
    target_depth: int | None = None
    # 七种开局魔王权能；ask=启动时列出7项询问。
    authority: str = DEFAULT_AUTHORITY
    # 启动预检通过后，在开局前检查组队策略收藏并应用目标预设。
    team_preset_auto: bool = True
    team_preset_code: str = "oEvaR2Jj6r"
    team_preset_title: str = "3花令旅团3骑士精神"
    risk: str = "balanced"
    # 调试上限；None=不启用。正常对局由结算或明确错误收尾。
    max_steps: int | None = None
    max_minutes: float | None = None
    dry_run: bool = False
    screenshot_every_action: bool = False
    allow_paid_refresh: bool = True
    allow_sell_when_overcap: bool = True
    # 离线经验自学习：确认有效的本地动作会沉淀为规则，不需要联网。
    self_evolve: bool = True
    auto_equip: bool = True
    fast: bool = True
    fast_settle: float = 0.65
    fast_wait: float = 2.2
    driver_reconnect_every: int = 6
    # None=根据游戏主页「待扩充」动态判满级，不写死等级。
    investigation_cap: int | None = None
    stop_after_victories: int | None = None
    stop_at_screen: str | None = None
    batch_mode: str = "ask"   # ask / count / farm
    batch_runs: int = 1
    batch_max_runs: int = 200
    ocr_intra_threads: int = 4
    ocr_inter_threads: int = 1

    @classmethod
    def from_env(
        cls,
        *,
        options_path: str | os.PathLike[str] | None = None,
        **kwargs: Any,
    ) -> "RunConfig":
        """内置默认 → TOML 总控 → 显式参数（全部离线，不读取环境密钥）。"""
        bundle: OptionsBundle = load_options_file(options_path)
        c = cls()
        for k, v in {**bundle.run, **bundle.batch}.items():
            setattr(c, k, v)
        for k, v in kwargs.items():
            if v is not None:
                setattr(c, k, v)
        if str(c.authority).strip().lower() != ASK_AUTHORITY:
            a = resolve_authority(c.authority)
            if a is None:
                raise OptionsError(
                    f"未知的权能选项 {c.authority!r}；可选1–7或七种官方魔王名。"
                )
            c.authority = a.name
        else:
            c.authority = ASK_AUTHORITY
        c._options_path = str(bundle.path) if bundle.path is not None else None
        return c

    def public_dict(self) -> dict[str, Any]:
        """给 --show-options / doctor 的只读运行选项快照。"""
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def apply_runtime_environment(cfg: RunConfig) -> None:
    """把线程配置交给本地 RapidOCR 的既有环境入口。"""
    os.environ["STELLASORAMAA_OCR_INTRA_THREADS"] = str(cfg.ocr_intra_threads)
    os.environ["STELLASORAMAA_OCR_INTER_THREADS"] = str(cfg.ocr_inter_threads)


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def ensure_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class RunPaths:
    run_dir: Path
    events: Path
    screenshots: Path
    state: Path
    evidence: Path

    @classmethod
    def create(cls, root: Path | None = None, *, evidence: bool = True) -> "RunPaths":
        base = root or RUNS_DIR
        run_dir = base / stamp()
        shots = run_dir / "screens"
        shots.mkdir(parents=True, exist_ok=True)
        if evidence:
            ev = EVIDENCE_DIR / run_dir.name
            ensure_dir(EVIDENCE_DIR)
            try:
                ev.mkdir(parents=True, exist_ok=True)
            except OSError:
                ev = run_dir / "evidence"
                ev.mkdir(parents=True, exist_ok=True)
        else:
            # 离线试跑/单元测试可把证据留在同一个临时 run 目录，不污染项目 data。
            ev = run_dir / "evidence"
            ev.mkdir(parents=True, exist_ok=True)
        return cls(run_dir, run_dir / "events.jsonl", shots, run_dir / "state.json", ev)

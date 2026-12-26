"""唯一总控文件 ``stella_sora_options.toml`` 的读取、类型校验与默认位置。

读取优先级（低 → 高）：RunConfig 内置默认值 → TOML → 命令行。
TOML 用标准库 tomllib 解析；注释即配置说明。本发布版完全离线。
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tomllib
from typing import Any
from .authorities import ASK_AUTHORITY, AUTHORITIES, resolve_authority

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OPTIONS_FILE = ROOT / "stella_sora_options.toml"


class OptionsError(ValueError):
    """总控文件不可读、语法错误、未知键或值越界：发给人看的错误。"""


@dataclass(frozen=True)
class OptionsBundle:
    path: Path | None
    run: dict[str, Any]
    batch: dict[str, Any]


_RUN_BOOL = {
    "dry_run", "screenshot_every_action", "allow_paid_refresh",
    "allow_sell_when_overcap", "self_evolve", "auto_equip", "fast",
    "team_preset_auto",
}
_RUN_INT = {"driver_reconnect_every", "ocr_intra_threads", "ocr_inter_threads"}
_RUN_FLOAT = {"fast_settle", "fast_wait"}
_RUN_STR = {"window_title", "risk", "team_preset_code", "team_preset_title"}
_RUN_OPTIONAL_ZERO_INT = {"target_depth", "max_steps", "investigation_cap", "stop_after_victories"}
_RUN_OPTIONAL_ZERO_FLOAT = {"max_minutes"}
_RUN_OPTIONAL_ZERO_STR = {"stop_at_screen"}
_RUN_KEYS = (_RUN_BOOL | _RUN_INT | _RUN_FLOAT | _RUN_STR
             | _RUN_OPTIONAL_ZERO_INT | _RUN_OPTIONAL_ZERO_FLOAT | _RUN_OPTIONAL_ZERO_STR
             | {"authority"})
_BATCH_KEYS = {"mode", "runs", "max_runs"}


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _fail(path: Path, key: str, why: str) -> OptionsError:
    return OptionsError(f"{path.name} [{key}] {why}")


def _normalize_run(path: Path, section: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(section) - _RUN_KEYS)
    if unknown:
        raise _fail(path, "run", f"有未知选项：{', '.join(unknown)}；请对照根目录默认配置文件里的名字。")
    out: dict[str, Any] = {}
    for key, val in section.items():
        label = f"run.{key}"
        if key == "authority":
            # 支持 "ask"（启动时列七项询问）、1–7 或完整官方名/唯一简称。
            if isinstance(val, str) and val.strip().lower() == ASK_AUTHORITY:
                out[key] = ASK_AUTHORITY
                continue
            a = resolve_authority(val)
            if a is None:
                names = "、".join(f"{x.index}.{x.name}" for x in AUTHORITIES)
                raise _fail(path, label, f"只能是 \"ask\"、1–7 或以下官方名称之一：{names}。")
            out[key] = a.name
        elif key in _RUN_BOOL:
            if type(val) is not bool:
                raise _fail(path, label, f"必须是 true 或 false，实际是 {val!r}。")
            out[key] = val
        elif key in _RUN_STR:
            if not isinstance(val, str) or not val.strip():
                raise _fail(path, label, "必须是非空字符串。")
            val = val.strip()
            if key == "risk" and val not in {"safe", "balanced", "bold"}:
                raise _fail(path, label, "只能是 safe（稳妥）、balanced（平衡）或 bold（进取）。")
            if key == "team_preset_code" and not (val.isascii() and val.isalnum()):
                raise _fail(path, label, "必须是仅含英文字母和数字的策略码。")
            out[key] = val
        elif key in _RUN_INT:
            if not _is_int(val):
                raise _fail(path, label, f"必须是整数，实际是 {val!r}。")
            if key in {"driver_reconnect_every", "ocr_intra_threads", "ocr_inter_threads"} and val < 1:
                raise _fail(path, label, "必须是 ≥1 的整数。")
            if key.startswith("ocr_") and val > 256:
                raise _fail(path, label, "线程数不建议大于 256。")
            out[key] = val
        elif key in _RUN_FLOAT:
            if not _is_number(val):
                raise _fail(path, label, f"必须是数字，实际是 {val!r}。")
            val = float(val)
            if key in {"fast_settle", "fast_wait"} and not (0 <= val <= 60):
                raise _fail(path, label, "等待秒数需在 0–60 内。")
            out[key] = val
        elif key in _RUN_OPTIONAL_ZERO_INT:
            if not _is_int(val):
                raise _fail(path, label, f"必须是整数（0=自动/不启用），实际是 {val!r}。")
            if key == "target_depth":
                if val != 0 and not (1 <= val <= 30):
                    raise _fail(path, label, "只能是 0（启动时询问，回车使用当前已解锁最高）或 1–30。")
            elif val < 0:
                raise _fail(path, label, "不能小于 0；0 表示自动/不启用。")
            elif key == "investigation_cap" and val > 10000:
                raise _fail(path, label, "手动调查等级上限过大。")
            out[key] = val or None
        elif key in _RUN_OPTIONAL_ZERO_FLOAT:
            if not _is_number(val):
                raise _fail(path, label, f"必须是数字（0=不启用），实际是 {val!r}。")
            if val < 0:
                raise _fail(path, label, "不能小于 0；0 表示不限时。")
            out[key] = None if float(val) == 0 else float(val)
        elif key in _RUN_OPTIONAL_ZERO_STR:
            if not isinstance(val, str):
                raise _fail(path, label, "必须是字符串；留空表示不启用。")
            out[key] = val.strip() or None
    return out


def _normalize_batch(path: Path, section: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(section) - _BATCH_KEYS)
    if unknown:
        raise _fail(path, "batch", f"有未知选项：{', '.join(unknown)}；可用 mode、runs、max_runs。")
    out: dict[str, Any] = {}
    if "mode" in section:
        v = section["mode"]
        if not isinstance(v, str) or v.strip() not in {"ask", "count", "farm"}:
            raise _fail(path, "batch.mode", "只能是 ask（启动时询问）、count（按 runs 的固定局数）或 farm（刷到调查等级上限）。")
        out["batch_mode"] = v.strip()
    for key, dest, hi in (("runs", "batch_runs", 200), ("max_runs", "batch_max_runs", 1000)):
        if key in section:
            v = section[key]
            if not _is_int(v) or not (1 <= v <= hi):
                raise _fail(path, f"batch.{key}", f"必须是 1–{hi} 的整数。")
            out[dest] = v
    return out


def load_options_file(path: str | os.PathLike[str] | None = None) -> OptionsBundle:
    """读取 TOML 并校验。没有显式指定且默认文件不存在时返回空包（用内置默认）。"""
    explicit_path = os.getenv("STELLASORAMAA_OPTIONS", "").strip()
    explicit = path is not None or bool(explicit_path)
    chosen = Path(path or explicit_path or DEFAULT_OPTIONS_FILE).expanduser()
    if not chosen.is_file():
        if explicit:
            raise OptionsError(f"总控配置文件不存在：{chosen}")
        return OptionsBundle(None, {}, {})
    try:
        raw = tomllib.loads(chosen.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError) as exc:
        raise OptionsError(f"无法读取总控配置 {chosen}：{type(exc).__name__}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise OptionsError(f"总控配置 {chosen.name} 的 TOML 语法错误：{exc}") from exc
    allowed_top = {"config_version", "run", "batch"}
    unknown_top = sorted(set(raw) - allowed_top)
    if unknown_top:
        raise OptionsError(f"{chosen.name} 顶层有未知项：{', '.join(unknown_top)}；只接受 config_version、[run]、[batch]。")
    if raw.get("config_version", 1) != 1:
        raise OptionsError(f"{chosen.name} 的 config_version 只支持 1。")
    run_raw = raw.get("run", {})
    batch_raw = raw.get("batch", {})
    if not isinstance(run_raw, dict) or not isinstance(batch_raw, dict):
        raise OptionsError(f"{chosen.name} 的 [run] 和 [batch] 必须是 TOML 表。")
    return OptionsBundle(chosen.resolve(), _normalize_run(chosen, run_raw), _normalize_batch(chosen, batch_raw))

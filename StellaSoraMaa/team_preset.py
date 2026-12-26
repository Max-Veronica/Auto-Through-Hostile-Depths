"""开局前检查并应用用户收藏的组队策略预设。

实机 UI（1280×720）：
* 尖兵陷阵主页 → 左下「组队策略」；
* 策略页左栏「收藏」，右上「导入策略」；
* 收藏页自己当前「应用中」时右侧有“取消应用”，目标行标题是
  “3花令旅团 3骑士精神”；底部显示“已收藏 1/10”；
* 导入弹窗有“输入策略分享码”、输入框、青色「确认」。重复收藏会短暂
  提示“该攻略已收藏，请勿重复收藏”，原弹窗不会自动关闭。

本模块只做「读取/应用/导入」；不删除收藏、不取消其他阵容。所有坐标只
用于没有 OCR 文本框可点的稳定输入框/确认/返回按钮，并配有界面前置条件。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any, Callable

from .perception import Snapshot, analyze_frame

DEFAULT_PRESET_CODE = "oEvaR2Jj6r"
DEFAULT_PRESET_TITLE = "3花令旅团3骑士精神"


@dataclass
class TeamPresetResult:
    ok: bool
    status: str
    reason: str
    code: str
    title: str
    applied: bool = False
    imported: bool = False
    duplicate: bool = False
    trail: list[str] = field(default_factory=list)
    last_text: str = ""


def _squash(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _title_key(text: Any) -> str:
    """标题模糊匹配键：只去掉分隔/空白，不把不同汉字当作相同。"""
    return re.sub(r"[\s·•・:：\-—_]+", "", str(text or "")).casefold()


def _texts(snap: Snapshot) -> list[str]:
    return [_squash(t.text) for t in snap.tokens]


def _token(snap: Snapshot, label: str) -> Any | None:
    key = _squash(label)
    exact = [t for t in snap.tokens if _squash(t.text) == key]
    return max(exact, key=lambda t: t.w * t.h) if exact else None


def _token_center(token: Any | None, fallback: tuple[int, int]) -> tuple[int, int]:
    if token is None:
        return fallback
    return int(token.x + token.w // 2), int(token.y + token.h // 2)


def _click_token(driver: Any, snap: Snapshot, label: str, fallback: tuple[int, int]) -> tuple[int, int]:
    x, y = _token_center(_token(snap, label), fallback)
    driver.click(x, y)
    return x, y


def _back_home(
    driver: Any,
    *,
    analyze: Callable[..., Snapshot],
    sleep: Callable[[float], Any],
    trail: list[str],
) -> tuple[bool, str, str]:
    """返回尖兵陷阵主页；仅在确认仍处于策略页时点左上返回，避免误离。"""
    last_text = ""
    for _ in range(4):
        frame = driver.screenshot()
        if frame is None:
            continue
        snap = analyze(frame, label="preset-return-home", deep_ocr=True)
        ts = _texts(snap)
        joined = "".join(ts)
        last_text = " ".join(t.text for t in snap.tokens)
        if snap.screen == "home" or any(k in ts for k in ("调查等级", "调查开始", "继续调查")) or "调查等级" in joined:
            return True, "home", last_text
        if "组队策略" in joined:
            driver.click(53, 46)
            trail.append("返回尖兵陷阵主页")
            sleep(1.15)
            continue
        # 过渡白屏/其他非策略页：等一帧再核对，不盲点未知按钮。
        sleep(0.65)
    return False, "unknown", last_text


def ensure_team_preset(
    driver: Any,
    *,
    code: str = DEFAULT_PRESET_CODE,
    title: str = DEFAULT_PRESET_TITLE,
    log: Callable[[str], None] = print,
    analyze: Callable[..., Snapshot] = analyze_frame,
    sleep: Callable[[float], Any] = time.sleep,
    max_actions: int = 26,
) -> TeamPresetResult:
    """检查「组队策略→收藏」，已有则应用/确认，缺失则尝试导入并应用。

    成功时保证游戏已返回尖兵陷阵主页。不会把点击失败、未知画面或导入失败
    当成功；调用方在失败时应提示用户并避免盲目开始对局。
    """
    code = str(code).strip()
    title = str(title).strip()
    trail: list[str] = []
    imported = False
    duplicate = False
    awaiting_import_close = False
    typed_code = False
    typed_failures = 0
    submit_count = 0
    apply_failures = 0
    applied_now = False
    last_text = ""

    def fail(reason: str) -> TeamPresetResult:
        return TeamPresetResult(False, "failed", reason, code, title, False, imported, duplicate, trail, last_text)

    if not code or not code.isascii() or not code.isalnum():
        return fail("策略分享码必须只含英文字母与数字")
    if not hasattr(driver, "type_text"):
        return fail("当前驱动不支持后台文本输入，不能安全导入策略码")

    for _turn in range(max_actions):
        frame = driver.screenshot()
        if frame is None:
            return fail("后台截图为空")
        snap = analyze(frame, label="team-preset", deep_ocr=True)
        ts = _texts(snap)
        joined = "".join(ts)
        compact_joined = re.sub(r"\s+", "", " ".join(t.text for t in snap.tokens))
        last_text = " ".join(t.text for t in snap.tokens)

        # 上一次确认没有返回重复提示，而弹窗已经消失：导入成功回到收藏页。
        if awaiting_import_close and "输入策略分享码" not in joined:
            imported = True
            awaiting_import_close = False
            trail.append("导入成功：弹窗已关闭")
            log("[组队预设] 导入成功，弹窗已关闭，继续核对并应用收藏预设。")

        # 1) 导入策略弹窗：先输入并核对，再点确认。
        in_import_dialog = (
            "输入策略分享码" in joined
            or ("导入策略" in ts and "确认" in ts)
        )
        if in_import_dialog:
            if not typed_code:
                driver.click(640, 333)
                sleep(0.25)
                ok_type = driver.type_text(code, clear_chars=32)
                sleep(0.45)
                typed_failures += 1
                if not ok_type:
                    return fail("后台发送策略码失败")
                verify = analyze(driver.screenshot(), label="team-preset-code-check", deep_ocr=True)
                vcompact = _squash(" ".join(t.text for t in verify.tokens)).casefold()
                if code.casefold() not in vcompact:
                    if typed_failures >= 2:
                        return fail(f"输入后未能在弹窗中读到策略码 {code}")
                    continue
                typed_code = True
                submit_count = 0
                trail.append(f"输入策略分享码 {code}")
                log(f"[组队预设] 收藏中没有目标，已在导入弹窗输入分享码 {code}。")
                continue

            if submit_count >= 3:
                return fail("连续3次确认后仍有导入弹窗，不能确认导入成功")
            x, y = _click_token(driver, snap, "确认", (640, 506))
            submit_count += 1
            trail.append(f"确认导入策略 {code}@{x},{y}")
            sleep(0.28)
            quick_frame = driver.screenshot()
            if quick_frame is None:
                return fail("点击确认后后台截图为空")
            quick = analyze(quick_frame, label="team-preset-import-result", deep_ocr=True)
            qjoined = _squash(" ".join(t.text for t in quick.tokens))
            last_text = " ".join(t.text for t in quick.tokens)
            if "已收藏" in qjoined and ("重复" in qjoined or "请勿" in qjoined):
                duplicate = True
                awaiting_import_close = False
                log("[组队预设] 导入提示“该攻略已收藏，请勿重复收藏”：说明目标已在收藏，关闭弹窗后检查应用状态。")
                trail.append("导入返回：该攻略已收藏")
                # 关闭弹窗。OCR 的“X”或兜底右上关闭位置。
                tx, ty = _click_token(driver, quick, "X", (940, 176))
                trail.append(f"关闭导入弹窗@{tx},{ty}")
                typed_code = False
                submit_count = 0
                sleep(0.9)
                continue
            bad_words = ("无效", "不存在", "过期", "失败", "错误", "不可用")
            if any(w in qjoined for w in bad_words) and "输入策略分享码" in qjoined:
                return fail(f"导入反馈失败：{last_text}")
            # 导入成功时一般自动关闭弹窗回到收藏。给它一点时间后再重拍；
            # 若只是动画吞了点击，下一轮会再点一次确认（有界）。
            awaiting_import_close = True
            sleep(0.9)
            continue

        # 2) 不在组队策略页面：主页也有「组队策略」入口，但主页带调查等级，
        #    策略页有导入/策略广场/收藏等；不能把主页误当成策略页。
        on_team_page = "组队策略" in joined and "调查等级" not in joined
        if not on_team_page:
            if _token(snap, "组队策略") is None:
                return fail("当前不在尖兵陷阵主页/组队策略页，无法安全检查组队预设")
            x, y = _click_token(driver, snap, "组队策略", (122, 548))
            trail.append(f"打开组队策略@{x},{y}")
            log("[组队预设] 打开「组队策略」检查收藏。")
            sleep(1.05)
            continue

        # 3) 组队策略页：目标标题/是否已应用。收藏页才有“已收藏 x/10”。
        target_present = _title_key(title) in _title_key(last_text)
        if target_present:
            applied = "应用中" in joined or any(t == "取消应用" for t in ts)
            if applied:
                status = "imported_applied" if imported else ("applied" if applied_now else "already_applied")
                log(f"[组队预设] 已确认收藏「{title}」处于“应用中”。")
                trail.append("确认目标预设应用中")
                ok_home, home_screen, home_text = _back_home(driver, analyze=analyze, sleep=sleep, trail=trail)
                last_text = home_text or last_text
                if not ok_home:
                    return fail("已确认预设应用中，但未能识别返回主页，为避免后续误操作而停止")
                return TeamPresetResult(
                    True, status, "已确认目标预设应用中", code, title,
                    True, imported, duplicate, trail, last_text,
                )
            # 已收藏但尚未应用：只点应用类按钮，绝不点取消应用/删除。
            if apply_failures >= 3:
                return fail(f"连续3次点击应用后仍未读到“应用中”：{last_text}")
            apply_token = next((t for lab in ("应用配置", "立即应用", "应用") if (t := _token(snap, lab)) is not None), None)
            if apply_token is None:
                return fail(f"收藏中找到「{title}」但未识别到可点击的应用按钮：{last_text}")
            x, y = _token_center(apply_token, (1130, 190))
            driver.click(x, y)
            apply_failures += 1
            applied_now = True
            trail.append(f"点击应用预设「{title}」@{x},{y}")
            log(f"[组队预设] 收藏中有「{title}」但未应用，点击应用。")
            sleep(1.0)
            continue

        # 目标不在当前页。确认是收藏页就点导入；否则先从推荐切到收藏。
        on_favorites = any(s.startswith("已收藏") for s in ts)
        if on_favorites:
            x, y = _click_token(driver, snap, "导入策略", (1025, 57))
            trail.append(f"打开导入策略@{x},{y}")
            log(f"[组队预设] 收藏中没有「{title}」，打开导入策略。")
            typed_code = False
            submit_count = 0
            sleep(0.9)
            continue
        x, y = _click_token(driver, snap, "收藏", (77, 234))
        trail.append(f"切换到收藏@{x},{y}")
        sleep(0.95)

    return fail(f"在{max_actions}步内未完成预设检查/导入/应用；请查看日志与截图")

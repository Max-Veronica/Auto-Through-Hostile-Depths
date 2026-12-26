"""MaaFramework 后台窗口适配层 + 离线回放适配器。"""
from __future__ import annotations

import time
import contextlib
import io
from pathlib import Path
from typing import Any

import numpy as np

from .config import ROOT
from . import window_guard


class MaaBackgroundDriver:
    """复用 tools/bg_driver.py 已验证的 Win32/FramePool/PostMessage 路径。

    不调用 CUA；不把窗口切到前台。截图返回内存 BGR ndarray。
    """

    def __init__(
        self,
        window_title: str = "xtlr",
        *,
        verbose: bool = False,
        reconnect_every: int = 6,
    ):
        self.window_title = window_title
        self.verbose = verbose
        # 真机发现：MaaFramework 的 PostMessageWithCursorPos 控制器长时间复用
        # 同一 connection 后可能不再投递输入。但每一步都新建 connection 会白花
        # 约 0.5–0.9 秒截图握手。因此现在保留短生命周期连接：截图、点击共享，
        # 每 6 次调用（约 2 个动作）刷新一次；若某次底层任务失败，立刻作废旧连接。
        # 输入仍是完全相同的 Win32 FramePool + PostMessageWithCursorPos 路径。
        self.reconnect_every = max(1, int(reconnect_every))
        self._driver: Any = None
        self._ops = 0
        self._refresh_hwnd()

    def _new_driver(self):
        import sys

        tools = str(ROOT / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from bg_driver import Driver

        # Driver.__init__ 会打印 connected 行；自动循环每步只保留自己的日志。
        with contextlib.redirect_stdout(io.StringIO()):
            return Driver()

    def _refresh_hwnd(self) -> int:
        import sys

        tools = str(ROOT / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from bg_driver import find_window

        hwnd = find_window(self.window_title)
        if not hwnd:
            raise RuntimeError("xtlr window not found")
        self.hwnd = hwnd
        return hwnd

    def _acquire(self):
        if self._driver is None or self._ops >= self.reconnect_every:
            self._driver = self._new_driver()
            self.hwnd = self._driver.hwnd
            self._ops = 0
        self._ops += 1
        return self._driver

    def _drop(self) -> None:
        self._driver = None
        self._ops = 0

    def _begin_window_op(self) -> tuple[int, bool]:
        """Real-restore a taskbar-parked window before Maa's pseudo-minimize."""
        h = self._refresh_hwnd()
        was_iconic = window_guard.is_iconic(h)
        if was_iconic:
            window_guard.restore_interactive(h)
        elif window_guard.looks_pseudo_minimized(h):
            # Stale click-through state from an older controller: release it
            # first so Win32 can restore the user's real window state.
            self._drop()
            window_guard.restore_interactive(h)
            was_iconic = True
        return h, was_iconic

    def _end_window_op(self, h: int, was_iconic: bool) -> None:
        if was_iconic:
            window_guard.minimize_to_taskbar(h)
        elif window_guard.looks_pseudo_minimized(h):
            # Narrow race: user minimized between our check and Maa's capture.
            # Dropping the controller lets Maa revert its pseudo-minimize state.
            self._drop()

    def screenshot(self) -> Any:
        frame = None
        h, was_iconic = self._begin_window_op()
        try:
            for attempt in range(2):
                try:
                    driver = self._acquire()
                    j = driver.ctrl.post_screencap()
                    j.wait()
                    if not j.succeeded:
                        raise RuntimeError("MaaFramework background screencap failed")
                    frame = j.get()
                    if frame is not None:
                        break
                except Exception:
                    self._drop()
                    if attempt:
                        raise
        finally:
            self._end_window_op(h, was_iconic)
        if frame is None:
            raise RuntimeError("MaaFramework screencap returned None")
        return np.asarray(frame)

    def click(self, x: int, y: int) -> bool:
        h, was_iconic = self._begin_window_op()
        try:
            for attempt in range(2):
                try:
                    driver = self._acquire()
                    j = driver.ctrl.post_click(int(x), int(y))
                    j.wait()
                    ok = bool(j.succeeded)
                except Exception:
                    ok = False
                if ok:
                    return True
                self._drop()
            return False
        finally:
            self._end_window_op(h, was_iconic)

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 700) -> bool:
        h, was_iconic = self._begin_window_op()
        try:
            for attempt in range(2):
                try:
                    driver = self._acquire()
                    j = driver.ctrl.post_swipe(int(x1), int(y1), int(x2), int(y2), int(duration_ms))
                    j.wait()
                    ok = bool(j.succeeded)
                except Exception:
                    ok = False
                if ok:
                    return True
                # 同一个 click/drag 的失败重试只发生在底层 Job 返回失败时；调用方
                # 不需要额外发第二遍输入（输入语义仍是一次）。
                self._drop()
            return False
        finally:
            self._end_window_op(h, was_iconic)

    def type_text(self, text: str, *, clear_chars: int = 0) -> bool:
        """后台向当前已聚焦的输入框发送 WM_CHAR，保留原始大小写。

        某些自定义输入框不会把纯视觉文本当成真实值；WM_CHAR 走窗口消息，
        已实测能向「导入策略」输入混合大小写分享码，不需要前台键盘/剪贴板。
        ``clear_chars`` 用退格清掉旧内容，防止上次输入残留导致策略码拼接。
        """
        import ctypes
        import time as _time

        h, was_iconic = self._begin_window_op()
        try:
            user32 = ctypes.windll.user32
            ok = True
            chars = ("\b" * max(0, int(clear_chars))) + str(text)
            for ch in chars:
                if not user32.PostMessageW(int(h), 0x0102, ord(ch), 1):
                    ok = False
                    break
                _time.sleep(0.035)
            return ok
        finally:
            self._end_window_op(h, was_iconic)

    def close(self) -> None:
        # Job 结束即释放；显式丢掉引用，进程退出/GC 时由 Maa 释放连接。
        self._drop()


class ReplayDriver:
    """给自测使用：依次返回指定图片，不执行真实输入。"""

    def __init__(self, frames: list[str | Path], *, record_actions: bool = True):
        self.frames = [Path(f) for f in frames]
        self.index = 0
        self.actions: list[tuple[str, Any]] = []
        self.record_actions = record_actions
        self.hwnd = 0

    def screenshot(self) -> Any:
        from PIL import Image

        if not self.frames:
            raise RuntimeError("ReplayDriver has no frames")
        p = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return np.asarray(Image.open(p).convert("RGB"))[:, :, ::-1].copy()

    def click(self, x: int, y: int) -> bool:
        if self.record_actions:
            self.actions.append(("click", (x, y)))
        return True

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 700) -> bool:
        if self.record_actions:
            self.actions.append(("drag", (x1, y1, x2, y2, duration_ms)))
        return True

    def close(self) -> None:
        return None


def sleep_seconds(seconds: float) -> None:
    time.sleep(max(0.0, min(float(seconds), 120.0)))

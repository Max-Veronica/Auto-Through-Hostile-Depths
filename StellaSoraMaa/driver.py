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
from .frame_geometry import FrameGeometry


class MaaBackgroundDriver:
    """复用 tools/bg_driver.py 已验证的 Win32/FramePool/PostMessage 路径。

    不调用 CUA；不把窗口切到前台。若目标游戏窗口真正最小化在任务栏，只在一次截图/
    点击/拖拽/文字输入的持续时间内用 alpha=0 隐藏窗口承载 Maa，操作一结束就
    把窗口还原成普通、可用任务栏打开的最小化窗口。隐藏态不会跨操作保留，
    控制器则跨操作复用（每 6 次或失败时重连），兼顾后台截图稳定性和任务栏
    可点击。窗口始终以 alpha=0 过渡，不会出现可见的窗口闪烁。
    截图返回内存 BGR ndarray。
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
        # 保留短生命周期连接：截图、点击共享，每 6 次调用刷新一次。
        # 控制器在多次操作之间复用；只有达到重连周期、某次操作失败或
        # 程序退出时才释放。v1.11.4 每次操作都重建控制器，窗口重新
        # 最小化后的 FramePool 启动竞态会让截图偶发失败。
        self.reconnect_every = max(1, int(reconnect_every))
        self._driver: Any = None
        self._ops = 0
        # Geometry of the most recent raw Maa frame.  Perception always sees
        # the canonical 1280x720 image produced from it, while input is mapped
        # back to this frame's captured pixel grid before post_click/post_swipe.
        self._frame_geometry: FrameGeometry | None = None
        self._refresh_hwnd()
        # v1.11.4 的恢复/最小化竞争可能把还原矩形缩成只有标题栏
        # （159x38、客户区高度 0）。启动时在后台恢复正常的 1294x758 外框。
        window_guard.repair_window_geometry(self.hwnd)
        # Heal WS_EX_LAYERED/TRANSPARENT leftovers from older releases or an
        # abruptly killed previous run before doing anything else.
        window_guard.repair_stale_overlay(self.hwnd)

    def _new_driver(self):
        import sys

        tools = str(ROOT / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from bg_driver import Driver

        # Driver.__init__ 会打印 connected 行；自动循环每步只保留自己的日志。
        # 隐藏会话由 MaaBackgroundDriver 跨重连统一持有，释放单个控制器时
        # 绝不能顺带恢复/最小化窗口，否则每 6 次操作会闪一次。
        with contextlib.redirect_stdout(io.StringIO()):
            return Driver(manage_window=False, window_title=self.window_title)

    def _refresh_hwnd(self) -> int:
        import sys

        tools = str(ROOT / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from bg_driver import find_window

        hwnd = find_window(self.window_title)
        if not hwnd:
            raise RuntimeError(f"window not found: {self.window_title!r}")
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
        old = self._driver
        self._driver = None
        self._ops = 0
        if old is not None:
            try:
                old.release()
            finally:
                del old

    def _begin_window_op(self) -> int:
        """Enter the no-flash hidden state for this background operation."""
        h = self._refresh_hwnd()
        if window_guard.looks_pseudo_minimized(h):
            # Stale click-through state from an older controller: release it
            # first so Win32 can restore the user's real window state.
            self._drop()
        window_guard.begin_hidden_restore(h)
        return h

    @contextlib.contextmanager
    def _window_op(self):
        """Pair every hidden restore with guaranteed cleanup on the same call.

        The hidden window state is restored after every individual call, while
        the Maa controller stays connected for reuse.  Rebuilding the native
        controller for every action made FramePool capture unstable once the
        window had been minimized again.
        """
        h = self._begin_window_op()
        try:
            yield h
        finally:
            try:
                window_guard.end_hidden_restore(h)
            except Exception:
                # Never mask the operation's own result/error, but make a best
                # effort to leave the gameplay window visible rather than
                # stuck invisible if a Win32 transition itself raised.
                try:
                    window_guard.repair_stale_overlay(h)
                except Exception:
                    pass

    def screenshot(self) -> Any:
        frame = None
        with self._window_op():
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
        if frame is None:
            raise RuntimeError("MaaFramework screencap returned None")
        raw = np.asarray(frame)
        geometry = FrameGeometry.from_frame(raw)
        if geometry is not None:
            self._frame_geometry = geometry
            return geometry.normalize(raw)
        return raw

    def _capture_point(self, x: int, y: int) -> tuple[int, int]:
        geometry = getattr(self, "_frame_geometry", None)
        if geometry is None:
            return int(x), int(y)
        return geometry.to_capture(int(x), int(y))

    def click(self, x: int, y: int) -> bool:
        with self._window_op():
            for attempt in range(2):
                try:
                    driver = self._acquire()
                    cx, cy = self._capture_point(int(x), int(y))
                    j = driver.ctrl.post_click(cx, cy)
                    j.wait()
                    ok = bool(j.succeeded)
                except Exception:
                    ok = False
                if ok:
                    return True
                self._drop()
            return False

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 700) -> bool:
        with self._window_op():
            for attempt in range(2):
                try:
                    driver = self._acquire()
                    a = self._capture_point(int(x1), int(y1))
                    b = self._capture_point(int(x2), int(y2))
                    j = driver.ctrl.post_swipe(a[0], a[1], b[0], b[1], int(duration_ms))
                    j.wait()
                    ok = bool(j.succeeded)
                except Exception:
                    ok = False
                if ok:
                    return True
                # 同一个 click/drag 的失败重试只发生在底层 Job 返回失败时；
                # 调用方不需要额外发第二遍输入（输入语义仍是一次）。
                self._drop()
            return False

    def type_text(self, text: str, *, clear_chars: int = 0) -> bool:
        """后台向当前已聚焦的输入框发送 WM_CHAR，保留原始大小写。

        某些自定义输入框不会把纯视觉文本当成真实值；WM_CHAR 走窗口消息，
        已实测能向「导入策略」输入混合大小写分享码，不需要前台键盘/剪贴板。
        ``clear_chars`` 用退格清掉旧内容，防止上次输入残留导致策略码拼接。
        """
        import ctypes

        with self._window_op() as h:
            user32 = ctypes.windll.user32
            ok = True
            chars = ("\b" * max(0, int(clear_chars))) + str(text)
            for ch in chars:
                if not user32.PostMessageW(int(h), 0x0102, ord(ch), 1):
                    ok = False
                    break
                time.sleep(0.035)
            return ok

    def close(self) -> None:
        # 正常路径下每次操作已在 _window_op 中清理；这里兜底处理异常退出路径。
        hwnd = int(getattr(self, "hwnd", 0) or 0)
        self._drop()
        try:
            window_guard.end_hidden_restore(hwnd)
        except Exception:
            pass
        try:
            window_guard.repair_stale_overlay(hwnd)
        except Exception:
            pass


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

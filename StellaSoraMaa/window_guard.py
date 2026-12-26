"""Keep Maa background control invisible while ``xtlr`` is minimized.

MaaFramework's Win32 controller can control a taskbar-minimized (iconic) window,
but restoring it normally makes the window flash into view.  Instead we park a
genuine iconic window once as a non-iconic layered window with
``LWA_ALPHA=0`` (completely invisible).  WS_EX_TRANSPARENT is deliberately not
set: the alpha-zero surface lets desktop pointer hit-testing pass through, while
Maa's posted mouse input still reaches the game.  FramePool capture and posted
input therefore keep working without flashing, and reconnect cycles reuse the
same hidden session.  The window returns to its normal iconic state only when
the run ends.  A window that was already visible when the run started is never
hidden or minimized.

A window that was already visible on the desktop when the run started is never
hidden or minimized by this module.
"""
from __future__ import annotations

import atexit
import ctypes
import threading
import time

_user32 = ctypes.windll.user32
_SW_SHOWNOACTIVATE = 4
_SW_MINIMIZE = 6
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000
_PSEUDO_BITS = _WS_EX_LAYERED | _WS_EX_TRANSPARENT
# Only WS_EX_LAYERED is needed: LWA_ALPHA=0 makes the surface invisible and
# lets pointer hit-testing through.  Keeping WS_EX_TRANSPARENT off is important
# because Maa PostMessageWithCursorPos clicks work reliably on this form.
_PARK_BITS = _WS_EX_LAYERED
_LWA_ALPHA = 0x00000002

_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
_user32.SetLayeredWindowAttributes.argtypes = [
    ctypes.c_void_p, ctypes.c_uint, ctypes.c_ubyte, ctypes.c_uint,
]
_user32.SetLayeredWindowAttributes.restype = ctypes.c_int
_user32.IsWindow.argtypes = [ctypes.c_void_p]
_user32.IsWindow.restype = ctypes.c_bool
_user32.IsIconic.argtypes = [ctypes.c_void_p]
_user32.IsIconic.restype = ctypes.c_bool
_user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.ShowWindow.restype = ctypes.c_bool

_lock = threading.RLock()
# hwnd -> original extended style before the hidden parked session began.
_sessions: dict[int, int] = {}


def is_iconic(hwnd: int) -> bool:
    return bool(hwnd and _user32.IsWindow(hwnd) and _user32.IsIconic(hwnd))


def extended_style(hwnd: int) -> int:
    if not hwnd or not _user32.IsWindow(hwnd):
        return 0
    return int(_user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)) & 0xFFFFFFFF


def looks_pseudo_minimized(hwnd: int) -> bool:
    """True for Maa's click-through stand-in, excluding our own parked session."""
    if hwnd in _sessions:
        return False
    return bool(
        hwnd
        and not is_iconic(hwnd)
        and (extended_style(hwnd) & _PSEUDO_BITS) == _PSEUDO_BITS
    )


def hidden_session_active(hwnd: int) -> bool:
    return hwnd in _sessions


def _wait_until(predicate, seconds: float) -> bool:
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.015)
    return bool(predicate())


def _show_hidden(hwnd: int) -> None:
    # alpha=0 is already set before this call, so even the transition frame
    # cannot be seen or intercept desktop pointer hit-testing.
    _user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)


def begin_hidden_restore(hwnd: int, *, wait: float = 0.20) -> bool:
    """Enter or maintain a no-flash hidden session for an iconic window.

    Returns True when the window is parked in our hidden session.  A window
    that is normally visible on the desktop is left completely untouched and
    returns False.  Safe to call before every operation: after the first call
    it only repairs the invisible state when necessary and never performs a
    restore/minimize cycle per click or screenshot.
    """
    with _lock:
        if not hwnd or not _user32.IsWindow(hwnd):
            return False
        pseudo = bool(
            not is_iconic(hwnd)
            and (extended_style(hwnd) & _PSEUDO_BITS) == _PSEUDO_BITS
        )
        if hwnd in _sessions:
            # Keep the same opaque-looking-to-nobody surface for the lifetime
            # of the session.  Repair only if something changed it externally.
            ex = extended_style(hwnd)
            repaired = False
            if (ex & _PARK_BITS) != _PARK_BITS or (ex & _WS_EX_TRANSPARENT):
                _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, (ex | _PARK_BITS) & ~_WS_EX_TRANSPARENT)
                repaired = True
            if is_iconic(hwnd):
                # Reapply alpha=0 before making it non-iconic again so even
                # an externally-triggered re-minimize cannot cause a flash.
                _user32.SetLayeredWindowAttributes(hwnd, 0, 0, _LWA_ALPHA)
                _show_hidden(hwnd)
                _wait_until(lambda: not is_iconic(hwnd), wait)
            elif repaired:
                _user32.SetLayeredWindowAttributes(hwnd, 0, 0, _LWA_ALPHA)
            return True
        if not is_iconic(hwnd) and not pseudo:
            return False

        original = extended_style(hwnd)
        if pseudo:
            # Stale Maa stand-in from an older controller: leave no pseudo bits
            # behind after the session ends.
            original &= ~_PSEUDO_BITS
        _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, original | _PARK_BITS)
        if not _user32.SetLayeredWindowAttributes(hwnd, 0, 0, _LWA_ALPHA):
            _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, original)
            raise RuntimeError("无法为最小化的 xtlr 设置透明后台捕获状态")
        _sessions[hwnd] = original
        _show_hidden(hwnd)
        if not _wait_until(lambda: not is_iconic(hwnd), wait):
            # Extremely unlikely, but never spin: restore style and report it
            # to the caller, which will treat hidden background capture as
            # unavailable instead of flashing on every later operation.
            _sessions.pop(hwnd, None)
            _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, original)
            raise RuntimeError("无法在不激活窗口的情况下准备后台截图")
        return True


def end_hidden_restore(hwnd: int, *, wait: float = 0.25) -> bool:
    """Return our parked hidden window to its original iconic taskbar state."""
    with _lock:
        original = _sessions.pop(hwnd, None)
        if original is None:
            return False
        if not hwnd or not _user32.IsWindow(hwnd):
            return True
        if not is_iconic(hwnd):
            _user32.ShowWindow(hwnd, _SW_MINIMIZE)
            _wait_until(lambda: is_iconic(hwnd), wait)
        # Drop the invisible layered state only after the window is back in
        # its minimized taskbar rect, so no visible transition can occur.
        _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, original)
        return True


@atexit.register
def _cleanup_sessions() -> None:
    with _lock:
        for hwnd in list(_sessions):
            try:
                end_hidden_restore(hwnd)
            except Exception:
                pass

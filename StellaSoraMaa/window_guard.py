"""Keep the game window in the taskbar normally restorable during background control.

MaaFramework's FramePool pseudo-minimize restores an iconic window and marks it
LAYERED+TRANSPARENT (click-through) for the lifetime of its controller.  The
controller can still send input, but the user may no longer be able to restore
the window from its taskbar button.  We briefly perform a real restore before
each controlled operation and really minimize it again afterwards when it was
originally parked in the taskbar.
"""
from __future__ import annotations

import ctypes
import time

_user32 = ctypes.windll.user32
_SW_MINIMIZE = 6
_SW_RESTORE = 9
_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x00080000
_WS_EX_TRANSPARENT = 0x00000020
_PSEUDO_BITS = _WS_EX_LAYERED | _WS_EX_TRANSPARENT

_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.IsWindow.argtypes = [ctypes.c_void_p]
_user32.IsWindow.restype = ctypes.c_bool
_user32.IsIconic.argtypes = [ctypes.c_void_p]
_user32.IsIconic.restype = ctypes.c_bool
_user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.ShowWindow.restype = ctypes.c_bool


def is_iconic(hwnd: int) -> bool:
    return bool(hwnd and _user32.IsWindow(hwnd) and _user32.IsIconic(hwnd))


def extended_style(hwnd: int) -> int:
    if not hwnd or not _user32.IsWindow(hwnd):
        return 0
    return int(_user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)) & 0xFFFFFFFF


def looks_pseudo_minimized(hwnd: int) -> bool:
    """True for Maa's click-through stand-in (not a genuine app layered style)."""
    return bool(not is_iconic(hwnd) and (extended_style(hwnd) & _PSEUDO_BITS) == _PSEUDO_BITS)


def restore_interactive(hwnd: int, *, wait: float = 0.12) -> bool:
    """Perform a real Win32 restore before Maa can apply pseudo-minimize."""
    if not is_iconic(hwnd):
        return False
    _user32.ShowWindow(hwnd, _SW_RESTORE)
    # Let the shell/win32 message pump settle the iconic bit before Maa captures.
    deadline = time.monotonic() + max(0.05, wait)
    while time.monotonic() < deadline and is_iconic(hwnd):
        time.sleep(0.02)
    return True


def minimize_to_taskbar(hwnd: int, *, wait: float = 0.08) -> bool:
    """Return a temporarily restored window to a normal, user-restorable taskbar state."""
    if not hwnd or not _user32.IsWindow(hwnd):
        return False
    if is_iconic(hwnd) or looks_pseudo_minimized(hwnd):
        return False
    _user32.ShowWindow(hwnd, _SW_MINIMIZE)
    time.sleep(max(0.04, wait))
    return is_iconic(hwnd)

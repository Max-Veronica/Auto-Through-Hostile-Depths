"""Invisible, *operation-scoped* background access to a minimized ``xtlr``.

Maa needs a non-iconic window for FramePool capture, while restoring a
minimized game visibly makes the window flash.  For the duration of one
screenshot/click/drag/text call only, we temporarily make the window non-iconic
with ``LWA_ALPHA=0``, then return it to a real iconic window with its original
non-layered style as soon as that one operation ends.

The earlier v1.11.1-v1.11.3 implementation kept this stand-in window alive for
the whole run.  That made background control work, but a taskbar click on the
invisible stand-in appeared to do nothing.  If a process was stopped abruptly,
the layered style could also remain on the real minimized window.  Keeping the
hidden state strictly operation-scoped fixes both cases:

* between operations the window is a normal, clickable taskbar-minimized window;
* an abrupt exit can leave at most a tiny window between two operations, and
  the next start heals that stale layered state;
* alpha is zero before the non-iconic transition, so the restore/minimize pair
  remains invisible and never activates the game;
* if the user activates the window during an operation, release it visibly
  instead of minimizing it again.
"""
from __future__ import annotations

import atexit
import ctypes
import ctypes.wintypes as wt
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
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = ctypes.c_void_p
_user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_user32.GetWindowThreadProcessId.restype = wt.DWORD
_user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
_user32.AttachThreadInput.restype = wt.BOOL
_user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
_user32.SetForegroundWindow.restype = wt.BOOL
_user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
_user32.BringWindowToTop.restype = wt.BOOL
_kernel32 = ctypes.windll.kernel32
_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wt.DWORD
_user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wt.RECT)]
_user32.GetWindowRect.restype = ctypes.c_bool
_user32.SetWindowPos.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_uint,
]
_user32.SetWindowPos.restype = ctypes.c_bool
_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT),
        ("ptMinPosition", wt.POINT), ("ptMaxPosition", wt.POINT),
        ("rcNormalPosition", wt.RECT),
    ]


_user32.GetWindowPlacement.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WINDOWPLACEMENT)]
_user32.GetWindowPlacement.restype = ctypes.c_bool
_user32.SetWindowPlacement.argtypes = [ctypes.c_void_p, ctypes.POINTER(_WINDOWPLACEMENT)]
_user32.SetWindowPlacement.restype = ctypes.c_bool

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


def _layered(hwnd: int) -> bool:
    """Whether xtlr currently carries a background-capture overlay style.

    The real game window normally has neither WS_EX_LAYERED nor
    WS_EX_TRANSPARENT.  For xtlr, a leftover overlay therefore identifies a
    stand-in left by an older release or by an abruptly killed process.
    """
    return bool(extended_style(hwnd) & _PSEUDO_BITS)


def _foreground_is(hwnd: int) -> bool:
    return bool(hwnd and int(_user32.GetForegroundWindow() or 0) == int(hwnd))


def _expected_outer_size() -> tuple[int, int]:
    """Camera size used previously by a healthy xtlr window on this desktop."""
    sw = max(1, int(_user32.GetSystemMetrics(0) or 1280))
    sh = max(1, int(_user32.GetSystemMetrics(1) or 720))
    # 1294x758 includes the normal frame around a 1280x720 camera.
    width = min(1294, max(960, sw - 80))
    height = min(758, max(600, sh - 100))
    return int(width), int(height)


def _sane_bounds(width: int, height: int) -> bool:
    # A healthy game window is normally 1294x758.  The v1.11.4 failure left
    # only its 159x38 title bar (client height zero), which cannot be played.
    return width >= 640 and height >= 480


def _repair_window_bounds(hwnd: int) -> bool:
    """Restore the normal centred game area if Windows left only a title bar."""
    rect = wt.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return False
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if _sane_bounds(width, height):
        return False
    sw, sh = int(_user32.GetSystemMetrics(0)), int(_user32.GetSystemMetrics(1))
    width, height = _expected_outer_size()
    x, y = max(0, (sw - width) // 2), max(0, (sh - height) // 2)
    # SWP_NOZORDER | SWP_NOACTIVATE: repair the frame without stealing focus.
    _user32.SetWindowPos(hwnd, None, x, y, width, height, 0x0004 | 0x0010)
    _wait_until(
        lambda: _sane_bounds(
            _rect_width(hwnd), _rect_height(hwnd),
        ),
        0.20,
    )
    return True


def _rect_width(hwnd: int) -> int:
    r = wt.RECT()
    return int(r.right - r.left) if _user32.GetWindowRect(hwnd, ctypes.byref(r)) else 0


def _rect_height(hwnd: int) -> int:
    r = wt.RECT()
    return int(r.bottom - r.top) if _user32.GetWindowRect(hwnd, ctypes.byref(r)) else 0


def repair_window_geometry(hwnd: int) -> bool:
    """Heal the title-bar-only window left by the v1.11.4 transition race.

    Only non-iconic frames smaller than 640x480 are changed.  A normally
    visible game window and a healthy minimized window are never moved.
    """
    with _lock:
        if not hwnd or not _user32.IsWindow(hwnd):
            return False
        if is_iconic(hwnd):
            # Do not de-iconize a healthy taskbar window at startup.  Its
            # normal placement is healed while still invisible on the next
            # begin_hidden_restore() if necessary.
            return False
        return _repair_window_bounds(hwnd)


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
    previous_foreground = int(_user32.GetForegroundWindow() or 0)
    _user32.ShowWindow(hwnd, _SW_SHOWNOACTIVATE)
    # After a posted click, Windows may remember xtlr as the pending active
    # window.  The next SW_SHOWNOACTIVATE can then still bring the invisible
    # window to the foreground, stealing focus from the user's app.  Restore
    # the previously active window immediately; alpha is already zero, so the
    # game itself never becomes visible during this hand-back.
    if previous_foreground and previous_foreground != int(hwnd):
        # The foreground change can be delivered a frame after ShowWindow
        # returns.  Poll briefly so we neither restore too early nor reveal
        # the game in end_hidden_restore().
        if _wait_until(lambda: _foreground_is(hwnd), 0.08):
            _restore_previous_foreground(previous_foreground)


def _restore_previous_foreground(previous: int) -> bool:
    """Hand focus back after an invisible show, without touching geometry."""
    if not previous:
        return False
    current = int(_user32.GetForegroundWindow() or 0)
    if current == previous:
        return True
    current_thread = int(_kernel32.GetCurrentThreadId())
    foreground_thread = int(_user32.GetWindowThreadProcessId(current, None) or 0)
    previous_thread = int(_user32.GetWindowThreadProcessId(previous, None) or 0)
    attached: list[int] = []
    for tid in (foreground_thread, previous_thread):
        if tid and tid != current_thread and tid not in attached:
            if _user32.AttachThreadInput(current_thread, tid, True):
                attached.append(tid)
    try:
        _user32.SetForegroundWindow(previous)
        _user32.BringWindowToTop(previous)
        return int(_user32.GetForegroundWindow() or 0) == previous
    finally:
        for tid in attached:
            _user32.AttachThreadInput(current_thread, tid, False)


def _reveal_for_user(hwnd: int, original: int) -> None:
    """Stop hiding a window that the user explicitly activated."""
    ex = extended_style(hwnd)
    if ex & _WS_EX_LAYERED:
        # Make it opaque before dropping the layered style; no intermediate
        # transparent-but-unlayered state is visible.
        _user32.SetLayeredWindowAttributes(hwnd, 0, 255, _LWA_ALPHA)
    _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, original & ~_PSEUDO_BITS)


def repair_stale_overlay(hwnd: int, *, wait: float = 0.25) -> bool:
    """Heal a leftover invisible/layered xtlr state from an interrupted run.

    Safe to call at startup: a normally visible, non-layered game window is
    never touched and a truly iconic non-layered window is left as-is.  If the
    stale stand-in is foreground (the user clicked its taskbar button), reveal
    it instead of minimizing it again.
    """
    with _lock:
        if not hwnd or not _user32.IsWindow(hwnd) or hwnd in _sessions:
            return False
        ex = extended_style(hwnd)
        if not (ex & _PSEUDO_BITS):
            return False
        original = ex & ~_PSEUDO_BITS
        if not is_iconic(hwnd):
            if _foreground_is(hwnd):
                _reveal_for_user(hwnd, original)
                return True
            _user32.ShowWindow(hwnd, _SW_MINIMIZE)
            _wait_until(lambda: is_iconic(hwnd), wait)
        if is_iconic(hwnd):
            _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, original)
            return True
        # Unusual cross-desktop/window-station state: at least never leave an
        # invisible window that ignores the taskbar.
        _reveal_for_user(hwnd, original)
        return True


def begin_hidden_restore(hwnd: int, *, wait: float = 0.20) -> bool:
    """Begin one invisible background operation on an iconic window.

    Returns True when the window is parked in our hidden session.  A window
    that is normally visible on the desktop is left completely untouched and
    returns False.  The caller must always pair a successful call with
    :func:`end_hidden_restore` in a ``finally`` block.  Re-entering while a
    session is active is idempotent and only repairs accidental style changes.
    """
    with _lock:
        if not hwnd or not _user32.IsWindow(hwnd):
            return False
        ex = extended_style(hwnd)
        pseudo = bool(
            not is_iconic(hwnd)
            and (ex & _PSEUDO_BITS) == _PSEUDO_BITS
        )
        if hwnd in _sessions:
            # The user activated the invisible stand-in (normally by clicking
            # its taskbar button): immediately hand back a visible window.
            if _foreground_is(hwnd):
                original = _sessions.pop(hwnd)
                _reveal_for_user(hwnd, original)
                return False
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

        # If an old interrupted run saved a title-bar-only placement, wait
        # until the frame is safely alpha=0 below; the bounds repair happens
        # there and cannot produce a visible resize.
        # v1.11.1-v1.11.3 could leave WS_EX_LAYERED (alpha=0) behind after an
        # abrupt stop.  An iconic layered window is a dead taskbar entry: the
        # shell tries to show it but its alpha remains zero.  Normalize such
        # legacy overlays before beginning the new short-lived session.
        legacy_overlay = bool(ex & _PSEUDO_BITS)
        if legacy_overlay and not is_iconic(hwnd):
            if _foreground_is(hwnd):
                _reveal_for_user(hwnd, ex & ~_PSEUDO_BITS)
                return False
            _user32.ShowWindow(hwnd, _SW_MINIMIZE)
            _wait_until(lambda: is_iconic(hwnd), wait)
            ex = extended_style(hwnd)

        if not is_iconic(hwnd) and not pseudo:
            return False

        # Never inherit LAYERED/TRANSPARENT into the state that will be saved
        # as "original".  That inheritance is what previously made an exited
        # run leave a minimized-but-unclickable game window behind.
        original = ex & ~_PSEUDO_BITS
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
        # A minimized window may retain a corrupted tiny restore rectangle.
        # Correct it only while it is already non-iconic and fully invisible.
        _repair_window_bounds(hwnd)
        return True


def end_hidden_restore(hwnd: int, *, wait: float = 0.25) -> bool:
    """End one hidden operation and return to a clean iconic taskbar state.

    Returns True when the window was returned to a genuinely iconic,
    non-layered window.  Returns False when there was no session, or when the
    user activated the window and we deliberately handed it back visible.
    This function never leaves the alpha-zero non-iconic stand-in behind.
    """
    with _lock:
        original = _sessions.pop(hwnd, None)
        if original is None:
            return False
        if not hwnd or not _user32.IsWindow(hwnd):
            return True
        if _foreground_is(hwnd):
            # The taskbar button was clicked while the operation was active.
            # Honour that request: reveal the game and do not minimize it.
            _reveal_for_user(hwnd, original)
            return False
        if not is_iconic(hwnd):
            _user32.ShowWindow(hwnd, _SW_MINIMIZE)
            _wait_until(lambda: is_iconic(hwnd), wait)
        if not is_iconic(hwnd):
            # Fail safe: an invisible non-iconic window cannot be reopened
            # from the taskbar.  Better to show a normal visible window.
            _reveal_for_user(hwnd, original)
            return False
        # Drop the invisible layered state only after the window is genuinely
        # back in its minimized taskbar rect, so no visible transition occurs.
        _user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, original & ~_PSEUDO_BITS)
        # A user/taskbar activation racing the minimize call can occasionally
        # leave Windows with a title-bar-only restore frame.  Normalize that
        # pathological placement while the window is already safely iconic;
        # healthy minimized windows are untouched.
        _ensure_iconic_placement(hwnd)
        return True


def _ensure_iconic_placement(hwnd: int) -> bool:
    """Keep the saved non-iconic bounds usable without restoring the window."""
    if not is_iconic(hwnd):
        return False
    placement = _WINDOWPLACEMENT()
    placement.length = ctypes.sizeof(placement)
    if not _user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
        return False
    r = placement.rcNormalPosition
    if _sane_bounds(r.right - r.left, r.bottom - r.top):
        return False
    sw, sh = int(_user32.GetSystemMetrics(0)), int(_user32.GetSystemMetrics(1))
    width, height = _expected_outer_size()
    x, y = max(0, (sw - width) // 2), max(0, (sh - height) // 2)
    placement.rcNormalPosition = wt.RECT(x, y, x + width, y + height)
    placement.flags = 0
    # Keep it minimized; only the restore rectangle is edited.
    placement.showCmd = 7  # SW_SHOWMINNOACTIVE
    return bool(_user32.SetWindowPlacement(hwnd, ctypes.byref(placement)))


@atexit.register
def _cleanup_sessions() -> None:
    with _lock:
        for hwnd in list(_sessions):
            try:
                end_hidden_restore(hwnd)
            except Exception:
                pass

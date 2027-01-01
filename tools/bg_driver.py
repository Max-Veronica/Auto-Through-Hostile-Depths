"""Background-mode xtlr driver built on the project-local MaaFramework controller.

Usage examples (run with runtime\\python\\python.exe):
  bg_driver.py shot home
  bg_driver.py click 1180 448
  bg_driver.py click 1180 448 --wait 1.0 --shot after_click
  bg_driver.py drag 300 600 700 600 --duration 800 --wait 0.6 --shot after_drag
  bg_driver.py run actions.json

All public coordinates and saved shots use the canonical 1280x720 game canvas.
Maa FramePool keeps the window aspect ratio (for example 1279x720 for 16:9,
1227x720 for a 1024x600 window and 959x720 for 800x600).  The actual captured
frame is normalized in memory, and click/drag coordinates are mapped back to
that captured pixel grid before post_click/post_swipe.  The window itself is
never moved or resized.  Shots are numpy BGR arrays saved as .npy.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from runtime_bootstrap import activate  # noqa: E402
activate()
from maa.controller import Win32Controller  # noqa: E402
from maa.define import MaaWin32ScreencapMethodEnum, MaaWin32InputMethodEnum  # noqa: E402
import numpy as np  # noqa: E402

WORK = ROOT / "data" / "debug"
from StellaSoraMaa import window_guard  # noqa: E402
from StellaSoraMaa.frame_geometry import FrameGeometry  # noqa: E402


def find_window(title: str = "xtlr") -> int | None:
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if buf.value == title:
            found.append(int(hwnd))
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


class Driver:
    """Small direct driver for manual commands and the production adapter.

    ``manage_window=True`` restores a taskbar-minimized window for one
    operation (its ``close`` returns it to the taskbar).  The production
    adapter passes ``False`` and owns the hidden operation around each call,
    while reusing the controller between short-lived reconnects.
    """

    def __init__(self, *, manage_window: bool = True, window_title: str = "xtlr"):
        window_title = str(window_title).strip()
        if not window_title:
            raise ValueError("window title must be non-empty")
        self.window_title = window_title
        hwnd = find_window(window_title)
        if not hwnd:
            raise RuntimeError(f"window not found: {window_title!r}")
        self.hwnd = hwnd
        self.ctrl = None
        self._frame_geometry: FrameGeometry | None = None
        self._manage_window = bool(manage_window)
        if self._manage_window:
            # If xtlr was genuinely minimized, restore it once behind
            # WS_EX_LAYERED alpha=0, without activating or
            # displaying it.  A normally visible xtlr is not touched.
            window_guard.begin_hidden_restore(hwnd)
        mouse = int(MaaWin32InputMethodEnum.PostMessageWithCursorPos)
        try:
            self.ctrl = Win32Controller(
                hWnd=hwnd,
                screencap_method=int(MaaWin32ScreencapMethodEnum.FramePool),
                mouse_method=mouse,
                keyboard_method=mouse,
            )
            t = time.time()
            j = self.ctrl.post_connection()
            j.wait()
            if not j.succeeded:
                raise RuntimeError("MaaFramework connection failed")
            print(f"connected hwnd={hwnd} in {time.time()-t:.2f}s")
        except Exception:
            if self._manage_window:
                self.close()
            raise

    def release(self) -> None:
        """Destroy only the Maa controller; never touches window visibility."""
        ctrl = self.ctrl
        self.ctrl = None
        if ctrl is not None:
            del ctrl

    def close(self) -> None:
        """Release Maa first, then restore a standalone hidden window."""
        hwnd = int(self.hwnd)
        self.release()
        if self._manage_window:
            window_guard.end_hidden_restore(hwnd)

    def shot(self, name: str = "latest") -> str:
        j = self.ctrl.post_screencap()
        j.wait()
        if not j.succeeded:
            raise RuntimeError("screencap failed")
        raw = j.get()
        geometry = FrameGeometry.from_frame(raw)
        if geometry is not None:
            self._frame_geometry = geometry
            img = geometry.normalize(raw)
        else:
            img = raw
        WORK.mkdir(parents=True, exist_ok=True)
        p = WORK / f"{name}.npy"
        np.save(p, img)
        print(f"shot {name} shape={img.shape} saved={p}")
        return str(p)

    def _capture_point(self, x: int, y: int) -> tuple[int, int]:
        if self._frame_geometry is None:
            # Manual CLI usage may start with "click" before any "shot".
            # One quiet capture tells us the raw frame geometry for mapping;
            # it does not alter the window or game state.
            j = self.ctrl.post_screencap()
            j.wait()
            if j.succeeded:
                geometry = FrameGeometry.from_frame(j.get())
                if geometry is not None:
                    self._frame_geometry = geometry
        if self._frame_geometry is None:
            return int(x), int(y)
        return self._frame_geometry.to_capture(int(x), int(y))

    def click(self, x: int, y: int) -> None:
        cx, cy = self._capture_point(int(x), int(y))
        j = self.ctrl.post_click(cx, cy)
        j.wait()
        print(f"click {x},{y} ok={j.succeeded}")

    def drag(self, x1: int, y1: int, x2: int, y2: int, duration: int = 700) -> None:
        xa, ya = self._capture_point(int(x1), int(y1))
        xb, yb = self._capture_point(int(x2), int(y2))
        j = self.ctrl.post_swipe(xa, ya, xb, yb, int(duration))
        j.wait()
        print(f"drag {x1},{y1}->{x2},{y2} dur={duration} ok={j.succeeded}")

    def key(self, vk: int) -> None:
        j = self.ctrl.post_click_key(int(vk))
        j.wait()
        print(f"key {vk} ok={j.succeeded}")

    def scroll(self, dx: int, dy: int) -> None:
        j = self.ctrl.post_scroll(int(dx), int(dy))
        j.wait()
        print(f"scroll {dx},{dy} ok={j.succeeded}")


def run_actions(actions: list[dict], default_shot: str | None = None, *, window_title: str = "xtlr"):
    d = Driver(window_title=window_title)
    try:
        for i, a in enumerate(actions):
            op = a.get("op", "shot")
            if op == "click":
                d.click(a["x"], a["y"])
            elif op == "drag":
                d.drag(a["x1"], a["y1"], a["x2"], a["y2"], a.get("duration", 700))
            elif op == "key":
                d.key(a["vk"])
            elif op == "scroll":
                d.scroll(a.get("dx", 0), a.get("dy", 0))
            elif op == "shot":
                d.shot(a.get("name", f"shot_{i:02d}"))
                continue
            elif op == "sleep":
                pass
            elif op == "condition":
                # no branching yet: placeholder for future decision loop
                continue
            else:
                raise ValueError(f"unknown op {op}")
            time.sleep(float(a.get("wait", 0.6)))
            if a.get("shot"):
                d.shot(a["shot"])
        if default_shot:
            d.shot(default_shot)
    finally:
        d.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("shot")
    s.add_argument("name", nargs="?", default="latest")

    c = sub.add_parser("click")
    c.add_argument("x", type=int)
    c.add_argument("y", type=int)
    c.add_argument("--wait", type=float, default=0.6)
    c.add_argument("--shot", default=None)

    g = sub.add_parser("drag")
    g.add_argument("x1", type=int)
    g.add_argument("y1", type=int)
    g.add_argument("x2", type=int)
    g.add_argument("y2", type=int)
    g.add_argument("--duration", type=int, default=700)
    g.add_argument("--wait", type=float, default=0.6)
    g.add_argument("--shot", default=None)

    k = sub.add_parser("key")
    k.add_argument("vk", type=int)
    k.add_argument("--wait", type=float, default=0.6)
    k.add_argument("--shot", default=None)

    sc = sub.add_parser("scroll")
    sc.add_argument("dx", type=int)
    sc.add_argument("dy", type=int)
    sc.add_argument("--wait", type=float, default=0.6)
    sc.add_argument("--shot", default=None)

    r = sub.add_parser("run")
    r.add_argument("file")
    r.add_argument("--shot", default=None)
    for p in (s, c, g, k, sc, r):
        p.add_argument("--window-title", default="xtlr", help="目标顶层窗口的完整标题（默认 xtlr）")

    args = ap.parse_args()
    if args.cmd == "run":
        actions = json.loads(Path(args.file).read_text(encoding="utf-8"))
        run_actions(actions, args.shot, window_title=args.window_title)
        return 0

    d = Driver(window_title=args.window_title)
    try:
        if args.cmd == "shot":
            d.shot(args.name)
        elif args.cmd == "click":
            d.click(args.x, args.y)
            time.sleep(args.wait)
            if args.shot:
                d.shot(args.shot)
        elif args.cmd == "drag":
            d.drag(args.x1, args.y1, args.x2, args.y2, args.duration)
            time.sleep(args.wait)
            if args.shot:
                d.shot(args.shot)
        elif args.cmd == "key":
            d.key(args.vk)
            time.sleep(args.wait)
            if args.shot:
                d.shot(args.shot)
        elif args.cmd == "scroll":
            d.scroll(args.dx, args.dy)
            time.sleep(args.wait)
            if args.shot:
                d.shot(args.shot)
    finally:
        d.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Sanity checks for the privacy-cleaned, fully offline release.

These tests never touch a game window and never access a network.
"""
from __future__ import annotations

import ast
from dataclasses import fields
import hashlib
from pathlib import Path
import re
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from runtime_bootstrap import activate

activate()
import StellaSoraMaa
from StellaSoraMaa import window_guard
from StellaSoraMaa.config import RunConfig, RunPaths
from StellaSoraMaa.options import DEFAULT_OPTIONS_FILE
from StellaSoraMaa.policy import Action, _event_fallback
from StellaSoraMaa.perception import Snapshot, Token
from StellaSoraMaa.ledger import RunLedger


class OfflineReleaseTests(unittest.TestCase):
    def test_version_marks_offline_release(self):
        self.assertEqual(StellaSoraMaa.__version__, "1.11.1-offline")
        self.assertFalse((ROOT / "StellaSoraMaa" / ("deep" + "seek.py")).exists())

    def test_author_note_is_exact_original_txt(self):
        p = ROOT / "请先阅读-作者的话.txt"
        self.assertTrue(p.is_file())
        self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(),
                         "d50d80834509e560fcc69c50788fb8cf632f7b63782c0eb72b41fcb8803ed1c4")

    def test_options_have_no_online_service_fields(self):
        raw = tomllib.loads(DEFAULT_OPTIONS_FILE.read_text(encoding="utf-8"))
        run = raw["run"]
        self.assertEqual(len(run), 24)
        self.assertFalse([k for k in run if re.search(r"api|model|vision|key", k, re.I)])
        cfg = RunConfig.from_env()
        cfg_fields = {f.name for f in fields(RunConfig)}
        self.assertFalse([n for n in cfg_fields if re.search(r"(^|_)(api|key|model|vision)($|_)", n, re.I)])
        self.assertEqual(RunConfig.from_env(authority="5").authority, "冠冕附身的魔王")

    def test_shipped_python_and_toml_exclude_online_provider_references(self):
        # Build the audit pattern from fragments so this negative test does
        # not itself ship the provider names it checks for.
        forbidden = re.compile(
            "|".join([
                "deep" + "seek",
                r"api[_-](?:enabled|" + "key" + r"|model|base_url|max_calls)",
                "open" + "ai_api_" + "key",
                "chat/completions",
            ]),
            re.I,
        )
        paths = list((ROOT / "StellaSoraMaa").glob("*.py")) + list((ROOT / "tools").glob("*.py"))
        paths += [ROOT / "stella_sora_options.toml", ROOT / "README.md"]
        for p in paths:
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), f"online-provider residue in {p.relative_to(ROOT)}")

    def test_shipped_application_has_no_network_imports_or_calls(self):
        network_modules = {"socket", "ssl", "http", "urllib", "requests", "httpx"}
        for p in list((ROOT / "StellaSoraMaa").glob("*.py")) + [ROOT / "stella_sora_maa.py"]:
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [a.name.split(".")[0] for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [(node.module or "").split(".")[0]]
                else:
                    names = []
                self.assertFalse(set(names) & network_modules, f"network import in {p.name}: {names}")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, {"urlopen", "requests"}, f"network call in {p.name}")

    def test_unknown_event_returns_local_fallback_not_stop(self):
        text = "完全没见过的活动题第三项随便点"
        snap = Snapshot("unknown", "event_options", [Token(text,0.99,800,330,300,30)], text, title="陌生事件")
        led = RunLedger()
        a = _event_fallback(snap, [("第一项",315),("第二项",450),("第三项",590)], led)
        self.assertEqual(a.kind, "fallback")
        self.assertEqual(a.meta["fallback"]["kind"], "click")
        # Agent._apply_offline_fallback promotes this nested local action to
        # source="offline-fallback" immediately before it is executed.
        self.assertEqual(a.meta["fallback"]["source"], "local")

    def test_runtime_uses_project_local_data_folder(self):
        with tempfile.TemporaryDirectory() as td:
            paths = RunPaths.create(Path(td), evidence=False)
            self.assertEqual(paths.run_dir.parent, Path(td))
            self.assertTrue(paths.screenshots.is_dir())
            self.assertTrue(paths.events.parent.is_dir())

    def test_no_credentials_or_personal_artifacts_in_release_root(self):
        self.assertFalse((ROOT / ".env").exists())
        for d in (".git", ".work", "logs", "assets"):
            if d == ".git":
                continue
            self.assertFalse((ROOT / d).exists(), d)
        data = ROOT / "data"
        if data.exists():
            self.assertFalse([p for p in data.rglob("*") if p.is_file()],
                             "runtime-generated data must not be shipped")

class _FakeUser32:
    """Minimal stateful Win32 stand-in for the hidden-window state machine."""

    def __init__(self, *, iconic: bool, style: int = 0x100):
        self.iconic = iconic
        self.style = style
        self.calls: list[tuple] = []

    def IsWindow(self, hwnd):
        return True

    def IsIconic(self, hwnd):
        return self.iconic

    def GetWindowLongPtrW(self, hwnd, index):
        return self.style

    def SetWindowLongPtrW(self, hwnd, index, value):
        self.style = int(value) & 0xFFFFFFFF
        self.calls.append(("style", self.style))
        return self.style

    def SetLayeredWindowAttributes(self, hwnd, color, alpha, flags):
        self.calls.append(("alpha", alpha, flags))
        return 1

    def ShowWindow(self, hwnd, command):
        self.calls.append(("show", command))
        if command == 4:       # SW_SHOWNOACTIVATE
            self.iconic = False
        elif command == 6:     # SW_MINIMIZE
            self.iconic = True
        return True


class HiddenWindowSessionTests(unittest.TestCase):
    """Regression tests for the old per-operation restore/minimize flashing."""

    def tearDown(self):
        window_guard._sessions.clear()

    def test_minimized_window_is_made_invisible_once_and_stays_parked_across_ops(self):
        fake = _FakeUser32(iconic=True)
        with mock.patch.object(window_guard, "_user32", fake), mock.patch.object(window_guard.time, "sleep"):
            self.assertTrue(window_guard.begin_hidden_restore(198674))
            self.assertFalse(fake.iconic)
            self.assertEqual(fake.style, 0x100 | window_guard._WS_EX_LAYERED)
            self.assertFalse(fake.style & window_guard._WS_EX_TRANSPARENT)
            self.assertEqual(fake.calls, [("style", 0x80100), ("alpha", 0, 2), ("show", 4)])
            self.assertTrue(window_guard.hidden_session_active(198674))
            self.assertFalse(window_guard.looks_pseudo_minimized(198674))

            # Many screenshots/clicks/controller reconnects must be idempotent:
            # no second ShowWindow(restore or minimize), no style churn.
            before = list(fake.calls)
            for _ in range(60):
                self.assertTrue(window_guard.begin_hidden_restore(198674))
            self.assertEqual(fake.calls, before)
            self.assertFalse(fake.iconic)
            self.assertEqual(fake.style, 0x80100)

            # Only the final cleanup minimizes first and restores the original
            # extended style once the window is already back in its taskbar rect.
            self.assertTrue(window_guard.end_hidden_restore(198674))
            self.assertTrue(fake.iconic)
            self.assertEqual(fake.style, 0x100)
            self.assertEqual(fake.calls[-2:], [("show", 6), ("style", 0x100)])
            self.assertFalse(window_guard.hidden_session_active(198674))
            self.assertFalse(window_guard.end_hidden_restore(198674))

    def test_normally_visible_window_is_never_touched(self):
        fake = _FakeUser32(iconic=False)
        with mock.patch.object(window_guard, "_user32", fake):
            self.assertFalse(window_guard.begin_hidden_restore(198674))
            self.assertEqual(fake.calls, [])
            self.assertEqual(fake.style, 0x100)
            self.assertFalse(window_guard.end_hidden_restore(198674))
            self.assertEqual(fake.calls, [])

    def test_stale_old_pseudo_minimized_state_is_cleaned_without_click_through_bit(self):
        # Old releases / an old Maa controller could leave LAYERED|TRANSPARENT.
        fake = _FakeUser32(iconic=False, style=0x100 | 0x80000 | 0x20)
        with mock.patch.object(window_guard, "_user32", fake), mock.patch.object(window_guard.time, "sleep"):
            self.assertTrue(window_guard.looks_pseudo_minimized(198674))
            self.assertTrue(window_guard.begin_hidden_restore(198674))
            self.assertEqual(fake.style, 0x80100)
            self.assertEqual(fake.calls[:3], [("style", 0x80100), ("alpha", 0, 2), ("show", 4)])
            self.assertTrue(window_guard.end_hidden_restore(198674))
            self.assertEqual(fake.style, 0x100)
            self.assertTrue(fake.iconic)


if __name__ == "__main__":
    unittest.main()

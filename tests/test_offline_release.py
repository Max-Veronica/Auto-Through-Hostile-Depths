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
from StellaSoraMaa.perception import Snapshot, Token, _read_hud
from StellaSoraMaa.ledger import RunLedger
from StellaSoraMaa.startup import ensure_event_home
from tools import jbxz_vision


class OfflineReleaseTests(unittest.TestCase):
    def test_version_marks_offline_release(self):
        self.assertEqual(StellaSoraMaa.__version__, "1.11.3-offline")
        self.assertFalse((ROOT / "StellaSoraMaa" / ("deep" + "seek.py")).exists())

    def test_home_level_reads_adjacent_split_ocr_boxes(self):
        # Real v1.11.2 new-account home frame: OCR split the bottom-left HUD
        # into "Lv." and a separate nearby "6"; the old single-token regex
        # returned None for all 8 preflight turns. Also make sure the nearby
        # reward quantity is never mistaken for the player's level.
        tokens = [
            Token("调查等级", 0.998, 41, 612, 77, 27),
            Token("下一奖励", 0.997, 170, 613, 50, 17),
            Token("Lv.", 0.993, 39, 645, 64, 31),
            Token("6", 0.998, 100, 646, 22, 23),
            Token("15", 0.99, 185, 646, 24, 23),
        ]
        snap = Snapshot("live-home", "home", tokens, "")
        _read_hud(tokens, snap)
        self.assertEqual(snap.investigation_level, 6)
        self.assertFalse(snap.investigation_expandable)

        tokens_without_level = [
            Token("Lv.", 0.993, 39, 645, 30, 31),
            Token("15", 0.99, 185, 646, 24, 23),
        ]
        snap2 = Snapshot("live-home-no-level", "home", tokens_without_level, "")
        _read_hud(tokens_without_level, snap2)
        self.assertIsNone(snap2.investigation_level)

    def test_new_account_lobby_is_detected_without_art_text_or_player_identity(self):
        # Real new-account OCR: wallpaper/nickname changed and the stylized
        # "出发" was missed completely, while the two fixed toolbar rows read.
        labels = ("活动", "商城", "基金", "待办", "任务", "心链", "采购", "委托", "招票")
        tokens = [Token(label, 0.99, 40 + i * 100, 150 + (i % 2) * 140, 48, 26)
                  for i, label in enumerate(labels)]
        self.assertEqual(jbxz_vision.classify(tokens)[0], "main_lobby")

    def test_sortie_menu_is_detected_when_event_label_is_missed(self):
        labels = ("星塔探索", "悬赏试炼", "灾变防线", "联合讨伐", "猎影合围")
        tokens = [Token(label, 0.99, 680, 200 + i * 80, 130, 30)
                  for i, label in enumerate(labels)]
        self.assertEqual(jbxz_vision.classify(tokens)[0], "sortie_menu")

    def test_startup_navigates_new_account_lobby_to_event_home_after_transition_frame(self):
        # Legacy v1.11.1 returned unknown on the first frame because 出发 was
        # missing. Ensure we click through by layout, tolerate one transient
        # unknown after navigating, and never guess an unrelated screen click.
        lobby_tokens = [Token(t, 0.99, 100 + i * 70, 150, 48, 24) for i, t in enumerate(
            ("活动", "商城", "基金", "待办", "任务", "心链", "采购", "委托"))]
        sortie_tokens = [Token(t, 0.99, 930 + i * 10, 200 + i * 40, 100, 28) for i, t in enumerate(
            ("悬赏试炼", "灾变防线", "联合讨伐"))]
        screens = [
            Snapshot("lobby", "main_lobby", lobby_tokens, ""),
            Snapshot("sortie", "sortie_menu", sortie_tokens, ""),
            Snapshot("transition", "unknown", [], ""),
            Snapshot("home", "home", [], "", investigation_level=39, investigation_expandable=False),
        ]

        class Driver:
            def __init__(self):
                self.clicks: list[tuple[int, int]] = []
                self.i = 0

            def screenshot(self):
                self.i += 1
                return screens[self.i - 1] if self.i <= len(screens) else screens[-1]

            def click(self, x, y):
                self.clicks.append((x, y))

        driver, logs = Driver(), []
        result = ensure_event_home(driver, log=logs.append, analyze=lambda frame, **kw: frame, sleep=lambda _: None)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.state, {"level": 39, "expandable": False})
        self.assertTrue(result.navigated)
        self.assertEqual(driver.clicks, [(1154, 674), (966, 518)])
        self.assertTrue(any("等待重读" in x for x in result.trail))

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

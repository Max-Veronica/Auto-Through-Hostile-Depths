"""Sanity checks for the privacy-cleaned, fully offline release.

These tests never touch a game window and never access a network.
"""
from __future__ import annotations

import ast
from dataclasses import fields
import copy
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import tomllib
import types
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
from StellaSoraMaa.policy import Action, _event_fallback, decide
from StellaSoraMaa.perception import Snapshot, Token, _read_hud, normalize_frame
from StellaSoraMaa.ledger import RunLedger
from StellaSoraMaa.learning import BUNDLED_EXPERIENCE, LearningStore, scene_signature
from StellaSoraMaa.startup import ensure_event_home
from tools import jbxz_vision


class OfflineReleaseTests(unittest.TestCase):
    def test_version_marks_offline_release(self):
        self.assertEqual(StellaSoraMaa.__version__, "1.13.1-offline")
        self.assertFalse((ROOT / "StellaSoraMaa" / ("deep" + "seek.py")).exists())

    def test_nearby_capture_width_is_padded_and_general_sizes_are_normalized(self):
        # A real v1.11.6 capture was 1279×720 on the same 1280×720 game UI.
        # The old strict check made every board/bench look empty; only the
        # frame transport size is normalized here, never the policy thresholds.
        import numpy as np

        raw = np.zeros((720, 1279, 3), dtype=np.uint8)
        raw[:, -1, :] = 177
        got = normalize_frame(raw)
        self.assertEqual(got.shape, (720, 1280, 3))
        self.assertEqual(int(got[0, 1278, 0]), 177)
        self.assertEqual(int(got[719, 1279, 0]), 177)
        self.assertTrue(np.array_equal(got[:, :1279, :], raw))
        already = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.assertIs(normalize_frame(already), already)
        # Real 16:9 windowed captures smaller than 1600x900 (640x360 here)
        # are real game frames and must still arrive at the canonical canvas.
        other = np.full((360, 640, 3), 77, dtype=np.uint8)
        scaled = normalize_frame(other)
        self.assertEqual(scaled.shape, (720, 1280, 3))
        self.assertTrue(bool((scaled == 77).all()))
        # Tiny synthetic captures are intentionally left untouched so broken
        # transports cannot be stretched into fake game content.
        tiny = np.zeros((2, 2, 3), dtype=np.uint8)
        self.assertIs(normalize_frame(tiny), tiny)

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
        paths += [ROOT / "stella_sora_options.toml", ROOT / "README.md", BUNDLED_EXPERIENCE]
        for p in paths:
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(forbidden.search(text), f"online-provider residue in {p.relative_to(ROOT)}")

    def test_offline_seed_restores_verified_exploration_rules_only(self):
        # v1.11.0 shipped a clean policy but lost the runtime-learned decisions
        # from the earlier best runs. The package now carries only positive
        # progression choices, relabelled as local offline experience.
        data = json.loads(BUNDLED_EXPERIENCE.read_text(encoding="utf-8"))
        rules = data["rules"]
        self.assertEqual(len(rules), 63)
        self.assertEqual(data.get("runs", []), [])
        self.assertEqual(data.get("milestones", []), [])
        self.assertTrue(all(r["source"] == "local-confirmed" for r in rules))
        self.assertTrue(all(r["action"]["kind"] == "click" and r["success_count"] > 0 for r in rules))
        self.assertTrue(all(r["screen"] == "event_options" for r in rules))
        labels = {r["action"]["label"] for r in rules}
        for wanted in (
            "利息扩容", "厚积薄发", "启动资金", "命运赌约", "危阵重组", "魔物生态学说",
            "说一句真话，再说一句假话", "填写行动补助申请", "申请追加行动补助",
        ):
            self.assertIn(wanted, labels)
        for removed in ("购买倾家荡产大礼包。", "投币购买别致体验", "续探索", "模型建议等待",
                        "确认探索", "选择扑通", "我来了"):
            self.assertNotIn(removed, labels)
        raw = BUNDLED_EXPERIENCE.read_text(encoding="utf-8")
        forbidden = re.compile(
            "|".join(["deep" + "seek", "api_" + "key", "authorization", "bearer", r"https?://", "admi" + "nistrator", r"\buid\b"]),
            re.I,
        )
        self.assertIsNone(forbidden.search(raw))

    def test_learning_store_loads_bundled_experience_when_no_runtime_history_exists(self):
        with tempfile.TemporaryDirectory() as td:
            store = LearningStore(Path(td) / "no-history-yet.json", Path(td) / "experience.md")
            self.assertTrue(store.enabled)
            self.assertEqual(len(store.data["rules"]), 63)
            best = next(r for r in store.data["rules"] if r["action"]["label"] == "魔物生态学说" and r["success_count"] == 19)
            snap = Snapshot("replay", "event_options", [], "")
            with mock.patch("StellaSoraMaa.learning.scene_signature", return_value=best["signature"]):
                action = store.suggest(snap)
            self.assertIsNotNone(action)
            self.assertEqual(action.label, "魔物生态学说")
            self.assertEqual(action.source, "learned-rule")
            self.assertEqual((action.x, action.y), (984, 262))

    def test_unknown_screen_coordinates_are_never_learned_or_reused(self):
        """Regression for v1.11.7: generic unknown layouts must not become clicks."""
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "rules.json"
            raw = json.loads(BUNDLED_EXPERIENCE.read_text(encoding="utf-8"))
            unknown = {
                "signature": "6ddaccc3d03a6ffd", "screen": "unknown", "title": None,
                "action": {"kind": "click", "label": "确认探索", "reason": "stale",
                           "x": 796, "y": 508, "duration_ms": 700, "seconds": 1.4, "expect": ""},
                "source": "local-confirmed", "success_count": 99, "fail_count": 0,
            }
            good = copy.deepcopy(raw["rules"][0])
            path.write_text(json.dumps({"version": 2, "rules": [good, unknown]}), encoding="utf-8")
            store = LearningStore(path, Path(td) / "experience.md")
            self.assertEqual([r["screen"] for r in store.data["rules"]], ["event_options"])
            snap = Snapshot("comic", "unknown", [], "水温测试温泉是不是太烫了")
            # Even if an old runtime file somehow held a matching unknown hash,
            # the guard refuses it before any coordinate can be returned.
            store.data["rules"].append(unknown)
            with mock.patch("StellaSoraMaa.learning.scene_signature", return_value=unknown["signature"]):
                self.assertIsNone(store.suggest(snap))
            fresh = Snapshot("shop-like-unknown", "unknown", [], "")
            with mock.patch("StellaSoraMaa.learning.scene_signature", return_value=good["signature"]):
                self.assertIsNone(store.suggest(fresh))
            # And unknown screens are never queued for promotion.
            store.data["rules"] = []
            store.remember_candidate(snap, Action("click", "bad", "bad", x=796, y=508, seconds=1.4), "1-4")
            self.assertEqual(store.pending, [])

    def test_underfilled_confirmation_is_recognized_and_confirm_button_is_clicked(self):
        """Real v0.8 run evidence 0009_unknown.png OCR: continue triggered an underfilled-team dialog.

        The previous offline build had no handler and waited until unknown_stuck.
        The confirmation body also contains the substring '确认'; the policy must
        pick the dedicated button token at (796, 508), never the question text.
        """
        tokens = [
            Token("提示", 0.99, 361, 162, 50, 30),
            Token("出战人数未满，是否确认探索", 0.99, 487, 334, 308, 26),
            Token("Esc", 0.99, 418, 500, 28, 18),
            Token("取消", 0.99, 488, 494, 54, 28),
            Token("Space", 0.99, 689, 498, 49, 21),
            Token("确认", 0.99, 769, 494, 54, 28),
            Token("UID:100369058", 0.99, 30, 699, 110, 20),
        ]
        screen, hits = jbxz_vision.classify(tokens)
        self.assertEqual(screen, "underfilled_confirm")
        self.assertIn("人数未满确认", hits)
        text = "".join(t.text for t in tokens)
        snap = Snapshot("real-underfilled-confirm", screen, tokens, text)
        action = decide(snap, RunLedger(), RunConfig())
        self.assertEqual(action.kind, "click")
        self.assertEqual((action.x, action.y), (796, 508))
        self.assertIn("确认", action.label)
        self.assertEqual(action.source, "local")

    def test_underfilled_confirmation_variants_and_negative_cases(self):
        body = Token("出战人数未满，是否确认探索", .99, 487, 334, 308, 26)
        # Minor OCR dropouts still identify this modal when two strong phrases remain.
        self.assertEqual(jbxz_vision.classify([body, Token("取消", .99, 488, 494, 54, 28)])[0], "underfilled_confirm")
        self.assertEqual(jbxz_vision.classify([body, Token("人数未满", .99, 300, 200, 100, 25), Token("是否确认探索", .99, 500, 200, 120, 25)])[0], "underfilled_confirm")
        for tokens in ([Token("提示", .99, 361, 162, 50, 30), Token("是否确认探索", .99, 487, 334, 200, 26)],
                       [Token("人数未满", .99, 300, 200, 100, 25), Token("商店", .99, 500, 200, 100, 25)],
                       [Token("新手提示：可以不带满成员出战", .99, 300, 334, 350, 26), Token("取消", .99, 488, 494, 54, 28), Token("确认", .99, 769, 494, 54, 28)]):
            self.assertNotEqual(jbxz_vision.classify(tokens)[0], "underfilled_confirm")
        # If OCR misses the button label, use the calibrated safe confirm centre.
        snap = Snapshot("underfilled-no-button", "underfilled_confirm", [body], body.text)
        action = decide(snap, RunLedger(), RunConfig())
        self.assertEqual(action.kind, "click")
        self.assertEqual((action.x, action.y), (796, 508))
        self.assertNotIn("取消", action.reason.split("，")[0])

    def test_resume_confirmation_resumes_in_progress_investigation_without_abandoning(self):
        """Real v1.13.0 smoke-run evidence 0001_unknown.png OCR after click 调查开始."""
        tokens = [
            Token("提示", .999, 348, 162, 52, 30),
            Token("X", .718, 921, 164, 26, 26),
            Token("当前具有进行中的深度调查，是否继续调查？", .996, 426, 323, 421, 25),
            Token("放弃", .994, 476, 493, 49, 29),
            Token("继续调查", .997, 738, 494, 86, 26),
            Token("UID:100369058", .984, 30, 699, 110, 20),
        ]
        screen, hits = jbxz_vision.classify(tokens)
        self.assertEqual(screen, "resume_confirm")
        self.assertIn("进行中的调查确认", hits)
        snap = Snapshot("real-resume-confirm", screen, tokens, "".join(t.text for t in tokens))
        a = decide(snap, RunLedger(), RunConfig())
        self.assertEqual(a.kind, "click")
        self.assertEqual((a.x, a.y), (781, 507))
        self.assertEqual(a.label, "继续已有调查")
        # Never click the question body or red 放弃 option.
        self.assertNotEqual((a.x, a.y), (500, 508))
        # Button text absent: calibrated non-destructive continue fallback.
        snap2 = Snapshot("resume-no-button", "resume_confirm", [tokens[2]], tokens[2].text)
        a2 = decide(snap2, RunLedger(), RunConfig())
        self.assertEqual((a2.x, a2.y), (781, 507))
        self.assertEqual(jbxz_vision.classify([Token("是否继续调查", .99, 400, 330, 200, 25)])[0], "unknown")

    def test_final_failure_settlement_clicks_end_investigation(self):
        tokens = [
            Token("终盘失败", .99, 547, 101, 183, 56),
            Token("行动表现", .99, 471, 374, 72, 24),
            Token("超限战绩", .99, 470, 433, 73, 24),
            Token("结束调查", .99, 598, 647, 86, 27),
        ]
        screen, _ = jbxz_vision.classify(tokens)
        self.assertEqual(screen, "final_score")
        snap = Snapshot("abandoned-result", screen, tokens, "".join(t.text for t in tokens))
        a = decide(snap, RunLedger(), RunConfig())
        self.assertEqual(a.kind, "click")
        self.assertEqual(a.label, "结束调查")
        self.assertEqual((a.x, a.y), (641, 660))

    def test_agent_patiently_waits_on_unknown_comic_and_never_clicks(self):
        """Simulate the real v1.11.7 three-second opening comic; no guard_stop at frame 5."""
        import numpy as np
        from StellaSoraMaa import agent as agent_mod
        from StellaSoraMaa.agent import AutomationAgent

        class TrapLearning:
            enabled = True
            def __init__(self): self.calls = 0
            def suggest(self, snap):
                self.calls += 1
                return Action("click", "确认探索", "stale unknown rule", source="learned-rule",
                              x=796, y=508, seconds=1.4)
            def confirm_if_passed(self, led): return []
            def remember_candidate(self, *a): raise AssertionError("unknown must not be promoted")
            def record_run(self, **kw): pass

        class Driver:
            def __init__(self): self.clicks = []; self.shots = 0
            def screenshot(self): self.shots += 1; return np.zeros((720, 1280, 3), dtype=np.uint8)
            def click(self, x, y): self.clicks.append((x, y)); return True
            def drag(self, *a): return False

        snap = Snapshot("comic", "unknown", [
            Token("水温测试", 0.99, 600, 150, 220, 34),
            Token("温泉是不是有点太烫了", 0.99, 780, 330, 300, 30),
        ], "水温测试温泉是不是有点太烫了")
        with tempfile.TemporaryDirectory() as td:
            learning, driver = TrapLearning(), Driver()
            cfg = RunConfig(max_steps=45, target_depth=2, fast=True)
            paths = RunPaths.create(Path(td), evidence=False)
            runner = AutomationAgent(driver, cfg, paths, log=lambda s: None, learning=learning)
            with mock.patch.object(agent_mod, "analyze_frame", return_value=snap), \
                 mock.patch.object(agent_mod, "sleep_seconds", lambda _: None):
                result = runner.run()
            self.assertEqual(result.code, "unknown_stuck")
            self.assertEqual(driver.clicks, [])
            self.assertEqual(learning.calls, 0)
            # The 40th unknown frame ends safely before issuing an input.
            self.assertEqual(result.steps, 39)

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
        self.rect = [121, 53, 1415, 811]
        self.calls: list[tuple] = []
        self.foreground = 0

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
        self.alpha = alpha
        return 1

    def GetForegroundWindow(self):
        return self.foreground

    def GetWindowRect(self, hwnd, ptr):
        r = ptr._obj
        r.left, r.top, r.right, r.bottom = self.rect
        return True

    def GetWindowPlacement(self, hwnd, ptr):
        p = ptr._obj
        p.showCmd = 7 if self.iconic else 1
        p.rcNormalPosition.left, p.rcNormalPosition.top, p.rcNormalPosition.right, p.rcNormalPosition.bottom = self.rect
        return True

    def SetWindowPlacement(self, hwnd, ptr):
        p = ptr._obj
        self.rect = [p.rcNormalPosition.left, p.rcNormalPosition.top,
                     p.rcNormalPosition.right, p.rcNormalPosition.bottom]
        self.calls.append(("placement", list(self.rect), p.showCmd))
        return True

    def GetSystemMetrics(self, index):
        return 1536 if index == 0 else 864

    def SetWindowPos(self, hwnd, insert_after, x, y, width, height, flags):
        self.rect = [x, y, x + width, y + height]
        self.calls.append(("position", list(self.rect), flags))
        return True

    def ShowWindow(self, hwnd, command):
        self.calls.append(("show", command))
        if command == 4:       # SW_SHOWNOACTIVATE
            self.iconic = False
        elif command == 6:     # SW_MINIMIZE
            self.iconic = True
        return True


class HiddenWindowSessionTests(unittest.TestCase):
    """Regression tests for invisible, operation-scoped taskbar recovery."""

    def tearDown(self):
        window_guard._sessions.clear()

    def test_minimized_window_hidden_only_for_one_operation_and_returns_clean(self):
        fake = _FakeUser32(iconic=True)
        with mock.patch.object(window_guard, "_user32", fake), mock.patch.object(window_guard.time, "sleep"):
            self.assertTrue(window_guard.begin_hidden_restore(198674))
            self.assertFalse(fake.iconic)
            self.assertEqual(fake.style, 0x100 | window_guard._WS_EX_LAYERED)
            self.assertFalse(fake.style & window_guard._WS_EX_TRANSPARENT)
            self.assertEqual(fake.calls, [("style", 0x80100), ("alpha", 0, 2), ("show", 4)])
            self.assertTrue(window_guard.hidden_session_active(198674))
            self.assertFalse(window_guard.looks_pseudo_minimized(198674))

            # Re-entering during the same operation is idempotent.
            before = list(fake.calls)
            for _ in range(60):
                self.assertTrue(window_guard.begin_hidden_restore(198674))
            self.assertEqual(fake.calls, before)
            self.assertFalse(fake.iconic)
            self.assertEqual(fake.style, 0x80100)

            # End of the operation restores a genuinely iconic, non-layered
            # window. This is what makes the taskbar entry clickable again.
            self.assertTrue(window_guard.end_hidden_restore(198674))
            self.assertTrue(fake.iconic)
            self.assertEqual(fake.style, 0x100)
            self.assertEqual(fake.calls[-2:], [("show", 6), ("style", 0x100)])
            self.assertFalse(window_guard.hidden_session_active(198674))
            self.assertFalse(window_guard.end_hidden_restore(198674))
            # The next operation gets a fresh invisible pair, not a persistent
            # stand-in. Long-running automation therefore works identically.
            fake.calls.clear()
            self.assertTrue(window_guard.begin_hidden_restore(198674))
            self.assertTrue(window_guard.end_hidden_restore(198674))
            self.assertEqual([c[0] for c in fake.calls], ["style", "alpha", "show", "show", "style"])
            self.assertEqual(fake.style, 0x100)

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
            self.assertEqual(fake.calls[:4], [("show", 6), ("style", 0x80100), ("alpha", 0, 2), ("show", 4)])
            self.assertTrue(window_guard.end_hidden_restore(198674))
            self.assertEqual(fake.style, 0x100)
            self.assertTrue(fake.iconic)

    def test_legacy_iconic_layered_window_is_healed_by_startup_repair(self):
        # v1.11.3 could leave WS_EX_LAYERED on a genuinely minimized xtlr
        # after an interrupted run. Taskbar clicks then showed nothing.
        fake = _FakeUser32(iconic=True, style=0x80100)
        with mock.patch.object(window_guard, "_user32", fake), mock.patch.object(window_guard.time, "sleep"):
            self.assertTrue(window_guard.repair_stale_overlay(198674))
            self.assertTrue(fake.iconic)
            self.assertEqual(fake.style, 0x100)
            # Idempotent: normal windows are never touched a second time.
            fake.calls.clear()
            self.assertFalse(window_guard.repair_stale_overlay(198674))
            self.assertEqual(fake.calls, [])

    def test_legacy_ghost_window_is_revealed_if_user_already_clicked_it(self):
        fake = _FakeUser32(iconic=False, style=0x80100)
        fake.foreground = 198674
        with mock.patch.object(window_guard, "_user32", fake):
            self.assertTrue(window_guard.repair_stale_overlay(198674))
            self.assertFalse(fake.iconic)
            self.assertEqual(fake.alpha, 255)
            self.assertEqual(fake.style, 0x100)

    def test_user_activation_during_operation_releases_window_visibly_not_minimized(self):
        fake = _FakeUser32(iconic=True)
        with mock.patch.object(window_guard, "_user32", fake), mock.patch.object(window_guard.time, "sleep"):
            self.assertTrue(window_guard.begin_hidden_restore(198674))
            fake.foreground = 198674  # taskbar click / activation while op active
            self.assertFalse(window_guard.end_hidden_restore(198674))
            self.assertFalse(fake.iconic)
            self.assertEqual(fake.alpha, 255)
            self.assertEqual(fake.style, 0x100)
            self.assertEqual(fake.calls[-2:], [("alpha", 255, 2), ("style", 0x100)])
            self.assertFalse(window_guard.hidden_session_active(198674))

    def test_titlebar_only_window_is_repaired_to_playable_bounds(self):
        # Actual v1.11.4 regression: normal rect collapsed to 159x38 with a
        # zero-height client. Starting the fixed version must heal it.
        fake = _FakeUser32(iconic=False)
        fake.rect = [-6, 0, 153, 38]
        with mock.patch.object(window_guard, "_user32", fake):
            self.assertTrue(window_guard.repair_window_geometry(198674))
            self.assertEqual(fake.rect, [121, 53, 1415, 811])
            self.assertTrue(any(c[0] == "position" for c in fake.calls))
            fake.calls.clear()
            self.assertFalse(window_guard.repair_window_geometry(198674))
            self.assertEqual(fake.calls, [])

    def test_tiny_saved_restore_rect_is_fixed_while_still_iconic(self):
        fake = _FakeUser32(iconic=True)
        fake.rect = [-6, 0, 153, 38]
        with mock.patch.object(window_guard, "_user32", fake):
            self.assertTrue(window_guard._ensure_iconic_placement(198674))
            self.assertEqual(fake.rect, [121, 53, 1415, 811])
            self.assertEqual(fake.calls[-1][2], 7)


class DriverOperationScopeTests(unittest.TestCase):
    """Each call restores the taskbar entry but keeps one controller connected."""

    class _Job:
        succeeded = True

        def wait(self):
            return None

        def get(self):
            import numpy as np
            return np.zeros((2, 2, 3), dtype=np.uint8)

    def _driver(self):
        from StellaSoraMaa.driver import MaaBackgroundDriver
        d = object.__new__(MaaBackgroundDriver)
        d._driver = None
        d._ops = 0
        d.reconnect_every = 100
        d.hwnd = 198674
        d._refresh_hwnd = lambda: 198674
        created = []

        class Underlying:
            def __init__(self):
                self.released = False
                self.hwnd = 198674
                self.ctrl = mock.Mock()
                self.ctrl.post_screencap.return_value = self._job()
                self.ctrl.post_click.return_value = self._job()
                self.ctrl.post_swipe.return_value = self._job()

            def _job(self):
                return DriverOperationScopeTests._Job()

            def release(self):
                self.released = True

        def make():
            u = Underlying()
            created.append(u)
            return u

        d._new_driver = make
        return d, created

    def test_screenshot_and_click_restore_window_each_call_and_reuse_controller(self):
        d, created = self._driver()
        with mock.patch.object(window_guard, "looks_pseudo_minimized", return_value=False), \
             mock.patch.object(window_guard, "begin_hidden_restore", return_value=True) as begin, \
             mock.patch.object(window_guard, "end_hidden_restore", return_value=True) as end:
            for _ in range(7):
                frame = d.screenshot()
                self.assertEqual(frame.shape, (2, 2, 3))
            for _ in range(7):
                self.assertTrue(d.click(100, 200))
            self.assertEqual(begin.call_count, 14)
            self.assertEqual(end.call_count, 14)
            # Recreating FramePool on every action made capture unstable when
            # the window was minimized again; keep the controller connected.
            self.assertEqual(len(created), 1)
            self.assertFalse(created[0].released)
            self.assertIs(d._driver, created[0])
            self.assertEqual(d._ops, 14)

    def test_exception_still_releases_controller_and_ends_hidden_state(self):
        d, _ = self._driver()

        def make():
            raise RuntimeError("controller setup failed")

        d._new_driver = make
        with mock.patch.object(window_guard, "looks_pseudo_minimized", return_value=False), \
             mock.patch.object(window_guard, "begin_hidden_restore", return_value=True), \
             mock.patch.object(window_guard, "end_hidden_restore", return_value=True) as end:
            with self.assertRaises(RuntimeError):
                d.screenshot()
            self.assertEqual(end.call_count, 1)
            self.assertIsNone(d._driver)


class ConfigurableWindowTitleTests(unittest.TestCase):
    """One configured title must flow through preflight and every Maa operation."""

    def test_toml_custom_title_wins_over_builtin_default(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "options.toml"
            p.write_text('[run]\nwindow_title = "xtlr_bilibili"\n', encoding="utf-8")
            cfg = RunConfig.from_env(options_path=p)
            self.assertEqual(cfg.window_title, "xtlr_bilibili")
            self.assertEqual(cfg.public_dict()["window_title"], "xtlr_bilibili")

    def test_background_driver_forwards_custom_title_to_preflight_and_controller_factory(self):
        from StellaSoraMaa.driver import MaaBackgroundDriver
        fake = types.ModuleType("bg_driver")
        calls = []

        def find_window(title):
            calls.append(("find", title))
            return 0xB11B11

        class FakeUnderlying:
            def __init__(self, **kwargs):
                calls.append(("Driver", kwargs))
                self.hwnd = 0xB11B11

        fake.find_window = find_window
        fake.Driver = FakeUnderlying
        d = object.__new__(MaaBackgroundDriver)
        d.window_title = "xtlr_bilibili"
        d._driver = None
        d._ops = 0
        d.reconnect_every = 6
        d.hwnd = 0
        with mock.patch.dict(sys.modules, {"bg_driver": fake}):
            self.assertEqual(d._refresh_hwnd(), 0xB11B11)
            self.assertEqual(d.hwnd, 0xB11B11)
            created = d._new_driver()
            self.assertIsInstance(created, FakeUnderlying)
            self.assertEqual(created.hwnd, 0xB11B11)
        self.assertEqual(calls[0], ("find", "xtlr_bilibili"))
        self.assertEqual(calls[1], ("Driver", {"manage_window": False, "window_title": "xtlr_bilibili"}))

    def test_underlying_driver_queries_configured_title_and_reports_it(self):
        tools = str(ROOT / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import bg_driver
        with mock.patch.object(bg_driver, "find_window", return_value=0) as lookup:
            with self.assertRaisesRegex(RuntimeError, "xtlr_bilibili"):
                bg_driver.Driver(manage_window=False, window_title="xtlr_bilibili")
            lookup.assert_called_once_with("xtlr_bilibili")
        with mock.patch.object(bg_driver, "find_window", return_value=0xB11B11) as lookup:
            # Stop after the successful lookup and title binding: constructing
            # the real native controller is outside these pure unit tests.
            with mock.patch.object(bg_driver, "Win32Controller", side_effect=RuntimeError("stop after bind")):
                with self.assertRaisesRegex(RuntimeError, "stop after bind"):
                    bg_driver.Driver(manage_window=False, window_title="xtlr_bilibili")
            lookup.assert_called_once_with("xtlr_bilibili")


class UniversalWindowGeometryTests(unittest.TestCase):
    """Any windowed Maa aspect is normalized in memory and input maps back."""

    @staticmethod
    def _scene():
        import numpy as np
        rng = np.random.default_rng(20261227)
        return rng.integers(20, 240, size=(720, 1280, 3), dtype=np.uint8)

    def test_whole_frame_is_resampled_without_cropping_overlaid_hud(self):
        import cv2
        import numpy as np
        from StellaSoraMaa.frame_geometry import FrameGeometry

        for width, height in ((1227, 720), (959, 720), (1826, 720), (640, 360)):
            with self.subTest(native=(width, height)):
                raw = cv2.resize(self._scene(), (width, height), interpolation=cv2.INTER_AREA)
                # A bright control on an otherwise dark top margin must survive.
                raw[:25] = 0
                raw[8:18, 15:min(110, width)] = 230
                g = FrameGeometry.from_frame(raw)
                self.assertEqual(g.mode, "fit")
                got = g.normalize(raw)
                self.assertEqual(got.shape, (720, 1280, 3))
                self.assertGreater(float(got[:25].mean()), 0.0)
                self.assertGreater(int(got[10:20].max()), 150)
                for point in ((0, 0), (75, 42), (1145, 650), (1279, 719)):
                    native = g.to_capture(*point)
                    self.assertGreaterEqual(native[0], 0)
                    self.assertLess(native[0], width)
                    self.assertGreaterEqual(native[1], 0)
                    self.assertLess(native[1], height)
                    back = g.to_canonical(*native)
                    tol_x = max(1, int(np.ceil(1280 / width)))
                    tol_y = max(1, int(np.ceil(720 / height)))
                    self.assertLessEqual(abs(back[0] - point[0]), tol_x)
                    self.assertLessEqual(abs(back[1] - point[1]), tol_y)
        near = np.full((720, 1279, 3), 88, dtype=np.uint8)
        ng = FrameGeometry.from_frame(near)
        self.assertEqual(ng.mode, "pad")
        self.assertEqual(ng.to_capture(1145, 650), (1145, 650))

    def test_production_driver_normalizes_frames_and_maps_click_drag_back(self):
        import cv2
        from StellaSoraMaa.driver import MaaBackgroundDriver
        from StellaSoraMaa.frame_geometry import FrameGeometry

        raw = cv2.resize(self._scene(), (959, 720), interpolation=cv2.INTER_AREA)
        geometry = FrameGeometry.from_frame(raw)

        class Job:
            succeeded = True

            def wait(self):
                return None

            def get(self):
                return raw

        class Underlying:
            hwnd = 0x1234

            def __init__(self):
                self.released = False
                self.ctrl = mock.Mock()
                self.ctrl.post_screencap.return_value = Job()
                self.ctrl.post_click.return_value = Job()
                self.ctrl.post_swipe.return_value = Job()

            def release(self):
                self.released = True

        underlying = Underlying()
        d = object.__new__(MaaBackgroundDriver)
        d.window_title = "xtlr"
        d._driver = None
        d._ops = 0
        d.reconnect_every = 100
        d.hwnd = 0x1234
        d._frame_geometry = None
        d._refresh_hwnd = lambda: 0x1234
        d._new_driver = lambda: underlying
        with mock.patch.object(window_guard, "looks_pseudo_minimized", return_value=False), \
             mock.patch.object(window_guard, "begin_hidden_restore", return_value=True), \
             mock.patch.object(window_guard, "end_hidden_restore", return_value=True):
            shot = d.screenshot()
            self.assertEqual(shot.shape, (720, 1280, 3))
            self.assertTrue(d.click(1145, 650))
            underlying.ctrl.post_click.assert_called_once_with(*geometry.to_capture(1145, 650))
            self.assertTrue(d.drag(300, 500, 900, 200, 800))
            underlying.ctrl.post_swipe.assert_called_once_with(
                *geometry.to_capture(300, 500), *geometry.to_capture(900, 200), 800)

    def test_manual_tools_driver_saves_normalized_shot_and_maps_inputs(self):
        import cv2
        import numpy as np
        from StellaSoraMaa.frame_geometry import FrameGeometry
        tools = str(ROOT / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import bg_driver

        raw = cv2.resize(self._scene(), (1227, 720), interpolation=cv2.INTER_AREA)
        geometry = FrameGeometry.from_frame(raw)

        class Job:
            succeeded = True

            def wait(self):
                return None

            def get(self):
                return raw

        d = object.__new__(bg_driver.Driver)
        d.hwnd = 0x1234
        d._manage_window = False
        d._frame_geometry = None
        d.ctrl = mock.Mock()
        d.ctrl.post_screencap.return_value = Job()
        d.ctrl.post_click.return_value = Job()
        d.ctrl.post_swipe.return_value = Job()
        with tempfile.TemporaryDirectory() as td, mock.patch.object(bg_driver, "WORK", Path(td)):
            d.shot("test")
            saved = np.load(Path(td) / "test.npy")
            self.assertEqual(saved.shape, (720, 1280, 3))
            d.click(1145, 650)
            d.ctrl.post_click.assert_called_once_with(*geometry.to_capture(1145, 650))
            d.drag(300, 500, 900, 200, 700)
            d.ctrl.post_swipe.assert_called_once_with(
                *geometry.to_capture(300, 500), *geometry.to_capture(900, 200), 700)


if __name__ == "__main__":
    unittest.main()

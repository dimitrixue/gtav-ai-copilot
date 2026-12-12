"""Offline tests for window detection (Legacy & Enhanced), hotkeys, HUD hiding, and question popup."""

from __future__ import annotations

import base64
from dataclasses import replace
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from tkinter import Tk
import unittest
from unittest.mock import patch

COPILOT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COPILOT_ROOT))
sys.path.insert(0, str(COPILOT_ROOT / "copilot_app"))

from capture_and_telemetry import capture_gta_window  # noqa: E402
from hotkeys import (  # noqa: E402
    CopilotSettings,
    HotkeyDispatcher,
    MOD_ALT,
    NUMPAD1_SCAN_CODE,
    NUMPAD2_SCAN_CODE,
    NUMBER_ROW_2_SCAN_CODE,
    RI_KEY_BREAK,
    RI_KEY_E0,
    load_settings,
    parse_hotkey,
    save_settings,
)
import overlay_copilot  # noqa: E402
from overlay_copilot import Overlay, load_local_env  # noqa: E402
from win32_utils import (  # noqa: E402
    SingleInstanceLock,
    WindowCandidate,
    clamp_window_geometry,
    find_gta_window,
    get_foreground_gta_window,
)


class TestWindowDetectionAndCapture(unittest.TestCase):
    def test_legacy_and_enhanced_detection_and_browser_rejection(self) -> None:
        legacy_win = WindowCandidate(
            hwnd=101,
            pid=1001,
            process_name="GTA5.exe",
            title="Grand Theft Auto V",
            class_name="grcWindow",
            window_rect=(0, 0, 1920, 1080),
            client_rect=(0, 0, 1920, 1080),
            is_foreground=True,
        )
        enhanced_win = WindowCandidate(
            hwnd=202,
            pid=2002,
            process_name="GTA5_Enhanced.exe",
            title="Grand Theft Auto V Enhanced",
            class_name="grcWindow",
            window_rect=(0, 0, 2560, 1440),
            client_rect=(0, 0, 2560, 1440),
            is_foreground=True,
        )
        launcher_win = WindowCandidate(
            hwnd=303,
            pid=3003,
            process_name="PlayGTAV.exe",
            title="Grand Theft Auto V",
            class_name="Qt5QWindowIcon",
            window_rect=(100, 100, 900, 700),
            client_rect=(100, 100, 900, 700),
            is_foreground=True,
        )
        browser_win = WindowCandidate(
            hwnd=404,
            pid=4004,
            process_name="chrome.exe",
            title="Grand Theft Auto V Enhanced - Google Chrome",
            class_name="Chrome_WidgetWin_1",
            window_rect=(0, 0, 1920, 1080),
            client_rect=(0, 0, 1920, 1080),
            is_foreground=True,
        )
        minimized_enhanced = WindowCandidate(
            hwnd=505,
            pid=5005,
            process_name="GTA5_Enhanced.exe",
            title="Grand Theft Auto V Enhanced",
            class_name="grcWindow",
            window_rect=(0, 0, 1920, 1080),
            client_rect=(0, 0, 1920, 1080),
            minimized=True,
            is_foreground=False,
        )

        # Rejects launcher, browser, and minimized windows
        self.assertIsNone(find_gta_window(candidates_provider=lambda: [launcher_win, browser_win, minimized_enhanced]))

        # Recognizes Legacy
        res_leg = get_foreground_gta_window(candidates_provider=lambda: [browser_win, legacy_win])
        self.assertIsNotNone(res_leg)
        self.assertEqual(res_leg.edition, "legacy")
        self.assertEqual(res_leg.hwnd, 101)

        # Recognizes Enhanced even alongside launcher/browser
        res_enh = get_foreground_gta_window(candidates_provider=lambda: [launcher_win, browser_win, enhanced_win])
        self.assertIsNotNone(res_enh)
        self.assertEqual(res_enh.edition, "enhanced")
        self.assertEqual(res_enh.hwnd, 202)

    def test_capture_targets_only_confirmed_gta_window_and_refuses_desktop_by_default(self) -> None:
        # No GTA window -> must refuse whole desktop upload by default
        res_none = capture_gta_window(allow_desktop_fallback=False, window_finder=lambda: None)
        self.assertFalse(res_none.ok)
        self.assertEqual(res_none.source, "no_gta_window")

        # Valid Enhanced window -> grabs only its client rect
        from PIL import Image

        enh = find_gta_window(
            candidates_provider=lambda: [
                WindowCandidate(
                    hwnd=777,
                    pid=7770,
                    process_name="GTA5_Enhanced.exe",
                    title="Grand Theft Auto V Enhanced",
                    class_name="grcWindow",
                    window_rect=(100, 50, 1380, 770),
                    client_rect=(100, 50, 1380, 770),
                    is_foreground=True,
                )
            ]
        )
        grabbed_regions: list[dict] = []

        def fake_grab(region: dict) -> Image.Image:
            grabbed_regions.append(region)
            return Image.new("RGB", (region["width"], region["height"]), (30, 80, 120))

        res_ok = capture_gta_window(
            window_finder=lambda: enh,
            grab_region_fn=fake_grab,
        )
        self.assertTrue(res_ok.ok)
        self.assertEqual(res_ok.edition, "enhanced")
        self.assertEqual(res_ok.source, "gta_window")
        self.assertEqual(len(grabbed_regions), 1)
        self.assertEqual(grabbed_regions[0], {"left": 100, "top": 50, "width": 1280, "height": 720})

        res_background = capture_gta_window(
            window_finder=lambda: replace(enh, is_foreground=False),
            grab_region_fn=fake_grab,
            printwindow_fn=lambda *_: Image.new("RGB", (1280, 720), (30, 80, 120)),
        )
        self.assertEqual(res_background.source, "gta_printwindow")
        self.assertEqual(len(grabbed_regions), 1)

        with patch(
            "capture_and_telemetry.get_current_process_window_rects",
            side_effect=[{(50, 60, 420, 260)}, {(500, 100, 800, 300)}],
        ):
            res_masked = capture_gta_window(window_finder=lambda: enh, grab_region_fn=fake_grab)
        self.assertTrue(res_masked.ok)
        with Image.open(io.BytesIO(base64.b64decode(res_masked.image_base64))) as masked:
            self.assertEqual(masked.getpixel((120, 100)), (0, 0, 0))
            self.assertEqual(masked.getpixel((500, 100)), (0, 0, 0))
            self.assertGreater(masked.getpixel((1000, 400))[1], 70)


class TestHotkeysAndPersistence(unittest.TestCase):
    def test_register_conflict_degrades_to_polling_edge_trigger_and_persists(self) -> None:
        fired: list[str] = []
        poll_down = {"Alt+G": False, "F10": False}

        def fake_reg(_hwnd, hk_id, _mods, _vk) -> tuple[bool, int]:
            # Simulate RegisterHotKey conflict (winerr=1409) for progressive_guide (0x4701)
            if hk_id == 0x4701:
                return False, 1409
            return True, 0

        def fake_combo(mods, vk) -> bool:
            if mods == MOD_ALT and vk == ord("G"):
                return poll_down["Alt+G"]
            return False

        disp = HotkeyDispatcher(
            on_action=fired.append,
            register_hotkey_fn=fake_reg,
            unregister_hotkey_fn=lambda _h, _i: None,
            combo_down_fn=fake_combo,
        )
        settings = CopilotSettings()
        status = disp.reload(settings, hwnd=12345, register_raw_input=False)
        self.assertEqual(status["progressive_guide"].mode, "fallback_polling")
        self.assertIn("1409", status["progressive_guide"].error_detail or "")
        self.assertEqual(status["toggle_hud"].mode, "win32_hotkey")
        self.assertTrue(disp.has_fallback_bindings)

        # Hold down -> triggers once, does NOT repeat while held
        poll_down["Alt+G"] = True
        self.assertEqual(disp.poll_fallback_hotkeys(now_mono=10.0), ["progressive_guide"])
        self.assertEqual(disp.poll_fallback_hotkeys(now_mono=10.05), [])
        self.assertEqual(disp.poll_fallback_hotkeys(now_mono=10.50), [])
        # Release then re-press past debounce
        poll_down["Alt+G"] = False
        self.assertEqual(disp.poll_fallback_hotkeys(now_mono=10.60), [])
        poll_down["Alt+G"] = True
        self.assertEqual(disp.poll_fallback_hotkeys(now_mono=10.90), ["progressive_guide"])
        self.assertEqual(fired, ["progressive_guide", "progressive_guide"])

        # Settings persistence roundtrip
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Path(tmpdir) / "settings.json"
            custom = CopilotSettings(
                progressive_guide="Ctrl+G",
                screen_analyze="F7",
                quick_ask="F6",
                toggle_hud="F11",
                enable_ingame_numpad1_analyze=False,
                hud_x=320,
                hud_y=80,
                hud_alpha=0.9,
            )
            custom.validate_hotkeys()
            save_settings(custom, cfg)
            loaded = load_settings(cfg)
            self.assertEqual(loaded, custom)

        # Duplicate hotkey validation fails explicitly
        with self.assertRaises(ValueError):
            CopilotSettings(screen_analyze="F10", toggle_hud="F10").validate_hotkeys()
        parse_hotkey("Ctrl+Shift+F8")

    def test_raw_input_numlock_extended_end_stuck_key_recovery_and_dedupe(self) -> None:
        fired: list[str] = []
        gta_fg = {"active": True}
        q_open = {"open": False}
        vk_state: dict[int, bool] = {}

        disp = HotkeyDispatcher(
            on_action=fired.append,
            is_gta_foreground_fn=lambda: gta_fg["active"],
            is_question_open_fn=lambda: q_open["open"],
            register_hotkey_fn=lambda _h, _i, _m, _vk: (True, 0),
            unregister_hotkey_fn=lambda _h, _i: None,
            vk_down_fn=lambda vk: vk_state.get(vk, False),
            modifier_down_fn=lambda: False,
            debounce_ms=200.0,
        )
        disp.reload(CopilotSettings(), hwnd=999, register_raw_input=False)

        # 1. Separate End key (scancode 0x4F + E0 extended flag) MUST NOT trigger Num 1
        self.assertIsNone(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, RI_KEY_E0, 0x23, now_mono=1.0))

        # 2. Physical Num 1 works regardless of NumLock state (VK_NUMPAD1=0x61 or VK_END=0x23 without E0)
        vk_state[0x61] = True
        self.assertEqual(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, 0, 0x61, now_mono=2.0), "screen_analyze")
        # Holding repeat is ignored
        self.assertIsNone(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, 0, 0x61, now_mono=2.05))
        # Release
        vk_state[0x61] = False
        self.assertIsNone(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, RI_KEY_BREAK, 0x61, now_mono=2.1))
        # NumLock OFF (VK_END=0x23 without E0) also triggers cleanly after debounce
        vk_state[0x23] = True
        self.assertEqual(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, 0, 0x23, now_mono=2.4), "screen_analyze")
        vk_state[0x23] = False
        self.assertIsNone(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, RI_KEY_BREAK, 0x23, now_mono=2.45))

        # 3. Simulate Alt+Tab missing RI_KEY_BREAK on number row '2' -> next press recovers cleanly!
        vk_state[ord("2")] = True
        self.assertEqual(disp.handle_raw_keyboard(NUMBER_ROW_2_SCAN_CODE, 0, ord("2"), now_mono=3.0), "quick_ask")
        # User Alt+Tab away before break arrived; physical key is later released (vk_state becomes False)
        vk_state[ord("2")] = False
        # Later user returns to GTA and presses Num 2 or Row 2 without prior break having arrived:
        vk_state[ord("2")] = False  # before press probe sees released -> clears stuck state
        # Now presses again -> note vk_down_fn returns False if queried right before or True on press;
        # specifically test stuck recovery when prev_vk reports NOT down at instant of stale check,
        # OR test reset_pressed_states() on focus loss:
        disp.reset_pressed_states()
        vk_state[0x62] = True
        self.assertEqual(disp.handle_raw_keyboard(NUMPAD2_SCAN_CODE, 0, 0x62, now_mono=3.5), "quick_ask")

        # 4. Deduplication: WM_HOTKEY F8 right after Raw Input within 200ms fires only once
        disp.reset_pressed_states()
        vk_state[0x61] = True
        self.assertEqual(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, 0, 0x61, now_mono=5.0), "screen_analyze")
        self.assertIsNone(disp.handle_wm_hotkey(HotkeyDispatcher.ACTION_IDS["screen_analyze"], now_mono=5.05))
        self.assertEqual(fired.count("screen_analyze"), 3)

        # 5. Ignored when GTA is not foreground
        gta_fg["active"] = False
        disp.reset_pressed_states()
        self.assertIsNone(disp.handle_raw_keyboard(NUMPAD1_SCAN_CODE, 0, 0x61, now_mono=6.0))


class TestOverlayLifecycleAndQuestionPopup(unittest.TestCase):
    def test_high_dpi_hud_prioritizes_scrollable_advice_and_folds_telemetry(self) -> None:
        def high_dpi_tk() -> Tk:
            root = Tk()
            root.tk.call("tk", "scaling", 2.5)
            return root

        with tempfile.TemporaryDirectory() as tmpdir, patch("overlay_copilot.Tk", high_dpi_tk):
            ov = Overlay(settings_path=Path(tmpdir) / "settings.json", enable_windows_hooks=False)
            try:
                with (
                    patch("overlay_copilot.read_telemetry_with_meta", return_value=({}, 397, "stale")),
                    patch("overlay_copilot.find_gta_window", return_value=None),
                    patch("overlay_copilot.consume_wakeup_signal", return_value=False),
                ):
                    ov.refresh_telemetry()
                    ov.root.update_idletasks()
                    self.assertFalse(ov.nav_panel.winfo_ismapped())
                    self.assertFalse(ov.telemetry_frame.winfo_ismapped())
                    self.assertTrue(ov.advice.winfo_ismapped())
                    self.assertIn("遥测过期", ov.telemetry.get("1.0", "end-1c"))

                    answer = "当前任务：序幕\n下一步：走向警卫\n按键：W 移动"
                    ov.set_advice(answer + "\n" + "画面分析补充说明\n" * 24 + "回复结束")
                    ov.refresh_telemetry()
                    ov.root.update()
                    collapsed_height = ov.root.winfo_height()
                    self.assertIsNotNone(ov.advice.dlineinfo("1.0"))
                    self.assertIsNone(ov.advice.dlineinfo("end-1c"))
                    ov.advice.yview_moveto(1)
                    ov.root.update_idletasks()
                    self.assertIsNotNone(ov.advice.dlineinfo("end-1c"))

                    ov.telemetry_button.invoke()
                    ov.root.update()
                    self.assertTrue(ov.telemetry_frame.winfo_ismapped())
                    self.assertGreater(ov.root.winfo_height(), collapsed_height)
                    self.assertTrue(ov.advice.winfo_ismapped())
                    ov.advice.yview_moveto(1)
                    ov.root.update_idletasks()
                    self.assertIsNotNone(ov.advice.dlineinfo("end-1c"))
                    ov.telemetry_button.invoke()
                    ov.root.update()
                    self.assertEqual(ov.root.winfo_height(), collapsed_height)
                    self.assertFalse(ov.telemetry_frame.winfo_ismapped())
            finally:
                ov.close()

    def test_screen_analysis_streams_task_next_step_and_keys_into_panel(self) -> None:
        from async_guide import AsyncGuideController
        from capture_and_telemetry import CaptureResult

        def answer(prompt, context, image, **kwargs):
            self.assertIn("当前任务", prompt)
            self.assertEqual(context["telemetry"]["active_mission_script"], "prologue1")
            self.assertEqual(context["mission_guide"]["walkthrough"]["id"], "m_prologue")
            self.assertEqual(image, "ZmFrZQ==")
            yield "当前任务：序幕\n"
            yield "下一步：走向警卫\n按键：W 移动"

        with tempfile.TemporaryDirectory() as tmpdir:
            ov = Overlay(settings_path=Path(tmpdir) / "settings.json", enable_windows_hooks=False)
            try:
                ov.async_guide = AsyncGuideController(
                    answer_streamer=answer,
                    screen_capturer=lambda: CaptureResult(ok=True, image_base64="ZmFrZQ==", width=960, height=540),
                    is_configured_fn=lambda: True,
                )
                trigger = ov.async_guide.trigger_question_or_analyze
                data = {"active_mission_script": "prologue1", "is_mission_active": True}
                with (
                    patch("overlay_copilot.read_telemetry_with_meta", return_value=(data, 0.1, "fresh")),
                    patch.object(ov.async_guide, "trigger_question_or_analyze", side_effect=lambda *a, **kw: trigger(*a, **kw, spawn_thread=False)),
                ):
                    ov.request_analysis()
                    ov._poll_ui_events()
                text = ov.advice.get("1.0", "end-1c")
                self.assertIn("当前任务：序幕\n下一步：走向警卫\n按键：W 移动", text)
                self.assertIn("已截取 GTA 窗口", text)
            finally:
                ov.close()

    def test_screen_analysis_sends_last_mission_as_candidate_when_telemetry_stalls(self) -> None:
        from async_guide import AsyncGuideController
        from capture_and_telemetry import CaptureResult

        def answer(prompt, context, image, **kwargs):
            self.assertFalse(context["telemetry_current"])
            self.assertNotIn("telemetry", context)
            guide = context["mission_guide"]
            self.assertEqual(guide["mission_key"], "father_son")
            self.assertEqual(guide["selected_by"], "last_telemetry")
            self.assertEqual(guide["telemetry_age_seconds"], 12.0)
            self.assertEqual(len(guide["walkthrough"]["steps"]), 8)
            yield "当前任务：对照游艇目标确认进度。"

        with tempfile.TemporaryDirectory() as tmpdir:
            ov = Overlay(settings_path=Path(tmpdir) / "settings.json", enable_windows_hooks=False)
            try:
                ov.async_guide = AsyncGuideController(
                    answer_streamer=answer,
                    screen_capturer=lambda: CaptureResult(ok=True, image_base64="ZmFrZQ==", width=960, height=540),
                    is_configured_fn=lambda: True,
                )
                trigger = ov.async_guide.trigger_question_or_analyze
                data = {"active_mission_script": "family1", "is_mission_active": True}
                with (
                    patch("overlay_copilot.read_telemetry_with_meta", return_value=(data, 12.0, "stale")),
                    patch.object(ov.async_guide, "trigger_question_or_analyze", side_effect=lambda *a, **kw: trigger(*a, **kw, spawn_thread=False)),
                ):
                    ov.request_analysis()
                    ov._poll_ui_events()
                text = ov.advice.get("1.0", "end-1c")
                self.assertIn("当前任务：对照游艇目标确认进度。", text)
                self.assertIn("已加载候选攻略：其父其子", text)
            finally:
                ov.close()

    def test_context_candidate_expires_and_correction_preserves_question(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ov = Overlay(settings_path=Path(tmpdir) / "settings.json", enable_windows_hooks=False)
            try:
                frame = {"active_mission_script": "family1", "is_mission_active": True}
                with patch("overlay_copilot.read_telemetry_with_meta", return_value=(frame, 300.0, "stale")):
                    self.assertEqual(ov.tactical_context()["mission_guide"]["selected_by"], "last_telemetry")
                with patch("overlay_copilot.read_telemetry_with_meta", return_value=(frame, 300.1, "stale")):
                    self.assertNotIn("mission_guide", ov.tactical_context())
                    ov.mission_coordinator.set_player_correction("我在节外生枝")
                    guide = ov.tactical_context("有其父必有其子怎么翻窗？")["mission_guide"]
                    self.assertEqual(guide["mission_key"], "armenian3")
                    self.assertEqual(guide["selected_by"], "player_correction")
                    self.assertEqual(guide["requested_section"], "entry_route")
            finally:
                ov.close()

    def test_cutscene_hides_hud_and_suppresses_explicit_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ov = Overlay(settings_path=Path(tmpdir) / "settings.json", enable_windows_hooks=False)
            try:
                frame = {"is_cutscene_active": True}
                with (
                    patch("overlay_copilot.read_telemetry_with_meta", return_value=(frame, 0.1, "fresh")),
                    patch("overlay_copilot.push_frame_to_seamless_hub_async"),
                    patch.object(ov.async_guide, "trigger_question_or_analyze") as analyze,
                ):
                    ov.refresh_telemetry()
                    self.assertEqual(ov.root.state(), "withdrawn")
                    ov.request_analysis()
                    analyze.assert_not_called()
                    frame["is_cutscene_active"] = False
                    ov.refresh_telemetry()
                    self.assertEqual(ov.root.state(), "normal")
            finally:
                ov.close()

    def test_one_star_enables_live_navigation_and_keeps_explicit_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ov = Overlay(settings_path=Path(tmpdir) / "settings.json", enable_windows_hooks=False)
            try:
                data = {
                    "location": {"x": 0, "y": 0, "z": 10, "heading": 0},
                    "player_status": {"hp": 100, "max_hp": 100, "wanted_level": 0, "vehicle": "On Foot"},
                    "nearby_police": [{"kind": "officer", "x": -40, "y": 0, "z": 10}],
                    "active_objectives": [{"role": "Destination_Route", "name": "任务地点", "x": 0, "y": 100}],
                }
                cmd_path = Path(tmpdir) / "gtav_ai_commands.json"
                with (
                    patch("overlay_copilot.read_telemetry_with_meta", return_value=(data, 0.1, "fresh")),
                    patch("overlay_copilot.write_gtav_commands_file", return_value=cmd_path) as publish,
                    patch("overlay_copilot.push_frame_to_seamless_hub_async"),
                    patch.object(ov, "draw_nav_arrow") as draw_arrow,
                    patch.object(ov.async_guide, "trigger_question_or_analyze", return_value=(True, None)) as analyze,
                ):
                    ov.refresh_telemetry()
                    self.assertEqual(draw_arrow.call_args.args[0], "up")
                    publish.assert_not_called()
                    ov.set_advice("已有的任务分析")

                    data["player_status"]["wanted_level"] = 1
                    ov.refresh_telemetry()
                    self.assertEqual(draw_arrow.call_args.args[0], "right")
                    self.assertIn("1星", ov.nav_meta.cget("text"))
                    self.assertEqual(ov.advice.get("1.0", "end-1c"), "已有的任务分析")
                    self.assertEqual(publish.call_count, 1)
                    ov.request_analysis()
                    analyze.assert_called_once()
                    request = analyze.call_args.kwargs
                    self.assertTrue(request["include_screen"])
                    self.assertEqual(request["game_context"]["wanted_guide"]["live_state"]["wanted_level"], 1)

                    data["player_status"]["wanted_level"] = 0
                    ov.refresh_telemetry()
                    self.assertEqual(draw_arrow.call_args.args[0], "up")
                    self.assertEqual(publish.call_args.args[0].command_payload["expires_at"], 0)
                    self.assertEqual(publish.call_args.args[1], cmd_path)
                    ov.request_analysis()
                    self.assertEqual(analyze.call_count, 2)
            finally:
                ov.close()

    def test_hud_hide_stays_hidden_across_topmost_loop_and_multi_monitor_clamp(self) -> None:
        # Multi-monitor clamping when external monitor was disconnected
        monitors = [(0, 0, 1920, 1040)]
        cx, cy = clamp_window_geometry(3500, 1200, 440, 610, monitors=monitors)
        self.assertEqual((cx, cy), (1480, 430))

        with tempfile.TemporaryDirectory() as tmpdir:
            ov = Overlay(
                start_hidden=False,
                reset_position=True,
                settings_path=Path(tmpdir) / "settings.json",
                enable_windows_hooks=False,
            )
            try:
                ov.hide_hud()
                self.assertFalse(ov.hud_visible)
                self.assertEqual(ov.root.state(), "withdrawn")
                # Simulate repeated background topmost loop calls
                for _ in range(5):
                    ov.enforce_topmost()
                    self.assertFalse(ov.hud_visible)
                    self.assertEqual(ov.root.state(), "withdrawn")

                ov.toggle_hud()
                self.assertTrue(ov.hud_visible)
                self.assertNotEqual(ov.root.state(), "withdrawn")
            finally:
                ov.close()

    def test_question_popup_open_refocus_close_and_digit_2_typing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ov = Overlay(
                start_hidden=False,
                reset_position=True,
                settings_path=Path(tmpdir) / "settings.json",
                enable_windows_hooks=False,
            )
            try:
                with patch("overlay_copilot.get_foreground_gta_window", return_value=None):
                    ov.open_question()
                    self.assertIsNotNone(ov.question_window)
                    first_win = ov.question_window
                    self.assertIsNotNone(ov.question_entry)

                    # Re-triggering while unfocused does NOT create a second window
                    ov.open_question()
                    self.assertIs(ov.question_window, first_win)

                    # After 220ms initial trigger guard, typing '2' works normally
                    ov._question_opened_mono -= 1.0
                    ov.question_entry.insert(0, "第2步怎么走")
                    self.assertEqual(ov.question_entry.get(), "第2步怎么走")

                    # Close cleanly clears references
                    ov._close_question()
                    self.assertIsNone(ov.question_window)
                    self.assertIsNone(ov.question_entry)
            finally:
                ov.close()


class TestStartupAndLauncherReliability(unittest.TestCase):
    def test_launcher_scripts_encoding_and_line_endings(self) -> None:
        bat_paths = [
            COPILOT_ROOT / "start_copilot.bat",
            COPILOT_ROOT / "scripts" / "start_copilot.bat",
        ]
        for bat in bat_paths:
            self.assertTrue(bat.is_file(), f"Missing batch launcher: {bat}")
            raw = bat.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{bat.name} must not have UTF-8 BOM")
            self.assertTrue(all(b < 128 for b in raw), f"{bat.name} must be pure ASCII for CP936 cmd.exe safety")
            self.assertIn(b"\r\n", raw, f"{bat.name} must use CRLF line endings")
            bare_lf = raw.replace(b"\r\n", b"")
            self.assertNotIn(b"\n", bare_lf, f"{bat.name} must not contain bare LF")

        ps1_paths = [
            COPILOT_ROOT / "scripts" / "start_copilot.ps1",
            COPILOT_ROOT / "scripts" / "install_desktop_shortcut.ps1",
        ]
        for ps1 in ps1_paths:
            self.assertTrue(ps1.is_file(), f"Missing ps1 script: {ps1}")
            raw = ps1.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), f"{ps1.name} must include UTF-8 BOM for PowerShell 5.1")
            bare_lf = raw.replace(b"\r\n", b"")
            self.assertNotIn(b"\n", bare_lf, f"{ps1.name} must use CRLF line endings")

    def test_batch_launchers_execute_cleanly_in_cmd(self) -> None:
        if os.name != "nt":
            self.skipTest("Windows cmd.exe launcher test only runs on Windows")
        for bat in (
            COPILOT_ROOT / "scripts" / "start_copilot.bat",
            COPILOT_ROOT / "start_copilot.bat",
        ):
            proc = subprocess.run(
                ["cmd.exe", "/d", "/c", str(bat), "--self-test", "--no-pause"],
                cwd=str(COPILOT_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            combined = proc.stdout + "\n" + proc.stderr
            self.assertEqual(proc.returncode, 0, f"{bat} failed with code {proc.returncode}:\n{combined}")
            self.assertNotIn("is not recognized", combined)
            self.assertIn("GTAV AI Copilot UI self-test passed.", proc.stdout)

    def test_utf8_bom_tolerant_env_and_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            env_file = tmp / ".env"
            env_file.write_text("BOM_TEST_KEY=bom_ok_123\n", encoding="utf-8-sig")
            old_val = os.environ.pop("BOM_TEST_KEY", None)
            try:
                with patch.object(overlay_copilot, "ENV_PATH", env_file):
                    load_local_env()
                self.assertEqual(os.environ.get("BOM_TEST_KEY"), "bom_ok_123")
            finally:
                os.environ.pop("BOM_TEST_KEY", None)
                if old_val is not None:
                    os.environ["BOM_TEST_KEY"] = old_val

            cfg_file = tmp / "settings.json"
            cfg_file.write_text('{"toggle_hud": "F11", "hud_alpha": 0.88}', encoding="utf-8-sig")
            loaded = load_settings(cfg_file)
            self.assertEqual(loaded.toggle_hud, "F11")
            self.assertAlmostEqual(loaded.hud_alpha, 0.88)

    def test_single_instance_lock_and_win32_register_error_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_file = Path(tmpdir) / "app.lock"
            l1 = SingleInstanceLock(lock_file)
            l2 = SingleInstanceLock(lock_file)
            self.assertTrue(l1.acquire())
            try:
                self.assertFalse(l2.acquire())
            finally:
                l1.release()
            self.assertTrue(l2.acquire())
            l2.release()

        if os.name == "nt":
            mods, vk = parse_hotkey("Ctrl+Alt+Shift+F12")
            hk_id = 0x4799
            ok1, _err1 = HotkeyDispatcher._win32_register_hotkey(None, hk_id, mods, vk)
            if ok1:
                try:
                    ok2, err2 = HotkeyDispatcher._win32_register_hotkey(None, hk_id + 1, mods, vk)
                    if ok2:
                        HotkeyDispatcher._win32_unregister_hotkey(None, hk_id + 1)
                    else:
                        self.assertNotEqual(err2, 0, "Failed RegisterHotKey should return real non-zero Win32 error")
                finally:
                    HotkeyDispatcher._win32_unregister_hotkey(None, hk_id)


if __name__ == "__main__":
    unittest.main()

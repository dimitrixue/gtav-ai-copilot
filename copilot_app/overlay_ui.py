"""Desktop overlay entry point supporting direct script launch, `-m`, single-instance wakeup, and `--self-test`."""

from __future__ import annotations

import argparse
import ctypes
import os
from pathlib import Path
import sys
import tempfile

_THIS_DIR = Path(__file__).resolve().parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

if __package__:
    from .overlay_copilot import (
        Overlay,
        bootstrap_local_venv_site_packages,
        load_capture_dependencies,
        load_local_env,
        log_runtime_error,
    )
    from .win32_utils import SingleInstanceLock, write_wakeup_signal
else:
    from overlay_copilot import (
        Overlay,
        bootstrap_local_venv_site_packages,
        load_capture_dependencies,
        load_local_env,
        log_runtime_error,
    )
    from win32_utils import SingleInstanceLock, write_wakeup_signal


def _show_windowless_error_box(title: str, message: str) -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
    except Exception:
        pass


def run_self_test() -> int:
    """Headless-safe + Windows-hook UI, single-instance lock, and hide/topmost lifecycle self-test."""
    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)

        # 1. Verify SingleInstanceLock contention & release
        lock_file = tmp / "self_test.lock"
        lock1 = SingleInstanceLock(lock_file)
        lock2 = SingleInstanceLock(lock_file)
        assert lock1.acquire() is True, "First lock acquisition must succeed"
        try:
            assert lock2.acquire() is False, "Concurrent second lock acquisition must fail"
        finally:
            lock1.release()
        assert lock2.acquire() is True, "Lock acquisition after release must succeed"
        lock2.release()

        # 2. Headless UI lifecycle & progressive guide
        overlay = Overlay(
            start_hidden=False,
            reset_position=True,
            settings_path=tmp / "settings.json",
            enable_windows_hooks=False,
        )
        try:
            overlay.hide_hud()
            assert overlay.hud_visible is False
            overlay.enforce_topmost()
            assert overlay.hud_visible is False, "enforce_topmost must not unhide hidden HUD"
            overlay.show_hud()
            assert overlay.hud_visible is True
            overlay.trigger_progressive_guide()
            assert overlay._current_tier == "direction"
            overlay.trigger_progressive_guide()
            assert overlay._current_tier == "approach"
            overlay.trigger_progressive_guide()
            assert overlay._current_tier == "walkthrough"
            overlay.open_question()
            assert overlay.question_window is not None
            overlay._close_question()
            assert overlay.question_window is None
        finally:
            overlay.close()

        # 3. Real Win32 subclass, Raw Input, hotkeys, and popup activation path
        if os.name == "nt":
            overlay_win = Overlay(
                start_hidden=False,
                reset_position=True,
                settings_path=tmp / "settings_win32.json",
                enable_windows_hooks=True,
            )
            try:
                overlay_win.root.update_idletasks()
                overlay_win.root.update()
                overlay_win.open_settings()
                assert overlay_win.settings_window is not None
                overlay_win.open_question()
                assert overlay_win.question_window is not None
                overlay_win._close_question()
                assert overlay_win.question_window is None
                overlay_win.hide_hud()
                assert overlay_win.hud_visible is False
                overlay_win.enforce_topmost()
                assert overlay_win.hud_visible is False
                overlay_win.show_hud()
                assert overlay_win.hud_visible is True
            finally:
                overlay_win.close()

    if sys.stdout is not None:
        print("GTAV AI Copilot UI self-test passed.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GTA V AI Copilot desktop overlay")
    parser.add_argument("--hidden", action="store_true", help="Start hidden in background; toggle via F10")
    parser.add_argument("--reset-position", action="store_true", help="Reset HUD dock position to visible screen")
    parser.add_argument("--self-test", action="store_true", help="Run non-interactive overlay self-test and exit")
    parser.add_argument("--windowless", action="store_true", help="Launcher compatibility flag")
    parser.add_argument("--no-pause", action="store_true", help="Launcher compatibility flag")
    args = parser.parse_args(argv)

    bootstrap_local_venv_site_packages()
    load_local_env()
    if args.self_test:
        return run_self_test()

    lock = SingleInstanceLock()
    if not lock.acquire():
        write_wakeup_signal()
        if sys.stdout is not None:
            print("GTA V AI Copilot 已在后台运行，已发送唤醒显示信号。")
        return 0

    try:
        load_capture_dependencies()
        app = Overlay(start_hidden=args.hidden, reset_position=args.reset_position)
        app.run()
    except Exception as exc:
        log_path = log_runtime_error("startup", exc)
        if sys.stderr is not None:
            sys.stderr.write(f"[GTA V AI Copilot] 启动异常: {exc}\n详情日志: {log_path}\n")
        else:
            _show_windowless_error_box(
                "GTA V AI 战术助手 - 启动异常",
                f"启动过程中发生异常：{exc}\n\n详细堆栈已写入：\n{log_path}",
            )
        return 1
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

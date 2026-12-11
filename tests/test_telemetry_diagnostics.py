"""Offline tests for telemetry availability diagnostics, atomic-read retry, and mod management tooling."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

COPILOT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(COPILOT_ROOT))
sys.path.insert(0, str(COPILOT_ROOT / "copilot_app"))
sys.path.insert(0, str(COPILOT_ROOT / "scripts"))

import capture_and_telemetry  # noqa: E402
from capture_and_telemetry import diagnose_telemetry_environment, read_telemetry_with_meta  # noqa: E402
import verify_telemetry  # noqa: E402


class TestTelemetryDiagnosticsAndRetry(unittest.TestCase):
    def test_transient_read_error_retries_once_to_fresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tfile = Path(tmpdir) / "gtav_ai_telemetry.json"
            tfile.write_text('{"timestamp": 9999999999999, "protagonist": "Michael"}', encoding="utf-8")

            calls = {"n": 0}
            real_read_text = Path.read_text

            def flaky_read(self_path: Path, *args, **kwargs):
                if self_path == tfile:
                    calls["n"] += 1
                    if calls["n"] == 1:
                        raise OSError("sharing violation during WriteAtomic")
                return real_read_text(self_path, *args, **kwargs)

            with (
                patch.object(capture_and_telemetry, "telemetry_path", return_value=tfile),
                patch.object(capture_and_telemetry.time, "time", return_value=9999999999.0),
                patch.object(Path, "read_text", flaky_read),
            ):
                data, _age, status = read_telemetry_with_meta(stale_threshold_sec=5.0)
            self.assertEqual(calls["n"], 2)
            self.assertEqual(status, "fresh")
            self.assertEqual(data.get("protagonist"), "Michael")

    def test_diagnose_all_telemetry_failure_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            gdir = root / "game"
            tdir = root / "temp"
            gdir.mkdir()
            tdir.mkdir()
            (gdir / "scripts").mkdir()

            # 1. Disabled loaders
            (gdir / "dinput8.dll.disabled").write_bytes(b"stub")
            (gdir / "ScriptHookVDotNet.asi.disabled").write_bytes(b"stub")
            (gdir / "ScriptHookV.dll").write_bytes(b"stub")
            (gdir / "scripts" / "GTAVTelemetryServer.dll").write_bytes(b"stub")
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="missing_file")
            self.assertEqual(diag.code, "loader_disabled")

            # 2. Missing files when disabled placeholders removed
            (gdir / "dinput8.dll.disabled").unlink()
            (gdir / "ScriptHookVDotNet.asi.disabled").unlink()
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="missing_file")
            self.assertEqual(diag.code, "missing_loader_files")
            self.assertIn("dinput8.dll", diag.detail)

            # 3. Enable loaders -> loader_not_triggered
            (gdir / "dinput8.dll").write_bytes(b"stub")
            (gdir / "ScriptHookVDotNet.asi").write_bytes(b"stub")
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="missing_file")
            self.assertEqual(diag.code, "loader_not_triggered")

            # 4. Loaded marker exists -> waiting_for_story_mode
            (tdir / "gtav_telemetry_mod_loaded.txt").write_text("loaded_utc=now", encoding="utf-8")
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="missing_file")
            self.assertEqual(diag.code, "waiting_for_story_mode")

            # 5. Runtime error log -> mod_runtime_error
            err_log = tdir / "gtav_telemetry_mod_error.log"
            err_log.write_text("[2026-12-08] [WriteTelemetry] NullReferenceException: Object reference not set", encoding="utf-8")
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="missing_file")
            self.assertEqual(diag.code, "mod_runtime_error")

            # 6. ScriptHookVDotNet.log script error
            (gdir / "ScriptHookVDotNet.log").write_text(
                "[DEBUG] Loading scripts from scripts\\\n[ERROR] Failed to instantiate script GTAVCopilotTelemetry.GTAVTelemetryMod from GTAVTelemetryServer.dll\n",
                encoding="utf-8",
            )
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="missing_file")
            self.assertEqual(diag.code, "shvdn_script_error")

            # 7. ScriptHookV.log version mismatch takes priority
            (gdir / "ScriptHookV.log").write_text("FATAL: Unknown game version, check http://dev-c.com\n", encoding="utf-8")
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="missing_file")
            self.assertEqual(diag.code, "scripthookv_version_mismatch")

            # 8. Fresh telemetry -> ok
            diag = diagnose_telemetry_environment(game_dir=gdir, temp_dir=tdir, telemetry_status="fresh")
            self.assertEqual(diag.code, "ok")

    def test_verify_telemetry_cli_helper_reports_non_zero_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            gdir = root / "GTA5_Enhanced"
            gdir.mkdir()
            (gdir / "dinput8.dll.disabled").write_bytes(b"stub")
            with patch.object(verify_telemetry, "telemetry_path", return_value=root / "missing.json"):
                code = verify_telemetry.verify_telemetry_stream(str(gdir))
            self.assertEqual(code, 1)

    def test_manage_telemetry_mod_ps1_encoding_and_build(self) -> None:
        ps1 = COPILOT_ROOT / "scripts" / "manage_telemetry_mod.ps1"
        self.assertTrue(ps1.is_file())
        raw = ps1.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "manage_telemetry_mod.ps1 must have UTF-8 BOM")
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), "manage_telemetry_mod.ps1 must use CRLF")

        if os.name == "nt":
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                    "-Action",
                    "Build",
                ],
                cwd=str(COPILOT_ROOT),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
            self.assertTrue((COPILOT_ROOT / "build" / "GTAVTelemetryServer.dll").is_file())


if __name__ == "__main__":
    unittest.main()

"""Diagnostic verification script for GTA V (Legacy & Enhanced) telemetry mod & stream."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import time

SCRIPT_DIR = Path(__file__).resolve().parent
COPILOT_ROOT = SCRIPT_DIR.parent
COPILOT_APP = COPILOT_ROOT / "copilot_app"
if str(COPILOT_APP) not in sys.path:
    sys.path.insert(0, str(COPILOT_APP))

from capture_and_telemetry import (  # noqa: E402
    diagnose_telemetry_environment,
    discover_gta_game_dir,
    read_telemetry_with_meta,
    telemetry_path,
)
from win32_utils import find_gta_window  # noqa: E402


def _component_state(game_root: Path, *names: str) -> tuple[str, str]:
    for name in names:
        p = game_root / name
        if p.is_file():
            return "OK", name
    for name in names:
        dp = game_root / f"{name}.disabled"
        if dp.is_file():
            return "DISABLED", f"{name}.disabled"
    return "MISSING", names[0]


def verify_telemetry_stream(explicit_game_path: str | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    running_win = find_gta_window(foreground_only=False)
    if explicit_game_path:
        game_root: Path | None = Path(explicit_game_path)
    else:
        game_root = discover_gta_game_dir(running_win)

    print("=== 运行窗口与遥测文件 ===")
    if running_win is not None:
        print(f"[WINDOW] {running_win.process_name} ({running_win.edition}) hwnd={running_win.hwnd} title={running_win.title!r}")
    else:
        print("[WINDOW] 未检测到运行中的 GTA V 窗口")

    tpath = telemetry_path()
    data, age_s, t_status = read_telemetry_with_meta(stale_threshold_sec=5.0)
    print(f"[STREAM] path={tpath} status={t_status}" + (f" age={age_s:.2f}s" if age_s is not None else ""))

    if game_root is not None and game_root.is_dir():
        print(f"\n=== 游戏目录检查: {game_root} ===")
        checks = [
            ("ScriptHookV 核心", ("ScriptHookV.dll",)),
            ("ASI 加载器", ("dinput8.dll", "xinput1_4.dll")),
            ("BattlEye 禁用参数(可选)", ("args.txt",)),
            ("SHVDN 引导器", ("ScriptHookVDotNet.asi", "ScriptHookVDotNet-Loader.asi")),
            ("SHVDN v2", ("ScriptHookVDotNet2.dll",)),
            ("SHVDN v3", ("ScriptHookVDotNet3.dll",)),
            ("MinHook (Enhanced)", ("MinHook.x64.dll",)),
            ("遥测脚本", (str(Path("scripts") / "GTAVTelemetryServer.dll"), str(Path("scripts") / "GTAVTelemetryServer.cs"))),
        ]
        for label, candidates in checks:
            state, matched = _component_state(game_root, *candidates)
            print(f"[{state:<8}] {label}: {game_root / matched}")

        src_cs = COPILOT_ROOT / "gtav-telemetry-mod" / "GTAVTelemetryServer.cs"
        deployed_dll = game_root / "scripts" / "GTAVTelemetryServer.dll"
        if src_cs.is_file() and deployed_dll.is_file():
            if src_cs.stat().st_mtime > deployed_dll.stat().st_mtime + 2:
                print("[STALE   ] 游戏目录中的 GTAVTelemetryServer.dll 早于源码修改时间，建议重新编译部署")
    else:
        print("\n[!] 未定位到 GTA V 安装目录；可传 `--game-path <游戏目录>` 指定。")

    diag = diagnose_telemetry_environment(
        game_dir=game_root,
        running_win=running_win,
        telemetry_status=t_status,
    )
    print(f"\n=== 诊断结论 [{diag.code}] ===")
    print(f"摘要: {diag.summary}")
    print(f"详情: {diag.detail}")
    if diag.action_hint:
        print(f"建议: {diag.action_hint}")

    tdir = Path(tempfile.gettempdir())
    loaded_marker = tdir / "gtav_telemetry_mod_loaded.txt"
    mod_err = tdir / "gtav_telemetry_mod_error.log"
    if loaded_marker.is_file():
        print(f"\n[MOD LOADED] {loaded_marker}")
        print(loaded_marker.read_text(encoding="utf-8", errors="replace").strip())
    if mod_err.is_file():
        print(f"\n[MOD ERROR LOG] {mod_err}")
        lines = mod_err.read_text(encoding="utf-8", errors="replace").splitlines()
        print("\n".join(lines[-8:]))

    if t_status == "fresh" and data:
        print("\n=== 最新遥测样本 ===")
        print(json.dumps(data, ensure_ascii=False, indent=2)[:1200])
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify GTA V (Legacy/Enhanced) telemetry setup and stream.")
    parser.add_argument("--game-path", help="Explicit GTA V / GTA V Enhanced installation directory")
    args = parser.parse_args(argv)
    return verify_telemetry_stream(args.game_path)


if __name__ == "__main__":
    raise SystemExit(main())

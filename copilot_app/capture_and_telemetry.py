"""Read the local telemetry stream and capture only the confirmed GTA game window."""

from __future__ import annotations

import base64
import ctypes
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any, Callable

if __package__:
    from .win32_utils import (
        GtaWindowInfo,
        ensure_dpi_awareness,
        find_gta_window,
        get_current_process_window_rects,
        get_virtual_screen_rect,
    )
else:
    from win32_utils import (
        GtaWindowInfo,
        ensure_dpi_awareness,
        find_gta_window,
        get_current_process_window_rects,
        get_virtual_screen_rect,
    )


@dataclass(frozen=True)
class CaptureResult:
    ok: bool
    image_base64: str | None = None
    width: int | None = None
    height: int | None = None
    window_title: str | None = None
    edition: str | None = None
    source: str = "unavailable"
    error: str | None = None


def telemetry_path() -> Path:
    filename = "gtav_ai_telemetry.json"
    primary = Path(os.environ.get("TEMP") or tempfile.gettempdir()) / filename
    if os.name == "nt" and not primary.is_file():
        user_temp = Path.home() / "AppData" / "Local" / "Temp" / filename
        if user_temp.is_file():
            return user_temp
    return primary


def read_telemetry() -> dict:
    path = telemetry_path()
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def read_telemetry_with_meta(stale_threshold_sec: float = 5.0) -> tuple[dict[str, Any], float | None, str]:
    """Read telemetry JSON and classify availability honestly: fresh | stale | missing_file | corrupt_json | invalid_timestamp."""
    path = telemetry_path()
    if not path.is_file():
        return {}, None, "missing_file"
    value: Any = None
    last_err = False
    for attempt in range(2):
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
            last_err = False
            break
        except (OSError, json.JSONDecodeError):
            last_err = True
            if attempt == 0:
                time.sleep(0.015)
    if last_err:
        return {}, None, "corrupt_json"
    if not isinstance(value, dict) or not value:
        return {}, None, "corrupt_json"
    ts = value.get("timestamp")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return value, None, "invalid_timestamp"
    ts_ms = float(ts) * 1000.0 if float(ts) < 1e11 else float(ts)
    age = max(0.0, (time.time() * 1000.0 - ts_ms) / 1000.0)
    status = "stale" if age >= stale_threshold_sec else "fresh"
    return value, age, status


@dataclass(frozen=True)
class TelemetryDiagnostic:
    code: str
    summary: str
    detail: str
    game_dir: str | None = None
    action_hint: str = ""


def _dir_looks_like_gta(candidate: Path) -> bool:
    if not candidate.is_dir():
        return False
    for marker in (
        "GTA5_Enhanced.exe",
        "GTA5.exe",
        "ScriptHookV.dll",
        "dinput8.dll",
        "dinput8.dll.disabled",
    ):
        try:
            if (candidate / marker).exists():
                return True
        except OSError:
            pass
    try:
        names = {p.name.lower() for p in candidate.iterdir()}
        return bool(names & {"gta5_enhanced.exe", "gta5.exe", "scripthookv.dll", "dinput8.dll.disabled"})
    except OSError:
        return False


def discover_gta_game_dir(running_win: GtaWindowInfo | None = None) -> Path | None:
    """Locate local GTA V (Enhanced or Legacy) install directory for read-only telemetry diagnostics."""
    env_path = os.environ.get("GTAV_GAME_PATH", "").strip()
    if env_path:
        p = Path(env_path)
        if _dir_looks_like_gta(p):
            return p

    if running_win is not None and running_win.executable_path:
        parent = Path(running_win.executable_path).parent
        if _dir_looks_like_gta(parent):
            return parent

    steam_roots: list[Path] = []
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                val, _ = winreg.QueryValueEx(key, "SteamPath")
                if val:
                    steam_roots.append(Path(str(val)))
        except OSError:
            pass

    steam_roots.extend(
        [
            Path(r"E:\LegionZone\zzzapp\steam\install"),
            Path(r"D:\steam"),
            Path(r"C:\Program Files (x86)\Steam"),
            Path(r"C:\Program Files\Steam"),
        ]
    )

    library_paths: list[Path] = []
    seen_libs: set[str] = set()
    for sr in steam_roots:
        for cand_lib in [sr]:
            key = str(cand_lib).lower()
            if key not in seen_libs:
                seen_libs.add(key)
                library_paths.append(cand_lib)
        vdf = sr / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            try:
                content = vdf.read_text(encoding="utf-8", errors="replace")
                for m in re.finditer(r'"path"\s+"([^"]+)"', content):
                    raw_path = m.group(1).replace("\\\\", "\\")
                    lp = Path(raw_path)
                    lkey = str(lp).lower()
                    if lkey not in seen_libs:
                        seen_libs.add(lkey)
                        library_paths.append(lp)
            except OSError:
                pass

    preferred_subdirs = (
        "Grand Theft Auto V Enhanced",
        "Grand Theft Auto V",
    )
    for lib in library_paths:
        for sub in preferred_subdirs:
            cand = lib / "steamapps" / "common" / sub
            if _dir_looks_like_gta(cand):
                return cand
    return None


def diagnose_telemetry_environment(
    *,
    game_dir: Path | None = None,
    running_win: GtaWindowInfo | None = None,
    temp_dir: Path | None = None,
    telemetry_status: str | None = None,
) -> TelemetryDiagnostic:
    """Inspect local GTA directory, mod logs, and `.disabled` state to explain missing telemetry."""
    if telemetry_status == "fresh":
        return TelemetryDiagnostic(
            code="ok",
            summary="遥测数据流正常",
            detail="gtav_ai_telemetry.json 正在实时刷新。",
        )

    tdir = temp_dir or telemetry_path().parent
    mod_err_log = tdir / "gtav_telemetry_mod_error.log"
    recent_mod_err: TelemetryDiagnostic | None = None
    any_mod_err: TelemetryDiagnostic | None = None
    if mod_err_log.is_file():
        try:
            lines = [ln.strip() for ln in mod_err_log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            if lines:
                any_mod_err = TelemetryDiagnostic(
                    code="mod_runtime_error",
                    summary="遥测脚本运行时异常",
                    detail=lines[-1],
                    action_hint=f"查看 {mod_err_log}，并用 scripts\\manage_telemetry_mod.ps1 -Action Deploy 重新部署",
                )
                if (time.time() - mod_err_log.stat().st_mtime) < 1800:
                    recent_mod_err = any_mod_err
        except OSError:
            pass

    gdir = game_dir if game_dir is not None else discover_gta_game_dir(running_win)
    if gdir is None or not gdir.is_dir():
        if recent_mod_err is not None or any_mod_err is not None:
            return recent_mod_err or any_mod_err  # type: ignore[return-value]
        return TelemetryDiagnostic(
            code="game_dir_unknown",
            summary="未定位到 GTA 游戏目录",
            detail="未检测到实时遥测，且未能自动定位 GTA V 安装目录。",
            action_hint="可设置环境变量 GTAV_GAME_PATH 或先按 Num 1 / F8 看图、2 / F9 提问",
        )

    gdir_str = str(gdir)
    shv_log = gdir / "ScriptHookV.log"
    if shv_log.is_file():
        try:
            log_text = shv_log.read_text(encoding="utf-8", errors="replace")
            for line in reversed(log_text.splitlines()):
                low = line.lower()
                if "unknown game version" in low or "fatal:" in low:
                    return TelemetryDiagnostic(
                        code="scripthookv_version_mismatch",
                        summary="ScriptHookV 与当前游戏版本不匹配",
                        detail=line.strip(),
                        game_dir=gdir_str,
                        action_hint="需更新匹配当前游戏版本的 ScriptHookV.dll，或暂用看图/提问离线模式",
                    )
        except OSError:
            pass

    shvdn_log = gdir / "ScriptHookVDotNet.log"
    if shvdn_log.is_file():
        try:
            raw_log = shvdn_log.read_text(encoding="utf-8", errors="replace")
            latest_block = raw_log.rsplit("[DEBUG] Loading scripts from ", 1)[-1]
            err_lines = [
                ln.strip()
                for ln in latest_block.splitlines()
                if "[ERROR]" in ln and "GTAVTelemetryServer" in ln
            ]
            if err_lines:
                return TelemetryDiagnostic(
                    code="shvdn_script_error",
                    summary="SHVDN 加载遥测脚本报错",
                    detail=err_lines[-1],
                    game_dir=gdir_str,
                    action_hint="运行 scripts\\manage_telemetry_mod.ps1 -Action Deploy 更新 GTAVTelemetryServer.dll",
                )
        except OSError:
            pass

    has_asi_loader = (gdir / "dinput8.dll").is_file() or (gdir / "xinput1_4.dll").is_file()
    has_shvdn_asi = (gdir / "ScriptHookVDotNet.asi").is_file() or (gdir / "ScriptHookVDotNet-Loader.asi").is_file()
    disabled_found = [
        name
        for name in ("dinput8.dll.disabled", "xinput1_4.dll.disabled", "ScriptHookVDotNet.asi.disabled")
        if (gdir / name).is_file()
    ]
    if disabled_found and (not has_asi_loader or not has_shvdn_asi):
        return TelemetryDiagnostic(
            code="loader_disabled",
            summary="游戏目录遥测加载链处于 .disabled 禁用状态",
            detail=f"发现未启用组件: {', '.join(disabled_found)}",
            game_dir=gdir_str,
            action_hint="运行 scripts\\manage_telemetry_mod.ps1 -Action Enable（失败可用 -Action Disable 一键回滚）",
        )

    missing: list[str] = []
    if not (gdir / "ScriptHookV.dll").is_file():
        missing.append("ScriptHookV.dll")
    if not has_asi_loader:
        missing.append("dinput8.dll 或 xinput1_4.dll")
    if not has_shvdn_asi:
        missing.append("ScriptHookVDotNet.asi / ScriptHookVDotNet-Loader.asi")
    has_telemetry_script = (gdir / "scripts" / "GTAVTelemetryServer.dll").is_file() or (
        gdir / "scripts" / "GTAVTelemetryServer.cs"
    ).is_file()
    if not has_telemetry_script:
        missing.append("scripts\\GTAVTelemetryServer.dll")

    if missing:
        return TelemetryDiagnostic(
            code="missing_loader_files",
            summary="游戏目录缺少遥测依赖文件",
            detail=f"缺少: {', '.join(missing)}",
            game_dir=gdir_str,
            action_hint="运行 scripts\\manage_telemetry_mod.ps1 -Action Status 查看完整清单与启用方法",
        )

    if recent_mod_err is not None or any_mod_err is not None:
        return recent_mod_err or any_mod_err  # type: ignore[return-value]

    loaded_marker = tdir / "gtav_telemetry_mod_loaded.txt"
    if loaded_marker.is_file():
        return TelemetryDiagnostic(
            code="waiting_for_story_mode",
            summary="遥测脚本已载入，等待进入故事模式",
            detail="GTAVTelemetryServer 构造函数已执行，进入可操控角色后将开始刷新坐标与警情。",
            game_dir=gdir_str,
            action_hint="载入故事模式存档并可自由移动后等待 1~2 秒",
        )

    return TelemetryDiagnostic(
        code="loader_not_triggered",
        summary="插件文件已启用但尚未生成遥测",
        detail="未检测到加载运行痕迹；若游戏已启动，可能被 BattlEye 拦截、dinput8 未生效或版本不兼容。",
        game_dir=gdir_str,
        action_hint="确认离线/关闭 BattlEye（-nobattleye），重启游戏；或尝试 -UseXInputLoader，无日志则检查 ScriptHookV.log",
    )


def _is_all_black(image: Any) -> bool:
    extrema = image.convert("RGB").getextrema()
    return all(lo == 0 and hi == 0 for lo, hi in extrema)


def _encode_pil_image(image: Any, max_size: tuple[int, int]) -> tuple[str, int, int]:
    rgb = image.convert("RGB")
    rgb.thumbnail(max_size)
    output = io.BytesIO()
    rgb.save(output, format="JPEG", quality=78, optimize=True)
    b64 = base64.b64encode(output.getvalue()).decode("ascii")
    return b64, rgb.size[0], rgb.size[1]


def _capture_hwnd_printwindow(hwnd: int, window_rect: tuple[int, int, int, int]) -> Any | None:
    if os.name != "nt" or not hwnd:
        return None
    import ctypes.wintypes as wt
    from PIL import Image

    wl, wt_y, wr, wb = window_rect
    width = wr - wl
    height = wb - wt_y
    if width <= 0 or height <= 0:
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wt.DWORD),
            ("biWidth", wt.LONG),
            ("biHeight", wt.LONG),
            ("biPlanes", wt.WORD),
            ("biBitCount", wt.WORD),
            ("biCompression", wt.DWORD),
            ("biSizeImage", wt.DWORD),
            ("biXPelsPerMeter", wt.LONG),
            ("biYPelsPerMeter", wt.LONG),
            ("biClrUsed", wt.DWORD),
            ("biClrImportant", wt.DWORD),
        ]

    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        return None
    mem_dc = None
    bmp = None
    old_obj = None
    try:
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        if not mem_dc:
            return None
        bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
        if not bmp:
            return None
        old_obj = gdi32.SelectObject(mem_dc, bmp)
        ok = user32.PrintWindow(hwnd, mem_dc, 2) or user32.PrintWindow(hwnd, mem_dc, 0)
        if not ok:
            return None

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = width
        bmi.biHeight = -height
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0

        buf = ctypes.create_string_buffer(width * height * 4)
        lines = gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bmi), 0)
        if lines == 0:
            return None
        return Image.frombuffer("RGBA", (width, height), buf.raw, "raw", "BGRA", 0, 1).convert("RGB")
    except Exception:
        return None
    finally:
        if old_obj and mem_dc:
            gdi32.SelectObject(mem_dc, old_obj)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def capture_gta_window(
    max_size: tuple[int, int] = (1600, 900),
    *,
    allow_desktop_fallback: bool = False,
    window_finder: Callable[[], GtaWindowInfo | None] | None = None,
    grab_region_fn: Callable[[dict[str, int]], Any] | None = None,
    printwindow_fn: Callable[[int, tuple[int, int, int, int]], Any | None] | None = None,
) -> CaptureResult:
    """Capture ONLY the confirmed GTA V (Legacy/Enhanced) game window client region."""
    ensure_dpi_awareness()
    finder = window_finder or (lambda: find_gta_window(foreground_only=False))
    win = finder()

    if win is None:
        if not allow_desktop_fallback:
            return CaptureResult(
                ok=False,
                source="no_gta_window",
                error="未检测到可见的 GTA V (Legacy / Enhanced) 游戏窗口；为保护隐私，默认不上传桌面截图。",
            )
        try:
            import mss
            from PIL import Image

            with mss.mss() as capture:
                shot = capture.grab(capture.monitors[1] if len(capture.monitors) > 1 else capture.monitors[0])
            img = Image.frombytes("RGB", shot.size, shot.rgb)
            b64, w, h = _encode_pil_image(img, max_size)
            return CaptureResult(ok=True, image_base64=b64, width=w, height=h, source="primary_monitor")
        except Exception as exc:
            return CaptureResult(ok=False, source="unavailable", error=f"桌面截屏失败：{exc}")

    cl, ct, cr, cb = win.client_rect
    vl, vt, vr, vb = get_virtual_screen_rect()
    gl = max(cl, vl)
    gt = max(ct, vt)
    gr = min(cr, vr)
    gb = min(cb, vb)
    gw = gr - gl
    gh = gb - gt
    if gw < 100 or gh < 100:
        return CaptureResult(
            ok=False,
            window_title=win.title,
            edition=win.edition,
            source="invalid_window_rect",
            error="GTA 游戏窗口当前最小化或位于屏幕外，无法截取画面。",
        )

    region = {"left": gl, "top": gt, "width": gw, "height": gh}
    last_err = "GTA 当前位于后台"

    try:
        if win.is_foreground:
            overlay_rects = get_current_process_window_rects()
            if grab_region_fn is not None:
                image = grab_region_fn(region)
            else:
                import mss
                from PIL import Image

                with mss.mss() as capture:
                    shot = capture.grab(region)
                image = Image.frombytes("RGB", shot.size, shot.rgb)
            if image is not None:
                # Keep the HUD and its dialogs out of the image sent for game analysis.
                for left, top, right, bottom in overlay_rects | get_current_process_window_rects():
                    x1, y1 = max(gl, left) - gl, max(gt, top) - gt
                    x2, y2 = min(gr, right) - gl, min(gb, bottom) - gt
                    if x1 < x2 and y1 < y2:
                        image.paste((0, 0, 0), (x1, y1, x2, y2))
            if image is not None and not _is_all_black(image):
                b64, w, h = _encode_pil_image(image, max_size)
                return CaptureResult(
                    ok=True,
                    image_base64=b64,
                    width=w,
                    height=h,
                    window_title=win.title,
                    edition=win.edition,
                    source="gta_window",
                )
            last_err = "截取到全黑画面"
    except Exception as exc:
        last_err = str(exc)

    pw_fn = printwindow_fn or _capture_hwnd_printwindow
    try:
        pw_img = pw_fn(win.hwnd, win.window_rect)
        if pw_img is not None:
            wl, wt_y, _wr, _wb = win.window_rect
            crop_box = (
                max(0, cl - wl),
                max(0, ct - wt_y),
                min(pw_img.width, cr - wl),
                min(pw_img.height, cb - wt_y),
            )
            if crop_box[2] - crop_box[0] >= 100 and crop_box[3] - crop_box[1] >= 100:
                pw_img = pw_img.crop(crop_box)
            if not _is_all_black(pw_img):
                b64, w, h = _encode_pil_image(pw_img, max_size)
                return CaptureResult(
                    ok=True,
                    image_base64=b64,
                    width=w,
                    height=h,
                    window_title=win.title,
                    edition=win.edition,
                    source="gta_printwindow",
                )
            last_err = "PrintWindow 也返回全黑画面"
    except Exception as exc:
        last_err = str(exc)

    return CaptureResult(
        ok=False,
        window_title=win.title,
        edition=win.edition,
        source="black_frame",
        error=(
            f"无法获取 GTA 画面（{last_err}）。若游戏正处于「独占全屏 (Fullscreen)」，"
            "请切换为「无边框窗口化 (Borderless Windowed)」后重试。"
            if win.is_foreground else "GTA 在后台，窗口截图失败。切回游戏后按小键盘 1 或 F8 重试。"
        ),
    )


def capture_screen_base64(max_size: tuple[int, int] = (1600, 900), allow_desktop_fallback: bool = False) -> str:
    """Backward-compatible wrapper returning JPEG base64 of the GTA game window."""
    res = capture_gta_window(max_size=max_size, allow_desktop_fallback=allow_desktop_fallback)
    if not res.ok or not res.image_base64:
        raise RuntimeError(res.error or "游戏窗口截图失败")
    return res.image_base64

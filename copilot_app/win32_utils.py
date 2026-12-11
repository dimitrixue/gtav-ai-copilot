"""Win32 window detection, DPI/multi-monitor clamping, focus handoff, and single-instance helpers.

All system-dependent probes support injection for deterministic offline unit testing.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Callable, Literal


GTA_PROCESS_EDITIONS: dict[str, Literal["legacy", "enhanced"]] = {
    "gta5.exe": "legacy",
    "gta5_enhanced.exe": "enhanced",
    "grandtheftautov.exe": "legacy",
}

EXCLUDED_PROCESS_NAMES: set[str] = {
    "playgtav.exe",
    "gtavlauncher.exe",
    "launcher.exe",
    "rockstarservice.exe",
    "socialclubhelper.exe",
    "rockstargameslauncher.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "opera.exe",
    "brave.exe",
    "code.exe",
    "devenv.exe",
    "explorer.exe",
    "powershell.exe",
    "pwsh.exe",
    "cmd.exe",
    "windowsterminal.exe",
    "python.exe",
    "pythonw.exe",
    "notepad.exe",
}

EXACT_GTA_TITLES: set[str] = {
    "grand theft auto v",
    "grand theft auto v legacy",
    "grand theft auto v enhanced",
}

GTA_WINDOW_CLASSES: set[str] = {
    "grcwindow",
}

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WDA_NONE = 0x00000000

HWND_TOPMOST = ctypes.wintypes.HWND(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_FRAMECHANGED = 0x0020
SW_SHOW = 5
SW_SHOWNOACTIVATE = 4

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_DPI_INIT = False


@dataclass(frozen=True)
class WindowCandidate:
    hwnd: int
    pid: int
    process_name: str
    title: str
    class_name: str
    window_rect: tuple[int, int, int, int]
    client_rect: tuple[int, int, int, int]
    visible: bool = True
    minimized: bool = False
    is_foreground: bool = False
    executable_path: str = ""


@dataclass(frozen=True)
class GtaWindowInfo:
    hwnd: int
    pid: int
    process_name: str
    title: str
    class_name: str
    edition: Literal["legacy", "enhanced", "unknown"]
    window_rect: tuple[int, int, int, int]
    client_rect: tuple[int, int, int, int]
    is_foreground: bool
    likely_fullscreen_borderless: bool = False
    executable_path: str = ""


def ensure_dpi_awareness() -> bool:
    """Enable Per-Monitor V2 DPI awareness on Windows; safe no-op off Windows."""
    global _DPI_INIT
    if _DPI_INIT:
        return True
    if os.name != "nt":
        return False
    _DPI_INIT = True
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        user32.SetProcessDpiAwarenessContext.restype = ctypes.wintypes.BOOL
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (HANDLE)-4
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = (ctypes.c_int,)
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if shcore.SetProcessDpiAwareness(2) == 0:
            return True
    except Exception:
        pass
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware.restype = ctypes.wintypes.BOOL
        return bool(user32.SetProcessDPIAware())
    except Exception:
        return False


def _is_64bit() -> bool:
    return ctypes.sizeof(ctypes.c_void_p) == 8


def get_window_exstyle(hwnd: int) -> int:
    if os.name != "nt" or not hwnd:
        return 0
    user32 = ctypes.windll.user32
    if _is_64bit():
        user32.GetWindowLongPtrW.argtypes = (ctypes.wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        return int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
    user32.GetWindowLongW.argtypes = (ctypes.wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = ctypes.wintypes.LONG
    return int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))


def set_window_exstyle(hwnd: int, style: int) -> int:
    if os.name != "nt" or not hwnd:
        return 0
    user32 = ctypes.windll.user32
    if _is_64bit():
        user32.SetWindowLongPtrW.argtypes = (ctypes.wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        return int(user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style))
    user32.SetWindowLongW.argtypes = (ctypes.wintypes.HWND, ctypes.c_int, ctypes.wintypes.LONG)
    user32.SetWindowLongW.restype = ctypes.wintypes.LONG
    return int(user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style))


def get_root_hwnd(tk_widget_id: int) -> int:
    if os.name != "nt" or not tk_widget_id:
        return int(tk_widget_id or 0)
    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = (ctypes.wintypes.HWND, ctypes.wintypes.UINT)
    user32.GetAncestor.restype = ctypes.wintypes.HWND
    root = user32.GetAncestor(tk_widget_id, 2)  # GA_ROOT = 2
    return int(root or tk_widget_id)


def apply_overlay_noactivate_topmost(hwnd: int) -> None:
    """Keep the HUD above the game and discoverable by desktop and window capture."""
    if os.name != "nt" or not hwnd:
        return
    try:
        style = get_window_exstyle(hwnd)
        set_window_exstyle(hwnd, (style & ~WS_EX_TOOLWINDOW) | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = (
            ctypes.wintypes.HWND,
            ctypes.wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.wintypes.UINT,
        )
        user32.SetWindowPos.restype = ctypes.wintypes.BOOL
        user32.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        user32.SetWindowDisplayAffinity.argtypes = (ctypes.wintypes.HWND, ctypes.wintypes.DWORD)
        user32.SetWindowDisplayAffinity.restype = ctypes.wintypes.BOOL
        user32.SetWindowDisplayAffinity(hwnd, WDA_NONE)
    except Exception:
        pass


def ensure_activatable_dialog(hwnd: int) -> None:
    """Ensure a Toplevel input dialog does NOT carry WS_EX_NOACTIVATE."""
    if os.name != "nt" or not hwnd:
        return
    try:
        style = get_window_exstyle(hwnd)
        cleaned = (style & ~WS_EX_NOACTIVATE) | WS_EX_TOPMOST
        if cleaned != style:
            set_window_exstyle(hwnd, cleaned)
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = (
            ctypes.wintypes.HWND,
            ctypes.wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.wintypes.UINT,
        )
        user32.SetWindowPos.restype = ctypes.wintypes.BOOL
        user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_FRAMECHANGED)
    except Exception:
        pass


def set_topmost_noactivate(hwnd: int, show_window: bool = False) -> None:
    if os.name != "nt" or not hwnd:
        return
    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = (
        ctypes.wintypes.HWND,
        ctypes.wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.wintypes.UINT,
    )
    user32.SetWindowPos.restype = ctypes.wintypes.BOOL
    flags = SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    if show_window:
        flags |= SWP_SHOWWINDOW
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, flags)


def activate_window_for_input(hwnd: int) -> bool:
    """Reliably bring a dialog to foreground and give it keyboard focus across threads."""
    if os.name != "nt" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = (ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD
    kernel32.GetCurrentThreadId.restype = ctypes.wintypes.DWORD
    user32.AttachThreadInput.argtypes = (ctypes.wintypes.DWORD, ctypes.wintypes.DWORD, ctypes.wintypes.BOOL)
    user32.AttachThreadInput.restype = ctypes.wintypes.BOOL
    user32.ShowWindow.argtypes = (ctypes.wintypes.HWND, ctypes.c_int)
    user32.ShowWindow.restype = ctypes.wintypes.BOOL
    user32.BringWindowToTop.argtypes = (ctypes.wintypes.HWND,)
    user32.BringWindowToTop.restype = ctypes.wintypes.BOOL
    user32.SetForegroundWindow.argtypes = (ctypes.wintypes.HWND,)
    user32.SetForegroundWindow.restype = ctypes.wintypes.BOOL
    user32.SetActiveWindow.argtypes = (ctypes.wintypes.HWND,)
    user32.SetActiveWindow.restype = ctypes.wintypes.HWND

    ensure_activatable_dialog(hwnd)
    fg = user32.GetForegroundWindow()
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
        user32.SetActiveWindow(hwnd)
        return ok or (user32.GetForegroundWindow() == hwnd)
    except Exception:
        return False
    finally:
        if attached and fg_tid and fg_tid != cur_tid:
            try:
                user32.AttachThreadInput(fg_tid, cur_tid, False)
            except Exception:
                pass


def restore_window_focus(hwnd: int | None) -> bool:
    """Restore keyboard focus back to an existing visible game window."""
    if os.name != "nt" or not hwnd:
        return False
    user32 = ctypes.windll.user32
    user32.IsWindow.argtypes = (ctypes.wintypes.HWND,)
    user32.IsWindow.restype = ctypes.wintypes.BOOL
    user32.IsWindowVisible.argtypes = (ctypes.wintypes.HWND,)
    user32.IsWindowVisible.restype = ctypes.wintypes.BOOL
    user32.IsIconic.argtypes = (ctypes.wintypes.HWND,)
    user32.IsIconic.restype = ctypes.wintypes.BOOL
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return False
    return activate_window_for_input(hwnd)


def _query_process_image_path(pid: int) -> str:
    if os.name != "nt" or pid <= 0:
        return ""
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = (ctypes.wintypes.DWORD, ctypes.wintypes.BOOL, ctypes.wintypes.DWORD)
    kernel32.OpenProcess.restype = ctypes.wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.LPWSTR,
        ctypes.POINTER(ctypes.wintypes.DWORD),
    )
    kernel32.QueryFullProcessImageNameW.restype = ctypes.wintypes.BOOL
    kernel32.CloseHandle.argtypes = (ctypes.wintypes.HANDLE,)
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf_len = ctypes.wintypes.DWORD(512)
        buf = ctypes.create_unicode_buffer(512)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(buf_len)):
            return str(buf.value)
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _query_process_name(pid: int) -> str:
    full = _query_process_image_path(pid)
    return Path(full).name if full else ""


def _enumerate_windows_win32(*, process_id: int | None = None) -> list[WindowCandidate]:
    if os.name != "nt":
        return []
    ensure_dpi_awareness()
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
    user32.IsWindowVisible.argtypes = (ctypes.wintypes.HWND,)
    user32.IsWindowVisible.restype = ctypes.wintypes.BOOL
    user32.IsIconic.argtypes = (ctypes.wintypes.HWND,)
    user32.IsIconic.restype = ctypes.wintypes.BOOL
    user32.GetWindowRect.argtypes = (ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT))
    user32.GetWindowRect.restype = ctypes.wintypes.BOOL
    user32.GetClientRect.argtypes = (ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.RECT))
    user32.GetClientRect.restype = ctypes.wintypes.BOOL
    user32.ClientToScreen.argtypes = (ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.POINT))
    user32.ClientToScreen.restype = ctypes.wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = (ctypes.wintypes.HWND,)
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = (ctypes.wintypes.HWND, ctypes.wintypes.LPWSTR, ctypes.c_int)
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = (ctypes.wintypes.HWND, ctypes.wintypes.LPWSTR, ctypes.c_int)
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = (ctypes.wintypes.HWND, ctypes.POINTER(ctypes.wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = ctypes.wintypes.DWORD

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    results: list[WindowCandidate] = []
    proc_cache: dict[int, tuple[str, str]] = {}

    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    user32.EnumWindows.argtypes = (WNDENUMPROC, ctypes.wintypes.LPARAM)
    user32.EnumWindows.restype = ctypes.wintypes.BOOL

    def callback(hwnd: int, _lparam: int) -> bool:
        try:
            visible = bool(user32.IsWindowVisible(hwnd))
            minimized = bool(user32.IsIconic(hwnd))
            if not visible or minimized:
                return True
            pid_dw = ctypes.wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_dw))
            pid = int(pid_dw.value)
            if process_id is not None and pid != process_id:
                return True
            wrect = ctypes.wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
                return True
            width = wrect.right - wrect.left
            height = wrect.bottom - wrect.top
            if process_id is None and (width < 320 or height < 200):
                return True

            tlen = user32.GetWindowTextLengthW(hwnd)
            title = ""
            if tlen > 0:
                tbuf = ctypes.create_unicode_buffer(tlen + 1)
                user32.GetWindowTextW(hwnd, tbuf, tlen + 1)
                title = tbuf.value

            cbuf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cbuf, len(cbuf))
            class_name = cbuf.value

            if pid not in proc_cache:
                exe_path = _query_process_image_path(pid)
                proc_cache[pid] = (Path(exe_path).name if exe_path else "", exe_path)
            pname, exe_path = proc_cache[pid]

            win_rect = (wrect.left, wrect.top, wrect.right, wrect.bottom)
            client_rect = win_rect
            crect = ctypes.wintypes.RECT()
            pt = ctypes.wintypes.POINT(0, 0)
            if user32.GetClientRect(hwnd, ctypes.byref(crect)) and user32.ClientToScreen(hwnd, ctypes.byref(pt)):
                if crect.right >= 320 and crect.bottom >= 200:
                    client_rect = (pt.x, pt.y, pt.x + crect.right, pt.y + crect.bottom)

            results.append(
                WindowCandidate(
                    hwnd=int(hwnd),
                    pid=pid,
                    process_name=pname,
                    title=title,
                    class_name=class_name,
                    window_rect=win_rect,
                    client_rect=client_rect,
                    visible=visible,
                    minimized=minimized,
                    is_foreground=(int(hwnd) == fg_hwnd),
                    executable_path=exe_path,
                )
            )
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return results


def get_current_process_window_rects() -> set[tuple[int, int, int, int]]:
    return {window.window_rect for window in _enumerate_windows_win32(process_id=os.getpid())}


def _score_gta_candidate(cand: WindowCandidate) -> tuple[int, Literal["legacy", "enhanced", "unknown"]] | None:
    if not cand.visible or cand.minimized:
        return None
    cw = cand.client_rect[2] - cand.client_rect[0]
    ch = cand.client_rect[3] - cand.client_rect[1]
    if cw < 320 or ch < 200:
        return None

    pname = cand.process_name.strip().lower()
    title_low = cand.title.strip().lower()
    cls_low = cand.class_name.strip().lower()

    if pname in EXCLUDED_PROCESS_NAMES:
        return None

    if pname in GTA_PROCESS_EDITIONS:
        edition = GTA_PROCESS_EDITIONS[pname]
        score = 100
        if cls_low in GTA_WINDOW_CLASSES:
            score += 30
        if "grand theft auto" in title_low:
            score += 20
        if cand.is_foreground:
            score += 10
        return score, edition

    # If process name is unreadable (e.g. elevated process) or renamed, allow class + title match
    if cls_low in GTA_WINDOW_CLASSES and ("grand theft auto v" in title_low or title_low in EXACT_GTA_TITLES):
        edition: Literal["legacy", "enhanced", "unknown"] = (
            "enhanced" if "enhanced" in title_low else ("legacy" if "legacy" in title_low else "unknown")
        )
        return (80 + (10 if cand.is_foreground else 0)), edition

    if not pname and title_low in EXACT_GTA_TITLES:
        edition = "enhanced" if "enhanced" in title_low else ("legacy" if "legacy" in title_low else "unknown")
        return (60 + (10 if cand.is_foreground else 0)), edition

    return None


def find_gta_window(
    *,
    foreground_only: bool = False,
    candidates_provider: Callable[[], list[WindowCandidate]] | None = None,
) -> GtaWindowInfo | None:
    """Locate a running visible GTA V (Legacy or Enhanced) game window."""
    candidates = candidates_provider() if candidates_provider is not None else _enumerate_windows_win32()
    best: tuple[int, int, GtaWindowInfo] | None = None
    for cand in candidates:
        if foreground_only and not cand.is_foreground:
            continue
        scored = _score_gta_candidate(cand)
        if scored is None:
            continue
        score, edition = scored
        cw = cand.client_rect[2] - cand.client_rect[0]
        ch = cand.client_rect[3] - cand.client_rect[1]
        ww = cand.window_rect[2] - cand.window_rect[0]
        wh = cand.window_rect[3] - cand.window_rect[1]
        borderless_like = abs(ww - cw) <= 2 and abs(wh - ch) <= 2
        info = GtaWindowInfo(
            hwnd=cand.hwnd,
            pid=cand.pid,
            process_name=cand.process_name,
            title=cand.title,
            class_name=cand.class_name,
            edition=edition,
            window_rect=cand.window_rect,
            client_rect=cand.client_rect,
            is_foreground=cand.is_foreground,
            likely_fullscreen_borderless=borderless_like,
            executable_path=cand.executable_path,
        )
        rank = (score, cw * ch)
        if best is None or rank > (best[0], best[1]):
            best = (score, cw * ch, info)
    return best[2] if best is not None else None


def get_foreground_gta_window(
    *,
    candidates_provider: Callable[[], list[WindowCandidate]] | None = None,
) -> GtaWindowInfo | None:
    return find_gta_window(foreground_only=True, candidates_provider=candidates_provider)


def is_gta_foreground(
    *,
    candidates_provider: Callable[[], list[WindowCandidate]] | None = None,
) -> bool:
    return get_foreground_gta_window(candidates_provider=candidates_provider) is not None


def get_virtual_screen_rect() -> tuple[int, int, int, int]:
    if os.name != "nt":
        return (0, 0, 1920, 1080)
    ensure_dpi_awareness()
    user32 = ctypes.windll.user32
    left = int(user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    top = int(user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    w = int(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)) or 1920
    h = int(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)) or 1080
    return (left, top, left + w, top + h)


def list_monitor_work_areas() -> list[tuple[int, int, int, int]]:
    """Return list of (left, top, right, bottom) work areas across all active displays."""
    if os.name != "nt":
        return [(0, 0, 1920, 1080)]
    ensure_dpi_awareness()
    user32 = ctypes.windll.user32

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.wintypes.DWORD),
            ("rcMonitor", ctypes.wintypes.RECT),
            ("rcWork", ctypes.wintypes.RECT),
            ("dwFlags", ctypes.wintypes.DWORD),
        ]

    MONITORENUMPROC = ctypes.WINFUNCTYPE(
        ctypes.wintypes.BOOL,
        ctypes.wintypes.HMONITOR,
        ctypes.wintypes.HDC,
        ctypes.POINTER(ctypes.wintypes.RECT),
        ctypes.wintypes.LPARAM,
    )
    user32.EnumDisplayMonitors.argtypes = (
        ctypes.wintypes.HDC,
        ctypes.c_void_p,
        MONITORENUMPROC,
        ctypes.wintypes.LPARAM,
    )
    user32.EnumDisplayMonitors.restype = ctypes.wintypes.BOOL
    user32.GetMonitorInfoW.argtypes = (ctypes.wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
    user32.GetMonitorInfoW.restype = ctypes.wintypes.BOOL

    areas: list[tuple[int, int, int, int]] = []

    def cb(hmon, _hdc, _rect, _lparam) -> bool:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            if (r.right - r.left) >= 200 and (r.bottom - r.top) >= 200:
                areas.append((r.left, r.top, r.right, r.bottom))
        return True

    try:
        user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    except Exception:
        pass
    return areas or [get_virtual_screen_rect()]


def clamp_window_geometry(
    x: int,
    y: int,
    width: int,
    height: int,
    monitors: list[tuple[int, int, int, int]] | None = None,
) -> tuple[int, int]:
    """Clamp (x, y) so the window fits cleanly inside the nearest active monitor work area."""
    areas = monitors or list_monitor_work_areas()
    if not areas:
        return max(0, x), max(0, y)

    cx = x + width / 2.0
    cy = y + height / 2.0

    def _dist_sq_to_rect(rect: tuple[int, int, int, int]) -> float:
        l, t, r, b = rect
        px = min(max(cx, float(l)), float(r))
        py = min(max(cy, float(t)), float(b))
        return (cx - px) ** 2 + (cy - py) ** 2

    l, t, r, b = min(areas, key=_dist_sq_to_rect)
    max_x = max(l, r - width)
    max_y = max(t, b - height)
    return min(max(x, l), max_x), min(max(y, t), max_y)


def default_overlay_position(
    width: int,
    height: int,
    gta_window: GtaWindowInfo | None = None,
    monitors: list[tuple[int, int, int, int]] | None = None,
) -> tuple[int, int]:
    areas = monitors or list_monitor_work_areas()
    if gta_window is not None:
        cl, ct, cr, cb = gta_window.client_rect
        x = cr - width - 20
        y = ct + 24
        return clamp_window_geometry(x, y, width, height, areas)
    l, t, r, _b = areas[0] if areas else (0, 0, 1920, 1080)
    return clamp_window_geometry(r - width - 20, t + 24, width, height, areas)


def _runtime_temp_dir() -> Path:
    return Path(os.environ.get("TEMP") or tempfile.gettempdir())


def wakeup_signal_path() -> Path:
    return _runtime_temp_dir() / "gtav_ai_copilot_wakeup.signal"


def write_wakeup_signal() -> Path:
    path = wakeup_signal_path()
    path.write_text(str(time.time()), encoding="utf-8")
    return path


def consume_wakeup_signal() -> bool:
    path = wakeup_signal_path()
    if not path.is_file():
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


class SingleInstanceLock:
    """File-backed single instance lock so duplicate launches wake the running HUD."""

    def __init__(self, lock_path: Path | None = None) -> None:
        self.lock_path = lock_path or (_runtime_temp_dir() / "gtav_ai_copilot.lock")
        self._fd: int | None = None
        self._acquired: bool = False

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        fd = os.open(str(self.lock_path), flags, 0o666)
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid():<16}\n".encode("ascii"))
            self._fd = fd
            self._acquired = True
            return True
        except OSError:
            try:
                os.close(fd)
            except OSError:
                pass
            self._fd = None
            self._acquired = False
            return False

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            if self._acquired:
                if os.name == "nt":
                    import msvcrt

                    os.lseek(self._fd, 0, os.SEEK_SET)
                    msvcrt.locking(self._fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
            self._acquired = False

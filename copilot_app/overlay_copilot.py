"""Desktop HUD overlay, question/correction dialog, hotkey settings, and tactical coordinator UI."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from dataclasses import replace
from datetime import datetime
import importlib.util
import os
from pathlib import Path
import queue
import site
import sys
import time
import traceback
from tkinter import (
    BOTH,
    END,
    LEFT,
    RIGHT,
    BooleanVar,
    Button,
    Canvas,
    Checkbutton,
    DoubleVar,
    Entry,
    Frame,
    Label,
    Radiobutton,
    Scale,
    Scrollbar,
    StringVar,
    Text,
    Tk,
    Toplevel,
    X,
)
from typing import Any

if __package__:
    from .async_guide import AsyncGuideController, TIER_ORDER
    from .capture_and_telemetry import (
        TelemetryDiagnostic,
        diagnose_telemetry_environment,
        read_telemetry_with_meta,
        telemetry_path,
    )
    from .deepseek_client import load_api_env
    from .evasion_copilot import (
        EvasionGuidance,
        EvasionTracker,
        bearing_to_direction_label,
        build_clear_command_payload,
        compute_relative_bearing_deg_z_up,
        gta_heading_to_bearing,
        load_evasion_spots,
        normalize_telemetry,
        push_frame_to_seamless_hub_async,
        to_unified_telemetry_frame,
        write_gtav_commands_file,
    )
    from .hotkeys import (
        CopilotSettings,
        HotkeyDispatcher,
        WM_ACTIVATEAPP,
        WM_HOTKEY,
        WM_INPUT,
        extract_raw_keyboard_win32,
        load_settings,
        parse_hotkey,
        save_settings,
    )
    from .mission_guidance import CoordinatedGuidance, HintLevel, MissionCoordinator
    from .wanted_knowledge import wanted_context_for_api
    from .win32_utils import (
        activate_window_for_input,
        apply_overlay_noactivate_topmost,
        clamp_window_geometry,
        consume_wakeup_signal,
        default_overlay_position,
        ensure_dpi_awareness,
        find_gta_window,
        GtaWindowInfo,
        get_foreground_gta_window,
        get_root_hwnd,
        list_monitor_work_areas,
        restore_window_focus,
        set_topmost_noactivate,
    )
else:
    from async_guide import AsyncGuideController, TIER_ORDER
    from capture_and_telemetry import (
        TelemetryDiagnostic,
        diagnose_telemetry_environment,
        read_telemetry_with_meta,
        telemetry_path,
    )
    from deepseek_client import load_api_env
    from evasion_copilot import (
        EvasionGuidance,
        EvasionTracker,
        bearing_to_direction_label,
        build_clear_command_payload,
        compute_relative_bearing_deg_z_up,
        gta_heading_to_bearing,
        load_evasion_spots,
        normalize_telemetry,
        push_frame_to_seamless_hub_async,
        to_unified_telemetry_frame,
        write_gtav_commands_file,
    )
    from hotkeys import (
        CopilotSettings,
        HotkeyDispatcher,
        WM_ACTIVATEAPP,
        WM_HOTKEY,
        WM_INPUT,
        extract_raw_keyboard_win32,
        load_settings,
        parse_hotkey,
        save_settings,
    )
    from mission_guidance import CoordinatedGuidance, HintLevel, MissionCoordinator
    from wanted_knowledge import wanted_context_for_api
    from win32_utils import (
        activate_window_for_input,
        apply_overlay_noactivate_topmost,
        clamp_window_geometry,
        consume_wakeup_signal,
        default_overlay_position,
        ensure_dpi_awareness,
        find_gta_window,
        GtaWindowInfo,
        get_foreground_gta_window,
        get_root_hwnd,
        list_monitor_work_areas,
        restore_window_focus,
        set_topmost_noactivate,
    )

from data_kb.rag_retriever import get_mission_guide_for_api

ROOT = Path(__file__).resolve().parent
COPILOT_ROOT = ROOT.parent
ENV_PATH = COPILOT_ROOT / ".env"
ERROR_LOG_PATH = COPILOT_ROOT / ".runtime" / "copilot_error.log"


def bootstrap_local_venv_site_packages() -> bool:
    """If global Python lacks `mss`/`PIL`, reuse compatible local `.venv` site-packages offline."""
    if importlib.util.find_spec("mss") is not None and importlib.util.find_spec("PIL") is not None:
        return True

    venv_root = COPILOT_ROOT / ".venv"
    venv_sp = venv_root / "Lib" / "site-packages"
    if not venv_sp.is_dir():
        return False

    cfg = venv_root / "pyvenv.cfg"
    cur_mm = f"{sys.version_info.major}.{sys.version_info.minor}."
    if cfg.is_file():
        try:
            for raw in cfg.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                if "=" not in raw:
                    continue
                k, v = raw.split("=", 1)
                if k.strip().lower() in ("version", "version_info"):
                    ver = v.strip()
                    if ver and not ver.startswith(cur_mm):
                        return False
        except OSError:
            pass

    if str(venv_sp) not in sys.path:
        site.addsitedir(str(venv_sp))
    return importlib.util.find_spec("mss") is not None and importlib.util.find_spec("PIL") is not None


def log_runtime_error(context: str, exc: BaseException | None = None, tb_text: str | None = None) -> Path:
    """Persist startup/UI tracebacks under `.runtime/copilot_error.log` for windowless debugging."""
    ERROR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if tb_text is None and exc is not None:
        tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    body = (tb_text or "(no traceback)").strip()
    entry = f"[{stamp}] [{context}]\n{body}\n" + ("-" * 60) + "\n"
    try:
        with ERROR_LOG_PATH.open("a", encoding="utf-8") as fp:
            fp.write(entry)
    except OSError:
        pass
    return ERROR_LOG_PATH


bootstrap_local_venv_site_packages()

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    import mss
except ImportError:
    mss = None


WINDOW_SUBCLASS_ID = 0x475441
HOTKEY_LABEL = "Num 1 / F8"
WM_MOUSEACTIVATE = 0x0021
MA_NOACTIVATE = 3
HUD_WIDTH = 440
HUD_MAX_WIDTH = 660
NAV_ICON_SIZE = 66


def load_local_env() -> None:
    load_api_env(ENV_PATH)


def format_num(value: object, digits: int = 1) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return "?"


def telemetry_age_seconds(data: dict) -> float | None:
    timestamp = data.get("timestamp")
    if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool):
        ts_ms = float(timestamp) * 1000.0 if float(timestamp) < 1e11 else float(timestamp)
        return max(0.0, (time.time() * 1000.0 - ts_ms) / 1000.0)
    return None


def gta_foreground_window() -> int | None:
    """Return the foreground GTA V (Legacy or Enhanced) HWND, or None."""
    win = get_foreground_gta_window()
    return win.hwnd if win is not None else None


def local_guidance(data: dict, age_seconds: float | None) -> str:
    if not data or age_seconds is None or age_seconds >= 5:
        return "下一步：离线画面/问答模式；按 Num 1 / F8 分析当前游戏窗口，或按 2 / F9 提问。"
    objectives = data.get("active_objectives") or []
    if any(isinstance(t, dict) and t.get("has_gps_route") is True for t in objectives):
        return "下一步：沿小地图导航线前往当前目标标记。"
    if data.get("is_mission_active"):
        return "下一步：关注屏幕底部任务目标与当前阶段提示；需要确认时按 Num 1 / F8。"
    return "下一步：自由探索中；打开暂停地图寻找可接任务标记。"


class Overlay:
    def __init__(
        self,
        *,
        start_hidden: bool = False,
        reset_position: bool = False,
        settings_path: Path | None = None,
        enable_windows_hooks: bool = True,
    ) -> None:
        ensure_dpi_awareness()
        self.settings_path = settings_path
        self.settings: CopilotSettings = load_settings(settings_path)
        self._enable_windows_hooks = enable_windows_hooks

        self.root = Tk()
        self.root.title("引路人 - GTA V AI 战术助手")
        self.root.configure(bg="#101416")
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", self.settings.hud_alpha)
        self.root.overrideredirect(True)
        self.root.update_idletasks()

        if reset_position:
            self.settings.hud_x = self.settings.hud_y = None
        self._hud_geometry: tuple[int, int, int, int] | None = None
        self._hud_game_window = find_gta_window(foreground_only=False)
        self._dragging = False
        self._telemetry_expanded = False
        self._showing_local_advice = True

        self.hud_visible: bool = not start_hidden
        self._closed: bool = False
        self._window_handler = None
        self._window_handle: int | None = None
        self._ui_action_queue: queue.Queue[str] = queue.Queue()

        self.question_window: Toplevel | None = None
        self.question_entry: Entry | None = None
        self.correction_entry: Entry | None = None
        self.question_send: Button | None = None
        self._question_opened_mono: float = 0.0
        self._question_return_hwnd: int | None = None
        self.settings_window: Toplevel | None = None

        self.evasion_tracker = EvasionTracker(spots=load_evasion_spots())
        self.mission_coordinator = MissionCoordinator(self.evasion_tracker)
        self.async_guide = AsyncGuideController()
        self._visible_answer_request_id: int | None = None
        self._last_coordinated: CoordinatedGuidance | None = None
        self._cutscene_active = False
        self._evasion_commands_path: Path | None = None
        self._last_telem_diag: TelemetryDiagnostic | None = None
        self._last_telem_diag_mono: float = 0.0
        self._current_tier: HintLevel = "direction"

        self.hotkey_dispatcher = HotkeyDispatcher(
            on_action=lambda act: self._ui_action_queue.put(act),
            is_gta_foreground_fn=lambda: gta_foreground_window() is not None,
            is_question_open_fn=lambda: self.question_window is not None,
        )

        self.build_ui()
        self._fit_hud()
        self.root.report_callback_exception = self._handle_tk_callback_exception
        if start_hidden:
            self.root.withdraw()

        self._timers: dict[str, str] = {}
        self._schedule_timer("telemetry", 200, self.refresh_telemetry)
        self._timers["init_overlay"] = self.root.after_idle(self.configure_windows_overlay)
        self._schedule_timer("ui_events", 40, self._poll_ui_events)
        self._schedule_timer("fallback_hotkeys", 35, self._poll_fallback_hotkeys)
        self.root.protocol("WM_DELETE_WINDOW", self.close)

    def _schedule_timer(self, name: str, delay_ms: int, callback: Any) -> str:
        prev = self._timers.pop(name, None)
        if prev is not None:
            try:
                self.root.after_cancel(prev)
            except Exception:
                pass
        aid = self.root.after(delay_ms, callback)
        self._timers[name] = aid
        return aid

    def _handle_tk_callback_exception(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        tb_text = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
        log_runtime_error("tk_callback", tb_text=tb_text)
        if sys.stderr is not None:
            sys.stderr.write(tb_text)

    def _fit_hud(self) -> None:
        # Match the shared HUD's content-driven height and client-rect anchoring in Tk pixels.
        work_areas = list_monitor_work_areas()
        x, y = self.settings.hud_x, self.settings.hud_y
        if self._dragging:
            x, y = self.root.winfo_x(), self.root.winfo_y()
        anchored_game = self._hud_game_window if x is None or y is None else None
        if x is None or y is None:
            x, y = default_overlay_position(HUD_WIDTH, 1, anchored_game, work_areas)

        def distance_to_area(area: tuple[int, int, int, int]) -> int:
            left, top, right, bottom = area
            cx = x + HUD_WIDTH // 2
            return (cx - min(max(cx, left), right)) ** 2 + (y - min(max(y, top), bottom)) ** 2

        left, top, right, bottom = min(work_areas, key=distance_to_area)
        if anchored_game is not None:
            cl, ct, cr, cb = anchored_game.client_rect
            visible = max(left, cl), max(top, ct), min(right, cr), min(bottom, cb)
            if visible[2] - visible[0] >= 320 and visible[3] - visible[1] >= 420:
                left, top, right, bottom = visible
        scale = max(1.0, float(self.root.tk.call("tk", "scaling")) / (96 / 72))
        width = min(round(HUD_WIDTH * scale), HUD_MAX_WIDTH, right - left)
        if self._hud_geometry is None or width != self._hud_geometry[0]:
            nav_wrap = width - NAV_ICON_SIZE - 48
            for label in (self.nav_action, self.nav_meta, self.next_step):
                label.configure(wraplength=nav_wrap)
            self.tier_label.configure(wraplength=width - 110)
        self.root.update_idletasks()
        if self.advice.winfo_width() > 80:
            wrapped = self.advice.count("1.0", "end-1c", "displaylines")
            rows = min(11, max(4, 1 + (wrapped[0] if wrapped else 0)))
            if int(self.advice.cget("height")) != rows:
                self.advice.configure(height=rows)
                self.root.update_idletasks()
        height = min(self.root.winfo_reqheight(), bottom - top)
        if anchored_game is not None or self.settings.hud_x is None or self.settings.hud_y is None:
            if not self._dragging:
                x, y = right - width - 16, top + 16
        x, y = clamp_window_geometry(x, y, width, height, [(left, top, right, bottom)])
        geometry = (width, height, x, y)
        if geometry != self._hud_geometry:
            self.root.geometry(f"{width}x{height}+{x}+{y}")
            self._hud_geometry = geometry

    def build_ui(self) -> None:
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(4, weight=3, minsize=108)
        self.root.grid_rowconfigure(5, weight=1)
        header = Frame(self.root, bg="#101416")
        header.grid(row=0, column=0, sticky="ew", padx=10, pady=(8, 6))
        title = Label(
            header,
            text="GTA V · 引路人",
            fg="#a4c6a8",
            bg="#101416",
            font=("Segoe UI", 10, "bold"),
        )
        title.pack(side=LEFT)
        for widget in (header, title):
            widget.bind("<ButtonPress-1>", self.drag_start)
            widget.bind("<B1-Motion>", self.drag_move)
            widget.bind("<ButtonRelease-1>", self.drag_end)

        Button(
            header,
            text="×",
            command=self.close,
            fg="#f2d6d6",
            bg="#4a2222",
            activebackground="#6b2e2e",
            bd=0,
            width=3,
        ).pack(side=RIGHT, padx=(3, 0))
        Button(
            header,
            text="—",
            command=self.hide_hud,
            fg="#d6dada",
            bg="#293033",
            activebackground="#3a4649",
            bd=0,
            width=3,
        ).pack(side=RIGHT, padx=(3, 0))
        Button(
            header,
            text="⚙",
            command=self.open_settings,
            fg="#d6dada",
            bg="#293033",
            activebackground="#3a4649",
            bd=0,
            width=3,
        ).pack(side=RIGHT)

        self.telemetry_button = Button(
            header, text="遥测 ▸", command=self.toggle_telemetry,
            fg="#dce6dd", bg="#293033", activebackground="#3a4649",
            bd=0, padx=6, font=("Segoe UI", 9),
        )
        self.telemetry_button.pack(side=RIGHT, padx=(0, 5))

        self.nav_panel = Frame(self.root, bg="#0b4e30", highlightbackground="#ffffff", highlightthickness=2)
        self.nav_panel.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 6))
        self.nav_panel.grid_remove()
        self.nav_canvas = Canvas(self.nav_panel, width=NAV_ICON_SIZE, height=NAV_ICON_SIZE, bg="#0b4e30", highlightthickness=0)
        self.nav_canvas.pack(side=LEFT, padx=(6, 8), pady=6)
        nav_text_col = Frame(self.nav_panel, bg="#0b4e30")
        nav_text_col.pack(side=LEFT, fill=BOTH, expand=True, padx=(0, 8), pady=6)
        self.nav_action = Label(
            nav_text_col,
            text="战术导航就绪",
            justify=LEFT,
            anchor="nw",
            fg="#ffffff",
            bg="#0b4e30",
            font=("Segoe UI", 11, "bold"),
            wraplength=300,
        )
        self.nav_action.pack(fill=X, anchor="nw")
        self.nav_meta = Label(
            nav_text_col,
            text="等待目标或通缉状态…",
            justify=LEFT,
            anchor="nw",
            fg="#e6f4ea",
            bg="#0b4e30",
            font=("Segoe UI", 8),
            wraplength=300,
        )
        self.nav_meta.pack(fill=X, anchor="nw", pady=(3, 0))
        self.draw_nav_arrow("none", "#ffffff", "#0b4e30")

        self.next_step = Label(
            nav_text_col,
            justify=LEFT,
            anchor="nw",
            fg="#dce6dd",
            bg="#0b4e30",
            font=("Segoe UI", 9),
        )

        btn_row = Frame(self.root, bg="#101416")
        btn_row.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 6))
        btn_row.grid_columnconfigure((0, 1, 2), weight=1, uniform="hud_actions")
        self.btn_progressive = Button(
            btn_row,
            text=f"渐进 ({self.settings.progressive_guide})",
            command=self.trigger_progressive_guide,
            fg="#101416",
            bg="#a4c6a8",
            activebackground="#c0dfc4",
            bd=0,
            font=("Segoe UI", 9, "bold"),
            pady=6,
        )
        self.btn_progressive.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.btn_analyze = Button(
            btn_row,
            text=f"看图分析 ({self.settings.screen_analyze})",
            command=self.request_analysis,
            fg="#dce6dd",
            bg="#244235",
            activebackground="#315847",
            bd=0,
            font=("Segoe UI", 9, "bold"),
            pady=6,
        )
        self.btn_analyze.grid(row=0, column=1, sticky="ew", padx=(0, 4))

        self.btn_question = Button(
            btn_row,
            text=f"提问 ({self.settings.quick_ask})",
            command=self.open_question,
            fg="#dce6dd",
            bg="#293033",
            activebackground="#3a4649",
            bd=0,
            font=("Segoe UI", 9),
            pady=6,
        )
        self.btn_question.grid(row=0, column=2, sticky="ew")

        adv_hdr = Frame(self.root, bg="#101416")
        adv_hdr.grid(row=3, column=0, sticky="ew", padx=12)
        self.tier_label = Label(
            adv_hdr,
            text="L1 行动",
            fg="#a4c6a8",
            bg="#101416",
            anchor="w",
            justify=LEFT,
            font=("Segoe UI", 9, "bold"),
        )
        self.tier_label.pack(side=LEFT)
        self.correction_badge = Label(
            adv_hdr,
            text="",
            fg="#ffd166",
            bg="#101416",
            anchor="e",
            font=("Segoe UI", 8),
        )
        self.correction_badge.pack(side=RIGHT)

        advice_frame = Frame(self.root, bg="#182022")
        advice_frame.grid(row=4, column=0, sticky="nsew", padx=10, pady=(3, 8))
        self.advice = self._build_scrollable_text(advice_frame, height=5, font_size=10)
        self.set_advice("按「看图分析」确认当前任务，或直接向引路人提问。", local=True)

        self.telemetry_frame = Frame(self.root, bg="#182022")
        self.telemetry_frame.grid(row=5, column=0, sticky="ew", padx=10, pady=(0, 8))
        self.telemetry = self._build_scrollable_text(self.telemetry_frame, height=5, font_size=9)
        self.telemetry_frame.grid_remove()

    @staticmethod
    def _build_scrollable_text(parent: Frame, *, height: int, font_size: int) -> Text:
        scrollbar = Scrollbar(parent, orient="vertical", takefocus=False)
        scrollbar.pack(side=RIGHT, fill="y")
        text = Text(
            parent, width=1, height=height, wrap="word", font=("Segoe UI", font_size),
            bg="#182022", fg="#f0f2ed", relief="flat", borderwidth=0,
            padx=10, pady=7, state="disabled", yscrollcommand=scrollbar.set,
        )
        scrollbar.configure(command=text.yview)
        text.pack(side=LEFT, fill=BOTH, expand=True)
        return text

    def toggle_telemetry(self) -> None:
        self._telemetry_expanded = not self._telemetry_expanded
        self.telemetry_button.configure(text="遥测 ▾" if self._telemetry_expanded else "遥测 ▸")
        if self._telemetry_expanded:
            self.telemetry_frame.grid()
        else:
            self.telemetry_frame.grid_remove()
        self._fit_hud()

    def _refresh_button_labels(self) -> None:
        self.btn_progressive.configure(text=f"渐进 ({self.settings.progressive_guide})")
        self.btn_analyze.configure(text=f"看图分析 ({self.settings.screen_analyze})")
        self.btn_question.configure(text=f"提问 ({self.settings.quick_ask})")

    def drag_start(self, event: Any) -> None:
        self._dragging = True
        self._drag_moved = False
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def drag_move(self, event: Any) -> None:
        nx, ny = clamp_window_geometry(
            event.x_root - self._drag_x,
            event.y_root - self._drag_y,
            self.root.winfo_width(),
            self.root.winfo_height(),
        )
        if (nx, ny) == (self.root.winfo_x(), self.root.winfo_y()):
            return
        self._drag_moved = True
        self.root.geometry(f"+{nx}+{ny}")
        self._hud_geometry = None

    def drag_end(self, _event: Any) -> None:
        self._dragging = False
        if not self._drag_moved:
            return
        self.settings.hud_x = self.root.winfo_x()
        self.settings.hud_y = self.root.winfo_y()
        try:
            save_settings(self.settings, self.settings_path)
        except OSError:
            pass

    def draw_nav_arrow(self, arrow_kind: str, color: str = "#ffffff", bg_color: str = "#0b4e30") -> None:
        c = self.nav_canvas
        c.configure(bg=bg_color)
        c.delete("all")
        c.create_rectangle(4, 4, 88, 88, outline="#ffffff", width=2)
        if arrow_kind == "left":
            c.create_line(64, 74, 64, 36, 22, 36, fill=color, width=10, joinstyle="round", capstyle="round")
            c.create_polygon(12, 36, 34, 18, 34, 54, fill=color, outline=color)
        elif arrow_kind == "right":
            c.create_line(28, 74, 28, 36, 70, 36, fill=color, width=10, joinstyle="round", capstyle="round")
            c.create_polygon(80, 36, 58, 18, 58, 54, fill=color, outline=color)
        elif arrow_kind == "up":
            c.create_line(46, 76, 46, 24, fill=color, width=10, capstyle="round")
            c.create_polygon(46, 12, 26, 36, 66, 36, fill=color, outline=color)
        elif arrow_kind == "uturn":
            c.create_line(64, 72, 64, 28, 28, 28, 28, 58, fill=color, width=9, joinstyle="round", capstyle="round")
            c.create_polygon(28, 74, 14, 52, 42, 52, fill=color, outline=color)
        elif arrow_kind == "hold":
            c.create_polygon(28, 12, 64, 12, 80, 28, 80, 64, 64, 80, 28, 80, 12, 64, 12, 28, fill="#0e6f45", outline="#ffffff", width=2)
            c.create_rectangle(31, 28, 41, 64, fill="#ffffff", outline="#ffffff")
            c.create_rectangle(51, 28, 61, 64, fill="#ffffff", outline="#ffffff")
        elif arrow_kind in ("bail", "caution"):
            c.create_polygon(46, 12, 12, 76, 80, 76, fill="#8b1e1e", outline="#ffffff", width=3)
            c.create_line(46, 30, 46, 54, fill="#ffffff", width=7, capstyle="round")
            c.create_oval(41, 61, 51, 70, fill="#ffffff", outline="#ffffff")
        else:
            c.create_oval(38, 38, 54, 54, fill="#73877f", outline="#ffffff", width=2)
        c.scale("all", 0, 0, NAV_ICON_SIZE / 92, NAV_ICON_SIZE / 92)

    @staticmethod
    def _arrow_from_bearing(bearing_deg: float | None) -> str:
        if bearing_deg is None:
            return "none"
        angle = ((bearing_deg + 180.0) % 360.0) - 180.0
        if abs(angle) <= 25:
            return "up"
        if abs(angle) >= 145:
            return "uturn"
        return "right" if angle > 0 else "left"

    def update_vehicle_nav(self, coordinated: CoordinatedGuidance, data: dict, telemetry_ok: bool) -> None:
        g = coordinated.evasion
        m = coordinated.mission
        loc = (data.get("location") or {}) if data else {}

        if not telemetry_ok:
            arrow_kind, color, bg_color = "none", "#ffffff", "#1d272a"
            action_text, meta_text = "", ""
        elif g.active:
            banner = g.command_payload["hud_banner"]
            signal = banner["arrow"]
            arrow_kind = self._arrow_from_bearing(banner["bearing_deg"]) if signal == "NAV" else signal.lower()
            color = "#ffffff"
            bg_color = {"hold": "#0b4e30", "bail": "#7a1c1c", "caution": "#7a1c1c"}.get(arrow_kind, "#7a4a0b")
            action_text = banner["text"]
            if g.recommended_spot:
                dir_note = f"{g.direction_label} · 约 {g.distance_m:.0f} 米"
            elif signal == "NAV":
                dir_note = f"向{g.direction_label}远离警力，沿实际通路移动"
            elif signal == "NONE":
                dir_note = "方向待确认，观察小地图警标"
            else:
                dir_note = g.phase_label
            veh_tag = " | 保留任务车" if m.constraints.preserve_vehicle else ""
            meta_text = f"⭐ {g.wanted_level}星 · {dir_note}{veh_tag}"
        else:
            objectives = data.get("active_objectives") or []
            objective = next(
                (o for o in objectives if isinstance(o, dict) and o.get("role") == "Destination_Route"),
                objectives[0] if objectives and isinstance(objectives[0], dict) else None,
            )
            heading = gta_heading_to_bearing(loc.get("heading"))
            if objective and all(k in loc for k in ("x", "y")) and all(k in objective for k in ("x", "y")) and heading is not None:
                bearing = compute_relative_bearing_deg_z_up(
                    float(loc["x"]),
                    float(loc["y"]),
                    float(heading),
                    float(objective["x"]),
                    float(objective["y"]),
                )
                arrow_kind = self._arrow_from_bearing(bearing)
                color, bg_color = "#ffffff", "#1e3a5f"
                dist_m = objective.get("distance_m")
                dist_str = f" {int(round(float(dist_m)))}m" if isinstance(dist_m, (int, float)) else ""
                action_text = f"{bearing_to_direction_label(bearing)}{dist_str}"
                meta_text = f"{m.substage_label}\n目标: {objective.get('name') or '任务标记'}"
            else:
                arrow_kind, color, bg_color = "none", "#ffffff", "#182022"
                action_text = m.phase_label
                meta_text = m.substage_label

        self.nav_panel.configure(bg=bg_color)
        self.nav_action.master.configure(bg=bg_color)
        self.draw_nav_arrow(arrow_kind, color, bg_color)
        self.nav_action.configure(text=action_text, fg=color, bg=bg_color)
        self.nav_meta.configure(text=meta_text, bg=bg_color)
        if telemetry_ok and (g.active or arrow_kind != "none"):
            self.nav_panel.grid()
        else:
            self.nav_panel.grid_remove()
        if g.active and telemetry_ok:
            self.next_step.configure(text=g.primary_action, bg=bg_color)
            if not self.next_step.winfo_manager():
                self.next_step.pack(fill=X, pady=(3, 0))
        else:
            self.next_step.pack_forget()

    def _publish_evasion_commands(self, guidance: EvasionGuidance) -> None:
        try:
            if guidance.active:
                self._evasion_commands_path = write_gtav_commands_file(guidance)
            elif self._evasion_commands_path is not None:
                clear = replace(guidance, command_payload=build_clear_command_payload())
                write_gtav_commands_file(clear, self._evasion_commands_path)
                self._evasion_commands_path = None
        except OSError:
            # The desktop arrow still works while the game's command file is unavailable.
            pass

    def refresh_telemetry(self) -> None:
        if self._closed:
            return

        data, age_seconds, t_status = read_telemetry_with_meta(stale_threshold_sec=5.0)
        telemetry_ok = (t_status == "fresh")
        gta_win = find_gta_window(foreground_only=False)
        self._hud_game_window = gta_win

        win_txt = "未检测到 GTA 窗口"
        if gta_win is not None:
            edition = {"enhanced": "Enhanced", "legacy": "Legacy"}.get(gta_win.edition, "版本未确认")
            win_txt = f"GTA V ({edition}) {'前台' if gta_win.is_foreground else '后台'}"
        telem_txt = (
            "遥测正常"
            if telemetry_ok
            else (f"遥测过期({age_seconds:.0f}s)" if t_status == "stale" and age_seconds is not None else "离线模式(无实时遥测)")
        )
        cutscene_active = telemetry_ok and data.get("is_cutscene_active") is True
        if cutscene_active != self._cutscene_active:
            self._cutscene_active = cutscene_active
            if cutscene_active:
                self._close_question()
                self.root.withdraw()
                self.mission_coordinator.context_epoch += 1
            elif self.hud_visible:
                self.show_hud()

        coordinated = self.mission_coordinator.evaluate(
            data if telemetry_ok else None,
            telemetry_stale=not telemetry_ok,
            hint_level=self._current_tier,
        )
        if self.async_guide.epoch != self.mission_coordinator.context_epoch:
            self.async_guide.invalidate_context(self.mission_coordinator.context_epoch)
        if coordinated.reset_reason:
            self._current_tier = "direction"
            if not coordinated.evasion.active:
                self._showing_local_advice = True
            self._update_tier_header()
        if coordinated.reset_reason in ("mission_started",) or (
            coordinated.reset_reason and coordinated.reset_reason.startswith("mission_switched")
        ):
            if coordinated.mission.briefing and self.hud_visible and not self._cutscene_active:
                self.set_advice(f"{coordinated.l1_text}\n\n{coordinated.mission.briefing}")

        self._last_coordinated = coordinated
        self._publish_evasion_commands(coordinated.evasion)

        if telemetry_ok and data:
            self._last_telem_diag = None
            loc = data.get("location") or {}
            status = data.get("player_status") or {}
            speed_mps = loc.get("speed_mps")
            speed_text = f" · {float(speed_mps) * 3.6:.0f} km/h" if isinstance(speed_mps, (int, float)) else ""
            telem_block = (
                f"👤 {data.get('protagonist', '?')} | ❤️ {status.get('hp', '?')}/{status.get('max_hp', '?')} 护甲 {status.get('armor', '?')} | ⭐ {status.get('wanted_level', '?')}{speed_text}\n"
                f"📍 {loc.get('zone_name', '?')} · {loc.get('street_name', '?')}\n"
                f"🎯 {coordinated.mission.mission_title} · 阶段: {coordinated.mission.phase_label}"
            )
            unified = to_unified_telemetry_frame(data)
            push_frame_to_seamless_hub_async(unified)
        else:
            now_mono = time.monotonic()
            if self._last_telem_diag is None or (now_mono - self._last_telem_diag_mono) >= 3.0:
                self._last_telem_diag = diagnose_telemetry_environment(
                    running_win=gta_win,
                    telemetry_status=t_status,
                )
                self._last_telem_diag_mono = now_mono
            diag = self._last_telem_diag
            diag_line = diag.summary if diag else f"{telemetry_path().name} 未更新或未启用加载器"
            hint_line = diag.action_hint if (diag and diag.action_hint) else f"仍可使用画面分析 ({self.settings.screen_analyze}/Num1) 与提问 ({self.settings.quick_ask}/2)"
            telem_block = (
                f"📡 原因: {diag_line}\n"
                f"💡 建议: {hint_line}"
            )

        telem_text = f"{win_txt} · {telem_txt}\n{telem_block}\n{self.hotkey_dispatcher.format_status_summary()}"
        if self.telemetry.get("1.0", "end-1c") != telem_text:
            scroll = self.telemetry.yview()[0]
            self.telemetry.configure(state="normal")
            self.telemetry.delete("1.0", END)
            self.telemetry.insert(END, telem_text)
            self.telemetry.configure(state="disabled")
            self.telemetry.yview_moveto(scroll)
        if self._showing_local_advice and not self._cutscene_active:
            hint = coordinated.evasion.rationale if coordinated.evasion.active else coordinated.l1_text
            if self.advice.get("1.0", "end-1c") != hint:
                self.set_advice(hint, local=True)
        self.update_vehicle_nav(coordinated, data, telemetry_ok)
        self._update_tier_header()
        if self.hud_visible:
            self._fit_hud()

        # Check wakeup signal from duplicate launch
        if consume_wakeup_signal():
            self.show_hud()

        if not self._closed:
            self._schedule_timer("telemetry", 200, self.refresh_telemetry)

    def _update_tier_header(self) -> None:
        labels = {"direction": "L1 行动", "approach": "L2 方法与条件", "walkthrough": "L3 详细步骤与来源"}
        note = " · AI 补充已就绪" if self.async_guide.pending_ai_ready_note else ""
        off = " · 本地指导" if not note and self.async_guide.last_offline_note else ""
        self.tier_label.configure(text=f"{labels.get(self._current_tier, self._current_tier)}{note}{off}")
        corr = self.mission_coordinator.player_correction
        self.correction_badge.configure(text=f"纠偏生效中" if corr else "")

    def configure_windows_overlay(self) -> None:
        if not self._enable_windows_hooks or os.name != "nt":
            self.hotkey_dispatcher.reload(self.settings, None, register_raw_input=False)
            return

        hwnd = self.root.winfo_id()
        frame = get_root_hwnd(hwnd)
        self._window_handle = frame
        apply_overlay_noactivate_topmost(frame)

        user32 = ctypes.windll.user32
        controls = ctypes.windll.comctl32
        message_args = (ctypes.wintypes.HWND, ctypes.wintypes.UINT, ctypes.wintypes.WPARAM, ctypes.wintypes.LPARAM)
        subclass_proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, *message_args, ctypes.c_size_t, ctypes.c_size_t)
        controls.DefSubclassProc.argtypes = message_args
        controls.DefSubclassProc.restype = ctypes.c_ssize_t
        controls.SetWindowSubclass.argtypes = (ctypes.wintypes.HWND, subclass_proc, ctypes.c_size_t, ctypes.c_size_t)
        controls.RemoveWindowSubclass.argtypes = (ctypes.wintypes.HWND, subclass_proc, ctypes.c_size_t)

        @subclass_proc
        def handle_message(window, message, wparam, lparam, _subclass_id, _data):
            if message == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
            if message == WM_HOTKEY:
                self.hotkey_dispatcher.handle_wm_hotkey(int(wparam))
                return 0
            if message == WM_ACTIVATEAPP:
                if wparam == 0:
                    self.hotkey_dispatcher.reset_pressed_states()
            if message == WM_INPUT:
                parsed = extract_raw_keyboard_win32(int(lparam))
                if parsed is not None:
                    sc, flg, vk = parsed
                    self.hotkey_dispatcher.handle_raw_keyboard(sc, flg, vk)
            return controls.DefSubclassProc(window, message, wparam, lparam)

        if not controls.SetWindowSubclass(frame, handle_message, WINDOW_SUBCLASS_ID, 0):
            self.set_advice("无法挂载窗口消息钩子；可点击悬浮窗按钮操作。")
            return
        self._window_handler = handle_message
        self.hotkey_dispatcher.reload(self.settings, frame, register_raw_input=True)

        if self.hud_visible:
            self.enforce_topmost()
        if not self._closed:
            self._schedule_timer("topmost", 800, self._keep_topmost_loop)

    def enforce_topmost(self) -> None:
        """Keep overlay topmost ONLY when `self.hud_visible` is True; never unhide hidden HUD."""
        if not self.hud_visible or self._closed or self._cutscene_active:
            return
        if os.name != "nt":
            return
        frame = getattr(self, "_window_handle", None)
        if not frame:
            return
        self.root.attributes("-topmost", True)
        set_topmost_noactivate(frame, show_window=False)

    def _keep_topmost_loop(self) -> None:
        if self._closed:
            return
        if self.hud_visible:
            self.enforce_topmost()
        self._schedule_timer("topmost", 800, self._keep_topmost_loop)

    def hide_hud(self) -> None:
        """Hide HUD into background residency (keeps process & hotkeys alive)."""
        self.hud_visible = False
        self.async_guide.on_hud_hidden()
        self.root.withdraw()

    def show_hud(self) -> None:
        """Show HUD without stealing focus from the game."""
        self.hud_visible = True
        if self._cutscene_active:
            return
        self._fit_hud()
        self.root.deiconify()
        if os.name == "nt" and self._enable_windows_hooks and not self._window_handle:
            self._window_handle = get_root_hwnd(self.root.winfo_id())
        if os.name == "nt" and self._window_handle:
            apply_overlay_noactivate_topmost(self._window_handle)
            set_topmost_noactivate(self._window_handle, show_window=True)

    def toggle_hud(self) -> None:
        if self.hud_visible:
            self.hide_hud()
        else:
            self.show_hud()

    def _ensure_coordinated(self) -> CoordinatedGuidance:
        data, _, status = read_telemetry_with_meta()
        coord = self.mission_coordinator.evaluate(data if status == "fresh" else None, telemetry_stale=status != "fresh")
        if self.async_guide.epoch != self.mission_coordinator.context_epoch:
            self.async_guide.invalidate_context(self.mission_coordinator.context_epoch)
        return coord

    def trigger_progressive_guide(self) -> None:
        if self._cutscene_active:
            return
        coord = self._ensure_coordinated()
        was_visible = self.hud_visible
        if not self.hud_visible:
            self.show_hud()
        bundle, tier, spawned = self.async_guide.trigger_progressive(
            coord,
            hud_currently_visible=was_visible,
            force_ai_screen=False,
            allow_ai=not coord.evasion.active,
            game_context=None if coord.evasion.active else self.tactical_context(coordinated=coord),
        )
        self._current_tier = tier
        tier_data = bundle.tiers[tier]
        self.set_advice(f"【{tier_data['title']}】\n{tier_data['body']}")
        self._update_tier_header()

    def request_analysis(self) -> None:
        if self.question_window is not None or self._cutscene_active:
            return
        if not self.hud_visible:
            self.show_hud()
        coord = self._ensure_coordinated()
        started, note = self.async_guide.trigger_question_or_analyze(
            coord,
            player_correction=self.mission_coordinator.player_correction,
            requested_tier="approach",
            include_screen=True,
            game_context=self.tactical_context(coordinated=coord),
        )
        if not started:
            self._current_tier = "approach"
            self.set_advice(f"[{note}]\n\n{coord.l2_text}")
        else:
            self.set_advice("正在分析 GTA 画面与当前任务…")
        self._update_tier_header()

    def open_question(self) -> None:
        """Open (or toggle/refocus) the interactive question & player-correction window."""
        if self._cutscene_active:
            return
        if self.question_window is not None:
            try:
                if self.question_window.focus_displayof() is not None:
                    self._close_question()
                    return
                if os.name == "nt":
                    hwnd = get_root_hwnd(self.question_window.winfo_id())
                    activate_window_for_input(hwnd)
                else:
                    self.question_window.lift()
                    self.question_window.focus_force()
                if self.question_entry is not None:
                    self.question_entry.focus_set()
                return
            except Exception:
                self.question_window = None

        fg_gta = get_foreground_gta_window()
        self._question_return_hwnd = fg_gta.hwnd if fg_gta is not None else None
        self._question_opened_mono = time.monotonic()

        win = Toplevel(self.root)
        self.question_window = win
        win.title("问引路人 / 玩家纠偏")
        win.configure(bg="#101416")
        win.attributes("-topmost", True)
        win.resizable(False, False)

        qx, qy = clamp_window_geometry(self.root.winfo_x(), self.root.winfo_y() + 90, 440, 290)
        win.geometry(f"+{qx}+{qy}")

        win.protocol("WM_DELETE_WINDOW", self._close_question)
        win.bind("<Escape>", lambda _e: self._close_question())

        Label(win, text="想问引路人什么？（支持直接纠偏当前任务阶段/位置）", fg="#f0f2ed", bg="#101416", font=("Segoe UI", 10, "bold")).pack(
            anchor="w", padx=12, pady=(10, 4)
        )
        entry = Entry(win, width=42, font=("Segoe UI", 11), bg="#182022", fg="#f0f2ed", insertbackground="#f0f2ed")
        entry.pack(fill=X, padx=12, ipady=4)
        self.question_entry = entry

        # Guard only against initial trigger key auto-repeat (<220ms) so typing '2' normally works!
        def _guard_initial_key2(_event: Any) -> str | None:
            if (time.monotonic() - self._question_opened_mono) < 0.22:
                return "break"
            return None

        for key in ("2", "KP_2", "KP_Down"):
            entry.bind(f"<KeyPress-{key}>", _guard_initial_key2)

        Label(win, text="可选 · 玩家纠偏（无条件覆盖阶段/位置判断）：", fg="#ffd166", bg="#101416", font=("Segoe UI", 9)).pack(
            anchor="w", padx=12, pady=(8, 2)
        )
        corr_entry = Entry(win, width=42, font=("Segoe UI", 10), bg="#182022", fg="#ffd166", insertbackground="#ffd166")
        if self.mission_coordinator.player_correction:
            corr_entry.insert(0, self.mission_coordinator.player_correction)
        corr_entry.pack(fill=X, padx=12, ipady=3)
        self.correction_entry = corr_entry

        opt_row = Frame(win, bg="#101416")
        opt_row.pack(fill=X, padx=12, pady=(8, 4))
        tier_var = StringVar(value="approach")
        for val, text in (("direction", "L1 行动"), ("approach", "L2 方法"), ("walkthrough", "L3 细节")):
            Radiobutton(
                opt_row,
                text=text,
                variable=tier_var,
                value=val,
                fg="#dce6dd",
                bg="#101416",
                selectcolor="#244235",
                activebackground="#101416",
                activeforeground="#ffffff",
                font=("Segoe UI", 9),
            ).pack(side=LEFT, padx=(0, 6))

        screen_var = BooleanVar(value=True)
        Checkbutton(
            opt_row,
            text="附带 GTA 窗口截图",
            variable=screen_var,
            fg="#a4c6a8",
            bg="#101416",
            selectcolor="#244235",
            activebackground="#101416",
            activeforeground="#ffffff",
            font=("Segoe UI", 9),
        ).pack(side=RIGHT)

        def _clear_correction() -> None:
            corr_entry.delete(0, END)
            self.mission_coordinator.clear_player_correction()
            self.async_guide.invalidate_context(self.mission_coordinator.context_epoch)
            self._update_tier_header()

        def _submit(_event: Any = None) -> str:
            question = entry.get().strip()
            correction = corr_entry.get().strip()
            req_tier: HintLevel = tier_var.get()  # type: ignore[assignment]
            include_scr = bool(screen_var.get())
            if not question and not correction:
                return "break"
            if correction:
                self.mission_coordinator.set_player_correction(correction)
                self.async_guide.invalidate_context(self.mission_coordinator.context_epoch)
            if not question:
                question = f"我补充了当前情况：{correction}。请据此更新接下来该做什么。"
            self._close_question()
            self._submit_question(question, correction, req_tier, include_scr)
            return "break"

        controls = Frame(win, bg="#101416")
        controls.pack(fill=X, padx=12, pady=(6, 10))
        Label(controls, text="Enter 发送 · Esc 取消", fg="#a4b0b0", bg="#101416", font=("Segoe UI", 9)).pack(side=LEFT)
        self.question_send = Button(controls, text="发送", command=_submit, fg="#101416", bg="#a4c6a8", bd=0, padx=12, pady=4, font=("Segoe UI", 9, "bold"))
        self.question_send.pack(side=RIGHT)
        Button(controls, text="清空纠偏", command=_clear_correction, fg="#dce6dd", bg="#293033", bd=0, padx=8, pady=4, font=("Segoe UI", 9)).pack(
            side=RIGHT, padx=(0, 6)
        )

        win.bind("<Return>", _submit)
        win.bind("<KP_Enter>", _submit)
        win.update_idletasks()
        if os.name == "nt":
            hwnd = get_root_hwnd(win.winfo_id())
            activate_window_for_input(hwnd)
        else:
            win.lift()
            win.focus_force()
        entry.focus_set()

    def _close_question(self, _event: Any = None) -> str:
        win = self.question_window
        ret_hwnd = self._question_return_hwnd
        self.question_window = None
        self.question_entry = None
        self.correction_entry = None
        self.question_send = None
        self._question_return_hwnd = None
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        if ret_hwnd is not None and os.name == "nt":
            restore_window_focus(ret_hwnd)
        return "break"

    def _submit_question(
        self,
        question: str,
        correction: str,
        requested_tier: HintLevel,
        include_screen: bool,
    ) -> None:
        if not self.hud_visible:
            self.show_hud()
        coord = self._ensure_coordinated()
        started, note = self.async_guide.trigger_question_or_analyze(
            coord,
            question=question,
            player_correction=correction,
            requested_tier=requested_tier,
            include_screen=include_screen,
            game_context=self.tactical_context(question, coordinated=coord),
        )
        self._current_tier = requested_tier
        if not started:
            fallback_body = {"direction": coord.l1_text, "approach": coord.l2_text, "walkthrough": coord.l3_text}[requested_tier]
            self.set_advice(f"你：{question}\n\n[{note}]\n{fallback_body}")
        else:
            self.set_advice(f"你：{question}\n\n引路人：正在结合当前阶段{'与游戏截图' if include_screen else ''}生成回答…")
        self._update_tier_header()

    def open_settings(self) -> None:
        if self.settings_window is not None:
            try:
                self.settings_window.lift()
                return
            except Exception:
                self.settings_window = None

        win = Toplevel(self.root)
        self.settings_window = win
        win.title("GTA V AI 助手 · 快捷键与显示设置")
        win.configure(bg="#101416")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        sx, sy = clamp_window_geometry(self.root.winfo_x() - 20, self.root.winfo_y() + 40, 440, 400)
        win.geometry(f"+{sx}+{sy}")

        def _close_settings() -> None:
            if self.settings_window is not None:
                try:
                    self.settings_window.destroy()
                except Exception:
                    pass
                self.settings_window = None

        win.protocol("WM_DELETE_WINDOW", _close_settings)
        Label(win, text="快捷键配置与注册状态", fg="#a4c6a8", bg="#101416", font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=12, pady=(10, 6))

        vars_map: dict[str, StringVar] = {}
        fields = [
            ("toggle_hud", "显示 / 隐藏 HUD"),
            ("mission_brief", "任务红线与金牌"),
            ("progressive_guide", "渐进引导 (L1→L2→L3)"),
            ("screen_analyze", "单帧游戏画面分析"),
            ("quick_ask", "打开提问 / 玩家纠偏"),
        ]
        for key, label in fields:
            row = Frame(win, bg="#101416")
            row.pack(fill=X, padx=12, pady=3)
            ent_status = self.hotkey_dispatcher.status.get(key)
            status_str = "OK" if (ent_status and ent_status.mode == "win32_hotkey") else (ent_status.mode if ent_status else "未激活")
            Label(row, text=f"{label} [{status_str}]", fg="#dce6dd", bg="#101416", width=26, anchor="w", font=("Segoe UI", 9)).pack(side=LEFT)
            sv = StringVar(value=getattr(self.settings, key))
            vars_map[key] = sv
            Entry(row, textvariable=sv, width=16, bg="#182022", fg="#f0f2ed", insertbackground="#f0f2ed").pack(side=RIGHT)

        num1_var = BooleanVar(value=self.settings.enable_ingame_numpad1_analyze)
        key2_var = BooleanVar(value=self.settings.enable_ingame_key2_ask)
        Checkbutton(
            win,
            text="保留游戏前台单键：小键盘 Num 1 分析画面（已排除独立 End 键）",
            variable=num1_var,
            fg="#dce6dd",
            bg="#101416",
            selectcolor="#244235",
            activebackground="#101416",
            font=("Segoe UI", 9),
        ).pack(anchor="w", padx=12, pady=(6, 2))
        Checkbutton(
            win,
            text="保留游戏前台单键：上排 2 / 小键盘 2 打开提问",
            variable=key2_var,
            fg="#dce6dd",
            bg="#101416",
            selectcolor="#244235",
            activebackground="#101416",
            font=("Segoe UI", 9),
        ).pack(anchor="w", padx=12, pady=(0, 6))

        alpha_var = DoubleVar(value=self.settings.hud_alpha)
        alpha_row = Frame(win, bg="#101416")
        alpha_row.pack(fill=X, padx=12, pady=4)
        Label(alpha_row, text="HUD 透明度", fg="#dce6dd", bg="#101416", font=("Segoe UI", 9)).pack(side=LEFT)
        Scale(alpha_row, from_=0.55, to=1.0, resolution=0.05, orient="horizontal", variable=alpha_var, bg="#101416", fg="#f0f2ed", highlightthickness=0).pack(side=RIGHT, fill=X, expand=True)

        err_lbl = Label(win, text="提示：若程序完全退出，进程内热键无法唤醒；请使用桌面快捷方式启动。", fg="#9fb4ab", bg="#101416", wraplength=410, justify=LEFT, font=("Segoe UI", 8))
        err_lbl.pack(fill=X, padx=12, pady=(4, 6))

        def _reset_pos() -> None:
            self.settings.hud_x = self.settings.hud_y = None
            self._hud_game_window = find_gta_window(foreground_only=False)
            self._fit_hud()

        def _save_and_apply() -> None:
            candidate = CopilotSettings(
                toggle_hud=vars_map["toggle_hud"].get().strip(),
                progressive_guide=vars_map["progressive_guide"].get().strip(),
                screen_analyze=vars_map["screen_analyze"].get().strip(),
                quick_ask=vars_map["quick_ask"].get().strip(),
                enable_ingame_numpad1_analyze=bool(num1_var.get()),
                enable_ingame_key2_ask=bool(key2_var.get()),
                hud_x=self.settings.hud_x,
                hud_y=self.settings.hud_y,
                hud_alpha=float(alpha_var.get()),
                hud_pinned=self.settings.hud_pinned,
            )
            try:
                candidate.validate_hotkeys()
            except ValueError as exc:
                err_lbl.configure(text=f"错误：{exc}", fg="#ff8a8a")
                return
            self.settings = candidate
            self.root.attributes("-alpha", self.settings.hud_alpha)
            save_settings(self.settings, self.settings_path)
            self.hotkey_dispatcher.reload(self.settings, self._window_handle, register_raw_input=self._enable_windows_hooks)
            self._refresh_button_labels()
            _close_settings()

        btn_bar = Frame(win, bg="#101416")
        btn_bar.pack(fill=X, padx=12, pady=(4, 12))
        Button(btn_bar, text="重置HUD位置", command=_reset_pos, fg="#dce6dd", bg="#293033", bd=0, padx=10, pady=5).pack(side=LEFT)
        Button(btn_bar, text="保存生效", command=_save_and_apply, fg="#101416", bg="#a4c6a8", bd=0, padx=12, pady=5, font=("Segoe UI", 9, "bold")).pack(side=RIGHT)
        Button(btn_bar, text="取消", command=_close_settings, fg="#dce6dd", bg="#293033", bd=0, padx=10, pady=5).pack(side=RIGHT, padx=(0, 6))

        win.update_idletasks()
        if os.name == "nt":
            activate_window_for_input(get_root_hwnd(win.winfo_id()))

    def set_advice(self, value: str, append: bool = False, *, local: bool = False) -> None:
        self._showing_local_advice = local
        self.advice.configure(state="normal")
        if not append:
            self.advice.delete("1.0", END)
        self.advice.insert(END, value)
        self.advice.configure(state="disabled")
        if not append:
            self.advice.yview_moveto(0.0)

    def _poll_fallback_hotkeys(self) -> None:
        if self._closed:
            return
        if self.hotkey_dispatcher.has_fallback_bindings:
            self.hotkey_dispatcher.poll_fallback_hotkeys()
        self._schedule_timer("fallback_hotkeys", 35, self._poll_fallback_hotkeys)

    def _poll_ui_events(self) -> None:
        if self._closed:
            return
        while True:
            try:
                action = self._ui_action_queue.get_nowait()
            except queue.Empty:
                break
            if action == "toggle_hud":
                self.toggle_hud()
            elif action == "progressive_guide":
                self.trigger_progressive_guide()
            elif action == "screen_analyze":
                self.request_analysis()
            elif action == "quick_ask":
                self.open_question()
            elif action == "mission_brief" and not self._cutscene_active:
                coord = self._ensure_coordinated()
                self.show_hud()
                self.set_advice(coord.mission.briefing or "当前任务暂无可用的红线与金牌条目。")

        for ev in self.async_guide.process_pending_events():
            if ev.kind == "bundle_silent_cached":
                self._update_tier_header()
            elif ev.kind == "answer_chunk":
                if self._visible_answer_request_id != ev.request_id:
                    self._visible_answer_request_id = ev.request_id
                    self.set_advice(f"你：{ev.question}\n\n引路人：\n" if ev.question else "AI 任务分析\n\n")
                self.set_advice(ev.message, append=True)
            elif ev.kind == "answer_done":
                self._current_tier = ev.requested_tier
                if ev.used_screen and not ev.question:
                    self.mission_coordinator.set_visual_summary(ev.message[:160])
                notes = "\n".join(f"[{note}]" for note in (ev.guide_note, ev.screen_note) if note)
                if notes:
                    self.set_advice(f"\n\n{notes}", append=True)
                self._update_tier_header()
            elif ev.kind == "bundle_ready" and ev.bundle is not None:
                tier = ev.requested_tier
                self._current_tier = tier
                tinfo = ev.bundle.tiers[tier]
                if ev.bundle.used_screen and tinfo.get("body"):
                    self.mission_coordinator.set_visual_summary(tinfo["body"][:160])
                scr_tag = f"\n[{ev.bundle.screen_note}]" if ev.bundle.screen_note else ""
                self.set_advice(f"【{tinfo['title']}】\n{tinfo['body']}{scr_tag}")
                self._update_tier_header()
            elif ev.kind in ("bundle_error", "answer_error"):
                coord = self._ensure_coordinated()
                fallback = {"direction": coord.l1_text, "approach": coord.l2_text, "walkthrough": coord.l3_text}[ev.requested_tier]
                partial = ev.kind == "answer_error" and ev.request_id == self._visible_answer_request_id
                prefix = "\n\n" if partial else (f"你：{ev.question}\n\n" if ev.question else "")
                screen = f"\n[{ev.screen_note}]" if ev.screen_note else ""
                self.set_advice(f"{prefix}[模型请求失败：{ev.message}]{screen}\n\n【本地指导】\n{fallback}", append=partial)
                self._update_tier_header()

        if not self._closed:
            self._schedule_timer("ui_events", 50, self._poll_ui_events)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.async_guide.invalidate_context()
        self.hud_visible = False
        for aid in list(getattr(self, "_timers", {}).values()):
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        if hasattr(self, "_timers"):
            self._timers.clear()
        try:
            self.hotkey_dispatcher.unregister_all()
        except Exception:
            pass
        if self._window_handler is not None and self._window_handle and os.name == "nt":
            try:
                ctypes.windll.comctl32.RemoveWindowSubclass(self._window_handle, self._window_handler, WINDOW_SUBCLASS_ID)
            except Exception:
                pass
            self._window_handler = None
        if self.question_window is not None:
            try:
                self.question_window.destroy()
            except Exception:
                pass
            self.question_window = None
        if self.settings_window is not None:
            try:
                self.settings_window.destroy()
            except Exception:
                pass
            self.settings_window = None
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()

    @staticmethod
    def read_kb() -> dict:
        import json as _json

        kb_file = ROOT.parent / "data_kb" / "missions_kb.json"
        try:
            return _json.loads(kb_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {"missions": {}}

    def tactical_context(self, question: str = "", *, coordinated: CoordinatedGuidance | None = None) -> dict:
        data, age, status = read_telemetry_with_meta()
        fresh = data if status == "fresh" else {}
        context: dict[str, Any] = {"telemetry_current": bool(fresh)}
        if fresh:
            context["telemetry"] = {
                key: fresh[key]
                for key in ("protagonist", "is_mission_active", "active_mission_script", "location", "active_objectives")
                if key in fresh
            }
        last_mission = (
            data if status == "stale" and age is not None and 0 <= age <= 300.0
            and data.get("is_mission_active") is True else {}
        )
        mission_id = str((fresh or last_mission).get("active_mission_script") or "")
        self.mission_coordinator.expire_player_correction()
        guide = get_mission_guide_for_api(
            mission_id, question, player_correction=self.mission_coordinator.player_correction,
            max_chapter=self.mission_coordinator.story_chapter if coordinated else None,
            allow_endings=self.mission_coordinator.big_score_finished,
        )
        if guide:
            if not fresh and guide["selected_by"] == "telemetry":
                guide = {**guide, "selected_by": "last_telemetry", "telemetry_age_seconds": age}
            context["mission_guide"] = guide
        constraints = coordinated.mission.constraints if coordinated else None
        norm = normalize_telemetry(fresh) if fresh else None
        wanted = wanted_context_for_api(question, norm, constraints)
        if wanted:
            context["wanted_guide"] = wanted
        return context


def load_capture_dependencies() -> None:
    global mss, Image
    bootstrap_local_venv_site_packages()
    if mss is None:
        try:
            import mss as mss_module

            mss = mss_module
        except Exception:
            pass
    if Image is None:
        try:
            from PIL import Image as pil_image_module

            Image = pil_image_module
        except Exception:
            pass


if __name__ == "__main__":
    load_local_env()
    load_capture_dependencies()
    Overlay().run()

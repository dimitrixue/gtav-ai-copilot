"""Configurable hotkey management, conflict fallback polling, Raw Input scancode parsing, and settings persistence."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import time
from typing import Any, Callable, Literal


COPILOT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS_PATH = COPILOT_ROOT / ".runtime" / "settings.json"
_USER32_LAST_ERROR = ctypes.WinDLL("user32", use_last_error=True) if os.name == "nt" else None

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_INPUT = 0x00FF
WM_ACTIVATEAPP = 0x001C

RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x00000100
RIDEV_REMOVE = 0x00000001
RIM_TYPEKEYBOARD = 1
RI_KEY_BREAK = 0x0001
RI_KEY_E0 = 0x0002
RI_KEY_E1 = 0x0004
RI_KEY_EXTENDED = RI_KEY_E0 | RI_KEY_E1

NUMPAD1_SCAN_CODE = 0x4F
NUMPAD2_SCAN_CODE = 0x50
NUMBER_ROW_2_SCAN_CODE = 0x03

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C

HintTier = Literal["direction", "approach", "walkthrough"]

_MODIFIER_ALIASES: dict[str, int] = {
    "alt": MOD_ALT,
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "meta": MOD_WIN,
    "super": MOD_WIN,
}

_SPECIAL_VK_MAP: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "`": 0xC0,
    "~": 0xC0,
    "grave": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    "pause": 0x13,
    "capslock": 0x14,
    **{f"numpad{i}": 0x60 + i for i in range(10)},
    **{f"num{i}": 0x60 + i for i in range(10)},
}


class RawInputDevice(ctypes.Structure):
    _fields_ = [
        ("usage_page", ctypes.wintypes.USHORT),
        ("usage", ctypes.wintypes.USHORT),
        ("flags", ctypes.wintypes.DWORD),
        ("window", ctypes.wintypes.HWND),
    ]


class RawInputHeader(ctypes.Structure):
    _fields_ = [
        ("kind", ctypes.wintypes.DWORD),
        ("size", ctypes.wintypes.DWORD),
        ("device", ctypes.wintypes.HANDLE),
        ("wparam", ctypes.wintypes.WPARAM),
    ]


class RawKeyboard(ctypes.Structure):
    _fields_ = [
        ("scan_code", ctypes.wintypes.USHORT),
        ("flags", ctypes.wintypes.USHORT),
        ("reserved", ctypes.wintypes.USHORT),
        ("virtual_key", ctypes.wintypes.USHORT),
        ("message", ctypes.wintypes.UINT),
        ("extra_information", ctypes.wintypes.ULONG),
    ]


class RawKeyboardInput(ctypes.Structure):
    _fields_ = [("header", RawInputHeader), ("keyboard", RawKeyboard)]


@dataclass
class CopilotSettings:
    progressive_guide: str = "Alt+G"
    screen_analyze: str = "F8"
    quick_ask: str = "F9"
    toggle_hud: str = "F10"
    mission_brief: str = "Alt+H"
    enable_ingame_numpad1_analyze: bool = True
    enable_ingame_key2_ask: bool = True
    hud_x: int | None = None
    hud_y: int | None = None
    hud_alpha: float = 0.88
    hud_pinned: bool = True

    def validate_hotkeys(self) -> None:
        seen: dict[tuple[int, int], str] = {}
        for action in ("progressive_guide", "screen_analyze", "quick_ask", "toggle_hud", "mission_brief"):
            spec = str(getattr(self, action, "")).strip()
            mods, vk = parse_hotkey(spec)
            if (mods, vk) in seen:
                raise ValueError(f"快捷键冲突：{action} ({spec}) 与 {seen[(mods, vk)]} 重复")
            seen[(mods, vk)] = action


def load_settings(path: Path | None = None) -> CopilotSettings:
    target = path or DEFAULT_SETTINGS_PATH
    if not target.is_file():
        return CopilotSettings()
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            return CopilotSettings()
        defaults = asdict(CopilotSettings())
        filtered = {k: raw[k] for k in defaults if k in raw}
        settings = CopilotSettings(**filtered)
        settings.hud_alpha = max(0.45, min(1.0, float(settings.hud_alpha)))
        for action in ("progressive_guide", "screen_analyze", "quick_ask", "toggle_hud", "mission_brief"):
            parse_hotkey(str(getattr(settings, action)))
        return settings
    except Exception:
        return CopilotSettings()


def save_settings(settings: CopilotSettings, path: Path | None = None) -> Path:
    target = path or DEFAULT_SETTINGS_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)
    return target


def parse_hotkey(spec: str) -> tuple[int, int]:
    """Parse hotkey spec like 'Alt+G', 'Ctrl+Shift+F8', or 'F10' into (win32_mods, vk)."""
    cleaned = spec.strip()
    if not cleaned:
        raise ValueError("快捷键不能为空")

    tokens = [tok.strip() for tok in cleaned.split("+") if tok.strip()]
    if not tokens:
        raise ValueError(f"无效快捷键：{spec!r}")

    mods = 0
    key_token: str | None = None
    for tok in tokens:
        low = tok.lower()
        if low in _MODIFIER_ALIASES:
            mods |= _MODIFIER_ALIASES[low]
        else:
            if key_token is not None:
                raise ValueError(f"快捷键包含多个主键：{spec!r}")
            key_token = tok

    if key_token is None:
        raise ValueError(f"快捷键缺少主键：{spec!r}")

    low_key = key_token.lower()
    vk: int | None = None
    if len(key_token) == 1 and ("a" <= low_key <= "z" or "0" <= low_key <= "9"):
        vk = ord(low_key.upper())
    elif low_key.startswith("f") and low_key[1:].isdigit():
        f_num = int(low_key[1:])
        if 1 <= f_num <= 24:
            vk = 0x70 + (f_num - 1)
    elif low_key in _SPECIAL_VK_MAP:
        vk = _SPECIAL_VK_MAP[low_key]

    if vk is None:
        raise ValueError(f"不支持的按键标识 {key_token!r}（来自 {spec!r}）")
    return mods, vk


def is_vk_down_win32(vk: int) -> bool:
    if os.name != "nt" or vk <= 0:
        return False
    return (ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000) != 0


def is_combo_down_win32(mods: int, vk: int) -> bool:
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    if (user32.GetAsyncKeyState(vk) & 0x8000) == 0:
        return False
    alt_down = (user32.GetAsyncKeyState(VK_MENU) & 0x8000) != 0
    ctrl_down = (user32.GetAsyncKeyState(VK_CONTROL) & 0x8000) != 0
    shift_down = (user32.GetAsyncKeyState(VK_SHIFT) & 0x8000) != 0
    win_down = ((user32.GetAsyncKeyState(VK_LWIN) & 0x8000) != 0) or (
        (user32.GetAsyncKeyState(VK_RWIN) & 0x8000) != 0
    )
    return (
        alt_down == bool(mods & MOD_ALT)
        and ctrl_down == bool(mods & MOD_CONTROL)
        and shift_down == bool(mods & MOD_SHIFT)
        and win_down == bool(mods & MOD_WIN)
    )


def any_modifier_down_win32() -> bool:
    if os.name != "nt":
        return False
    user32 = ctypes.windll.user32
    return any(
        (user32.GetAsyncKeyState(vk) & 0x8000) != 0
        for vk in (VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN)
    )


def extract_raw_keyboard_win32(lparam: int) -> tuple[int, int, int] | None:
    """Safely extract (scan_code, flags, virtual_key) via two-step Win32 GetRawInputData."""
    if os.name != "nt" or not lparam:
        return None
    user32 = ctypes.windll.user32
    user32.GetRawInputData.argtypes = (
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.UINT,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.wintypes.UINT),
        ctypes.wintypes.UINT,
    )
    user32.GetRawInputData.restype = ctypes.wintypes.UINT

    header_size = ctypes.sizeof(RawInputHeader)
    req_size = ctypes.wintypes.UINT(0)
    res = user32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(req_size), header_size)
    if res == 0xFFFFFFFF or req_size.value < ctypes.sizeof(RawKeyboardInput):
        return None
    buf = ctypes.create_string_buffer(req_size.value)
    copied = user32.GetRawInputData(lparam, RID_INPUT, buf, ctypes.byref(req_size), header_size)
    if copied == 0xFFFFFFFF or copied < ctypes.sizeof(RawKeyboardInput):
        return None
    packet = RawKeyboardInput.from_buffer_copy(buf.raw[: ctypes.sizeof(RawKeyboardInput)])
    if packet.header.kind != RIM_TYPEKEYBOARD:
        return None
    return (
        int(packet.keyboard.scan_code),
        int(packet.keyboard.flags),
        int(packet.keyboard.virtual_key),
    )


@dataclass
class HotkeyRegistrationEntry:
    action: str
    spec: str
    mode: Literal["win32_hotkey", "fallback_polling", "raw_input", "disabled", "invalid"]
    error_detail: str | None = None


class ProgressiveTriggerState:
    """Cycles L1 -> L2 -> L3 -> L1 within the same tactical/mission context & window."""

    LEVELS: tuple[HintTier, ...] = ("direction", "approach", "walkthrough")

    def __init__(self, reset_timeout_sec: float = 45.0) -> None:
        self.reset_timeout_sec = reset_timeout_sec
        self._last_level: HintTier | None = None
        self._last_context_key: tuple[Any, ...] | None = None
        self._last_trigger_mono: float = 0.0

    @property
    def current_level(self) -> HintTier:
        return self._last_level or "direction"

    def reset(self) -> None:
        self._last_level = None
        self._last_context_key = None
        self._last_trigger_mono = 0.0

    def next_level(
        self,
        context_key: tuple[Any, ...],
        now_mono: float | None = None,
    ) -> HintTier:
        now = time.monotonic() if now_mono is None else now_mono
        timed_out = self._last_level is not None and (now - self._last_trigger_mono) > self.reset_timeout_sec
        context_changed = self._last_context_key is not None and context_key != self._last_context_key

        if self._last_level is None or timed_out or context_changed or self._last_level == "walkthrough":
            chosen: HintTier = "direction"
        elif self._last_level == "direction":
            chosen = "approach"
        else:
            chosen = "walkthrough"

        self._last_level = chosen
        self._last_context_key = context_key
        self._last_trigger_mono = now
        return chosen


class HotkeyDispatcher:
    """Unified Win32 RegisterHotKey + conflict fallback polling + Raw Input scancode dispatcher.

    Guarantees:
    - Never fails silently: status of every binding is recorded in `self.status`.
    - Conflict fallback: RegisterHotKey failures automatically degrade to rising-edge polling.
    - Stuck-key recovery: missed WM_INPUT break events (e.g. Alt+Tab) auto-heal via key-state probe.
    - Deduplication: identical action triggered across multiple channels within `debounce_ms` fires once.
    """

    ACTION_IDS: dict[str, int] = {
        "progressive_guide": 0x4701,
        "screen_analyze": 0x4702,
        "quick_ask": 0x4703,
        "toggle_hud": 0x4704,
        "mission_brief": 0x4705,
    }

    def __init__(
        self,
        on_action: Callable[[str], None],
        *,
        is_gta_foreground_fn: Callable[[], bool] | None = None,
        is_question_open_fn: Callable[[], bool] | None = None,
        register_hotkey_fn: Callable[[int | None, int, int, int], tuple[bool, int]] | None = None,
        unregister_hotkey_fn: Callable[[int | None, int], None] | None = None,
        combo_down_fn: Callable[[int, int], bool] | None = None,
        vk_down_fn: Callable[[int], bool] | None = None,
        modifier_down_fn: Callable[[], bool] | None = None,
        debounce_ms: float = 200.0,
    ) -> None:
        self._on_action = on_action
        self._is_gta_foreground = is_gta_foreground_fn or (lambda: False)
        self._is_question_open = is_question_open_fn or (lambda: False)
        self._register_hotkey_fn = register_hotkey_fn or self._win32_register_hotkey
        self._unregister_hotkey_fn = unregister_hotkey_fn or self._win32_unregister_hotkey
        self._combo_down_fn = combo_down_fn or is_combo_down_win32
        self._vk_down_fn = vk_down_fn or is_vk_down_win32
        self._modifier_down_fn = modifier_down_fn or any_modifier_down_win32
        self._debounce_sec = max(0.05, debounce_ms / 1000.0)

        self.settings = CopilotSettings()
        self.status: dict[str, HotkeyRegistrationEntry] = {}
        self._hwnd: int | None = None
        self._registered_ids: dict[int, str] = {}
        self._fallback_bindings: dict[str, tuple[int, int]] = {}
        self._fallback_pressed: dict[str, bool] = {}
        self._raw_registered = False
        self._raw_pressed: dict[int, tuple[float, int]] = {}  # scan_code -> (mono_ts, virtual_key)
        self._last_fired_mono: dict[str, float] = {}

    @staticmethod
    def _win32_register_hotkey(hwnd: int | None, hk_id: int, mods: int, vk: int) -> tuple[bool, int]:
        if os.name != "nt" or _USER32_LAST_ERROR is None:
            return False, -1
        user32 = _USER32_LAST_ERROR
        user32.RegisterHotKey.argtypes = (ctypes.wintypes.HWND, ctypes.c_int, ctypes.wintypes.UINT, ctypes.wintypes.UINT)
        user32.RegisterHotKey.restype = ctypes.wintypes.BOOL
        ctypes.set_last_error(0)
        ok = bool(user32.RegisterHotKey(hwnd, hk_id, mods, vk))
        err = ctypes.get_last_error() if not ok else 0
        return ok, int(err)

    @staticmethod
    def _win32_unregister_hotkey(hwnd: int | None, hk_id: int) -> None:
        if os.name != "nt" or _USER32_LAST_ERROR is None:
            return
        user32 = _USER32_LAST_ERROR
        user32.UnregisterHotKey.argtypes = (ctypes.wintypes.HWND, ctypes.c_int)
        user32.UnregisterHotKey.restype = ctypes.wintypes.BOOL
        user32.UnregisterHotKey(hwnd, hk_id)

    @property
    def has_fallback_bindings(self) -> bool:
        return bool(self._fallback_bindings)

    @property
    def raw_registered(self) -> bool:
        return self._raw_registered

    def reload(self, settings: CopilotSettings, hwnd: int | None = None, *, register_raw_input: bool = True) -> dict[str, HotkeyRegistrationEntry]:
        self.unregister_all()
        self.settings = settings
        self._hwnd = hwnd
        self.status = {}

        for action, hk_id in self.ACTION_IDS.items():
            spec = str(getattr(settings, action, "")).strip()
            try:
                mods, vk = parse_hotkey(spec)
            except ValueError as exc:
                self.status[action] = HotkeyRegistrationEntry(action, spec, "invalid", str(exc))
                continue

            if os.name != "nt" and self._register_hotkey_fn is self._win32_register_hotkey:
                self.status[action] = HotkeyRegistrationEntry(action, spec, "invalid", "非 Windows 平台")
                continue

            ok, err = self._register_hotkey_fn(hwnd, hk_id, mods | MOD_NOREPEAT, vk)
            if ok:
                self._registered_ids[hk_id] = action
                self.status[action] = HotkeyRegistrationEntry(action, spec, "win32_hotkey", None)
            else:
                self._fallback_bindings[action] = (mods, vk)
                self._fallback_pressed[action] = False
                detail = f"热键已被占用(winerr={err})，已自动切换为轮询边沿触发"
                self.status[action] = HotkeyRegistrationEntry(action, spec, "fallback_polling", detail)

        if register_raw_input and os.name == "nt" and hwnd:
            user32 = ctypes.windll.user32
            user32.RegisterRawInputDevices.argtypes = (
                ctypes.POINTER(RawInputDevice),
                ctypes.wintypes.UINT,
                ctypes.wintypes.UINT,
            )
            user32.RegisterRawInputDevices.restype = ctypes.wintypes.BOOL
            kb = RawInputDevice(0x01, 0x06, RIDEV_INPUTSINK, hwnd)
            self._raw_registered = bool(user32.RegisterRawInputDevices(ctypes.byref(kb), 1, ctypes.sizeof(kb)))
        elif not register_raw_input:
            self._raw_registered = False

        if settings.enable_ingame_numpad1_analyze:
            if os.name == "nt" and hwnd and not self._raw_registered:
                self.status["ingame_num1"] = HotkeyRegistrationEntry(
                    "ingame_num1", "Num 1", "invalid", "Raw Input 注册失败，请使用全局键 " + settings.screen_analyze
                )
            else:
                self.status["ingame_num1"] = HotkeyRegistrationEntry("ingame_num1", "Num 1", "raw_input", None)
        else:
            self.status["ingame_num1"] = HotkeyRegistrationEntry("ingame_num1", "Num 1", "disabled", None)

        if settings.enable_ingame_key2_ask:
            if os.name == "nt" and hwnd and not self._raw_registered:
                self.status["ingame_key2"] = HotkeyRegistrationEntry(
                    "ingame_key2", "2 / Num 2", "invalid", "Raw Input 注册失败，请使用全局键 " + settings.quick_ask
                )
            else:
                self.status["ingame_key2"] = HotkeyRegistrationEntry("ingame_key2", "2 / Num 2", "raw_input", None)
        else:
            self.status["ingame_key2"] = HotkeyRegistrationEntry("ingame_key2", "2 / Num 2", "disabled", None)

        return dict(self.status)

    def unregister_all(self) -> None:
        for hk_id in list(self._registered_ids):
            try:
                self._unregister_hotkey_fn(self._hwnd, hk_id)
            except Exception:
                pass
        self._registered_ids.clear()
        self._fallback_bindings.clear()
        self._fallback_pressed.clear()
        self.reset_pressed_states()

        if self._raw_registered and os.name == "nt":
            try:
                user32 = ctypes.windll.user32
                user32.RegisterRawInputDevices.argtypes = (
                    ctypes.POINTER(RawInputDevice),
                    ctypes.wintypes.UINT,
                    ctypes.wintypes.UINT,
                )
                kb = RawInputDevice(0x01, 0x06, RIDEV_REMOVE, None)
                user32.RegisterRawInputDevices(ctypes.byref(kb), 1, ctypes.sizeof(kb))
            except Exception:
                pass
        self._raw_registered = False

    def reset_pressed_states(self) -> None:
        self._raw_pressed.clear()
        for k in list(self._fallback_pressed):
            self._fallback_pressed[k] = False

    def _emit_deduped(self, action: str, now_mono: float | None = None) -> bool:
        now = time.monotonic() if now_mono is None else now_mono
        last = self._last_fired_mono.get(action, -1e9)
        if (now - last) < self._debounce_sec:
            return False
        self._last_fired_mono[action] = now
        self._on_action(action)
        return True

    def handle_wm_hotkey(self, hotkey_id: int, now_mono: float | None = None) -> str | None:
        action = self._registered_ids.get(int(hotkey_id))
        if action is None:
            return None
        if self._emit_deduped(action, now_mono=now_mono):
            return action
        return None

    def poll_fallback_hotkeys(self, now_mono: float | None = None) -> list[str]:
        if not self._fallback_bindings:
            return []
        triggered: list[str] = []
        for action, (mods, vk) in list(self._fallback_bindings.items()):
            down = bool(self._combo_down_fn(mods, vk))
            was_down = self._fallback_pressed.get(action, False)
            self._fallback_pressed[action] = down
            if down and not was_down:
                if self._emit_deduped(action, now_mono=now_mono):
                    triggered.append(action)
        return triggered

    def handle_raw_keyboard(
        self,
        scan_code: int,
        flags: int,
        virtual_key: int = 0,
        *,
        now_mono: float | None = None,
    ) -> str | None:
        """Process a Raw Input keyboard event with extended-key filtering and stuck-key recovery."""
        # Reject E0/E1 extended keys: e.g. separate End key shares scan_code 0x4F with E0 flag.
        if flags & RI_KEY_EXTENDED:
            return None

        now = time.monotonic() if now_mono is None else now_mono
        is_break = bool(flags & RI_KEY_BREAK)

        if scan_code not in (NUMPAD1_SCAN_CODE, NUMPAD2_SCAN_CODE, NUMBER_ROW_2_SCAN_CODE):
            return None

        if is_break:
            self._raw_pressed.pop(scan_code, None)
            return None

        # Heal stuck press state if release (RI_KEY_BREAK) was lost during Alt+Tab / focus switch.
        prev = self._raw_pressed.get(scan_code)
        if prev is not None:
            prev_ts, prev_vk = prev
            probe_vk = virtual_key or prev_vk
            if probe_vk and not self._vk_down_fn(probe_vk):
                self._raw_pressed.pop(scan_code, None)
            elif (now - prev_ts) > 3.0 and not (probe_vk and self._vk_down_fn(probe_vk)):
                self._raw_pressed.pop(scan_code, None)

        if scan_code in self._raw_pressed:
            # Key repeat while held down -> ignore
            return None

        self._raw_pressed[scan_code] = (now, virtual_key)

        if self._modifier_down_fn():
            return None
        if self._is_question_open():
            return None
        if not self._is_gta_foreground():
            return None

        if scan_code == NUMPAD1_SCAN_CODE and self.settings.enable_ingame_numpad1_analyze:
            if self._emit_deduped("screen_analyze", now_mono=now):
                return "screen_analyze"
        elif scan_code in (NUMBER_ROW_2_SCAN_CODE, NUMPAD2_SCAN_CODE) and self.settings.enable_ingame_key2_ask:
            if self._emit_deduped("quick_ask", now_mono=now):
                return "quick_ask"
        return None

    def format_status_summary(self) -> str:
        parts: list[str] = []
        fallback_count = sum(1 for e in self.status.values() if e.mode == "fallback_polling")
        invalid_count = sum(1 for e in self.status.values() if e.mode == "invalid")
        parts.append(f"显隐 {self.settings.toggle_hud}")
        parts.append(f"渐进 {self.settings.progressive_guide}")
        analyze_hint = f"Num1/{self.settings.screen_analyze}" if self.settings.enable_ingame_numpad1_analyze else self.settings.screen_analyze
        ask_hint = f"2/{self.settings.quick_ask}" if self.settings.enable_ingame_key2_ask else self.settings.quick_ask
        parts.append(f"看图 {analyze_hint}")
        parts.append(f"提问 {ask_hint}")
        if fallback_count:
            parts.append(f"⚠ {fallback_count}项轮询兜底")
        if invalid_count:
            parts.append(f"✖ {invalid_count}项热键失效")
        return " · ".join(parts)

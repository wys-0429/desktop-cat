"""A dependency-free, interactive Windows desktop cat."""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import queue
import random
import sys
import threading
import time
import tkinter as tk
import tkinter.ttk as ttk
import wave
from array import array
from ctypes import wintypes
from pathlib import Path
from typing import Any

from tools.prepare_sprites import encode_rgba_png, read_rgba_png, resize_rgba_bilinear

try:
    import winreg
    import winsound
except ImportError:  # pragma: no cover - Windows-only application
    winreg = None
    winsound = None


APP_NAME = "桌面貓咪"
BASE_DIR = Path(__file__).resolve().parent
CATS_DIR = BASE_DIR / "assets" / "cats"
DEFAULT_CAT = "orange_white"
TRANSPARENT = "#010101"
WINDOW_WIDTH = 238
WINDOW_HEIGHT = 205
TICK_MS = 16
TRAY_ICON_PATH = BASE_DIR / "assets" / "tray_icon.ico"
SOUNDS_DIR = BASE_DIR / "assets" / "sounds"
HANDS_DIR = BASE_DIR / "assets" / "ui" / "hands_v2"
STARTUP_VALUE_NAME = "DesktopOrangeCat"
DEFAULT_CAT_SIZE = 140
SOUND_CACHE_VERSION = 3
PURR_GAIN_MULTIPLIER = 7.5
REAL_SOUND_FILES = {
    "short": "meow_clean_short.wav",
    "happy": "meow_clean_happy.wav",
    "food": "meow_clean_food.wav",
    "purr": "purr_real.wav",
}
HAND_FILES = {
    "pet": HANDS_DIR / "frame_00.png",
    "scratch": HANDS_DIR / "frame_01.png",
}
_INSTANCE_HANDLE: int | None = None


def adjusted_sound_gain(sound_name: str, volume: int) -> float:
    """Return an audible gain while keeping the naturally quiet purr gentle."""
    base_gain = min(100, max(10, int(volume))) / 100.0
    if sound_name == "purr":
        return base_gain * PURR_GAIN_MULTIPLIER
    return base_gain


def enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def acquire_single_instance() -> bool:
    """Keep accidental double-clicks from creating a herd of cats."""
    global _INSTANCE_HANDLE
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, "Local\\DesktopOrangeCat-OpenAI")
    if not handle:
        return True
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return False
    _INSTANCE_HANDLE = int(handle)
    return True


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


def get_work_area(root: tk.Tk | None = None) -> tuple[int, int, int, int]:
    if sys.platform == "win32":
        rect = RECT()
        if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
            return rect.left, rect.top, rect.right, rect.bottom
    if root is None:
        return 0, 0, 1920, 1080
    return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()


def settings_path() -> Path:
    folder = Path(os.environ.get("LOCALAPPDATA", str(BASE_DIR))) / "DesktopOrangeCat"
    return folder / "settings.json"


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_settings() -> dict[str, Any]:
    path = settings_path()
    try:
        return load_json(path)
    except (OSError, ValueError, TypeError):
        return {
            "cat": DEFAULT_CAT,
            "always_on_top": True,
            "cat_size": DEFAULT_CAT_SIZE,
            "motion_speed": 100,
            "sound_enabled": False,
            "sound_volume": 70,
            "voice_frequency": "自然",
        }


def save_settings(settings: dict[str, Any]) -> None:
    path = settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def startup_command() -> str:
    executable = Path(sys.executable)
    if executable.name.lower() == "python.exe":
        windowless = executable.with_name("pythonw.exe")
        if windowless.exists():
            executable = windowless
    return f'"{executable}" "{BASE_DIR / "desktop_cat.py"}"'


def is_startup_enabled() -> bool:
    if sys.platform != "win32" or winreg is None:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
        ) as key:
            value, _ = winreg.QueryValueEx(key, STARTUP_VALUE_NAME)
            return str(BASE_DIR / "desktop_cat.py") in str(value)
    except OSError:
        return False


def set_startup_enabled(enabled: bool) -> None:
    if sys.platform != "win32" or winreg is None:
        raise OSError("開機自動啟動只支援 Windows")
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Run",
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        if enabled:
            winreg.SetValueEx(
                key,
                STARTUP_VALUE_NAME,
                0,
                winreg.REG_SZ,
                startup_command(),
            )
        else:
            try:
                winreg.DeleteValue(key, STARTUP_VALUE_NAME)
            except FileNotFoundError:
                pass


def discover_cats() -> dict[str, tuple[Path, dict[str, Any]]]:
    found: dict[str, tuple[Path, dict[str, Any]]] = {}
    if not CATS_DIR.exists():
        return found
    for config_path in CATS_DIR.glob("*/cat.json"):
        try:
            config = load_json(config_path)
            cat_id = str(config["id"])
            found[cat_id] = (config_path.parent, config)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return found


def validate_cat_pack(folder: Path, config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    frames = config.get("frames")
    animations = config.get("animations")
    if not isinstance(frames, list) or not frames:
        errors.append("frames 必須是非空陣列")
        return errors
    for index, relative in enumerate(frames):
        if not (folder / str(relative)).is_file():
            errors.append(f"缺少影格 {index}: {relative}")
    if not isinstance(animations, dict):
        errors.append("缺少 animations")
        return errors
    required = {
        "idle",
        "walk",
        "sleep",
        "stalk",
        "pounce",
        "play",
        "eat",
        "petted",
        "chin_scratch",
    }
    missing = required - animations.keys()
    if missing:
        errors.append("缺少動畫: " + ", ".join(sorted(missing)))
    for name, animation in animations.items():
        for frame in animation.get("frames", []):
            if not isinstance(frame, int) or not 0 <= frame < len(frames):
                errors.append(f"動畫 {name} 有無效影格: {frame}")
    return errors


class HotkeyListener:
    """Receive global shortcuts in a Win32 message thread."""

    WM_HOTKEY = 0x0312
    WM_QUIT = 0x0012
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    HOTKEYS = {
        1: ("toy", ord("T")),
        2: ("food", ord("F")),
        3: ("toggle", ord("H")),
        4: ("quit", ord("Q")),
        5: ("cancel", ord("C")),
    }

    def __init__(self, events: queue.SimpleQueue[tuple[str, str]]) -> None:
        self.events = events
        self.thread_id = 0
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if sys.platform != "win32":
            return
        self.thread = threading.Thread(target=self._run, name="desktop-cat-hotkeys", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self.thread_id = kernel32.GetCurrentThreadId()
        registered: list[int] = []
        for hotkey_id, (action, virtual_key) in self.HOTKEYS.items():
            if user32.RegisterHotKey(
                None, hotkey_id, self.MOD_CONTROL | self.MOD_ALT, virtual_key
            ):
                registered.append(hotkey_id)
            else:
                self.events.put(("warning", f"快捷鍵 Ctrl+Alt+{chr(virtual_key)} 已被占用"))
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == self.WM_HOTKEY:
                action = self.HOTKEYS.get(int(message.wParam), ("", 0))[0]
                if action:
                    self.events.put((action, ""))
        for hotkey_id in registered:
            user32.UnregisterHotKey(None, hotkey_id)

    def stop(self) -> None:
        if sys.platform == "win32" and self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, self.WM_QUIT, 0, 0)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class SystemTrayIcon:
    """Native notification-area icon without third-party dependencies."""

    WM_APP = 0x8000
    CALLBACK_MESSAGE = WM_APP + 73
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002
    NIM_SETVERSION = 0x00000004
    NOTIFYICON_VERSION_4 = 4
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    NIF_INFO = 0x00000010
    NIIF_INFO = 0x00000001
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x00000010
    LR_DEFAULTSIZE = 0x00000040

    def __init__(
        self,
        events: queue.SimpleQueue[tuple[str, str]],
        show_welcome: bool = False,
    ) -> None:
        self.events = events
        self.show_welcome = show_welcome
        self.hwnd = 0
        self.thread: threading.Thread | None = None
        self.ready = threading.Event()
        self._wndproc: Any = None
        self._icon_handle = 0

    def start(self) -> None:
        if sys.platform != "win32":
            return
        self.thread = threading.Thread(target=self._run, name="desktop-cat-tray", daemon=True)
        self.thread.start()
        self.ready.wait(timeout=3.0)

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        kernel32 = ctypes.windll.kernel32
        result_type = ctypes.c_ssize_t
        wndproc_type = ctypes.WINFUNCTYPE(
            result_type,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )
        user32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.DefWindowProcW.restype = result_type
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.PostMessageW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        shell32.Shell_NotifyIconW.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(NOTIFYICONDATAW),
        ]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        notify_data = NOTIFYICONDATAW()

        def window_proc(hwnd: int, message: int, wparam: int, lparam: int) -> int:
            if message == self.CALLBACK_MESSAGE:
                mouse_message = int(lparam) & 0xFFFF
                if mouse_message in (self.WM_LBUTTONUP, self.WM_LBUTTONDBLCLK):
                    self.events.put(("tray_open", ""))
                elif mouse_message == self.WM_RBUTTONUP:
                    self.events.put(("tray_menu", ""))
                return 0
            if message == self.WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if message == self.WM_DESTROY:
                shell32.Shell_NotifyIconW(self.NIM_DELETE, ctypes.byref(notify_data))
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        self._wndproc = wndproc_type(window_proc)
        instance = kernel32.GetModuleHandleW(None)
        class_name = f"DesktopOrangeCatTray-{os.getpid()}"
        window_class = WNDCLASSW()
        window_class.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p).value
        window_class.hInstance = instance
        window_class.lpszClassName = class_name
        atom = user32.RegisterClassW(ctypes.byref(window_class))
        if not atom:
            self.ready.set()
            self.events.put(("warning", "無法建立系統匣圖示"))
            return

        self.hwnd = user32.CreateWindowExW(
            0, class_name, APP_NAME, 0, 0, 0, 0, 0, None, None, instance, None
        )
        if not self.hwnd:
            self.ready.set()
            self.events.put(("warning", "無法建立系統匣視窗"))
            return

        self._icon_handle = user32.LoadImageW(
            None,
            str(TRAY_ICON_PATH),
            self.IMAGE_ICON,
            0,
            0,
            self.LR_LOADFROMFILE | self.LR_DEFAULTSIZE,
        )
        if not self._icon_handle:
            self._icon_handle = user32.LoadIconW(None, 32512)

        notify_data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        notify_data.hWnd = self.hwnd
        notify_data.uID = 1
        notify_data.uFlags = self.NIF_MESSAGE | self.NIF_ICON | self.NIF_TIP
        notify_data.uCallbackMessage = self.CALLBACK_MESSAGE
        notify_data.hIcon = self._icon_handle
        notify_data.szTip = APP_NAME
        if not shell32.Shell_NotifyIconW(self.NIM_ADD, ctypes.byref(notify_data)):
            self.events.put(("warning", "系統匣圖示加入失敗"))
        notify_data.uVersion = self.NOTIFYICON_VERSION_4
        shell32.Shell_NotifyIconW(self.NIM_SETVERSION, ctypes.byref(notify_data))
        if self.show_welcome:
            notify_data.uFlags = self.NIF_INFO
            notify_data.szInfoTitle = APP_NAME
            notify_data.szInfo = "貓咪正在桌面活動中。點右下角貓咪圖示可開啟控制面板。"
            notify_data.dwInfoFlags = self.NIIF_INFO
            shell32.Shell_NotifyIconW(self.NIM_MODIFY, ctypes.byref(notify_data))
        self.ready.set()

        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

        if self._icon_handle:
            user32.DestroyIcon(self._icon_handle)
        user32.UnregisterClassW(class_name, instance)

    def stop(self) -> None:
        if sys.platform == "win32" and self.hwnd:
            ctypes.windll.user32.PostMessageW(self.hwnd, self.WM_CLOSE, 0, 0)


class FoodBowl:
    def __init__(self, root: tk.Tk, x: int, bottom: int, cat_size: int) -> None:
        self.scale = min(2.15, max(0.8, cat_size / DEFAULT_CAT_SIZE))
        self.width = round(86 * self.scale)
        self.height = round(58 * self.scale)
        self.window = tk.Toplevel(root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=TRANSPARENT)
        self.window.wm_attributes("-transparentcolor", TRANSPARENT)
        self.window.geometry(
            f"{self.width}x{self.height}+{round(x - self.width / 2)}+"
            f"{bottom - self.height}"
        )
        canvas = tk.Canvas(
            self.window,
            width=self.width,
            height=self.height,
            bg=TRANSPARENT,
            highlightthickness=0,
        )
        canvas.pack()
        s = self.scale
        xy = lambda *values: tuple(round(value * s) for value in values)
        canvas.create_oval(*xy(18, 15, 68, 32), fill="#d89a72", outline="#7e4b3b", width=max(2, round(2 * s)))
        canvas.create_oval(*xy(21, 17, 65, 28), fill="#6b4932", outline="")
        for px, py in ((32, 21), (41, 24), (50, 20), (57, 24), (37, 19)):
            canvas.create_oval(
                *xy(px - 3, py - 2, px + 3, py + 2), fill="#b77a3d", outline=""
            )
        canvas.create_polygon(
            *xy(14, 25, 72, 25, 65, 49, 22, 49),
            fill="#d97b74",
            outline="#793d3b",
            width=max(2, round(2 * s)),
        )
        canvas.create_arc(
            *xy(22, 38, 65, 53),
            start=180,
            extent=180,
            style=tk.ARC,
            outline="#f4b1a5",
            width=max(2, round(2 * s)),
        )

    def destroy(self) -> None:
        if self.window.winfo_exists():
            self.window.destroy()


class CatWand:
    def __init__(self, root: tk.Tk, cat_size: int) -> None:
        self.scale = min(1.7, max(0.85, cat_size / DEFAULT_CAT_SIZE))
        self.size = round(112 * self.scale)
        self.window = tk.Toplevel(root)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=TRANSPARENT)
        self.window.wm_attributes("-transparentcolor", TRANSPARENT)
        canvas = tk.Canvas(
            self.window,
            width=self.size,
            height=self.size,
            bg=TRANSPARENT,
            highlightthickness=0,
        )
        canvas.pack()
        s = self.scale
        xy = lambda *values: tuple(round(value * s) for value in values)
        canvas.create_line(*xy(15, 9, 76, 73), fill="#76513b", width=max(3, round(4 * s)), capstyle=tk.ROUND)
        canvas.create_line(*xy(76, 73, 91, 91), fill="#d6b07b", width=max(2, round(2 * s)))
        canvas.create_oval(*xy(79, 82, 105, 103), fill="#ef6f61", outline="#9c3f45", width=max(2, round(2 * s)))
        canvas.create_line(*xy(84, 85, 99, 99), fill="#ffd0a0", width=max(2, round(2 * s)))

    def follow_pointer(self, pointer_x: int, pointer_y: int) -> None:
        offset = round(88 * self.scale)
        self.window.geometry(
            f"{self.size}x{self.size}+{pointer_x - offset}+{pointer_y - offset}"
        )

    def destroy(self) -> None:
        if self.window.winfo_exists():
            self.window.destroy()


class DesktopCatApp:
    def __init__(self, root: tk.Tk, show_panel_on_start: bool = False) -> None:
        self.root = root
        self.settings = load_settings()
        if int(self.settings.get("cat_size_version", 0)) < 1:
            self.settings["cat_size"] = DEFAULT_CAT_SIZE
            self.settings["cat_size_version"] = 1
        self.cats = discover_cats()
        selected = str(self.settings.get("cat", DEFAULT_CAT))
        if selected not in self.cats:
            selected = DEFAULT_CAT
        if selected not in self.cats:
            raise RuntimeError("找不到可用的貓咪素材包")

        self.work_left, self.work_top, self.work_right, self.work_bottom = get_work_area(root)
        initial_size = min(
            300, max(75, int(self.settings.get("cat_size", DEFAULT_CAT_SIZE)))
        )
        initial_motion_speed = min(
            160, max(60, int(self.settings.get("motion_speed", 100)))
        )
        initial_volume = min(100, max(10, int(self.settings.get("sound_volume", 70))))
        self.size_var = tk.IntVar(value=initial_size)
        self.size_label_var = tk.StringVar(value=f"貓咪大小：{initial_size}%")
        self.motion_speed_var = tk.IntVar(value=initial_motion_speed)
        self.motion_speed_label_var = tk.StringVar(
            value=f"動作速度：{initial_motion_speed}%"
        )
        self.sound_enabled_var = tk.BooleanVar(
            value=bool(self.settings.get("sound_enabled", False))
        )
        self.sound_volume_var = tk.IntVar(value=initial_volume)
        self.sound_volume_label_var = tk.StringVar(value=f"貓咪聲音量：{initial_volume}%")
        voice_frequency = str(self.settings.get("voice_frequency", "自然"))
        if voice_frequency not in {"安靜", "自然", "愛說話"}:
            voice_frequency = "自然"
        self.voice_frequency_var = tk.StringVar(value=voice_frequency)
        self.window_width = round(WINDOW_WIDTH * initial_size / 100)
        self.window_height = round(WINDOW_HEIGHT * initial_size / 100)
        self.resize_job: str | None = None
        self.resize_request_id = 0
        self.resize_results: queue.SimpleQueue[
            tuple[int, int, list[tuple[bytes, int, int]]]
        ] = queue.SimpleQueue()
        self.resize_in_progress = False
        self.x = float(
            random.randint(
                self.work_left,
                max(self.work_left, self.work_right - self.window_width),
            )
        )
        self.y = self.work_bottom - self.window_height
        self.direction = random.choice((-1, 1))
        self.visible = True
        self.closing = False
        self.state = "idle"
        self.state_started = time.monotonic()
        self.state_until = self.state_started + 4.0
        self.last_tick = self.state_started
        self.escape_was_down = False
        self.food: FoodBowl | None = None
        self.food_x: int | None = None
        self.food_target_center: float | None = None
        self.wand: CatWand | None = None
        self.interaction_mode = "none"
        self.interaction_token = 0
        self.toy_until = 0.0
        self.toy_next_pounce = 0.0
        self.toy_next_jump = 0.0
        self.velocity_x = 0.0
        self.velocity_y = 0.0
        self.jump_offset = 0.0
        self.is_jumping = False
        self.walk_target_x: float | None = None
        self.walk_speed = 78.0
        self.walk_frame_phase = 0.0
        self.message_until = 0.0
        self.heart_items: list[tuple[int, float, float]] = []
        self.petting = False
        self.touch_mode = "pet"
        self.last_pet_motion = 0.0
        self.pet_sway = 0.0
        self.purr_token = 0
        self.happiness = 0.72
        self.energy = 0.8
        self.last_meow = 0.0
        self.next_random_meow = self.state_started + self.random_meow_delay()

        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.overrideredirect(True)
        self.root.configure(bg=TRANSPARENT)
        self.root.wm_attributes("-transparentcolor", TRANSPARENT)
        self.root.attributes("-topmost", bool(self.settings.get("always_on_top", True)))
        self.root.geometry(
            f"{self.window_width}x{self.window_height}+{round(self.x)}+{self.y}"
        )
        self.canvas = tk.Canvas(
            self.root,
            width=self.window_width,
            height=self.window_height,
            bg=TRANSPARENT,
            highlightthickness=0,
            cursor="arrow",
        )
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.sprite_item = self.canvas.create_image(
            self.window_width // 2, self.window_height - 4, anchor=tk.S, image=""
        )
        self.message_item = self.canvas.create_text(
            self.window_width // 2,
            16,
            text="",
            fill="#4e342e",
            font=("Microsoft JhengHei UI", 10, "bold"),
        )
        self.hand_item = self.canvas.create_image(
            self.window_width // 2,
            self.window_height // 2,
            image="",
            anchor=tk.CENTER,
            state=tk.HIDDEN,
        )
        self.hand_source_rgba = {
            mode: read_rgba_png(path) for mode, path in HAND_FILES.items()
        }
        self.hand_images: dict[str, tk.PhotoImage] = {}
        self.load_hand_images(initial_size)
        self.canvas.bind("<ButtonPress-1>", self.start_pet)
        self.canvas.bind("<B1-Motion>", self.continue_pet)
        self.canvas.bind("<ButtonRelease-1>", self.end_pet)
        self.canvas.bind("<Leave>", self.end_pet)
        self.canvas.bind("<Button-3>", self.show_menu)
        self.root.bind("<Escape>", self.cancel_interaction)

        self.always_on_top = tk.BooleanVar(
            value=bool(self.settings.get("always_on_top", True))
        )
        self.cat_choice = tk.StringVar(value=selected)
        self.cat_display_names = {
            cat_id: str(config.get("name", cat_id))
            for cat_id, (_folder, config) in self.cats.items()
        }
        self.cat_display_var = tk.StringVar(value=self.cat_display_names[selected])
        self.startup_var = tk.BooleanVar(value=is_startup_enabled())
        self.cat_visibility_text = tk.StringVar(value="隱藏桌面貓咪")
        self.menu = self._build_menu()
        self.source_frames: list[tk.PhotoImage] = []
        self.source_rgba: list[tuple[int, int, bytearray]] = []
        self.frames: dict[tuple[int, int], tk.PhotoImage] = {}
        self.preview_frames: dict[tuple[int, int], tk.PhotoImage] = {}
        self.config: dict[str, Any] = {}
        self.cat_folder = Path()
        self.load_cat(selected)
        self.panel = self._build_control_panel()
        self.panel.bind("<Escape>", self.cancel_interaction)

        self.events: queue.SimpleQueue[tuple[str, str]] = queue.SimpleQueue()
        self.hotkeys = HotkeyListener(self.events)
        self.tray = SystemTrayIcon(self.events, show_welcome=show_panel_on_start)
        self.hotkeys.start()
        self.tray.start()
        self.root.deiconify()
        self.say("左鍵摸摸我 · 系統匣可開控制台", 4.5)
        if show_panel_on_start:
            self.root.after(250, self.show_panel)
        self.root.after(TICK_MS, self.tick)

    def _build_menu(self) -> tk.Menu:
        menu = tk.Menu(self.root, tearoff=False, font=("Microsoft JhengHei UI", 10))
        menu.add_command(label="開啟控制面板", command=self.show_panel)
        menu.add_separator()
        menu.add_command(label="拿出逗貓棒　Ctrl+Alt+T", command=self.use_toy)
        menu.add_command(label="放飼料　　　Ctrl+Alt+F", command=self.place_food)
        menu.add_command(label="搔搔下巴", command=self.scratch_chin)
        menu.add_command(label="取消互動　　Ctrl+Alt+C / Esc", command=self.cancel_interaction)
        menu.add_command(label="讓牠睡覺", command=self.begin_sleep)
        menu.add_separator()
        cat_menu = tk.Menu(menu, tearoff=False, font=("Microsoft JhengHei UI", 10))
        for cat_id, (_, config) in self.cats.items():
            cat_menu.add_radiobutton(
                label=str(config.get("name", cat_id)),
                variable=self.cat_choice,
                value=cat_id,
                command=lambda value=cat_id: self.load_cat(value),
            )
        menu.add_cascade(label="切換貓咪", menu=cat_menu)
        menu.add_checkbutton(
            label="永遠顯示在最上層",
            variable=self.always_on_top,
            command=self.toggle_topmost,
        )
        menu.add_checkbutton(
            label="開啟貓咪聲音（叫聲＋呼嚕）",
            variable=self.sound_enabled_var,
            command=self.toggle_sound,
        )
        menu.add_command(label="隱藏／顯示　 Ctrl+Alt+H", command=self.toggle_visible)
        menu.add_separator()
        menu.add_command(label="結束　　　　 Ctrl+Alt+Q", command=self.quit)
        return menu

    def _build_control_panel(self) -> tk.Toplevel:
        panel = tk.Toplevel(self.root)
        panel.title("桌面貓咪・控制面板")
        panel.resizable(True, True)
        panel.configure(bg="#fff8ef")
        panel.protocol("WM_DELETE_WINDOW", panel.withdraw)
        panel.withdraw()

        header = tk.Frame(panel, bg="#d97d4f", height=68)
        header.pack(fill=tk.X)
        tk.Label(
            header,
            text="桌面貓咪",
            bg="#d97d4f",
            fg="white",
            font=("Microsoft JhengHei UI", 20, "bold"),
        ).pack(anchor=tk.W, padx=22, pady=(9, 0))
        tk.Label(
            header,
            text="陪牠玩一下，或讓牠安靜待在桌面下方",
            bg="#d97d4f",
            fg="#fff3e7",
            font=("Microsoft JhengHei UI", 9),
        ).pack(anchor=tk.W, padx=23, pady=(0, 8))

        preview_area = tk.Frame(panel, bg="#fff8ef")
        preview_area.pack(fill=tk.X, padx=18, pady=(8, 3))
        self.panel_preview = tk.Label(preview_area, bg="#fff8ef")
        self.panel_preview.pack(side=tk.LEFT, padx=(4, 18))
        info = tk.Frame(preview_area, bg="#fff8ef")
        info.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.panel_status_var = tk.StringVar(value="正在觀察四周")
        tk.Label(
            info,
            textvariable=self.panel_status_var,
            bg="#fff8ef",
            fg="#4e342e",
            anchor=tk.W,
            font=("Microsoft JhengHei UI", 12, "bold"),
        ).pack(fill=tk.X, pady=(8, 9))
        tk.Label(
            info,
            text="活力",
            bg="#fff8ef",
            fg="#7b6156",
            font=("Microsoft JhengHei UI", 9),
        ).pack(anchor=tk.W)
        self.energy_progress = ttk.Progressbar(info, maximum=100, length=180)
        self.energy_progress.pack(fill=tk.X, pady=(2, 7))
        tk.Label(
            info,
            text="心情",
            bg="#fff8ef",
            fg="#7b6156",
            font=("Microsoft JhengHei UI", 9),
        ).pack(anchor=tk.W)
        self.happiness_progress = ttk.Progressbar(info, maximum=100, length=180)
        self.happiness_progress.pack(fill=tk.X, pady=(2, 0))

        body = tk.Frame(panel, bg="#fff8ef")
        body.pack(fill=tk.BOTH, expand=True, padx=14, pady=(0, 2))
        left_column = tk.Frame(body, bg="#fff8ef")
        left_column.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 5))
        right_column = tk.Frame(body, bg="#fff8ef")
        right_column.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(5, 0))

        actions = tk.LabelFrame(
            left_column,
            text=" 與牠互動 ",
            bg="#fff8ef",
            fg="#5c4036",
            font=("Microsoft JhengHei UI", 10, "bold"),
            padx=10,
            pady=7,
        )
        actions.pack(fill=tk.X, pady=(4, 5))
        button_style = {
            "font": ("Microsoft JhengHei UI", 10, "bold"),
            "bg": "#fffdf9",
            "fg": "#5b3e35",
            "activebackground": "#ffe2c8",
            "relief": tk.GROOVE,
            "bd": 1,
            "height": 1,
        }
        for column in range(2):
            actions.grid_columnconfigure(column, weight=1)
        self.interaction_status_var = tk.StringVar(value="目前沒有互動 · Esc 可隨時取消")
        self.action_buttons: dict[str, tk.Button] = {}
        self.action_buttons["toy"] = tk.Button(
            actions, text="逗貓棒", command=self.use_toy, **button_style
        )
        self.action_buttons["toy"].grid(
            row=0, column=0, sticky="ew", padx=4, pady=4
        )
        self.action_buttons["food"] = tk.Button(
            actions, text="放飼料", command=self.place_food, **button_style
        )
        self.action_buttons["food"].grid(
            row=0, column=1, sticky="ew", padx=4, pady=4
        )
        self.action_buttons["pet"] = tk.Button(
            actions, text="摸摸牠", command=self.pet, **button_style
        )
        self.action_buttons["pet"].grid(
            row=1, column=0, sticky="ew", padx=4, pady=4
        )
        self.action_buttons["scratch"] = tk.Button(
            actions,
            text="搔下巴",
            command=self.scratch_chin,
            **button_style,
        )
        self.action_buttons["scratch"].grid(
            row=1, column=1, sticky="ew", padx=4, pady=4
        )
        tk.Button(
            actions,
            text="取消互動（Esc）",
            command=self.cancel_interaction,
            bg="#f3e3d6",
            fg="#5b3e35",
            activebackground="#ead2c0",
            font=("Microsoft JhengHei UI", 10, "bold"),
            relief=tk.GROOVE,
            bd=1,
            height=1,
        ).grid(row=2, column=0, sticky="ew", padx=4, pady=4)
        tk.Button(
            actions,
            text="讓牠睡覺",
            command=lambda: self.begin_sleep(),
            **button_style,
        ).grid(row=2, column=1, sticky="ew", padx=4, pady=4)
        tk.Label(
            actions,
            textvariable=self.interaction_status_var,
            bg="#fff8ef",
            fg="#8b6758",
            font=("Microsoft JhengHei UI", 9),
        ).grid(row=3, column=0, columnspan=2, sticky="w", padx=6, pady=(4, 0))

        settings_frame = tk.LabelFrame(
            right_column,
            text=" 程式設定 ",
            bg="#fff8ef",
            fg="#5c4036",
            font=("Microsoft JhengHei UI", 10, "bold"),
            padx=12,
            pady=8,
        )
        settings_frame.pack(fill=tk.BOTH, expand=True, pady=(4, 5))
        cat_row = tk.Frame(settings_frame, bg="#fff8ef")
        cat_row.pack(fill=tk.X, pady=(0, 7))
        tk.Label(
            cat_row,
            text="貓咪外觀",
            bg="#fff8ef",
            fg="#5c4036",
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(side=tk.LEFT, padx=(0, 10))
        cat_selector = ttk.Combobox(
            cat_row,
            textvariable=self.cat_display_var,
            values=tuple(self.cat_display_names.values()),
            state="readonly",
            width=16,
        )
        cat_selector.pack(side=tk.LEFT, fill=tk.X, expand=True)
        cat_selector.bind("<<ComboboxSelected>>", self.select_cat_from_panel)
        tk.Label(
            settings_frame,
            textvariable=self.size_label_var,
            bg="#fff8ef",
            fg="#5c4036",
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(0, 1))
        tk.Scale(
            settings_frame,
            from_=75,
            to=300,
            orient=tk.HORIZONTAL,
            variable=self.size_var,
            command=self.schedule_cat_resize,
            showvalue=False,
            resolution=5,
            length=330,
            bg="#fff8ef",
            activebackground="#d97d4f",
            highlightthickness=0,
        ).pack(fill=tk.X, pady=(0, 7))
        tk.Label(
            settings_frame,
            textvariable=self.motion_speed_label_var,
            bg="#fff8ef",
            fg="#5c4036",
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(0, 1))
        tk.Scale(
            settings_frame,
            from_=60,
            to=160,
            orient=tk.HORIZONTAL,
            variable=self.motion_speed_var,
            command=self.update_motion_speed,
            showvalue=False,
            resolution=5,
            length=330,
            bg="#fff8ef",
            activebackground="#d97d4f",
            highlightthickness=0,
        ).pack(fill=tk.X, pady=(0, 7))

        tk.Checkbutton(
            settings_frame,
            text="開啟貓咪聲音（叫聲＋呼嚕）",
            variable=self.sound_enabled_var,
            command=self.toggle_sound,
            bg="#fff8ef",
            activebackground="#fff8ef",
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(1, 2))
        sound_row = tk.Frame(settings_frame, bg="#fff8ef")
        sound_row.pack(fill=tk.X, pady=(0, 3))
        tk.Label(
            sound_row,
            text="叫聲頻率",
            bg="#fff8ef",
            fg="#6f554b",
            font=("Microsoft JhengHei UI", 9),
        ).pack(side=tk.LEFT, padx=(4, 7))
        frequency_box = ttk.Combobox(
            sound_row,
            textvariable=self.voice_frequency_var,
            values=("安靜", "自然", "愛說話"),
            state="readonly",
            width=8,
        )
        frequency_box.pack(side=tk.LEFT)
        frequency_box.bind("<<ComboboxSelected>>", self.update_voice_frequency)

        tk.Label(
            settings_frame,
            textvariable=self.sound_volume_label_var,
            bg="#fff8ef",
            fg="#5c4036",
            font=("Microsoft JhengHei UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(2, 1))
        volume_scale = tk.Scale(
            settings_frame,
            from_=10,
            to=100,
            orient=tk.HORIZONTAL,
            variable=self.sound_volume_var,
            command=self.update_sound_volume,
            showvalue=False,
            resolution=5,
            length=330,
            bg="#fff8ef",
            activebackground="#d97d4f",
            highlightthickness=0,
        )
        volume_scale.pack(fill=tk.X, pady=(0, 7))
        volume_scale.bind("<ButtonRelease-1>", self.preview_sound)

        tk.Checkbutton(
            settings_frame,
            text="開機時自動啟動桌面貓咪",
            variable=self.startup_var,
            command=self.toggle_startup,
            bg="#fff8ef",
            activebackground="#fff8ef",
            font=("Microsoft JhengHei UI", 10),
        ).pack(anchor=tk.W, pady=2)
        tk.Checkbutton(
            settings_frame,
            text="永遠顯示在其他視窗上方",
            variable=self.always_on_top,
            command=self.toggle_topmost,
            bg="#fff8ef",
            activebackground="#fff8ef",
            font=("Microsoft JhengHei UI", 10),
        ).pack(anchor=tk.W, pady=2)

        shortcuts = tk.LabelFrame(
            left_column,
            text=" 快捷鍵教學 ",
            bg="#fff8ef",
            fg="#5c4036",
            font=("Microsoft JhengHei UI", 10, "bold"),
            padx=12,
            pady=8,
        )
        shortcuts.pack(fill=tk.X, pady=(5, 4))
        shortcut_rows = (
            ("Ctrl + Alt + T", "逗貓棒", "Ctrl + Alt + F", "放飼料"),
            ("Esc", "立即取消互動", "Ctrl + Alt + C", "取消互動"),
            ("Ctrl + Alt + H", "顯示／隱藏", "Ctrl + Alt + Q", "完全關閉"),
        )
        for column in (0, 2):
            shortcuts.grid_columnconfigure(column, weight=0)
            shortcuts.grid_columnconfigure(column + 1, weight=1)
        for row, values in enumerate(shortcut_rows):
            for column, value in enumerate(values):
                is_key = column % 2 == 0
                tk.Label(
                    shortcuts,
                    text=value,
                    bg="#fff8ef",
                    fg="#8a4f34" if is_key else "#6f554b",
                    anchor=tk.W,
                    font=(
                        "Cascadia Mono" if is_key else "Microsoft JhengHei UI",
                        9,
                        "bold" if is_key else "normal",
                    ),
                ).grid(
                    row=row,
                    column=column,
                    sticky="w",
                    padx=(0, 9 if column < 3 else 0),
                    pady=2,
                )
        tk.Label(
            shortcuts,
            text="提示：再次按目前使用中的互動按鈕，也能直接取消。",
            bg="#fff8ef",
            fg="#8b6758",
            anchor=tk.W,
            font=("Microsoft JhengHei UI", 9),
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(5, 0))

        footer = tk.Frame(panel, bg="#fff8ef")
        footer.pack(fill=tk.X, padx=18, pady=(3, 10))
        tk.Button(
            footer,
            textvariable=self.cat_visibility_text,
            command=self.toggle_visible,
            bg="#f3e3d6",
            activebackground="#ead2c0",
            font=("Microsoft JhengHei UI", 9),
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        tk.Button(
            footer,
            text="完全關閉",
            command=self.quit,
            bg="#8f5b50",
            fg="white",
            activebackground="#74463e",
            activeforeground="white",
            font=("Microsoft JhengHei UI", 9, "bold"),
        ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(5, 0))
        self._fit_control_panel(panel)
        return panel

    def _fit_control_panel(self, panel: tk.Toplevel) -> None:
        """Open the full two-column panel at a DPI-correct, screen-safe size."""
        panel.update_idletasks()
        dpi_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        work_width = self.work_right - self.work_left
        work_height = self.work_bottom - self.work_top
        margin = max(24, round(24 * dpi_scale))
        width = min(work_width - margin * 2, max(panel.winfo_reqwidth(), round(760 * dpi_scale)))
        height = min(work_height - margin * 2, max(panel.winfo_reqheight(), round(620 * dpi_scale)))
        width = max(1, width)
        height = max(1, height)
        x = self.work_left + max(0, (work_width - width) // 2)
        y = self.work_top + max(0, (work_height - height) // 2)
        panel.minsize(min(width, round(650 * dpi_scale)), min(height, round(540 * dpi_scale)))
        panel.geometry(f"{width}x{height}+{x}+{y}")

    def show_panel(self) -> None:
        self._fit_control_panel(self.panel)
        self.panel.deiconify()
        self.panel.lift()
        self.panel.focus_force()

    def show_tray_menu(self) -> None:
        pointer_x, pointer_y = self.root.winfo_pointerxy()
        try:
            self.menu.tk_popup(pointer_x, pointer_y)
        finally:
            self.menu.grab_release()

    def toggle_startup(self) -> None:
        requested = bool(self.startup_var.get())
        try:
            set_startup_enabled(requested)
        except OSError as error:
            self.startup_var.set(is_startup_enabled())
            self.panel_status_var.set(f"自動啟動設定失敗：{error}")
        else:
            self.panel_status_var.set("已啟用開機自動啟動" if requested else "已停用開機自動啟動")

    def schedule_cat_resize(self, value: str) -> None:
        size = int(float(value))
        self.size_label_var.set(f"貓咪大小：{size}%")
        if self.resize_job is not None:
            self.root.after_cancel(self.resize_job)
        self.resize_job = self.root.after(280, self.start_background_resize)

    def _build_scaled_png_frames(
        self,
        size: int,
        source_rgba: list[tuple[int, int, bytearray]],
        base_divisor: int,
    ) -> list[tuple[bytes, int, int]]:
        ratio = size / (100 * base_divisor)
        results: list[tuple[bytes, int, int]] = []
        for source_width, source_height, source_pixels in source_rgba:
            target_width = max(1, round(source_width * ratio))
            target_height = max(1, round(source_height * ratio))
            smooth_pixels = resize_rgba_bilinear(
                source_pixels,
                source_width,
                source_height,
                target_width,
                target_height,
            )
            results.append(
                (
                    encode_rgba_png(target_width, target_height, smooth_pixels),
                    target_width,
                    target_height,
                )
            )
        return results

    def start_background_resize(self) -> None:
        self.resize_job = None
        if not self.source_rgba:
            return
        size = min(300, max(75, int(self.size_var.get())))
        self.resize_request_id += 1
        request_id = self.resize_request_id
        source_rgba = self.source_rgba
        base_divisor = max(1, int(self.config.get("sprite_scale", 2)))
        self.resize_in_progress = True

        def resize_worker() -> None:
            scaled = self._build_scaled_png_frames(size, source_rgba, base_divisor)
            self.resize_results.put((request_id, size, scaled))

        threading.Thread(
            target=resize_worker,
            name=f"desktop-cat-resize-{request_id}",
            daemon=True,
        ).start()

    def load_hand_images(self, size: int) -> None:
        target_size = round(
            104 * min(1.75, max(0.82, size / DEFAULT_CAT_SIZE))
        )
        loaded: dict[str, tk.PhotoImage] = {}
        for mode, (width, height, pixels) in self.hand_source_rgba.items():
            scaled = resize_rgba_bilinear(
                pixels, width, height, target_size, target_size
            )
            loaded[mode] = tk.PhotoImage(
                data=encode_rgba_png(target_size, target_size, scaled),
                format="png",
            )
        self.hand_images = loaded

    def install_scaled_frames(
        self, size: int, scaled: list[tuple[bytes, int, int]]
    ) -> None:
        loaded: dict[tuple[int, int], tk.PhotoImage] = {}
        for index, (png_data, _width, _height) in enumerate(scaled):
            right = tk.PhotoImage(data=png_data, format="png")
            try:
                left = right.copy(subsample=(-1, 1))
            except tk.TclError:
                left = right
            loaded[(index, 1)] = right
            loaded[(index, -1)] = left
        self.frames = loaded

        max_width = max(image.width() for image in loaded.values())
        max_height = max(image.height() for image in loaded.values())
        self.window_width = max(230, max_width + 72)
        self.window_height = max(200, max_height + 48)
        self.y = self.work_bottom - self.window_height
        self.x = min(
            self.work_right - self.window_width + 24,
            max(self.work_left - 24, self.x),
        )
        self.canvas.configure(width=self.window_width, height=self.window_height)
        self.load_hand_images(size)
        self.canvas.coords(
            self.sprite_item, self.window_width // 2, self.window_height - 4
        )
        self.canvas.coords(self.message_item, self.window_width // 2, 16)
        if self.canvas.itemcget(self.hand_item, "state") != tk.HIDDEN:
            self.show_hand(
                self.touch_mode,
                self.window_width * 0.54,
                self.window_height * 0.40,
            )
        self.root.geometry(
            f"{self.window_width}x{self.window_height}+{round(self.x)}+{self.y}"
        )
        self.settings["cat_size"] = size
        save_settings(self.settings)
        if self.food and self.food_x is not None:
            self.food.destroy()
            bowl_scale = min(2.15, max(0.8, size / DEFAULT_CAT_SIZE))
            bowl_half = round(43 * bowl_scale)
            self.food_x = min(
                self.work_right - bowl_half,
                max(self.work_left + bowl_half, self.food_x),
            )
            self.food = FoodBowl(self.root, self.food_x, self.work_bottom, size)
            self.food.window.attributes("-topmost", bool(self.always_on_top.get()))
            reach = min(170.0, max(48.0, self.window_width * 0.28))
            min_center = self.work_left - 24 + self.window_width / 2
            max_center = self.work_right + 24 - self.window_width / 2
            self.food_target_center = min(
                max_center,
                max(min_center, self.food_x - self.direction * reach),
            )
        if self.wand:
            self.wand.destroy()
            self.wand = CatWand(self.root, size)
            self.wand.window.attributes("-topmost", bool(self.always_on_top.get()))

    def process_resize_results(self) -> None:
        while True:
            try:
                request_id, size, scaled = self.resize_results.get_nowait()
            except queue.Empty:
                return
            if request_id != self.resize_request_id:
                continue
            self.install_scaled_frames(size, scaled)
            self.resize_in_progress = False

    def apply_cat_size(self) -> None:
        self.resize_job = None
        if not self.source_rgba:
            return
        size = min(300, max(75, int(self.size_var.get())))
        base_divisor = max(1, int(self.config.get("sprite_scale", 2)))
        scaled = self._build_scaled_png_frames(size, self.source_rgba, base_divisor)
        self.install_scaled_frames(size, scaled)
        self.resize_in_progress = False

    def update_motion_speed(self, value: str) -> None:
        speed = min(160, max(60, int(float(value))))
        self.motion_speed_label_var.set(f"動作速度：{speed}%")
        self.settings["motion_speed"] = speed
        save_settings(self.settings)

    def select_cat_from_panel(self, _event: tk.Event | None = None) -> None:
        selected_name = self.cat_display_var.get()
        for cat_id, display_name in self.cat_display_names.items():
            if display_name == selected_name:
                self.load_cat(cat_id)
                return

    def toggle_sound(self) -> None:
        enabled = bool(self.sound_enabled_var.get())
        self.settings["sound_enabled"] = enabled
        save_settings(self.settings)
        if enabled:
            self.play_meow("short", force=True)
        else:
            self.stop_sound()

    def update_sound_volume(self, value: str) -> None:
        volume = min(100, max(10, int(float(value))))
        self.sound_volume_label_var.set(f"貓咪聲音量：{volume}%")
        self.settings["sound_volume"] = volume
        save_settings(self.settings)

    def preview_sound(self, _event: tk.Event | None = None) -> None:
        if self.sound_enabled_var.get():
            self.play_meow("short", force=True)

    def update_voice_frequency(self, _event: tk.Event | None = None) -> None:
        self.settings["voice_frequency"] = self.voice_frequency_var.get()
        save_settings(self.settings)
        self.next_random_meow = time.monotonic() + self.random_meow_delay()

    def random_meow_delay(self) -> float:
        mode = self.voice_frequency_var.get()
        ranges = {"安靜": (150.0, 300.0), "自然": (55.0, 150.0), "愛說話": (18.0, 55.0)}
        low, high = ranges.get(mode, ranges["自然"])
        return random.uniform(low, high)

    def volume_adjusted_sound(self, sound_name: str) -> Path:
        source = SOUNDS_DIR / REAL_SOUND_FILES.get(sound_name, "purr_real.wav")
        volume = min(100, max(10, int(self.sound_volume_var.get())))
        cache_dir = settings_path().parent / "sound_cache"
        cache = cache_dir / f"v{SOUND_CACHE_VERSION}_{source.stem}_{volume}.wav"
        if cache.exists() and cache.stat().st_mtime >= source.stat().st_mtime:
            return cache
        cache_dir.mkdir(parents=True, exist_ok=True)
        with wave.open(str(source), "rb") as wav:
            params = wav.getparams()
            samples = array("h")
            samples.frombytes(wav.readframes(wav.getnframes()))
        if sys.byteorder != "little":
            samples.byteswap()
        gain = adjusted_sound_gain(sound_name, volume)
        peak_limit = 30_000 if sound_name == "purr" else 32_767
        for index, sample in enumerate(samples):
            samples[index] = max(-peak_limit, min(peak_limit, round(sample * gain)))
        if sys.byteorder != "little":
            samples.byteswap()
        with wave.open(str(cache), "wb") as output:
            output.setparams(params)
            output.writeframes(samples.tobytes())
        return cache

    def play_meow(self, sound_name: str = "short", force: bool = False) -> None:
        if winsound is None or not self.sound_enabled_var.get() or not self.visible:
            return
        now = time.monotonic()
        if not force and now - self.last_meow < 1.2:
            return
        source = SOUNDS_DIR / REAL_SOUND_FILES.get(sound_name, REAL_SOUND_FILES["short"])
        if not source.exists():
            return
        try:
            sound = self.volume_adjusted_sound(sound_name)
            winsound.PlaySound(
                str(sound), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            )
            self.last_meow = now
        except (OSError, RuntimeError):
            pass

    def play_purr(self, seconds: float | None = None) -> None:
        if winsound is None or not self.sound_enabled_var.get() or not self.visible:
            return
        source = SOUNDS_DIR / REAL_SOUND_FILES["purr"]
        if not source.exists():
            return
        self.purr_token += 1
        token = self.purr_token
        try:
            sound = self.volume_adjusted_sound("purr")
            winsound.PlaySound(
                str(sound),
                winsound.SND_FILENAME
                | winsound.SND_ASYNC
                | winsound.SND_LOOP
                | winsound.SND_NODEFAULT,
            )
        except (OSError, RuntimeError):
            return
        if seconds is not None:
            self.root.after(
                max(100, round(seconds * 1000)),
                lambda: self.stop_purr(token),
            )

    def stop_purr(self, token: int | None = None) -> None:
        if token is not None and token != self.purr_token:
            return
        self.purr_token += 1
        self.stop_sound()

    @staticmethod
    def stop_sound() -> None:
        if winsound is not None:
            try:
                winsound.PlaySound(None, 0)
            except RuntimeError:
                pass

    def load_cat(self, cat_id: str) -> None:
        self.resize_request_id += 1
        self.resize_in_progress = False
        folder, config = self.cats[cat_id]
        errors = validate_cat_pack(folder, config)
        if errors:
            self.say("素材包有錯誤", 3.0)
            return
        self.config = config
        self.cat_folder = folder
        self.source_frames = [
            tk.PhotoImage(file=str(folder / relative)) for relative in config["frames"]
        ]
        self.source_rgba = [read_rgba_png(folder / relative) for relative in config["frames"]]
        preview_divisor = max(1, int(config.get("sprite_scale", 2)))
        self.preview_frames = {}
        for index, source in enumerate(self.source_frames):
            right = source.subsample(preview_divisor, preview_divisor)
            try:
                left = source.copy(subsample=(-preview_divisor, preview_divisor))
            except tk.TclError:
                left = right
            self.preview_frames[(index, 1)] = right
            self.preview_frames[(index, -1)] = left
        self.apply_cat_size()
        self.settings["cat"] = cat_id
        self.cat_choice.set(cat_id)
        self.cat_display_var.set(self.cat_display_names.get(cat_id, cat_id))
        save_settings(self.settings)
        first = self.frames[(int(config["animations"]["idle"]["frames"][0]), 1)]
        self.root.iconphoto(True, first)

    def show_menu(self, event: tk.Event) -> None:
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def toggle_topmost(self) -> None:
        value = bool(self.always_on_top.get())
        self.root.attributes("-topmost", value)
        if self.food:
            self.food.window.attributes("-topmost", value)
        if self.wand:
            self.wand.window.attributes("-topmost", value)
        self.settings["always_on_top"] = value
        save_settings(self.settings)

    def toggle_visible(self) -> None:
        self.visible = not self.visible
        if self.visible:
            now = time.monotonic()
            self.last_tick = now
            self.next_random_meow = now + self.random_meow_delay()
            self.set_state("idle", random.uniform(2.0, 4.0))
            self.root.deiconify()
            self.root.lift()
            self.cat_visibility_text.set("隱藏桌面貓咪")
        else:
            self.cancel_interaction(announce=False)
            self.stop_sound()
            self.root.withdraw()
            self.cat_visibility_text.set("顯示桌面貓咪")
        if self.food:
            self.food.window.deiconify() if self.visible else self.food.window.withdraw()
        if self.wand:
            self.wand.window.deiconify() if self.visible else self.wand.window.withdraw()

    def say(self, text: str, seconds: float = 2.0) -> None:
        self.canvas.itemconfigure(self.message_item, text=text)
        self.message_until = time.monotonic() + seconds

    def set_interaction_mode(self, mode: str) -> int:
        self.interaction_mode = mode
        self.interaction_token += 1
        labels = {
            "none": "目前沒有互動 · Esc 可隨時取消",
            "toy": "逗貓棒中 · 再按一次或 Esc 取消",
            "food": "餵飼料中 · 可直接切換其他互動",
            "pet": "摸摸中 · 拖曳手掌可以摸牠",
            "scratch": "搔下巴中 · 牠正在舒服地呼嚕",
        }
        if hasattr(self, "interaction_status_var"):
            self.interaction_status_var.set(labels.get(mode, labels["none"]))
        if hasattr(self, "action_buttons"):
            for name, button in self.action_buttons.items():
                active = name == mode
                button.configure(
                    bg="#ffd5b5" if active else "#fffdf9",
                    relief=tk.SUNKEN if active else tk.GROOVE,
                )
        return self.interaction_token

    def cancel_interaction(
        self,
        _event: tk.Event | None = None,
        *,
        announce: bool = True,
        set_idle: bool = True,
    ) -> None:
        had_interaction = self.interaction_mode != "none" or self.food or self.wand
        self.petting = False
        self.touch_mode = "pet"
        self.pet_sway = 0.0
        self.canvas.itemconfigure(self.hand_item, state=tk.HIDDEN, image="")
        self.remove_food()
        self.remove_toy()
        self.stop_purr()
        self.set_interaction_mode("none")
        self.velocity_x = 0.0
        if set_idle and self.config:
            self.set_state("idle", random.uniform(2.0, 4.0))
        if announce and had_interaction:
            self.say("互動已取消", 1.1)

    def begin_sleep(self) -> None:
        self.cancel_interaction(announce=False, set_idle=False)
        self.set_state("curl", 2.0)

    def show_hand(self, mode: str, x: float, y: float) -> None:
        image = self.hand_images.get(mode, self.hand_images.get("pet"))
        self.canvas.itemconfigure(
            self.hand_item,
            image=image,
            state=tk.NORMAL,
        )
        scale = min(1.75, max(0.82, self.size_var.get() / DEFAULT_CAT_SIZE))
        offset_x = 18 * scale
        offset_y = 18 * scale if mode == "scratch" else 24 * scale
        self.canvas.coords(
            self.hand_item,
            min(self.window_width - 36, max(36, x + offset_x)),
            min(self.window_height - 36, max(36, y - offset_y)),
        )

    def start_timed_touch(self, mode: str) -> None:
        if self.interaction_mode == mode:
            self.cancel_interaction()
            return
        self.cancel_interaction(announce=False, set_idle=False)
        token = self.set_interaction_mode(mode)
        state = "chin_scratch" if mode == "scratch" else "petted"
        duration = 3.2 if mode == "scratch" else 2.8
        self.touch_mode = mode
        self.set_state(state, duration)
        self.show_hand(mode, self.window_width * 0.54, self.window_height * 0.40)
        self.say("好舒服…呼嚕呼嚕" if mode == "scratch" else "呼嚕呼嚕…", 1.8)
        self.happiness = min(1.0, self.happiness + (0.09 if mode == "scratch" else 0.06))
        self.add_heart(time.monotonic())
        self.play_purr(duration)
        self.root.after(
            round(duration * 1000),
            lambda: self.finish_timed_touch(mode, token),
        )

    def finish_timed_touch(self, mode: str, token: int) -> None:
        if token != self.interaction_token or self.interaction_mode != mode:
            return
        self.canvas.itemconfigure(self.hand_item, state=tk.HIDDEN, image="")
        self.stop_purr()
        self.set_interaction_mode("none")
        self.set_state("idle", random.uniform(2.0, 4.0))

    def pet(self, _event: tk.Event | None = None) -> None:
        self.start_timed_touch("pet")

    def scratch_chin(self) -> None:
        self.start_timed_touch("scratch")

    def add_heart(self, now: float) -> None:
        heart = self.canvas.create_text(
            self.window_width // 2 + random.randint(-36, 36),
            max(38, self.window_height // 2 + random.randint(-48, 5)),
            text="♥",
            fill=random.choice(("#e76674", "#f08b84", "#eea06f")),
            font=("Segoe UI Symbol", random.randint(13, 19), "bold"),
        )
        self.heart_items.append((heart, now, random.uniform(-0.3, 0.3)))

    def start_pet(self, event: tk.Event) -> None:
        self.cancel_interaction(announce=False, set_idle=False)
        normalized_y = event.y / max(1, self.window_height)
        centered = abs(event.x - self.window_width / 2) < self.window_width * 0.30
        self.touch_mode = "scratch" if centered and 0.22 <= normalized_y <= 0.58 else "pet"
        self.petting = True
        self.last_pet_motion = time.monotonic()
        self.direction = -1 if event.x < self.window_width / 2 else 1
        self.pet_sway = -1.0 if event.x < self.window_width / 2 else 1.0
        self.set_interaction_mode(self.touch_mode)
        self.set_state("chin_scratch" if self.touch_mode == "scratch" else "petted", 1.3)
        self.show_hand(self.touch_mode, event.x, event.y)
        self.say("搔搔下巴…呼嚕" if self.touch_mode == "scratch" else "呼嚕呼嚕…", 1.4)
        self.happiness = min(1.0, self.happiness + 0.04)
        self.add_heart(time.monotonic())
        self.play_purr()

    def continue_pet(self, event: tk.Event) -> None:
        if not self.petting:
            return
        now = time.monotonic()
        normalized_y = event.y / max(1, self.window_height)
        centered = abs(event.x - self.window_width / 2) < self.window_width * 0.30
        new_mode = "scratch" if centered and 0.22 <= normalized_y <= 0.58 else "pet"
        if new_mode != self.touch_mode:
            self.touch_mode = new_mode
            self.set_interaction_mode(new_mode)
            self.set_state("chin_scratch" if new_mode == "scratch" else "petted", 1.3)
        self.show_hand(self.touch_mode, event.x, event.y)
        self.direction = -1 if event.x < self.window_width / 2 else 1
        self.pet_sway = max(-1.0, min(1.0, (event.x - self.window_width / 2) / 55.0))
        if now - self.last_pet_motion >= 0.11:
            self.last_pet_motion = now
            expected_state = "chin_scratch" if self.touch_mode == "scratch" else "petted"
            if self.state != expected_state:
                self.set_state(expected_state, 1.2)
            else:
                self.state_until = now + 1.2
            self.happiness = min(1.0, self.happiness + 0.012)
            if random.random() < 0.24:
                self.add_heart(now)

    def end_pet(self, _event: tk.Event | None = None) -> None:
        if not self.petting:
            return
        self.petting = False
        self.pet_sway = 0.0
        self.canvas.itemconfigure(self.hand_item, state=tk.HIDDEN, image="")
        self.stop_purr()
        self.set_interaction_mode("none")
        if self.state in {"petted", "chin_scratch"}:
            self.state_until = time.monotonic() + 1.0

    def use_toy(self) -> None:
        if self.interaction_mode == "toy" and self.wand:
            self.cancel_interaction()
            return
        self.cancel_interaction(announce=False, set_idle=False)
        self.set_interaction_mode("toy")
        self.wand = CatWand(self.root, int(self.size_var.get()))
        self.wand.window.attributes("-topmost", bool(self.always_on_top.get()))
        now = time.monotonic()
        self.toy_until = now + 18.0
        self.toy_next_pounce = now + random.uniform(0.35, 0.7)
        self.toy_next_jump = now + random.uniform(0.8, 1.4)
        self.velocity_x = 0.0
        self.set_state("stalk", self.toy_next_pounce - now)
        self.say("來玩！", 1.5)

    def place_food(self) -> None:
        if self.interaction_mode == "food" and self.food:
            self.cancel_interaction()
            return
        self.cancel_interaction(announce=False, set_idle=False)
        self.set_interaction_mode("food")
        cat_center = self.x + self.window_width / 2
        direction = random.choice((-1, 1))
        size_scale = max(0.75, int(self.size_var.get()) / DEFAULT_CAT_SIZE)
        bowl_half = round(43 * min(2.15, size_scale))
        desired = cat_center + direction * random.uniform(190.0, 350.0) * size_scale
        self.food_x = round(
            min(self.work_right - bowl_half, max(self.work_left + bowl_half, desired))
        )
        self.food = FoodBowl(
            self.root, self.food_x, self.work_bottom, int(self.size_var.get())
        )
        self.food.window.attributes("-topmost", bool(self.always_on_top.get()))
        self.direction = 1 if self.food_x > cat_center else -1
        reach = min(170.0, max(48.0, self.window_width * 0.28))
        min_center = self.work_left - 24 + self.window_width / 2
        max_center = self.work_right + 24 - self.window_width / 2
        self.food_target_center = min(
            max_center,
            max(min_center, self.food_x - self.direction * reach),
        )
        self.velocity_x = 0.0
        self.set_state("walk", 30.0)
        self.say("聞到香味了！", 1.8)
        self.play_meow("food")

    def remove_food(self) -> None:
        if self.food:
            self.food.destroy()
        self.food = None
        self.food_x = None
        self.food_target_center = None

    def remove_toy(self) -> None:
        if self.wand:
            self.wand.destroy()
        self.wand = None
        self.toy_until = 0.0
        self.toy_next_pounce = 0.0
        self.toy_next_jump = 0.0
        self.velocity_x = 0.0

    def set_state(self, name: str, duration: float) -> None:
        if name not in self.config.get("animations", {}):
            name = "idle"
        now = time.monotonic()
        if name == "walk" and self.state != "walk":
            self.walk_frame_phase = 0.0
        self.state = name
        self.state_started = now
        self.state_until = now + duration

    def choose_behavior(self) -> None:
        if self.state == "curl":
            self.velocity_x = 0.0
            self.set_state("sleep", random.uniform(28.0, 90.0))
            return
        if self.state == "sleep":
            self.set_state("stretch", 2.8)
            self.energy = min(1.0, self.energy + 0.28)
            return
        if self.state == "stalk":
            self.velocity_x = self.direction * random.uniform(280.0, 390.0)
            self.start_jump(random.uniform(280.0, 380.0))
            self.set_state("pounce", random.uniform(0.42, 0.62))
            return
        if self.state == "pounce":
            self.velocity_x = 0.0
            self.set_state("play", random.uniform(0.8, 1.5))
            return
        if self.state == "play":
            self.set_state("idle", random.uniform(3.0, 7.0))
            return

        choices = ["idle", "walk", "groom", "look", "stalk"]
        weights = [30, 26, 15, 18, 5]
        if self.energy < 0.45:
            choices.append("curl")
            weights.append(30)
        else:
            choices.append("curl")
            weights.append(10)
        choice = random.choices(choices, weights=weights, k=1)[0]
        durations = {
            "idle": (4.0, 12.0),
            "walk": (3.0, 9.0),
            "groom": (5.0, 12.0),
            "look": (3.0, 8.0),
            "stalk": (1.0, 2.4),
            "curl": (1.8, 2.8),
        }
        if choice in {"walk", "stalk"}:
            self.direction = random.choice((-1, 1))
        if choice == "walk":
            available_left = self.work_left + 40
            available_right = self.work_right - 40
            distance = random.uniform(180.0, 620.0) * self.direction
            self.walk_target_x = min(
                available_right,
                max(available_left, self.x + self.window_width / 2 + distance),
            )
            self.walk_speed = random.uniform(66.0, 105.0)
            self.velocity_x = 0.0
        elif choice == "look" and random.random() < 0.45:
            self.direction *= -1
        elif choice not in {"stalk", "pounce"}:
            self.velocity_x = 0.0
        low, high = durations[choice]
        self.set_state(choice, random.uniform(low, high))

    @staticmethod
    def approach(current: float, target: float, maximum_change: float) -> float:
        if current < target:
            return min(target, current + maximum_change)
        return max(target, current - maximum_change)

    def start_jump(self, upward_speed: float) -> None:
        if self.is_jumping:
            return
        self.is_jumping = True
        self.velocity_y = -abs(upward_speed)
        self.jump_offset = min(0.0, self.jump_offset)

    def update_vertical_motion(self, dt: float) -> None:
        if not self.is_jumping:
            self.jump_offset = 0.0
            return
        self.jump_offset += self.velocity_y * dt
        self.velocity_y += 1850.0 * dt
        if self.jump_offset >= 0.0 and self.velocity_y > 0.0:
            self.jump_offset = 0.0
            self.velocity_y = 0.0
            self.is_jumping = False
            if self.wand:
                self.set_state("play", random.uniform(0.7, 1.3))

    def update_motion(self, dt: float, now: float) -> None:
        previous_x = self.x
        min_x = self.work_left - 24
        max_x = self.work_right - self.window_width + 24
        cat_center = self.x + self.window_width / 2

        if self.wand and now < self.toy_until:
            pointer_x, pointer_y = self.root.winfo_pointerxy()
            self.wand.follow_pointer(pointer_x, pointer_y)
            delta = pointer_x - cat_center
            distance = abs(delta)
            target_height = max(0.0, self.work_bottom - pointer_y)
            if distance > 12:
                self.direction = 1 if delta > 0 else -1

            if (
                not self.is_jumping
                and now >= self.toy_next_jump
                and target_height > 120.0
                and distance < 340.0
            ):
                jump_speed = min(1180.0, 650.0 + target_height * 1.05)
                self.start_jump(jump_speed)
                self.velocity_x = self.direction * min(420.0, 130.0 + distance * 0.8)
                self.set_state("pounce", random.uniform(0.65, 1.0))
                self.toy_next_jump = now + random.uniform(2.0, 3.8)
                self.toy_next_pounce = now + random.uniform(1.5, 2.7)
            elif self.state == "stalk" and now < self.state_until:
                self.velocity_x = self.approach(self.velocity_x, 0.0, 900.0 * dt)
            elif self.state == "pounce" and (now < self.state_until or self.is_jumping):
                self.x += self.velocity_x * dt
                self.velocity_x *= 0.96
                self.energy = max(0.0, self.energy - 0.035 * dt)
            elif now >= self.toy_next_pounce and distance > 48:
                burst_speed = min(680.0, 390.0 + distance * 0.72)
                self.velocity_x = self.direction * burst_speed
                self.set_state("pounce", random.uniform(0.32, 0.5))
                self.toy_next_pounce = now + random.uniform(1.25, 2.5)
            elif distance > 86:
                chase_speed = min(460.0, 180.0 + distance * 0.72)
                desired_velocity = self.direction * chase_speed
                self.velocity_x = self.approach(
                    self.velocity_x, desired_velocity, 1250.0 * dt
                )
                self.x += self.velocity_x * dt
                if self.state != "walk":
                    self.set_state("walk", 0.7)
            else:
                self.velocity_x = self.approach(self.velocity_x, 0.0, 1500.0 * dt)
                self.x += self.velocity_x * dt
                if self.state != "play":
                    self.set_state("play", random.uniform(0.8, 1.5))
        elif self.wand:
            self.remove_toy()
            self.set_interaction_mode("none")
            self.set_state("groom", random.uniform(2.5, 4.5))

        elif self.food_x is not None and self.food_target_center is not None:
            delta = self.food_target_center - cat_center
            if abs(delta) > 14 and self.state != "eat":
                self.direction = 1 if delta > 0 else -1
                if self.state != "walk":
                    self.set_state("walk", 30.0)
                desired_velocity = self.direction * min(190.0, 78.0 + abs(delta) * 0.28)
                self.velocity_x = self.approach(
                    self.velocity_x, desired_velocity, 620.0 * dt
                )
                self.x += self.velocity_x * dt
            elif self.state != "eat":
                self.velocity_x = 0.0
                self.direction = 1 if self.food_x > cat_center else -1
                self.set_state("eat", random.uniform(9.0, 15.0))
                self.say("好吃！", 1.8)
            elif self.state == "eat" and now >= self.state_until:
                self.remove_food()
                self.set_interaction_mode("none")
                self.energy = min(1.0, self.energy + 0.22)
                self.happiness = min(1.0, self.happiness + 0.18)
                self.set_state("groom", 3.5)

        elif self.state == "walk":
            target = self.walk_target_x
            if target is None:
                target = self.x + self.window_width / 2 + self.direction * 300
                self.walk_target_x = target
            delta = target - cat_center
            if abs(delta) < 18:
                self.velocity_x = self.approach(self.velocity_x, 0.0, 320.0 * dt)
                self.state_until = min(self.state_until, now + 0.15)
            else:
                self.direction = 1 if delta > 0 else -1
                braking_distance = (self.velocity_x * self.velocity_x) / (2 * 260.0)
                desired_speed = min(self.walk_speed, max(28.0, abs(delta) * 0.75))
                if abs(delta) < braking_distance + 35:
                    desired_speed = min(desired_speed, 42.0)
                self.velocity_x = self.approach(
                    self.velocity_x, self.direction * desired_speed, 260.0 * dt
                )
            self.x += self.velocity_x * dt
            self.energy = max(0.0, self.energy - 0.004 * dt)
        elif self.state == "pounce":
            self.x += self.velocity_x * dt
            self.velocity_x *= 0.95
        else:
            self.velocity_x = self.approach(self.velocity_x, 0.0, 500.0 * dt)

        if self.x <= min_x:
            self.x, self.direction = min_x, 1
            self.velocity_x = max(0.0, self.velocity_x)
        elif self.x >= max_x:
            self.x, self.direction = max_x, -1
            self.velocity_x = min(0.0, self.velocity_x)
        if self.state == "walk":
            visual_scale = min(2.4, max(0.7, self.size_var.get() / DEFAULT_CAT_SIZE))
            pixels_per_frame = 13.5 * visual_scale
            self.walk_frame_phase += abs(self.x - previous_x) / pixels_per_frame
        self.update_vertical_motion(dt)

    def update_hearts(self, now: float) -> None:
        remaining: list[tuple[int, float, float]] = []
        for item, created, drift in self.heart_items:
            age = now - created
            if age > 1.5:
                self.canvas.delete(item)
                continue
            self.canvas.move(item, drift, -1.15)
            remaining.append((item, created, drift))
        self.heart_items = remaining

    def render(self, now: float) -> None:
        animation = self.config["animations"].get(
            self.state, self.config["animations"]["idle"]
        )
        sequence = animation["frames"]
        fps = float(animation.get("fps", 2.0))
        motion_factor = self.motion_speed_var.get() / 100.0
        if self.state == "sleep":
            motion_factor = 1.0
        if self.state == "walk":
            frame_index = int(self.walk_frame_phase) % len(sequence)
        else:
            frame_index = int((now - self.state_started) * fps * motion_factor) % len(sequence)
        image = self.frames[(int(sequence[frame_index]), self.direction)]
        self.canvas.itemconfigure(self.sprite_item, image=image)
        sprite_x = self.window_width // 2
        sprite_y = self.window_height - 4
        phase = (now - self.state_started) * fps * motion_factor * math.tau
        size_factor = min(2.4, max(0.75, self.size_var.get() / DEFAULT_CAT_SIZE))
        if self.state == "pounce":
            sprite_y -= round(abs(math.sin(min(math.pi, phase / 3.0))) * 2.2 * size_factor)
        if self.state == "petted":
            natural_sway = 7.0 * math.sin((now - self.state_started) * 5.2)
            sprite_x += round(natural_sway + self.pet_sway * 10.0)
        elif self.state == "chin_scratch":
            natural_sway = 3.5 * math.sin((now - self.state_started) * 3.1)
            sprite_x += round(natural_sway + self.pet_sway * 4.0)
        self.canvas.coords(self.sprite_item, sprite_x, sprite_y)
        self.panel_preview.configure(
            image=self.preview_frames[(int(sequence[frame_index]), self.direction)]
        )
        state_labels = {
            "idle": "悠閒地坐著",
            "walk": "正在桌面散步",
            "groom": "仔細整理毛髮",
            "look": "發現了有趣的東西",
            "curl": "準備睡覺",
            "sleep": "正在熟睡",
            "stretch": "伸一個大懶腰",
            "stalk": "偷偷接近目標",
            "pounce": "撲向看見的東西",
            "play": "正在玩逗貓棒",
            "eat": "正在享用飼料",
            "petted": "舒服地呼嚕呼嚕",
            "chin_scratch": "抬起下巴享受搔癢",
        }
        if self.resize_in_progress:
            self.panel_status_var.set("正在平滑調整大小…")
        else:
            self.panel_status_var.set(state_labels.get(self.state, "正在陪著你"))
        self.energy_progress["value"] = round(self.energy * 100)
        self.happiness_progress["value"] = round(self.happiness * 100)
        self.root.geometry(
            f"{self.window_width}x{self.window_height}+{round(self.x)}+"
            f"{round(self.y + self.jump_offset)}"
        )

    def process_events(self) -> None:
        while True:
            try:
                action, detail = self.events.get_nowait()
            except queue.Empty:
                return
            if action == "toy":
                self.use_toy()
            elif action == "food":
                self.place_food()
            elif action == "toggle":
                self.toggle_visible()
            elif action == "cancel":
                self.cancel_interaction()
            elif action == "quit":
                self.quit()
            elif action == "tray_open":
                self.show_panel()
            elif action == "tray_menu":
                self.show_tray_menu()
            elif action == "warning":
                self.say(detail, 4.0)

    def poll_escape_key(self) -> None:
        if sys.platform != "win32":
            return
        is_down = bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        if (
            is_down
            and not self.escape_was_down
            and (
                self.interaction_mode != "none"
                or self.food is not None
                or self.wand is not None
                or self.petting
            )
        ):
            self.cancel_interaction()
        self.escape_was_down = is_down

    def tick(self) -> None:
        if self.closing:
            return
        now = time.monotonic()
        dt = min(0.08, now - self.last_tick)
        self.last_tick = now
        self.poll_escape_key()
        self.process_events()
        self.process_resize_results()
        if not self.visible:
            self.last_tick = now
            self.root.after(TICK_MS, self.tick)
            return
        self.energy = max(0.0, self.energy - 0.00055 * dt)
        self.happiness = max(0.0, self.happiness - 0.00035 * dt)
        motion_dt = dt * self.motion_speed_var.get() / 100.0
        self.update_motion(motion_dt, now)
        if self.interaction_mode == "none" and not self.food and not self.wand and now >= self.state_until:
            self.choose_behavior()
        if now >= self.next_random_meow:
            if self.state not in {"sleep", "eat", "pounce", "petted", "chin_scratch"}:
                self.play_meow(random.choice(("short", "happy")))
            self.next_random_meow = now + self.random_meow_delay()
        if now >= self.message_until:
            self.canvas.itemconfigure(self.message_item, text="")
        self.update_hearts(now)
        self.render(now)
        self.root.after(TICK_MS, self.tick)

    def quit(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.hotkeys.stop()
        self.tray.stop()
        self.stop_sound()
        self.remove_food()
        self.remove_toy()
        self.root.destroy()


def run_check() -> int:
    cats = discover_cats()
    if not cats:
        print("ERROR: 找不到任何貓咪素材包")
        return 1
    failed = False
    print(f"找到 {len(cats)} 個貓咪素材包：")
    for cat_id, (folder, config) in cats.items():
        errors = validate_cat_pack(folder, config)
        if errors:
            failed = True
            print(f"  [FAIL] {cat_id}: {'; '.join(errors)}")
        else:
            print(
                f"  [OK] {config.get('name', cat_id)} — "
                f"{len(config['frames'])} 影格 / {len(config['animations'])} 動畫"
            )
    print("程式僅使用 Python 標準函式庫。")
    return 1 if failed else 0


def main() -> int:
    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if sys.stderr is not None and hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--check", action="store_true", help="檢查素材與設定後結束")
    parser.add_argument("--install-startup", action="store_true", help="啟用開機自動啟動")
    parser.add_argument("--remove-startup", action="store_true", help="停用開機自動啟動")
    parser.add_argument("--show-panel", action="store_true", help="啟動後顯示控制面板")
    args = parser.parse_args()
    if args.check:
        return run_check()
    if sys.platform != "win32":
        print("這個桌面版本目前支援 Windows。", file=sys.stderr)
        return 1
    if args.install_startup or args.remove_startup:
        set_startup_enabled(args.install_startup)
        print("已啟用開機自動啟動。" if args.install_startup else "已停用開機自動啟動。")
        return 0
    if not acquire_single_instance():
        ctypes.windll.user32.MessageBoxW(None, "貓咪已經在桌面上了。", APP_NAME, 0x40)
        return 0
    enable_dpi_awareness()
    root = tk.Tk()
    try:
        DesktopCatApp(root, show_panel_on_start=args.show_panel)
        root.mainloop()
    except Exception as error:
        try:
            ctypes.windll.user32.MessageBoxW(None, str(error), APP_NAME, 0x10)
        except (AttributeError, OSError):
            print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

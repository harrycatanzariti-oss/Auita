"""Moving Aiuta's own window: into a corner (kept on top) and back again.

Used while the AI agent works and during a help call, so the screen behind
it is free to use and the Stop / Hang up button is always in reach.
Only does anything on Windows; elsewhere the window stays where it is.
"""
from __future__ import annotations

import sys

TITLE = "Aiuta"  # the window's title, from <title> in web/index.html
_saved: tuple[int, int, int, int] | None = None


def compact(on: bool, size: tuple[int, int] = (440, 420)) -> None:
    global _saved
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = user32.FindWindowW(None, TITLE)
        if not hwnd:
            return
        HWND_TOPMOST, HWND_NOTOPMOST, SWP_SHOWWINDOW = -1, -2, 0x40

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        if on:
            if _saved is None:
                r = RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                _saved = (r.left, r.top, r.right - r.left, r.bottom - r.top)
            sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
            w, h = size
            user32.SetWindowPos(hwnd, HWND_TOPMOST, sw - w - 16, sh - h - 64, w, h, SWP_SHOWWINDOW)
        elif _saved:
            x, y, w, h = _saved
            user32.SetWindowPos(hwnd, HWND_NOTOPMOST, x, y, w, h, SWP_SHOWWINDOW)
            _saved = None
    except Exception:
        pass  # moving the window is a nicety; never let it break anything


def exists() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes
        return bool(ctypes.windll.user32.FindWindowW(None, TITLE))  # type: ignore[attr-defined]
    except Exception:
        return False


def press_into_window(key: str) -> bool:
    """Bring Aiuta's window to the front and press `key` (e.g. "F23") into it.

    Used by the physical button: a real key press lets the window share the screen.
    """
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes
        from ctypes import wintypes

        from .config import BUTTON_KEYS

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.FindWindowW(None, TITLE)
        if not hwnd:
            return False
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        if user32.GetForegroundWindow() != hwnd and not user32.SetForegroundWindow(hwnd):
            # Windows only lets the app that has the keyboard change the front window;
            # briefly share its input queue to be allowed to.
            front = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
            mine = kernel32.GetCurrentThreadId()
            user32.AttachThreadInput(mine, front, True)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.AttachThreadInput(mine, front, False)
        if user32.GetForegroundWindow() != hwnd:
            return False

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_size_t)]

        class _U(ctypes.Union):
            _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]

        vk = BUTTON_KEYS[key]
        down, up = INPUT(type=1), INPUT(type=1)
        down.u.ki = KEYBDINPUT(wVk=vk)
        up.u.ki = KEYBDINPUT(wVk=vk, dwFlags=2)  # KEYEVENTF_KEYUP
        arr = (INPUT * 2)(down, up)
        return user32.SendInput(2, arr, ctypes.sizeof(INPUT)) == 2
    except Exception:
        return False

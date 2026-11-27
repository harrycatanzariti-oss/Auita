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

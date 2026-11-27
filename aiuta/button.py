"""A physical button on the desk that calls the family.

Any USB or Bluetooth button that can be set to press a key works: a one-key
USB keyboard, a programmable macro pad, a big "easy button", or a smart
button whose computer app sends a keypress. Set it to send F24 (or the key
chosen in setup). F13-F24 are on no normal keyboard, so nothing else uses them.

Aiuta listens for that key anywhere on Windows (RegisterHotKey), even when its
window is closed or behind other windows. When it's pressed:

  1. Open Aiuta's window if it isn't open, and bring it to the front.
  2. Press a second, private key (F23) into the window. A real key press
     counts as the person pressing something, which the browser needs before
     it will share the screen. The window then starts calling the family.

Only does anything on Windows; elsewhere the setting is simply ignored.
"""
from __future__ import annotations

import sys
import threading

from . import config

WM_HOTKEY, WM_QUIT, MOD_NOREPEAT = 0x0312, 0x0012, 0x4000


def poke_key(button_key: str) -> str:
    """The private key pressed into the window (never the same as the button's own key)."""
    return "F22" if button_key == "F23" else "F23"


class Button:
    """Listens for one key, system-wide, and calls on_press when it's pressed."""

    def __init__(self, on_press):
        self.on_press = on_press
        self.key = ""
        self._thread: threading.Thread | None = None
        self._thread_id = 0

    @property
    def available(self) -> bool:
        return sys.platform.startswith("win")

    def set_key(self, key: str) -> None:
        if key == self.key and (self._thread or not key):
            return
        self.stop()
        self.key = key
        if key and key in config.BUTTON_KEYS and self.available:
            ready = threading.Event()
            self._thread = threading.Thread(target=self._listen, args=(config.BUTTON_KEYS[key], ready),
                                            daemon=True)
            self._thread.start()
            ready.wait(2)

    def stop(self) -> None:
        if self._thread and self._thread_id:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)  # type: ignore[attr-defined]
            except Exception:
                pass
        self._thread, self._thread_id = None, 0

    def _listen(self, vk: int, ready: threading.Event) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        self._thread_id = kernel32.GetCurrentThreadId()
        ok = user32.RegisterHotKey(None, 1, MOD_NOREPEAT, vk)
        ready.set()
        if not ok:
            print("Couldn't listen for the button key (another program uses it).")
            return
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    threading.Thread(target=self.on_press, daemon=True).start()
        finally:
            user32.UnregisterHotKey(None, 1)

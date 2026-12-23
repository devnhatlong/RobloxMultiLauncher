"""Con trỏ màu "#1", "#2"... vẽ trên từng cửa sổ Roblox cho tab "Chuột" (chỉ để nhìn)."""
from __future__ import annotations

import ctypes
import tkinter as tk
from ctypes import wintypes as w

COLORS = ("#ff4d4d", "#3da5ff", "#4ddb7a", "#ffc83d", "#c77dff", "#ff8f3d", "#3de0d0", "#ff7ac0")

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetAncestor.argtypes = [w.HWND, w.UINT]
_u32.GetAncestor.restype = w.HWND
_u32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
_u32.SetWindowLongW.argtypes = [w.HWND, ctypes.c_int, w.LONG]


class CursorOverlay:
    """1 con trỏ màu "#n" nằm trên cùng, bấm xuyên qua được. Chỉ dùng ở luồng giao diện."""

    def __init__(self, root: tk.Misc, n: int) -> None:
        self.at: tuple[int, int] | None = None
        t = self.top = tk.Toplevel(root)
        t.withdraw()
        t.overrideredirect(True)
        t.attributes("-topmost", True, "-transparentcolor", "#010101")
        c = tk.Canvas(t, width=44, height=32, bg="#010101", highlightthickness=0)
        c.pack()
        color = COLORS[(n - 1) % len(COLORS)]
        c.create_polygon(0, 0, 0, 22, 6, 17, 15, 17, fill=color, outline="white")
        c.create_text(30, 22, text=f"#{n}", fill=color, font=("Segoe UI", 11, "bold"))
        t.update_idletasks()
        h = _u32.GetAncestor(t.winfo_id(), 2)
        # TRANSPARENT | TOOLWINDOW | NOACTIVATE
        _u32.SetWindowLongW(h, -20, _u32.GetWindowLongW(h, -20) | 0x20 | 0x80 | 0x8000000)

    def show(self, at: tuple[int, int] | None) -> None:
        if at == self.at:
            return
        if at is None:
            self.top.withdraw()
        else:
            self.top.geometry(f"+{at[0] + 2}+{at[1] + 2}")  # lệch 2px, không che điểm bấm
            if self.at is None:
                self.top.deiconify()
        self.at = at

    def destroy(self) -> None:
        self.top.destroy()

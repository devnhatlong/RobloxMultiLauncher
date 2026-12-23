"""Test: click cùng 1 vị trí trên tất cả cửa sổ Roblox.

Cách dùng:
  1. Mở >= 2 cửa sổ Roblox (bằng launcher).
  2. Chạy:  python click_test.py
  3. Đưa chuột lên 1 nút trong MỘT cửa sổ Roblox, bấm F8 để ghi vị trí.
  4. Bấm:
       F9  = Cách A: PostMessage (gửi nền, không chiếm chuột)
       F10 = Cách B: chuyển focus từng cửa sổ + click thật (SendInput)
       F11 = Liệt kê lại các cửa sổ Roblox
       ESC = Thoát
Vị trí được lưu theo tỉ lệ (%) nên các cửa sổ khác kích thước vẫn đúng chỗ.
"""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

try:  # toạ độ thật, không bị scale DPI
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()

ROBLOX_EXE = "robloxplayerbeta.exe"

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_ACTIVATE = 0x0006
WM_SETFOCUS = 0x0007
MK_LBUTTON = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002
SW_RESTORE = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

VK_F8, VK_F9, VK_F10, VK_F11, VK_ESC = 0x77, 0x78, 0x79, 0x7A, 0x1B

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def process_name(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def find_roblox_windows() -> list[int]:
    result: list[int] = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if process_name(pid.value) != ROBLOX_EXE:
            return True
        r = wintypes.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(r))
        if r.right > 100 and r.bottom > 100:  # bỏ cửa sổ phụ nhỏ
            result.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return result


def client_size(hwnd: int) -> tuple[int, int]:
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    return r.right, r.bottom


def title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def root_window(hwnd: int) -> int:
    return user32.GetAncestor(hwnd, 2)  # GA_ROOT


def make_lparam(x: int, y: int) -> int:
    return (y & 0xFFFF) << 16 | (x & 0xFFFF)


def to_client(hwnd: int, rx: float, ry: float) -> tuple[int, int]:
    w, h = client_size(hwnd)
    return int(rx * w), int(ry * h)


# ---------- Cách A: PostMessage ----------
def click_postmessage(hwnd: int, rx: float, ry: float) -> None:
    x, y = to_client(hwnd, rx, ry)
    lp = make_lparam(x, y)
    user32.PostMessageW(hwnd, WM_ACTIVATE, 1, 0)
    user32.PostMessageW(hwnd, WM_SETFOCUS, 0, 0)
    user32.PostMessageW(hwnd, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.03)
    user32.PostMessageW(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(0.05)
    user32.PostMessageW(hwnd, WM_LBUTTONUP, 0, lp)


# ---------- Cách B: focus + click thật ----------
def force_foreground(hwnd: int) -> None:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    # Bấm Alt giả để Windows cho phép SetForegroundWindow
    user32.keybd_event(VK_MENU, 0, 0, 0)
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    user32.SetForegroundWindow(hwnd)


def move_mouse(sx: int, sy: int) -> None:
    """Di chuột tới toạ độ màn hình bằng input thật (tính cả nhiều màn hình)."""
    vx, vy, vw, vh = (user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
    user32.mouse_event(0x0001 | 0x4000 | 0x8000,  # MOVE | VIRTUALDESK | ABSOLUTE
                       round((sx - vx) * 65535 / max(vw - 1, 1)),
                       round((sy - vy) * 65535 / max(vh - 1, 1)), 0, 0)


def click_focus(hwnd: int, rx: float, ry: float) -> None:
    x, y = to_client(hwnd, rx, ry)
    pt = wintypes.POINT(x, y)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    force_foreground(hwnd)
    time.sleep(0.15)
    # Phải là chuyển động chuột thật: chỉ SetCursorPos thì Roblox không nhận hover,
    # click sẽ không ăn.
    for i in range(6, -1, -1):
        move_mouse(pt.x - i * 4, pt.y - i * 2)
        time.sleep(0.02)
    time.sleep(0.2)
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.12)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.1)


def pressed(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x0001)


def list_windows() -> list[int]:
    wins = find_roblox_windows()
    print(f"\nTìm thấy {len(wins)} cửa sổ Roblox:")
    for i, h in enumerate(wins, 1):
        w, hh = client_size(h)
        print(f"  {i}. hwnd={h:#x}  {w}x{hh}  '{title(h)}'")
    return wins


def main() -> None:
    print(__doc__)
    wins = list_windows()
    pos: tuple[float, float] | None = None
    for vk in (VK_F8, VK_F9, VK_F10, VK_F11, VK_ESC):
        pressed(vk)  # xoá trạng thái cũ

    while True:
        time.sleep(0.03)
        if pressed(VK_ESC):
            print("Thoát.")
            return

        if pressed(VK_F11):
            wins = list_windows()

        if pressed(VK_F8):
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            hwnd = root_window(user32.WindowFromPoint(pt))
            if hwnd not in wins:
                wins = find_roblox_windows()
            if hwnd not in wins:
                print("[F8] Chuột không nằm trên cửa sổ Roblox nào.")
                continue
            user32.ScreenToClient(hwnd, ctypes.byref(pt))
            w, h = client_size(hwnd)
            pos = (pt.x / w, pt.y / h)
            print(f"[F8] Đã lưu vị trí ({pt.x},{pt.y}) = {pos[0]:.1%} x {pos[1]:.1%}")

        f9, f10 = pressed(VK_F9), pressed(VK_F10)
        if f9 or f10:
            use_focus = f10
            if pos is None:
                print("Chưa có vị trí, bấm F8 trước.")
                continue
            wins = find_roblox_windows()
            name = "B (focus + click thật)" if use_focus else "A (PostMessage)"
            print(f"Click cách {name} vào {len(wins)} cửa sổ...")
            saved = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(saved))
            prev_fg = user32.GetForegroundWindow()
            for h in wins:
                (click_focus if use_focus else click_postmessage)(h, *pos)
            if use_focus:
                user32.SetCursorPos(saved.x, saved.y)
                if prev_fg:
                    force_foreground(prev_fg)
            print("Xong.")


if __name__ == "__main__":
    main()

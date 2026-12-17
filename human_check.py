"""Nhận diện và tự vượt bảng xác minh người thật ("Press and hold" / "Nhấn và giữ")
trong cửa sổ Roblox - lấy từ D:\\Project\\Roblox\\ocr_click.py (wait_human_check + các
hàm phụ), sửa lại để:
  * làm việc trên 1 cửa sổ cụ thể (nhiều cửa sổ Roblox mở cùng lúc khi Multi),
  * so khớp chữ bỏ dấu tiếng Việt (OCR đọc "Nhấn và giữ" hay "Nhan va giu" đều nhận),
  * không cần pyautogui.

Cần: pip install pillow winocr
"""
from __future__ import annotations

import ctypes
import re
import threading
import time
import unicodedata
from ctypes import wintypes
from typing import Callable, Optional, Tuple

from PIL import Image

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

Log = Callable[[str], None]

# Chuột thật chỉ có 1: khi nhiều cửa sổ cùng cần nhấn giữ thì làm lần lượt.
MOUSE_LOCK = threading.Lock()
OCR_LOCK = threading.Lock()

# ---------------------------------------------------------------- chữ cần nhận diện
# Nút nhấn giữ (so khớp bỏ dấu, không phân biệt hoa thường).
HOLD = [
    "press & hold",
    "press and hold",
    "pres & hold",
    "pres and hold",
    "hold to confirm",
    "Nhấn và giữ",
    "nhấn & giữ",
    "nhấn giữ",
]

HUMAN_CHECK = [
    "verify you're human",
    "confirm you're human",
    "hold the button",
    "reference id",
    "xác minh bạn là người",
    "xác nhận bạn là người",
] + HOLD

HUMAN_WAIT = 180.0   # chờ tối đa bảng xác minh tắt (giây)
HOLD_EXTRA = 20.0    # thấy nút hold thì cho thêm bấy nhiêu giây
CLEAR_FRAMES = 4     # bao nhiêu lần chụp liền không còn bảng = đã qua
HOLD_SECONDS = 10.0  # mỗi lần tự nhấn giữ (giây)
HOLD_TRIES = 8       # số lần tự nhấn giữ tối đa

ROBLOX_PROCESSES = {"robloxplayerbeta.exe", "windows10universal.exe", "roblox.exe"}

PW_CLIENTONLY, PW_RENDERFULLCONTENT = 0x1, 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9

user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.GetForegroundWindow.restype = wintypes.HWND
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def enable_dpi_awareness() -> None:
    """Để tọa độ chụp/bấm khớp nhau trên màn hình có scale (125%, 150%...)."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- tìm cửa sổ
def _process_name(pid: int) -> str:
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value.lower().rsplit("\\", 1)[-1]
        return ""
    finally:
        kernel32.CloseHandle(h)


def _window_title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def roblox_windows() -> dict[int, int]:
    """Các cửa sổ Roblox chính đang hiện: {hwnd: pid}."""
    found: dict[int, int] = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if _process_name(pid.value) in ROBLOX_PROCESSES or _window_title(hwnd) == "Roblox":
            r = wintypes.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(r))
            if (r.right >= 200 and r.bottom >= 150) or user32.IsIconic(hwnd):
                found[hwnd] = pid.value
        return True

    user32.EnumWindows(cb, 0)
    return found


_claimed: set[int] = set()
_claim_lock = threading.Lock()


def wait_new_window(before: set[int], pid: int | None, timeout: float = 90.0,
                    stop: Optional[threading.Event] = None) -> int | None:
    """Chờ cửa sổ Roblox MỚI (không có trong `before`, chưa bị luồng canh khác nhận) hiện ra;
    ưu tiên cửa sổ thuộc process `pid`. Cửa sổ trả về được đánh dấu là đã nhận."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if stop is not None and stop.is_set():
            return None
        wins = roblox_windows()
        with _claim_lock:
            _claimed.intersection_update(wins)  # quên các cửa sổ đã đóng
            new = {h: p for h, p in wins.items() if h not in before and h not in _claimed}
            pick = next((h for h, p in new.items() if pid and p == pid), None)
            if pick is None and new and time.time() > deadline - timeout + 5:
                pick = next(iter(new))  # 5s đầu chỉ nhận đúng pid, sau đó nhận cửa sổ mới bất kỳ
            if pick is not None:
                _claimed.add(pick)
                return pick
        time.sleep(0.5)
    return None


# ---------------------------------------------------------------- chụp + đọc chữ
class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def capture_window(hwnd) -> Image.Image:
    """Chụp vùng client của cửa sổ, kể cả khi bị cửa sổ khác che."""
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    w, h = r.right, r.bottom
    if w <= 0 or h <= 0:
        raise RuntimeError("Cửa sổ Roblox có kích thước 0 (đang thu nhỏ?).")
    hwnd_dc = user32.GetDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        user32.PrintWindow(hwnd, mem_dc, PW_CLIENTONLY | PW_RENDERFULLCONTENT)
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(bmi)
        bmi.biWidth, bmi.biHeight = w, -h
        bmi.biPlanes, bmi.biBitCount = 1, 32
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def is_blank(img) -> bool:
    lo, hi = img.convert("L").getextrema()
    return hi - lo < 8


def read_lines(img, lang: str = "en"):
    """Đọc chữ (Windows OCR). Trả về list (text, (x, y, w, h)) theo tọa độ ảnh gốc."""
    import winocr

    scale = 2 if img.width < 1600 else 1
    src = img.resize((img.width * scale, img.height * scale), Image.LANCZOS) if scale > 1 else img
    with OCR_LOCK:  # nhiều cửa sổ được canh cùng lúc -> đọc lần lượt
        result = winocr.recognize_pil_sync(src, lang)
    lines = []
    for line in result["lines"]:
        rects = [wd["bounding_rect"] for wd in line["words"]]
        if not rects:
            continue
        x0 = min(r["x"] for r in rects)
        y0 = min(r["y"] for r in rects)
        x1 = max(r["x"] + r["width"] for r in rects)
        y1 = max(r["y"] + r["height"] for r in rects)
        lines.append((line["text"], (x0 / scale, y0 / scale, (x1 - x0) / scale, (y1 - y0) / scale)))
    return lines


def read_lines_zoom(img, lang: str = "en"):
    """Đọc lại phần giữa ảnh (bỏ 1/6 mỗi bên) - OCR hay sót chữ nhỏ trong ảnh lớn."""
    left, right = img.width // 6, img.width * 5 // 6
    lines = read_lines(img.crop((left, 0, right, img.height)), lang)
    return [(t, (x + left, y, w, h)) for t, (x, y, w, h) in lines]


def _norm(s: str) -> str:
    """Bỏ dấu tiếng Việt, viết thường, chỉ giữ a-z0-9: 'Nhấn và giữ' -> 'nhanvagiu'."""
    s = unicodedata.normalize("NFD", s.replace("đ", "d").replace("Đ", "D"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]", "", s.lower())


FUZZY_RATIO = 0.8


def _fuzzy_in(text: str, term: str, ratio: float = FUZZY_RATIO) -> bool:
    """`term` gần đúng có trong `text` (đã _norm). Windows OCR chỉ có tiếng Anh nên đọc
    'Nhấn và giữ' thành kiểu 'Nhån vå giff' -> 'nhanvagiff' vẫn phải khớp 'nhanvagiu'."""
    if term in text:
        return True
    if len(term) < 6:
        return False
    from difflib import SequenceMatcher
    n = len(term)
    for size in range(max(1, n - 2), n + 3):
        for i in range(0, max(1, len(text) - size + 1)):
            if SequenceMatcher(None, text[i:i + size], term).ratio() >= ratio:
                return True
    return False


def find_text(lines, target: str, fuzzy: bool = False):
    """Tâm (x, y) của dòng khớp `target` (ưu tiên khớp nguyên dòng), hoặc None.
    fuzzy=True: chấp nhận OCR đọc sai vài ký tự."""
    t = _norm(target)
    if not t:
        return None
    exact = [b for text, b in lines if _norm(text) == t]
    partial = [b for text, b in lines if t in _norm(text)]
    if fuzzy and not exact and not partial:
        partial = [b for text, b in lines if _fuzzy_in(_norm(text), t)]
    for group in (exact, partial):
        if group:
            x, y, w, h = sorted(group, key=lambda b: (b[1], b[0]))[0]
            return int(x + w / 2), int(y + h / 2)
    return None


# ---------------------------------------------------------------- chuột thật
class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("_pad", ctypes.c_byte * 32)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x1, 0x2, 0x4
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
VK_MENU, KEYEVENTF_KEYUP = 0x12, 0x2


def _send_mouse(flags: int, sx: int | None = None, sy: int | None = None) -> None:
    inp = _INPUT(type=0)
    inp.mi.dwFlags = flags
    if sx is not None:
        vx, vy = user32.GetSystemMetrics(SM_XVIRTUALSCREEN), user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        vw, vh = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
        inp.mi.dx = round((sx - vx) * 65535 / max(vw - 1, 1))
        inp.mi.dy = round((sy - vy) * 65535 / max(vh - 1, 1))
        inp.mi.dwFlags |= MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def _tap_alt() -> None:
    """Nhấn Alt (thay cho pyautogui.press('alt')) để Windows cho đổi cửa sổ foreground."""
    for flags in (0, KEYEVENTF_KEYUP):
        inp = _INPUT(type=1)
        inp.ki.wVk, inp.ki.dwFlags = VK_MENU, flags
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def bring_to_front(hwnd) -> bool:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if user32.GetForegroundWindow() == hwnd:
        return True
    fg = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg, None)
    my_thread = kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(my_thread, fg_thread, True)
    try:
        _tap_alt()
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        user32.AttachThreadInput(my_thread, fg_thread, False)
    for _ in range(10):
        if user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------- human check
def _find_hold_pos(lines, img=None) -> Optional[Tuple[float, float]]:
    for fuzzy in (False, True):
        for term in HOLD:
            pos = find_text(lines, term, fuzzy)
            if pos:
                return pos
    if img is not None:  # OCR sót nút: đọc lại vùng giữa phóng to
        try:
            zoom = read_lines_zoom(img)
            for term in HOLD:
                pos = find_text(zoom, term, fuzzy=True)
                if pos:
                    return pos
        except Exception:  # noqa: BLE001
            pass
    return None


def _has_human_check(lines) -> bool:
    return any(find_text(lines, t, fuzzy=True) for t in HUMAN_CHECK)


def detect(hwnd) -> bool:
    """Chụp + đọc 1 lần: cửa sổ đang hiện bảng xác minh người thật?"""
    try:
        img = capture_window(hwnd)
    except (RuntimeError, OSError):
        return False
    if is_blank(img):
        return False
    lines = read_lines(img)
    return _has_human_check(lines) or _find_hold_pos(lines, img) is not None


# Chữ trên màn hình đang tải / vào server (chưa vào game hẳn).
LOADING_TEXTS = ["loading", "joining server", "joining", "connecting", "teleporting",
                 "please wait", "starting roblox", "checking for updates", "configuring",
                 "đang tải", "đang kết nối", "vui lòng chờ"]
# Màn hình chính của app Roblox (mở game không được thì đứng ở đây, không phải trong game).
APP_HOME_TEXTS = ["Charts", "Marketplace", "For you", "Recommended For You"]
# Hộp lỗi khi vào game.
ERROR_TEXTS = ["Disconnected", "Error Code", "Join Error", "Teleport Failed",
               "error when communicating", "Something went wrong", "kicked",
               "Server is full", "Game is full"]
# Màn "Loading World" nền đen: đã qua check / đang vào server (sắp vào game).
IN_WORLD_TEXTS = ["loading world", "objects left", "objects remaining",
                  "requesting character"]


def is_dark_bg(img, thresh: int = 45, frac: float = 0.72) -> bool:
    """Phần lớn khung hình là màu đen? (màn 'Loading World' nền đen của Roblox).
    Màn hình chính của app tuy nền tối nhưng đầy thumbnail game nhiều màu nên không đạt."""
    small = img.convert("L").resize((64, 64))
    px = small.getdata()
    dark = sum(1 for v in px if v < thresh)
    return dark >= len(px) * frac


def _in_world(lines) -> bool:
    return any(find_text(lines, t, fuzzy=True) for t in IN_WORLD_TEXTS)


def screen_state(hwnd) -> Tuple[str, str]:
    """Chụp + đọc 1 lần, trả về (trạng thái, chữ khớp):
    'check'   - đang hiện bảng check human,
    'error'   - hộp lỗi (Disconnected, Error Code...),
    'home'    - màn hình chính của app (chưa vào game),
    'world'   - màn 'Loading World' nền đen = đã qua check, đang vào server,
    'loading' - đang tải / splash sáng, hoặc ảnh trống,
    'game'    - không thuộc các loại trên = đã ở trong game."""
    img = capture_window(hwnd)
    if is_blank(img):
        return "loading", "(trống)"
    lines = read_lines(img)
    if _find_hold_pos(lines) is not None or _has_human_check(lines):
        return "check", ""
    for t in ERROR_TEXTS:
        if find_text(lines, t):
            return "error", t
    # Màn hình chính (app home) phải xét trước nền-đen: home cũng tối nhưng không phải vào game.
    for t in APP_HOME_TEXTS:
        if find_text(lines, t):
            return "home", t
    # Nền đen "Loading World" = đã qua check / đang vào server -> có thể sang acc khác.
    if _in_world(lines) or is_dark_bg(img):
        return "world", ""
    for t in LOADING_TEXTS:
        if find_text(lines, t):
            return "loading", t
    return "game", ""


def close_window_process(hwnd, timeout: float = 10.0) -> bool:
    """Tắt hẳn process Roblox sở hữu cửa sổ `hwnd`, chờ cửa sổ biến mất."""
    import subprocess
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value:
        subprocess.run(["taskkill", "/F", "/PID", str(pid.value)],
                       capture_output=True, creationflags=0x08000000)
    deadline = time.time() + timeout
    while time.time() < deadline and user32.IsWindow(hwnd):
        time.sleep(0.3)
    with _claim_lock:
        _claimed.discard(hwnd)
    return not user32.IsWindow(hwnd)


def _move_and_focus_hold(hwnd, pos) -> Tuple[int, int]:
    bring_to_front(hwnd)
    time.sleep(0.2)
    pt = wintypes.POINT(int(round(pos[0])), int(round(pos[1])))
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        raise ctypes.WinError(ctypes.get_last_error())
    for i in range(6, -1, -1):  # đi chuột vài bước cho giống người
        _send_mouse(0, pt.x - i * 4, pt.y - i * 2)
        time.sleep(0.015)
    user32.SetCursorPos(pt.x, pt.y)
    time.sleep(0.15)
    return pt.x, pt.y


HOLD_GONE_FRAMES = 2  # bảng check mất bấy nhiêu lần chụp liền mới thả chuột sớm


def _hold_mouse(hwnd, pos, hold_seconds: float, poll_interval: float = 1.0) -> bool:
    """Nhấn giữ chuột tại `pos` trong `hold_seconds`. Chỉ thả sớm khi cả nút lẫn bảng
    check đã mất HOLD_GONE_FRAMES lần chụp liền (lúc đang giữ nút đổi màu / có thanh chạy,
    OCR hay đọc sót 1 lần -> không được thả vì thế, thả là hỏng lượt giữ).
    True = thả vì bảng check đã biến mất trong lúc giữ (tức là đã qua)."""
    _move_and_focus_hold(hwnd, pos)
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    start = time.monotonic()
    gone = 0
    try:
        while time.monotonic() - start < hold_seconds:
            time.sleep(max(0.0, min(poll_interval, hold_seconds - (time.monotonic() - start))))
            try:
                img = capture_window(hwnd)
                lines = read_lines(img)
                if _find_hold_pos(lines) is None and not _has_human_check(lines):
                    gone += 1
                    if gone >= HOLD_GONE_FRAMES:
                        break
                else:
                    gone = 0
            except Exception:  # noqa: BLE001
                pass
    finally:
        _send_mouse(MOUSEEVENTF_LEFTUP)
    return gone >= HOLD_GONE_FRAMES


def _beep() -> None:
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except Exception:  # noqa: BLE001
        pass


def _check_gone(hwnd, delay: float = 0.7) -> bool:
    """Chụp lại 1 lần sau `delay` giây để chắc bảng check không hiện lại."""
    time.sleep(delay)
    try:
        img = capture_window(hwnd)
    except (RuntimeError, OSError):
        return False
    if is_blank(img):
        return False
    lines = read_lines(img)
    return _find_hold_pos(lines) is None and not _has_human_check(lines)


def wait_human_check(hwnd, log: Log = print, timeout: float = HUMAN_WAIT,
                     hold_seconds: float = HOLD_SECONDS, hold_tries: int = HOLD_TRIES,
                     stop: Optional[threading.Event] = None) -> bool:
    """Đang có bảng xác minh trên cửa sổ `hwnd`: tự nhấn giữ nút 'Press and hold' /
    'Nhấn và giữ' (tối đa `hold_tries` lần), chờ bảng tắt. True = đã qua."""
    _beep()
    log("Đang chờ xác minh người thật...")
    deadline = time.monotonic() + timeout
    hold_seen = False
    tries_used = 0
    reported_max = False
    logged_miss = False
    clear = 0

    while time.monotonic() < deadline:
        if stop is not None and stop.is_set():
            return False
        time.sleep(1.5)
        if not user32.IsWindow(hwnd):
            log("Cửa sổ Roblox đã đóng.")
            return False
        try:
            img = capture_window(hwnd)
        except (RuntimeError, OSError):
            clear = 0
            continue

        lines = read_lines(img)
        hold_pos = _find_hold_pos(lines, img)
        is_hold = hold_pos is not None
        is_check = is_hold or _has_human_check(lines)

        if is_check and not is_hold and not logged_miss:
            logged_miss = True
            log(f"Thấy bảng xác minh nhưng chưa bắt được nút hold (OCR: {[t for t, _ in lines][:12]}).")

        if is_hold and not hold_seen:
            hold_seen = True
            deadline += HOLD_EXTRA
            log(f"Phát hiện nút nhấn giữ tại ({int(hold_pos[0])}, {int(hold_pos[1])}) - tự nhấn giữ.")

        if is_hold and tries_used < hold_tries:
            tries_used += 1
            log(f"Nhấn giữ lần {tries_used}/{hold_tries} ({hold_seconds:g} giây)...")
            gone = False
            try:
                with MOUSE_LOCK:
                    gone = _hold_mouse(hwnd, hold_pos, hold_seconds)
            except Exception as exc:  # noqa: BLE001
                log(f"Lỗi khi nhấn giữ lần {tries_used}: {exc}")
            if gone and _check_gone(hwnd):
                # Bảng mất ngay trong lúc giữ + chụp lại vẫn không còn = đã qua, khỏi chờ thêm.
                log("Bảng xác minh đã tắt (qua check).")
                return True
            clear = 0
            continue

        if is_hold and tries_used >= hold_tries and not reported_max:
            reported_max = True
            log("Đã tự nhấn giữ nhiều lần chưa qua - hãy nhấn giữ thủ công.")

        if is_check:
            clear = 0
            continue

        clear += 1
        if clear >= CLEAR_FRAMES:
            log("Bảng xác minh đã tắt.")
            return True

    log("Hết giờ chờ xác minh người thật.")
    return False

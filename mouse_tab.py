"""Tab "AU_REG": nút Play mở đủ số cửa sổ Roblox không đăng nhập rồi tự bấm chuột.
Mỗi cửa sổ có chữ cần bấm + nhịp bấm riêng, hoặc chạy kịch bản REG tự động tới bước
nhập xong mật khẩu và bấm "Create Account#-1".

App chụp cửa sổ, OCR tìm chữ rồi bấm chuột thật vào đó. Roblox bỏ qua click gửi ngầm
(PostMessage) nên phải dùng chuột thật.

Mỗi cửa sổ có 1 luồng riêng: tự chụp, tự chờ chữ hiện ra, tự tính nhịp. Cửa sổ load chậm hay
bị treo không làm chậm cửa sổ khác. Chỉ lúc bấm/gõ/lăn chuột mới xếp hàng, vì Windows có 1 con trỏ.

  F8  = lấy chữ dưới con trỏ, lưu cho cửa sổ đó
  F10 = Play / dừng
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from difflib import SequenceMatcher
from tkinter import ttk
from typing import Callable

from cursor_overlay import CursorOverlay

try:
    import human_check as hc
except Exception:  # noqa: BLE001  (thiếu pillow -> tab bị khóa)
    hc = None

VK_F8, VK_F10 = 0x77, 0x79
POLL_MS = 40
REFRESH_SECONDS = 1.0
DEFAULT_EVERY = 5
PLAY_TEXT = "▶ Play (F10)"
RETRY_SECONDS = 1.0    # chưa thấy chữ (đang load) thì bao lâu xem lại
BLOCKED_SECONDS = 3.0  # bị che / không lên trước được thì chờ lâu hơn, khỏi giành cửa sổ liên tục
STALE_SECONDS = 0.7    # xếp hàng lâu hơn mức này thì tìm lại chữ trước khi bấm

# --- Cấu hình kịch bản REG (dừng ngay sau khi bấm Create Account#-1) ---
REG_NAMES_LOCK = threading.Lock()
REG_PASSWORD = "123456kl"
REG_BIRTH_FROM = 2020
REG_BIRTH_TO = 2012
REG_BASE_DIR = (
    os.path.dirname(sys.executable)
    if getattr(sys, "frozen", False)
    else os.path.dirname(os.path.abspath(__file__))
)
REG_NAMES_FILE = os.path.join(REG_BASE_DIR, "names.txt")
REG_USERNAME_ERRORS = (
    "there are errors with the username",
    "this username is already in use",
    "username not appropriate",
    "username is already in use",
    "must be set first",
)

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_u32.GetAsyncKeyState.restype = ctypes.c_short
_u32.WindowFromPoint.argtypes = [wintypes.POINT]
_u32.WindowFromPoint.restype = wintypes.HWND
_u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_u32.GetAncestor.restype = wintypes.HWND
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_u32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_u32.IsWindow.argtypes = [wintypes.HWND]
_u32.IsIconic.argtypes = [wintypes.HWND]
_u32.IsHungAppWindow.argtypes = [wintypes.HWND]
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]
_u32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.SendMessageTimeoutW.argtypes = [
    wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
]
_u32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]

# 1 từ: (chữ, x0, y0, x1, y1). 1 cụm = các từ sát nhau trên cùng dòng (1 nút / 1 nhãn).
Word = tuple[str, float, float, float, float]


# ---------------------------------------------------------------- SendInput helpers
class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long), ("dy", ctypes.c_long),
        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("_pad", ctypes.c_byte * 32),
        ]

    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


_MOUSEEVENTF_WHEEL = 0x0800
_WHEEL_DELTA = 120
_KEYEVENTF_EXTENDEDKEY = 0x1
_KEYEVENTF_KEYUP = 0x2
_KEYEVENTF_UNICODE = 0x4
_KEYEVENTF_SCANCODE = 0x8
_VK_CONTROL, _VK_A, _VK_BACK, _VK_END, _VK_DELETE = 0x11, 0x41, 0x08, 0x23, 0x2E
_EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E}


def _reg_send_wheel(notches: int) -> None:
    """Lăn chuột thật tại vị trí hiện tại. >0: lên, <0: xuống."""
    inp = _INPUT(type=0)
    inp.mi.dwFlags = _MOUSEEVENTF_WHEEL
    inp.mi.mouseData = (notches * _WHEEL_DELTA) & 0xFFFFFFFF
    _u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def _reg_send_key(vk: int = 0, scan: int = 0, flags: int = 0) -> None:
    """Gửi phím kèm scan code để Roblox nhận các phím điều hướng/xoá."""
    if vk and not scan and not (flags & _KEYEVENTF_UNICODE):
        scan = _u32.MapVirtualKeyW(vk, 0)
        flags |= _KEYEVENTF_SCANCODE
        if vk in _EXTENDED_VKS:
            flags |= _KEYEVENTF_EXTENDEDKEY
    inp = _INPUT(type=1)
    inp.ki.wVk, inp.ki.wScan, inp.ki.dwFlags = vk, scan, flags
    _u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def _reg_tap(vk: int) -> None:
    _reg_send_key(vk)
    _reg_send_key(vk, flags=_KEYEVENTF_KEYUP)


def _reg_clear_field(count: int = 40, stop: threading.Event | None = None) -> None:
    _reg_send_key(_VK_CONTROL)
    _reg_send_key(_VK_A)
    _reg_send_key(_VK_A, flags=_KEYEVENTF_KEYUP)
    _reg_send_key(_VK_CONTROL, flags=_KEYEVENTF_KEYUP)
    _reg_tap(_VK_END)
    for _ in range(count):
        if stop is not None and stop.is_set():
            return
        _reg_tap(_VK_BACK)
        _reg_tap(_VK_DELETE)
        time.sleep(0.004)
    time.sleep(0.05)


def _reg_type_text(text: str, delay: float = 0.02, stop: threading.Event | None = None) -> None:
    for ch in text:
        if stop is not None and stop.is_set():
            return
        _reg_send_key(scan=ord(ch), flags=_KEYEVENTF_UNICODE)
        _reg_send_key(scan=ord(ch), flags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP)
        time.sleep(delay)


# ---------------------------------------------------------------- quản lý file tên (thread-safe)
def _reg_paths(names_path: str) -> tuple[str, str]:
    root, ext = os.path.splitext(names_path)
    return f"{root}_used{ext}", f"{root}_taken{ext}"


def _read_lines_set(path: str) -> set[str]:
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        return {line.strip().lower() for line in f if line.strip()}


def _reg_claim_name(names_path: str) -> str | None:
    """Lấy và xoá 1 tên chưa dùng khỏi names.txt dưới Lock để các cửa sổ không trùng tên."""
    with REG_NAMES_LOCK:
        if not os.path.exists(names_path):
            return None
        used_path, taken_path = _reg_paths(names_path)
        blocked = _read_lines_set(used_path) | _read_lines_set(taken_path)
        with open(names_path, encoding="utf-8") as f:
            lines = [line.strip() for line in f if line.strip()]
        for name in lines:
            if name.lower() not in blocked:
                remain = [n for n in lines if n.lower() != name.lower()]
                with open(names_path, "w", encoding="utf-8") as wf:
                    wf.write("".join(n + "\n" for n in remain))
                return name
        return None


def _reg_record_name(names_path: str, name: str, taken: bool) -> None:
    used_path, taken_path = _reg_paths(names_path)
    target = taken_path if taken else used_path
    with REG_NAMES_LOCK:
        with open(target, "a", encoding="utf-8") as f:
            f.write(name + "\n")


# ---------------------------------------------------------------- sinh tên tăng dần
def _to_alpha(n: int) -> str:
    """1 -> a, 2 -> b, 26 -> z, 27 -> aa, 28 -> ab... (chữ tăng dần kiểu bảng tính)."""
    n = max(1, n)
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(ord("a") + r) + s
    return s


# ---------------------------------------------------------------- OCR theo cụm từ
def split_groups(words: list[Word]) -> list[list[Word]]:
    """Tách 1 dòng OCR thành các cụm: khoảng trống lớn hơn chiều cao chữ = nút khác."""
    groups: list[list[Word]] = []
    for w in sorted(words, key=lambda w: w[1]):
        if groups:
            prev = groups[-1][-1]
            if w[1] - prev[3] <= max(w[4] - w[2], prev[4] - prev[2]):
                groups[-1].append(w)
                continue
        groups.append([w])
    return groups


def read_groups(img) -> list[list[Word]]:
    import winocr
    from PIL import Image

    scale = 2 if img.width < 1600 else 1
    src = img.resize((img.width * scale, img.height * scale), Image.LANCZOS) if scale > 1 else img
    with hc.OCR_LOCK:
        result = winocr.recognize_pil_sync(src, "en")
    groups: list[list[Word]] = []
    for line in result["lines"]:
        words = []
        for wd in line["words"]:
            r = wd["bounding_rect"]
            words.append((
                wd["text"], r["x"] / scale, r["y"] / scale,
                (r["x"] + r["width"]) / scale, (r["y"] + r["height"]) / scale,
            ))
        groups += split_groups(words)
    return groups


def group_text(group: list[Word]) -> str:
    return " ".join(w[0] for w in group)


def _box(words: list[Word]) -> tuple[float, float, float, float]:
    return (
        min(w[1] for w in words), min(w[2] for w in words),
        max(w[3] for w in words), max(w[4] for w in words),
    )


def _similar(s: str, t: str) -> float:
    """Độ giống của 2 chữ đã _norm, 0 = coi là chữ khác."""
    if re.sub(r"\D", "", s) != re.sub(r"\D", "", t):
        return 0.0
    if (s in t or t in s) and abs(len(s) - len(t)) >= 2:
        return 0.0
    ratio = SequenceMatcher(None, s, t).ratio()
    return ratio if ratio >= 0.8 else 0.0


def find_target(groups: list[list[Word]], target: str, size: tuple[int, int],
                hint: list[float] | None = None) -> tuple[int, int] | None:
    """Tâm của chữ `target`, hoặc None."""
    t = hc._norm(target)
    if not t:
        return None
    whole, part, fuzzy = [], [], []
    for g in groups:
        for i in range(len(g)):
            for j in range(i + 1, len(g) + 1):
                s = hc._norm(group_text(g[i:j]))
                if s == t:
                    (whole if j - i == len(g) else part).append((0.0, _box(g[i:j])))
                elif len(t) >= 5 and s:
                    ratio = _similar(s, t)
                    if ratio:
                        fuzzy.append((1 - ratio, _box(g[i:j])))
    if fuzzy and not (whole or part):
        best = min(f[0] for f in fuzzy)
        fuzzy = [f for f in fuzzy if f[0] <= best + 1e-6]
    for found in (whole, part, fuzzy):
        if found:
            centers = [((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for _, b in found]
            if hint:
                hx, hy = hint[0] * size[0], hint[1] * size[1]
                x, y = min(centers, key=lambda c: (c[0] - hx) ** 2 + (c[1] - hy) ** 2)
            else:
                x, y = min(centers, key=lambda c: (c[1], c[0]))
            return round(x), round(y)
    return None


def text_at(groups: list[list[Word]], x: float, y: float,
            width: int) -> tuple[str, float, float] | None:
    """Cụm chữ dưới (hoặc sát) điểm (x, y): (chữ, tâm x, tâm y)."""
    best = None
    for g in groups:
        text = group_text(g).strip()
        if not hc._norm(text):
            continue
        x0, y0, x1, y1 = _box(g)
        h = y1 - y0
        dx, dy = max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1)
        if dx <= 0.4 * width and dy <= max(1.2 * h, 14):
            d = dx + 3 * dy
            if best is None or d < best[0]:
                best = (d, text, (x0 + x1) / 2, (y0 + y1) / 2)
    return best[1:] if best else None


# ---------------------------------------------------------------- bấm
def responsive(hwnd: int) -> bool:
    out = ctypes.c_size_t()
    return bool(_u32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x3, 300, ctypes.byref(out)))


def to_front(hwnd: int) -> bool:
    fg = _u32.GetForegroundWindow()
    if fg == hwnd:
        return True
    if not responsive(hwnd):
        return False
    if not fg or responsive(fg):
        return hc.bring_to_front(hwnd)
    hc._tap_alt()
    _u32.SetForegroundWindow(hwnd)
    for _ in range(10):
        if _u32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def _on_top_at(hwnd: int, x: int, y: int) -> tuple[bool, int, int]:
    pt = wintypes.POINT(x, y)
    _u32.ClientToScreen(hwnd, ctypes.byref(pt))
    return _u32.GetAncestor(_u32.WindowFromPoint(pt), 2) == hwnd, pt.x, pt.y


def click_at(hwnd: int, x: int, y: int, stop: threading.Event, fast: bool) -> bool:
    focus, steps, step, hover, hold, rest = (
        (0.05, 4, 0.01, 0.06, 0.06, 0.03) if fast else
        (0.2, 6, 0.015, 0.15, 0.12, 0.08)
    )
    with hc.MOUSE_LOCK:
        if stop.is_set() or not to_front(hwnd):
            return False
        time.sleep(focus)
        _, sx, sy = _on_top_at(hwnd, x, y)
        for i in range(steps, -1, -1):
            hc._send_mouse(0, sx - i * 4, sy - i * 2)
            time.sleep(step)
        time.sleep(hover)
        if (stop.is_set() or not _on_top_at(hwnd, x, y)[0]
                or _u32.GetForegroundWindow() != hwnd):
            return False
        hc._send_mouse(hc.MOUSEEVENTF_LEFTDOWN)
        try:
            time.sleep(hold)
        finally:
            hc._send_mouse(hc.MOUSEEVENTF_LEFTUP)
        time.sleep(rest)
        return True


class ClickQueue:
    """Hàng đợi con trỏ chuột chung của các cửa sổ."""

    def __init__(self) -> None:
        self._turn = threading.Lock()
        self._count = threading.Lock()
        self._waiting = 0
        self._back: tuple[int, int, int | None] | None = None

    def __enter__(self) -> "ClickQueue":
        with self._count:
            self._waiting += 1
        self._turn.acquire()
        if self._back is None:
            pt = wintypes.POINT()
            _u32.GetCursorPos(ctypes.byref(pt))
            self._back = (pt.x, pt.y, _u32.GetForegroundWindow())
        return self

    def __exit__(self, *_exc) -> None:
        try:
            with self._count:
                self._waiting -= 1
                idle = self._waiting == 0
            if idle and self._back:
                (x, y, fg), self._back = self._back, None
                if fg and _u32.IsWindow(fg):
                    to_front(fg)
                _u32.SetCursorPos(x, y)
        finally:
            self._turn.release()


# ---------------------------------------------------------------- kịch bản REG (tới Create Account#-1)
def _reg_parse_target(raw: str) -> tuple[str, int | None]:
    m = re.fullmatch(r"(.*?)\s*#(-?\d+)", raw.strip())
    if m and int(m.group(2)) != 0:
        return m.group(1), int(m.group(2))
    return raw, None


def _reg_find_box(groups: list[list[Word]], target: str, index: int | None = None):
    exact_only = target.startswith("=")
    t = hc._norm(target.lstrip("="))
    if not t:
        return None
    exact, partial = [], []
    for g in groups:
        nt = hc._norm(group_text(g))
        if not nt:
            continue
        b = _box(g)
        if nt == t:
            exact.append(b)
        elif not exact_only and t in nt:
            partial.append(b)
    for pool in (exact, partial):
        if not pool:
            continue
        pool = sorted(set(pool), key=lambda b: (b[1], b[0]))
        if index is None:
            return pool[0]
        if index > 0 and len(pool) >= index:
            return pool[index - 1]
        if index < 0 and len(pool) >= -index:
            return pool[index]
    return None


def _reg_wait_box(hwnd: int, raw_target: str, stop: threading.Event,
                  set_status: Callable[[str, str], None], timeout: float = 30.0):
    target, idx = _reg_parse_target(raw_target)
    deadline = time.monotonic() + timeout
    while not stop.is_set() and time.monotonic() < deadline:
        if not responsive(hwnd):
            set_status("Đang treo, chờ...", "err")
            stop.wait(0.8)
            continue
        if _u32.IsIconic(hwnd):
            _u32.ShowWindowAsync(hwnd, 4)
            set_status("Đang hiện lại cửa sổ...", "run")
            stop.wait(0.8)
            continue
        img = hc.capture_window(hwnd)
        box = _reg_find_box(read_groups(img), target, idx)
        if box:
            x0, y0, x1, y1 = box
            return img, (round((x0 + x1) / 2), round((y0 + y1) / 2)), box
        stop.wait(0.4)
    return None, None, None


def _reg_clear_and_type(hwnd: int, x: int, y: int, value: str,
                        stop: threading.Event, fast: bool) -> bool:
    if not click_at(hwnd, x, y, stop, fast):
        return False
    with hc.MOUSE_LOCK:
        if stop.is_set() or _u32.GetForegroundWindow() != hwnd:
            return False
        _reg_clear_field(stop=stop)
        _reg_type_text(value, stop=stop)
    return True


def _reg_select_year(hwnd: int, anchor: str, goal: int, clicks: ClickQueue,
                     stop: threading.Event, fast: bool,
                     set_status: Callable[[str, str], None]) -> bool:
    img, pos, _ = _reg_wait_box(hwnd, anchor, stop, set_status, timeout=30.0)
    if not pos:
        return False
    yx, yy = pos

    def read_cur(image) -> int | None:
        cands = []
        for g in read_groups(image):
            txt = group_text(g).strip()
            if re.fullmatch(r"(?:19|20)\d{2}", txt):
                x0, y0, x1, y1 = _box(g)
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                if abs(cx - yx) <= 90 and abs(cy - yy) <= 30:
                    cands.append((abs(cy - yy), int(txt)))
        return min(cands)[1] if cands else None

    cur = read_cur(img)
    if cur is None:
        return False
    if cur == goal:
        return True

    direction = 1
    no_change = 0
    for _ in range(60):
        if stop.is_set():
            return False
        prev = cur
        with clicks:
            if stop.is_set() or not to_front(hwnd):
                return False
            _, sx, sy = _on_top_at(hwnd, yx, yy)
            hc._send_mouse(0, sx, sy)
            time.sleep(0.06 if fast else 0.12)
            _reg_send_wheel(direction)
        stop.wait(0.4)
        cur = read_cur(hc.capture_window(hwnd))
        if cur is None:
            return False
        if cur == goal:
            return True
        if cur == prev:
            no_change += 1
            if no_change >= 2:
                return False
            direction = -direction
            continue
        no_change = 0
        if abs(cur - goal) >= abs(prev - goal):
            direction = -direction
    return False


def run_reg_until_create(hwnd: int, clicks: ClickQueue, stop: threading.Event, fast: bool,
                         set_status: Callable[[str, str], None],
                         set_spot: Callable[[tuple[int, int] | None], None],
                         names_path: str = REG_NAMES_FILE,
                         password: str = REG_PASSWORD,
                         make_name: Callable[[], str] | None = None,
                         birth_from: int = REG_BIRTH_FROM,
                         birth_to: int = REG_BIRTH_TO) -> bool:
    """Chạy kịch bản REG từ Create Account -> Date -> chọn năm -> Confirm Birthday ->
    nhập tên -> nhập mật khẩu -> bấm Create Account#-1 rồi dừng."""

    def click_step(label: str, target: str, timeout: float = 30.0) -> bool:
        set_status(f"REG: tìm '{label}'...", "run")
        _, pos, _ = _reg_wait_box(hwnd, target, stop, set_status, timeout=timeout)
        if not pos:
            set_spot(None)
            set_status(f"REG thiếu '{label}'", "err")
            return False
        set_spot(pos)
        with clicks:
            if not click_at(hwnd, *pos, stop, fast):
                set_status(f"REG bị che khi bấm '{label}'", "err")
                return False
        return True

    if not click_step("Create Account", "Create Account"):
        return False
    if not click_step("Date", "Date"):
        return False

    set_status(f"REG: chọn năm {birth_to}...", "run")
    if not _reg_select_year(hwnd, str(birth_from), birth_to, clicks, stop, fast, set_status):
        set_status("REG lỗi chọn năm sinh", "err")
        return False

    if not click_step("Confirm Birthday", "Confirm Birthday"):
        return False

    claimed_name: str | None = None
    attempts = 0
    while not stop.is_set():
        if make_name is not None:
            attempts += 1
            if attempts > 60:
                set_status("REG thử quá nhiều tên, dừng cửa sổ này", "err")
                return False
            name = make_name()
        else:
            name = _reg_claim_name(names_path)
            if not name:
                set_status("REG hết tên trong names.txt", "err")
                return False
        set_status(f"REG: gõ tên '{name}'...", "run")
        _, pos, _ = _reg_wait_box(hwnd, "Don't use your real name", stop, set_status, timeout=30.0)
        if not pos:
            if make_name is None:
                _reg_record_name(names_path, name, taken=False)
            set_spot(None)
            set_status("REG không thấy ô tên", "err")
            return False
        set_spot(pos)
        with clicks:
            ok_type = _reg_clear_and_type(hwnd, *pos, name, stop, fast)
        if not ok_type:
            set_status("REG lỗi gõ tên", "err")
            return False
        stop.wait(2.5)
        joined = " ".join(group_text(g).lower() for g in read_groups(hc.capture_window(hwnd)))
        if any(err in joined for err in REG_USERNAME_ERRORS):
            if make_name is None:
                _reg_record_name(names_path, name, taken=True)
            set_status(f"Tên '{name}' trùng, đổi tên...", "err")
            continue
        claimed_name = name
        break

    if stop.is_set() or not claimed_name:
        return False

    set_status("REG: gõ mật khẩu...", "run")
    _, ppos, _ = _reg_wait_box(hwnd, "At least 8 characters", stop, set_status, timeout=30.0)
    if not ppos:
        set_spot(None)
        set_status("REG không thấy ô mật khẩu", "err")
        return False
    set_spot(ppos)
    with clicks:
        if not _reg_clear_and_type(hwnd, *ppos, password, stop, fast):
            set_status("REG lỗi gõ mật khẩu", "err")
            return False

    if not click_step("Create Account", "Create Account#-1"):
        return False
    set_spot(None)
    if make_name is None:
        _reg_record_name(names_path, claimed_name, taken=False)
    set_status(f"REG xong tới Create Account ({claimed_name})", "ok")
    return True


# ---------------------------------------------------------------- tab
class MouseTab:
    """`app` là App của multi_roblox."""

    def __init__(self, app, left_parent: tk.Misc, tabs: ttk.Notebook, colors: dict[str, str],
                 error: str) -> None:
        self.app = app
        self.slots = self._load(app.settings.get("MouseSlots", ""))
        self.win_slot: dict[int, int] = {}
        self.status: dict[int, tuple[str, str]] = {}
        self.message: str | None = None
        self.scan_result: list[str] | None = None
        self.reload_slot: int | None = None
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.reading = False
        self.keys_down: set[int] = set()
        self.next_refresh = 0.0
        self.spots: dict[int, tuple[int, int]] = {}
        self.cursors: dict[int, CursorOverlay] = {}
        self.fast = app.settings.get("MouseFast", "1") == "1"
        self.reg_mode = app.settings.get("MouseRegMode", "1") == "1"
        # --- tài khoản REG tự tăng dần ---
        self.reg_make_name: Callable[[], str] | None = None  # có giá trị khi đang chạy
        self.reg_counter: dict | None = None                 # giữ số đếm để lưu lại
        self.reg_pass = app.settings.get("MouseRegPass", REG_PASSWORD)

        # --- bên trái: danh sách cửa sổ ---
        self.left = ttk.Frame(left_parent)
        box = ttk.Frame(self.left)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=("win", "text", "every", "status"),
                                 show="headings", selectmode="extended", height=12)
        for col, name, width in (("win", "Cửa sổ", 58), ("text", "Chữ cần bấm", 120),
                                 ("every", "Nhịp", 45), ("status", "Trạng thái", 170)):
            self.tree.heading(col, text=name, anchor="w")
            self.tree.column(col, width=width, anchor="w", stretch=col in ("text", "status"))
        self.tree.tag_configure("ok", foreground=colors["ok"])
        self.tree.tag_configure("err", foreground=colors["err"])
        self.tree.tag_configure("run", foreground=colors["fg"])
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._load_form())
        self.tree.bind("<Double-1>", self._show_window)
        ttk.Label(self.left, foreground=colors["muted"], justify="left", text=(
            "F8: rê chuột lên chữ/nút trong Roblox rồi bấm để lưu.\n"
            "Nhấp đúp vào 1 dòng để hiện cửa sổ đó.")).pack(anchor="w", pady=(4, 0))

        # --- bên phải ---
        t = ttk.Frame(tabs, padding=10)
        tabs.add(t, text="AU_REG")
        row = ttk.Frame(t)
        row.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(row, text="Multi Roblox", variable=app.multi_var,
                        command=app._toggle_multi).pack(side="left")
        ttk.Checkbutton(row, text="Tự xếp cửa sổ", variable=app.tile_var,
                        command=app._save).pack(side="left", padx=(12, 0))
        row = ttk.Frame(t)
        row.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 8))
        ttk.Label(row, text="Số cửa sổ:").pack(side="left")
        app.blank_spin = ttk.Spinbox(row, from_=1, to=50, width=6,
                                     textvariable=app.blank_count_var)
        app.blank_spin.pack(side="left", padx=(8, 0))
        ttk.Label(t, text="Chữ cần bấm:").grid(row=2, column=0, columnspan=2, sticky="w")
        self.text_var = tk.StringVar()
        self.text_box = ttk.Combobox(t, textvariable=self.text_var, width=18)
        self.text_box.grid(row=3, column=0, sticky="we", pady=(2, 0))
        self.scan_btn = ttk.Button(t, text="Quét chữ", command=self._scan, width=9)
        self.scan_btn.grid(row=3, column=1, padx=(4, 0), pady=(2, 0))
        row = ttk.Frame(t)
        row.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(row, text="Bấm mỗi (giây):").pack(side="left")
        self.every_var = tk.StringVar(value=str(DEFAULT_EVERY))
        ttk.Spinbox(row, from_=1, to=3600, width=6, textvariable=self.every_var).pack(
            side="left", padx=(8, 0))
        row = ttk.Frame(t)
        row.grid(row=5, column=0, columnspan=2, sticky="we", pady=(8, 0))
        row.columnconfigure((0, 1), weight=1, uniform="b")
        ttk.Button(row, text="Lưu cửa sổ chọn", command=lambda: self._store(False)).grid(
            row=0, column=0, sticky="we", padx=(0, 4))
        ttk.Button(row, text="Áp dụng tất cả", command=lambda: self._store(True)).grid(
            row=0, column=1, sticky="we")
        ttk.Label(t, foreground=colors["muted"], wraplength=270, justify="left", text=(
            "Bật 'Kịch bản REG' để tự chạy từ Create Account -> nhập pass -> bấm Create Account#-1. "
            "F10 để dừng." if hc else
            f"Cần cài: pip install pillow winocr\n({error})")).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        opts = ttk.Frame(t)
        opts.grid(row=7, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.fast_var = tk.BooleanVar(value=self.fast)
        ttk.Checkbutton(opts, text="Bấm nhanh", variable=self.fast_var,
                        command=self._on_fast).pack(side="left")
        self.reg_var = tk.BooleanVar(value=self.reg_mode)
        ttk.Checkbutton(opts, text="Kịch bản REG (tới Create Account)", variable=self.reg_var,
                        command=self._on_reg_mode).pack(side="left", padx=(10, 0))

        # --- khung nhập tài khoản REG (tên + mật khẩu + công thức tăng dần) ---
        reg = ttk.LabelFrame(t, text="Tài khoản REG (để trống Tên = dùng names.txt)", padding=8)
        reg.grid(row=8, column=0, columnspan=2, sticky="we", pady=(8, 0))
        reg.columnconfigure(1, weight=1)
        ttk.Label(reg, text="Tên tài khoản:").grid(row=0, column=0, sticky="w")
        self.reg_prefix_var = tk.StringVar(value=app.settings.get("MouseRegPrefix", ""))
        ttk.Entry(reg, textvariable=self.reg_prefix_var, width=22).grid(
            row=0, column=1, columnspan=3, sticky="we", pady=(0, 4))
        ttk.Label(reg, text="Mật khẩu:").grid(row=1, column=0, sticky="w")
        self.reg_pass_var = tk.StringVar(value=self.reg_pass)
        pass_wrap = ttk.Frame(reg)
        pass_wrap.grid(row=1, column=1, columnspan=3, sticky="we", pady=(0, 4))
        pass_wrap.columnconfigure(0, weight=1)
        self.reg_pass_entry = ttk.Entry(pass_wrap, textvariable=self.reg_pass_var,
                                        show="*", width=18)
        self.reg_pass_entry.grid(row=0, column=0, sticky="we")
        self.reg_pass_shown = False
        self._eye_color = colors["fg"]
        eye_bg = ttk.Style().lookup("TFrame", "background") or "#2b2b2b"
        if not str(eye_bg).startswith("#"):
            eye_bg = "#2b2b2b"
        self._eye_imgs = self._make_eye_images(eye_bg, colors["fg"])
        if self._eye_imgs:
            self.reg_eye = tk.Label(pass_wrap, bd=0, bg=eye_bg, cursor="hand2")
        else:
            self.reg_eye = tk.Canvas(pass_wrap, width=20, height=14, bd=0,
                                     highlightthickness=0, bg=eye_bg, cursor="hand2")
        self.reg_eye.grid(row=0, column=1, padx=(6, 0))
        self.reg_eye.bind("<Button-1>", lambda _e: self._toggle_pass())
        self._draw_eye()
        ttk.Label(reg, text="Tăng dần:").grid(row=2, column=0, sticky="w")
        self.reg_incr_var = tk.StringVar(
            value="Chữ (a,b,c)" if app.settings.get("MouseRegIncr", "num") == "alpha"
            else "Số (001)")
        incr_box = ttk.Combobox(reg, textvariable=self.reg_incr_var, state="readonly", width=11,
                                values=("Số (001)", "Chữ (a,b,c)"))
        incr_box.grid(row=2, column=1, sticky="w")
        ttk.Label(reg, text="Bắt đầu:").grid(row=2, column=2, sticky="e", padx=(6, 2))
        self.reg_start_var = tk.StringVar(value=app.settings.get("MouseRegStart", "1"))
        ttk.Spinbox(reg, from_=0, to=1000000, width=7, textvariable=self.reg_start_var).grid(
            row=2, column=3, sticky="w")
        ttk.Label(reg, text="Số chữ số:").grid(row=3, column=0, sticky="w", pady=(4, 0))
        self.reg_width_var = tk.StringVar(value=app.settings.get("MouseRegWidth", "3"))
        ttk.Spinbox(reg, from_=1, to=8, width=5, textvariable=self.reg_width_var).grid(
            row=3, column=1, sticky="w", pady=(4, 0))
        self.reg_preview = ttk.Label(reg, foreground=colors["muted"], wraplength=250,
                                     justify="left")
        self.reg_preview.grid(row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))
        for v in (self.reg_prefix_var, self.reg_incr_var, self.reg_start_var, self.reg_width_var):
            v.trace_add("write", lambda *_a: self._reg_preview_update())
        self._reg_preview_update()

        self.run_btn = ttk.Button(t, text=PLAY_TEXT, command=self.toggle)
        self.run_btn.grid(row=9, column=0, columnspan=2, sticky="we", pady=(12, 0), ipady=4)
        t.columnconfigure(0, weight=1)
        if hc is None:
            self.scan_btn.state(["disabled"])
        app.root.after(POLL_MS, self._poll)

    # ---- cấu hình ---------------------------------------------------------
    @staticmethod
    def _load(raw: str) -> dict[int, dict]:
        slots: dict[int, dict] = {}
        try:
            for k, v in json.loads(raw or "{}").items():
                hint = v.get("hint")
                ok = isinstance(hint, list) and len(hint) == 2
                slots[int(k)] = {
                    "text": str(v.get("text", "")),
                    "every": max(1, int(v.get("every", DEFAULT_EVERY))),
                    "hint": [float(hint[0]), float(hint[1])] if ok else None,
                }
        except (ValueError, TypeError, AttributeError):
            pass
        return slots

    def dump(self) -> str:
        return json.dumps({str(k): v for k, v in sorted(self.slots.items())}, ensure_ascii=False)

    def _set_slot(self, slot: int, text: str, every: int, hint: list[float] | None) -> None:
        self.slots = {**self.slots, slot: {"text": text, "every": every, "hint": hint}}

    def _on_fast(self) -> None:
        self.fast = self.fast_var.get()
        self.app._save()

    def _on_reg_mode(self) -> None:
        self.reg_mode = self.reg_var.get()
        self.app.settings["MouseRegMode"] = "1" if self.reg_mode else "0"
        self.app._save()

    # ---- công thức tên tài khoản REG -------------------------------------
    def _reg_incr_mode(self) -> str:
        return "alpha" if self.reg_incr_var.get().startswith("Chữ") else "num"

    def _reg_make_name(self, n: int) -> str:
        """Ghép tên = tiền tố + số/chữ tăng dần theo cấu hình hiện tại."""
        prefix = self.reg_prefix_var.get().strip()
        if self._reg_incr_mode() == "alpha":
            return prefix + _to_alpha(n)
        try:
            width = max(1, int(self.reg_width_var.get()))
        except (ValueError, tk.TclError):
            width = 1
        return prefix + str(max(0, n)).zfill(width)

    def _make_eye_images(self, bg_hex: str, fg_hex: str):
        """Vẽ con mắt bằng PIL (phóng to 5x rồi thu nhỏ) cho mượt, không răng cưa.
        Trả về {True: mắt mở, False: mắt gạch chéo} dạng PhotoImage, hoặc None nếu thiếu PIL."""
        try:
            from PIL import Image, ImageDraw, ImageTk
        except Exception:  # noqa: BLE001
            return None
        w, h, s = 20, 14, 5

        def build(slashed: bool):
            img = Image.new("RGB", (w * s, h * s), bg_hex)
            d = ImageDraw.Draw(img)
            lw = max(2, round(1.4 * s))
            m = 2.5 * s
            bbox = (m, m, w * s - m, h * s - m)
            d.arc(bbox, 20, 160, fill=fg_hex, width=lw)      # mi dưới
            d.arc(bbox, 200, 340, fill=fg_hex, width=lw)     # mi trên
            cx, cy, r = w * s / 2, h * s / 2, 2.8 * s
            d.ellipse((cx - r, cy - r, cx + r, cy + r), outline=fg_hex, width=lw)
            d.ellipse((cx - s, cy - s, cx + s, cy + s), fill=fg_hex)
            if slashed:
                d.line((3 * s, (h - 2.5) * s, (w - 3) * s, 2.5 * s), fill=fg_hex, width=lw)
            return ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))

        return {True: build(False), False: build(True)}

    def _draw_eye(self) -> None:
        """Cập nhật icon con mắt: mở = đang hiện mật khẩu, có gạch chéo = đang ẩn."""
        if self._eye_imgs:
            self.reg_eye.config(image=self._eye_imgs[self.reg_pass_shown])
            return
        c = self.reg_eye                        # fallback: vẽ Canvas nhỏ, mảnh
        col = self._eye_color
        c.delete("all")
        c.create_arc(2, 1, 18, 13, start=20, extent=140, style="arc", outline=col)
        c.create_arc(2, 1, 18, 13, start=200, extent=140, style="arc", outline=col)
        c.create_oval(7, 4, 13, 10, outline=col)
        c.create_oval(9, 6, 11, 8, fill=col, outline=col)
        if not self.reg_pass_shown:
            c.create_line(4, 12, 16, 2, fill=col)

    def _toggle_pass(self) -> None:
        self.reg_pass_shown = not self.reg_pass_shown
        self.reg_pass_entry.config(show="" if self.reg_pass_shown else "*")
        self._draw_eye()

    def _reg_preview_update(self) -> None:
        try:
            start = int(self.reg_start_var.get())
        except (ValueError, tk.TclError):
            start = 1
        sample = ", ".join(self._reg_make_name(start + i) for i in range(3))
        self.reg_preview.config(text="Ví dụ: " + sample + " ...")

    def _save_reg(self) -> None:
        s = self.app.settings
        s["MouseRegPrefix"] = self.reg_prefix_var.get()
        s["MouseRegPass"] = self.reg_pass_var.get()
        s["MouseRegIncr"] = self._reg_incr_mode()
        s["MouseRegStart"] = self.reg_start_var.get()
        s["MouseRegWidth"] = self.reg_width_var.get()
        self.app._save()

    def _draw_cursors(self) -> None:
        want: dict[int, tuple[int, int]] = {}
        if self.running and not self.stop_event.is_set():
            for hwnd, (x, y) in list(self.spots.items()):
                slot = self.win_slot.get(hwnd)
                if slot is None or _u32.IsIconic(hwnd):
                    continue
                top, sx, sy = _on_top_at(hwnd, x, y)
                if top:
                    want[slot] = (sx, sy)
        for slot in want:
            if slot not in self.cursors:
                self.cursors[slot] = CursorOverlay(self.app.root, slot)
        for slot, cur in self.cursors.items():
            cur.show(want.get(slot))

    def _selected(self) -> list[int]:
        return [int(i) for i in self.tree.selection()]

    def _load_form(self) -> None:
        sel = self._selected()
        cfg = self.slots.get(self.win_slot.get(sel[0], 0)) if sel else None
        if cfg:
            self.text_var.set(cfg["text"])
            self.every_var.set(str(cfg["every"]))

    def _store(self, everyone: bool) -> None:
        say = self.app.status_var.set
        targets = list(self.win_slot) if everyone else self._selected()
        if not targets:
            say("Chưa có cửa sổ Roblox nào." if everyone else "Chọn cửa sổ ở danh sách bên trái trước.")
            return
        text = " ".join(self.text_var.get().split())
        if text and hc and not hc._norm(text):
            say("Chữ cần bấm phải có chữ cái hoặc số (OCR không tìm được ký hiệu).")
            return
        try:
            every = int(self.every_var.get())
            if every < 1:
                raise ValueError
        except ValueError:
            say("Nhịp bấm phải là số giây >= 1.")
            return
        for h in targets:
            slot = self.win_slot.get(h)
            if slot is None:
                continue
            old = self.slots.get(slot)
            self._set_slot(slot, text, every, old["hint"] if old and old["text"] == text else None)
            self.status.pop(h, None)
        self.app._save()
        self._refresh()
        say(f"Đã lưu cho {len(targets)} cửa sổ.")

    # ---- danh sách cửa sổ -------------------------------------------------
    def _refresh(self) -> None:
        wins = self.app.sync_windows()
        slots = {h: s for h, s in self.win_slot.items() if h in wins}
        for h in wins:
            if h not in slots:
                slots[h] = next(n for n in range(1, len(wins) + 1) if n not in slots.values())
        self.win_slot = slots
        self.status = {h: s for h, s in self.status.items() if h in slots}
        ids = [str(h) for h in sorted(slots, key=slots.__getitem__)]
        for iid in self.tree.get_children():
            if iid not in ids:
                self.tree.delete(iid)
        for pos, iid in enumerate(ids):
            slot = slots[int(iid)]
            cfg = self.slots.get(slot, {})
            text = "REG Flow" if self.reg_mode else cfg.get("text", "")
            every_txt = "1 lần" if self.reg_mode else (f"{cfg['every']}s" if text else "")
            note, tag = self.status.get(int(iid), ("", ""))
            if self.running and text and _u32.IsHungAppWindow(int(iid)):
                note, tag = "Đang treo, chờ...", "err"
            values = (f"#{slot}", text or "—", every_txt, note)
            if self.tree.exists(iid):
                self.tree.item(iid, values=values, tags=(tag,))
                if self.tree.index(iid) != pos:
                    self.tree.move(iid, "", pos)
            else:
                self.tree.insert("", pos, iid=iid, values=values, tags=(tag,))

    def _show_window(self, event) -> None:
        iid = self.tree.identify_row(event.y)
        if iid and hc:
            to_front(int(iid))

    # ---- vòng lặp giao diện: phím nóng + kết quả từ luồng phụ -------------
    def _pressed(self, vk: int) -> bool:
        down = bool(_u32.GetAsyncKeyState(vk) & 0x8000)
        fresh = down and vk not in self.keys_down
        (self.keys_down.add if down else self.keys_down.discard)(vk)
        return fresh

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def _poll(self) -> None:
        try:
            visible = self.app.tab_var.get() == 2
            f8, f10 = self._pressed(VK_F8), self._pressed(VK_F10)
            if visible or self.running or self.app.blank_running:
                if f10:
                    self.toggle()
                if f8 and hc:
                    self._grab_text()
            if self.message is not None:
                msg, self.message = self.message, None
                self.app.status_var.set(msg)
            if self.scan_result is not None:
                self.text_box.configure(values=self.scan_result)
                self.scan_result = None
            if self.reload_slot is not None:
                slot, self.reload_slot = self.reload_slot, None
                for h, s in self.win_slot.items():
                    if s == slot and self.tree.exists(str(h)):
                        self.tree.selection_set(str(h))
                self._load_form()
                self.app._save()
                self.next_refresh = 0.0
            if self.thread is not None and not self.thread.is_alive():
                self.thread = None
                self.run_btn.config(text=PLAY_TEXT)
                self.run_btn.state(["!disabled"])
                if self.reg_counter is not None:
                    # nhớ số kế tiếp để lần chạy sau không trùng tên
                    self.reg_start_var.set(str(self.reg_counter["n"]))
                    self.reg_counter = self.reg_make_name = None
                    self._save_reg()
            self._draw_cursors()
            if (visible or self.running) and time.monotonic() >= self.next_refresh:
                self.next_refresh = time.monotonic() + (0.3 if self.running else REFRESH_SECONDS)
                self._refresh()
        finally:
            self.app.root.after(POLL_MS, self._poll)

    # ---- F8 / quét chữ (OCR ở luồng phụ) ----------------------------------
    def _read_async(self, work) -> None:
        if self.reading:
            return
        self.reading = True

        def run() -> None:
            try:
                work()
            except Exception as ex:  # noqa: BLE001
                self.message = f"Không đọc được chữ: {ex}"
            finally:
                self.reading = False
        threading.Thread(target=run, daemon=True).start()

    def _grab_text(self) -> None:
        pt = wintypes.POINT()
        _u32.GetCursorPos(ctypes.byref(pt))
        hwnd = _u32.GetAncestor(_u32.WindowFromPoint(pt), 2)
        self._refresh()
        slot = self.win_slot.get(hwnd)
        if slot is None:
            self.app.status_var.set("F8: con trỏ không nằm trên cửa sổ Roblox nào.")
            return
        _u32.ScreenToClient(hwnd, ctypes.byref(pt))
        x, y = pt.x, pt.y
        old = self.slots.get(slot)
        every = old["every"] if old else DEFAULT_EVERY

        def work() -> None:
            img = hc.capture_window(hwnd)
            hit = text_at(read_groups(img), x, y, img.width)
            if hit is None:
                self.message = f"F8: không thấy chữ nào dưới con trỏ (cửa sổ #{slot})."
                return
            text, cx, cy = hit
            self._set_slot(slot, text, every, [round(cx / img.width, 4), round(cy / img.height, 4)])
            self.status.pop(hwnd, None)
            self.reload_slot = slot
            self.message = f"Cửa sổ #{slot}: sẽ bấm chữ \"{text}\"."
        self._read_async(work)

    def _scan(self) -> None:
        sel = self._selected() or list(self.win_slot)[:1]
        if not sel:
            self.app.status_var.set("Chưa có cửa sổ Roblox nào để quét.")
            return
        hwnd, slot = sel[0], self.win_slot.get(sel[0])

        def work() -> None:
            found: list[str] = []
            for g in read_groups(hc.capture_window(hwnd)):
                text = group_text(g).strip()
                if len(hc._norm(text)) >= 2 and text not in found:
                    found.append(text)
            self.scan_result = found
            self.message = f"Cửa sổ #{slot}: đọc được {len(found)} chữ, mở ô xổ xuống để chọn."
        self._read_async(work)

    # ---- chạy / dừng ------------------------------------------------------
    def toggle(self) -> None:
        if self.running:
            self.stop()
            self.run_btn.state(["disabled"])
            self.app.status_var.set("Đang dừng chuột...")
            return
        if self.app.blank_running:
            self.app.run_stop.set()
            self.run_btn.state(["disabled"])
            self.app.status_var.set("Đang dừng mở cửa sổ...")
            return
        if self.app.busy:
            self.app.status_var.set("Đang mở Roblox / Auto check, chờ xong rồi bấm Play.")
            return
        self.app._play(auto=False, blank=True)

    def start(self) -> None:
        if self.running:
            return
        if hc is None:
            self.app.status_var.set("Đã mở cửa sổ. Muốn tự bấm: pip install pillow winocr")
            return
        self._refresh()
        if not self.reg_mode:
            def ready() -> bool:
                return any(self.slots.get(s, {}).get("text") for s in self.win_slot.values())
            if not ready() and self.text_var.get().strip():
                self._store(True)
                if not ready():
                    return
            if not ready():
                self.app.status_var.set("Cửa sổ đã mở, chưa có chữ cần bấm. Dùng F8 hoặc nhập chữ rồi Play lại.")
                return
        # Chuẩn bị bộ sinh tên REG tăng dần (dùng chung, khoá để các cửa sổ không trùng).
        self.reg_make_name, self.reg_counter = None, None
        self.reg_pass = self.reg_pass_var.get().strip() or REG_PASSWORD
        if self.reg_mode and self.reg_prefix_var.get().strip():
            self._save_reg()
            try:
                start = int(self.reg_start_var.get())
            except (ValueError, tk.TclError):
                start = 1
            counter = {"n": start}
            lock = threading.Lock()

            def make_name() -> str:
                with lock:
                    n = counter["n"]
                    counter["n"] += 1
                return self._reg_make_name(n)

            self.reg_make_name, self.reg_counter = make_name, counter

        self.status, self.spots = {}, {}
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(self.stop_event,), daemon=True)
        self.thread.start()
        self.run_btn.config(text="⏹ Dừng (F10)")
        self.app.status_var.set(
            "Đang chạy kịch bản REG (tới Create Account#-1). F10 để dừng."
            if self.reg_mode else "Chuột đang chạy. F10 để dừng."
        )

    def stop(self) -> None:
        self.stop_event.set()

    def _run(self, stop: threading.Event) -> None:
        workers: dict[int, threading.Thread] = {}
        count: dict[int, int] = {}
        done_reg: set[int] = set()
        clicks = ClickQueue()
        try:
            while not stop.is_set():
                for hwnd in list(self.win_slot):
                    if self.reg_mode and hwnd in done_reg:
                        continue
                    if hwnd not in workers or not workers[hwnd].is_alive():
                        workers[hwnd] = threading.Thread(
                            target=self._window_loop,
                            args=(hwnd, stop, clicks, count, done_reg),
                            daemon=True,
                        )
                        workers[hwnd].start()
                stop.wait(0.5)
        finally:
            end = time.monotonic() + 2
            for t in workers.values():
                t.join(max(0.0, end - time.monotonic()))
            self.message = (
                f"Đã dừng kịch bản REG ({len(done_reg)} cửa sổ hoàn tất tới Create Account)."
                if self.reg_mode else f"Đã dừng chuột ({sum(count.values())} lần bấm)."
            )

    def _window_loop(self, hwnd: int, stop: threading.Event, clicks: ClickQueue,
                     count: dict[int, int], done_reg: set[int]) -> None:
        if self.reg_mode:
            def set_status(msg: str, tag: str) -> None:
                self.status[hwnd] = (msg, tag)

            def set_spot(pos: tuple[int, int] | None) -> None:
                if pos is None:
                    self.spots.pop(hwnd, None)
                else:
                    self.spots[hwnd] = pos

            try:
                ok = run_reg_until_create(
                    hwnd=hwnd, clicks=clicks, stop=stop, fast=self.fast,
                    set_status=set_status, set_spot=set_spot,
                    make_name=self.reg_make_name, password=self.reg_pass,
                )
                if ok:
                    done_reg.add(hwnd)
            except Exception as ex:  # noqa: BLE001
                self.status[hwnd] = (f"REG lỗi: {ex}", "err")
            return

        clicked = ("", 0.0)
        retry_at = 0.0
        while not stop.wait(0.1):
            slot = self.win_slot.get(hwnd)
            if slot is None or not _u32.IsWindow(hwnd):
                return
            cfg = self.slots.get(slot)
            now = time.monotonic()
            if (not cfg or not cfg["text"] or now < retry_at
                    or (clicked[0] == cfg["text"] and now < clicked[1] + cfg["every"])):
                continue
            retry_at = now + RETRY_SECONDS
            try:
                if not responsive(hwnd):
                    self.status[hwnd] = ("Đang treo, chờ...", "err")
                    continue
                if _u32.IsIconic(hwnd):
                    _u32.ShowWindowAsync(hwnd, 4)
                    self.status[hwnd] = ("Đang hiện lại cửa sổ...", "run")
                    continue
                pos = self._locate(hwnd, cfg)
                if stop.is_set():
                    return
                if pos is None:
                    self.spots.pop(hwnd, None)
                    self.status[hwnd] = ("Đang chờ chữ hiện ra...", "run")
                    continue
                self.spots[hwnd] = pos
                asked = time.monotonic()
                with clicks:
                    if stop.is_set():
                        return
                    if not responsive(hwnd) or _u32.IsIconic(hwnd):
                        continue
                    if time.monotonic() - asked > STALE_SECONDS:
                        pos = self._locate(hwnd, cfg)
                        if pos is None:
                            continue
                        self.spots[hwnd] = pos
                    ok = click_at(hwnd, *pos, stop, self.fast)
                if ok:
                    clicked = (cfg["text"], time.monotonic())
                    count[hwnd] = count.get(hwnd, 0) + 1
                    self.status[hwnd] = (f"Bấm {count[hwnd]} lần {time.strftime('%H:%M:%S')}", "ok")
                elif not stop.is_set():
                    retry_at = time.monotonic() + BLOCKED_SECONDS
                    self.status[hwnd] = ("Bị che / không lên trước được", "err")
            except Exception as ex:  # noqa: BLE001
                self.status[hwnd] = (f"Lỗi: {ex}", "err")

    @staticmethod
    def _locate(hwnd: int, cfg: dict) -> tuple[int, int] | None:
        img = hc.capture_window(hwnd)
        return find_target(read_groups(img), cfg["text"], img.size, cfg["hint"])

"""Multi Roblox Launcher - mở nhiều cửa sổ Roblox Player cùng lúc.

Tách ra từ RobloxVNCookieTool (phần "Multiple" + "Số tab" + "Play").
Chỉ dùng thư viện chuẩn (tkinter + ctypes), không cần pip install.

Cách hoạt động:
  * Multi Roblox: Roblox chặn client thứ 2 nếu object "ROBLOX_singletonMutex" /
    "ROBLOX_singletonEvent" đã bị client khác giữ. App này tạo và giữ các object
    đó TRƯỚC khi client đầu tiên chạy -> client nào cũng nghĩ mình không phải
    cái đầu tiên -> tất cả đều mở được. Đóng app = tắt multi.
  * Bản Roblox mới còn có "SingleInstanceGuard": app đang chạy ghi HWND cửa sổ
    vào shared memory '<exe path>.shm'; exe mới đọc thấy sẽ focus cửa sổ cũ rồi
    thoát. Xoá HWND đó trước mỗi lần mở để exe mới tự tạo cửa sổ riêng.
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import random
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
from tkinter import filedialog, messagebox, ttk

try:  # Auto check v2 cần pillow + winocr; thiếu thì app vẫn chạy, chỉ tắt tính năng này
    import human_check as hc
    HC_ERROR = ""
except Exception as _ex:  # noqa: BLE001
    hc = None
    HC_ERROR = str(_ex)

from mouse_tab import MouseTab

APP_TITLE = "Multi Roblox Launcher"
# Auto check v2: canh cửa sổ game bấy nhiêu giây sau khi nó hiện ra để bắt bảng check human.
AUTO_WATCH = 90
# Coi là đã vào game / qua bypass khi thấy nền đen "Loading World" (hoặc màn game)
# ổn định bấy nhiêu lần chụp liền (mỗi ~1s).
INGAME_FRAMES = 2
# Cửa sổ mới hiện ra chưa tính là vào game trong bấy nhiêu giây đầu (màn hình khởi động).
MIN_LOAD_SECONDS = 5
# Cửa sổ game mở được bấy nhiêu giây mà chưa từng thấy check human (và không kẹt ở màn hình
# chính / lỗi) -> coi như vào game không có check, tắt và sang acc tiếp theo.
# (Nhiều game có màn loading riêng nên OCR có thể không bao giờ ra trạng thái 'game'.)
NO_CHECK_SECONDS = 30


# ---------------------------------------------------------------------------
# Settings (key=value cạnh file .py / .exe)
# ---------------------------------------------------------------------------
def _base_dir() -> str:
    if getattr(sys, "frozen", False):  # PyInstaller exe
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


_SETTINGS_PATH = os.path.join(_base_dir(), "settings.ini")


def load_settings() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with open(_SETTINGS_PATH, "r", encoding="utf-8") as f:
            for line in f:
                if "=" in line:
                    k, _, v = line.partition("=")
                    values[k.strip()] = v.strip()
    except OSError:
        pass
    return values


def save_settings(values: dict[str, str]) -> None:
    try:
        with open(_SETTINGS_PATH, "w", encoding="utf-8") as f:
            for k, v in values.items():
                f.write(f"{k}={v}\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Tìm RobloxPlayerBeta.exe (bản desktop, không phải Microsoft Store)
# ---------------------------------------------------------------------------
def _exe_from_registry() -> str | None:
    try:
        import winreg
    except ImportError:
        return None
    keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Classes\roblox-player\shell\open\command"),
        (winreg.HKEY_CLASSES_ROOT, r"roblox-player\shell\open\command"),
    ]
    for root, sub in keys:
        try:
            with winreg.OpenKey(root, sub) as k:
                cmd, _ = winreg.QueryValueEx(k, "")
        except OSError:
            continue
        cmd = (cmd or "").strip()  # "C:\...\RobloxPlayerBeta.exe" %1
        exe = cmd[1:cmd.find('"', 1)] if cmd.startswith('"') else cmd.split(" ")[0]
        if exe.lower().endswith("robloxplayerbeta.exe") and os.path.isfile(exe):
            return exe
    return None


def _exe_from_versions() -> str | None:
    roots = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Roblox", "Versions"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     "Roblox", "Versions"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Roblox", "Versions"),
    ]
    found: list[str] = []
    for r in roots:
        found += glob.glob(os.path.join(r, "*", "RobloxPlayerBeta.exe"))
    return max(found, key=os.path.getmtime) if found else None


def find_player_exe() -> str:
    exe = _exe_from_registry() or _exe_from_versions()
    if not exe:
        raise FileNotFoundError(
            "Không tìm thấy Roblox Player (RobloxPlayerBeta.exe).\n"
            "Cài bản desktop tại https://www.roblox.com/download "
            "(không phải bản Microsoft Store).")
    return exe


# ---------------------------------------------------------------------------
# Multi-instance
# ---------------------------------------------------------------------------
_k32 = ctypes.WinDLL("kernel32", use_last_error=True) if os.name == "nt" else None
if _k32:
    _k32.CreateMutexW.restype = ctypes.c_void_p
    _k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
    _k32.CloseHandle.argtypes = [ctypes.c_void_p]
    _k32.OpenFileMappingW.restype = ctypes.c_void_p
    _k32.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
    _k32.MapViewOfFile.restype = ctypes.c_void_p
    _k32.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                   ctypes.c_uint32, ctypes.c_size_t]
    _k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    _k32.OpenMutexW.restype = ctypes.c_void_p
    _k32.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
    _k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _k32.ReleaseMutex.argtypes = [ctypes.c_void_p]

_singleton_handles: list[int] = []


def multi_enabled() -> bool:
    return bool(_singleton_handles)


def enable_multi_instance() -> bool:
    """Tạo + giữ singleton của Roblox. Phải gọi TRƯỚC khi client đầu tiên chạy."""
    if _singleton_handles:
        return True
    if not _k32:
        return False
    for name in ("ROBLOX_singletonMutex", "ROBLOX_singletonEvent"):
        h = _k32.CreateMutexW(None, True, name)
        if h:
            _singleton_handles.append(h)
    return bool(_singleton_handles)


def disable_multi_instance() -> None:
    while _singleton_handles:
        _k32.CloseHandle(_singleton_handles.pop())


def clear_active_window(exe: str) -> bool:
    """Xoá HWND mà SingleInstanceGuard lưu trong '<exe path>.shm'."""
    if not _k32:
        return False
    name = os.path.normpath(exe).replace("\\", "_").replace("/", "_")
    FILE_MAP_WRITE = 0x0002
    SYNCHRONIZE, MUTEX_MODIFY_STATE = 0x00100000, 0x0001

    h_map = _k32.OpenFileMappingW(FILE_MAP_WRITE, False, f"{name}.shm")
    if not h_map:
        return False
    h_mtx = _k32.OpenMutexW(SYNCHRONIZE | MUTEX_MODIFY_STATE, False, f"{name}.mtx")
    locked = bool(h_mtx) and _k32.WaitForSingleObject(h_mtx, 2000) in (0, 0x80)
    try:
        view = _k32.MapViewOfFile(h_map, FILE_MAP_WRITE, 0, 0, 8)
        if not view:
            return False
        ctypes.memset(view, 0, 8)
        _k32.UnmapViewOfFile(view)
        return True
    finally:
        if locked:
            _k32.ReleaseMutex(h_mtx)
        if h_mtx:
            _k32.CloseHandle(h_mtx)
        _k32.CloseHandle(h_map)


def roblox_count() -> int:
    """Số process RobloxPlayerBeta.exe đang chạy."""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq RobloxPlayerBeta.exe", "/NH"],
            capture_output=True, text=True, creationflags=0x08000000,  # CREATE_NO_WINDOW
        ).stdout
        return out.count("RobloxPlayerBeta.exe")
    except OSError:
        return 0


def kill_all_roblox(wait: float = 5.0) -> None:
    """Đóng hết Roblox và chờ (tối đa `wait` giây) tới khi process thoát hẳn."""
    subprocess.run(["taskkill", "/F", "/IM", "RobloxPlayerBeta.exe"],
                   capture_output=True, creationflags=0x08000000)
    deadline = time.time() + wait
    while roblox_count() > 0 and time.time() < deadline:
        time.sleep(0.2)
    time.sleep(0.3)  # cho Windows nhả hẳn mutex/event của client cũ


# ---------------------------------------------------------------------------
# Xếp cửa sổ Roblox thành lưới vừa màn hình
# ---------------------------------------------------------------------------
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
_u32.IsWindowVisible.argtypes = [ctypes.c_void_p]
_u32.IsWindow.argtypes = [ctypes.c_void_p]
_u32.IsIconic.argtypes = [ctypes.c_void_p]
_u32.IsZoomed.argtypes = [ctypes.c_void_p]
_u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_u32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_u32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_ENUM_PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


_k32.OpenProcess.restype = ctypes.c_void_p


def _pid_exe(pid: int) -> str:
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(len(buf))
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        _k32.CloseHandle(h)


def window_created_at(hwnd: int) -> int:
    """Lúc process của cửa sổ được tạo (FILETIME), 0 nếu không đọc được."""
    pid = ctypes.c_ulong()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = _k32.OpenProcess(0x1000, False, pid.value)
    if not h:
        return 0
    try:
        t = [ctypes.c_uint64() for _ in range(4)]
        ok = _k32.GetProcessTimes(ctypes.c_void_p(h), *(ctypes.byref(x) for x in t))
        return t[0].value if ok else 0
    finally:
        _k32.CloseHandle(h)


def list_roblox_windows() -> list[int]:
    """hwnd các cửa sổ Roblox chính đang hiện."""
    found: list[int] = []

    def cb(hwnd, _):
        if _u32.IsWindowVisible(hwnd):
            pid = ctypes.c_ulong()
            _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if _pid_exe(pid.value) == "robloxplayerbeta.exe":
                r = _RECT()
                _u32.GetWindowRect(hwnd, ctypes.byref(r))
                # Ngưỡng phải nhỏ hơn ô nhỏ nhất của tile_windows (50 cửa sổ).
                if (r.right - r.left >= 160 and r.bottom - r.top >= 100) or _u32.IsIconic(hwnd):
                    found.append(hwnd)
        return True

    _u32.EnumWindows(_ENUM_PROC(cb), None)
    return found


TILE_W, TILE_H = 480, 400  # cỡ mỗi cửa sổ khi xếp (OCR đọc được tới khoảng 400x300)


def tile_windows(hwnds: list[int]) -> None:
    """Thu nhỏ và xếp các cửa sổ thành lưới trên màn hình chính (trừ taskbar)."""
    n = len(hwnds)
    if not n:
        return
    area = _RECT()
    _u32.SystemParametersInfoW(0x0030, 0, ctypes.byref(area), 0)  # SPI_GETWORKAREA
    w, h = area.right - area.left, area.bottom - area.top
    cols = 1
    while cols * cols < n:
        cols += 1
    rows = -(-n // cols)
    if (cols - 1) * rows >= n:  # vd 2 cửa sổ -> 2x1 thay vì 2x2
        cols -= 1
    # Cỡ nhỏ mà OCR vẫn đọc tốt: xếp sát nhau từ góc trên trái. Nhiều quá không đủ chỗ
    # thì chia đều màn hình (ô nhỏ hơn TILE_W x TILE_H).
    if (w // TILE_W) * (h // TILE_H) >= n:
        cols, cw, ch = w // TILE_W, TILE_W, TILE_H
    else:
        cw, ch = w // cols, h // rows
    for i, hwnd in enumerate(hwnds):
        if _u32.IsHungAppWindow(ctypes.c_void_p(hwnd)):
            continue  # cửa sổ đang treo sẽ làm SetWindowPos treo theo
        if _u32.IsIconic(hwnd) or _u32.IsZoomed(hwnd):
            _u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        r, c = divmod(i, cols)
        _u32.SetWindowPos(hwnd, None, area.left + c * cw, area.top + r * ch, cw, ch,
                          # SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOSENDCHANGING. Cờ cuối để
                          # vượt cỡ tối thiểu 800x630 mà Roblox tự đặt.
                          0x0004 | 0x0010 | 0x0400)


def open_window(exe: str, multi: bool, uri: str | None = None) -> subprocess.Popen:
    """Mở 1 cửa sổ Roblox Player. uri=None -> giống shortcut "Roblox Player" ở
    Start menu (không đăng nhập); có uri -> đăng nhập bằng auth ticket."""
    if multi:
        clear_active_window(exe)
    args = [exe, uri] if uri else [exe]
    return subprocess.Popen(args, cwd=os.path.dirname(exe))


# ---------------------------------------------------------------------------
# Cookie login (.ROBLOSECURITY -> auth ticket -> roblox-player: launch string)
# ---------------------------------------------------------------------------
_TIMEOUT = 30
_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
_COOKIES_PATH = os.path.join(_base_dir(), "cookies.txt")


def _http(url: str, cookie: str, method: str = "GET",
          headers: dict[str, str] | None = None, body: bytes | None = None):
    """Trả về (status, headers, text). Không raise với HTTP 4xx/5xx."""
    h = {"User-Agent": _USER_AGENT, "Cookie": f".ROBLOSECURITY={cookie.strip()}"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")


def get_user(cookie: str) -> tuple[int, str]:
    """Kiểm tra cookie, trả về (user_id, username)."""
    status, _, text = _http("https://users.roblox.com/v1/users/authenticated", cookie)
    if status == 401:
        raise RuntimeError("Cookie sai hoặc đã hết hạn (401).")
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {text[:150]}")
    data = json.loads(text)
    return int(data["id"]), data["name"]


def get_auth_ticket(cookie: str) -> str:
    """Đổi cookie lấy auth ticket dùng 1 lần."""
    url = "https://auth.roblox.com/v1/authentication-ticket"
    headers = {
        "Referer": "https://www.roblox.com/",
        "Origin": "https://www.roblox.com",
        "Content-Type": "application/json",
        "RBXAuthenticationNegotiation": "1",
    }
    # Lần đầu trả 403 + x-csrf-token; gọi lại kèm token.
    status, resp_headers, text = _http(url, cookie, "POST", headers, b"{}")
    csrf = resp_headers.get("x-csrf-token")
    if csrf:
        headers["X-CSRF-TOKEN"] = csrf
        status, resp_headers, text = _http(url, cookie, "POST", headers, b"{}")
    ticket = resp_headers.get("rbx-authentication-ticket")
    if not ticket:
        if status == 401:
            raise RuntimeError("Cookie sai hoặc đã hết hạn (401).")
        raise RuntimeError(f"Không lấy được auth ticket (HTTP {status}): {text[:150]}")
    return ticket


def build_launch_uri(ticket: str, place_id: str = "") -> str:
    """Không có place_id -> mở màn hình chính của app (đã đăng nhập)."""
    tracker = random.randint(100_000_000_000, 999_999_999_999)
    now = int(time.time() * 1000)
    if not place_id:
        parts = ["roblox-player:1", "launchmode:app", f"gameinfo:{ticket}",
                 f"launchtime:{now}", f"browsertrackerid:{tracker}"]
    else:
        q = urllib.parse.urlencode({"request": "RequestGame", "browserTrackerId": tracker,
                                    "placeId": place_id, "isPlayTogetherGame": "false"})
        launcher = urllib.parse.quote(
            f"https://www.roblox.com/Game/PlaceLauncher.ashx?{q}", safe="")
        parts = ["roblox-player:1", "launchmode:play", f"gameinfo:{ticket}",
                 f"launchtime:{now}", f"placelauncherurl:{launcher}",
                 f"browsertrackerid:{tracker}"]
    parts += ["robloxLocale:en_us", "gameLocale:en_us", "channel:"]
    return "+".join(parts)


def extract_cookie(line: str) -> str | None:
    """Lấy cookie từ 1 dòng: 'cookie', 'user:cookie' hoặc 'user:pass:cookie'."""
    line = (line or "").strip()
    if not line:
        return None
    marker = line.find("_|WARNING")
    if marker >= 0:
        return line[marker:].strip()
    if ":" not in line and len(line) > 100:  # cookie không có phần cảnh báo
        return line
    return None


def load_cookies() -> dict[str, str]:
    """cookies.txt: mỗi dòng 'username:cookie'."""
    out: dict[str, str] = {}
    try:
        with open(_COOKIES_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if ":" in line:
                    name, _, cookie = line.partition(":")
                    if name and cookie:
                        out[name.strip()] = cookie.strip()
    except OSError:
        pass
    return out


def save_cookies(cookies: dict[str, str]) -> None:
    with open(_COOKIES_PATH, "w", encoding="utf-8") as f:
        for name, cookie in cookies.items():
            f.write(f"{name}:{cookie}\n")


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.busy = False
        self.auto_running = False
        self.run_stop = threading.Event()  # nút "⏹ Dừng" / đóng app -> dừng Auto check

        root.title(APP_TITLE)
        root.minsize(620, 360)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        main = ttk.Frame(root, padding=10)
        main.pack(fill="both", expand=True)

        # ===== Bên trái: danh sách tài khoản (chọn 1 hoặc nhiều) =====
        self.cookies = load_cookies()
        left = self.left = ttk.Frame(main)
        left.pack(side="left", fill="both", expand=True)
        # Thay cho danh sách acc khi ở tab "Không acc".
        self.left_blank = ttk.Frame(main)
        ttk.Label(self.left_blank, foreground=C_MUTED, justify="center", text=(
            "Chế độ Không acc\n\nMở cửa sổ Roblox không đăng nhập,\n"
            "không dùng danh sách tài khoản.")).place(relx=0.5, rely=0.45, anchor="center")

        list_box = ttk.Frame(left)
        list_box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(list_box, columns=("name", "status"), show="headings",
                                 selectmode="extended", height=12)
        self.tree.heading("name", text="Tài khoản", anchor="w")
        self.tree.heading("status", text="Trạng thái", anchor="w")
        self.tree.column("name", width=160, anchor="w")
        self.tree.column("status", width=160, anchor="w")
        # Màu dòng theo kết quả Auto check v2.
        self.tree.tag_configure("pass", foreground=C_OK)       # dính check & đã qua
        self.tree.tag_configure("nocheck", foreground=C_INFO)  # không dính check
        self.tree.tag_configure("fail", foreground=C_ERR)      # lỗi / chưa qua
        self.tree.tag_configure("run", foreground=C_FG)        # đang chạy
        sb = ttk.Scrollbar(list_box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_selection_change())
        self.tree.bind("<Escape>", lambda _e: self._select_none())
        self.tree.bind("<Delete>", lambda _e: self._remove_account())

        acc_btns = ttk.Frame(left)
        acc_btns.pack(fill="x", pady=(6, 0))
        ttk.Button(acc_btns, text="+ Thêm cookie", command=self._add_cookie_dialog).pack(side="left")
        ttk.Button(acc_btns, text="Xóa", command=self._remove_account).pack(side="left", padx=4)
        ttk.Button(acc_btns, text="Chọn hết", command=self._select_all).pack(side="left")
        ttk.Button(acc_btns, text="Bỏ chọn", command=self._select_none).pack(side="left", padx=4)
        ttk.Label(left, foreground=C_MUTED, text=(
            "Ctrl/Shift + click để chọn nhiều. Không chọn = mở không đăng nhập.")).pack(
            anchor="w", pady=(4, 0))

        # ===== Bên phải: 2 tab, mỗi tab 1 nút bắt đầu riêng =====
        right = self.right = ttk.Frame(main, padding=(12, 0, 0, 0))
        right.pack(side="left", fill="y")
        # Thanh tab tự vẽ (tab của ttk.Notebook bị lệch trên theme tối): 2 nút rộng bằng
        # nhau, tab đang chọn có gạch xanh bên dưới. Notebook bên dưới ẩn phần tab đi.
        self.tab_var = tk.IntVar(value=0)
        tab_bar = ttk.Frame(right)
        tab_bar.pack(fill="x")
        tab_bar.columnconfigure((0, 1, 2, 3), weight=1, uniform="tab")
        self.tab_lines: list[tk.Frame] = []
        for i, text in enumerate(("Auto check v2", "Nhiều cửa sổ", "Không acc", "Chuột")):
            ttk.Radiobutton(tab_bar, text=text, value=i, variable=self.tab_var,
                            style="Tab.Toolbutton", command=self._on_tab_click).grid(
                row=0, column=i, sticky="we")
            line = tk.Frame(tab_bar, height=3, bg=C_BORDER)
            line.grid(row=1, column=i, sticky="we")
            self.tab_lines.append(line)
        self.tabs = ttk.Notebook(right, style="Hidden.TNotebook")
        self.tabs.pack(fill="both", expand=True)

        # Biến dùng chung cho cả 2 tab (2 ô nhập cùng trỏ vào 1 biến).
        self.place_var = tk.StringVar(value=self.settings.get("PlaceId", ""))
        self.delay_var = tk.IntVar(value=self._int_setting("Delay", 3))

        # --- Tab 1: Auto check v2 (lần lượt từng acc) ---
        t_auto = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(t_auto, text="Auto check v2")
        ttk.Label(t_auto, text="Place ID:").grid(row=0, column=0, sticky="w")
        ttk.Entry(t_auto, textvariable=self.place_var, width=14).grid(row=0, column=1, sticky="w")
        ttk.Label(t_auto, text="Delay (giây):").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Spinbox(t_auto, from_=0, to=60, width=6, textvariable=self.delay_var).grid(
            row=1, column=1, sticky="w", pady=(6, 0))
        # Cờ: chạy qua HẾT acc trong danh sách (không cần chọn), lần lượt từng acc.
        self.auto_all_var = tk.BooleanVar(value=self.settings.get("AutoAll", "1") == "1")
        ttk.Checkbutton(t_auto, text="Chạy hết acc", variable=self.auto_all_var,
                        command=self._on_auto_all).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.auto_hint = ttk.Label(t_auto, foreground=C_MUTED, wraplength=190, justify="left")
        self.auto_hint.grid(row=3, column=0, columnspan=2, sticky="w", pady=(2, 0))
        ttk.Label(t_auto, foreground=C_MUTED, wraplength=190, justify="left", text=(
            "Lần lượt từng acc: mở → qua check (hoặc vào game) → tắt → acc kế tiếp."
            if hc is not None else
            f"Cần cài: pip install pillow winocr\n({HC_ERROR})")).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self.auto_btn = ttk.Button(t_auto, text="▶ Bắt đầu Auto check",
                                   command=lambda: self._play(auto=True))
        self.auto_btn.grid(row=5, column=0, columnspan=2, sticky="we", pady=(14, 0), ipady=4)

        # --- Tab 2: Mở nhiều cửa sổ ---
        t_multi = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(t_multi, text="Mở nhiều cửa sổ")
        self.multi_var = tk.BooleanVar(value=self.settings.get("Multiple", "1") == "1")
        ttk.Checkbutton(t_multi, text="Multi Roblox", variable=self.multi_var,
                        command=self._toggle_multi).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(t_multi, text="Place ID:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(t_multi, textvariable=self.place_var, width=14).grid(
            row=1, column=1, sticky="w", pady=(8, 0))
        ttk.Label(t_multi, text="trống = mở app", foreground=C_MUTED).grid(
            row=2, column=1, sticky="w")
        ttk.Label(t_multi, text="Số cửa sổ:").grid(row=3, column=0, sticky="w", pady=(6, 0))
        self.count_var = tk.IntVar(value=self._int_setting("Count", 2))
        self.count_spin = ttk.Spinbox(t_multi, from_=1, to=50, width=6, textvariable=self.count_var)
        self.count_spin.grid(row=3, column=1, sticky="w", pady=(6, 0))
        self.count_hint = ttk.Label(t_multi, foreground=C_MUTED)
        self.count_hint.grid(row=4, column=0, columnspan=2, sticky="w")
        ttk.Label(t_multi, text="Delay (giây):").grid(row=5, column=0, sticky="w", pady=(6, 0))
        ttk.Spinbox(t_multi, from_=0, to=60, width=6, textvariable=self.delay_var).grid(
            row=5, column=1, sticky="w", pady=(6, 0))
        # Dùng chung cho tab Nhiều cửa sổ & Không acc.
        self.tile_var = tk.BooleanVar(value=self.settings.get("Tile", "1") == "1")
        ttk.Checkbutton(t_multi, text="Tự xếp cửa sổ", variable=self.tile_var,
                        command=self._save).grid(row=6, column=0, columnspan=2, sticky="w",
                                                 pady=(8, 0))
        self.play_btn = ttk.Button(t_multi, text="▶ Mở Roblox",
                                   command=lambda: self._play(auto=False))
        self.play_btn.grid(row=7, column=0, columnspan=2, sticky="we", pady=(14, 0), ipady=4)

        # --- Tab 3: Mở N cửa sổ không đăng nhập (bỏ qua acc đang chọn) ---
        t_blank = ttk.Frame(self.tabs, padding=10)
        self.tabs.add(t_blank, text="Không acc")
        ttk.Checkbutton(t_blank, text="Multi Roblox", variable=self.multi_var,
                        command=self._toggle_multi).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(t_blank, text="Số cửa sổ:").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.blank_count_var = tk.IntVar(value=self._int_setting("BlankCount", 2))
        self.blank_spin = ttk.Spinbox(t_blank, from_=1, to=50, width=6,
                                      textvariable=self.blank_count_var)
        self.blank_spin.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
        ttk.Label(t_blank, foreground=C_MUTED, wraplength=190, justify="left",
                  text="→ không đăng nhập").grid(
            row=4, column=0, columnspan=2, sticky="w")
        ttk.Checkbutton(t_blank, text="Tự xếp cửa sổ", variable=self.tile_var,
                        command=self._save).grid(row=6, column=0, columnspan=2, sticky="w",
                                                 pady=(8, 0))
        self.blank_btn = ttk.Button(t_blank, text="▶ Mở Roblox",
                                    command=lambda: self._play(auto=False, blank=True))
        self.blank_btn.grid(row=7, column=0, columnspan=2, sticky="we", pady=(14, 0), ipady=4)

        # --- Tab 4: Chuột (mỗi cửa sổ 1 chữ cần bấm + nhịp riêng), xem mouse_tab.py ---
        self.win_order: list[int] = []  # thứ tự cửa sổ Roblox để xếp lưới / đánh số ổn định
        self.mouse = MouseTab(self, main, self.tabs, {
            "ok": C_OK, "err": C_ERR, "fg": C_FG, "muted": C_MUTED}, HC_ERROR)

        try:
            self.tabs.select(int(self.settings.get("Tab", "0")))
        except (ValueError, tk.TclError):
            pass
        self.tab_var.set(self.tabs.index(self.tabs.select()))
        self._paint_tab_lines()
        self.tabs.bind("<<NotebookTabChanged>>", lambda _e: self._save())

        bottom = ttk.Frame(right)
        bottom.pack(fill="x", pady=(8, 0))
        bottom.columnconfigure((0, 1), weight=1, uniform="bottom")
        ttk.Button(bottom, text="Xếp cửa sổ", command=self._tile_now).grid(
            row=0, column=0, sticky="we", padx=(0, 4))
        ttk.Button(bottom, text="Đóng hết Roblox", command=self._kill_all).grid(
            row=0, column=1, sticky="we")

        # status bar phải pack trước khi main chiếm hết chỗ -> đặt bằng before=
        self.status_var = tk.StringVar(value="Sẵn sàng.")
        ttk.Label(root, textvariable=self.status_var, anchor="w",
                  style="Status.TLabel").pack(fill="x", side="bottom", before=main)

        self._refresh_accounts([s for s in self.settings.get("Selected", "").split(",") if s])
        self._toggle_multi(initial=True)

    # ---- tab --------------------------------------------------------------
    def _on_tab_click(self) -> None:
        self.tabs.select(self.tab_var.get())
        self._paint_tab_lines()

    def _paint_tab_lines(self) -> None:
        for i, line in enumerate(self.tab_lines):
            line.config(bg=C_SEL if i == self.tab_var.get() else C_BORDER)
        # Bên trái: danh sách tài khoản; tab "Không acc" ẩn đi; tab "Chuột" là các cửa sổ.
        show = {2: self.left_blank, 3: self.mouse.left}.get(self.tab_var.get(), self.left)
        for pane in (self.left, self.left_blank, self.mouse.left):
            if pane is not show:
                pane.pack_forget()
        if not show.winfo_manager():
            show.pack(side="left", fill="both", expand=True, before=self.right)

    # ---- helpers ----------------------------------------------------------
    def _int_setting(self, key: str, default: int) -> int:
        try:
            return int(self.settings.get(key, default))
        except ValueError:
            return default

    def _set_status(self, text: str) -> None:
        self.root.after(0, lambda: self.status_var.set(text))

    def _save(self) -> None:
        self.settings["Multiple"] = "1" if self.multi_var.get() else "0"
        self.settings["AutoAll"] = "1" if self.auto_all_var.get() else "0"
        self.settings.pop("AutoCheck", None)  # bản cũ dùng checkbox, giờ là tab
        try:
            self.settings["Tab"] = str(self.tabs.index(self.tabs.select()))
        except tk.TclError:
            pass
        self.settings["Tile"] = "1" if self.tile_var.get() else "0"
        self.settings["MouseFast"] = "1" if self.mouse.fast_var.get() else "0"
        self.settings["MouseSlots"] = self.mouse.dump()
        self.settings["Selected"] = ",".join(self._selected_names())
        self.settings["PlaceId"] = self.place_var.get().strip()
        try:
            self.settings["Count"] = str(int(self.count_var.get()))
            self.settings["BlankCount"] = str(int(self.blank_count_var.get()))
            self.settings["Delay"] = str(int(self.delay_var.get()))
        except (tk.TclError, ValueError):
            pass
        save_settings(self.settings)

    # ---- multi toggle -----------------------------------------------------
    def _toggle_multi(self, initial: bool = False) -> None:
        self._update_count_state()
        if self.multi_var.get():
            if roblox_count() > 0 and not multi_enabled() and initial:
                # Lúc mở app: không tự đóng game đang chơi; bấm Mở Roblox sẽ tự đóng.
                self.status_var.set("Multi: Roblox đang chạy, bấm Mở Roblox sẽ tự đóng & bật multi.")
                return
            if roblox_count() > 0 and not multi_enabled():
                # Client đang chạy đã giữ singleton -> tự đóng hết rồi bật multi.
                self.status_var.set("Đang đóng Roblox để bật Multi...")
                self.root.update_idletasks()
                kill_all_roblox()
            if enable_multi_instance():
                self.status_var.set("Multi Roblox: BẬT (giữ app này mở).")
            else:
                self.status_var.set("Không bật được multi-instance.")
        else:
            disable_multi_instance()
            self.status_var.set("Multi Roblox: TẮT.")
        if not initial:
            self._save()

    # ---- xếp cửa sổ -------------------------------------------------------
    def sync_windows(self) -> list[int]:
        """Các cửa sổ Roblox đang mở, cái mở trước đứng trước."""
        current = list_roblox_windows()
        order = [h for h in self.win_order if h in current]
        # Windows liệt kê theo cửa sổ dùng gần nhất, nên phải tự xếp theo lúc mở.
        self.win_order = order + sorted((h for h in current if h not in order),
                                        key=lambda h: (window_created_at(h), h))
        return self.win_order

    def _tile(self) -> int:
        """Xếp lưới tất cả cửa sổ Roblox; cửa sổ mở trước nằm trước. Trả về số cửa sổ."""
        wins = self.sync_windows()
        tile_windows(wins)
        return len(wins)

    def _tile_now(self) -> None:
        n = self._tile()
        self.status_var.set(f"Đã xếp {n} cửa sổ Roblox." if n else "Không có cửa sổ Roblox nào.")

    def _wait_new_window(self, before: set[int], tile: bool, proc: subprocess.Popen,
                         timeout: float = 30) -> bool:
        """Chờ cửa sổ Roblox mới hiện ra (tối đa `timeout` giây); tile=True -> xếp lại tất cả.
        False = không có cửa sổ mới (hoặc bị dừng)."""
        exited = None
        deadline = time.time() + timeout
        while time.time() < deadline and not self.run_stop.is_set():
            if set(list_roblox_windows()) - before:
                time.sleep(1)  # cho cửa sổ ổn định kích thước ban đầu
                if tile:
                    self._tile()
                return True
            if proc.poll() is not None:  # có thể đã chuyển cho process khác -> chờ thêm 5s
                exited = exited or time.time()
                if time.time() - exited > 5:
                    return False
            time.sleep(0.3)
        return False

    # ---- actions ----------------------------------------------------------
    def _play(self, auto: bool, blank: bool = False) -> None:
        """auto=True: nút của tab Auto check v2; False: nút của tab Mở nhiều cửa sổ.
        blank=True: tab Không acc -> N cửa sổ không đăng nhập, bỏ qua acc đang chọn."""
        if self.busy:
            if self.auto_running and auto:  # nút Auto đang là "⏹ Dừng"
                self.run_stop.set()
                self.status_var.set("Đang dừng sau bước hiện tại...")
            return
        if self.mouse.running:
            self.status_var.set("Chuột đang chạy, dừng (F10) rồi hãy mở Roblox.")
            return
        multi = self.multi_var.get()
        try:
            count_var = self.blank_count_var if blank else self.count_var
            n = int(count_var.get()) if multi and not auto else 1
            # Không acc: chờ cửa sổ trước hiện ra rồi mở cái tiếp, không cần delay.
            delay = 0 if blank else max(0, int(self.delay_var.get()))
        except (tk.TclError, ValueError):
            messagebox.showwarning(APP_TITLE, "Số cửa sổ / delay phải là số.")
            return
        if n < 1:
            messagebox.showwarning(APP_TITLE, "Số cửa sổ phải >= 1.")
            return
        place_id = "" if blank else self.place_var.get().strip()  # Không acc: chỉ mở app
        if place_id and not place_id.isdigit():
            messagebox.showwarning(APP_TITLE, "Place ID phải là số.")
            return
        self._save()

        # Danh sách cửa sổ cần mở: (tên tài khoản | None, cookie | None)
        selected = [] if blank else self._selected_names()
        if auto:
            if hc is None:
                messagebox.showerror(APP_TITLE, "Auto check v2 cần cài thêm thư viện:\n\n"
                                     f"pip install pillow winocr\n\n({HC_ERROR})")
                return
            # Bật "Chạy hết acc" -> chạy toàn bộ danh sách; tắt -> chỉ acc đang chọn.
            if self.auto_all_var.get():
                selected = list(self.tree.get_children())
            if not place_id:
                messagebox.showwarning(APP_TITLE, "Auto check v2: nhập Place ID.")
                return
            if not selected:
                messagebox.showwarning(
                    APP_TITLE, "Auto check v2: chưa có acc nào.\n\n"
                    "Bật 'Chạy hết acc', hoặc chọn acc trong danh sách bên trái.")
                return
        if selected:
            jobs = [(name, self.cookies[name]) for name in selected]  # mỗi acc 1 cửa sổ
        else:
            jobs = [(None, None)] * n  # không chọn acc -> N cửa sổ không đăng nhập
        if not multi and len(jobs) > 1 and not auto:  # auto: mở/tắt lần lượt, không cần multi
            if not messagebox.askyesno(
                    APP_TITLE, f"Đang chọn {len(jobs)} tài khoản nhưng Multi Roblox đang TẮT, "
                               f"chỉ mở được 1 cửa sổ ({jobs[0][0]}).\n\nTiếp tục?"):
                return
            jobs = jobs[:1]
        n = len(jobs)

        try:
            exe = find_player_exe()
        except FileNotFoundError as ex:
            messagebox.showerror(APP_TITLE, str(ex))
            return

        if multi and not multi_enabled():
            if roblox_count() > 0:
                # Roblox đang chạy giữ singleton -> tự đóng hết rồi mở lại.
                self.status_var.set("Đang đóng Roblox để bật Multi...")
                self.root.update_idletasks()
                kill_all_roblox()
            if not enable_multi_instance():
                messagebox.showwarning(APP_TITLE, "Không bật được multi-instance, chỉ mở 1 cửa sổ.")
                n = 1

        self.busy = True
        self.auto_running = auto
        self.run_stop = threading.Event()
        if auto:
            self.auto_btn.config(text="⏹ Dừng")  # bấm lại để dừng giữa chừng
        else:
            self.auto_btn.state(["disabled"])
        self.play_btn.state(["disabled"])
        self.blank_btn.state(["disabled"])

        tile = not auto and self.tile_var.get()

        def work() -> None:
            ok = 0
            n_check = 0    # acc dính check v2 & đã qua
            n_nocheck = 0  # acc không dính check v2
            errors: list[str] = []
            try:
                for i, (name, cookie) in enumerate(jobs, start=1):
                    if self.run_stop.is_set():
                        break
                    tag = f"[{i}/{n}{' ' + name if name else ''}] "
                    try:
                        uri = None
                        if cookie:
                            self._set_row_status(name, "Đang lấy ticket...", "run")
                            self._set_status(tag + "Đang lấy auth ticket...")
                            uri = build_launch_uri(get_auth_ticket(cookie), place_id)
                        self._set_status(tag + "Đang mở Roblox...")
                        before = set(hc.roblox_windows()) if auto else set()
                        before_tile = set(list_roblox_windows()) if tile or blank else set()
                        if self.run_stop.is_set():
                            break
                        proc = open_window(exe, multi, uri)
                        if tile or blank:
                            self._set_status(tag + "Chờ cửa sổ hiện ra...")
                            if not self._wait_new_window(before_tile, tile, proc):
                                if self.run_stop.is_set():
                                    break
                                raise RuntimeError("không thấy cửa sổ Roblox mới hiện ra")
                        if auto and name:
                            # Tuần tự: vào game -> qua check (hoặc vào game không có check)
                            # -> tắt -> acc tiếp theo.
                            success, result, kind = self._auto_run_account(name, before, proc.pid)
                            self._set_row_status(
                                name, f"{result}  {time.strftime('%H:%M:%S')}", kind)
                            if success:
                                ok += 1
                                if kind == "pass":
                                    n_check += 1
                                else:
                                    n_nocheck += 1
                            elif kind != "stop":
                                errors.append(f"{name}: {result}")
                        else:
                            ok += 1
                            if name:
                                self._set_row_status(name, "Đã mở " + time.strftime("%H:%M:%S"))
                    except Exception as ex:  # noqa: BLE001
                        errors.append(f"{name or i}: {ex}")
                        self._set_status(tag + f"lỗi: {ex}")
                        if name:
                            self._set_row_status(name, f"✗ Lỗi: {ex}", "fail")
                        continue  # lỗi thì không cần chờ delay
                    if i < n and auto:
                        nxt = jobs[i][0]
                        self._set_status(f"→ Sang acc tiếp theo: {nxt}"
                                         + (f" (sau {delay}s)" if delay else ""))
                        self._set_row_status(nxt, "Chờ tới lượt...", "run")
                    if i < n and delay and self.run_stop.wait(delay):
                        break
                if auto:
                    stopped = " (đã dừng)" if self.run_stop.is_set() else ""
                    self._set_status(
                        f"Auto check xong{stopped}: {ok}/{n} OK - "
                        f"{n_check} dính check v2 (đã bypass), {n_nocheck} không dính check"
                        + (f", {len(errors)} lỗi" if errors else "") + ".")
                else:
                    if tile and ok:
                        time.sleep(2)  # Roblox đôi khi tự đổi cỡ lúc load xong -> xếp lại lần cuối
                        self._tile()
                    self._set_status(("Đã dừng. " if self.run_stop.is_set() else "")
                                     + f"Đã mở {ok}/{n} cửa sổ Roblox."
                                     + (" Giữ app này mở để multi hoạt động." if multi else ""))
                if errors:
                    msg = "\n".join(errors[:15])
                    self.root.after(0, lambda: messagebox.showwarning(
                        APP_TITLE, f"Có {len(errors)} acc/cửa sổ lỗi:\n\n{msg}"))
            finally:
                self.busy = False
                self.auto_running = False

                def reset_btn() -> None:
                    self.auto_btn.config(text="▶ Bắt đầu Auto check")
                    self.auto_btn.state(["!disabled"])
                    self.play_btn.state(["!disabled"])
                    self.blank_btn.state(["!disabled"])
                self.root.after(0, reset_btn)

        threading.Thread(target=work, daemon=True).start()

    # ---- Auto check v2 ----------------------------------------------------
    def _auto_run_account(self, name: str, before: set[int], pid: int) -> tuple[bool, str, str]:
        """Auto check v2 cho 1 tài khoản (chạy tuần tự, chặn tới khi xong):
          1. chờ cửa sổ game của `name` hiện ra,
          2. gặp bảng check human -> tự nhấn giữ, bảng biến mất = qua -> xong ngay,
          3. không gặp check: thấy nền đen 'Loading World' / đã vào game (ổn định
             INGAME_FRAMES lần chụp) hoặc quá NO_CHECK_SECONDS giây -> xong,
          4. tắt cửa sổ game đó.
        Trả về (thành công?, kết quả hiện ở cột Trạng thái, loại kết quả).
        Loại: 'pass' = dính check v2 & đã qua, 'nocheck' = không dính check,
              'fail' = lỗi/chưa qua, 'stop' = người dùng bấm Dừng."""
        def log(msg: str) -> None:
            self._set_row_status(name, msg, "run")
            self._set_status(f"[{name}] {msg}")

        stop = self.run_stop
        log("Chờ cửa sổ game...")
        hwnd = hc.wait_new_window(before, pid, stop=stop)
        if not hwnd:
            if stop.is_set():
                return False, "Dừng", "stop"
            return False, "Không thấy cửa sổ game ✗", "fail"

        try:
            log("Đang vào game...")
            opened = time.time()
            deadline = opened + AUTO_WATCH
            passed: bool | None = None  # None = không gặp check
            ingame = 0
            last = ""
            while time.time() < deadline:
                if stop.is_set():
                    return False, "Dừng", "stop"
                if not hc.user32.IsWindow(hwnd):
                    return False, "Cửa sổ game tự đóng ✗", "fail"
                try:
                    state, text = hc.screen_state(hwnd)
                except Exception as ex:  # noqa: BLE001
                    state, text = "loading", f"lỗi chụp: {ex}"

                if state == "check":
                    ingame = 0
                    log("Có check human → tự nhấn giữ")
                    passed = hc.wait_human_check(hwnd, log, stop=stop)
                    if stop.is_set():
                        return False, "Dừng", "stop"
                    if not passed:
                        return False, "✗ Dính check v2 - chưa qua", "fail"
                    # Bảng check biến mất = đã qua -> tắt luôn, không chờ vào hẳn game.
                    return True, "✓ Dính check v2 - đã bypass", "pass"
                if state == "error":
                    return False, f"✗ Lỗi vào game: {text}", "fail"

                # Nền đen "Loading World" hoặc đã render game = qua check / vào server.
                # Thấy ổn định vài lần chụp (sau MIN_LOAD_SECONDS) -> xong, sang acc khác.
                if state in ("world", "game") and time.time() - opened >= MIN_LOAD_SECONDS:
                    ingame += 1
                    if ingame >= INGAME_FRAMES:
                        if passed:
                            return True, "✓ Dính check v2 - đã bypass", "pass"
                        return True, "✓ Không dính check v2", "nocheck"
                else:
                    ingame = 0
                    if state != last:
                        log({"loading": "Đang tải...", "home": "Đang ở màn hình chính...",
                             "world": "Nền đen, đang vào server...",
                             "game": "Đang vào game..."}.get(state, state))

                # Lâu rồi mà không gặp check và vẫn chưa thấy nền đen (kẹt splash/ở home)
                # -> coi như không dính check, sang acc tiếp (lưới an toàn).
                if (passed is None and state in ("loading", "home")
                        and time.time() - opened >= NO_CHECK_SECONDS):
                    return True, "✓ Không dính check v2", "nocheck"

                last = state
                time.sleep(1.0)
            return False, "✗ Hết giờ, chưa vào được game", "fail"
        finally:
            # Xong (hoặc lỗi / hết giờ) đều tắt game để sang acc tiếp theo.
            if hc.user32.IsWindow(hwnd):
                hc.close_window_process(hwnd)

    # ---- cookie accounts --------------------------------------------------
    def _selected_names(self) -> list[str]:
        """Tài khoản đang chọn, theo thứ tự trong danh sách."""
        sel = set(self.tree.selection())
        return [iid for iid in self.tree.get_children() if iid in sel]

    def _refresh_accounts(self, select: list[str] | None = None) -> None:
        old_status = {iid: self.tree.set(iid, "status") for iid in self.tree.get_children()}
        old_tags = {iid: self.tree.item(iid, "tags") for iid in self.tree.get_children()}
        self.tree.delete(*self.tree.get_children())
        for name in self.cookies:
            self.tree.insert("", "end", iid=name, values=(name, old_status.get(name, "")),
                             tags=old_tags.get(name, ()))
        keep = [n for n in (select or []) if n in self.cookies]
        self.tree.selection_set(keep)
        self._update_count_state()

    def _set_row_status(self, name: str, text: str, tag: str | None = None) -> None:
        def apply() -> None:
            if self.tree.exists(name):
                self.tree.set(name, "status", text)
                if tag is not None:
                    self.tree.item(name, tags=(tag,))
        self.root.after(0, apply)

    def _select_all(self) -> None:
        self.tree.selection_set(self.tree.get_children())

    def _select_none(self) -> None:
        self.tree.selection_remove(self.tree.selection())

    def _on_selection_change(self) -> None:
        self._update_count_state()
        self._save()

    def _on_auto_all(self) -> None:
        self._save()
        self._update_count_state()

    def _update_count_state(self) -> None:
        """Chọn tài khoản -> mỗi acc 1 cửa sổ, ô Số cửa sổ không dùng."""
        k = len(self.tree.selection())
        if self.auto_all_var.get():
            total = len(self.tree.get_children())
            self.auto_hint.config(text=f"→ chạy hết {total} acc trong danh sách")
        else:
            self.auto_hint.config(text=f"→ {k} acc đã chọn" if k else
                                  "→ chưa chọn acc nào (chọn ở danh sách bên trái)")
        if k:
            self.count_spin.state(["disabled"])
            self.count_hint.config(text=f"→ {k} acc đã chọn (1 cửa sổ/acc)")
        else:
            self.count_spin.state(["!disabled" if self.multi_var.get() else "disabled"])
            self.count_hint.config(text="→ không đăng nhập")
        self.blank_spin.state(["!disabled" if self.multi_var.get() else "disabled"])

    def _remove_account(self) -> None:
        names = self._selected_names()
        if not names:
            messagebox.showinfo(APP_TITLE, "Chọn tài khoản trong danh sách để xóa.")
            return
        label = names[0] if len(names) == 1 else f"{len(names)} tài khoản"
        if not messagebox.askyesno(APP_TITLE, f"Xóa cookie của {label}?"):
            return
        for name in names:
            self.cookies.pop(name, None)
        save_cookies(self.cookies)
        self._refresh_accounts()
        self._save()
        self.status_var.set(f"Đã xóa {label}.")

    def _add_cookie_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Thêm cookie")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)
        dark_titlebar(dlg)

        ttk.Label(dlg, padding=(10, 8, 10, 2), text=(
            "Dán cookie, mỗi dòng 1 cookie. Nhận các dạng: cookie, user:cookie, "
            "user:pass:cookie.")).pack(anchor="w")
        box = tk.Text(dlg, width=80, height=10, wrap="none", bg=C_PANEL, fg=C_FG,
                      insertbackground=C_FG, relief="flat", highlightthickness=1,
                      highlightbackground=C_BORDER, highlightcolor=C_SEL)
        box.pack(padx=10, pady=4)
        box.focus_set()

        info = tk.StringVar()
        ttk.Label(dlg, textvariable=info, padding=(10, 0)).pack(anchor="w")

        row = ttk.Frame(dlg, padding=10)
        row.pack(fill="x")

        def from_file() -> None:
            path = filedialog.askopenfilename(
                parent=dlg, title="Chọn file cookie",
                filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
            if not path:
                return
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
            except OSError as ex:
                messagebox.showerror(APP_TITLE, f"Không đọc được file:\n{ex}", parent=dlg)
                return
            if box.get("1.0", "end-1c").strip():
                box.insert("end", "\n")
            box.insert("end", content)

        def add() -> None:
            raw = box.get("1.0", "end-1c").splitlines()
            cookies = [c for c in (extract_cookie(l) for l in raw) if c]
            if not cookies:
                messagebox.showwarning(
                    APP_TITLE, "Không tìm thấy cookie nào (cookie bắt đầu bằng _|WARNING).",
                    parent=dlg)
                return
            add_btn.state(["disabled"])
            info.set(f"Đang kiểm tra {len(cookies)} cookie...")

            def work() -> None:
                added: list[str] = []
                bad: list[str] = []
                for i, c in enumerate(cookies, start=1):
                    self.root.after(0, lambda i=i: info.set(f"Đang kiểm tra {i}/{len(cookies)}..."))
                    try:
                        _, name = get_user(c)
                        added.append(name)
                        self.cookies[name] = c
                    except Exception as ex:  # noqa: BLE001
                        bad.append(f"Dòng {i}: {ex}")

                def done() -> None:
                    if added:
                        save_cookies(self.cookies)
                        self._refresh_accounts(self._selected_names())
                        self._save()
                    msg = f"Đã thêm {len(added)} tài khoản."
                    if bad:
                        msg += f"\n\n{len(bad)} cookie lỗi:\n" + "\n".join(bad[:15])
                    self.status_var.set(f"Đã thêm {len(added)} tài khoản.")
                    if dlg.winfo_exists():
                        dlg.destroy()
                    (messagebox.showwarning if bad else messagebox.showinfo)(APP_TITLE, msg)

                self.root.after(0, done)

            threading.Thread(target=work, daemon=True).start()

        ttk.Button(row, text="Từ file...", command=from_file).pack(side="left")
        ttk.Button(row, text="Hủy", command=dlg.destroy).pack(side="right")
        add_btn = ttk.Button(row, text="Thêm", command=add)
        add_btn.pack(side="right", padx=6)

    def _kill_all(self) -> None:
        if roblox_count() == 0 and not self.busy:
            self.status_var.set("Không có Roblox nào đang chạy.")
            return
        if messagebox.askyesno(APP_TITLE, "Đóng tất cả cửa sổ Roblox?"):
            self.run_stop.set()  # đang mở dở nhiều cửa sổ thì dừng luôn, không mở tiếp
            self.mouse.stop()
            kill_all_roblox()
            self.status_var.set("Đã đóng hết Roblox.")
            if self.multi_var.get():
                self.root.after(1000, lambda: self._toggle_multi(initial=True))

    def _on_close(self) -> None:
        self._save()
        if multi_enabled() and roblox_count() > 0:
            if not messagebox.askyesno(
                    APP_TITLE,
                    "Đóng app sẽ tắt Multi Roblox (các cửa sổ đang mở vẫn chạy, "
                    "nhưng mở thêm sẽ bị chặn). Vẫn đóng?"):
                return
        self.run_stop.set()
        self.mouse.stop()
        if self.mouse.thread is not None:
            self.mouse.thread.join(2)  # để kịp nhả chuột nếu đang bấm dở
        disable_multi_instance()
        self.root.destroy()


# ---------------------------------------------------------------------------
# Theme tối
# ---------------------------------------------------------------------------
C_BG = "#2b2b2b"        # nền cửa sổ
C_PANEL = "#1e1e1e"     # nền danh sách / ô nhập lớn
C_FIELD = "#3a3a3a"     # nền ô nhập
C_BTN = "#1f1f1f"       # nền nút
C_BTN_HOVER = "#383838"
C_BORDER = "#4a4a4a"
C_FG = "#f0f0f0"
C_MUTED = "#9a9a9a"
C_SEL = "#0a7fc4"       # dòng đang chọn
C_OK = "#5fd08a"        # kết quả: dính check v2 & đã qua (xanh lá)
C_INFO = "#5fb0e8"      # kết quả: không dính check v2 (xanh dương)
C_ERR = "#e0776b"       # kết quả: lỗi / chưa qua (đỏ)


def dark_titlebar(win: tk.Misc) -> None:
    """Thanh tiêu đề tối (Windows 10 20H1+ / 11)."""
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        val = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (mới / bản cũ)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
    except Exception:  # noqa: BLE001
        pass


def apply_dark_theme(root: tk.Tk) -> None:
    st = ttk.Style(root)
    st.theme_use("clam")
    font = ("Segoe UI", 9)
    root.configure(bg=C_BG)
    root.option_add("*Font", font)
    # Widget tk thường (Text, menu thả xuống của Spinbox...) cũng theo màu tối.
    for k, v in (("*Background", C_BG), ("*Foreground", C_FG),
                 ("*Text.Background", C_PANEL), ("*Text.Foreground", C_FG),
                 ("*Text.insertBackground", C_FG), ("*Text.selectBackground", C_SEL),
                 ("*Toplevel.Background", C_BG)):
        root.option_add(k, v)

    st.configure(".", background=C_BG, foreground=C_FG, fieldbackground=C_FIELD,
                 bordercolor=C_BORDER, lightcolor=C_BG, darkcolor=C_BG,
                 troughcolor=C_PANEL, selectbackground=C_SEL, selectforeground="#ffffff",
                 insertcolor=C_FG, font=font)
    st.map(".", foreground=[("disabled", "#6a6a6a")])

    st.configure("TButton", background=C_BTN, foreground=C_FG, bordercolor=C_BORDER,
                 lightcolor=C_BTN, darkcolor=C_BTN, padding=(10, 4), relief="flat")
    st.map("TButton",
           background=[("disabled", C_BG), ("pressed", "#454545"), ("active", C_BTN_HOVER)],
           lightcolor=[("active", C_BTN_HOVER)], darkcolor=[("active", C_BTN_HOVER)],
           bordercolor=[("focus", "#6a6a6a")])

    for w in ("TEntry", "TSpinbox"):
        st.configure(w, fieldbackground=C_FIELD, foreground=C_FG, bordercolor=C_BORDER,
                     lightcolor=C_FIELD, darkcolor=C_FIELD, arrowcolor=C_FG,
                     background=C_BTN, insertcolor=C_FG)
        st.map(w, fieldbackground=[("disabled", C_BG)], bordercolor=[("focus", C_SEL)],
               lightcolor=[("focus", C_SEL)])

    st.configure("TCheckbutton", background=C_BG, foreground=C_FG,
                 indicatorbackground=C_FIELD, indicatorforeground="#ffffff")
    st.map("TCheckbutton", background=[("active", C_BG)],
           indicatorbackground=[("selected", C_SEL), ("active", "#4a4a4a")])

    st.configure("Treeview", background=C_PANEL, fieldbackground=C_PANEL, foreground=C_FG,
                 bordercolor=C_BORDER, lightcolor=C_PANEL, darkcolor=C_PANEL, rowheight=22)
    st.map("Treeview", background=[("selected", C_SEL)], foreground=[("selected", "#ffffff")])
    st.configure("Treeview.Heading", background=C_PANEL, foreground=C_FG, relief="flat",
                 bordercolor=C_BORDER, lightcolor=C_PANEL, darkcolor=C_PANEL)
    st.map("Treeview.Heading", background=[("active", C_BTN_HOVER)])

    # Notebook không hiện tab (dùng thanh tab tự vẽ "Tab.Toolbutton" ở trên).
    st.layout("Hidden.TNotebook.Tab", [])
    st.configure("Hidden.TNotebook", background=C_BG, bordercolor=C_BORDER,
                 lightcolor=C_BG, darkcolor=C_BG, tabmargins=(0, 0, 0, 0))
    # Nút tab: chữ giữa, gạch dưới 2px (xanh khi chọn, viền xám khi không chọn).
    st.layout("Tab.Toolbutton", [
        ("Toolbutton.border", {"sticky": "nswe", "children": [
            ("Toolbutton.padding", {"sticky": "nswe", "children": [
                ("Toolbutton.label", {"sticky": "nswe"})]})]})])
    st.configure("Tab.Toolbutton", background=C_PANEL, foreground=C_MUTED, anchor="center",
                 padding=(8, 6), relief="flat", borderwidth=0,
                 bordercolor=C_PANEL, lightcolor=C_PANEL, darkcolor=C_BORDER)
    st.map("Tab.Toolbutton",
           background=[("selected", C_BG), ("active", C_BTN_HOVER)],
           foreground=[("selected", C_FG), ("active", C_FG)],
           relief=[("selected", "flat")],
           darkcolor=[("selected", C_SEL)], lightcolor=[("selected", C_BG)],
           bordercolor=[("selected", C_BG)])

    st.configure("Vertical.TScrollbar", background=C_BTN, troughcolor=C_PANEL,
                 bordercolor=C_PANEL, arrowcolor=C_MUTED, lightcolor=C_BTN, darkcolor=C_BTN)
    st.map("Vertical.TScrollbar", background=[("active", C_BTN_HOVER)])
    st.configure("TCombobox", arrowcolor=C_FG, background=C_BTN, padding=3)
    st.map("TCombobox", fieldbackground=[("readonly", C_FIELD)],
           background=[("active", C_BTN_HOVER)])
    for k, v in (("background", C_FIELD), ("foreground", C_FG),
                 ("selectBackground", C_SEL), ("selectForeground", "#ffffff")):
        root.option_add(f"*TCombobox*Listbox.{k}", v)
    st.configure("TSeparator", background=C_BORDER)
    st.configure("Status.TLabel", background=C_PANEL, foreground=C_MUTED, padding=(8, 3))


def main() -> None:
    # Tọa độ chụp/nhấn giữ/xếp cửa sổ đúng trên màn hình scale 125%/150%.
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass
    root = tk.Tk()
    apply_dark_theme(root)
    App(root)
    dark_titlebar(root)
    root.mainloop()


if __name__ == "__main__":
    main()

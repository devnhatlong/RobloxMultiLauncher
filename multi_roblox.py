"""Multi Roblox Launcher — mở nhiều cửa sổ Roblox Player cùng lúc.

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

APP_TITLE = "Multi Roblox Launcher"
# Auto check v2: canh cửa sổ game bấy nhiêu giây sau khi nó hiện ra để bắt bảng check human.
AUTO_WATCH = 90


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
        self.stop_event = threading.Event()  # dừng các luồng Auto check khi đóng app

        root.title(APP_TITLE)
        root.minsize(620, 360)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        main = ttk.Frame(root, padding=10)
        main.pack(fill="both", expand=True)

        # ===== Bên trái: danh sách tài khoản (chọn 1 hoặc nhiều) =====
        self.cookies = load_cookies()
        left = ttk.Frame(main)
        left.pack(side="left", fill="both", expand=True)

        list_box = ttk.Frame(left)
        list_box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(list_box, columns=("name", "status"), show="headings",
                                 selectmode="extended", height=12)
        self.tree.heading("name", text="Tài khoản")
        self.tree.heading("status", text="Trạng thái")
        self.tree.column("name", width=170, anchor="w")
        self.tree.column("status", width=150, anchor="w")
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
        ttk.Label(left, foreground="gray", text=(
            "Ctrl/Shift + click để chọn nhiều. Không chọn = mở không đăng nhập.")).pack(
            anchor="w", pady=(4, 0))

        # ===== Bên phải: tùy chọn mở =====
        frm = ttk.Frame(main, padding=(14, 0, 0, 0))
        frm.pack(side="left", fill="y")

        self.auto_var = tk.BooleanVar(value=self.settings.get("AutoCheck", "0") == "1")
        ttk.Checkbutton(frm, text="Auto check v2", variable=self.auto_var,
                        command=self._toggle_auto).grid(row=0, column=0, columnspan=2,
                                                        sticky="w", pady=(0, 6))

        ttk.Label(frm, text="Place ID:").grid(row=1, column=0, sticky="w")
        self.place_var = tk.StringVar(value=self.settings.get("PlaceId", ""))
        ttk.Entry(frm, textvariable=self.place_var, width=14).grid(row=1, column=1, sticky="w")
        ttk.Label(frm, text="trống = mở app", foreground="gray").grid(
            row=2, column=1, sticky="w")

        ttk.Separator(frm).grid(row=3, column=0, columnspan=2, sticky="we", pady=8)

        # --- Multi ---
        self.multi_var = tk.BooleanVar(value=self.settings.get("Multiple", "1") == "1")
        ttk.Checkbutton(frm, text="Multi Roblox", variable=self.multi_var,
                        command=self._toggle_multi).grid(row=4, column=0, columnspan=2, sticky="w")

        ttk.Label(frm, text="Số cửa sổ:").grid(row=5, column=0, sticky="w", pady=(8, 0))
        self.count_var = tk.IntVar(value=self._int_setting("Count", 2))
        self.count_spin = ttk.Spinbox(frm, from_=1, to=50, width=6, textvariable=self.count_var)
        self.count_spin.grid(row=5, column=1, sticky="w", pady=(8, 0))
        self.count_hint = ttk.Label(frm, foreground="gray")
        self.count_hint.grid(row=6, column=0, columnspan=2, sticky="w")

        ttk.Label(frm, text="Delay (giây):").grid(row=7, column=0, sticky="w", pady=(6, 0))
        self.delay_var = tk.IntVar(value=self._int_setting("Delay", 3))
        ttk.Spinbox(frm, from_=0, to=60, width=6, textvariable=self.delay_var).grid(
            row=7, column=1, sticky="w", pady=(6, 0))

        self.play_btn = ttk.Button(frm, text="▶ Mở Roblox", command=self._play)
        self.play_btn.grid(row=8, column=0, columnspan=2, sticky="we", pady=(14, 0), ipady=4)
        ttk.Button(frm, text="Đóng hết Roblox", command=self._kill_all).grid(
            row=9, column=0, columnspan=2, sticky="we", pady=(6, 0))

        # status bar phải pack trước khi main chiếm hết chỗ -> đặt bằng before=
        self.status_var = tk.StringVar(value="Sẵn sàng.")
        ttk.Label(root, textvariable=self.status_var, relief="sunken", anchor="w",
                  padding=(6, 2)).pack(fill="x", side="bottom", before=main)

        self._refresh_accounts([s for s in self.settings.get("Selected", "").split(",") if s])
        self._toggle_multi(initial=True)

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
        self.settings["AutoCheck"] = "1" if self.auto_var.get() else "0"
        self.settings["Selected"] = ",".join(self._selected_names())
        self.settings["PlaceId"] = self.place_var.get().strip()
        try:
            self.settings["Count"] = str(int(self.count_var.get()))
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

    # ---- actions ----------------------------------------------------------
    def _play(self) -> None:
        if self.busy:
            return
        multi = self.multi_var.get()
        try:
            n = int(self.count_var.get()) if multi else 1
            delay = max(0, int(self.delay_var.get()))
        except (tk.TclError, ValueError):
            messagebox.showwarning(APP_TITLE, "Số cửa sổ / delay phải là số.")
            return
        if n < 1:
            messagebox.showwarning(APP_TITLE, "Số cửa sổ phải >= 1.")
            return
        place_id = self.place_var.get().strip()
        if place_id and not place_id.isdigit():
            messagebox.showwarning(APP_TITLE, "Place ID phải là số.")
            return
        self._save()

        # Danh sách cửa sổ cần mở: (tên tài khoản | None, cookie | None)
        selected = self._selected_names()
        auto = self.auto_var.get()
        if auto:
            if hc is None:
                messagebox.showerror(APP_TITLE, "Auto check v2 cần cài thêm thư viện:\n\n"
                                     f"pip install pillow winocr\n\n({HC_ERROR})")
                return
            if not selected or not place_id:
                messagebox.showwarning(APP_TITLE, "Auto check v2: chọn tài khoản và nhập Place ID.")
                return
        if selected:
            jobs = [(name, self.cookies[name]) for name in selected]  # mỗi acc 1 cửa sổ
        else:
            jobs = [(None, None)] * n  # không chọn acc -> N cửa sổ không đăng nhập
        if not multi and len(jobs) > 1:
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
        self.play_btn.state(["disabled"])

        def work() -> None:
            ok = 0
            try:
                errors: list[str] = []
                for i, (name, cookie) in enumerate(jobs, start=1):
                    tag = f"[{i}/{n}{' ' + name if name else ''}] "
                    try:
                        uri = None
                        if cookie:
                            self._set_row_status(name, "Đang lấy ticket...")
                            self._set_status(tag + "Đang lấy auth ticket...")
                            uri = build_launch_uri(get_auth_ticket(cookie), place_id)
                        self._set_status(tag + "Đang mở Roblox...")
                        before = set(hc.roblox_windows()) if auto else set()
                        proc = open_window(exe, multi, uri)
                        ok += 1
                        if name:
                            self._set_row_status(name, "Đã mở " + time.strftime("%H:%M:%S"))
                        if auto and name:
                            threading.Thread(target=self._auto_check,
                                             args=(name, before, proc.pid), daemon=True).start()
                    except Exception as ex:  # noqa: BLE001
                        errors.append(f"{name or i}: {ex}")
                        self._set_status(tag + f"lỗi: {ex}")
                        if name:
                            self._set_row_status(name, f"Lỗi: {ex}")
                        continue  # lỗi thì không cần chờ delay
                    if i < n and delay:
                        time.sleep(delay)
                self._set_status(f"Đã mở {ok}/{n} cửa sổ Roblox."
                                 + (" Giữ app này mở để multi hoạt động." if multi else ""))
                if errors:
                    msg = "\n".join(errors[:15])
                    self.root.after(0, lambda: messagebox.showwarning(
                        APP_TITLE, f"Có {len(errors)} cửa sổ lỗi:\n\n{msg}"))
            finally:
                self.busy = False
                self.root.after(0, lambda: self.play_btn.state(["!disabled"]))

        threading.Thread(target=work, daemon=True).start()

    # ---- Auto check v2 ----------------------------------------------------
    def _toggle_auto(self) -> None:
        if self.auto_var.get() and hc is None:
            self.auto_var.set(False)
            messagebox.showerror(APP_TITLE, "Auto check v2 cần cài thêm thư viện:\n\n"
                                 f"pip install pillow winocr\n\n({HC_ERROR})")
            return
        self.status_var.set("Auto check v2: " + ("BẬT — chọn acc + nhập Place ID rồi Mở Roblox."
                                                 if self.auto_var.get() else "TẮT."))
        self._save()

    def _auto_check(self, name: str, before: set[int], pid: int) -> None:
        """Chờ cửa sổ game của `name` hiện ra rồi canh AUTO_WATCH giây: có bảng check
        human ('Press and hold' / 'Nhấn và giữ') thì tự nhấn giữ để qua."""
        def log(msg: str) -> None:
            self._set_row_status(name, msg)
            self._set_status(f"[{name}] {msg}")

        stop = self.stop_event
        log("Chờ cửa sổ game...")
        hwnd = hc.wait_new_window(before, pid, stop=stop)
        if not hwnd:
            if not stop.is_set():
                log("Không thấy cửa sổ game")
            return
        log("Đang vào game, canh check human...")
        deadline = time.time() + AUTO_WATCH
        passed: bool | None = None  # None = không gặp check
        while time.time() < deadline and not stop.is_set():
            if not hc.user32.IsWindow(hwnd):
                log("Cửa sổ đã đóng")
                return
            try:
                found = hc.detect(hwnd)
            except Exception as ex:  # noqa: BLE001
                log(f"Lỗi OCR: {ex}")
                return
            if found:
                log("Có check human → tự nhấn giữ")
                passed = hc.wait_human_check(hwnd, log, stop=stop)
                if not passed:
                    break
                deadline = time.time() + 20  # canh thêm chút phòng bảng hiện lại
                continue
            time.sleep(2)
        if stop.is_set():
            return
        if passed is False:
            log("Check chưa qua ✗ (nhấn giữ thủ công)")
        elif passed:
            log("Đã qua check ✓ " + time.strftime("%H:%M:%S"))
        else:
            log("Vào game, không có check ✓")

    # ---- cookie accounts --------------------------------------------------
    def _selected_names(self) -> list[str]:
        """Tài khoản đang chọn, theo thứ tự trong danh sách."""
        sel = set(self.tree.selection())
        return [iid for iid in self.tree.get_children() if iid in sel]

    def _refresh_accounts(self, select: list[str] | None = None) -> None:
        old_status = {iid: self.tree.set(iid, "status") for iid in self.tree.get_children()}
        self.tree.delete(*self.tree.get_children())
        for name in self.cookies:
            self.tree.insert("", "end", iid=name, values=(name, old_status.get(name, "")))
        keep = [n for n in (select or []) if n in self.cookies]
        self.tree.selection_set(keep)
        self._update_count_state()

    def _set_row_status(self, name: str, text: str) -> None:
        def apply() -> None:
            if self.tree.exists(name):
                self.tree.set(name, "status", text)
        self.root.after(0, apply)

    def _select_all(self) -> None:
        self.tree.selection_set(self.tree.get_children())

    def _select_none(self) -> None:
        self.tree.selection_remove(self.tree.selection())

    def _on_selection_change(self) -> None:
        self._update_count_state()
        self._save()

    def _update_count_state(self) -> None:
        """Chọn tài khoản -> mỗi acc 1 cửa sổ, ô Số cửa sổ không dùng."""
        k = len(self.tree.selection())
        if k:
            self.count_spin.state(["disabled"])
            self.count_hint.config(text=f"→ {k} acc đã chọn (1 cửa sổ/acc)")
        else:
            self.count_spin.state(["!disabled" if self.multi_var.get() else "disabled"])
            self.count_hint.config(text="→ không đăng nhập")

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

        ttk.Label(dlg, padding=(10, 8, 10, 2), text=(
            "Dán cookie, mỗi dòng 1 cookie. Nhận các dạng: cookie, user:cookie, "
            "user:pass:cookie.")).pack(anchor="w")
        box = tk.Text(dlg, width=80, height=10, wrap="none")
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
        if roblox_count() == 0:
            self.status_var.set("Không có Roblox nào đang chạy.")
            return
        if messagebox.askyesno(APP_TITLE, "Đóng tất cả cửa sổ Roblox?"):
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
        self.stop_event.set()
        disable_multi_instance()
        self.root.destroy()


def main() -> None:
    if hc is not None:
        hc.enable_dpi_awareness()  # tọa độ chụp/nhấn giữ đúng trên màn hình scale 125%/150%
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

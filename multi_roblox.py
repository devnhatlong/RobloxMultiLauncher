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
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

APP_TITLE = "Multi Roblox Launcher"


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


def open_window(exe: str, multi: bool) -> subprocess.Popen:
    """Mở 1 cửa sổ Roblox Player (giống shortcut "Roblox Player" ở Start menu)."""
    if multi:
        clear_active_window(exe)
    return subprocess.Popen([exe], cwd=os.path.dirname(exe))


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.busy = False

        root.title(APP_TITLE)
        root.resizable(False, False)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        frm = ttk.Frame(root, padding=12)
        frm.pack(fill="both", expand=True)

        self.multi_var = tk.BooleanVar(value=self.settings.get("Multiple", "1") == "1")
        ttk.Checkbutton(frm, text="Multi Roblox", variable=self.multi_var,
                        command=self._toggle_multi).grid(row=0, column=0, columnspan=2, sticky="w")

        ttk.Label(frm, text="Số cửa sổ:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.count_var = tk.IntVar(value=self._int_setting("Count", 2))
        self.count_spin = ttk.Spinbox(frm, from_=1, to=50, width=6, textvariable=self.count_var)
        self.count_spin.grid(row=1, column=1, sticky="w", pady=(8, 0))

        ttk.Label(frm, text="Delay (giây):").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.delay_var = tk.IntVar(value=self._int_setting("Delay", 3))
        ttk.Spinbox(frm, from_=0, to=60, width=6, textvariable=self.delay_var).grid(
            row=2, column=1, sticky="w", pady=(6, 0))

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=2, pady=(12, 0), sticky="we")
        self.play_btn = ttk.Button(btns, text="▶ Mở Roblox", command=self._play)
        self.play_btn.pack(side="left")
        ttk.Button(btns, text="Đóng hết Roblox", command=self._kill_all).pack(side="left", padx=6)

        self.status_var = tk.StringVar(value="Sẵn sàng.")
        ttk.Label(root, textvariable=self.status_var, relief="sunken", anchor="w",
                  padding=(6, 2)).pack(fill="x", side="bottom")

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
        try:
            self.settings["Count"] = str(int(self.count_var.get()))
            self.settings["Delay"] = str(int(self.delay_var.get()))
        except (tk.TclError, ValueError):
            pass
        save_settings(self.settings)

    # ---- multi toggle -----------------------------------------------------
    def _toggle_multi(self, initial: bool = False) -> None:
        if self.multi_var.get():
            self.count_spin.state(["!disabled"])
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
            self.count_spin.state(["disabled"])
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
        self._save()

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
                for i in range(1, n + 1):
                    self._set_status(f"Đang mở cửa sổ {i}/{n}...")
                    try:
                        open_window(exe, multi)
                        ok += 1
                    except Exception as ex:  # noqa: BLE001
                        self._set_status(f"Cửa sổ {i}/{n} lỗi: {ex}")
                    if i < n and delay:
                        time.sleep(delay)
                self._set_status(f"Đã mở {ok}/{n} cửa sổ Roblox."
                                 + (" Giữ app này mở để multi hoạt động." if multi else ""))
            finally:
                self.busy = False
                self.root.after(0, lambda: self.play_btn.state(["!disabled"]))

        threading.Thread(target=work, daemon=True).start()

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
        disable_multi_instance()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()

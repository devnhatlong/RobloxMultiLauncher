"""Test: mỗi chuột cắm vào máy có 1 con trỏ riêng (điều khiển bằng tay).

  python two_mice_test.py          chạy thử (tự thoát sau 2 phút)
  python two_mice_test.py --list   chỉ liệt kê chuột
  ESC = thoát, trả chuột về bình thường

Raw Input cho biết chuột nào di chuyển; hook chặn chuột thật kéo con trỏ chính; bấm trái
thì chạm ảo tại con trỏ của chuột đó. Windows chỉ có 1 luồng input nên 2 chuột bấm cùng lúc
sẽ được xử lý lần lượt. Trong lúc chạy, touchpad / bảng vẽ / chuột của máy ảo có thể không
dùng được (chỉ hỗ trợ chuột thường). Chưa hỗ trợ kéo giữ, chuột phải, con lăn.
"""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes as w

RUN_SECONDS = 120
TAP_EXPIRE = 0.6  # bấm nhanh hơn tốc độ xử lý thì bỏ lần bấm đã cũ, không bấm trễ sai chỗ
TAP_GAP = 0.12  # nghỉ giữa 2 lần chạm, sát quá thì lần sau bị lạc sang cửa sổ trước
COLORS = ("#ff4d4d", "#3da5ff", "#4ddb7a", "#ffc83d")

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, w.WPARAM, w.LPARAM)


class RAWINPUTDEVICELIST(ctypes.Structure):
    _fields_ = [("hDevice", w.HANDLE), ("dwType", w.DWORD)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("page", w.USHORT), ("usage", w.USHORT), ("flags", w.DWORD), ("hwnd", w.HWND)]


class RAWMOUSEINPUT(ctypes.Structure):  # RAWINPUTHEADER + RAWMOUSE
    _fields_ = [("dwType", w.DWORD), ("dwSize", w.DWORD), ("hDevice", w.HANDLE),
                ("wParam", w.WPARAM), ("usFlags", w.USHORT), ("_pad", w.USHORT),
                ("buttonFlags", w.USHORT), ("buttonData", w.USHORT), ("rawButtons", w.ULONG),
                ("dx", w.LONG), ("dy", w.LONG), ("extra", w.ULONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", w.POINT), ("mouseData", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ctypes.c_size_t)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", WNDPROC), ("a", ctypes.c_int), ("b", ctypes.c_int),
                ("inst", w.HINSTANCE), ("icon", w.HANDLE), ("cursor", w.HANDLE),
                ("brush", w.HANDLE), ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


class POINTER_INFO(ctypes.Structure):
    _fields_ = [("type", w.UINT), ("id", w.UINT), ("frame", w.UINT), ("flags", w.UINT),
                ("dev", w.HANDLE), ("hwnd", w.HWND), ("pt", w.POINT), ("hm", w.POINT),
                ("ptRaw", w.POINT), ("hmRaw", w.POINT), ("time", w.DWORD), ("hist", w.UINT),
                ("data", ctypes.c_int), ("keys", w.DWORD), ("perf", ctypes.c_uint64),
                ("btn", ctypes.c_int)]


class POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [("p", POINTER_INFO), ("touchFlags", w.UINT), ("mask", w.UINT), ("rc", w.RECT),
                ("rcRaw", w.RECT), ("orientation", w.UINT), ("pressure", w.UINT)]


u32.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u32.DefWindowProcW.restype = LRESULT
u32.CallNextHookEx.argtypes = [w.HANDLE, ctypes.c_int, w.WPARAM, w.LPARAM]
u32.CallNextHookEx.restype = LRESULT
u32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD]
u32.SetWindowsHookExW.restype = w.HANDLE
u32.UnhookWindowsHookEx.argtypes = [w.HANDLE]
u32.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4 + [
    w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
u32.CreateWindowExW.restype = w.HWND
u32.GetRawInputData.argtypes = [w.LPARAM, w.UINT, w.LPVOID, ctypes.POINTER(w.UINT), w.UINT]
u32.GetRawInputDeviceInfoW.argtypes = [w.HANDLE, w.UINT, w.LPVOID, ctypes.POINTER(w.UINT)]
u32.InjectTouchInput.argtypes = [w.UINT, ctypes.POINTER(POINTER_TOUCH_INFO)]
u32.GetAncestor.argtypes = [w.HWND, w.UINT]
u32.GetAncestor.restype = w.HWND
u32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
u32.SetWindowLongW.argtypes = [w.HWND, ctypes.c_int, w.LONG]
k32.GetModuleHandleW.argtypes = [w.LPCWSTR]
k32.GetModuleHandleW.restype = w.HMODULE


def list_mice() -> list[tuple[int, str]]:
    n = w.UINT()
    size = ctypes.sizeof(RAWINPUTDEVICELIST)
    u32.GetRawInputDeviceList(None, ctypes.byref(n), size)
    devs = (RAWINPUTDEVICELIST * n.value)()
    u32.GetRawInputDeviceList(devs, ctypes.byref(n), size)
    out = []
    for d in devs:
        if d.dwType == 0:  # RIM_TYPEMOUSE
            ln = w.UINT(512)
            buf = ctypes.create_unicode_buffer(512)
            u32.GetRawInputDeviceInfoW(d.hDevice, 0x20000007, buf, ctypes.byref(ln))
            out.append((d.hDevice, buf.value))
    return out


def tap(x: int, y: int) -> bool:
    ok = True
    for flags in [0x10006] + [0x20006] * 4 + [0x40000]:  # chạm, giữ ~80ms, nhả
        c = POINTER_TOUCH_INFO()
        c.p.type, c.p.flags, c.p.pt = 2, flags, w.POINT(x, y)
        c.mask, c.orientation, c.pressure = 7, 90, 32000
        c.rc = w.RECT(x - 2, y - 2, x + 2, y + 2)
        ok = bool(u32.InjectTouchInput(1, ctypes.byref(c))) and ok
        time.sleep(0.02)
    return ok


class TwoMice:
    def __init__(self, block: bool = True) -> None:
        self.block = block
        self.lock = threading.Lock()
        self.pos: dict[int, list[float]] = {}  # hDevice -> vị trí con trỏ riêng
        self.taps: "queue.Queue[tuple[int, int, int, float] | None]" = queue.Queue()
        self.done: list[tuple[int, int, int, bool]] = []
        self.expired = 0
        self.end = float("inf")  # quá giờ này hook tự thôi chặn chuột, kể cả khi giao diện hỏng
        self.touch_ok = False
        self.ready = threading.Event()
        self.hook_ok = self.raw_ok = False
        self.tid = 0
        self.vx, self.vy, self.vw, self.vh = (u32.GetSystemMetrics(i) for i in (76, 77, 78, 79))

    # ---- input ------------------------------------------------------------
    def on_mouse(self, dev: int, dx: int, dy: int, buttons: int) -> None:
        with self.lock:
            p = self.pos.get(dev)
            if p is None:
                pt = w.POINT()
                u32.GetCursorPos(ctypes.byref(pt))
                p = self.pos[dev] = [pt.x + 60 * len(self.pos), pt.y]
            p[0] = min(max(p[0] + dx, self.vx), self.vx + self.vw - 1)
            p[1] = min(max(p[1] + dy, self.vy), self.vy + self.vh - 1)
            if buttons & 0x1:  # nhấn chuột trái
                self.taps.put((dev, int(p[0]), int(p[1]), time.monotonic()))

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg == 0x00FF:  # WM_INPUT
            r = RAWMOUSEINPUT()
            size = w.UINT(ctypes.sizeof(r))
            got = u32.GetRawInputData(lp, 0x10000003, ctypes.byref(r), ctypes.byref(size), 24)
            # hDevice = 0 là input giả lập; usFlags & 1 là tọa độ tuyệt đối (không phải chuột).
            if 0 < got < 0xFFFFFFFF and r.dwType == 0 and r.hDevice and not r.usFlags & 1:
                self.on_mouse(r.hDevice, r.dx, r.dy, r.buttonFlags)
        return u32.DefWindowProcW(hwnd, msg, wp, lp)

    def _hook(self, code, wp, lp):
        if code >= 0 and time.monotonic() < self.end:
            info = ctypes.cast(lp, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            injected = info.flags & 1 or (info.extra & 0xFFFFFF00) == 0xFF515700  # từ chạm ảo
            if not injected:
                return 1
        return u32.CallNextHookEx(None, code, wp, lp)

    def input_thread(self) -> None:
        self.tid = k32.GetCurrentThreadId()
        inst = k32.GetModuleHandleW(None)
        self._wp, self._hp = WNDPROC(self._wndproc), HOOKPROC(self._hook)
        cls = WNDCLASSW(proc=self._wp, inst=inst, name="TwoMiceTest")
        u32.RegisterClassW(ctypes.byref(cls))
        hwnd = u32.CreateWindowExW(0, "TwoMiceTest", "", 0, 0, 0, 0, 0, w.HWND(-3), None, inst, None)
        rid = RAWINPUTDEVICE(1, 2, 0x100, hwnd)  # chuột, RIDEV_INPUTSINK (nhận cả khi chạy nền)
        self.raw_ok = bool(u32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid)))
        hook = None
        if self.block and self.raw_ok:
            hook = u32.SetWindowsHookExW(14, self._hp, inst, 0)  # WH_MOUSE_LL
            self.hook_ok = bool(hook)
        self.ready.set()
        msg = w.MSG()
        try:
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if hook:
                u32.UnhookWindowsHookEx(hook)

    def tap_thread(self) -> None:
        self.touch_ok = bool(u32.InitializeTouchInjection(1, 3))  # 3 = không vẽ vòng tròn chạm
        if not self.touch_ok:
            print("LỖI: Windows không cho giả lập cảm ứng, bấm sẽ không ăn.")
        while (t := self.taps.get()) is not None:
            if time.monotonic() - t[3] > TAP_EXPIRE:
                self.expired += 1
                continue
            self.done.append((*t[:3], tap(t[1], t[2])))
            time.sleep(TAP_GAP)

    # ---- giao diện --------------------------------------------------------
    def run(self, seconds: float = RUN_SECONDS, on_ready=None) -> None:
        end = self.end = time.monotonic() + seconds
        threading.Thread(target=self.input_thread, daemon=True).start()
        threading.Thread(target=self.tap_thread, daemon=True).start()
        if not self.ready.wait(5) or not self.raw_ok or (self.block and not self.hook_ok):
            print("LỖI: không đọc được chuột riêng hoặc không chặn được chuột chính, dừng lại.")
            self._shutdown()
            return
        root = tk.Tk()
        root.withdraw()
        shown: dict[int, tk.Toplevel] = {}

        def make(color: str, n: int) -> tk.Toplevel:
            t = tk.Toplevel(root)
            t.overrideredirect(True)
            t.attributes("-topmost", True, "-transparentcolor", "#010101")
            c = tk.Canvas(t, width=44, height=32, bg="#010101", highlightthickness=0)
            c.pack()
            c.create_polygon(0, 0, 0, 22, 6, 17, 15, 17, fill=color, outline="white")
            c.create_text(30, 22, text=f"#{n}", fill=color, font=("Segoe UI", 11, "bold"))
            t.update_idletasks()
            h = u32.GetAncestor(t.winfo_id(), 2)
            # TRANSPARENT | TOOLWINDOW | NOACTIVATE: bấm xuyên qua, không cướp focus
            u32.SetWindowLongW(h, -20, u32.GetWindowLongW(h, -20) | 0x20 | 0x80 | 0x8000000)
            return t

        def tick() -> None:
            try:
                step()
            except BaseException:
                root.quit()  # lỗi hay Ctrl+C đều phải thoát để trả chuột
                raise

        def step() -> None:
            if u32.GetAsyncKeyState(0x1B) & 0x8000 or time.monotonic() > end:
                root.quit()
                return
            with self.lock:
                items = [(d, int(p[0]), int(p[1])) for d, p in self.pos.items()]
            for i, (d, x, y) in enumerate(items):
                if d not in shown:
                    shown[d] = make(COLORS[i % len(COLORS)], i + 1)
                    print(f"Con trỏ #{i + 1}: nhận chuột mới")
                shown[d].geometry(f"+{x + 2}+{y + 2}")  # lệch 2px để không che điểm bấm
            root.after(10, tick)

        tick()
        if on_ready:
            on_ready(root)
        try:
            root.mainloop()
        finally:
            self._shutdown()
            root.destroy()

    def _shutdown(self) -> None:
        self.end = 0.0
        if self.tid:
            u32.PostThreadMessageW(self.tid, 0x0012, 0, 0)  # WM_QUIT -> gỡ hook
        self.taps.put(None)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    mice = list_mice()
    print(f"Windows thấy {len(mice)} thiết bị chuột:")
    for i, (_, name) in enumerate(mice, 1):
        print(f"  {i}. {name}")
    if "--list" in sys.argv:
        return
    print("\nDi từng chuột để hiện con trỏ riêng. Bấm trái để bấm. ESC = thoát (tự thoát sau 2 phút).")
    app = TwoMice()
    app.run()
    print(f"Đã thoát. Số con trỏ: {len(app.pos)}, bấm được: {sum(d[3] for d in app.done)}, "
          f"lỗi: {sum(not d[3] for d in app.done)}, bỏ vì bấm quá nhanh: {app.expired}, "
          f"chặn chuột chính: {'được' if app.hook_ok else 'KHÔNG'}")


if __name__ == "__main__":
    main()

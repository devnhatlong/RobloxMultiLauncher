"""Tab "AU_REG": nút Play mở đủ số cửa sổ Roblox không đăng nhập rồi tự bấm chuột.
Mỗi cửa sổ có chữ cần bấm + nhịp bấm riêng.

App chụp cửa sổ, OCR tìm chữ rồi bấm chuột thật vào đó. Roblox bỏ qua click gửi ngầm
(PostMessage) nên phải dùng chuột thật.

Mỗi cửa sổ có 1 luồng riêng: tự chụp, tự chờ chữ hiện ra, tự tính nhịp. Cửa sổ load chậm hay
bị treo không làm chậm cửa sổ khác. Chỉ lúc bấm mới xếp hàng, vì Windows có 1 con trỏ.

  F8  = lấy chữ dưới con trỏ, lưu cho cửa sổ đó
  F10 = Play / dừng
"""
from __future__ import annotations

import ctypes
import json
import re
import threading
import time
import tkinter as tk
from ctypes import wintypes
from difflib import SequenceMatcher
from tkinter import ttk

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
_u32.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]

# 1 từ: (chữ, x0, y0, x1, y1). 1 cụm = các từ sát nhau trên cùng dòng (1 nút / 1 nhãn).
Word = tuple[str, float, float, float, float]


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
            words.append((wd["text"], r["x"] / scale, r["y"] / scale,
                          (r["x"] + r["width"]) / scale, (r["y"] + r["height"]) / scale))
        groups += split_groups(words)
    return groups


def group_text(group: list[Word]) -> str:
    return " ".join(w[0] for w in group)


def _box(words: list[Word]) -> tuple[float, float, float, float]:
    return (min(w[1] for w in words), min(w[2] for w in words),
            max(w[3] for w in words), max(w[4] for w in words))


def _similar(s: str, t: str) -> float:
    """Độ giống của 2 chữ đã _norm, 0 = coi là chữ khác. OCR hay sai 1-2 ký tự nên cho gần
    đúng, nhưng khác số ("Buy 100"/"Buy 500") hay thêm bớt từ 2 ký tự ở đầu/cuối
    ("Equip"/"Unequip") là nút khác."""
    if re.sub(r"\D", "", s) != re.sub(r"\D", "", t):
        return 0.0
    if (s in t or t in s) and abs(len(s) - len(t)) >= 2:
        return 0.0
    ratio = SequenceMatcher(None, s, t).ratio()
    return ratio if ratio >= 0.8 else 0.0


def find_target(groups: list[list[Word]], target: str, size: tuple[int, int],
                hint: list[float] | None = None) -> tuple[int, int] | None:
    """Tâm của chữ `target`, hoặc None. Ưu tiên: đúng nguyên cụm > nằm trong cụm > gần đúng.
    Có nhiều chỗ giống nhau thì lấy chỗ gần `hint` (vị trí tỉ lệ lúc F8) nhất, không có hint
    thì lấy chỗ trên cùng."""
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
    """Cụm chữ dưới (hoặc sát) điểm (x, y): (chữ, tâm x, tâm y). Con trỏ thường nằm trên
    nút chứ không đúng vào chữ: cho lệch nhiều theo chiều ngang (nút rộng hơn chữ, tối đa
    40% bề rộng cửa sổ `width`), ít theo chiều dọc."""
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
    """Cửa sổ có đang trả lời không. Phải hỏi trước khi chụp / đổi focus vì các lệnh đó sẽ
    kẹt theo cửa sổ treo (IsHungAppWindow phải 5s sau mới biết)."""
    out = ctypes.c_size_t()
    # WM_NULL, SMTO_BLOCK | SMTO_ABORTIFHUNG, tối đa 0,3s
    return bool(_u32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x3, 300, ctypes.byref(out)))


def to_front(hwnd: int) -> bool:
    fg = _u32.GetForegroundWindow()
    if fg == hwnd:
        return True
    if not responsive(hwnd):
        return False
    if not fg or responsive(fg):
        return hc.bring_to_front(hwnd)
    # Cửa sổ đang ở trước bị treo: bring_to_front gắn vào luồng của nó sẽ kẹt.
    hc._tap_alt()
    _u32.SetForegroundWindow(hwnd)
    for _ in range(10):
        if _u32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.05)
    return False


def _on_top_at(hwnd: int, x: int, y: int) -> tuple[bool, int, int]:
    """(cửa sổ có đang lộ ra tại điểm client (x, y) không, tọa độ màn hình của điểm đó)."""
    pt = wintypes.POINT(x, y)
    _u32.ClientToScreen(hwnd, ctypes.byref(pt))
    return _u32.GetAncestor(_u32.WindowFromPoint(pt), 2) == hwnd, pt.x, pt.y


def click_at(hwnd: int, x: int, y: int, stop: threading.Event, fast: bool) -> bool:
    """Đưa cửa sổ lên trước rồi bấm tại (x, y). False = không bấm vì cửa sổ không lên
    trước được, bị cửa sổ khác che ngay chỗ đó (tránh bấm nhầm app khác), hoặc vừa F10.
    fast: khoảng 0,27s mỗi lần thay vì 0,7s."""
    # (chờ sau khi đổi cửa sổ, số bước đi chuột, giây mỗi bước, chờ trước khi nhấn, giữ, nghỉ)
    focus, steps, step, hover, hold, rest = ((0.05, 4, 0.01, 0.06, 0.06, 0.03) if fast else
                                             (0.2, 6, 0.015, 0.15, 0.12, 0.08))
    with hc.MOUSE_LOCK:
        if stop.is_set() or not to_front(hwnd):
            return False
        time.sleep(focus)
        _, sx, sy = _on_top_at(hwnd, x, y)
        for i in range(steps, -1, -1):  # phải có chuyển động thật thì Roblox mới nhận click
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
    """Hàng đợi con trỏ chuột chung của các cửa sổ. Khi không còn ai chờ thì trả con trỏ và
    cửa sổ đang dùng về như trước."""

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


# ---------------------------------------------------------------- tab
class MouseTab:
    """`app` là App của multi_roblox. Cấu hình lưu theo số cửa sổ (#1, #2...) vì hwnd đổi
    mỗi lần mở lại Roblox."""

    def __init__(self, app, left_parent: tk.Misc, tabs: ttk.Notebook, colors: dict[str, str],
                 error: str) -> None:
        self.app = app
        self.slots = self._load(app.settings.get("MouseSlots", ""))
        self.win_slot: dict[int, int] = {}  # hwnd -> số cửa sổ
        self.status: dict[int, tuple[str, str]] = {}  # hwnd -> (chữ, tag); luồng phụ ghi
        self.message: str | None = None  # luồng phụ gửi cho thanh trạng thái
        self.scan_result: list[str] | None = None
        self.reload_slot: int | None = None  # F8 vừa lưu -> nạp lại ô nhập
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.reading = False
        self.keys_down: set[int] = set()
        self.next_refresh = 0.0
        self.spots: dict[int, tuple[int, int]] = {}  # hwnd -> điểm bấm (client), luồng phụ ghi
        self.cursors: dict[int, CursorOverlay] = {}  # số cửa sổ -> con trỏ màu
        self.fast = app.settings.get("MouseFast", "1") == "1"  # luồng phụ đọc

        # --- bên trái: danh sách cửa sổ ---
        self.left = ttk.Frame(left_parent)
        box = ttk.Frame(self.left)
        box.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(box, columns=("win", "text", "every", "status"),
                                 show="headings", selectmode="extended", height=12)
        for col, name, width in (("win", "Cửa sổ", 58), ("text", "Chữ cần bấm", 120),
                                 ("every", "Nhịp", 45), ("status", "Trạng thái", 150)):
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
            "Để trống chữ = không bấm cửa sổ đó. Lúc chạy, chuột bị chiếm mỗi khi bấm; "
            "F10 để dừng." if hc else
            f"Cần cài: pip install pillow winocr\n({error})")).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.fast_var = tk.BooleanVar(value=self.fast)
        ttk.Checkbutton(t, text="Bấm nhanh", variable=self.fast_var,
                        command=self._on_fast).grid(row=7, column=0, columnspan=2, sticky="w",
                                                     pady=(8, 0))
        self.run_btn = ttk.Button(t, text=PLAY_TEXT, command=self.toggle)
        self.run_btn.grid(row=8, column=0, columnspan=2, sticky="we", pady=(12, 0), ipady=4)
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
                slots[int(k)] = {"text": str(v.get("text", "")),
                                 "every": max(1, int(v.get("every", DEFAULT_EVERY))),
                                 "hint": [float(hint[0]), float(hint[1])] if ok else None}
        except (ValueError, TypeError, AttributeError):
            pass
        return slots

    def dump(self) -> str:
        return json.dumps({str(k): v for k, v in sorted(self.slots.items())}, ensure_ascii=False)

    def _set_slot(self, slot: int, text: str, every: int, hint: list[float] | None) -> None:
        # Thay cả dict (không sửa tại chỗ) vì luồng bấm đang đọc song song.
        self.slots = {**self.slots, slot: {"text": text, "every": every, "hint": hint}}

    def _on_fast(self) -> None:
        self.fast = self.fast_var.get()
        self.app._save()

    def _draw_cursors(self) -> None:
        """Con trỏ màu của mỗi cửa sổ, chỉ hiện lúc đang chạy và chỗ đó không bị che."""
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
            if h not in slots:  # cửa sổ mới nhận số trống nhỏ nhất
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
            text = cfg.get("text", "")
            note, tag = self.status.get(int(iid), ("", ""))
            if self.running and text and _u32.IsHungAppWindow(int(iid)):
                note, tag = "Đang treo, chờ...", "err"  # luồng của nó có thể đang kẹt
            values = (f"#{slot}", text or "—", f"{cfg['every']}s" if text else "", note)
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
        if self.app.blank_running:  # đang mở cửa sổ -> dừng, không mở tiếp
            self.app.run_stop.set()
            self.run_btn.state(["disabled"])
            self.app.status_var.set("Đang dừng mở cửa sổ...")
            return
        if self.app.busy:
            self.app.status_var.set("Đang mở Roblox / Auto check, chờ xong rồi bấm Play.")
            return
        self.app._play(auto=False, blank=True)  # mở đủ cửa sổ xong sẽ gọi start()

    def start(self) -> None:
        """Chạy chuột trên các cửa sổ đang mở."""
        if self.running:
            return
        if hc is None:
            self.app.status_var.set("Đã mở cửa sổ. Muốn tự bấm: pip install pillow winocr")
            return
        self._refresh()

        def ready() -> bool:
            return any(self.slots.get(s, {}).get("text") for s in self.win_slot.values())
        if not ready() and self.text_var.get().strip():
            self._store(True)  # mới nhập chữ mà chưa bấm lưu -> dùng cho tất cả
            if not ready():
                return  # _store đã báo lỗi
        if not ready():
            self.app.status_var.set("Cửa sổ đã mở, chưa có chữ cần bấm. Dùng F8 hoặc nhập chữ rồi Play lại.")
            return
        self.status, self.spots = {}, {}
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(self.stop_event,), daemon=True)
        self.thread.start()
        self.run_btn.config(text="⏹ Dừng (F10)")
        self.app.status_var.set("Chuột đang chạy. F10 để dừng.")

    def stop(self) -> None:
        self.stop_event.set()

    def _run(self, stop: threading.Event) -> None:
        """Luồng quản lý: mỗi cửa sổ 1 luồng riêng, cửa sổ mở thêm lúc đang chạy cũng được nhận."""
        workers: dict[int, threading.Thread] = {}
        count: dict[int, int] = {}
        clicks = ClickQueue()
        try:
            while not stop.is_set():
                for hwnd in list(self.win_slot):
                    if hwnd not in workers or not workers[hwnd].is_alive():
                        workers[hwnd] = threading.Thread(
                            target=self._window_loop, args=(hwnd, stop, clicks, count), daemon=True)
                        workers[hwnd].start()
                stop.wait(0.5)
        finally:
            end = time.monotonic() + 2  # cửa sổ treo có thể giữ luồng của nó, không chờ mãi
            for t in workers.values():
                t.join(max(0.0, end - time.monotonic()))
            self.message = f"Đã dừng chuột ({sum(count.values())} lần bấm)."

    def _window_loop(self, hwnd: int, stop: threading.Event, clicks: ClickQueue,
                     count: dict[int, int]) -> None:
        """Vòng lặp của riêng 1 cửa sổ. Nhịp tính từ lần bấm gần nhất; chưa thấy chữ thì chờ và
        xem lại liên tục, hiện ra là bấm."""
        clicked = ("", 0.0)  # (chữ, lúc bấm gần nhất)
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
                    # Thu nhỏ thì không chụp được: hiện lại (không giành focus), vòng sau tìm chữ.
                    _u32.ShowWindowAsync(hwnd, 4)  # SW_SHOWNOACTIVATE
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
                    # Trong lúc xếp hàng màn hình có thể đã đổi, hoặc cửa sổ vừa treo: không
                    # được giữ con trỏ để chờ nó vì các cửa sổ khác đang đợi.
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

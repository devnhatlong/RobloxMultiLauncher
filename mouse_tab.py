"""Tab "Chuột": mỗi cửa sổ Roblox có chữ cần bấm + nhịp bấm riêng.

App chụp cửa sổ, OCR tìm chữ rồi bấm chuột thật vào đó. Roblox bỏ qua click gửi ngầm
(PostMessage) nên chuột phải đi lần lượt từng cửa sổ; bấm xong mỗi vòng thì trả lại chỗ cũ.

  F8  = lấy chữ dưới con trỏ, lưu cho cửa sổ đó
  F10 = chạy / dừng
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

try:
    import human_check as hc
except Exception:  # noqa: BLE001  (thiếu pillow -> tab bị khóa)
    hc = None

VK_F8, VK_F10 = 0x77, 0x79
POLL_MS = 40
REFRESH_SECONDS = 1.0
DEFAULT_EVERY = 5

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_u32.GetAsyncKeyState.restype = ctypes.c_short
_u32.WindowFromPoint.argtypes = [wintypes.POINT]
_u32.WindowFromPoint.restype = wintypes.HWND
_u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_u32.GetAncestor.restype = wintypes.HWND
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_u32.IsWindow.argtypes = [wintypes.HWND]
_u32.IsIconic.argtypes = [wintypes.HWND]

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


# ---------------------------------------------------------------- bấm chuột thật
def click_at(hwnd: int, x: int, y: int, stop: threading.Event) -> bool:
    """Đưa cửa sổ lên trước rồi bấm tại (x, y). False = không bấm vì cửa sổ không lên
    trước được, bị cửa sổ khác che ngay chỗ đó (tránh bấm nhầm app khác), hoặc vừa F10."""
    with hc.MOUSE_LOCK:
        if stop.is_set() or not hc.bring_to_front(hwnd):
            return False
        sx, sy = hc._move_and_focus_hold(hwnd, (x, y))
        top = _u32.GetAncestor(_u32.WindowFromPoint(wintypes.POINT(sx, sy)), 2)
        if stop.is_set() or top != hwnd or _u32.GetForegroundWindow() != hwnd:
            return False
        hc._send_mouse(hc.MOUSEEVENTF_LEFTDOWN)
        try:
            time.sleep(0.12)
        finally:
            hc._send_mouse(hc.MOUSEEVENTF_LEFTUP)
        time.sleep(0.08)
        return True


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
        tabs.add(t, text="Chuột")
        ttk.Label(t, text="Chữ cần bấm:").grid(row=0, column=0, columnspan=2, sticky="w")
        self.text_var = tk.StringVar()
        self.text_box = ttk.Combobox(t, textvariable=self.text_var, width=18)
        self.text_box.grid(row=1, column=0, sticky="we", pady=(2, 0))
        self.scan_btn = ttk.Button(t, text="Quét chữ", command=self._scan, width=9)
        self.scan_btn.grid(row=1, column=1, padx=(4, 0), pady=(2, 0))
        row = ttk.Frame(t)
        row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(row, text="Bấm mỗi (giây):").pack(side="left")
        self.every_var = tk.StringVar(value=str(DEFAULT_EVERY))
        ttk.Spinbox(row, from_=1, to=3600, width=6, textvariable=self.every_var).pack(
            side="left", padx=(8, 0))
        row = ttk.Frame(t)
        row.grid(row=3, column=0, columnspan=2, sticky="we", pady=(8, 0))
        row.columnconfigure((0, 1), weight=1, uniform="b")
        ttk.Button(row, text="Lưu cửa sổ chọn", command=lambda: self._store(False)).grid(
            row=0, column=0, sticky="we", padx=(0, 4))
        ttk.Button(row, text="Áp dụng tất cả", command=lambda: self._store(True)).grid(
            row=0, column=1, sticky="we")
        ttk.Label(t, foreground=colors["muted"], wraplength=270, justify="left", text=(
            "Để trống chữ = không bấm cửa sổ đó. Lúc chạy, chuột bị chiếm mỗi khi bấm; "
            "F10 để dừng." if hc else
            f"Cần cài: pip install pillow winocr\n({error})")).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.run_btn = ttk.Button(t, text="▶ Bắt đầu (F10)", command=self.toggle)
        self.run_btn.grid(row=5, column=0, columnspan=2, sticky="we", pady=(12, 0), ipady=4)
        t.columnconfigure(0, weight=1)
        if hc is None:
            self.run_btn.state(["disabled"])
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
            hc.bring_to_front(int(iid))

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
            visible = self.app.tab_var.get() == 3
            f8, f10 = self._pressed(VK_F8), self._pressed(VK_F10)
            if hc and (visible or self.running):
                if f10:
                    self.toggle()
                if f8:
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
                self.run_btn.config(text="▶ Bắt đầu (F10)")
                self.run_btn.state(["!disabled"])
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
        if self.app.busy:
            self.app.status_var.set("Đang mở Roblox / Auto check, chờ xong rồi chạy chuột.")
            return
        self._refresh()
        if not any(self.slots.get(s, {}).get("text") for s in self.win_slot.values()):
            self.app.status_var.set("Chưa cửa sổ nào có chữ cần bấm. Dùng F8 hoặc nhập rồi lưu.")
            return
        self.status = {}
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(self.stop_event,), daemon=True)
        self.thread.start()
        self.run_btn.config(text="⏹ Dừng (F10)")
        self.app.status_var.set("Chuột đang chạy. F10 để dừng.")

    def stop(self) -> None:
        self.stop_event.set()

    def _run(self, stop: threading.Event) -> None:
        last: dict[int, tuple[str, float]] = {}  # hwnd -> (chữ, lúc thử gần nhất)
        count: dict[int, int] = {}
        try:
            while not stop.is_set():
                back = None  # (con trỏ, cửa sổ đang dùng) trước vòng bấm này
                for hwnd, slot in sorted(self.win_slot.items(), key=lambda kv: kv[1]):
                    if stop.is_set():
                        break
                    cfg = self.slots.get(slot)
                    if not cfg or not cfg["text"]:
                        continue
                    text, at = last.get(hwnd, ("", 0.0))
                    if text == cfg["text"] and time.monotonic() < at + cfg["every"]:
                        continue
                    last[hwnd] = (cfg["text"], time.monotonic())
                    try:
                        if not _u32.IsWindow(hwnd):
                            continue
                        if _u32.IsIconic(hwnd):
                            self.status[hwnd] = ("Đang thu nhỏ, bỏ qua", "err")
                            continue
                        img = hc.capture_window(hwnd)
                        pos = find_target(read_groups(img), cfg["text"], img.size, cfg["hint"])
                        if stop.is_set():
                            break
                        if pos is None:
                            self.status[hwnd] = ("Không thấy chữ", "err")
                            continue
                        if back is None:
                            pt = wintypes.POINT()
                            _u32.GetCursorPos(ctypes.byref(pt))
                            back = (pt.x, pt.y, _u32.GetForegroundWindow())
                        if click_at(hwnd, *pos, stop):
                            count[hwnd] = count.get(hwnd, 0) + 1
                            self.status[hwnd] = (
                                f"Bấm {count[hwnd]} lần {time.strftime('%H:%M:%S')}", "ok")
                        elif not stop.is_set():
                            self.status[hwnd] = ("Bị che / không lên trước được", "err")
                    except Exception as ex:  # noqa: BLE001
                        self.status[hwnd] = (f"Lỗi: {ex}", "err")
                if back:
                    if back[2] and _u32.IsWindow(back[2]):
                        hc.bring_to_front(back[2])
                    _u32.SetCursorPos(back[0], back[1])
                stop.wait(0.1)
        finally:
            self.message = f"Đã dừng chuột ({sum(count.values())} lần bấm)."

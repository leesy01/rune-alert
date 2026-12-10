"""'화면 공유' 창: 감시할 창(또는 모니터)을 미리보기와 함께 고른다.

- 기본 공유: 창을 직접 본다 (다른 창에 가려져도 됨, Windows 그래픽 캡처)
- 호환 공유: 고른 모니터에 보이는 그대로 본다 (기본 공유가 안 될 때)
"""

import ctypes
import ctypes.wintypes as wt
import threading

import customtkinter as ctk
import numpy as np
from PIL import Image

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
shell32 = ctypes.windll.shell32

MODES = {"기본 공유": "wgc", "호환 공유": "screen"}
MODE_HELP = {
    "wgc": "게임 창을 직접 봐요. 다른 창에 가려져도 괜찮아요.",
    "screen": "고른 모니터에 보이는 그대로 봐요. 기본 공유가 안 될 때 써 보세요 (메이플을 가리면 안 돼요).",
}


class _BIH(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]


def _dc_to_array(hdc, bmp, w, h):
    bih = _BIH(ctypes.sizeof(_BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(hdc, bmp, 0, h, buf, ctypes.byref(bih), 0)
    return np.frombuffer(buf, np.uint8).reshape(h, w, 4).copy()


def window_icon(hwnd, exe_path=None, size=20):
    """창(앱)의 아이콘을 PIL RGBA 로. 없으면 None."""
    hicon = user32.SendMessageW(hwnd, 0x7F, 2, 0) or user32.SendMessageW(hwnd, 0x7F, 0, 0) \
        or user32.SendMessageW(hwnd, 0x7F, 1, 0)                         # WM_GETICON
    if not hicon:
        get = getattr(user32, "GetClassLongPtrW", user32.GetClassLongW)
        get.restype = ctypes.c_void_p
        hicon = get(hwnd, -34) or get(hwnd, -14)                         # GCLP_HICONSM / GCLP_HICON
    if not hicon and exe_path:
        large = wt.HICON()
        if shell32.ExtractIconExW(exe_path, 0, ctypes.byref(large), None, 1):
            hicon = large.value
    if not hicon:
        return None
    px = 32
    hdc_screen = user32.GetDC(0)
    hdc = gdi32.CreateCompatibleDC(hdc_screen)
    bmp = gdi32.CreateCompatibleBitmap(hdc_screen, px, px)
    old = gdi32.SelectObject(hdc, bmp)
    user32.DrawIconEx(hdc, 0, 0, ctypes.c_void_p(hicon), px, px, 0, None, 3)
    arr = _dc_to_array(hdc, bmp, px, px)
    gdi32.SelectObject(hdc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(hdc)
    user32.ReleaseDC(0, hdc_screen)
    if arr[..., 3].max() == 0:          # 알파 정보가 없는 옛날 아이콘
        arr[..., 3] = np.where(arr[..., :3].max(axis=2) > 0, 255, 0)
    rgba = arr[..., [2, 1, 0, 3]]
    return Image.fromarray(rgba, "RGBA").resize((size, size), Image.LANCZOS)


def window_thumbnail(hwnd):
    """PrintWindow 로 창 전체 그림을 받는다 (가려져 있어도 됨). 게임처럼 막혀 있으면 None."""
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w < 50 or h < 50:
        return None
    hdc_win = user32.GetWindowDC(hwnd)
    hdc = gdi32.CreateCompatibleDC(hdc_win)
    bmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
    old = gdi32.SelectObject(hdc, bmp)
    ok = user32.PrintWindow(hwnd, hdc, 2)                                # PW_RENDERFULLCONTENT
    arr = _dc_to_array(hdc, bmp, w, h) if ok else None
    gdi32.SelectObject(hdc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(hdc)
    user32.ReleaseDC(hwnd, hdc_win)
    if arr is None or arr[..., :3].max() < 10:
        return None
    return Image.fromarray(arr[..., [2, 1, 0]])


def _circle(color, check):
    from PIL import ImageDraw
    im = Image.new("RGBA", (56, 56), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((2, 2, 53, 53), fill=color)
    if check:
        d.line((16, 29, 25, 38, 41, 19), fill="white", width=6, joint="curve")
    return ctk.CTkImage(light_image=im, size=(26, 26))


def fit(img, w, h):
    """비율을 지키며 w x h 안에 맞추고 남는 곳은 어두운 배경."""
    bg = Image.new("RGB", (w, h), (46, 39, 49))
    if img is None:
        return bg
    im = img.copy()
    im.thumbnail((w, h), Image.LANCZOS)
    bg.paste(im, ((w - im.width) // 2, (h - im.height) // 2))
    return bg


class ShareDialog(ctk.CTkToplevel):
    """결과: self.result = (대상 dict, 방식 'wgc'|'screen', 기억하기 bool) 또는 None."""

    def __init__(self, master, colors, font_name, sources, current, mode, remember,
                 maple_frame=None, is_maple=lambda s: False, maple_monitor=None):
        super().__init__(master, fg_color=colors["bg"])
        self.C, self.FONT = colors, font_name
        self.sources = sources
        self.result = None
        self.selected = None
        self.marks = []          # (source 인덱스, 표시 버튼)
        self.title("화면 공유")
        self.resizable(False, False)
        self.transient(master)
        C = colors
        f = lambda size, bold=False: ctk.CTkFont(font_name, size, "bold" if bold else "normal")
        self.f = f

        # --- 머리말
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=22, pady=(18, 8))
        ctk.CTkLabel(head, text="화면 공유", font=f(16, True), text_color=C["text"]).pack(side="left")

        self.mode_btn = ctk.CTkSegmentedButton(
            self, values=list(MODES), font=f(12), height=32, corner_radius=16,
            selected_color=C["accent"], selected_hover_color=C["accent_hover"],
            unselected_color=C["field"], unselected_hover_color=C["accent_soft"],
            fg_color=C["field"], text_color=C["text"], command=self.on_mode)
        self.mode_btn.set(next(k for k, v in MODES.items() if v == mode))
        self.mode_btn.pack(anchor="w", padx=22)
        self.mode_help = ctk.CTkLabel(self, text=MODE_HELP[mode], font=f(11), text_color=C["sub"])
        self.mode_help.pack(anchor="w", padx=24, pady=(4, 10))

        self.maple_idx = next((i for i, s in enumerate(sources) if is_maple(s)), None)
        self.maple_frame = maple_frame
        self.maple_monitor = maple_monitor
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        self.body.pack(fill="x")
        self.picked = {"wgc": None, "screen": None}     # 방식마다 고른 것
        if current is not None:
            self.picked["screen" if sources[current]["kind"] == "monitor" else "wgc"] = current
        self.mode = mode

        # --- 아래
        foot = ctk.CTkFrame(self, fg_color="transparent")
        foot.pack(fill="x", padx=22, pady=16)
        self.remember = ctk.CTkCheckBox(foot, text="이 설정 기억하기", font=f(12), text_color=C["text"],
                                        fg_color=C["accent"], hover_color=C["accent_hover"],
                                        border_color=C["gray"], checkbox_width=20, checkbox_height=20)
        if remember:
            self.remember.select()
        self.remember.pack(side="left")
        ctk.CTkButton(foot, text="공유", width=78, height=36, corner_radius=18, font=f(13, True),
                      fg_color=C["accent"], hover_color=C["accent_hover"], command=self.ok).pack(side="right")
        ctk.CTkButton(foot, text="취소", width=60, height=36, corner_radius=18, font=f(12),
                      fg_color="transparent", hover_color=C["accent_soft"], text_color=C["sub"],
                      command=self.cancel).pack(side="right", padx=6)

        self.build_list()
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda e: self.cancel())
        self.after(50, self._place)
        icon = __import__("pathlib").Path(__file__).with_name("icon.ico")
        if icon.exists():
            self.after(300, lambda: self.iconbitmap(str(icon)))

    # ---- 목록 (기본 공유 = 창, 호환 공유 = 모니터)
    def build_list(self):
        C, f, sources = self.C, self.f, self.sources
        for w in self.body.winfo_children():
            w.destroy()
        self.marks, self.thumb_jobs = [], []
        if self.mode == "screen":
            self._build_monitors()
        else:
            self._build_windows()
        pick = self.picked[self.mode]
        if pick is None:
            mons = [i for i, s in enumerate(sources) if s["kind"] == "monitor"]
            if self.mode == "screen":
                pick = next((i for i in mons if sources[i]["index"] == self.maple_monitor), mons[0] if mons else None)
            else:
                pick = self.maple_idx if self.maple_idx is not None else \
                    next((i for i, s in enumerate(sources) if s["kind"] == "window"), None)
        self.select(pick)
        threading.Thread(target=self._load_thumbs, args=(list(self.thumb_jobs),), daemon=True).start()

    def _build_windows(self):
        C, f, sources, body = self.C, self.f, self.sources, self.body
        ctk.CTkLabel(body, text="공유할 창을 골라주세요", font=f(17, True),
                     text_color=C["text"]).pack(anchor="w", padx=22, pady=(4, 10))
        maple_idx = self.maple_idx
        if maple_idx is not None:
            s = sources[maple_idx]
            card = ctk.CTkFrame(body, fg_color=C["card"], corner_radius=16, border_width=1,
                                border_color=C["line"])
            card.pack(fill="x", padx=22, pady=(0, 12))
            thumb = ctk.CTkLabel(card, text="", width=220, height=124)
            thumb.pack(side="left", padx=12, pady=12)
            self.thumb_jobs.append((thumb, s, (220, 124), self.maple_frame))
            mid = ctk.CTkFrame(card, fg_color="transparent")
            mid.pack(side="left", fill="x", expand=True, padx=4)
            line = ctk.CTkFrame(mid, fg_color="transparent")
            line.pack(anchor="w")
            self._icon_label(line, s, 22).pack(side="left", padx=(0, 6))
            ctk.CTkLabel(line, text="MapleStory", font=f(15, True), text_color=C["text"]).pack(side="left")
            ctk.CTkLabel(line, text=" 메이플 ", font=f(10, True), text_color="#FFFFFF", fg_color=C["accent"],
                         corner_radius=8, height=20).pack(side="left", padx=8)
            ctk.CTkLabel(mid, text=s.get("exe", ""), font=f(10), text_color=C["sub"]).pack(anchor="w", pady=(2, 0))
            self._mark(card, maple_idx).pack(side="right", padx=16)
            self._clickable(card, maple_idx)

        ctk.CTkLabel(body, text="다른 창", font=f(12, True), text_color=C["text"]).pack(anchor="w", padx=22, pady=(2, 6))
        lst = ctk.CTkScrollableFrame(body, fg_color=C["card"], corner_radius=16, border_width=1,
                                     border_color=C["line"], width=430, height=210,
                                     scrollbar_button_color=C["accent_soft"],
                                     scrollbar_button_hover_color=C["accent"])
        lst.pack(fill="x", padx=22)
        for i, s in enumerate(sources):
            if i == maple_idx or s["kind"] != "window":
                continue
            row = ctk.CTkFrame(lst, fg_color="transparent", corner_radius=12)
            row.pack(fill="x", pady=2)
            thumb = ctk.CTkLabel(row, text="", width=96, height=54)
            thumb.pack(side="left", padx=(6, 10), pady=6)
            self.thumb_jobs.append((thumb, s, (96, 54), None))
            self._icon_label(row, s, 18).pack(side="left", padx=(0, 6))
            title = s["title"] if len(s["title"]) <= 24 else s["title"][:23] + "…"
            if s.get("minimized"):
                title += " (최소화됨)"
            names = ctk.CTkFrame(row, fg_color="transparent")
            names.pack(side="left")
            ctk.CTkLabel(names, text=title, font=f(12, True), text_color=C["text"], height=18).pack(anchor="w")
            ctk.CTkLabel(names, text=s.get("exe", ""), font=f(10), text_color=C["sub"], height=14).pack(anchor="w")
            self._mark(row, i).pack(side="right", padx=10)
            self._clickable(row, i)

    def _build_monitors(self):
        C, f, sources, body = self.C, self.f, self.sources, self.body
        ctk.CTkLabel(body, text="공유할 모니터를 골라주세요", font=f(17, True),
                     text_color=C["text"]).pack(anchor="w", padx=22, pady=(4, 10))
        mons = [(i, s) for i, s in enumerate(sources) if s["kind"] == "monitor"]
        for i, s in mons:
            card = ctk.CTkFrame(body, fg_color=C["card"], corner_radius=16, border_width=1,
                                border_color=C["line"])
            card.pack(fill="x", padx=22, pady=(0, 10))
            thumb = ctk.CTkLabel(card, text="", width=220, height=124)
            thumb.pack(side="left", padx=12, pady=12)
            self.thumb_jobs.append((thumb, s, (220, 124), None))
            mid = ctk.CTkFrame(card, fg_color="transparent")
            mid.pack(side="left", fill="x", expand=True, padx=4)
            line = ctk.CTkFrame(mid, fg_color="transparent")
            line.pack(anchor="w")
            ctk.CTkLabel(line, text=f"모니터 {s['index']}", font=f(15, True), text_color=C["text"]).pack(side="left")
            if s["index"] == self.maple_monitor:
                ctk.CTkLabel(line, text=" 메이플 있음 ", font=f(10, True), text_color="#FFFFFF",
                             fg_color=C["accent"], corner_radius=8, height=20).pack(side="left", padx=8)
            sub = s.get("size", "") + (" · 주 모니터" if s.get("primary") else "")
            ctk.CTkLabel(mid, text=sub, font=f(10), text_color=C["sub"]).pack(anchor="w", pady=(2, 0))
            self._mark(card, i).pack(side="right", padx=16)
            self._clickable(card, i)
        if len(mons) == 1:
            ctk.CTkLabel(body, text="모니터가 하나만 연결돼 있어요.", font=f(11),
                         text_color=C["sub"]).pack(anchor="w", padx=24)

    # ---- 꾸밈
    def _icon_label(self, parent, s, size):
        img = None
        if s["kind"] == "window":
            try:
                img = window_icon(s["hwnd"], s.get("path"), size)
            except Exception:
                img = None
        if img is None:
            return ctk.CTkLabel(parent, text="▣", width=size, font=self.f(12), text_color=self.C["sub"])
        return ctk.CTkLabel(parent, text="", image=ctk.CTkImage(light_image=img, size=(size, size)))

    def _mark(self, parent, idx):
        if not hasattr(self, "_dots"):
            self._dots = (_circle(self.C["line"], False), _circle(self.C["accent"], True))
        b = ctk.CTkLabel(parent, text="", image=self._dots[0], width=28, height=28)
        b.bind("<Button-1>", lambda e: self.select(idx))
        self.marks.append((idx, b))
        return b

    def _clickable(self, widget, idx):
        def bind_all(w):
            if not isinstance(w, ctk.CTkButton):
                w.bind("<Button-1>", lambda e: self.select(idx), add="+")
            for ch in w.winfo_children():
                bind_all(ch)
        self.after(10, lambda: bind_all(widget))

    def select(self, idx):
        self.selected = idx
        self.picked[self.mode] = idx
        for i, b in self.marks:
            on = i == idx
            b.configure(image=self._dots[1] if on else self._dots[0])

    def on_mode(self, label):
        self.mode = MODES[label]
        self.mode_help.configure(text=MODE_HELP[self.mode])
        self.build_list()
        self.after(10, self._recenter)

    def _recenter(self):
        self.update_idletasks()
        m = self.master
        x = m.winfo_rootx() + (m.winfo_width() - self.winfo_width()) // 2
        y = m.winfo_rooty() + max(0, (m.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{max(0, x)}+{max(0, y)}")

    def _place(self):
        self.update_idletasks()
        m = self.master
        x = m.winfo_rootx() + (m.winfo_width() - self.winfo_width()) // 2
        y = m.winfo_rooty() + max(0, (m.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.lift()
        self.focus_force()
        self.grab_set()

    def _load_thumbs(self, jobs):
        import mss
        for label, s, (w, h), special in jobs:
            img = None
            try:
                if special is not None:
                    img = special()
                elif s["kind"] == "window" and not s.get("minimized"):
                    img = window_thumbnail(s["hwnd"])
                elif s["kind"] == "monitor":
                    with mss.MSS() as sct:
                        mon = sct.monitors[s["index"]]
                        shot = np.array(sct.grab(mon))[:, :, [2, 1, 0]]
                    img = Image.fromarray(shot)
            except Exception:
                img = None
            pic = fit(img, w * 2, h * 2)
            def show(l=label, p=pic, ww=w, hh=h):
                if l.winfo_exists():                 # 방식을 바꿔 목록이 다시 그려졌으면 건너뜀
                    l.configure(image=ctk.CTkImage(light_image=p, size=(ww, hh)))
            try:
                self.after(0, show)
            except Exception:
                return

    # ---- 결과
    def ok(self):
        if self.selected is None:
            return
        self.result = (self.sources[self.selected], self.mode, bool(self.remember.get()))
        self.destroy()

    def cancel(self):
        self.result = None
        self.destroy()

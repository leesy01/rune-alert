"""게임 위에 떠 있는 작은 창. 큰 창(web/)과 같은 글꼴·색·시간 막대를 쓰지만, 게임 중 내내 떠 있으므로
웹 엔진 없이 그림 한 장(PIL)으로 그린다. 보이는 것이 바뀔 때만 다시 그린다.

paint(view, k) 는 화면과 상관없는 순수 함수라 따로 시험할 수 있다."""
import ctypes
import tkinter as tk
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageTk

WEB = Path(__file__).resolve().parent / "web"
W = 236                                 # 배율 1 일 때의 폭
BG, LINE, TRACK = "#12141C", "#2A2F3E", "#2C3140"
TEXT, SOFT, SUB, DIM = "#F4F6FB", "#CCD2E0", "#A4ABBE", "#7D859A"
GOLD, INK, VIOLET = "#FFCE38", "#1B1503", "#C4B0FF"
SS = 3                                  # 도형은 3배로 그려 줄인다 (모서리가 매끈하게)
AXIS = 900                              # 막대 전체 = 15분 (큰 창과 같은 축)


@lru_cache(64)
def font(size, weight):
    f = ImageFont.truetype(str(WEB / "Pretendard.woff2"), size)
    f.set_variation_by_axes([weight])
    return f


@lru_cache(64)
def icon(name, size, dim=False):
    im = Image.open(WEB / "img" / f"i_{name}.png").convert("RGBA").resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size * SS, size * SS), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size * SS - 1, size * SS - 1), size * SS // 8, fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)
    a = im.getchannel("A")
    alpha = Image.composite(a, Image.new("L", a.size, 0), mask)
    im.putalpha(alpha.point(lambda v: int(v * 0.45)) if dim else alpha)
    return im


def clock(s):
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


def _rgb(c):
    return tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def _mix(a, b, t):
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(_rgb(a), _rgb(b)))


@lru_cache(128)
def gradient(w, h, a, b, fade):
    """(색이 a 에서 b 로 바뀌는 막대 그림, 둥근 끝 모양)"""
    strip = Image.new("RGB", (w, 1))
    for i in range(w):
        t = i / max(1, w - 1)
        c = _mix(a, b, t)
        strip.putpixel((i, 0), _rgb(_mix(c, BG, (t - .6) / .4) if fade and t > .6 else c))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), h // 2, fill=255)
    return strip.resize((w, h)), mask


class Canvas:
    """도형은 큰 그림에, 글자·아이콘은 마지막에 제 크기로 얹는다."""

    def __init__(self, k, h):
        self.k, self.h, self.top = k, h, []
        self.big = Image.new("RGB", (round(W * k) * SS, round(h * k) * SS), BG)
        self.d = ImageDraw.Draw(self.big)

    def box(self, x, y, w, h, fill, r=0):
        k = self.k * SS
        if w > 0 and h > 0:
            self.d.rounded_rectangle((x * k, y * k, (x + w) * k - 1, (y + h) * k - 1), r * k, fill=fill)

    def bar(self, x, y, w, h, a, b=None, fade=False):
        """왼쪽 a 에서 오른쪽 b 로 바뀌는 둥근 막대. fade: 끝이 흐려짐 (10분 이상)."""
        k = self.k * SS
        pw, ph = max(round(h * k), round(w * k)), round(h * k)
        strip, mask = gradient(pw, ph, a, b or a, fade)
        self.big.paste(strip, (round(x * k), round(y * k)), mask)

    def text(self, x, y, s, size, weight, fill, anchor="lm"):
        self.top.append(("t", x, y, s, size, weight, fill, anchor))

    def icon(self, x, y, name, size, dim=False):
        self.top.append(("i", x, y, name, size, dim))

    def done(self):
        im = self.big.resize((round(W * self.k), round(self.h * self.k)), Image.BOX)
        d, k = ImageDraw.Draw(im), self.k
        for op in self.top:
            if op[0] == "t":
                _, x, y, s, size, weight, fill, anchor = op
                d.text((x * k, y * k), s, font=font(max(8, round(size * k)), weight), fill=fill, anchor=anchor)
            else:
                _, x, y, name, size, dim = op
                ic = icon(name, max(8, round(size * k)), dim)
                im.paste(ic, (round(x * k), round(y * k)), ic)
        return im


BUTTONS = (("used", "방금 룬 풀었어요"), ("watch", ""), ("close", "작은 창 닫기"))


def _buttons(c, v, ink, chip):
    """마우스를 올렸을 때만 보이는 단추 셋 [(이름, x, y, 폭, 높이)]."""
    spots = []
    for i, (name, _) in enumerate(BUTTONS):
        x, y, s = W - 10 - 28 * (3 - i), 9, 24
        hot = v["over"] == name
        c.box(x, y, s, s, _mix(chip, ink, .25) if hot else chip, 6)
        m, k = x + s / 2, c.k * SS
        line = lambda *p: c.d.line([q * k for q in p], fill=ink, width=round(1.8 * k), joint="curve")
        cy = y + s / 2
        if name == "used":
            line(m - 5, cy, m - 1.5, cy + 4, m + 5, cy - 4)
        elif name == "close":
            line(m - 4, cy - 4, m + 4, cy + 4)
            line(m + 4, cy - 4, m - 4, cy + 4)
        elif v["running"]:
            c.box(m - 4.5, cy - 5, 3, 10, ink, .8)
            c.box(m + 1.5, cy - 5, 3, 10, ink, .8)
        else:
            c.d.polygon([q * k for q in (m - 3.5, cy - 5.5, m - 3.5, cy + 5.5, m + 5.5, cy)], fill=ink)
        spots.append((name, x, y, s, s))
    return spots


def paint(v, k=1.0):
    """작은 창 그림 한 장과 단추 자리. v: view() 가 만든 값."""
    rows, foot = v["rows"], v["today"]
    h = 42 + 16 + (len(rows) * 28 + 12 if rows else 0) + 34 + (33 if foot else 0)
    c = Canvas(k, h)
    # --- 룬
    on = v["rune"] == "on"
    flash = on and v["flash"]
    back = (_mix(GOLD, "#FFFFFF", .35) if flash else GOLD) if on else BG
    ink = INK if on else TEXT
    c.box(0, 0, W, 58, back)
    c.icon(10, 12, "rune", 34, v["rune"] in ("idle", "off"))
    tip = next((t or ("잠깐 쉬기" if v["running"] else "다시 감시하기") for n, t in BUTTONS if n == v["over"]), None)
    if on:
        c.text(53, 22, "룬 떴어요", 20, 850, ink)
        c.text(53, 42, tip or v["sub"], 12, 650, ink)
    else:
        big = v["big"]
        c.text(53, 18, tip or v["sub"], 12, 550, SUB)
        c.text(53, 37, big, 21 if big[:1].isdigit() else 17, 780, TEXT if v["rune"] not in ("idle", "off") else SUB)
    spots = _buttons(c, v, ink, _mix(back, ink, .14)) if v["hover"] else []
    if not on:
        c.box(0, 56, W, 2, TRACK)
        if v["left"]:
            c.bar(0, 56, W * min(1, v["left"] / AXIS), 2, "#6C7794")
    y = 58
    # --- 버프: 큰 창과 같은 15분 막대
    if rows:
        y += 6
        for r in rows:
            hot, live = r["hot"], r["live"]
            if hot:
                c.box(5, y + 1, W - 10, 26, _mix(GOLD, "#FFFFFF", .35) if v["flash"] else GOLD, 6)
            c.icon(10, y + 4, r["icon"], 20, not live)
            col = INK if hot else TEXT if live and r["text"][:1].isdigit() else SOFT if live else DIM
            if hot:
                c.text(38, y + 14.5, f"{r['name']} 곧 끝나요", 12.5, 720, INK)
            elif live:
                c.box(38, y + 12.5, 122, 4, TRACK, 2)
                if r["secs"] is None:
                    c.bar(38, y + 12.5, 122, 4, "#3C8DFF", "#9CEBFF", fade=True)
                else:
                    a, b = (GOLD, GOLD) if r["secs"] <= 60 else ("#3C8DFF", "#9CEBFF")
                    c.bar(38, y + 12.5, 122 * min(1, r["secs"] / AXIS), 4, a, b)
            else:
                c.text(38, y + 14.5, r["name"], 12.5, 600, DIM)
            num = r["text"][:1].isdigit() and live and ":" in r["text"]
            c.text(W - 12, y + 14.5, r["text"], 15 if num or hot else 12, 780 if num or hot else 600, GOLD if live and not hot and r["secs"] is not None and r["secs"] <= 60 else col, "rm")
            y += 28
        y += 6
        c.box(0, y - .5, W, 1, LINE)
    # --- 축복의 룬
    n, known = v["bless"], v["chance"] is not None
    c.text(12, y + 17.5, "축복", 12.5, 600, SUB)
    for i in range(7):
        c.box(44 + i * 17, y + 14, 14, 6, _mix("#8F7BFF", VIOLET, i / 6) if known and i < n else TRACK, 1.5)
    txt = "모름" if not known else f"{4 - n}번 뒤" if v["chance"] == 0 else "다음 룬!" if v["chance"] == 100 else f"{v['chance']}%"
    c.text(W - 12, y + 17.5, txt, 14 if known else 12, 750 if known else 600, VIOLET if known else DIM, "rm")
    y += 34
    # --- 오늘
    if foot:
        c.box(0, y - .5, W, 1, LINE)
        c.text(12, y + 17, "오늘", 12.5, 600, SUB)
        c.text(42, y + 17, foot[0], 14, 720, TEXT)
        c.text(W - 12, y + 17, foot[1], 14, 720, VIOLET, "rm")
        wd = font(max(8, round(14 * k)), 720).getlength(foot[1]) / k
        c.text(W - 17 - wd, y + 17, "조각", 12.5, 600, SUB, "rm")
    edge = GOLD if on or any(r["hot"] for r in rows) else "#3A4156"
    c.d.rounded_rectangle((0, 0, c.big.width - 1, c.big.height - 1), 8 * SS, outline=edge, width=round((2 if edge == GOLD else 1) * k * SS))
    return c.done(), spots


SHORT = {"booster": "부스터", "potion": "비약", "union": "유니온", "extra": "야누스"}


def view(rune, rows, today, running, state, show_today):
    """큰 창이 쓰는 값(dashboard 의 rune_state · row_state)에서 작은 창에 보일 것만."""
    off = not rows[0]["on"]
    v = {"running": running, "left": 0, "bless": rune["bless"] or 0, "chance": rune["chance"], "flash": False, "hover": False, "over": None}
    if not running:
        v.update(rune="idle", sub="룬 알리미", big="쉬는 중")
    elif off:
        v.update(rune="off", sub="룬 알림", big="꺼짐")
    elif rune["on"]:
        ago = f"{rune['ago']}초 전" if rune["ago"] < 60 else f"{rune['ago'] // 60}분 전"
        v.update(rune="on", big="", sub=" · ".join(x for x in (rune["place"] and "지도 " + rune["place"], ago) if x))
    elif rune["left"]:
        v.update(rune="wait", sub="다음 룬까지", big=clock(rune["left"]), left=rune["left"])
    elif state == "search":
        v.update(rune="wait", sub="미니맵이 안 보여요", big="찾는 중")
    else:
        v.update(rune="wait", sub="곧 떠요", big="룬 기다리는 중")
    out = []
    for r in rows:
        if r["key"] not in SHORT or not r["on"]:
            continue
        live = running and r.get("active", False)
        secs = r["secs"] if live else None
        hot = live and secs is not None and secs <= r["before"]
        text = f"{secs}초" if hot else "10분 이상" if live and secs is None else clock(secs) if live else "안 쓰는 중" if running else "–"
        out.append({"name": SHORT[r["key"]], "icon": r["icon"], "live": live, "hot": hot, "secs": secs, "text": text})
    v["rows"] = out
    v["today"] = (f"+{today['gained_pct']:.2f}%", f"{today['frag']}개") if show_today else None
    return v


class SmallWindow:
    """끌어서 옮기고, 두 번 누르면 큰 창. 마우스를 올리면 단추가 나온다. 룬이 뜨거나 버프가 끝나 가면 금색으로 반짝인다."""

    def __init__(self, app, scale, alpha, on_monitor, decorate, data, on_error):
        self.app, self.scale, self.data, self.on_error = app, scale, data, on_error
        self.sig, self.shown, self.spots = None, None, []
        self.drag = self.over = self.pressed = None
        self.k, self.broken = scale, False
        self.hover = self.flash = self.dead = False
        win = self.win = tk.Toplevel(app.root, bg=BG)
        win.withdraw()
        win.title("룬 알리미")
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", alpha)
        self.label = tk.Label(win, bd=0, highlightthickness=0, bg=BG, cursor="hand2")
        self.label.pack()
        for ev, fn in (("<ButtonPress-1>", self.on_press), ("<B1-Motion>", self.on_drag), ("<ButtonRelease-1>", self.on_release),
                       ("<Double-Button-1>", self.on_double), ("<Motion>", self.on_move), ("<Leave>", self.on_leave),
                       ("<Button-3>", lambda e: app.edit_bless())):
            self.label.bind(ev, fn)
        pos = app.cfg.get("pip_pos")
        x, y = (int(pos[0]), int(pos[1])) if pos else (40, 160)
        if not on_monitor(x, y):               # 지난 위치의 모니터가 빠졌으면 주 모니터 안으로
            x, y = max(0, min(x, win.winfo_screenwidth() - 260)), max(0, min(y, win.winfo_screenheight() - 260))
        win.geometry(f"+{x}+{y}")
        self.refresh()
        win.deiconify()
        decorate(win)                          # 작업 표시줄 이름·아이콘
        win.after(150, self.native)
        self.tick()

    def native(self):
        """둥근 모서리(Windows 11) · 화면 캡처에서 빼기 (호환 방식으로 감시할 때 이 창이 미니맵을 가려도 되게)."""
        try:
            hwnd = ctypes.windll.user32.GetAncestor(self.win.winfo_id(), 2)
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)
        except Exception:
            pass

    def dpi(self):
        try:
            return (ctypes.windll.user32.GetDpiForWindow(self.win.winfo_id()) or 96) / 96
        except Exception:
            return 1.0

    def destroy(self):
        self.dead = True
        try:
            self.win.destroy()
        except Exception:
            pass

    def tick(self):
        """반짝임 · 쉬는 동안에도 시간 흐르기 · 항상 위 유지."""
        if self.dead:
            return
        self.flash = not self.flash
        self.refresh()
        self.win.attributes("-topmost", True)
        self.win.after(450, self.tick)

    def refresh(self):
        """다시 그린다. 한 번 실패해도 창과 감시는 계속 돌고, 다음 번에 다시 그려 본다."""
        if self.dead:
            return
        try:
            self._draw()
            self.broken = False
        except Exception:
            self.sig = None
            if not self.broken:                # 같은 오류를 계속 적지 않게
                self.broken = True
                self.on_error("작은 창 그리기")

    def _draw(self):
        v = self.data()
        v.update(hover=self.hover, over=self.over, flash=self.flash and (v["rune"] == "on" or any(r["hot"] for r in v["rows"])))
        k = round(self.scale * self.dpi(), 3)
        sig = repr((k, v))
        if sig == self.sig:
            return
        self.sig = sig
        im, self.spots = paint(v, k)
        if self.shown is not None and (self.shown.width(), self.shown.height()) == im.size:
            self.shown.paste(im)               # 크기가 같으면 그림만 갈아 끼운다
        else:
            self.shown = ImageTk.PhotoImage(im)
            self.label.configure(image=self.shown)
        self.k = k

    # ---- 마우스
    def spot(self, e):
        x, y = e.x / self.k, e.y / self.k
        return next((n for n, sx, sy, w, h in self.spots if sx - 2 <= x <= sx + w + 2 and sy - 4 <= y <= sy + h + 4), None)

    def on_move(self, e):
        over = self.spot(e)
        if not self.hover or over != self.over:
            self.hover, self.over = True, over
            self.refresh()
            self.over = self.spot(e)

    def on_leave(self, e):
        if self.drag is None:
            self.hover, self.over = False, None
            self.refresh()

    def on_press(self, e):
        self.pressed = self.spot(e)
        self.drag = None if self.pressed else (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y(), e.x_root, e.y_root)

    def on_drag(self, e):
        if self.drag:
            self.win.geometry(f"+{e.x_root - self.drag[0]}+{e.y_root - self.drag[1]}")

    def on_release(self, e):
        if self.drag:
            moved = (e.x_root, e.y_root) != self.drag[2:]
            self.drag = None
            if moved:
                self.app.pip_moved([self.win.winfo_x(), self.win.winfo_y()])
        elif self.pressed and self.spot(e) == self.pressed:
            {"used": self.app.mark_rune_used, "watch": self.app.toggle, "close": lambda: self.app.toggle_pip(False)}[self.pressed]()
            self.refresh()

    def on_double(self, e):
        if not self.spot(e):
            self.app.show_window()

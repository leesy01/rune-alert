"""내 캐릭터 창: 넥슨 오픈 API 로 날짜별 레벨 · 경험치 · 전투력을 받아 성장 기록을 보여준다.

- API 키는 DATA_DIR/nexon_api_key.txt (PC 에만, 배포 zip · GitHub 에 안 들어감)
- 받은 기록은 DATA_DIR/nexon_growth.json 에 날짜별로 쌓는다. 지난 날짜는 바뀌지 않으니 한 번만 받는다.
- 하루 단위 '오른 %' 는 (레벨 + 경험치%/100) 의 차이 × 100. 레벨업한 날은 100% 를 넘을 수 있다.
"""
import datetime as dt
import io
import json
import re
import threading
import time
import tkinter as tk
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

import customtkinter as ctk

API = "https://open.api.nexon.com/maplestory/v1/"
BACKFILL_DAYS = 60          # 처음 켤 때 거꾸로 받아 올 날 수
CHART_DAYS = 30
CREDIT = "Data based on NEXON Open API"
KEY_PAGE = "https://openapi.nexon.com/"
KEY_RE = re.compile(r"^(test|live)_[0-9a-f]{32,}$")


class ApiError(Exception):
    def __init__(self, name, message, status=0):
        super().__init__(f"{name}: {message}")
        self.name, self.message, self.status = name, message, status


class NexonApi:
    """넥슨 오픈 API. 테스트 키는 초당 호출 수가 적어 요청 사이를 띄우고, 429 면 잠깐 쉬었다 다시 한다."""
    GAP = 0.5

    def __init__(self, key):
        self.key = key.strip()
        self._lock = threading.Lock()
        self._last = 0.0

    def get(self, path, **query):
        query = {k: v for k, v in query.items() if v is not None}
        url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
        for attempt in range(5):
            with self._lock:
                wait = self._last + self.GAP - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self._last = time.monotonic()
            try:
                req = urllib.request.Request(url, headers={"x-nxopen-api-key": self.key})
                with urllib.request.urlopen(req, timeout=15) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                try:
                    err = json.loads(e.read() or b"{}").get("error", {})
                except Exception:
                    err = {}
                if e.code == 429 and attempt < 4:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise ApiError(err.get("name", f"HTTP{e.code}"), err.get("message", ""), e.code)
            except urllib.error.URLError as e:
                raise ApiError("NETWORK", str(e.reason))
        raise ApiError("OPENAPI00007", "호출이 너무 많아요")


def error_text(e):
    return {
        "OPENAPI00005": "API 키가 맞지 않아요. 넥슨 오픈 API 사이트에서 키를 다시 확인해 주세요.",
        "OPENAPI00006": "이 키로는 쓸 수 없는 정보예요 (메이플스토리 키인지 확인).",
        "OPENAPI00007": "잠깐 사이에 너무 많이 불렀어요. 조금 뒤에 새로고침 해 주세요.",
        "OPENAPI00009": "넥슨에서 아직 데이터를 준비 중이에요. 조금 뒤에 다시 받아요.",
        "OPENAPI00010": "넥슨 오픈 API 점검 중이에요.",
        "OPENAPI00011": "넥슨 오픈 API 점검 중이에요.",
        "NETWORK": "인터넷에 연결하지 못했어요.",
        "NOT_FOUND": getattr(e, "message", ""),
    }.get(getattr(e, "name", ""), f"정보를 받지 못했어요 ({e})")


# ---------------------------------------------------------------- 기록 저장

class GrowthStore:
    def __init__(self, data_dir):
        self.path = data_dir / "nexon_growth.json"
        self.key_path = data_dir / "nexon_api_key.txt"
        self.lock = threading.Lock()
        self.reload()

    def reload(self):
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            self.data = {}
        self.data.setdefault("characters", {})

    def save(self):
        with self.lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)

    def key(self):
        try:
            return self.key_path.read_text(encoding="utf-8").strip()
        except Exception:
            return ""

    def set_key(self, key):
        self.key_path.write_text(key.strip(), encoding="utf-8")

    def char(self, name):
        return self.data["characters"].setdefault(name, {"ocid": None, "days": {}, "info": {}})


class ImageCache:
    """캐릭터 그림: DATA_DIR/nexon_images/<이름>.png. 옷을 바꿀 수 있어 며칠 지나면 다시 받는다."""
    MAX_AGE = 3 * 86400

    def __init__(self, data_dir):
        self.dir = data_dir / "nexon_images"
        self.mem = {}

    def path(self, name):
        return self.dir / (re.sub(r'[\\/:*?"<>|]', "_", name) + ".png")

    def get(self, name):
        if name not in self.mem:
            try:
                from PIL import Image
                self.mem[name] = Image.open(self.path(name)).convert("RGBA")
            except Exception:
                return None
        return self.mem[name]

    def fresh(self, name):
        try:
            return time.time() - self.path(name).stat().st_mtime < self.MAX_AGE
        except Exception:
            return False

    def put(self, name, img):
        self.dir.mkdir(exist_ok=True)
        img.save(self.path(name))
        self.mem[name] = img


def fetch_image(url):
    """캐릭터 그림을 받아 캐릭터만 정사각형으로 잘라 준다 (원본은 300x300 가운데에 작게 있음)."""
    if not url:
        return None
    from PIL import Image
    with urllib.request.urlopen(url, timeout=10) as r:
        img = Image.open(io.BytesIO(r.read())).convert("RGBA")
    box = img.getchannel("A").getbbox()
    if box:
        x0, y0, x1, y1 = box
        side = max(x1 - x0, y1 - y0) + 8
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        img = img.crop((cx - side // 2, cy - side // 2, cx + side // 2, cy + side // 2))
    return img


def info_of(basic):
    return {k: basic.get(k) for k in ("character_name", "world_name", "character_class",
                                      "character_guild_name", "character_image")}


def portrait_summary(data_dir, name):
    """메인 화면 캐릭터 사진 칸용: ('서렌이레테 · Lv.293 59.04%', 그림 또는 None). 받아 둔 것만 쓴다 (API 안 부름)."""
    if not name:
        return None, None
    try:
        ch = json.loads((data_dir / "nexon_growth.json").read_text(encoding="utf-8"))["characters"][name]
        last = max((d for d, v in ch["days"].items() if "level" in v), default=None)
        v = ch["days"][last] if last else None
    except Exception:
        v = None
    text = f"{name} · Lv.{v['level']} {float(v['exp_rate']):.2f}%" if v else name
    return text, ImageCache(data_dir).get(name)


def fetch_portrait(data_dir, name):
    """그 캐릭터 그림이 없거나 오래됐으면 넥슨 API 로 받아 nexon_images 에 둔다 (2번 호출). 받았거나 이미 있으면 True.
    기록 파일(nexon_growth.json)은 내 캐릭터 창과 같이 쓰므로 여기선 건드리지 않는다."""
    cache = ImageCache(data_dir)
    if cache.fresh(name):
        return True
    try:
        key = (data_dir / "nexon_api_key.txt").read_text(encoding="utf-8").strip()
    except Exception:
        return cache.get(name) is not None
    if not key:
        return cache.get(name) is not None
    try:
        api = NexonApi(key)
        oc = api.get("id", character_name=name)["ocid"]
        img = fetch_image(api.get("character/basic", ocid=oc).get("character_image"))
    except Exception:
        return cache.get(name) is not None
    if img is None:
        return False
    cache.put(name, img)
    return True


def kst_today():
    return (dt.datetime.utcnow() + dt.timedelta(hours=9)).date()


def progress(day):
    """레벨 + 경험치 비율 (293.59 = 293레벨 59%)."""
    return day["level"] + float(day["exp_rate"]) / 100


def power_of(stat):
    for s in stat.get("final_stat") or []:
        if s.get("stat_name") == "전투력":
            try:
                return int(s["stat_value"])
            except Exception:
                return None
    return None


def account_characters(api, store):
    """이 키(계정)의 캐릭터 목록을 레벨 높은 순으로. 창의 캐릭터 고르기 목록에 쓴다."""
    r = api.get("character/list")
    chars = [{"name": c["character_name"], "world": c.get("world_name"), "class": c.get("character_class"),
              "level": c.get("character_level") or 0}
             for acc in r.get("account_list") or [] for c in acc.get("character_list") or []]
    chars.sort(key=lambda c: -c["level"])
    store.data["account"] = chars
    store.save()
    return chars


def sync(api, store, name, on_status, days=BACKFILL_DAYS):
    """오늘 값을 새로 받고, 아직 없는 지난 날짜를 거꾸로 채운다. 끝나면 받은 날 수를 돌려준다."""
    ch = store.char(name)
    if not ch.get("ocid"):
        on_status("캐릭터를 찾는 중…")
        try:
            ch["ocid"] = api.get("id", character_name=name)["ocid"]
        except ApiError as e:
            if e.name == "OPENAPI00004":
                raise ApiError("NOT_FOUND", f"'{name}' 캐릭터를 찾지 못했어요. 이름을 확인해 주세요.")
            raise
    oc = ch["ocid"]
    today = kst_today()

    basic = api.get("character/basic", ocid=oc)
    stat = api.get("character/stat", ocid=oc)
    ch["info"] = info_of(basic)
    ch["days"][today.isoformat()] = {"level": basic["character_level"], "exp_rate": basic["character_exp_rate"],
                                     "exp": basic.get("character_exp"), "power": power_of(stat), "live": True}
    store.save()

    todo = [(today - dt.timedelta(d)).isoformat() for d in range(1, days + 1)]
    todo = [d for d in todo if d not in ch["days"] or ch["days"][d].get("pending") or ch["days"][d].get("live")]
    got = 0
    for i, d in enumerate(todo):
        on_status(f"지난 기록 받는 중… {i + 1}/{len(todo)}")
        try:
            b = api.get("character/basic", ocid=oc, date=d)
        except ApiError as e:
            if e.name == "OPENAPI00009":            # 어제 데이터는 아직 준비 중일 수 있다 → 다음에 다시
                ch["days"][d] = {"pending": True}
                continue
            if e.name == "OPENAPI00004":            # 데이터 제공 시작일보다 앞
                break
            raise
        if b.get("character_level") is None:        # 그날은 캐릭터가 없었음 → 더 앞은 볼 필요 없음
            ch["days"][d] = {"none": True}
            store.save()
            break
        try:
            p = power_of(api.get("character/stat", ocid=oc, date=d))
        except ApiError:
            p = None
        ch["days"][d] = {"level": b["character_level"], "exp_rate": b["character_exp_rate"],
                         "exp": b.get("character_exp"), "power": p}
        got += 1
        if got % 5 == 0:
            store.save()
    store.save()
    return got


GROWTH_LOCK = threading.Lock()       # 내 캐릭터 창과 뒤에서 받는 일이 기록 파일을 번갈아 쓰게


def main_characters(data, name, n=4):
    """큰 창의 '다른 캐릭터': 같은 서버에서 레벨 높은 순으로 n명."""
    acc = data.get("account") or []
    world = next((c.get("world") for c in acc if c["name"] == name), None)
    out = [c for c in acc if c["name"] != name and (world is None or c.get("world") == world)]
    return out[:n]


def refresh_growth(data_dir, name):
    """하루에 한 번: 레벨·전투력 기록과 다른 캐릭터 그림을 받는다. 키가 없거나 오늘 이미 받았으면 안 한다. 받았으면 True."""
    store = GrowthStore(data_dir)
    key = store.key()
    if not key:
        return False
    with GROWTH_LOCK:
        store.reload()
        today = kst_today().isoformat()
        if store.data.get("synced") == today and name:
            return False
        api = NexonApi(key)
        chars = account_characters(api, store)
        if not name or name not in [c["name"] for c in chars]:
            return True                          # 캐릭터는 내 캐릭터 창에서 고른다
        sync(api, store, name, lambda text: None)
        for c in [{"name": name}] + main_characters(store.data, name):
            fetch_portrait(data_dir, c["name"])
        store.data["synced"] = today
        store.save()
    return True


def daily_rows(ch, hunt_history, n):
    """최근 n 일 [(날짜, day or None, 오른 % or None, 사냥 초 or None)] — 오래된 날부터."""
    days = ch["days"]
    today = kst_today()
    rows = []
    for k in range(n - 1, -1, -1):
        d = today - dt.timedelta(k)
        cur = days.get(d.isoformat())
        prev = days.get((d - dt.timedelta(1)).isoformat())
        ok = lambda x: x and "level" in x
        gain = (progress(cur) - progress(prev)) * 100 if ok(cur) and ok(prev) else None
        rec = hunt_history.get(d.isoformat()) or {}
        hunt = rec.get("main_seconds", rec.get("hunt_seconds"))   # 본캐 성장과 맞추려고 본캐로 사냥한 시간
        rows.append((d, cur if ok(cur) else None, gain, hunt))
    return rows


def fmt_power(p):
    if not p:
        return "-"
    eok, man = divmod(int(p), 100_000_000)
    man //= 10_000
    return f"{eok}억 {man:,}만" if eok else f"{man:,}만"


def fmt_hours(sec):
    if not sec:
        return "-"
    h, m = divmod(int(sec) // 60, 60)
    return f"{h}시간 {m}분" if h else f"{m}분"


# ---------------------------------------------------------------- 창

class CharacterWindow:
    W = 760

    def __init__(self, app, C, FONT, data_dir, hunt_history, save_cfg, on_change=None):
        self.app, self.C, self.FONT, self.save_cfg = app, C, FONT, save_cfg
        self.on_change = on_change                # 고른 캐릭터 · 받은 기록이 바뀌면 (메인 화면 카드 갱신)
        self.hunt_history = hunt_history          # () → {"2026-12-10": {"hunt_seconds": ...}}
        self.store = GrowthStore(data_dir)
        self.images = ImageCache(data_dir)
        self.busy, self.want = False, False     # 받는 중 · 받는 중에 다시 받아 달라는 요청이 왔는지
        self.strip_imgs, self.strip_items = {}, {}
        self.strip_x = None                       # 캐릭터 줄을 끌어 둔 위치 (다시 그려도 유지)
        self.thumb_want = []                      # 그림을 받아야 할 캐릭터 (보이는 카드부터)
        self.strip_chars = []                     # 캐릭터 줄에 보이는 (고른 서버의) 캐릭터
        self.f = lambda size, bold=False: ctk.CTkFont(FONT, size, "bold" if bold else "normal")
        C = self.C
        self.win = ctk.CTkToplevel(app.root, fg_color=C["bg"])
        self.win.title("내 캐릭터")
        self.win.geometry(f"{self.W}x720")
        self.win.minsize(self.W, 600)
        self.win.after(50, lambda: (self.win.lift(), self.win.focus_force()))
        self.body = ctk.CTkScrollableFrame(self.win, fg_color=C["bg"])
        self.body.pack(fill="both", expand=True)
        self.render()
        if self.store.key():
            self.refresh()

    def exists(self):
        try:
            return self.win.winfo_exists()
        except Exception:
            return False

    def lift(self):
        self.win.deiconify()
        self.win.lift()
        self.win.focus_force()

    def name(self):
        return self.app.cfg.get("nexon_character", "")

    def card(self, parent=None, **pack):
        c = ctk.CTkFrame(parent or self.body, fg_color=self.C["card"], corner_radius=14)
        c.pack(**{"fill": "x", "padx": 16, "pady": 6, **pack})
        return c

    # ---- 화면 그리기
    def render(self, status=""):
        for w in self.body.winfo_children():
            w.destroy()
        if not self.store.key():
            self.render_setup(status)
            return
        if not self.name():                     # 키만 있음 → 계정에서 본캐를 찾는 중
            c = self.card(pady=(16, 6))
            ctk.CTkLabel(c, text=status or "계정의 캐릭터를 찾는 중…", font=self.f(12), text_color=self.C["sub"]).pack(padx=16, pady=24)
            return
        ch = self.store.char(self.name())
        chars = self.store.data.get("account") or []
        # 룬 알리미 사냥 시간은 본캐(레벨 가장 높은 캐릭) 기록이라 다른 캐릭터엔 붙이지 않는다
        self.is_main = not chars or chars[0]["name"] == self.name()
        rows = daily_rows(ch, self.hunt_history() if self.is_main else {}, CHART_DAYS)
        self.render_strip()
        self.render_head(ch, rows)
        self.render_chart(rows)
        self.render_table(rows)
        self.render_footer(status)
        if self.on_change:
            self.on_change()

    def render_setup(self, status):
        C, f = self.C, self.f
        c = self.card(pady=(16, 6))
        ctk.CTkLabel(c, text="넥슨 오픈 API 연결", font=f(15, True), text_color=C["text"]).pack(anchor="w", padx=16, pady=(14, 4))
        ctk.CTkLabel(c, text="① 넥슨 오픈 API 사이트에서 메이플스토리 API 키를 발급받아 복사하세요.\n"
                             "② 복사해 둔 키는 아래 칸에 자동으로 들어가요. '연결'만 누르면 끝!\n"
                             "캐릭터는 계정에서 레벨이 가장 높은 캐릭터로 자동으로 골라요. 키는 이 컴퓨터에만 저장돼요.",
                     font=f(11), text_color=C["sub"], justify="left").pack(anchor="w", padx=16)
        ctk.CTkButton(c, text="키 발급 페이지 열기 ↗", height=30, corner_radius=15, font=f(11),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=lambda: webbrowser.open(KEY_PAGE)).pack(anchor="w", padx=16, pady=(10, 0))
        ctk.CTkLabel(c, text="API 키", font=f(11), text_color=C["sub"]).pack(anchor="w", padx=16, pady=(12, 2))
        key = ctk.CTkEntry(c, height=32, font=f(11), fg_color=C["field"], border_color=C["line"], show="•")
        key.pack(fill="x", padx=16)
        hint = ctk.CTkLabel(c, text="", font=f(10), text_color=C["mint"])
        hint.pack(anchor="w", padx=16)
        key.insert(0, self.store.key())

        def from_clipboard(force=False):
            """복사해 둔 키가 있으면 칸에 넣는다 (창을 열 때 · 창으로 돌아올 때)."""
            try:
                clip = self.win.clipboard_get().strip()
            except Exception:
                return
            if KEY_RE.match(clip) and clip != key.get().strip():
                key.delete(0, "end")
                key.insert(0, clip)
                hint.configure(text="✓ 복사해 둔 키를 넣었어요")
        from_clipboard()
        self.win.bind("<FocusIn>", lambda e: from_clipboard() if key.winfo_exists() else None, add="+")

        def go():
            k = key.get().strip()
            if not k:
                self.show_setup("API 키를 넣어 주세요.")
                return
            if k != self.store.key():                  # 다른 계정일 수 있으니 캐릭터를 다시 고른다
                self.set_character("")
            self.store.set_key(k)
            self.render("계정의 캐릭터를 찾는 중…")
            self.refresh()
        ctk.CTkButton(c, text="연결", height=34, corner_radius=17, font=f(12, True), fg_color=C["accent"],
                      hover_color=C["accent_hover"], command=go).pack(anchor="e", padx=16, pady=14)
        if status:
            ctk.CTkLabel(c, text=status, font=f(11), text_color="#FF6B6B").pack(anchor="w", padx=16, pady=(0, 12))

    def set_character(self, name):
        self.app.cfg["nexon_character"] = name
        self.save_cfg()

    # ---- 캐릭터 줄: 끌어서 넘기고, 눌러서 고른다
    CARD_W, CARD_H, CARD_GAP, THUMB = 112, 160, 10, 72

    def render_strip(self):
        allc = self.store.data.get("account") or []
        if not allc:
            return
        C, f = self.C, self.f
        # 서버: 레벨 높은 캐릭터가 있는 서버부터. 처음엔 지금 캐릭터의 서버
        worlds = []
        for ch in allc:                      # allc 는 레벨 높은 순
            if ch.get("world") and ch["world"] not in worlds:
                worlds.append(ch["world"])
        world = self.app.cfg.get("nexon_world")
        if world is None or (world and world not in worlds):
            world = next((ch["world"] for ch in allc if ch["name"] == self.name()), "")
        chars = [ch for ch in allc if not world or ch.get("world") == world]
        self.strip_chars = chars
        old = getattr(self, "strip_card", None)
        if old is not None and old.winfo_exists() and getattr(self, "strip_rebuild", False):
            for w in old.winfo_children():         # 서버만 바꿨으면 이 카드 안만 다시 그린다
                w.destroy()
            c = old
        else:
            c = self.card(pady=(16, 6))
        self.strip_card, self.strip_rebuild = c, False
        top = ctk.CTkFrame(c, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(10, 0))
        ctk.CTkLabel(top, text=f"내 캐릭터 {len(chars)}명", font=f(13, True), text_color=C["text"]).pack(side="left")
        ctk.CTkLabel(top, text="끌어서 넘기기 · 눌러서 보기", font=f(10), text_color=C["sub"]).pack(side="right")
        self.render_worlds(c, worlds, world, {w: sum(ch.get("world") == w for ch in allc) for w in worlds}, len(allc))
        CW, GAP = self.CARD_W, self.CARD_GAP
        CH = self.CARD_H if not world else self.CARD_H - 16       # 서버를 골랐으면 카드에 서버 이름은 안 씀
        W = self.W - 80
        cv = tk.Canvas(c, width=W, height=CH, bg=C["card"], highlightthickness=0, xscrollincrement=1, cursor="hand2")
        cv.pack(padx=16, pady=(6, 12))
        total = len(chars) * (CW + GAP) - GAP
        cv.configure(scrollregion=(0, 0, max(total, W), CH))
        self.strip_cv, self.strip_items = cv, {}
        sel_i = 0
        for i, ch in enumerate(chars):
            x = i * (CW + GAP)
            sel = ch["name"] == self.name()
            sel_i = i if sel else sel_i
            self.round_rect(cv, x + 1, 1, x + CW - 1, CH - 1, 12, fill=C["accent_soft"] if sel else C["field"],
                            outline=C["accent"] if sel else "", width=2)
            cx = x + CW / 2
            item = cv.create_image(cx, 46, image="")
            self.strip_items[ch["name"]] = item
            if not self.set_thumb(ch["name"]):
                cv.create_oval(cx - 26, 20, cx + 26, 72, fill=C["line"], outline="", tags=f"ph_{i}")
                cv.create_text(cx, 46, text=ch["name"][:1], fill=C["sub"], font=(self.FONT, 14, "bold"), tags=f"ph_{i}")
            name = ch["name"] if len(ch["name"]) <= 7 else ch["name"][:6] + "…"
            cv.create_text(cx, 98, text=name, fill=C["text"], font=(self.FONT, 10, "bold"))
            cv.create_text(cx, 117, text=f"Lv.{ch['level']}", fill=C["accent_text"] if sel else C["sub"],
                           font=(self.FONT, 9, "bold"))
            cv.create_text(cx, 134, text=ch["class"] or "", fill=C["sub"], font=(self.FONT, 8))
            if not world:
                cv.create_text(cx, 149, text=ch.get("world") or "", fill=C["gray"], font=(self.FONT, 8))

        # 끌기: 5px 넘게 움직이면 끌기, 아니면 누른 카드 고르기
        st = {"x": 0, "moved": False}

        def press(e):
            st.update(x=e.x, moved=False)
            cv.scan_mark(e.x, 0)

        def drag(e):
            if abs(e.x - st["x"]) > 5:
                st["moved"] = True
                cv.configure(cursor="fleur")
            if st["moved"]:
                cv.scan_dragto(e.x, 0, gain=1)
                self.strip_x = cv.xview()[0]

        def release(e):
            cv.configure(cursor="hand2")
            if st["moved"]:
                self.want_visible_thumbs()
                return
            x = cv.canvasx(e.x)
            i = int(x // (CW + GAP))
            if 0 <= i < len(chars) and x - i * (CW + GAP) <= CW:
                self.pick_character(chars[i]["name"])

        def wheel(e):
            cv.xview_scroll(-int(e.delta / 120) * 60, "units")
            self.strip_x = cv.xview()[0]
            if st.get("wheel_job"):
                cv.after_cancel(st["wheel_job"])
            st["wheel_job"] = cv.after(300, self.want_visible_thumbs)
        cv.bind("<ButtonPress-1>", press)
        cv.bind("<B1-Motion>", drag)
        cv.bind("<ButtonRelease-1>", release)
        cv.bind("<MouseWheel>", wheel)
        cv.bind("<Shift-MouseWheel>", wheel)
        cv.update_idletasks()
        sr = max(total, W)
        if self.strip_x is not None:
            cv.xview_moveto(self.strip_x)
        else:                                      # 처음엔 고른 캐릭터가 가운데 오게
            cv.xview_moveto(max(0, sel_i * (CW + GAP) + CW / 2 - W / 2) / sr)
        self.strip_x = cv.xview()[0]

    def render_worlds(self, parent, worlds, world, counts, total):
        """서버 고르기 줄 (넘치면 끌거나 휠로 넘김). 고르면 캐릭터 줄을 그 서버 캐릭터만."""
        C = self.C
        W, H = self.W - 80, 34
        cv = tk.Canvas(parent, width=W, height=H, bg=C["card"], highlightthickness=0, xscrollincrement=1, cursor="hand2")
        cv.pack(padx=16, pady=(8, 0))
        font = (self.FONT, 9, "bold")
        chips, x = [], 0
        for w, label in [("", f"전체 {total}")] + [(w, f"{w} {counts[w]}") for w in worlds]:
            t = cv.create_text(0, 0, text=label, font=font)
            x0, _, x1, _ = cv.bbox(t)
            cv.delete(t)
            cw = x1 - x0 + 26
            sel = w == world
            self.round_rect(cv, x + 1, 3, x + cw - 1, H - 3, 13, fill=C["accent"] if sel else C["field"], outline="")
            cv.create_text(x + cw / 2, H / 2, text=label, font=font, fill="#FFFFFF" if sel else C["sub"])
            chips.append((x, x + cw, w))
            x += cw + 8
        total_w = x - 8
        cv.configure(scrollregion=(0, 0, max(total_w, W), H))
        st = {"x": 0, "moved": False}

        def press(e):
            st.update(x=e.x, moved=False)
            cv.scan_mark(e.x, 0)

        def drag(e):
            if abs(e.x - st["x"]) > 5:
                st["moved"] = True
            if st["moved"] and total_w > W:
                cv.scan_dragto(e.x, 0, gain=1)

        def release(e):
            if st["moved"]:
                return
            cx = cv.canvasx(e.x)
            for a, b, w in chips:
                if a <= cx <= b and w != world:
                    self.app.cfg["nexon_world"] = w
                    self.save_cfg()
                    self.strip_x = None              # 새 서버는 처음(또는 지금 캐릭터)부터
                    self.strip_rebuild = True        # 창 전체 말고 캐릭터 줄만 다시
                    self.render_strip()
                    self.win.after(100, self.want_visible_thumbs)
                    return

        def wheel(e):
            if total_w > W:
                cv.xview_scroll(-int(e.delta / 120) * 40, "units")
        cv.bind("<ButtonPress-1>", press)
        cv.bind("<B1-Motion>", drag)
        cv.bind("<ButtonRelease-1>", release)
        cv.bind("<MouseWheel>", wheel)
        cv.update_idletasks()
        a = next((a for a, b, w in chips if w == world), 0)
        if total_w > W and a + 120 > W:                  # 고른 서버가 보이게
            cv.xview_moveto(max(0, a - W / 3) / total_w)

    @staticmethod
    def round_rect(cv, x0, y0, x1, y1, r, **kw):
        pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
               x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
        return cv.create_polygon(pts, smooth=True, **kw)

    def set_thumb(self, name):
        """받아 둔 그림이 있으면 그 캐릭터 카드에 넣는다."""
        img = self.images.get(name)
        cv = getattr(self, "strip_cv", None)
        if img is None or cv is None or name not in self.strip_items:
            return False
        try:
            from PIL import ImageTk
            if name not in self.strip_imgs:
                self.strip_imgs[name] = ImageTk.PhotoImage(img.resize((self.THUMB, self.THUMB)), master=cv)
            cv.itemconfigure(self.strip_items[name], image=self.strip_imgs[name])
            i = [c["name"] for c in self.strip_chars].index(name)
            cv.delete(f"ph_{i}")
            return True
        except Exception:
            return False

    def want_visible_thumbs(self):
        """보이는 카드(+양옆 4장) 중 그림이 없는 캐릭터를 받아 달라고 한다."""
        cv = getattr(self, "strip_cv", None)
        chars = getattr(self, "strip_chars", [])
        if cv is None or not chars:
            return
        try:
            x0 = cv.canvasx(0)
        except Exception:
            return
        step = self.CARD_W + self.CARD_GAP
        a = max(0, int(x0 // step) - 4)
        b = min(len(chars), int((x0 + self.W - 80) // step) + 5)
        names = [c["name"] for c in chars[a:b] if self.need_thumb(c["name"])]
        if names:
            self.thumb_want = names
            if not self.busy:
                self.busy = True
                threading.Thread(target=self._thumbs_only, daemon=True).start()

    def need_thumb(self, name):
        if self.images.fresh(name):
            return False
        miss = self.store.char(name).get("no_data_at") or 0     # 넥슨에 데이터가 없는 (오래 안 한) 캐릭터
        return time.time() - miss > 7 * 86400

    def _thumbs_only(self):
        try:
            self._load_thumbs(NexonApi(self.store.key()))
        finally:
            self.busy = False
            if self.want:                      # 그림 받는 사이에 새로고침 · 캐릭터 고르기가 왔으면
                self.want = False
                self.win.after(0, self.refresh)

    def pick_character(self, name):
        if name == self.name():
            return
        self.set_character(name)
        has = any("level" in v for v in self.store.char(name)["days"].values())
        self.render("기록을 받는 중…" if has else "기록을 받는 중… (처음 보는 캐릭터는 1분쯤 걸려요)")
        self.refresh()

    def render_head(self, ch, rows):
        """이름 한 줄 + 숫자 4칸. 위젯 대신 캔버스 하나에 그린다 (customtkinter 라벨 수십 개는 느려서)."""
        C, F = self.C, self.FONT
        info = ch.get("info") or {}
        days = sorted((d, v) for d, v in ch["days"].items() if "level" in v)
        last = days[-1][1] if days else None
        week = [g for _, _, g, _ in rows[-7:] if g is not None]
        recent = [g for _, _, g, _ in rows[-14:] if g is not None]
        avg = sum(recent) / len(recent) if recent else 0
        if last and avg > 0.01:
            left = 100 - float(last["exp_rate"])
            eta = f"약 {left / avg:.0f}일" if left / avg >= 1 else "오늘 중"
        else:
            eta = "-"
        p_now = last.get("power") if last else None
        p_old = next((v.get("power") for d, v in days if v.get("power") and d >= (kst_today() - dt.timedelta(7)).isoformat()), None)
        p_diff = f"7일 전보다 {(p_now - p_old) / p_old * 100:+.1f}%" if p_now and p_old and p_old != p_now else "최근 7일 변화 없음"
        items = [
            ("레벨", f"Lv.{last['level']}" if last else "-", f"{float(last['exp_rate']):.2f}%" if last else ""),
            ("최근 7일", f"+{sum(week):.2f}%" if week else "-", f"하루 평균 {sum(week) / len(week):.2f}%" if week else "기록이 더 필요해요"),
            ("다음 레벨까지", eta, "최근 14일 평균 속도" if avg > 0.01 else "기록이 더 필요해요"),
            ("전투력", fmt_power(p_now), p_diff if p_now else ""),
        ]
        c = self.card()
        W, H = self.W - 80, 132
        cv = tk.Canvas(c, width=W, height=H, bg=C["card"], highlightthickness=0)
        cv.pack(padx=16, pady=(12, 12))
        name = cv.create_text(0, 14, text=info.get("character_name") or self.name(), anchor="w", fill=C["text"], font=(F, 15, "bold"))
        sub = " · ".join(x for x in (info.get("world_name"), info.get("character_class"), info.get("character_guild_name")) if x)
        cv.create_text(cv.bbox(name)[2] + 12, 16, text=sub, anchor="w", fill=C["sub"], font=(F, 9))
        gap, top = 8, 36
        tw = (W - gap * 3) / 4
        for i, (label, big, small) in enumerate(items):
            x = i * (tw + gap)
            self.round_rect(cv, x, top, x + tw, H - 1, 12, fill=C["field"], outline="")
            cv.create_text(x + 14, top + 16, text=label, anchor="w", fill=C["sub"], font=(F, 9))
            cv.create_text(x + 14, top + 44, text=big, anchor="w", fill=C["text"], font=(F, 15, "bold"))
            cv.create_text(x + 14, top + 72, text=small, anchor="w", fill=C["sub"], font=(F, 8))

    def render_chart(self, rows):
        C, f = self.C, self.f
        c = self.card()
        ctk.CTkLabel(c, text=f"하루에 오른 경험치 (최근 {CHART_DAYS}일)", font=f(13, True),
                     text_color=C["text"]).pack(anchor="w", padx=16, pady=(12, 0))
        ctk.CTkLabel(c, text="막대에 마우스를 올리면 그날 기록이 보여요" + (" · 사냥 시간은 룬 알리미가 켜져 있던 동안만" if self.is_main else ""),
                     font=f(10), text_color=C["sub"]).pack(anchor="w", padx=16)
        H, W = 220, self.W - 80
        cv = tk.Canvas(c, width=W, height=H, bg=C["card"], highlightthickness=0)
        cv.pack(padx=16, pady=(6, 12))
        L, R, T, B = 44, 8, 14, 26
        vals = [g for _, _, g, _ in rows if g is not None]
        top = max([max(vals) if vals else 0, 1.0]) * 1.15
        nice = next(s for s in (0.5, 1, 2, 5, 10, 20, 50, 100, 200) if top / s <= 5)
        top = nice * int(top / nice + 0.999)
        y = lambda v: T + (H - T - B) * (1 - max(v, 0) / top)
        for k in range(int(top / nice) + 1):            # 옅은 눈금
            v = k * nice
            cv.create_line(L, y(v), W - R, y(v), fill=C["line"] if k else C["gray"])
            cv.create_text(L - 6, y(v), text=f"{v:g}%", anchor="e", fill=C["sub"], font=(self.FONT, 8))
        n = len(rows)
        slot = (W - L - R) / n
        bw = max(3, min(14, slot - 4))
        tip = {"id": None}
        best = max(range(n), key=lambda i: rows[i][2] if rows[i][2] is not None else -1)
        for i, (d, day, g, hunt) in enumerate(rows):
            cx = L + slot * (i + 0.5)
            if i % 5 == (n - 1) % 5:
                cv.create_text(min(cx, W - R - 14), H - B + 12, text=f"{d.month}/{d.day}", fill=C["sub"], font=(self.FONT, 8))
            if g is None:
                cv.create_text(cx, y(0) - 6, text="·", fill=C["gray"], font=(self.FONT, 9))
            elif g > 0:
                cv.create_rectangle(cx - bw / 2, y(g), cx + bw / 2, y(0) - 1, fill=C["accent"], outline="")
                if i == best:
                    cv.create_text(cx, y(g) - 8, text=f"{g:.1f}%", fill=C["text"], font=(self.FONT, 8, "bold"))

        def enter(i):
            d, day, g, hunt = rows[i]
            cx = L + slot * (i + 0.5)
            lines = [f"{d.month}월 {d.day}일"]
            if day:
                lines.append(f"Lv.{day['level']} {float(day['exp_rate']):.2f}%")
            lines.append(f"오른 경험치 {g:+.2f}%" if g is not None else "기록 없음")
            if hunt:
                lines.append(f"사냥 {fmt_hours(hunt)}")
                if g and hunt > 600:
                    lines.append(f"1시간당 {g / (hunt / 3600):.2f}%")
            if day and day.get("power"):
                lines.append(f"전투력 {fmt_power(day['power'])}")
            show_tip(cx, "\n".join(lines))

        def move(e):                          # 빈 칸도 잡히게 마우스 x 로 몇 번째 날인지 계산
            i = int((e.x - L) // slot)
            if not (0 <= i < n and T <= e.y <= H - B + 16):
                return leave()
            if tip.get("i") != i:
                tip["i"] = i
                enter(i)

        def leave(e=None):
            tip["i"] = None
            hide_tip()
        cv.bind("<Motion>", move)
        cv.bind("<Leave>", leave)

        def show_tip(cx, text):
            hide_tip()
            t = cv.create_text(0, 0, text=text, anchor="nw", fill=C["text"], font=(self.FONT, 9))
            x0, y0, x1, y1 = cv.bbox(t)
            w, h = x1 - x0 + 16, y1 - y0 + 12
            x = min(max(cx + 10, L), W - w - 2) if cx + 10 + w < W else cx - w - 10
            bg = cv.create_rectangle(x, T, x + w, T + h, fill=C["field"], outline=C["line"])
            cv.coords(t, x + 8, T + 6)
            cv.tag_raise(t)
            guide = cv.create_line(cx, T, cx, H - B, fill=C["gray"], dash=(2, 3))
            cv.tag_lower(guide)
            tip["id"] = (t, bg, guide)

        def hide_tip():
            for i in tip["id"] or ():
                cv.delete(i)
            tip["id"] = None

    def render_table(self, rows):
        C, F = self.C, self.FONT
        c = self.card()
        ctk.CTkLabel(c, text="최근 7일", font=self.f(13, True), text_color=C["text"]).pack(anchor="w", padx=16, pady=(12, 2))
        heads = ["날짜", "레벨", "오른 경험치", "사냥 시간", "1시간당", "전투력"] if self.is_main else ["날짜", "레벨", "오른 경험치", "전투력"]
        W, RH, top = self.W - 80, 26, 22
        cv = tk.Canvas(c, width=W, height=top + RH * 7 + 4, bg=C["card"], highlightthickness=0)
        cv.pack(padx=16, pady=(0, 12))
        col = W / len(heads)
        for j, h in enumerate(heads):
            cv.create_text(j * col, 10, text=h, anchor="w", fill=C["sub"], font=(F, 9, "bold"))
        week = ["월", "화", "수", "목", "금", "토", "일"]
        today = kst_today()
        for i, (d, day, gain, hunt) in enumerate(reversed(rows[-7:])):
            y = top + RH * i + RH / 2
            if i:
                cv.create_line(0, y - RH / 2, W, y - RH / 2, fill=C["line"])
            per = f"{gain / (hunt / 3600):.2f}%" if gain and hunt and hunt > 600 else "-"
            vals = [f"{d.month}/{d.day} ({week[d.weekday()]})" + (" 오늘" if d == today else ""),
                    f"{day['level']} · {float(day['exp_rate']):.1f}%" if day else "-",
                    f"{gain:+.2f}%" if gain is not None else "-", fmt_hours(hunt), per,
                    fmt_power(day.get("power")) if day else "-"]
            if not self.is_main:
                vals = vals[:3] + vals[5:]
            for j, v in enumerate(vals):
                cv.create_text(j * col, y, text=v, anchor="w", fill=C["text"],
                               font=(F, 9, "bold") if d == today else (F, 9))

    def render_footer(self, status):
        C, f = self.C, self.f
        bar = ctk.CTkFrame(self.body, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(6, 14))
        self.status = ctk.CTkLabel(bar, text=status, font=f(10), text_color=C["sub"])
        self.status.pack(side="left")
        ctk.CTkButton(bar, text="새로고침", width=80, height=30, corner_radius=15, font=f(11, True),
                      fg_color=C["accent"], hover_color=C["accent_hover"], command=self.refresh).pack(side="right")
        ctk.CTkButton(bar, text="키 바꾸기", width=76, height=30, corner_radius=15, font=f(11),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=self.show_setup).pack(side="right", padx=8)
        ctk.CTkLabel(self.body, text=CREDIT, font=f(9), text_color=C["gray"]).pack(anchor="e", padx=20, pady=(0, 10))

    def show_setup(self, status=""):
        for w in self.body.winfo_children():
            w.destroy()
        self.render_setup(status)

    # ---- 받기 (뒤에서)
    def set_status(self, text):
        def do():
            if self.exists() and getattr(self, "status", None) is not None:
                try:
                    self.status.configure(text=text)
                except Exception:
                    pass
        self.win.after(0, do)

    def refresh(self):
        """받기는 뒤에서 한 줄로만 한다 (기록과 그림을 같이 받으면 저장 파일이 꼬일 수 있어서).
        받는 중에 또 부르면 지금 일을 마치고(그림 받기는 바로 멈추고) 한 번 더 받는다."""
        if self.busy:
            self.want = True
            return
        self.busy, self.want = True, False
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        with GROWTH_LOCK:
            self.store.reload()
            self._work_locked()

    def _work_locked(self):
        while True:
            name, key = self.name(), self.store.key()
            msg, setup_err, name_ = "", False, name
            api = NexonApi(key)
            try:
                chars = account_characters(api, self.store)
                names = [c["name"] for c in chars]
                if not name_ or name_ not in names:     # 처음이거나 이름이 바뀐 캐릭터 → 레벨 가장 높은 캐릭터
                    if not chars:
                        raise ApiError("NOT_FOUND", "이 계정에서 캐릭터를 찾지 못했어요.")
                    name_ = chars[0]["name"]
                    self.win.after(0, lambda n=name_: self.set_character(n))
                got = sync(api, self.store, name_, self.set_status)
                if not self.images.fresh(name_):
                    try:
                        img = fetch_image(self.store.char(name_)["info"].get("character_image"))
                        if img is not None:
                            self.images.put(name_, img)
                            self.strip_imgs.pop(name_, None)
                    except Exception:
                        pass
                msg = f"방금 받음 · 지난 기록 {got}일 추가" if got else "방금 받음"
            except ApiError as e:
                msg = error_text(e)
                setup_err = e.name in ("OPENAPI00005", "OPENAPI00006", "NOT_FOUND")
            except Exception as e:
                msg = f"정보를 받지 못했어요 ({e})"
            if not self.exists():
                break
            if not self.want:
                self.win.after(0, lambda m=msg, s=setup_err: self.show_setup(m) if s else self.render(m))
            if not self.want:
                break
            self.want = False
        self.busy = False
        if self.exists():
            self.win.after(100, self.want_visible_thumbs)      # 기록을 다 받은 뒤 보이는 카드 그림

    def _load_thumbs(self, api):
        """보이는 카드의 캐릭터 그림 (캐릭터마다 2번 호출 · 받은 그림은 며칠 동안 다시 안 받음)."""
        done = 0
        while self.thumb_want and not self.want and self.exists():
            n = self.thumb_want.pop(0)
            if not self.need_thumb(n):
                continue
            self.set_status("캐릭터 그림 받는 중…")
            ch = self.store.char(n)
            try:
                if not ch.get("ocid"):
                    ch["ocid"] = api.get("id", character_name=n)["ocid"]
                b = api.get("character/basic", ocid=ch["ocid"])
                if not b.get("character_image"):
                    raise ApiError("OPENAPI00003", "no data")
                ch["info"] = info_of(b)
                img = fetch_image(ch["info"].get("character_image"))
            except ApiError as e:
                if e.name in ("OPENAPI00003", "OPENAPI00004"):
                    ch["no_data_at"] = time.time()
                continue
            except Exception:
                continue
            done += 1
            if img is not None:
                self.images.put(n, img)
                self.strip_imgs.pop(n, None)
                self.win.after(0, lambda n=n: self.set_thumb(n))
        self.store.save()
        self.set_status("방금 받음")

"""큰 창(대시보드): 앱의 지금 상태를 모아 웹 화면(web/)에 보내고, 웹 화면에서 누른 것을 앱에 전한다.

보내는 것은 칸(section)별로 나눠 바뀐 칸만 보낸다. 창이 없거나 최소화돼 있으면 아무것도 안 한다."""
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os
import sys
import time
import webbrowser
from pathlib import Path

import cv2

import sunday
import webview
from character_window import GrowthStore, ImageCache, fmt_power, main_characters

RUNTIME_PAGE = "https://developer.microsoft.com/microsoft-edge/webview2/"     # WebView2 가 없는 PC 에서 안내할 곳
SIZE = (1500, 900)                  # 화면을 그린 기준 크기 (작은 화면에선 통째로 줄인다)
ROWS = (("rune", "룬", "rune"), ("booster", "부스터", "boost"), ("potion", "비약", "potion"),
        ("union", "유니온 버프", "uni"), ("extra", "야누스", "jan"), ("exp", "사냥 멈춤", ""))
BEFORE = (5, 10, 20, 30, 60)
REPEAT = {"rune": (0, 15, 30, 60), "buff": (0, 3, 5, 10)}
IDLE = (15, 30)


def png_uri(bgr):
    ok, buf = cv2.imencode(".png", bgr)
    return "data:image/png;base64," + base64.b64encode(buf).decode() if ok else ""


def file_uri(path):
    try:
        return "data:image/png;base64," + base64.b64encode(Path(path).read_bytes()).decode()
    except OSError:
        return ""


def rune_place(blobs, w, h):
    """미니맵에서 룬이 있는 쪽: '왼쪽 위' · '가운데' · '오른쪽' …"""
    if not blobs or not w or not h:
        return ""
    x, y, bw, bh = blobs[0]
    fx, fy = (x + bw / 2) / w, (y + bh / 2) / h
    side = "왼쪽" if fx < 0.36 else "오른쪽" if fx > 0.64 else "가운데"
    level = "위" if fy < 0.36 else "아래" if fy > 0.64 else ""
    return f"{side} {level}".strip()


class Dashboard:
    def __init__(self, app):
        self.app = app
        self.win = None
        self.sent = {}                  # {칸: 마지막으로 보낸 글}
        self.char_key = None
        self.char_data = None
        self.map_sig, self.map_uri = None, ""
        self.choices = []               # 마지막으로 보여 준 감시할 화면 목록
        self.ask = None
        self.polling = False
        self.opened_at = 0.0
        self.retries = 0
        self.last_push = 0.0
        webview.WebWindow.on_error = staticmethod(self.engine().log_error)

    @staticmethod
    def engine():
        """rune_alert 모듈 (직접 실행하면 __main__ 이라 이름이 다르다)."""
        m = sys.modules.get("__main__")
        return m if hasattr(m, "HuntStats") else sys.modules["rune_alert"]

    # ---- 창
    def visible(self):
        return self.win is not None and self.win.visible()

    def open(self, ask=None):
        """큰 창을 연다. ask: 열자마자 띄울 물음 ("bless" = 축복의 룬 맞추기)."""
        self.ask = ask
        if self.win is not None and self.win.alive():
            self.win.show()
            self.push(force=True)
            self.send_ask()
            return
        e = self.engine()
        loader = e.ASSETS / "WebView2Loader.dll"
        if webview.runtime_version(loader) is None:
            self.no_runtime()
            return
        local = Path(os.environ.get("LOCALAPPDATA") or e.DATA_DIR) / "RuneAlert" / "WebView2"
        try:
            local.mkdir(parents=True, exist_ok=True)
            self.win = webview.WebWindow((e.APP_DIR / "web" / "index.html").as_uri(), loader, local, "룬 알리미", e.APP_ICON,
                                         self.place(), maximized=bool(self.app.cfg.get("win_max")))
            e.set_taskbar_identity(self.win.hwnd, "룬 알리미", str(e.APP_ICON), e.relaunch_command())
            self.sent = {}
            self.opened_at = time.time()
            self.win.show()
            self.win.load()
        except Exception:
            e.log_error("큰 창 열기")
            self.close()
            return
        if not self.polling:
            self.polling = True
            self.poll()

    def place(self):
        """창 자리: 지난번 자리(그 모니터가 아직 있으면), 아니면 화면에 맞는 크기로 가운데."""
        u = webview.user32
        r = self.app.cfg.get("win_rect")
        if isinstance(r, list) and len(r) == 4 and all(isinstance(v, int) for v in r) and r[2] > 300 and r[3] > 200:
            mi = webview.MONITORINFO(cbSize=ctypes.sizeof(webview.MONITORINFO))
            mon = u.MonitorFromPoint(wt.POINT(r[0] + r[2] // 2, r[1] + 20), 0)
            if mon and u.GetMonitorInfoW(mon, ctypes.byref(mi)):
                w = mi.work
                if w.left - 20 <= r[0] and r[0] + r[2] <= w.right + 20 and w.top - 20 <= r[1] and r[1] + r[3] <= w.bottom + 20:
                    return r
        wa = wt.RECT()
        u.SystemParametersInfoW(0x30, 0, ctypes.byref(wa), 0)
        ww, wh = wa.right - wa.left, wa.bottom - wa.top
        try:
            k = (u.GetDpiForSystem() or 96) / 96
        except Exception:
            k = 1.0
        k = min(k, ww * 0.96 / SIZE[0], wh * 0.96 / SIZE[1])
        w, h = int(SIZE[0] * k), int(SIZE[1] * k)
        return [wa.left + (ww - w) // 2, wa.top + (wh - h) // 2, w, h]

    def remember_place(self):
        if self.win is None or not self.win.alive():
            return
        rect = self.win.rect()
        if rect:
            self.app.cfg["win_rect"] = rect
        self.app.cfg["win_max"] = self.win.maximized()

    def close(self, wait=0):
        if self.win is not None:
            self.remember_place()
            self.win.destroy(wait)
            self.win = None
        self.map_sig = None

    def hide_for_capture(self):
        """미니맵을 직접 지정하는 동안 큰 창이 화면을 가리지 않게."""
        self.close(wait=2)

    def no_runtime(self):
        from tkinter import messagebox
        if messagebox.askyesno("룬 알리미", "화면을 그리려면 Microsoft Edge WebView2 가 필요해요 (무료).\n"
                               "받는 곳을 열까요? 설치한 뒤 룬 알리미를 다시 열면 돼요.\n\n"
                               "설치하지 않아도 소리 알림과 작은 창은 계속 작동해요."):
            webbrowser.open(RUNTIME_PAGE)

    def poll(self):
        """웹 창에서 온 일을 처리한다 (창은 다른 스레드에 있고 tkinter 는 여기서만 만질 수 있다)."""
        win = self.win
        if win is None:
            self.polling = False
            return
        try:
            while win.events and self.win is win:
                ev = win.events.popleft()
                if ev[0] == "close":
                    self.app.hide_to_tray()
                elif ev[0] == "ready":
                    self.retries = 0
                    self.push(force=True)
                    self.send_ask()
                elif ev[0] == "size":
                    self.push()
                elif ev[0] == "message":
                    self.handle(ev[1])
                elif ev[0] == "failed":
                    self.failed(ev[1])
            if self.win is not None and time.time() - self.last_push > 1.0:
                self.push()                        # 감시를 쉬는 동안에도 남은 시간·시계는 흐르게
        except Exception:
            self.engine().log_error("큰 창")
        try:
            self.app.root.after(30 if self.visible() else 150, self.poll)
        except Exception:
            self.polling = False

    def failed(self, why):
        """웹 엔진이 죽었다 → 한 번은 조용히 다시 연다."""
        e = self.engine()
        try:
            raise RuntimeError(f"WebView2 {why}")
        except RuntimeError:
            e.log_error("큰 창")
        self.close()
        self.retries += 1
        if self.retries <= 2:
            self.app.root.after(500, self.open)
        else:
            self.retries = 0

    # ---- 보내기
    def post(self, data):
        if self.win is not None:
            self.win.post(data)

    def send_ask(self):
        if self.ask and self.win is not None and self.win.ready:
            self.post({"ask": self.ask})
            self.ask = None

    def toast(self, text):
        self.post({"toast": text})

    def push(self, force=False):
        if self.win is None or not self.win.ready or not (self.visible() or force):
            return
        self.last_push = time.time()
        if force:
            self.sent = {}
        out = {}
        for name, value in self.state().items():
            text = json.dumps(value, ensure_ascii=False)
            if self.sent.get(name) != text:
                self.sent[name] = text
                out[name] = value
        if out:
            self.post(out)

    def state(self):
        e, app, cfg = self.engine(), self.app, self.app.cfg
        now = time.time()
        return {"app": self.app_state(e, app, cfg), "rune": self.rune_state(e, app, cfg, now), "map": self.map_state(app),
                "rows": self.row_state(e, app, cfg, now), "today": self.today_state(e, app),
                "history": {d: [round(r.get("gained_pct", 0) or 0, 3), round(r.get("hunt_seconds", 0) or 0),
                                r.get("sol_erda", 0) or 0, r.get("levels", 0) or 0]
                            for d, r in app.stats.history.items() if d != app.stats.date},
                "character": self.character(e, app, cfg), "sunday": sunday.view(e.DATA_DIR, cfg.get("sunday_seen")),
                "settings": self.setting_state(e, app, cfg)}

    def app_state(self, e, app, cfg):
        t = app.target or {}
        if t.get("kind") == "window":
            source = "MapleStory" if app.is_maple(t) else (t.get("title") or t.get("exe") or "")[:24]
        else:
            source = f"모니터 {t.get('index', 1)}"
        up = app.ui["update"]
        return {"version": e.APP_VERSION, "running": app.running, "state": app.ui["state"], "detail": app.ui["detail"] or "",
                "exp": app.ui["exp"][0], "source": source, "waiting": bool(app.waiting_for_maple),
                "max": bool(self.win and self.win.maximized()), "volume": int(cfg.get("volume", 80)),
                "sound": next((n for n, p in e.list_sounds() if p.stem == cfg.get("sound")), "").split(" (")[0],
                "pip": app.pip is not None, "check": app.ui.get("check", ""),
                "update": up and {"version": up["version"], "notes": up["notes"], "popup": up["popup"], "busy": up["busy"], "msg": up["msg"]}}

    @staticmethod
    def rune_state(e, app, cfg, now):
        used, n = cfg.get("rune_used_at"), cfg.get("bless_count")
        on = app.ui["state"] == "rune"
        left = e.RUNE_COOLDOWN - (now - used) if used else 0
        mm = app.ui["map"]
        return {"on": on, "ago": int(now - app.ui["rune_since"]) if on and app.ui["rune_since"] else 0,
                "place": rune_place(app.ui["blobs"], mm.shape[1], mm.shape[0]) if on and mm is not None else "",
                "used": int(used) if used else None, "left": int(left) if left > 0 and not on else 0,
                "bless": n, "chance": e.bless_chance(n)}

    def map_state(self, app):
        mm = app.ui["map"]
        if mm is None:
            self.map_sig = None
            return {"img": "", "note": app.ui["map_note"], "w": 0, "h": 0, "runes": []}
        edge = 4 if min(mm.shape[:2]) > 30 else 0          # 미니맵의 흰 테두리는 빼고 지도만
        mm = mm[edge:mm.shape[0] - edge, edge:mm.shape[1] - edge]
        sig = (mm.shape, hash(mm.tobytes()))
        if sig != self.map_sig:
            self.map_sig, self.map_uri = sig, png_uri(mm)
        h, w = mm.shape[:2]
        return {"img": self.map_uri, "note": "", "w": w, "h": h,
                "runes": [[round((x - edge + bw / 2) / w, 4), round((y - edge + bh / 2) / h, 4)] for x, y, bw, bh in app.ui["blobs"]]}

    @staticmethod
    def row_state(e, app, cfg, now):
        used = cfg.get("rune_used_at")
        cd = e.RUNE_COOLDOWN - (now - used) if used else 0
        state, exp = app.ui["state"], app.ui["exp"][0]
        out = []
        for key, name, icon in ROWS:
            if key == "rune":
                r = {"on": cfg["rune_enabled"], "before": None, "repeat": cfg["repeat_seconds"], "sound": cfg.get("sound"),
                     "status": state if app.running else "idle", "secs": max(0, int(cd)) if state != "rune" else None}
            elif key == "exp":
                r = {"on": cfg["exp_enabled"], "before": cfg["exp_idle_seconds"], "repeat": cfg["exp_idle_seconds"],
                     "sound": None, "status": exp if app.running else "idle", "secs": None}
            else:
                ps, p = cfg["potion_settings"][key], app.ui["potion"].get(key) or {}
                r = {"on": ps["enabled"], "before": ps["before"], "repeat": ps["repeat"], "sound": ps.get("sound"),
                     "status": p.get("status", "wait") if app.running else "idle", "secs": p.get("secs"),
                     "active": bool(p.get("active"))}
            out.append({"key": key, "name": name, "icon": icon, **r})
        return out

    @staticmethod
    def today_state(e, app):
        s = app.stats.snapshot()
        r = lambda v, n: None if v is None else round(v, n)
        return {"date": app.stats.date, "pct": r(s["pct"], 3), "exp": app.stats.last[0] if app.stats.last else None,
                "gained_pct": r(s["gained_pct"], 3), "gained_exp": s["gained_exp"], "levels": s["levels"],
                "hunt_pct": r(s["hunt_pct"], 3), "seconds": int(s["hunt_seconds"]), "main_seconds": int(s["main_seconds"]),
                "frag": s["sol_erda"], "frag_last": s["frag_last"], "rate_today": r(s["rate_today"], 3),
                "rate_week": r(s["rate_week"], 4), "per_day": r(s["per_day"], 3)}

    # ---- 캐릭터
    def character_changed(self):
        self.char_key = None
        self.push()

    def character(self, e, app, cfg):
        """캐릭터 칸. 파일은 캐릭터가 바뀌었거나 새로 받았을 때만 다시 읽는다."""
        live, main = getattr(app, "live_char", None), cfg.get("nexon_character", "")
        path = e.DATA_DIR / "nexon_growth.json"
        try:
            stamp = path.stat().st_mtime
        except OSError:
            stamp = 0
        key = (live, main, stamp)
        if key == self.char_key:
            return self.char_data
        self.char_key = key
        name = live[0] if live else main
        store, images = GrowthStore(e.DATA_DIR), ImageCache(e.DATA_DIR)
        out = {"name": name, "connected": bool(store.key() or store.data["characters"]), "img": "", "others": [], "level": None,
               "main_level": self.level_of(store.data, main, live)}
        if name:
            ch = store.data["characters"].get(name) or {}
            days = {d: v for d, v in (ch.get("days") or {}).items() if "level" in v}
            acc = next((c for c in store.data.get("account") or [] if c["name"] == name), {})
            info = ch.get("info") or {}
            out.update(img=file_uri(images.path(name)), level=self.level_of(store.data, name, live),
                       world=info.get("world_name") or acc.get("world") or "",
                       job=info.get("character_class") or acc.get("class") or "", guild=info.get("character_guild_name") or "")
            powers = sorted((d, v["power"]) for d, v in days.items() if v.get("power"))
            if powers:                     # 사냥용 장비로 바꿔 입으면 크게 내려간다 → 가장 높았던 값을 보여 준다
                best = max(powers, key=lambda x: (x[1], x[0]))
                out.update(power=fmt_power(best[1]), power_day=best[0], power_now=fmt_power(powers[-1][1]))
            out["others"] = [{"name": c["name"], "level": c["level"], "img": file_uri(images.path(c["name"]))}
                             for c in main_characters(store.data, name)]
        self.char_data = out
        return out

    @staticmethod
    def level_of(data, name, live):
        days = ((data.get("characters") or {}).get(name) or {}).get("days") or {}
        last = max((d for d, v in days.items() if "level" in v), default=None)
        lv = [days[last]["level"]] if last else []
        lv += [c["level"] for c in data.get("account") or [] if c["name"] == name]
        if live and live[0] == name:
            lv.append(live[1])
        return max(lv, default=None)

    @staticmethod
    def setting_state(e, app, cfg):
        return {"startup": e.get_startup(), "auto_start": cfg.get("auto_start", True), "pip": app.pip is not None,
                "pip_frag": cfg.get("pip_frag", True), "pip_size": cfg.get("pip_size", "normal"),
                "pip_alpha": cfg.get("pip_alpha", "normal"), "manual": bool(cfg.get("manual_region")),
                "mode": cfg.get("capture_mode", "wgc"), "remember": bool(cfg.get("remember_source")),
                "before": BEFORE, "repeat": REPEAT, "idle": IDLE,
                "sounds": {"rune": [[p.stem, n] for n, p in e.list_sounds()],
                           **{k: [[s, n] for s, n, _ in e.buff_sound_items(k)] for k in e.BUFF_ROWS}}}

    # ---- 받기: 웹 화면에서 누른 것
    def handle(self, m):
        fn = getattr(self, "do_" + str(m.get("do")), None)
        if fn is None:
            return
        fn(m)
        if self.win is not None:
            self.push()

    def save(self):
        self.engine().save_config(self.app.cfg)

    def do_minimize(self, m):
        self.win.minimize()

    def do_maximize(self, m):
        self.win.toggle_maximize()

    def do_close(self, m):
        self.app.hide_to_tray()

    def do_resize(self, m):
        self.win.start_resize(m.get("edge"))

    def do_toggle(self, m):
        self.app.toggle()

    def do_pip(self, m):
        self.app.toggle_pip()

    def do_volume(self, m):
        v = max(0, min(100, int(m["value"])))
        self.engine().VOLUME["value"] = self.app.cfg["volume"] = v
        if m.get("done"):
            self.save()
            self.engine().alert(self.app.cfg)            # 놓으면 룬 알림 소리로 미리 듣기

    def do_row(self, m):
        """알림 한 줄의 설정 하나: on · before · repeat · sound."""
        e, cfg = self.engine(), self.app.cfg
        key, what, v = m["key"], m["what"], m["value"]
        if key == "rune":
            if what == "on":
                cfg["rune_enabled"] = bool(v)
            elif what == "repeat" and v in REPEAT["rune"]:
                cfg["repeat_seconds"] = v
            elif what == "sound" and v in [p.stem for _, p in e.list_sounds()]:
                cfg["sound"] = v
        elif key == "exp":
            if what == "on":
                cfg["exp_enabled"] = bool(v)
            elif what == "before" and v in IDLE:
                cfg["exp_idle_seconds"] = v
        elif key in cfg["potion_settings"]:
            ps = cfg["potion_settings"][key]
            if what == "on":
                ps["enabled"] = bool(v)
            elif what == "before" and v in BEFORE or what == "repeat" and v in REPEAT["buff"]:
                ps[what] = v
            elif what == "sound" and v in [s for s, _, _ in e.buff_sound_items(key)]:
                ps["sound"] = v
        self.save()
        if what == "sound":
            self.do_play(m)

    def do_play(self, m):
        e, key = self.engine(), m["key"]
        if key == "rune":
            e.alert(self.app.cfg)
        elif key == "exp":
            e.alert_exp()
        elif key in self.app.cfg["potion_settings"]:
            e.alert_potion(key, self.app.cfg["potion_settings"][key].get("sound"))

    def do_setting(self, m):
        e, app, cfg = self.engine(), self.app, self.app.cfg
        key, v = m["key"], m["value"]
        if key == "startup":
            app.toggle_startup()
        elif key in ("auto_start", "pip_frag"):
            cfg[key] = bool(v)
            self.save()
        elif key == "pip":
            app.toggle_pip(bool(v))
        elif key == "pip_size" and v in e.PIP_SCALES:
            cfg[key] = v
            self.save()
            app.rebuild_pip()
        elif key == "pip_alpha" and v in e.PIP_ALPHAS:
            cfg[key] = v
            self.save()
            app.apply_pip_alpha()

    def do_sources(self, m):
        mine = os.getpid()
        self.choices = [s for s in self.app.list_sources() if s["kind"] == "monitor" or self.owner(s["hwnd"]) != mine]
        self.choices.sort(key=lambda s: 0 if self.app.is_maple(s) else 1 if s["kind"] == "window" else 2)
        t = self.app.target or {}
        same = lambda s: s["kind"] == t.get("kind") and (s.get("hwnd") == t.get("hwnd") if s["kind"] == "window" else s["index"] == t.get("index"))
        self.post({"sources": [{"name": "MapleStory" if self.app.is_maple(s) else s["title"] or s["exe"], "sub": self.size_of(s), "now": same(s)}
                               if s["kind"] == "window" else
                               {"name": f"모니터 {s['index']} 전체", "sub": s["size"], "now": same(s)} for s in self.choices]})

    @staticmethod
    def owner(hwnd):
        pid = wt.DWORD()
        webview.user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
        return pid.value

    def size_of(self, s):
        """같은 프로그램 창이 여럿일 때 구분되게 크기도 적는다 (메이플은 작은 보조 창이 따로 있다)."""
        r = None if s.get("minimized") else self.engine().client_rect(s["hwnd"])
        return f"{s['exe']} · {r['width']}×{r['height']}" if r else f"{s['exe']} · 최소화됨"

    def do_source(self, m):
        i = m.get("index")
        if i is None:                                    # 대상은 그대로, 방식만
            src = self.app.target
        elif isinstance(i, int) and 0 <= i < len(self.choices):
            src = self.choices[i]
        else:
            return
        self.app.choose_source(src, m.get("mode"), m.get("remember"))

    def do_region(self, m):
        if m.get("value") == "pick":
            self.app.root.after(50, self.app.pick_manual)
        else:
            self.app.clear_manual()

    def do_reset(self, m):
        self.app.reset_stats()
        self.toast("오늘 기록을 지웠어요")

    def do_rune_used(self, m):
        self.app.mark_rune_used()

    def do_bless(self, m):
        n = m.get("value")
        if n is None or isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 20:
            self.app.cfg["bless_count"] = n
            self.save()

    def do_sunday(self, m):
        """썬데이 안내를 열어 봤다 → 새로 올라왔다는 점을 지운다. page: 공식 페이지를 브라우저로."""
        e = self.engine()
        if m.get("value") == "page":
            webbrowser.open(sunday.page(e.DATA_DIR))
            return
        v = sunday.view(e.DATA_DIR, None)
        if v["on"] and self.app.cfg.get("sunday_seen") != v["id"]:
            self.app.cfg["sunday_seen"] = v["id"]
            self.save()

    def do_character(self, m):
        self.app.open_character()

    def do_update(self, m):
        if m.get("value") == "check":                    # 설정의 업데이트 버튼
            self.app.update_now()
        elif m.get("value") == "seen":                     # 안내창을 한 번 띄웠다 → 큰 창을 다시 열 때 또 띄우지 않게
            if self.app.ui["update"]:
                self.app.ui["update"]["popup"] = False
        elif m.get("value") == "skip":
            self.app.skip_update()
        else:
            self.app.start_update()

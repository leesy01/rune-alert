"""WebView2(Windows 에 들어 있는 엣지 엔진)로 그리는 큰 창. 제목 표시줄 없이 웹 화면이 창 전체를 채운다.

- 다른 라이브러리 없이 ctypes 로 WebView2 를 직접 부른다 (assets/WebView2Loader.dll = 마이크로소프트 배포 파일).
- 창은 tkinter 와 상관없는 순수 Windows 창이고, 전용 스레드에서 자기 메시지를 스스로 돌린다.
  (tkinter 와 같은 스레드에 두면, 창을 만지는 도중 tkinter 창으로 메시지가 흘러가 파이썬이 통째로 죽는다.)
- 다른 스레드에서는 show() · post() 같은 공개 함수만 부른다 → 창 스레드에 맡겨 차례대로 실행된다.
  창에서 생긴 일은 events 에 쌓이고, 앱이 root.after 로 꺼내 처리한다.
"""
import collections
import ctypes
import ctypes.wintypes as wt
import json
import os
import threading
import uuid
from ctypes import HRESULT, POINTER, WINFUNCTYPE, byref, c_int, c_void_p, c_wchar_p

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
dwmapi = ctypes.WinDLL("dwmapi")
ole32 = ctypes.WinDLL("ole32")
kernel32 = ctypes.WinDLL("kernel32")

LRESULT = ctypes.c_ssize_t
WNDPROC = WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", c_int), ("cbWndExtra", c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


class MINMAXINFO(ctypes.Structure):
    _fields_ = [("reserved", wt.POINT), ("maxSize", wt.POINT), ("maxPos", wt.POINT),
                ("minTrack", wt.POINT), ("maxTrack", wt.POINT)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("monitor", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]


def _sig(fn, res, *args):
    fn.restype, fn.argtypes = res, args


_sig(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, c_int, c_int, c_int, c_int,
     wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
_sig(user32.LoadCursorW, wt.HANDLE, wt.HINSTANCE, c_void_p)
_sig(user32.LoadImageW, wt.HANDLE, wt.HINSTANCE, wt.LPCWSTR, wt.UINT, c_int, c_int, wt.UINT)
_sig(user32.SetWindowPos, wt.BOOL, wt.HWND, wt.HWND, c_int, c_int, c_int, c_int, wt.UINT)
_sig(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.SendMessageW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.MonitorFromWindow, wt.HANDLE, wt.HWND, wt.DWORD)
_sig(user32.MonitorFromPoint, wt.HANDLE, wt.POINT, wt.DWORD)
_sig(user32.GetMonitorInfoW, wt.BOOL, wt.HANDLE, POINTER(MONITORINFO))
_sig(user32.GetClientRect, wt.BOOL, wt.HWND, POINTER(wt.RECT))
_sig(user32.GetWindowRect, wt.BOOL, wt.HWND, POINTER(wt.RECT))
for _n in ("IsWindow", "IsIconic", "IsZoomed", "IsWindowVisible", "SetForegroundWindow", "DestroyWindow"):
    _sig(getattr(user32, _n), wt.BOOL, wt.HWND)
_sig(user32.ShowWindow, wt.BOOL, wt.HWND, c_int)
_sig(user32.InvalidateRect, wt.BOOL, wt.HWND, c_void_p, wt.BOOL)
_sig(gdi32.CreateSolidBrush, wt.HANDLE, wt.DWORD)
_sig(kernel32.GetModuleHandleW, wt.HINSTANCE, wt.LPCWSTR)
_sig(dwmapi.DwmExtendFrameIntoClientArea, HRESULT, wt.HWND, c_void_p)
_sig(dwmapi.DwmSetWindowAttribute, HRESULT, wt.HWND, wt.DWORD, c_void_p, wt.DWORD)
_sig(ole32.CoTaskMemFree, None, c_void_p)
_sig(user32.GetMessageW, c_int, POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_sig(user32.TranslateMessage, wt.BOOL, POINTER(wt.MSG))
_sig(user32.DispatchMessageW, LRESULT, POINTER(wt.MSG))

BG = 0x12141C                       # 웹 화면이 뜨기 전 창 바탕 (RGB, style.css 의 --bg 와 같게)
WM_APP_SIZE = 0x8001                # 웹 화면 가장자리를 잡아 크기를 바꿀 때 (wParam = HT 값)
WM_APP_CALL = 0x8002                # 다른 스레드가 맡긴 일이 있다
HT = {"n": 12, "s": 15, "w": 10, "e": 11, "nw": 13, "ne": 14, "sw": 16, "se": 17}


# ---------------------------------------------------------------- COM: 함수 번호는 WebView2.h (1.0.4402) 의 순서
def _call(ptr, index, types=(), *args):
    """COM 개체 ptr 의 index 번째 함수를 부른다."""
    vtbl = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
    return WINFUNCTYPE(HRESULT, c_void_p, *types)(vtbl[index])(ptr, *args)


def _release(ptr):
    if ptr:
        vtbl = ctypes.cast(ptr, POINTER(POINTER(c_void_p))).contents
        WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vtbl[2])(ptr)


def _query(ptr, iid):
    """다른 인터페이스로 (없으면 None). 쓰고 나면 _release."""
    out = c_void_p()
    try:
        _call(ptr, 0, (c_void_p, POINTER(c_void_p)), ctypes.create_string_buffer(uuid.UUID(iid).bytes_le, 16), byref(out))
    except OSError:
        return None
    return out


_IUNKNOWN = uuid.UUID("00000000-0000-0000-c000-000000000046").bytes_le
_QI = WINFUNCTYPE(ctypes.c_long, c_void_p, c_void_p, POINTER(c_void_p))
_REF = WINFUNCTYPE(ctypes.c_ulong, c_void_p)


class Handler:
    """파이썬 함수를 COM 처리기로. WebView2 가 쓰는 동안 사라지지 않게 창이 keep 목록에 들고 있는다."""

    def __init__(self, iid, fn, *types):
        self.iid, self.fn = uuid.UUID(iid).bytes_le, fn
        self._fns = (_QI(self._qi), _REF(lambda p: 2), _REF(lambda p: 1),
                     WINFUNCTYPE(ctypes.c_long, c_void_p, *types)(self._invoke))
        self._vtbl = (c_void_p * 4)(*[ctypes.cast(f, c_void_p) for f in self._fns])
        self._obj = (c_void_p * 1)(ctypes.addressof(self._vtbl))
        self.ptr = c_void_p(ctypes.addressof(self._obj))

    def _qi(self, this, riid, out):
        if ctypes.string_at(riid, 16) in (_IUNKNOWN, self.iid):
            out[0] = this
            return 0
        out[0] = None
        return -2147467262                   # E_NOINTERFACE

    def _invoke(self, _this, *args):
        try:
            self.fn(*args)
        except Exception:
            WebWindow.on_error("웹 화면 처리")
        return 0


def _take_str(p):
    s = ctypes.wstring_at(p) if p else ""
    ole32.CoTaskMemFree(p)
    return s


def runtime_version(loader):
    """설치된 WebView2 버전. 없으면 None."""
    try:
        dll = ctypes.WinDLL(str(loader))
        out = c_void_p()
        fn = dll.GetAvailableCoreWebView2BrowserVersionString
        fn.restype, fn.argtypes = ctypes.c_long, (c_wchar_p, POINTER(c_void_p))
        if fn(None, byref(out)) != 0 or not out.value:
            return None
        return _take_str(out) or None
    except Exception:
        return None


class WebWindow:
    """웹 화면 하나가 꽉 찬 창. events 에 쌓이는 것: ("message", dict) ("close",) ("size",) ("ready",) ("failed", 이유)"""

    CLASS = "RuneAlertDashboard"
    _proc = None                             # 창 종류는 한 번만 등록한다
    _windows = {}
    _creating = threading.local()
    _lock = threading.Lock()
    _graveyard = []
    on_error = staticmethod(lambda where: None)

    def __init__(self, url, loader, data_dir, title, icon, rect, minimum=(900, 540), maximized=False):
        self.url, self.loader, self.data_dir = url, str(loader), str(data_dir)
        self.title, self.icon, self.first_rect = title, str(icon), rect
        self.minimum = minimum               # 배율 100% 일 때의 최소 크기
        self.maximized_first = maximized
        self.events, self.calls = collections.deque(), collections.deque()
        self.keep, self.env, self.ctrl, self.web = [], None, None, None
        self.ready = self.closing = False
        self.hwnd = None
        made = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(made,), daemon=True, name="dashboard")
        self.thread.start()
        made.wait(10)
        if not self.hwnd:
            raise RuntimeError("창을 만들지 못했어요")

    def _run(self, made):
        """창 스레드: 창을 만들고, 없어질 때까지 메시지를 돌린다."""
        ole32.OleInitialize(None)
        try:
            try:
                self._create()
            finally:
                made.set()
            msg = wt.MSG()
            while user32.GetMessageW(byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(byref(msg))
                user32.DispatchMessageW(byref(msg))
        except Exception:
            WebWindow.on_error("창 스레드")
        finally:
            self.hwnd = None
            ole32.OleUninitialize()

    def _call_on_window(self, fn, *args):
        """창 스레드에서 fn(*args) 를 실행하게 맡긴다 (기다리지 않음)."""
        self.calls.append((fn, args))
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP_CALL, 0, 0)

    def _create(self):
        with WebWindow._lock:
            self._register()
        x, y, w, h = self.first_rect
        WebWindow._creating.window = self
        # WS_OVERLAPPEDWINDOW: 그림자·화면 끝에 붙이기·최소화 애니메이션은 Windows 것 그대로
        hwnd = user32.CreateWindowExW(0, self.CLASS, self.title, 0x00CF0000, x, y, w, h, None, None,
                                      kernel32.GetModuleHandleW(None), None)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        WebWindow._windows[hwnd] = self
        WebWindow._creating.window = None
        self.hwnd = hwnd
        for big, size in ((1, 32), (0, 16)):
            ico = user32.LoadImageW(None, self.icon, 1, size, size, 0x10)
            if ico:
                user32.SendMessageW(self.hwnd, 0x80, big, ico)
        dark = c_int(1)
        for attr in (20, ):                  # 어두운 테두리
            try:
                dwmapi.DwmSetWindowAttribute(self.hwnd, attr, byref(dark), 4)
            except OSError:
                pass
        try:
            dwmapi.DwmExtendFrameIntoClientArea(self.hwnd, (c_int * 4)(0, 0, 1, 0))   # 그림자
        except OSError:
            pass
        user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x37)    # 제목 표시줄 없앤 것을 바로 반영

    # ---- 창
    @classmethod
    def _register(cls):
        if cls._proc:
            return
        cls._proc = WNDPROC(cls._wndproc)
        r, g, b = BG >> 16, BG >> 8 & 255, BG & 255
        wc = WNDCLASS(0, cls._proc, 0, 0, kernel32.GetModuleHandleW(None), None, user32.LoadCursorW(None, 32512),
                      gdi32.CreateSolidBrush(r | g << 8 | b << 16), None, cls.CLASS)
        if not user32.RegisterClassW(byref(wc)):
            raise ctypes.WinError(ctypes.get_last_error())

    @staticmethod
    def _wndproc(hwnd, msg, wp, lp):
        self = WebWindow._windows.get(hwnd) or getattr(WebWindow._creating, "window", None)
        try:
            r = self._message(hwnd, msg, wp, lp) if self is not None else None
        except Exception:
            WebWindow.on_error("창 메시지 처리")
            r = None
        return user32.DefWindowProcW(hwnd, msg, wp, lp) if r is None else r

    def _message(self, hwnd, msg, wp, lp):
        if msg == 0x83 and wp:                                    # WM_NCCALCSIZE: 창 전체를 안쪽으로 (제목 표시줄 없음)
            if user32.IsZoomed(hwnd):                             # 최대화하면 창이 화면보다 조금 커진다 → 작업 영역에 맞춤
                rc = ctypes.cast(lp, POINTER(wt.RECT)).contents
                work = self.monitor(hwnd).work
                rc.left, rc.top, rc.right, rc.bottom = work.left, work.top, work.right, work.bottom
            return 0
        if msg == 0x24:                                           # WM_GETMINMAXINFO
            k = self.scale(hwnd)
            work = self.monitor(hwnd).work
            mm = ctypes.cast(lp, POINTER(MINMAXINFO)).contents
            mm.minTrack.x = min(int(self.minimum[0] * k), work.right - work.left)
            mm.minTrack.y = min(int(self.minimum[1] * k), work.bottom - work.top)
            return 0
        if msg == 0x05:                                           # WM_SIZE
            if self.ctrl:
                _call(self.ctrl, 4, (wt.BOOL,), wp != 1)          # 최소화하면 그리기를 멈춘다
                if wp != 1:
                    self._fit()
            self.events.append(("size",))
            return 0
        if msg == 0x03:                                           # WM_MOVE
            if self.ctrl:
                _call(self.ctrl, 23)
            return None
        if msg == 0x07:                                           # WM_SETFOCUS
            if self.ctrl:
                try:
                    _call(self.ctrl, 12, (c_int,), 0)
                except OSError:
                    pass
            return 0
        if msg == 0x02E0:                                         # WM_DPICHANGED: 배율이 다른 모니터로 옮김
            rc = ctypes.cast(lp, POINTER(wt.RECT)).contents
            user32.SetWindowPos(hwnd, None, rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top, 0x14)
            return 0
        if msg == 0x10:                                           # WM_CLOSE
            self.events.append(("close",))
            return 0
        if msg == WM_APP_SIZE:                                    # 가장자리를 잡았다 → Windows 의 크기 조절로 넘긴다
            user32.ReleaseCapture()
            return user32.DefWindowProcW(hwnd, 0xA1, wp, lp)      # WM_NCLBUTTONDOWN
        if msg == 0x86:                                           # WM_NCACTIVATE: 옛 제목 표시줄이 비치지 않게
            return user32.DefWindowProcW(hwnd, msg, wp, -1)
        if msg == WM_APP_CALL:
            while self.calls:
                fn, args = self.calls.popleft()
                try:
                    fn(*args)
                except Exception:
                    WebWindow.on_error("큰 창에 맡긴 일")
            return 0
        if msg == 0x02:                                           # WM_DESTROY → 창 스레드도 끝
            WebWindow._windows.pop(hwnd, None)
            user32.PostQuitMessage(0)
        return None

    @staticmethod
    def monitor(hwnd):
        mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), byref(mi))
        return mi

    @staticmethod
    def scale(hwnd):
        try:
            return (user32.GetDpiForWindow(hwnd) or 96) / 96
        except Exception:
            return 1.0

    def _fit(self):
        rc = wt.RECT()
        user32.GetClientRect(self.hwnd, byref(rc))
        _call(self.ctrl, 6, (wt.RECT,), rc)

    def rect(self):
        """보통 크기일 때의 자리 (x, y, 폭, 높이). 최대화·최소화 중이면 None."""
        if not self.alive() or user32.IsIconic(self.hwnd) or user32.IsZoomed(self.hwnd):
            return None
        rc = wt.RECT()
        user32.GetWindowRect(self.hwnd, byref(rc))
        return [rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top]

    def alive(self):
        return bool(self.hwnd) and bool(user32.IsWindow(self.hwnd))

    def visible(self):
        return self.alive() and bool(user32.IsWindowVisible(self.hwnd)) and not user32.IsIconic(self.hwnd)

    def maximized(self):
        return self.alive() and bool(user32.IsZoomed(self.hwnd))

    def show(self):
        self._call_on_window(self._show)

    def _show(self):
        if user32.IsIconic(self.hwnd):
            user32.ShowWindow(self.hwnd, 9)                       # SW_RESTORE
        elif not user32.IsWindowVisible(self.hwnd):
            user32.ShowWindow(self.hwnd, 3 if self.maximized_first else 5)
        user32.SetForegroundWindow(self.hwnd)

    def minimize(self):
        self._call_on_window(lambda: user32.ShowWindow(self.hwnd, 6))

    def toggle_maximize(self):
        self._call_on_window(lambda: user32.ShowWindow(self.hwnd, 9 if user32.IsZoomed(self.hwnd) else 3))

    def start_resize(self, edge):
        """웹 화면 가장자리를 잡았다 → Windows 의 크기 조절로 넘긴다."""
        pt = wt.POINT()
        user32.GetCursorPos(byref(pt))
        if edge in HT and not self.maximized():
            user32.PostMessageW(self.hwnd, WM_APP_SIZE, HT[edge], (pt.y & 0xFFFF) << 16 | pt.x & 0xFFFF)

    # ---- WebView2
    def load(self):
        """웹 화면을 만든다 (끝나면 events 에 "ready")."""
        self._call_on_window(self._load)

    def _load(self):
        os.environ["WEBVIEW2_DEFAULT_BACKGROUND_COLOR"] = f"0xFF{BG:06X}"       # 뜨기 전 하얗게 번쩍이지 않게
        dll = ctypes.WinDLL(self.loader)
        fn = dll.CreateCoreWebView2EnvironmentWithOptions
        fn.restype, fn.argtypes = ctypes.c_long, (c_wchar_p, c_wchar_p, c_void_p, c_void_p)
        h = self._handler("4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d", self._on_env, ctypes.c_long, c_void_p)
        hr = fn(None, self.data_dir, None, h.ptr)
        if hr != 0:
            self.events.append(("failed", f"환경 {hr & 0xFFFFFFFF:08X}"))

    def _handler(self, iid, fn, *types):
        h = Handler(iid, fn, *types)
        self.keep.append(h)
        return h

    def _on_env(self, hr, env):
        if hr != 0 or not env:
            self.events.append(("failed", f"환경 {hr & 0xFFFFFFFF:08X}"))
            return
        if self.closing:
            return
        self.env = c_void_p(env)
        _call(self.env, 1)                                        # AddRef
        h = self._handler("6c4819f3-c9b7-4260-8127-c9f5bde7f68c", self._on_ctrl, ctypes.c_long, c_void_p)
        _call(self.env, 3, (wt.HWND, c_void_p), self.hwnd, h.ptr)

    def _on_ctrl(self, hr, ctrl):
        if hr != 0 or not ctrl:
            if not self.closing:
                self.events.append(("failed", f"화면 {hr & 0xFFFFFFFF:08X}"))
            return
        ctrl = c_void_p(ctrl)
        if self.closing:                                          # 만드는 사이 창을 닫았다
            _call(ctrl, 24)
            return
        _call(ctrl, 1)
        self.ctrl = ctrl
        web = c_void_p()
        _call(ctrl, 25, (POINTER(c_void_p),), byref(web))
        self.web = web
        st = c_void_p()
        _call(web, 3, (POINTER(c_void_p),), byref(st))
        debug = bool(os.environ.get("RUNE_ALERT_DEVTOOLS"))
        for index, on in ((14, debug), (12, debug), (10, False), (18, False)):   # 오른쪽 클릭 메뉴·개발자 도구·상태 줄·확대 끔
            _call(st, index, (wt.BOOL,), on)
        for iid, index, on in (("fdb5ab74-af33-4854-84f0-0a631deb5eba", 24, debug),     # Ctrl+R 같은 브라우저 단축키 끔
                               ("0528a73b-e92d-49f4-927a-e547dddaa37d", 38, True)):     # CSS app-region: drag 로 창 옮기기
            s = _query(st, iid)
            if s:
                _call(s, index, (wt.BOOL,), on)
                _release(s)
        _release(st)
        token = ctypes.c_int64()
        for index, iid, fn in ((34, "57213f19-00e6-49fa-8e07-898ea01ecbd2", self._on_message),
                               (7, "9adbe429-f36d-432b-9ddc-f8881fbd76e3", self._on_navigate),
                               (44, "d4c185fe-c81c-4989-97af-2d3fa7ab5651", self._on_new_window),
                               (25, "79e0aea4-990b-42d9-aa1d-0fcc2e5bc7f1", self._on_crash)):
            h = self._handler(iid, fn, c_void_p, c_void_p)
            _call(web, index, (c_void_p, c_void_p), h.ptr, byref(token))
        self._fit()
        _call(ctrl, 4, (wt.BOOL,), True)
        _call(web, 5, (c_wchar_p,), self.url)

    def _on_message(self, _sender, args):
        p = c_void_p()
        _call(args, 4, (POINTER(c_void_p),), byref(p))
        m = json.loads(_take_str(p))
        if not isinstance(m, dict):
            return
        if m.get("do") == "ready":
            self.ready = True
            self.events.append(("ready",))
        else:
            self.events.append(("message", m))

    def _on_navigate(self, _sender, args):
        """우리 화면 말고 다른 주소로는 안 간다."""
        p = c_void_p()
        _call(args, 3, (POINTER(c_void_p),), byref(p))
        if _take_str(p).split("#")[0].split("?")[0].lower() != self.url.split("?")[0].lower():
            _call(args, 8, (wt.BOOL,), True)

    def _on_new_window(self, _sender, args):
        _call(args, 6, (wt.BOOL,), True)

    def _on_crash(self, _sender, args):
        kind = c_int()
        _call(args, 3, (POINTER(c_int),), byref(kind))
        if kind.value in (0, 1):                                  # 엔진 전체 또는 화면이 죽음 → 다시 만들어야 함
            self.ready = False
            self.events.append(("failed", f"멈춤 {kind.value}"))

    def post(self, data):
        if self.ready:
            self._call_on_window(self._post, json.dumps(data, ensure_ascii=False))

    def _post(self, text):
        if self.web and self.ready:
            _call(self.web, 32, (c_wchar_p,), text)

    def destroy(self, wait=0):
        """창과 엔진을 모두 없앤다 (트레이에 있는 동안 메모리를 안 쓰게)."""
        self.closing, self.ready = True, False
        self._call_on_window(self._destroy)
        if wait:
            self.thread.join(wait)

    def _destroy(self):
        if self.ctrl:
            try:
                _call(self.ctrl, 24)
            except OSError:
                pass
        for p in (self.web, self.ctrl, self.env):
            _release(p)
        self.web = self.ctrl = self.env = None
        WebWindow._graveyard = WebWindow._graveyard[-40:] + self.keep     # 늦게 오는 콜백 대비
        user32.DestroyWindow(self.hwnd)

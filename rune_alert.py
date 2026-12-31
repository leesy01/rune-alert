"""메이플스토리 룬 알리미

- 감시할 앱(창) 또는 모니터를 목록에서 고른다. MapleStory.exe 창이 있으면 자동으로 기본 선택.
- 고른 화면에서 미니맵(밝은 회색 테두리의 지도 칸)을 자동으로 찾아 따라가고,
  미니맵 안에 룬 아이콘(보라색 마름모)이 나타나면 "룬이 생성되었습니다" 목소리로 알린다.
- 게임 메모리/입력에는 손대지 않고 화면 픽셀만 읽는다.
"""

import collections
import ctypes
import ctypes.wintypes as wt
import json
import math
import re
import os
import shutil
import statistics
import tempfile
import urllib.request
import zipfile
# numpy(OpenBLAS)가 CPU 수만큼 계산용 메모리를 미리 잡는다(수백 MB). 이 앱은 큰 계산이 없어 1개면 충분.
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
import subprocess
import sys
import threading
import time
import tkinter as tk
import winsound
from pathlib import Path

import customtkinter as ctk
from share_dialog import ShareDialog, fit, window_thumbnail
from character_window import CharacterWindow, portrait_summary, fetch_portrait
import cv2
cv2.setNumThreads(1)
import mss
import numpy as np
from PIL import Image, ImageTk

try:
    import pystray                    # 창을 닫아도 작업 표시줄 오른쪽 아래(트레이)에서 계속 감시
except Exception:
    pystray = None

try:
    from windows_capture import WindowsCapture   # 가려진 창도 그 창 화면만 받아오는 Windows 그래픽 캡처
except Exception:
    WindowsCapture = None

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("RuneAlert.App")
except Exception:
    pass

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

APP_VERSION = os.environ.get("RUNE_ALERT_PRETEND_VERSION") or "1.2.10"   # 올릴 때마다 Release 태그와 맞춘다
UPDATE_API = "https://api.github.com/repos/leesy01/rune-alert-releases/releases/latest"   # 배포 전용 공개 저장소
APP_DIR = Path(__file__).resolve().parent      # 그림 · 소리 (exe 로 묶으면 그 안의 _internal)
# 설정 · 사냥 기록은 exe 옆에 둔다 (exe 로 묶었을 때도 지워지지 않게)
DATA_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else APP_DIR
ERROR_LOG = DATA_DIR / "errors.txt"     # 감시 중 난 오류 (창 없이 켜면 오류가 화면에 안 보여서)
APP_ICON = APP_DIR / "icon.ico"


def _use_app_icon(win):
    """customtkinter 는 창마다 0.2초 뒤 자기 파란 아이콘을 붙인다 → 모든 창(PIP·설정 창 포함)에 앱 아이콘을 붙이게 바꿈.
    창이 여럿이면 작업 표시줄은 한 버튼으로 묶고 그중 한 창의 아이콘을 보여 줘서, 하나라도 빠지면 파란 네모가 나옴.
    작업 표시줄 이름·아이콘(창 속성)도 같이 붙인다 — 메인 창에만 붙이면, 자동 실행으로 메인 창 없이
    PIP 만 떠 있을 때 버튼이 "Python" 그림으로 나왔음."""
    try:
        if APP_ICON.exists():
            win.iconbitmap(str(APP_ICON))
    except Exception:
        pass
    _apply_taskbar_identity(win)


def relaunch_command():
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    return f'"{Path(sys.executable).resolve()}" "{Path(__file__).resolve()}"'


def _apply_taskbar_identity(win):
    """창의 바깥 창(작업 표시줄 버튼 주인)에 룬 알리미 이름·아이콘을 붙인다.
    바깥 창은 처음 보일 때 생기므로(숨긴 채 만든 창은 아직 없음) 보일 때(<Map>)마다 다시 확인."""
    if not APP_ICON.exists():
        return

    def apply(_e=None):
        try:
            hwnd = user32.GetParent(win.winfo_id())
        except Exception:
            return
        if hwnd and getattr(win, "_identity_hwnd", None) != hwnd:   # 창마다 (다시 만든 바깥 창이면 다시)
            win._identity_hwnd = hwnd
            set_taskbar_identity(hwnd, "룬 알리미", str(APP_ICON), relaunch_command())

    try:
        if not getattr(win, "_identity_bound", False):
            win._identity_bound = True
            win.bind("<Map>", apply, add="+")
        apply()
    except Exception:
        pass


ctk.CTk._windows_set_titlebar_icon = _use_app_icon
ctk.CTkToplevel._windows_set_titlebar_icon = _use_app_icon


class _PropVariant(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("ptr", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


class _PropKey(ctypes.Structure):
    _fields_ = [("fmtid", ctypes.c_byte * 16), ("pid", ctypes.c_ulong)]


def set_taskbar_identity(hwnd, name, icon, command):
    """작업 표시줄 버튼 이름(기본은 "Python")·아이콘을 창 속성으로 지정 (IPropertyStore, comtypes 없이 vtable 직접 호출)."""
    try:
        import uuid
        shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32
        iid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99").bytes_le)
        store = ctypes.c_void_p()
        if shell32.SHGetPropertyStoreForWindow(wt.HWND(hwnd), ctypes.byref(iid), ctypes.byref(store)) != 0:
            return
        vtbl = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
        set_value = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_PropKey), ctypes.POINTER(_PropVariant))(vtbl[6])
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
        fmtid = uuid.UUID("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3").bytes_le      # PKEY_AppUserModel_*
        keep = []
        for pid, text in ((5, "RuneAlert.App"), (2, command), (3, f"{icon},0"), (4, name)):   # ID · RelaunchCommand · Icon · DisplayName
            key = _PropKey((ctypes.c_byte * 16).from_buffer_copy(fmtid), pid)
            buf = ctypes.create_unicode_buffer(text)
            keep.append(buf)
            set_value(store, ctypes.byref(key), ctypes.byref(_PropVariant(31, 0, 0, 0, ctypes.cast(buf, ctypes.c_void_p))))  # VT_LPWSTR
        release(store)
    except Exception:
        pass


def log_error(where):
    import traceback
    try:
        if ERROR_LOG.exists() and ERROR_LOG.stat().st_size > 512 * 1024:   # 너무 커지면 새로
            ERROR_LOG.unlink()
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {where}\n{traceback.format_exc()}\n")
    except Exception:
        pass


_write_lock = threading.Lock()


def write_safely(path, text):
    """옆에 새로 쓴 뒤 바꿔치기한다: 저장하는 중에 PC 가 꺼져도 원래 파일이 깨지지 않게."""
    with _write_lock:
        tmp = path.with_name(path.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as fp:
                fp.write(text)
                fp.flush()
                os.fsync(fp.fileno())
            tmp.replace(path)
        except OSError:                 # 백신 등이 파일을 잡고 있으면 예전처럼 바로 쓴다
            path.write_text(text, encoding="utf-8")


CONFIG_PATH = DATA_DIR / "config.json"
SOUNDS_DIR = APP_DIR / "sounds"     # 여기에 .wav 를 넣으면 알림 소리 목록에 나타난다
EXP_VOICE = APP_DIR / "voices" / "exp_stop.wav"   # "경험치가 오르지 않고 있어요!" (MeloTTS 목소리)
DEFAULT_EXE = "maplestory.exe"

DEFAULT_CONFIG = {
    "source": None,             # 마지막으로 고른 대상 {"kind": "window", "exe", "title"} / {"kind": "monitor", "index"}
    "manual_region": None,      # 미니맵을 직접 지정한 경우 그 영역
    "minimap_border": [228, 228, 228],  # 미니맵 지도 칸 테두리 색 (BGR)
    "hsv_low": [136, 110, 220],  # 룬 마름모 색 범위 (OpenCV HSV). 실제 색 BGR(255,102,221) = HSV(143,153,255)
    "hsv_high": [150, 200, 255],
    "blob_min_area": 12,
    "blob_max_area": 120,
    "interval": 0.4,
    "repeat_seconds": 30,
    "sound": "voice",
    "rune_enabled": True,       # 룬 알림 켜기/끄기
    "exp_enabled": False,       # 사냥 확인(경험치) 켜기/끄기
    "exp_idle_seconds": 30,     # 이 시간 동안 경험치가 안 오르면 알림
    "skip_version": "",         # 업데이트 창에서 "이 버전 건너뛰기" 한 버전
    "potion_enabled": True,     # (예전 설정, 지금은 potion_settings 사용)
    "potion_settings": {        # 비약별 알림: 켜짐, 몇 초 전에 알릴지, 반복 간격(0 = 안 함)
        # sound: 'voice' = 그 줄 목소리, 아니면 sounds 폴더의 소리 이름 (chime, marimba …)
        "all": {"enabled": True, "before": 10, "repeat": 0, "sound": "voice"},     # 초록·노랑 비약 + 유니온 버프 함께
        "booster": {"enabled": True, "before": 10, "repeat": 0, "sound": "voice"},  # 부스터 (100초 동안 몹이 더 나옴)
        "extra": {"enabled": True, "before": 10, "repeat": 0, "sound": "voice"},    # 야누스 (보라 동그라미 아이콘)
    },
    "auto_start": True,         # 앱을 켜면 바로 감시 시작
    "volume": 80,               # 모든 알림 소리 크기 (0~100, 80 = 원래 크기)
    "capture_mode": "wgc",      # wgc = 기본 공유(창 직접), screen = 호환 공유(화면 그대로)
    "remember_source": False,   # 이 설정 기억하기
    "use_voice": False,
    "voice_text": "룬이 나타났어요",
    "pip_enabled": False,       # 작은 창(PIP)으로 룬까지 남은 시간 · 부스터 보기
    "pip_pos": None,            # PIP 창 위치 [x, y]
    "pip_size": "normal",       # PIP 크기 (PIP_SCALES)
    "pip_alpha": "normal",      # PIP 투명도 (PIP_ALPHAS)
    "pip_frag": True,           # PIP 에 오늘 조각 줄 보이기
    "nexon_character": "",      # 내 캐릭터 창에서 고른 캐릭터 (넥슨 오픈 API)
    "nexon_world": None,        # 내 캐릭터 창 서버 고르기: None = 지금 캐릭터의 서버, "" = 전체
    "rune_used_at": None,       # 마지막으로 룬을 쓴 시각 (앱을 다시 켜도 15분 세기를 이어 간다)
    "bless_count": None,        # 축복의 룬을 먹은 뒤 푼 일반 룬 수 (None = 아직 모름, 축복의 룬을 먹으면 0부터)
    "bless_at": None,           # 마지막으로 축복의 룬을 먹은 시각
}

PIP_SCALES = {"small": 0.8, "normal": 1.0, "large": 1.25, "xlarge": 1.5}   # 설정 → PIP 크기
PIP_ALPHAS = {"solid": 1.0, "normal": 0.93, "light": 0.8, "lighter": 0.65}   # 설정 → PIP 투명도

# 축복의 룬: 일반 룬을 4번 푼 뒤부터 나올 수 있고, 안 나오면 확률이 오르다 8번째에 꼭 나온다 (나무위키 표)
BLESS_CHANCE = {4: 50, 5: 60, 6: 75}     # {축복 뒤 푼 일반 룬 수: 다음 룬이 축복일 확률 %}, 7 이상 = 100


def bless_chance(n):
    """축복의 룬 뒤 일반 룬을 n번 풀었을 때 다음 룬이 축복일 확률(%). 모르면 None."""
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        return None
    return 0 if n < 4 else BLESS_CHANCE.get(n, 100)


# ---------------------------------------------------------------- 시작 프로그램 (Windows 를 켜면 같이 켜기)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "RuneAlert"
STARTUP_ARG = "--startup"       # 이걸 달고 켜지면 창 없이 트레이로 조용히 시작


def startup_command():
    """시작 프로그램에 넣을 명령: exe 면 exe, 소스면 pythonw 로 rune_alert.py."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" {STARTUP_ARG}'
    exe = Path(sys.executable).resolve()
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{Path(__file__).resolve()}" {STARTUP_ARG}'


def get_startup():
    """시작 프로그램에 등록돼 있는지 (레지스트리 HKCU Run)."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
        return True
    except OSError:
        return False


def set_startup(on):
    """시작 프로그램 등록/해제. 성공하면 True."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, startup_command())
            else:
                try:
                    winreg.DeleteValue(k, RUN_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        log_error("set_startup")
        return False


# ---------------------------------------------------------------- 설정

def _fits(default, v):
    """설정 값이 기본값과 같은 종류인지 (깨진 설정 파일로 앱이 안 죽게)."""
    if default is None:
        return True
    if isinstance(default, bool):
        return isinstance(v, bool)
    if isinstance(default, (int, float)):
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return isinstance(v, type(default))


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.exists():
        try:
            saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cfg.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG and _fits(DEFAULT_CONFIG[k], v)})
            ps = {k: dict(v) for k, v in DEFAULT_CONFIG["potion_settings"].items()}
            for k, v in (saved.get("potion_settings") or {}).items():
                if k in ps and isinstance(v, dict):
                    ps[k].update({kk: vv for kk, vv in v.items() if kk in ps[k] and _fits(ps[k][kk], vv)})
            cfg["potion_settings"] = ps
        except Exception:
            pass
    return cfg


def save_config(cfg):
    write_safely(CONFIG_PATH, json.dumps(cfg, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- 알림 소리

SOUND_NAMES = {             # sounds 폴더의 파일 → 목록에 보일 이름 (이 순서대로 보인다)
    "voice": "목소리 (룬이 나타났어요!)",
    "marimba": "마림바 (도미솔도)",
    "bell": "맑은 종",
    "sparkle": "반짝",
    "dingdong": "딩동",
    "chime": "띠링 띠링",
    "voice_robot": "기계 목소리 (룬이 생성되었습니다)",
    "faaah": "faaah",
    "bryy": "브리",
    "unayaha": "우나야하",
    "wula": "울라",
}


def list_sounds():
    """(보일 이름, 파일 경로) 목록. 기본 소리 먼저, 직접 넣은 wav 는 파일 이름 그대로."""
    files = sorted(SOUNDS_DIR.glob("*.wav"))
    order = list(SOUND_NAMES)
    files.sort(key=lambda f: (order.index(f.stem) if f.stem in order else len(order), f.stem))
    return [(SOUND_NAMES.get(f.stem, f.stem), f) for f in files]


def sound_file(cfg):
    sounds = list_sounds()
    for name, path in sounds:
        if path.stem == cfg.get("sound"):
            return path
    return sounds[0][1] if sounds else None


def speak(text):
    safe = text.replace("'", "''")
    cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        f"$s.Speak('{safe}')"
    )
    subprocess.Popen(["powershell", "-NoProfile", "-Command", cmd],
                     creationflags=subprocess.CREATE_NO_WINDOW)


_play_lock = threading.Lock()
VOLUME = {"value": 80}          # 앱에서 바꾸면 바로 적용
_wav_cache = {}


def _scaled_wav(path, volume):
    """wav 파일을 소리 크기에 맞게 키우거나 줄인 메모리 wav (80 = 원래 크기)."""
    key = (str(path), volume)
    if key not in _wav_cache:
        import io, wave
        with wave.open(str(path), "rb") as w:
            params, frames = w.getparams(), w.readframes(w.getnframes())
        data = np.frombuffer(frames, np.int16).astype(np.float32) * (volume / 80.0)
        peak = float(np.abs(data).max()) if data.size else 0.0
        if peak > 32000:                       # 원래 큰 소리는 깨지지 않게 최대치에서 멈춤
            data *= 32000 / peak
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setparams(params)
            w.writeframes(np.clip(data, -32768, 32767).astype(np.int16).tobytes())
        if len(_wav_cache) > 30:
            _wav_cache.clear()
        _wav_cache[key] = buf.getvalue()
    return _wav_cache[key]


def play_sound(path):
    def run():
        with _play_lock:                       # 룬/사냥 알림이 겹치면 차례대로
            try:
                if path is None or not Path(path).exists():
                    raise FileNotFoundError
                vol = int(VOLUME["value"])
                if vol <= 0:
                    return
                try:
                    winsound.PlaySound(_scaled_wav(path, vol), winsound.SND_MEMORY)
                except Exception:
                    winsound.PlaySound(str(path), winsound.SND_FILENAME)
            except Exception:
                winsound.MessageBeep()
    threading.Thread(target=run, daemon=True).start()


def alert(cfg):
    """룬 알림 소리."""
    play_sound(sound_file(cfg))


def alert_exp():
    """사냥(경험치) 멈춤 알림 소리."""
    play_sound(EXP_VOICE)


# ---------------------------------------------------------------- 창 / 모니터 목록

def process_exe(hwnd, full_path=False):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    hproc = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not hproc:
        return "?"
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wt.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return buf.value if full_path else os.path.basename(buf.value)
        return "?"
    finally:
        kernel32.CloseHandle(hproc)


def client_rect(hwnd):
    """창의 게임 화면(클라이언트) 영역을 화면 좌표로. 최소화/닫힘이면 None."""
    if not user32.IsWindow(hwnd) or user32.IsIconic(hwnd):
        return None
    rect = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    if rect.right < 50 or rect.bottom < 50:
        return None
    return {"left": pt.x, "top": pt.y, "width": rect.right, "height": rect.bottom}


def list_windows():
    """보이는 창 목록: [{"hwnd", "title", "exe", "area"}] (MapleStory.exe 먼저, 그다음 큰 창 순)."""
    out = []
    own_pid = kernel32.GetCurrentProcessId()

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own_pid:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        rect = wt.RECT()
        user32.GetClientRect(hwnd, ctypes.byref(rect))
        minimized = bool(user32.IsIconic(hwnd))
        if not minimized and (rect.right < 200 or rect.bottom < 200):
            return True
        path = process_exe(hwnd, full_path=True)
        exe = os.path.basename(path)
        if exe.lower() in ("textinputhost.exe", "explorer.exe", "applicationframehost.exe"):
            return True
        out.append({"hwnd": hwnd, "title": buf.value, "exe": exe, "path": path,
                    "area": rect.right * rect.bottom, "minimized": minimized})
        return True

    user32.EnumWindows(cb, 0)
    out.sort(key=lambda w: (w["exe"].lower() != DEFAULT_EXE, -w["area"]))
    return out


def find_window_by_exe(exe, title=None):
    """같은 exe의 창 중 가장 큰 것 (같은 이름 보조 창이 있을 수 있음). 제목이 같으면 우선."""
    cands = [w for w in list_windows() if w["exe"].lower() == exe.lower() and not w["minimized"]]
    if not cands:
        return None
    cands.sort(key=lambda w: (title is not None and w["title"] != title, -w["area"]))
    return cands[0]["hwnd"]


# ---------------------------------------------------------------- 미니맵 / 룬 감지

def border_mask(img_bgr, color, tol=4):
    """세 색 모두 color 와 tol 이내인 픽셀 = 1 (inRange 가 같은 계산을 훨씬 빨리 한다)."""
    c = np.array(color, int)
    lo, hi = np.clip(c - tol, 0, 255).astype(np.uint8), np.clip(c + tol, 0, 255).astype(np.uint8)
    return cv2.inRange(img_bgr, lo, hi) // 255


def find_minimap(img_bgr, cfg):
    """화면에서 미니맵 지도 칸의 (x, y, w, h). 밝은 회색 2px 테두리로 된 속이 빈 사각형을 찾는다."""
    mask = border_mask(img_bgr, cfg["minimap_border"])
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    best = None
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if w < 60 or h < 30:
            continue
        perimeter_px = 2 * (w + h) * 2          # 두께 2px 테두리일 때 픽셀 수
        if not (0.6 <= area / perimeter_px <= 1.3):  # 꽉 찬 덩어리가 아니라 테두리만 있는 것
            continue
        if best is None or w * h > best[2] * best[3]:
            best = (int(x), int(y), int(w), int(h))
    return best


def minimap_still_there(img_bgr, cfg):
    """잘라낸 미니맵 칸의 위/아래 테두리가 그대로 있는지 (옮겨졌거나 닫혔는지 확인용)."""
    mask = border_mask(img_bgr, cfg["minimap_border"])
    h, w = mask.shape
    mid = slice(w // 4, w * 3 // 4)
    return mask[:3, mid].max(axis=0).mean() > 0.8 and mask[h - 3:, mid].max(axis=0).mean() > 0.8


def detect_runes(img_bgr, cfg):
    """룬 마름모 색에 맞는 작은 아이콘들의 (x, y, w, h) 목록."""
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(cfg["hsv_low"], np.uint8), np.array(cfg["hsv_high"], np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((2, 2), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    blobs = []
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if not (cfg["blob_min_area"] <= area <= cfg["blob_max_area"]):
            continue
        if not (0.6 <= w / max(h, 1) <= 1.6):   # 아이콘 모양만 (긴 선, 글자 제외)
            continue
        blobs.append((int(x), int(y), int(w), int(h)))
    return blobs


def _yellow(px):
    """경험치바 노란 채움색 (불투명, BGR 대략 (0, 190~255, 160~255))."""
    b, g, r = px[..., 0].astype(int), px[..., 1].astype(int), px[..., 2].astype(int)
    return (b < 40) & (g > 130) & (r > 130)


def find_exp_band(img_bgr):
    """화면 맨 아래 경험치바의 (위 y, 아래 y).
    경험치바는 반투명이라 배경이 비치므로, 불투명한 노란 채움(왼쪽 끝)으로 찾는다.
    채움이 거의 없을 때(레벨업 직후)는 바로 위 가로 구분선으로 찾는다."""
    h, w = img_bgr.shape[:2]
    top = max(0, h - 70)
    rows = _yellow(img_bgr[top:h, 6:40]).mean(axis=1) > 0.9
    y = len(rows) - 1
    while y >= 0:                                   # 아래쪽부터 노란 줄 묶음 찾기
        if rows[y]:
            end = y
            while y >= 0 and rows[y]:
                y -= 1
            if 6 <= end - y <= 14:
                return top + y + 1, top + end + 1
        y -= 1
    x0, x1 = int(w * 0.05), int(w * 0.95)            # 예비: 단색 구분선
    uniform = [y for y in range(top, h) if img_bgr[y, x0:x1].std(axis=0).max() <= 3]
    for y in reversed(uniform):
        below = [u for u in uniform if u > y]
        end = below[0] if below else h
        if 6 <= end - y - 1 <= 16:
            return y + 1, end
    return None


def exp_signature(full, band):
    """경험치 상태 지문: (노란 채움 끝 x, 숫자 글자 모양).
    반투명 부분에 비치는 배경은 무시하고, 불투명한 채움과 흰 숫자만 본다."""
    y0, y1 = band
    strip = full[y0:y1]
    edge = np.concatenate([strip[:1], strip[-1:]])  # 맨 위/아래 줄은 숫자가 안 겹침
    cols = np.where(_yellow(edge).any(axis=0))[0]
    fill_end = int(cols.max()) if len(cols) else 0
    x0, x1 = max(0, fill_end - 320), min(strip.shape[1], fill_end + 320)   # 숫자는 채움 끝 근처
    area = strip[:, x0:x1].astype(int)
    white = (area.min(axis=2) > 200) & (area.max(axis=2) - area.min(axis=2) < 40)
    return fill_end, white


def exp_changed(prev, cur):
    if prev[0] != cur[0] or prev[1].shape != cur[1].shape:
        return True
    return int((prev[1] != cur[1]).sum()) >= 3


def minimap_fingerprint(mm_bgr):
    """맵이 바뀌었는지 보기 위한 미니맵 요약 (작게 줄인 흑백). 캐릭터 점이 움직이는 정도로는 거의 안 바뀐다."""
    return cv2.resize(cv2.cvtColor(mm_bgr, cv2.COLOR_BGR2GRAY), (48, 16), interpolation=cv2.INTER_AREA).astype(np.int16)


def map_changed(prev_fp, prev_shape, mm_bgr):
    """미니맵 크기가 달라지면 새 맵. (미니맵이 반투명이라 뒤 배경이 비쳐서 그림 비교는 못 씀.
    맵을 옮길 때 화면이 까매지는 것은 watch_loop 에서 따로 본다.)"""
    return prev_shape is None or mm_bgr.shape[:2] != prev_shape


EXP_FONT_PATH = APP_DIR / "exp_font.npz"   # 경험치바 숫자 글자 모양 (0~9 , . [ ] %)
try:
    _font = np.load(EXP_FONT_PATH)
    EXP_FONT = {chr(int(k[1:])): _font[k] for k in _font.files}
except Exception:
    EXP_FONT = {}


def read_exp(full, band):
    """경험치바 글자 '165,877,201,739,697 [42.346%]' 를 읽어 (경험치, 퍼센트). 못 읽으면 None."""
    if not EXP_FONT or band is None:
        return None
    y0, y1 = band
    strip = full[y0:y1].astype(int)
    k = (y1 - y0) / 9                                    # 원래 글자 줄 높이 9px (큰 화면은 늘려 그려서 더 높다)
    if k > 1.15:
        return _read_exp_scaled(strip, k)
    white = (strip.min(axis=2) > 200) & (strip.max(axis=2) - strip.min(axis=2) < 40)
    full_col = white.sum(axis=0) >= white.shape[0] - 1   # 채움 끝 밝은 테두리 = 위아래 끝까지 이어진 세로줄 (글자는 아님)
    white[:, full_col] = False
    text = ""
    for i, j in _col_spans(white):
        glyph = white[:, i:j]
        best = min(((int(np.sum(v != glyph)), ch) for ch, v in EXP_FONT.items() if v.shape == glyph.shape),
                   default=(999, "?"))
        text += best[1] if best[0] <= 3 else "?"
    return _parse_exp(text)


def _parse_exp(text):
    m = re.fullmatch(r"([\d,]+)\[(\d+\.\d+)%\]", text)
    if not m:
        return None
    exp, pct = int(m.group(1).replace(",", "")), float(m.group(2))
    return (exp, pct) if 0 <= pct < 100 else None


def _read_exp_scaled(strip, k):
    """늘려 그린 큰 화면의 경험치 글자. 흐려진 글자를 원래 크기 글꼴로 줄여 비교한다.
    채움 끝 밝은 세로줄은 경험치바 맨 위/아래 줄까지 닿는다(글자는 안 닿음). 그 줄이 '[' 나 숫자에 겹칠 수 있어서
    ① 세로줄을 통째로 지우기 ② 맨 위/아래 끝만 지우기 를 차례로 해 보고 형식에 맞게 읽힌 것을 쓴다."""
    base = (strip.min(axis=2) > 120) & (strip.max(axis=2) - strip.min(axis=2) < 60)   # 흐려져 덜 밝다
    edge_col = base[0] | base[-1]
    for how in ("col", "ends"):
        white = base.copy()
        if how == "col":
            white[:, edge_col] = False
        else:
            white[0], white[-1] = False, False
        text = ""
        for i, j in _col_spans(white):
            if j - i <= 1 and "[" not in text:           # '[' 앞의 1px 조각 = 채움 끝 줄 부스러기 ('.'은 괄호 안에만)
                continue
            glyph = white[:, i:j].astype(np.float32)
            best = (1.0, "?")
            for ch, v in EXP_FONT.items():
                if abs(glyph.shape[1] - v.shape[1] * k) > max(1.6, 0.35 * v.shape[1] * k):
                    continue
                r = cv2.resize(glyph, (v.shape[1], 9), interpolation=cv2.INTER_AREA) > 0.35
                best = min(best, (float(np.mean(r != v)), ch))
            text += best[1] if best[0] <= 0.2 else "?"
        got = _parse_exp(text)
        if got:
            return got
    return None


STATS_PATH = DATA_DIR / "today.json"   # 오늘 사냥 기록 (날짜가 바뀌면 새로 시작)
HISTORY_PATH = DATA_DIR / "history.json"   # 날짜별 사냥 기록 {"2026-12-10": {...}}
HISTORY_BACKUP = DATA_DIR / "history.bak.json"   # 앱을 켤 때마다 남기는 복사본 (history.json 이 깨졌을 때)
HISTORY_KEYS = ("gained_pct", "gained_exp", "levels", "hunt_seconds", "sol_erda", "main_seconds", "hunt_pct")
# main_seconds = 사냥 시간 중 본캐로 사냥한 시간 (경험치 %는 본캐만 세므로 시간당 효율은 이걸로 나눈다).
# 1.2.4 전 기록엔 없어서 hunt_seconds 로 채운다.
# hunt_pct = gained_pct 중 사냥으로 얻은 것 (퀘스트·보상, 앱을 끈 사이 오른 것은 빼고). 시간당 효율에 쓴다.
# 1.2.8 전 기록엔 이 칸이 아예 없다 (0 으로 채우지 않는다 → efficiency 참고).


def today_str():
    return time.strftime("%Y-%m-%d")


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def clean_history(h):
    """history.json 이 깨졌거나 칸이 빠져도 앱이 안 죽게: 날짜별로 숫자 칸만 남기고 없는 칸은 0."""
    if not isinstance(h, dict):
        return {}
    return {d: fill_main_seconds({k: (rec.get(k) if _num(rec.get(k)) else 0) for k in HISTORY_KEYS
                                  if k != "hunt_pct" or _num(rec.get(k))},
                                 "main_seconds" in rec)
            for d, rec in h.items() if isinstance(d, str) and isinstance(rec, dict)}


def fill_main_seconds(rec, known):
    """main_seconds 가 없는 옛 기록은 전체 사냥 시간을 본캐 시간으로 본다."""
    if not known or not _num(rec.get("main_seconds")):
        rec["main_seconds"] = rec.get("hunt_seconds", 0) or 0
    return rec


class HuntStats:
    """오늘 사냥 기록: 얻은 경험치, 사냥한 시간. 자정(24:00)에 초기화된다."""

    FIELDS = ("date", "last", "gained_pct", "gained_exp", "levels", "hunt_seconds", "sol_erda",
              "frag_last", "main_need", "main_seconds", "hunt_pct")

    def __init__(self):
        self.history = {}
        self.frag_last = None       # 마지막으로 읽은 조각 수 (날이 바뀌어도 이어서 쓴다)
        self.frag_wait = None       # 갑자기 바뀐 조각 수를 지켜보는 중: [처음 값, 마지막 값, 읽은 횟수, 본캐인지]
        self.frag_seen = False      # 앱을 켠 뒤 조각 기준을 한 번이라도 확인했는지
        self.frag_alt = None        # 부캐의 마지막 조각 수 (본캐와 따로: 캐릭을 바꿀 때 생기는 차이를 안 세게)
        self.main_need = None           # 본캐의 필요 경험치 (날이 바뀌어도 이어서 씀 — 부캐로 하루를 시작해도 본캐만 세게)
        self.cand = None                # 본캐와 다른 캐릭으로 보이는 마지막 값 (두 번 연달아 같아야 믿음)
        self.on_main = None             # 지금 본캐로 사냥 중인지 (None = 아직 모름 → 본캐로 침)
        self.last_at = 0.0              # self.last 를 마지막으로 확인한 시각
        self.steps = collections.deque(maxlen=60)   # 최근 사냥에서 1초에 얻은 경험치들 (퀘스트 보상을 가려내는 기준)
        self.big_steps = 0              # 기준보다 훨씬 크게 오른 것이 이어진 횟수
        self.load_history()
        self.clear()
        self.load()

    def load_history(self):
        """지난 기록. 파일이 깨졌으면 지난번 켤 때 남긴 복사본에서 되살린다."""
        for path in (HISTORY_PATH, HISTORY_BACKUP):
            try:
                text = path.read_text(encoding="utf-8")
                self.history = clean_history(json.loads(text))
            except Exception:
                continue
            if self.history:
                if path == HISTORY_PATH:
                    try:
                        write_safely(HISTORY_BACKUP, text)
                    except Exception:
                        pass
                return

    def reset(self):
        self.clear()
        self.save()

    def clear(self):
        self.date = today_str()
        self.last = None            # (경험치, 퍼센트)
        self.gained_pct = 0.0
        self.gained_exp = 0
        self.levels = 0
        self.hunt_seconds = 0.0
        self.main_seconds = 0.0     # 그중 본캐로 사냥한 시간
        self.hunt_pct = 0.0         # 얻은 경험치 중 사냥으로 얻은 것
        self.pending = 0            # 얻었지만 아직 사냥인지 아닌지 안 정한 경험치
        self.pending_secs = 0.0     # 그 경험치를 얻는 동안의 사냥 시간
        self.odd = None             # 줄었거나 크게 뛴 값을 지켜보는 중: [첫 경험치, 첫 %, 마지막 경험치, 횟수, 이어서 본 건지]
        self.sol_erda = 0           # 오늘 얻은 솔 에르다 조각
        self.frag_before = None     # 조각이 줄기 직전 (조각 수, 그때 오늘 얻은 수, 본캐인지, 시각)

    def load(self):
        try:
            d = json.loads(STATS_PATH.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                return
            for k in list(d):                   # 숫자여야 할 칸에 이상한 값이 있으면 버린다
                if k in HISTORY_KEYS and not _num(d[k]):
                    del d[k]
                elif k in ("frag_last", "main_need") and d[k] is not None and not _num(d[k]):
                    del d[k]
                elif k == "last" and d[k] is not None and not (isinstance(d[k], list) and len(d[k]) == 2
                                                                and all(_num(x) for x in d[k])):
                    del d[k]
            if isinstance(d.get("date"), str) and d["date"] != today_str() \
                    and d.get("hunt_seconds", 0) + d.get("gained_pct", 0) + d.get("sol_erda", 0) > 0:
                self.history[d["date"]] = fill_main_seconds({k: d.get(k, 0) for k in HISTORY_KEYS if k != "hunt_pct" or k in d},
                                                            "main_seconds" in d)   # 앱을 끈 채 날이 바뀜
                self.save_history()
            self.frag_last = d.get("frag_last")         # 어제 사냥을 안 했어도 기준은 이어 간다
            self.main_need = d.get("main_need")
            if d.get("date") == today_str():
                for k in self.FIELDS:
                    if k in d:
                        setattr(self, k, tuple(d[k]) if k == "last" and d[k] else d[k])
                if "main_seconds" not in d:
                    self.main_seconds = self.hunt_seconds
                if "hunt_pct" not in d:
                    self.hunt_pct = self.gained_pct
        except Exception:
            pass

    def save(self):
        try:
            write_safely(STATS_PATH, json.dumps({k: getattr(self, k) for k in self.FIELDS}, ensure_ascii=False))
        except Exception:
            pass
        if self.hunt_seconds or self.gained_pct or self.sol_erda or self.date in self.history:
            self.history[self.date] = {k: getattr(self, k) for k in HISTORY_KEYS}
            self.save_history()

    def save_history(self):
        try:
            keep = dict(sorted(self.history.items())[-400:])     # 1년 남짓만
            write_safely(HISTORY_PATH, json.dumps(keep, ensure_ascii=False, indent=1))
            self.history = keep
        except Exception:
            pass

    def recent(self, days=7):
        """최근 days일 [(날짜, 기록 dict 또는 None)], 오늘부터. 오늘은 지금 값."""
        import datetime
        today = datetime.date.today()
        out = []
        for i in range(days):
            d = (today - datetime.timedelta(days=i)).isoformat()
            rec = {k: getattr(self, k) for k in HISTORY_KEYS} if i == 0 else self.history.get(d)
            out.append((d, rec))
        return out

    def roll_day(self):
        """날짜가 바뀌었으면 어제 기록을 남기고 초기화. 바뀌었으면 True."""
        if self.date != today_str():
            self.save()                     # 어제 날짜로 history 에 남김
            self.reset()
            return True
        return False

    def update_frag(self, n):
        """조각 개수를 읽을 때마다(3초): 늘어난 만큼 더한다 (쓴 조각은 빼지 않음).
        줄었거나 한꺼번에 6개 넘게 늘었으면 5번(약 15초) 이어질 때만 믿는다 — 그사이 경험치로 캐릭을 바꾼 건지 알 수 있고,
        잠깐 잘못 읽은 값은 원래대로 돌아온다. 지켜보는 동안 얻은 조각도 센다."""
        on_main = self.on_main is not False
        last = self.frag_last if on_main else self.frag_alt
        if last is None or 0 <= n - last <= 5:              # 평소
            self.frag_wait = None
            if last is not None:
                self.sol_erda += n - last
            self._set_frag(n, on_main)
            return
        w = self.frag_wait
        if w is None or w[3] != on_main or n < w[1] or n - w[1] > 5 or (w[0] < last) != (n < last):
            self.frag_wait = [n, n, 1, on_main]             # 처음 봤거나 또 튐 → 여기서부터 다시 지켜본다
            return
        w[1], w[2] = n, w[2] + 1
        if w[2] < 5:
            return
        self.frag_wait = None
        if n < last:                                        # 조각을 씀 → 쓴 뒤로 얻은 만큼만
            # 줄어든 수가 원래 수의 한쪽 토막이면(152 → 15, 52) 숫자가 가려진 걸 수도 있으니 잠시 기억해 둔다
            a, b = str(w[0]), str(last)
            hidden = len(a) < len(b) and (b.startswith(a) or b.endswith(a))
            self.frag_before = (last, self.sol_erda, on_main, time.time()) if hidden else None
            self.sol_erda += n - w[0]
        else:
            b = self.frag_before
            if b is not None and b[2] == on_main and 0 <= n - b[0] <= 30 and time.time() - b[3] < 600:
                # 숫자 한 자리가 가려져 줄어 보였다가(152 → 15) 제자리로 돌아옴 → 줄기 전부터 이어서 센다
                self.sol_erda = b[1] + n - b[0]
                self.frag_before = None
            elif n - last <= (300 if self.frag_seen else 30):   # 켜 둔 동안 창이 가려졌던 거면 많이 늘어도 센다
                self.sol_erda += n - last
        self._set_frag(n, on_main)

    def _set_frag(self, n, on_main):
        self.frag_seen = True
        if on_main:
            self.frag_last = n
        else:
            self.frag_alt = n

    @staticmethod
    def _same_need(n1, p1, n2, p2):
        """필요 경험치(= 경험치 ÷ %)가 같은지 = 같은 캐릭·같은 레벨인지. %가 작을수록 반올림 오차가 커서 너그럽게."""
        return abs(n1 / n2 - 1) <= 0.002 + 0.0006 / p1 + 0.0006 / p2

    def update(self, exp, pct):
        """경험치 읽은 값. 본캐(지금까지 본 캐릭 중 필요 경험치가 가장 큰 = 레벨이 가장 높은 캐릭)만 센다.
        부캐로 바꾸면 그 캐릭 경험치는 세지 않고, 본캐로 돌아오면 이어서 센다
        (예전엔 캐릭을 바꾸면 레벨업으로 치거나 부캐의 %를 더해서 하루 +864% 같은 값이 나왔다)."""
        if pct <= 0:                                     # 0.000% 는 필요 경험치를 못 구함 → 다음 값을 기다림
            return
        need = exp * 100 / pct                           # 이 캐릭·레벨의 필요 경험치
        if self.last is not None:
            last_exp, last_pct = self.last
            last_need = last_exp * 100 / last_pct
            same = self._same_need(need, pct, last_need, last_pct)
            if pct + 30 < last_pct and not same and last_need * 0.99 <= need <= last_need * 3:
                # 레벨업: 99% → 0%, 필요 경험치는 늘어난다 (%가 0.0xx 면 오차가 커서 살짝 줄어 보일 수도 있음)
                self.gained_pct += (100 - last_pct) + pct
                self._gain(0, int(max(0, last_need - last_exp)) + exp)
                self.levels += 1
                self.last, self.main_need, self.cand = (exp, pct), need, None
                self.last_at, self.odd = time.time(), None
                self.on_main = True
                return
            if same:
                self.on_main = True
                if last_pct <= pct < last_pct + 5 and exp >= last_exp:
                    self._gain(pct - last_pct, exp - last_exp)
                    self.last, self.main_need, self.cand = (exp, pct), need, None
                    self.last_at, self.odd = time.time(), None
                else:
                    self._watch_odd(exp, pct, need)
                return
        elif self.main_need and abs(need / self.main_need - 1) <= 0.002 + 0.0012 / pct:
            self.last, self.cand = (exp, pct), None      # 새 날 첫 값이 어제 본캐와 같은 캐릭 → 바로 이어서
            self.on_main = True
            return
        # 다른 캐릭(또는 처음 본 값, 잘못 읽은 값): 두 번 연달아 같은 캐릭으로 읽혀야 믿는다
        c = self.cand
        self.cand = (exp, pct, need)
        main = self.main_need or (self.last[0] * 100 / self.last[1] if self.last else None)
        is_main = main is None or need >= main * (1 - 0.002 - 0.0006 / pct)
        self.on_main = is_main                           # 사냥 시간을 본캐 시간에 넣을지 (한 번 읽은 값으로 바로)
        if c is None or not self._same_need(need, pct, c[2], c[1]):
            return
        if is_main:
            # 본캐(처음 보거나, 앱을 끈 사이 레벨업했거나, 더 높은 캐릭) → 여기서부터 센다 (이 값까지는 안 더함)
            self.last, self.main_need, self.cand = (exp, pct), need, None
        # 더 낮은 캐릭 = 부캐 → 무시. 본캐로 돌아오면 self.last 와 이어진다

    def _gain(self, pct, exp):
        self.gained_pct += pct
        self.gained_exp += exp
        self.pending += exp

    def _watch_odd(self, exp, pct, need):
        """같은 캐릭인데 경험치가 줄었거나(죽음) 한 번에 5% 넘게 오른 값. 잘못 읽은 것일 수 있으니
        경험치와 %가 꼭 맞고, 거기서부터 계속 올라 3번 이어질 때만 새 기준으로 삼는다.
        (예전엔 무시만 해서, 죽은 뒤엔 깎이기 전 경험치를 넘을 때까지 얻은 것이 하나도 안 세졌다)"""
        last_exp, last_pct = self.last
        tight = abs(need / (last_exp * 100 / last_pct) - 1) <= 1e-6 + 0.0006 / pct + 0.0006 / last_pct
        if not tight or pct < last_pct - 10:
            self.odd = None
            return
        o = self.odd
        if o is None or exp < o[2] or pct - o[1] > 1 or (o[0] < last_exp) != (exp < last_exp):
            self.odd = [exp, pct, exp, 1, time.time() - self.last_at < 30]
            return
        if exp > o[2]:
            o[2], o[3] = exp, o[3] + 1
        if o[3] < 3:
            return
        if o[0] > last_exp and o[4]:                      # 켜 둔 채로 크게 오름 (보상 등) → 오른 만큼 다 센다
            self._gain(pct - last_pct, exp - last_exp)
        else:                                             # 죽어서 깎임 → 깎인 뒤로 얻은 만큼만
            self._gain(pct - o[1], exp - o[0])
        self.last, self.main_need, self.cand = (exp, pct), need, None
        self.last_at, self.odd = time.time(), None

    def settle(self, gap=None):
        """경험치가 오를 때마다: 그동안 얻은 경험치가 사냥으로 얻은 것인지 정한다.
        gap = 사냥 시간으로 친 초. None 이면 사냥이 아님 (맵에 막 들어왔거나, 오래 쉬었거나, 앱을 켜기 전에 오른 것)."""
        if gap is None:
            self.pending, self.pending_secs = 0, 0.0
            return
        self.hunt_seconds += gap
        if self.on_main is False:                         # 경험치 %는 본캐만 세니 효율도 본캐 시간으로
            return
        self.main_seconds += gap
        self.pending_secs += gap
        if self.pending <= 0 or not self.main_need:
            return
        rate = self.pending / max(1.0, self.pending_secs)
        # 사냥터에서 퀘스트를 완료하면 몬스터 수백 마리만큼 한 번에 오른다 → 평소의 50배가 넘으면 사냥이 아님
        if len(self.steps) < 5 or rate <= 50 * statistics.median(self.steps):
            self.hunt_pct += self.pending * 100 / self.main_need
            self.steps.append(rate)
            self.big_steps = 0
        else:
            self.big_steps += 1
            if self.big_steps >= 5:                       # 계속 이만큼 오르면 보상이 아니라 훨씬 센 사냥터 → 기준을 새로
                self.steps.clear()
                self.big_steps = 0
        self.pending, self.pending_secs = 0, 0.0

    def efficiency(self, days=7):
        """사냥 효율: 오늘 시간당 %, 최근 days일 시간당 %, 하루 평균 % (사냥한 날만).
        시간당 값은 사냥 시간이 너무 짧으면 None (몇 분 사냥한 값으로는 들쭉날쭉해서)."""
        rate_today = self.hunt_pct / (self.main_seconds / 3600) if self.main_seconds >= 600 else None
        pct_sum, played, rows = 0.0, 0, []
        for _d, rec in self.recent(days):
            if not rec:
                continue
            p, s = rec.get("gained_pct", 0) or 0, rec.get("main_seconds", rec.get("hunt_seconds", 0)) or 0
            if p > 300:                  # 1.1.8 전 부캐 경험치를 잘못 센 날 (+864% 등) 은 빼고
                continue
            pct_sum += p
            played += 1 if p > 0 else 0
            rows.append((rec.get("hunt_pct", p), s, "hunt_pct" in rec))
        # 1.2.8 전 기록은 퀘스트·보상 경험치가 섞여 있다 → 시간당 값이 다른 날의 3배가 넘는 날은 속도 계산에서 뺀다
        rates = [p / s for p, s, _ in rows if s >= 600]
        top = 3 * statistics.median(rates) if len(rates) >= 4 else float("inf")
        rows = [(p, s) for p, s, split in rows if split or s < 600 or p / s <= top]
        hunt_sum, sec_sum = sum(p for p, _ in rows), sum(s for _, s in rows)
        rate_week = hunt_sum / (sec_sum / 3600) if sec_sum >= 1800 and hunt_sum > 0 else None
        per_day = pct_sum / played if played else None
        return {"rate_today": rate_today, "rate_week": rate_week, "per_day": per_day}

    def snapshot(self):
        return {"pct": self.last[1] if self.last else None, "gained_pct": self.gained_pct,
                "gained_exp": self.gained_exp, "levels": self.levels, "hunt_pct": self.hunt_pct,
                "hunt_seconds": self.hunt_seconds, "main_seconds": self.main_seconds, "sol_erda": self.sol_erda, "frag_last": self.frag_last,
                **self.efficiency()}


def fmt_hours(h):
    """예상 시간: 40분 / 3시간 20분 / 12시간 / 130시간."""
    m = int(round(h * 60))
    if m < 60:
        return f"{max(1, m)}분"
    if m < 600:
        return f"{m // 60}시간" + (f" {m % 60}분" if m % 60 else "")
    return f"{int(round(h))}시간"


def level_eta(snap):
    """다음 레벨까지: 최근 7일 사냥 속도로 '사냥 약 N시간', 하루 평균으로 '약 M일'. 모르면 ''."""
    pct, rate, per_day = snap.get("pct"), snap.get("rate_week"), snap.get("per_day")
    if pct is None or not rate:
        return ""
    left = max(0.0, 100.0 - pct)
    text = f"다음 레벨까지 사냥 {fmt_hours(left / rate)}"
    if per_day:
        days = left / per_day
        text += f" (하루 평균이면 {'하루 안' if days < 1 else f'약 {math.ceil(days)}일'})"
    return text


def set_w(widget, **kw):
    """위젯 설정이 지난번과 같으면 건너뛴다 (customtkinter 는 같은 값이어도 매번 다시 그려서 느림)."""
    if getattr(widget, "_last_kw", None) == kw:
        return
    widget.configure(**kw)
    widget._last_kw = kw


def is_bright(img):
    """화면이 까맣지 않은지 (맵 이동 중이면 까맣다). 4픽셀마다 하나만 봐도 충분하다."""
    return img is not None and float(img[::4, ::4].mean()) >= 3


def fmt_korean(n):
    """513억 2,000만 처럼 큰 수를 한국식으로."""
    n = int(n)
    units = [(10 ** 16, "경"), (10 ** 12, "조"), (10 ** 8, "억"), (10 ** 4, "만")]
    parts = []
    for size, name in units:
        if n >= size:
            parts.append(f"{n // size:,}{name}")
            n %= size
            if len(parts) == 2:
                break
        elif parts:
            break
    return " ".join(parts) if parts else f"{n:,}"


def fmt_duration(sec):
    sec = int(sec)
    h, m = sec // 3600, sec % 3600 // 60
    if h >= 24:
        return f"{h // 24}일 {h % 24}시간"
    if h:
        return f"{h}시간 {m}분"
    return f"{m}분" if m else f"{sec}초"


def fmt_secs(sec):
    sec = int(sec)
    return f"{sec}초" if sec < 60 else f"{sec // 60}분 {sec % 60}초"


# ---------------------------------------------------------------- 비약(버프) 시간

ASSETS = APP_DIR / "assets"
POTIONS = {   # 버프창 아이콘 윗부분(병목)으로 찾는다. 시간이 지나 아이콘이 어두워져도 색상(색조)은 그대로라 찾을 수 있다.
    "green":  {"name": "초록", "label": "초록 비약", "icon": "bottle_teal.png", "thr": 0.85, "voice": "potion_green.wav"},
    "yellow": {"name": "노랑", "label": "노랑 비약", "icon": "bottle_yellow.png", "thr": 0.95, "voice": "potion_yellow.wav"},
    # 유니온 버프는 색이 비슷한 아이콘이 많아 색조 대신 윗부분 모양으로 찾는다 (왼쪽 위 시계 표시 자리는 뺌)
    "union_y": {"name": "유니온", "label": "유니온 버프 (노랑)", "icon": "union_yellow.png", "thr": 0.85, "shape": True},
    "union_g": {"name": "유니온", "label": "유니온 버프 (초록)", "icon": "union_green.png", "thr": 0.85, "shape": True},
    # 야누스: 보라 테두리의 어두운 동그라미 버프
    "extra": {"name": "야누스", "label": "야누스", "icon": "buff_extra.png", "thr": 0.9, "shape": True},
}
BUFF_ROWS = {   # 버프 알림 줄 → (이름, 그 줄이 보는 아이콘 종류)
    "all": ("비약 · 유니온 버프", ["green", "yellow", "union_y", "union_g"]),
    "booster": ("부스터", []),          # 아이콘이 아니라 화면 가운데 위 '남은시간' 상자를 읽는다
    "extra": ("야누스", ["extra"]),
}
RUNE_COOLDOWN = 15 * 60     # 룬을 쓰면 15분 동안은 새 룬이 안 뜬다
HUNT_GAP_SECONDS = 60       # 경험치가 이만큼 안에 다시 오르면 그 사이도 사냥한 시간
POTION_SOUND = APP_DIR / "sounds" / "chime.wav"     # 띠링 띠링


UI_BASE_H = 768    # 게임 UI 가 원래 크기(1:1)로 그려지는 화면 높이 (1024×768, 1366×768)


def ui_view(full):
    """(UI 기준 크기 화면, 배율). 1920×1080 처럼 큰 화면은 게임이 768 높이 화면을 늘려 그리므로
    768 높이로 줄인 그림에서 아이콘·창 위치를 찾고, 글자는 원래 그림에서 배율만큼 키운 자리를 읽는다."""
    if full is None or full.shape[0] <= UI_BASE_H + 32:
        return full, 1.0
    s = min(full.shape[0] / UI_BASE_H, full.shape[1] / 1366)    # 창 제목줄이 같이 찍혀도 폭으로 바로잡는다
    if s < 1.05:
        return full, 1.0
    return cv2.resize(full, (round(full.shape[1] / s), UI_BASE_H), interpolation=cv2.INTER_AREA), s


def _hue_sat(img):
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    ang = hsv[..., 0] / 90 * np.pi
    return np.dstack([np.cos(ang) * hsv[..., 1], np.sin(ang) * hsv[..., 1]])


def _load_potions():
    for p in POTIONS.values():
        try:
            data = np.fromfile(str(ASSETS / p["icon"]), np.uint8)
            top = cv2.imdecode(data, cv2.IMREAD_COLOR)[:9]   # 시간 글자가 안 덮는 맨 윗부분
            if p.get("shape"):
                p["tmpl"], p["mask"] = top[:, 11:29].copy(), None
                continue
            m = (cv2.cvtColor(top, cv2.COLOR_BGR2HSV)[..., 1] > 110).astype(np.float32)
            p["tmpl"], p["mask"] = _hue_sat(top), np.dstack([m, m])
        except Exception:
            p["tmpl"] = None


def _load_buff_digits():
    try:
        z = np.load(ASSETS / "buff_digits.npz")
    except Exception:
        return {}
    font = {}
    for k in z.files:
        font.setdefault(chr(int(k.split("_")[0])), []).append(z[k])
    return font


_load_potions()
BUFF_DIGITS = _load_buff_digits()


def find_potions(full, only=None):
    """버프창(화면 오른쪽 위)에서 비약 아이콘 위치 [(종류, x, y)]. 아이콘은 30x30, 위/왼쪽에 어두운 칸 테두리가 있다.
    only: 찾을 종류들 (알림을 끈 줄의 아이콘은 안 찾는다). None 이면 전부."""
    H, W = full.shape[:2]
    y0, x0 = 0, W // 2
    area = full[y0:int(H * 0.45), x0:]
    feats = None                       # 색으로 찾는 비약이 있을 때만 만든다
    found = []
    for kind, p in POTIONS.items():
        if p.get("tmpl") is None or (only is not None and kind not in only):
            continue
        if p.get("shape"):
            res, dx = np.nan_to_num(cv2.matchTemplate(area, p["tmpl"], cv2.TM_CCOEFF_NORMED)), 11
        else:
            if feats is None:
                feats = _hue_sat(area)
            res, dx = np.nan_to_num(cv2.matchTemplate(feats, p["tmpl"], cv2.TM_CCORR_NORMED, mask=p["mask"])), 0
        while True:
            y, x = np.unravel_index(res.argmax(), res.shape)
            score = res[y, x]
            if score < p["thr"]:
                break
            res[max(0, y - 14):y + 14, max(0, x - 14):x + 14] = -1
            ay, ax = y + y0, x + x0 - dx
            if ay < 1 or ax < 1 or ay + 30 > H or ax + 30 > W:
                continue
            if p["mask"] is not None:      # 색으로 찾는 비약: 회색 아이콘이 색조만 비슷해 잡히는 것 제외 (진짜는 40% 이상이 진한 색)
                m = p["mask"][..., 0] > 0
                sat = cv2.cvtColor(full[ay:ay + 9, ax:ax + 30], cv2.COLOR_BGR2HSV)[..., 1] > 110
                if (sat & m).sum() < 0.25 * m.sum():
                    continue
            # 버프 칸이 맞는지: 칸 테두리가 있고, 바로 옆(32px)에도 버프 칸이 이어져 있어야 한다
            # (게임 화면의 노란 글씨 · 배경의 초록 불빛 제외)
            # 모양으로 찾는 아이콘이 거의 똑같이(0.95 이상) 맞으면 칸 확인은 건너뛴다
            # (맨 윗줄 아이콘은 위로 데미지 숫자가 지나가면 위 테두리가 밝아져서)
            sure = p.get("shape") and float(score) >= 0.95
            if sure or (_buff_slot(full, ax, ay) and (_buff_slot(full, ax - 32, ay, True) or _buff_slot(full, ax + 32, ay, True))):
                found.append((kind, int(ax), int(ay)))
    return found


def potions_still_there(full, cells):
    """지난번 find_potions 가 찾은 칸 [(종류, x, y)] 에 그 아이콘이 아직 그대로 있는지 (그 자리만 본다 — 아주 가볍다).
    하나라도 없어졌거나 옮겨졌으면 False → 전체를 다시 찾는다."""
    H, W = full.shape[:2]
    for kind, ax, ay in cells:
        p = POTIONS.get(kind)
        if p is None or p.get("tmpl") is None or ay < 1 or ax < 1 or ay + 30 > H or ax + 30 > W:
            return False
        if p.get("shape"):
            score = float(np.nan_to_num(cv2.matchTemplate(full[ay:ay + 9, ax + 11:ax + 29], p["tmpl"], cv2.TM_CCOEFF_NORMED))[0, 0])
        else:
            score = float(np.nan_to_num(cv2.matchTemplate(_hue_sat(full[ay:ay + 9, ax:ax + 30]), p["tmpl"],
                                                          cv2.TM_CCORR_NORMED, mask=p["mask"]))[0, 0])
        if score < p["thr"]:
            return False
        if p["mask"] is not None:
            m = p["mask"][..., 0] > 0
            sat = cv2.cvtColor(full[ay:ay + 9, ax:ax + 30], cv2.COLOR_BGR2HSV)[..., 1] > 110
            if (sat & m).sum() < 0.25 * m.sum():
                return False
        sure = p.get("shape") and score >= 0.95
        if not (sure or (_buff_slot(full, ax, ay) and (_buff_slot(full, ax - 32, ay, True) or _buff_slot(full, ax + 32, ay, True)))):
            return False
    return True


def _buff_slot(full, ax, ay, loose=False):
    """(ax, ay) 에 30x30 버프 칸이 있는지: 위 · 왼쪽에 어두운 칸 테두리, 안에는 아이콘(밝은 그림).
    loose: 이웃 칸 확인용 — 마우스 커서가 왼쪽 테두리를 가릴 수 있어 위 테두리와 아이콘만 본다."""
    H, W = full.shape[:2]
    if ay < 1 or ax < 2 or ay + 30 > H or ax + 30 > W:
        return False
    top_line = full[ay - 1, ax:ax + 30].astype(int).mean()
    left_line = min(full[ay:ay + 30, ax - 1].astype(int).mean(), full[ay:ay + 30, ax - 2].astype(int).mean())
    inside = full[ay + 3:ay + 27, ax + 3:ax + 27].max(axis=2).mean()
    return top_line < 60 and (loose or left_line < 45) and inside > 90     # 맨 윗줄 칸은 위 테두리가 조금 밝다 (45~46)


def _buff_digit_mask(icon, dark_v=45, ring_ratio=0.55):
    i = icon.astype(int)
    v = i.max(axis=2)
    cand = ((i[..., 0] < 40) & (v > 110) & (i[..., 1] > 90) & (i[..., 2] > 90)).astype(np.uint8)
    dark = (v < dark_v).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(cand, connectivity=4)
    keep = np.zeros(cand.shape, bool)
    for k in range(1, n):
        comp = (lab == k).astype(np.uint8)
        ring = cv2.dilate(comp, np.ones((3, 3), np.uint8)) - comp
        if ring.sum() and (ring & dark).sum() / ring.sum() >= ring_ratio and st[k, 4] >= 3:
            keep |= comp.astype(bool)             # 검은 테두리로 둘러싸인 노란 글자만
    return keep


def _glyph_dist(m, v):
    if abs(m.shape[1] - v.shape[1]) > 1:
        return 999
    if m.shape[1] == v.shape[1]:
        return int(np.sum(m != v))
    a, b = (m, v) if m.shape[1] < v.shape[1] else (v, m)
    z = np.zeros((a.shape[0], 1), bool)
    return min(int(np.sum(np.hstack([z, a]) != b)), int(np.sum(np.hstack([a, z]) != b)))


def _bbox(m):
    ys, xs = np.where(m)
    return m[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


def _read_buff_text_scaled(icon):
    """늘려 그린 큰 화면의 버프 아이콘 시간 글자. 글자마다 원래 크기 글꼴로 줄여 비교한다."""
    m = _buff_digit_mask(icon, dark_v=70, ring_ratio=0.5)      # 늘리면서 번진 검은 테두리도 테두리로
    glyphs = [_bbox(m[:, a:b]) for a, b in _col_spans(m)]
    if not glyphs:
        return ""
    hd = max(g.shape[0] for g in glyphs)
    k = hd / 9                                                  # 원래 숫자 높이 9px
    text = ""
    for g in glyphs:
        if g.shape[0] < hd * 0.8:                               # 낮은 글자 = ':'
            text += ":" if g.shape[0] >= hd * 0.4 else "?"
            continue
        best = (1.0, "?")
        for ch, fv in BUFF_FONT_BOX:
            if ch == ":" or abs(g.shape[1] - fv.shape[1] * k) > max(1.5, 0.3 * fv.shape[1] * k):
                continue
            r = cv2.resize(g.astype(np.float32), (fv.shape[1], fv.shape[0]), interpolation=cv2.INTER_AREA) > 0.5
            best = min(best, (float(np.mean(r != fv)), ch))
        text += best[1] if best[0] <= 0.2 else "?"
    return text


BUFF_FONT_BOX = [(ch, _bbox(v)) for ch, vs in BUFF_DIGITS.items() for v in vs]


_BUFF_SECS_MEMO = {}


def read_buff_seconds(icon):
    """read_buff_seconds_raw 와 같은 답. 숫자는 1초에 한 번만 바뀌어 같은 그림을 여러 번 읽으므로
    그림(바이트)이 똑같으면 지난 답을 그대로 쓴다 (같은 그림 → 항상 같은 답이라 결과는 그대로)."""
    key = (icon.shape, icon.tobytes())
    memo = _BUFF_SECS_MEMO
    if key not in memo:
        if len(memo) > 64:
            memo.clear()
        memo[key] = read_buff_seconds_raw(icon)
    return memo[key]


def read_buff_seconds_raw(icon):
    """버프 아이콘 가운데 노란 시간 글자('1:57', '47')를 초로. 없거나 못 읽으면 None."""
    if not BUFF_DIGITS:
        return None
    if icon.shape[0] != 30:
        text = _read_buff_text_scaled(icon)
    else:
        m = _buff_digit_mask(icon)
        text = ""
        for i, j in _col_spans(m):
            # 아이콘마다 숫자 높이가 1px 씩 다를 수 있어서 위아래로 한 칸씩 옮겨 보며 맞춘다
            best = min((_glyph_dist(m[6 + d:24 + d, i:j], v), ch)
                       for d in (0, 1, -1) for ch, vs in BUFF_DIGITS.items() for v in vs)
            text += best[1] if best[0] <= max(4, int(m[:, i:j].sum() * 0.15)) else "?"
    mm = re.fullmatch(r"(\d{1,2}):(\d{2})", text)
    if mm:
        return int(mm.group(1)) * 60 + int(mm.group(2))
    if re.fullmatch(r"\d{1,2}", text):
        return int(text)
    return None


# ---------------------------------------------------------------- 부스터 남은 시간
# 부스터를 쓰면 화면 가운데 위에 '◷ 남은시간 99.48 초' 상자가 뜬다. '남은시간' 글자로 상자를 찾고
# 오른쪽의 노란 7-세그먼트 숫자 중 정수 두 자리만 읽는다.

def _load_booster_label():
    try:
        return cv2.imdecode(np.fromfile(str(ASSETS / "booster_label.png"), np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None


BOOSTER_LABEL = _load_booster_label()
SEVEN_SEG = {(1, 1, 1, 0, 1, 1, 1): 0, (0, 0, 1, 0, 0, 1, 0): 1, (1, 0, 1, 1, 1, 0, 1): 2, (1, 0, 1, 1, 0, 1, 1): 3,
             (0, 1, 1, 1, 0, 1, 0): 4, (1, 1, 0, 1, 0, 1, 1): 5, (1, 1, 0, 1, 1, 1, 1): 6, (1, 0, 1, 0, 0, 1, 0): 7,
             (1, 1, 1, 0, 0, 1, 0): 7, (1, 1, 1, 1, 1, 1, 1): 8, (1, 1, 1, 1, 0, 1, 1): 9}
SEG_POINTS = ((9, 1), (1, 6), (15, 6), (9, 12), (1, 19), (15, 19), (9, 25))     # 위, 왼위, 오른위, 가운데, 왼아래, 오른아래, 아래


_BOOSTER_SEEN = {"at": None, "full_search": 0.0}    # 마지막으로 찾은 상자 자리 · 전체 검색 시각


def find_booster(full):
    """부스터 상자가 있으면 (True, 남은 초 또는 None=가려져 못 읽음), 없으면 (False, None)."""
    if BOOSTER_LABEL is None or full is None:
        return False, None
    H, W = full.shape[:2]
    x0, y0 = W // 4, 0
    area = full[y0:int(H * 0.35), x0:W - W // 4]
    if area.shape[0] < 60 or area.shape[1] < 220:
        return False, None
    seen, found = _BOOSTER_SEEN, None
    th, tw = BOOSTER_LABEL.shape[:2]
    if seen["at"] is not None:                      # 상자는 거의 같은 자리에 뜨니 그 근처만 먼저
        px, py = seen["at"]
        ax, ay = max(0, px - 8), max(0, py - 8)
        near = area[ay:py + th + 8, ax:px + tw + 8]
        if near.shape[0] >= th and near.shape[1] >= tw:
            _, v, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(near, BOOSTER_LABEL, cv2.TM_CCOEFF_NORMED))
            if v >= 0.8:
                found = (x + ax, y + ay)
    if found is None:
        now = time.time()
        if now - seen["full_search"] < 2.0:         # 없을 때 화면 전체 검색은 2초에 한 번
            return False, None
        seen["full_search"] = now
        _, v, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, BOOSTER_LABEL, cv2.TM_CCOEFF_NORMED))
        if v < 0.8:
            seen["at"] = None
            return False, None
        found = (x, y)
    seen["at"] = found
    x, y = found
    digits = area[y + 12:y + 42, x + 82:x + 120]          # 정수 두 칸 (십의 자리, 일의 자리)
    if digits.shape[:2] != (30, 38):
        return True, None
    m = digits[..., 2].astype(int) > 140
    text = ""
    for cx in (0, 20):
        segs = tuple(int(m[sy - 1:sy + 2, cx + sx - 1:cx + sx + 2].sum() >= 2) for sx, sy in SEG_POINTS)
        if not any(segs):
            continue                                        # 한 자리 수면 십의 자리가 비어 있다
        if segs not in SEVEN_SEG:
            return True, None                               # 게임 메시지 등에 가려짐
        text += str(SEVEN_SEG[segs])
    secs = int(text) if text else None
    return True, (secs if secs is not None and secs <= 100 else None)


# ---------------------------------------------------------------- 룬 쿨타임 (버프창 아이콘)
# 룬을 쓰면 버프창에 회색 룬 아이콘이 생기고, 이 아이콘이 있는 동안은 새 룬이 뜨지 않는다.
# 왼쪽 아래 숫자는 가리므로 아이콘 윗부분만으로 찾는다.

def _load_rune_cd():
    try:
        icon = cv2.imdecode(np.fromfile(str(ASSETS / "rune_cooldown.png"), np.uint8), cv2.IMREAD_COLOR)
        return icon[1:18, 2:28]
    except Exception:
        return None


RUNE_CD_TMPL = _load_rune_cd()
_RUNE_CD_AT = {"at": None, "shape": None}     # 마지막으로 찾은 쿨타임 아이콘 자리


def find_rune_cooldown(full):
    """버프창(화면 오른쪽 위)에 룬 쿨타임 아이콘이 있으면 True.
    지난번 자리에 그대로 있으면 거기만 보고 끝 (전체 찾기 ~10ms → ~0.1ms), 없으면 전체를 찾는다."""
    if RUNE_CD_TMPL is None or full is None:
        return False
    H, W = full.shape[:2]
    area = full[0:int(H * 0.45), W // 2:]
    if area.shape[0] < 40 or area.shape[1] < 40:
        return False
    th, tw = RUNE_CD_TMPL.shape[:2]
    seen = _RUNE_CD_AT
    if seen["at"] is not None and seen["shape"] == area.shape:
        x, y = seen["at"]
        near = area[max(0, y - 2):y + th + 2, max(0, x - 2):x + tw + 2]
        if near.shape[0] >= th and near.shape[1] >= tw and \
                float(np.nan_to_num(cv2.matchTemplate(near, RUNE_CD_TMPL, cv2.TM_CCOEFF_NORMED)).max()) >= 0.8:
            return True
    res = np.nan_to_num(cv2.matchTemplate(area, RUNE_CD_TMPL, cv2.TM_CCOEFF_NORMED))
    _, v, _, at = cv2.minMaxLoc(res)
    seen["at"], seen["shape"] = (at if v >= 0.8 else None), area.shape
    return v >= 0.8


# ---------------------------------------------------------------- 룬 버프: 일반 룬인지 축복의 룬인지
# 룬을 풀면 버프창에 룬 버프가 생긴다. 축복의 룬 버프는 무늬가 더 진한 파랑. 가운데는 남은 시간 숫자가 덮으므로
# 위쪽 무늬로 칸을 찾고, 숫자를 뺀 나머지 색을 실제 게임에서 잡은 두 아이콘과 비교한다.

def _load_rune_buffs():
    out = {}
    for kind in ("bless", "normal"):
        try:
            c = cv2.imdecode(np.fromfile(str(ASSETS / f"rune_buff_{kind}.png"), np.uint8), cv2.IMREAD_COLOR)
            ci = c.astype(int)
            out[kind] = (c[2:11, 2:30].copy(), ci, _icon_text_mask(ci))    # (위쪽 무늬, 32x32 칸 전체, 숫자 자리)
        except Exception:
            pass
    return out


def _icon_text_mask(c):
    """버프 칸에서 남은 시간 숫자(노란 글자 + 검은 테두리) 자리."""
    d = ((c[..., 0] < 80) & (c[..., 2] > 140) & (c[..., 1] > 120)) | (c.max(axis=2) < 60)
    return cv2.dilate(d.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool)


def _icon_dist(c, cmask, ref):
    ref_c, ref_mask = ref
    keep = ~(cmask | ref_mask)
    return float(np.abs(c - ref_c).sum(axis=2)[keep].mean()) if keep.sum() > 50 else 999.0


RUNE_BUFFS = _load_rune_buffs()


def find_rune_buff(full):
    """버프창(화면 오른쪽 위)의 룬 버프: 축복의 룬 버프가 있으면 'bless', 일반 룬 버프만 있으면 'normal', 없으면 None."""
    if len(RUNE_BUFFS) < 2 or full is None:
        return None
    H, W = full.shape[:2]
    area = full[0:int(H * 0.45), W // 2:]
    (tb, *cb), (tn, *cn) = RUNE_BUFFS["bless"], RUNE_BUFFS["normal"]
    if area.shape[0] < 40 or area.shape[1] < 40:
        return None
    rb = np.nan_to_num(cv2.matchTemplate(area, tb, cv2.TM_CCOEFF_NORMED))
    rn = np.nan_to_num(cv2.matchTemplate(area, tn, cv2.TM_CCOEFF_NORMED))
    m = np.maximum(rb, rn)
    found = None
    for _ in range(6):
        _, v, _, (x, y) = cv2.minMaxLoc(m)
        if v < 0.8:
            break
        m[max(0, y - 12):y + 12, max(0, x - 12):x + 12] = -1
        if x < 2 or y < 2:
            continue
        c = area[y - 2:y + 30, x - 2:x + 30].astype(int)
        if c.shape != (32, 32, 3):
            continue
        cm = _icon_text_mask(c)
        if _icon_dist(c, cm, cb) < _icon_dist(c, cm, cn) * 0.7:      # 축복 쪽에 확실히 더 가까울 때만 (잡은 화면: 축복 ≤ 0.64, 일반 ≥ 0.75)
            return "bless"
        found = "normal"
    return found


# ---------------------------------------------------------------- 솔 에르다 조각 · 캐릭터 이름 읽기
# 화면 아래 솔 에르다 창의 오른쪽 숫자를 읽는다.

try:
    import asyncio
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
    from winrt.windows.storage.streams import DataWriter
    _OCR = OcrEngine.try_create_from_language(Language("ko"))
except Exception:
    _OCR = None


def ocr_lines(img_bgr, scale=3):
    """그림 속 글자 줄 목록 (Windows 기본 글자 인식, 한국어)."""
    if _OCR is None or img_bgr is None or img_bgr.size == 0:
        return []
    img = cv2.resize(img_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    bgra = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    h, w = bgra.shape[:2]
    try:
        dw = DataWriter()
        dw.write_bytes(bgra.tobytes())
        bmp = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.BGRA8, w, h,
                                                     BitmapAlphaMode.PREMULTIPLIED)

        async def run():
            return await _OCR.recognize_async(bmp)
        return [ln.text for ln in asyncio.run(run()).lines]
    except Exception:
        return []


def read_char_tag(full):
    """화면 왼쪽 아래 'Lv.293 서렌이레테' → (293, '서렌이레테'처럼 읽힌 이름). 못 읽으면 None.
    이름은 글자 인식이 조금씩 틀리므로(서렌이레리 등) 계정 캐릭터 목록과 맞춰서 쓴다 (match_character)."""
    ui, s = ui_view(full)
    if ui is None or ui.shape[0] < 100:
        return None
    H = ui.shape[0]
    crop = full[int((H - 40) * s):int((H - 18) * s), 0:int(220 * s)]
    if s != 1.0:
        crop = cv2.resize(crop, (220, 22), interpolation=cv2.INTER_AREA)
    m = re.search(r"(\d{2,3})\s*(\S.*)", " ".join(ocr_lines(crop)))
    if not m:
        return None
    level, name = int(m.group(1)), re.sub(r"\s", "", m.group(2))
    if not 10 <= level <= 300 or len(name) < 2:
        return None
    return level, name


def _jamo(s):
    """한글을 자모로 풀어 쓴다 (글자 하나가 조금 틀려도 비슷하게 보이게: 레→리 는 모음만 다름)."""
    out = []
    for ch in s:
        c = ord(ch) - 0xAC00
        if 0 <= c < 11172:
            out += [chr(0x1100 + c // 588), chr(0x1161 + c % 588 // 28)] + ([chr(0x11A7 + c % 28)] if c % 28 else [])
        else:
            out.append(ch.lower())
    return "".join(out)


def match_character(level, ocr_name, account):
    """읽은 레벨·이름 → 계정 캐릭터 목록에서 그 캐릭터 이름. 확실하지 않으면 None.
    목록의 레벨은 받아 둔 때 값이라 지금보다 낮을 수 있다 (높을 수는 없음)."""
    import difflib
    want = _jamo(ocr_name)
    scored = sorted(((difflib.SequenceMatcher(None, want, _jamo(c["name"])).ratio(), c["name"])
                     for c in account if level - 15 <= (c.get("level") or 0) <= level), reverse=True)
    if not scored or scored[0][0] < 0.6:
        return None
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.08:
        return None
    return scored[0][1]


def _load_asset(name):
    try:
        return cv2.imdecode(np.fromfile(str(ASSETS / name), np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None


SOL_CLOSE = _load_asset("sol_close.png")     # 솔 에르다 창 오른쪽 위 × (게이지가 얼마나 찼든 그대로라 먼저 찾는다)
SOL_GAUGE = _load_asset("sol_gauge.png")     # 솔 에르다 창의 게이지 막대 왼쪽 끝 (× 가 가려졌을 때)


def _col_spans(mask):
    """글자가 있는 세로 구간 [(시작, 끝)]."""
    occ = mask.any(axis=0)
    out, i = [], 0
    while i < len(occ):
        if occ[i]:
            j = i
            while j < len(occ) and occ[j]:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


_SOL_SEEN = {}      # {화면 크기: (찾은 표시 번호, x, y)} — 마지막으로 찾은 솔 에르다 창 자리


def read_fragments(full, ui=None, s=1.0):
    """솔 에르다 창 오른쪽의 조각 개수. 창이 없거나 못 읽으면 None.
    글자 인식은 이 작은 글꼴을 자주 틀려서 숫자 모양과 직접 비교한다.
    큰 화면(s > 1)은 ui(768 높이로 줄인 화면)에서 창을 찾고 글자는 원래 화면(full)에서 읽는다."""
    if SOL_GAUGE is None or SOL_CLOSE is None or full is None:
        return None
    ui = full if ui is None else ui
    H = ui.shape[0]
    y0 = H // 2
    lower = ui[y0:]
    scaled = s > 1.01
    # 숫자 줄의 왼쪽 위 = × 에서 (-140, +36), 게이지 왼쪽 끝에서 (-3, 0). 줄인 화면은 흐려서 기준을 조금 낮춘다
    marks = ((SOL_CLOSE, -140, 36, 0.78 if scaled else 0.9), (SOL_GAUGE, -3, 0, 0.82 if scaled else 0.85))
    hit, last = None, _SOL_SEEN.get(lower.shape[:2])
    if last is not None:                            # 창은 잘 안 움직이니 지난번 자리 근처만 먼저
        i, px, py = last
        tmpl, dx, dy, thr = marks[i]
        ax, ay = max(0, px - 8), max(0, py - 8)
        near = lower[ay:py + tmpl.shape[0] + 8, ax:px + tmpl.shape[1] + 8]
        if near.shape[0] >= tmpl.shape[0] and near.shape[1] >= tmpl.shape[1]:
            _, v, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(near, tmpl, cv2.TM_CCOEFF_NORMED))
            if v >= thr:
                hit = (i, x + ax, y + ay)
    if hit is None:
        for i, (tmpl, dx, dy, thr) in enumerate(marks):
            _, v, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(lower, tmpl, cv2.TM_CCOEFF_NORMED))
            if v >= thr:
                hit = (i, x, y)
                break
        else:
            _SOL_SEEN.clear()
            return None
    _SOL_SEEN.clear()
    _SOL_SEEN[lower.shape[:2]] = hit
    i, x, y = hit
    x, y = x + marks[i][1], y + y0 + marks[i][2]
    rh, rw, split = round(18 * s), round(160 * s), round(88 * s)
    X, Y = round(x * s), round(y * s)
    row = full[Y:Y + rh, max(0, X):X + rw]
    if 0 < -X < 10 and row.shape[0] == rh:              # 창이 화면 왼쪽 끝에 붙어 몇 px 잘림 → 검게 채움
        row = cv2.copyMakeBorder(row, 0, 0, -X, 0, cv2.BORDER_CONSTANT, value=(0, 0, 0))
    if row.shape[:2] != (rh, rw):
        return None
    wt = 130 if scaled else 170                         # 늘린 화면은 흰 글자가 덜 밝다
    m = row.min(axis=2) > wt
    left, right = _col_spans(m[:, :split]), _col_spans(m[:, split:])
    if len(left) < 5 or not right:
        return None
    if scaled:      # 늘려 그린 글자는 글자 인식이 자주 틀려서(17 → 11) 큰 화면 숫자 모양과 직접 비교한다
        Xc = max(0, X)                                  # 위아래로 3px 넉넉히 잘라 숫자 모양을 조금씩 옮겨 가며 맞춘다
        band = full[max(0, Y - 3):Y + rh + 3, Xc:X + rw]
        if X < 0:
            band = cv2.copyMakeBorder(band, 0, 0, -X, 0, cv2.BORDER_CONSTANT, value=(0, 0, 0))
        return _read_count_scaled(band, [(a + split, b + split) for a, b in right], s)
    return _read_count_pixels(m[:, split:], right)


# 1:1 화면 솔 에르다 창 숫자 모양 (세로 5px, 1 은 왼쪽 빈칸 없이)
SOL_DIGITS = {ch: np.array([[c == "#" for c in ln] for ln in rows.split()]) for ch, rows in {
    "0": ".###. #...# #...# #...# .###.", "1": "## .# .# .# .#",
    "2": "####. ....# .###. #.... #####", "3": "####. ....# .###. ....# ####.",
    "4": "#...# #...# ##### ....# ....#", "5": "##### #.... ####. ....# ####.",
    "6": ".###. #.... ####. #...# .###.", "7": "#### ...# ...# ..#. ..#.",
    "8": ".###. #...# .###. #...# .###.", "9": ".###. #...# .#### ....# .###."}.items()}


def _read_count_pixels(mask, spans):
    """1:1 화면의 조각 개수. mask: 흰 글자 자리, spans: 숫자 칸 [(시작 x, 끝 x)].
    예전엔 Windows 글자 인식을 썼는데 64 → 54, 57 → 51, 70 → 10 처럼 늘 똑같이 틀리는 숫자가 있어서,
    줄었다가 돌아온 만큼을 얻은 조각으로 더 셌다. 픽셀이 1개 넘게 다르거나 둘과 똑같이 비슷하면 안 읽는다."""
    ys = np.flatnonzero(mask.any(axis=1))
    if not 1 <= len(spans) <= 4 or len(ys) == 0 or ys[-1] - ys[0] != 4:
        return None
    text = ""
    for a, b in spans:
        g = mask[ys[0]:ys[0] + 5, a:b]
        near = sorted((int((g != t).sum()), ch) for ch, t in SOL_DIGITS.items() if t.shape == g.shape)
        if not near or near[0][0] > 1 or (len(near) > 1 and near[0][0] == near[1][0]):
            return None
        text += near[0][1]
    return int(text)


def _load_sol_digits():
    try:
        z = np.load(ASSETS / "sol_digits_big.npz")
        return [(chr(int(k.split("_")[0])), z[k].astype(np.float32)) for k in z.files]
    except Exception:
        return []


SOL_DIGITS_BIG = _load_sol_digits()   # 1920×1080 솔 에르다 창 숫자 모양 (흑백 밝기, 글자 ± 1px)


def _read_count_scaled(band, spans, s):
    """큰 화면 솔 에르다 창의 조각 개수. 숫자마다 가장 닮은 모양을 고르고, 애매하면(점수 낮음 · 2등과 비슷) 안 읽는다.
    band: 숫자 줄 + 위아래 3px, spans: 숫자 칸 [(시작 x, 끝 x)]. 숫자 모양은 1920×1080(배율 1.406)에서 떠 온 것."""
    if not SOL_DIGITS_BIG or not 1 <= len(spans) <= 4:
        return None
    k = s / (1080 / 768)
    g_all = band.min(axis=2).astype(np.float32)
    text = ""
    for a, b in spans:
        region = g_all[:, max(0, a - 3):b + 3]
        scores = {}
        for ch, t in SOL_DIGITS_BIG:
            if abs(k - 1) > 0.02:
                t = cv2.resize(t, (max(1, round(t.shape[1] * k)), max(1, round(t.shape[0] * k))))
            if abs(t.shape[1] - 2 - (b - a)) > 2 or t.shape[0] > region.shape[0] or t.shape[1] > region.shape[1]:
                continue
            v = float(cv2.matchTemplate(region, t, cv2.TM_CCOEFF_NORMED).max())
            scores[ch] = max(scores.get(ch, -1.0), v)
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        if not ranked or ranked[0][1] < 0.85 or (len(ranked) > 1 and ranked[0][1] - ranked[1][1] < 0.05):
            return None
        text += ranked[0][0]
    return int(text)


BUFF_ROW_VOICES = {   # 버프 알림 줄마다의 목소리 (부드러운 목소리, MeloTTS 로 만듦)
    "all": ("비약이 곧 끝나요!", APP_DIR / "voices" / "buff_potion.wav"),
    "booster": ("부스터 다시 쓰세요!", APP_DIR / "voices" / "buff_booster.wav"),
    "extra": ("야누스가 꺼질 것 같아요!", APP_DIR / "voices" / "buff_janus.wav"),
}


def buff_sound_items(kind):
    """버프 알림 줄에서 고를 수 있는 소리 [(키, 보일 이름, 파일)]: 그 줄 목소리 + 멜로디들 (룬 목소리는 뺌)."""
    items = []
    if kind in BUFF_ROW_VOICES:
        text, path = BUFF_ROW_VOICES[kind]
        items.append(("voice", f"목소리 ({text})", path))
    items += [(path.stem, name, path) for name, path in list_sounds()
              if path.stem not in ("voice", "voice_robot")]
    return items


def alert_potion(kind=None, sound=None):
    """버프 알림 소리. sound: 'voice'(그 줄 목소리) 또는 sounds 폴더 파일 이름. 없으면 띠링 띠링."""
    path = next((p for k, _, p in buff_sound_items(kind) if k == sound), None) if kind else None
    play_sound(path if path is not None and Path(path).exists() else POTION_SOUND)


# ---------------------------------------------------------------- 화면 받아오기

class BuffEnds:
    """버프마다 끝날 시각을 기억해 둔다. 알림 시점에 아이콘이 가려져(맵 이동, 창·메시지에 덮임) 남은 시간을
    못 읽어도 제때 알리려고 — 전에는 그 몇 초를 못 읽으면 알림 없이 지나갔다."""

    def __init__(self):
        self.ends = {}          # {아이콘 종류: (끝날 시각, 마지막으로 읽은 시각)}
        self.told = {}          # {아이콘 종류: 이미 알린 끝날 시각}

    def seen(self, kind, secs, now):
        self.ends[kind] = (now + secs, now)

    def tell(self, kind):
        """이 버프는 알렸다 (같은 끝을 또 알리지 않게)."""
        if kind in self.ends:
            self.told[kind] = self.ends[kind][0]

    def missed(self, kinds, visible, before, now, max_age):
        """지금 안 보이는데 알림 시점이 된 버프의 끝날 시각. 없으면 None.
        max_age 초 넘게 못 읽은 것은 다시 썼거나 캐릭터를 바꿨을 수 있어 믿지 않는다."""
        for k in kinds:
            end, read_at = self.ends.get(k, (0, 0))
            if k in visible or not end - before <= now < end or now - read_at > max_age:
                continue
            if abs(end - self.told.get(k, 0)) < 15:
                continue
            self.told[k] = end
            return end
        return None


class WindowStream:
    """한 창의 화면을 Windows 그래픽 캡처로 계속 받아온다. 다른 창이 위에 덮여 있어도
    그 창 자체의 화면이 들어온다 (최소화하면 새 화면이 오지 않음)."""

    def __init__(self, hwnd, interval_ms=200):
        self.hwnd = hwnd
        self.frame = None
        self.frame_time = 0.0
        self.created = time.time()
        self.closed = False
        self.stopping = False
        cap = WindowsCapture(cursor_capture=False, draw_border=False,
                             minimum_update_interval=interval_ms, window_hwnd=hwnd)

        @cap.event
        def on_frame_arrived(frame, control):
            if self.stopping:
                control.stop()
                return
            now = time.time()
            if now - self.frame_time < 0.3:         # 감시는 0.4초마다 보므로 그 사이 화면은 복사하지 않는다
                return
            buf = frame.frame_buffer
            try:
                self.frame = cv2.cvtColor(buf, cv2.COLOR_BGRA2BGR)
            except cv2.error:
                self.frame = buf[:, :, :3].copy()
            self.frame_time = now

        @cap.event
        def on_closed():
            self.closed = True

        self.control = cap.start_free_threaded()

    def stale(self):
        last = self.frame_time or self.created
        return self.closed or time.time() - last > 8

    def stop(self):
        """멈추기는 뒤에서: 캡처 쪽이 응답이 없으면 control.stop() 이 끝나지 않아 감시 전체가 멈췄었다."""
        self.stopping = True

        def job():
            try:
                self.control.stop()
            except Exception:
                pass
        threading.Thread(target=job, daemon=True).start()


class Grabber:
    """감시 대상 화면을 받아 미니맵 칸 / 경험치바를 잘라 돌려준다.
    앱 창이면 창 직접 캡처(가려져도 OK), 모니터/직접 지정이면 화면 캡처."""

    def __init__(self, app):
        self.app = app
        self.sct = mss.MSS()
        self.stream = None
        self.wgc_retry_at = float("inf") if WindowsCapture is None else 0.0   # 이때까지는 호환 공유로
        self.box = None
        self.last_find = 0.0
        self.band = None
        self.last_band_find = 0.0
        self.maple_hwnd, self.maple_look = None, 0.0     # 호환 공유(모니터)일 때 메이플 창

    def close(self):
        if self.stream:
            self.stream.stop()
            self.stream = None
        self.sct.close()

    def full_image(self):
        """(대상 전체 화면, 오류 메시지, 방식 설명)"""
        app, t = self.app, self.app.target
        if t["kind"] == "window":
            hwnd = app.resolve_hwnd()
            if hwnd is None:
                return None, "선택한 창을 찾을 수 없어요 (닫혔나 봐요). 기다리는 중…", ""
            if user32.IsIconic(hwnd):
                return None, "게임 창이 최소화돼 있어요. 창을 열어만 두면 다른 창에 가려져도 괜찮아요.", ""
            if time.time() >= self.wgc_retry_at and app.cfg.get("capture_mode", "wgc") == "wgc":
                if self.stream is None or self.stream.hwnd != hwnd or self.stream.stale():
                    if self.stream:
                        self.stream.stop()
                    try:
                        self.stream = WindowStream(hwnd)
                    except Exception:
                        # 게임이 막 켜질 땐 잠깐 실패할 수 있다 → 30초 뒤 다시 (전엔 감시를 껐다 켤 때까지 호환 공유로 남았다)
                        self.stream, self.wgc_retry_at = None, time.time() + 30
                if self.stream is not None:
                    if self.stream.frame is None:
                        return None, "게임 화면을 받아오는 중…", ""
                    return self.stream.frame, None, f"{t['exe']} · 기본 공유 (가려져도 OK)"
            r = client_rect(hwnd)
            if r is None:
                return None, "선택한 창이 안 보여요. 기다리는 중…", ""
            if self.stream:
                self.stream.stop()
                self.stream = None
            return np.array(self.sct.grab(r))[:, :, :3], None, f"{t['exe']} · 호환 공유 (가리면 안 돼요)"
        r = app.target_rect()
        if r is None:
            return None, "선택한 모니터를 찾을 수 없어요.", ""
        # 이 모니터에 메이플 창이 보이면 그 창 부분만 (비약 · 부스터 위치를 창 기준으로 찾기 때문)
        if not (self.maple_hwnd and user32.IsWindow(self.maple_hwnd)) and time.time() - self.maple_look > 3:
            self.maple_hwnd, self.maple_look = find_window_by_exe(DEFAULT_EXE), time.time()
        g = client_rect(self.maple_hwnd) if self.maple_hwnd else None
        if g is not None:
            cx, cy = g["left"] + g["width"] // 2, g["top"] + g["height"] // 2
            if r["left"] <= cx < r["left"] + r["width"] and r["top"] <= cy < r["top"] + r["height"]:
                return np.array(self.sct.grab(g))[:, :, :3], None, \
                    f"모니터 {t['index']} · 호환 공유 (메이플을 가리면 안 돼요)"
        return np.array(self.sct.grab(r))[:, :, :3], None, f"모니터 {t['index']} · 호환 공유 (메이플이 안 보여요)"

    def minimap(self, full):
        """(미니맵 이미지, 오류 메시지)"""
        cfg = self.app.cfg
        if cfg.get("manual_region"):
            return np.array(self.sct.grab(cfg["manual_region"]))[:, :, :3].copy(), None
        if full is None:
            return None, None
        now = time.time()
        if self.box is None or now - self.last_find > 3.0:   # 미니맵 이동/창 크기 변경 따라가기
            self.box = find_minimap(full, cfg)
            self.last_find = now
            if self.box is None:
                return None, "미니맵을 찾는 중… 게임에서 미니맵이 열려 있는지 확인해 주세요."
        x, y, w, h = self.box
        img = full[y:y + h, x:x + w].copy()
        if img.shape[0] != h or img.shape[1] != w or not minimap_still_there(img, cfg):
            self.box = None
            return None, "미니맵을 다시 찾는 중…"
        return img, None

    def exp_band(self, full):
        """(경험치 상태 지문, 오류 메시지)"""
        if full is None:
            return None, None
        now = time.time()
        if not is_bright(full):                  # 맵 이동 등으로 화면이 잠깐 까매짐
            return None, "화면 전환 중…"
        if self.band is None or now - self.last_band_find > 5.0:
            found = find_exp_band(full)
            self.last_band_find = now
            if found is not None:
                self.band = found
            elif self.band is None:              # 한 번 찾은 위치는 잠깐 못 찾아도 유지
                return None, "경험치바를 찾는 중… (게임 화면 맨 아래)"
        y0, y1 = self.band
        if y1 > full.shape[0]:
            self.band = None
            return None, "경험치바를 다시 찾는 중…"
        return exp_signature(full, self.band), None


# ---------------------------------------------------------------- 미니맵 직접 지정

class RegionSelector:
    def __init__(self, root, img_bgr, left, top):
        self.result = None
        self.start = None
        self.rect_id = None
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        h, w = img_bgr.shape[:2]
        self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)))
        self.win.geometry(f"{w}x{h}+{left}+{top}")
        self.canvas = tk.Canvas(self.win, width=w, height=h, highlightthickness=0, cursor="crosshair")
        self.canvas.pack()
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        self.canvas.create_text(20, 20, anchor="nw", fill="yellow", font=("맑은 고딕", 16, "bold"),
                                text="미니맵 부분을 드래그하세요 — ESC 취소")
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.win.bind("<Escape>", lambda e: self.win.destroy())
        self.win.focus_force()
        self.win.grab_set()
        root.wait_window(self.win)

    def on_press(self, e):
        self.start = (e.x, e.y)
        if self.rect_id:
            self.canvas.delete(self.rect_id)
        self.rect_id = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="red", width=2)

    def on_drag(self, e):
        if self.start:
            self.canvas.coords(self.rect_id, self.start[0], self.start[1], e.x, e.y)

    def on_release(self, e):
        if not self.start:
            return
        x, y = min(self.start[0], e.x), min(self.start[1], e.y)
        w, h = abs(e.x - self.start[0]), abs(e.y - self.start[1])
        if w >= 10 and h >= 10:
            self.result = (x, y, w, h)
            self.win.destroy()


# ---------------------------------------------------------------- 메인 앱 (화면)

C = {                       # 어두운 테마 · 룬의 파란색을 강조색으로
    "bg": "#0F1115",
    "card": "#181B21",
    "line": "#2A2E37",
    "field": "#22262E",         # 칸 · 버튼 바탕
    "text": "#E8EAF0",
    "sub": "#8B93A3",
    "accent": "#3D7EF0",        # 룬 파랑
    "accent_hover": "#2F6BD6",
    "accent_soft": "#1C2740",   # 연한 강조 바탕 (마우스 올림 등)
    "accent_hover_soft": "#263559",
    "accent_text": "#8DB4FF",   # 어두운 바탕 위 강조 글자
    "mint": "#4CD39B",
    "rune": "#A97CFF",          # 룬 떴을 때 보라
    "rune_soft": "#231A36",
    "gray": "#5A6170",
    "preview": "#0B0D10",
}
FONT = "맑은 고딕"
REPEAT_OPTIONS = {"한 번만": 0, "15초": 15, "30초": 30, "60초": 60}

EXP_OPTIONS = {"15초": 15, "30초": 30}

STATES = {
    "idle":   ("쉬는 중", C["gray"], C["card"]),
    "off":    ("룬 알림 꺼짐", C["gray"], C["card"]),
    "search": ("미니맵 찾는 중", "#F5B14C", C["card"]),
    "watch":  ("감시 중 · 룬 없음", C["mint"], C["card"]),
    "rune":   ("룬이 나타났어요!", C["rune"], C["rune_soft"]),
}
POTION_COLORS = {"idle": C["gray"], "off": C["gray"], "search": "#F5B14C", "ok": C["mint"], "soon": "#FF6B6B"}
EXP_COLORS = {"idle": C["gray"], "off": C["gray"], "search": "#F5B14C",
              "wait": "#F5B14C", "ok": C["mint"], "stopped": "#FF6B6B"}


class PipWindow:
    """게임 위에 떠 있는 작은 창: 룬이 뜰 때까지 남은 시간 + 부스터 남은 시간.
    부스터가 알림 시점(기본 10초) 아래로 내려가면 빨갛게 깜빡인다. 끌어서 옮기고, 두 번 누르면 큰 창."""

    W = 250

    def __init__(self, app):
        self.app = app
        k = self.k = PIP_SCALES.get(app.cfg.get("pip_size"), 1.0)     # 설정의 PIP 크기
        S = lambda v: max(1, round(v * k))
        W = S(self.W)
        self.data = None
        self.flash = False
        self.drag = None
        f = lambda size, bold=False: ctk.CTkFont(FONT, S(size), "bold" if bold else "normal")
        win = self.win = ctk.CTkToplevel(app.root, fg_color=C["bg"])
        win.withdraw()
        win.title("룬 알리미")              # 작업 표시줄 미리보기에 "CTkToplevel" 대신
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", PIP_ALPHAS.get(app.cfg.get("pip_alpha"), 0.93))
        self.box = ctk.CTkFrame(win, fg_color=C["card"], corner_radius=0, border_width=2,
                                border_color=C["line"], width=W)
        self.box.pack(fill="both", expand=True)

        top = ctk.CTkFrame(self.box, fg_color="transparent")
        top.pack(fill="x", padx=S(12), pady=(S(8), 0))
        self.rune_icon = None
        try:
            pil = Image.open(ASSETS / "icon_rune.png").convert("RGBA")
            self.rune_icon = ctk.CTkImage(light_image=pil, size=(S(18), S(18)))
        except Exception:
            pass
        ctk.CTkLabel(top, text=" 룬", image=self.rune_icon, compound="left", font=f(12, True),
                     text_color=C["sub"]).pack(side="left")
        close = ctk.CTkButton(top, text="×", width=S(22), height=S(22), corner_radius=S(11), font=f(14, True),
                              fg_color="transparent", hover_color=C["accent_soft"], text_color=C["sub"],
                              command=lambda: app.toggle_pip(False))
        close.pack(side="right")
        # 감시 켜기/끄기: 감시 중이면 ■ (누르면 멈춤), 멈춰 있으면 ▶ (누르면 시작)
        self.watch_btn = watch = ctk.CTkButton(top, text="", width=S(22), height=S(22), corner_radius=S(11), font=f(10, True),
                                               command=app.toggle)
        watch.pack(side="right", padx=(0, S(4)))
        self.refresh_watch_btn()
        used = ctk.CTkButton(top, text="룬 씀", width=S(44), height=S(20), corner_radius=S(10), font=f(10, True),
                             fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                             command=app.mark_rune_used)       # 자동으로 못 잡았을 때 눌러서 15분 세기
        used.pack(side="right", padx=(0, S(4)))
        self.rune_sub = ctk.CTkLabel(top, text="", font=f(10), text_color=C["sub"])
        self.rune_sub.pack(side="right", padx=(0, S(4)))
        self.rune_big = ctk.CTkLabel(self.box, text="--", font=f(28, True), text_color=C["text"], height=S(38))
        self.rune_big.pack(anchor="w", padx=S(14))
        self.rune_bar = ctk.CTkProgressBar(self.box, width=W - S(28), height=S(6), corner_radius=S(3),
                                           fg_color=C["field"], progress_color=C["rune"])
        self.rune_bar.set(0)
        self.rune_bar.pack(padx=S(14), pady=(0, S(8)))

        self.boost_box = ctk.CTkFrame(self.box, fg_color=C["field"], corner_radius=S(10))
        self.boost_box.pack(fill="x", padx=S(10), pady=(0, S(10)))
        try:
            pil = Image.open(ASSETS / "icon_booster.png").convert("RGBA")
            bimg = ctk.CTkImage(light_image=pil, size=(S(22), S(22)))
        except Exception:
            bimg = None
        self.boost_name = ctk.CTkLabel(self.boost_box, text=" 부스터", image=bimg, compound="left",
                                       font=f(12, True), text_color=C["text"])
        self.boost_name.pack(side="left", padx=(S(8), 0), pady=S(6))
        self.boost_val = ctk.CTkLabel(self.boost_box, text="--", font=f(15, True), text_color=C["sub"])
        self.boost_val.pack(side="right", padx=S(10))

        # 비약 · 유니온 버프 / 야누스: 알림을 켠 줄만 보인다 (부스터처럼 남은 시간, 알림 시점이면 빨갛게)
        self.buff_rows = {}
        for kind, icon_name, name in (("all", "bottle_yellow.png", " 비약·유니온"), ("extra", "buff_extra.png", " 야누스")):
            box = ctk.CTkFrame(self.box, fg_color=C["field"], corner_radius=S(10))
            try:
                pil = Image.open(ASSETS / icon_name).convert("RGBA")
                img = ctk.CTkImage(light_image=pil, size=(S(22), S(22)))
            except Exception:
                img = None
            ctk.CTkLabel(box, text=name, image=img, compound="left", font=f(12, True),
                         text_color=C["text"]).pack(side="left", padx=(S(8), 0), pady=S(6))
            val = ctk.CTkLabel(box, text="--", font=f(15, True), text_color=C["sub"])
            val.pack(side="right", padx=S(10))
            self.buff_rows[kind] = {"box": box, "val": val, "shown": False}

        # 오늘 얻은 조각 (설정에서 끌 수 있음)
        self.frag_box = ctk.CTkFrame(self.box, fg_color=C["field"], corner_radius=S(10))
        self.frag_shown = False
        ctk.CTkLabel(self.frag_box, text="◆", font=f(15, True), text_color="#B9A2FF", width=S(22)).pack(
            side="left", padx=(S(8), 0), pady=S(6))
        ctk.CTkLabel(self.frag_box, text=" 조각", font=f(12, True), text_color=C["text"]).pack(side="left")
        self.frag_val = ctk.CTkLabel(self.frag_box, text="--", font=f(15, True), text_color=C["sub"])
        self.frag_val.pack(side="right", padx=S(10))

        # 축복의 룬: 일반 룬을 몇 번 더 풀어야 하는지 (오른쪽 클릭으로 직접 맞추기)
        self.boost_box.pack_configure(pady=(0, S(6)))
        self.bless_box = ctk.CTkFrame(self.box, fg_color=C["field"], corner_radius=S(10))
        self.bless_box.pack(fill="x", padx=S(10), pady=(0, S(10)))
        try:
            pil = Image.open(ASSETS / "icon_bless.png").convert("RGBA")
            limg = ctk.CTkImage(light_image=pil, size=(S(22), S(22)))
        except Exception:
            limg = None
        ctk.CTkLabel(self.bless_box, text=" 축복의 룬", image=limg, compound="left",
                     font=f(12, True), text_color=C["text"]).pack(side="left", padx=(S(8), 0), pady=S(6))
        self.bless_val = ctk.CTkLabel(self.bless_box, text="--", font=f(15, True), text_color=C["sub"])
        self.bless_val.pack(side="right", padx=S(10))
        for wdg in self.all_widgets(self.bless_box):
            wdg.bind("<Button-3>", lambda e: app.set_bless_count(), add="+")
        self.S = S
        self.show_buff_rows()

        for wdg in self.all_widgets(win):
            if wdg not in (close, used, watch) and wdg.master not in (close, used, watch):
                wdg.bind("<ButtonPress-1>", self.on_press, add="+")
                wdg.bind("<B1-Motion>", self.on_drag, add="+")
                wdg.bind("<ButtonRelease-1>", self.on_release, add="+")
                wdg.bind("<Double-Button-1>", lambda e: app.show_window(), add="+")

        pos = app.cfg.get("pip_pos")
        x, y = (int(pos[0]), int(pos[1])) if pos else (40, 160)
        if not self.on_some_monitor(x, y):     # 지난 위치의 모니터가 빠졌으면 주 모니터 안으로
            sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
            x, y = max(0, min(x, sw - 120)), max(0, min(y, sh - 80))
        tk.Toplevel.wm_geometry(win, f"+{x}+{y}")        # 실제 화면 좌표 그대로 (배율 적용 안 함)
        win.deiconify()
        win.after(150, self.exclude_from_capture)
        self.update(None)
        self.tick()

    def refresh_watch_btn(self):
        if self.app.running:
            self.watch_btn.configure(text="■", fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"],
                                     text_color=C["accent_text"])
        else:
            self.watch_btn.configure(text="▶", fg_color=C["accent"], hover_color=C["accent_hover"],
                                     text_color="#FFFFFF")

    @staticmethod
    def on_some_monitor(x, y):
        """창 왼쪽 위 (x, y) 에서 창이 충분히 보이는 모니터가 있는지 (두 번째 모니터 포함)."""
        try:
            with mss.MSS() as sct:
                return any(m["left"] <= x <= m["left"] + m["width"] - 120
                           and m["top"] <= y <= m["top"] + m["height"] - 80 for m in sct.monitors[1:])
        except Exception:
            return False

    @staticmethod
    def all_widgets(w):
        out = [w]
        for c in w.winfo_children():
            out += PipWindow.all_widgets(c)
        return out

    def exclude_from_capture(self):
        """호환 공유(화면 그대로 캡처)일 때 이 창이 미니맵·버프창을 가려도 감지에 안 섞이게."""
        try:
            hwnd = user32.GetAncestor(self.win.winfo_id(), 2)     # GA_ROOT
            user32.SetWindowDisplayAffinity(hwnd, 0x11)            # WDA_EXCLUDEFROMCAPTURE
        except Exception:
            pass

    def on_press(self, e):
        self.drag = (e.x_root - self.win.winfo_x(), e.y_root - self.win.winfo_y())

    def on_drag(self, e):
        if self.drag:
            tk.Toplevel.wm_geometry(self.win, f"+{e.x_root - self.drag[0]}+{e.y_root - self.drag[1]}")

    def on_release(self, e):
        if self.drag:
            self.drag = None
            self.app.cfg["pip_pos"] = [self.win.winfo_x(), self.win.winfo_y()]
            save_config(self.app.cfg)

    def destroy(self):
        try:
            self.win.destroy()
        except Exception:
            pass

    def tick(self):
        """깜빡임 + 항상 위 유지."""
        try:
            if not self.win.winfo_exists():
                return
        except Exception:
            return
        self.flash = not self.flash
        self.render()
        self.win.attributes("-topmost", True)
        self.win.after(350, self.tick)

    def update(self, data):
        self.data = data
        self.render()

    def render(self):
        d = self.data
        border = C["line"]
        bar, bar_color = 0.0, C["rune"]
        # --- 룬
        if d is None:
            big, sub, color = "--", "감시 꺼짐", C["gray"]
        elif d["rune"] == "off":
            big, sub, color = "꺼짐", "룬 알림이 꺼져 있어요", C["gray"]
        elif d["rune_on"]:
            big, sub, color = "룬 떴어요!", "얼른 풀러 가요", C["rune"]
            border = C["rune"] if self.flash else C["line"]
            bar = 1.0
        elif d["cd_on"] and d["cd_left"] is not None:
            left = int(d["cd_left"])
            big = f"{left // 60}:{left % 60:02d}" if left > 0 else "곧 떠요"
            sub, color = "룬 뜰 때까지", C["text"]
            bar, bar_color = 1 - left / max(1, d["cd_total"]), C["accent"]
        elif d["cd_on"]:
            big, sub, color = "쿨타임 중", "다음 룬부터 시간을 셀게요", C["text"]
            bar_color = C["accent"]
        elif d["rune"] == "search":
            big, sub, color = "--", "미니맵 찾는 중", "#F5B14C"
        else:
            big, sub, color = "곧 떠요", "룬 기다리는 중", C["mint"]
            bar, bar_color = 1.0, C["mint"]
        # --- 축복의 룬: 몇 번 남았는지
        n = self.app.cfg.get("bless_count")
        p = bless_chance(n)
        if p is None:
            btext, bcolor = "모름", C["gray"]          # 오른쪽 클릭해서 입력, 또는 축복의 룬을 먹으면 0부터
        elif p == 0:
            btext, bcolor = f"{4 - n}번 남음", C["text"]
        elif p < 100:
            btext, bcolor = f"확률 {p}%", "#B9A2FF"
        else:
            btext, bcolor = "다음 룬!", "#B9A2FF"
        set_w(self.bless_val, text=btext, text_color=bcolor)
        set_w(self.rune_big, text=big, text_color=color)
        set_w(self.rune_sub, text=sub)
        set_w(self.rune_bar, progress_color=bar_color)
        if getattr(self, "_bar", None) != bar:
            self._bar = bar
            self.rune_bar.set(bar)
        # --- 부스터
        b = d.get("booster") if d else None
        warn = False
        if b is None:
            val, vcolor = "--", C["sub"]
        elif b["status"] == "off":
            val, vcolor = "알림 꺼짐", C["gray"]
        elif not b["active"] or b["secs"] is None:
            val, vcolor = "안 쓰는 중", C["sub"]
        elif b["secs"] <= d["booster_before"]:
            warn = True
            val, vcolor = f"다시 쓰세요! {b['secs']}초", "#FFFFFF"
        else:
            val, vcolor = f"{b['secs']}초", C["mint"]
        if warn:
            hot = "#E2525C" if self.flash else "#7A1F28"
            set_w(self.boost_box, fg_color=hot)
            border = "#E2525C"
        else:
            set_w(self.boost_box, fg_color=C["field"])
        set_w(self.boost_val, text=val, text_color=vcolor)
        # --- 비약 · 유니온 버프 / 야누스
        self.show_buff_rows()
        for kind, row in self.buff_rows.items():
            if not row["shown"]:
                continue
            b = d["buffs"].get(kind) if d and d.get("buffs") else None
            before = self.app.cfg["potion_settings"][kind]["before"]
            hot = False
            if b is None:
                val, vcolor = "--", C["sub"]
            elif not b["active"]:
                val, vcolor = "안 쓰는 중", C["sub"]
            elif b["secs"] is None:
                val, vcolor = "10분 이상", C["mint"]
            elif b["secs"] <= before:
                hot = True
                val, vcolor = f"다시 쓰세요! {b['secs']}초", "#FFFFFF"
            else:
                val, vcolor = fmt_secs(b["secs"]), C["mint"]
            if hot:
                set_w(row["box"], fg_color="#E2525C" if self.flash else "#7A1F28")
                border = "#E2525C"
            else:
                set_w(row["box"], fg_color=C["field"])
            set_w(row["val"], text=val, text_color=vcolor)
        # --- 조각
        n = d.get("frag") if d else None
        set_w(self.frag_val, text="--" if n is None else f"{n}개", text_color=C["sub"] if n is None else "#B9A2FF")
        set_w(self.box, border_color=border)

    def show_buff_rows(self):
        """알림을 켠 비약 줄과 조각 줄만 PIP 에 보이게 (설정에서 켜고 끄면 바로 따라감)."""
        S = self.S

        def show(box, on, before):
            if on:
                box.pack(fill="x", padx=S(10), pady=(0, S(6)), before=before)
            else:
                box.pack_forget()
        on = bool(self.app.cfg.get("pip_frag", True))
        if on != self.frag_shown:
            self.frag_shown = on
            show(self.frag_box, on, self.bless_box)
        for kind, row in self.buff_rows.items():
            on = bool(self.app.cfg["potion_settings"][kind]["enabled"])
            if on != row["shown"]:
                row["shown"] = on
                show(row["box"], on, self.frag_box if self.frag_shown else self.bless_box)


class App:
    PREVIEW_W, PREVIEW_H = 330, 90

    def __init__(self):
        self.cfg = load_config()
        self.running = False
        self.sources = []
        self.labels = []
        self.target = None
        self.waiting_for_maple = False
        self.state = None
        self.stats = HuntStats()
        self.exp_idle_now = None

        ctk.set_appearance_mode("dark")
        self.root = ctk.CTk(fg_color=C["bg"])
        self.root.title("룬 알리미")
        self.root.resizable(False, False)

        f = lambda size, bold=False: ctk.CTkFont(FONT, size, "bold" if bold else "normal")

        # --- 머리말
        head = ctk.CTkFrame(self.root, fg_color="transparent")
        head.pack(fill="x", padx=20, pady=(16, 6))
        body = ctk.CTkFrame(self.root, fg_color="transparent")
        body.pack(fill="both", padx=12, pady=(0, 10))
        # 위: 감시할 화면 · 상태 | 오늘 사냥 기록 위, 최근 7일 아래 (두 칸 폭), 아래: 알림 (전체 폭)
        for col in range(3):
            body.grid_columnconfigure(col, minsize=392)
        self.left = ctk.CTkFrame(body, fg_color="transparent", width=392)
        self.left.grid(row=0, column=0, sticky="new")
        self.mid = ctk.CTkFrame(body, fg_color="transparent", width=784)
        self.mid.grid(row=0, column=1, columnspan=2, sticky="new")
        self.right = self.mid
        try:
            logo = Image.open(ASSETS / "icon_rune.png").convert("RGBA")
            ctk.CTkLabel(head, text="", image=ctk.CTkImage(light_image=logo.resize((128, 128), Image.NEAREST), dark_image=logo.resize((128, 128), Image.NEAREST), size=(44, 44))
                         ).pack(side="left")
        except Exception:
            pass
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left", padx=12)
        trow = ctk.CTkFrame(titles, fg_color="transparent")
        trow.pack(anchor="w")
        ctk.CTkLabel(trow, text="룬 알리미", font=f(22, True), text_color=C["text"]).pack(side="left")
        ctk.CTkLabel(trow, text=f"v{APP_VERSION}", font=f(11), text_color=C["sub"]).pack(side="left", padx=(8, 0), pady=(6, 0))
        ctk.CTkLabel(titles, text="룬이 뜨거나 사냥이 멈추면 알려줄게요", font=f(12),
                     text_color=C["sub"]).pack(anchor="w")

        # 소리 크기 (모든 알림)
        VOLUME["value"] = int(self.cfg.get("volume", 80))
        vol = ctk.CTkFrame(head, fg_color=C["card"], corner_radius=16, border_width=1, border_color=C["line"])
        vol.pack(side="right")
        self.vol_icon = ctk.CTkLabel(vol, text="🔊", font=f(14), width=24)
        self.vol_icon.pack(side="left", padx=(12, 2), pady=8)
        ctk.CTkLabel(vol, text="소리", font=f(12, True), text_color=C["text"]).pack(side="left", padx=(0, 8))
        self.vol_slider = ctk.CTkSlider(vol, from_=0, to=100, number_of_steps=20, width=170,
                                        progress_color=C["accent"], button_color=C["accent"],
                                        button_hover_color=C["accent_hover"], fg_color=C["field"],
                                        command=self.on_volume)
        self.vol_slider.set(VOLUME["value"])
        self.vol_slider.pack(side="left")
        self.vol_label = ctk.CTkLabel(vol, text="", font=f(12, True), text_color=C["accent_text"], width=44)
        self.vol_label.pack(side="left", padx=(6, 12))
        self.vol_slider.bind("<ButtonRelease-1>", lambda e: alert_potion())   # 놓으면 미리 듣기
        self.on_volume(VOLUME["value"], save=False)
        self.pip = None
        self.pip_btn = ctk.CTkButton(head, text="PIP 창", width=72, height=34, corner_radius=17, font=f(12, True),
                                     command=self.toggle_pip)
        self.pip_btn.pack(side="right", padx=(0, 8))
        self.refresh_pip_btn()
        self.settings_win, self.settings_ui = None, {}
        self.char_win = None
        ctk.CTkButton(head, text="⚙ 설정", width=72, height=34, corner_radius=17, font=f(12, True),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=self.open_settings).pack(side="right", padx=(0, 8))
        ctk.CTkButton(head, text="내 캐릭터", width=84, height=34, corner_radius=17, font=f(12, True),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=self.open_character).pack(side="right", padx=(0, 8))
        # 켜 둔 사이 새 버전이 나오면 게임 중에 창을 띄우지 않고 이 버튼만 보여 준다
        self.update_info, self.update_win = None, None
        self.update_btn = ctk.CTkButton(head, text="", width=110, height=34, corner_radius=17, font=f(12, True),
                                        fg_color=C["accent"], hover_color=C["accent_hover"],
                                        command=lambda: self.update_info and self.show_update(self.update_info))
        if get_startup():
            set_startup(True)          # 폴더를 옮겼어도 지금 위치로 다시 적어 둔다

        # --- 감시할 화면
        card = self.card(self.left)
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(12, 4))
        ctk.CTkLabel(row, text="감시할 화면", font=f(12, True), text_color=C["text"]).pack(side="left")
        self.mode_chip = ctk.CTkLabel(row, text="", font=f(10, True), text_color=C["accent_text"],
                                      fg_color=C["accent_soft"], corner_radius=8, height=20)
        self.mode_chip.pack(side="right")
        srow = ctk.CTkFrame(card, fg_color=C["field"], corner_radius=12)
        srow.pack(fill="x", padx=14, pady=(4, 14))
        self.source_thumb = ctk.CTkLabel(srow, text="", width=80, height=45)
        self.source_thumb.pack(side="left", padx=8, pady=8)
        names = ctk.CTkFrame(srow, fg_color="transparent")
        names.pack(side="left", fill="x", expand=True)
        self.source_name = ctk.CTkLabel(names, text="", font=f(13, True), text_color=C["text"], anchor="w")
        self.source_name.pack(anchor="w")
        self.source_sub = ctk.CTkLabel(names, text="", font=f(10), text_color=C["sub"], anchor="w")
        self.source_sub.pack(anchor="w")
        ctk.CTkButton(srow, text="변경", width=56, height=30, corner_radius=15, font=f(12, True),
                      fg_color=C["accent"], hover_color=C["accent_hover"],
                      command=self.open_share).pack(side="right", padx=10)

        # --- 상태 + 미니맵 미리보기
        self.status_card = self.card(self.left)
        srow = ctk.CTkFrame(self.status_card, fg_color="transparent")
        srow.pack(fill="x", padx=14, pady=(12, 2))
        self.dot = ctk.CTkLabel(srow, text="●", font=f(16), text_color=C["gray"])
        self.dot.pack(side="left")
        self.state_label = ctk.CTkLabel(srow, text="", font=f(15, True), text_color=C["text"])
        self.state_label.pack(side="left", padx=6)
        self.detail = ctk.CTkLabel(self.status_card, text="", font=f(11), text_color=C["sub"],
                                   anchor="w", justify="left", wraplength=320)
        self.detail.pack(fill="x", padx=16)
        self.preview_box = ctk.CTkFrame(self.status_card, fg_color=C["preview"], corner_radius=12,
                                        width=self.PREVIEW_W + 10, height=self.PREVIEW_H + 10)
        self.preview_box.pack(padx=14, pady=(6, 8))
        self.preview_box.pack_propagate(False)
        self.preview = ctk.CTkLabel(self.preview_box, text="감시를 시작하면 미니맵이 여기 보여요",
                                    font=f(11), text_color=C["sub"])
        self.preview.pack(expand=True)
        erow = ctk.CTkFrame(self.status_card, fg_color="transparent")
        erow.pack(fill="x", padx=14, pady=(0, 12))
        self.exp_dot = ctk.CTkLabel(erow, text="●", font=f(13), text_color=C["gray"])
        self.exp_dot.pack(side="left")
        ctk.CTkLabel(erow, text="사냥", font=f(12, True), text_color=C["text"]).pack(side="left", padx=(6, 8))
        self.exp_label = ctk.CTkLabel(erow, text="", font=f(11), text_color=C["sub"], anchor="w")
        self.exp_label.pack(side="left", fill="x")

        # --- 사냥 기록
        card = self.card(self.mid)
        # 왼쪽: 고른 캐릭터 큰 사진 (누르면 내 캐릭터 창)
        pf = ctk.CTkFrame(card, fg_color=C["field"], corner_radius=12, width=132, height=138)
        pf.pack(side="left", fill="y", padx=(10, 0), pady=10)
        pf.pack_propagate(False)
        self.portrait_img = ctk.CTkLabel(pf, text="", width=86, height=86)
        self.portrait_img.pack(pady=(6, 0))
        self.portrait_name = ctk.CTkLabel(pf, text="내 캐릭터", font=f(12, True), text_color=C["text"], height=18)
        self.portrait_name.pack()
        self.portrait_level = ctk.CTkLabel(pf, text="눌러서 연결", font=f(10), text_color=C["sub"], height=16)
        self.portrait_level.pack(pady=(0, 6))
        for w in (pf, self.portrait_img, self.portrait_name, self.portrait_level):
            w.bind("<Button-1>", lambda e: self.open_character())
            w.configure(cursor="hand2")
        self.portrait_ctk = None
        rbox = ctk.CTkFrame(card, fg_color="transparent")
        rbox.pack(side="left", fill="both", expand=True, padx=(0, 6), pady=4)   # 카드 둥근 모서리를 덮지 않게
        card = rbox
        hrow = ctk.CTkFrame(card, fg_color="transparent")
        hrow.pack(fill="x", padx=14, pady=(10, 2))
        self.record_title = ctk.CTkLabel(hrow, text="오늘 사냥 기록", font=f(12, True), text_color=C["text"])
        self.record_title.pack(side="left")
        self.level_label = ctk.CTkLabel(hrow, text="", font=f(11), text_color=C["sub"])
        self.level_label.pack(side="left", padx=8)
        ctk.CTkButton(hrow, text="초기화", width=56, height=22, corner_radius=11, font=f(10),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=self.reset_stats).pack(side="right")
        grid = ctk.CTkFrame(card, fg_color="transparent")
        grid.pack(fill="x", padx=14, pady=(2, 10))
        grid.grid_columnconfigure((0, 1, 2), weight=1, uniform="c")
        self.stat_values = {}
        self.update_portrait()
        for i, (key, name) in enumerate([("gain", "얻은 경험치"), ("time", "사냥 시간"),
                                         ("frag", "솔 에르다 조각")]):
            cell = ctk.CTkFrame(grid, fg_color=C["field"], corner_radius=10)
            cell.grid(row=0, column=i, sticky="ew", padx=4, pady=4)
            ctk.CTkLabel(cell, text=name, font=f(11), text_color=C["sub"]).pack(anchor="w", padx=12, pady=(10, 0))
            val = ctk.CTkLabel(cell, text="-", font=f(22, True), text_color=C["text"], height=32)
            val.pack(anchor="w", padx=12, pady=(2, 0))
            sub = ctk.CTkLabel(cell, text=" ", font=f(11), text_color=C["sub"], height=16)
            sub.pack(anchor="w", padx=12, pady=(0, 12))
            self.stat_values[key] = (val, sub)

        # --- 최근 7일 (표만)
        card = self.card(self.right)
        wrow = ctk.CTkFrame(card, fg_color="transparent")
        wrow.pack(fill="x", padx=14, pady=(10, 4))
        ctk.CTkLabel(wrow, text="최근 7일", font=f(12, True), text_color=C["text"]).pack(side="left")
        self.week_label = ctk.CTkLabel(wrow, text="", font=f(11), text_color=C["sub"])   # 7일 사냥 효율
        self.week_label.pack(side="left", padx=8)
        tbl = ctk.CTkFrame(card, fg_color="transparent")
        tbl.pack(fill="x", padx=14, pady=(0, 10))
        for col, w in enumerate((190, 200, 190, 150)):
            tbl.grid_columnconfigure(col, minsize=w)
        for col, name in enumerate(("날짜", "사냥 시간", "경험치", "조각")):
            ctk.CTkLabel(tbl, text=name, font=f(11), text_color=C["sub"], height=20).grid(row=0, column=col, sticky="w")
        self.hist_rows = []
        for r_ in range(7):
            cells = [ctk.CTkLabel(tbl, text="", font=f(12, r_ == 0), text_color=C["text"], height=24, anchor="w")
                     for _ in range(4)]
            for col, c in enumerate(cells):
                c.grid(row=r_ + 1, column=col, sticky="w")
            self.hist_rows.append(cells)
        self.hist_shown = 0.0
        ctk.CTkButton(card, text="📅 달력으로 보기", height=28, corner_radius=14, font=f(11, True),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=self.open_calendar).pack(fill="x", padx=14, pady=(4, 12))

        # --- 시작 버튼
        self.toggle_btn = ctk.CTkButton(self.left, text="감시 시작", height=48, corner_radius=24,
                                        font=f(16, True), fg_color=C["accent"],
                                        hover_color=C["accent_hover"], command=self.toggle)
        self.toggle_btn.pack(fill="x", padx=8, pady=(6, 6))

        self.sound_items = list_sounds()

        # --- 아래쪽 작은 메뉴
        foot = ctk.CTkFrame(self.left, fg_color="transparent")
        foot.pack(fill="x", padx=8, pady=(2, 0))
        small = dict(height=22, fg_color="transparent", hover_color=C["accent_soft"],
                     text_color=C["sub"], font=f(11), corner_radius=8)
        ctk.CTkButton(foot, text="미니맵 직접 지정", width=110, command=self.pick_manual,
                      **small).pack(side="left")
        ctk.CTkButton(foot, text="자동 인식으로 되돌리기", width=140, command=self.clear_manual,
                      **small).pack(side="right")

        # --- 버프 알림 (창 아래, 전체 폭)
        bottom = ctk.CTkFrame(self.root, fg_color="transparent")
        bottom.pack(fill="x", padx=12, pady=(0, 12))
        bcard = self.card(bottom)
        bh = ctk.CTkFrame(bcard, fg_color="transparent")
        bh.pack(fill="x", padx=16, pady=(12, 4))
        ctk.CTkLabel(bh, text="알림", font=f(16, True), text_color=C["text"]).pack(side="left")
        ctk.CTkLabel(bh, text="룬 · 사냥 · 비약 · 유니온 · 부스터 · 야누스를 지켜보고 알려줘요", font=f(12),
                     text_color=C["sub"]).pack(side="left", padx=10)
        th = ctk.CTkFrame(bcard, fg_color="transparent")           # 표 제목 (한 번만)
        th.pack(fill="x", padx=12, pady=(6, 0))
        for col, (w, text) in enumerate(zip(self.ROW_COLS, ("", "", "알림 시점", "알림까지", "반복", "상태", ""))):
            th.grid_columnconfigure(col, minsize=w)
            ctk.CTkLabel(th, text=text, font=f(11), text_color=C["sub"], height=18).grid(
                row=0, column=col, sticky="w", padx=(8 if col in (2, 4) else 0, 0))   # 2 · 4 칸 값은 버튼이라 글자가 안쪽에
        line = lambda: ctk.CTkFrame(bcard, fg_color=C["line"], height=1).pack(fill="x", padx=14)
        line()
        rune_row = self.build_row(bcard, f, "룬", self.cfg["rune_enabled"],
                                  lambda: self.toggle_main("rune"), self.edit_rune, badge="icon_rune.png")
        line()
        self.main_rows = {
            "rune": rune_row,
            "exp": self.build_row(bcard, f, "사냥 확인", self.cfg["exp_enabled"],
                                  lambda: self.toggle_main("exp"), self.edit_exp, badge=("EXP", "#E0A100")),
        }
        self.potion_rows = {}
        for row_kind in BUFF_ROWS:
            ctk.CTkFrame(bcard, fg_color=C["line"], height=1).pack(fill="x", padx=14)
            self.potion_rows[row_kind] = self.build_row(
                bcard, f, BUFF_ROWS[row_kind][0], self.cfg["potion_settings"][row_kind]["enabled"],
                lambda k=row_kind: self.toggle_potion(k), lambda k=row_kind: self.edit_potion(k),
                badge="icon_booster.png" if row_kind == "booster" else None)
        self.refresh_main_rows()
        ctk.CTkFrame(bcard, fg_color="transparent", height=6).pack()
        self.reset_potion_rows()

        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.tray = None
        self.tray_hint_shown = False
        self.start_tray()
        _use_app_icon(self.root)                # 아이콘 + 작업 표시줄 이름 (보일 때마다 확인)
        self.set_state("idle", "‘감시 시작’을 누르면 미니맵을 찾아 지켜볼게요.")
        self.set_exp("idle", "감시를 시작하면 경험치가 오르는지 볼게요")
        self.fit_on_screen()
        self.root.after(3000, self.check_update)
        self.show_stats(None)
        self.refresh_sources()
        if self.cfg.get("pip_enabled"):
            self.root.after(400, lambda: self.toggle_pip(True))
        if STARTUP_ARG in sys.argv and self.tray is not None:   # Windows 와 같이 켜질 땐 창 없이 트레이로
            self.tray_hint_shown = True
            self.root.withdraw()
        if self.cfg.get("auto_start", True):        # 마을에선 안 울리니 켜자마자 감시
            self.set_state("search", "곧 감시를 시작해요…")
            self.root.after(1000, lambda: None if self.running else self.start())

    # ---- 자동 업데이트: GitHub Release 에 새 버전이 있으면 물어보고 받아서 바꿔 끼운다
    UPDATE_EVERY_MS = 6 * 3600 * 1000      # 켜 둔 채로도 6시간마다 새 버전 확인

    def check_update(self, popup=True):
        """새 버전 확인. 앱을 켤 때(popup)는 안내 창을 띄우고, 켜 둔 사이 확인할 땐 헤더 버튼만 보여 준다."""
        if not (getattr(sys, "frozen", False) or os.environ.get("RUNE_ALERT_PRETEND_VERSION")):
            return                                   # 소스로 실행할 땐 확인 안 함 (exe 일 때만)
        self.root.after(self.UPDATE_EVERY_MS, lambda: self.check_update(popup=False))

        def run():
            if popup:
                shutil.rmtree(Path(tempfile.gettempdir()) / "rune-alert-update", ignore_errors=True)   # 지난 업데이트 찌꺼기
            try:
                info = fetch_latest_release()
            except Exception:
                return                               # 인터넷이 안 되면 그냥 넘어감
            if info and info["version"] != self.cfg.get("skip_version"):
                self.root.after(0, lambda: self.offer_update(info, popup))
        threading.Thread(target=run, daemon=True).start()

    def offer_update(self, info, popup):
        self.update_info = info
        self.update_btn.configure(text=f"새 버전 {info['version']}")
        if not self.update_btn.winfo_manager():          # 아직 안 붙였으면 (창이 숨어 있어도 정확)
            self.update_btn.pack(side="right", padx=(0, 8))
        if popup:
            self.show_update(info)

    def show_update(self, info):
        if self.update_win is not None and self.update_win.winfo_exists():
            self.update_win.lift()
            self.update_win.focus_force()
            return
        dlg, f, _ = self.option_dialog(f"새 버전 {info['version']}이 나왔어요")
        self.update_win = dlg
        ctk.CTkLabel(dlg, text=f"지금 버전 {APP_VERSION} → 새 버전 {info['version']}", font=f(12),
                     text_color=C["sub"]).pack(anchor="w", padx=20)
        box = ctk.CTkTextbox(dlg, width=440, height=200, corner_radius=10, font=f(12), fg_color=C["field"],
                             text_color=C["text"], wrap="word")
        box.insert("1.0", re.sub(r"[*`]", "", info["notes"]).strip() or "바뀐 내용이 적혀 있지 않아요.")
        box.configure(state="disabled")
        box.pack(padx=20, pady=(8, 8))
        msg = ctk.CTkLabel(dlg, text="업데이트하면 앱이 잠깐 꺼졌다가 새 버전으로 다시 켜져요. 사냥 기록 · 설정은 그대로예요.",
                           font=f(11), text_color=C["sub"], wraplength=440, justify="left")
        msg.pack(anchor="w", padx=20, pady=(0, 10))
        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=(0, 16))

        def skip():
            self.cfg["skip_version"] = info["version"]
            save_config(self.cfg)
            self.update_btn.pack_forget()
            dlg.destroy()

        def start():
            for b in btns:
                b.configure(state="disabled")
            threading.Thread(target=lambda: self.install_update(
                info, msg, lambda: [b.configure(state="normal") for b in btns if b.winfo_exists()]), daemon=True).start()
        btns = [
            ctk.CTkButton(bar, text="이 버전 건너뛰기", width=110, height=32, corner_radius=16, font=f(12),
                          fg_color="transparent", hover_color=C["accent_soft"], text_color=C["sub"], command=skip),
            ctk.CTkButton(bar, text="업데이트", width=96, height=32, corner_radius=16, font=f(12, True),
                          fg_color=C["accent"], hover_color=C["accent_hover"], command=start),
            ctk.CTkButton(bar, text="나중에", width=70, height=32, corner_radius=16, font=f(12),
                          fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                          command=dlg.destroy),
        ]
        btns[0].pack(side="left")
        btns[1].pack(side="right")
        btns[2].pack(side="right", padx=(0, 8))
        dlg.after(50, lambda: (dlg.lift(), dlg.focus_force(), dlg.grab_set()))

    def install_update(self, info, msg, on_fail=None):
        say = lambda t: self.root.after(0, lambda: msg.configure(text=t))
        try:
            work = Path(tempfile.gettempdir()) / "rune-alert-update"
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(parents=True)
            zpath = work / "update.zip"
            req = urllib.request.Request(info["url"], headers={"User-Agent": "rune-alert-updater"})
            with urllib.request.urlopen(req, timeout=30) as r, open(zpath, "wb") as out:
                total, done = int(r.headers.get("Content-Length") or info["size"] or 0), 0
                while chunk := r.read(1 << 18):
                    out.write(chunk)
                    done += len(chunk)
                    if total:
                        say(f"내려받는 중… {done * 100 // total}%  ({done >> 20} / {total >> 20} MB)")
            say("압축 푸는 중…")
            with zipfile.ZipFile(zpath) as z:
                z.extractall(work / "new")
            src = next(p.parent for p in (work / "new").rglob("_internal") if p.is_dir())
            new_exe = next(src.glob("*.exe"))
            script = work / "update.ps1"
            script.write_text(UPDATER_PS1, encoding="utf-8-sig")
            subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                              "-File", str(script), "-ProcId", str(os.getpid()), "-Src", str(src),
                              "-Dst", str(DATA_DIR), "-NewExe", new_exe.name, "-OldExe", Path(sys.executable).name],
                             creationflags=0x08000000)       # CREATE_NO_WINDOW
            say("새 버전으로 다시 켜는 중…")
            self.root.after(800, self.on_close)
        except Exception as e:
            say(f"업데이트를 못 했어요 ({type(e).__name__}). 나중에 다시 해 보거나 GitHub 에서 직접 받아 주세요.")
            if on_fail:
                self.root.after(0, on_fail)          # 버튼 다시 누를 수 있게

    def fit_on_screen(self):
        """창이 화면 아래로 잘리지 않게: 작업 표시줄을 뺀 화면 안 가운데에 놓는다."""
        try:
            self.root.update_idletasks()
            wa = wt.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(wa), 0)   # SPI_GETWORKAREA (주 모니터)
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            r = wt.RECT()
            ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r))
            w, h = r.right - r.left, r.bottom - r.top          # 제목 표시줄까지 포함한 실제 크기
            x = wa.left + max(0, (wa.right - wa.left - w) // 2)
            y = wa.top + max(0, (wa.bottom - wa.top - h) // 2)
            ctypes.windll.user32.SetWindowPos(hwnd, 0, x, y, 0, 0, 0x0001 | 0x0004 | 0x0010)  # 크기 유지 · 순서 유지 · 포커스 안 뺏음
        except Exception:
            pass

    def card(self, parent):
        frame = ctk.CTkFrame(parent, fg_color=C["card"], corner_radius=16,
                             border_width=1, border_color=C["line"])
        frame.pack(fill="x", padx=8, pady=6)
        return frame

    def on_sound_selected(self, name):
        for n, path in self.sound_items:
            if n == name:
                self.cfg["sound"] = path.stem
                save_config(self.cfg)
                alert(self.cfg)   # 고르면 바로 들려주기
                return

    def sync_cfg(self):
        self.cfg["use_voice"] = False   # 목소리는 알림 소리 목록에서 고른다
        save_config(self.cfg)

    # ---- 상태 표시
    def set_state(self, state, detail=None):
        if state != self.state:
            self.state = state
            title, color, card_bg = STATES[state]
            self.dot.configure(text_color=color)
            self.state_label.configure(text=title, text_color=color if state == "rune" else C["text"])
            self.status_card.configure(fg_color=card_bg,
                                       border_color=color if state == "rune" else C["line"])
        if detail is not None:
            set_w(self.detail, text=detail)

    def reset_stats(self):
        from tkinter import messagebox
        if not messagebox.askyesno("오늘 기록 초기화", "오늘 사냥 기록(경험치 · 사냥 시간 · 조각)을 모두 지울까요?\n"
                                   "되돌릴 수 없어요.", parent=self.root, default="no", icon="warning"):
            return
        self.hist_shown = 0.0
        self.stats.reset()
        self.stats.main_need = None         # 초기화하면 본캐도 다시 정한다 (본캐를 바꿨을 때)
        self.stats.save()
        self.show_stats(None)

    def show_stats(self, snap):
        v = self.stat_values

        def put(key, main, sub=" "):
            set_w(v[key][0], text=main)
            set_w(v[key][1], text=sub)

        today = time.strftime("%m월 %d일").lstrip("0").replace(" 0", " ")
        set_w(self.record_title, text=f"오늘 사냥 기록 · {today}")
        if snap is None:
            snap = self.stats.snapshot()
        other = snap["gained_pct"] - snap["hunt_pct"]       # 퀘스트·보상, 앱을 끈 사이 오른 것
        gain = [fmt_korean(snap["gained_exp"])] if snap["gained_exp"] else []
        if other >= 0.01:
            gain.append(f"사냥 외 +{other:.2f}%")
        put("gain", f"+{snap['gained_pct']:.3f}%", " · ".join(gain) or " ")
        rt = snap.get("rate_today")
        subs = []
        if snap["hunt_seconds"] - snap.get("main_seconds", snap["hunt_seconds"]) >= 60:   # 부캐로도 사냥함
            subs.append(f"본캐 {fmt_duration(snap['main_seconds'])}")
        if rt is not None:
            subs.append(f"시간당 +{rt:.3f}%")
        put("time", fmt_duration(snap["hunt_seconds"]), " · ".join(subs) or "실제로 사냥한 시간")
        put("frag", f"+{snap['sol_erda']}개",
            f"지금 {snap['frag_last']}개" if snap["frag_last"] is not None else "솔 에르다 창을 찾는 중")
        parts = []
        if snap["pct"] is not None:
            parts.append(f"지금 {snap['pct']:.3f}%")
        if snap["levels"]:
            parts.append(f"레벨업 {snap['levels']}번!")
        eta = level_eta(snap)
        if eta:
            parts.append(eta)
        set_w(self.level_label, text=" · ".join(parts))
        if time.time() - self.hist_shown > 5:
            self.show_history()

    def open_calendar(self):
        """달력: 날짜마다 얻은 경험치 · 조각 · 사냥 시간. 위에는 그 달 합계."""
        import calendar
        import datetime
        if getattr(self, "cal_win", None) is not None and self.cal_win.winfo_exists():
            self.cal_win.lift()
            self.cal_win.focus_force()
            return
        f = lambda size, bold=False: ctk.CTkFont(FONT, size, "bold" if bold else "normal")
        dlg = self.cal_win = ctk.CTkToplevel(self.root, fg_color=C["bg"])
        dlg.title("사냥 달력")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        today = datetime.date.today()
        view = {"y": today.year, "m": today.month}

        head = ctk.CTkFrame(dlg, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(14, 4))
        nav = dict(width=32, height=28, corner_radius=14, font=f(14, True), fg_color=C["accent_soft"],
                   hover_color=C["accent_hover_soft"], text_color=C["accent_text"])
        ctk.CTkButton(head, text="‹", command=lambda: move(-1), **nav).pack(side="left")
        title = ctk.CTkLabel(head, text="", font=f(16, True), text_color=C["text"], width=130)
        title.pack(side="left", padx=6)
        ctk.CTkButton(head, text="›", command=lambda: move(1), **nav).pack(side="left")
        total = ctk.CTkLabel(head, text="", font=f(12), text_color=C["sub"])
        total.pack(side="right")

        grid = ctk.CTkFrame(dlg, fg_color="transparent")
        grid.pack(padx=12, pady=(4, 14))
        for i, name in enumerate("월화수목금토일"):
            ctk.CTkLabel(grid, text=name, font=f(11, True), height=20,
                         text_color="#E2525C" if i == 6 else ("#5BB8D6" if i == 5 else C["sub"])).grid(row=0, column=i)
        cells = []
        for r_ in range(6):
            for c_ in range(7):
                box = ctk.CTkFrame(grid, fg_color=C["card"], corner_radius=10, width=104, height=84,
                                   border_width=1, border_color=C["line"])
                box.grid(row=r_ + 1, column=c_, padx=3, pady=3)
                box.pack_propagate(False)
                day = ctk.CTkLabel(box, text="", font=f(11, True), height=16, anchor="w")
                day.pack(fill="x", padx=8, pady=(5, 1))
                lines = [ctk.CTkLabel(box, text="", font=f(10), height=15, anchor="w") for _ in range(3)]
                for ln in lines:
                    ln.pack(fill="x", padx=8)
                cells.append((box, day, lines))

        def record(d):
            if d == today:
                return {k: getattr(self.stats, k) for k in HISTORY_KEYS}
            return self.stats.history.get(d.isoformat())

        def move(step):
            m = view["m"] + step
            view["y"], view["m"] = view["y"] + (m - 1) // 12, (m - 1) % 12 + 1
            draw()

        def draw():
            y, m = view["y"], view["m"]
            title.configure(text=f"{y}년 {m}월")
            weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(y, m)
            sums = {"gained_pct": 0.0, "sol_erda": 0, "hunt_seconds": 0.0}
            for i, (box, day, lines) in enumerate(cells):
                d = weeks[i // 7][i % 7] if i // 7 < len(weeks) else None
                if i // 7 >= len(weeks):          # 그 달이 5주면 6번째 줄은 숨김
                    box.grid_remove()
                    continue
                box.grid()
                if d is None or d.month != m:
                    box.configure(fg_color="transparent", border_color=C["bg"])
                    day.configure(text="")
                    for ln in lines:
                        ln.configure(text="")
                    continue
                rec = record(d) or {}
                pct, frag, secs = rec.get("gained_pct", 0) or 0, rec.get("sol_erda", 0) or 0, rec.get("hunt_seconds", 0) or 0
                for k in sums:
                    sums[k] += rec.get(k, 0) or 0
                played = pct or frag or secs
                is_today = d == today
                box.configure(fg_color=C["accent_soft"] if is_today else C["card"],
                              border_color=C["accent"] if is_today else C["line"])
                wd = d.weekday()
                day.configure(text=f"{d.day}" + ("  오늘" if is_today else ""),
                              text_color=C["accent_text"] if is_today else
                              ("#E2525C" if wd == 6 else ("#5BB8D6" if wd == 5 else C["text"])))
                vals = [(f"경험치 +{pct:.2f}%", "#F5D06B"), (f"조각 {frag}개", "#B9A2FF"),
                        (f"사냥 {fmt_duration(secs)}", C["text"])] if played else [("", C["sub"])] * 3
                for ln, (t, col) in zip(lines, vals):
                    ln.configure(text=t if played and t else "", text_color=col)
                if played:
                    if not frag:
                        lines[1].configure(text="조각 -", text_color=C["gray"])
            total.configure(text=f"이번 달 합계 · 경험치 +{sums['gained_pct']:.2f}%"
                                 f" · 조각 {sums['sol_erda']}개 · 사냥 {fmt_duration(sums['hunt_seconds'])}")

        draw()
        dlg.after(50, lambda: (dlg.lift(), dlg.focus_force()))

    def show_history(self):
        self.hist_shown = time.time()
        e = self.stats.efficiency()
        parts = []
        if e["rate_week"]:
            parts.append(f"시간당 +{e['rate_week']:.3f}%")
        if e["per_day"]:
            parts.append(f"사냥한 날 하루 평균 +{e['per_day']:.2f}%")
        set_w(self.week_label, text=" · ".join(parts))
        days = "월화수목금토일"
        import datetime
        for i, ((d, rec), cells) in enumerate(zip(self.stats.recent(7), self.hist_rows)):
            dt = datetime.date.fromisoformat(d)
            name = "오늘" if i == 0 else ("어제" if i == 1 else f"{dt.month}/{dt.day} ({days[dt.weekday()]})")
            played = rec and (rec["hunt_seconds"] or rec["gained_pct"] or rec.get("sol_erda"))
            color = C["text"] if played else C["gray"]
            cells[0].configure(text=name, text_color=C["accent_text"] if i == 0 else color)
            cells[1].configure(text=fmt_duration(rec["hunt_seconds"]) if played else "-", text_color=color)
            cells[2].configure(text=f"+{rec['gained_pct']:.2f}%" if played else "-", text_color=color)
            frag = rec.get("sol_erda", 0) if rec else 0
            cells[3].configure(text=str(frag) if frag else "-", text_color=color if frag else C["gray"])

    # ---- 버프 알림 줄
    ROW_COLS = (108, 410, 150, 130, 140, 168, 40)    # 알림 표 칸 폭 (제목 줄과 같이 쓴다)

    def build_row(self, parent, f, label, enabled, on_toggle, on_edit, badge=None):
        """알림 한 줄: 켜기 스위치 | 아이콘·이름 | 알림 시점 | 알림까지 | 반복 | 상태 | ›"""
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=6)
        for col, w in enumerate(self.ROW_COLS):
            row.grid_columnconfigure(col, minsize=w)
        w = {}

        sw = ctk.CTkSwitch(row, text="", width=46, progress_color=C["accent"], button_color="#FFFFFF",
                           button_hover_color="#FFFFFF", command=on_toggle)
        sw.grid(row=0, column=0, rowspan=2, sticky="w", padx=(4, 0))
        w["sw_text"] = ctk.CTkLabel(row, text="", font=f(14, True), text_color=C["text"])
        w["sw_text"].grid(row=0, column=0, rowspan=2, sticky="w", padx=(52, 0))
        if enabled:
            sw.select()
        w["sw"] = sw

        icons = ctk.CTkFrame(row, fg_color="transparent", width=410, height=46)   # 아이콘 수가 바뀌어도 창 폭은 그대로
        icons.grid(row=0, column=1, rowspan=2, sticky="w")
        icons.pack_propagate(False)
        w["icons"] = []
        if badge:          # 룬 · 사냥 · 부스터: 아이콘 하나 + 이름. badge = 그림 파일 이름 또는 (글자, 색)
            if isinstance(badge, str):
                pil = Image.open(ASSETS / badge).convert("RGBA")
                ctk.CTkLabel(icons, text="", width=44, height=44, fg_color=C["field"], corner_radius=10,
                             image=ctk.CTkImage(light_image=pil, size=(36, 36))).pack(side="left", padx=(0, 6))
            else:
                ctk.CTkLabel(icons, text=badge[0], width=44, height=44, fg_color=C["field"], corner_radius=10,
                             font=f(18 if len(badge[0]) == 1 else 12, True), text_color=badge[1]).pack(side="left", padx=(0, 6))
            w["name"] = ctk.CTkLabel(icons, text=label, font=f(15, True), text_color=C["text"])
            w["name"].pack(side="left", padx=4)
        else:
            for _ in range(5):
                lb = ctk.CTkLabel(icons, text="", width=40, height=40, fg_color=C["field"], corner_radius=8)
                w["icons"].append(lb)
            w["name"] = ctk.CTkLabel(icons, text=label, font=f(15, True), text_color=C["text"])

        def value(col, cmd=None):
            if cmd:
                b = ctk.CTkButton(row, text="", font=f(16, True), text_color=C["text"], fg_color="transparent",
                                  hover_color=C["accent_soft"], height=26, width=10, anchor="w", command=cmd)
                b.grid(row=0, column=col, rowspan=2, sticky="w")
                return b
            lb = ctk.CTkLabel(row, text="", font=f(16, True), text_color=C["text"], height=26, anchor="w")
            lb.grid(row=0, column=col, rowspan=2, sticky="w")
            return lb

        w["before"] = value(2, on_edit)
        w["until"] = value(3)
        w["repeat"] = value(4, on_edit)
        w["status"] = ctk.CTkLabel(row, text="", font=f(15, True), text_color=C["mint"], anchor="w")
        w["status"].grid(row=0, column=5, rowspan=2, sticky="w")
        ctk.CTkButton(row, text="›", width=34, height=34, corner_radius=17, font=f(20, True),
                      fg_color="transparent", hover_color=C["accent_soft"], text_color=C["sub"],
                      command=on_edit).grid(row=0, column=6, rowspan=2)
        return w

    # ---- 룬 · 사냥 확인 줄
    def toggle_main(self, kind):
        self.cfg[f"{kind}_enabled"] = bool(self.main_rows[kind]["sw"].get())
        save_config(self.cfg)
        self.refresh_main_rows()

    def refresh_main_rows(self):
        for kind, w in self.main_rows.items():
            on = self.cfg[f"{kind}_enabled"]
            w["sw_text"].configure(text="켜짐" if on else "꺼짐", text_color=C["text"] if on else C["sub"])
        rep = self.cfg["repeat_seconds"]
        self.main_rows["rune"]["before"].configure(text="룬이 뜨면 ✎")
        self.main_rows["rune"]["repeat"].configure(text=f"{rep}초마다" if rep else "한 번만")
        lim = self.cfg["exp_idle_seconds"]
        self.main_rows["exp"]["before"].configure(text=f"{lim}초 멈춤 ✎")
        self.main_rows["exp"]["repeat"].configure(text=f"{lim}초마다")
        if not self.running:
            for kind, w in self.main_rows.items():
                on = self.cfg[f"{kind}_enabled"]
                set_w(w["until"], text="--")
                set_w(w["status"], text="● 감지 대기" if on else "● 꺼짐",
                      text_color="#5BB8D6" if on else C["gray"])

    def update_main_rows(self, rune_state, exp_state):
        """감시 중 룬 · 사냥 줄의 상태 칸."""
        rs = {"off": ("● 꺼짐", C["gray"]), "search": ("● 미니맵 찾는 중", "#F5B14C"),
              "watch": ("● 감지 중", C["mint"]), "rune": ("● 룬 있어요!", C["rune"])}.get(rune_state)
        if rs:
            set_w(self.main_rows["rune"]["status"], text=rs[0], text_color=rs[1])
        es = {"off": ("● 꺼짐", C["gray"]), "search": ("● 찾는 중", "#F5B14C"), "wait": ("● 확인 중", "#F5B14C"),
              "ok": ("● 사냥 중", C["mint"]), "stopped": ("● 멈췄어요!", "#E2525C")}.get(exp_state)
        if not self.cfg["exp_enabled"]:
            es = ("● 알림 꺼짐", C["gray"])
        if es:
            set_w(self.main_rows["exp"]["status"], text=es[0], text_color=es[1])
        idle = self.exp_idle_now
        lim = self.cfg["exp_idle_seconds"]
        until = self.main_rows["exp"]["until"]
        if not self.cfg["exp_enabled"]:
            set_w(until, text="--")
        elif exp_state == "ok" and idle is not None:
            set_w(until, text=fmt_secs(max(0, lim - idle)))
        elif exp_state == "stopped":
            set_w(until, text="지금!")
        else:
            set_w(until, text="--")

    def option_dialog(self, title):
        dlg = ctk.CTkToplevel(self.root, fg_color=C["bg"])
        dlg.title(title)
        dlg.resizable(False, False)
        dlg.transient(self.root)
        f = lambda size, bold=False: ctk.CTkFont(FONT, size, "bold" if bold else "normal")
        seg = dict(font=f(12), height=30, corner_radius=15, selected_color=C["accent"],
                   selected_hover_color=C["accent_hover"], unselected_color=C["field"],
                   unselected_hover_color=C["accent_soft"], fg_color=C["field"], text_color=C["text"])
        ctk.CTkLabel(dlg, text=title, font=f(15, True), text_color=C["text"]).pack(anchor="w", padx=20, pady=(18, 10))
        return dlg, f, seg

    def dialog_footer(self, dlg, f, listen):
        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=(0, 16))
        ctk.CTkButton(bar, text="▶ 소리 듣기", width=90, height=32, corner_radius=16, font=f(12),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=listen).pack(side="left")
        ctk.CTkButton(bar, text="닫기", width=70, height=32, corner_radius=16, font=f(12, True),
                      fg_color=C["accent"], hover_color=C["accent_hover"], command=dlg.destroy).pack(side="right")
        dlg.after(50, lambda: (dlg.lift(), dlg.focus_force(), dlg.grab_set()))

    def edit_rune(self):
        dlg, f, seg = self.option_dialog("룬 알림 설정")
        ctk.CTkLabel(dlg, text="알림 소리", font=f(11), text_color=C["sub"]).pack(anchor="w", padx=20)
        names = [n for n, _ in self.sound_items] or ["(sounds 폴더에 wav 없음)"]
        menu = ctk.CTkOptionMenu(
            dlg, values=names, width=220, height=30, corner_radius=10, font=f(12),
            dropdown_font=f(12), fg_color=C["field"], button_color=C["accent"],
            button_hover_color=C["accent_hover"], text_color=C["text"],
            dropdown_fg_color=C["card"], dropdown_hover_color=C["accent_soft"],
            dropdown_text_color=C["text"], dynamic_resizing=False, command=self.on_sound_selected)
        menu.set(next((n for n, pth in self.sound_items if pth.stem == self.cfg.get("sound")), names[0]))
        menu.pack(anchor="w", padx=20, pady=(4, 12))
        ctk.CTkLabel(dlg, text="룬이 계속 있으면 다시 알림", font=f(11), text_color=C["sub"]).pack(anchor="w", padx=20)

        def save(v):
            self.cfg["repeat_seconds"] = REPEAT_OPTIONS[v]
            save_config(self.cfg)
            self.refresh_main_rows()
        r = ctk.CTkSegmentedButton(dlg, values=list(REPEAT_OPTIONS), command=save, **seg)
        r.set(next((k for k, v in REPEAT_OPTIONS.items() if v == self.cfg["repeat_seconds"]), "30초"))
        r.pack(anchor="w", padx=20, pady=(4, 14))
        self.dialog_footer(dlg, f, lambda: alert(self.cfg))

    def edit_exp(self):
        dlg, f, seg = self.option_dialog("사냥 확인 설정")
        ctk.CTkLabel(dlg, text="경험치가 이만큼 안 오르면 알림 (마을에선 안 울려요)", font=f(11),
                     text_color=C["sub"]).pack(anchor="w", padx=20)

        def save(v):
            self.cfg["exp_idle_seconds"] = EXP_OPTIONS[v]
            save_config(self.cfg)
            self.refresh_main_rows()
        r = ctk.CTkSegmentedButton(dlg, values=list(EXP_OPTIONS), command=save, **seg)
        r.set(next((k for k, v in EXP_OPTIONS.items() if v == self.cfg["exp_idle_seconds"]), "30초"))
        r.pack(anchor="w", padx=20, pady=(4, 14))
        self.dialog_footer(dlg, f, alert_exp)

    def potion_icon_image(self, kind, icon=None):
        """실제 버프 아이콘(시간 글자 포함). 없으면 저장해 둔 아이콘을 흐리게."""
        if icon is None:
            cache = self.__dict__.setdefault("_dim_icons", {})
            if kind not in cache:
                cache[kind] = self._potion_icon_image(kind)
            return cache[kind]
        return self._potion_icon_image(kind, icon)

    def _potion_icon_image(self, kind, icon=None):
        if icon is None:
            data = np.fromfile(str(ASSETS / POTIONS[kind]["icon"]), np.uint8)
            icon = cv2.imdecode(data, cv2.IMREAD_COLOR)
            icon = cv2.addWeighted(icon, 0.45, np.full_like(icon, 250), 0.55, 0)
        pil = Image.fromarray(cv2.cvtColor(icon, cv2.COLOR_BGR2RGB)).resize((60, 60), Image.NEAREST)
        return ctk.CTkImage(light_image=pil, size=(38, 38))

    def on_volume(self, value, save=True):
        v = int(round(float(value)))
        VOLUME["value"] = v
        self.vol_label.configure(text=f"{v}%")
        self.vol_icon.configure(text="🔇" if v == 0 else ("🔉" if v < 50 else "🔊"))
        if save:
            self.cfg["volume"] = v
            save_config(self.cfg)

    def default_potion_icons(self, row_kind):
        """버프창에 아이콘이 없을 때: 저장해 둔 그림을 흐리게 + 이름."""
        w = self.potion_rows[row_kind]
        for lb, k in zip(w["icons"], BUFF_ROWS[row_kind][1]):
            lb.configure(image=self.potion_icon_image(k))
            lb.pack(side="left", padx=(0, 6))
        w["name"].pack(side="left", padx=4)

    def toggle_potion(self, kind):
        ps = self.cfg["potion_settings"][kind]
        ps["enabled"] = bool(self.potion_rows[kind]["sw"].get())
        save_config(self.cfg)
        self.refresh_potion_settings(kind)

    def refresh_potion_settings(self, kind):
        w, ps = self.potion_rows[kind], self.cfg["potion_settings"][kind]
        set_w(w["sw_text"], text="켜짐" if ps["enabled"] else "꺼짐",
              text_color=C["text"] if ps["enabled"] else C["sub"])
        set_w(w["before"], text=f"{ps['before']}초 전 ✎")
        set_w(w["repeat"], text="사용 안 함" if not ps["repeat"] else f"{ps['repeat']}초마다")

    def reset_potion_rows(self):
        for kind, w in self.potion_rows.items():
            self.refresh_potion_settings(kind)
            for lb in w["icons"]:
                lb.pack_forget()
            w["name"].pack_forget()
            self.default_potion_icons(kind)
            w["icon_sig"] = ()                  # 지금 기본 아이콘을 보여 주는 중
            set_w(w["until"], text="--")
            on = self.cfg["potion_settings"][kind]["enabled"]
            set_w(w["status"], text="● 감지 대기" if on else "● 꺼짐", text_color="#5BB8D6" if on else C["gray"])

    def show_potions(self, data):
        for kind, d in data.items():
            w = self.potion_rows[kind]
            ps = self.cfg["potion_settings"][kind]
            self.refresh_potion_settings(kind)
            icons = d["icons"][:5]
            sig = tuple(ic.tobytes() for ic in icons)
            old = w.get("icon_sig")
            if old != sig:
                w["icon_sig"] = sig
                if icons and old and len(old) == len(sig):
                    # 아이콘 수가 같으면 (시간 숫자만 바뀜) 떼었다 붙이지 않고 바뀐 그림만 바꾼다
                    for lb, ic, a, b in zip(w["icons"], icons, old, sig):
                        if a != b:
                            lb.configure(image=self.potion_icon_image(kind, ic))
                else:
                    for lb in w["icons"]:
                        lb.pack_forget()
                    w["name"].pack_forget()
                    if icons:
                        for lb, ic in zip(w["icons"], icons):
                            lb.configure(image=self.potion_icon_image(kind, ic))
                            lb.pack(side="left", padx=(0, 6))
                    else:
                        self.default_potion_icons(kind)
            secs = d["secs"]
            if not ps["enabled"] or not d.get("active", bool(icons)):
                set_w(w["until"], text="--")
            elif secs is None:
                set_w(w["until"], text="10분 이상")
            else:
                set_w(w["until"], text=fmt_secs(max(0, secs - ps["before"])) if secs > ps["before"] else "지금!")
            status = {"off": ("● 꺼짐", C["gray"]), "wait": ("● 감지 대기", "#5BB8D6"),
                      "watch": ("● 감지 중", C["mint"]), "alert": ("● 곧 끝나요!", "#E2525C")}[d["status"]]
            set_w(w["status"], text=status[0], text_color=status[1])

    def edit_potion(self, kind):
        ps = self.cfg["potion_settings"][kind]
        dlg = ctk.CTkToplevel(self.root, fg_color=C["bg"])
        label = BUFF_ROWS[kind][0]
        dlg.title(f"{label} 알림 설정")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        f = lambda size, bold=False: ctk.CTkFont(FONT, size, "bold" if bold else "normal")
        seg = dict(font=f(12), height=30, corner_radius=15, selected_color=C["accent"],
                   selected_hover_color=C["accent_hover"], unselected_color=C["field"],
                   unselected_hover_color=C["accent_soft"], fg_color=C["field"], text_color=C["text"])
        ctk.CTkLabel(dlg, text=f"{label} 알림 설정", font=f(15, True),
                     text_color=C["text"]).pack(anchor="w", padx=20, pady=(18, 10))
        sounds = buff_sound_items(kind)

        def pick_sound(name):
            ps["sound"] = next(k for k, n, _ in sounds if n == name)
            save_config(self.cfg)
            alert_potion(kind, ps["sound"])          # 고르면 바로 들려주기
        ctk.CTkLabel(dlg, text="알림 소리", font=f(11), text_color=C["sub"]).pack(anchor="w", padx=20)
        sm = ctk.CTkOptionMenu(
            dlg, values=[n for _, n, _ in sounds], width=260, height=30, corner_radius=10, font=f(12),
            dropdown_font=f(12), fg_color=C["field"], button_color=C["accent"],
            button_hover_color=C["accent_hover"], text_color=C["text"],
            dropdown_fg_color=C["card"], dropdown_hover_color=C["accent_soft"],
            dropdown_text_color=C["text"], dynamic_resizing=False, command=pick_sound)
        sm.set(next((n for k, n, _ in sounds if k == ps.get("sound")), sounds[0][1]))
        sm.pack(anchor="w", padx=20, pady=(4, 12))
        before_opts = {"5초 전": 5, "10초 전": 10, "20초 전": 20, "30초 전": 30, "1분 전": 60}
        repeat_opts = {"사용 안 함": 0, "3초마다": 3, "5초마다": 5, "10초마다": 10}

        def save(*_):
            ps["before"] = before_opts[b.get()]
            ps["repeat"] = repeat_opts[r.get()]
            save_config(self.cfg)
            self.refresh_potion_settings(kind)

        ctk.CTkLabel(dlg, text="알림 시점 (끝나기 몇 초 전에 알릴까요?)", font=f(11),
                     text_color=C["sub"]).pack(anchor="w", padx=20)
        b = ctk.CTkSegmentedButton(dlg, values=list(before_opts), command=save, **seg)
        b.set(next((k for k, v in before_opts.items() if v == ps["before"]), "10초 전"))
        b.pack(anchor="w", padx=20, pady=(4, 12))
        ctk.CTkLabel(dlg, text="반복 (끝날 때까지 다시 알림)", font=f(11),
                     text_color=C["sub"]).pack(anchor="w", padx=20)
        r = ctk.CTkSegmentedButton(dlg, values=list(repeat_opts), command=save, **seg)
        r.set(next((k for k, v in repeat_opts.items() if v == ps["repeat"]), "사용 안 함"))
        r.pack(anchor="w", padx=20, pady=(4, 14))
        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=(0, 16))
        ctk.CTkButton(bar, text="▶ 소리 듣기", width=90, height=32, corner_radius=16, font=f(12),
                      fg_color=C["accent_soft"], hover_color=C["accent_hover_soft"], text_color=C["accent_text"],
                      command=lambda: alert_potion(kind, ps.get("sound"))).pack(side="left")
        ctk.CTkButton(bar, text="닫기", width=70, height=32, corner_radius=16, font=f(12, True),
                      fg_color=C["accent"], hover_color=C["accent_hover"], command=dlg.destroy).pack(side="right")
        dlg.after(50, lambda: (dlg.lift(), dlg.focus_force(), dlg.grab_set()))

    def set_exp(self, state, text):
        set_w(self.exp_dot, text_color=EXP_COLORS[state])
        set_w(self.exp_label, text=text, text_color="#E2525C" if state == "stopped" else C["sub"])

    def show_preview(self, img, blobs):
        sig = (img.shape, hash(img.tobytes()), tuple(blobs))
        if sig == getattr(self, "_preview_sig", None):
            return
        self._preview_sig = sig
        view = img.copy()
        for x, y, w, h in blobs:
            cv2.rectangle(view, (x - 3, y - 3), (x + w + 3, y + h + 3), (80, 230, 255), 2)
        scale = min(self.PREVIEW_W / view.shape[1], self.PREVIEW_H / view.shape[0])
        size = (max(1, int(view.shape[1] * scale)), max(1, int(view.shape[0] * scale)))
        pil = Image.fromarray(cv2.cvtColor(view, cv2.COLOR_BGR2RGB))
        self.preview.configure(image=ctk.CTkImage(light_image=pil, size=size), text="")
        self.preview._last_kw = None

    def clear_preview(self, text="감시를 시작하면 미니맵이 여기 보여요"):
        self._preview_sig = None
        set_w(self.preview, image=None, text=text)

    # ---- 대상 선택
    def list_sources(self):
        sources = []
        for w in list_windows():
            sources.append({"kind": "window", "hwnd": w["hwnd"], "exe": w["exe"], "title": w["title"],
                            "path": w.get("path"), "minimized": w["minimized"]})
        with mss.MSS() as sct:
            for i, m in enumerate(sct.monitors[1:], start=1):
                sources.append({"kind": "monitor", "index": i, "size": f"{m['width']}x{m['height']}",
                                "primary": m["left"] == 0 and m["top"] == 0})
        return sources

    @staticmethod
    def maple_monitor():
        """메이플 창(가운데)이 있는 모니터 번호. 없으면 None."""
        hwnd = find_window_by_exe(DEFAULT_EXE)
        r = client_rect(hwnd) if hwnd else None
        if r is None:
            return None
        cx, cy = r["left"] + r["width"] // 2, r["top"] + r["height"] // 2
        with mss.MSS() as sct:
            for i, m in enumerate(sct.monitors[1:], start=1):
                if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
                    return i
        return None

    @staticmethod
    def is_maple(s):
        return s["kind"] == "window" and s["exe"].lower() == DEFAULT_EXE

    def refresh_sources(self):
        """시작할 때: 기억하기가 켜져 있으면 지난번 대상, 아니면 MapleStory.exe(가장 큰 창)."""
        self.sources = self.list_sources()
        idx = None
        last = self.cfg.get("source")
        if self.cfg.get("remember_source") and last:
            idx = next((i for i, s in enumerate(self.sources) if s["kind"] == last.get("kind") and (
                (s["kind"] == "window" and s["exe"] == last.get("exe")) or
                (s["kind"] == "monitor" and s["index"] == last.get("index")))), None)
        if idx is None:
            idx = next((i for i, s in enumerate(self.sources) if self.is_maple(s)), None)
        self.waiting_for_maple = idx is None
        if idx is None:      # 게임이 아직 안 켜짐: 우선 모니터를 보고, 게임이 켜지면 그 창으로 바꾼다 (기억한 대상은 그대로 둠)
            idx = next(i for i, s in enumerate(self.sources) if s["kind"] == "monitor")
            self.set_target(self.sources[idx], save=False)
            self.root.after(3000, self.watch_for_maple)
            return
        self.set_target(self.sources[idx])

    def watch_for_maple(self):
        """게임보다 앱을 먼저 켰을 때: 메이플 창이 나타나면 감시 대상을 그 창으로 바꾼다."""
        if not self.waiting_for_maple:
            return
        if find_window_by_exe(DEFAULT_EXE):
            src = next((s for s in self.list_sources() if self.is_maple(s)), None)
            if src:
                self.waiting_for_maple = False
                self.set_target(src)
                return
        self.root.after(3000, self.watch_for_maple)

    def set_target(self, s, remember=None, save=True):
        self.target = dict(s)
        if remember is not None:
            self.cfg["remember_source"] = remember
            self.waiting_for_maple = False          # 직접 고른 대상이면 자동으로 안 바꿈
        if save and (self.cfg.get("remember_source") or remember is None):
            self.cfg["source"] = {k: v for k, v in s.items() if k in ("kind", "exe", "title", "index")}
        save_config(self.cfg)
        self.update_source_card()
        if not self.running:
            self.set_state("idle", f"{self.describe(s)} 을(를) 지켜볼게요.")

    def update_source_card(self, frame=None):
        s = self.target
        if s["kind"] == "window":
            name = "MapleStory" if self.is_maple(s) else (s["title"][:20] or s["exe"])
            sub = s["exe"]
        else:
            name, sub = f"모니터 {s['index']} 전체 화면", s.get("size", "")
        self.source_name.configure(text=name)
        self.source_sub.configure(text=sub)
        self.mode_chip.configure(text=" 기본 공유 " if self.cfg.get("capture_mode", "wgc") == "wgc" else " 호환 공유 ")
        if frame is not None:
            pic = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            self.source_thumb.configure(image=ctk.CTkImage(light_image=fit(pic, 160, 90), size=(80, 45)))
        elif s["kind"] == "window":
            def load(hwnd=s["hwnd"], maple=self.is_maple(s)):
                img = self.maple_snapshot() if maple else window_thumbnail(hwnd)
                self.root.after(0, lambda: self.source_thumb.configure(
                    image=ctk.CTkImage(light_image=fit(img, 160, 90), size=(80, 45))))
            threading.Thread(target=load, daemon=True).start()

    def maple_snapshot(self):
        """게임 창 그림 한 장 (PrintWindow 가 막혀 있어서 그래픽 캡처로)."""
        hwnd = find_window_by_exe("MapleStory.exe")
        if not hwnd or WindowsCapture is None:
            return None
        try:
            st = WindowStream(hwnd)
            t0 = time.time()
            while st.frame is None and time.time() - t0 < 1.5:
                time.sleep(0.05)
            frame = st.frame
            st.stop()
            return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)) if frame is not None else None
        except Exception:
            return None

    def open_share(self):
        sources = self.list_sources()
        cur = next((i for i, s in enumerate(sources) if s["kind"] == self.target["kind"] and (
            (s["kind"] == "window" and s["hwnd"] == self.target.get("hwnd")) or
            (s["kind"] == "monitor" and s["index"] == self.target.get("index")))), None)
        dlg = ShareDialog(self.root, C, FONT, sources, cur, self.cfg.get("capture_mode", "wgc"),
                          bool(self.cfg.get("remember_source")), maple_frame=self.maple_snapshot,
                          is_maple=self.is_maple, maple_monitor=self.maple_monitor())
        self.root.wait_window(dlg)
        if not dlg.result:
            return
        src, mode, remember = dlg.result
        self.cfg["capture_mode"] = mode
        self.set_target(src, remember)

    @staticmethod
    def describe(s):
        if s["kind"] == "window":
            return s["exe"]
        return f"모니터 {s['index']}"

    def target_rect(self):
        """감시 대상의 현재 화면 영역. 창이 다시 열렸으면 같은 exe로 다시 찾는다."""
        t = self.target
        if t is None:
            return None
        if t["kind"] == "monitor":
            with mss.MSS() as sct:
                mons = sct.monitors
            return mons[t["index"]] if t["index"] < len(mons) else None
        rect = client_rect(t["hwnd"])
        if rect is None:
            hwnd = find_window_by_exe(t["exe"], t["title"])
            if hwnd:
                t["hwnd"] = hwnd
                rect = client_rect(hwnd)
        return rect

    def resolve_hwnd(self):
        """감시 대상 창의 핸들. 게임을 다시 켜서 창이 바뀌었으면 같은 exe 로 다시 찾는다."""
        t = self.target
        if user32.IsWindow(t["hwnd"]):
            return t["hwnd"]
        hwnd = find_window_by_exe(t["exe"], t["title"])
        if hwnd:
            t["hwnd"] = hwnd
        return hwnd

    def pick_manual(self):
        was_running = self.running
        self.running = False
        self.root.withdraw()
        self.root.update()
        time.sleep(0.3)
        with mss.MSS() as sct:
            mon = sct.monitors[0]
            img = np.array(sct.grab(mon))[:, :, :3].copy()
        sel = RegionSelector(self.root, img, mon["left"], mon["top"]).result
        self.root.deiconify()
        if sel:
            x, y, w, h = sel
            self.cfg["manual_region"] = {"left": mon["left"] + x, "top": mon["top"] + y,
                                         "width": w, "height": h}
            save_config(self.cfg)
        if was_running:
            self.root.after(300, self.start)

    def clear_manual(self):
        self.cfg["manual_region"] = None
        save_config(self.cfg)
        if not self.running:
            self.set_state("idle", "미니맵 자동 인식으로 돌아갔어요.")

    # ---- 감시
    def toggle(self):
        if self.running:
            self.running = False
            self.toggle_btn.configure(text="감시 시작", fg_color=C["accent"], hover_color=C["accent_hover"])
            self.set_state("idle", "멈췄어요. 다시 누르면 이어서 지켜볼게요.")
            self.set_exp("idle", "멈춤")
            self.reset_potion_rows()
            if self.pip is not None:
                self.pip.update(None)
                self.pip.refresh_watch_btn()
            self.clear_preview()
            self.refresh_tray()
        else:
            self.start()

    def start(self):
        self.sync_cfg()
        self.running = True
        self.watch_gen = getattr(self, "watch_gen", 0) + 1   # 감시를 다시 켜면 이전 감시(멈춰 있던 것)는 깨어나도 끝나게
        self.set_exp("wait", "경험치바를 찾는 중…")
        self.toggle_btn.configure(text="감시 멈추기", fg_color="#3A3F4A", hover_color="#474D5A")
        self.set_state("search", "미니맵을 찾고 있어요…")
        if self.pip is not None:
            self.pip.refresh_watch_btn()
        self.refresh_tray()
        threading.Thread(target=self.watch_loop, daemon=True).start()

    def post(self, *args):
        self.root.after(0, lambda: self.running and self.apply(*args))

    def apply(self, rune, exp, preview, stats=None, potion=None, pip=None):
        if pip is not None and self.pip is not None:
            self.pip.update(pip)
        if self.root.state() in ("withdrawn", "iconic"):     # 큰 창이 숨어 있으면 그릴 필요 없음 (PIP 만)
            return
        self.set_state(*rune)
        self.set_exp(*exp)
        self.update_main_rows(rune[0], exp[0])
        if potion is not None:
            self.show_potions(potion)
        if stats is not None:
            self.show_stats(stats)
        if preview is None:
            return
        if isinstance(preview, str):
            self.clear_preview(preview)
        else:
            self.show_preview(*preview)

    def watch_loop(self):
        gen = self.watch_gen
        present, absent = 0, 0
        rune_on = False
        last_alert = 0.0
        exp_ref = None            # 마지막으로 바뀐 순간의 경험치바
        exp_last_change = 0.0
        exp_seen_change = False
        exp_alerted_at = 0.0
        exp_raw = None            # 마지막으로 읽은 경험치 숫자 (그림만 바뀌고 숫자는 그대로면 경험치가 안 오른 것)
        map_fp, map_shape = None, None   # 지금 맵의 미니맵 지문
        map_exp_changes = 0               # 이 맵에서 경험치가 오른 횟수
        hunting_map = False               # 이 맵이 사냥터인지 (경험치가 2번 이상 오르면 True)
        grabber = Grabber(self)
        last_loop = time.time()
        last_read = 0.0
        last_save = time.time()
        potion_cells, last_potion_find, last_potion_check, potion_key = [], 0.0, 0.0, None
        pstate = {}                       # 비약 종류별 알림 상태
        ends = BuffEnds()                 # 버프마다 끝날 시각
        mm_lost_at = None                 # 미니맵을 못 찾기 시작한 시각 (None = 보임)
        mm_told = False                   # 미니맵이 안 보인다고 이미 알렸는지
        boost = {"secs": None, "at": 0.0, "seen": 0.0}   # 부스터: 마지막으로 읽은 초와 그 시각
        last_map_change = 0.0             # 맵을 옮긴 시각 (룬이 사라진 게 맵 이동 때문인지 구분)
        cd_icon_seen = None               # 룬 쿨타임 아이콘이 직전에 보였는지 (None = 아직 모름)
        last_cd_check = 0.0
        last_thumb = 0.0
        last_tag = 0.0                    # 왼쪽 아래 레벨·이름 마지막으로 읽은 시각
        loot = {"frag_at": 0.0, "frag": None}   # 조각: 마지막으로 읽은 값 (두 번 같아야 믿음)
        # 룬을 쓰면 25초 동안 1초마다 버프창을 보고 일반 룬인지 축복의 룬인지 센다
        bw = {"used": self.cfg.get("rune_used_at"), "until": 0.0, "next": 0.0, "bless": 0, "normal": 0}
        try:
            while self.running and gen == self.watch_gen:
                try:
                    cfg = self.cfg
                    now = time.time()
                    try:
                        full, msg, how = grabber.full_image()
                    except Exception as e:
                        full, msg, how = None, f"캡처 오류: {e}", ""
                    ui, ui_s = ui_view(full)              # 큰 화면은 768 높이로 줄인 그림에서 아이콘·창을 찾는다

                    bright = is_bright(full)               # 맵 이동 중엔 화면이 까맣다
                    mm, mmsg = grabber.minimap(full)       # 룬 + 맵 이동 감지(사냥 기록)에 항상 필요

                    # --- 맵 이동 감지: 화면이 까매지거나 미니맵이 달라지면 새 맵
                    new_map = full is not None and not bright
                    if mm is not None and map_changed(map_fp, map_shape, mm):
                        new_map = True
                        map_fp, map_shape = minimap_fingerprint(mm), mm.shape[:2]
                    if new_map:
                        last_map_change = now
                        map_exp_changes, hunting_map = 0, False
                        exp_ref = None

                    # --- 룬
                    preview = None
                    if not cfg["rune_enabled"]:
                        present = absent = 0
                        rune_on = False
                        rune = ("off", how or msg)
                        preview = "룬 알림이 꺼져 있어요"
                    else:
                        if mm is None:
                            rune = ("search", mmsg or msg)
                        else:
                            blobs = detect_runes(mm[3:-3, 3:-3], cfg)   # 테두리 안쪽만
                            blobs = [(x + 3, y + 3, w, h) for x, y, w, h in blobs]
                            if blobs:
                                present, absent = present + 1, 0
                            else:
                                present, absent = 0, absent + 1
                            if not rune_on and present >= 2:
                                rune_on, last_alert = True, now
                                alert(cfg)
                            elif rune_on and absent >= 5:
                                rune_on = False
                                if now - last_map_change > 8:      # 맵을 옮긴 게 아니라 룬이 사라짐 = 룬을 씀
                                    self.root.after(0, self.mark_rune_used)
                            elif rune_on and cfg["repeat_seconds"] > 0 and now - last_alert >= cfg["repeat_seconds"]:
                                last_alert = now
                                alert(cfg)
                            where = "직접 지정한 미니맵" if cfg.get("manual_region") else how
                            rune = ("rune", f"{where}\n얼른 룬을 풀러 가요!") if rune_on else ("watch", where)
                            preview = (mm, blobs)

                    # --- 룬 쿨타임 아이콘: 없던 아이콘이 새로 생기면 방금 룬을 쓴 것 (미니맵을 놓쳤을 때 대비)
                    if cfg["rune_enabled"] and bright and now - last_cd_check >= 2.0:   # 미니맵을 놓쳤을 때 대비라 2초면 충분
                        last_cd_check = now
                        seen = find_rune_cooldown(ui)
                        used = cfg.get("rune_used_at")
                        if seen and cd_icon_seen is False and (used is None or now - used > 60):
                            self.root.after(0, self.mark_rune_used)
                        cd_icon_seen = seen

                    # --- 접속한 캐릭터: 왼쪽 아래 'Lv.293 이름' 을 10초마다 읽어 사진을 그 캐릭터로 (글자 인식 ~50ms)
                    if bright and now - last_tag >= 10.0:
                        last_tag = now
                        tag = read_char_tag(full)
                        if tag:
                            self.root.after(0, lambda t=tag: self.on_char_tag(*t))

                    # --- 사냥(경험치): 기록은 항상, '사냥 확인' 스위치는 멈춤 알림 소리만 켜고 끈다
                    if True:
                        band, emsg = grabber.exp_band(full)
                        if band is None:
                            exp = ("search", emsg or msg or "경험치바를 찾는 중…")
                        else:
                            if exp_ref is None:
                                exp_ref, exp_last_change, exp_seen_change, exp_alerted_at = band, now, False, 0.0
                            elif exp_changed(exp_ref, band):
                                # 경험치바는 반투명이라 뒤 배경(흰 이펙트 등)이 비치면 그림만 바뀔 수 있다
                                # → 숫자를 바로 읽어 그대로면 경험치가 오른 게 아님 (못 읽으면 그림 변화를 믿는다)
                                reading = read_exp(full, grabber.band)
                                if reading:
                                    self.stats.update(*reading)
                                    last_read = now
                                real = reading is None or exp_raw is None or reading != exp_raw
                                if reading:
                                    exp_raw = reading
                                exp_ref = band
                                if real:
                                    gap = now - exp_last_change
                                    # 같은 맵에서 연달아 오른 사이 시간 = 사냥한 시간
                                    self.stats.settle(gap if map_exp_changes >= 1 and gap <= HUNT_GAP_SECONDS else None)
                                    exp_last_change, exp_seen_change, exp_alerted_at = now, True, 0.0
                                    map_exp_changes += 1
                                    if map_exp_changes >= 2:
                                        hunting_map = True
                            idle = now - exp_last_change
                            self.exp_idle_now = idle
                            limit = cfg["exp_idle_seconds"]
                            if not hunting_map:
                                exp = ("wait", "사냥터 확인 중… (마을에선 안 울려요)")
                            elif idle >= limit:
                                if cfg["exp_enabled"] and (exp_alerted_at == 0.0 or now - exp_alerted_at >= limit):
                                    exp_alerted_at = now
                                    alert_exp()
                                exp = ("stopped", f"{fmt_secs(idle)}째 경험치가 그대로예요!")
                            elif exp_seen_change:
                                exp = ("ok", f"사냥 중 · 마지막 경험치 변화 {fmt_secs(idle)} 전")
                            else:
                                exp = ("wait", f"경험치 변화를 기다리는 중… ({fmt_secs(idle)})")

                    # --- 사냥 중인데 미니맵이 30초 넘게 안 보임 → 룬이 떠도 모르니 한 번 알린다 (다시 보이면 처음부터)
                    if mm is not None or not cfg["rune_enabled"]:
                        mm_lost_at, mm_told = None, False
                    elif bright:
                        if mm_lost_at is None:
                            mm_lost_at = now
                        if not mm_told and now - mm_lost_at >= 30 and hunting_map and now - exp_last_change <= 10:
                            mm_told = True
                            self.root.after(0, self.alert_no_minimap)

                    # --- 사냥 기록: 숫자가 바뀌었을 때(또는 10초마다) 읽고, 실제로 사냥 중인 시간만 센다
                    stats = None
                    if self.stats.roll_day():               # 24:00 지나면 새 날
                        exp_ref = None
                    if now - last_save > 30:
                        self.stats.save()
                        last_save = now
                    if band is not None:
                        if now - last_read > 10:
                            reading = read_exp(full, grabber.band)
                            if reading:
                                self.stats.update(*reading)
                                last_read = now
                                exp_raw = reading
                    if bright:
                        # 조각: 3초마다. 같은 값이 두 번 연속이면 반영
                        for key, reader, upd, every in (("frag", read_fragments, self.stats.update_frag, 3.0),):
                            if now - loot[key + "_at"] < every:
                                continue
                            loot[key + "_at"] = now
                            n = reader(full, ui, ui_s)
                            if n is not None and n == loot[key]:
                                upd(n)
                            loot[key] = n
                    if band is not None or self.stats.frag_last is not None:
                        stats = self.stats.snapshot()
                    last_loop = now

                    # --- 룬을 썼으면: 일반 룬인지 축복의 룬인지
                    used = cfg.get("rune_used_at")
                    if used and used != bw["used"]:
                        bw.update(used=used, until=now + 25, next=0.0, bless=0, normal=0)
                    if bw["until"]:
                        if now < bw["until"]:
                            if bright and now >= bw["next"]:
                                bw["next"] = now + 1.0
                                k = find_rune_buff(ui)
                                if k:
                                    bw[k] += 1
                                if bw["bless"] >= 2:
                                    bw["until"] = 0.0
                                    self.root.after(0, lambda: self.rune_counted("bless"))
                        else:
                            bw["until"] = 0.0
                            if bw["normal"] >= 2 or cd_icon_seen:     # 버프창이 안 보여도 쿨타임 아이콘이 있으면 일반 룬
                                self.root.after(0, lambda: self.rune_counted("normal"))

                    # --- 비약·부스터: 버프창에서 아이콘을 찾고, 노란 시간 글자가 설정한 시점 이하가 되면 알림
                    potion = {}
                    if bright and now - last_potion_check > 2.0:
                        # 2초마다 찾았던 자리에 아이콘이 그대로 있는지만 보고, 바뀌었거나 6초가 지나면 전체를 다시 찾는다
                        # (전체 찾기 ~80ms → 자리 확인 ~1ms. 새로 먹은 비약은 늦어도 6초 안에 잡힌다)
                        on_kinds = {k for row, (_, ks) in BUFF_ROWS.items()
                                    if row != "booster" and cfg["potion_settings"][row]["enabled"] for k in ks}
                        key = (frozenset(on_kinds), ui.shape)
                        last_potion_check = now
                        if not on_kinds:
                            potion_cells = []                  # 꺼진 줄은 확인 안 함
                        elif key != potion_key or now - last_potion_find > 6.0 or not potions_still_there(ui, potion_cells):
                            potion_cells = find_potions(ui, on_kinds)
                            last_potion_find, potion_key = now, key
                    for kind, (_, kinds) in BUFF_ROWS.items():
                        ps = cfg["potion_settings"][kind]
                        st = pstate.setdefault(kind, {"low": 0, "alerted": False, "last": 0.0, "low_seen": 0.0})
                        cells = sorted(((x, y) for k, x, y in potion_cells if k in kinds), key=lambda c: (c[1], c[0])) \
                            if full is not None and ps["enabled"] else []      # 끄면 아이콘 · 남은 시간도 안 읽음
                        icons, secs_list = [], []
                        for x, y in cells:
                            icons.append(ui[y:y + 30, x:x + 30].copy())
                            if ui_s > 1.01:                    # 시간 글자는 원래 크기 그림에서 읽는다
                                X, Y, n = round(x * ui_s), round(y * ui_s), round(30 * ui_s)
                                secs_list.append(read_buff_seconds(full[Y:Y + n, X:X + n]))
                            else:
                                secs_list.append(read_buff_seconds(full[y:y + 30, x:x + 30]))
                        visible = {k for k, x, y in potion_cells if (x, y) in cells}
                        for k, x, y in potion_cells:
                            t = secs_list[cells.index((x, y))] if (x, y) in cells else None
                            if t is not None:
                                ends.seen(k, t, now)
                        known = [t for t in secs_list if t is not None]
                        secs = min(known) if known else None          # 가장 먼저 끝나는 것 기준
                        active = bool(cells)
                        if kind == "booster":
                            active, secs = self.booster_secs(ui, boost, now) if ps["enabled"] else (False, None)
                            kinds, visible = ["booster"], {"booster"} if active else set()
                            if active and secs is not None and boost["at"] == now:
                                ends.seen("booster", secs, now)
                        status = "off" if not ps["enabled"] else ("watch" if active else "wait")
                        if ps["enabled"] and active:
                            if secs is not None and secs <= ps["before"]:
                                st["low"] += 1
                                st["low_seen"] = now
                                status = "alert"
                                for k in kinds:                  # 여기서 알리는 버프는 아래에서 또 알리지 않는다
                                    if k in ends.ends and ends.ends[k][0] - now <= ps["before"] + 1 and (st["low"] >= 2 or st["alerted"]):
                                        ends.tell(k)
                                if st["low"] >= 2 and not st["alerted"]:
                                    st["alerted"], st["last"] = True, now
                                    alert_potion(kind, ps.get("sound"))
                                elif st["alerted"] and ps["repeat"] and now - st["last"] >= ps["repeat"]:
                                    st["last"] = now
                                    alert_potion(kind, ps.get("sound"))
                            else:
                                st["low"] = 0
                        if ps["enabled"] and bright and not st["alerted"]:
                            end = ends.missed(kinds, visible, ps["before"], now, 30 if kind == "booster" else 120)
                            if end is not None:                  # 아이콘이 가려진 채 알림 시점이 됨
                                st["alerted"], st["last"], st["low_seen"] = True, now, end
                                alert_potion(kind, ps.get("sound"))
                        if st["alerted"] and now - st["low_seen"] > 5:     # 끝났거나 새로 씀
                            st["alerted"] = False
                        potion[kind] = {"icons": icons, "secs": secs, "status": status, "active": active}

                    if full is not None and now - last_thumb > 5:     # 감시할 화면 미리보기 갱신
                        small = cv2.resize(full, (160, max(1, int(full.shape[0] * 160 / full.shape[1]))))
                        self.root.after(0, lambda im=small: self.update_source_card(im))
                        last_thumb = now

                    used = cfg.get("rune_used_at")
                    cd_left = RUNE_COOLDOWN - (now - used) if used else None
                    cd_on = cd_left is not None and 0 < cd_left and not rune_on
                    pip = {"rune": rune[0], "rune_on": rune_on, "cd_on": cd_on,
                           "cd_left": cd_left if cd_on else None, "cd_total": RUNE_COOLDOWN,
                           "booster": potion.get("booster"), "booster_before": cfg["potion_settings"]["booster"]["before"],
                           "buffs": {k: potion.get(k) for k in BUFF_ROWS if k != "booster"},
                           "frag": self.stats.sol_erda if self.stats.frag_last is not None else None}
                    self.post(rune, exp, preview, stats, potion, pip)
                    time.sleep(cfg["interval"] if full is not None else 0.8)
                except Exception:          # 한 번 오류가 나도 감시는 계속 (전에는 여기서 조용히 멈췄음)
                    log_error("감시 중 오류")
                    time.sleep(1.0)
        finally:
            grabber.close()

    def alert_no_minimap(self):
        """사냥 중인데 미니맵이 안 보인다: 룬 알림이 안 울릴 수 있다고 소리와 트레이 알림으로 한 번 알린다."""
        play_sound(POTION_SOUND)
        if self.tray is not None:
            try:
                self.tray.notify("미니맵이 안 보여서 룬이 떠도 알려줄 수 없어요. 게임에서 미니맵을 열어 주세요.", "룬 알리미")
            except Exception:
                pass

    @staticmethod
    def booster_secs(full, boost, now):
        """부스터 상자를 읽어 (켜져 있는지, 남은 초). 메시지에 잠깐 가려지면 마지막으로 읽은 값에서 흐른 시간을 뺀다."""
        found, secs = find_booster(full) if full is not None else (False, None)
        if found:
            boost["seen"] = now
            if secs is not None:
                boost["secs"], boost["at"] = secs, now
        elif now - boost["seen"] > 3:                   # 3초 넘게 안 보이면 끝난 것
            boost["secs"] = None
        if boost["secs"] is None or now - boost["seen"] > 3:
            return False, None
        return True, max(0, round(boost["secs"] - (now - boost["at"])))

    def rune_counted(self, kind):
        """룬 하나를 다 풀었다: 축복의 룬이면 0부터 다시, 일반 룬이면 하나 더."""
        if kind == "bless":
            self.cfg["bless_count"], self.cfg["bless_at"] = 0, time.time()
        elif bless_chance(self.cfg.get("bless_count")) is not None:
            self.cfg["bless_count"] += 1
        save_config(self.cfg)

    def set_bless_count(self):
        """PIP 의 축복 줄을 오른쪽 클릭: 축복의 룬 뒤로 일반 룬을 몇 번 풀었는지 직접 맞춘다."""
        from tkinter import simpledialog
        n = simpledialog.askinteger("축복의 룬", "마지막 축복의 룬 뒤로 일반 룬을 몇 번 풀었나요?\n"
                                    "(모르면 취소 — 다음 축복의 룬을 먹으면 저절로 0부터 세요)",
                                    parent=self.pip.win if self.pip else self.root, minvalue=0, maxvalue=20)
        if n is not None:
            self.cfg["bless_count"] = n
            save_config(self.cfg)

    def mark_rune_used(self, at=None):
        """룬을 썼다: 지금부터 15분 세기. at=False 면 세기 취소."""
        self.cfg["rune_used_at"] = None if at is False else (at or time.time())
        save_config(self.cfg)

    # ---- 설정 창
    def open_settings(self):
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        dlg, f, seg = self.option_dialog("설정")
        self.settings_win, ui = dlg, {}
        self.settings_ui = ui

        def section(text):
            ctk.CTkLabel(dlg, text=text, font=f(12, True), text_color=C["accent_text"]).pack(anchor="w", padx=20, pady=(6, 2))

        def switch(key, text, desc, command):
            row = ctk.CTkFrame(dlg, fg_color=C["field"], corner_radius=12)
            row.pack(fill="x", padx=20, pady=4)
            txt = ctk.CTkFrame(row, fg_color="transparent")
            txt.pack(side="left", fill="x", expand=True, padx=12, pady=8)
            ctk.CTkLabel(txt, text=text, font=f(12, True), text_color=C["text"], anchor="w").pack(anchor="w")
            ctk.CTkLabel(txt, text=desc, font=f(10), text_color=C["sub"], anchor="w").pack(anchor="w")
            sw = ctk.CTkSwitch(row, text="", width=46, progress_color=C["accent"], button_color="#FFFFFF",
                               button_hover_color="#FFFFFF", command=command)
            sw.pack(side="right", padx=(8, 4))
            ui[key] = sw

        def choice(text, options, key, default, on_change):
            row = ctk.CTkFrame(dlg, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=(6, 2))
            ctk.CTkLabel(row, text=text, font=f(11), text_color=C["sub"]).pack(anchor="w")

            def pick(label):
                self.cfg[key] = options[label]
                save_config(self.cfg)
                on_change()
            b = ctk.CTkSegmentedButton(row, values=list(options), command=pick, **seg)
            b.set(next((k for k, v in options.items() if v == self.cfg.get(key, default)),
                       next(k for k, v in options.items() if v == default)))
            b.pack(anchor="w", pady=(4, 0))

        section("시작")
        switch("startup", "Windows 시작 시 자동 실행", "컴퓨터를 켜면 트레이에서 조용히 켜져요", self.toggle_startup)
        switch("auto_start", "켜면 바로 감시 시작", "앱을 켜자마자 미니맵을 지켜봐요", self.toggle_auto_start)
        section("PIP 창")
        switch("pip", "PIP 창 보이기", "게임 위에 룬 · 부스터 · 비약 · 축복의 룬을 띄워요", lambda: self.toggle_pip())
        switch("pip_frag", "PIP 에 조각 보이기", "오늘 얻은 솔 에르다 조각을 한 줄로 보여요", self.toggle_pip_frag)
        choice("크기", {"작게": "small", "보통": "normal", "크게": "large", "아주 크게": "xlarge"},
               "pip_size", "normal", self.rebuild_pip)
        choice("투명도", {"불투명": "solid", "보통": "normal", "옅게": "light", "더 옅게": "lighter"},
               "pip_alpha", "normal", self.apply_pip_alpha)

        bar = ctk.CTkFrame(dlg, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=(16, 16))
        ctk.CTkLabel(bar, text=f"룬 알리미 {APP_VERSION}", font=f(10), text_color=C["gray"]).pack(side="left")
        ctk.CTkButton(bar, text="닫기", width=70, height=32, corner_radius=16, font=f(12, True),
                      fg_color=C["accent"], hover_color=C["accent_hover"], command=dlg.destroy).pack(side="right")
        self.sync_settings()
        dlg.after(50, lambda: (dlg.lift(), dlg.focus_force()))

    def open_character(self):
        """내 캐릭터 창 (넥슨 오픈 API 성장 기록)."""
        if self.char_win is not None and self.char_win.exists():
            self.char_win.lift()
            return

        def hunt_history():
            h = dict(self.stats.history)
            h[today_str()] = self.stats.snapshot()
            return h
        self.char_win = CharacterWindow(self, C, FONT, DATA_DIR, hunt_history, lambda: save_config(self.cfg),
                                        on_change=self.update_portrait)

    def on_char_tag(self, level, ocr_name):
        """게임 왼쪽 아래에서 읽은 레벨·이름 (감시 중 10초마다). 계정 캐릭터 목록과 맞춰 두 번 연달아 같으면
        사진을 그 캐릭터로 바꾼다. 목록이 없으면(내 캐릭터 창을 안 열어 봄) 아무것도 안 함."""
        acc = getattr(self, "_account", None)
        if acc is None or time.time() - getattr(self, "_account_at", 0) > 600:
            try:
                acc = json.loads((DATA_DIR / "nexon_growth.json").read_text(encoding="utf-8")).get("account") or []
            except Exception:
                acc = []
            self._account, self._account_at = acc, time.time()
        name = match_character(level, ocr_name, acc) if acc else None
        if name is None:
            return
        prev, self._tag_cand = getattr(self, "_tag_cand", None), name
        if prev != name or (name, level) == getattr(self, "live_char", None):
            return
        self.live_char = (name, level)
        self.update_portrait()
        if not getattr(self, "_fetching", False):        # 그림이 없으면 받아 와서 다시 그림
            self._fetching = True

            def work():
                try:
                    if fetch_portrait(DATA_DIR, name):
                        self.root.after(0, self.update_portrait)
                finally:
                    self._fetching = False
            threading.Thread(target=work, daemon=True).start()

    def update_portrait(self):
        """사냥 기록 칸 왼쪽 큰 캐릭터 사진 · 이름 · 레벨. 게임에 접속한 캐릭터를 알아봤으면 그 캐릭터,
        아니면 내 캐릭터 창에서 고른 캐릭터 (받아 둔 기록)."""
        live = getattr(self, "live_char", None)
        name = live[0] if live else self.cfg.get("nexon_character", "")
        text, img = portrait_summary(DATA_DIR, name)
        if live and (" · " not in (text or "") or f"Lv.{live[1]} " not in text):
            text = f"{name} · Lv.{live[1]}"         # 기록이 없거나 옛 레벨 → 화면에서 읽은 레벨
        if not text:
            self.portrait_img.configure(image=None, text="👤", font=ctk.CTkFont(FONT, 40))
            self.portrait_name.configure(text="내 캐릭터")
            self.portrait_level.configure(text="눌러서 연결")
            return
        if img is not None:
            big = img.resize((192, 192), Image.NEAREST)        # 도트 그림이라 뭉개지지 않게
            self.portrait_ctk = ctk.CTkImage(big, size=(86, 86))
            self.portrait_img.configure(image=self.portrait_ctk, text="")
        else:                                                  # 다른 캐릭터로 바뀌었는데 그림이 아직 없음 (받는 중)
            self.portrait_ctk = None
            self.portrait_img.configure(image=None, text="👤", font=ctk.CTkFont(FONT, 40))
        lv = text.split(" · ", 1)[1] if " · " in text else ""
        self.portrait_name.configure(text=name if len(name) <= 8 else name[:7] + "…")
        self.portrait_level.configure(text=lv)

    def sync_settings(self):
        """설정 창이 열려 있으면 스위치를 지금 상태에 맞춘다 (트레이 · PIP 버튼으로 바꿨을 때)."""
        ui = self.settings_ui
        if not ui or self.settings_win is None or not self.settings_win.winfo_exists():
            return
        for key, on in (("startup", get_startup()), ("auto_start", self.cfg.get("auto_start", True)),
                        ("pip", self.pip is not None), ("pip_frag", self.cfg.get("pip_frag", True))):
            ui[key].select() if on else ui[key].deselect()

    def toggle_auto_start(self):
        self.cfg["auto_start"] = not self.cfg.get("auto_start", True)
        save_config(self.cfg)
        self.sync_settings()

    def toggle_pip_frag(self):
        self.cfg["pip_frag"] = not self.cfg.get("pip_frag", True)
        save_config(self.cfg)
        self.sync_settings()

    def rebuild_pip(self):
        """PIP 크기를 바꾸면 새 크기로 다시 만든다 (위치는 그대로)."""
        if self.pip is not None:
            self.pip.destroy()
            self.pip = PipWindow(self)

    def apply_pip_alpha(self):
        if self.pip is not None:
            try:
                self.pip.win.attributes("-alpha", PIP_ALPHAS.get(self.cfg.get("pip_alpha"), 0.93))
            except Exception:
                pass

    # ---- 시작 프로그램
    def toggle_startup(self):
        on = not get_startup()
        if not set_startup(on):
            from tkinter import messagebox
            messagebox.showerror("룬 알리미", "시작 프로그램 설정을 바꾸지 못했어요.", parent=self.root)
        self.sync_settings()
        if self.tray is not None:
            try:
                self.tray.update_menu()
            except Exception:
                pass
        if self.root.state() == "withdrawn" and self.tray is not None:
            try:
                self.tray.notify("Windows 를 켜면 룬 알리미도 같이 켜져요." if on
                                 else "이제 Windows 를 켜도 자동으로 켜지지 않아요.", "룬 알리미")
            except Exception:
                pass

    # ---- PIP: 게임 위에 떠 있는 작은 창
    def refresh_pip_btn(self):
        on = self.pip is not None
        self.pip_btn.configure(fg_color=C["accent"] if on else C["accent_soft"],
                               hover_color=C["accent_hover"] if on else C["accent_hover_soft"],
                               text_color="#FFFFFF" if on else C["accent_text"])
        if getattr(self, "settings_ui", None):
            self.sync_settings()

    def toggle_pip(self, on=None):
        on = (self.pip is None) if on is None else on
        if on and self.pip is None:
            self.pip = PipWindow(self)
        elif not on and self.pip is not None:
            self.pip.destroy()
            self.pip = None
        self.cfg["pip_enabled"] = on
        save_config(self.cfg)
        self.refresh_pip_btn()

    # ---- 트레이: 창을 닫아도 계속 감시하고 소리를 낸다
    def start_tray(self):
        if pystray is None:
            return
        try:
            img = Image.open(APP_DIR / "icon.ico")
        except Exception:
            img = Image.new("RGB", (64, 64), C["accent"])
        menu = pystray.Menu(
            pystray.MenuItem("열기", lambda: self.root.after(0, self.show_window), default=True),
            pystray.MenuItem(lambda item: "감시 멈추기" if self.running else "감시 시작",
                             lambda: self.root.after(0, self.toggle)),
            pystray.MenuItem("PIP 창 켜기/끄기", lambda: self.root.after(0, self.toggle_pip)),
            pystray.MenuItem("Windows 시작 시 자동 실행", lambda: self.root.after(0, self.toggle_startup),
                             checked=lambda item: get_startup()),
            pystray.MenuItem("끝내기", lambda: self.root.after(0, self.on_close)))
        self.tray = pystray.Icon("RuneAlert", img, self.tray_title(), menu)
        self.tray.run_detached()

    def tray_title(self):
        return "룬 알리미 · " + ("감시 중" if self.running else "감시 꺼짐")

    def refresh_tray(self):
        """감시를 켜고 끌 때: 트레이 메뉴 글자(감시 시작/멈추기)와 마우스를 올렸을 때 보이는 글자."""
        if self.tray is None:
            return
        try:
            self.tray.update_menu()
            self.tray.title = self.tray_title()
        except Exception:
            pass

    def hide_to_tray(self):
        if self.tray is None:              # 트레이를 못 쓰면 그냥 끈다
            self.on_close()
            return
        self.sync_cfg()
        self.stats.save()
        self.root.withdraw()
        if not self.tray_hint_shown:
            self.tray_hint_shown = True
            msg = ("창을 닫아도 계속 지켜보고 소리로 알려줄게요." if self.running
                   else "감시는 꺼져 있어요. 아이콘을 눌러 다시 열 수 있어요.")
            try:
                self.tray.notify(msg + " 끄려면 아이콘을 오른쪽 클릭 → 끝내기", "룬 알리미")
            except Exception:
                pass

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def on_close(self):
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
            self.tray = None
        self.running = False
        self.stats.save()
        self.sync_cfg()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


SHOW_EVENT = "Local\\RuneAlert.Show"
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateMutexW.restype = k32.CreateEventW.restype = k32.OpenEventW.restype = wt.HANDLE
k32.CreateMutexW.argtypes = (ctypes.c_void_p, wt.BOOL, wt.LPCWSTR)
k32.CreateEventW.argtypes = (ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR)
k32.OpenEventW.argtypes = (wt.DWORD, wt.BOOL, wt.LPCWSTR)
k32.SetEvent.argtypes = k32.CloseHandle.argtypes = (wt.HANDLE,)
k32.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)
k32.WaitForSingleObject.restype = wt.DWORD
_instance_mutex = None


def fetch_latest_release():
    """GitHub 의 최신 Release. 지금보다 새 버전이고 zip 이 있으면 {version, notes, url, size}, 아니면 None."""
    req = urllib.request.Request(UPDATE_API, headers={"User-Agent": "rune-alert-updater",
                                                      "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.load(r)
    ver = lambda s: tuple(int(x) for x in re.findall(r"\d+", s)[:3])
    zips = [a for a in data.get("assets", []) if a.get("name", "").lower().endswith(".zip")]
    tag = data.get("tag_name", "")
    if data.get("draft") or data.get("prerelease") or not zips or ver(tag) <= ver(APP_VERSION):
        return None
    return {"version": tag.lstrip("vV"), "notes": data.get("body") or "",
            "url": zips[0]["browser_download_url"], "size": zips[0].get("size", 0)}


# 앱이 꺼지길 기다렸다가 새 파일로 바꿔 끼우고 다시 켜는 작은 도우미 (실행 중인 exe 는 자기를 덮어쓸 수 없어서)
UPDATER_PS1 = r'''param($ProcId, $Src, $Dst, $NewExe, $OldExe)
try { Wait-Process -Id $ProcId -Timeout 30 -ErrorAction Stop } catch {}
Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 800
robocopy (Join-Path $Src "_internal") (Join-Path $Dst "_internal") /MIR /R:10 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
Copy-Item -LiteralPath (Join-Path $Src $NewExe) -Destination (Join-Path $Dst $OldExe) -Force
Start-Process -FilePath (Join-Path $Dst $OldExe) -WorkingDirectory $Dst -WindowStyle Normal
'''


def already_running():
    """이미 켜진 알리미가 있으면 그 창을 띄우라고 알리고 True."""
    global _instance_mutex
    _instance_mutex = k32.CreateMutexW(None, False, "Local\\RuneAlert.Instance")
    if ctypes.get_last_error() != 183:          # ERROR_ALREADY_EXISTS
        return False
    ev = k32.OpenEventW(0x0002, False, SHOW_EVENT)   # EVENT_MODIFY_STATE
    if ev:
        k32.SetEvent(ev)
        k32.CloseHandle(ev)
    return True


def listen_show(app):
    """두 번째로 실행하면 숨어 있던 창을 다시 보여준다."""
    ev = k32.CreateEventW(None, False, False, SHOW_EVENT)

    def run():
        while True:
            if k32.WaitForSingleObject(ev, 0xFFFFFFFF) == 0:
                try:
                    app.root.after(0, app.show_window)
                except Exception:
                    return
    threading.Thread(target=run, daemon=True).start()


if __name__ == "__main__":
    if not already_running():
        app = App()
        listen_show(app)
        app.run()

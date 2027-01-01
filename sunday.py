"""썬데이 메이플: 넥슨 오픈 API 의 이벤트 공지에서 이번 썬데이만 찾아 DATA_DIR/sunday/ 에 둔다.

안내는 거의 그림 한 장이라 그림을 그대로 받아 보여 주고, 그림 위에 숨은 글자에서 혜택 한두 줄만 뽑아 요약으로 쓴다.
키(내 캐릭터 창에서 연결)가 없으면 아무것도 받지 않는다."""
import datetime as dt
import html
import io
import json
import re
import time
import urllib.parse
import urllib.request

from character_window import GrowthStore, NexonApi, kst_today

EVENTS_PAGE = "https://maplestory.nexon.com/News/Event"
CHECK_EVERY = 3600                  # 새로 올라왔는지 이만큼마다 본다 (초)
BENEFIT = re.compile(r"타임$|할인|\d+(\.\d+)?\s*배|증가|무료|보너스|추가 (지급|획득)|\d+\s*%")


def summary(contents):
    """안내 글에서 혜택만: ['미라클 타임'] · ['주문의 흔적 강화 비용 50% 할인', …]. 못 찾으면 []."""
    lines = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", p))).strip()
             for p in re.findall(r'<p class="b_srch[^>]*>(.*?)</p>', contents, re.S)]
    if "이벤트 기간" in lines:
        lines = lines[lines.index("이벤트 기간") + 1:]
    out = []
    for s in lines:
        if 3 < len(s) <= 45 and BENEFIT.search(s) and "→" not in s and not s.endswith("다.") and "표" != s[-1]:
            s = s.replace("사냥을 통해 획득할 수 있는 ", "사냥 ").rstrip("! ")
            if s not in out:
                out.append(s)
    return out[:3]


def image_urls(contents):
    urls = [html.unescape(u) for u in re.findall(r'<img[^>]+src="([^"]+)"', contents)]
    return [u for u in urls if urllib.parse.urlsplit(u).scheme == "https"
            and (urllib.parse.urlsplit(u).hostname or "").endswith(".nexon.com")][:6]


def load(data_dir):
    try:
        d = json.loads((data_dir / "sunday" / "info.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def refresh(data_dir, now=None):
    """새 썬데이가 올라왔으면 받는다. 화면에 보일 것이 바뀌었으면 True. 인터넷·API 오류는 그대로 올린다."""
    now = now or time.time()
    key = GrowthStore(data_dir).key()
    old = load(data_dir)
    if not key or 0 <= now - old.get("checked", 0) < CHECK_EVERY:
        return False
    api, folder = NexonApi(key), data_dir / "sunday"
    found = [e for e in api.get("notice-event").get("event_notice") or [] if "썬데이 메이플" in e.get("title", "")]
    new = dict(old)
    if found:
        e = max(found, key=lambda x: x.get("date_event_start") or x.get("date") or "")
        if e["notice_id"] != old.get("id") or not old.get("images"):
            contents = api.get("notice-event/detail", notice_id=e["notice_id"]).get("contents") or ""
            new = {"id": e["notice_id"], "title": e["title"].strip(), "start": (e.get("date_event_start") or "")[:10],
                   "end": (e.get("date_event_end") or "")[:10], "lines": summary(contents), "url": e.get("url") or "",
                   "images": save_images(folder, e["notice_id"], image_urls(contents))}
    changed = new != old
    new["checked"] = now
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "info.tmp"
    tmp.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(folder / "info.json")
    for p in folder.glob("*.img"):                     # 지난 썬데이 그림
        if p.name not in new.get("images", []):
            p.unlink(missing_ok=True)
    return changed


def save_images(folder, notice_id, urls):
    from PIL import Image
    folder.mkdir(parents=True, exist_ok=True)
    names = []
    for i, url in enumerate(urls):
        req = urllib.request.Request(url, headers={"User-Agent": "rune-alert"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read(20 << 20)
        try:
            if Image.open(io.BytesIO(raw)).width < 300:   # 장식 그림은 뺀다
                continue
        except Exception:
            continue
        name = f"{int(notice_id)}_{i}.img"
        (folder / name).write_bytes(raw)
        names.append(name)
    return names


def view(data_dir, seen, today=None):
    """큰 창에 보일 값. days: 며칠 뒤인지 (0 = 오늘). 지났거나 아직 안 올라왔으면 on=False."""
    today = today or kst_today()
    d = load(data_dir)
    out = {"on": False, "key": bool(GrowthStore(data_dir).key()), "fresh": False}
    try:
        start = dt.date.fromisoformat(d["start"])
        end = dt.date.fromisoformat(d.get("end") or d["start"])
    except (KeyError, ValueError):
        return out
    if end < today:
        return out
    folder = data_dir / "sunday"
    return {**out, "on": True, "id": d["id"], "title": d["title"], "lines": d.get("lines") or [], "start": d["start"],
            "days": max(0, (start - today).days), "fresh": d["id"] != seen,
            "images": [(folder / n).as_uri() for n in d.get("images") or [] if (folder / n).exists()]}


def page(data_dir):
    url = load(data_dir).get("url") or ""
    return url if url.startswith("https://maplestory.nexon.com/") else EVENTS_PAGE

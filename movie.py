"""광주첨단 롯데시네마 · 메가박스 예매 오픈 감시 → 카톡 + ntfy 알림.

movie_dates.txt 에 적힌 날짜의 상영시간표를 두 영화관에서 확인하고,
그 날짜 상영 회차가 처음 올라오면(= 예매가 열리면) 영화관별로 한 번 알림을 보낸다.
이미 알린 영화관에 새 영화가 추가되면 그 영화만 한 번 더 알린다.

두 사이트 모두 로그인 없이 예매 화면이 쓰는 내부 요청으로 시간표를 받아온다.
  - 롯데시네마: POST /LCWS/Ticketing/TicketingData.aspx (paramList=JSON)
      GetTicketingPageTOBE → 영화관 목록(이름으로 '광주첨단' 번호 찾기)
      GetPlaySequence      → 그 날짜 상영 회차 목록
  - 메가박스:  /theater/list 에서 '광주첨단' 지점 번호(brchNo)를 찾고,
      POST /on/oh/ohc/Brch/schedulePage.do (JSON) → 그 날짜 상영 회차 목록
영화관 번호는 이름으로 자동으로 찾고, 찾지 못하면 환경변수
LOTTE_CINEMA_ID("1|0001|1234" 형식), MEGABOX_BRCH_NO 로 직접 지정할 수 있다.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

LOTTE = "https://www.lottecinema.co.kr"
MEGA = "https://www.megabox.co.kr"
HOME_URL = LOTTE + "/NLCHS/Ticketing"
THEATERS = {
    "lotte": {"name": "롯데시네마 광주첨단", "url": LOTTE + "/NLCHS/Ticketing", "key": "첨단"},
    "megabox": {"name": "메가박스 광주첨단", "url": MEGA + "/booking", "key": "첨단"},
}

HERE = os.path.dirname(os.path.abspath(__file__))
DATES_NAME = "movie_dates.txt"
DATES_FILE = os.path.join(HERE, DATES_NAME)
STATE_FILE = os.path.join(HERE, "movie_state.json")
KST = timezone(timedelta(hours=9))
LOOP_MINUTES = float(os.environ.get("LOOP_MINUTES", "0"))  # 0 이면 한 번만
INTERVAL_SEC = int(os.environ.get("INTERVAL_SEC", "120"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def dates_text():
    """실행 도중 날짜 파일이 GitHub 에서 수정돼도 반영되도록 원격 최신본을 우선 읽는다."""
    if LOOP_MINUTES:
        try:
            subprocess.run(["git", "fetch", "-q", "origin", "main"], cwd=HERE, check=True, timeout=30)
            return subprocess.run(["git", "show", f"FETCH_HEAD:{DATES_NAME}"], cwd=HERE, check=True,
                                  capture_output=True, timeout=30).stdout.decode("utf-8")
        except Exception as e:
            print(f"원격 {DATES_NAME} 읽기 실패, 로컬 파일 사용: {e}")
    with open(DATES_FILE, encoding="utf-8") as f:
        return f.read()


def read_dates():
    """한 줄에 하나: 날짜 [롯데|메가]

    2026-12-25         → 두 영화관 모두
    2026-12-25 롯데    → 롯데시네마만
    2026-12-25 메가    → 메가박스만
    """
    today = datetime.now(KST).date()
    targets = []
    for line in dates_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        try:
            d = date.fromisoformat(parts[0])
        except ValueError:
            print(f"날짜 형식 오류, 건너뜀: {line}")
            continue
        if d < today:
            continue
        which = []
        for p in parts[1:]:
            if p.startswith("롯데"):
                which.append("lotte")
            elif p.startswith("메가"):
                which.append("megabox")
            else:
                print(f"알 수 없는 조건 '{p}' 무시: {line}")
        targets.append((d.isoformat(), which or list(THEATERS)))
    return targets


def http(url, data=None, ctype=None, referer=None):
    headers = {"User-Agent": UA, "Accept": "application/json, text/html, */*"}
    if ctype:
        headers["Content-Type"] = ctype
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, data=data, headers=headers)
    last = None
    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                return r.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            time.sleep(3)
    raise last


# ---------------- 롯데시네마 ----------------
def lotte_call(params):
    params = {"channelType": "HO", "osType": "W", "osVersion": UA, **params}
    body = urllib.parse.urlencode({"paramList": json.dumps(params, ensure_ascii=False)}).encode()
    text = http(LOTTE + "/LCWS/Ticketing/TicketingData.aspx", body,
                "application/x-www-form-urlencoded; charset=UTF-8", LOTTE + "/NLCHS/Ticketing")
    return json.loads(text)


_ids = {}


def lotte_cinema_id():
    if os.environ.get("LOTTE_CINEMA_ID"):
        return os.environ["LOTTE_CINEMA_ID"]
    if "lotte" in _ids:
        return _ids["lotte"]
    res = lotte_call({"MethodName": "GetTicketingPageTOBE", "memberOnNo": "0"})
    items = res["Cinemas"]["Cinemas"]["Items"]
    hits = [c for c in items if THEATERS["lotte"]["key"] in str(c.get("CinemaNameKR", ""))]
    if not hits:
        raise RuntimeError("롯데시네마 목록에서 '광주첨단'을 찾지 못했어요")
    c = hits[0]
    cid = f"{c.get('DivisionCode', 1)}|{c.get('DetailDivisionCode', '0001')}|{c['CinemaID']}"
    print(f"롯데시네마 영화관: {c.get('CinemaNameKR')} ({cid})")
    _ids["lotte"] = cid
    return cid


def lotte_shows(ymd):
    """그 날짜 상영 회차 목록 [(영화제목, 시작시각), ...]"""
    res = lotte_call({"MethodName": "GetPlaySequence", "playDate": ymd,
                      "cinemaID": lotte_cinema_id(), "representationMovieCode": ""})
    seqs = res.get("PlaySeqs") or {}
    items = seqs.get("Items") if isinstance(seqs, dict) else None
    if items is None:
        raise RuntimeError(f"롯데시네마 응답 형식이 달라요: {str(res)[:200]}")
    shows = []
    for it in items:
        play_dt = str(it.get("PlayDt", ymd))[:10]
        if play_dt and play_dt != ymd:
            continue
        shows.append((str(it.get("MovieNameKR") or it.get("MovieName") or "?").strip(),
                      str(it.get("StartTime", "")).strip()))
    return shows


# ---------------- 메가박스 ----------------
def megabox_brch_no():
    if os.environ.get("MEGABOX_BRCH_NO"):
        return os.environ["MEGABOX_BRCH_NO"]
    if "megabox" in _ids:
        return _ids["megabox"]
    html = http(MEGA + "/theater/list")
    found = None
    for m in re.finditer(r'brchNo=(\d+)[^>]*>(.*?)</a>', html, re.S):
        name = re.sub(r"<[^>]+>|\s+", "", m.group(2))
        if THEATERS["megabox"]["key"] in name:
            found = (m.group(1), name)
            break
    if not found:
        m = re.search(r'"brchNo"\s*:\s*"(\d+)"[^{}]*?"brchNm"\s*:\s*"([^"]*첨단[^"]*)"', html)
        if m:
            found = (m.group(1), m.group(2))
    if not found:
        raise RuntimeError("메가박스 지점 목록에서 '광주첨단'을 찾지 못했어요")
    print(f"메가박스 지점: {found[1]} (brchNo {found[0]})")
    _ids["megabox"] = found[0]
    return found[0]


def megabox_shows(ymd):
    brch = megabox_brch_no()
    de = ymd.replace("-", "")
    body = json.dumps({"masterType": "brch", "detailType": "area", "brchNo": brch, "firstAt": "N",
                       "brchNo1": brch, "crtDe": datetime.now(KST).strftime("%Y%m%d"),
                       "playDe": de}).encode()
    text = http(MEGA + "/on/oh/ohc/Brch/schedulePage.do", body,
                "application/json;charset=UTF-8", MEGA + f"/theater/time?brchNo={brch}")
    res = json.loads(text)
    mm = res.get("megaMap") or {}
    items = mm.get("movieFormList")
    if items is None:
        raise RuntimeError(f"메가박스 응답 형식이 달라요: {text[:200]}")
    shows = []
    for it in items:
        if str(it.get("playDe", de)) != de:
            continue
        if it.get("brchNo") and str(it["brchNo"]) != str(brch):
            continue
        shows.append((str(it.get("movieNm") or it.get("rpstMovieNm") or "?").strip(),
                      str(it.get("playStartTime", "")).strip()))
    return shows


FETCH = {"lotte": lotte_shows, "megabox": megabox_shows}


def send_ntfy(title, message, url=None):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        return False
    payload = {"topic": topic, "title": title, "message": message,
               "priority": 4, "tags": ["movie_camera"], "click": url or HOME_URL}
    req = urllib.request.Request(
        "https://ntfy.sh/", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20).read()
    return True


_kakao = {"token": None, "expires": 0, "warned": False}


def _kakao_post(url, data, token=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"error": e.code, "detail": e.read().decode(errors="replace")}


def _kakao_warn(text):
    """카톡 재연결이 필요할 때 실행당 한 번만 ntfy 로 알린다 (토큰 값은 출력하지 않음)."""
    print(text)
    if not _kakao["warned"]:
        _kakao["warned"] = True
        send_ntfy("⚠️ 카톡 알림 재연결 필요", text)


def kakao_access_token():
    rest = os.environ.get("KAKAO_REST_KEY")
    refresh = os.environ.get("KAKAO_REFRESH_TOKEN")
    if not rest or not refresh:
        return None
    if _kakao["token"] and time.time() < _kakao["expires"] - 300:
        return _kakao["token"]
    res = _kakao_post("https://kauth.kakao.com/oauth/token", {
        "grant_type": "refresh_token", "client_id": rest, "refresh_token": refresh,
        "client_secret": os.environ.get("KAKAO_CLIENT_SECRET", ""),
    })
    if "access_token" not in res:
        _kakao_warn("카카오 연결이 만료돼 카톡 알림을 못 보내고 있어요. "
                    "PC에서 kakao_setup.py 를 다시 실행해 주세요. (ntfy 알림은 계속 옵니다)")
        return None
    if "refresh_token" in res:  # 만료 한 달 이내라 새 토큰이 왔지만 여기선 저장할 수 없음
        _kakao_warn("카톡 알림 연결이 한 달 안에 만료돼요. "
                    "PC에서 kakao_setup.py 를 다시 실행해서 새 토큰으로 바꿔 주세요.")
    _kakao["token"] = res["access_token"]
    _kakao["expires"] = time.time() + int(res.get("expires_in", 0))
    return _kakao["token"]


def send_kakao(title, message, url=None):
    token = kakao_access_token()
    if not token:
        return False
    url = url or HOME_URL
    template = {"object_type": "text", "text": f"{title}\n{message}"[:200],
                "link": {"web_url": url, "mobile_web_url": url},
                "button_title": "예매하러 가기"}
    res = _kakao_post("https://kapi.kakao.com/v2/api/talk/memo/default/send",
                      {"template_object": json.dumps(template, ensure_ascii=False)}, token)
    if res.get("result_code") != 0:
        print(f"카톡 발송 실패: {res.get('error')}")
        return False
    return True


def notify(title, message, url=None):
    sent = []
    for name, fn in (("카톡", send_kakao), ("ntfy", send_ntfy)):
        try:
            if fn(title, message, url):
                sent.append(name)
        except Exception as e:  # 한쪽이 실패해도 다른 쪽은 보낸다
            print(f"{name} 발송 오류: {e}")
    if sent:
        print("알림 발송:", ", ".join(sent))
    else:
        print("[알림 채널 없음 - 알림 생략]", title, message, sep="\n")


def movie_summary(shows):
    """[(제목, 시각)] → '주토피아 2(5회), 아바타 3(3회)'"""
    counts = {}
    for title, _ in shows:
        counts[title] = counts.get(title, 0) + 1
    return ", ".join(f"{t}({n}회)" for t, n in counts.items())


def check_once(state):
    """state 형식: {"2026-12-25": {"lotte": ["영화제목", ...], "megabox": [...]}}  (이미 알린 영화)"""
    new_state = {}
    for ymd, which in read_dates():
        prev = state.get(ymd, {})
        new_state[ymd] = dict(prev)
        md = f"{int(ymd[5:7])}/{int(ymd[8:10])}"
        for key in which:
            th = THEATERS[key]
            before = prev.get(key, [])
            try:
                shows = FETCH[key](ymd)
            except Exception as e:  # 하나 실패해도 나머지는 계속
                print(f"{ymd} {th['name']} 조회 실패: {e}")
                continue
            titles = sorted({t for t, _ in shows})
            print(f"{ymd} {th['name']}: {len(shows)}회차 {movie_summary(shows) or '(아직 없음)'}")
            new_titles = [t for t in titles if t not in before]
            if not new_titles:
                continue
            if not before:
                title = f"🎬 {th['name']} {md} 예매 오픈!"
                body = f"{md} 상영 {len(shows)}회차가 열렸어요.\n{movie_summary(shows)}"
            else:
                title = f"🎬 {th['name']} {md} 영화 추가"
                body = movie_summary([s for s in shows if s[0] in new_titles])
            notify(title, body, th["url"])
            new_state[ymd][key] = sorted(set(before) | set(titles))
    return new_state


def site_check_summary():
    """테스트 때 두 사이트 조회가 되는지 오늘 시간표를 한 번 읽어 본다."""
    today = datetime.now(KST).date().isoformat()
    lines = []
    for key, th in THEATERS.items():
        try:
            lines.append(f"{th['name']} 오늘 {len(FETCH[key](today))}회차 조회 성공")
        except Exception as e:
            lines.append(f"{th['name']} 조회 실패: {e}")
    text = "\n".join(lines)
    print(text)
    return text


def main():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    first = state

    if os.environ.get("TEST_NOTIFY") == "true":
        notify("🎬 테스트 알림", "첨단 영화관 예매 오픈 감시를 시작했어요.\n" + site_check_summary())

    deadline = time.monotonic() + LOOP_MINUTES * 60
    while True:
        print(f"--- {datetime.now(KST):%m-%d %H:%M:%S}")
        try:
            if not read_dates():
                print("감시할 날짜가 없어요 (모두 지남). 종료합니다.")
                break
            state = check_once(state)
        except Exception as e:  # 일시적 오류로 반복이 끊기지 않게
            print(f"확인 중 오류: {e}")
        sys.stdout.flush()
        if time.monotonic() + INTERVAL_SEC > deadline:
            break
        time.sleep(INTERVAL_SEC)

    if state != first:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    sys.exit(main())

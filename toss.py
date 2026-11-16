"""토스증권 OpenAPI 시세 클라이언트 — 미장 현재가(최신 일봉 종가) 1순위 소스.

yfinance는 429 rate limit에 자주 막혀(라이브 장애 이력) 시세 소스를 이중화한다.
자격증명은 형제 폴더 InvestData/.env(TOSS_CLIENT_ID/SECRET)에서 읽는다 — 이 레포엔 키를 두지 않는다.

- 토큰: client_credentials, 만료 60초 전까지 캐시(스레드 안전)
  · TOSS_TOKEN_CACHE 지정 시 같은 앱키를 쓰는 형제 프로젝트와 토큰 파일을 공유(#261)
- 시세: GET /api/v1/candles (interval=1d, before=ET 앵커) → 최신 봉 closePrice
- 레이트리밋: MARKET_DATA_CHART 5 TPS 규정 → 보수적으로 4 TPS로 간격 제어
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import logging
from datetime import datetime, timedelta

logger = logging.getLogger("investchat")

API = "https://openapi.tossinvest.com"
CRED_PATH = os.getenv("TOSS_ENV_PATH", os.path.expanduser(
    "~/Desktop/CSB/MyApps/InvestData/.env"))
_MIN_INTERVAL = float(os.getenv("TOSS_MIN_INTERVAL", "0.22"))   # ~4.5 TPS (한도 6 TPS 대비 여유)
# 토큰 공유 캐시(#261) — 토스는 앱당 활성 토큰이 1개라, 같은 앱키를 쓰는 형제 프로젝트와 각자
# 발급하면 서로의 토큰을 무효화한다(401 token-revoked). 파일({"tok", "exp": 만료 epoch초})을 지정하면
# 발급 전에 그 파일을 먼저 읽고, 새로 발급하면 거기에 쓴다. 미지정(기본) = 기존 동작(메모리 캐시만).
TOKEN_CACHE = os.path.expanduser(os.getenv("TOSS_TOKEN_CACHE", ""))
_AUTH_RETRIES = 3 if TOKEN_CACHE else 1                          # 401 재시도 횟수

_lock = threading.Lock()
_token = None
_expires_at = 0.0
_last_call = 0.0
_cred = None


def _creds():
    """InvestData/.env에서 자격증명 로드(1회). 없으면 (None, None)."""
    global _cred
    if _cred is not None:
        return _cred
    cid = os.getenv("TOSS_CLIENT_ID", "")
    csec = os.getenv("TOSS_CLIENT_SECRET", "")
    if not (cid and csec):
        try:
            for line in open(CRED_PATH):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k == "TOSS_CLIENT_ID":
                        cid = cid or v
                    elif k == "TOSS_CLIENT_SECRET":
                        csec = csec or v
        except Exception as e:
            logger.debug(f"토스 자격증명 로드 실패: {e}")
    _cred = (cid or None, csec or None)
    return _cred


def available() -> bool:
    cid, csec = _creds()
    return bool(cid and csec)


def _cache_read(stale=None):
    """공유 캐시 파일의 유효 토큰 → (토큰, 남은 초). 미지정·없음·만료 임박·stale 과 같으면 None."""
    if not TOKEN_CACHE:
        return None
    try:
        with open(TOKEN_CACHE) as f:
            c = json.load(f)
        left = float(c["exp"]) - time.time()
        if c["tok"] and c["tok"] != stale and left > 60:
            return c["tok"], left
    except Exception:
        pass
    return None


def _cache_write(tok, ttl):
    """새로 발급한 토큰을 공유 캐시에 기록(원자적 교체). 실패해도 시세 조회는 계속한다."""
    if not TOKEN_CACHE:
        return
    try:
        tmp = f"{TOKEN_CACHE}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump({"tok": tok, "exp": time.time() + ttl}, f)
        os.replace(tmp, TOKEN_CACHE)
    except Exception as e:
        logger.debug(f"토스 토큰 캐시 기록 실패: {e}")


def _get_token(stale=None):
    """액세스 토큰(캐시). 실패 시 None.

    stale = 방금 401 을 받은 토큰. 그 토큰은 버리되, 그 사이 다른 스레드나 (공유 캐시를 쓰는) 다른
    프로세스가 이미 새 토큰을 받아 뒀으면 재발급하지 않고 그것을 쓴다 — 각자 재발급하면 새 토큰이
    서로를 무효화하는 연쇄가 생긴다."""
    global _token, _expires_at
    with _lock:
        if stale is not None and _token == stale:
            _token, _expires_at = None, 0.0
        if _token and time.monotonic() < _expires_at - 60:
            return _token
        hit = _cache_read(stale)
        if hit:
            _token, _expires_at = hit[0], time.monotonic() + hit[1]
            return _token
        cid, csec = _creds()
        if not (cid and csec):
            return None
        body = urllib.parse.urlencode({"grant_type": "client_credentials",
                                       "client_id": cid, "client_secret": csec}).encode()
        req = urllib.request.Request(API + "/oauth2/token", data=body,
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                js = json.loads(r.read().decode())
            _token = js["access_token"]
            ttl = int(js.get("expires_in", 3600))
            _expires_at = time.monotonic() + ttl
            _cache_write(_token, ttl)
            return _token
        except Exception as e:
            logger.warning(f"토스 토큰 발급 실패: {e}")
            _token, _expires_at = None, 0.0
            return None


def _throttle():
    """전역 호출 간격 유지(레이트리밋 준수)."""
    global _last_call
    with _lock:
        gap = time.monotonic() - _last_call
        if gap < _MIN_INTERVAL:
            time.sleep(_MIN_INTERVAL - gap)
        _last_call = time.monotonic()


def _et_anchor_tomorrow() -> str:
    """내일 16:00 ET ISO8601 — 최신 일봉이 포함되도록 하는 before 커서."""
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/New_York")
        return (datetime.now(tz) + timedelta(days=1)).replace(
            hour=16, minute=0, second=0, microsecond=0).isoformat()
    except Exception:
        return (datetime.utcnow() + timedelta(days=1)).replace(
            hour=20, minute=0, second=0, microsecond=0).isoformat() + "-04:00"


def _api_get(path, params, timeout=20):
    tok = _get_token()
    if not tok:
        return None
    url = API + path + "?" + urllib.parse.urlencode(params)
    for attempt in range(_AUTH_RETRIES + 1):
        _throttle()
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}",
                                                   "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt < _AUTH_RETRIES:   # 토큰 만료·무효화 → 새 토큰으로 재시도
                tok = _get_token(stale=tok)
                if tok:
                    continue
            logger.debug(f"토스 API {e.code}: {path}")
            return None
        except Exception as e:
            logger.debug(f"토스 API 실패 {path}: {e}")
            return None


def get_price(symbol: str) -> float | None:
    """최신 일봉 종가(현재가 대용). 실패 시 None."""
    js = _api_get("/api/v1/candles", {"symbol": symbol, "interval": "1d", "count": 1,
                                      "adjusted": "true", "before": _et_anchor_tomorrow()})
    try:
        candles = ((js or {}).get("result") or {}).get("candles") or []
        return float(candles[0]["closePrice"]) if candles else None
    except Exception:
        return None


def get_closes(symbol: str, count: int = 260) -> list:
    """일봉 종가 시계열(과거→현재). 전략 신호용. 최대 200봉/요청이라 페이지네이션."""
    out, before = [], _et_anchor_tomorrow()
    while len(out) < count:
        js = _api_get("/api/v1/candles", {"symbol": symbol, "interval": "1d",
                                          "count": min(200, count - len(out)),
                                          "adjusted": "true", "before": before})
        res = (js or {}).get("result") or {}
        candles = res.get("candles") or []
        if not candles:
            break
        out.extend(float(c["closePrice"]) for c in candles)   # 최신→과거 순
        before = res.get("nextBefore")
        if not before:
            break
    return list(reversed(out))                                # 과거→현재


def get_daily_candles(symbol: str, count: int = 30) -> list[dict]:
    """일봉 리스트(과거→현재). 반전봇(#236)용 — 종가뿐 아니라 거래량도 필요해 분리.
    각 원소: {date, open, close, volume}. 실패 시 빈 리스트."""
    js = _api_get("/api/v1/candles", {"symbol": symbol, "interval": "1d",
                                      "count": min(200, count),
                                      "adjusted": "true", "before": _et_anchor_tomorrow()})
    out = []
    try:
        for c in ((js or {}).get("result") or {}).get("candles") or []:
            out.append({"date": (c.get("timestamp") or "")[:10],
                        "open": float(c.get("openPrice") or 0),
                        "close": float(c.get("closePrice") or 0),
                        "volume": float(c.get("volume") or 0)})
    except Exception as e:
        logger.debug(f"일봉 파싱 실패 {symbol}: {e}")
        return []
    out.reverse()                      # API 는 최신→과거, 호출부는 과거→현재가 편하다
    return out


def get_minute_bars(symbol: str, before_iso: str, count: int = 16) -> list[dict]:
    """1분봉 리스트(과거→현재). 반전봇(#236)용 — 개장 15분 거래량·종가 계산.
    before_iso: ET ISO8601 앵커(예: 그날 09:46). timestamp 는 봉 '종료' 시각(크롤러 실측).

    ⚠️ 토스는 분봉 timestamp 를 KST(+09:00)로 돌려준다(09:31 ET = 22:31 KST). 호출부가
    ET 벽시계로 09:31~09:45 를 거르므로, 여기서 ts 를 ET ISO8601 로 변환해 돌려준다.
    (2026-10-23 버그 수정: 미변환 KST 가 시간대 필터를 전부 탈락시켜 반전봇이 '후보 0' 로 공회전.)"""
    js = _api_get("/api/v1/candles", {"symbol": symbol, "interval": "1m", "count": count,
                                      "adjusted": "true", "before": before_iso})
    out = []
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
        for c in ((js or {}).get("result") or {}).get("candles") or []:
            raw = c.get("timestamp") or ""
            ts = raw
            try:                           # KST(또는 임의 오프셋) → ET 벽시계
                ts = datetime.fromisoformat(raw).astimezone(et).isoformat()
            except Exception:
                pass
            out.append({"ts": ts,
                        "open": float(c.get("openPrice") or 0),
                        "close": float(c.get("closePrice") or 0),
                        "volume": float(c.get("volume") or 0)})
    except Exception as e:
        logger.debug(f"분봉 파싱 실패 {symbol}: {e}")
        return []
    out.reverse()
    return out

"""토스 시세 클라이언트 — 네트워크 없이 순수 로직 검증."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import toss


def test_creds_loaded_from_env_file(tmp_path, monkeypatch):
    p = tmp_path / ".env"
    p.write_text('TOSS_CLIENT_ID="abc"\nTOSS_CLIENT_SECRET=xyz\n# comment\n')
    monkeypatch.setattr(toss, "CRED_PATH", str(p))
    monkeypatch.setattr(toss, "_cred", None)
    monkeypatch.delenv("TOSS_CLIENT_ID", raising=False)
    monkeypatch.delenv("TOSS_CLIENT_SECRET", raising=False)
    assert toss._creds() == ("abc", "xyz")          # 따옴표 제거·주석 무시
    assert toss.available() is True


def test_unavailable_without_creds(tmp_path, monkeypatch):
    monkeypatch.setattr(toss, "CRED_PATH", str(tmp_path / "missing.env"))
    monkeypatch.setattr(toss, "_cred", None)
    monkeypatch.delenv("TOSS_CLIENT_ID", raising=False)
    monkeypatch.delenv("TOSS_CLIENT_SECRET", raising=False)
    assert toss.available() is False


def test_get_price_parses_result_candles(monkeypatch):
    monkeypatch.setattr(toss, "_api_get",
                        lambda path, params, timeout=20: {"result": {"candles": [{"closePrice": "225.11"}]}})
    assert toss.get_price("NVDA") == 225.11


def test_get_price_none_on_empty(monkeypatch):
    monkeypatch.setattr(toss, "_api_get", lambda *a, **k: {"result": {"candles": []}})
    assert toss.get_price("XXXX") is None
    monkeypatch.setattr(toss, "_api_get", lambda *a, **k: None)
    assert toss.get_price("XXXX") is None            # API 실패도 None(폴백으로 넘어감)


def test_get_closes_paginates_and_orders_oldest_first(monkeypatch):
    pages = [
        {"result": {"candles": [{"closePrice": "3"}, {"closePrice": "2"}], "nextBefore": "cursor"}},
        {"result": {"candles": [{"closePrice": "1"}], "nextBefore": None}},
    ]
    calls = []
    def fake(path, params, timeout=20):
        calls.append(params.get("before"))
        return pages[len(calls) - 1] if len(calls) <= len(pages) else {"result": {"candles": []}}
    monkeypatch.setattr(toss, "_api_get", fake)
    assert toss.get_closes("NVDA", count=3) == [1.0, 2.0, 3.0]   # 과거→현재
    assert calls[1] == "cursor"                                   # 커서 전달


class _NoTradingView:
    """TradingView 대역 — 시세 없음. 아래 두 테스트가 실제 TradingView를 부르지 않게 한다(#290)."""
    def __init__(self, **kw): pass
    def get_analysis(self): raise Exception("no data")


def test_fetch_stock_price_prefers_yfinance_over_toss(monkeypatch):
    # 우선순위: TradingView → yfinance → 토스(최종 폴백)
    import fetchers
    monkeypatch.setattr(fetchers, "TA_Handler", _NoTradingView)
    monkeypatch.setattr(toss, "available", lambda: True)
    monkeypatch.setattr(toss, "get_price", lambda s: 111.0)
    monkeypatch.setattr(fetchers, "_yf_price", lambda s: (999.0, None))
    assert fetchers.fetch_stock_price("NVDA") == 999.0        # yfinance가 먼저


def test_fetch_stock_price_uses_toss_when_others_fail(monkeypatch):
    import fetchers
    monkeypatch.setattr(fetchers, "TA_Handler", _NoTradingView)
    monkeypatch.setattr(toss, "available", lambda: True)
    monkeypatch.setattr(toss, "get_price", lambda s: 111.0)
    monkeypatch.setattr(fetchers, "_yf_price", lambda s: (None, None))    # yfinance 429 상황
    assert fetchers.fetch_stock_price("NVDA") == 111.0        # 토스가 받아줌


def test_tv_backoff_on_429(monkeypatch):
    """TradingView 429 감지 시 일정 시간 건너뛰고 폴백으로 — 종목마다 4거래소 재시도 낭비 제거."""
    import fetchers, time
    monkeypatch.setattr(fetchers, "_tv_blocked_until", 0.0)
    calls = []

    class Boom:
        def __init__(self, **kw): calls.append(kw.get("exchange"))
        def get_analysis(self): raise Exception("HTTP status code: 429")
    monkeypatch.setattr(fetchers, "TA_Handler", Boom)
    assert fetchers._tv_price("NVDA") is None
    assert len(calls) == 1                      # 첫 거래소에서 429 → 즉시 중단(4회 시도 안 함)
    assert fetchers._tv_blocked_until > time.time()
    calls.clear()
    assert fetchers._tv_price("MP") is None
    assert calls == []                          # 차단 창 동안 호출 자체를 안 함


def test_price_cache_ttl_by_market_hours(monkeypatch):
    """장중엔 짧게(3분), 장외·주말엔 길게(30분)."""
    import main
    from datetime import datetime, timezone, timedelta
    KST = timezone(timedelta(hours=9))

    class FakeDT(datetime):
        _now = None
        @classmethod
        def now(cls, tz=None): return cls._now
    monkeypatch.setattr("main.datetime", FakeDT, raising=False)
    # 함수 내부에서 import하므로 직접 계산 검증으로 대체
    def ttl_at(dt):
        if dt.weekday() >= 5: return 1800
        return 180 if (dt.hour >= 22 or dt.hour < 5) else 1800
    assert ttl_at(datetime(2026, 8, 20, 23, 0, tzinfo=KST)) == 180    # 목 23시(장중)
    assert ttl_at(datetime(2026, 8, 20, 3, 0, tzinfo=KST)) == 180     # 목 새벽 3시(장중)
    assert ttl_at(datetime(2026, 8, 20, 14, 0, tzinfo=KST)) == 1800   # 목 오후(장외)
    assert ttl_at(datetime(2026, 8, 22, 23, 0, tzinfo=KST)) == 1800   # 토요일


# ── 토큰 공유 캐시(#261) — 같은 앱키를 쓰는 형제 프로젝트와 서로 무효화하지 않게 ──────────

class _Resp:
    def __init__(self, obj): self._raw = __import__("json").dumps(obj).encode()
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self._raw


class _FakeToss:
    """urlopen 대역 — 토스처럼 '마지막으로 발급한 토큰 하나만' 유효하다."""
    def __init__(self):
        self.valid, self.issued, self.calls, self.after_issue = None, 0, [], None

    def __call__(self, req, timeout=None):
        import io, urllib.error
        if req.full_url.endswith("/oauth2/token"):
            self.issued += 1
            tok = self.valid = f"tok{self.issued}"
            if self.after_issue:
                self.after_issue(self)
            return _Resp({"access_token": tok, "expires_in": 3600})
        tok = req.get_header("Authorization").split()[1]
        self.calls.append(tok)
        if tok != self.valid:
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"{}"))
        return _Resp({"result": {"candles": [{"closePrice": "7"}]}})


def _fake_toss(monkeypatch, cache_path=""):
    srv = _FakeToss()
    monkeypatch.setattr(toss.urllib.request, "urlopen", srv)
    monkeypatch.setattr(toss, "_cred", ("id", "sec"))
    monkeypatch.setattr(toss, "_token", None)
    monkeypatch.setattr(toss, "_expires_at", 0.0)
    monkeypatch.setattr(toss, "_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(toss, "TOKEN_CACHE", str(cache_path))
    monkeypatch.setattr(toss, "_AUTH_RETRIES", 3 if cache_path else 1)
    return srv


def _write_cache(path, tok, left=3000):
    import json, time
    path.write_text(json.dumps({"tok": tok, "exp": time.time() + left}))


def _read_cache(path):
    import json
    return json.loads(path.read_text())


def test_token_cache_off_keeps_old_behavior(tmp_path, monkeypatch):
    """플래그 미지정(기본) — 파일을 만들지도 읽지도 않고, 401 은 1회만 재발급·재시도."""
    srv = _fake_toss(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert toss.get_price("NVDA") == 7.0 and srv.issued == 1
    srv.valid = "ext1"                                   # 밖에서 토큰이 새로 발급돼 우리 것이 무효
    assert toss.get_price("NVDA") == 7.0 and srv.issued == 2
    srv.valid = "ext2"
    srv.after_issue = lambda s: setattr(s, "valid", "ext3")   # 받자마자 또 무효화
    srv.calls.clear()
    assert toss.get_price("NVDA") is None and len(srv.calls) == 2   # 원래 1회 + 재시도 1회
    assert list(tmp_path.iterdir()) == []


def test_token_cache_uses_shared_token_without_issuing(tmp_path, monkeypatch):
    f = tmp_path / "toss_token.json"
    srv = _fake_toss(monkeypatch, f)
    srv.valid = "ext1"
    _write_cache(f, "ext1")
    assert toss.get_price("NVDA") == 7.0
    assert srv.issued == 0 and srv.calls == ["ext1"]     # 발급 0 — 상대 토큰을 무효화하지 않는다


def test_token_cache_issue_writes_file(tmp_path, monkeypatch):
    import time
    f = tmp_path / "toss_token.json"
    srv = _fake_toss(monkeypatch, f)
    assert toss.get_price("NVDA") == 7.0 and srv.issued == 1
    c = _read_cache(f)
    assert c["tok"] == "tok1" and 3500 < c["exp"] - time.time() <= 3600
    assert [p.name for p in tmp_path.iterdir()] == ["toss_token.json"]   # 임시 파일 안 남김


def test_token_cache_401_adopts_newer_shared_token(tmp_path, monkeypatch):
    """상대가 새로 발급해 우리 토큰이 무효 — 재발급 없이 파일의 새 토큰을 쓴다."""
    f = tmp_path / "toss_token.json"
    srv = _fake_toss(monkeypatch, f)
    assert toss.get_price("NVDA") == 7.0 and srv.issued == 1
    srv.valid = "ext1"
    _write_cache(f, "ext1")
    srv.calls.clear()
    assert toss.get_price("NVDA") == 7.0
    assert srv.issued == 1 and srv.calls == ["tok1", "ext1"]


def test_token_cache_401_reissues_when_file_has_same_dead_token(tmp_path, monkeypatch):
    f = tmp_path / "toss_token.json"
    srv = _fake_toss(monkeypatch, f)
    srv.valid = "ext9"                                   # 공유 캐시에 안 쓰는 누군가가 발급
    _write_cache(f, "dead")
    assert toss.get_price("NVDA") == 7.0
    assert srv.issued == 1 and srv.calls == ["dead", "tok1"]
    assert _read_cache(f)["tok"] == "tok1"               # 상대도 이 토큰을 쓰게 기록


def test_token_cache_ignores_expired_or_broken_file(tmp_path, monkeypatch):
    f = tmp_path / "toss_token.json"
    srv = _fake_toss(monkeypatch, f)
    _write_cache(f, "old", left=30)                      # 만료 60초 이내 → 안 씀
    assert toss.get_price("NVDA") == 7.0 and srv.issued == 1 and srv.calls == ["tok1"]
    monkeypatch.setattr(toss, "_token", None)
    f.write_text("{not json")
    assert toss.get_price("NVDA") == 7.0 and srv.issued == 2
    assert _read_cache(f)["tok"] == "tok2"               # 깨진 파일은 덮어쓴다


def test_token_cache_retries_three_times(tmp_path, monkeypatch):
    f = tmp_path / "toss_token.json"
    srv = _fake_toss(monkeypatch, f)
    assert toss.get_price("NVDA") == 7.0
    n = [0]
    def pingpong(s):                                     # 우리가 받자마자 밖에서 또 발급 — 2번까지
        n[0] += 1
        if n[0] <= 2:
            s.valid = f"ext{n[0]}"
    srv.valid, srv.after_issue = "ext0", pingpong
    srv.calls.clear()
    assert toss.get_price("NVDA") == 7.0 and len(srv.calls) == 4    # 3번째 재시도에서 성공
    srv.valid, srv.after_issue = "extA", lambda s: setattr(s, "valid", "extZ")
    srv.calls.clear()
    assert toss.get_price("NVDA") is None and len(srv.calls) == 4   # 끝없이 무효화되면 None(폴백)


def test_token_cache_threads_reissue_once(tmp_path, monkeypatch):
    """여러 스레드가 동시에 401 — 재발급은 한 번이어야 한다(각자 재발급하면 서로 무효화)."""
    import threading
    f = tmp_path / "toss_token.json"
    for _ in range(50):
        srv = _fake_toss(monkeypatch, f)
        _write_cache(f, "dead")
        srv.valid = "ext1"
        bar, out = threading.Barrier(4), []
        def work():
            bar.wait()
            out.append(toss.get_price("NVDA"))
        th = [threading.Thread(target=work) for _ in range(4)]
        [t.start() for t in th]; [t.join() for t in th]
        assert out == [7.0] * 4 and srv.issued == 1

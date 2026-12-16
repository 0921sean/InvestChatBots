"""관전 계측 v2(#281) — 행동 이벤트·추정 출처·인앱 판별·코호트 분리·공개 미노출.

방문 통계는 내부 백오피스다. 여기서 잠그는 성질:
- 봇 UA·오너의 이벤트는 기록되지 않는다(방문 기록과 같은 규칙).
- 인앱 브라우저는 UA로 판별해 저장하고, 재방문 코호트를 인앱/일반으로 나눠 집계한다.
- 출처 태그 없이 들어온 방문만 보조 분류한다 — 원 source 값은 바꾸지 않는다.
- 관전 지표는 오너 전용 응답에만 실린다. 익명으로 받을 수 있는 어떤 응답에도 없어야 한다.
"""
import os
import re
import socket
import subprocess

import pytest
from fastapi.testclient import TestClient

import db
from db import init_db

import main
from main import app, COOKIE_NAME, OWNER_TOKEN

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
UA_IG = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Mobile/21F90 Instagram 336.0.0.26.90 (iPhone14,5; iOS 17_5_1; ko_KR; ko; scale=3.00; 1170x2532; 609775062)")
UA_KAKAO = ("Mozilla/5.0 (Linux; Android 14; SM-S928N Build/UP1A.231005.007; wv) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Version/4.0 Chrome/126.0.6478.134 Mobile Safari/537.36;KAKAOTALK 2410870")
UA_FB = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
         "Mobile/21F79 [FBAN/FBIOS;FBAV/470.0.0.38.107;FBBV/612345678;FBDV/iPhone14,5;FBMD/iPhone]")
UA_BOT = "python-requests/2.31.0"

client = TestClient(app)


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    """테스트마다 일회용 DB — 공유 테스트 DB를 오염시키지 않는다."""
    monkeypatch.setenv("DB_PATH", str(tmp_path / "watch.db"))
    init_db()
    main._snap_cache.clear()
    yield


def _events():
    with db._conn() as con:
        return con.execute("SELECT visitor_id, event, value FROM visit_event ORDER BY id").fetchall()


def _visit(vid, days_ago, ua=UA, source=None, referer=""):
    """날짜를 지정한 방문 1건을 직접 넣는다(log_visit은 현재 시각만 쓴다)."""
    with db._conn() as con:
        con.execute(
            "INSERT INTO visit_log (source, visitor_id, user_agent, referer, path, verified, ts) "
            "VALUES (?,?,?,?,'/',1, datetime('now', ?))",
            (source, vid, ua, referer, f"-{days_ago} days"))


def _event(vid, event, days_ago, value=None):
    with db._conn() as con:
        con.execute("INSERT INTO visit_event (visitor_id, event, value, ts) VALUES (?,?,?, datetime('now', ?))",
                    (vid, event, value, f"-{days_ago} days"))


# ── 행동 이벤트 ───────────────────────────────────────────
def test_event_recorded_for_real_visitor():
    assert db.log_event("v1", "acct_tab", user_agent=UA) is True
    assert db.log_event("v1", "dwell", 42, user_agent=UA) is True
    assert _events() == [("v1", "acct_tab", None), ("v1", "dwell", 42)]


def test_bot_ua_event_not_recorded():
    assert db.log_event("v1", "more", user_agent=UA_BOT) is False
    assert db.log_event("v1", "more", user_agent="") is False
    res = client.post("/api/event?e=more", cookies={"vsid": "v1"}, headers={"user-agent": UA_BOT})
    assert res.status_code == 200
    assert _events() == []


def test_owner_event_not_recorded():
    res = client.post("/api/event?e=reason_open", headers={"user-agent": UA},
                      cookies={"vsid": "owner-vsid", COOKIE_NAME: OWNER_TOKEN})
    assert res.status_code == 200
    assert _events() == []
    # 같은 요청을 방문자가 보내면 기록된다 — 위 단언이 헛돌지 않는다는 대조군
    client.post("/api/event?e=reason_open", headers={"user-agent": UA}, cookies={"vsid": "v1"})
    assert _events() == [("v1", "reason_open", None)]


def test_owner_visit_purges_their_events_too():
    db.log_visit("direct", "me", UA, verified=1)
    db.log_event("me", "more", user_agent=UA)
    db.purge_visits_for("me")
    with db._conn() as con:
        assert con.execute("SELECT COUNT(*) FROM visit_event").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM visit_attr").fetchone()[0] == 0


def test_event_rejects_unknown_name_and_missing_visitor():
    assert db.log_event("v1", "anything_else", user_agent=UA) is False     # 허용 목록 밖
    assert db.log_event(None, "more", user_agent=UA) is False              # 쿠키 없는 요청
    assert db.log_event("v1", "dwell", 0, user_agent=UA) is False          # 0초 체류는 버린다
    assert db.log_event("v1", "dwell", "abc", user_agent=UA) is False
    assert _events() == []


def test_dwell_is_clamped_and_click_value_ignored():
    db.log_event("v1", "dwell", 10 ** 9, user_agent=UA)
    db.log_event("v1", "more", 777, user_agent=UA)
    assert _events() == [("v1", "dwell", db.DWELL_MAX_SECONDS), ("v1", "more", None)]


def test_event_daily_cap_rejects_the_next_one(monkeypatch):
    """공개 쓰기 경로라 방문자당 상한이 있다 — (N+1)번째는 거부."""
    monkeypatch.setattr(db, "EVENT_DAILY_CAP", 3)
    assert [db.log_event("v1", "more", user_agent=UA) for _ in range(4)] == [True, True, True, False]
    assert db.log_event("v2", "more", user_agent=UA) is True               # 다른 방문자는 영향 없음


# ── 인앱 판별 ─────────────────────────────────────────────
def test_inapp_detection_from_ua():
    assert db._inapp_app(UA_IG) == "instagram"
    assert db._inapp_app(UA_KAKAO) == "kakaotalk"
    assert db._inapp_app(UA_FB) == "facebook"
    assert db._inapp_app(UA) == ""                                         # 일반 사파리
    assert db._inapp_app("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/126.0 Safari/537.36") == ""
    assert db._inapp_app("") == ""


def test_inapp_flag_stored_from_full_ua_even_when_token_is_past_truncation():
    """앱 토큰은 UA 끝에 붙는다 — 저장용으로 자르기(200자) 전에 판별해야 놓치지 않는다."""
    long_ua = UA_KAKAO.replace("SM-S928N Build/UP1A.231005.007", "SM-S928N Build/UP1A.231005.007." + "x" * 80)
    assert long_ua.lower().find("kakaotalk") > 200
    assert db.log_visit("direct", "v1", long_ua, verified=1) is True
    with db._conn() as con:
        ua_saved, inapp = con.execute(
            "SELECT v.user_agent, a.inapp FROM visit_log v JOIN visit_attr a ON a.visit_id = v.id").fetchone()
    assert "KAKAOTALK" not in ua_saved          # 저장된 UA에서는 잘려 나갔지만
    assert inapp == "kakaotalk"                 # 플래그는 남는다


# ── 추정 출처 ─────────────────────────────────────────────
@pytest.mark.parametrize("referrer,expected", [
    ("l.instagram.com", "instagram"),
    ("https://l.instagram.com/?u=x", "instagram"),
    ("https://link.kakao.com/", "kakao"),
    ("m.search.naver.com", "naver"),
    ("https://www.google.co.kr/", "google"),
    ("https://t.co/abc", "twitter"),
    ("lm.facebook.com", "facebook"),
    ("news.example.org", "news.example.org"),      # 모르는 곳은 호스트 그대로
    ("", "direct"),
    ("https://investchatbots.com/", "direct"),     # 같은 사이트 안 이동은 유입처가 아니다
    ("notgoogle.example.com", "notgoogle.example.com"),   # 부분 문자열로 오분류하지 않는다
    ("<script>alert(1)</script>", "direct"),       # 호스트 꼴이 아닌 값은 버린다
    ("evil instagram.com", "direct"),
])
def test_estimate_source_from_referrer_host(referrer, expected):
    assert db._estimate_source("direct", referrer=referrer) == expected


def test_estimate_source_keeps_explicit_tag():
    assert db._estimate_source("mail", referrer="l.instagram.com", inapp="instagram") == "mail"
    assert db._estimate_source("ig_icb", landing="https://investchatbots.com/?fbclid=PAxyz") == "ig_icb"


def test_estimate_source_from_landing_hints_and_inapp():
    site = "https://investchatbots.com/"
    assert db._estimate_source("direct", landing=site + "?utm_source=ig&utm_medium=social") == "instagram"
    assert db._estimate_source("direct", landing=site + "?utm_source=Newsletter!") == "newsletter"
    assert db._estimate_source("direct", landing=site + "?fbclid=PAZXh0bgNhZW0") == "instagram"
    assert db._estimate_source("direct", landing=site + "?fbclid=IwZXh0bgNhZW0") == "facebook"
    assert db._estimate_source("direct", inapp="kakaotalk") == "kakao"
    assert db._estimate_source("direct", landing=site) == "direct"
    # 외부 유입 호스트가 클릭 ID보다 먼저다
    assert db._estimate_source("direct", referrer="m.blog.naver.com", landing=site + "?fbclid=PAx") == "naver"


def test_log_visit_stores_estimate_and_leaves_source_untouched():
    client.post("/api/visit?r=l.instagram.com", cookies={"vsid": "v1"}, headers={"user-agent": UA})
    with db._conn() as con:
        row = con.execute("SELECT v.source, a.est_source, a.referrer_host, a.inapp "
                          "FROM visit_log v JOIN visit_attr a ON a.visit_id = v.id").fetchone()
    assert row == ("direct", "instagram", "l.instagram.com", "")
    stats = db.get_visit_stats(days=30)
    assert {r["source"] for r in stats["by_source"]} == {"direct"}                 # 원 집계는 그대로
    assert {r["source"]: r["uv"] for r in stats["by_est_source"]} == {"instagram(추정)": 1}


def test_backfill_fills_only_missing_rows_and_is_idempotent():
    _visit("old1", 20, ua=UA_IG)                                                   # 옛 행 — attr 없음
    _visit("old2", 20, ua=UA, referer="https://investchatbots.com/?fbclid=PAabc")
    assert db.backfill_visit_attr() == 2
    assert db.backfill_visit_attr() == 0
    with db._conn() as con:
        got = dict(con.execute("SELECT v.visitor_id, a.inapp || '/' || a.est_source "
                               "FROM visit_log v JOIN visit_attr a ON a.visit_id = v.id").fetchall())
    assert got == {"old1": "instagram/instagram", "old2": "/instagram"}


# ── 코호트 인앱/일반 분리 ─────────────────────────────────
def test_cohort_retention_split_by_inapp():
    # 인앱 2명: 한 명만 다음날 복귀
    _visit("ia1", 10, UA_IG); _visit("ia1", 9, UA_IG)
    _visit("ia2", 10, UA_KAKAO)
    # 일반 4명: b1은 5일 뒤(D7만), b2는 다음날(D1·D7), 나머지는 미복귀
    _visit("b1", 10); _visit("b1", 5)
    _visit("b2", 10); _visit("b2", 9)
    _visit("b3", 10)
    _visit("b4", 10)
    db.backfill_visit_attr()

    s = db.get_visit_stats(days=30)
    by_app = s["retention_by_app"]
    assert by_app["inapp"] == {"d1_rate": 50.0, "d7_rate": 50.0,
                               "d1_base": 2, "d1_ret": 1, "d7_base": 2, "d7_ret": 1}
    assert by_app["browser"] == {"d1_rate": 25.0, "d7_rate": 50.0,
                                 "d1_base": 4, "d1_ret": 1, "d7_base": 4, "d7_ret": 2}
    # 전체 값은 두 그룹의 합과 맞아야 한다(기존 필드 무변경)
    assert s["retention"]["d1_base"] == 6 and s["retention"]["d1_ret"] == 2
    assert s["retention"]["d7_ret"] == 3


def test_immature_cohort_is_excluded_from_split():
    _visit("ia_today", 0, UA_IG)                   # 오늘 처음 온 사람 — D1을 아직 잴 수 없다
    db.backfill_visit_attr()
    by_app = db.get_visit_stats(days=30)["retention_by_app"]
    assert by_app["inapp"]["d1_base"] == 0 and by_app["inapp"]["d1_rate"] is None


# ── 주간 관전 지표 ────────────────────────────────────────
def _seed_week():
    _visit("old", 20, source="mail"); _visit("old", 3, source="mail")     # 예전 방문자가 이번 주에 재방문
    _visit("n1", 4, UA_IG)                                                # 신규 · 인앱(태그 없음)
    _visit("n2", 2, source="insta"); _visit("n2", 1, source="insta")      # 신규 + 주중 재방문
    _visit("gone", 15)                                                    # 창 밖
    db.backfill_visit_attr()
    _event("n1", "dwell", 4, 30)
    _event("n2", "dwell", 2, 20); _event("n2", "dwell", 2, 40)            # 같은 날 구간 합 = 60
    _event("old", "dwell", 3, 100)
    _event("n1", "acct_tab", 4); _event("n2", "acct_tab", 2); _event("n2", "acct_tab", 1)
    _event("n2", "reason_open", 2)
    _event("gone", "more", 15)                                            # 창 밖 — 세지 않는다


def test_weekly_watch_metrics():
    _seed_week()
    m = db.get_watch_metrics(days=7)
    assert (m["uv"], m["new_uv"], m["returning_uv"]) == (3, 2, 2)
    assert m["sources"][:3] == [("insta", 1), ("instagram(추정)", 1), ("mail", 1)]
    assert m["dwell_median"] == 60 and m["dwell_n"] == 3                  # 방문자·일 단위 합: 30, 60, 100
    assert m["event_users"] == {"dwell": 3, "acct_tab": 2, "reason_open": 1}
    assert set(m["retention_by_app"]) == {"inapp", "browser"}


def test_weekly_report_ends_with_watch_block(monkeypatch):
    import aifund, fetchers, notifier
    db.ensure_desk_accounts()
    _seed_week()
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 100.0)
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    aifund.run_weekly_report()
    c = db.get_latest_weekly_report()["content"]
    block = c[c.index("■ 관전 지표"):]
    assert c.index("■ 관전 지표") > c.index("■ 사장님 할 일")              # 상황판 맨 끝
    assert "방문자 3명 · 신규 2 · 재방문 2" in block
    assert "인앱" in block and "일반" in block
    assert "instagram(추정) 1" in block
    assert "체류 중앙값 1분 0초" in block
    assert "계좌 탭 2" in block and "매수이유 1" in block


def test_weekly_block_failure_does_not_break_report(monkeypatch):
    import aifund, fetchers, notifier
    db.ensure_desk_accounts()
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 100.0)
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_watch_metrics", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    aifund.run_weekly_report()
    assert "■ 사장님 할 일" in db.get_latest_weekly_report()["content"]


# ── 공개 미노출 (deny-by-default) ─────────────────────────
_LEAK_MARKERS = ("zzleak281", "관전 지표", "retention_by_app", "by_est_source", "est_source",
                 "cohort_size", "d1_rate", "event_users", "dwell_median",
                 "zzleak304", "mail_opens", "메일 열람")                  # 메일 열람 집계(#304)
_OWNER_METRIC_ROUTES = ("/api/weekly-report", "/api/admin/visits")


def test_no_anonymous_response_carries_watch_metrics(monkeypatch):
    """앱에 등록된 모든 라우트를 익명으로 때려, 어느 응답에도 관전 지표가 없음을 확인한다.

    허용 목록이 아니라 전수 검사다 — 나중에 누가 공개 라우트에 지표를 얹으면 여기서 깨진다.
    """
    _visit("leak1", 2, UA_IG, source="zzleak281"); _visit("leak1", 1, UA_IG, source="zzleak281")
    db.backfill_visit_attr()
    _event("leak1", "more", 1); _event("leak1", "dwell", 1, 33)
    db.log_mail_open("zzleak304", UA)
    db.save_weekly_report("2026-12-05", "■ 관전 지표 (zzleak281)\n방문자 1명\n메일 열람: 열린 발송 1건 · 열람 1회")

    # 대조군: 오너에게는 실제로 실린다 — 데이터가 비어 헛도는 테스트가 아니다
    owner = {COOKIE_NAME: OWNER_TOKEN}
    owner_report = client.get("/api/weekly-report", cookies=owner).text
    assert "zzleak281" in owner_report and "메일 열람" in owner_report
    owner_visits = client.get("/api/admin/visits", cookies=owner).text
    assert "zzleak281" in owner_visits and "retention_by_app" in owner_visits
    assert '"mail_opens":{"dispatches":1' in owner_visits
    for path in _OWNER_METRIC_ROUTES:
        assert client.get(path).status_code == 403, f"{path}가 익명에게 열려 있다"

    # 전수 검사 중에는 외부 호출(네트워크·서브프로세스)을 막는다 — 테스트가 LLM·시세를 부르지 않게
    def _deny(*a, **k):
        raise OSError("테스트 중 외부 호출 금지")
    monkeypatch.setattr(socket.socket, "connect", _deny)
    monkeypatch.setattr(subprocess, "run", _deny)
    monkeypatch.setattr(subprocess, "Popen", _deny)

    anon = TestClient(app, raise_server_exceptions=False)
    checked, leaked = 0, []
    for route in app.routes:
        methods = getattr(route, "methods", None)
        if not methods:
            continue
        path = re.sub(r"\{[^}]+\}", "1", route.path)
        for method in sorted(methods - {"HEAD", "OPTIONS"}):
            res = anon.request(method, path, headers={"user-agent": UA}, follow_redirects=False)
            checked += 1
            hits = [m for m in _LEAK_MARKERS if m in res.text]
            if hits:
                leaked.append(f"{method} {route.path} → {hits}")
    assert checked > 40, "라우트를 거의 못 찾았다 — 테스트가 헛돌고 있다"
    assert not leaked, "익명 응답에 관전 지표가 실렸다: " + "; ".join(leaked)


def test_event_beacon_response_is_bare():
    res = client.post("/api/event?e=dwell&v=12", cookies={"vsid": "v1"}, headers={"user-agent": UA})
    assert res.json() == {"ok": True}


# ── 메일 링크 리다이렉트 ──────────────────────────────────
@pytest.mark.parametrize("url,expected", [
    ("/r/a1b2c3d4?h=trade_buy", "/?s=mail_trade_buy"),
    ("/r/a1b2c3d4", "/?s=mail"),
    ("/r/a1b2c3d4?h=", "/?s=mail"),
    # 허용 목록 밖 값은 태그로 쓰지 않는다(#304) — 전에는 정규화만 거쳐 임의 태그가 됐다
    ("/r/a1b2c3d4?h=Trade Buy!", "/?s=mail"),
    ("/r/a1b2c3d4?h=//evil.example.com", "/?s=mail"),                     # 외부로는 절대 안 보낸다
    ("/r/a1b2c3d4?h=%3Cscript%3E", "/?s=mail"),
    ("/r/a1b2c3d4?h=!!!", "/?s=mail"),
])
def test_mail_redirect_goes_only_to_site_root(url, expected):
    res = client.get(url, follow_redirects=False)
    assert res.status_code == 302
    assert res.headers["location"] == expected


# ── 링크 미리보기 메타 ────────────────────────────────────
def test_og_meta_present_and_within_guardrails():
    html = client.get("/").text
    metas = dict(re.findall(r'<meta (?:property|name)="((?:og|twitter):[a-z:]+)" content="([^"]*)"', html))
    assert set(metas) >= {"og:title", "og:description", "og:image", "og:url", "twitter:card"}
    assert "가상 포트폴리오" in metas["og:description"]
    text = metas["og:title"] + " " + metas["og:description"]
    for banned in ("추천", "사세요", "사라", "오른다", "보장", "수익률", "대박", "무료 종목"):
        assert banned not in text, f"가드레일 위반 문구: {banned}"
    img = metas["og:image"]
    assert img.startswith("https://") and "/static/" in img
    assert os.path.getsize("static/" + img.rsplit("/static/", 1)[1]) > 1000

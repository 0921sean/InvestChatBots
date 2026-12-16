"""메일 유통 계측(#304) — 링크 훅 태그 · 열람 픽셀 · 오너 전용 집계.

여기서 잠그는 성질:
- 메일 링크의 훅 유형은 허용 목록에 있을 때만 출처 태그가 된다. 목록 밖 값은 `mail`로만 잡히고 목적지는 언제나 사이트 루트다.
- 주소를 만드는 쪽(`mail_links`)과 받는 라우트가 같은 규약을 쓴다 — 만든 주소를 그대로 불러 확인한다.
- 열람은 발송 ID당 한 행이다. 다시 열리면 횟수와 마지막 시각만 바뀐다.
- 픽셀 응답은 언제나 같은 이미지다 — 기록 여부·집계가 실리지 않는다. 집계는 오너 전용 응답에만 있다
  (익명 전수 검사는 `test_watch_metrics.py`의 공개 미노출 테스트가 같이 본다).
"""
import io
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

import db
import mail_links
from mail_links import MAIL_HOOKS, SITE, mail_link, open_pixel_url

import main
from main import app, COOKIE_NAME, OWNER_TOKEN

pytestmark = pytest.mark.usefixtures("throwaway_db")

UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
# 메일 서비스의 이미지 중계 서버 — 받는 사람이 메일을 열 때 대신 받아 간다. 봇으로 걸러지면 그 메일 서비스의 열람이 통째로 빠진다
UA_MAIL_PROXY = "Mozilla/5.0 (Windows NT 5.1; rv:11.0) Gecko Firefox/11.0 (via ggpht.com GoogleImageProxy)"
UA_BOT = "python-requests/2.31.0"

client = TestClient(app)


def _opens():
    with db._conn() as con:
        return con.execute("SELECT dispatch_id, opens FROM mail_open ORDER BY dispatch_id").fetchall()


def _open_at(dispatch_id, days_ago, opens=1):
    """처음 열린 날을 지정한 열람 행을 직접 넣는다(log_mail_open은 현재 시각만 쓴다)."""
    with db._conn() as con:
        con.execute("INSERT INTO mail_open (dispatch_id, opens, ts, last_ts) "
                    "VALUES (?, ?, datetime('now', ?), datetime('now', ?))",
                    (dispatch_id, opens, f"-{days_ago} days", f"-{days_ago} days"))


def _path(url):
    """만든 주소에서 사이트 부분을 떼고 라우트에 보낼 경로만."""
    parts = urlsplit(url)
    return parts.path + ("?" + parts.query if parts.query else "")


# ── 링크·픽셀 주소 생성 ───────────────────────────────────
def test_mail_link_carries_dispatch_id_and_hook():
    assert mail_link("a1b2c3d4", "trade_buy") == SITE + "/r/a1b2c3d4?h=trade_buy"
    assert mail_link("a1b2c3d4") == SITE + "/r/a1b2c3d4"
    assert mail_link("a1b2c3d4", "trade_buy", base="http://127.0.0.1:8001") == "http://127.0.0.1:8001/r/a1b2c3d4?h=trade_buy"


@pytest.mark.parametrize("hook", ["", "unknown_hook", "TRADE_BUY", "trade_buy&s=x", "//evil.example.com", None])
def test_mail_link_drops_hook_outside_allowlist(hook):
    assert mail_link("a1b2c3d4", hook) == SITE + "/r/a1b2c3d4"


@pytest.mark.parametrize("bad_id", ["", None, 123, "has space", "a/b", "a.b", "../x", "<script>", "가나다", "x" * 65])
def test_bad_dispatch_id_gives_plain_link_and_no_pixel(bad_id):
    """발송 ID가 형식에 안 맞아도 링크는 동작해야 한다 — 추적 없는 메일 링크로 물러나고 픽셀은 넣지 않는다."""
    assert mail_link(bad_id, "trade_buy") == SITE + "/?s=mail"
    assert open_pixel_url(bad_id) == ""


def test_open_pixel_url_shape():
    assert open_pixel_url("a1b2c3d4") == SITE + "/o/a1b2c3d4.gif"
    assert open_pixel_url("A-1_b" + "x" * 59) == SITE + "/o/A-1_b" + "x" * 59 + ".gif"        # 64자까지
    assert open_pixel_url("a1b2c3d4", base="http://127.0.0.1:8001") == "http://127.0.0.1:8001/o/a1b2c3d4.gif"


@pytest.mark.parametrize("hook", MAIL_HOOKS)
def test_every_allowed_hook_survives_source_normalization(hook):
    """리다이렉트가 보낸 태그를 방문 비콘이 그대로 저장해야 한다 — 정규화(허용 문자·32자)에 깎이는 이름은 목록에 못 둔다."""
    assert db._normalize_source("mail_" + hook) == "mail_" + hook


def test_mail_links_module_needs_only_the_standard_library():
    """메일 생성 쪽이 앱(DB·서버)을 끌어오지 않고 이 모듈만 불러 쓸 수 있어야 한다."""
    import ast
    with open(mail_links.__file__, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    imported = {n.names[0].name if isinstance(n, ast.Import) else n.module
                for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))}
    assert imported <= {"re"}


# ── 링크 → 리다이렉트 ─────────────────────────────────────
@pytest.mark.parametrize("hook", MAIL_HOOKS)
def test_generated_link_redirects_to_hook_tag(hook):
    res = client.get(_path(mail_link("a1b2c3d4", hook)), follow_redirects=False)
    assert res.status_code == 302
    assert res.headers["location"] == "/?s=mail_" + hook


def test_generated_link_without_hook_redirects_to_plain_mail():
    res = client.get(_path(mail_link("a1b2c3d4")), follow_redirects=False)
    assert (res.status_code, res.headers["location"]) == (302, "/?s=mail")


@pytest.mark.parametrize("query", [
    "?h=unknown_hook",
    "?h=TRADE_BUY",                      # 대소문자까지 정확히 맞아야 한다
    "?h=trade_buy%20",
    "?h=trade_buy_extra",
    "?h=mail_trade_buy",
    "?h=trade_buy,trade_sell",
    "?h=https://evil.example.com",
    "?h=%0d%0aSet-Cookie:x=1",
])
def test_redirect_falls_back_to_plain_mail_outside_allowlist(query):
    res = client.get("/r/a1b2c3d4" + query, follow_redirects=False)
    assert (res.status_code, res.headers["location"]) == (302, "/?s=mail")
    assert "set-cookie" not in res.headers


def test_redirect_does_not_record_an_open():
    """링크를 누른 것과 메일을 연 것은 따로 센다 — 누름은 방문 출처 태그로만 남는다."""
    client.get("/r/a1b2c3d4?h=trade_buy", headers={"user-agent": UA}, follow_redirects=False)
    assert _opens() == []


# ── 열람 픽셀 응답 ────────────────────────────────────────
def test_pixel_is_a_1x1_transparent_gif():
    from PIL import Image
    res = client.get("/o/a1b2c3d4.gif", headers={"user-agent": UA})
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/gif"
    assert "no-store" in res.headers["cache-control"]          # 메일 앱·엣지가 캐시하면 열람이 서버에 오지 않는다
    assert res.content == main._PIXEL_GIF and len(res.content) < 100
    img = Image.open(io.BytesIO(res.content))
    assert (img.format, img.size) == ("GIF", (1, 1))
    assert img.convert("RGBA").getpixel((0, 0))[3] == 0        # 완전 투명


def test_generated_pixel_url_hits_the_route_and_records():
    """메일 쪽이 추적을 켰을 때 나가는 픽셀 주소가 받는 라우트와 맞물리는지 — 만든 주소를 그대로 부른다."""
    res = client.get(_path(open_pixel_url("a1b2c3d4")), headers={"user-agent": UA})
    assert res.status_code == 200 and res.content == main._PIXEL_GIF
    assert _opens() == [("a1b2c3d4", 1)]


@pytest.mark.parametrize("path", [
    "/o/a1b2c3d4",                       # .gif 없이
    "/o/a1b2c3d4.png",
    "/o/a/b.gif",
    "/o/.gif",
])
def test_other_shapes_are_not_the_pixel_route(path):
    assert client.get(path, headers={"user-agent": UA}).status_code == 404
    assert _opens() == []


def test_pixel_response_is_the_same_whether_recorded_or_not(monkeypatch):
    """응답으로는 기록됐는지·몇 번째인지 알 수 없어야 한다 — 형식 위반·봇·오너·상한 초과·기록 실패 전부 같은 응답."""
    def _shape(res):
        return res.status_code, res.content, res.headers["content-type"], res.headers["cache-control"]

    first = _shape(client.get("/o/a1b2c3d4.gif", headers={"user-agent": UA}))
    assert first[0] == 200
    assert _shape(client.get("/o/a1b2c3d4.gif", headers={"user-agent": UA})) == first             # 두 번째 열람
    assert _shape(client.get("/o/bad.id.gif", headers={"user-agent": UA})) == first               # 형식 위반
    assert _shape(client.get("/o/" + "x" * 65 + ".gif", headers={"user-agent": UA})) == first
    assert _shape(client.get("/o/b0b0b0b0.gif", headers={"user-agent": UA_BOT})) == first         # 봇
    assert _shape(client.get("/o/c0c0c0c0.gif", headers={"user-agent": UA},
                             cookies={COOKIE_NAME: OWNER_TOKEN})) == first                        # 오너
    monkeypatch.setattr(db, "MAIL_OPEN_DAILY_NEW_CAP", 1)
    assert _shape(client.get("/o/d0d0d0d0.gif", headers={"user-agent": UA})) == first             # 상한 초과
    monkeypatch.setattr(db, "log_mail_open", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    assert _shape(client.get("/o/e0e0e0e0.gif", headers={"user-agent": UA})) == first             # 기록 실패
    assert _opens() == [("a1b2c3d4", 2)]


# ── 열람 기록 ─────────────────────────────────────────────
def test_open_recorded_with_dispatch_id_and_time():
    assert db.log_mail_open("a1b2c3d4", UA) is True
    with db._conn() as con:
        row = con.execute("SELECT dispatch_id, opens, ts = last_ts, "
                          "ABS(strftime('%s','now') - strftime('%s', ts)) < 60 FROM mail_open").fetchone()
    assert row == ("a1b2c3d4", 1, 1, 1)


def test_repeat_open_keeps_one_row_and_first_time():
    """같은 발송 ID가 다시 열리면 행은 그대로 하나 — 횟수와 마지막 시각만 바뀌고 처음 열린 시각은 남는다."""
    _open_at("a1b2c3d4", days_ago=2)
    assert db.log_mail_open("a1b2c3d4", UA) is True
    assert db.log_mail_open("a1b2c3d4", UA_MAIL_PROXY) is True
    with db._conn() as con:
        rows = con.execute("SELECT dispatch_id, opens, "
                           "julianday('now') - julianday(ts) > 1.9, "            # 처음 열린 시각은 이틀 전 그대로
                           "julianday('now') - julianday(last_ts) < 0.01 "       # 마지막 시각은 방금
                           "FROM mail_open").fetchall()
    assert rows == [("a1b2c3d4", 3, 1, 1)]


def test_different_dispatch_ids_are_separate_rows():
    db.log_mail_open("a1b2c3d4", UA)
    db.log_mail_open("e5f6a7b8", UA)
    db.log_mail_open("a1b2c3d4", UA)
    assert _opens() == [("a1b2c3d4", 2), ("e5f6a7b8", 1)]


@pytest.mark.parametrize("bad_id", ["", None, "has space", "a/b", "a.b", "<script>", "'; DROP TABLE mail_open;--", "x" * 65])
def test_bad_dispatch_id_not_recorded(bad_id):
    assert db.log_mail_open(bad_id, UA) is False
    assert _opens() == []


def test_bot_ua_open_not_recorded_but_mail_proxy_is():
    assert db.log_mail_open("a1b2c3d4", UA_BOT) is False
    assert db.log_mail_open("a1b2c3d4", "") is False
    assert db.log_mail_open("a1b2c3d4", "Mozilla/5.0") is False       # 플랫폼 정보 없는 깡통 UA — 방문 기록과 같은 규칙
    assert _opens() == []
    assert db.log_mail_open("a1b2c3d4", UA_MAIL_PROXY) is True
    assert _opens() == [("a1b2c3d4", 1)]


def test_owner_open_not_recorded():
    client.get("/o/a1b2c3d4.gif", headers={"user-agent": UA}, cookies={COOKIE_NAME: OWNER_TOKEN})
    assert _opens() == []
    # 같은 요청을 방문자가 보내면 기록된다 — 위 단언이 헛돌지 않는다는 대조군
    client.get("/o/a1b2c3d4.gif", headers={"user-agent": UA})
    assert _opens() == [("a1b2c3d4", 1)]


def test_new_dispatch_id_daily_cap_rejects_the_next_one(monkeypatch):
    """공개 쓰기 경로라 하루에 새로 생기는 행 수에 상한이 있다 — (N+1)번째 새 ID는 거부, 이미 있는 ID의 재열람은 계속 센다."""
    monkeypatch.setattr(db, "MAIL_OPEN_DAILY_NEW_CAP", 3)
    assert [db.log_mail_open(f"id{i}", UA) for i in range(4)] == [True, True, True, False]
    assert db.log_mail_open("id0", UA) is True
    assert _opens() == [("id0", 2), ("id1", 1), ("id2", 1)]


def test_daily_cap_counts_only_the_last_day(monkeypatch):
    monkeypatch.setattr(db, "MAIL_OPEN_DAILY_NEW_CAP", 2)
    _open_at("old1", days_ago=3); _open_at("old2", days_ago=2)        # 어제보다 전에 생긴 행은 상한에 안 든다
    assert [db.log_mail_open(f"new{i}", UA) for i in range(3)] == [True, True, False]


# ── 오너 전용 집계 ────────────────────────────────────────
def _seed_opens():
    _open_at("today1", 0)                                             # 오늘 — 방문 통계에는 들고 주간 블록(어제까지)에는 안 든다
    _open_at("d1a", 1, opens=3); _open_at("d1b", 1)
    _open_at("d5", 5, opens=2)
    _open_at("gone", 40)                                              # 창 밖


def test_mail_open_stats_by_first_open_day():
    _seed_opens()
    s = db.get_mail_open_stats(days=30)
    assert (s["dispatches"], s["opens"]) == (4, 7)
    assert [(r["dispatches"], r["opens"]) for r in s["by_day"]] == [(1, 1), (2, 4), (1, 2)]      # 최신순
    assert s["by_day"][0]["day"] > s["by_day"][1]["day"] > s["by_day"][2]["day"]
    assert db.get_mail_open_stats(days=30) == s                                                   # 읽기는 상태를 안 바꾼다


def test_mail_open_stats_empty():
    assert db.get_mail_open_stats(days=30) == {"dispatches": 0, "opens": 0, "by_day": []}


def test_weekly_metrics_count_opens_through_yesterday():
    _seed_opens()
    assert db.get_watch_metrics(days=7)["mail_opens"] == {"dispatches": 3, "opens": 6}
    with db._conn() as con:
        con.execute("DELETE FROM mail_open")
    assert db.get_watch_metrics(days=7)["mail_opens"] == {"dispatches": 0, "opens": 0}


def test_weekly_block_has_mail_open_line():
    import aifund
    assert "메일 열람: 기록 없음" in aifund._watch_block()
    _seed_opens()
    assert "메일 열람: 열린 발송 3건 · 열람 6회" in aifund._watch_block()


def test_admin_visits_carries_mail_opens_for_owner_only():
    _seed_opens()
    assert client.get("/api/admin/visits").status_code == 403
    body = client.get("/api/admin/visits?days=30", cookies={COOKIE_NAME: OWNER_TOKEN}).json()
    assert (body["mail_opens"]["dispatches"], body["mail_opens"]["opens"]) == (4, 7)
    assert set(body) >= {"verified", "all"}                           # 기존 필드는 그대로
    assert "today1" not in str(body)                                  # 발송 ID 자체는 싣지 않는다 — 건수만

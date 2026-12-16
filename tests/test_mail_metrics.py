"""메일 유통 계측(#304) — 링크 훅 태그.

여기서 잠그는 성질:
- 메일 링크의 훅 유형은 허용 목록에 있을 때만 출처 태그가 된다. 목록 밖 값은 `mail`로만 잡히고 목적지는 언제나 사이트 루트다.
- 주소를 만드는 쪽(`mail_links`)과 받는 라우트가 같은 규약을 쓴다 — 만든 주소를 그대로 불러 확인한다.
"""
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

import db
import mail_links
from mail_links import MAIL_HOOKS, SITE, mail_link, open_pixel_url

from main import app

pytestmark = pytest.mark.usefixtures("throwaway_db")

client = TestClient(app)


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

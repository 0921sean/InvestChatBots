import os
import pytest
from unittest.mock import patch
from db import init_db, get_messages_since
from orchestrator import handle_user_message

TEST_DB = "test_orch.db"

@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setenv("DB_PATH", TEST_DB)
    # test_e2e가 main을 import하며 load_dotenv() 부작용으로 ROOT_IS_FUND가 실릴 수 있음 —
    # 이 테스트는 committee 모드(desk=None) 가정이므로 명시 제거(실행 순서 무관하게).
    monkeypatch.delenv("ROOT_IS_FUND", raising=False)
    init_db()
    yield
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)


def test_handle_user_message_saves_user_and_ai_messages():
    # 사용자 1 + 요약 1 + 에이전트 4명 = 6개
    with patch("orchestrator.call_agent", return_value="Agent reply."):
        handle_user_message("반도체 어때?")
    msgs = get_messages_since(0)
    agent_names = [m["agent_name"] for m in msgs]
    assert "User" in agent_names
    assert agent_names.count("User") == 1
    ai_msgs = [m for m in msgs if m["agent_name"] != "User"]
    assert len(ai_msgs) >= 4  # 요약 1 + 에이전트 4명


# ── v1 자동 손절(#285) — 손절선은 비공개 모듈 값. 테스트는 시험용 선을 주입한다 ──
def _stop_setup(monkeypatch, line, price):
    import db, fetchers, orchestrator
    db.buy_shared_position("테스트", "TST", 100.0, 1_000_000, "테스트 매수", "US")
    monkeypatch.setattr(orchestrator, "STOP_LOSS_PCT", line)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda code: price)
    monkeypatch.setattr(orchestrator, "notify", lambda *a, **k: None)
    fb = []
    monkeypatch.setattr(orchestrator, "_run_stoploss_feedback", lambda symbol: fb.append(symbol))
    return fb


def test_v1_stop_loss_follows_injected_line(monkeypatch):
    import db, orchestrator
    fb = _stop_setup(monkeypatch, -0.30, 71.0)                 # 선 위 → 보유
    orchestrator.evaluate_positions(market="US")
    assert len(db.get_open_positions(market="US")) == 1 and fb == []
    assert any("손절 라인(-30%) 도달 종목 없음" in m["content"] for m in get_messages_since(0))
    monkeypatch.setattr("fetchers.fetch_stock_price", lambda code: 70.0)   # 선 도달 → 손절
    orchestrator.evaluate_positions(market="US")
    assert db.get_open_positions(market="US") == [] and fb == ["테스트"]
    import sqlite3
    with sqlite3.connect(TEST_DB) as con:
        reason = con.execute("SELECT exit_reasoning FROM virtual_positions WHERE code='TST'").fetchone()[0]
    assert reason.startswith("자동 손절 (-30% 도달)")


def test_v1_stop_loss_absent_is_failsafe(monkeypatch):
    # 비공개 모듈이 없으면 손절선이 없다 — 얼마나 빠져도 자동 매도 없음, 문구에 수치 없음
    import db, orchestrator
    fb = _stop_setup(monkeypatch, None, 1.0)
    orchestrator.evaluate_positions(market="US")
    assert len(db.get_open_positions(market="US")) == 1 and fb == []
    msgs = [m["content"] for m in get_messages_since(0)]
    assert any(m.endswith("손절 라인 도달 종목 없음") for m in msgs)
    assert orchestrator._stop_label() == ""

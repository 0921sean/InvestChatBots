"""규칙봇 가상 계좌 누적 수익률(#272) — 실현 + 평가, 시드 대비."""
import pytest


@pytest.fixture
def main_mod(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "ret.db"))
    db.init_db()
    import main
    return main


def test_rule_account_return_realized_plus_unrealized(main_mod):
    acct = {"initial_balance": 10_000_000, "total_pnl": -500_000,
            "positions": [{"status": "open", "unrealized_pnl": 200_000}, {"status": "closed", "unrealized_pnl": 999}]}
    assert main_mod._rule_account_return(acct) == -3.0


def test_rule_account_return_none_without_seed(main_mod):
    assert main_mod._rule_account_return({"initial_balance": 0}) is None

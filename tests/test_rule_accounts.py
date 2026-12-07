"""규칙봇 가상 계좌 공개 플래그(#269) — 꺼짐이면 공개 응답 불변, 켜지면 계좌 노출 + 사유 가림."""
import json

import pytest

SECRET_BUY = "[실험] 조건A -12.3%, 조건B 9.9배 — 내부 규칙 원문"
SECRET_SELL = "[실험] 내부 청산 규칙 원문"


@pytest.fixture
def env(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "rule.db"))
    db.init_db()                                   # main import 가 cycle_state 를 읽는다 — 스키마 먼저
    import main
    monkeypatch.delenv("PUBLIC_EXPERIMENTAL_BOTS", raising=False)
    monkeypatch.delenv("MOAT_BOT_ENABLED", raising=False)
    monkeypatch.setattr(main, "_ensure_prices", lambda positions: None)   # 시세 조회(네트워크) 차단
    monkeypatch.setattr(main, "_price_cache", {})
    db.init_db(); db.ensure_desk_accounts(); db.ensure_reversal_account(); db.ensure_moat_account()
    db.buy_shared_position("공개종목", "PUB", 100.0, 1_000_000, "테스트", "US", account="대형주")
    return db, main


def _add_rule_rows(db):
    pid, _ = db.buy_shared_position("EXPA", "EXPA", 10.0, 500_000, SECRET_BUY, "US", account="반전봇")
    db.sell_shared_position(pid, 11.0, SECRET_SELL)
    db.buy_shared_position("EXPB", "EXPB", 20.0, 500_000, SECRET_BUY, "US", account="반전봇")
    db.buy_shared_position("MOA", "MOA", 30.0, 300_000, "분할매수 1/3 — 규칙 기반 가상 매수", "US", account="해자봇")


def _dump(main):
    return json.dumps({"positions": main.api_positions(), "fund": main.api_fund()},
                      ensure_ascii=False, sort_keys=True, default=str)


def test_flag_off_public_output_unchanged(env):
    db, main = env
    before = _dump(main)
    _add_rule_rows(db)
    assert len(db.get_all_positions(10, account="반전봇")) == 2      # 빈 데이터에서 헛도는 것 방지
    assert len(db.get_all_positions(10, account="해자봇")) == 1
    after = _dump(main)
    assert after == before                                           # 규칙봇 행이 있어도 공개 응답은 그대로
    assert "반전봇" not in after and "해자봇" not in after
    assert db.public_rule_accounts() == ()


def test_flag_on_lists_reversal_account_with_masked_reasons(env, monkeypatch):
    db, main = env
    _add_rule_rows(db)
    monkeypatch.setenv("PUBLIC_EXPERIMENTAL_BOTS", "true")
    fund = main.api_fund()
    assert list(fund["accounts"]) == ["대형주", "발굴주", "반전봇"]      # 해자봇은 자기 플래그가 꺼져 있다
    acct = fund["accounts"]["반전봇"]
    assert acct["initial_balance"] == db.REVERSAL_SEED
    assert {p["code"] for p in acct["positions"]} == {"EXPA", "EXPB"}
    assert "반전봇" in [m["name"] for m in fund["roster"]]
    rows = [p for p in main.api_positions() if p["account"] == "반전봇"]
    assert len(rows) == 2
    out = json.dumps([fund, main.api_positions()], ensure_ascii=False, default=str)
    assert "조건A" not in out and "내부" not in out                    # 원문은 공개 응답 어디에도 없다
    assert {p["reasoning"] for p in rows} == {"규칙 기반 가상 매수"}
    assert [p["exit_reasoning"] for p in rows if p["status"] == "closed"] == ["규칙 기반 가상 매도"]
    assert "해자봇" not in out


def test_mask_keeps_full_text_for_admin(env, monkeypatch):
    db, main = env
    _add_rule_rows(db)
    monkeypatch.setenv("PUBLIC_EXPERIMENTAL_BOTS", "true")
    main.api_fund(); main.api_positions()
    stored = db.get_all_positions(10, account="반전봇")              # DB(관리자 경로의 원천)는 원문 그대로
    assert {p["reasoning"] for p in stored} == {SECRET_BUY}
    assert SECRET_SELL in [p["exit_reasoning"] for p in stored]


def test_moat_flag_lists_moat_account_only(env, monkeypatch):
    db, main = env
    _add_rule_rows(db)
    monkeypatch.setenv("MOAT_BOT_ENABLED", "true")
    fund = main.api_fund()
    assert list(fund["accounts"]) == ["대형주", "발굴주", "해자봇"]
    assert fund["accounts"]["해자봇"]["initial_balance"] == db.ACCT_SEED["반전봇"]   # 같은 시드
    assert fund["accounts"]["해자봇"]["positions"][0]["reasoning"].startswith("분할매수 1/3")
    accounts = {p["account"] for p in main.api_positions()}
    assert "해자봇" in accounts and "반전봇" not in accounts


def test_rule_account_panel_keeps_all_open_rows(env, monkeypatch):
    # 분할매수 계좌는 열린 행이 30개를 넘는다 — 데스크처럼 최근 30행으로 자르면 보유가 잘린다
    db, main = env
    for i in range(35):
        db.buy_shared_position("MOA", "MOA", 30.0 + i, 100_000, "분할매수", "US", account="해자봇")
    monkeypatch.setenv("MOAT_BOT_ENABLED", "true")
    assert len(main.api_fund()["accounts"]["해자봇"]["positions"]) == 35


def test_pick_ranking_ignores_rule_accounts(env, monkeypatch):
    db, main = env
    off = main.api_fund()["roster"]
    _add_rule_rows(db)
    monkeypatch.setenv("PUBLIC_EXPERIMENTAL_BOTS", "true")
    on = [m for m in main.api_fund()["roster"] if m["name"] != "반전봇"]
    assert on == off


def test_member_return_covers_full_history_not_only_listed_rows(env):
    """봇별 수익률은 계좌 전체 이력으로 계산한다(#276) — 화면 표시용 최근 30건 밖의 매매도 포함."""
    db, main = env
    pid, _ = db.buy_shared_position("옛픽", "OLD", 100.0, 1_000_000, "발굴주 매수 (W)", "US", account="발굴주")
    db.sell_shared_position(pid, 150.0, "익절")                       # W의 유일한 픽: +50%
    for i in range(31):                                              # 그 뒤로 31건 — 옛 픽이 표시 목록 밖으로 밀린다
        db.buy_shared_position(f"새픽{i}", f"N{i}", 10.0, 10_000, "발굴주 매수 (S)", "US", account="발굴주")
    fund = main.api_fund()
    assert len(fund["accounts"]["발굴주"]["positions"]) == 30         # 표시 목록은 그대로 30건
    by = {m["bot"]: m["ret"] for m in fund["roster"]}
    from aifund import pub_letter
    assert by[pub_letter("W")] == 50.0                               # 30건 밖으로 밀린 청산 건이 수익률에 남아 있다

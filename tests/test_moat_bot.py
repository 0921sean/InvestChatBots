"""해자봇(#269) — 배관 테스트. 규칙은 가짜 모듈로 대체(실제 규칙·시세 API 는 건드리지 않는다)."""
import json
import types

import pytest

CAP = 10_000_000


def _fake_rules(log_path):
    """테스트용 가짜 규칙 — 실제 규칙과 무관한 값. 종목 AAA·BBB, 각 3회, 1회 100만."""
    def plan(state, px, prev, cash, cap, freeze=()):
        if "AAA" not in px:
            return None
        out = []
        for s in ("AAA", "BBB"):
            step = (state.get(s) or {"steps": 0})["steps"] + 1
            if s in px and s not in freeze and step <= 3:
                out.append({"symbol": s, "price": px[s], "amount": 1_000_000, "step": step, "of": 3})
        return out
    return types.SimpleNamespace(
        SYMBOLS=["AAA", "BBB"], SCHEDULE={"hour": 1, "minute": 2},
        SEED_LOG=str(log_path), SEED_KIND="fake_buy",
        step_amount=lambda sym, cap: 1_000_000, steps_total=lambda sym: 3, plan=plan)


@pytest.fixture
def bot(tmp_path, monkeypatch):
    import db, moat_bot
    log = tmp_path / "log.jsonl"
    lines = [
        {"ts": "2026-01-05T21:15:00.123456+00:00", "kind": "fake_buy", "symbol": "AAA", "px": 50.0, "step": 1},
        {"ts": "2026-01-05T21:15:00.223456+00:00", "kind": "other", "symbol": "ZZZ", "px": 1.0, "step": 1},
        {"ts": "2026-01-07T21:15:00.123456+00:00", "kind": "fake_buy", "symbol": "AAA", "px": 40.0, "step": 2},
        {"ts": "2026-01-06T21:15:00.123456+00:00", "kind": "fake_buy", "symbol": "BBB", "px": 20.0, "step": 1},
    ]
    log.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json fake_buy\n", encoding="utf-8")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "moat.db"))
    monkeypatch.setenv("MOAT_BOT_ENABLED", "true")
    monkeypatch.delenv("MOAT_FREEZE", raising=False)
    monkeypatch.setattr(moat_bot, "_rules", _fake_rules(log))
    db.init_db()
    return db, moat_bot


def _stub_closes(monkeypatch, moat_bot, session, px):
    monkeypatch.setattr(moat_bot, "_closes",
                        lambda symbols: (dict(px), {s: v for s, v in px.items()}, session))


def test_inactive_without_flag_or_rules(bot, monkeypatch):
    db, moat_bot = bot
    monkeypatch.setenv("MOAT_BOT_ENABLED", "false")
    assert moat_bot.seed_history() == 0 and moat_bot.daily_run() == 0
    monkeypatch.setenv("MOAT_BOT_ENABLED", "true")
    monkeypatch.setattr(moat_bot, "_rules", None)            # 비공개 모듈 없음(CI·공개 클론)
    assert not moat_bot.enabled()
    assert moat_bot.seed_history() == 0 and moat_bot.daily_run() == 0
    jobs = []
    moat_bot.register_jobs(types.SimpleNamespace(add_job=lambda *a, **k: jobs.append(k)))
    assert jobs == [] and db.get_all_positions(5, account="해자봇") == []


def test_seed_recreates_history_and_is_idempotent(bot):
    db, moat_bot = bot
    assert moat_bot.seed_history() == 3
    rows = sorted(db.get_all_positions(50, account="해자봇"), key=lambda p: p["opened_at"])
    assert [(p["code"], p["entry_price"], p["opened_at"]) for p in rows] == [
        ("AAA", 50.0, "2026-01-05 21:15:00"),                # 원래 날짜·가격, 시간순
        ("BBB", 20.0, "2026-01-06 21:15:00"),
        ("AAA", 40.0, "2026-01-07 21:15:00")]
    assert [p["reasoning"] for p in rows] == ["분할매수 1/3 — 규칙 기반 가상 매수"] * 2 + \
                                             ["분할매수 2/3 — 규칙 기반 가상 매수"]
    pf = db.get_shared_portfolio("해자봇")
    assert pf["balance"] == CAP - 3_000_000 and pf["invested"] == 3_000_000   # 반전봇과 같은 시드 기준
    assert db.ACCT_SEED["해자봇"] == db.ACCT_SEED["반전봇"] == CAP
    # 두 번째·세 번째 호출은 아무것도 안 한다
    assert moat_bot.seed_history() == 0 and moat_bot.seed_history() == 0
    assert len(db.get_all_positions(50, account="해자봇")) == 3
    assert db.get_shared_portfolio("해자봇")["balance"] == CAP - 3_000_000


def test_seed_skipped_when_account_already_has_positions(bot):
    db, moat_bot = bot
    db.ensure_moat_account()
    db.buy_shared_position("AAA", "AAA", 10.0, 100_000, "기존", "US", account="해자봇")
    assert moat_bot.seed_history() == 0
    assert len(db.get_all_positions(50, account="해자봇")) == 1


def test_unreadable_log_holds_daily_job(bot, monkeypatch):
    db, moat_bot = bot
    moat_bot._rules.SEED_LOG = "/nonexistent/none.jsonl"
    _stub_closes(monkeypatch, moat_bot, "2026-01-08", {"AAA": 30.0, "BBB": 15.0})
    assert moat_bot.seed_history() is None
    assert moat_bot.daily_run() == 0                         # 이력 없이 새로 시작해 버리지 않는다
    assert db.get_all_positions(5, account="해자봇") == []


def test_daily_run_buys_once_per_session(bot, monkeypatch):
    db, moat_bot = bot
    _stub_closes(monkeypatch, moat_bot, "2026-01-08", {"AAA": 30.0, "BBB": 15.0})
    assert moat_bot.daily_run() == 2                         # 이관 3건 뒤 그날 매수 2건
    rows = db.get_all_positions(50, account="해자봇")
    assert len(rows) == 5
    new = [p for p in rows if p["opened_at"].startswith("2026-01-08")]
    assert sorted((p["code"], p["entry_price"], p["reasoning"][:8]) for p in new) == [
        ("AAA", 30.0, "분할매수 3/3"), ("BBB", 15.0, "분할매수 2/3")]
    assert moat_bot.daily_run() == 0                         # 같은 거래일 재실행(주말·휴장) = 무매수
    assert len(db.get_all_positions(50, account="해자봇")) == 5
    _stub_closes(monkeypatch, moat_bot, "2026-01-09", {"AAA": 29.0, "BBB": 14.0})
    assert moat_bot.daily_run() == 1                         # 다음 거래일: AAA 는 다 찼고 BBB 만


def test_daily_run_holds_when_prices_missing_and_respects_freeze(bot, monkeypatch):
    db, moat_bot = bot
    moat_bot.seed_history()
    _stub_closes(monkeypatch, moat_bot, "2026-01-08", {"BBB": 15.0})          # 기준 시세 없음 → 보류
    assert moat_bot.daily_run() == 0
    assert db.get_ops_state("moat_last_session") == "2026-01-07"              # 보류한 날은 처리로 치지 않는다
    monkeypatch.setenv("MOAT_FREEZE", "BBB")
    _stub_closes(monkeypatch, moat_bot, "2026-01-08", {"AAA": 30.0, "BBB": 15.0})
    assert moat_bot.daily_run() == 1
    assert {p["code"] for p in db.get_all_positions(50, account="해자봇")
            if p["opened_at"].startswith("2026-01-08")} == {"AAA"}


def test_closes_uses_stubbed_candles_only(bot, monkeypatch):
    db, moat_bot = bot
    import toss
    data = {"AAA": [{"date": "2026-01-06", "close": 9.0}, {"date": "2026-01-07", "close": 10.0},
                    {"date": "2026-01-08", "close": 11.0}], "BBB": []}
    monkeypatch.setattr(toss, "get_daily_candles", lambda sym, count=30: data[sym])
    assert moat_bot._closes(["AAA", "BBB"]) == ({"AAA": 11.0}, {"AAA": 10.0}, "2026-01-08")


def test_register_jobs_seeds_and_adds_one_job(bot):
    db, moat_bot = bot
    jobs = []
    moat_bot.register_jobs(types.SimpleNamespace(add_job=lambda fn, trig, **k: jobs.append((fn, k["id"]))))
    assert jobs == [(moat_bot.daily_run, "moat_daily")]
    assert len(db.get_all_positions(50, account="해자봇")) == 3

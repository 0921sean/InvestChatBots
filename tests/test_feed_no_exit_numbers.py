"""공개 출력의 청산 기준 수치 비노출(#289).

공개로 나가는 것: 관전 피드 내레이션 · 포지션 매수/매도 사유(계좌 패널·API) · 봇에게 주는 프롬프트(봇의 답이 피드로 나간다).
오너 전용 출력(매매 알림·주간 상황판)은 대상이 아니다 — 거기서는 선 값을 그대로 본다.

수치는 비공개 모듈에 있으므로(#285) 실제와 무관한 '눈에 띄는' 시험용 선을 주입하고,
그 값이 어떤 표기로도 공개 출력에 없음을 확인한다. 선에 닿은 순간의 문장에는 퍼센트가 아예 없어야 한다
(그 순간의 수익률이 곧 선의 근삿값이다). 평소 홀드 문장의 현재 수익률은 계좌 패널에 이미 공개된 사실이라 남는다."""
import re

import pytest

import aifund

RULE = {"stop": -11.37, "half_at": 37.61, "floor": 4.83}
DISASTER = -33.19
V1_STOP = -0.2719


def _leak_re(*pcts):
    """선 값이 퍼센트로 찍힌 모든 표기 — 소수 그대로·한 자리·정수 반올림, 부호·공백 무관."""
    forms = set()
    for v in pcts:
        forms |= {f"{abs(v):g}", f"{abs(v):.1f}", f"{abs(v):.0f}"}
    alt = "|".join(sorted((re.escape(f) for f in forms), key=len, reverse=True))
    return re.compile(rf"(?<![\d.])(?:{alt})\s?(?:%|퍼센트|프로)")


LEAK = _leak_re(*RULE.values(), DISASTER, V1_STOP * 100)


def _leaks(texts):
    return [t for t in texts if LEAK.search(t or "")]


def test_leak_detector_catches_every_notation():
    # 탐지기 자체 점검 — 예전 문구의 표기들을 전부 잡고, 무관한 수익률은 건드리지 않는다
    for bad in ("−11.37% 손절", "손절선(-11.4%)", "+38% 절반 익절", "+4.83%를 바닥 삼아", "재해선 -33%", "손절 라인(-27%)", "5 % 사수"):
        assert LEAK.search(bad), bad
    for ok in ("+10.0% — 룰 범위 안, 홀드", "매출 +115%", "-41.4%", "15%"):
        assert not LEAK.search(ok), ok


# ── 타이밍 담당: 보유 점검·청산 멘트·매도 사유 ─────────────────────
def _execute_setup(monkeypatch, pos, last_close):
    import backtest
    import db
    out = {"feed": [], "reasons": [], "owner": []}
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "LARGECAP_EXIT_RULE", RULE)
    monkeypatch.setattr(aifund, "_narrate", lambda bot, c, model="rule": out["feed"].append(c))
    monkeypatch.setattr(aifund, "_notify_trade", lambda *a, reason="", **k: out["owner"].append(reason))
    monkeypatch.setattr(aifund, "_spy_uptrend", lambda: True)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(db, "get_watchlist", lambda status="watching": [])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [pos])
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {pos["code"]: {"close": [1, last_close]}})
    monkeypatch.setattr(db, "sell_shared_position",
                        lambda pid, price, exit_reasoning="": (out["reasons"].append(exit_reasoning), (0, None))[1])
    monkeypatch.setattr(db, "sell_partial",
                        lambda pid, frac, price, rz="": (out["reasons"].append(rz), (0, None))[1])
    return out


@pytest.mark.parametrize("half_exited, close, said, triggered, owner_sees", [
    (0, 80.0, "손절 기준", True, "stop"),          # 손절선 아래
    (0, 150.0, "익절 기준", True, "floor"),        # 익절선 위 → 절반 익절
    (0, 110.0, "홀드", False, None),              # 범위 안
    (1, 101.0, "잔량 정리", True, "floor"),        # 절반 후 바닥선 아래
    (1, 120.0, "잔량 홀드", False, None),          # 절반 후 바닥선 위
], ids=["stop", "half-take", "hold", "floor-exit", "half-hold"])
def test_timing_holdings_check_never_states_exit_lines(monkeypatch, half_exited, close, said, triggered, owner_sees):
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": half_exited}
    out = _execute_setup(monkeypatch, pos, close)
    aifund.run_largecap_execute()
    assert _leaks(out["feed"] + out["reasons"]) == []
    header = next(t for t in out["feed"] if t.startswith("보유 점검"))
    assert not re.search(r"\d", header)                      # 룰 소개는 정성 표현만
    line = next(t for t in out["feed"][out["feed"].index(header) + 1:] if "AAPL" in t)   # 그 종목의 점검 결과 한 줄
    assert said in line                                      # 무슨 일이 있었는지는 그대로 읽힌다
    assert bool(out["reasons"]) == triggered
    if triggered:
        assert "%" not in line                               # 선에 닿은 순간의 수익률 = 선의 근삿값
        assert not re.search(r"\d|%", "".join(out["reasons"]))
        assert aifund._pct_label(RULE[owner_sees]) in out["owner"][0]   # 오너 알림은 선 값을 그대로 받는다
    else:
        assert "%" in line                                   # 평소 홀드는 현재 수익률(공개된 사실)을 말한다


def test_breakout_entry_reason_never_states_exit_lines(monkeypatch):
    # 돌파 진입 사유 — 결재 사유이자 체결 후 공개되는 매수 사유. 청산 선을 덧붙이지 않는다
    import backtest
    import db
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 0}
    _execute_setup(monkeypatch, pos, 110.0)
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: ["NEWB"])
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {
        "AAPL": {"close": [1, 110.0]}, "NEWB": {"close": [1, 2, 3], "dates": ["d1", "d2", "d3"]}})
    monkeypatch.setattr(aifund, "q_entry_signal", lambda closes, up: "M" if len(closes) == 3 else None)
    monkeypatch.setattr(aifund, "_desk_can_open", lambda acct, n: True)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(db, "count_daily_counter", lambda k, d: 0)
    monkeypatch.setattr(db, "incr_daily_counter", lambda k, d: 1)
    logged, got = [], {}
    monkeypatch.setattr(aifund, "log_decision", lambda *a, **k: logged.append(a[5]))
    monkeypatch.setattr(aifund, "_submit_buy_approval", lambda *a, **k: got.update(k) or True)
    assert aifund.run_largecap_execute()["bought"] == ["NEWB"]
    assert "청산도 룰이 지킵니다" in got["reason"]            # 맥락은 남는다
    for text in (got["reason"], *logged):
        assert not re.search(r"\d|%", text)


# ── 발굴주 재해선 재검토: 피드 라벨·프롬프트·매도 사유 ───────────────
def test_disaster_review_never_states_the_line(tmp_path, monkeypatch):
    import db
    import fetchers
    import notifier
    monkeypatch.setenv("DB_PATH", str(tmp_path / "d.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("TESTCO", "TESTCO", 10.0, 2_000_000, "발굴주 매수 (S)", "US", account="발굴주")
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "HOLDINGS_WATCH_MODE", False)
    monkeypatch.setattr(aifund, "_disaster_alerted", set())
    monkeypatch.setattr(aifund, "DISCOVERY_DISASTER_PCT", DISASTER)
    feed, prompts, owner = [], [], []
    monkeypatch.setattr(aifund, "_narrate", lambda bot, c, model="rule": feed.append(c))
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("재무패킷", ""))
    monkeypatch.setattr(fetchers, "fetch_ticker_news", lambda c, **k: [])
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 6.0)            # 매수가 대비 −40%
    verdict = {"v": "관망"}

    def fake_analyze(code, name, tk, bot, market="US", brief=None):
        prompts.append(brief[0])
        return verdict["v"], f"[결정] {verdict['v']} | 수주잔고 견조"
    monkeypatch.setattr(aifund, "analyze_stock", fake_analyze)
    monkeypatch.setattr(notifier, "notify", lambda title, body, **k: owner.append(body))

    assert aifund.run_discovery_review("US")["sells"] == []
    assert "재해선 재검토" in prompts[0] and "-40.0%" in prompts[0]      # 봇은 사실(현재 수익률)만 받는다
    assert _leaks(prompts) == []                                          # 선 값은 받지 않는다 — 되뇔 수 없다
    line = next(t for t in feed if "재해선 재검토" in t)
    assert not re.search(r"\d|%", line)
    assert f"재해선 {DISASTER:.0f}%" in owner[0]                           # 오너 알림은 그대로

    verdict["v"] = "매도"
    assert aifund.run_discovery_review("US")["sells"] == ["TESTCO"]
    import sqlite3
    with sqlite3.connect(str(tmp_path / "d.db")) as con:
        reason = con.execute("SELECT exit_reasoning FROM virtual_positions WHERE code='TESTCO'").fetchone()[0]
    assert "재해선 재검토" in reason and not re.search(r"\d|%", reason)
    assert _leaks(feed + prompts) == []


# ── 은퇴 경로(v1 committee·트레이딩 데스크·지수 계좌) ───────────────────
# 스케줄에서는 빠졌지만 코드는 남아 있고 오너가 수동으로 돌릴 수 있다 — 돌면 같은 공개 피드·사유로 나간다.
def _v1_setup(tmp_path, monkeypatch):
    import db
    import orchestrator
    monkeypatch.setenv("DB_PATH", str(tmp_path / "v1.db"))
    monkeypatch.delenv("ROOT_IS_FUND", raising=False)
    db.init_db()
    monkeypatch.setattr(orchestrator, "STOP_LOSS_PCT", V1_STOP)
    monkeypatch.setattr(orchestrator, "notify", lambda *a, **k: None)
    return db, orchestrator


def test_v1_stop_check_never_states_the_line(tmp_path, monkeypatch):
    import sqlite3
    import fetchers
    db, orchestrator = _v1_setup(tmp_path, monkeypatch)
    db.buy_shared_position("테스트", "TST", 100.0, 1_000_000, "테스트 매수", "US")
    fb = []
    monkeypatch.setattr(orchestrator, "_run_stoploss_feedback", lambda symbol: fb.append(symbol))
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda code: 90.0)      # 선 위 → "도달 종목 없음"
    orchestrator.evaluate_positions(market="US")
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda code: 60.0)      # 선 아래 → 자동 손절
    orchestrator.evaluate_positions(market="US")
    assert fb == ["테스트"]
    feed = [m["content"] for m in db.get_messages_since(0)]
    assert any(t.endswith("손절 라인 도달 종목 없음") for t in feed)
    with sqlite3.connect(str(tmp_path / "v1.db")) as con:
        reason = con.execute("SELECT exit_reasoning FROM virtual_positions WHERE code='TST'").fetchone()[0]
    assert reason.startswith("자동 손절 (손절 기준 도달)")
    assert _leaks(feed + [reason]) == []


def test_v1_stop_feedback_round_never_states_the_line(tmp_path, monkeypatch):
    db, orchestrator = _v1_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(orchestrator, "is_claude_token_exhausted", lambda: False)
    monkeypatch.setattr(orchestrator, "_get_or_refresh_market_summary", lambda: ("시황", None))
    monkeypatch.setattr(orchestrator, "get_speak_order", lambda *a: ["드가자"])
    monkeypatch.setattr(orchestrator, "_build_system", lambda name: "sys")
    prompts = []
    monkeypatch.setattr(orchestrator, "call_agent",
                        lambda name, system, prompt, **k: (prompts.append(prompt), "기준을 더 엄격히 보겠습니다")[1])
    orchestrator._run_stoploss_feedback("테스트")
    feed = [m["content"] for m in db.get_messages_since(0)]
    assert prompts and "테스트이 손절됐습니다" in prompts[0]                 # 봇의 답도 피드로 나간다 — 선 값을 주지 않는다
    assert any(t.startswith("📋 테스트 손절 후 피드백 라운드") for t in feed)
    assert _leaks(feed + prompts) == []


def test_trading_desk_exit_reasons_carry_no_thresholds():
    # 규칙엔진 청산 사유는 "봇: 사유"로 매도 사유·피드에 그대로 나간다 — 하드스톱 선·목표 배수·지표 이름 없이
    import trading_strategies as ts
    flat, deep = [100.0] * 40, ts.HARD_STOP_PCT - 5
    reasons = [ts.momentum_manage(flat, 50, 100, 95, False, deep)[1],                       # 하드스톱(모멘텀)
               ts.should_exit("legacy", flat, deep)[1],                                     # 하드스톱(공통)
               ts.momentum_manage(flat, 500, 100, 95, False, 5.0)[1],                       # 목표 도달 → 절반 익절
               ts.should_exit(ts.MOMENTUM, flat, 5.0, price=500, stop=95, entry=100)[1]]    # 목표 도달 → 익절
    assert all(reasons)
    for r in reasons:
        assert not re.search(r"\d|%", r), r


def test_trading_desk_trend_exit_reason_names_no_indicator(monkeypatch):
    import trading_strategies as ts
    monkeypatch.setattr(ts, "macd_series", lambda c: ([1.0, -0.5], [0.0, 0.0]))            # 마지막 봉 데드크로스
    flat = [100.0] * 40
    for reason in (ts.should_exit(ts.MOMENTUM, flat, pnl_pct=1.0)[1],
                   ts.momentum_manage(flat, 100, 100, None, False, 1.0)[1]):
        assert reason == "추세 이탈"


def test_index_account_exit_reason_names_no_line(monkeypatch):
    # 지수 계좌 청산 사유(공개 계좌 패널) — 어느 선이 기준인지는 적지 않는다
    import backtest
    import db
    held = [{"id": 3, "code": "QQQ", "symbol": "QQQ"}]
    reasons = []
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "Q_INDEX_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: held)
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {c: {"close": [100.0] * 200} for c in codes})
    monkeypatch.setattr(aifund, "q_index_exit", lambda closes, side: side == "long")
    monkeypatch.setattr(aifund, "q_index_signal", lambda closes: None)
    monkeypatch.setattr(db, "sell_shared_position",
                        lambda pid, price, exit_reasoning="": (reasons.append(exit_reasoning), (0, None))[1])
    assert aifund.run_q_index_desk()["sold"] == ["QQQ"]
    assert reasons == ["Q지수 long 청산(추세 반전)"]

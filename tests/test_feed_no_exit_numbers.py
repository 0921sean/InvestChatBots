"""공개 출력의 청산 기준 수치 비노출(#289).

공개로 나가는 것: 관전 피드 내레이션 · 포지션 매수/매도 사유(계좌 패널·API) · 봇에게 주는 프롬프트(봇의 답이 피드로 나간다).
오너 전용 출력(매매 알림·주간 상황판)은 대상이 아니다 — 거기서는 선 값을 그대로 본다.

수치는 비공개 모듈에 있으므로(#285) 실제와 무관한 '눈에 띄는' 시험용 선을 주입하고,
그 값이 어떤 표기로도 공개 출력에 없음을 확인한다. 선에 닿은 순간의 문장에는 퍼센트가 아예 없어야 한다
(그 순간의 수익률이 곧 선의 근삿값이다). 평소 홀드 문장의 현재 수익률은 계좌 패널에 이미 공개된 사실이라 남는다.

과거 기록(#293): 위 변경 전에 쌓인 피드·사유는 DB에 옛 문구 그대로 있다. DB는 건드리지 않고 공개 응답으로
나가는 순간에만 가린다(public_mask) — '과거 기록' 묶음이 옛 문구를 DB에 심고 공개 응답을 확인한다.

2차(#297): 진입 지표 기준(이동평균 기간·밴드·고저 범위 구간·배수) · 사이징 · 하루 상한 — 파일 뒤쪽 '2차' 묶음.
같은 방식으로 시험값을 주입해 지금 문구와 과거 기록의 공개 응답을 본다."""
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
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)          # 회사명 조회(네트워크) 차단(#302)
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


# ── 과거 기록: 공개 응답에서만 가린다(#293) ──────────────────────────
# #289 이전 코드가 찍은 문구는 DB에 그대로 남아 있다. DB는 건드리지 않고, 공개 API로 나가는 순간에만
# 옛 문구를 지금 코드의 문구로 바꾼다(public_mask). 아래 옛 문구 틀은 그때 코드 그대로다 — 수치 자리만 변수.
def _labels(rule):
    return tuple(aifund._pct_label(rule[k]) for k in ("stop", "half_at", "floor"))


def _old_timing_feed(tk, pnl, rule):
    """타이밍 담당의 옛 보유 점검 문구(관전 피드)."""
    s, h, f = _labels(rule)
    return {"header": f"보유 점검 — 룰은 심플합니다: {s} 손절, {h} 절반 익절, 그 뒤엔 {f} 사수.",
            "stop": f"🔴 {tk} 손절선 터치({pnl:+.1f}%) — 룰대로 끊습니다. 미련 없이.",
            "half-take": f"🟢 {tk} {h} 도달({pnl:+.1f}%) — 절반 익절, 나머지는 {f}를 바닥 삼아 달리게 둡니다.",
            "hold": f"{tk} {pnl:+.1f}% — 룰 범위 안, 홀드.",
            "floor-exit": f"🔴 {tk} 절반 익절 후 {f} 바닥({pnl:+.1f}%) — 잔량 정리. 이익은 지켰습니다.",
            "half-hold": f"{tk} 절반 익절 상태 {pnl:+.1f}% — {f} 위, 잔량 홀드."}


def _old_timing_reason(rule):
    """대형주 계좌의 옛 매도 사유."""
    s, h, f = _labels(rule)
    return {"stop": f"룰 손절 ({s})", "half-take": f"룰 절반 익절 ({h})",
            "floor-exit": f"룰 트레일 청산 (절반 익절 후 {f} 바닥)"}


_OLD_BREAKOUT = ("차트가 오랜 저항을 뚫고 신고가로 올라섰습니다(정배열 추세 확인). 돌파 직후가 추세의 "
                 "초입인 경우가 많아 룰대로 진입합니다 — 청산도 룰이 지킵니다({s} 손절·{h} 절반 익절).")


@pytest.mark.parametrize("half_exited, close, kind", [
    (0, 80.0, "stop"), (0, 150.0, "half-take"), (0, 110.0, "hold"), (1, 101.0, "floor-exit"), (1, 120.0, "half-hold"),
], ids=["stop", "half-take", "hold", "floor-exit", "half-hold"])
def test_past_timing_records_read_like_todays(monkeypatch, half_exited, close, kind):
    # 옛 문구를 가린 결과 = 지금 코드가 같은 상황에서 찍는 문구(글자 단위). 과거 기록과 새 기록이 같은 말로 읽힌다
    import public_mask
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": half_exited}
    out = _execute_setup(monkeypatch, pos, close)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    aifund.run_largecap_execute()
    header = next(t for t in out["feed"] if t.startswith("보유 점검"))
    line = next(t for t in out["feed"][out["feed"].index(header) + 1:] if "AAPL" in t)
    old = _old_timing_feed(aifund._tk("AAPL"), (close / 100.0 - 1) * 100, RULE)
    assert _leaks([old["header"]]) and public_mask.mask_exit_numbers(old["header"]) == header
    assert public_mask.mask_exit_numbers(old[kind]) == line
    old_reason = _old_timing_reason(RULE).get(kind)
    assert [public_mask.mask_exit_numbers(r) for r in [old_reason] if r] == out["reasons"]


def test_past_records_of_other_paths_read_like_todays():
    import public_mask
    import trading_strategies as ts
    v1 = f"{V1_STOP * 100:.0f}%"
    flat, deep = [100.0] * 40, ts.HARD_STOP_PCT - 5
    hard = f"{ts.HARD_STOP_PCT:.0f}% 하드스톱 ({deep:.1f}%)"
    s, h, _ = _labels(RULE)
    cases = [
        # 발굴주 재해선 재검토 — 피드 라벨 · 매도 사유(그때 수익률이 붙어 있었다)
        ("🚨 TESTCO 재해선 재검토(매수가 대비 -41.4%) — 수주잔고 견조",
         "🚨 TESTCO 재해선 재검토(매수가 대비 큰 폭 하락) — 수주잔고 견조"),
        ("S 논지 훼손 청산 (재해선 -41.4% 재검토)", "S 논지 훼손 청산 (재해선 재검토)"),
        # 돌파 진입 사유 — 체결 후 공개되는 매수 사유의 꼬리
        ("봇 자율 매수 (Q) · " + _OLD_BREAKOUT.format(s=s, h=h),
         "봇 자율 매수 (Q) · " + _OLD_BREAKOUT.split("({s}")[0] + "."),
        # v1 손절 점검 — 시스템 메시지 · 매도 사유(손실률 줄은 지금 코드도 남긴다)
        (f"✅ 손절 라인({v1}) 도달 종목 없음", "✅ 손절 라인 도달 종목 없음"),
        (f"📋 테스트 손절({v1}) 후 피드백 라운드\n매수 당시 어떤 판단이 틀렸는지", "📋 테스트 손절 후 피드백 라운드\n매수 당시 어떤 판단이 틀렸는지"),
        (f"자동 손절 ({v1} 도달)\n진입가 100.00 → 현재가 68.70\n손실률: -31.3%",
         "자동 손절 (손절 기준 도달)\n진입가 100.00 → 현재가 68.70\n손실률: -31.3%"),
        # 규칙엔진 청산 사유 — 매도 사유("봇: 사유")와 피드 한 줄. 배수·지표 자리는 실제와 무관한 표기로 채운다
        (f"차트천재: {hard}", "차트천재: " + ts.momentum_manage(flat, 50, 100, 95, False, deep)[1]),
        (f"테스트 매도 — {hard}·손익 -413,000원", "테스트 매도 — 하드스톱·손익 -413,000원"),
        ("[부분청산 50%: 차트천재: 목표 9:9 절반 익절] ",
         "[부분청산 50%: 차트천재: " + ts.momentum_manage(flat, 500, 100, 95, False, 5.0)[1] + "] "),
        ("차트천재: 목표 9:9 익절", "차트천재: " + ts.should_exit(ts.MOMENTUM, flat, 5.0, price=500, stop=95, entry=100)[1]),
        ("차트천재: 추세 이탈(XX·YY99)", "차트천재: 추세 이탈"),
        # 지수 계좌 청산 사유
        ("Q지수 long 청산(99XX 반전)", "Q지수 long 청산(추세 반전)"),
    ]
    for old, new in cases:
        assert public_mask.mask_exit_numbers(old) == new
        assert public_mask.mask_exit_numbers(new) == new      # 지금 문구는 그대로 지나간다(두 번 가려도 같다)
        assert not LEAK.search(new)


def test_mask_leaves_ordinary_sentences_alone():
    # 옛 문구 틀이 아니면 손대지 않는다 — '청산 용어 + 퍼센트'를 통째로 거르면 멀쩡한 문장이 망가진다(#289에서 확인)
    import public_mask
    for text in ("실적 바닥을 다지는 구간 — 영업이익률 12%, 매출 +115%",
                 "AAPL (애플) +10.0% — 룰 범위 안, 홀드.",                    # 평소 수익률은 공개된 사실
                 "주가가 추세 이탈(거래량 동반 하락) 조짐이라 관망합니다.",
                 "목표 매출 2배 달성 여부를 봅니다.",
                 "저라면 -15% 밑에서는 다시 봅니다.",                         # 봇이 지어 쓴 수치는 잡지 않는다(실제 선 값은 봇에게 가지 않는다)
                 "손절(최근 저점)", "본전 회귀(잔량 청산)", "펀더 청산(P,W)", ""):
        assert public_mask.mask_exit_numbers(text) == text
    assert public_mask.mask_exit_numbers(None) is None
    assert public_mask.mask_rows([{"content": None}, {}], ("content", "summary")) == [{"content": None}, {}]


@pytest.fixture(params=["sample", "private"])
def lines(request):
    """(대형주 청산 룰, 발굴주 재해선, v1 손절선). 'private'은 운영 Mac에만 있는 비공개 모듈의 실제 선을
    실행 중에만 읽는다 — 값은 이 파일 어디에도 적지 않는다. 모듈이 없으면(CI·워크트리) 건너뛴다."""
    if request.param == "sample":
        return RULE, DISASTER, V1_STOP
    sp = pytest.importorskip("strategy_private")
    got = tuple(getattr(sp, k, None) for k in ("LARGECAP_EXIT_RULE", "DISCOVERY_DISASTER_PCT", "V1_STOP_LOSS_PCT"))
    if not got[0] or None in got:
        pytest.skip("비공개 모듈에 청산 기준이 없다")
    return got


def test_past_records_are_masked_in_public_responses_only(tmp_path, monkeypatch, lines):
    """옛 문구에 선 값을 넣어 DB에 심고 공개 응답을 본다 — 수치는 어디에도 없고, DB 원문은 그대로다."""
    import json
    import db
    import trading_strategies as ts
    from fastapi import Response
    rule, disaster, v1_stop = lines
    leak = _leak_re(*rule.values(), disaster, v1_stop * 100)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "past.db"))
    db.init_db()                                   # main import가 cycle_state를 읽는다 — 스키마 먼저
    import main
    monkeypatch.setattr(main, "_ensure_prices", lambda positions: None)   # 시세 조회(네트워크) 차단
    monkeypatch.setattr(main, "_price_cache", {})
    db.ensure_desk_accounts()
    s, h, f = _labels(rule)
    v1 = f"{v1_stop * 100:.0f}%"
    hard = f"{ts.HARD_STOP_PCT:.0f}% 하드스톱 (-26.3%)"

    # 관전 피드 — 타이밍 담당의 보유 점검 여섯 줄 + 재해선 재검토 라벨 / v1 피드 — 손절 점검·규칙엔진 한 줄
    for kind, pnl in (("header", 0), ("stop", -41.4), ("half-take", 52.6), ("hold", 21.7),
                      ("floor-exit", 1.3), ("half-hold", 21.7)):
        db.save_message(None, "Q", "rule", _old_timing_feed("AAPL", pnl, rule)[kind], desk="fund")
    db.save_message(None, "S", "sonnet", "🚨 TESTCO 재해선 재검토(매수가 대비 -44.4%) — 수주잔고 견조", desk="fund")
    rid = db.create_round("position-eval")
    db.save_message(rid, "System", None, f"✅ 손절 라인({v1}) 도달 종목 없음")
    db.save_message(rid, "System", None, f"📋 테스트 손절({v1}) 후 피드백 라운드\n매수 당시 어떤 판단이 틀렸는지")
    db.save_message(rid, "차트천재", "", f"테스트 매도 — {hard}·손익 -263,000원")

    # 포지션 사유 — 대형주(돌파 진입 사유·룰 손절·트레일·열린 포지션의 부분청산) · 발굴주 · v1 장기 · v1 트레이딩
    def closed(account, code, reasoning, exit_reasoning):
        pid, err = db.buy_shared_position(code, code, 100.0, 1_000_000, reasoning, "US", account=account)
        assert not err
        db.sell_shared_position(pid, 90.0, exit_reasoning)

    closed("대형주", "STOPX", "봇 자율 매수 (Q) · " + _OLD_BREAKOUT.format(s=s, h=h), f"룰 손절 ({s})")
    closed("대형주", "TRAIL", "봇 자율 매수 (P,W)", f"룰 트레일 청산 (절반 익절 후 {f} 바닥)")
    pid, _ = db.buy_shared_position("HALFX", "HALFX", 100.0, 1_000_000, "봇 자율 매수 (P)", "US", account="대형주")
    db.sell_partial(pid, 0.5, 150.0, f"룰 절반 익절 ({h})")
    closed("발굴주", "DISAS", "발굴주 매수 (S)", "S 논지 훼손 청산 (재해선 -44.4% 재검토)")
    closed("main", "VONEX", "테스트 매수", f"자동 손절 ({v1} 도달)\n진입가 100.00 → 현재가 68.70\n손실률: -31.3%")
    closed("sub", "HARDX", "테스트 매수", f"차트천재: {hard}")

    def stored():
        return ([m["content"] for m in db.get_messages_since(0, limit=500, desk="all")],
                [(p["reasoning"], p["exit_reasoning"]) for p in db.get_all_positions(100)])

    before = stored()
    assert sum(1 for t in before[0] if leak.search(t)) >= 6                      # 심은 원문에는 선 값이 있다 — 헛도는 검사 방지
    assert sum(1 for pair in before[1] if leak.search(" ".join(x or "" for x in pair))) >= 4

    out = {name: json.dumps(body, ensure_ascii=False, default=str) for name, body in {
        "fund feed": main.api_messages(Response(), since=0, limit=500, desk="fund"),
        "fund feed latest": main.api_messages_latest(Response(), n=500, desk="fund"),
        "v1 feed": main.api_messages(Response(), since=0, limit=500),
        "v1 feed latest": main.api_messages_latest(Response(), n=500),
        "positions": main.api_positions(),
        "portfolio": main.api_portfolio(),
        "fund": main.api_fund(),
    }.items()}
    for name, text in out.items():
        assert not leak.search(text), name                                       # 선 값은 어떤 표기로도 없다
        for touched in ("-41.4%", "+52.6%", "+1.3%", "-44.4%", "-26.3%"):         # 선에 닿은 순간의 수익률도 없다
            assert touched not in text, (name, touched)

    # 무슨 일이 있었는지는 지금 문구로 그대로 읽힌다 — 응답마다 심은 기록이 실제로 실려 있다
    expect = {
        "fund feed": ("손절 기준 아래면 끊고", "손절 기준 하회", "익절 기준 도달", "바닥선 하회", "바닥선 위, 잔량 홀드",
                      "+21.7% — 룰 범위 안, 홀드", "재해선 재검토(매수가 대비 큰 폭 하락)"),
        "v1 feed": ("손절 라인 도달 종목 없음", "손절 후 피드백 라운드", "하드스톱·손익"),
        "positions": ("청산도 룰이 지킵니다.", '"exit_reasoning": "룰 손절"', "룰 트레일 청산 (절반 익절 후 바닥선)",
                      "[부분청산 50%: 룰 절반 익절]", "(재해선 재검토)", "자동 손절 (손절 기준 도달)", "차트천재: 하드스톱"),
        "portfolio": ("자동 손절 (손절 기준 도달)", "차트천재: 하드스톱"),
        "fund": ("청산도 룰이 지킵니다.", '"exit_reasoning": "룰 손절"', "룰 트레일 청산 (절반 익절 후 바닥선)",
                 "[부분청산 50%: 룰 절반 익절]", "(재해선 재검토)"),
    }
    expect["fund feed latest"], expect["v1 feed latest"] = expect["fund feed"], expect["v1 feed"]
    for name, markers in expect.items():
        for marker in markers:
            assert marker in out[name], (name, marker)

    assert stored() == before                                                    # DB 원문은 한 글자도 바뀌지 않았다


# ════════════ 2차(#297): 진입 지표 기준 · 사이징 · 하루 상한 ════════════
# 같은 방식이다 — 실제와 무관한 '눈에 띄는' 시험값을 주입하고, 그 값이 어떤 표기로도 공개 출력에 없음을 본다.
# 타이밍 담당의 멘트는 모델이 '상태 한 줄 요약'을 받아 쓴다. 모델의 답은 여기서 확인할 수 없으므로
# 모델에게 가는 글(프롬프트)에 기준이 없음을 본다 — 받지 않은 것은 되뇔 수 없다(재해선 재검토와 같은 논리).
TIMING = {"ma_short": 43, "ma_mid": 131, "ma_long": 187, "slope_bars": 17, "range_bars": 233,
          "above_low": 1.37, "near_high": 0.71, "index_breakout": 13}
SIZING = {"대형주": {"weight": 0.0837, "max": 17}, "발굴주": {"weight": 0.0419, "max": 23}}
DAILY_CAP = 19
INDICATOR_WORDS = re.compile(r"일선|이동평균|이평|MA\b|볼밴|볼린저|%b|\d+\s?주\s?(?:고점|저점|신고가)")   # 타이밍 담당의 지금 문구에 없어야 하는 말


def _weeks(bars):
    return round(bars / 5)                      # 옛 문구는 고저 범위 구간을 주 단위로 적었다


def _entry_leak_re(timing, sizing=None, cap=None, rsi=()):
    """진입 기준이 글에 찍힌 표기.
    기간 — 숫자 뒤의 단위·지표 낱말(일·일선·봉·MA…)과 지표 낱말 뒤의 숫자, 범위 구간의 주 환산.
    배수 — 퍼센트 환산과 소수 그대로. 비중 — 퍼센트. 상한 — 'N종목'·'N건'. 임계값 — 지표 이름 옆의 숫자."""
    import trading_strategies as ts
    periods = {timing[k] for k in ("ma_short", "ma_mid", "ma_long", "slope_bars", "range_bars", "index_breakout")}
    periods.add(ts.BB_PERIOD)
    alts = []
    for n in sorted(periods):
        alts += [rf"(?<![\d.,]){n}\s?(?:일|거래일|봉|MA|SMA|EMA|-?day)", rf"(?:MA|SMA|EMA|이동평균|이평)\s?\(?{n}(?![\d.])"]
    alts.append(rf"(?<![\d.,]){_weeks(timing['range_bars'])}\s?주")
    alts.append(rf"(?<![\d.,]){ts.BB_PERIOD}\s?[·/,]\s?{ts.BB_STD:g}(?![\d.])|(?<![\d.,]){ts.BB_STD:g}\s?(?:σ|시그마|표준편차)")
    ratios = (timing["above_low"], timing["near_high"])
    alts.append("|".join(rf"(?<![\d.,]){re.escape(f'{r:g}')}(?![\d.])" for r in ratios))
    pcts = {round(abs(r - 1) * 100, 4) for r in ratios} | {round(r * 100, 4) for r in ratios if r < 1}
    for w in (d["weight"] for d in (sizing or {}).values()):
        pcts.add(round(w * 100, 4))
    alts.append("|".join(rf"(?<![\d.,]){re.escape(f)}\s?(?:%|퍼센트|프로)" for p in sorted(pcts) for f in {f"{p:g}", f"{p:.1f}"}))
    for m in sorted({d["max"] for d in (sizing or {}).values()}):
        alts.append(rf"(?<![\d.,]){m}\s?(?:종목|개 종목|자리|슬롯)")
    if cap:
        alts.append(rf"(?<![\d.,]){cap}\s?건")
    for v in rsi:
        alts.append(rf"RSI[가-힣\s(]{{0,4}}{v:g}(?![\d.])")
    return re.compile("|".join(alts))


def _rsi_lines():
    import trading_strategies as ts
    return (ts.RSI_MOMENTUM_MIN, ts.RSI_OVERHEAT, *ts.RSI_SUPPORT_BAND)


ENTRY_LEAK = _entry_leak_re(TIMING, SIZING, DAILY_CAP)


@pytest.fixture
def entry_values(monkeypatch):
    import backtest
    monkeypatch.setattr(backtest, "TIMING_RULE", TIMING)
    monkeypatch.setattr(aifund, "DESK_SIZING", SIZING)
    monkeypatch.setattr(aifund, "Q_BREAKOUT_DAILY_CAP", DAILY_CAP)


def test_entry_leak_detector_catches_every_notation():
    # 탐지기 자체 점검 — 옛 문구의 표기들을 전부 잡고, 값이 같아 보일 뿐인 가격·수익률은 건드리지 않는다
    import trading_strategies as ts
    n, w = TIMING["ma_long"], _weeks(TIMING["range_bars"])
    for bad in (f"{n}일선 171.4(위)", f"시장 {n}MA 아래", f"{TIMING['ma_short']}일선 아래", f"MA{TIMING['ma_mid']}", f"{n} 일 이동평균",
                f"{w}주 고점 대비 -3.1%", f"{TIMING['index_breakout']}일 신고가", f"{TIMING['range_bars']}봉", "저점 대비 +37%", "고점 29% 이내",
                "저점의 1.37배", "종목당 8.37%", "비중 4.2%", "최대 17종목", "하루 19건 캡", f"볼밴 {ts.BB_PERIOD}·{ts.BB_STD:g}",
                f"{ts.BB_STD:g}σ"):
        assert ENTRY_LEAK.search(bad), bad
    for ok in (f"현재가 {n}.3", f"최근 고점 대비 -{TIMING['ma_short']}.7%", "+18.7%", f"{n},000원", "장기 추세선 위", "밴드 상단권",
               "2026년 12월", "3건", "매출 +115%"):
        assert not ENTRY_LEAK.search(ok), ok
    assert _entry_leak_re(TIMING, rsi=(61.5,)).search("RSI도 61.5 밑으로") and not ENTRY_LEAK.search("RSI도 61.5 밑으로")


def _closes(kind, n=320):
    """모양이 정해진 종가열 — 선·밴드의 경계에서 멀리 떨어진 자리만 쓴다(옛 문구는 소수 둘째 자리까지만 남아 있다)."""
    base = {"up": [100 + 0.5 * i for i in range(n)],                    # 장기선 위 · 밴드 상단권
            "down": [400 - 0.9 * i for i in range(n)],                  # 장기선 아래 · 밴드 하단권
            "flat": [200 + (3 if i % 2 else -3) for i in range(n)]}     # 밴드 중간
    if kind in base:
        return base[kind]
    if kind == "spike":                                                 # 마지막 봉 급등 → 밴드 상단 돌파
        return base["flat"][:-1] + [260.0]
    if kind == "plunge":                                                # 마지막 봉 급락 → 밴드 하단 이탈
        return base["flat"][:-1] + [140.0]
    if kind == "dip":                                                   # 장기선 위 · 단기선 아래(두 선 사이)
        return base["up"][:-6] + [base["up"][-7] - 14 - i for i in range(6)]
    return base["up"][:30]                                              # "new": 이력이 짧아 선이 없다


ALL_SHAPES = ("up", "down", "flat", "spike", "plunge", "dip", "new")


def test_timing_status_line_states_no_indicator_params(entry_values):
    zones = set()
    for kind in ALL_SHAPES:
        snap = aifund._q_snapshot(_closes(kind))
        assert not ENTRY_LEAK.search(snap) and not INDICATOR_WORDS.search(snap), snap
        rest = re.sub(r"현재가 [\d.]+|최근 고점 대비 [+\-][\d.]+%", "", snap)        # 숫자는 현재가와 고점 대비 수익률뿐(공개된 사실)
        assert not re.search(r"\d", rest), snap
        assert ("장기 추세선" in snap) == (kind != "new")
        zones.add(next(p for p in snap.split(" · ") if p.startswith("밴드")))
    assert zones == {"밴드 상단 돌파", "밴드 상단권", "밴드 중간", "밴드 하단권", "밴드 하단 이탈"}      # 다섯 자리를 전부 지났다


def test_timing_comment_gives_the_model_nothing_to_repeat(entry_values, monkeypatch):
    # 멘트는 모델이 쓴다 — 모델이 받는 글에 기간·기준값·지표 이름이 없어야 답에도 없다. 답이 비면 규칙 문구(폴백)가 나간다
    import agents
    seen = []
    reply = {"text": ""}
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda system, prompt, **k: (seen.append(system + "\n" + prompt), reply["text"])[1])
    said = [aifund._q_say("NVDA (엔비디아)", _closes(kind), verdict)
            for kind in ALL_SHAPES for verdict in ("진입", "대기", "홀드", "청산")]
    assert len(seen) == len(said) == 28 and all(s.startswith("NVDA (엔비디아) — 현재가 ") for s in said)
    for text in seen + said:
        assert not ENTRY_LEAK.search(text), text
    for text in said:
        assert not INDICATOR_WORDS.search(text), text
    assert "지표 이름·기간·기준 수치는 말하지 않는다" in seen[0]                  # 모델에게 주는 지시
    reply["text"] = "추세는 살아 있는데 밴드 상단권이라 한 박자 쉬어 간다."
    assert aifund._q_say("NVDA (엔비디아)", _closes("up"), "대기") == "NVDA (엔비디아) — " + reply["text"]


def test_timing_block_reasons_name_no_period(entry_values, monkeypatch):
    # 매수 차단 사유 — 대형주 이관 건의 피드 멘트에 그대로 붙는다
    import backtest
    why = {(kind, up): aifund.q_veto(_closes(kind), up) for kind, up in
           (("up", True), ("down", True), ("dip", True), ("up", False), ("new", True))}
    assert why[("up", True)] == (False, "") == why[("new", True)]
    assert why[("down", True)][1].startswith("장기 추세선 아래")
    assert why[("dip", True)][1].startswith("단기 추세선 아래")
    assert why[("up", False)][1].startswith("약세장")
    for veto, reason in why.values():
        assert not re.search(r"\d|%", reason) and not INDICATOR_WORDS.search(reason), reason

    feed = []
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: {"BIGCO"})
    monkeypatch.setattr(aifund, "_narrate", lambda bot, c, **k: feed.append(c))
    monkeypatch.setattr(aifund, "log_decision", lambda *a, **k: feed.append(a[5]))
    monkeypatch.setattr(aifund, "_spy_uptrend", lambda: True)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {"BIGCO": {"close": _closes("dip")}})
    assert aifund._submit_buy_approval("발굴주", "발굴주", "BIGCO", "BIGCO", 100.0, 1_000_000, ["S"], "US", reason="병목") is False
    assert len(feed) == 2 and "단기 추세선 아래" in feed[0]
    for text in feed:
        assert not re.search(r"\d|%", text) and not INDICATOR_WORDS.search(text), text


def test_timing_entry_check_end_to_end_states_no_entry_params(entry_values, monkeypatch):
    # 대형주 집행 한 바퀴 — 관심종목 둘(진입 자리 / 차단 자리)의 피드·판단 기록·결재 사유·모델 프롬프트 전부
    import agents
    import backtest
    import db
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 0}
    out = _execute_setup(monkeypatch, pos, 110.0)
    watch = [{"code": "UPCO", "name": "UPCO", "approved_by": "P", "thesis": ""},
             {"code": "DNCO", "name": "DNCO", "approved_by": "W", "thesis": ""}]
    monkeypatch.setattr(db, "get_watchlist", lambda status="watching": watch)
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {
        "AAPL": {"close": [1, 110.0]}, "UPCO": {"close": _closes("up")}, "DNCO": {"close": _closes("down")}})
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: [])
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", True)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(aifund, "_report_summary", lambda code: "")
    prompts, logged, approvals = [], [], []
    monkeypatch.setattr(agents, "_call_claude_cli", lambda system, prompt, **k: (prompts.append(system + "\n" + prompt), "")[1])
    monkeypatch.setattr(aifund, "log_decision", lambda *a, **k: logged.append((a[2], a[4], a[5], k.get("packet") or "")))
    monkeypatch.setattr(aifund, "_submit_buy_approval", lambda *a, **k: approvals.append((a, k)) or True)
    aifund.run_largecap_execute()

    verdicts = {code: (verdict, packet) for code, verdict, _, packet in logged if code in ("UPCO", "DNCO")}
    assert verdicts["UPCO"] == ("진입", "") and verdicts["DNCO"][0] == "대기"
    assert verdicts["DNCO"][1].startswith("장기 추세선 아래")
    (a, k), = approvals                                                        # 진입 자리만 결재로 올라간다
    assert a[3] == "UPCO" and a[5] == aifund.DESK_SIZING["대형주"]["weight"] * db.DESK_SEED
    texts = out["feed"] + prompts + [t for row in logged for t in row[2:]] + [k["reason"], k["q_comment"]]
    assert len(prompts) == 2 and any("UPCO" in t and "장기 추세선 위" in t for t in out["feed"])
    for text in texts:
        assert not ENTRY_LEAK.search(text), text
        assert not INDICATOR_WORDS.search(text), text


def _v1_lines(monkeypatch):
    """은퇴 경로의 지금 문구 — 규칙봇 투표 멘트(진입·이탈·평균회귀)와 규칙엔진 매수 한 줄."""
    import orchestrator
    import trading_engine as te
    import trading_strategies as ts
    ohlc = ([1.0] * 40, [1.0] * 40, 1.0)
    with monkeypatch.context() as mp:
        mp.setattr(ts, "momentum_signal", lambda c: "B")
        mp.setattr(ts, "momentum_exit", lambda c: True)
        mp.setattr(ts, "meanrev_entry", lambda c: True)
        mp.setattr(ts, "meanrev_exit", lambda c: True)
        mp.setattr(ts, "rsi", lambda c, period=ts.RSI_PERIOD: 61.5)
        lines = {"entry": orchestrator._rule_bot_message("차트천재", ohlc, "buy")[0],
                 "exit": orchestrator._rule_bot_message("차트천재", ohlc, "sell")[0],
                 "band-entry": orchestrator._rule_bot_message("역추세봇", ohlc, "buy")[0],
                 "band-exit": orchestrator._rule_bot_message("역추세봇", ohlc, "sell")[0]}
        mp.setattr(te, "get_open_positions", lambda **k: [])
        mp.setattr(te, "load_universe", lambda market: ["MOMO", "BAND"])
        mp.setattr(te, "get_shared_portfolio", lambda account: {"balance": 10**9})
        mp.setattr(te, "_fetch_ohlc", lambda universe: {"MOMO": "m", "BAND": "b"})
        mp.setattr(te, "_signal_exec", lambda e, today: ([100.0] * 40, [93.0] * 40, 100.0))
        mp.setattr(te, "display_name", lambda code, mkt: code)
        mp.setattr(ts, "scan_entries", lambda closes: [ts.MOMENTUM] if scanned.append(1) or len(scanned) == 1 else [ts.MEANREV])
        scanned = []
        buys = te._run_buys("US", dry_run=True)
    lines["engine"], lines["engine-band"] = buys[0][1], buys[1][1]
    return lines


def test_v1_rule_bot_lines_state_no_indicator_values(monkeypatch):
    lines = _v1_lines(monkeypatch)
    assert lines["engine"].startswith("MOMO 매수(DRY) — ") and lines["engine-band"].startswith("BAND 매수(DRY) — ")
    leak = _entry_leak_re(TIMING, rsi=(61.5, *_rsi_lines()))
    for text in lines.values():
        assert not re.search(r"\d|%", text), text                              # 지표 값·분기 기호·손절 폭 — 숫자가 아예 없다
        assert not leak.search(text) and not re.search(r"[A-Z]형", text), text


# ── 2차 과거 기록: 공개 응답에서만 가린다 ────────────────────────────
# 아래 옛 문구 틀은 그때 코드 그대로다 — 수치 자리만 변수. 모델이 풀어 쓴 문장은 운영 기록에서 본 형태를 옮겼다.
def _old_status(closes, timing):
    """타이밍 담당의 옛 상태 한 줄 요약(관전 피드 폴백 문구 · 모델 프롬프트의 재료)."""
    import statistics
    import backtest
    import trading_strategies as ts
    px = closes[-1]
    parts = [f"현재가 {px:.1f}"]
    n = timing["ma_long"]
    if len(closes) >= n:
        line = backtest._sma(closes, n)
        parts.append(f"{n}일선 {line:.1f}({'위' if px > line else '아래'})")
    if len(closes) >= ts.BB_PERIOD:
        w = closes[-ts.BB_PERIOD:]
        mb, sd = sum(w) / ts.BB_PERIOD, statistics.pstdev(w)
        up_b, lo_b = mb + ts.BB_STD * sd, mb - ts.BB_STD * sd
        parts.append(f"볼밴 %b {(px - lo_b) / (up_b - lo_b) if up_b != lo_b else 0.5:.2f}")
    hi = max(closes[-timing["range_bars"]:])
    parts.append(f"{_weeks(timing['range_bars'])}주 고점 대비 {(px / hi - 1) * 100:+.1f}%")
    return " · ".join(parts)


def _old_free_sentences(timing):
    """모델이 옛 요약을 받아 풀어 쓴 문장들 → 가린 뒤의 문장."""
    n, w = timing["ma_long"], _weeks(timing["range_bars"])
    return [
        (f"NVDA (NVIDIA Corporation) — NVDA가 156.1로 {n}일선 171.4 아래에 있어서 추세 쪽 신호는 꺼져 있어.",
         "NVDA (NVIDIA Corporation) — NVDA가 156.1로 장기 추세선 아래에 있어서 추세 쪽 신호는 꺼져 있어."),
        (f"VRT는 {n}일선(171.4) 아래에 있고 볼밴 %b도 0.03이라 하단에 붙어 있어.",
         "VRT는 장기 추세선 아래에 있고 밴드 위치도 0.03이라 하단에 붙어 있어."),
        (f"LITE — {n}일선 위에서 추세는 살아있는데 볼밴 상단(201.5)에 붙어있고 {w}주 고점 대비 -3.1%라 대기야.",
         "LITE — 장기 추세선 위에서 추세는 살아있는데 밴드 상단(201.5)에 붙어있고 최근 고점 대비 -3.1%라 대기야."),
        (f"TSM — 추세 유지({n}일선 위)에 %b 0.63으로 무난한 수준이고 {w}주 고점에서 -5.6% 내려온 자리.",
         "TSM — 추세 유지(장기 추세선 위)에 밴드 위치 0.63으로 무난한 수준이고 최근 고점에서 -5.6% 내려온 자리."),
        (f"NOW — {n}일선 12.5% 위라 과열 쪽이야.", "NOW — 장기 추세선 12.5% 위라 과열 쪽이야."),       # 선의 값이 아닌 숫자는 남는다
    ]


@pytest.mark.parametrize("kind", ALL_SHAPES)
def test_past_timing_status_reads_like_todays(entry_values, kind):
    # 옛 폴백 문구를 가린 결과 = 지금 코드가 같은 종가열로 찍는 문구(글자 단위)
    import public_mask
    closes = _closes(kind)
    old = f"NVDA (엔비디아) — {_old_status(closes, TIMING)}. 아직 진입 자리가 아니라 지켜봅니다."
    assert ENTRY_LEAK.search(old) and INDICATOR_WORDS.search(old)
    masked = public_mask.mask_timing_terms(old)
    assert masked == f"NVDA (엔비디아) — {aifund._q_snapshot(closes)}. 아직 진입 자리가 아니라 지켜봅니다."
    assert public_mask.mask_timing_terms(masked) == masked                    # 지금 문구는 그대로 지나간다


def test_past_timing_sentences_are_reworded_for_that_desk_only():
    import public_mask
    for old, new in _old_free_sentences(TIMING):
        assert ENTRY_LEAK.search(old), old
        rows = public_mask.mask_rows([{"agent_name": "Q", "content": old, "summary": old},
                                      {"agent_name": "P", "content": old, "summary": None},
                                      {"content": old}], ("content", "summary"))
        assert rows[0] == {"agent_name": "Q", "content": new, "summary": new}
        assert not ENTRY_LEAK.search(new) and not INDICATOR_WORDS.search(new), new
        assert rows[1]["content"] == old and rows[2]["content"] == old        # 다른 담당·담당 없는 행(포지션 사유)은 그대로
    for text in ("52주 최고가 근처에서 실적이 받쳐 주는 구간", "3주 연속 상승, 매출 +115%", "밴드 상단권", ""):
        assert public_mask.mask_exit_numbers(text) == text                    # 모든 행에 걸리는 규칙은 일반 재무 표현을 건드리지 않는다
    assert public_mask.mask_timing_terms(None) is None


def _old_v1_lines(rsi_now, rsi_line, stop_pct):
    """은퇴 경로의 옛 문구 — 규칙봇 투표 멘트 · 규칙엔진 매수 한 줄(피드와 매수 사유)."""
    return {"entry": f"차트 딱 보니까 MACD 골든크로스 떴고 RSI도 {rsi_now:.0f}이라 B형 진입 자리야 — 타이밍 좋아, 나는 매수.\n[결정] 매수",
            "exit": f"MACD 데드크로스에 RSI도 {rsi_line:.0f} 밑으로 빠졌어 — 추세 꺾인 거라 나는 매도 관점이야.\n[결정] 매도",
            "band-entry": "볼린저 하단 찍고 다시 올라오는 게 확인됐어 — 과매도 반등 자리라 나는 매수 관점이야.\n[결정] 매수",
            "band-exit": "볼린저 중심선 회복했거나 하단 다시 이탈했어 — 청산 신호라 나는 매도 관점이야.\n[결정] 매도",
            "engine": f"MOMO 매수(DRY) — MACD GC·RSI {rsi_now:.0f}·손절 {stop_pct:+.0f}%",
            "engine-band": "BAND 매수(DRY) — 볼린저 하단복귀"}


def test_past_v1_rule_lines_read_like_todays(monkeypatch):
    import public_mask
    import trading_strategies as ts
    today = _v1_lines(monkeypatch)
    old = _old_v1_lines(61.5, ts.RSI_MOMENTUM_MIN, -7.0)
    assert set(old) == set(today)
    for key, text in old.items():
        assert public_mask.mask_exit_numbers(text) == today[key], key
        assert public_mask.mask_exit_numbers(today[key]) == today[key]
    assert public_mask.mask_exit_numbers("• 차트천재: " + old["exit"]) == "• 차트천재: " + today["exit"]     # 매수·매도 사유에 인용된 꼴


@pytest.fixture(params=["sample", "private"])
def entry_lines(request, monkeypatch):
    """타이밍 지표 기준. 'private'은 운영 Mac에만 있는 비공개 모듈의 실제 기준을 실행 중에만 읽는다 —
    값은 이 파일 어디에도 적지 않는다. 모듈이 없거나 기준이 없으면(CI·워크트리) 건너뛴다."""
    import backtest
    if request.param == "sample":
        timing = TIMING
    else:
        timing = getattr(pytest.importorskip("strategy_private"), "TIMING_RULE", None)
        if not timing:
            pytest.skip("비공개 모듈에 타이밍 기준이 없다")
    monkeypatch.setattr(backtest, "TIMING_RULE", timing)
    return timing


def test_past_entry_records_are_masked_in_public_responses_only(tmp_path, monkeypatch, entry_lines):
    """옛 문구에 기준값을 넣어 DB에 심고 공개 응답을 본다 — 기준은 어디에도 없고, DB 원문은 그대로다."""
    import json
    import db
    import trading_strategies as ts
    from fastapi import Response
    timing = entry_lines
    rsi_now = next(v for v in (61, 63, 59) if v not in _rsi_lines())      # 그날의 지표 값(선과 겹치지 않는 값)
    leak = _entry_leak_re(timing, rsi=(rsi_now, *_rsi_lines()))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "past2.db"))
    db.init_db()                                   # main import가 cycle_state를 읽는다 — 스키마 먼저
    import main
    monkeypatch.setattr(main, "_ensure_prices", lambda positions: None)   # 시세 조회(네트워크) 차단
    monkeypatch.setattr(main, "_price_cache", {})
    db.ensure_desk_accounts()

    # 관전 피드 — 타이밍 담당의 옛 폴백 문구(종가열 모양마다) + 모델이 풀어 쓴 문장 / 같은 낱말을 쓴 다른 담당의 글
    for kind in ALL_SHAPES:
        db.save_message(None, "Q", "rule", f"{kind.upper()}X — {_old_status(_closes(kind), timing)}. 아직 진입 자리가 아니라 지켜봅니다.", desk="fund")
    free = _old_free_sentences(timing)
    for old, _ in free:
        db.save_message(None, "Q", "rule", old, desk="fund")
    theirs = f"실적 발표 뒤 {_weeks(timing['range_bars'])}주 고점 대비 -8.0% — {timing['ma_long']}일선 위에서 버티는지 봅니다."
    db.save_message(None, "P", "sonnet", theirs, desk="fund")
    # v1 피드 — 규칙봇 투표 멘트 · 규칙엔진 매수 한 줄
    v1 = _old_v1_lines(rsi_now, ts.RSI_MOMENTUM_MIN, -7.0)
    rid = db.create_round("stock-analysis")
    for key in ("entry", "exit", "band-entry", "band-exit"):
        db.save_message(rid, "차트천재" if "band" not in key else "역추세봇", "", v1[key])
    db.save_message(rid, "차트천재", "", v1["engine"].replace("(DRY)", ""))

    # 포지션 사유 — v1 트레이딩(규칙엔진 매수 사유) · v1 장기(인용된 투표 멘트)
    def closed(account, code, reasoning, exit_reasoning):
        pid, err = db.buy_shared_position(code, code, 100.0, 1_000_000, reasoning, "US", account=account)
        assert not err
        db.sell_shared_position(pid, 90.0, exit_reasoning)

    closed("sub", "MOMOX", "차트천재: " + v1["engine"].split(" — ")[1], "차트천재: 추세 이탈")
    closed("sub", "BANDX", "역추세봇: " + v1["engine-band"].split(" — ")[1], "역추세봇: 중심선 익절")
    closed("main", "VOTEX", "• 차트천재: " + v1["entry"].split("\n")[0], "• 차트천재: " + v1["exit"].split("\n")[0])

    def stored():
        return ([(m["agent_name"], m["content"]) for m in db.get_messages_since(0, limit=500, desk="all")],
                [(p["reasoning"], p["exit_reasoning"]) for p in db.get_all_positions(100)])

    before = stored()
    assert sum(1 for _, t in before[0] if leak.search(t)) >= len(ALL_SHAPES) + len(free) + 3     # 심은 원문에는 기준이 있다 — 헛도는 검사 방지
    assert sum(1 for pair in before[1] if leak.search(" ".join(x or "" for x in pair))) >= 2

    bodies = {
        "fund feed": main.api_messages(Response(), since=0, limit=500, desk="fund"),
        "fund feed latest": main.api_messages_latest(Response(), n=500, desk="fund"),
        "v1 feed": main.api_messages(Response(), since=0, limit=500),
        "v1 feed latest": main.api_messages_latest(Response(), n=500),
        "positions": main.api_positions(),
        "portfolio": main.api_portfolio(),
        "fund": main.api_fund(),
    }
    out = {name: json.dumps(body, ensure_ascii=False, default=str) for name, body in bodies.items()}
    theirs_json = json.dumps(theirs, ensure_ascii=False)[1:-1]
    for name in ("fund feed", "fund feed latest"):
        assert theirs_json in out[name], name                                  # 다른 담당의 글은 한 글자도 바뀌지 않았다
        out[name] = out[name].replace(theirs_json, "")
        timing_rows = [m["content"] for m in bodies[name] if m["content"] != theirs]
        assert len(timing_rows) == len(ALL_SHAPES) + len(free)
        for text in timing_rows:
            assert not INDICATOR_WORDS.search(text), (name, text)
        for _, new in free:
            assert new in timing_rows, (name, new)
    for name, text in out.items():
        assert not leak.search(text), name                                     # 기준값은 어떤 표기로도 없다
        assert "볼린저" not in text and not re.search(r"[A-Z]형 진입", text), name

    today = _v1_lines(monkeypatch)
    expect = {
        "fund feed": ("장기 추세선 위 · 밴드 상단권 · 최근 고점 대비", "밴드 하단 이탈", "밴드 위치 0.63으로"),
        "v1 feed": (today["entry"].split("\n")[0], today["exit"].split("\n")[0], today["band-entry"].split("\n")[0],
                    today["band-exit"].split("\n")[0], "MOMO 매수 — MACD GC·RSI 조건 충족"),
        "positions": ("차트천재: MACD GC·RSI 조건 충족", "역추세봇: 평균회귀 하단복귀", "RSI도 받쳐 줘서 진입 자리야",
                      "RSI가 기준선 밑으로 빠졌어"),
        "portfolio": ("차트천재: MACD GC·RSI 조건 충족", "역추세봇: 평균회귀 하단복귀", "RSI도 받쳐 줘서 진입 자리야"),
    }
    expect["fund feed latest"], expect["v1 feed latest"] = expect["fund feed"], expect["v1 feed"]
    for name, markers in expect.items():
        for marker in markers:
            assert marker in out[name], (name, marker)

    assert stored() == before                                                    # DB 원문은 한 글자도 바뀌지 않았다


def test_public_payloads_carry_no_sizing_table(tmp_path, monkeypatch, entry_values):
    # 사이징 표·하루 상한은 공개 응답의 어느 키·값으로도 나가지 않는다(매매 금액 자체는 계좌 패널에 공개되는 사실)
    import json
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "size.db"))
    db.init_db()
    import main
    monkeypatch.setattr(main, "_ensure_prices", lambda positions: None)
    monkeypatch.setattr(main, "_price_cache", {})
    db.ensure_desk_accounts()
    db.buy_shared_position("TESTCO", "TESTCO", 10.0, aifund._desk_amount("대형주"), "봇 자율 매수 (P)", "US", account="대형주")
    for name, body in {"fund": main.api_fund(), "positions": main.api_positions(), "portfolio": main.api_portfolio()}.items():
        text = json.dumps(body, ensure_ascii=False, default=str)
        assert "TESTCO" in text or name == "portfolio"
        assert not ENTRY_LEAK.search(text), name
        for key in ('"weight"', '"max"', "DESK_SIZING", "DAILY_CAP", '"slot"'):
            assert key not in text, (name, key)

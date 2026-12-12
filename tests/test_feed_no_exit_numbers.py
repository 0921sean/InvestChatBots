"""공개 출력의 청산 기준 수치 비노출(#289).

공개로 나가는 것: 관전 피드 내레이션 · 포지션 매수/매도 사유(계좌 패널·API) · 봇에게 주는 프롬프트(봇의 답이 피드로 나간다).
오너 전용 출력(매매 알림·주간 상황판)은 대상이 아니다 — 거기서는 선 값을 그대로 본다.

수치는 비공개 모듈에 있으므로(#285) 실제와 무관한 '눈에 띄는' 시험용 선을 주입하고,
그 값이 어떤 표기로도 공개 출력에 없음을 확인한다. 선에 닿은 순간의 문장에는 퍼센트가 아예 없어야 한다
(그 순간의 수익률이 곧 선의 근삿값이다). 평소 홀드 문장의 현재 수익률은 계좌 패널에 이미 공개된 사실이라 남는다.

과거 기록(#293): 위 변경 전에 쌓인 피드·사유는 DB에 옛 문구 그대로 있다. DB는 건드리지 않고 공개 응답으로
나가는 순간에만 가린다(public_mask) — 파일 끝의 '과거 기록' 묶음이 옛 문구를 DB에 심고 공개 응답을 확인한다."""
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

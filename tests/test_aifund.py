"""AI펀드 2단계 — A 소싱봇 순수 로직 검증 (네트워크 없음). 설계 docs/AIFUND_PIVOT.md."""
import os
import sys
import random

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
import aifund


def test_select_excludes_cached_and_respects_quota():
    universe = [f"S{i}" for i in range(100)]
    cached = {"S0", "S1", "S2"}
    new, cat = aifund.select_candidates(universe, cached, catalyst_codes=[], quota=10,
                                        rng=random.Random(42))
    assert len(new) == 10                      # 분량만큼
    assert not (set(new) & cached)             # 이미 본 건 제외
    assert cat == []


def test_catalyst_prioritized_and_counts_toward_quota():
    universe = [f"S{i}" for i in range(100)]
    cached = {"S0", "S1", "S2", "S3", "S4"}
    # S1,S2가 재료 떠서 재분석 대상
    new, cat = aifund.select_candidates(universe, cached, catalyst_codes=["S1", "S2"],
                                        quota=5, rng=random.Random(1))
    assert set(cat) == {"S1", "S2"}            # 카탈리스트 그대로
    assert len(new) == 3                        # 5 - 2 = 3 신규
    assert not (set(new) & cached)


def test_catalyst_hard_capped_at_quota():
    # 어닝 몰린 날: 카탈리스트 15개여도 하루 상한(10) 초과 안 함, 신규는 0
    universe = [f"S{i}" for i in range(100)]
    cached = {f"S{i}" for i in range(20)}
    cats = [f"S{i}" for i in range(15)]
    new, cat = aifund.select_candidates(universe, cached, cats, quota=10, rng=random.Random(1))
    assert len(cat) == 10 and new == []


def test_no_dup_between_new_and_catalyst():
    universe = [f"S{i}" for i in range(30)]
    cached = {"S0", "S1", "S2"}
    new, cat = aifund.select_candidates(universe, cached, ["S0", "S1"], quota=10, rng=random.Random(3))
    assert not (set(new) & set(cat))          # 카탈리스트가 신규로 새지 않음
    assert set(cat) == {"S0", "S1"} and not (set(new) & cached)


def test_catalyst_only_if_cached():
    # 캐시에 없는 코드는 카탈리스트로 안 침(의미 없음)
    new, cat = aifund.select_candidates(["A", "B", "C"], cached_codes=set(),
                                        catalyst_codes=["Z"], quota=2, rng=random.Random(0))
    assert cat == []
    assert len(new) == 2


def test_briefing_lists_only_actionable():
    msg = aifund.build_briefing(new=["FAKEA"], catalyst=["FAKEE"])
    assert "FAKEE" in msg and "업데이트" in msg   # 카탈리스트 = 갱신
    assert "FAKEA" in msg and "신규" in msg
    assert "2개" in msg


def test_briefing_includes_names():
    msg = aifund.build_briefing(new=["MSTR"], catalyst=["FAKEE"],
                                names={"MSTR": "MicroStrategy", "FAKEE": "Credo Technology"})
    assert "MSTR (MicroStrategy)" in msg          # 티커+회사명 병기
    assert "FAKEE (Credo Technology)" in msg


def test_label_falls_back_to_ticker():
    assert aifund._label("XYZ", {}) == "XYZ"
    assert aifund._label("XYZ", {"XYZ": "XYZ"}) == "XYZ"   # 이름==티커면 병기 안 함


def test_briefing_empty_day():
    msg = aifund.build_briefing(new=[], catalyst=[])
    assert "없" in msg and "쉬" in msg           # 조용히 쉼


def test_toggle_off_by_default():
    assert aifund.NEW_DESK_ENABLED is False      # 컷오버 전까지 off (라이브 무변경)


# ── 발굴 분석(P/W/S) 순수 로직 ──────────────────────────
def test_parse_verdict():
    assert aifund._parse_verdict("근거들\n[결정] 매수") == "매수"
    assert aifund._parse_verdict("[결정]  관망") == "관망"
    assert aifund._parse_verdict("음... [결정] 매도야") == "매도"
    assert aifund._parse_verdict("결정 표기 없음") == "관망"   # 없으면 보수적 기본값
    assert aifund._parse_verdict("") == "관망"


def test_extra_fundamentals_renders_present_only():
    txt = aifund._extra_fundamentals(
        {"gross_margin": 0.62, "op_margin": 0.31, "rev_growth": 0.42, "fcf": 2.7e9})
    assert "총마진 62.0%" in txt and "영업마진 31.0%" in txt
    assert "매출성장(YoY) 42.0%" in txt and "잉여현금흐름 2.7B" in txt
    assert "순마진" not in txt                    # 없는 값은 생략
    assert aifund._extra_fundamentals({}) == ""   # 아무것도 없으면 빈 문자열


def test_build_analysis_prompt():
    p = aifund.build_analysis_prompt("Credo", "FAKEE", "패킷", "광통신 병목 회사")
    assert "Credo (FAKEE)" in p and "패킷" in p
    assert "사업 개요" in p and "광통신 병목 회사" in p
    assert "[결정] 관망 | 이유:" in p              # 출력 포맷 강제(이유 포함)
    p2 = aifund.build_analysis_prompt("X", "X", "패킷")   # 사업요약 없어도 동작
    assert "사업 개요" not in p2


def _mock_brief(monkeypatch):
    # A 브리프 준비를 네트워크 없이 (analyze_candidate가 종목당 1회 호출)
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("패킷", "사업"))


def test_analyze_candidate_gate(monkeypatch):
    # 관대 게이트: 한 명이라도 매수면 통과
    _mock_brief(monkeypatch)
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, market="US", brief=None:
                        ({"P": "매수", "W": "관망", "S": "매도"}[bot], "r"))
    r = aifund.analyze_candidate("FAKEE", "Credo", "FAKEE")
    assert r["approved"] is True
    assert r["verdicts"] == {"P": "매수", "W": "관망", "S": "매도"}


def test_analyze_candidate_all_wait_rejected(monkeypatch):
    _mock_brief(monkeypatch)
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, market="US", brief=None: ("관망", "r"))
    r = aifund.analyze_candidate("XYZ", "Xyz", "XYZ")
    assert r["approved"] is False                 # 아무도 매수 안 하면 탈락


def test_analyze_candidate_survives_bot_error(monkeypatch):
    # 봇 하나 터져도 관망 처리하고 계속(전체 실패 방지)
    _mock_brief(monkeypatch)
    def flaky(code, name, tk, bot, market="US", brief=None):
        if bot == "W":
            raise RuntimeError("LLM 타임아웃")
        return ("매수" if bot == "P" else "관망"), "r"
    monkeypatch.setattr(aifund, "analyze_stock", flaky)
    r = aifund.analyze_candidate("FAKEE", "Credo", "FAKEE")
    assert r["verdicts"]["W"] == "관망"           # 예외 → 관망
    assert r["approved"] is True                   # P 매수라 통과


def test_quarterly_trend_computes_direction():
    # 매출 가속 + 마진 개선 시나리오 (최신→과거 순 입력)
    e9 = 1e9
    rev = [100 * e9, 90 * e9, 80 * e9, 70 * e9, 60 * e9]   # 최신 100B, 1년 전 60B → YoY +67%
    gross = [62 * e9, 54 * e9, 46 * e9, 38 * e9, 30 * e9]  # 총마진 62% → (3분기 전) 57.5% = 개선
    txt = aifund.quarterly_trend(rev, gross, [], [])
    assert "매출" in txt and "YoY +67%" in txt
    assert "총마진 62%(↑개선)" in txt
    assert "60.0B → " in txt and "100.0B" in txt   # 오래된→최신 흐름


def test_quarterly_trend_needs_min_quarters():
    assert aifund.quarterly_trend([100, 90], [], [], []) == ""   # 3분기 미만이면 빈
    assert aifund.quarterly_trend([], [], [], []) == ""


# ── P/W/S 매수·청산 실행 (봇별 독립) ──────────────────────
def test_execute_buys_per_bot(monkeypatch):
    import db, fetchers
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])   # 미보유
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])             # 자리 있음
    calls = []
    def mock_buy(*a, **k):
        calls.append((k["account"], a[0])); return (1, None)
    monkeypatch.setattr(db, "buy_shared_position", mock_buy)
    bought = aifund.execute_buys("NVDA", "NVDA", {"P": "매수", "W": "관망", "S": "매도"})
    assert bought == ["P"]                         # 매수한 봇만
    assert calls == [("P", "NVDA")]                # P 계좌에만


def test_execute_buys_noop_when_disabled():
    assert aifund.execute_buys("NVDA", "NVDA", {"P": "매수"}) == []   # 토글 off


def test_execute_buys_skips_already_held(monkeypatch):
    import db, fetchers
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [{"id": 1}])  # 보유중
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])
    def no_buy(*a, **k):
        raise AssertionError("이미 보유인데 사면 안 됨")
    monkeypatch.setattr(db, "buy_shared_position", no_buy)
    assert aifund.execute_buys("NVDA", "NVDA", {"P": "매수"}) == []


def test_execute_thesis_sell(monkeypatch):
    import db
    calls = []
    monkeypatch.setattr(db, "sell_shared_position",
                        lambda pos_id, price, exit_reasoning="": (calls.append(pos_id), (0, None))[1])
    assert aifund.execute_thesis_sell("W", {"id": 7}, "매도", 50.0) is True
    assert calls == [7]
    assert aifund.execute_thesis_sell("W", {"id": 7}, "관망", 50.0) is False   # 매도 아니면 no-op


# ── Q 라이브 실행 신호 ────────────────────────────────────
def test_q_entry_signal_prefers_trend(monkeypatch):
    import backtest as bt, trading_strategies as ts
    monkeypatch.setattr(bt, "trend_entry", lambda c, up: True)
    assert aifund.q_entry_signal([1, 2, 3], True) == "M"          # M 우선
    monkeypatch.setattr(bt, "trend_entry", lambda c, up: False)
    monkeypatch.setattr(ts, "meanrev_entry", lambda c: True)
    assert aifund.q_entry_signal([1, 2, 3], True) == "B"          # M 없으면 B
    monkeypatch.setattr(ts, "meanrev_entry", lambda c: False)
    assert aifund.q_entry_signal([1, 2, 3], True) is None         # 둘 다 X


def test_run_q_desk_noop_when_disabled():
    assert aifund.run_q_desk() == {"bought": [], "sold": []}      # 토글 off


# ── 하루 사이클 오케스트레이션 ────────────────────────────
def test_run_new_desk_cycle_noop_when_disabled():
    assert aifund.run_new_desk_cycle() == {
        "discovery": {}, "discovery_review": {}, "largecap_select": {}, "largecap_execute": {}}


def test_run_discovery_desk_or_gate_buys(monkeypatch):
    import db, fetchers
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": ["NVDA"], "catalyst": [], "names": {"NVDA": "NVIDIA"}, "briefing": "b"})
    monkeypatch.setattr(aifund, "source_bottleneck", lambda m="US": {"codes": [], "names": {}})
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    monkeypatch.setattr(aifund, "_business_brief", lambda name, code, biz: ("소개", True))  # 이해 게이트 통과(명확)
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, m="US", brief=None: ({"P": "매수", "W": "관망", "S": "관망"}.get(bot, "관망"), ""))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    calls = []
    monkeypatch.setattr(db, "buy_shared_position", lambda *a, **k: (calls.append(k.get("account")), (1, None))[1])
    r = aifund.run_discovery_desk()
    assert r["buys"] == ["NVDA"]                  # P 매수 → 발굴주 즉시매수
    assert calls == ["발굴주"]                     # 발굴주 계좌로 체결


def test_run_discovery_desk_approval_mode_queues_not_buys(monkeypatch):
    # BUY_APPROVAL_REQUIRED=True면 즉시 체결 대신 결재 상신, 사이클은 계속
    import db, fetchers
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": ["NVDA"], "catalyst": [], "names": {"NVDA": "NVIDIA"}, "briefing": "b"})
    monkeypatch.setattr(aifund, "source_bottleneck", lambda m="US": {"codes": [], "names": {}})
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    monkeypatch.setattr(aifund, "_business_brief", lambda name, code, biz: ("수직 SaaS 회사", True))
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, m="US", brief=None: ({"P": "매수"}.get(bot, "관망"), "PEG 매력"))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    submitted, bought = [], []
    monkeypatch.setattr(aifund, "_submit_buy_approval",
                        lambda desk, acct, ticker, code, *a, **k: (submitted.append((desk, code, k.get("stock_desc"))), True)[1])
    monkeypatch.setattr(db, "buy_shared_position", lambda *a, **k: (bought.append(1), (1, None))[1])
    r = aifund.run_discovery_desk()
    assert submitted == [("발굴주", "NVDA", "수직 SaaS 회사")]   # 결재 상신(설명 첨부)
    assert bought == []                                          # 즉시 체결 안 함
    assert r["buys"] == []                                       # 승인 대기 — 체결 목록 없음


def test_submit_buy_approval_queues_narrates_notifies_and_dedups(tmp_path, monkeypatch):
    # 결재 큐 동작 검증 — #205 이후 플래그 기본이 환경 의존이라 명시 고정
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", True)
    import db, notifier
    monkeypatch.setenv("DB_PATH", str(tmp_path / "buy.db"))
    db.init_db()
    narr, noti = [], []
    monkeypatch.setattr(aifund, "_narrate", lambda b, c, model="rule": narr.append((b, c)))
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: noti.append(1))
    ok = aifund._submit_buy_approval("대형주", "대형주", "NVIDIA", "NVDA", 120.5, 5_000_000,
                                     ["P", "W", "H"], "US", stock_desc="AI 반도체", reason="확신",
                                     q_comment="돌파 신호", speaker="Q")
    assert ok is True
    rows = db.get_pending_buys("pending")
    assert len(rows) == 1 and rows[0]["q_comment"] == "돌파 신호" and rows[0]["decision_price"] == 120.5
    assert narr and narr[0][0] == "Q" and "결재" in narr[0][1] and noti
    # 같은 종목·데스크 중복 상신은 skip(내레이션·알림도 안 함)
    narr.clear(); noti.clear()
    assert aifund._submit_buy_approval("대형주", "대형주", "NVIDIA", "NVDA", 130, 5_000_000, ["P"], "US") is False
    assert narr == [] and noti == []


def test_discovery_s_pick_is_s_only_not_committee(monkeypatch):
    # S 병목픽은 P/W 재투표 없이 S 독자 판단 → 매수면 S 단독 승인으로 처리
    import db, fetchers
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": [], "catalyst": [], "names": {}, "briefing": "b"})  # A픽 없음
    monkeypatch.setattr(aifund, "source_bottleneck",
                        lambda m="US": {"codes": ["POET"], "names": {"POET": "POET"}})              # S픽만
    monkeypatch.setattr(aifund, "_s_sourcing_note", lambda *a, **k: "note")
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    monkeypatch.setattr(aifund, "_business_brief", lambda name, code, biz: ("광통신 병목", True))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    analyzed = []
    def rec(code, name, tk, bot, m="US", brief=None):
        analyzed.append((code, bot)); return "매수", "InP 병목"
    monkeypatch.setattr(aifund, "analyze_stock", rec)
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 12.0)
    calls = []
    monkeypatch.setattr(db, "buy_shared_position", lambda *a, **k: (calls.append(a[0]), (1, None))[1])
    r = aifund.run_discovery_desk()
    assert analyzed == [("POET", "S")]        # S만 판단 — P/W 안 붙음
    assert r["buys"] == ["POET"]              # S 단독 매수


def test_run_discovery_desk_comprehension_gate_blocks(monkeypatch):
    """A가 사업 불명확 판정 → P/W/S 분석·매수 스킵(하드 차단)."""
    import db, fetchers
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": ["NVDA"], "catalyst": [], "names": {"NVDA": "NVIDIA"}, "briefing": "b"})
    monkeypatch.setattr(aifund, "source_bottleneck", lambda m="US": {"codes": [], "names": {}})
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    monkeypatch.setattr(aifund, "_business_brief", lambda name, code, biz: ("", False))  # 사업 불명확
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    analyzed = []
    monkeypatch.setattr(aifund, "analyze_stock", lambda *a, **k: analyzed.append(1) or ("매수", ""))
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    monkeypatch.setattr(db, "buy_shared_position", lambda *a, **k: (1, None))
    r = aifund.run_discovery_desk()
    assert r["buys"] == []                          # 불명확 → 매수 차단
    assert analyzed == []                           # P/W/S 분석도 안 함(스킵)


def test_run_largecap_select_2stage_daily(monkeypatch):
    import db
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "_largecap_sectors", lambda: {"반도체": ["AAPL"]})   # 섹터 단위
    monkeypatch.setattr(aifund, "stock_name", lambda c: "애플")
    monkeypatch.setattr(db, "get_fund_reports", lambda n=300: [])                     # 오늘 첫 실행(스킵 없음)
    cleared = []
    monkeypatch.setattr(db, "clear_watchlist", lambda: cleared.append(True))          # 매일 재분석
    opin = []
    monkeypatch.setattr(aifund, "_merr_macro_note", lambda: "")                        # M 거시 코멘트 LLM 호출 목킹
    monkeypatch.setattr(aifund, "_sector_opinion", lambda bot, sec, names, m="US": f"{bot} 섹터의견")
    monkeypatch.setattr(aifund, "_store_sector_consensus", lambda t, sec, ops: opin.append((sec, dict(ops))))
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, m="US", brief=None: ({"P": "관망", "W": "매수", "H": "관망"}.get(bot, "관망"), ""))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    watched = []
    monkeypatch.setattr(db, "add_to_watch", lambda code, name, approved, thesis="": watched.append((code, approved)))
    r = aifund.run_largecap_select()
    assert cleared == [True]                          # 매일 watch 초기화
    assert r["sectors"] == ["반도체"]                  # 섹터 토론 수행
    assert opin and opin[0][0] == "반도체"             # 섹터 합의 저장
    assert r["watched"] == ["AAPL"] and watched == [("AAPL", "W")]   # W 매수 → 그날 관심종목


def test_run_largecap_execute_q_entry(monkeypatch):
    import db, backtest
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())   # 돌파 스캔(#221) 격리
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "_spy_uptrend", lambda: True)
    monkeypatch.setattr(aifund, "_q_explain", lambda *a, **k: "Q 설명")
    monkeypatch.setattr(aifund, "_q_say", lambda *a, **k: "Q 멘트")        # 타이밍 멘트는 LLM 한 줄 — 실제 호출 금지(#286)
    monkeypatch.setattr(db, "get_watchlist", lambda status="watching": [{"code": "AAPL", "name": "애플"}])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {"AAPL": {"close": [1, 2, 3]}})
    monkeypatch.setattr(aifund, "q_entry_signal", lambda closes, up: "M")
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    marks = []
    monkeypatch.setattr(db, "mark_watch", lambda code, status: marks.append((code, status)))
    monkeypatch.setattr(db, "buy_shared_position", lambda *a, **k: (1, None))
    r = aifund.run_largecap_execute()
    assert r["bought"] == ["AAPL"] and marks == [("AAPL", "bought")]   # Q 진입 타이밍 → 대형주 매수


def test_desk_rosters_and_H_profile():
    from prompts import AGENT_PROFILES
    assert aifund.LARGECAP_BOTS == ["P", "W", "H", "G"]  # 대형주 결정자(+품질 G, #203)
    assert aifund.DISCOVERY_BOTS == ["P", "W", "S"]     # 발굴주 결정자
    assert "H" in AGENT_PROFILES                        # H(실적왕 개명) 로드됨
    # analyze_candidate가 대형주 봇들(P/W/H)로 돌 수 있어야
    import random
    r = aifund.analyze_candidate  # 존재 확인(시그니처 bots 인자)
    assert "bots" in r.__code__.co_varnames


def test_source_bottleneck_resources_seed_minus_done_and_held(monkeypatch):
    # 상시 워치리스트: 시드에서 '오늘 이미 분석' + '보유 중'만 제외하고 매일 재소싱
    import db
    monkeypatch.setattr(aifund, "_bottleneck_seed", lambda: ["FAKEA", "FAKEB", "FAKEC"])
    monkeypatch.setattr(aifund, "_today_kst", lambda: "2026-08-05")
    monkeypatch.setattr(db, "get_fund_reports", lambda n=300: [{"date": "2026-08-05", "code": "FAKEB"}])  # FAKEB 오늘 분석함
    monkeypatch.setattr(db, "get_open_positions", lambda account=None: [{"code": "FAKEC"}])                # FAKEC 보유 중
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    r = aifund.source_bottleneck("US")
    assert r["codes"] == ["FAKEA"]                        # 시드 - 오늘분석(FAKEB) - 보유(FAKEC)
    assert set(r["names"]) == {"FAKEA"}


def test_bottleneck_seed_reads_db_approved_and_backfills_once(tmp_path, monkeypatch):
    # DB approved 시드를 읽는다(로드맵 ②b). 빈 테이블은 하드코딩을 1회 approved 백필.
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "seed.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "_hardcoded_bottleneck_seed", lambda: ["FAKEA", "FAKEB"])
    assert set(aifund._bottleneck_seed()) == {"FAKEA", "FAKEB"}      # 최초 1회 백필 → approved
    # 새 후보는 바로 편입(#172 시드 결재 폐지), 반려는 즉시 제외, 백필은 다시 안 함
    db.add_bottleneck_seed("FAKED", "상류 소재")
    assert set(aifund._bottleneck_seed()) == {"FAKEA", "FAKEB", "FAKED"}   # 자동 편입
    db.decide_bottleneck_seed("FAKEA", "rejected")
    assert set(aifund._bottleneck_seed()) == {"FAKEB", "FAKED"}      # 반려 제외


def test_submit_bottleneck_candidates_auto_approves_no_ntfy(tmp_path, monkeypatch):
    # ②d 산출물 → 워치리스트 바로 편입(#172) + S 내레이션. 오너 ntfy 없음 — 결재는 매수만.
    import db, notifier
    monkeypatch.setenv("DB_PATH", str(tmp_path / "sub.db"))
    db.init_db()
    narrated, notified = [], []
    monkeypatch.setattr(aifund, "_narrate", lambda bot, content, model="rule": narrated.append((bot, content)))
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: notified.append((a, k)))
    added = aifund.submit_bottleneck_candidates(
        [{"ticker": "faked", "rationale": "상류 소재"}, "FAKEF"], source="agent")
    assert set(added) == {"FAKED", "FAKEF"}
    assert db.get_bottleneck_seeds("approved") == ["FAKED", "FAKEF"]  # 바로 편입
    assert db.get_bottleneck_seeds("pending") == []
    assert narrated and narrated[0][0] == "S" and "FAKED" in narrated[0][1]
    assert notified == []                                             # 시드 알림 폐지
    # 중복 제출은 새로 안 올라가고 내레이션도 안 함
    narrated.clear()
    assert aifund.submit_bottleneck_candidates(["FAKED"]) == []
    assert narrated == []


def test_pub_letter_rot13_maps_fund_bots_only():
    assert aifund.pub_letter("A") == "N" and aifund.pub_letter("P") == "C"
    assert aifund.pub_letter("W") == "J" and aifund.pub_letter("H") == "U"
    assert aifund.pub_letter("S") == "F" and aifund.pub_letter("Q") == "D"
    assert aifund.pub_letter("M") == "Z"
    assert aifund.pub_letter("드가자") == "드가자"      # 위원회 한글명 통과
    assert aifund.pub_letter("User") == "User"


def test_merr_macro_note_uses_current_data(tmp_path, monkeypatch):
    # M은 '지금' 지수 데이터를 매크로 렌즈로 읽음 — call_agent 목킹, 벤치마크 최근 2행 주입
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "m.db"))
    db.init_db()
    monkeypatch.setitem(prompts.AGENT_PROFILES, "M", {"system": "매크로 자문"})  # 비공개 페르소나 없는 CI 대비
    monkeypatch.setattr(db, "get_benchmark_snapshots",
                        lambda: [{"date": "2026-08-05", "spy": 500, "qqq": 400},
                                 {"date": "2026-08-06", "spy": 505, "qqq": 396}])
    captured = {}
    def fake(name, system, prompt, timeout=60, model=None, trim=True):
        captured["prompt"] = prompt
        return "유동성은 아직 우호적이지만 밸류 부담이 커진 국면이다."
    monkeypatch.setattr(agents, "call_agent", fake)
    note = aifund._merr_macro_note()
    assert "국면" in note
    assert "S&P500" in captured["prompt"] and "+1.0%" in captured["prompt"]   # 현재 데이터 주입
    assert "과거" in captured["prompt"]                                        # 과거시황 금지 지시


def test_parse_candidates_json_extracts_and_filters():
    # 코드펜스·머리말 섞여도 JSON 배열만 추출, ticker 없는 항목은 버림, 대문자 정규화
    txt = ('여기 후보입니다:\n```json\n'
           '[{"ticker":"faked","rationale":"상류 소재"},'
           '{"rationale":"티커없음"},'
           '{"ticker":"FAKEF","rationale":"실리콘포토닉스"}]\n```')
    out = aifund._parse_candidates_json(txt)
    assert [c["ticker"] for c in out] == ["FAKED", "FAKEF"]
    assert aifund._parse_candidates_json("설명만 있고 JSON 없음") == []


def test_curation_backfills_before_research_preserving_watchlist(tmp_path, monkeypatch):
    # 빈 DB 첫 실행: 큐레이션이 하드코딩 시드를 approved 백필 '먼저' → 워치리스트 보존 + 중복 방지
    import db, agents, notifier
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bf.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "BOTTLENECK_CURATION_ENABLED", True)
    monkeypatch.setattr(aifund, "_hardcoded_bottleneck_seed", lambda: ["FAKEA", "MU"])
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    # 조사 결과에 기존 시드가 섞여도 제외돼야 함
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda s, u, timeout=60, model=None, allowed_tools=None:
                        '[{"ticker":"FAKEA","rationale":"기존"},{"ticker":"NBIS","rationale":"신규"}]')
    r = aifund.run_bottleneck_curation(limit=5)
    assert r["added"] == ["NBIS"]                                       # 기존 시드 제외, 신규만
    assert set(db.get_bottleneck_seeds("approved")) == {"FAKEA", "MU", "NBIS"}  # 백필 보존 + 신규 자동 편입
    assert db.get_bottleneck_seeds("pending") == []


def test_run_bottleneck_curation_noop_when_disabled(monkeypatch):
    monkeypatch.setattr(aifund, "BOTTLENECK_CURATION_ENABLED", False)
    assert aifund.run_bottleneck_curation()["skipped"] == "disabled"


def test_run_bottleneck_curation_researches_excludes_and_queues(tmp_path, monkeypatch):
    import db, agents, notifier
    monkeypatch.setenv("DB_PATH", str(tmp_path / "cur.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "BOTTLENECK_CURATION_ENABLED", True)
    db.add_bottleneck_seed("FAKEA", "이미 다룸", source="manual")   # 제외 대상(agent 아님 — 하루1회 가드 미발동)
    db.decide_bottleneck_seed("FAKEA", "rejected")            # 이미 결재됨 — 재출현 금지 확인용
    narr, noti = [], []
    monkeypatch.setattr(aifund, "_narrate", lambda b, c, model="rule": narr.append((b, c)))
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: noti.append(1))
    # 웹서치 CLI 응답을 목킹: 기존시드(제외)·신규2·TOOLONG(형식탈락)·소문자→대문자
    fake = ('[{"ticker":"FAKEA","rationale":"x"},{"ticker":"FAKED","rationale":"InP"},'
            '{"ticker":"FAKEF","rationale":"포토닉스"},{"ticker":"TOOLONG","rationale":"y"},'
            '{"ticker":"nvda","rationale":"z"}]')
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda sys_, usr, timeout=60, model=None, allowed_tools=None: fake)
    r = aifund.run_bottleneck_curation(limit=5)
    assert set(r["added"]) == {"FAKED", "FAKEF", "NVDA"}          # 기존 시드 제외 · TOOLONG 형식탈락
    assert set(db.get_bottleneck_seeds("approved")) == {"FAKED", "FAKEF", "NVDA"}  # 자동 편입(#172)
    assert narr and not noti                                    # S 내레이션만 — 시드 ntfy 폐지


def test_source_bottleneck_us_only_and_empty_seed(monkeypatch):
    monkeypatch.setattr(aifund, "_bottleneck_seed", lambda: ["FAKEA"])
    monkeypatch.setattr(aifund, "get_cached_codes", lambda: [])
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    assert aifund.source_bottleneck("KRX")["codes"] == []   # 병목 시드는 미장 전용
    monkeypatch.setattr(aifund, "_bottleneck_seed", lambda: [])
    assert aifund.source_bottleneck("US")["codes"] == []    # 시드 없으면 비활성


# 청산 기준 수치는 비공개 모듈에 있다(#285) — 테스트는 실제와 무관한 시험용 선을 주입한다.
_TEST_EXIT_RULE = {"stop": -10.0, "half_at": 30.0, "floor": 5.0}


def _rule_exit_setup(monkeypatch, pos, last_close, rule=_TEST_EXIT_RULE):
    import db, backtest, notifier
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "LARGECAP_EXIT_RULE", rule)
    narrated = []
    monkeypatch.setattr(aifund, "_narrate", lambda bot, c, model="rule": narrated.append(c))
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "_spy_uptrend", lambda: True)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)          # 회사명 조회(네트워크) 차단 — 보유 점검 멘트가 부른다(#302)
    monkeypatch.setattr(db, "get_watchlist", lambda status="watching": [])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [pos])
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {pos["code"]: {"close": [1, last_close]}})
    import notifier as _n
    monkeypatch.setattr(_n, "notify", lambda *a, **k: None)
    sells, partials = [], []
    monkeypatch.setattr(db, "sell_shared_position", lambda pid, price, exit_reasoning="": (sells.append((pid, exit_reasoning)), (0, None))[1])
    monkeypatch.setattr(db, "sell_partial", lambda pid, frac, price, rz="": (partials.append((pid, frac, rz)), (0, None))[1])
    return sells, partials, narrated


def test_exit_rule_stop_loss(monkeypatch):
    # 손절선 터치 → 전량 손절(#219). 공개되는 사유·내레이션에는 선 값이 없다(#289 — tests/test_feed_no_exit_numbers.py)
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 0}
    sells, partials, narrated = _rule_exit_setup(monkeypatch, pos, 89.0)
    r = aifund.run_largecap_execute()
    assert r["sold"] == ["애플"] and not partials
    assert sells == [(9, "룰 손절")]
    assert any(n.startswith("보유 점검") for n in narrated)


def test_exit_rule_half_take_and_trail(monkeypatch):
    # 익절선 도달 → 절반 익절(전량 매도 없음) / 절반 후 바닥선 → 잔량 청산
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 0}
    sells, partials, _ = _rule_exit_setup(monkeypatch, pos, 131.0)
    r = aifund.run_largecap_execute()
    assert partials == [(9, 0.5, "룰 절반 익절")] and not sells and r["sold"] == []
    pos2 = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 1}
    sells2, partials2, _ = _rule_exit_setup(monkeypatch, pos2, 104.0)
    r2 = aifund.run_largecap_execute()
    assert r2["sold"] == ["애플"] and not partials2
    assert sells2 == [(9, "룰 트레일 청산 (절반 익절 후 바닥선)")]


def test_exit_rule_follows_injected_thresholds(monkeypatch):
    # 선은 코드가 아니라 주입된 룰이 정한다 — 같은 가격이 룰에 따라 홀드/손절로 갈린다
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 0}
    sells, partials, _ = _rule_exit_setup(monkeypatch, pos, 95.0)
    assert aifund.run_largecap_execute()["sold"] == [] and not sells and not partials
    tight = {"stop": -3.0, "half_at": 50.0, "floor": 1.0}
    sells2, _, _ = _rule_exit_setup(monkeypatch, pos, 95.0, rule=tight)
    assert aifund.run_largecap_execute()["sold"] == ["애플"] and sells2 == [(9, "룰 손절")]


def test_exit_rule_absent_is_failsafe(monkeypatch, caplog):
    # 비공개 모듈이 없으면(CI·공개 클론) 룰 청산은 꺼진다 — 어떤 가격에도 매도·부분매도 없음, 수치 내레이션 없음
    import logging
    for half, close in ((0, 50.0), (0, 300.0), (1, 50.0)):
        pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": half}
        sells, partials, narrated = _rule_exit_setup(monkeypatch, pos, close, rule=None)
        with caplog.at_level(logging.WARNING, logger="investchat.aifund"):
            assert aifund.run_largecap_execute()["sold"] == []
        assert not sells and not partials
        assert not any("손절" in n or "익절" in n or "%" in n for n in narrated)
    assert "청산 기준 미설정" in caplog.text                  # 조용히 꺼지지 않는다 — 운영 로그에 남는다


def test_pct_label():
    assert aifund._pct_label(-10.0) == "−10%" and aifund._pct_label(30) == "+30%"
    assert aifund._pct_label(-7.5) == "−7.5%" and aifund._pct_label(0) == "+0%"


def test_breakout_reason_omits_numbers_with_or_without_rule(monkeypatch):
    # Q 돌파 진입 사유: 룰이 있든 없든 청산 선 수치를 붙이지 않는다(공개되는 매수 사유, #289)
    import db, backtest
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 0}
    for rule in (_TEST_EXIT_RULE, None):
        _rule_exit_setup(monkeypatch, pos, 110.0, rule=rule)
        monkeypatch.setattr(aifund, "_largecap_universe", lambda: ["NEWB"])
        monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y": {
            "AAPL": {"close": [1, 110.0]}, "NEWB": {"close": [1, 2, 3], "dates": ["d1", "d2", "d3"]}})
        monkeypatch.setattr(aifund, "q_entry_signal", lambda closes, up: "M" if len(closes) == 3 else None)
        monkeypatch.setattr(aifund, "_desk_can_open", lambda acct, n: True)
        monkeypatch.setattr(aifund, "stock_name", lambda c: c)
        monkeypatch.setattr(db, "count_daily_counter", lambda k, d: 0)
        monkeypatch.setattr(db, "incr_daily_counter", lambda k, d: 1)
        monkeypatch.setattr(aifund, "log_decision", lambda *a, **k: None)
        got = {}
        monkeypatch.setattr(aifund, "_submit_buy_approval", lambda *a, **k: got.update(k) or True)
        assert aifund.run_largecap_execute()["bought"] == ["NEWB"]
        assert got["reason"].endswith("청산도 룰이 지킵니다.") and "%" not in got["reason"]


def test_exit_rule_holds_in_range(monkeypatch):
    # 손절선~익절선 사이(절반 전) / 바닥선 위(절반 후)는 홀드
    pos = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 0}
    sells, partials, _ = _rule_exit_setup(monkeypatch, pos, 110.0)
    assert aifund.run_largecap_execute()["sold"] == [] and not sells and not partials
    pos2 = {"id": 9, "code": "AAPL", "symbol": "애플", "entry_price": 100.0, "half_exited": 1}
    sells2, partials2, _ = _rule_exit_setup(monkeypatch, pos2, 115.0)
    assert aifund.run_largecap_execute()["sold"] == [] and not sells2 and not partials2



def test_desk_sizing_follows_private_table():
    # 종목당 금액 = 데스크 시드 × 비중, 보유 상한에서 닫힌다 — 수치는 비공개 표에서만 온다(#297, 여기선 시험값)
    import db
    for desk, rule in aifund.DESK_SIZING.items():
        assert aifund._desk_amount(desk) == db.DESK_SEED * rule["weight"] > 0
        assert aifund._desk_can_open(desk, rule["max"] - 1) and not aifund._desk_can_open(desk, rule["max"])


def test_no_sizing_means_no_new_buys(tmp_path, monkeypatch):
    # 비공개 모듈에 사이징이 없으면(CI·공개 클론·옛 비공개 파일) 신규 매수가 나가지 않는다 — 예시 비중으로 대신 사지 않는다
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "nosize.db"))
    db.init_db(); db.ensure_desk_accounts()
    monkeypatch.setattr(aifund, "DESK_SIZING", None)
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", False)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    assert aifund._desk_amount("대형주") == 0.0 and not aifund._desk_can_open("대형주", 0)
    ok = aifund._submit_buy_approval("발굴주", "발굴주", "TESTCO", "TESTCO", 10.0, aifund._desk_amount("발굴주"),
                                     ["S"], "US", reason="테스트")
    assert ok is False
    assert db.get_open_positions(account="발굴주") == [] and db.get_pending_buys() == []


def test_run_largecap_select_resume_skips_done(monkeypatch):
    import db
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "_largecap_sectors", lambda: {"A섹터": ["X"], "B섹터": ["Y", "Z"]})
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(aifund, "_today_kst", lambda: "2026-08-02")
    # A섹터 완전완료, B섹터 합의됨+Y완료 → Z만 새로 분석해야(resume)
    monkeypatch.setattr(db, "get_fund_reports", lambda n=300: [
        {"date": "2026-08-02", "desk": "섹터합의", "name": "A섹터", "code": "섹터:A섹터"},
        {"date": "2026-08-02", "desk": "섹터합의", "name": "B섹터", "code": "섹터:B섹터"},
        {"date": "2026-08-02", "desk": "대형주", "name": "X", "code": "X"},
        {"date": "2026-08-02", "desk": "대형주", "name": "Y", "code": "Y"},
    ])
    cleared = []
    monkeypatch.setattr(db, "clear_watchlist", lambda: cleared.append(1))
    monkeypatch.setattr(aifund, "_sector_opinion", lambda *a, **k: "op")
    monkeypatch.setattr(aifund, "_store_sector_consensus", lambda *a, **k: None)
    analyzed = []
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    def _as(code, name, tk, bot, m="US", brief=None):
        if code not in analyzed:
            analyzed.append(code)
        return ("관망", "")
    monkeypatch.setattr(aifund, "analyze_stock", _as)
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    monkeypatch.setattr(db, "add_to_watch", lambda *a, **k: None)
    aifund.run_largecap_select()
    assert analyzed == ["Z"]      # X(완료섹터)·Y(완료종목) 스킵, Z만
    assert cleared == []          # 합의 있으니 watchlist 안 비움(resume)


def test_compose_buy_report_role_labeled_and_strips_decision():
    # 결재 상세 사유 = 승인 봇별 역할라벨 + 근거 본문([결정] 줄 제거)
    rep = aifund._compose_buy_report(
        ["P", "S"],
        {"P": "PEG 0.9로 저평가.\n[결정] 매수 | 이유: 성장 지속",
         "S": "InP 상류 병목이라 대체 불가.",
         "W": "관망 근거"})               # 미승인 봇(W)은 제외
    assert "성장주 담당 의견 — PEG 0.9로 저평가." in rep
    assert "병목 담당 의견 — InP 상류 병목이라 대체 불가." in rep
    assert "관망" not in rep and "[결정]" not in rep   # 승인봇만 · 결정줄 제거


def test_run_macro_briefing_noop_when_disabled(monkeypatch):
    monkeypatch.setattr(aifund, "MACRO_BRIEFING_ENABLED", False)
    assert aifund.run_macro_briefing()["skipped"] == "disabled"


def test_run_macro_briefing_uses_blog_and_index(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "brief.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "MACRO_BRIEFING_ENABLED", True)
    monkeypatch.setattr(aifund, "_fetch_new_blog_posts", lambda: 0)          # 크롤 목킹
    monkeypatch.setattr(db, "get_recent_blog_posts",
                        lambda since, limit=8: [{"post_date": "2026-08-05", "title": "연준 스탠스", "content": "유동성 축소 관점"}])
    monkeypatch.setattr(db, "get_benchmark_snapshots",
                        lambda: [{"spy": 500, "qqq": 400}, {"spy": 505, "qqq": 396}])
    monkeypatch.setitem(prompts.AGENT_PROFILES, "M", {"system": "거시 자문"})
    cap = {}
    monkeypatch.setattr(agents, "call_agent",
                        lambda name, sys_, usr, timeout=60, model=None, trim=True: (cap.update(p=usr), "오늘 시장은 관망 국면입니다.")[1])
    r = aifund.run_macro_briefing()
    assert r["posts"] == 1 and r["chars"] > 0
    assert "연준 스탠스" in cap["p"] and "S&P500" in cap["p"] and "과거" in cap["p"]   # 블로그+지수+현재기준 지시
    assert db.get_latest_macro_briefing()["content"] == "오늘 시장은 관망 국면입니다."


def test_discovery_observation_mode_registers_not_buys(tmp_path, monkeypatch):
    # OBSERVATION_REQUIRED=True: 매수 판단 → 관찰 등록만(결재도 체결도 안 함)
    import db, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "obs.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "OBSERVATION_REQUIRED", True)
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", True)   # 관찰이 결재보다 먼저
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": ["NVDA"], "catalyst": [], "names": {"NVDA": "NVIDIA"}, "briefing": "b"})
    monkeypatch.setattr(aifund, "source_bottleneck", lambda m="US": {"codes": [], "names": {}})
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    monkeypatch.setattr(aifund, "_business_brief", lambda name, code, biz: ("AI 반도체", True))
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, m="US", brief=None: ({"P": "매수"}.get(bot, "관망"), "PEG 매력"))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    submitted, bought = [], []
    monkeypatch.setattr(aifund, "_submit_buy_approval", lambda *a, **k: (submitted.append(1), True)[1])
    monkeypatch.setattr(db, "buy_shared_position", lambda *a, **k: (bought.append(1), (1, None))[1])
    r = aifund.run_discovery_desk()
    assert submitted == [] and bought == [] and r["buys"] == []   # 결재도 체결도 없음
    obs = db.get_observations("observing")
    assert len(obs) == 1 and obs[0]["code"] == "NVDA" and obs[0]["price_at"] == 100.0
    assert obs[0]["bots"] == "P"


def _obs_env(tmp_path, monkeypatch, price=110.0):
    import db, fetchers, prompts, agents
    monkeypatch.setenv("DB_PATH", str(tmp_path / "rev.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "OBSERVATION_REQUIRED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("현재 패킷", ""))
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: price)
    monkeypatch.setitem(prompts.AGENT_PROFILES, "P", prompts.AGENT_PROFILES.get("P", {"system": "성장주"}))
    return db, agents


def test_observation_review_convinced_submits_with_story(tmp_path, monkeypatch):
    db, agents = _obs_env(tmp_path, monkeypatch)
    oid = db.add_observation("NVDA", "NVIDIA", "발굴주", "US", "P", "· 성장주 담당 의견 — PEG 매력", "AI 반도체", 100.0)
    db.record_observation_review(oid, {"date": "2026-08-06", "price": 105.0,
                                       "verdicts": {"P": "유지"}, "notes": {"P": "아직 지켜봄"}})  # 1회차 완료 상태
    monkeypatch.setattr(agents, "call_agent",
                        lambda name, sys_, usr, timeout=60, model=None, trim=True:
                        "논지 그대로 강해짐.\n[관찰] 확신 | 이유: 실적 가이던스 상향")
    subs = []
    monkeypatch.setattr(aifund, "_submit_buy_approval",
                        lambda desk, acct, name, code, price, amt, bots, m, **k: (subs.append((code, k.get("reason"))), True)[1])
    r = aifund.run_observation_review()
    assert r["convinced"] == ["NVDA"]
    assert db.get_observations("convinced")            # 상태 전이
    code, story = subs[0]
    assert code == "NVDA" and "재점검" in story and "매수를 건의" in story   # 관찰 서사 첨부


def test_observation_review_all_withdraw_drops(tmp_path, monkeypatch):
    db, agents = _obs_env(tmp_path, monkeypatch)
    db.add_observation("XYZ", "Xyz", "발굴주", "US", "P", "논지", "회사", 50.0)
    monkeypatch.setattr(agents, "call_agent",
                        lambda *a, **k: "[관찰] 철회 | 이유: 마진 급락, 논지 훼손")
    subs = []
    monkeypatch.setattr(aifund, "_submit_buy_approval", lambda *a, **k: (subs.append(1), True)[1])
    r = aifund.run_observation_review()
    assert r["dropped"] == ["XYZ"] and subs == []
    assert db.get_observations("dropped") and db.get_observations("observing") == []


def test_observation_review_conviction_too_early_keeps_observing(tmp_path, monkeypatch):
    # 첫 재점검(1회차)에 확신이어도 최소 횟수(2) 전이면 계속 관찰
    db, agents = _obs_env(tmp_path, monkeypatch)
    db.add_observation("ABC", "Abc", "발굴주", "US", "P", "논지", "회사", 10.0)
    monkeypatch.setattr(agents, "call_agent", lambda *a, **k: "[관찰] 확신 | 이유: 좋아짐")
    subs = []
    monkeypatch.setattr(aifund, "_submit_buy_approval", lambda *a, **k: (subs.append(1), True)[1])
    r = aifund.run_observation_review()
    assert r["convinced"] == [] and subs == []
    obs = db.get_observations("observing")[0]
    assert obs["review_count"] == 1                    # 기록은 남고 계속 관찰


# ── Q 지수 스윙 데스크 ──────────────────────────────────
def _idx_series(trend="up"):
    # 장기선 위 상승추세 + 마지막 봉 신고가 (또는 미러)
    if trend == "up":
        return [100 + i * 0.5 for i in range(260)]                  # 단조 상승 → 항상 신고가
    return [230 - i * 0.5 for i in range(260)]                      # 단조 하락 → 항상 신저가


def test_q_index_signal_long_inverse_none():
    assert aifund.q_index_signal(_idx_series("up")) == "long"       # 장기선 위 + 신고가
    assert aifund.q_index_signal(_idx_series("down")) == "inverse"  # 장기선 아래 + 신저가
    flat = [100.0] * 260
    assert aifund.q_index_signal(flat) is None                      # 돌파 없음(신고가=신저가 동시라 장기선 경계)
    assert aifund.q_index_signal([100] * 50) is None                # 데이터 부족


def test_q_index_exit_mirror():
    up, down = _idx_series("up"), _idx_series("down")
    assert aifund.q_index_exit(down, "long") is True                # 롱: 단기선 이탈 → 청산
    assert aifund.q_index_exit(up, "long") is False
    assert aifund.q_index_exit(up, "inverse") is True               # 인버스: 단기선 회복 → 청산
    assert aifund.q_index_exit(down, "inverse") is False


@pytest.mark.skip(reason="Q지수 실험 종료(2026-08-19) — 계좌 은퇴, 코드는 보존")
def test_run_q_index_desk_enters_long_and_inverse(tmp_path, monkeypatch):
    import db, backtest as bt
    monkeypatch.setenv("DB_PATH", str(tmp_path / "qi.db"))
    db.init_db(); db.ensure_desk_accounts()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "Q_INDEX_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    # QQQ 상승(롱 신호) · SPY 하락(인버스 신호)
    data = {"QQQ": {"close": _idx_series("up")}, "PSQ": {"close": _idx_series("down")},
            "SPY": {"close": _idx_series("down")}, "SH": {"close": _idx_series("up")}}
    monkeypatch.setattr(bt, "_fetch", lambda tickers, period="2y": data)
    r = aifund.run_q_index_desk()
    assert set(r["bought"]) == {"QQQ", "SH"}                        # QQQ 롱 + SPY 인버스(SH)
    pos = db.get_open_positions(account="Q지수")
    assert {p["code"] for p in pos} == {"QQQ", "SH"}
    assert db.get_shared_portfolio("Q지수")["balance"] == 10_000_000 - 2 * aifund.Q_INDEX_SLOT
    # 재실행: 이미 보유 → 중복 진입 없음(멱등)
    r2 = aifund.run_q_index_desk()
    assert r2["bought"] == []


@pytest.mark.skip(reason="Q지수 실험 종료(2026-08-19) — 계좌 은퇴, 코드는 보존")
def test_run_q_index_desk_exits_on_reversal(tmp_path, monkeypatch):
    import db, backtest as bt
    monkeypatch.setenv("DB_PATH", str(tmp_path / "qx.db"))
    db.init_db(); db.ensure_desk_accounts()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "Q_INDEX_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    db.buy_shared_position("QQQ", "QQQ", 200.0, 5_000_000, "Q지수 추세 돌파 롱 (QQQ 기준)", "US", account="Q지수")
    data = {"QQQ": {"close": _idx_series("down")}, "PSQ": {"close": _idx_series("up")},
            "SPY": {"close": [100.0] * 260}, "SH": {"close": [100.0] * 260}}
    monkeypatch.setattr(bt, "_fetch", lambda tickers, period="2y": data)
    r = aifund.run_q_index_desk()
    assert "QQQ" in r["sold"]                                       # 단기선 이탈 → 롱 청산
    assert db.get_open_positions(account="Q지수") == [] or \
        all(p["code"] != "QQQ" for p in db.get_open_positions(account="Q지수"))


def test_run_q_index_desk_noop_when_disabled(monkeypatch):
    monkeypatch.setattr(aifund, "Q_INDEX_ENABLED", False)
    assert aifund.run_q_index_desk() == {"bought": [], "sold": []}


def test_narrate_macro_context_reuses_today_briefing(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "mc.db"))
    db.init_db()
    said = []
    monkeypatch.setattr(aifund, "_narrate", lambda b, c, model="rule": said.append((b, c)))
    aifund._narrate_macro_context()                                  # 브리핑 없음 → 침묵
    assert said == []
    db.save_macro_briefing(aifund._today_kst(), "시장은 유동성 대기 국면입니다.\n상세...")
    aifund._narrate_macro_context()                                  # 오늘 브리핑 요지 재사용(LLM 0콜)
    assert said and said[0][0] == "M" and "유동성 대기" in said[0][1]
    db.save_macro_briefing("2000-01-01", "옛날 브리핑")               # 오늘자 아니면 침묵 유지


def test_run_risk_review_digest_and_narration(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "risk.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("엔비디아", "NVDA", 100.0, 5_000_000, "테스트", "US", account="대형주")
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "RISK_OFFICER_ENABLED", True)
    monkeypatch.setitem(prompts.AGENT_PROFILES, "R", {"system": "리스크 오피서"})
    said, cap = [], {}
    monkeypatch.setattr(aifund, "_narrate", lambda b, c, model="rule": said.append((b, c)))
    monkeypatch.setattr(agents, "call_agent",
                        lambda name, sys_, usr, timeout=60, model=None, trim=True:
                        (cap.update(p=usr), "집중도가 높습니다. 현금 완충은 충분합니다.")[1])
    r = aifund.run_risk_review()
    assert r["chars"] > 0
    assert "엔비디아" in cap["p"] and "집중도 상위" in cap["p"]      # 다이제스트에 보유·집중도 포함
    assert said and said[0][0] == "R" and "리스크 점검" in said[0][1]


def test_run_risk_review_noop_when_disabled(monkeypatch):
    monkeypatch.setattr(aifund, "RISK_OFFICER_ENABLED", False)
    assert aifund.run_risk_review()["skipped"] == "disabled"


def test_pub_letter_includes_R():
    assert aifund.pub_letter("R") == "E"


# ── P0 성과 계측 (decision_log · 주간 리포트 · 헬스) ──────────
def test_analyze_stock_logs_decision(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dl.db"))
    db.init_db()
    monkeypatch.setitem(prompts.AGENT_PROFILES, "P", {"system": "성장주 페르소나"})
    monkeypatch.setattr(agents, "call_agent",
                        lambda *a, **k: "PEG 매력적.\n[결정] 매수 | 이유: 성장 지속")
    v, rz = aifund.analyze_stock("NVDA", "NVIDIA", "NVDA", "P", brief=("입력패킷", "사업"))
    assert v == "매수"
    logs = db.get_decision_logs()
    assert len(logs) == 1
    L = logs[0]
    assert (L["bot"], L["code"], L["verdict"], L["source"]) == ("P", "NVDA", "매수", "분석")
    assert L["packet"] == "입력패킷" and len(L["persona_hash"]) == 10   # 재현성: 입력+버전


def test_log_decision_never_raises(monkeypatch):
    # DB가 깨져도 매매 로직에 예외 전파 금지
    import db
    monkeypatch.setattr(db, "add_decision_log", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    aifund.log_decision("분석", "P", "X", "X", "매수", "r")   # 예외 없이 통과해야


def test_ret_after_computes_forward_return():
    dates = [f"2026-08-{d:02d}" for d in range(1, 15)]
    closes = [100 + i for i in range(14)]
    r = aifund._ret_after(dates, closes, "2026-08-03", ndays=5)
    assert abs(r - (107 / 102 - 1)) < 1e-9                      # 판단일 첫 종가 102 → 5거래일 뒤 107
    assert aifund._ret_after(dates, closes, "2026-08-12", ndays=5) is None   # 미래 데이터 부족
    assert aifund._ret_after(dates, closes, "2026-09-01", ndays=5) is None   # 판단일 이후 데이터 없음


def test_run_weekly_report_status_board(tmp_path, monkeypatch):
    # #228 상황판: 계좌·봇 활동·청산 룰 레이더·할 일 섹션 + 재편 분리 표기
    import db, notifier, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "wr.db"))
    db.init_db(); db.ensure_desk_accounts()
    pid, _ = db.buy_shared_position("테스트", "TST", 100.0, 5_000_000, "봇 자율 매수 (Q) · 돌파", "US", account="대형주")
    pid2, _ = db.buy_shared_position("테스트2", "TS2", 100.0, 2_500_000, "발굴주 매수 (S)", "US", account="발굴주")
    db.sell_shared_position(pid2, 90.0, exit_reasoning="룰 손절 (−10%)")
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 110.0)
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "_today_kst", lambda: "2026-10-10")
    monkeypatch.setattr(aifund, "LARGECAP_EXIT_RULE", _TEST_EXIT_RULE)   # 수치는 비공개 — 시험용 선 주입(#285)
    r = aifund.run_weekly_report()
    rep = db.get_latest_weekly_report()
    c = rep["content"]
    assert "상황판" in c and "한 줄 요약" in c
    assert "Q 돌파 매수 1건: TST" in c                      # 이번 주 활동 분류
    assert "청산 룰 레이더 (대형주 — −10% 손절 / +30% 절반 익절 / 절반 후 +5% 바닥)" in c
    assert "TST: +10.0% · 익절선(+30%)까지 20.0%p" in c     # 레이더 — 익절선까지 거리
    assert "매도: TS2 -10.0%" in c
    assert "결재 대기 없음" in c
    assert r["buys"] == 2 and r["sells"] == 1


def test_weekly_report_radar_lines_follow_rule(tmp_path, monkeypatch):
    # 레이더의 세 갈래(손절선까지 여유 · 절반 후 바닥까지 여유) — 거리 계산이 주입된 룰을 따른다
    import db, notifier, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "wr2.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("내림", "DWN", 100.0, 5_000_000, "Q 타이밍 승인", "US", account="대형주")
    pid, _ = db.buy_shared_position("절반", "HLF", 100.0, 5_000_000, "Q 타이밍 승인", "US", account="대형주")
    db.sell_partial(pid, 0.5, 140.0, "룰 절반 익절 (+30%)")
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: {"DWN": 96.0, "HLF": 112.0}[c])
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "LARGECAP_EXIT_RULE", _TEST_EXIT_RULE)
    aifund.run_weekly_report()
    c = db.get_latest_weekly_report()["content"]
    assert "DWN: -4.0% · 손절선(−10%)까지 여유 6.0%p" in c
    assert "HLF: +12.0% · 절반 익절 완료 — 잔량 바닥(+5%)까지 여유 7.0%p" in c


def test_weekly_report_without_private_rule_is_generic(tmp_path, monkeypatch):
    # 비공개 모듈이 없으면 상황판에 수치가 없다 — 선까지 거리는 생략, 꺼져 있다는 경고만
    import db, notifier, fetchers, re
    monkeypatch.setenv("DB_PATH", str(tmp_path / "wr3.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("테스트", "TST", 100.0, 5_000_000, "Q 타이밍 승인", "US", account="대형주")
    pid, _ = db.buy_shared_position("절반", "HLF", 100.0, 5_000_000, "Q 타이밍 승인", "US", account="대형주")
    db.sell_partial(pid, 0.5, 140.0, "룰 절반 익절")
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 110.0)
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "LARGECAP_EXIT_RULE", None)
    aifund.run_weekly_report()
    c = db.get_latest_weekly_report()["content"]
    radar = c[c.index("■ 청산 룰 레이더"):c.index("■ 사장님 할 일")]
    assert "청산 기준 미설정" in radar
    assert "TST: +10.0% · 보유" in radar and "HLF: +10.0% · 절반 익절 완료" in radar
    assert "까지" not in radar and "손절선" not in radar and "익절선" not in radar
    assert not re.search(r"[−+-]\d+(\.\d+)?%(?!p)", radar.replace("+10.0%", ""))   # 포지션 손익 외의 퍼센트 수치 없음



def test_record_fetch_counts_and_returns_today(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "fh.db"))
    db.init_db()
    assert db.record_fetch("price", True) == (1, 0)
    assert db.record_fetch("price", False) == (1, 1)
    assert db.record_fetch("price", False) == (1, 2)
    rows = db.get_fetch_health()
    assert rows[0]["ok"] == 1 and rows[0]["fail"] == 2


# ── 워크데이 모델 ──────────────────────────────────────
def test_deep_study_parses_survive_and_withdraw(monkeypatch):
    import agents, prompts
    monkeypatch.setitem(prompts.AGENT_PROFILES, "P", {"system": "성장주"})
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "log_decision", lambda *a, **k: None)
    monkeypatch.setattr(agents, "call_agent", lambda *a, **k: "반박 검토.\n[딥스터디] 유지 | 이유: 논지 견고")
    ok, note = aifund._deep_study("P", "NVDA", "NVIDIA", "첫 논지", ("패킷", ""))
    assert ok is True and "반박 검토" in note                    # note = 검토 본문(결론 줄 제외)
    monkeypatch.setattr(agents, "call_agent", lambda *a, **k: "[딥스터디] 철회 | 이유: 밸류 부담이 더 셈")
    ok, _ = aifund._deep_study("P", "NVDA", "NVIDIA", "첫 논지", ("패킷", ""))
    assert ok is False
    monkeypatch.setattr(agents, "call_agent", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    ok, note = aifund._deep_study("P", "NVDA", "NVIDIA", "첫 논지", ("패킷", ""))
    assert ok is True and note == ""                             # 스터디 실패는 차단 사유 아님


def test_workday_deep_study_withdraw_blocks_observation(tmp_path, monkeypatch):
    import db, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "wd.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "WORKDAY_ENABLED", True)
    monkeypatch.setattr(aifund, "OBSERVATION_REQUIRED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": ["NVDA"], "catalyst": [], "names": {"NVDA": "NVIDIA"}, "briefing": "b"})
    monkeypatch.setattr(aifund, "source_bottleneck", lambda m="US": {"codes": [], "names": {}})
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("", ""))
    monkeypatch.setattr(aifund, "_business_brief", lambda name, code, biz: ("소개", True))
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, m="US", brief=None: ({"P": "매수"}.get(bot, "관망"), "r"))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    monkeypatch.setattr(aifund, "_deep_study", lambda *a, **k: (False, ""))   # 반박에 무너짐
    aifund.run_discovery_desk()
    assert db.get_observations("observing") == []                # 관찰 등록 차단
    monkeypatch.setattr(aifund, "_deep_study", lambda *a, **k: (True, "버팀"))
    aifund.run_discovery_desk()
    assert len(db.get_observations("observing")) == 1            # 통과 시 관찰 등록


def test_run_workday_runs_morning_block_and_clocks_out(monkeypatch):
    calls = []
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "WORKDAY_ENABLED", True)
    monkeypatch.setattr(aifund, "_workday_date", None)
    monkeypatch.setattr(aifund, "WORKDAY_END_HOUR", 0)           # 루프 즉시 종료(퇴근)
    for fn in ("run_macro_briefing", "run_bottleneck_curation", "run_largecap_cycle",
               "run_j_index_review", "run_q_index_desk", "run_risk_review"):
        monkeypatch.setattr(aifund, fn, (lambda n: lambda *a, **k: calls.append(n))(fn))
    said = []
    monkeypatch.setattr(aifund, "_narrate", lambda b, c, model="rule": said.append(c))
    r = aifund.run_workday()
    assert calls == ["run_macro_briefing", "run_bottleneck_curation", "run_largecap_cycle",
                     "run_j_index_review", "run_q_index_desk", "run_risk_review"]   # 아침 블록 순서
    assert r["rounds"] == 0 and any("퇴근" in c for c in said)
    monkeypatch.setattr(aifund, "WORKDAY_ENABLED", False)
    assert aifund.run_workday()["skipped"] == "disabled"


def test_run_workday_lock_prevents_double(monkeypatch):
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "WORKDAY_ENABLED", True)
    assert aifund._workday_lock.acquire(blocking=False)
    try:
        assert aifund.run_workday()["skipped"] == "already_working"   # 근무 중 재진입 no-op
    finally:
        aifund._workday_lock.release()


def test_seed_track_injects_owner_frame(tmp_path, monkeypatch):
    # S픽(시드)은 분석 패킷에 '병목 워치리스트' 프레임 주입 — A픽은 미주입(기존 잣대)
    import db, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "sf.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": ["PEP"], "catalyst": [], "names": {"PEP": "PepsiCo"}, "briefing": "b"})
    monkeypatch.setattr(aifund, "source_bottleneck", lambda m="US": {"codes": ["POET"], "names": {"POET": "POET"}})
    monkeypatch.setattr(aifund, "_s_sourcing_note", lambda *a, **k: "note")
    monkeypatch.setattr(aifund, "build_research_brief", lambda code, name, tk, m="US": ("재무패킷", ""))
    monkeypatch.setattr(aifund, "_business_brief", lambda name, code, biz: ("소개", True))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    seen = {}
    def rec(code, name, tk, bot, m="US", brief=None):
        seen[(code, bot)] = (brief or ("", ""))[0]; return "관망", ""
    monkeypatch.setattr(aifund, "analyze_stock", rec)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 10.0)
    aifund.run_discovery_desk()
    assert "[병목 워치리스트]" in seen[("POET", "S")]               # 시드 → 프레임 주입
    assert "병목 워치리스트" not in seen[("PEP", "P")]              # A픽 → 기존 잣대 유지


def test_curation_prompt_is_frontier_anchored():
    # #184: 병목의 근원 = '최전선 기술 전환'. #131의 다트렌드 분산 강제는 폐지(원 방법론과 정반대였음).
    p = aifund._CURATION_SYS
    assert "최전선" in p and "참치 말고 깻잎" in p
    for kw in ("[수요폭발]", "[기술도약]", "[공급제약]"):   # 사이클 3유형 분류
        assert kw in p
    assert "배제 룰" in p and "편승" in p and "유동성 함정" in p   # 외부 스킬 차용 배제 룰
    assert "기관 커버리지" in p                                    # 기관 개시 가점
    assert "1차 소스" in p and "옮겨 다닌다" in p                   # 원 방법론 보존
    assert "편중 금지" not in p and "최대 2개" not in p             # 옛 분산 강제 제거 확인


# ── 우선순위 큐: 사용자 채팅 시 워크데이 선점 ──────────────
def test_user_active_reads_orchestrator(monkeypatch):
    import orchestrator
    monkeypatch.setattr(orchestrator, "is_user_active", lambda: True)
    assert aifund._user_active() is True
    monkeypatch.setattr(orchestrator, "is_user_active", lambda: False)
    assert aifund._user_active() is False


def test_discovery_desk_yields_mid_round_to_user(tmp_path, monkeypatch):
    # 라운드 중이라도 사용자가 활성이면 후보 루프를 즉시 중단(분석 안 함)
    import db, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "yield.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "source_today",
                        lambda m="US", quota=None: {"new": ["NVDA", "AAPL"], "catalyst": [], "names": {}, "briefing": "b"})
    monkeypatch.setattr(aifund, "source_bottleneck", lambda m="US": {"codes": [], "names": {}})
    monkeypatch.setattr(aifund, "_user_active", lambda: True)          # 손님 도착
    analyzed = []
    monkeypatch.setattr(aifund, "analyze_stock", lambda *a, **k: analyzed.append(1) or ("관망", ""))
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("", ""))
    r = aifund.run_discovery_desk()
    assert analyzed == [] and r["buys"] == []                         # 즉시 양보 — 아무 분석 안 함


def test_yield_to_user_narrates_once_per_window(monkeypatch):
    said = []
    monkeypatch.setattr(aifund, "_narrate", lambda b, c, model="rule": said.append(c))
    monkeypatch.setattr(aifund, "_user_yield_narrated", 0.0)
    aifund._yield_to_user_once(); aifund._yield_to_user_once()         # 연속 2회
    assert len(said) == 1 and "집중" in said[0]                        # 한 번만(스팸 방지)


def test_workday_yields_to_user_instead_of_rounds(monkeypatch):
    # 사용자 활성이면 run_discovery_cycle 대신 양보(라운드 안 돎)
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "WORKDAY_ENABLED", True)
    monkeypatch.setattr(aifund, "_workday_date", None)
    monkeypatch.setattr(aifund, "WORKDAY_END_HOUR", 24)               # 루프 진입(실행 시각 무관 — 항상 hour<24)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    for fn in ("run_macro_briefing", "run_bottleneck_curation", "run_largecap_cycle",
               "run_j_index_review", "run_q_index_desk", "run_risk_review"):
        monkeypatch.setattr(aifund, fn, lambda *a, **k: None)
    import agents
    monkeypatch.setattr(agents, "is_claude_token_exhausted", lambda: False)
    monkeypatch.setattr(aifund, "_user_active", lambda: True)
    cycles, yields = [], []
    monkeypatch.setattr(aifund, "run_discovery_cycle", lambda *a, **k: cycles.append(1))
    monkeypatch.setattr(aifund, "_yield_to_user_once", lambda: yields.append(1))
    def stop_sleep(_s):                                              # 첫 양보 sleep에서 루프 탈출
        raise KeyboardInterrupt
    monkeypatch.setattr(aifund._time, "sleep", stop_sleep)
    try:
        aifund.run_workday()
    except KeyboardInterrupt:
        pass
    assert cycles == [] and yields == [1]                            # 라운드 대신 양보


# ── 관찰 하루 1회 + 만료 ────────────────────────────────
def test_reviewed_today_and_days_helpers():
    import json
    obs = {"reviews": json.dumps([{"date": "2026-08-17"}, {"date": "2026-08-18"}]),
           "started_at": "2026-08-12 09:00:00"}
    assert aifund._reviewed_today(obs, "2026-08-18") is True      # 오늘 이미 봄
    assert aifund._reviewed_today(obs, "2026-08-19") is False     # 새 날
    assert aifund._observation_days(obs, "2026-08-19") == 7
    assert aifund._observation_expired(obs, "2026-08-19") is True   # 7일 상한
    assert aifund._observation_expired(obs, "2026-08-15") is False


def test_observation_review_skips_same_day(tmp_path, monkeypatch):
    # 하루 1회 규칙: 같은 날 두 번째 라운드는 LLM 호출 없이 스킵
    import db, agents
    monkeypatch.setenv("DB_PATH", str(tmp_path / "od.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "OBSERVATION_REQUIRED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("pkt", ""))
    import fetchers
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda *a, **k: 100.0)
    calls = []
    monkeypatch.setattr(agents, "call_agent",
                        lambda *a, **k: (calls.append(1), "[관찰] 유지 | 이유: 더 봄")[1])
    db.add_observation("NVDA", "NVIDIA", "발굴주", "US", "S", "논지", "회사", 100.0)
    r1 = aifund.run_observation_review()
    assert r1["reviewed"] == ["NVDA"] and len(calls) == 1          # 첫 라운드: 점검함
    r2 = aifund.run_observation_review()
    assert r2["reviewed"] == [] and len(calls) == 1                # 같은 날 두 번째: 스킵(LLM 0콜)


def test_observation_expires_after_max_days(tmp_path, monkeypatch):
    import db, agents
    monkeypatch.setenv("DB_PATH", str(tmp_path / "oe.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "OBSERVATION_REQUIRED", True)
    monkeypatch.setattr(aifund, "OBSERVATION_MAX_DAYS", 7)
    said = []
    monkeypatch.setattr(aifund, "_narrate", lambda b, c, model="rule": said.append(c))
    calls = []
    monkeypatch.setattr(agents, "call_agent", lambda *a, **k: (calls.append(1), "[관찰] 유지")[1])
    db.add_observation("OLD", "Old Co", "발굴주", "US", "S", "논지", "회사", 10.0)
    with db._conn() as con:                                        # 시작일을 8일 전으로 조작
        con.execute("UPDATE observation SET started_at='2026-08-01 00:00:00' WHERE code='OLD'")
    monkeypatch.setattr(aifund, "_today_kst", lambda: "2026-08-09")
    r = aifund.run_observation_review()
    assert r["dropped"] == ["OLD"] and calls == []                 # 만료 철회(LLM 호출 없이)
    assert db.get_observations("dropped") and any("결정 못 하는 것도 결정" in x for x in said)


def test_largecap_watch_carries_bot_thesis(tmp_path, monkeypatch):
    # 대형주: 선정 시 봇별 논지를 관심종목에 저장 → 결재 사유로 전달(정형 97자 대체)
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "lw.db"))
    db.init_db()
    db.add_to_watch("NVDA", "NVIDIA", "P,H",
                    thesis="· 성장주 담당 의견 — PEG 0.9로 저평가\n· 실적 담당 의견 — EPS +40% 지속")
    w = db.get_watchlist("watching")[0]
    assert "PEG 0.9" in w["thesis"] and "실적 담당" in w["thesis"]
    db.add_to_watch("NVDA", "NVIDIA", "W", thesis="· 가치 담당 의견 — 해자 견고")   # 재선정 시 갱신
    assert "해자 견고" in db.get_watchlist("watching")[0]["thesis"]


def test_largecap_execute_uses_thesis_in_approval(tmp_path, monkeypatch):
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())   # 돌파 스캔(#221) 격리
    import db, backtest as bt
    monkeypatch.setenv("DB_PATH", str(tmp_path / "le.db"))
    db.init_db(); db.ensure_desk_accounts()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "_q_say", lambda *a, **k: "돌파 신호")
    monkeypatch.setattr(aifund, "_spy_uptrend", lambda: True)
    monkeypatch.setattr(aifund, "q_veto", lambda closes, up: (False, ""))
    monkeypatch.setattr(aifund, "_report_summary", lambda code: "AI 반도체 회사")
    db.add_to_watch("NVDA", "NVIDIA", "P,H", thesis="· 성장주 담당 의견 — PEG 0.9 저평가에 스토리 명확")
    monkeypatch.setattr(bt, "_fetch", lambda codes, period="2y": {"NVDA": {"close": [100.0 + i for i in range(260)]}})
    captured = {}
    monkeypatch.setattr(aifund, "_submit_buy_approval",
                        lambda desk, acct, name, code, price, amt, bots, m, **k: (captured.update(k), True)[1])
    aifund.run_largecap_execute()
    assert "PEG 0.9 저평가" in captured["reason"]              # 봇 논지가 결재 사유에 실림
    assert "진입 타이밍" in captured["reason"]                  # 타이밍 안내도 유지
    assert captured["q_comment"] == "돌파 신호"


# ── 결재 질문 → 봇 추가 검토 ──────────────────────────
def test_add_pending_buy_qna_appends(tmp_path, monkeypatch):
    import db, json
    monkeypatch.setenv("DB_PATH", str(tmp_path / "qna.db"))
    db.init_db()
    pid = db.add_pending_buy("Mueller", "MWA", "발굴주", "발굴주", "US", 2_500_000, 26.0, "S", "d", "r", None)
    assert db.add_pending_buy_qna(pid, "수요는 왜 오르나?", "노후 상수도관 교체 때문입니다.") is True
    db.add_pending_buy_qna(pid, "경쟁사는?", "소수 업체 과점입니다.")
    arr = json.loads(db.get_pending_buy(pid)["qna"])
    assert len(arr) == 2 and arr[0]["q"] == "수요는 왜 오르나?" and "상수도관" in arr[0]["a"]
    assert arr[1]["q"] == "경쟁사는?" and arr[0].get("at")          # 시각 기록
    assert db.add_pending_buy_qna(99999, "x", "y") is False          # 없는 결재


def test_answer_approval_question_reviews_and_records(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "aq.db"))
    db.init_db()
    pid = db.add_pending_buy("Mueller Water", "MWA", "발굴주", "발굴주", "US", 2_500_000, 26.0,
                             "S", "수도 인프라", "· 병목 담당 의견 — 밸브 과점", None)
    monkeypatch.setitem(prompts.AGENT_PROFILES, "S", {"system": "병목"})
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("현재 재무", ""))
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    cap = {}
    monkeypatch.setattr(agents, "call_agent",
                        lambda bot, sys_, prompt, **k: (cap.update(bot=bot, p=prompt),
                                                        "노후관 교체와 EPA 시한 때문입니다. 논지는 강화됩니다.")[1])
    r = aifund.answer_approval_question(pid, "수도관 수요는 지금 왜 올라가나요?")
    assert r["ok"] is True and "EPA" in r["answer"]
    assert r["bot"] == "F"                                   # 공개 이니셜(ROT13)로 반환
    assert cap["bot"] == "S"                                 # 담당(찬성) 봇이 답변
    assert "수도관 수요는 지금 왜" in cap["p"] and "현재 재무" in cap["p"]   # 질문+최신데이터 주입
    assert "매수 사유" in cap["p"]                            # 기존 사유도 문맥에
    import json
    saved = json.loads(db.get_pending_buy(pid)["qna"])
    assert len(saved) == 1 and "EPA" in saved[0]["a"]         # 결재에 누적 기록
    assert db.get_pending_buy(pid)["status"] == "pending"     # 결재 상태는 그대로


def test_answer_approval_question_handles_failure(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "aqf.db"))
    db.init_db()
    pid = db.add_pending_buy("X", "XX", "발굴주", "발굴주", "US", 1, 1.0, "S", "", "", None)
    monkeypatch.setitem(prompts.AGENT_PROFILES, "S", {"system": "병목"})
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("", ""))
    monkeypatch.setattr(agents, "call_agent", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("LLM down")))
    assert aifund.answer_approval_question(pid, "질문")["ok"] is False    # 예외 삼키고 실패 반환
    assert aifund.answer_approval_question(99999, "질문")["ok"] is False  # 없는 결재


# ── 성과 분포(멱법칙) 지표 ─────────────────────────────
def test_distribution_section_computes_and_snapshots(tmp_path, monkeypatch):
    import db, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dist.db"))
    db.init_db(); db.ensure_desk_accounts()
    # 멱법칙 형태: 한 종목이 크게 오르고 나머지는 소폭 손실
    db.buy_shared_position("Big Winner", "WIN", 100.0, 2_500_000, "발굴주 매수 (S)", "US", account="발굴주")
    db.buy_shared_position("Meh Co", "MEH", 100.0, 2_500_000, "발굴주 매수 (S)", "US", account="발굴주")
    db.buy_shared_position("Loser Co", "LOSE", 100.0, 2_500_000, "발굴주 매수 (P,W)", "US", account="발굴주")
    monkeypatch.setattr(fetchers, "fetch_position_prices",
                        lambda pos: {"Big Winner": 200.0, "Meh Co": 98.0, "Loser Co": 90.0})
    lines = aifund._distribution_section("2026-08-19")
    txt = "\n".join(lines)
    assert "성과 분포" in txt and "발굴주" in txt
    assert "승률 33%" in txt                      # 3종목 중 1승
    assert "최고 WIN(+100.0%" in txt and "최저 LOSE(-10.0%" in txt
    assert "봇별 픽 성과" in txt and "병목(S)" in txt   # 봇별 분해(역할라벨)
    # 스냅샷 저장 확인(장기 축적)
    snaps = db.get_position_snapshots()
    got = {s["code"]: s for s in snaps}
    assert got["WIN"]["ret_pct"] == 100.0 and got["WIN"]["bots"] == "S"
    assert got["LOSE"]["bots"] == "P,W" and got["LOSE"]["ret_pct"] == -10.0
    assert all(s["date"] == "2026-08-19" for s in snaps)


def test_distribution_section_empty_is_safe(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dist2.db"))
    db.init_db(); db.ensure_desk_accounts()
    lines = aifund._distribution_section("2026-08-19")
    assert "성과 분포" in "\n".join(lines)          # 보유 없어도 안전(섹션만)


# ── 거시 컨텍스트가 종목 판단에 주입되는가 ──────────────
def test_macro_context_uses_today_briefing_only(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "mc2.db"))
    db.init_db()
    assert aifund.macro_context() == ""                       # 브리핑 없으면 빈 문자열
    db.save_macro_briefing("2000-01-01", "옛날 브리핑")
    assert aifund.macro_context() == ""                       # 오늘자 아니면 미사용(과거 시황 방지)
    db.save_macro_briefing(aifund._today_kst(), "**시장 국면**\n유동성 축소 · 지정학 긴장 고조")
    m = aifund.macro_context()
    assert "유동성 축소" in m and "**" not in m               # 마크다운 정리
    assert len(aifund.macro_context(10)) <= 10                # 길이 제한


def test_analysis_prompt_includes_macro_as_context_not_veto():
    p = aifund.build_analysis_prompt("NVIDIA", "NVDA", "재무패킷", "AI 반도체",
                                     macro="지정학 긴장 고조, 유동성 축소 국면")
    assert "지정학 긴장 고조" in p
    assert "참고 맥락" in p and "기계적으로 관망하지 말고" in p    # 거시는 재료지 차단 스위치 아님
    assert "수혜/무관/역풍" in p                                # 종목 위치를 판단하게
    p2 = aifund.build_analysis_prompt("X", "X", "패킷")          # 거시 없으면 섹션 자체가 없음
    assert "시장 환경" not in p2


def test_analyze_stock_injects_macro(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "ais.db"))
    db.init_db()
    db.save_macro_briefing(aifund._today_kst(), "지정학 리스크 확대 국면입니다.")
    monkeypatch.setitem(prompts.AGENT_PROFILES, "S", {"system": "병목"})
    cap = {}
    monkeypatch.setattr(agents, "call_agent",
                        lambda bot, sys_, prompt, **k: (cap.update(p=prompt), "[결정] 관망 | 이유: x")[1])
    aifund.analyze_stock("NVDA", "NVIDIA", "NVDA", "S", brief=("패킷", "사업"))
    assert "지정학 리스크 확대" in cap["p"]                     # 종목 판단에 거시가 실림


# ── q_veto 단기선 대칭(사자마자 청산 방지) ──────────────────
def _series(px, short_target, long_target):
    """마지막 종가 px, 단기선≈short_target, 장기선≈long_target인 시계열 구성. 기간은 주입된 타이밍 기준에서."""
    import backtest as bt
    n_s, n_l = bt.TIMING_RULE["ma_short"], bt.TIMING_RULE["ma_long"]
    head = [long_target * 2 - short_target] * (n_l - n_s)     # 장기선을 목표치로 끌어올릴 값
    tail = [short_target] * (n_s - 1)
    return head + tail + [px]


def _two_lines(closes):
    import backtest as bt
    return bt._sma(closes, bt.TIMING_RULE["ma_short"]), bt._sma(closes, bt.TIMING_RULE["ma_long"])


def test_q_veto_blocks_between_the_two_lines():
    """두 선 사이(장기선 위·단기선 아래)는 매수 차단 — 청산 조건과 동시 충족되던 회전 방지."""
    closes = _series(px=100.0, short_target=110.0, long_target=90.0)
    s_short, s_long = _two_lines(closes)
    assert closes[-1] < s_short and closes[-1] > s_long     # 전제: 두 선 사이
    veto, why = aifund.q_veto(closes, True)
    assert veto is True and why.startswith("단기 추세선 아래")


def test_q_veto_passes_above_both():
    closes = _series(px=130.0, short_target=110.0, long_target=90.0)
    s_short, s_long = _two_lines(closes)
    assert closes[-1] > s_short and closes[-1] > s_long
    assert aifund.q_veto(closes, True) == (False, "")


def test_q_veto_long_line_takes_precedence():
    closes = _series(px=50.0, short_target=110.0, long_target=90.0)
    veto, why = aifund.q_veto(closes, True)
    assert veto is True and why.startswith("장기 추세선 아래")   # 더 심각한 사유 우선
    assert aifund.q_veto(closes, False)[1].startswith("약세장")   # 시장 필터가 최우선


def test_timing_without_private_rule_blocks_instead_of_guessing(monkeypatch):
    # 지표 기준이 없으면(비공개 모듈에 값 없음) 판정하지 않는다 — 매수는 막고, 신호는 내지 않는다(#297)
    import backtest as bt
    closes = _series(px=130.0, short_target=110.0, long_target=90.0)     # 기준이 있으면 통과하는 자리
    up = [100 + i * 0.5 for i in range(300)]
    monkeypatch.setattr(bt, "_fetch_bench", lambda *a, **k: {"close": up})
    assert aifund._spy_uptrend() is True and aifund.q_index_signal(up) == "long" and bt.trend_entry(up, True)
    monkeypatch.setattr(bt, "TIMING_RULE", None)
    assert aifund.q_veto(closes, True) == (True, "타이밍 기준 미설정")
    assert aifund._spy_uptrend() is False                                # 시장 필터도 '약세'로 본다
    assert aifund.q_index_signal(up) is None and aifund.q_index_exit(up[::-1], "long") is False
    assert bt.trend_entry(up, True) is False and bt.trend_exit(up[::-1]) is False
    assert bt.market_uptrend_dates({"close": up, "dates": list(range(300))}) == set()
    assert aifund._q_snapshot(up).startswith("현재가 ")                   # 멘트 재료는 나오되 기준 없이


# ── J 전용 지수 풀 ────────────────────────────────────
def test_j_index_prompt_uses_market_lens_not_stock_lens():
    p = aifund._j_index_prompt("EWJ", "일본", "PER 15배 · PBR 1.2", macro="유동성 축소")
    assert "일본 지수 ETF (EWJ)" in p
    assert "시장 전체 밸류에이션" in p and "통화·정치·규제" in p and "미국 대비 상대 매력" in p
    assert "해자·경영진 대신" in p              # 개별주 잣대 배제 명시
    assert "유동성 축소" in p                   # 거시 주입
    assert "[결정] 관망 | 이유:" in p           # 출력 포맷 강제


def test_j_index_review_picks_only_on_buy(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jidx.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("지수 패킷", ""))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setitem(prompts.AGENT_PROFILES, "W", {"system": "가치"})
    monkeypatch.setattr(aifund, "J_INDEX_POOL", {"EWJ": "일본", "MCHI": "중국"})
    monkeypatch.setattr(aifund, "J_ASSET_POOL", {})
    monkeypatch.setattr(aifund, "J_INDEX_QUOTA", 2)
    verdicts = {"EWJ": "[결정] 매수 | 이유: PER 15배로 미국 대비 싸다",
                "MCHI": "[결정] 관망 | 이유: 정치 리스크가 밸류 할인 정당화"}
    monkeypatch.setattr(agents, "call_agent",
                        lambda bot, sys_, prompt, **k: next(v for k2, v in verdicts.items() if k2 in prompt))
    r = aifund.run_j_index_review()
    assert set(r["reviewed"]) == {"EWJ", "MCHI"}
    assert r["picked"] == ["EWJ"]                        # 매수 판단만 관심종목行
    w = {x["code"]: x for x in db.get_watchlist("watching")}
    assert "EWJ" in w and "MCHI" not in w
    assert w["EWJ"]["approved_by"] == "W" and "PER 15배" in (w["EWJ"]["thesis"] or "")
    logs = [x for x in db.get_decision_logs() if x["source"] == "지수검토"]
    assert len(logs) == 2                                # 판단 기록(채점 가능)


def test_j_index_review_skips_held_and_done(tmp_path, monkeypatch):
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jidx2.db"))
    db.init_db(); db.ensure_desk_accounts()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "J_INDEX_POOL", {"EWJ": "일본"})
    monkeypatch.setattr(aifund, "J_ASSET_POOL", {})
    db.buy_shared_position("일본 지수", "EWJ", 95.0, 5_000_000, "t", "US", account="대형주")
    called = []
    monkeypatch.setattr(agents, "call_agent", lambda *a, **k: called.append(1) or "[결정] 매수")
    r = aifund.run_j_index_review()
    assert r["reviewed"] == [] and called == []          # 이미 보유 → 검토 안 함(토큰 절약)


# ── J 실물자산·채권 풀 (금·은 등) ──────────────────────
def test_j_asset_prompt_uses_real_asset_lens_not_equity_lens():
    p = aifund._j_asset_prompt("GLD", "금", "현재가 423.36", macro="실질금리 하락")
    assert "금 (GLD)" in p and "주식이 아닌 대체 자산" in p
    assert "실질금리·통화가치" in p and "역사적 위치" in p
    assert "해자·ROE·PER로 보지 마라" in p        # 기업 잣대 배제
    assert "현금보다 나은가" in p                  # 대안은 현금이라는 기준점
    assert "실질금리 하락" in p
    assert "[결정] 관망 | 이유:" in p


def test_j_review_mixes_assets_with_indices(tmp_path, monkeypatch):
    """금·은 같은 대체 자산도 같은 검토 흐름을 타되, 자산군 프롬프트로 평가된다."""
    import db, agents, prompts
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jasset.db"))
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("패킷", ""))
    monkeypatch.setattr(aifund, "_store_report", lambda *a, **k: None)
    monkeypatch.setitem(prompts.AGENT_PROFILES, "W", {"system": "가치"})
    monkeypatch.setattr(aifund, "J_INDEX_POOL", {"EWJ": "일본"})
    monkeypatch.setattr(aifund, "J_ASSET_POOL", {"GLD": "금"})
    monkeypatch.setattr(aifund, "J_INDEX_QUOTA", 1)
    monkeypatch.setattr(aifund, "J_ASSET_QUOTA", 1)
    seen = {}

    def _agent(bot, sys_, prompt, **k):
        if "GLD" in prompt:
            seen["asset"] = prompt
            return "[결정] 매수 | 이유: 실질금리 하락 국면"
        seen["index"] = prompt
        return "[결정] 관망 | 이유: 고평가"

    monkeypatch.setattr(agents, "call_agent", _agent)
    r = aifund.run_j_index_review()
    assert set(r["reviewed"]) == {"EWJ", "GLD"}
    assert r["picked"] == ["GLD"]
    assert "해자·ROE·PER로 보지 마라" in seen["asset"]      # 자산군 렌즈
    assert "시장 전체 밸류에이션" in seen["index"]           # 지수 렌즈(섞이지 않음)
    w = {x["code"]: x for x in db.get_watchlist("watching")}
    assert w["GLD"]["name"] == "금"                         # 지수처럼 "금 지수"로 안 붙음


def test_holdings_watch_gates_discovery_paths(monkeypatch):
    # 확정 모드(#186): 신규 발굴·큐레이션·관찰 전부 휴면
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "HOLDINGS_WATCH_MODE", True)
    monkeypatch.setattr(aifund, "BOTTLENECK_CURATION_ENABLED", True)
    monkeypatch.setattr(aifund, "OBSERVATION_REQUIRED", True)
    assert aifund.run_discovery_desk("US")["skipped"] == "holdings_watch"
    assert aifund.run_bottleneck_curation()["skipped"] == "holdings_watch"
    assert aifund.run_observation_review("US")["skipped"] == "holdings_watch"


def test_holdings_watch_review_news_frame_and_daily_guard(tmp_path, monkeypatch):
    # 뉴스 워치: 논지+뉴스 프레임 주입, 종목당 내레이션 1줄, 하루 1회 가드, 매도 판정 시 청산
    import db, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "hw.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("TESTCO", "TESTCO", 10.0, 2_500_000, "병목 논지 (S)", "US", account="발굴주")
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "HOLDINGS_WATCH_MODE", True)
    monkeypatch.setattr(aifund, "_watch_review_date", None)
    narrated = []
    monkeypatch.setattr(aifund, "_narrate", lambda bot, c, model="rule": narrated.append(c))
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("재무패킷", ""))
    monkeypatch.setattr(fetchers, "fetch_ticker_news", lambda c, **k: ["[매체] 수주 공시 (09-22)"])
    seen = {}
    def fake_analyze(code, name, tk, bot, market="US", brief=None):
        seen["brief"] = (brief or ("", ""))[0]
        return "관망", "[결정] 관망 | 논지 유지 — 수주 견조"
    monkeypatch.setattr(aifund, "analyze_stock", fake_analyze)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 10.0)
    out = aifund.run_discovery_review("US")
    assert out["sells"] == []
    assert "보유 점검·뉴스 워치" in seen["brief"] and "수주 공시" in seen["brief"]
    assert "병목 논지" in seen["brief"]                       # 매수 당시 논지 주입
    assert narrated and "보유 점검" in narrated[0]            # 피드 한 줄
    assert aifund.run_discovery_review("US")["skipped"] == "already_today"   # 하루 1회
    # 매도 판정 → 청산
    monkeypatch.setattr(aifund, "_watch_review_date", None)
    monkeypatch.setattr(aifund, "analyze_stock", lambda *a, **k: ("매도", "[결정] 매도 | 논지 훼손"))
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 8.0)
    assert aifund.run_discovery_review("US")["sells"] == ["TESTCO"]
    assert db.get_open_positions(account="발굴주") == []


def _no_blog_refetch(monkeypatch):
    """짧은 글은 리더가 본문을 다시 받아 온다(실제 블로그 서버) — 테스트 글은 전부 짧다. 그 조회를 막는다(#302)."""
    import blog_fetcher
    monkeypatch.setattr(blog_fetcher, "_fetch_post_content", lambda blog_id, log_no: "")


def _blog_sig_setup(tmp_path, monkeypatch, llm_out):
    import db, agents, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bs.db"))
    db.init_db(); db.ensure_desk_accounts()
    _no_blog_refetch(monkeypatch)
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "BLOG_SIGNAL_ENABLED", True)
    monkeypatch.setattr(aifund, "_blog_buys_date", None)
    monkeypatch.setattr(aifund, "_blog_buys_count", 0)
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())   # 라우팅 Q 게이트(#209) 비켜가기 — 발굴 경로 검증
    monkeypatch.setattr(aifund, "_close_asof", lambda code, d: 100.0)   # as-of 진입가(#215) 네트워크 차단
    _today = aifund._today_kst()                                   # 고정 날짜는 시효 게이트(#207)에 걸리는 시한폭탄
    db.save_blog_post("b", "1", "AI 보안 사고의 행간", _today, "사건 해설 " * 200)
    db.save_blog_post("b", "2", "정상회담 팩트시트의 비밀", _today, "이미 오른 " * 200)
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda s, u, timeout=60, model=None, allowed_tools=None: llm_out)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 100.0)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    return db


def test_blog_signal_buy_candidate_submits_approval(tmp_path, monkeypatch):
    # 결재 큐 동작 검증 — #205 이후 플래그 기본이 환경 의존이라 명시 고정
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", True)
    out = ('[{"title":"AI 보안 사고의 행간","verdict":"매수후보","ticker":"crwd",'
           '"thesis":"사고 이후 보안 지출이 구조적으로 늘어납니다.","note":null},'
           '{"title":"정상회담 팩트시트의 비밀","verdict":"방향메모","ticker":null,'
           '"thesis":null,"note":"정제유 관련주는 이미 반영 — 다음 팩트시트 품목을 먼저 볼 것."}]')
    db = _blog_sig_setup(tmp_path, monkeypatch, out)
    narrated = []
    monkeypatch.setattr(aifund, "_narrate", lambda bot, c, model="rule": narrated.append((bot, c)))
    r = aifund.run_blog_stock_review()
    assert r["submitted"] == ["CRWD"]
    assert len(db.get_pending_buys()) == 1                     # 결재 상신됨(체결 아님)
    assert r["noted"] and any("🧭" in c for b, c in narrated)   # 방향메모는 피드에
    assert aifund.run_blog_stock_review()["posts"] == 0        # 미독 큐 소진 → no-op(#194)


def test_blog_signal_backlog_batches_and_daily_cap(tmp_path, monkeypatch):
    # 미독 큐 배치 소화(최신부터) + 매수후보 하루 3건 글로벌 캡(#194)
    out = ('[{"title":"a","verdict":"매수후보","ticker":"AAA","thesis":"t"},'
           '{"title":"b","verdict":"매수후보","ticker":"BBB","thesis":"t"}]')
    db = _blog_sig_setup(tmp_path, monkeypatch, out)
    for i in range(3, 9):                                      # 아카이브 6편 추가(총 8편)
        db.save_blog_post("b", str(i), f"옛 글 {i}", f"2026-09-{i:02d}", "본문 " * 200)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    r1 = aifund.run_blog_stock_review(batch=5)                 # 1라운드: 5편 소화, 후보 2 상신
    assert r1["posts"] == 5 and set(r1["submitted"]) == {"AAA", "BBB"}
    out2 = out.replace("AAA", "CCC").replace("BBB", "DDD")
    import agents
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda s, u, timeout=60, model=None, allowed_tools=None: out2)
    r2 = aifund.run_blog_stock_review(batch=5)                 # 2라운드: 남은 3편, 캡 3이라 1건만
    assert r2["posts"] == 3 and r2["submitted"] == ["CCC"]
    assert aifund.run_blog_stock_review()["posts"] == 0        # 큐 소진
    monkeypatch.setattr(aifund, "BLOG_SIGNAL_ENABLED", False)
    assert aifund.run_blog_stock_review()["skipped"] == "disabled"


def test_quality_bot_g_wired():
    # G(#203): 대형주 로스터 편입·공개 레터 T·역할 '품질'. 발굴주는 무접촉.
    assert aifund.LARGECAP_BOTS == ["P", "W", "H", "G"]
    assert "G" not in aifund.DISCOVERY_BOTS
    assert aifund.pub_letter("G") == "T"
    assert aifund._ROLE_KO["G"] == "품질"
    from prompts import AGENT_PROFILES
    assert "G" in AGENT_PROFILES and AGENT_PROFILES["G"]["system"]   # CI 더미/로컬 실페르소나 둘 다


def test_approval_off_executes_direct_buy_with_notify(tmp_path, monkeypatch):
    # 결재 해제 모드(#205): _submit_buy_approval이 결재함 대신 즉시 체결 + ntfy
    import db, notifier, risk
    monkeypatch.setenv("DB_PATH", str(tmp_path / "auto.db"))
    db.init_db(); db.ensure_desk_accounts()
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", False)
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(risk, "precheck_buy", lambda *a, **k: (True, "", False))
    sent = []
    monkeypatch.setattr(notifier, "notify", lambda title, body, **k: sent.append((title, body)))
    ok = aifund._submit_buy_approval("발굴주", "발굴주", "TESTCO", "TESTCO", 100.0,
                                     2_500_000, ["M"], "US", reason="블로그 논리 — 보안 지출 구조 증가")
    assert ok
    assert db.get_pending_buys() == []                          # 결재함 안 거침
    held = db.get_open_positions(account="발굴주")
    assert [p["code"] for p in held] == ["TESTCO"]              # 즉시 체결
    assert sent and "🟢 매수" in sent[0][0] and "보안 지출" in sent[0][1]   # ntfy에 이유 포함
    # 중복 매수 방지
    assert aifund._submit_buy_approval("발굴주", "발굴주", "TESTCO", "TESTCO", 100.0,
                                       2_500_000, ["M"], "US", reason="재시도") is False


def test_discovery_sell_sends_notify(tmp_path, monkeypatch):
    import db, notifier, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "sn.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("TESTCO", "TESTCO", 10.0, 2_500_000, "발굴주 매수 (S)", "US", account="발굴주")
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "HOLDINGS_WATCH_MODE", False)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "analyze_stock", lambda *a, **k: ("매도", "논지 깨짐"))
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 9.0)
    sent = []
    monkeypatch.setattr(notifier, "notify", lambda title, body, **k: sent.append(title))
    r = aifund.run_discovery_review("US")
    assert r["sells"] == ["TESTCO"]
    assert any("🔴 매도" in t for t in sent)


def test_discovery_disaster_line_forces_rereview(tmp_path, monkeypatch):
    # #259: 재해선 이하 → 자동 매도가 아니라 입증 책임 전환 재검토 + 오너 알림(선 아래 머무는 동안 1회)
    # 선의 값은 비공개 모듈에 있다(#285) — 여기서는 시험용 선(−30%)을 주입한다
    import db, notifier, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dl.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("TESTCO", "TESTCO", 10.0, 2_000_000, "발굴주 매수 (S)", "US", account="발굴주")
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "HOLDINGS_WATCH_MODE", False)
    monkeypatch.setattr(aifund, "_disaster_alerted", set())
    monkeypatch.setattr(aifund, "DISCOVERY_DISASTER_PCT", -30.0)
    narrated = []
    monkeypatch.setattr(aifund, "_narrate", lambda bot, c, model="rule": narrated.append(c))
    monkeypatch.setattr(aifund, "build_research_brief", lambda *a, **k: ("재무패킷", ""))
    monkeypatch.setattr(fetchers, "fetch_ticker_news", lambda c, **k: [])
    seen = {}
    def fake_analyze(code, name, tk, bot, market="US", brief=None):
        seen["brief"] = (brief or ("", ""))[0] if brief else None
        return seen.get("verdict", "관망"), "[결정] 관망 | 수주잔고 견조 — 논지 유효"
    monkeypatch.setattr(aifund, "analyze_stock", fake_analyze)
    sent = []
    monkeypatch.setattr(notifier, "notify", lambda title, body, **k: sent.append((title, body)))
    # 선 바로 위 → 평소 점검, 재해선 프레임·알림 없음
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 7.1)
    assert aifund.run_discovery_review("US")["sells"] == []
    assert seen["brief"] is None and sent == []
    # 선에 딱 닿음(부동소수점 오차 경계 포함) → 입증 책임 전환 프레임, 보유 유지 + 알림 1회
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 7.0)
    assert aifund.run_discovery_review("US")["sells"] == []
    assert "재해선 재검토" in seen["brief"] and "입증 책임" in seen["brief"]
    assert "재해선 -30%" not in seen["brief"] and "기준선 아래" in seen["brief"]   # 프롬프트에 선 값을 주지 않는다(#289)
    assert "가격 등락 자체는 사유가 아니다" not in seen["brief"]
    assert len(sent) == 1 and "재해선" in sent[0][0] and "보유 유지" in sent[0][1]
    assert any("재해선 재검토" in n for n in narrated)
    assert len(db.get_open_positions(account="발굴주")) == 1          # 자동 매도 아님
    aifund.run_discovery_review("US")
    assert len(sent) == 1                                              # 선 아래 머무는 동안 반복 알림 없음
    # 근거를 못 대면(매도 판정) 청산 + 매도 알림에 재해선 사유
    seen["verdict"] = "매도"
    assert aifund.run_discovery_review("US")["sells"] == ["TESTCO"]
    assert db.get_open_positions(account="발굴주") == []
    assert "🔴 매도" in sent[-1][0] and "재해선" in sent[-1][1]


def test_discovery_disaster_line_absent_is_failsafe(tmp_path, monkeypatch):
    # 비공개 모듈이 없으면 재해선은 없다 — 아무리 빠져도 재검토 프레임·알림이 발동하지 않고 평소 점검만 돈다
    import db, notifier, fetchers
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dl2.db"))
    db.init_db(); db.ensure_desk_accounts()
    db.buy_shared_position("TESTCO", "TESTCO", 10.0, 2_000_000, "발굴주 매수 (S)", "US", account="발굴주")
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "HOLDINGS_WATCH_MODE", False)
    monkeypatch.setattr(aifund, "_disaster_alerted", set())
    monkeypatch.setattr(aifund, "DISCOVERY_DISASTER_PCT", None)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    seen = {}
    monkeypatch.setattr(aifund, "analyze_stock",
                        lambda code, name, tk, bot, market="US", brief=None: (seen.update(brief=brief), ("관망", "[결정] 관망 | 유지"))[1])
    sent = []
    monkeypatch.setattr(notifier, "notify", lambda title, body, **k: sent.append(title))
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 1.0)   # −90%
    assert aifund.run_discovery_review("US")["sells"] == []
    assert seen["brief"] is None and sent == [] and aifund._disaster_alerted == set()
    assert len(db.get_open_positions(account="발굴주")) == 1


def test_old_post_never_buys(tmp_path, monkeypatch):
    # #217: 옛 글(3일 초과)은 검증 없이 무조건 방향메모 — 매수 0
    import db, agents, fetchers, notifier, risk
    monkeypatch.setenv("DB_PATH", str(tmp_path / "st.db"))
    db.init_db(); db.ensure_desk_accounts()
    _no_blog_refetch(monkeypatch)
    for attr, val in (("NEW_DESK_ENABLED", True), ("BLOG_SIGNAL_ENABLED", True),
                      ("BUY_APPROVAL_REQUIRED", False), ("_blog_buys_date", None), ("_blog_buys_count", 0)):
        monkeypatch.setattr(aifund, attr, val)
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(risk, "precheck_buy", lambda *a, **k: (True, "", False))
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "_close_asof", lambda code, d: 100.0)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 100.0)
    db.save_blog_post("b", "1", "옛날 글", "2026-04-01", "본문 " * 200)
    out = '[{"title":"옛날 글","verdict":"매수후보","ticker":"STALE","thesis":"t"}]'
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda s, u, timeout=60, model=None, allowed_tools=None: out)
    r = aifund.run_blog_stock_review(batch=1)
    assert r["submitted"] == [] and "옛날 글" in r["noted"]
    assert db.get_open_positions(account="발굴주") == [] and db.get_pending_buys() == []


def test_m_buy_goes_to_approval_even_when_autonomous(tmp_path, monkeypatch):
    # #217: 결재 해제 모드여도 M 매수는 결재함으로(force_approval)
    import db, agents, fetchers, notifier, risk
    monkeypatch.setenv("DB_PATH", str(tmp_path / "ma.db"))
    db.init_db(); db.ensure_desk_accounts()
    _no_blog_refetch(monkeypatch)
    for attr, val in (("NEW_DESK_ENABLED", True), ("BLOG_SIGNAL_ENABLED", True),
                      ("BUY_APPROVAL_REQUIRED", False), ("_blog_buys_date", None), ("_blog_buys_count", 0)):
        monkeypatch.setattr(aifund, attr, val)
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(risk, "precheck_buy", lambda *a, **k: (True, "", False))
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "_close_asof", lambda code, d: 100.0)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 100.0)
    _today = aifund._today_kst()
    db.save_blog_post("b", "1", "신선 글", _today, "본문 " * 200)
    out = '[{"title":"신선 글","verdict":"매수후보","ticker":"FRESH","thesis":"쉬운 설명입니다."}]'
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda s, u, timeout=60, model=None, allowed_tools=None: out)
    r = aifund.run_blog_stock_review(batch=1)
    assert r["submitted"] == ["FRESH"]
    assert db.get_open_positions(account="발굴주") == []            # 즉시 체결 아님
    assert len(db.get_pending_buys()) == 1                          # 결재함으로



def test_blog_buy_cap_survives_restart(tmp_path, monkeypatch):
    # 캡 DB 영속화(#213): 체결 2건이 이미 DB에 있으면 재시작(카운터 리셋) 후에도 1건만 더 허용
    import db, agents, fetchers, notifier, risk
    monkeypatch.setenv("DB_PATH", str(tmp_path / "cap.db"))
    db.init_db(); db.ensure_desk_accounts()
    _no_blog_refetch(monkeypatch)
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "BLOG_SIGNAL_ENABLED", True)
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", False)
    monkeypatch.setattr(aifund, "_blog_buys_date", None)
    monkeypatch.setattr(aifund, "_blog_buys_count", 0)            # '재시작 직후' 상태
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(risk, "precheck_buy", lambda *a, **k: (True, "", False))
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 100.0)
    monkeypatch.setattr(aifund, "_close_asof", lambda code, d: 100.0)
    # 오늘 이미 2건 결정된 상태를 ops_state 카운터에 심기(#213 — 결정 시점 기준, 소급 opened_at과 무관)
    _today = aifund._today_kst()
    db.set_ops_state(f"m_buys:{_today}", "2")
    for i, t in enumerate(("글A", "글B")):
        db.save_blog_post("b", str(i), t, _today, "본문 " * 200)
    out = ('[{"title":"글A","verdict":"매수후보","ticker":"NEW1","thesis":"t"},'
           '{"title":"글B","verdict":"매수후보","ticker":"NEW2","thesis":"t"}]')
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda s, u, timeout=60, model=None, allowed_tools=None: out)
    r = aifund.run_blog_stock_review(batch=2)
    assert r["submitted"] == ["NEW1"]                             # 2(기존)+1 = 캡 3에서 정지


def test_blog_buy_entry_asof_post_date(tmp_path, monkeypatch):
    # #215: 진입가 = 글 날짜 종가, opened_at = 글 날짜로 소급
    import db, agents, fetchers, notifier, risk
    monkeypatch.setenv("DB_PATH", str(tmp_path / "asof.db"))
    db.init_db(); db.ensure_desk_accounts()
    _no_blog_refetch(monkeypatch)
    for attr, val in (("NEW_DESK_ENABLED", True), ("BLOG_SIGNAL_ENABLED", True),
                      ("BUY_APPROVAL_REQUIRED", False), ("_blog_buys_date", None), ("_blog_buys_count", 0)):
        monkeypatch.setattr(aifund, attr, val)
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: set())
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(risk, "precheck_buy", lambda *a, **k: (True, "", False))
    monkeypatch.setattr(notifier, "notify", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "_close_asof", lambda code, d: 77.77)       # 글 날짜 종가
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 999.0)     # 현재가(폴백용 — 안 쓰여야)
    import datetime as _dt
    _yday = (_dt.datetime.now() - _dt.timedelta(days=1)).strftime("%Y-%m-%d")
    db.save_blog_post("b", "1", "옛 글", _yday, "본문 " * 200)
    out = '[{"title":"옛 글","verdict":"매수후보","ticker":"ASOF","thesis":"t"}]'
    monkeypatch.setattr(agents, "_call_claude_cli",
                        lambda s, u, timeout=60, model=None, allowed_tools=None: out)
    r = aifund.run_blog_stock_review(batch=1)
    assert r["submitted"] == ["ASOF"]
    pb = db.get_pending_buys()[0]                               # M은 결재 경유(#217)
    assert abs(pb["decision_price"] - 77.77) < 0.01             # 판단가 = 글 날짜 종가


def test_q_breakout_autonomous_entry(tmp_path, monkeypatch):
    # #221: 유니버스 종목이 돌파(M) 발화하면 Q 자율 매수(하루 상한까지 — 수치는 비공개, 여기선 시험값), B 신호·미발화는 제외
    import db, backtest, notifier, risk
    monkeypatch.setenv("DB_PATH", str(tmp_path / "qb.db"))      # 영속 캡(#226)이 라이브 DB 안 건드리게 격리
    db.init_db()
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "BUY_APPROVAL_REQUIRED", False)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    monkeypatch.setattr(db, "ensure_desk_accounts", lambda: None)
    monkeypatch.setattr(aifund, "_spy_uptrend", lambda: True)
    monkeypatch.setattr(db, "get_watchlist", lambda status="watching": [])
    monkeypatch.setattr(db, "get_open_positions", lambda *a, **k: [])
    monkeypatch.setattr(aifund, "_largecap_universe", lambda: {"BRK1", "BRK2", "BRK3", "NOSIG"})
    monkeypatch.setattr(aifund, "stock_name", lambda c: c)
    monkeypatch.setattr(backtest, "_fetch", lambda codes, period="2y":
                        {c: {"close": [100.0, 101.0]} for c in ("BRK1", "BRK2", "BRK3", "NOSIG")})
    monkeypatch.setattr(aifund, "q_entry_signal",
                        lambda closes, up: None)
    import notifier as _n
    monkeypatch.setattr(_n, "notify", lambda *a, **k: None)
    monkeypatch.setattr(risk, "precheck_buy", lambda *a, **k: (True, "", False))
    bought = []
    monkeypatch.setattr(db, "buy_shared_position",
                        lambda name, code, px, amt, rz, mkt, account="대형주": (bought.append(code), (1, None))[1])
    monkeypatch.setattr(db, "get_open_positions_by_symbol", lambda *a, **k: [])
    monkeypatch.setattr(db, "last_rejected_buy", lambda *a, **k: None)
    monkeypatch.setattr(db, "set_position_opened_at", lambda *a, **k: None)
    r = aifund.run_largecap_execute()
    assert r["bought"] == [] and bought == []                 # 신호 없음 → 안 삼
    import db as _db
    _db.set_ops_state("q_breakout:" + aifund._today_kst(), "0")   # 카운터 초기화(#226)
    monkeypatch.setattr(aifund, "q_entry_signal",
                        lambda closes, up: "M" if len(closes) == 2 else None)   # 오늘 신규 발화(어제 미발화)
    r2 = aifund.run_largecap_execute()
    cap = aifund.Q_BREAKOUT_DAILY_CAP
    assert len(r2["bought"]) == cap == len(bought) and cap < 4   # 네 종목이 발화했지만 하루 상한까지만
    bought.clear()
    r2b = aifund.run_largecap_execute()                        # '재실행' — 영속 카운터라 추가 매수 0(#226)
    assert r2b["bought"] == [] and bought == []
    bought.clear()
    monkeypatch.setattr(aifund, "q_entry_signal",
                        lambda closes, up: "M")               # 어제도 발화(연속 신호) → 추격 금지(#224)
    r3 = aifund.run_largecap_execute()
    assert r3["bought"] == [] and bought == []
    _db.set_ops_state("q_breakout:" + aifund._today_kst(), "0")
    monkeypatch.setattr(aifund, "q_entry_signal", lambda closes, up: "M" if len(closes) == 2 else None)
    monkeypatch.setattr(aifund, "Q_BREAKOUT_DAILY_CAP", None)   # 상한 미설정(비공개 모듈에 값 없음) → 자율 돌파 진입 없음
    r4 = aifund.run_largecap_execute()
    assert r4["bought"] == [] and bought == []


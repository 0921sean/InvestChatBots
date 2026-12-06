"""#274 — 종목 도시에: 다년 재무 요약 포맷(순수 함수) + 캐시 + 분석 프롬프트 첨부 게이트."""
import pandas as pd

import aifund
import dossier


def _frames():
    cols = pd.to_datetime(["2025-12-31", "2024-12-31", "2023-12-31", "2022-12-31"])
    nan = float("nan")
    fin = pd.DataFrame({
        "Total Revenue": [400e9, 350e9, 300e9, nan],
        "Operating Income": [80e9, 63e9, 45e9, nan],
        "Net Income": [60e9, 49e9, 36e9, nan],
        "Diluted EPS": [nan, 4.9, 3.6, 3.0],
        "Diluted Average Shares": [10e9, 10e9, 10e9, 10.5e9],
        "EBIT": [82e9, 64e9, 46e9, nan],
        "Interest Expense": [2e9, 2e9, 2e9, nan],
        "Tax Rate For Calcs": [0.2, 0.2, 0.2, nan],
    }, index=cols).T
    bs = pd.DataFrame({
        "Stockholders Equity": [200e9, 180e9, 160e9, nan],
        "Invested Capital": [260e9, 240e9, 220e9, nan],
        "Cash Cash Equivalents And Short Term Investments": [90e9, 80e9, 70e9, nan],
        "Total Debt": [60e9, 60e9, 60e9, nan],
        "Current Assets": [150e9, 140e9, 130e9, nan],
        "Current Liabilities": [100e9, 100e9, 100e9, nan],
        "Inventory": [26e9, 20e9, 18e9, nan],
        "Retained Earnings": [120e9, 90e9, 60e9, nan],
        "Ordinary Shares Number": [10e9, 10e9, 10e9, nan],
    }, index=cols).T
    cf = pd.DataFrame({
        "Free Cash Flow": [50e9, 40e9, 30e9, nan],
        "Capital Expenditure": [-20e9, -18e9, -15e9, nan],
        "Repurchase Of Capital Stock": [-10e9, -10e9, -5e9, nan],
        "Cash Dividends Paid": [-4e9, -4e9, -4e9, nan],
        "Stock Based Compensation": [3e9, 3e9, 3e9, nan],
    }, index=cols).T
    return fin, bs, cf


def test_format_trims_empty_oldest_year_and_shows_multi_year_trend():
    fin, bs, cf = _frames()
    out = dossier.format_dossier(fin, bs, cf, {"trailingPE": 20.0, "marketCap": 1000e9})
    assert "FY23 → FY24 → FY25" in out and "FY22" not in out.splitlines()[0]   # 빈 가장 오래된 열 제거
    assert "매출: 300.0B → 350.0B → 400.0B (연평균 +15%)" in out
    assert "영업마진: 15% → 18% → 20%" in out
    assert "ROE: 22% → 27% → 30%" in out
    assert "희석 EPS: 3.60 → 4.90 → 6.00" in out          # 최신 연도 EPS 결측 → 순이익/주식수로 보완
    assert "잉여현금흐름 수익률 5.0%" in out


def test_format_balance_sheet_capital_allocation_and_working_capital():
    fin, bs, cf = _frames()
    out = dossier.format_dossier(fin, bs, cf, {}, {"fy_close": [100.0, 80.0, 50.0, None]})
    assert "순현금 30.0B" in out and "차입/자본 0.30" in out and "이자보상배율 41배" in out
    assert "매출 +14% vs 재고 +30%(매출의 6%)" in out       # 재고가 매출보다 빨리 느는지 + 그 재고가 얼마나 큰지
    assert "자사주 매입 25.0B" in out and "배당 12.0B" in out
    assert "[유보이익 — 2년간] 유보이익 변화 60.0B · 같은 기간 시가총액 변화 500.0B" in out
    assert "FY23 14 → FY24 16 → FY25 17" in out


def test_format_financial_sector_skips_cashflow_and_debt_lines():
    fin, bs, cf = _frames()
    out = dossier.format_dossier(fin, bs, cf, {"sector": "Financial Services", "marketCap": 1000e9})
    assert "금융업" in out and "잉여현금흐름" not in out and "순현금" not in out


def test_format_skips_price_based_ratios_when_currencies_differ():
    """ADR처럼 재무제표 통화와 주가 통화가 다르면 주가를 섞는 비율은 틀린 값이 된다 — 내보내지 않는다."""
    fin, bs, cf = _frames()
    info = {"financialCurrency": "TWD", "currency": "USD", "marketCap": 1000e9, "trailingPE": 20.0,
            "priceToBook": 68.8, "enterpriseToEbitda": 3.3}
    out = dossier.format_dossier(fin, bs, cf, info, {"fy_close": [100.0, 80.0, 50.0, None]})
    assert "재무제표 통화 TWD" in out and "[주의]" in out
    assert "PER 20.0" in out                                   # 주당 기준 비율은 유효
    body = out.split("[주의]")[0]
    assert "잉여현금흐름 수익률" not in body and "PBR" not in body and "[회계연도말 PER" not in body and "[유보이익" not in body


def test_format_returns_empty_without_two_years():
    assert dossier.format_dossier(pd.DataFrame(), pd.DataFrame(), pd.DataFrame()) == ""
    assert dossier.format_dossier(None, None, None) == ""


def test_get_dossier_uses_fresh_cache_and_falls_back_to_stale(monkeypatch):
    import db
    from datetime import datetime, timedelta
    built = []
    monkeypatch.setattr(dossier, "build_dossier", lambda code: built.append(code) or "")
    monkeypatch.setattr(db, "save_dossier_cache", lambda code, body: None)
    fresh = {"built_at": datetime.now().isoformat(timespec="seconds"), "body": "[다년 재무] 최신"}
    monkeypatch.setattr(db, "get_dossier_cache", lambda code: fresh)
    assert dossier.get_dossier("X") == "[다년 재무] 최신" and built == []          # 신선하면 재조회 안 함
    stale = {"built_at": (datetime.now() - timedelta(days=30)).isoformat(timespec="seconds"), "body": "[다년 재무] 옛"}
    monkeypatch.setattr(db, "get_dossier_cache", lambda code: stale)
    assert dossier.get_dossier("X") == "[다년 재무] 옛" and built == ["X"]          # 새로 못 만들면 옛 캐시라도


def test_dossier_cache_roundtrip(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    assert db.get_dossier_cache("NVDA") is None
    db.save_dossier_cache("NVDA", "본문1")
    db.save_dossier_cache("NVDA", "본문2")
    assert db.get_dossier_cache("NVDA")["body"] == "본문2"


def test_with_dossier_is_noop_when_flag_off(monkeypatch):
    monkeypatch.setattr(aifund, "DOSSIER_ENABLED", False)
    monkeypatch.setattr(dossier, "get_dossier", lambda code: "[다년 재무] X")
    assert aifund._with_dossier("NVDA", "패킷") == "패킷"


def test_with_dossier_appends_once_and_survives_failure(monkeypatch):
    monkeypatch.setattr(aifund, "DOSSIER_ENABLED", True)
    monkeypatch.setattr(dossier, "get_dossier", lambda code: "[다년 재무 — 연간] X")
    out = aifund._with_dossier("NVDA", "패킷")
    assert out == "패킷\n\n[다년 재무 — 연간] X"
    assert aifund._with_dossier("NVDA", out) == out                              # 이미 붙어 있으면 다시 안 붙임

    def boom(code):
        raise RuntimeError("rate limit")
    monkeypatch.setattr(dossier, "get_dossier", boom)
    assert aifund._with_dossier("NVDA", "패킷") == "패킷"                          # 실패해도 분석은 계속


def test_analyze_stock_feeds_dossier_to_bot_but_not_to_feed_packet(monkeypatch):
    import agents
    import prompts
    seen = {}
    monkeypatch.setattr(aifund, "DOSSIER_ENABLED", True)
    monkeypatch.setattr(dossier, "get_dossier", lambda code: "[다년 재무 — 연간] ROE: 20% → 25%")
    monkeypatch.setitem(prompts.AGENT_PROFILES, "W", {"system": "sys"})
    monkeypatch.setattr(agents, "call_agent",
                        lambda bot, sysp, prompt, **k: seen.update(prompt=prompt) or "근거.\n[결정] 관망 | 이유: 테스트")
    monkeypatch.setattr(aifund, "save_thesis", lambda *a, **k: None, raising=False)
    import db
    monkeypatch.setattr(db, "save_thesis", lambda *a, **k: None)
    monkeypatch.setattr(aifund, "log_decision", lambda *a, **k: seen.update(logged=k.get("packet")))
    monkeypatch.setattr(aifund, "macro_context", lambda *a, **k: "")
    brief = ("=== 짧은 패킷 ===", "사업 개요")
    aifund.analyze_stock("NVDA", "엔비디아", "NVDA", "W", brief=brief)
    assert "ROE: 20% → 25%" in seen["prompt"] and "ROE: 20% → 25%" in seen["logged"]   # 봇 입력·판단 기록에 포함
    assert brief[0] == "=== 짧은 패킷 ==="                                              # 피드용 패킷은 그대로

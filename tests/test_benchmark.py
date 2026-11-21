"""지수 벤치마크 정규화 검증 — 명세 §5 (같은 baseline 누적%, 절대레벨 안 섞음)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import benchmark as bm


def test_cum_is_relative_percent():
    assert bm._cum({"qqq": 100}, {"qqq": 110}, "qqq") == 10.0     # 절대레벨 110 아님, +10%
    assert bm._cum({"qqq": 200}, {"qqq": 180}, "qqq") == -10.0

def test_cum_none_when_missing_or_zero_base():
    assert bm._cum({"qqq": None}, {"qqq": 110}, "qqq") is None
    assert bm._cum({"qqq": 0}, {"qqq": 110}, "qqq") is None
    assert bm._cum({"qqq": 100}, {"qqq": None}, "qqq") is None

def test_compute_normalizes_each_series_from_baseline(monkeypatch):
    snaps = [
        {"date": "2026-07-01", "bot_nav": 100_000_000, "qqq": 500, "schd": 27, "kospi": 2600, "kosdaq": 900},
        {"date": "2026-07-09", "bot_nav": 102_000_000, "qqq": 525, "schd": 27.5, "kospi": 2626, "kosdaq": 882},
    ]
    monkeypatch.setattr(bm.db, "get_benchmark_snapshots", lambda: snaps)
    r = bm.compute_benchmark()
    assert r["available"] and r["baseline_date"] == "2026-07-01" and r["days"] == 2
    assert r["bot"] == 2.0        # 1억→1.02억
    assert r["qqq"] == 5.0        # 500→525
    assert r["kospi"] == 1.0
    assert r["kosdaq"] == -2.0
    # 절대레벨 안 섞음: bot은 %(2.0)이지 NAV(1.02억)가 아니다 — 지수와 같은 축(%)으로 비교
    assert r["bot"] < 100 and r["qqq"] < 100

def test_compute_empty_when_no_snapshot(monkeypatch):
    monkeypatch.setattr(bm.db, "get_benchmark_snapshots", lambda: [])
    assert bm.compute_benchmark() == {"available": False}

def test_compute_marks_missing_index_none(monkeypatch):
    snaps = [
        {"date": "a", "bot_nav": 100, "qqq": None, "schd": 10, "kospi": 100, "kosdaq": 100},
        {"date": "b", "bot_nav": 110, "qqq": 50, "schd": 11, "kospi": 100, "kosdaq": 100},
    ]
    monkeypatch.setattr(bm.db, "get_benchmark_snapshots", lambda: snaps)
    r = bm.compute_benchmark()
    assert r["qqq"] is None          # baseline 결측 → 데이터 없음(가짜 금지)
    assert r["bot"] == 10.0 and r["schd"] == 10.0 and r["kospi"] == 0.0


def test_bot_nav_uses_desk_accounts_not_committee(tmp_path, monkeypatch):
    """벤치마크 NAV는 라이브 데스크 기준 — 은퇴한 committee(main/sub)를 재면 안 된다."""
    import db, benchmark
    monkeypatch.setenv("DB_PATH", str(tmp_path / "bm.db"))
    db.init_db(); db.ensure_desk_accounts()
    # committee 계좌에 큰 금액이 있어도 NAV에 안 잡혀야
    with db._conn() as con:
        con.execute("UPDATE shared_portfolio SET balance=999_000_000 WHERE id=1")
    monkeypatch.setattr(benchmark, "_position_price", lambda code, market: None)
    nav = benchmark.bot_combined_nav()
    seed = benchmark.desk_seed_total()
    assert nav == seed                       # 데스크 시드 그대로(committee 999M 미포함)
    assert seed == 100_000_000               # 코어(대형주5천+발굴주5천) — Q지수는 은퇴


def test_alpha_is_excess_over_index():
    import benchmark
    base = {"bot_nav": 100.0, "spy": 100.0, "qqq": 100.0}
    latest = {"bot_nav": 110.0, "spy": 105.0, "qqq": 112.0}
    assert benchmark._alpha(base, latest, "spy") == 5.0      # +10% vs +5% → +5%p
    assert benchmark._alpha(base, latest, "qqq") == -2.0     # 시장에 짐
    assert benchmark._alpha(base, {"bot_nav": None, "spy": 105.0}, "spy") is None


def test_bot_return_normalized_by_seed_excludes_capital_inflow():
    """계좌 신설로 자본이 유입돼도 수익률로 잡히면 안 된다(Q지수 개설 +1,000만 사례)."""
    import benchmark
    base = {"date": "2026-08-01", "bot_nav": 100_000_000.0}    # 코어 시드 1억
    latest = {"date": "2026-08-10", "bot_nav": 102_000_000.0}  # 시드 대비 +2%
    assert benchmark._cum(base, latest, "bot_nav") == 2.0
    # 지수는 정규화 없이 가격 비율 그대로
    assert benchmark._cum({"spy": 100.0}, {"spy": 105.0}, "spy") == 5.0


def test_seed_at_is_core_seed():
    import benchmark
    assert benchmark._seed_at("2026-08-06") == 100_000_000.0    # 코어 시드 고정(Q지수 은퇴)
    assert benchmark._seed_at("2026-08-19") == 100_000_000.0
    assert benchmark._seed_at(None) is None


def test_experimental_summary_baseline_chaining(tmp_path, monkeypatch):
    # #253 실험 계좌 기준일 환산 = (1+검증구간) × (NAV/시드) − 1
    import db, benchmark
    monkeypatch.setenv("DB_PATH", str(tmp_path / "b.db"))
    monkeypatch.setattr(benchmark, "REVERSAL_FWD_RET", 0.05)
    db.init_db(); db.ensure_desk_accounts(); db.ensure_reversal_account()
    out = benchmark.experimental_summary()["반전봇"]
    assert out["baseline_date"] == "2026-07-28"
    # 트레이드 0 상태: NAV=시드 → 환산 = 검증 구간 그대로
    assert out["baseline_return_pct"] == 5.0


def test_index_windows_anchors(tmp_path, monkeypatch):
    # #255 지수 비교 창 — baseline=기준일 이후 첫 스냅샷, live=가동일 이후 첫 스냅샷
    import db, benchmark
    monkeypatch.setenv("DB_PATH", str(tmp_path / "iw.db"))
    monkeypatch.setattr(benchmark, "REVERSAL_LIVE_START", "2026-09-01")
    db.init_db()
    db.save_benchmark_snapshot("2026-07-28", 1e8, 680.0, 30.0, 3200.0, 800.0, 740.0)
    db.save_benchmark_snapshot("2026-09-01", 1e8, 700.0, 30.0, 3200.0, 800.0, 763.0)
    db.save_benchmark_snapshot("2026-09-20", 1e8, 690.0, 30.0, 3200.0, 800.0, 757.0)
    w = benchmark._index_windows()
    assert w["baseline"]["since"] == "2026-07-28"
    assert w["live"]["since"] == "2026-09-01"
    assert w["baseline"]["spy"] == round((757/740-1)*100, 2)
    assert w["live"]["spy"] == round((757/763-1)*100, 2)

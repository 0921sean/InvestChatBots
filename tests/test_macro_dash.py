"""거시 대시보드(#278) — 계산·표기는 순수 함수, 조회는 하루 한 번만."""
import pytest

import macro_dash


def _series(start, end, n=252):
    return [start + (end - start) * i / (n - 1) for i in range(n)]


def test_stats_needs_enough_history():
    assert macro_dash.stats([1.0] * 10) is None
    assert macro_dash.stats(None) is None
    st = macro_dash.stats(_series(4.0, 5.0))
    assert st["last"] == 5.0 and st["y1"] == 4.0 and st["hi"] == 5.0 and st["lo"] == 4.0
    assert st["m1"] < st["last"] and st["m3"] < st["m1"]


def test_yield_line_shows_point_change_and_price_line_shows_percent():
    y = macro_dash.line("미국 10년", macro_dash.stats(_series(4.0, 5.0)), "y")
    assert "5.00%" in y and "1년 +1.00%p" in y and "1년 범위 4.00~5.00" in y
    p = macro_dash.line("금", macro_dash.stats(_series(2000.0, 1800.0)), "p")
    assert "1,800" in p and "1년 -10.0%" in p and "1년 고점 대비 -10%" in p
    v = macro_dash.line("변동성지수", macro_dash.stats(_series(15.0, 30.0)), "v")
    assert "30.0" in v and "1년 범위 15.0~30.0" in v


def test_block_skips_missing_series_and_adds_curve_spread():
    block = macro_dash.format_block({"^TNX": _series(4.0, 5.0), "^IRX": _series(4.5, 4.2), "GC=F": _series(2000, 2100)},
                                    asof="2026-12-04")
    assert block.startswith("[거시 대시보드 — 2026-12-04 종가 기준")
    assert "■ 금리" in block and "10년−3개월 금리차 +0.80%p" in block
    assert "■ 원자재" in block and "금 2,100" in block
    assert "■ 통화" not in block and "은 " not in block            # 자료 없는 묶음·항목은 빠진다
    assert macro_dash.format_block({}) == ""


def test_get_block_fetches_once_then_uses_cache(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dash.db"))
    db.init_db()
    calls = []

    def fake_fetch(symbols):
        calls.append(list(symbols))
        return {"^TNX": _series(4.0, 5.0)}, "2026-12-04"

    monkeypatch.setattr(macro_dash, "fetch_closes", fake_fetch)
    first = macro_dash.get_block()
    assert "미국 10년 5.00%" in first
    assert macro_dash.get_block() == first and len(calls) == 1      # 두 번째는 캐시
    assert macro_dash.get_block(max_age_h=0) == first and len(calls) == 2


def test_get_block_survives_fetch_failure(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "dash2.db"))
    db.init_db()

    def boom(symbols):
        raise RuntimeError("network")

    monkeypatch.setattr(macro_dash, "fetch_closes", boom)
    assert macro_dash.get_block() == ""                              # 호출 쪽은 대시보드 없이 그대로 진행

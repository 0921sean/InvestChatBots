"""거시 대시보드 (#278) — 금리·통화·원자재·변동성·주가지수의 현재 수준과 변화를 텍스트 한 블록으로.

LLM 0콜. 일봉 1년치에서 계산하고, 한 번 만든 블록은 ops_state에 캐시해 하루 한 번만 조회한다.
조회가 안 되는 항목은 조용히 빠진다(블록이 비면 호출 쪽은 대시보드 없이 그대로 진행).
여기 있는 것은 누구나 보는 일반 지표뿐이다. 플래그 MACRO_DASH_ENABLED(기본 꺼짐) 뒤에서만 프롬프트에 붙는다.
"""
from __future__ import annotations

import json
import logging
import time

logger = logging.getLogger("investchat")

_CACHE_KEY = "macro_dash"

# (표시명, 시세 기호, 종류) — y=금리(%, 변화는 %p) · p=가격(변화는 %) · v=수준 자체가 의미인 것
GROUPS = [
    ("금리", [("미국 10년", "^TNX", "y"), ("미국 5년", "^FVX", "y"),
            ("미국 30년", "^TYX", "y"), ("미국 3개월", "^IRX", "y")]),
    ("통화", [("달러지수", "DX-Y.NYB", "p"), ("달러/원", "KRW=X", "p"),
            ("달러/엔", "JPY=X", "p"), ("엔/원(1엔당)", "JPYKRW=X", "p")]),
    ("원자재", [("금", "GC=F", "p"), ("은", "SI=F", "p"), ("구리", "HG=F", "p"), ("WTI 원유", "CL=F", "p")]),
    ("변동성·신용", [("변동성지수(VIX)", "^VIX", "v"), ("하이일드 채권 ETF", "HYG", "p")]),
    ("주가지수", [("S&P500", "^GSPC", "p"), ("나스닥", "^IXIC", "p"),
              ("코스피", "^KS11", "p"), ("닛케이", "^N225", "p")]),
]
_SPANS = (("1개월", "m1"), ("3개월", "m3"), ("1년", "y1"))


def stats(closes) -> dict | None:
    """일봉 종가 목록(오래된 것부터) → 현재·1개월 전·3개월 전·1년 전(첫 값)·1년 고저. 자료가 얇으면 None."""
    c = [float(x) for x in (closes or []) if x is not None and x == x and x > 0]
    if len(c) < 30:
        return None

    def back(n):
        return c[-1 - n] if len(c) > n else None

    return {"last": c[-1], "m1": back(21), "m3": back(63), "y1": c[0], "hi": max(c), "lo": min(c)}


def _num(x: float) -> str:
    return f"{x:,.0f}" if abs(x) >= 1000 else f"{x:,.2f}"


def line(label: str, st: dict, kind: str = "p") -> str:
    """한 항목을 한 줄로. 금리는 %p 변화, 가격은 % 변화와 1년 고점 대비 위치."""
    last = st["last"]
    if kind == "y":
        ch = " · ".join(f"{nm} {last - st[k]:+.2f}%p" for nm, k in _SPANS if st.get(k) is not None)
        return f"{label} {last:.2f}% ({ch} · 1년 범위 {st['lo']:.2f}~{st['hi']:.2f})"
    if kind == "v":
        m1 = f"1개월 전 {st['m1']:.1f} · " if st.get("m1") is not None else ""
        return f"{label} {last:.1f} ({m1}1년 범위 {st['lo']:.1f}~{st['hi']:.1f})"
    ch = " · ".join(f"{nm} {(last / st[k] - 1) * 100:+.1f}%" for nm, k in _SPANS if st.get(k))
    return f"{label} {_num(last)} ({ch} · 1년 고점 대비 {(last / st['hi'] - 1) * 100:+.0f}%)"


def format_block(series: dict, groups=None, asof: str = "") -> str:
    """{시세 기호: 종가 목록} → 대시보드 텍스트. 자료 없는 항목·빈 묶음은 뺀다. 전부 없으면 빈 문자열."""
    out, got = [], {}
    for title, items in (groups or GROUPS):
        rows = []
        for label, sym, kind in items:
            st = stats(series.get(sym))
            if st:
                got[sym] = st
                rows.append("- " + line(label, st, kind))
        if title == "금리" and "^TNX" in got and "^IRX" in got:      # 장단기 금리차 — 경기·정책 기대를 한 숫자로
            rows.append(f"- 10년−3개월 금리차 {got['^TNX']['last'] - got['^IRX']['last']:+.2f}%p")
        if rows:
            out += [f"■ {title}"] + rows
    if not out:
        return ""
    head = "[거시 대시보드" + (f" — {asof} 종가 기준" if asof else "") + " · 변화는 1개월/3개월/1년 전 대비]"
    return "\n".join([head] + out)


def fetch_closes(symbols) -> tuple[dict, str]:
    """({시세 기호: 종가 목록}, 가장 최근 날짜). 네트워크(yfinance) — 실패한 기호는 빠진다."""
    import yfinance as yf
    syms = list(dict.fromkeys(symbols))
    df = yf.download(syms, period="1y", interval="1d", progress=False, auto_adjust=False,
                     group_by="ticker", threads=True)
    out, asof = {}, ""
    for s in syms:
        try:
            c = df[s]["Close"].dropna()
            if len(c):
                out[s] = [float(x) for x in c.tolist()]
                asof = max(asof, str(c.index[-1].date()))
        except Exception:
            continue
    return out, asof


def get_block(max_age_h: float = 20) -> str:
    """오늘의 대시보드 텍스트(캐시가 max_age_h 이내면 재사용). 만들지 못하면 빈 문자열."""
    import db
    try:
        raw = db.get_ops_state(_CACHE_KEY)
        if raw:
            d = json.loads(raw)
            if d.get("body") and time.time() - float(d.get("at") or 0) < max_age_h * 3600:
                return d["body"]
    except Exception:
        pass
    try:
        series, asof = fetch_closes([sym for _, items in GROUPS for _, sym, _ in items])
        body = format_block(series, asof=asof)
    except Exception as e:
        logger.warning(f"거시 대시보드 조회 실패: {type(e).__name__}: {e}")
        return ""
    if body:
        try:
            db.set_ops_state(_CACHE_KEY, json.dumps({"at": time.time(), "body": body}, ensure_ascii=False))
        except Exception:
            pass
    return body

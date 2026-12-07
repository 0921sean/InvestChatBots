"""종목 도시에 — 분석봇 입력 보강(#274).

기존 패킷은 스냅샷 비율 몇 줄(현재가·EPS·ROE·마진)이라 '그 수익성이 여러 해 유지됐나',
'부채는 얼마인가', '번 돈을 어디에 썼나' 같은 질문에 답할 재료가 없었다.
여기서는 연간 다년 재무·재무구조·자본배분·주주 구성·밸류·실적 모멘텀을 중립 팩트로 요약한다.

- 해석·임계값·매매 판단은 넣지 않는다(그건 비공개 페르소나의 몫).
- 어떤 줄이든 원자료가 없으면 그 줄만 빠진다. 전부 실패하면 빈 문자열 → 분석은 기존 패킷으로 계속.
- 조회는 종목당 주 1회(DB 캐시). 재무제표는 분기에 한 번 바뀐다.
"""
import logging
import math
from datetime import datetime, timedelta

logger = logging.getLogger("investchat.dossier")

DOSSIER_MAX_AGE_DAYS = 7


# ── 순수 포맷터(네트워크 없음 — 테스트 대상) ─────────────────────────
def _num(x):
    try:
        f = float(x)
        return None if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return None


def _row(df, *names):
    """재무제표 DataFrame에서 첫 번째로 존재하는 행을 [최신→과거] float 리스트로(결측은 None)."""
    if df is None or getattr(df, "empty", True):
        return []
    for n in names:
        if n in df.index:
            return [_num(v) for v in df.loc[n].tolist()]
    return []


def _money(x):
    if x is None:
        return "–"
    a = abs(x)
    if a >= 1e9:
        return f"{x / 1e9:.1f}B"
    if a >= 1e6:
        return f"{x / 1e6:.0f}M"
    return f"{x:.0f}"


def _pct(x, signed=False):
    if x is None:
        return "–"
    return f"{x * 100:+.0f}%" if signed else f"{x * 100:.0f}%"


def _cagr(vals):
    """[최신→과거] 값의 연평균 성장률 — 유효한 양끝 값 사이의 실제 연수로. 양끝이 양수일 때만."""
    idx = [i for i, x in enumerate(vals) if x is not None]
    if len(idx) < 2:
        return None
    new, old, yrs = vals[idx[0]], vals[idx[-1]], idx[-1] - idx[0]
    if new <= 0 or old <= 0 or yrs <= 0:
        return None
    return (new / old) ** (1 / yrs) - 1


def _series(vals, fmt, n):
    return " → ".join(fmt(x) for x in reversed(vals[:n]))        # 과거→최신으로 읽히게


def _ratio(num, den, n):
    out = []
    for i in range(n):
        a = num[i] if i < len(num) else None
        b = den[i] if i < len(den) else None
        out.append(a / b if a is not None and b else None)
    return out


def format_dossier(fin, bs, cf, info=None, extras=None) -> str:
    """연간 재무제표(yfinance 형식: 행=항목, 열=회계연도 최신→과거)로 도시에 텍스트를 만든다.
    extras: {'fy_close': [회계연도말 종가 최신→과거], 'surprises': [최근 분기 EPS 서프라이즈 소수],
             'est_rev': {'올해': 소수, '내년': 소수}, 'insider_net': (순매수 주식수, 거래 건수)}"""
    info, extras = info or {}, extras or {}
    cols = list(getattr(fin, "columns", []))
    rev = _row(fin, "Total Revenue", "Operating Revenue")
    base = rev or _row(fin, "Net Income Common Stockholders", "Net Income")
    n = 0                                                   # 가장 오래된 열은 대개 반쯤 비어 있다 — 실제 값이 있는 연도까지만
    for v in base[:5]:
        if v is None:
            break
        n += 1
    if n < 2:
        return ""
    years = " → ".join(f"FY{str(c)[2:4]}" for c in reversed(cols[:n]))
    is_fin = "financial" in str(info.get("sector") or "").lower()   # 금융업: 현금흐름·차입 지표의 의미가 다르다
    fcur, pcur = info.get("financialCurrency"), info.get("currency")
    fx_mismatch = bool(fcur and pcur and fcur != pcur)      # 재무제표 통화 ≠ 주가 통화(ADR 등) → 주가를 섞는 비율은 틀린 값이 된다
    op = _row(fin, "Operating Income", "Total Operating Income As Reported")
    ni = _row(fin, "Net Income Common Stockholders", "Net Income")
    eps = _row(fin, "Diluted EPS", "Basic EPS")
    shares = _row(fin, "Diluted Average Shares", "Basic Average Shares")
    sh_bs = _row(bs, "Ordinary Shares Number", "Share Issued")

    def _sh(i):                                             # 희석 평균주식수가 비면 기말 주식수로
        v = shares[i] if i < len(shares) else None
        return v or (sh_bs[i] if i < len(sh_bs) else None)
    eps = [e if e is not None else (ni[i] / _sh(i) if i < len(ni) and ni[i] is not None and _sh(i) else None)
           for i, e in enumerate(eps or [None] * n)]         # 최신 연도 EPS가 비는 경우가 잦다 → 순이익/주식수로 보완
    ebit = _row(fin, "EBIT", "Operating Income")
    interest = _row(fin, "Interest Expense")
    tax = _row(fin, "Tax Rate For Calcs")
    equity = _row(bs, "Stockholders Equity", "Common Stock Equity")
    invested = _row(bs, "Invested Capital")
    fcf = _row(cf, "Free Cash Flow")
    capex = _row(cf, "Capital Expenditure")
    out = [f"[다년 재무 — 연간, {years}]" + (f" (재무제표 통화 {fcur} — 주가 통화 {pcur}와 다름)" if fx_mismatch else "")]

    def line(label, vals, fmt, growth=False):
        if not any(v is not None for v in vals[:n]):
            return
        s = f"{label}: {_series(vals, fmt, n)}"
        g = _cagr(vals[:n]) if growth else None
        if g is not None:
            s += f" (연평균 {g * 100:+.0f}%)"
        out.append(s)

    line("매출", rev, _money, growth=True)
    line("영업이익", op, _money)
    line("영업마진", _ratio(op, rev, n), _pct)
    line("순이익", ni, _money)
    line("희석 EPS", eps, lambda x: "–" if x is None else f"{x:.2f}", growth=True)
    if not is_fin:
        line("잉여현금흐름", fcf, _money)
        line("설비투자", [abs(x) if x is not None else None for x in capex], _money)
    line("ROE", _ratio(ni, equity, n), _pct)
    nopat = [e * (1 - (tax[i] if i < len(tax) and tax[i] is not None else 0.21))
             if e is not None else None for i, e in enumerate(ebit[:n])]
    line("투하자본이익률(추정)", _ratio(nopat, invested, n), _pct)

    # 재무구조 — 최신 연도
    cash = (_row(bs, "Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents") or [None])[0]
    debt = (_row(bs, "Total Debt") or [None])[0]
    cur_a = (_row(bs, "Current Assets") or [None])[0]
    cur_l = (_row(bs, "Current Liabilities") or [None])[0]
    parts = []
    if cash is not None:
        parts.append(f"현금 {_money(cash)}")
    if debt is not None:
        parts.append(f"총부채성 차입 {_money(debt)}")
    if cash is not None and debt is not None:
        parts.append(f"순현금 {_money(cash - debt)}")
    if debt is not None and equity and equity[0]:
        parts.append(f"차입/자본 {debt / equity[0]:.2f}" if equity[0] > 0 else "자본 음수(차입/자본 산출 불가)")
    if ebit and ebit[0] is not None and interest and interest[0]:
        parts.append(f"이자보상배율 {ebit[0] / abs(interest[0]):.0f}배")
    if cur_a is not None and cur_l:
        parts.append(f"유동비율 {cur_a / cur_l:.2f}")
    if is_fin:
        out.append("[재무구조] 금융업 — 차입·현금흐름 지표는 일반 기업과 의미가 달라 생략(ROE·유보이익·자본배분을 볼 것)")
    elif parts:
        out.append("[재무구조 — 최신 연도] " + " · ".join(parts))

    # 재고·매출채권이 매출보다 빨리 느는가(최신 연도 전년비)
    def yoy(vals):
        return (vals[0] / vals[1] - 1) if len(vals) >= 2 and vals[0] is not None and vals[1] else None
    wc = []
    for lbl, names in (("재고", ("Inventory",)), ("매출채권", ("Accounts Receivable", "Receivables"))):
        vals = _row(bs, *names)
        g = yoy(vals)
        if g is not None:
            share = f", 매출의 {vals[0] / rev[0] * 100:.0f}%" if rev and rev[0] else ""
            wc.append(f"{lbl} {_pct(g, True)}({share[2:]})" if share else f"{lbl} {_pct(g, True)}")
    if wc and yoy(rev) is not None:
        out.append(f"[운전자본 — 전년 대비] 매출 {_pct(yoy(rev), True)} vs " + " · ".join(wc))

    # 자본배분 — 가용 연도 합계
    def total(*names):
        v = [abs(x) for x in _row(cf, *names)[:n] if x is not None]
        return sum(v) if v else None
    alloc = [(lbl, total(*names)) for lbl, names in (
        ("자사주 매입", ("Repurchase Of Capital Stock",)),
        ("배당", ("Cash Dividends Paid", "Common Stock Dividend Paid")),
        ("인수", ("Purchase Of Business", "Net Business Purchase And Sale")),
        ("주식보상", ("Stock Based Compensation",)))]
    alloc = [f"{lbl} {_money(v)}" for lbl, v in alloc if v]
    sh = [x for x in shares[:n] if x]
    if len(sh) >= 2:
        alloc.append(f"희석 주식수 {_pct(sh[0] / sh[-1] - 1, True)}")
    if alloc:
        out.append(f"[자본배분 — 최근 {n}개 연도 합계] " + " · ".join(alloc))

    # 유보이익 대비 시가총액 변화(같은 기간)
    re_ = _row(bs, "Retained Earnings")
    fy_close = extras.get("fy_close") or []
    bs_sh = _row(bs, "Ordinary Shares Number", "Share Issued")
    k = min(n, len(re_), len(fy_close), len(bs_sh)) - 1
    while k >= 1 and None in (re_[k], fy_close[k], bs_sh[k]):
        k -= 1
    if k >= 1 and not fx_mismatch and None not in (re_[0], fy_close[0], bs_sh[0]):
        d_mcap = fy_close[0] * bs_sh[0] - fy_close[k] * bs_sh[k]
        out.append(f"[유보이익 — {k}년간] 유보이익 변화 {_money(re_[0] - re_[k])} · 같은 기간 시가총액 변화 {_money(d_mcap)}")

    # 주주·커버리지
    own = []
    for key, lbl in (("heldPercentInsiders", "내부자 지분"), ("heldPercentInstitutions", "기관 지분"),
                     ("shortPercentOfFloat", "공매도(유통주식 대비)")):
        v = _num(info.get(key))
        if v is not None:
            own.append(f"{lbl} {v * 100:.1f}%")
    if _num(info.get("numberOfAnalystOpinions")) is not None:
        own.append(f"커버 애널리스트 {int(info['numberOfAnalystOpinions'])}명")
    ins = extras.get("insider_net")
    if ins and ins[0] is not None and ins[1]:               # 거래 0건이면 줄 자체를 뺀다
        own.append(f"내부자 보유 6개월 순증감 {ins[0]:+,.0f}주({int(ins[1] or 0)}건 — 부여·옵션 행사 포함)")
    if own:
        out.append("[주주·커버리지] " + " · ".join(own))

    # 밸류에이션
    val = []
    for key, lbl in (("trailingPE", "PER"), ("forwardPE", "선행 PER"), ("trailingPegRatio", "PEG"),
                     ("priceToBook", "PBR"), ("enterpriseToEbitda", "EV/EBITDA")):
        v = _num(info.get(key))
        if v is not None and v > 0 and not (fx_mismatch and key in ("priceToBook", "enterpriseToEbitda")):
            val.append(f"{lbl} {v:.1f}")
    mcap = _num(info.get("marketCap"))
    if mcap and fcf and fcf[0] is not None and not is_fin and not fx_mismatch:
        val.append(f"잉여현금흐름 수익률 {fcf[0] / mcap * 100:.1f}%")
    dy = _num(info.get("dividendYield"))
    if dy:
        val.append(f"배당수익률 {dy:.2f}%")
    pr = _num(info.get("payoutRatio"))
    if pr:
        val.append(f"배당성향 {pr * 100:.0f}%")
    if val:
        out.append("[밸류에이션] " + " · ".join(val))
    band = [] if fx_mismatch else [(cols[i], fy_close[i] / eps[i]) for i in range(min(n, len(fy_close), len(eps)))
                                   if fy_close[i] and eps[i] and eps[i] > 0]
    if len(band) >= 2:                                      # 그 회사의 '평소' PER 범위 — 각 회계연도 말 주가 ÷ 그해 EPS
        now = _num(info.get("trailingPE"))
        out.append("[회계연도말 PER — 그해 말 주가÷그해 EPS] "
                   + " → ".join(f"FY{str(c)[2:4]} {p:.0f}" for c, p in reversed(band))
                   + (f" → 현재(최근 12개월 이익 기준) {now:.0f}" if now and now > 0 else ""))
    if fx_mismatch:
        out.append("[주의] 재무제표와 주가의 통화가 달라 잉여현금흐름 수익률·PBR·EV/EBITDA·연말 PER·시가총액 비교는 생략했다(PER·PEG는 주당 기준이라 유효).")

    # 실적 모멘텀
    mom = []
    sp = [s for s in (extras.get("surprises") or []) if s is not None]
    if sp:
        mom.append("최근 분기 EPS 서프라이즈(과거→최신) " + " · ".join(f"{s * 100:+.1f}%" for s in sp))
    for lbl, v in (extras.get("est_rev") or {}).items():
        if v is not None:
            mom.append(f"{lbl} EPS 컨센서스 90일 변화 {v * 100:+.1f}%")
    if mom:
        out.append("[실적 모멘텀] " + " · ".join(mom))
    return "\n".join(out) if len(out) > 1 else ""


# ── 조회·캐시 ──────────────────────────────────────────────
def _fetch_inputs(code):
    import yfinance as yf
    t = yf.Ticker(code)
    fin, bs, cf = t.financials, t.balance_sheet, t.cashflow
    try:
        info = t.info or {}
    except Exception:
        info = {}
    extras = {}
    try:                                                    # 회계연도말 종가(연말 PER·시총 변화용)
        h = t.history(period="6y", interval="1mo")["Close"].dropna()
        if len(h):
            idx = h.index.tz_localize(None) if h.index.tz is not None else h.index
            closes = []
            for c in list(fin.columns)[:5]:
                past = h[idx <= c + timedelta(days=31)]
                closes.append(float(past.iloc[-1]) if len(past) else None)
            extras["fy_close"] = closes
    except Exception as e:
        logger.debug(f"도시에 종가 조회 실패 {code}: {e}")
    try:
        eh = t.earnings_history
        if eh is not None and len(eh):
            extras["surprises"] = [_num(x) for x in eh["surprisePercent"].tolist()[-4:]]
    except Exception:
        pass
    try:
        tr = t.eps_trend
        if tr is not None and len(tr):
            rev = {}
            for period, lbl in (("0y", "올해"), ("+1y", "내년")):
                if period in tr.index:
                    cur, old = _num(tr.loc[period, "current"]), _num(tr.loc[period, "90daysAgo"])
                    rev[lbl] = (cur / old - 1) if cur is not None and old else None
            extras["est_rev"] = rev
    except Exception:
        pass
    try:
        ip = t.insider_purchases
        if ip is not None and len(ip):
            r = ip[ip.iloc[:, 0].astype(str).str.startswith("Net Shares Purchased")]
            if len(r):
                extras["insider_net"] = (_num(r["Shares"].iloc[0]), _num(r["Trans"].iloc[0]))
    except Exception:
        pass
    return fin, bs, cf, info, extras


def build_dossier(code) -> str:
    try:
        return format_dossier(*_fetch_inputs(code))
    except Exception as e:
        logger.debug(f"도시에 생성 실패 {code}: {e}")
        return ""


def get_dossier(code, max_age_days=DOSSIER_MAX_AGE_DAYS) -> str:
    """캐시된 도시에(주 1회 갱신). 새로 못 만들면 오래된 캐시라도 돌려준다. 없으면 ''."""
    import db
    cached = None
    try:
        cached = db.get_dossier_cache(code)
    except Exception:
        pass
    if cached and cached.get("body"):
        try:
            if datetime.now() - datetime.fromisoformat(cached["built_at"]) < timedelta(days=max_age_days):
                return cached["body"]
        except Exception:
            pass
    body = build_dossier(code)
    if body:
        try:
            db.save_dossier_cache(code, body)
        except Exception as e:
            logger.warning(f"도시에 캐시 저장 실패 {code}: {e}")
        return body
    return (cached or {}).get("body") or ""

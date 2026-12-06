"""자산배분 가상 계좌 (#278) — 거시·블로그 담당이 운용한다.

개별 종목을 고르는 계좌가 아니라 자산군(국채·금속·통화·산업 묶음)의 비중을 정하는 계좌다.
가상 계좌 전용(실거래 없음). 이 파일은 **집행 배관만** 담는다:
  계좌 상태 읽기 → 맥락 조립(거시 대시보드·최근 글에서 나온 판단·보유·지난 운용 일지)
  → 담당에게 하루 1회 묻기(LLM 1콜) → 비공개 한도로 검증 → ICB db 함수로 가상 체결 → 피드·알림.

전략 비노출(CLAUDE.md): 담을 수 있는 수단, 칸별 상한, 분할 크기, 판단 기준은 전부 미추적 모듈
`alloc_private.py`에만 있다. 그 모듈이 없으면(CI·공개 클론) 이 계좌는 조용히 비활성이다.

비공개 모듈이 제공해야 하는 것:
  UNIVERSE    {코드: {"name": 표시명, "bucket": 칸, "market": "US" | "KRX"[, "cap": 수단 상한 %, "step": 1회 한도 %]}}
  BUCKET_CAP  {칸: 계좌 대비 상한 %}
  LIMITS      {"max_actions", "max_step_pct", "min_step_pct", "cash_floor_pct", "item_cap_pct"}
  PLAYBOOK    담당의 판단 기준(시스템 프롬프트). 응답은 JSON 하나:
              {"view": 공개 한두 문장, "actions": [{"code","side":"매수|매도","pct","reason"}], "journal": 비공개 메모}
  FULLTEXT_MARKERS (선택) 최근 글 판단에 이 표지가 있으면 그 글 본문 일부를 함께 읽힌다

플래그: ALLOC_BOT_ENABLED=true 일 때만 동작(기본 꺼짐 — 머지해도 라이브 무영향).
같은 플래그가 계좌의 공개 노출도 켠다(db.RULE_ACCOUNT_FLAGS). 모델은 ALLOC_MODEL(기본 sonnet).
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, timedelta

import db

try:                                    # 비공개 기준 — 없으면 비활성
    import alloc_private as _rules
except ImportError:
    _rules = None

logger = logging.getLogger("investchat")

ACCOUNT = "자산배분"
BOT = "M"                               # 내부 레터(공개 표기는 aifund.pub_letter)
MODEL = os.getenv("ALLOC_MODEL", "sonnet")
_DAY_KEY = "alloc_last_review"          # ops_state: 마지막 점검일(하루 1회 가드)
_JOURNAL_KEY = "alloc_journal"          # ops_state: 운용 일지(최근 몇 건) — 다음 점검 때 담당이 다시 읽는다
JOURNAL_KEEP = 6
SIGNAL_DAYS = 7
FULLTEXT_MAX = 2                        # 본문까지 붙이는 글 수 상한(프롬프트 크기 관리)


def enabled() -> bool:
    return os.getenv("ALLOC_BOT_ENABLED", "false").lower() == "true" and _rules is not None


# ── 계좌 상태 ─────────────────────────────────────────────
def snapshot(prices: dict, rules=None) -> dict:
    """현금·평가액·코드별 보유(원가·평가·비중·매수 단위)·칸별 비중(%). 시세 없는 보유는 원가로 친다."""
    rules = rules or _rules
    cash = float((db.get_shared_portfolio(ACCOUNT) or {}).get("balance") or 0)
    items: dict = {}
    for p in sorted(db.get_open_positions(account=ACCOUNT), key=lambda r: r["id"]):
        code = p.get("code") or p["symbol"]
        amt, entry, px = float(p.get("amount") or 0), float(p.get("entry_price") or 0), prices.get(code)
        u = rules.UNIVERSE.get(code, {})
        it = items.setdefault(code, {"name": u.get("name") or p["symbol"], "bucket": u.get("bucket", "기타"),
                                     "market": p.get("market") or u.get("market", "US"),
                                     "cost": 0.0, "value": 0.0, "since": (p.get("opened_at") or "")[:10], "lots": []})
        it["cost"] += amt
        it["value"] += amt * (px / entry) if (px and entry) else amt
        it["lots"].append(p["id"])
    nav = cash + sum(i["value"] for i in items.values())
    bucket: dict = {}
    for it in items.values():
        it["pct"] = it["value"] / nav * 100 if nav else 0.0
        bucket[it["bucket"]] = bucket.get(it["bucket"], 0.0) + it["pct"]
    return {"cash": cash, "nav": nav, "cash_pct": cash / nav * 100 if nav else 0.0,
            "items": items, "bucket_pct": bucket}


# ── 한도 검증 (순수 함수) ──────────────────────────────────
def clamp_buy(code: str, pct: float, snap: dict, rules=None) -> tuple[float, str]:
    """매수 요청(계좌 대비 %)을 한도 안으로 줄인다 → (체결할 %, 사유). 0이면 체결하지 않는다."""
    rules = rules or _rules
    u = rules.UNIVERSE.get(code)
    if not u:
        return 0.0, "담을 수 없는 수단"
    lim = rules.LIMITS
    room = {"1회 한도": float(u.get("step", lim["max_step_pct"])),          # 수단별 값이 있으면 그것이 우선
            "칸 상한": rules.BUCKET_CAP.get(u["bucket"], 0.0) - snap["bucket_pct"].get(u["bucket"], 0.0),
            "수단 상한": float(u.get("cap", lim["item_cap_pct"])) - snap["items"].get(code, {}).get("pct", 0.0),
            "현금 하한": snap["cash_pct"] - lim["cash_floor_pct"]}
    tight = min(room, key=room.get)
    ok = min(float(pct), room[tight])
    if ok < lim["min_step_pct"]:
        return 0.0, f"{tight}에 걸림"
    return ok, ("" if ok >= float(pct) - 1e-9 else f"{tight}에 맞춰 줄임")


def clamp_sell(code: str, pct: float, snap: dict, rules=None) -> tuple[float, str]:
    """매도 요청(계좌 대비 %)을 보유분 안으로 → (보유분 중 팔 비율 0~1, 사유).
    팔고 남는 몫이 최소 단위보다 작으면 전부 판다(자투리 방지)."""
    it = snap["items"].get(code)
    if not it or it.get("pct", 0) <= 0:
        return 0.0, "보유하지 않음"
    want = min(float(pct), it["pct"])
    if want <= 0:
        return 0.0, "매도 비중 없음"
    if it["pct"] - want < (rules or _rules).LIMITS["min_step_pct"]:
        return 1.0, ""
    return want / it["pct"], ""


def parse_plan(text: str) -> dict | None:
    """담당의 응답에서 JSON 객체 하나를 꺼내 정리한다. 못 읽으면 None."""
    t = text or ""
    if "{" not in t or "}" not in t:
        return None
    try:
        d = json.loads(t[t.index("{"): t.rindex("}") + 1])
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    acts = []
    for a in d.get("actions") or []:
        if not isinstance(a, dict):
            continue
        try:
            pct = float(a.get("pct") or 0)
        except (TypeError, ValueError):
            continue
        code, side = str(a.get("code") or "").strip().upper(), str(a.get("side") or "").strip()
        if code and side in ("매수", "매도") and pct > 0:
            acts.append({"code": code, "side": side, "pct": pct,
                         "reason": " ".join(str(a.get("reason") or "").split())[:400]})
    return {"view": " ".join(str(d.get("view") or "").split())[:400], "actions": acts,
            "journal": str(d.get("journal") or "").strip()[:1500]}


# ── 맥락 조립 ─────────────────────────────────────────────
def format_account(snap: dict, rules=None) -> str:
    rules = rules or _rules
    out = [f"[내 가상 계좌] 평가액 ₩{snap['nav']:,.0f} · 현금 {snap['cash_pct']:.1f}% "
           f"(현금 하한 {rules.LIMITS['cash_floor_pct']:.0f}%)"]
    for b, cap in rules.BUCKET_CAP.items():
        out.append(f"■ {b} — 지금 {snap['bucket_pct'].get(b, 0.0):.1f}% / 상한 {cap:.0f}%")
        for code, it in snap["items"].items():
            if it["bucket"] == b:
                ret = (it["value"] / it["cost"] - 1) * 100 if it["cost"] else 0.0
                out.append(f"  - {it['name']}({code}) {it['pct']:.1f}% · 수익률 {ret:+.1f}% · 첫 매수 {it['since']}")
    return "\n".join(out)


def format_universe(table: dict, rules=None) -> str:
    """담을 수 있는 수단과 지금 가격 위치. table = {코드: macro_dash.stats 결과}."""
    import macro_dash
    rules = rules or _rules
    out = ["[담을 수 있는 수단 — 이 목록 밖의 것은 살 수 없다]"]
    for code, u in rules.UNIVERSE.items():
        st = table.get(code)
        out.append(f"- {code} · {u['name']} [{u['bucket']}] — "
                   + (macro_dash.line("현재가", st) if st else "시세 없음(오늘은 매매 불가)"))
    return "\n".join(out)


def recent_signals(today: str, days: int = SIGNAL_DAYS, rules=None) -> str:
    """최근 읽은 글에서 담당이 남긴 판단(블로그 리더 기록). 표지가 붙은 글은 본문 일부도 함께."""
    rules = rules or _rules
    since = (date.fromisoformat(today) - timedelta(days=days)).isoformat()
    rows = [r for r in db.get_decision_logs(source="블로그시그널", limit=80) if (r.get("date") or "") >= since]
    if not rows:
        return ""
    markers = tuple(getattr(rules, "FULLTEXT_MARKERS", ()) or ())
    posts = {(p.get("title") or "")[:80]: p for p in db.get_recent_blog_posts(since, 60)} if markers else {}
    out, full = [f"[최근 {days}일간 읽은 글에서 남긴 판단]"], 0
    for r in rows:
        memo = r.get("verdict") == "방향메모"
        title = (r.get("name") if memo else r.get("packet")) or ""
        text = " ".join((r.get("reasoning") or "").split())
        head = "" if memo else f"{r.get('name') or r.get('code')}: "
        out.append(f"- {r.get('date')} [{r.get('verdict')}] 「{title[:60]}」 {head}{text[:500]}")
        post = posts.get(title[:80])
        if post and full < FULLTEXT_MAX and any(m in text for m in markers):
            full += 1
            out.append("  ↳ 그 글 본문(앞부분): " + " ".join((post.get("content") or "").split())[:2500])
    return "\n".join(out)


def _journal() -> list:
    try:
        return json.loads(db.get_ops_state(_JOURNAL_KEY) or "[]")
    except ValueError:
        return []


def _journal_add(entry: dict):
    db.set_ops_state(_JOURNAL_KEY, json.dumps((_journal() + [entry])[-JOURNAL_KEEP:], ensure_ascii=False))


def format_journal(entries: list) -> str:
    if not entries:
        return "[내 운용 일지] 아직 없음 — 오늘이 이 계좌의 첫 점검이다."
    out = ["[내 운용 일지 — 지난 점검 때 내가 남긴 메모]"]
    for e in entries:
        done = " / 체결: " + ", ".join(e["done"]) if e.get("done") else " / 체결 없음"
        out.append(f"- {e.get('date')}{done}\n  {e.get('note') or '(메모 없음)'}")
    return "\n".join(out)


# ── 체결 ──────────────────────────────────────────────────
def execute(actions: list, prices: dict) -> list:
    """매도 먼저, 그다음 매수. 한 번에 max_actions 건까지. 한도에 걸린 요청은 줄이거나 건너뛴다."""
    done = []
    ordered = [a for a in actions if a["side"] == "매도"] + [a for a in actions if a["side"] == "매수"]
    for a in ordered:
        if len(done) >= _rules.LIMITS["max_actions"]:
            break
        code, px = a["code"], prices.get(a["code"])
        if not px:
            logger.info(f"자산배분: {code} 시세 없음 — 건너뜀")
            continue
        snap = snapshot(prices)                              # 직전 체결을 반영한 상태로 다시 검증
        if a["side"] == "매도":
            frac, why = clamp_sell(code, a["pct"], snap)
            if frac <= 0:
                logger.info(f"자산배분: {code} 매도 건너뜀 — {why}")
                continue
            it = snap["items"][code]
            for lot in it["lots"]:
                db.sell_partial(lot, frac, px, a["reason"])
            done.append({**a, "pct": it["pct"] * frac, "price": px, "amount": it["value"] * frac,
                         "name": it["name"], "market": it["market"]})
        else:
            pct, why = clamp_buy(code, a["pct"], snap)
            if pct <= 0:
                logger.info(f"자산배분: {code} 매수 건너뜀 — {why}")
                continue
            u = _rules.UNIVERSE[code]
            amount = min(round(snap["nav"] * pct / 100), snap["cash"])
            _pid, err = db.buy_shared_position(u["name"], code, px, amount, a["reason"],
                                               market=u.get("market", "US"), account=ACCOUNT)
            if err:
                logger.info(f"자산배분: {code} 매수 실패 — {err}")
                continue
            done.append({**a, "pct": pct, "price": px, "amount": amount, "name": u["name"],
                         "market": u.get("market", "US")})
    return done


def _report(plan: dict, done: list):
    """피드(공개 문장만)·오너 알림·판단 기록. 실패해도 체결은 유효."""
    import aifund
    for d in done:
        aifund._narrate(BOT, f"🧺 자산배분 가상 계좌 — {d['name']} 가상 {d['side']}(계좌의 {d['pct']:.1f}%). "
                             f"{d['reason']}", model=MODEL)
        aifund._notify_trade(d["side"], d["name"], d["code"], d["price"], d["amount"], ACCOUNT,
                             d["reason"], d["market"])
        aifund.log_decision("자산배분", BOT, d["code"], d["name"], d["side"], d["reason"], model=MODEL)
    if plan["view"]:
        aifund._narrate(BOT, f"🧺 자산배분 가상 계좌 점검 — {plan['view']}", model=MODEL)
        if not done:
            aifund.log_decision("자산배분", BOT, "-", "일일 점검", "유지", plan["view"], model=MODEL)


def daily_review(force: bool = False) -> dict:
    """평일 하루 1회 — 계좌·시장·최근 글을 보고 비중을 점검한다(LLM 1콜). 꺼져 있으면 no-op.
    워크데이 아침 블록에서 호출. 같은 날 재호출은 건너뛴다."""
    if not enabled():
        return {"skipped": "disabled"}
    import aifund
    import macro_dash
    today = aifund._today_kst()
    if not force and db.get_ops_state(_DAY_KEY) == today:
        return {"skipped": "already_today"}
    db.ensure_alloc_account()
    syms = {c: (c + ".KS" if u.get("market") == "KRX" else c) for c, u in _rules.UNIVERSE.items()}
    series, asof = macro_dash.fetch_closes(list(syms.values()))
    table = {c: st for c, st in ((c, macro_dash.stats(series.get(s))) for c, s in syms.items()) if st}
    prices = {c: st["last"] for c, st in table.items()}
    if not prices:
        return {"skipped": "no_prices"}                      # 시세가 전혀 없으면 판단하지 않는다(다음 출근 때 재시도)
    snap = snapshot(prices)
    context = "\n\n".join(x for x in (
        f"오늘은 {today}다(시세는 {asof} 종가 기준).", format_account(snap), format_universe(table),
        macro_dash.get_block(), recent_signals(today), format_journal(_journal())) if x)
    try:
        from agents import _call_claude_cli
        out = _call_claude_cli(_rules.PLAYBOOK, context + "\n\n오늘의 판단을 JSON 하나로.",
                               timeout=300, model=MODEL)
    except Exception as e:
        logger.warning(f"자산배분 점검 실패: {type(e).__name__}: {e}")
        return {"error": str(e)}                             # 오늘 몫 미소비 → 다음 출근 때 재시도
    db.set_ops_state(_DAY_KEY, today)                        # 응답을 받았으면 오늘 몫은 소비(해석 실패 무한 재시도 방지)
    plan = parse_plan(out)
    if plan is None:
        logger.warning("자산배분: 응답을 해석하지 못함 — 오늘은 매매 없음")
        return {"error": "parse"}
    done = execute(plan["actions"], prices)
    _journal_add({"date": today, "note": plan["journal"],
                  "done": [f"{d['side']} {d['code']} {d['pct']:.1f}%" for d in done]})
    try:
        _report(plan, done)
    except Exception as e:
        logger.warning(f"자산배분 보고 실패: {type(e).__name__}: {e}")
    return {"date": today, "actions": len(done), "view": plan["view"]}

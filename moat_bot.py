"""해자봇 — 분할매수 규칙 가상 계좌 (#269).

LLM 0콜, 순수 규칙, 가상 계좌 전용(실거래 없음). 이 파일은 **집행 배관만** 담는다:
계좌 상태 읽기 → 비공개 규칙 모듈에 "오늘 무엇을 얼마나" 묻기 → ICB db 함수로 가상 매수 기록.

전략 비노출(CLAUDE.md): 종목·비중·분할 수·조건·실행 시각은 전부 미추적 모듈 `moat_private.py`
에만 있다. 그 모듈이 없으면(CI·공개 클론) 이 봇은 조용히 비활성이다.

비공개 모듈이 제공해야 하는 것:
  SYMBOLS            시세를 볼 티커 목록
  SCHEDULE           CronTrigger 인자(dict, KST)
  SEED_LOG/SEED_KIND 과거 가상 매수 기록(jsonl) 경로와 그 줄의 kind 값
  step_amount(symbol, cap) -> float      한 번에 사는 금액
  steps_total(symbol) -> int             총 분할 수
  plan(state, px, prev, cash, cap, freeze) -> list[dict] | None
      오늘 살 것들 [{symbol, price, amount, step, of}] — None 이면 판단 보류(시세 부족 등)

플래그: MOAT_BOT_ENABLED=true 일 때만 동작(기본 꺼짐 — 머지해도 라이브 무영향).
같은 플래그가 계좌의 공개 노출도 켠다(db.RULE_ACCOUNT_FLAGS).
"""
from __future__ import annotations

import json
import logging
import math
import os

import db

try:                                    # 비공개 규칙 — 없으면 비활성
    import moat_private as _rules
except ImportError:
    _rules = None

logger = logging.getLogger("investchat")

ACCOUNT = "해자봇"
_SESSION_KEY = "moat_last_session"      # ops_state: 마지막으로 처리한 미장 거래일(같은 날 재실행 방지)


def enabled() -> bool:
    return os.getenv("MOAT_BOT_ENABLED", "false").lower() == "true" and _rules is not None


def _reason(step: int, of: int) -> str:
    """공개 화면에 그대로 나가는 사유 — 조건·수치 없이 회차만."""
    return f"분할매수 {step}/{of} — 규칙 기반 가상 매수"


def _cap() -> float:
    return float(db.ACCT_SEED[ACCOUNT])


def _state() -> dict:
    """열린 포지션에서 종목별 상태를 복원: {symbol: {sh: 수량 합, last: 직전 매수가, steps: 회차}}."""
    st = {}
    rows = sorted(db.get_open_positions(account=ACCOUNT), key=lambda p: (p.get("opened_at") or "", p["id"]))
    for p in rows:
        s = st.setdefault(p["code"], {"sh": 0.0, "last": None, "steps": 0})
        s["sh"] += p.get("quantity") or 0.0
        s["last"] = p.get("entry_price")
        s["steps"] += 1
    return st


def _closes(symbols) -> tuple[dict, dict, str]:
    """(직전 종가, 그 전 종가, 직전 거래일). 조회 실패 종목은 빠진다."""
    import toss
    px, prev, session = {}, {}, ""
    for s in symbols:
        dc = toss.get_daily_candles(s, count=3)
        if len(dc) >= 2 and dc[-1]["close"] > 0 and dc[-2]["close"] > 0:
            px[s], prev[s] = dc[-1]["close"], dc[-2]["close"]
            session = max(session, dc[-1]["date"])
    return px, prev, session


def _buy(symbol: str, price: float, amount: float, step: int, of: int, opened_at: str | None = None):
    pos_id, err = db.buy_shared_position(symbol, symbol, price, amount, _reason(step, of),
                                         market="US", account=ACCOUNT)
    if err:
        logger.info(f"해자봇 매수 실패 {symbol}: {err}")
        return None
    if opened_at:
        db.set_position_opened_at(pos_id, opened_at)
    return pos_id


def _read_seed_log() -> list[dict]:
    """과거 가상 매수 기록 줄만 골라 읽는다(다른 종류의 줄은 건드리지 않는다). 시간순."""
    rows = []
    with open(os.path.expanduser(_rules.SEED_LOG), encoding="utf-8") as fp:
        for line in fp:
            if _rules.SEED_KIND not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("kind") != _rules.SEED_KIND:
                continue
            px = float(d["px"])
            if not (px > 0 and math.isfinite(px)):
                continue
            rows.append({"symbol": d["symbol"], "price": px, "step": int(d["step"]),
                         "ts": d["ts"][:19].replace("T", " ")})      # 기록은 UTC — opened_at 과 같은 기준
    rows.sort(key=lambda r: r["ts"])
    return rows


def seed_history() -> int | None:
    """과거 가상 매수를 원래 날짜·가격으로 1회 이관. 계좌에 포지션이 하나라도 있으면 아무것도 안 한다(멱등).
    금액은 이 계좌 시드 기준으로 환산(규칙의 1회 금액, 현금 한도 내).
    반환 = 이관 건수. 기록을 못 읽으면 None — 그때는 일일 잡도 쉰다(이력 없이 새로 시작해 버리지 않게)."""
    if not enabled():
        return 0
    db.ensure_moat_account()
    if db.get_all_positions(1, account=ACCOUNT):
        return 0
    try:
        rows = _read_seed_log()                       # 전부 읽고 검증한 뒤에 쓴다(부분 이관 방지)
    except (OSError, KeyError, ValueError, TypeError) as e:
        logger.warning(f"해자봇: 과거 기록을 못 읽음 — 이관·일일 잡 보류 ({type(e).__name__})")
        return None
    cap, n = _cap(), 0
    for r in rows:
        cash = db.get_shared_portfolio(ACCOUNT).get("balance") or 0
        amount = min(_rules.step_amount(r["symbol"], cap), cash)
        if amount <= cap * 1e-4:
            continue
        if _buy(r["symbol"], r["price"], amount, r["step"], _rules.steps_total(r["symbol"]), r["ts"]):
            n += 1
    if n:
        db.set_ops_state(_SESSION_KEY, rows[-1]["ts"][:10])
    logger.info(f"해자봇: 과거 가상 매수 {n}건 이관")
    return n


def daily_run() -> int:
    """미장 마감 후 1일 1회: 직전 거래일 종가로 규칙 평가 → 가상 매수 기록. 반환 = 매수 건수."""
    if not enabled():
        return 0
    if seed_history() is None:
        return 0
    px, prev, session = _closes(_rules.SYMBOLS)
    if not session or (db.get_ops_state(_SESSION_KEY) or "") >= session:
        logger.info("해자봇: 새 거래일 없음 — 생략")          # 휴장·주말·재실행
        return 0
    cash = db.get_shared_portfolio(ACCOUNT).get("balance") or 0
    freeze = {x.strip() for x in os.getenv("MOAT_FREEZE", "").split(",") if x.strip()}
    buys = _rules.plan(_state(), px, prev, cash, _cap(), freeze)
    if buys is None:
        logger.info("해자봇: 판단 보류(시세 부족) — 다음 거래일에 다시")
        return 0
    n = 0
    for b in buys:
        # 종가 기준 가상 체결 — 매수일은 그 거래일로 표기(실행이 늦어져도 같은 날짜)
        if _buy(b["symbol"], b["price"], b["amount"], b["step"], b["of"], f"{session} 21:00:00"):
            n += 1
    db.set_ops_state(_SESSION_KEY, session)
    logger.info(f"해자봇: {session} 가상 매수 {n}건")
    return n


def register_jobs(scheduler):
    """스케줄러 배선 — 실행 시각은 전략의 일부라 비공개 모듈에서 받는다. 꺼져 있거나 모듈이 없으면 무배선."""
    if not enabled():
        return
    from apscheduler.triggers.cron import CronTrigger
    try:
        seed_history()
    except Exception as e:                          # 이관 실패가 서버 기동을 막지 않게
        logger.warning(f"해자봇: 이관 실패 {type(e).__name__}: {e}")
    scheduler.add_job(daily_run, CronTrigger(**_rules.SCHEDULE), id="moat_daily", misfire_grace_time=3600)

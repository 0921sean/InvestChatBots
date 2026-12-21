"""자산배분 가상 계좌(#278) — 배관 테스트. 판단 기준·수단·한도는 비공개 모듈에 있으므로 여기서는 가짜 규칙을 끼운다.
LLM·시세·알림은 전부 가짜(네트워크·모델 호출 0)."""
import json
from types import SimpleNamespace

import pytest

RULES = SimpleNamespace(
    UNIVERSE={"BONDX": {"name": "채권 묶음", "bucket": "채권", "market": "US"},
              "METAL": {"name": "금속 묶음", "bucket": "금속", "market": "US"},
              "111111": {"name": "국내 산업 묶음", "bucket": "산업", "market": "KRX"}},
    BUCKET_CAP={"채권": 10.0, "금속": 5.0, "산업": 20.0},
    LIMITS={"max_actions": 2, "max_step_pct": 3.0, "min_step_pct": 0.5, "cash_floor_pct": 20.0, "item_cap_pct": 8.0},
    PLAYBOOK="(테스트용 기준)", FULLTEXT_MARKERS=("[표지]",))
SERIES = {"BONDX": [100.0] * 60, "METAL": [50.0] * 60, "111111.KS": [20000.0] * 60}


@pytest.fixture
def env(tmp_path, monkeypatch):
    import db
    monkeypatch.setenv("DB_PATH", str(tmp_path / "alloc.db"))
    monkeypatch.setenv("ALLOC_BOT_ENABLED", "true")
    db.init_db()
    db.ensure_alloc_account()
    import agents, aifund, alloc_bot, macro_dash
    monkeypatch.setattr(alloc_bot, "_rules", RULES)
    monkeypatch.setattr(macro_dash, "fetch_closes", lambda symbols: ({s: SERIES[s] for s in symbols if s in SERIES}, "2026-12-04"))
    monkeypatch.setattr(macro_dash, "get_block", lambda *a, **k: "[거시 대시보드 — 가짜]")
    monkeypatch.setattr(aifund, "_notify_trade", lambda *a, **k: None)
    calls = []

    def fake_llm(system, user, timeout=60, model=None):
        calls.append({"system": system, "user": user, "model": model})
        return fake_llm.reply

    fake_llm.reply = json.dumps({"view": "오늘은 그대로 둡니다.", "actions": [], "journal": "기다린다"}, ensure_ascii=False)
    monkeypatch.setattr(agents, "_call_claude_cli", fake_llm)
    return SimpleNamespace(db=db, bot=alloc_bot, llm=fake_llm, calls=calls, monkeypatch=monkeypatch)


def _plan(*actions, view="비중을 조금 옮깁니다.", journal="메모"):
    return json.dumps({"view": view, "journal": journal,
                       "actions": [{"code": c, "side": s, "pct": p, "reason": "가상 계좌 관점의 이유"} for c, s, p in actions]},
                      ensure_ascii=False)


def test_disabled_by_default_makes_no_call(env):
    env.monkeypatch.delenv("ALLOC_BOT_ENABLED")
    assert env.bot.daily_review() == {"skipped": "disabled"}
    assert env.calls == []


def test_inactive_without_private_rules(env):
    env.monkeypatch.setattr(env.bot, "_rules", None)
    assert env.bot.enabled() is False
    assert env.bot.daily_review() == {"skipped": "disabled"} and env.calls == []


def test_clamp_buy_respects_each_limit():
    from alloc_bot import clamp_buy
    snap = {"nav": 100.0, "cash": 100.0, "cash_pct": 100.0, "items": {}, "bucket_pct": {}}
    assert clamp_buy("BONDX", 10, snap, RULES) == (3.0, "1회 한도에 맞춰 줄임")
    assert clamp_buy("BONDX", 2, snap, RULES) == (2.0, "")
    assert clamp_buy("NOPE", 2, snap, RULES)[0] == 0.0                       # 목록 밖
    near_cap = {**snap, "bucket_pct": {"채권": 9.0}, "items": {"BONDX": {"pct": 4.0}}}
    assert clamp_buy("BONDX", 3, near_cap, RULES) == (1.0, "칸 상한에 맞춰 줄임")
    item_cap = {**snap, "bucket_pct": {"산업": 7.8}, "items": {"111111": {"pct": 7.8}}}
    assert clamp_buy("111111", 3, item_cap, RULES)[0] == 0.0                 # 수단 상한까지 0.2%p — 최소 단위 미만
    low_cash = {**snap, "cash_pct": 21.0}
    assert clamp_buy("METAL", 3, low_cash, RULES) == (1.0, "현금 하한에 맞춰 줄임")
    assert clamp_buy("METAL", 3, {**snap, "cash_pct": 20.2}, RULES)[0] == 0.0
    own = SimpleNamespace(UNIVERSE={"SMALL": {"name": "작은 칸", "bucket": "산업", "market": "US", "cap": 2.0, "step": 1.0}},
                          BUCKET_CAP=RULES.BUCKET_CAP, LIMITS=RULES.LIMITS)
    assert clamp_buy("SMALL", 3, snap, own) == (1.0, "1회 한도에 맞춰 줄임")           # 수단별 1회 한도가 우선
    assert clamp_buy("SMALL", 3, {**snap, "items": {"SMALL": {"pct": 1.5}}}, own) == (0.5, "수단 상한에 맞춰 줄임")


def test_clamp_sell_partial_and_dust():
    from alloc_bot import clamp_sell
    snap = {"items": {"BONDX": {"pct": 6.0}}}
    frac, _ = clamp_sell("BONDX", 3, snap, RULES)
    assert frac == pytest.approx(0.5)
    assert clamp_sell("BONDX", 5.8, snap, RULES)[0] == 1.0                   # 남는 몫 0.2%p → 전부
    assert clamp_sell("BONDX", 99, snap, RULES)[0] == 1.0
    assert clamp_sell("METAL", 3, snap, RULES)[0] == 0.0                     # 보유 없음


def test_parse_plan_tolerates_wrapping_and_drops_bad_actions():
    from alloc_bot import parse_plan
    raw = "```json\n" + json.dumps({"view": " 한 줄 \n 요약 ", "journal": "j", "actions": [
        {"code": "bondx", "side": "매수", "pct": "2.5", "reason": "r"},
        {"code": "METAL", "side": "보유", "pct": 1}, {"code": "", "side": "매수", "pct": 1},
        {"code": "METAL", "side": "매도", "pct": "많이"}, "문자열"]}, ensure_ascii=False) + "\n```"
    plan = parse_plan(raw)
    assert plan["view"] == "한 줄 요약" and plan["journal"] == "j"
    assert plan["actions"] == [{"code": "BONDX", "side": "매수", "pct": 2.5, "reason": "r"}]
    assert parse_plan("JSON이 아님") is None and parse_plan("{깨진") is None and parse_plan("[1,2]") is None


def test_daily_review_buys_within_limits_once_a_day(env):
    env.llm.reply = _plan(("BONDX", "매수", 10), ("111111", "매수", 2), ("METAL", "매수", 2))
    res = env.bot.daily_review()
    assert res["actions"] == 2                                               # max_actions=2 — 세 번째는 다음 기회에
    pos = {p["code"]: p for p in env.db.get_open_positions(account="자산배분")}
    assert set(pos) == {"BONDX", "111111"}
    assert pos["BONDX"]["amount"] == 1_500_000 and pos["BONDX"]["market"] == "US"      # 10% 요청 → 1회 한도 3%
    assert pos["111111"]["amount"] == 1_000_000 and pos["111111"]["market"] == "KRX"   # 국내 수단은 .KS 시세로 체결
    assert pos["111111"]["entry_price"] == 20000.0
    assert env.db.get_shared_portfolio("자산배분")["balance"] == 47_500_000
    assert len(env.calls) == 1 and env.calls[0]["system"] == RULES.PLAYBOOK
    assert "[담을 수 있는 수단" in env.calls[0]["user"] and "[거시 대시보드" in env.calls[0]["user"]
    assert "오늘이 이 계좌의 첫 점검" in env.calls[0]["user"]
    assert env.bot.daily_review() == {"skipped": "already_today"} and len(env.calls) == 1
    feed = [m["content"] for m in env.db.get_recent_messages(20, desk="fund")]
    assert sum("자산배분 가상 계좌" in c for c in feed) == 3                 # 체결 2건 + 점검 한 줄
    # 다음 점검 때는 지난 메모와 보유가 맥락에 들어간다
    env.llm.reply = _plan()
    env.bot.daily_review(force=True)
    assert "지난 점검 때 내가 남긴 메모" in env.calls[1]["user"] and "매수 BONDX 3.0%" in env.calls[1]["user"]
    assert "채권 묶음(BONDX) 3.0%" in env.calls[1]["user"]


def test_sells_run_before_buys_and_split_across_lots(env):
    env.llm.reply = _plan(("BONDX", "매수", 3))
    env.bot.daily_review()
    env.llm.reply = _plan(("BONDX", "매수", 3))
    env.bot.daily_review(force=True)                                         # 같은 수단 두 번 매수 → 매수 단위 2개
    assert len(env.db.get_open_positions(account="자산배분")) == 2
    env.llm.reply = _plan(("METAL", "매수", 2), ("BONDX", "매도", 3))
    env.bot.daily_review(force=True)
    pos = env.db.get_open_positions(account="자산배분")
    bond = [p for p in pos if p["code"] == "BONDX"]
    assert [p["amount"] for p in bond] == [750_000, 750_000]                 # 6% 중 3%p 매도 → 단위마다 절반
    assert any(p["code"] == "METAL" for p in pos)
    journal = json.loads(env.db.get_ops_state("alloc_journal"))
    assert journal[-1]["done"] == ["매도 BONDX 3.0%", "매수 METAL 2.0%"]     # 매도가 먼저


def test_model_failure_leaves_today_unconsumed(env):
    def boom(*a, **k):
        raise RuntimeError("token exhausted")
    import agents
    env.monkeypatch.setattr(agents, "_call_claude_cli", boom)
    assert "error" in env.bot.daily_review()
    assert env.db.get_ops_state("alloc_last_review") is None                 # 다음 출근 때 재시도
    assert env.db.get_open_positions(account="자산배분") == []


def test_unparseable_reply_trades_nothing_and_is_not_retried(env):
    env.llm.reply = "죄송합니다, 판단이 어렵습니다."
    assert env.bot.daily_review() == {"error": "parse"}
    assert env.db.get_open_positions(account="자산배분") == []
    assert env.bot.daily_review() == {"skipped": "already_today"}


def test_recent_signals_attach_post_text_only_when_marked(env):
    import aifund
    today = aifund._today_kst()
    with env.db._conn() as con:
        con.execute("INSERT INTO blog_posts (blog_id, log_no, title, post_date, content) VALUES (?,?,?,?,?)",
                    ("b", "1", "표지 있는 글", today, "본문 원문 가나다"))
        con.execute("INSERT INTO blog_posts (blog_id, log_no, title, post_date, content) VALUES (?,?,?,?,?)",
                    ("b", "2", "표지 없는 글", today, "다른 본문 라마바"))
    aifund.log_decision("블로그시그널", "M", "-", "표지 있는 글", "방향메모", "[표지] 비중을 줄였다는 글")
    aifund.log_decision("블로그시그널", "M", "-", "표지 없는 글", "방향메모", "일반 메모")
    txt = env.bot.recent_signals(today)
    assert "「표지 있는 글」" in txt and "본문 원문 가나다" in txt
    assert "「표지 없는 글」" in txt and "다른 본문 라마바" not in txt


def test_account_hidden_from_public_api_until_flag(env):
    import main
    env.monkeypatch.setattr(main, "_ensure_prices", lambda positions: None)
    env.monkeypatch.setattr(main, "_price_cache", {})
    env.db.ensure_desk_accounts()
    env.llm.reply = _plan(("BONDX", "매수", 3))
    env.bot.daily_review()
    fund = main.api_fund()
    assert "자산배분" in fund["accounts"]
    member = next(m for m in fund["roster"] if m["name"] == "자산배분")
    assert member["model"] == "Claude" and member["role"] == "자산 배분 가상 계좌"
    env.monkeypatch.delenv("ALLOC_BOT_ENABLED")
    off = json.dumps({"fund": main.api_fund(), "positions": main.api_positions()}, ensure_ascii=False, default=str)
    assert "자산배분" not in off and "채권 묶음" not in off

"""봇 직위 산정(ranks.py) 테스트 — 픽 성과 크레딧·사다리·A 고정."""
import ranks


def test_approvers_parsing():
    assert ranks._approvers("발굴주 매수 (P,W)") == {"P", "W"}
    assert ranks._approvers("Q 되돌림 진입 · 관심 P,W,H") == {"Q", "P", "W", "H"}
    assert ranks._approvers("committee 승계 (실적왕+역추세봇 매수)") == {"H"}
    assert ranks._approvers("") == set()


def test_rank_ladder_thresholds():
    assert ranks._rank_for(-5) == "신입"
    assert ranks._rank_for(0) == "주임"
    assert ranks._rank_for(12) == "과장"
    assert ranks._rank_for(150) == "상무"


def test_compute_and_A_fixed():
    positions = [
        {"status": "closed", "pnl_pct": 20.0, "reasoning": "Q 되돌림 진입 · 관심 H"},
        {"status": "open", "unrealized_pnl_pct": 40.0, "reasoning": "발굴주 매수 (P)"},
        {"status": "open", "unrealized_pnl_pct": None, "reasoning": "발굴주 매수 (W)"},  # 값 없음 → 제외
    ]
    rk = ranks.compute_ranks(positions)
    assert rk["H"] == "차장"        # 20% → 차장
    assert rk["Q"] == "차장"        # 20% → 차장
    assert rk["P"] == "부장"        # 40% → 부장
    assert "W" not in rk            # 수익률 값 없어 픽 제외
    # A는 픽이 있어도 신입 고정
    assert ranks.rank_of("A", {"A": "부장"}) == "신입"
    assert ranks.rank_of("W", rk) == "신입"   # 픽 없으면 신입


def test_compute_returns_and_return_of():
    positions = [
        {"status": "closed", "pnl_pct": 20.0, "reasoning": "Q 되돌림 진입 · 관심 H"},
        {"status": "open", "unrealized_pnl_pct": 40.0, "reasoning": "발굴주 매수 (P)"},
    ]
    r = ranks.compute_returns(positions)
    assert r["H"] == 20.0 and r["Q"] == 20.0 and r["P"] == 40.0
    assert ranks.return_of("P", r) == 40.0
    assert ranks.return_of("A", r) is None      # A 비매매
    assert ranks.return_of("W", r) is None      # 픽 없음


def test_macro_and_quality_bots_are_credited():
    # 거시·블로그 담당(M)과 품질 담당(G)의 픽도 집계된다(#276) — 빠져 있어 보유 종목이 있어도 수익률이 안 나왔다
    assert ranks._approvers("오너 승인 매수 (M) · 이 회사는 배로 가스를 실어 나르는 회사입니다.") == {"M"}
    assert ranks._approvers("봇 자율 매수 (P,G)") == {"P", "G"}
    r = ranks.compute_returns([
        {"status": "open", "unrealized_pnl_pct": 10.0, "reasoning": "오너 승인 매수 (M) · 논지"},
        {"status": "closed", "pnl_pct": -20.0, "reasoning": "오너 승인 매수 (M) · 논지"},
    ])
    assert ranks.return_of("M", r) == -5.0          # 보유(평가)와 청산(실현)의 평균


def test_letters_inside_thesis_text_are_not_approvers():
    # 머리말 뒤에 붙는 긴 논지 문장 속 낱글자(S 등급, Q 3분기 …)를 찬성봇으로 오인하지 않는다
    assert ranks._approvers("오너 승인 매수 (M) · 신용등급 S 를 받은 회사로 Q 마다 배당을 늘립니다.") == {"M"}
    assert ranks._approvers("Q 타이밍 승인 (P/W/H 확신·타이밍 이상무) · 관심 H") == {"Q", "H"}   # 기존 형식 그대로

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.executors.pool import ThreadPoolExecutor

from aifund import (run_largecap_cycle, run_discovery_cycle, run_bottleneck_curation,
                    run_macro_briefing, run_q_index_desk, run_risk_review, run_weekly_report,
                    run_split_adjust, run_workday, WORKDAY_ENABLED, _disk_watch)


def _refresh_market_snapshot():
    """사이드바 'Live' 시황(지수·뉴스·TA) 갱신 — committee 은퇴(2026-08) 후 갱신 주체가
    사라져 7/31 데이터가 계속 Live로 표시되던 문제. LLM 미사용(데이터 조회만)."""
    import json
    from orchestrator import fetch_market_data, fetch_news, fetch_technical_analysis
    from db import save_market_snapshot
    data = fetch_market_data()
    news = fetch_news(max_items=8)
    try:
        ta = fetch_technical_analysis()
    except Exception:
        ta = {}
    if data:
        save_market_snapshot(json.dumps({"data": data, "news": news, "ta": ta}))


def _capture_benchmark():
    """지수 벤치마크 일일 스냅샷 — committee 스케줄러 은퇴 후 여기서 담당(데스크 게이트와 무관)."""
    from datetime import datetime, timezone, timedelta
    import benchmark
    today = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    benchmark.capture_snapshot(today)


def start_scheduler():
    """통일 데스크 자동 스케줄 — 컷오버(#98).
    WORKDAY_ENABLED=True(기본 운영): 고정 시간표 폐지 — keeper(평일 05:30~21:30 매시 30분)가
      워크데이를 시작/재개(락으로 중복 방지). 출근 → 아침 블록 → 종일 스터디 라운드 → 22시 퇴근.
      토큰 소진·서버 재시작에도 keeper가 다음 시각에 자동 재출근.
    WORKDAY_ENABLED=False(롤백): 기존 고정 시간표(05:40 브리핑 … 0/12/18 발굴)로 복귀.
    committee 스케줄러는 은퇴(잡 제거). committee 코드·DB는 보존."""
    scheduler = BackgroundScheduler(
        timezone="Asia/Seoul",
        executors={"default": ThreadPoolExecutor(max_workers=6)},
        job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": 600},
    )
    if WORKDAY_ENABLED:
        # keeper 하나가 전부 — run_workday 내부에서 브리핑·큐레이션·대형주·Q지수·리스크(전부
        # 하루 1회 가드·멱등) 후 발굴 스터디 라운드 반복. 05:30 첫 출근, 이후 매시 30분 재개 시도.
        scheduler.add_job(run_workday,
                          CronTrigger(hour='5-21', minute=30, day_of_week='mon-fri'),
                          id="workday_keeper", misfire_grace_time=1800)
    else:
        # ── 롤백용 고정 시간표 (WORKDAY_ENABLED=false) ──
        scheduler.add_job(run_largecap_cycle,
                          CronTrigger(hour=6, minute=0, day_of_week='mon-fri'),
                          id="largecap_cycle", misfire_grace_time=600)
        scheduler.add_job(run_discovery_cycle,
                          CronTrigger(hour="0,12,18", minute=0, day_of_week='mon-fri'),
                          id="discovery_cycle", misfire_grace_time=600)
        scheduler.add_job(run_bottleneck_curation,
                          CronTrigger(hour=5, minute=50, day_of_week='mon-fri'),
                          id="bottleneck_curation", misfire_grace_time=1800)
        scheduler.add_job(run_macro_briefing,
                          CronTrigger(hour=5, minute=40, day_of_week='mon-fri'),
                          id="macro_briefing", misfire_grace_time=1800)
        scheduler.add_job(run_q_index_desk,
                          CronTrigger(hour=6, minute=10, day_of_week='mon-fri'),
                          id="q_index_desk", misfire_grace_time=1800)
        scheduler.add_job(run_risk_review,
                          CronTrigger(hour=6, minute=20, day_of_week='mon-fri'),
                          id="risk_review", misfire_grace_time=1800)
    # 05:15: 액면분할 자동 반영(#170) — 미장 마감 후 열린 US 포지션의 분할 감지·조정.
    # 데이터 정합 유지 작업이라 데스크 게이트와 무관하게 항상(LLM 0콜).
    scheduler.add_job(run_split_adjust,
                      CronTrigger(hour=5, minute=15, day_of_week='mon-fri'),
                      id="split_adjust", misfire_grace_time=3600)
    # 06시: 지수 벤치마크 스냅샷 (SPY·QQQ·코스피 등). 데스크 게이트와 무관하게 항상.
    scheduler.add_job(_capture_benchmark,
                      CronTrigger(hour=6, minute=0, day_of_week='mon-fri'),
                      id="benchmark_snapshot", misfire_grace_time=3600)
    # 토 09:00: 주간 성과 리포트(오너 전용, 결정적 계산·LLM 0) — 봇 채점 + 결재 부가가치 + 데이터 헬스.
    scheduler.add_job(run_weekly_report,
                      CronTrigger(hour=9, minute=0, day_of_week='sat'),
                      id="weekly_report", misfire_grace_time=3600)
    # 신뢰성: 매일 03:00 DB 백업(핫·무결성·회전·오프사이트) + 15분마다 워치독(디스크·DB → 세이프모드).
    import ops
    # 시황 스냅샷(사이드바 Live 지수·뉴스) — 평일 30분마다. 미장·국장 모두 커버.
    scheduler.add_job(_refresh_market_snapshot,
                      CronTrigger(minute="*/30"),
                      id="market_snapshot", misfire_grace_time=900)
    scheduler.add_job(ops.backup_db, CronTrigger(hour=3, minute=0),
                      id="db_backup", misfire_grace_time=3600)
    # 디스크 여유 2단계 알림(#295)도 여기서 — 워크데이 밖(야간·주말·03:00 백업)까지 24시간. 캡은 워크데이와 같은 카운터.
    # 맨 앞에 둔다: 디스크가 가득 차면 하트비트 기록(DB 쓰기)부터 실패해 잡이 거기서 멈춘다. 감시는 예외를 삼킨다.
    scheduler.add_job(lambda: (_disk_watch(), ops.beat(), ops.watchdog()), CronTrigger(minute="*/15"),
                      id="watchdog", misfire_grace_time=600)
    # 비공개 실험 계좌 잡 — 규칙·시각은 미추적 모듈 안에 있다. 모듈이 없으면(CI·공개 클론) 건너뜀.
    try:
        import reversal_bot
        reversal_bot.register_jobs(scheduler)
    except ImportError:
        pass
    # 분할매수 규칙 계좌(#269) — 배관은 추적 모듈, 규칙·시각은 미추적 모듈. 플래그 꺼짐·규칙 없음이면 무배선.
    import moat_bot
    moat_bot.register_jobs(scheduler)
    scheduler.start()
    return scheduler

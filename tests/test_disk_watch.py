"""디스크 여유 감시(#295) — 임계 경계 · 하루 1회 캡 · 단계 전환 · 상황판 한 줄 · 워크데이 배선 · 15분 워치독 잡 배선
· 경고 야간 보류(#299).

디스크 여유와 오너 알림은 전부 목킹한다(실제 디스크 상태·실발송과 무관하게 같은 결과). DB는 일회용.
"""
import types
from datetime import datetime, timezone, timedelta

import pytest

import aifund

GB = 1024          # ops.disk_free_mb 단위(MB) 기준 1GB


@pytest.fixture
def disk(tmp_path, monkeypatch):
    """일회용 DB + 목킹된 디스크 여유(`disk.free_mb`) · 날짜·시(`disk.day`·`disk.hour`, 기본 09시) · 오너 알림 기록(`disk.sent`)."""
    import db, notifier, ops
    monkeypatch.setenv("DB_PATH", str(tmp_path / "disk.db"))
    db.init_db()
    st = types.SimpleNamespace(free_mb=100 * GB, day=14, hour=9, sent=[])
    monkeypatch.setattr(ops, "DISK_WARN_GB", 5.0)                 # 셸의 오버라이드와 무관하게 기본선으로
    monkeypatch.setattr(ops, "DISK_CRIT_GB", 2.0)
    monkeypatch.setattr(ops, "DISK_WARN_QUIET_START", 22)
    monkeypatch.setattr(ops, "DISK_WARN_QUIET_END", 8)
    monkeypatch.setattr(ops, "disk_free_mb", lambda: st.free_mb)
    monkeypatch.setattr(ops, "_kst",
                        lambda: datetime(2026, 12, st.day, st.hour, 0, tzinfo=timezone(timedelta(hours=9))))
    monkeypatch.setattr(notifier, "notify", lambda title, body, **k: st.sent.append((title, body)))
    return st


def _check(st, free_mb):
    import ops
    st.free_mb = free_mb
    return ops.check_disk_space()


# ── 임계 경계 ──────────────────────────────────────────
@pytest.mark.parametrize("free_mb, level", [
    (100 * GB, None),
    (5 * GB, None),               # 정확히 5GB는 정상 — '미만'만 경고
    (5 * GB - 1, "warning"),
    (2 * GB, "warning"),          # 정확히 2GB는 아직 경고
    (2 * GB - 1, "critical"),
    (0, "critical"),
    (-1, None),                   # 측정 실패(-1)는 단계 없음 — 알리지 않는다
])
def test_disk_level_boundaries(disk, free_mb, level):
    import ops
    assert ops.disk_level(free_mb) == level
    r = _check(disk, free_mb)
    assert r["level"] == level and r["notified"] is (level is not None)
    assert len(disk.sent) == (1 if level else 0)


def test_thresholds_env_override(monkeypatch):
    # 상수는 import 시점에 환경변수를 읽는다 — 도는 ops 모듈은 건드리지 않고 별도 사본으로 확인
    import importlib.util, ops
    monkeypatch.setenv("DISK_WARN_GB", "10")
    monkeypatch.setenv("DISK_CRIT_GB", "3.5")
    spec = importlib.util.spec_from_file_location("ops_env_probe", ops.__file__)
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    assert (probe.DISK_WARN_GB, probe.DISK_CRIT_GB) == (10.0, 3.5)
    assert probe.disk_level(9 * GB) == "warning" and probe.disk_level(3 * GB) == "critical"


def test_measures_the_volume_holding_the_db(tmp_path, monkeypatch):
    # 여유 공간은 라이브 DB 파일이 있는 볼륨에서 잰다(shutil.disk_usage에 DB 경로를 넘긴다)
    import ops
    asked = []
    monkeypatch.setenv("DB_PATH", str(tmp_path / "live.db"))
    monkeypatch.setattr(ops.shutil, "disk_usage",
                        lambda p: (asked.append(p), types.SimpleNamespace(free=3 * GB * 1024 * 1024))[1])
    assert ops.disk_free_mb() == 3 * GB and asked == [str(tmp_path / "live.db")]


# ── 알림 내용 ──────────────────────────────────────────
def test_warning_message_has_free_gb_and_level(disk):
    _check(disk, int(3.4 * GB))
    (title, body), = disk.sent
    assert "경고" in title and "3.4GB" in body and "경고(5GB 미만)" in body
    assert "라이브 DB 쓰기 실패 위험" not in body                  # 위험 단계 전용 문구


def test_critical_message_names_db_write_risk(disk):
    _check(disk, int(1.5 * GB))
    (title, body), = disk.sent
    assert "위험" in title and "1.5GB" in body and "위험(2GB 미만)" in body
    assert "라이브 DB 쓰기 실패 위험" in body


# ── 하루 1회 캡 ────────────────────────────────────────
def test_same_level_notifies_once_per_day(disk):
    import db
    assert _check(disk, 4 * GB)["notified"] is True
    for _ in range(5):                                            # 같은 날 사이클이 몇 번 돌아도
        assert _check(disk, 3 * GB)["notified"] is False
    assert len(disk.sent) == 1
    assert db.count_daily_counter("disk_alert_warning", "2026-12-14") == 1   # 캡은 DB에 — 재시작해도 유지
    disk.day = 15                                                 # 날이 바뀌면 다시 1회
    assert _check(disk, 3 * GB)["notified"] is True
    assert len(disk.sent) == 2


def test_critical_cap_once_per_day(disk):
    assert _check(disk, 1 * GB)["notified"] is True
    assert _check(disk, 1 * GB)["notified"] is False
    assert _check(disk, 500)["notified"] is False
    assert len(disk.sent) == 1


def test_healthy_disk_writes_no_counter(disk):
    import db
    assert _check(disk, 50 * GB) == {"free_mb": 50 * GB, "level": None, "notified": False}
    assert db.get_ops_state("disk_alert_warning:2026-12-14") is None and disk.sent == []


# ── 단계 전환 ──────────────────────────────────────────
def test_escalation_same_day_notifies_again(disk):
    # 아침에 경고를 알렸어도, 같은 날 위험으로 나빠지면 한 번 더 알린다(가장 놓치면 안 되는 알림)
    assert _check(disk, 4 * GB)["notified"] is True
    assert _check(disk, 1 * GB)["notified"] is True
    assert [("경고" in t, "위험" in t) for t, _ in disk.sent] == [(True, False), (False, True)]
    assert _check(disk, 1 * GB)["notified"] is False              # 위험도 하루 1회
    assert len(disk.sent) == 2


def test_deescalation_same_day_is_silent(disk):
    # 위험을 알린 날 일부만 정리돼 경고 구간으로 돌아오면 다시 알리지 않는다 — 다음 날에도 낮으면 그때 알린다
    assert _check(disk, 1 * GB)["notified"] is True
    assert _check(disk, 3 * GB)["notified"] is False
    assert len(disk.sent) == 1
    disk.day = 15
    assert _check(disk, 3 * GB)["notified"] is True and "경고" in disk.sent[-1][0]


def test_recovery_then_relapse_same_day_stays_capped(disk):
    assert _check(disk, 4 * GB)["notified"] is True
    assert _check(disk, 20 * GB) == {"free_mb": 20 * GB, "level": None, "notified": False}   # 정리됨
    assert _check(disk, 4 * GB)["notified"] is False              # 같은 날 다시 내려가도 경고는 1회
    assert len(disk.sent) == 1


def test_alert_goes_out_even_if_cap_write_fails(disk, monkeypatch):
    # 디스크가 가득 차면 캡 기록(DB 쓰기)부터 실패한다 — 그 순간에도 알림은 이미 나가 있어야 한다
    import db
    def full(*a, **k):
        raise OSError("database or disk is full")
    monkeypatch.setattr(db, "incr_daily_counter", full)
    with pytest.raises(OSError):
        _check(disk, 100)
    assert len(disk.sent) == 1 and "라이브 DB 쓰기 실패 위험" in disk.sent[0][1]


# ── 경고 야간 보류(#299) — 경고는 밤에 미뤄 아침 첫 체크에, 위험은 24시간 즉시 ──
def _at(st, day, hour, free_mb):
    st.day, st.hour = day, hour
    return _check(st, free_mb)["notified"]


@pytest.mark.parametrize("hour, sent", [
    (21, True),                   # 보류 시작 직전
    (22, False),                  # 시작 시각부터 보류(포함)
    (23, False), (0, False), (7, False),
    (8, True),                    # 끝 시각의 첫 체크부터 발송(미포함)
    (12, True),
])
def test_warning_quiet_hours_boundaries(disk, hour, sent):
    assert _at(disk, 14, hour, 4 * GB) is sent
    assert len(disk.sent) == (1 if sent else 0)


def test_night_warning_is_held_until_first_morning_check(disk):
    import db
    assert _at(disk, 14, 23, 4 * GB) is False                     # 밤 11시 — 경고선 아래지만 보내지 않는다
    for hour in (0, 3, 7):                                        # 자정을 넘겨 캡의 하루가 바뀌어도 계속 보류
        assert _at(disk, 15, hour, 4 * GB) is False
    assert disk.sent == []
    for day in ("2026-12-14", "2026-12-15"):                      # 보류는 캡을 쓰지 않는다 — 썼다면 아침 발송이 막힌다
        assert db.count_daily_counter("disk_alert_warning", day) == 0
    assert _at(disk, 15, 8, int(3.4 * GB)) is True                # 아침 첫 체크 — 그때 다시 잰 값으로
    assert len(disk.sent) == 1 and "경고" in disk.sent[0][0] and "3.4GB" in disk.sent[0][1]
    for hour in (8, 12, 21, 22, 23):                              # 그날 캡은 그대로 하루 1회
        assert _at(disk, 15, hour, 3 * GB) is False
    assert len(disk.sent) == 1
    assert db.count_daily_counter("disk_alert_warning", "2026-12-15") == 1


def test_night_warning_that_recovers_by_morning_sends_nothing(disk):
    # 보류는 '적어 뒀다 보내기'가 아니다 — 아침에 다시 재서 그때도 선 아래일 때만 알린다
    assert _at(disk, 14, 23, 4 * GB) is False
    assert _at(disk, 15, 8, 20 * GB) is False
    assert disk.sent == []


@pytest.mark.parametrize("hour", [22, 23, 0, 3, 7])
def test_night_critical_is_immediate(disk, hour):
    assert _at(disk, 14, hour, 1 * GB) is True
    (title, body), = disk.sent
    assert "위험" in title and "라이브 DB 쓰기 실패 위험" in body
    assert _at(disk, 14, hour, 1 * GB) is False                   # 위험의 하루 1회 캡은 밤에도 그대로
    assert len(disk.sent) == 1


def test_daytime_warning_then_next_one_waits_for_morning(disk):
    # 낮에 알린 날 밤은 조용하고, 다음 날 몫은 자정 틱이 아니라 아침에 나간다(#296 이후의 00:00 경고가 없어진다)
    assert _at(disk, 14, 10, 4 * GB) is True
    for day, hour in ((14, 22), (14, 23), (15, 0), (15, 7)):
        assert _at(disk, day, hour, 4 * GB) is False
    assert len(disk.sent) == 1
    assert _at(disk, 15, 8, 4 * GB) is True
    assert len(disk.sent) == 2


def test_held_warning_escalating_at_night_alerts_at_once(disk):
    # 밤에 경고를 미루던 중 위험선 아래로 — 위험은 아침을 기다리지 않는다
    assert _at(disk, 15, 1, 4 * GB) is False
    assert _at(disk, 15, 2, 1 * GB) is True
    assert len(disk.sent) == 1 and "위험" in disk.sent[0][0]
    assert _at(disk, 15, 8, 3 * GB) is False                      # 위험을 알린 날의 경고는 생략(기존 규칙) — 아침에도
    assert len(disk.sent) == 1
    assert _at(disk, 16, 8, 3 * GB) is True and "경고" in disk.sent[-1][0]   # 다음 날 아침엔 경고


def test_daytime_warning_escalating_at_night_alerts_again(disk):
    assert _at(disk, 14, 10, 4 * GB) is True
    assert _at(disk, 14, 23, 1 * GB) is True                      # 낮에 경고를 알린 날 밤의 위험 — 한 번 더(기존 규칙)
    assert [("경고" in t, "위험" in t) for t, _ in disk.sent] == [(True, False), (False, True)]


def test_critical_cap_rolls_over_at_midnight_as_before(disk):
    # 위험은 손대지 않았다 — 캡의 하루가 바뀌면 밤이어도 다시 알린다
    assert _at(disk, 14, 23, 1 * GB) is True
    assert _at(disk, 15, 0, 1 * GB) is True
    assert len(disk.sent) == 2


def test_quiet_hours_env_override(monkeypatch):
    # 경계 시각도 import 시점에 환경변수를 읽는다 — 별도 사본으로 확인(위 임계값 테스트와 같은 방식)
    import importlib.util, ops

    def quiet_hours(start=None, end=None):
        for name, v in (("DISK_WARN_QUIET_START", start), ("DISK_WARN_QUIET_END", end)):
            monkeypatch.delenv(name, raising=False) if v is None else monkeypatch.setenv(name, v)
        spec = importlib.util.spec_from_file_location("ops_env_probe", ops.__file__)
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        return [h for h in range(24) if probe._disk_warn_quiet(h)]

    assert quiet_hours() == [0, 1, 2, 3, 4, 5, 6, 7, 22, 23]      # 기본 22시~08시
    assert quiet_hours("23", "6") == [0, 1, 2, 3, 4, 5, 23]       # 자정을 넘는 구간
    assert quiet_hours("1", "5") == [1, 2, 3, 4]                  # 같은 날 안의 구간
    assert quiet_hours("0", "0") == []                            # 시작=끝 → 보류 없음(종전 동작)


# ── 주간 상황판 한 줄 ───────────────────────────────────
@pytest.mark.parametrize("free_mb, line", [
    (int(12.3 * GB), "디스크 여유 12.3GB (정상)"),
    (int(3.4 * GB), "디스크 여유 3.4GB — ⚠️ 경고(5GB 미만)"),
    (int(1.5 * GB), "디스크 여유 1.5GB — 🚨 위험(2GB 미만) · 라이브 DB 쓰기 실패 위험"),
    (-1, "디스크 여유: 측정 실패"),
])
def test_weekly_board_shows_disk_line(disk, monkeypatch, free_mb, line):
    import db, fetchers
    db.ensure_desk_accounts()
    monkeypatch.setattr(fetchers, "fetch_stock_price", lambda c: 100.0)
    monkeypatch.setattr(aifund, "LARGECAP_EXIT_RULE", None)
    disk.free_mb = free_mb
    aifund.run_weekly_report()
    c = db.get_latest_weekly_report()["content"]
    todo = c[c.index("■ 사장님 할 일"):c.index("■ 관전 지표")]
    assert line in todo.splitlines()
    assert [t for t, _ in disk.sent] == ["📊 상황판 도착"]         # 상황판은 보여 주기만 — 디스크 알림은 따로 안 보낸다


# ── 워크데이 배선 ──────────────────────────────────────
def _workday(monkeypatch, end_hour):
    monkeypatch.setattr(aifund, "NEW_DESK_ENABLED", True)
    monkeypatch.setattr(aifund, "WORKDAY_ENABLED", True)
    monkeypatch.setattr(aifund, "_workday_date", None)
    monkeypatch.setattr(aifund, "WORKDAY_END_HOUR", end_hour)
    monkeypatch.setattr(aifund, "_narrate", lambda *a, **k: None)
    for fn in ("run_macro_briefing", "run_blog_stock_review", "_run_alloc_review", "run_bottleneck_curation",
               "run_j_index_review", "run_q_index_desk", "run_risk_review"):
        monkeypatch.setattr(aifund, fn, lambda *a, **k: None)


def test_workday_checks_disk_at_clock_in_and_each_round(monkeypatch):
    import agents, ops
    order = []
    _workday(monkeypatch, end_hour=24)                            # 루프 진입(실행 시각 무관)
    monkeypatch.setattr(ops, "check_disk_space", lambda: order.append("disk"))
    monkeypatch.setattr(aifund, "run_largecap_cycle", lambda *a, **k: order.append("morning"))
    monkeypatch.setattr(aifund, "run_discovery_cycle", lambda *a, **k: order.append("round"))
    monkeypatch.setattr(agents, "is_claude_token_exhausted", lambda: False)
    monkeypatch.setattr(aifund, "_user_active", lambda: False)
    naps = []
    def sleep(_s):                                               # 두 번째 라운드 뒤 휴식에서 루프 탈출
        naps.append(1)
        if len(naps) == 2:
            raise KeyboardInterrupt
    monkeypatch.setattr(aifund._time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        aifund.run_workday()
    assert order == ["disk", "morning", "disk", "round", "disk", "round"]   # 출근 직후 + 라운드 시작마다


def test_workday_survives_disk_check_failure(monkeypatch):
    import ops
    _workday(monkeypatch, end_hour=0)                             # 아침 블록만 돌고 퇴근
    monkeypatch.setattr(aifund, "run_largecap_cycle", lambda *a, **k: None)
    def boom():
        raise RuntimeError("statvfs 실패")
    monkeypatch.setattr(ops, "check_disk_space", boom)
    assert aifund.run_workday() == {"rounds": 0}                  # 감시가 깨져도 워크데이는 계속


# ── 15분 워치독 잡 배선(워크데이 밖 — 야간·주말) ─────────────
def _watchdog_job(monkeypatch):
    """start_scheduler()가 'watchdog'으로 등록하는 잡 함수와 트리거. 스케줄러는 띄우지 않는다(등록만 받아 적는다)."""
    import sys, moat_bot, scheduler
    jobs = {}

    class Recorder:
        def __init__(self, *a, **k):
            pass

        def add_job(self, fn, trigger=None, **k):
            jobs[k.get("id")] = (fn, trigger)

        def start(self):
            pass

    monkeypatch.setattr(scheduler, "BackgroundScheduler", Recorder)
    monkeypatch.setattr(moat_bot, "register_jobs", lambda s: None)        # 규칙 계좌 배선은 이 테스트 밖
    monkeypatch.setitem(sys.modules, "reversal_bot", types.SimpleNamespace(register_jobs=lambda s: None))
    scheduler.start_scheduler()
    return jobs["watchdog"]


def test_watchdog_job_checks_disk_around_the_clock(monkeypatch):
    import ops
    order = []
    job, trigger = _watchdog_job(monkeypatch)
    for name in ("check_disk_space", "beat", "watchdog"):
        monkeypatch.setattr(ops, name, lambda name=name: order.append(name))
    job()
    assert order == ["check_disk_space", "beat", "watchdog"]      # 감시가 맨 앞 — 뒤의 DB 쓰기가 실패해도 알림은 나가 있다
    when = {f.name: str(f) for f in trigger.fields}
    assert (when["minute"], when["hour"], when["day_of_week"]) == ("*/15", "*", "*")   # 15분마다 · 매시 · 주말 포함


def test_watchdog_job_alerts_off_hours_within_the_same_daily_cap(disk, monkeypatch):
    # 워크데이가 안 도는 토요일에도 알린다. 캡은 워크데이 감시와 같은 카운터 — 잡이 하루 96번 돌아도 단계별 1회
    import db
    job, _ = _watchdog_job(monkeypatch)
    disk.day, disk.free_mb = 19, 4 * GB                           # 2026-12-19(토)
    for _ in range(4):
        job()
    assert len(disk.sent) == 1 and "경고" in disk.sent[0][0]
    aifund._disk_watch()                                          # 같은 날 워크데이 쪽 감시가 돌아도 추가 알림 없음
    assert len(disk.sent) == 1
    assert db.count_daily_counter("disk_alert_warning", "2026-12-19") == 1
    disk.free_mb = 1 * GB                                         # 밤사이 위험선 아래로 — 한 번 더
    job(); job()
    assert [("경고" in t, "위험" in t) for t, _ in disk.sent] == [(True, False), (False, True)]


def test_both_callers_hold_night_warnings_but_not_critical(disk, monkeypatch):
    # 야간 보류(#299)는 ops.check_disk_space 안에 있다 — 워치독 잡과 워크데이 감시가 같은 규칙을 탄다
    job, _ = _watchdog_job(monkeypatch)
    disk.day, disk.hour, disk.free_mb = 19, 2, 4 * GB             # 2026-12-19(토) 새벽 2시
    job(); aifund._disk_watch()
    assert disk.sent == []
    disk.hour = 8                                                 # 아침 첫 틱 — 어느 쪽이 먼저 불러도 1회
    job(); aifund._disk_watch()
    assert len(disk.sent) == 1 and "경고" in disk.sent[0][0]
    disk.day, disk.hour, disk.free_mb = 20, 2, 1 * GB             # 다음 날 새벽 위험선 아래로 — 그 틱에서 즉시
    job()
    assert len(disk.sent) == 2 and "위험" in disk.sent[1][0]


def test_watchdog_job_survives_disk_check_failure(monkeypatch):
    import ops
    ran = []
    job, _ = _watchdog_job(monkeypatch)
    def boom():
        raise RuntimeError("statvfs 실패")
    monkeypatch.setattr(ops, "check_disk_space", boom)
    monkeypatch.setattr(ops, "beat", lambda: ran.append("beat"))
    monkeypatch.setattr(ops, "watchdog", lambda: ran.append("watchdog"))
    job()
    assert ran == ["beat", "watchdog"]                            # 감시가 깨져도 하트비트·세이프모드 점검은 그대로 돈다


def test_watchdog_job_alerts_before_heartbeat_write_fails(disk, monkeypatch):
    # 디스크가 가득 차면 하트비트 기록(DB 쓰기)이 예외를 내 잡이 거기서 멈춘다 — 알림은 그 앞에서 이미 나가 있어야 한다
    import ops
    job, _ = _watchdog_job(monkeypatch)
    def full():
        raise OSError("database or disk is full")
    monkeypatch.setattr(ops, "beat", full)
    disk.free_mb = 100
    with pytest.raises(OSError):
        job()
    assert len(disk.sent) == 1 and "위험" in disk.sent[0][0]

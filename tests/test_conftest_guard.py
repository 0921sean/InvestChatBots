"""테스트 공통 가드(tests/conftest.py, #286) 자체 검증.

가드가 조용히 망가지면 운영 Mac에서 다시 실제 LLM 호출·플래그 누수·라이브 DB 쓰기가 생긴다.
여기서 가드의 세 가지 약속을 고정한다."""
import os
import re
import subprocess
import sys

import pytest

from tests import conftest as guard

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── (a) 목킹 안 된 claude CLI 실행 차단 ─────────────────────────
@pytest.fixture
def no_real_binary(monkeypatch):
    """가드가 뚫려도 실제 CLI가 뜨지 않게 — 실행 파일 경로를 없는 곳으로(이름은 그대로 'claude')."""
    import agents
    monkeypatch.setattr(agents, "CLAUDE_CLI", "/nonexistent-for-test/claude")
    return agents


def test_unmocked_cli_call_fails_immediately(no_real_binary, claude_cli_guard):
    with pytest.raises(pytest.fail.Exception) as e:
        no_real_binary._call_claude_cli("system", "user")
    assert "목킹 안 된 claude CLI" in str(e.value)
    assert "agents.py" in claude_cli_guard[0] and "_call_claude_cli" in claude_cli_guard[0]   # 어디서 불렀는지 알려 준다
    claude_cli_guard.clear()          # 이 테스트는 차단을 일부러 일으켰다 — 확인했으니 비운다


def test_block_survives_broad_except(no_real_binary, claude_cli_guard):
    # 앱 코드는 LLM 호출을 `except Exception`으로 감싸는 곳이 많다 — 거기에 삼켜지면 안 된다
    def app_code():
        try:
            return no_real_binary._call_claude_cli("system", "user")
        except Exception:
            return "삼켜짐"
    with pytest.raises(pytest.fail.Exception):
        app_code()
    claude_cli_guard.clear()


def test_swallowed_block_is_still_recorded(no_real_binary, claude_cli_guard):
    # bare except나 스레드 안에서 삼켜져도 기록은 남는다 — 테스트 종료 시 가드가 이 기록으로 실패시킨다
    try:
        no_real_binary._call_claude_cli("system", "user")
    except BaseException:
        pass
    assert len(claude_cli_guard) == 1
    claude_cli_guard.clear()


def test_mocked_calls_do_not_trip_the_guard(monkeypatch, claude_cli_guard):
    import agents
    with monkeypatch.context() as m:
        m.setattr(agents, "_call_claude_cli", lambda *a, **k: "목킹 응답")
        assert agents.call_agent("드가자", "system", "user") == "목킹 응답"

    class Done:                                              # subprocess.run을 목킹한 테스트도 그대로 돈다
        returncode, stderr = 0, ""
        stdout = '{"result": "가짜 CLI 응답", "usage": {}}'
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Done())
    assert agents._call_claude_cli("system", "user") == "가짜 CLI 응답"
    assert claude_cli_guard == []


def test_guard_survives_monkeypatch_undo(no_real_binary, monkeypatch, claude_cli_guard):
    monkeypatch.undo()                                       # 테스트가 자기 패치를 전부 되돌려도 가드는 남는다
    monkeypatch.setattr(no_real_binary, "CLAUDE_CLI", "/nonexistent-for-test/claude")
    with pytest.raises(pytest.fail.Exception):
        no_real_binary._call_claude_cli("system", "user")
    claude_cli_guard.clear()


def test_guard_end_to_end_in_inner_pytest_run(pytester):
    """같은 conftest로 내부 pytest를 돌려 결과로 확인한다:
    그냥 부른 테스트는 실패, 차단을 삼킨 테스트는 정리 단계에서 오류, 목킹한 테스트만 통과."""
    with open(guard.__file__, encoding="utf-8") as f:
        pytester.makeconftest(f.read())
    pytester.makepyfile("""
        import threading
        import pytest
        import agents

        @pytest.fixture(autouse=True)
        def _no_real_binary(monkeypatch):
            monkeypatch.setattr(agents, "CLAUDE_CLI", "/nonexistent-for-test/claude")

        def test_unmocked():
            agents._call_claude_cli("s", "u")

        def test_broad_except_does_not_hide_it():
            try:
                agents._call_claude_cli("s", "u")
            except Exception:
                pass

        def test_swallowed_in_thread():
            t = threading.Thread(target=lambda: agents._call_claude_cli("s", "u"))
            t.start(); t.join()

        def test_mocked(monkeypatch):
            monkeypatch.setattr(agents, "_call_claude_cli", lambda *a, **k: "ok")
            assert agents.call_agent("드가자", "s", "u") == "ok"
    """)
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-W", "ignore::pytest.PytestUnhandledThreadExceptionWarning")
    # 스레드 안의 차단은 본문을 통과시키고 정리 단계에서 잡힌다 → passed 1(본문) + error 1
    result.assert_outcomes(passed=2, failed=2, errors=1)
    result.stdout.fnmatch_lines(["*목킹 안 된 claude CLI 호출을 차단했습니다*"])


def test_other_subprocesses_pass_through(claude_cli_guard):
    out = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)
    assert out.stdout.strip() == "ok" and claude_cli_guard == []
    assert guard._is_claude_cli(["/Users/x/.local/bin/claude", "--print"]) and guard._is_claude_cli("claude")
    assert not guard._is_claude_cli(["git", "status"]) and not guard._is_claude_cli([]) and not guard._is_claude_cli(None)


def test_keyword_args_form_is_blocked_too(claude_cli_guard):
    with pytest.raises(pytest.fail.Exception):
        subprocess.run(args=["/nonexistent-for-test/claude", "--print"])
    claude_cli_guard.clear()


# ── (b) 게이트 플래그 기본값 고정 ─────────────────────────────
def test_no_gate_flag_in_environment():
    assert [k for k in os.environ if guard.GATE_FLAG_RE.search(k)] == []


def test_exported_gate_flags_are_removed():
    env = {"NEW_DESK_ENABLED": "true", "BUY_APPROVAL_REQUIRED": "1", "ROOT_IS_FUND": "yes",
           "PUBLIC_EXPERIMENTAL_BOTS": "true", "HOLDINGS_WATCH_MODE": "true",
           "PATH": "/usr/bin", "DB_PATH": "x.db", "SITE_URL": "https://example.test"}
    removed = guard._unset_gate_flags(env)
    assert sorted(removed) == ["BUY_APPROVAL_REQUIRED", "HOLDINGS_WATCH_MODE", "NEW_DESK_ENABLED",
                               "PUBLIC_EXPERIMENTAL_BOTS", "ROOT_IS_FUND"]
    assert env == {"PATH": "/usr/bin", "DB_PATH": "x.db", "SITE_URL": "https://example.test"}


def test_dotenv_is_not_loaded_during_tests(tmp_path):
    # main.py가 하는 것과 같은 호출 — 라이브 .env에 켜진 플래그·API 키가 있어도 들어오지 않는다
    from dotenv import load_dotenv
    env_file = tmp_path / ".env"
    env_file.write_text("NEW_DESK_ENABLED=true\nALLOC_BOT_ENABLED=true\nSOME_TEST_ONLY_KEY=secret\n")
    load_dotenv(env_file)
    load_dotenv(dotenv_path=str(env_file), override=True)
    for k in ("NEW_DESK_ENABLED", "ALLOC_BOT_ENABLED", "SOME_TEST_ONLY_KEY"):
        assert k not in os.environ


def test_import_time_flags_are_at_defaults():
    import aifund, alloc_bot, moat_bot, risk, db, main  # noqa: F401 — main은 import 때 load_dotenv()를 부른다
    for name in ("NEW_DESK_ENABLED", "WORKDAY_ENABLED", "BUY_APPROVAL_REQUIRED", "OBSERVATION_REQUIRED",
                 "MACRO_BRIEFING_ENABLED", "MACRO_DASH_ENABLED", "BLOG_SIGNAL_ENABLED", "DOSSIER_ENABLED",
                 "BLOG_RECALL_ENABLED", "BOTTLENECK_CURATION_ENABLED", "HOLDINGS_WATCH_MODE",
                 "Q_INDEX_ENABLED", "RISK_OFFICER_ENABLED"):
        assert getattr(aifund, name) is False, name
    assert risk.RISK_GUARD_ENABLED is False
    assert alloc_bot.enabled() is False and moat_bot.enabled() is False     # 호출 시점에 읽는 플래그
    assert db.public_rule_accounts() == ()


def test_every_boolean_env_flag_in_source_is_covered():
    """새 게이트 플래그가 가드의 이름 규칙 밖에 생기면 여기서 걸린다 — 그때는 GATE_FLAG_RE를 넓힌다.
    (`.env` 자체는 테스트 중 읽지 않으므로, 이 규칙이 막는 것은 셸에 export된 값이다.)"""
    found = set()
    for name in sorted(os.listdir(_ROOT)):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(_ROOT, name), encoding="utf-8") as f:
            src = f.read()
        # os.getenv("X", ...) 뒤에 불리언으로 해석하는 꼬리(.lower() in (...) / == "true")가 붙은 것
        found |= set(re.findall(r'os\.getenv\(\s*"([A-Z0-9_]+)"[^)]*\)(?:\.strip\(\))?\.lower\(\)', src))
    import db
    found |= set(db.RULE_ACCOUNT_FLAGS.values())
    assert len(found) >= 15, "스캔이 헛돈다 — 패턴이 소스와 안 맞는다"
    assert sorted(k for k in found if not guard.GATE_FLAG_RE.search(k)) == []


# ── (c) 기본 DB는 라이브 DB가 아니다 ──────────────────────────
def test_default_db_is_not_the_live_db_file():
    path = os.environ.get("DB_PATH")
    assert path, "DB_PATH가 없으면 db._conn()이 작업 디렉터리의 라이브 DB 파일을 연다"
    assert os.path.abspath(path) != os.path.abspath("investchat.db")
    assert os.path.abspath(path) != os.path.join(_ROOT, "investchat.db")


def test_collecting_test_files_does_not_change_db_path():
    """테스트 파일이 import 때 `DB_PATH`를 바꾸면 수집만으로 다른 테스트의 DB가 달라진다(#290).
    자기 DB가 필요한 테스트는 `throwaway_db` 픽스처나 `monkeypatch.setenv`로 받는다 — 둘 다 끝나면 되돌아간다."""
    assert os.environ["DB_PATH"] == guard.SESSION_DB_PATH, \
        "어떤 테스트 파일이 import 때 DB_PATH를 바꿨거나, 테스트가 바꾼 뒤 되돌리지 않았다"


def test_throwaway_db_is_a_fresh_schema_only_file(throwaway_db):
    import db
    assert os.environ["DB_PATH"] == str(throwaway_db) != guard.SESSION_DB_PATH
    assert os.path.realpath(os.path.dirname(throwaway_db)) != os.path.realpath(_ROOT)     # 작업 디렉터리에 남기지 않는다
    with db._conn() as con:
        assert con.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0            # 스키마는 있고 행은 없다
        assert con.execute("SELECT COUNT(*) FROM virtual_positions").fetchone()[0] == 0

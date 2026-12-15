"""테스트 공통 가드(tests/conftest.py, #286) 자체 검증.

가드가 조용히 망가지면 운영 Mac에서 다시 실제 LLM 호출·플래그 누수·라이브 DB 쓰기가 생기고,
어느 환경에서든 테스트가 다시 실제 시세·블로그 서버를 부른다(#302).
여기서 가드의 약속을 고정한다."""
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading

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


# ── (e) 외부 네트워크 차단 — 루프백만 허용 ──────────────────────
# 가드가 뚫려도 실제 서버에 닿지 않게, 대상은 문서용 주소(192.0.2.1 — 어디로도 라우팅되지 않는다)와
# 존재할 수 없는 이름(.invalid)만 쓴다.
_DOC_IP, _NO_HOST = "192.0.2.1", "guard-test.invalid"


def _tcp(method):
    def call():
        with socket.socket() as s:
            s.settimeout(0.2)
            getattr(s, method)((_DOC_IP, 9))
    return call


def _udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(b"x", (_DOC_IP, 9))


def _urllib():
    import urllib.request
    urllib.request.urlopen(f"http://{_NO_HOST}/", timeout=0.2)


def _requests():
    import requests
    requests.get(f"https://{_NO_HOST}/", timeout=0.2)


def _httpx():
    import httpx
    httpx.get(f"https://{_NO_HOST}/", timeout=0.2)


def _yfinance_session():
    import yfinance._http                    # yfinance가 실제로 쓰는 세션 — curl_cffi가 있으면 libcurl로 나간다
    yfinance._http.new_session().get(f"https://{_NO_HOST}/", timeout=0.2)


def _grpc(module_name, factory):
    def call():
        module = pytest.importorskip(module_name)
        args = (pytest.importorskip("grpc").ssl_channel_credentials(),) if factory == "secure_channel" else ()
        getattr(module, factory)(f"{_DOC_IP}:9", *args)
    return call


_OUTBOUND = {
    "connect": _tcp("connect"),
    "connect_ex": _tcp("connect_ex"),
    "udp-sendto": _udp,
    "getaddrinfo": lambda: socket.getaddrinfo(_NO_HOST, 443),
    "gethostbyname": lambda: socket.gethostbyname(_NO_HOST),
    "gethostbyname_ex": lambda: socket.gethostbyname_ex(_NO_HOST),
    "create_connection-name": lambda: socket.create_connection((_NO_HOST, 443), timeout=0.2),
    "create_connection-ip": lambda: socket.create_connection((_DOC_IP, 443), timeout=0.2),
    "urllib": _urllib,
    "requests": _requests,
    "httpx": _httpx,
    "yfinance-session": _yfinance_session,
    "grpc-secure": _grpc("grpc", "secure_channel"),
    "grpc-insecure": _grpc("grpc", "insecure_channel"),
    "grpc-aio-secure": _grpc("grpc.aio", "secure_channel"),
    "grpc-aio-insecure": _grpc("grpc.aio", "insecure_channel"),
}


@pytest.mark.parametrize("call", list(_OUTBOUND.values()), ids=list(_OUTBOUND))
def test_outbound_call_fails_immediately_even_inside_broad_except(call, network_guard):
    # 앱 코드는 외부 조회를 `except Exception`으로 감싸고 빈 값으로 넘어간다 — 그래서 지금까지 아무도 몰랐다
    def app_code():
        try:
            return call()
        except Exception:
            return "삼켜짐"
    with pytest.raises(pytest.fail.Exception) as e:
        app_code()
    assert "목킹 안 된 외부 네트워크" in str(e.value)
    assert len(network_guard) == 1 and "test_conftest_guard.py" in network_guard[0]    # 어디서 불렀는지 알려 준다
    network_guard.clear()             # 이 테스트는 차단을 일부러 일으켰다 — 확인했으니 비운다


def test_curl_layer_is_what_blocks_the_quote_client(network_guard):
    # socket 층만으로는 시세 클라이언트를 못 막는다(libcurl은 socket을 거치지 않는다) — 막은 층이 libcurl 쪽인지 본다
    pytest.importorskip("curl_cffi")
    with pytest.raises(pytest.fail.Exception):
        _yfinance_session()
    assert network_guard[0].startswith("curl_cffi(libcurl)")
    network_guard.clear()


def test_block_inside_a_thread_is_a_plain_connection_error_and_recorded(network_guard):
    # 스레드를 BaseException으로 죽이면 그 완료를 세며 기다리는 쪽이 영원히 멈춘다(시세 일괄 조회가 그렇게 짜여 있다).
    # 스레드 안에서는 평범한 연결 오류로 돌려주고, 기록을 남겨 테스트가 끝날 때 잡는다.
    seen = []

    def worker():
        try:
            socket.create_connection((_NO_HOST, 443), timeout=0.2)
        except Exception as e:
            seen.append(e)
    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert len(seen) == 1 and isinstance(seen[0], ConnectionError)
    assert len(network_guard) == 1 and _NO_HOST in network_guard[0]
    network_guard.clear()


def test_loopback_is_allowed(network_guard):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        for host in ("127.0.0.1", "localhost"):                  # 실제로 붙는다
            socket.create_connection((host, port), timeout=2).close()
        with socket.socket() as s:
            assert s.connect_ex(("127.0.0.1", port)) == 0
    assert socket.gethostbyname("localhost") and socket.getaddrinfo("::1", 80) and socket.getaddrinfo(None, 80)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.sendto(b"x", ("127.0.0.1", 9))
    assert network_guard == []


def test_unix_sockets_are_not_network(network_guard):
    # 주소가 (호스트, 포트)가 아닌 소켓은 가드가 들여다보지 않는다 — 같은 기계 안의 통신이다
    with tempfile.TemporaryDirectory(prefix="g") as short_dir:   # 유닉스 소켓 경로는 길이 제한이 있다(tmp_path는 길다)
        path = os.path.join(short_dir, "s")
        with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
            server.bind(path)
            server.listen(1)
            client.connect(path)
    assert network_guard == []


def test_network_guard_survives_monkeypatch_undo(monkeypatch, network_guard):
    monkeypatch.undo()                                           # 테스트가 자기 패치를 전부 되돌려도 가드는 남는다
    with pytest.raises(pytest.fail.Exception):
        socket.getaddrinfo(_NO_HOST, 443)
    network_guard.clear()


def test_network_guard_end_to_end_in_inner_pytest_run(pytester, network_guard):
    """같은 conftest로 내부 pytest를 돌려 결과로 확인한다 — 누가 실패하고, 그 실패가 어느 테스트에 붙는지."""
    with open(guard.__file__, encoding="utf-8") as f:
        pytester.makeconftest(f.read())
    pytester.makepyfile("""
        import _thread
        import socket
        import sys
        import threading
        import time

        def fetch():                                  # 앱의 외부 조회 자리 — 실패를 삼키고 빈 값을 돌려준다
            try:
                return socket.getaddrinfo("guard-test.invalid", 443)
            except Exception:
                return []

        def later(fn):
            threading.Thread(target=lambda: (time.sleep(0.2), fn())).start()

        def test_unmocked_in_main_thread():
            fetch()

        def test_swallowed_by_bare_except():
            try:
                fetch()
            except BaseException:
                pass

        def test_swallowed_in_thread():
            thread = threading.Thread(target=fetch)
            thread.start()
            thread.join()

        def test_thread_outlives_the_test_body():
            later(fetch)

        def test_next_test_is_clean():
            pass

        def test_body_fails_downstream_of_a_blocked_thread():
            got = []
            thread = threading.Thread(target=lambda: got.extend(fetch()))
            thread.start()
            thread.join()
            assert got, "빈 결과"

        def test_late_thread_still_sees_the_mock(monkeypatch):
            monkeypatch.setattr(sys.modules[__name__], "fetch", lambda: [])
            later(lambda: fetch())

        def test_thread_made_outside_threading_does_not_break_teardown():
            seen = threading.Event()
            _thread.start_new_thread(lambda: (threading.current_thread(), seen.set(), time.sleep(0.5)), ())
            assert seen.wait(2)

        def test_loopback():
            with socket.create_server(("127.0.0.1", 0)) as server:
                socket.create_connection(server.getsockname(), timeout=2).close()
    """)
    outer = (socket.socket.__dict__["connect"], socket.getaddrinfo)
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider")
    #   메인 스레드에서 그냥 부름                → failed (정리 단계에서 한 번 더 보고하지 않는다)
    #   삼켜짐: bare except · 스레드 · 늦은 스레드   → passed(본문) + error
    #   스레드 안에서 막히고 본문은 다른 이유로 실패  → failed + error (원인은 정리 단계 쪽에 있다)
    #   나머지 4건                              → passed
    result.assert_outcomes(passed=7, failed=2, errors=4)
    out = result.stdout.str()
    for name in ("test_swallowed_by_bare_except", "test_swallowed_in_thread", "test_thread_outlives_the_test_body",
                 "test_body_fails_downstream_of_a_blocked_thread"):
        assert f"ERROR at teardown of {name} " in out, name
    for name in ("test_unmocked_in_main_thread",      # 같은 실패를 두 번 보고하지 않는다
                 "test_next_test_is_clean",           # 늦은 스레드의 기록이 다음 테스트로 넘어가지 않는다
                 "test_late_thread_still_sees_the_mock"):   # 기다리는 동안 목킹이 살아 있다
        assert f"teardown of {name} " not in out, name
    assert "getaddrinfo guard-test.invalid" in out               # 무엇을 부르려 했는지 나온다
    # 내부 실행이 끝나면 바깥 실행의 가드로 되돌아온다(겹쳐 쌓이지도, 풀리지도 않는다)
    assert (socket.socket.__dict__["connect"], socket.getaddrinfo) == outer
    with pytest.raises(pytest.fail.Exception):
        socket.getaddrinfo(_NO_HOST, 443)
    network_guard.clear()

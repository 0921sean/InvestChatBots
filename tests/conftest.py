"""테스트 공통 가드(#286) — 운영 Mac의 라이브 환경이 테스트로 새지 않게 한다.

운영 Mac에는 CI에 없는 것이 둘 있다:
  ① `claude` CLI가 실제로 설치돼 있다 — 목킹을 빠뜨린 경로가 구독 토큰을 쓰는 실제 호출이 된다.
     (CI에서는 실행 파일이 없어 예외가 호출부에서 삼켜지고, 테스트는 조용히 통과한다.)
  ② 라이브 `.env`가 있다 — `main.py`의 `load_dotenv()`가 읽어 들여, 라이브에서 켠 게이트 플래그가
     '꺼져 있다'고 가정한 테스트를 깨뜨린다.

그래서 (a) 목킹 안 된 CLI 실행은 실행하지 않고 그 테스트를 실패시키고,
(b) 게이트 플래그는 기본값(환경에 없음 = 코드 기본값)으로 고정한다.
CI에는 CLI도 `.env`도 없으므로 (b)는 아무것도 바꾸지 않고, (a)는 두 환경의 결과를 같게 만든다.

반대 방향도 하나 막는다 — (c) `DB_PATH`가 없으면 기본 DB가 운영 디렉터리의 라이브 DB 파일이 된다.
DB를 따로 지정하지 않은 테스트가 거기에 쓴다(워크데이 테스트의 하트비트 등 — 워치독이 읽는 값이다).
`DB_PATH`가 없을 때만 일회용 DB를 물린다. CI처럼 이미 지정돼 있으면 건드리지 않는다.
테스트 파일은 import 때 `DB_PATH`를 바꾸지 않는다 — 자기 DB가 필요하면 `throwaway_db` 픽스처로 받는다(#290).

(d) 전략 수치(#297) — 사이징·돌파 하루 상한·타이밍 지표 기준은 미추적 비공개 모듈에만 있다.
CI에는 그 모듈이 없어 룰이 꺼져 있고, 운영 Mac에는 실제 값이 있다. 모든 테스트에 같은 **시험값**을 넣어
두 환경의 결과를 같게 하고, 실제 값이 테스트의 기대값으로 스며들지 않게 한다.

(e) 외부 네트워크(#302) — 테스트 중에는 루프백 밖으로 나가는 연결을 만들지 않는다. 목킹을 빠뜨린 경로는
실제 시세·블로그 서버를 부르는데, 결과가 호출 성패와 무관한 테스트는 조용히 통과해서 아무도 모른다
(#290에서 코드 읽기로 3건, 이 가드를 켜자 16건이 더 나왔다). 찾아서 고치는 대신 연결 자체를 막고 그 테스트를 실패시킨다.
예외 목록은 두지 않는다 — 걸리면 목킹한다.
"""
import atexit
import os
import re
import socket
import subprocess
import tempfile
import threading
import traceback
from time import monotonic

import pytest

pytest_plugins = ["pytester"]      # 가드 자체를 내부 pytest 실행으로 검증하는 데 쓴다(tests/test_conftest_guard.py)

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ── (b) 게이트 플래그 기본값 고정 ─────────────────────────────
# 이 파일은 테스트 모듈보다 먼저 로드된다 = 앱 모듈이 import되기 전이다.
# import 시점에 읽는 플래그(aifund.NEW_DESK_ENABLED 등)도, 호출 시점에 읽는 플래그도 여기서 막힌다.
# 켜진 동작을 보려는 테스트는 monkeypatch로 직접 켠다(지금도 그렇게 하고 있다).
GATE_FLAG_RE = re.compile(r"(_ENABLED|_REQUIRED)$|^(ROOT_IS_FUND|PUBLIC_EXPERIMENTAL_BOTS|HOLDINGS_WATCH_MODE)$")


def _unset_gate_flags(environ=os.environ) -> list:
    """셸에 export돼 있던 게이트 플래그를 지운다. 지운 이름을 돌려준다."""
    names = [k for k in environ if GATE_FLAG_RE.search(k)]
    for k in names:
        del environ[k]
    return names


def _skip_dotenv() -> None:
    """테스트 중에는 `.env`를 읽지 않는다 — 라이브 `.env`는 플래그뿐 아니라 API 키·토큰도 담고 있다.
    이름 목록을 따로 관리하지 않아도 새 플래그·미추적 모듈의 플래그까지 함께 막힌다."""
    try:
        import dotenv
    except ImportError:      # 의존성이 없는 환경이면 읽을 주체도 없다
        return
    dotenv.load_dotenv = lambda *args, **kwargs: False


_unset_gate_flags()
_skip_dotenv()

# ── (c) 기본 DB를 일회용으로 ─────────────────────────────────
# 테스트 모듈이 수집될 때 앱 모듈이 import되며 DB를 읽으므로(예: 사이클 상태), 스키마까지 여기서 만든다.
if "DB_PATH" not in os.environ:
    _tmp_db_dir = tempfile.TemporaryDirectory(prefix="icb-pytest-")
    atexit.register(_tmp_db_dir.cleanup)                                # 프로세스가 끝나면 지운다
    os.environ["DB_PATH"] = os.path.join(_tmp_db_dir.name, "default.db")
    import db as _db
    _db.init_db()

SESSION_DB_PATH = os.environ["DB_PATH"]      # 이 시점의 값 — 수집 중에 바뀌면 안 된다(가드 자가 테스트가 본다)


@pytest.fixture
def throwaway_db(tmp_path, monkeypatch):
    """테스트마다 새로 만든 일회용 DB를 `DB_PATH`로 물린다(스키마 포함). 그 경로를 돌려준다(#290).

    전에는 e2e·API 테스트 파일들이 import 때 `DB_PATH`를 작업 디렉터리의 파일로 전역 지정했다 —
    수집만 해도 다른 테스트의 DB가 바뀌었고, 실행이 끝나면 그 파일이 남았다.
    DB가 필요한 테스트 파일은 `pytestmark = pytest.mark.usefixtures("throwaway_db")`로 받는다.
    """
    path = tmp_path / "throwaway.db"
    monkeypatch.setenv("DB_PATH", str(path))
    import db
    db.init_db()
    return path


# ── (d) 전략 수치는 시험값으로 고정 ───────────────────────────
# 실제 값과 무관한 숫자다(실제 값은 추적 파일 어디에도 적지 않는다). 기대값은 이 표가 아니라
# 모듈 속성(aifund.DESK_SIZING 등)에서 읽어 쓴다. '값이 없을 때'를 보려는 테스트는 monkeypatch로 None을 넣는다.
TEST_STRATEGY = {
    "aifund": {
        "DESK_SIZING": {"대형주": {"weight": 0.08, "max": 7}, "발굴주": {"weight": 0.03, "max": 11}},
        "Q_BREAKOUT_DAILY_CAP": 3,
        "Q_INDEX_SLOT": 3_000_000,
    },
    "backtest": {
        "TIMING_RULE": {"ma_short": 40, "ma_mid": 120, "ma_long": 180, "slope_bars": 15, "range_bars": 230,
                        "above_low": 1.2, "near_high": 0.8, "index_breakout": 15},
    },
}


@pytest.fixture(autouse=True)
def strategy_test_values(monkeypatch):
    import copy
    import importlib
    for module, values in TEST_STRATEGY.items():
        mod = importlib.import_module(module)
        for name, value in values.items():
            monkeypatch.setattr(mod, name, copy.deepcopy(value))


# ── (a) 목킹 안 된 claude CLI 실행 차단 ─────────────────────────
_BLOCKED_MSG = ("목킹 안 된 claude CLI 호출을 차단했습니다(실제 호출 0). "
                "이 테스트가 타는 경로의 LLM 호출을 목킹하세요 — 예: "
                "monkeypatch.setattr(agents, '_call_claude_cli', ...)")


def _is_claude_cli(cmd) -> bool:
    exe = cmd[0] if isinstance(cmd, (list, tuple)) and cmd else cmd
    return os.path.basename(str(exe)) == "claude"


def _call_chain() -> str:
    """차단된 호출이 어디서 왔는지 — 이 레포의 프레임만(가드 자신 제외), 바깥→안쪽 순서."""
    frames = [f for f in traceback.extract_stack()
              if f.filename.startswith(_ROOT) and os.sep + "venv" + os.sep not in f.filename
              and f.filename != os.path.abspath(__file__)]
    return " → ".join(f"{os.path.relpath(f.filename, _ROOT)}:{f.lineno} {f.name}" for f in frames[-5:])


_CALL_FAILED = pytest.StashKey[bool]()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """본문 단계가 이미 실패했는지 기록 — 가드가 같은 실패를 정리 단계에서 한 번 더 보고하지 않게."""
    report = (yield).get_result()
    if report.when == "call":
        item.stash[_CALL_FAILED] = report.failed


@pytest.fixture(autouse=True)
def claude_cli_guard(request):
    """`subprocess.run`으로 나가는 claude CLI 실행을 가로챈다. 실행하지 않고 테스트를 즉시 실패시킨다.

    `pytest.fail`의 예외는 BaseException이라 호출부의 `except Exception`에 삼켜지지 않는다.
    그래도 삼켜진 경우(백그라운드 스레드·bare except)를 위해 테스트가 끝날 때 한 번 더 본다.
    `subprocess.run`이나 `agents._call_claude_cli`를 목킹한 테스트는 이 가드에 닿지 않는다.
    """
    blocked = []          # 차단된 호출의 경로 — 가드 자체를 시험하는 테스트는 확인 후 비운다
    real_run = subprocess.run

    def guarded_run(*popenargs, **kwargs):
        if _is_claude_cli(popenargs[0] if popenargs else kwargs.get("args")):
            blocked.append(_call_chain())
            pytest.fail(f"{_BLOCKED_MSG}\n  호출 경로: {blocked[-1]}", pytrace=False)
        return real_run(*popenargs, **kwargs)

    subprocess.run = guarded_run       # monkeypatch 픽스처를 쓰지 않는다 — 테스트가 undo()해도 가드는 남아야 한다
    try:
        yield blocked
    finally:
        subprocess.run = real_run
    if blocked and not request.node.stash.get(_CALL_FAILED, False):
        pytest.fail(f"{_BLOCKED_MSG} (시도 {len(blocked)}회)\n  호출 경로: " + "\n  호출 경로: ".join(blocked),
                    pytrace=False)


# ── (e) 외부 네트워크 차단 — 루프백만 허용 ──────────────────────
# 두 층을 막는다. 파이썬으로 짠 통신(urllib·requests·httpx·asyncio)은 전부 socket을 거치지만,
# C 확장으로 나가는 것은 socket을 바꿔치기해도 그대로 통과한다 — yfinance의 curl_cffi(libcurl)와
# Gemini SDK의 gRPC. 이 둘은 진입점을 따로 막는다.
# 범위 밖: 테스트가 띄운 자식 프로세스의 통신(앱이 띄우는 자식은 claude CLI뿐이고 (a)가 막는다).
_LOOPBACK = (None, "localhost", "127.0.0.1", "::1")      # None = 주소를 지정하지 않은 조회(로컬 바인드용)
_NET_BLOCKED_MSG = ("목킹 안 된 외부 네트워크 호출을 차단했습니다(실제 연결 0). "
                    "이 테스트가 타는 경로의 외부 호출을 목킹하세요")
_THREAD_GRACE_SEC = 5      # 테스트가 띄운 스레드를 기다려 주는 한도

_net_blocked = []          # 차단된 호출(대상 ← 호출 경로). 테스트마다 정리 단계에서 확인하고 비운다
_net_in_thread = []        # 그중 메인 스레드 밖에서 막힌 것 — 호출부에는 평범한 연결 오류로만 보였다
_net_patch = pytest.MonkeyPatch()      # 테스트의 monkeypatch와 별개 — 테스트가 undo()해도 가드는 남는다


def _block_network(target: str):
    """기록하고 실패시킨다. 메인 스레드는 즉시 실패(BaseException이라 `except Exception`에 안 삼켜진다),
    그 밖의 스레드는 평범한 연결 오류(BaseException으로 죽이면 그 스레드의 완료를 기다리는 쪽이 멈춘다)."""
    entry = f"{target} ← {_call_chain() or '스레드 ' + threading.current_thread().name}"
    _net_blocked.append(entry)
    msg = f"{_NET_BLOCKED_MSG}\n  {entry}"
    if threading.current_thread() is threading.main_thread():
        pytest.fail(msg, pytrace=False)
    _net_in_thread.append(entry)
    raise ConnectionRefusedError(msg)


def _check_host(host, what: str) -> None:
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    if host not in _LOOPBACK:
        _block_network(f"{what} {host}")


def _guard_socket_method(name: str) -> None:
    real = getattr(socket.socket, name)

    def guarded(self, *args):
        if self.family in (socket.AF_INET, socket.AF_INET6):      # 유닉스 소켓 등은 네트워크가 아니다
            _check_host(args[-1][0], name)                        # connect(주소) · sendto(데이터[, 플래그], 주소)
        return real(self, *args)
    _net_patch.setattr(socket.socket, name, guarded)


def _guard_dns(name: str) -> None:
    real = getattr(socket, name)

    def guarded(host, *args, **kwargs):                           # 이름 조회도 외부로 나가는 통신이다
        _check_host(host, name)
        return real(host, *args, **kwargs)
    _net_patch.setattr(socket, name, guarded)


def _guard_c_extensions() -> None:
    """socket을 거치지 않는 통신층. 앱이 이들로 루프백에 붙는 일은 없다 → 목적지를 가리지 않고 전부 막는다."""
    try:
        from curl_cffi.aio import AsyncCurl
        from curl_cffi.curl import Curl
    except ImportError:      # 없으면 yfinance가 requests로 폴백한다 = socket 층에 걸린다
        pass
    else:
        _net_patch.setattr(Curl, "perform", lambda *a, **k: _block_network("curl_cffi(libcurl)"))
        _net_patch.setattr(AsyncCurl, "add_handle", lambda *a, **k: _block_network("curl_cffi(libcurl)"))
    try:
        import grpc
        import grpc.aio
    except ImportError:      # 없으면 Gemini SDK도 없다
        return
    for module in (grpc, grpc.aio):
        for name in ("secure_channel", "insecure_channel"):
            _net_patch.setattr(module, name, lambda *a, **k: _block_network("gRPC 채널"))


def pytest_configure(config):
    """수집 전에 건다 — 테스트 모듈이 import 때 부르는 것도, 테스트 사이에 도는 스레드도 막힌다."""
    for name in ("connect", "connect_ex", "sendto"):
        _guard_socket_method(name)
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        _guard_dns(name)
    _guard_c_extensions()


def pytest_unconfigure(config):
    _net_patch.undo()        # 자가 테스트의 내부 pytest 실행이 끝나면 바깥 실행의 가드로 되돌아온다


@pytest.fixture(autouse=True)
def network_guard(request, monkeypatch):
    """차단된 외부 호출이 있으면 정리 단계에서 실패시킨다. 본문이 이미 실패했어도, 스레드 안에서 막힌 것이
    있으면 다시 알린다 — 호출부에는 연결 오류로만 보여서 본문의 실패 메시지에는 원인이 없다.
    `monkeypatch`를 받는 것은 순서 때문이다 — 스레드를 기다리는 동안 테스트의 목킹이 아직 살아 있다."""
    before = set(threading.enumerate())
    yield _net_blocked       # 가드 자체를 시험하는 테스트는 확인 후 비운다
    deadline = monotonic() + _THREAD_GRACE_SEC
    for thread in set(threading.enumerate()) - before:
        if not isinstance(thread, threading._DummyThread):      # threading 밖에서 만든 스레드는 기다릴 수 없다(join이 예외)
            thread.join(max(0, deadline - monotonic()))
    blocked, in_thread = _net_blocked[:], _net_in_thread[:]
    _net_blocked.clear()
    _net_in_thread.clear()
    if blocked and (in_thread or not request.node.stash.get(_CALL_FAILED, False)):
        pytest.fail(f"{_NET_BLOCKED_MSG}\n  " + "\n  ".join(blocked), pytrace=False)

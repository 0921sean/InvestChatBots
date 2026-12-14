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
"""
import atexit
import os
import re
import subprocess
import tempfile
import traceback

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

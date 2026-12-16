import os
import secrets
import threading
import time
import logging

logger = logging.getLogger("investchat")
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, Depends, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse, HTMLResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv

load_dotenv()  # 프로젝트 모듈 import 전에 .env 로드 — aifund.NEW_DESK_ENABLED 등 import-시점 게이트가 값을 읽게.
from db import (
    INITIAL_BALANCE, TRADING_BALANCE,
    init_db, get_messages_since, get_latest_market_snapshot,
    get_consensus_notes, get_shared_portfolio, get_all_positions, get_open_positions,
    add_lecture_note, get_active_lecture_notes, clear_lecture_notes,
    get_token_usage_today, get_token_usage_recent,
    add_donation, get_donations_total, delete_donation,
)
import time as _time_module
from orchestrator import (
    run_round, handle_user_message, chat_queue_worker, is_user_active, USER_IDLE_SECONDS,
    is_market_open, get_current_state, evaluate_positions, review_holdings,
    SECTORS, request_pause, clear_pause,
)
import orchestrator as _orch
from prompts import AGENT_ORDER, AGENT_PROFILES, TRADING_AGENT_ORDER
from scheduler import start_scheduler
import public_mask

init_db()

# ── 권한 (owner 토큰 기반) ──────────────────────────────────
# .env의 OWNER_TOKEN을 사용. 없으면 매 부팅마다 새 토큰 생성 후 로그에 출력.
OWNER_TOKEN = os.getenv("OWNER_TOKEN")
if not OWNER_TOKEN:
    OWNER_TOKEN = secrets.token_urlsafe(24)
    logger.warning(f"OWNER_TOKEN env var not set — generated ephemeral token: {OWNER_TOKEN}")
    logger.warning("Owner 모드 진입: /admin 로그인 폼에서 위 토큰을 비밀번호로 입력")
# /admin 로그인 페이지용 비번 (선택) — .env에 ADMIN_PASSWORD 설정 시 OWNER_TOKEN 대신 이걸 사용
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD")
COOKIE_NAME = "investchat_owner"

# 채팅 안전장치 1/3 — 하루 질문 총량 하드 캡 (상수, KST 자정 리셋)
CHAT_DAILY_CAP = 30


def _is_https(request: Request) -> bool:
    """공개 접속인가(HTTPS). cloudflared가 X-Forwarded-Proto를 채운다.
    쿠키 secure 플래그를 조건부로 다는 데 쓴다 — 무조건 켜면 http://127.0.0.1 로컬
    접속에서 쿠키가 안 실려 오너 콘솔 로그인이 깨진다."""
    return (request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"
            or request.url.scheme == "https")


def _client_key(request: Request) -> str:
    """레이트리밋용 클라이언트 식별자. 쿠키를 안 보내는 상대에게 쓰는 대체 키.
    cloudflared가 X-Forwarded-For를 채워주므로 그 첫 항목(원 클라이언트)을 쓴다."""
    xff = request.headers.get("x-forwarded-for", "")
    if xff:
        return "ip:" + xff.split(",")[0].strip()[:45]
    return "ip:" + (request.client.host if request.client else "unknown")


def is_owner(request: Request) -> bool:
    # 비밀값 비교는 상수시간으로 — 타이밍 공격이 현실적이진 않지만 한 줄이면 되는 하드닝
    cookie = request.cookies.get(COOKIE_NAME)
    return bool(cookie) and secrets.compare_digest(cookie, OWNER_TOKEN)


def require_owner(request: Request):
    if not is_owner(request):
        raise HTTPException(status_code=403, detail="owner only — 읽기 전용 접속자는 조작 불가")

_loop_running = False
_loop_thread: threading.Thread | None = None
_loop_lock = threading.Lock()
_round_lock = threading.Lock()  # 동시에 라운드 하나만 실행


def _conversation_loop():
    global _loop_running
    from agents import is_claude_token_exhausted, ClaudeTokenExhausted
    from agents import _call_claude_cli
    from notifier import notify
    _token_notified = False

    while True:
        with _loop_lock:
            if not _loop_running:
                break

        # 토큰 소진 → 복구될 때까지 1분마다 재시도
        if is_claude_token_exhausted():
            if not _token_notified:
                notify("⏸ Claude 토큰 소진", "자동 재시도 중. 복구 시 자동 재개됩니다.", priority="high", cooldown=0)
                _token_notified = True
            try:
                _call_claude_cli("test", "ping")  # 토큰 복구 확인
                _token_notified = False
                notify("▶ Claude 토큰 복구", "분석을 자동 재개합니다.", priority="default", cooldown=0)
                # 복구 즉시 워치리스트도 재실행
                try:
                    from orchestrator import run_telegram_watchlist
                    threading.Thread(target=run_telegram_watchlist, daemon=True).start()
                except Exception:
                    pass
            except Exception:
                time.sleep(60)
                continue

        if not _round_lock.acquire(blocking=False):
            time.sleep(1)
            continue
        try:
            run_round()
        except Exception as e:
            logger.error(f"[loop] {type(e).__name__}: {e}")
        finally:
            _round_lock.release()
        for _ in range(2):
            with _loop_lock:
                if not _loop_running:
                    return
            time.sleep(1)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _loop_running, _loop_thread
    # 서버 재시작 시 걸린 라운드 자동 정리
    from db import _conn as db_conn
    with db_conn() as con:
        cleaned = con.execute("UPDATE rounds SET status='complete' WHERE status='running'").rowcount
        if cleaned:
            logger.info(f"시작 시 미완료 라운드 {cleaned}개 정리")
    try:
        import ops
        ops.startup_check()          # 부팅 자가진단(DB 무결성·디스크) — 이상 시 세이프모드로 시작
    except Exception as e:
        logger.error(f"부팅 자가진단 오류: {e}")
    scheduler = start_scheduler()
    app.state.scheduler = scheduler  # 디버그 API에서 참조

    # ── 일회성 측정 잡 (수동 등록) ──────────────────────────
    # 2026-05-30 20:00 KST 서브 사이클 토큰 측정
    try:
        from apscheduler.triggers.date import DateTrigger
        from datetime import datetime, timezone, timedelta
        KST = timezone(timedelta(hours=9))
        target = datetime(2026, 5, 30, 20, 0, 0, tzinfo=KST)
        if target > datetime.now(KST):
            scheduler.add_job(
                measure_watchlist,
                DateTrigger(run_date=target),
                id="oneoff_watchlist_measure_20h",
                replace_existing=True,
            )
            print(f"[lifespan] 일회성 서브 측정 등록: {target.isoformat()}", flush=True)
            logger.info(f"일회성 서브 측정 등록: {target.isoformat()}")
    except Exception as e:
        print(f"[lifespan] 일회성 잡 등록 실패: {e}", flush=True)
        logger.error(f"일회성 잡 등록 실패: {e}")

    _loop_running = True
    _loop_thread = threading.Thread(target=_conversation_loop, daemon=True)
    _loop_thread.start()
    # 채팅 질문 큐 워커 (안전장치 1/3) — FIFO 1건씩 직렬 처리
    threading.Thread(target=chat_queue_worker, daemon=True).start()
    yield
    with _loop_lock:
        _loop_running = False
    scheduler.shutdown()


# docs/openapi 비활성 — 전체 라우트 인벤토리가 공개되면 가드 누락 라우트를 찾는 지도가 된다
app = FastAPI(title="InvestChatBots", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory="static"), name="static")

# ── 전송 효율화 (#233) ─────────────────────────────────────
from fastapi.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=1024)   # 원점→CF 터널 구간 압축


@app.middleware("http")
async def _static_cache_headers(request: Request, call_next):
    """이미지류만 브라우저·엣지 캐시 허용. HTML은 손대지 않는다(콘솔·관전 셸은 no-store 유지)."""
    resp = await call_next(request)
    p = request.url.path
    if p.startswith("/static/") and p.endswith((".png", ".jpg", ".jpeg", ".webp", ".svg", ".ico", ".css", ".js")):
        resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


# ── owner-only 미들웨어 ────────────────────────────────────
# deny-by-default: 상태를 바꾸거나 토큰을 쓰는 메서드는 기본 차단이고,
# 아래 공개 목록에 명시한 것만 익명 허용한다.
# (옛 허용목록 방식은 새 라우트 등록을 빠뜨리면 조용히 공개됐다 —
#  실제로 /api/main-cycle/resume-force·/api/sub-cycle/measure가 무인증 노출돼 반전함)
_MUTATING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}

_PUBLIC_MUTATING_ROUTES = {
    ("POST", "/api/admin/login"),    # 비번 검증 자체가 인증
    ("POST", "/api/visit"),          # 방문 비콘
    ("POST", "/api/event"),          # 행동 이벤트 비콘(#281) — 이벤트명·초 단위 값만 받는다
    ("POST", "/api/user-message"),   # 채팅 공개 — 서버 하드캡 30/일로 보호
    ("POST", "/api/feedback"),
    ("POST", "/api/contact"),
    ("POST", "/api/note"),
}

# 읽기 전용이지만 내부 운영 정보라 오너만 봐야 하는 GET
# (/api/token-usage는 후원 게이지가 쓰는 방문자 UI라 의도적으로 공개 유지)
_OWNER_ONLY_GETS = {
    "/api/_debug/state",
    "/api/_debug/jobs",
    "/api/lecture-notes",
}


@app.middleware("http")
async def owner_guard(request: Request, call_next):
    method, path = request.method, request.url.path
    if method in _MUTATING_METHODS:
        is_owner_only = (method, path) not in _PUBLIC_MUTATING_ROUTES
    else:
        is_owner_only = path in _OWNER_ONLY_GETS

    # 피드백 관련 요청만 상세 로그 (디버그)
    is_fb = "feedback" in path
    if is_fb:
        client_host = request.client.host if request.client else "?"
        is_owner_cookie = request.cookies.get(COOKIE_NAME) == OWNER_TOKEN
        print(f"[fb-req] {method} {path} from={client_host} cookie={'owner' if is_owner_cookie else 'visitor'} ua={request.headers.get('user-agent','')[:40]}", flush=True)

    if is_owner_only and request.cookies.get(COOKIE_NAME) != OWNER_TOKEN:
        print(f"[owner_guard] 차단: {method} {path} (UA: {request.headers.get('user-agent','')[:60]})", flush=True)
        return JSONResponse(
            {"detail": "owner only — 읽기 전용 접속자는 조작 불가"},
            status_code=403,
        )
    response = await call_next(request)
    if is_fb:
        print(f"[fb-resp] {method} {path} → {response.status_code}", flush=True)
    return response


# ── owner 로그인 / 신원 확인 ────────────────────────────────
# 옛 URL 토큰 로그인(/owner/{token})은 폐지(#248) — 토큰이 URL에 남는 유출 벡터(히스토리·로그).
# 옛 ntfy 링크(/owner/approvals 등)가 404로 죽지 않게 리다이렉트만 남긴다. 쿠키 발급 없음.

@app.get("/owner/{rest:path}")
def owner_legacy_redirect(rest: str):
    return RedirectResponse("/admin")


@app.post("/api/owner/logout")
def owner_logout(response: Response):
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


@app.get("/api/whoami")
def whoami(request: Request):
    return {"owner": is_owner(request)}


# ── /admin 로그인 페이지 ────────────────────────────────
@app.get("/admin")
def admin_page(request: Request):
    """인증 완료면 운영 콘솔(결재·리스크가드·서비스지표). 인증 안 됐으면 로그인 폼.
    2026-08-23 전에는 여기서 공개 SPA를 서빙했는데 관전 화면과 운영 화면이 섞여
    용도가 애매해졌다. 관전은 '/', 운영은 '/admin'으로 분리한다."""
    if is_owner(request):
        return FileResponse(
            "static/console.html",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )
    return FileResponse(
        "static/admin.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


class AdminLoginBody(BaseModel):
    password: str


# 로그인 실패 카운터 — IP별 {key: (실패수, 최초실패시각)}. 프로세스 메모리(재시작 시 리셋).
_login_fails: dict = {}
_LOGIN_MAX_FAILS = 5          # 이 횟수 넘으면
_LOGIN_LOCK_SEC = 900         # 15분 잠금


def _login_locked(key: str) -> int:
    """남은 잠금 시간(초). 0이면 안 잠김."""
    n, first = _login_fails.get(key, (0, 0.0))
    if n < _LOGIN_MAX_FAILS:
        return 0
    left = int(_LOGIN_LOCK_SEC - (_time_module.time() - first))
    if left <= 0:
        _login_fails.pop(key, None)      # 잠금 만료 → 카운터 리셋
        return 0
    return left


@app.post("/api/admin/login")
def admin_login(body: AdminLoginBody, request: Request):
    """ADMIN_PASSWORD가 설정돼 있으면 그것과 비교, 아니면 OWNER_TOKEN.
    호환성: 옛 OWNER_TOKEN을 입력해도 통과 (URL 토큰 방식 사용자 대비).

    옛 방어는 실패 시 0.4초 sleep뿐이었는데, 이 라우트는 sync def라 Starlette이
    스레드풀(기본 40)에서 돌린다 → 동시 40연결이면 초당 ~100회 시도가 가능했다.
    성공 시 1년짜리 오너 쿠키가 나가므로 IP별 실패 카운터로 막는다.
    """
    key = _client_key(request)
    left = _login_locked(key)
    if left:
        raise HTTPException(429, f"로그인 시도가 많습니다. {left // 60 + 1}분 후 다시 시도해 주세요")

    pw = body.password.strip()
    ok = False
    if ADMIN_PASSWORD and secrets.compare_digest(pw, ADMIN_PASSWORD):
        ok = True
    elif secrets.compare_digest(pw, OWNER_TOKEN):
        ok = True
    if not ok:
        n, first = _login_fails.get(key, (0, _time_module.time()))
        _login_fails[key] = (n + 1, first)
        if n + 1 == _LOGIN_MAX_FAILS:                    # 잠금 진입 순간 1회만 알림
            try:
                from notifier import notify
                notify("🔐 관리자 로그인 반복 실패", f"{key} 에서 {_LOGIN_MAX_FAILS}회 실패 — 15분 잠금",
                       priority="high", cooldown=0)
            except Exception:
                pass
        _time_module.sleep(0.4)
        raise HTTPException(status_code=403, detail="비밀번호가 일치하지 않습니다")

    _login_fails.pop(key, None)                          # 성공하면 카운터 해제
    resp = JSONResponse({"ok": True, "redirect": "/admin"})
    resp.set_cookie(
        COOKIE_NAME, OWNER_TOKEN,  # 쿠키 값은 OWNER_TOKEN 그대로 (모든 가드와 일치)
        max_age=60 * 60 * 24 * 365,
        httponly=True, samesite="lax", secure=_is_https(request),
    )
    return resp


@app.get("/fund")
def _asset_v() -> bytes:
    """app.css/app.js mtime → ?v 캐시버스터(#233). 파일을 고치면 자동으로 새 URL이 된다."""
    try:
        return str(int(max(os.path.getmtime("static/app.css"),
                           os.path.getmtime("static/app.js")))).encode()
    except OSError:
        return b"0"


def read_fund():
    """AI펀드 4봇 경쟁 — 기존 메인 UI 셸을 그대로 재사용하되 fund 모드로 서빙.
    committee의 '/'는 무영향(별도 라우트). 컷오버 시 '/'도 fund 모드로 전환."""
    import time as _t
    with open("static/index.html", "rb") as f:
        html = f.read()
    inject = f"<script>window.__FUND_MODE__=true;</script><!-- build {int(_t.time()*1000)} -->".encode()
    html = html.replace(b"</head>", inject + b"</head>", 1)
    html = html.replace(b"__ASSET_V__", _asset_v())
    return HTMLResponse(
        content=html,
        headers={"Cache-Control": "no-cache, no-store, must-revalidate, max-age=0"},
    )


@app.get("/")
def root(request: Request, s: str = ""):
    # 모바일 브라우저(iOS Safari·카카오톡 인앱)는 Cache-Control: no-cache 무시하고
    # ETag·Last-Modified로 304 보내는 경우 있음. 매번 다른 마커를 박아
    # ETag 자체를 매번 다르게 만들어 강제로 새 HTML 받게 함.
    import time as _t
    with open("static/index.html", "rb") as f:
        html = f.read()
    # 루트 컷오버 게이트 — ROOT_IS_FUND면 '/'도 fund 모드로(committee UI 은퇴). 기본 off=committee 무변경, 완전 되돌림.
    if os.getenv("ROOT_IS_FUND", "").lower() in ("1", "true", "yes"):
        inject = b"<script>window.__FUND_MODE__=true;window.__ROOT_FUND__=true;</script>"
        html = html.replace(b"</head>", inject + b"</head>", 1)
    marker = f"<!-- build {int(_t.time()*1000)} -->".encode()
    html = html.replace(b"</head>", marker + b"</head>", 1)
    html = html.replace(b"__ASSET_V__", _asset_v())
    headers = {
        "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
    }
    resp = Response(content=html, media_type="text/html; charset=utf-8", headers=headers)
    # 방문 로그 — ?s=kakao|kora|insta|mail 출처 기록 (없으면 'direct')
    # 본인(owner 쿠키) 방문은 통계에서 제외 — direct·재방문율 데이터 오염 방지
    try:
        from db import log_visit
        vsid = request.cookies.get("vsid")
        if not vsid:
            vsid = secrets.token_urlsafe(12)
            resp.set_cookie("vsid", vsid, max_age=60 * 60 * 24 * 365,
                            httponly=True, samesite="lax")
        # 방문 집계는 JS 비콘(POST /api/visit)에서만 — 봇(JS 미실행)은 빠짐 (전환형)
        if is_owner(request):
            # 본인(owner) — 이 vsid의 과거 방문 기록도 일괄 정리 (지표 오염 제거, 1회성·idempotent)
            from db import purge_visits_for
            purge_visits_for(vsid)
    except Exception as e:
        logger.debug(f"visit cookie 실패: {e}")
    return resp


@app.post("/api/visit")
def api_visit(request: Request, s: str = "", r: str = ""):
    """JS 실방문 비콘 — 페이지가 실제 브라우저에서 로드되어 JS가 실행됐을 때만 호출.
    봇·스캐너·링크 미리보기는 JS를 실행하지 않으므로 집계에서 제외된다. owner는 제외."""
    try:
        vsid = request.cookies.get("vsid")
        if is_owner(request):
            if vsid:
                from db import purge_visits_for
                purge_visits_for(vsid)
            return {"ok": True, "owner": True}
        from db import log_visit
        log_visit(
            source=s,  # 임의 태그 허용 — log_visit이 _normalize_source로 정규화(단일 출처)
            visitor_id=vsid,
            user_agent=request.headers.get("user-agent", ""),
            referer=request.headers.get("referer", ""),
            path="/",
            verified=1,
            referrer=r,  # 방문자가 떠나온 외부 호스트(#281) — 추정 출처 보조 분류용
        )
    except Exception as e:
        logger.debug(f"visit beacon 실패: {e}")
    return {"ok": True}


@app.post("/api/event")
def api_event(request: Request, e: str = "", v: int = 0):
    """행동 이벤트 비콘(#281) — 체류 시간·핵심 클릭. 봇 UA·owner 제외 규칙은 방문 비콘과 같다.
    응답에는 아무 집계도 싣지 않는다 — 관전 지표는 오너 화면 전용."""
    try:
        if not is_owner(request):
            from db import log_event
            log_event(request.cookies.get("vsid"), e, v, request.headers.get("user-agent", ""))
    except Exception as ex:
        logger.debug(f"event beacon 실패: {ex}")
    return {"ok": True}


@app.get("/r/{dispatch_id}")
def mail_redirect(dispatch_id: str, h: str = ""):
    """메일 링크용 리다이렉트(#281) — /r/{발송 ID}?h={훅 유형} → /?s=mail_{훅 유형}. h가 없으면 /?s=mail.
    목적지는 항상 이 사이트의 '/'다 — 받은 값은 출처 태그로만 쓰고 주소로 쓰지 않는다(오픈 리다이렉트 방지).
    h는 허용 목록(mail_links.MAIL_HOOKS)에 있을 때만 태그가 된다 — 목록 밖 값은 버리고 /?s=mail(#304)."""
    from mail_links import MAIL_HOOKS
    return RedirectResponse("/?s=mail" + (f"_{h}" if h in MAIL_HOOKS else ""), status_code=302)


# 1x1 투명 GIF(43바이트) — 메일 열람 픽셀의 응답 본문
_PIXEL_GIF = (b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff"
              b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;")


@app.get("/o/{dispatch_id}.gif")
def mail_open_pixel(dispatch_id: str, request: Request):
    """메일 열람 픽셀(#304) — /o/{발송 ID}.gif. 열람을 기록하고 1x1 투명 GIF를 돌려준다.
    응답은 언제나 같은 이미지다 — 기록 여부·집계를 싣지 않는다(열람 집계는 오너 화면 전용).
    GET이지만 쓰는 경로다(메일의 이미지 요청은 GET뿐) — 형식 검증·상한은 log_mail_open이 한다."""
    try:
        if not is_owner(request):
            from db import log_mail_open
            log_mail_open(dispatch_id, request.headers.get("user-agent", ""))
    except Exception as e:
        logger.debug(f"mail open 기록 실패: {e}")
    return Response(content=_PIXEL_GIF, media_type="image/gif",
                    headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})


def _cipher_agent_names(rows):
    """펀드 봇 이니셜(A/P/W/H/S/Q/M)을 공개 표기(ROT13)로 — 위원회 한글명 등은 그대로. 표시용."""
    from aifund import pub_letter
    for m in rows:
        if m.get("agent_name"):
            m["agent_name"] = pub_letter(m["agent_name"])
    return rows


def _mask_past_feed(rows):
    """공개 응답용 — 과거 피드 메시지에 남은 청산 기준 수치를 가린다(#293). DB 원문은 그대로."""
    return public_mask.mask_rows(rows, ("content", "summary"))


# 한 번에 퍼갈 수 있는 메시지 상한 — 없으면 limit=999999999 한 방에 전체 아카이브가 덤프된다
_MAX_MESSAGE_PAGE = 500


_PUB_CACHE = "public, max-age=2, s-maxage=5"   # 관전 공용 GET — CF Cache Rule이 엣지에서 흡수(#233)


@app.get("/api/messages")
def api_messages(response: Response, since: int = 0, limit: int = 100, desk: str = None):
    # desk 없음 → committee(라이브) / 'fund' → AI펀드 관전 내레이션. 이니셜은 출력에서 ROT13 치환.
    response.headers["Cache-Control"] = _PUB_CACHE
    return _cipher_agent_names(_mask_past_feed(get_messages_since(since, limit=min(limit, _MAX_MESSAGE_PAGE), desk=desk)))


@app.get("/api/messages/latest")
def api_messages_latest(response: Response, n: int = 200, desk: str = None):
    """페이지 초기 로드용 — 최근 N개 메시지 한 번에 반환."""
    from db import get_recent_messages
    response.headers["Cache-Control"] = _PUB_CACHE
    return _cipher_agent_names(_mask_past_feed(get_recent_messages(min(n, _MAX_MESSAGE_PAGE), desk=desk)))


@app.get("/api/market")
def api_market():
    snap = get_latest_market_snapshot()
    return snap or {}


@app.get("/api/agents")
def api_agents(request: Request):
    MODEL_LABEL = {
        "claude-sonnet-4-6": "Claude Sonnet",
        "claude-haiku-4-5-20251001": "Claude Haiku",
        "gemini-2.5-flash": "Gemini Flash",
        "gemini-2.5-pro": "Gemini Pro",
        "gpt-4o": "GPT-4o",
        "gpt-4o-mini": "GPT-4o mini",
    }
    # system 프롬프트 = strategy_private.py의 비공개 전략 본문(지표·임계·진입청산 규칙).
    # 이걸 쓰는 건 오너 전용 봇 성격 모달뿐이라(index.html openBotModal) 오너에게만 싣는다.
    owner = is_owner(request)

    def _entry(name, desk):
        profile = AGENT_PROFILES[name]
        entry = {
            "name": name,
            "description": profile["description"],
            "color": profile["color"],
            "model_provider": profile["model_provider"],
            "model_label": MODEL_LABEL.get(profile["model_id"], profile["model_id"]),
            "desk": desk,                  # main=장기 / trading=트레이딩
            "hidden_from_members": False,
        }
        if owner:
            # {evolution_notes} 플레이스홀더 제거 후 전달
            entry["system"] = profile["system"].replace("{evolution_notes}", "").strip()
        return entry

    # 트레이딩 계좌 = 규칙엔진(차트천재 모멘텀 · 역추세봇 평균회귀). 구 5봇 LLM(추세질주 등)은 은퇴 → 미표시
    _TRADING_DESK = ["차트천재", "역추세봇"]
    result = [_entry(n, "main") for n in AGENT_ORDER]
    result += [_entry(n, "trading") for n in _TRADING_DESK]
    return result


@app.get("/api/consensus")
def api_consensus():
    """섹터 합의 노트 — v2 JSON과 v1 옛 raw 텍스트 모두 통일된 구조로 변환."""
    import json as _json
    notes = get_consensus_notes()
    result = []
    for n in notes:
        item = _normalize_consensus(n.get("content", ""), n.get("id"), n.get("created_at"))
        result.append(item)
    return result


def _normalize_consensus(content: str, note_id, created_at) -> dict:
    """v2 JSON이면 그대로, v1 raw 텍스트면 sector/outlook/decision/thesis/risks 추출 시도."""
    import json as _json, re as _re
    content = (content or "").strip()
    base = {"id": note_id, "created_at": created_at}
    # v2 JSON?
    if content.startswith("{") and content.endswith("}"):
        try:
            d = _json.loads(content)
            if d.get("v") == 2:
                return {**base, "v": 2, "sector": d.get("sector"),
                        "outlook": d.get("outlook", "중립"),
                        "decision": d.get("decision", "관망"),
                        "headline": d.get("headline", ""),
                        "thesis": d.get("thesis", ""),
                        "drivers": d.get("drivers", []),
                        "risks": d.get("risks", []),
                        "key_picks": d.get("key_picks", []),
                        "spokesperson": d.get("spokesperson", ""),
                        "quote": d.get("quote", "")}
        except Exception:
            pass

    # v1 raw text — 메타데이터만 추출, 본문은 cleaned raw로 단일 thesis
    sector_m = _re.search(r'\[([^\]]+?)\s*섹터\]', content)
    sector = sector_m.group(1) if sector_m else None

    outlook = "중립"
    o_m = _re.search(r'전망[^가-힣]*?(긍정|중립|부정)', content)
    if o_m:
        outlook = o_m.group(1)

    decision = "관망"
    d_m = _re.search(r'\[결정\]\s*(매수|관망|매도)', content)
    if d_m:
        decision = d_m.group(1)

    # 본문 청소: 섹터 헤더·마크다운·[결정] 줄·잡담 제거
    cleaned = content
    cleaned = _re.sub(r'\[[^\]]+?\s*섹터\]\s*\n?', '', cleaned)  # [반도체 섹터] 헤더 제거
    cleaned = _re.sub(r'\*\*', '', cleaned)                        # ** 마크다운 제거
    cleaned = _re.sub(r'\[결정\][^\n]*\n?', '', cleaned)           # [결정] ... 종목용 라인 제거
    # "전망(긍정/부정/중립) | 핵심 이유 | 주의 사항" 같은 빈 헤더 라인 제거
    cleaned = _re.sub(r'전망\s*\(\s*긍정\s*/\s*부정\s*/\s*중립\s*\)\s*\|?\s*핵심\s*이유\s*\|?\s*주의\s*사항\s*\n?', '', cleaned)
    cleaned = cleaned.strip()
    thesis = cleaned[:1000]

    return {**base, "v": 1, "sector": sector, "outlook": outlook,
            "decision": decision, "thesis": thesis, "risks": [], "drivers": [],
            "key_picks": [], "raw": content}


@app.get("/api/state")
def api_state():
    state = get_current_state()
    state["running"] = _loop_running
    return state


@app.get("/api/sectors")
def api_sectors():
    return [{"name": s["name"], "description": s["description"],
             "stocks": [st["name"] for st in s["stocks"]]} for s in SECTORS]


@app.get("/api/conversation/status")
def api_conversation_status():
    return {"running": _loop_running}


@app.post("/api/conversation/start")
def api_conversation_start():
    global _loop_running, _loop_thread
    clear_pause()  # 일시정지 플래그 해제
    with _loop_lock:
        if _loop_running:
            return {"ok": True, "running": True}
        _loop_running = True
    _loop_thread = threading.Thread(target=_conversation_loop, daemon=True)
    _loop_thread.start()
    return {"ok": True, "running": True}


@app.post("/api/conversation/stop")
def api_conversation_stop():
    global _loop_running
    with _loop_lock:
        _loop_running = False
    request_pause()  # 현재 실행 중인 에이전트 루프도 즉시 중단
    return {"ok": True, "running": False}


class UserMessage(BaseModel):
    # 길이 상한 없으면 질문 1건이 4~7봇 + 요약으로 팬아웃되므로 대용량 텍스트 30건이
    # 캡 안에서도 토큰을 크게 태운다. 관전 서비스 질문에 500자면 충분하다.
    content: str = Field(max_length=500)


@app.post("/api/user-message")
def api_user_message(body: UserMessage):
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="Empty message")
    # 서버단 하드 캡 + FIFO 큐 — 프론트 우회 불가. 워커가 1건씩 처리.
    from db import enqueue_chat_question
    res = enqueue_chat_question(content, daily_cap=CHAT_DAILY_CAP)
    if not res["accepted"]:
        return {"ok": False, "closed": True,
                "message": f"오늘 질문이 마감되었습니다 (하루 {res['cap']}개). 내일 다시 이용해 주세요.",
                "today_count": res["today_count"], "cap": res["cap"]}
    return {"ok": True, "queued": True, "position": res["position"],
            "remaining": res["remaining"], "cap": res["cap"]}


@app.get("/api/chat/queue")
def api_chat_queue():
    from db import get_chat_queue_status
    return get_chat_queue_status(CHAT_DAILY_CAP)


_price_cache: dict = {}          # {symbol: price}
_price_cache_at: float = 0.0
def _price_cache_ttl() -> int:
    """장중엔 짧게(3분), 장외·주말엔 길게(30분) — 체감 최신성과 API 레이트리밋을 함께 만족.
    미장 정규장 = 22:30~05:00 KST(서머타임 기준 근사)."""
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone(timedelta(hours=9)))
    if now.weekday() >= 5:                     # 주말: 시세 안 움직임
        return 1800
    h = now.hour
    return 180 if (h >= 22 or h < 5) else 1800

# 옛 봇 이름 → 새 봇 이름 매핑 (포트폴리오 모달의 매수 근거 표시용)
# 형식: "구)<옛이름>" 표기로 과거 봇 이름임을 명시
_OLD_BOT_MAP = {
    "황소": "드가자", "강세파": "드가자", "모험파": "드가자",
    "매크로": "빅픽처",
    "모멘텀": "차트천재", "트레이더": "차트천재", "단기파": "차트천재",
    "사냥꾼": "기본농부", "경력직": "기본농부",
    "가치파": "실적왕", "장기파": "실적왕", "감독": "실적왕",  # 감독은 실적왕에 흡수
    "안정파": "INTJ",
    "퀀트": "퀀트중독자",
    "회의파": "퀀트중독자", "원칙주의자": "퀀트중독자",        # 원칙주의자는 퀀트중독자에 흡수
}
import re as _re
# 봇 이름 뒤에 콜론(:)이 직접 오는 경우만 치환 — '매크로 환경' 같은 일반 단어 사용은 안전
_OLD_BOT_PAT = _re.compile(r'(?<![가-힣\w])(' + '|'.join(_OLD_BOT_MAP.keys()) + r')(?=\s*[:：])')


def _remap_old_bot_names(text: str) -> str:
    """매수 근거 텍스트의 '옛봇:' 헤더를 '새봇(구):' 로 치환."""
    if not text:
        return text
    return _OLD_BOT_PAT.sub(lambda m: f"{_OLD_BOT_MAP[m.group(1)]}(구)", text)

_price_refresh_lock = threading.Lock()    # 동시 요청이 갱신 스레드를 중복 생성하지 않게
_price_miss_at: float = 0.0               # 캐시에 없는 종목 때문에 강제 갱신한 마지막 시각
_PRICE_MISS_COOLDOWN = 60                 # 조회가 계속 실패해도 매 요청마다 외부 API를 때리지 않게


def _ensure_prices(positions):
    """현재가 캐시 갱신 트리거(백그라운드).

    TTL 만료 시 갱신하는 건 기존과 같고, 여기에 **캐시에 아예 없는 종목이 있으면
    TTL을 무시하고 즉시 갱신**하는 경로를 더한다.

    장 마감 중엔 TTL이 30분이라, 그 사이 매수한 종목은 다음 만료 때까지 현재가가
    계속 '—'로 보였다(시세 조회 자체는 마감 중에도 종가를 잘 돌려준다 — 문제는
    조회를 안 한 것). 갓 매수한 포지션은 정의상 캐시에 없으므로 이 경로로 바로 채워진다.

    조회 실패가 반복되는 종목(상장폐지 등)이 있으면 매 요청이 미스로 잡히므로
    쿨다운으로 폭주를 막는다. 갱신 자체도 _price_refresh_lock으로 한 번에 하나만 돈다.
    """
    global _price_miss_at
    now = _time_module.time()
    if now - _price_cache_at > _price_cache_ttl():
        threading.Thread(target=_refresh_prices_bg, daemon=True).start()
        return
    missing = any(p.get("status") == "open" and p.get("symbol") not in _price_cache
                  for p in positions)
    if missing and now - _price_miss_at > _PRICE_MISS_COOLDOWN:
        _price_miss_at = now
        threading.Thread(target=_refresh_prices_bg, daemon=True).start()


def _refresh_prices_bg():
    """백그라운드에서 현재가 갱신(한 번에 하나만 — 레이트리밋 보호)."""
    global _price_cache, _price_cache_at
    if not _price_refresh_lock.acquire(blocking=False):
        return                                # 이미 갱신 중 → 중복 호출 무시
    try:
        from fetchers import fetch_position_prices
        from db import DESK_ACCOUNTS, public_rule_accounts
        # 라이브 화면은 데스크 계좌(대형주·발굴주·Q지수)라 이쪽을 먼저 갱신한다.
        # committee 옛 포지션까지 합치면 100+종목이라(종목당 ~1초) 데스크가 영영 안 채워지던 문제.
        desk_pos = []
        for _acct in DESK_ACCOUNTS + public_rule_accounts():   # 공개된 규칙봇 계좌도 화면에 나온다(#269)
            desk_pos += [p for p in get_open_positions(account=_acct) if p["status"] == "open"]
        if desk_pos:
            _price_cache = {**_price_cache, **fetch_position_prices(desk_pos)}   # 데스크 먼저 반영
            _price_cache_at = time.time()
        legacy = [p for p in get_open_positions() if p["status"] == "open"]
        if legacy:
            _price_cache = {**_price_cache, **fetch_position_prices(legacy)}     # 그 다음 committee
            _price_cache_at = time.time()
    except Exception as e:
        logger.warning(f"현재가 갱신 실패: {e}")
    finally:
        _price_refresh_lock.release()


# 공개 응답에서 떼는 필드 — UI는 하나도 안 쓰는데 전략을 역산할 재료가 된다.
#   strategy   : 그 거래가 momentum/meanrev 중 무엇이었는지 라벨 = 규칙엔진 정답지
#   stop_price : 진입 시점 최근 저점. opened_at + 공개 OHLC와 맞추면 비공개 상수
#                MOM_STOP_LOOKBACK이 거래 한 건으로 역산된다. 열린 포지션이면 손절가 생중계.
#   half_exited: 분할익절 존재 여부
#   quantity   : amount/entry_price로 이미 유도 가능한 중복값 + 사이징 비중 힌트
_PRIVATE_POSITION_FIELDS = ("strategy", "stop_price", "half_exited", "quantity")


def _strip_private_fields(positions):
    """관전용 공개 응답에서 전략 역산 재료를 제거."""
    for p in positions:
        for f in _PRIVATE_POSITION_FIELDS:
            p.pop(f, None)
    return positions


# 규칙봇 계좌의 저장된 사유 문구는 규칙(조건·수치)을 그대로 담는다 — 공개 응답에선 중립 문구로
# 바꾼다(#269). 원문은 DB에 그대로 남고 관리자 패널(/api/experimental)은 이 경로를 타지 않는다.
# 여기 없는 계좌는 사유를 처음부터 중립 문구로만 기록한다.
_RULE_REASON_MASK = {"반전봇": ("규칙 기반 가상 매수", "규칙 기반 가상 매도")}


# 멤버 목록 표기(모델·역할) — 여기 없는 계좌는 ("규칙 기반", "가상 계좌"). 자산배분 계좌는 규칙이 아니라 담당이 판단한다(#278).
_RULE_ROSTER_LABEL = {"자산배분": ("Claude", "자산 배분 가상 계좌")}


def _mask_rule_reasons(positions):
    """공개 응답용 — 규칙봇 계좌 포지션의 매수·매도 사유를 중립 문구로 치환."""
    for p in positions:
        mask = _RULE_REASON_MASK.get(p.get("account"))
        if not mask:
            continue
        if p.get("reasoning"):
            p["reasoning"] = mask[0]
        if p.get("exit_reasoning"):
            p["exit_reasoning"] = mask[1]
    return positions


def _mask_past_reasons(positions):
    """공개 응답용 — 과거 포지션의 매수·매도 사유에 남은 청산 기준 수치를 가린다(#293). DB 원문은 그대로."""
    return public_mask.mask_rows(positions, ("reasoning", "exit_reasoning"))


def _rule_account_rows(acct, closed_keep=30):
    """공개 규칙봇 계좌 패널용 — 열린 포지션 전부 + 최근 청산 일부.
    분할매수 계좌는 열린 행이 많아 데스크처럼 '최근 30행'으로 자르면 보유가 잘린다."""
    out, n_closed = [], 0
    for p in get_all_positions(500, account=acct):
        if p.get("status") != "open":
            n_closed += 1
            if n_closed > closed_keep:
                continue
        out.append(p)
    return out


def _enrich_positions(positions):
    """현재가 캐시 적용 + 옛 봇 이름 치환."""
    for p in positions:
        if p["status"] == "open" and p["symbol"] in _price_cache:
            current = _price_cache[p["symbol"]]
            entry   = p.get("entry_price") or 0
            qty     = p.get("quantity") or 0
            p["current_price"] = current
            if entry and qty:
                p["unrealized_pnl"]     = round((current - entry) * qty, 0)
                p["unrealized_pnl_pct"] = round((current - entry) / entry * 100, 2)
        if p.get("reasoning"):
            p["reasoning"] = _remap_old_bot_names(p["reasoning"])
        if p.get("exit_reasoning"):
            p["exit_reasoning"] = _remap_old_bot_names(p["exit_reasoning"])
    return positions


@app.get("/api/portfolio")
def api_portfolio():
    global _price_cache, _price_cache_at

    # 메인(장기) 계좌
    main_pos = get_all_positions(30, account="main")
    sub_pos = get_all_positions(30, account="sub")
    # 캐시 만료 or 캐시에 없는 종목(갓 매수) 있으면 백그라운드 갱신 트리거 (응답은 즉시)
    _ensure_prices(main_pos + sub_pos)

    pf = get_shared_portfolio("main")
    pf["market_status"] = is_market_open()
    pf["initial_balance"] = INITIAL_BALANCE
    pf["positions"] = _strip_private_fields(_mask_past_reasons(_enrich_positions(main_pos)))

    # 서브(트레이딩) 계좌
    sub = get_shared_portfolio("sub")
    sub["initial_balance"] = TRADING_BALANCE
    sub["positions"] = _strip_private_fields(_mask_past_reasons(_enrich_positions(sub_pos)))
    pf["sub"] = sub

    return pf


@app.get("/api/positions")
def api_positions():
    from db import hidden_rule_accounts
    hidden = hidden_rule_accounts()            # 공개 플래그가 꺼진 규칙봇 계좌(기본: 전부) — #245·#269
    rows = [p for p in get_all_positions(60) if p.get("account") not in hidden]
    return _strip_private_fields(_mask_past_reasons(_mask_rule_reasons(rows[:50])))


@app.get("/api/fund-report")
def api_fund_report(limit: int = 60, code: str = None):
    """A 리서치 리포트 — 후보 종목이 뭐하는 회사인지 + 핵심 재무 (관전 패널용).
    code 지정 시: 그 종목의 최신 사업요약 1건(#196 — 보유 모달용, 최근 창에서 밀려난 종목 폴백)."""
    from db import get_fund_reports, get_fund_report_summary
    if code:
        row = get_fund_report_summary(code.strip().upper())
        return [row] if row else []
    rows = get_fund_reports(min(limit, 200))
    # desk('PW'=일반풀 / 'S'=병목 자체소싱)는 UI 미사용 + 어느 소싱 레인에서 나온
    # 후보인지 알려줘서, 매일 긁어 모으면 S의 시드 목록이 재구성된다.
    for r in rows:
        r.pop("desk", None)
    return rows


_hist_cache: dict = {}            # code -> (epoch, payload) — 이유 모달 차트용(#230)
_HIST_TTL = 600


@app.get("/api/price-history")
def api_price_history(code: str):
    """이유 모달 차트용 일봉 종가 6개월 (#230). 거래·결재 이력이 있는 종목만 — 공개 엔드포인트라
    임의 티커로 야후를 때리는 프록시가 되지 않게 화이트리스트."""
    code = (code or "").strip().upper()[:12]
    if not code or not code.replace(".", "").isalnum():
        return {"found": False}
    hit = _hist_cache.get(code)
    if hit and time.time() - hit[0] < _HIST_TTL:
        return hit[1]
    from db import _conn
    with _conn() as con:
        row = con.execute(
            "SELECT market FROM virtual_positions WHERE UPPER(code)=? "
            "UNION SELECT market FROM pending_buy WHERE UPPER(code)=? LIMIT 1",
            (code, code)).fetchone()
    if not row:
        return {"found": False}
    symbol = code if (row[0] or "US") == "US" else f"{code}.KS"
    try:
        import yfinance as yf
        h = yf.Ticker(symbol).history(period="6mo", interval="1d")["Close"].dropna()
        if not len(h):
            return {"found": False}
        payload = {"found": True,
                   "dates": [d.strftime("%Y-%m-%d") for d in h.index],
                   "closes": [round(float(x), 4) for x in h]}
    except Exception:
        return {"found": False}
    _hist_cache[code] = (time.time(), payload)
    return payload


def _rule_account_return(acct: dict):
    """규칙봇 가상 계좌 누적 수익률% = (실현손익 + 보유 평가손익) / 시드. 계산 불가면 None."""
    try:
        seed = float(acct.get("initial_balance") or 0)
        if seed <= 0:
            return None
        unreal = sum(float(p.get("unrealized_pnl") or 0) for p in acct.get("positions", []) if p.get("status") == "open")
        return round((float(acct.get("total_pnl") or 0) + unreal) / seed * 100, 2)
    except Exception:
        return None


@app.get("/api/fund")
def api_fund():
    """AI펀드 4봇 경쟁 계좌(P/W/S/Q) — 각 잔액·수익률·보유. (NEW_DESK 개발 중, 읽기전용 관전)"""
    global _price_cache, _price_cache_at
    from db import (DESK_ACCOUNTS, DESK_SEED, ACCT_SEED, get_shared_portfolio,
                    get_recent_messages, get_fund_nav_history, public_rule_accounts)
    rule_accts = public_rule_accounts()                 # 공개 플래그 켜진 규칙봇 계좌(#269) — 기본 ()
    # 캐시 만료 or 캐시에 없는 종목(갓 매수) 있으면 백그라운드 갱신 트리거 (응답은 즉시)
    desk_full = {acct: get_all_positions(100_000, account=acct) for acct in DESK_ACCOUNTS}   # 봇별 수익률은 전체 이력으로(#276)
    desk_rows = {acct: rows[:30] for acct, rows in desk_full.items()}                         # 화면 표시는 최근 30건
    for acct in rule_accts:
        desk_rows[acct] = _mask_rule_reasons(_rule_account_rows(acct))
    _ensure_prices([p for rows in desk_rows.values() for p in rows]
                   + [p for rows in desk_full.values() for p in rows[30:] if p.get("status") == "open"])
    acct_color = {"대형주": "#5aa9e6", "발굴주": "#e08a3c", "Q지수": "#4bbf8a",
                  "반전봇": "#d2a8ff", "해자봇": "#7ee787", "자산배분": "#8b8cf0"}
    # 봇별 출근/퇴근: 각 봇의 최신 fund 내레이션이 '퇴근'이면 off, 그 외 발화 있으면 working.
    # → 06 대형주엔 S가 발화 없어 자동 off, Q는 핸드오프 후 출근 멘트로 on. (스케줄러 무배선 상태에서도 피드가 진실원천)
    recent = get_recent_messages(60, desk="fund")
    _last_by_bot = {}
    for m in recent:                                    # oldest→newest이라 마지막 값이 최신
        _last_by_bot[m.get("agent_name")] = m.get("content") or ""
    def _bot_working(bot):
        c = _last_by_bot.get(bot)
        return c is not None and "퇴근" not in c
    session = "working" if any(_bot_working(b) for b in ("A", "P", "W", "H", "S", "Q")) else "off"
    accounts = {}
    for acct in DESK_ACCOUNTS + rule_accts:               # 대형주 / 발굴주 (+ 공개된 규칙봇 계좌) — v1 포트폴리오 패널 그대로 씀
        pf = get_shared_portfolio(acct)
        rows = _mask_past_reasons(_enrich_positions(desk_rows[acct]))
        from db import get_restructure_realized
        _rs = get_restructure_realized(acct)                 # 재편·오너지시 실현 분리(#201)
        accounts[acct] = {
            "balance": pf.get("balance") or 0, "invested": pf.get("invested") or 0,
            "total_pnl": pf.get("total_pnl") or 0,
            "restructure_pnl": _rs["pnl"], "restructure_count": _rs["count"], "restructure_wins": _rs["wins"],
            "win_count": pf.get("win_count") or 0, "loss_count": pf.get("loss_count") or 0,
            "initial_balance": ACCT_SEED.get(acct, DESK_SEED), "color": acct_color.get(acct, "#8b949e"),
            "positions": [{"symbol": p["symbol"], "code": p.get("code"), "market": p.get("market"),
                           "status": p.get("status"), "amount": p.get("amount"),
                           "entry_price": p.get("entry_price"), "current_price": p.get("current_price"),
                           "unrealized_pnl": p.get("unrealized_pnl"),
                           "unrealized_pnl_pct": p.get("unrealized_pnl_pct"),
                           "pnl": p.get("pnl"), "pnl_pct": p.get("pnl_pct"),
                           "exit_price": p.get("exit_price"), "exit_reasoning": p.get("exit_reasoning"),
                           "opened_at": p.get("opened_at"), "closed_at": p.get("closed_at"),
                           "reasoning": p.get("reasoning", "")} for p in rows],
        }
    # Members 로스터 — 단일 알파벳 + 역할 + 모델 + 픽 평균 수익률%(성과 배지). A=비매매.
    import ranks
    all_pos = _enrich_positions([p for rows in desk_full.values() for p in rows])   # 픽 성과는 데스크만 — 표시 30건이 아니라 전체 이력(#276)
    ret = ranks.compute_returns(all_pos)
    from aifund import pub_letter
    _R = {"A": "애널리스트·종목발굴", "P": "성장주 판단", "W": "가치주 판단",
          "H": "실적 게이트", "S": "병목 발굴", "Q": "퀀트 타이밍", "M": "거시 시장 자문",
          "R": "리스크 오피서", "G": "품질(역발상) 판단"}
    # 내부 이니셜 b로 DB·랭크 조회, 표시(bot/name)는 ROT13 치환(전략 유추 방지). M=거시 자문(비매매).
    roster = [
        {"bot": pub_letter(b), "name": pub_letter(b), "color": c, "model": m, "role": _R[b],
         "ret": ranks.return_of(b, ret), "working": _bot_working(b)}
        for b, c, m in [
            ("A", "#8b949e", "Claude Haiku"), ("P", "#5aa9e6", "Claude Sonnet"),
            ("W", "#c9a227", "Claude Sonnet"), ("H", "#a78bfa", "Claude Sonnet"),
            ("S", "#e08a3c", "Claude Sonnet"), ("Q", "#4bbf8a", "Claude Haiku"),
            ("G", "#ffd166", "Claude Sonnet"),
            ("M", "#8b8cf0", "Claude Haiku"), ("R", "#e0637c", "Claude Haiku"),
        ]
    ]
    for acct in rule_accts:                             # 공개된 규칙봇도 멤버 목록에(#269) — LLM 없음
        a_ = accounts.get(acct) or {}
        r_ = _rule_account_return(a_)                   # 누적 수익률%(실현+평가, 시드 대비)
        if acct in accounts:
            accounts[acct]["return_pct"] = r_
        _model, _role = _RULE_ROSTER_LABEL.get(acct, ("규칙 기반", "가상 계좌"))
        roster.append({"bot": acct, "name": acct, "color": acct_color.get(acct, "#8b949e"),
                       "model": _model, "role": _role, "ret": r_, "working": False})
    # 현재 섹터 박스 = 대형주 데스크 진행형(오늘 섹터 합의 리포트에서 도출 — 스케줄러 무배선에도 활동이 진실원천)
    import aifund
    from db import get_fund_reports
    today = aifund._today_kst()
    sec_map = aifund._largecap_sectors()
    reports_today = [r for r in get_fund_reports(90) if r.get("date") == today]
    sec_today = [r for r in reports_today if r.get("desk") == "섹터합의"]
    desc_map = {r["code"]: (r.get("summary") or "") for r in reports_today if r.get("desk") != "섹터합의"}
    # 현재 섹터 = A가 "○○ 섹터 어떻게 보세요?" 물은 최신 섹터(섹터 시작 시점 = 즉시 반영).
    # 합의 저장은 의견 끝난 뒤라 늦음 → 피드의 A 질문으로 앞당긴다. 없으면 합의 폴백.
    import re as _re
    cur_sector = None
    for _m in reversed(recent):
        if _m.get("agent_name") == "A":
            _mm = _re.match(r"(.+?) 섹터, 오늘 어떻게", _m.get("content") or "")
            if _mm:
                cur_sector = _mm.group(1).strip()
                break
    if not cur_sector:
        cur_sector = sec_today[0]["name"] if sec_today else None
    cur_codes = sec_map.get(cur_sector, []) if cur_sector else []
    done_set = set(desc_map.keys())                  # 오늘 리포트 있는 종목 = 분석 완료
    working = session == "working"

    chips, _cur_done = [], False                      # 종목별 상태: done(완료)/current(분석중)/pending(대기)
    for c in cur_codes:
        if c in done_set:
            st = "done"
        elif working and not _cur_done:
            st = "current"; _cur_done = True
        else:
            st = "pending"
        d = desc_map.get(c, "")
        chips.append({"code": c, "name": aifund.stock_name(c), "desc": d[:80] if d else "", "status": st})
    progress = {
        "sector": cur_sector,
        "done": len(sec_today), "total": len(sec_map),
        "stock_done": sum(1 for c in cur_codes if c in done_set), "stock_total": len(cur_codes),
        "working": working,
        "chips": chips,
    }
    return {"seed": DESK_SEED, "session": session, "accounts": accounts,
            "roster": roster, "progress": progress}


@app.get("/api/benchmark")
def api_benchmark():
    """봇 합산 누적수익 vs 지수(QQQ·SCHD·코스피·코스닥) — 같은 baseline 정규화. 실데이터만."""
    import benchmark
    return benchmark.compute_benchmark()


_snap_cache: dict = {}            # desk키 -> (epoch, payload) — N탭 동시 폴링 흡수(#233)
_SNAP_TTL = 3


@app.get("/api/snapshot")
def api_snapshot(response: Response, desk: str = None):
    """관전 폴링 통합(#233) — 프런트 9개 인터벌이 치던 공용 GET을 한 응답으로.
    전부 익명 공용 데이터만 담는다(per-user인 /api/whoami는 제외 — 여기 넣으면 엣지 캐시로 섞인다)."""
    key = desk or ""
    hit = _snap_cache.get(key)
    if hit and time.time() - hit[0] < _SNAP_TTL:
        response.headers["Cache-Control"] = _PUB_CACHE
        return hit[1]
    out = {
        "state": api_state(),                 # running 포함 (conversation/status 겸용)
        "market": api_market(),
        "benchmark": api_benchmark(),
        "queue": api_chat_queue(),
        "token": api_token_usage(),
        "donations": api_donations(),
    }
    if desk == "fund":
        out["fund"] = api_fund()
        out["fund_report"] = api_fund_report()
    else:
        out["portfolio"] = api_portfolio()
        out["consensus"] = api_consensus()
    _snap_cache[key] = (time.time(), out)
    response.headers["Cache-Control"] = _PUB_CACHE
    return out


@app.get("/api/buy-debate")
def api_buy_debate(pos_id: int):
    """포지션 매수 직전 봇 토론 전체 (라운드 메시지). 옛 봇 이름은 새 이름으로 치환."""
    from db import get_buy_debate
    d = get_buy_debate(pos_id)
    for m in d.get("messages", []):
        m["content"] = _remap_old_bot_names(m.get("content") or "")
    return d


@app.get("/api/buy-debate-image")
def api_buy_debate_image(pos_id: int):
    """매수 토론을 PNG로 렌더해 캐시. 한 번 만들면 static/debates/round_{id}.png 재사용."""
    from db import get_buy_debate
    d = get_buy_debate(pos_id)
    if not d.get("found"):
        return {"found": False}
    rid = d["round_id"]
    import glob
    ddir = os.path.join("static", "debates")
    os.makedirs(ddir, exist_ok=True)
    existing = sorted(glob.glob(os.path.join(ddir, f"round_{rid}_*.png")))
    if existing:
        return {"found": True, "cached": True,
                "urls": ["/static/debates/" + os.path.basename(p) for p in existing]}
    msgs = d["messages"]
    for m in msgs:
        m["content"] = _remap_old_bot_names(m.get("content") or "")
    sym = d.get("symbol", "")
    ts = (msgs[0]["timestamp"] if msgs else "") or ""
    title = f"{sym} 매수 토론"
    subtitle = f"{ts[:10]} · 라운드 {rid} · AI 봇 투표"
    try:
        from debate_image import render_debate_pages
        paths = render_debate_pages(os.path.join(ddir, f"round_{rid}"), title, subtitle, msgs, pages=2)
    except Exception as e:
        logger.warning(f"debate image 생성 실패: {e}")
        return {"found": True, "urls": []}
    return {"found": True, "cached": False,
            "urls": ["/static/debates/" + os.path.basename(p) for p in paths]}


@app.post("/api/positions/evaluate")
def api_evaluate_positions():
    threading.Thread(target=evaluate_positions, daemon=True).start()
    return {"ok": True}


@app.post("/api/holdings/review")
def api_holdings_review():
    """월요일 보유 점검 수동 트리거 (요일 무관)."""
    threading.Thread(target=lambda: review_holdings(force=True), daemon=True).start()
    return {"ok": True}


@app.post("/api/watchlist/run")
def api_watchlist_run():
    """서브 사이클 수동 트리거 — 스케줄 무관 즉시 1회 실행."""
    from orchestrator import run_telegram_watchlist
    threading.Thread(target=run_telegram_watchlist, daemon=True).start()
    return {"ok": True, "triggered": True}


@app.post("/api/largecap/run")
def api_largecap_run(request: Request):
    """대형주 사이클 수동 트리거(owner 전용) — 서버 내부(in-process) 실행이라 별도 파이썬 없이 메모리 안전.
    run_largecap_select이 오늘 완료분(fund_report)을 자동 스킵 → 중단 지점부터 재개."""
    require_owner(request)
    import aifund
    threading.Thread(target=lambda: aifund.run_largecap_cycle("US"), daemon=True).start()
    return {"ok": True, "triggered": True}


@app.post("/api/main-cycle/measure")
def api_main_cycle_measure():
    """측정용 — weekday/시간 체크 우회해서 메인 사이클 강제 1회 실행.
    백그라운드 스레드로 끝까지 (cycle_rest까지) 자동 진행 + 완료 시 ntfy 발송."""
    global _loop_running
    import orchestrator as o
    from db import create_round, save_message, complete_round
    from datetime import datetime, timezone, timedelta
    KST = timezone(timedelta(hours=9))
    now = datetime.now(KST)

    # 일반 conversation_loop 정지 (중복 라운드 방지) + pause 풀어주기
    with _loop_lock:
        _loop_running = False
    o.clear_pause()  # measure_loop은 _pause_requested 영향 안 받게

    # 상태 리셋
    with o._state_lock:
        vars(o)["_phase"] = "sector_discussion"
        vars(o)["_sector_idx"] = 0
        vars(o)["_discussion_round"] = 0
        vars(o)["_cycle_done_at"] = 0.0
        o._persist_state()

    # 시작 안내 (채팅 메시지)
    round_id = create_round(f"📐 측정용 메인 사이클 — {now.strftime('%Y-%m-%d %H:%M')}")
    save_message(round_id, "System", None,
                 f"🔬 토큰 baseline 측정 — 메인 사이클 강제 1회 실행\n"
                 f"시작: {now.strftime('%Y-%m-%d %H:%M:%S KST')}\n"
                 f"대상: [{o._market}] {len(o._active_sectors())}섹터 × (3라운드 토론 + 종목 분석)\n"
                 f"종료 시 ntfy 푸시로 자동 보고")
    complete_round(round_id)

    # 시작 시점 토큰 스냅샷 + 시작 시각
    start_token = get_token_usage_today()
    start_epoch = now.timestamp()

    # 백그라운드 — force run_round 반복 (cycle_rest까지)
    def _loop():
        import time as _t
        from agents import is_claude_token_exhausted
        max_iter = 2000          # 안전망 — 무한 루프 방지
        no_progress_count = 0
        last_state = (o._phase, o._sector_idx, o._stock_idx, o._discussion_round)
        terminated_reason = None
        for _ in range(max_iter):
            if o._phase == "cycle_rest":
                terminated_reason = "정상 완료 (cycle_rest 도달)"
                break
            # 토큰 소진 감지 → 안전 종료
            if is_claude_token_exhausted():
                terminated_reason = "Claude 토큰 소진 — 부분 결과로 종료"
                logger.warning(f"[측정] {terminated_reason}")
                break
            try:
                o.run_round(force=True)
            except Exception as e:
                logger.error(f"[측정] 라운드 오류: {e}")
                terminated_reason = f"예외: {type(e).__name__}"
                break
            # 진척이 없으면(같은 phase·sector·stock 10번 반복) 강제 종료
            cur_state = (o._phase, o._sector_idx, o._stock_idx, o._discussion_round)
            if cur_state == last_state:
                no_progress_count += 1
                if no_progress_count >= 10:
                    terminated_reason = "진척 없음 (토큰·네트워크·로직 이상)"
                    logger.warning(f"[측정] {terminated_reason}: {cur_state}")
                    break
            else:
                no_progress_count = 0
                last_state = cur_state
            _t.sleep(0.5)
        else:
            terminated_reason = f"최대 반복({max_iter}) 도달"
        logger.info(f"[측정] 종료: {terminated_reason}")
        _send_baseline_report(start_token, start_epoch, terminated_reason)

    threading.Thread(target=_loop, daemon=True).start()
    return {"ok": True, "started_at": now.isoformat()}


def _send_baseline_report(start_token: dict, start_epoch: float, reason: str = "정상 완료"):
    """측정 종료 후 토큰 차이 계산 + 봇별/단계별 분해 + ntfy 푸시."""
    try:
        from db import _conn
        from notifier import notify
        from datetime import datetime, timezone, timedelta
        import sqlite3

        KST = timezone(timedelta(hours=9))
        end_dt = datetime.now(KST)
        elapsed_min = (end_dt.timestamp() - start_epoch) / 60

        # 현재 token_usage_daily
        end_token = get_token_usage_today()
        calls = (end_token.get("calls") or 0) - (start_token.get("calls") or 0)
        inp = (end_token.get("input_tokens") or 0) - (start_token.get("input_tokens") or 0)
        out = (end_token.get("output_tokens") or 0) - (start_token.get("output_tokens") or 0)
        cache_r = (end_token.get("cache_read_tokens") or 0) - (start_token.get("cache_read_tokens") or 0)
        cache_c = (end_token.get("cache_create_tokens") or 0) - (start_token.get("cache_create_tokens") or 0)
        cost = (end_token.get("cost_usd") or 0) - (start_token.get("cost_usd") or 0)
        total_tokens = inp + out + cache_r + cache_c

        # 단계별·봇별 분해 (messages 기반)
        sector_disc_calls = 0
        stock_analysis_calls = 0
        bot_calls = {}
        with _conn() as con:
            con.row_factory = sqlite3.Row
            rounds = con.execute("""
                SELECT id, topic FROM rounds
                WHERE started_at >= datetime(?, 'unixepoch')
            """, (start_epoch,)).fetchall()
            for r in rounds:
                topic = r["topic"] or ""
                ids_in_round = con.execute("""
                    SELECT agent_name, COUNT(*) c FROM messages
                    WHERE round_id=? AND agent_name NOT IN ('System','User')
                    GROUP BY agent_name
                """, (r["id"],)).fetchall()
                cnt = sum(row["c"] for row in ids_in_round)
                if "sector_discussion" in topic:
                    sector_disc_calls += cnt
                elif "stock_analysis" in topic:
                    stock_analysis_calls += cnt
                for row in ids_in_round:
                    bot_calls[row["agent_name"]] = bot_calls.get(row["agent_name"], 0) + row["c"]

        # 봇별 요약 (순서 유지)
        from prompts import AGENT_ORDER
        bot_summary = " · ".join(f"{n} {bot_calls.get(n,0)}" for n in AGENT_ORDER)

        # ntfy 메시지 (간결하게) — 종료 사유에 따라 제목 변형
        if "토큰 소진" in reason:
            title_prefix = "⏸ baseline 토큰소진 종료"
        elif "정상" in reason:
            title_prefix = "📐 baseline 완료"
        else:
            title_prefix = "⚠️ baseline 비정상 종료"
        title = f"{title_prefix} — {elapsed_min:.0f}분"
        body = (
            f"종료 사유: {reason}\n"
            f"총: {calls}콜 · {_fmt_n(total_tokens)} 토큰 · ${cost:.2f}\n"
            f"섹터토론 {sector_disc_calls}콜 · 종목분석 {stock_analysis_calls}콜\n"
            f"{bot_summary}\n"
            f"하루 1회 기준 ≈ ₩{cost*1380:,.0f}/일"
        )
        notify(title, body, priority="high", cooldown=0)
        logger.info(f"[측정] ntfy 발송 완료: {title}")
    except Exception as e:
        logger.error(f"[측정] 결과 보고 실패: {e}")


def _fmt_n(n: int) -> str:
    if n >= 1_000_000: return f"{n/1_000_000:.2f}M"
    if n >= 1_000: return f"{n/1_000:.1f}K"
    return str(n)


def measure_watchlist():
    """서브 사이클 토큰 측정용 — force=True로 1회 실행 후 ntfy 보고."""
    from datetime import datetime, timezone, timedelta
    from db import create_round, save_message, complete_round
    KST = timezone(timedelta(hours=9))
    now = datetime.now(KST)

    round_id = create_round(f"🔬 서브 사이클 측정 — {now.strftime('%Y-%m-%d %H:%M')}")
    save_message(round_id, "System", None,
                 f"🔬 토큰 측정 — 서브 사이클 1회 강제 실행\n"
                 f"시작: {now.strftime('%Y-%m-%d %H:%M:%S KST')}\n"
                 f"종료 시 ntfy 푸시로 자동 보고")
    complete_round(round_id)

    start_token = get_token_usage_today()
    start_epoch = now.timestamp()

    def _run():
        import orchestrator as o
        from orchestrator import run_telegram_watchlist
        # 측정용 — 일시정지 명시적으로 해제 (force=True가 가드 무시하지만 안전망)
        o.clear_pause()
        reason = "정상 완료"
        try:
            run_telegram_watchlist(force=True)
        except Exception as e:
            reason = f"예외: {type(e).__name__}: {e}"
            logger.exception(f"[서브 측정] 오류")
        _send_watchlist_report(start_token, start_epoch, reason)

    threading.Thread(target=_run, daemon=True).start()


def _send_watchlist_report(start_token: dict, start_epoch: float, reason: str = "정상 완료"):
    """서브 사이클 측정 종료 후 토큰 차이 + 봇별 분해 ntfy."""
    try:
        from db import _conn
        from notifier import notify
        from datetime import datetime, timezone, timedelta
        import sqlite3
        KST = timezone(timedelta(hours=9))
        end_dt = datetime.now(KST)
        elapsed_min = (end_dt.timestamp() - start_epoch) / 60
        end_token = get_token_usage_today()
        calls = (end_token.get("calls") or 0) - (start_token.get("calls") or 0)
        inp = (end_token.get("input_tokens") or 0) - (start_token.get("input_tokens") or 0)
        out = (end_token.get("output_tokens") or 0) - (start_token.get("output_tokens") or 0)
        cache_r = (end_token.get("cache_read_tokens") or 0) - (start_token.get("cache_read_tokens") or 0)
        cache_c = (end_token.get("cache_create_tokens") or 0) - (start_token.get("cache_create_tokens") or 0)
        cost = (end_token.get("cost_usd") or 0) - (start_token.get("cost_usd") or 0)
        total = inp + out + cache_r + cache_c

        bot_calls = {}
        stock_cnt = 0
        with _conn() as con:
            con.row_factory = sqlite3.Row
            rounds = con.execute("""
                SELECT id, topic FROM rounds
                WHERE started_at >= datetime(?, 'unixepoch')
            """, (start_epoch,)).fetchall()
            for r in rounds:
                topic = r["topic"] or ""
                if "서브" in topic or "워치" in topic or "watchlist" in topic.lower():
                    stock_cnt += 1
                rows = con.execute("""
                    SELECT agent_name, COUNT(*) c FROM messages
                    WHERE round_id=? AND agent_name NOT IN ('System','User')
                    GROUP BY agent_name
                """, (r["id"],)).fetchall()
                for row in rows:
                    bot_calls[row["agent_name"]] = bot_calls.get(row["agent_name"], 0) + row["c"]

        from prompts import AGENT_ORDER
        bot_summary = " · ".join(f"{n} {bot_calls.get(n,0)}" for n in AGENT_ORDER)
        title_prefix = "🔬 서브 측정 완료" if "정상" in reason else "⚠️ 서브 측정 비정상 종료"
        title = f"{title_prefix} — {elapsed_min:.0f}분"
        body = (
            f"종료 사유: {reason}\n"
            f"분석 종목 수: {stock_cnt}개\n"
            f"총: {calls}콜 · {_fmt_n(total)} 토큰 · ${cost:.2f}\n"
            f"{bot_summary}\n"
            f"하루 3슬롯(00·12·18시) 기준 ≈ ₩{cost*3*1380:,.0f}/일"
        )
        notify(title, body, priority="high", cooldown=0)
        logger.info(f"[서브 측정] ntfy 발송 완료: {title}")
    except Exception as e:
        logger.error(f"[서브 측정] 결과 보고 실패: {e}")


@app.post("/api/main-cycle/resume-force")
def api_main_cycle_resume_force():
    """현재 phase 유지하면서 force=True로 메인 사이클 재개.
    측정 도중 코드 패치를 위해 서버 재시작한 경우 이어가기."""
    global _loop_running
    import orchestrator as o
    from db import create_round, save_message, complete_round
    from datetime import datetime, timezone, timedelta
    KST = timezone(timedelta(hours=9))
    now = datetime.now(KST)

    with _loop_lock:
        _loop_running = False
    o.clear_pause()

    _secs = o._active_sectors()
    sector_name = _secs[o._sector_idx]["name"] if 0 <= o._sector_idx < len(_secs) else "?"
    round_id = create_round(f"▶ 메인 사이클 재개 — {now.strftime('%H:%M')}")
    save_message(round_id, "System", None,
                 f"▶ 메인 사이클 재개 (코드 패치 후 이어가기)\n"
                 f"[{o._market}] sector {o._sector_idx + 1}/{len(_secs)} ({sector_name}) · phase={o._phase}\n"
                 f"force=True 모드로 끝까지 진행")
    complete_round(round_id)

    start_token = get_token_usage_today()
    start_epoch = now.timestamp()

    def _loop():
        import time as _t
        from agents import is_claude_token_exhausted
        max_iter = 2000
        no_progress_count = 0
        last_state = (o._phase, o._sector_idx, o._stock_idx, o._discussion_round)
        terminated_reason = None
        for _ in range(max_iter):
            if o._phase == "cycle_rest":
                terminated_reason = "정상 완료 (cycle_rest 도달)"
                break
            if is_claude_token_exhausted():
                terminated_reason = "Claude 토큰 소진"
                break
            try:
                o.run_round(force=True)
            except Exception as e:
                logger.error(f"[재개] {e}")
                terminated_reason = f"예외: {type(e).__name__}"
                break
            cur_state = (o._phase, o._sector_idx, o._stock_idx, o._discussion_round)
            if cur_state == last_state:
                no_progress_count += 1
                if no_progress_count >= 10:
                    terminated_reason = "진척 없음"
                    break
            else:
                no_progress_count = 0
                last_state = cur_state
            _t.sleep(0.5)
        else:
            terminated_reason = f"최대 반복({max_iter}) 도달"
        _send_baseline_report(start_token, start_epoch, terminated_reason)

    threading.Thread(target=_loop, daemon=True).start()
    return {"ok": True, "started_at": now.isoformat(),
            "resumed_at_sector": o._sector_idx,
            "sector_name": sector_name, "phase": o._phase}


@app.post("/api/sub-cycle/measure")
def api_sub_cycle_measure():
    """수동 — 서브 사이클 토큰 측정 즉시 1회 실행 (force, 토큰 사용량 ntfy)."""
    measure_watchlist()
    from datetime import datetime, timezone, timedelta
    return {"ok": True, "started_at": datetime.now(timezone(timedelta(hours=9))).isoformat()}


class FeedbackBody(BaseModel):
    content: str


# 우회 endpoint — 어떤 환경(SW·확장·차단기)이 '/api/feedback'를 가로채면 이쪽으로 시도
@app.post("/api/contact")
@app.post("/api/note")
def api_feedback_aliases(body: FeedbackBody, request: Request):
    return api_feedback_create(body, request)


@app.post("/api/feedback")
def api_feedback_create(body: FeedbackBody, request: Request):
    """누구나 — 피드백 1건 전송. ntfy 알림 + DB 저장. 5분 내 3건 초과 시 차단."""
    text = (body.content or "").strip()
    if len(text) < 5:
        raise HTTPException(400, "내용이 너무 짧습니다 (5자 이상)")
    if len(text) > 5000:
        raise HTTPException(400, "내용이 너무 깁니다 (5000자 이하)")
    # 쿠키가 없으면(=공격자가 일부러 안 보내면) IP로 센다. 옛 코드는 쿠키 없을 때 그냥
    # 통과시켜서 쿠키만 빼면 무제한이었다 — 1건마다 오너 폰에 고우선 푸시가 나가는 경로다.
    vsid = request.cookies.get("vsid") or _client_key(request)
    from db import add_feedback, feedback_rate_limited
    if feedback_rate_limited(vsid, window_min=5, max_n=3):
        raise HTTPException(429, "잠시 후 다시 시도해 주세요 (5분에 3건 제한)")
    fid = add_feedback(
        content=text,
        visitor_id=vsid,
        user_agent=request.headers.get("user-agent", ""),
        referer=request.headers.get("referer", ""),
    )
    # ntfy 알림 — 본인에게 즉시 전달
    try:
        from notifier import notify
        preview = text[:200] + ("…" if len(text) > 200 else "")
        notify("📨 새 피드백", preview, priority="high", cooldown=0)
    except Exception as e:
        logger.debug(f"피드백 ntfy 실패: {e}")
    return {"ok": True, "id": fid}


@app.get("/api/admin/feedback")
def api_admin_feedback_list(request: Request, limit: int = 100, unread_only: bool = False):
    """피드백 목록 (owner only)."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import list_feedback, feedback_unread_count
    return {
        "items": list_feedback(limit=limit, unread_only=unread_only),
        "unread_count": feedback_unread_count(),
    }


@app.get("/api/admin/chats")
def api_admin_chats(request: Request, limit: int = 50):
    """사용자 채팅 질문 + 봇 답변 목록 (owner only) — 방문자 채팅 검토용."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import get_user_chats
    return {"items": get_user_chats(limit=limit)}


@app.post("/api/admin/feedback/read")
def api_admin_feedback_read(request: Request, id: int = 0):
    """읽음 처리. id=0이면 전체 일괄."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import mark_feedback_read
    mark_feedback_read(id if id else None)
    return {"ok": True}


@app.get("/api/admin/visits")
def api_admin_visits(request: Request, days: int = 30):
    """방문 통계 (owner-only) — 출처별 / 일자별 / 총합."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import get_visit_stats, get_mail_open_stats
    return {
        "verified": get_visit_stats(days=days, verified_only=True),   # JS 실방문
        "all": get_visit_stats(days=days, verified_only=False),       # 구 방식(UA필터)
        "mail_opens": get_mail_open_stats(days=days),                 # 메일 열람(#304) — 발송 ID 기준
    }


# ── S 병목 시드 큐레이션 (로드맵 ②c) ─────────────────────────
class SeedDecideBody(BaseModel):
    ticker: str
    status: str            # approved / rejected


class SeedAddBody(BaseModel):
    ticker: str
    rationale: str = ""


@app.get("/api/bottleneck/seeds")
def api_bottleneck_seeds(request: Request, status: str = None):
    """병목 시드 목록 (owner only). status 미지정=전체."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import get_bottleneck_seed_rows
    return {"items": get_bottleneck_seed_rows(status)}


@app.post("/api/bottleneck/seeds/decide")
def api_bottleneck_decide(request: Request, body: SeedDecideBody):
    """시드 승인/반려 (owner only) — #172 이후 편입은 자동, 여긴 사후 반려(제거)용."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import decide_bottleneck_seed
    if not decide_bottleneck_seed(body.ticker, body.status):
        raise HTTPException(400, "해당 티커 없음 또는 잘못된 status")
    return {"ok": True}


@app.post("/api/bottleneck/seeds/add")
def api_bottleneck_add(request: Request, body: SeedAddBody):
    """수동 병목 후보 등록 → 워치리스트 바로 편입 (owner only, #172 시드 결재 폐지)."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import add_bottleneck_seed
    return {"ok": True, "added": add_bottleneck_seed(body.ticker, body.rationale, source="manual")}


@app.post("/api/bottleneck/curate")
def api_bottleneck_curate(request: Request):
    """6시 큐레이션을 지금 수동 실행 (owner only) — 웹서치 조사 → 워치리스트 자동 편입(#172).
    ⚠️ 구독 토큰 소모. BOTTLENECK_CURATION_ENABLED=False면 no-op."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from aifund import run_bottleneck_curation
    return run_bottleneck_curation()


# ── 매수 결재 (봇 판단 → 오너 승인 시 체결) ──────────────────
class BuyDecideBody(BaseModel):
    id: int
    status: str            # approved / rejected


@app.get("/api/buy-approvals")
def api_buy_approvals(request: Request, status: str = "pending"):
    """매수 결재 큐 (owner only). 기본 pending."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import get_pending_buys
    return {"items": get_pending_buys(None if status == "all" else status)}


@app.post("/api/buy-approvals/decide")
def api_buy_approvals_decide(request: Request, body: BuyDecideBody):
    """결재 승인/거부 (owner only). 승인 → 판단시점 가격으로 체결(청산은 자동이라 무관)."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import (get_pending_buy, decide_pending_buy, buy_shared_position,
                    get_open_positions_by_symbol)
    if body.status == "rejected":
        return {"ok": bool(decide_pending_buy(body.id, "rejected")), "bought": False}
    if body.status != "approved":
        raise HTTPException(400, "status는 approved/rejected")
    row = get_pending_buy(body.id)
    if not row or row["status"] != "pending":
        raise HTTPException(400, "결재 없음 또는 이미 처리됨")
    if get_open_positions_by_symbol(row["ticker"], account=row["account"]):
        decide_pending_buy(body.id, "approved")                  # 이미 보유 → 결재만 닫음
        return {"ok": True, "bought": False, "note": "이미 보유 중"}
    import risk                                                   # 결정론적 방어층 — 오너 승인도 회로차단기는 못 뚫음
    allowed, why, breaker = risk.precheck_buy(row["account"], row["code"], row["amount"])
    if not allowed:
        return {"ok": False, "bought": False, "blocked": why, "circuit_breaker": breaker}  # pending 유지
    rz = f"오너 승인 매수 ({row.get('approvers') or ''})" + (f" · {row['reason']}" if row.get("reason") else "")
    pos_id, err = buy_shared_position(row["ticker"], row["code"], row["decision_price"],
                                      row["amount"], rz, row["market"], account=row["account"])
    if err:
        raise HTTPException(400, f"체결 실패: {err}")             # pending 유지 → 재시도 가능
    if pos_id and row.get("created_at"):                          # 매수 시각 = 결재 상신 시각(판단가와 정합)
        from db import set_position_opened_at
        set_position_opened_at(pos_id, row["created_at"])
    decide_pending_buy(body.id, "approved")
    return {"ok": True, "bought": True}


@app.get("/health")
def api_health():
    """외부 모니터용 liveness/readiness — 인증 불필요. 문제 있으면 503."""
    import ops
    h = ops.health()
    return JSONResponse(h, status_code=200 if h["ok"] else 503)


@app.get("/api/ops")
def api_ops(request: Request):
    """운영 상세 (owner only) — 헬스 + 백업 상태 + 세이프모드."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    import ops
    return ops.health()


@app.post("/api/ops/backup")
def api_ops_backup(request: Request):
    """지금 DB 백업 (owner only)."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    import ops
    return ops.backup_db()


@app.get("/api/experimental")
def api_experimental(request: Request):
    """실험 계좌(Q지수) 성과 (owner only) — 메인 성적표와 분리해 백그라운드 검증."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    import benchmark
    return benchmark.experimental_summary()


@app.get("/api/risk")
def api_risk(request: Request):
    """리스크 회로차단기 상태 (owner only) — 브레이커·계좌 스냅샷·임계값."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    import risk
    return risk.snapshot()


class KillSwitchBody(BaseModel):
    on: bool


@app.post("/api/risk/kill-switch")
def api_kill_switch(request: Request, body: KillSwitchBody):
    """전역 킬스위치 토글 (owner only) — ON이면 모든 신규매수 즉시 중단(승인해도 차단)."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    import risk
    risk.set_kill_switch(body.on)
    return {"ok": True, "kill_switch": body.on}


class BuyQuestionBody(BaseModel):
    id: int
    question: str


@app.post("/api/buy-approvals/ask")
def api_buy_approvals_ask(request: Request, body: BuyQuestionBody):
    """결재 종목에 대해 질문 → 담당 봇이 한 번 더 검토해 답하고 사유에 누적 (owner only).
    ⚠️ LLM 1콜(구독 토큰). 결재 상태는 그대로 pending 유지."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    q = (body.question or "").strip()
    if not q:
        raise HTTPException(400, "질문이 비었습니다")
    from aifund import answer_approval_question
    r = answer_approval_question(body.id, q[:500])
    if not r.get("ok"):
        raise HTTPException(400, r.get("error") or "답변 실패")
    return r


@app.get("/api/macro-briefing")
def api_macro_briefing(request: Request):
    """오늘의 M 거시 브리핑 (owner only) — 결재 페이지 상단 표시용."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import get_latest_macro_briefing
    return get_latest_macro_briefing() or {}


@app.post("/api/macro-briefing/run")
def api_macro_briefing_run(request: Request):
    """브리핑 지금 수동 생성 (owner only). ⚠️ 블로그 크롤 + 구독 토큰. MACRO_BRIEFING_ENABLED=False면 no-op."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from aifund import run_macro_briefing
    return run_macro_briefing()


@app.get("/api/weekly-report")
def api_weekly_report(request: Request):
    """주간 성과 리포트 (owner only) — 매매용 정확도 지표는 관전과 분리, 오너에게만."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from db import get_latest_weekly_report
    return get_latest_weekly_report() or {}


@app.post("/api/weekly-report/run")
def api_weekly_report_run(request: Request):
    """주간 리포트 지금 생성 (owner only). LLM 0 — 순수 계산."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    from aifund import run_weekly_report
    return run_weekly_report()


@app.get("/api/_debug/state")
def api_debug_state():
    """디버그 — 서버 프로세스 내부 상태."""
    import time as _t
    import orchestrator as o
    from agents import _claude_token_exhausted, _claude_retry_after, is_claude_token_exhausted
    return {
        "now_epoch": _t.time(),
        "claude_token_exhausted": _claude_token_exhausted,
        "claude_retry_after": _claude_retry_after,
        "claude_retry_after_relative": _claude_retry_after - _t.time(),
        "is_exhausted_now": is_claude_token_exhausted(),
        "pause_requested": o._pause_requested,
        "watchlist_disabled": o._watchlist_disabled,
        "user_active": o.is_user_active(),
        "user_active_until": o._user_active_until,
        "phase": o._phase,
        "watchlist_lock_locked": o._watchlist_lock.locked(),
    }


@app.post("/api/_debug/claude-ping")
def api_debug_claude_ping(request: Request):
    """Claude 토큰 상태 확인 — 작은 prompt 호출해서 회복 여부 즉시 판단.
    owner-only. 비용 ~$0.001, 5-10초 소요. 자동 polling X (수동 호출만)."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    import time as _t
    from agents import _call_claude_cli, _clear_token_exhausted, is_claude_token_exhausted
    start = _t.time()
    try:
        result = _call_claude_cli("test", "ping back: pong", timeout=20)
        elapsed = _t.time() - start
        # 이전이 exhausted였다면 클리어
        was_exhausted = is_claude_token_exhausted()
        if was_exhausted:
            _clear_token_exhausted()
        return {
            "ok": True,
            "status": "토큰 정상 (회복됨)" if was_exhausted else "토큰 정상",
            "previously_exhausted": was_exhausted,
            "ping_response": (result or "")[:80],
            "elapsed_seconds": round(elapsed, 1),
        }
    except Exception as e:
        elapsed = _t.time() - start
        msg = str(e)[:200]
        return {
            "ok": False,
            "status": "토큰 소진 또는 오류",
            "error": msg,
            "elapsed_seconds": round(elapsed, 1),
        }


@app.get("/api/_debug/jobs")
def api_debug_jobs():
    """디버그 — 현재 스케줄러 잡 목록 + 다음 실행 시각."""
    try:
        sch = app.state.scheduler
    except AttributeError:
        return {"jobs": [], "error": "scheduler not initialized"}
    return {"jobs": [
        {"id": j.id, "next_run": j.next_run_time.isoformat() if j.next_run_time else None,
         "trigger": str(j.trigger)}
        for j in sch.get_jobs()
    ]}


@app.post("/api/watchlist/pause")
def api_watchlist_pause():
    """서브 사이클 즉시 중단 + 다음 슬롯도 스킵."""
    from orchestrator import pause_watchlist
    pause_watchlist()
    return {"ok": True, "disabled": True}


@app.post("/api/watchlist/resume")
def api_watchlist_resume():
    """서브 사이클 재가동."""
    from orchestrator import resume_watchlist
    resume_watchlist()
    return {"ok": True, "disabled": False}


@app.get("/api/watchlist/status")
def api_watchlist_status():
    from orchestrator import is_watchlist_disabled
    return {"disabled": is_watchlist_disabled()}


@app.post("/api/main/pause")
def api_main_pause():
    """메인 사이클 즉시 중단 + 6시 reset도 스킵."""
    from orchestrator import pause_main_cycle, request_pause
    pause_main_cycle()
    request_pause()  # 현재 진행 중인 봇 루프도 다음 봇 호출 직전 중단
    return {"ok": True, "disabled": True}


@app.post("/api/main/resume")
def api_main_resume():
    """메인 사이클 재가동."""
    from orchestrator import resume_main_cycle, clear_pause
    resume_main_cycle()
    clear_pause()
    return {"ok": True, "disabled": False}


@app.get("/api/main/status")
def api_main_status():
    from orchestrator import is_main_disabled
    return {"disabled": is_main_disabled()}


@app.post("/api/random-speak/on")
def api_random_speak_on():
    """봇 발언 순서 랜덤화 ON — 다음 라운드부터 매 호출 shuffle."""
    from orchestrator import enable_random_speak_order
    enable_random_speak_order()
    return {"ok": True, "random": True}


@app.post("/api/random-speak/off")
def api_random_speak_off():
    """봇 발언 순서를 AGENT_ORDER 고정 순서로."""
    from orchestrator import disable_random_speak_order
    disable_random_speak_order()
    return {"ok": True, "random": False}


@app.get("/api/random-speak/status")
def api_random_speak_status():
    from orchestrator import is_random_speak_order
    return {"random": is_random_speak_order()}


@app.get("/api/token-usage")
def api_token_usage():
    """오늘 + 최근 7일 Claude 토큰 사용량 + 세트 상태."""
    from agents import is_claude_token_exhausted
    import orchestrator as o
    import time as _t
    today = get_token_usage_today()
    recent = get_token_usage_recent(7)

    # 세트 상태 판정
    if is_claude_token_exhausted():
        set_state = "exhausted"
    elif o._phase in ("sector_discussion", "stock_analysis"):
        set_state = "main_running"
    elif o.is_watchlist_running() if hasattr(o, "is_watchlist_running") else o._watchlist_lock.locked():
        set_state = "sub_running"
    elif o._holdings_review_lock.locked():
        set_state = "post_check_running"
    elif o._recovery_polling_active:
        set_state = "polling"  # 세트 종료 후 회복 대기
    elif o._last_recovery_at > 0 and (_t.time() - o._last_recovery_at) < 3600:
        set_state = "recovered"  # 회복 감지 후 1시간 안 — 풀 시각화
    else:
        set_state = "idle"

    # 토큰 한도 추정 (사용자 calibrate 기반)
    from db import get_token_capacity
    cap = get_token_capacity()
    est_max = cap.get("estimated_max_cost_usd", 0) or 0
    cur_cost = today.get("cost_usd", 0) or 0
    # 마지막 회복 이후 사용량 = 누적 - 회복 시점 추정. 회복 시점에 0으로 리셋되는 게 정확.
    # 단순화: 누적 cost를 estimated_max에서 차감.
    # max=0이면 한도 모름 → pct=0
    pct_used = (cur_cost / est_max * 100) if est_max > 0 else 0
    pct_remaining = max(0, 100 - pct_used)

    return {
        "today": today,
        "recent": recent,
        "exhausted": is_claude_token_exhausted(),
        "set_state": set_state,
        "polling_active": o._recovery_polling_active,
        "last_recovery_at": o._last_recovery_at,
        "last_set_ended_at": o._last_set_ended_at,
        "capacity": {
            "estimated_max_cost_usd": est_max,
            "current_cost_usd": cur_cost,
            "pct_used": round(pct_used, 1),
            "pct_remaining": round(pct_remaining, 1),
            "last_calibrated_at": cap.get("last_calibrated_at"),
            "last_known_pct": cap.get("last_known_pct"),
            "last_known_cost_usd": cap.get("last_known_cost_usd"),
        },
    }


class CalibrateBody(BaseModel):
    percent_used: float  # 사용자가 Claude에서 본 사용률 (0~100)
    notes: str = ""


@app.post("/api/admin/token-capacity/calibrate")
def api_calibrate_capacity(body: CalibrateBody, request: Request):
    """사용자가 Claude에서 본 사용률(%) → 최대 한도 추정.
    예: '85% 사용 중' 알려주면 → 현재 누적 cost / 0.85 = max 추정."""
    if not is_owner(request):
        raise HTTPException(403, "owner only")
    if body.percent_used <= 0 or body.percent_used > 100:
        raise HTTPException(400, "percent_used는 0~100")
    today = get_token_usage_today()
    cur_cost = today.get("cost_usd", 0) or 0
    if cur_cost <= 0:
        raise HTTPException(400, "오늘 사용량이 아직 없어 calibrate 불가")
    from db import calibrate_token_capacity
    result = calibrate_token_capacity(body.percent_used, cur_cost, body.notes)
    return {"ok": True, **result}


# ── 후원 누적 (수동 카운터) ─────────────────────────────────
# 환산 기준 (실측 반영):
#   USD/KRW ≈ 1380 (고정)
#   Haiku 4.5: input $1/1M, output $5/1M
#   실제 사용 패턴(output 비중 높음·cache 토큰 포함)으론 평균 ~$9/1M
#   → ₩1 ≈ 80 tokens (₩50K 충전 ≈ 4M 토큰)
USD_TO_KRW = 1380
TOKENS_PER_KRW = 80


def _enrich_donations(d: dict) -> dict:
    krw = d.get("total", 0) or 0
    d["total_krw"] = krw
    d["total_usd"] = round(krw / USD_TO_KRW, 2)
    d["total_tokens"] = int(krw * TOKENS_PER_KRW)  # 참고치
    return d


@app.get("/api/donations")
def api_donations():
    """공개 — 누적 후원액 + 최근 5건 + USD/토큰 환산."""
    return _enrich_donations(get_donations_total())


class DonationIn(BaseModel):
    amount: float
    note: str | None = ""


@app.post("/api/donations")
def api_add_donation(body: DonationIn):
    """owner — 후원 항목 추가 (KRW 기준). 채팅에 시스템 메시지 + 봇 7명 감사 인사."""
    if body.amount <= 0:
        raise HTTPException(status_code=400, detail="amount must be > 0")
    add_donation(body.amount, body.note or "")

    # 백그라운드로 채팅 알림 + 봇 감사 인사 (응답은 즉시)
    threading.Thread(
        target=_run_donation_thanks,
        args=(body.amount, body.note or ""),
        daemon=True,
    ).start()

    return {"ok": True, **_enrich_donations(get_donations_total())}


def _run_donation_thanks(amount: float, note: str):
    """후원 알림 + 7봇 한마디씩 감사 인사. 각 봇 캐릭터 살린 톤."""
    from db import create_round, save_message, complete_round
    from agents import call_agent, is_claude_token_exhausted
    from orchestrator import AGENT_ORDER, _build_system
    from prompts import AGENT_PROFILES
    try:
        # 1) 시스템 알림 메시지 (별도 라운드)
        total = _enrich_donations(get_donations_total())
        amount_tokens = int(amount * TOKENS_PER_KRW)
        donor = (note.strip() or "익명의 후원자")
        note_disp = f" · {note}" if note else ""
        round_id = create_round(f"후원 — {donor}")
        save_message(round_id, "System", None,
                     f"💰 충전: ₩{int(amount):,} (~{_fmt_tokens(amount_tokens)} 토큰){note_disp}\n"
                     f"누적 충전: ₩{int(total['total_krw']):,} · {_fmt_tokens(total['total_tokens'])} 토큰")

        # 2) 봇 7명 감사 인사 — 토큰 소진 아닐 때만
        if is_claude_token_exhausted():
            save_message(round_id, "System", None, "⏸ 토큰 소진 — 봇 감사 인사는 충전 후 자동 이어집니다.")
            complete_round(round_id)
            return

        save_message(round_id, "System", None, f"🙏 {donor}님께 봇들이 한마디씩...")

        amount_str = f"₩{int(amount):,}"

        # 봇별 캐릭터 힌트 — 유머·드립·과장 허용
        char_hints = {
            "드가자": "흥분 폭주. '와 미쳤다', '담아담아!', '풀매수 사이렌!', '이게 알파다' 같은 감탄사 폭격.",
            "INTJ": "겉은 절제·논리지만 속은 흔들리는 츤데레. '리스크 관리 측면에서… 인정합니다', '비합리적이긴 한데 고맙긴 하네요'.",
            "퀀트중독자": "후원을 지표로 패러디 + 깐깐 기준 통과 인정. 'ROE 무한대 / 영업익 +∞% — 제 기준 처음으로 통과시킵니다.', '기준 봤어요? 이번엔 예외 인정.'",
            "빅픽처": "거시 비유 과장. '2008년 이후 최대 유동성', '연준 피벗급 호재', '매크로 변곡점' 같은 거시 드립.",
            "차트천재": "차트 용어 폭주. '역대급 골든크로스', 'EMA 박살 돌파', '추세 전환 확정' 같은 차트 드립.",
            "기본농부": "20년 베테랑이 동요. '제가 20년간 이런 후원 처음', '닷컴 버블 이후 최대 임팩트' 같은 노련함+감격 믹스.",
            "실적왕": "PEG·5년 비전·10배 어휘 황당 드립. 'PEG 0짜리 후원자.', '경영진 신뢰 만점.', '이건 그냥 텐배거 동반자십니다.' 같은 톤.",
        }

        for agent_name in AGENT_ORDER:
            if is_claude_token_exhausted():
                save_message(round_id, "System", None, "⏸ 도중에 토큰 소진 — 나머지 봇 인사 생략.")
                break
            system = _build_system(agent_name)
            desc = AGENT_PROFILES[agent_name].get("description", "")
            hint = char_hints.get(agent_name, "본인 캐릭터·말투 그대로")
            prompt = (
                f"방금 '{donor}'님이 {amount_str}을 후원해주셨습니다.\n\n"
                f"당신은 '{agent_name}' — {desc}\n\n"
                f"{donor}님께 **재밌게** 감사 한마디. 본인 투자 어휘를 후원에 비유해서 "
                f"드립처럼 표현하세요. 평범한 '감사합니다' 금지.\n\n"
                f"캐릭터 톤: {hint}\n\n"
                f"요구사항:\n"
                f"- 1-2문장, 100자 이내\n"
                f"- 본인 캐릭터·말버릇 폭주 (감탄사·과장·드립 적극 OK)\n"
                f"- 본인의 투자 어휘(차트·매크로·실적·PEG·EMA 등)를 후원에 비유\n"
                f"- {donor}님을 호명\n"
                f"- 따분한 격식체('감사합니다', '도움이 됩니다') 사용 자제\n"
                f"- 이모지 1-2개, 마크다운 금지\n"
                f"- 반드시 한국어"
            )
            try:
                resp = call_agent(agent_name, system, prompt)
                save_message(round_id, agent_name, None, resp)
            except Exception as e:
                logger.debug(f"감사 인사 실패 {agent_name}: {e}")

        complete_round(round_id)
    except Exception as e:
        logger.warning(f"후원 감사 인사 오류: {e}")


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000_000: return f"{n/1_000_000_000:.2f}B"
    if n >= 1_000_000:     return f"{n/1_000_000:.2f}M"
    if n >= 1_000:         return f"{n/1_000:.1f}K"
    return str(n)


@app.delete("/api/donations/{donation_id}")
def api_delete_donation(donation_id: int):
    """owner — 특정 후원 항목 삭제."""
    delete_donation(donation_id)
    return {"ok": True, **_enrich_donations(get_donations_total())}


@app.post("/api/summary/request")
def api_request_summary():
    threading.Thread(target=_generate_summary, daemon=True).start()
    return {"ok": True}


def _generate_summary():
    from db import get_recent_messages
    from agents import call_agent
    from notifier import notify
    msgs = get_recent_messages(30)
    agent_msgs = [m for m in msgs if m["agent_name"] not in ("System", "User")]
    if not agent_msgs:
        notify("📋 요약", "아직 대화가 없습니다.", priority="default", cooldown=0)
        return
    conversation = "\n".join(f"{m['agent_name']}: {m['content'][:120]}" for m in agent_msgs[-20:])
    try:
        from prompts import AGENT_PROFILES
        result = call_agent(
            "드가자",
            AGENT_PROFILES["드가자"]["system"],
            f"""다음은 AI 투자 그룹의 최근 대화입니다:\n\n{conversation}\n\n
5줄 이내로 요약:
📌 현재 섹터/종목:
💬 핵심 논점:
✅ 매수 의견:
⚠️ 우려:
🎯 포지션:
반드시 한국어."""
        )
        notify("📋 InvestChatBots 요약", result, priority="default", cooldown=0)
    except Exception as e:
        notify("📋 요약 실패", str(e)[:100], priority="low", cooldown=0)


@app.get("/api/stop-on-credit")
def api_get_stop_on_credit():
    return {"enabled": _orch._stop_on_credit}


@app.post("/api/stop-on-credit/on")
def api_stop_on_credit_on():
    _orch._stop_on_credit = True
    return {"enabled": True}


@app.post("/api/stop-on-credit/off")
def api_stop_on_credit_off():
    _orch._stop_on_credit = False
    return {"enabled": False}


@app.post("/api/cycle/reset")
def api_cycle_reset():
    """사이클 상태 강제 리셋 — 첫 섹터부터 다시 시작."""
    _orch_globals = vars(_orch)
    _orch_globals["_phase"] = "sector_discussion"
    _orch_globals["_sector_idx"] = 0
    _orch_globals["_discussion_round"] = 0
    _orch_globals["_cycle_done_at"] = 0.0
    _orch._persist_state()
    return {"ok": True, "phase": "sector_discussion"}


@app.post("/api/main-cycle/run")
def api_main_cycle_run():
    """메인 프로세스 실행 버튼 — 오늘 이미 했으면 알리고, 안 했으면 시작."""
    from datetime import datetime, timezone, timedelta
    KST = timezone(timedelta(hours=9))
    now = datetime.now(KST)

    # 주말(토·일)에는 실행 안 함
    if now.weekday() >= 5:
        return {"ok": True, "weekend": True,
                "message": "오늘은 장이 안 하는 날입니다."}

    cycle_done_at = _orch._cycle_done_at
    already_done = False
    if cycle_done_at > 0:
        done_date = datetime.fromtimestamp(cycle_done_at, tz=KST).date()
        if done_date >= now.date():
            already_done = True

    if already_done:
        return {"ok": True, "already_done": True,
                "message": f"오늘 메인 프로세스는 이미 완료됐어요. ({datetime.fromtimestamp(cycle_done_at, tz=KST).strftime('%H:%M')} 완료)"}

    # 현재 진행 중인 것 멈추고 메인 프로세스 시작
    _orch.request_pause()
    _time_module.sleep(1)
    _orch.clear_pause()
    _orch.reset_daily_cycle()

    # 루프가 안 켜져 있으면 켜기
    global _loop_running, _loop_thread
    clear_pause()
    with _loop_lock:
        if not _loop_running:
            _loop_running = True
            _loop_thread = threading.Thread(target=_conversation_loop, daemon=True)
            _loop_thread.start()

    return {"ok": True, "already_done": False,
            "message": "메인 프로세스를 시작합니다. 첫 섹터부터 분석을 시작해요."}


class LectureNote(BaseModel):
    content: str

@app.post("/api/lecture-note")
def api_add_lecture_note(body: LectureNote):
    if not body.content.strip():
        raise HTTPException(status_code=400, detail="Empty note")
    add_lecture_note(body.content.strip())
    return {"ok": True}

@app.get("/api/lecture-notes")
def api_get_lecture_notes():
    return get_active_lecture_notes()

@app.delete("/api/lecture-notes")
def api_clear_lecture_notes():
    clear_lecture_notes()
    return {"ok": True}

@app.get("/api/user/active")
def api_user_active():
    return {"active": is_user_active()}

"""메일 유통 계측(#304)의 주소 규약 — 메일 본문 링크·열람 픽셀 주소와 훅 유형 허용 목록의 단일 출처.

메일을 만드는 쪽이 이 함수로 주소를 만들고(또는 같은 모양으로 만들고), 받는 라우트(main.py의 `/r/`·`/o/`)가
같은 목록·같은 형식으로 검증한다. 표준 라이브러리만 쓴다 — 앱(db·main)을 import하지 않으므로
메일 생성 쪽에서 이 파일만 불러 쓸 수 있다.
"""
import re

SITE = "https://investchatbots.com"

# 훅 유형 = 그날 메일 머리글이 무엇을 내세웠나. 방문 출처 태그 `mail_{훅 유형}`이 된다.
# 목록 밖 값은 받는 쪽에서 버려져 `mail`로만 잡힌다. 새 유형은 여기에 추가한다(받는 쪽은 재기동해야 적용).
MAIL_HOOKS = (
    "trade_buy",    # 가상 매수 체결
    "trade_sell",   # 가상 매도·청산
    "debate",       # 봇 토론·의견 갈림
    "pnl",          # 가상 계좌 성과
    "digest",       # 내세울 사건이 없는 날의 요약
)

_DISPATCH_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def valid_dispatch_id(dispatch_id) -> bool:
    """발송 ID 형식 — 영문·숫자·`_`·`-` 1~64자. 주소 경로에 그대로 들어가고 열람 기록의 키가 된다."""
    return isinstance(dispatch_id, str) and bool(_DISPATCH_ID_RE.fullmatch(dispatch_id))


def mail_link(dispatch_id, hook: str = "", base: str = SITE) -> str:
    """메일 본문 링크 — `{base}/r/{발송 ID}?h={훅 유형}`. 허용 목록 밖 훅은 붙이지 않는다(`mail`로 잡힌다).
    발송 ID가 형식에 안 맞으면 추적 없는 `{base}/?s=mail` — 링크는 어떤 경우에도 동작해야 한다."""
    if not valid_dispatch_id(dispatch_id):
        return f"{base}/?s=mail"
    return f"{base}/r/{dispatch_id}" + (f"?h={hook}" if hook in MAIL_HOOKS else "")


def open_pixel_url(dispatch_id, base: str = SITE) -> str:
    """열람 픽셀 주소 — `{base}/o/{발송 ID}.gif`. 발송 ID가 형식에 안 맞으면 빈 문자열(픽셀을 넣지 않는다)."""
    return f"{base}/o/{dispatch_id}.gif" if valid_dispatch_id(dispatch_id) else ""

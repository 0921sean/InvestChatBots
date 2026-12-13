"""strategy_private_example.py — 커밋되는 템플릿(플레이스홀더).

실제 전략(봇 페르소나 프롬프트·지표 튜닝값)은 gitignore된 strategy_private.py에 있음.
이 파일은 (1) 구조·문서 유지 (2) strategy_private.py 없는 환경(공개 클론)에서 앱이
더미로라도 돌아가게 하는 폴백. 봇 이름/모델/색 등 비민감 구조는 유지하고 system 프롬프트만 마스킹.
"""

AGENT_PROFILES = {'드가자': {'model_provider': 'claude',
         'model_id': 'claude-haiku-4-5-20251001',
         'color': '#ef4444',
         'description': '[비공개]',
         'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 'INTJ': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#3b82f6',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '퀀트중독자': {'model_provider': 'claude',
           'model_id': 'claude-haiku-4-5-20251001',
           'color': '#8b5cf6',
           'description': '[비공개]',
           'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '역추세봇': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#f59e0b',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '차트천재': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#10b981',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '원칙주의자': {'model_provider': 'claude',
           'model_id': 'claude-haiku-4-5-20251001',
           'color': '#f97316',
           'description': '[비공개]',
           'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '기본농부': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#06b6d4',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '감독': {'model_provider': 'claude',
        'model_id': 'claude-haiku-4-5-20251001',
        'color': '#a855f7',
        'description': '[비공개]',
        'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '류': {'model_provider': 'claude',
       'model_id': 'claude-haiku-4-5-20251001',
       'color': '#f43f5e',
       'description': '[비공개]',
       'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '알렉스': {'model_provider': 'claude',
         'model_id': 'claude-haiku-4-5-20251001',
         'color': '#0ea5e9',
         'description': '[비공개]',
         'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '실적왕': {'model_provider': 'claude',
         'model_id': 'claude-haiku-4-5-20251001',
         'color': '#22d3ee',
         'description': '[비공개]',
         'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '추세질주': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#fb7185',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '테마사냥꾼': {'model_provider': 'claude',
           'model_id': 'claude-haiku-4-5-20251001',
           'color': '#f472b6',
           'description': '[비공개]',
           'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '세력추적': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#c084fc',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '바닥픽': {'model_provider': 'claude',
         'model_id': 'claude-haiku-4-5-20251001',
         'color': '#38bdf8',
         'description': '[비공개]',
         'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '칼손절': {'model_provider': 'claude',
         'model_id': 'claude-haiku-4-5-20251001',
         'color': '#94a3b8',
         'description': '[비공개]',
         'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'}}

_TRADE_DECISION = """[비공개 — 예시] 결론 형식: [결정] 매수|관망|매도 | 이유: 한 줄.{evolution_notes}"""

TRADING_PROFILES = {'추세질주': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#fb7185',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '테마사냥꾼': {'model_provider': 'claude',
           'model_id': 'claude-haiku-4-5-20251001',
           'color': '#f472b6',
           'description': '[비공개]',
           'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '세력추적': {'model_provider': 'claude',
          'model_id': 'claude-haiku-4-5-20251001',
          'color': '#c084fc',
          'description': '[비공개]',
          'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '바닥픽': {'model_provider': 'claude',
         'model_id': 'claude-haiku-4-5-20251001',
         'color': '#38bdf8',
         'description': '[비공개]',
         'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'},
 '칼손절': {'model_provider': 'claude',
         'model_id': 'claude-haiku-4-5-20251001',
         'color': '#94a3b8',
         'description': '[비공개]',
         'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'}}

# ── AI펀드 발굴 3인(P/W/S) — 실제 방법론 프레임워크는 strategy_private.py(비공개) ──
for _k, _c in (("P", "#5aa9e6"), ("W", "#c9a227"), ("S", "#e08a3c"), ("H", "#a78bfa"), ("G", "#ffd166")):
    AGENT_PROFILES[_k] = {
        'model_provider': 'claude', 'model_id': 'claude-sonnet-5', 'color': _c,
        'description': '실적/성장 게이트' if _k == "H" else '발굴',
        'system': '[비공개 전략 — 실제 프롬프트는 strategy_private.py. 이건 example 더미.]'}

# ── 지표·튜닝 파라미터 ──────────────────────────────────────
# ⚠️ 이 파일은 CI의 실제 폴백이다(CI엔 strategy_private.py가 없다).
#    따라서 값이 '동작하는 값'이어야 한다 — 무의미한 더미를 넣으면 백테스트가
#    신호를 못 내 테스트가 깨진다(2026-09-07에 실제로 깨뜨렸다).
#    그래서 전부 '동작하되 실제와 무관한' 예시값으로 둔다(#297부터 지표 기간·임계값도 포함 —
#    어느 값이 실제와 같은지 이 파일에서는 알 수 없다).
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 10, 24, 8   # 예시
RSI_PERIOD = 13                 # 예시
RSI_MOMENTUM_MIN = 52.0         # 예시
RSI_OVERHEAT = 68.0             # 예시 — 모멘텀 진입에서 '과열'로 보고 건너뛰는 선
RSI_SUPPORT_BAND = (46.0, 56.0) # 예시 — '지지 구간' 분류 범위(진입 유형 라벨용)
BB_PERIOD, BB_STD = 18, 2.2     # 예시
MOM_GC_LOOKBACK = 3             # ← 실제 튜닝값과 다름
MOM_STOP_LOOKBACK = 10          # ← 실제 튜닝값과 다름
WEIGHT_PCT = 0.10        # 예시
MAX_POSITIONS = 5        # 예시
HARD_STOP_PCT = -15.0    # 예시
FUND_STOP_PCT = -0.20    # AI펀드 T 하드 스탑로스 안전망 (예시값, 실제는 strategy_private.py)
ROUND_TRIP_BPS = 10.0    # 백테스트 왕복 거래비용(bp) 예시 — 실제는 strategy_private.py
TREND_STOP_PCT = -0.12          # ← 실제 튜닝값과 다름
TREND_BREAKOUT = 20             # ← 실제 튜닝값과 다름

# 청산 기준 수치(#285) — 실제 값은 strategy_private.py(비공개)에만 둔다.
# ⚠️ 여기에는 값을 두지 않는다: 이 이름들은 예시로 폴백하지 않는다(읽는 쪽이 strategy_private만 본다).
#    값이 없으면 그 룰은 발동하지 않고 문구는 수치 없이 일반화된다 — 예시 선에서 매도가 나가지 않게.
#   LARGECAP_EXIT_RULE = {"stop": 손절선 %, "half_at": 절반 익절선 %, "floor": 절반 익절 후 잔량 바닥선 %}   # aifund.py (진입가 대비 %)
#   DISCOVERY_DISASTER_PCT = 재해선 %(음수)                                                             # aifund.py — 강제 재검토 선
#   V1_STOP_LOSS_PCT = 자동 손절선(비율, 음수)                                                          # orchestrator.py (은퇴한 v1)

# 2차 전략 수치(#297) — 사이징·돌파 하루 상한·타이밍 지표 기준. 같은 방식이다: 실제 값은 strategy_private.py에만 두고,
# ⚠️ 여기에는 값을 두지 않는다(예시로 폴백하지 않는다). 값이 없으면 그 룰은 발동하지 않는다 — 예시 비중·예시 기준으로 대신 사지 않게.
#   DESK_SIZING = {"대형주": {"weight": 종목당 비중, "max": 동시 보유 상한}, "발굴주": {...}}   # aifund.py — 없으면 신규 매수 없음
#   Q_BREAKOUT_DAILY_CAP = 자율 돌파 진입의 하루 상한(건)                                    # aifund.py — 없으면 자율 돌파 진입 없음
#   Q_INDEX_SLOT = 지수 계좌 슬롯당 금액                                                      # aifund.py (은퇴 계좌)
#   TIMING_RULE = {"ma_short": 단기선 기간, "ma_mid": 중기선 기간, "ma_long": 장기선 기간,
#                  "slope_bars": 장기선 상승 판정 간격, "range_bars": 고저 범위 구간,
#                  "above_low": 범위 저점 대비 배수, "near_high": 범위 고점 대비 비율,
#                  "index_breakout": 지수 스윙의 돌파 구간}        # backtest.py·aifund.py — 없으면 추세 신호 없음 · 타이밍 판정은 전부 차단

# 공급망 병목 시드 — 실제 종목은 strategy_private.py(비공개). 공개/폴백은 빈 값.
US_BOTTLENECK_SEED = []

# 대형주 유니버스 — 섹터×중심주. 실제 17섹터 큐레이션은 strategy_private.py. 폴백은 공개 메가캡 일부.
LARGECAP_SECTORS = {
    "빅테크·플랫폼": ["AAPL", "MSFT", "GOOGL", "AMZN", "META"],
    "AI·반도체": ["NVDA", "AVGO", "TSM"],
    "금융": ["JPM", "V", "MA"],
}
LARGECAP_UNIVERSE = [t for _codes in LARGECAP_SECTORS.values() for t in _codes]

# 병목 자문 봇 — 실제 페르소나는 strategy_private.py. 공개/폴백은 빈 이름(비활성).
BOTTLENECK_ADVISOR_NAME = ""


# 실험 계좌 검증 수치 — 예시(중립값). 실제 값은 strategy_private.py
REVERSAL_LIVE_START = "2026-01-01"
REVERSAL_FWD_RET = 0.0
REVERSAL_FWD_SPAN = ""

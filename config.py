# ===== API 설정 =====
CMC_API_KEY = "a61c5b351d7645778430af5b99fa1a26"
BSCSCAN_API_KEY = "F3UFUK35QXFYKIDUZR282X4BKR6GY4G53I"
ARKHAM_API_KEY = "f2df1839-ca9f-46ad-ad26-33e98e0ebf04"
BINANCE_API_KEY = "4IdZoXVqD6VGqEIWeJbID4e6xk6G9HiCqfWnlYpuDa3Gkez8tw9Vqz2GJc0UBRAd"
BINANCE_SECRET_KEY = "SGmGetUVMWFcH0OsddTlD4oKseEm7VrePFSqxOFdA6CBzWLpk6tI3tTmswGiBJEK"

CRYPTORANK_API_KEY = "cf6c77b88ccb45d6d212ecdbe479134a44666008ecc1e9518629415db00a"

TELEGRAM_TOKEN = "8787856758:AAGANfOGzKcDQq4B_rtx9-wMgZgkiws2Vqo"
TELEGRAM_CHAT_ID = "6861507563"

# ===== 필터 설정 =====
TIER1_EXCHANGES = ["binance", "coinbase", "okx", "bybit"]
MAX_AGE_DAYS = 395  # 1년 1개월
MAX_TOTAL_SUPPLY = 100_000_000_000  # 100B

# ===== 시그널 임계값 =====
FUNDING_RATE_THRESHOLD = -0.0001
FUTURES_SPOT_RATIO_THRESHOLD = 5
OI_CHANGE_THRESHOLD = 0.10
LONGRATIO_THRESHOLD = 0.48
RSI_THRESHOLD = 50
ATH_DRAWDOWN_THRESHOLD = 0.40
VOLUME_DRYUP_THRESHOLD = 0.50
VOLUME_SPIKE_THRESHOLD = 2.0

# ===== 스코어 가중치 (바닥 점수용, 100점 만점) =====
SIGNAL_WEIGHTS = {
    "funding_rate":     15,
    "oi_increase":      12,
    "long_short_ratio": 12,
    "rsi_oversold":     12,
    "ath_drawdown":     12,
    "volume_dryup":     10,
    "volume_spike":     10,
}

ALERT_SCORE_THRESHOLD = 40
SCAN_INTERVAL_MINUTES = 30

# ===== 끝물 임계값 (100점 만점 기준) =====
EXHAUST_ALERT_THRESHOLD = 65   # 끝물 알림
EXHAUST_WARNING_THRESHOLD = 45  # 끝물 경고 표시

# ===== 분석 라인업 (시그널 참고 코인) =====
REFERENCE_COINS = ['RAVE', 'MYX', 'COAI', 'RIVER', 'AIA', 'ARIA', 'STO']

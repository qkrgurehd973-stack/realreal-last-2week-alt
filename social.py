"""
social.py — LunarCrush 소셜 지표 모듈
========================================
배치 방식: 1시간마다 상위 500개 코인 소셜 데이터 전체 수집 → 디스크 캐시
개별 lookup은 캐시 조회만 (API 호출 없음) → 스캔 속도에 영향 없음

주요 지표:
- galaxy_score  (0-100): LC 종합점수 (소셜+시장)
- social_volume          : 언급 수 (24h)
- social_volume_24h_chg  : 언급 변화율 (%)
- sentiment     (1-5)    : 감성 (1=매우부정, 5=매우긍정)
- social_contributors    : 고유 계정 수
"""

import requests
import json
import os
import time
import threading

LUNARCR_KEY = 'eb5c4tm8uhorcpdj0rtef6gjmoyjj0qwa90phu'
_BASE = 'https://lunarcrush.com/api4/public'
_HEADERS = {'Authorization': f'Bearer {LUNARCR_KEY}'}

_CACHE_FILE = 'cache_social.json'
_CACHE_TTL  = 3600   # 1시간

_lock  = threading.Lock()
_cache: dict = {}    # {SYMBOL_UPPER: {data: {...}, ts: float}}

# ─── 초기 로드 ──────────────────────────────────────────────────
def _load():
    global _cache
    if os.path.exists(_CACHE_FILE):
        try:
            with open(_CACHE_FILE, 'r', encoding='utf-8') as f:
                _cache = json.load(f)
        except Exception as e:
            print('[social] cache load error:', e)

def _save():
    try:
        with open(_CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(_cache, f, ensure_ascii=False)
    except Exception as e:
        print('[social] cache save error:', e)

_load()


# ─── 배치 수집 (1h 주기) ────────────────────────────────────────
def refresh_batch(limit: int = 500) -> int:
    """
    LunarCrush 상위 limit개 코인 소셜 데이터 일괄 수집.
    main.py에서 1시간마다 호출.
    Returns number of coins fetched.
    """
    try:
        r = requests.get(
            f'{_BASE}/coins/list/v2',
            headers=_HEADERS,
            params={'sort': 'galaxy_score', 'limit': limit},
            timeout=20,
        )
        if r.status_code != 200:
            print(f'[social] batch error {r.status_code}')
            return 0

        items = r.json().get('data') or []
        now = time.time()
        count = 0
        with _lock:
            for item in items:
                sym = (item.get('symbol') or '').upper()
                if not sym:
                    continue
                _cache[sym] = {
                    'ts': now,
                    'data': {
                        'galaxy_score':          item.get('galaxy_score', 0) or 0,
                        'alt_rank':              item.get('alt_rank', 9999) or 9999,
                        'social_volume':         item.get('social_volume', 0) or 0,
                        'social_volume_24h_chg': item.get('social_volume_24h_change', 0) or 0,
                        'social_dominance':      item.get('social_dominance', 0) or 0,
                        'social_contributors':   item.get('social_contributors', 0) or 0,
                        'sentiment':             item.get('sentiment', 3) or 3,
                        'social_score':          item.get('social_score', 0) or 0,
                    }
                }
                count += 1
            _save()
        print(f'[social] batch 수집 완료 — {count}개')
        return count

    except Exception as e:
        print(f'[social] batch exception: {e}')
        return 0


# ─── 단건 fallback (캐시 미스 시) ───────────────────────────────
def _fetch_single(symbol: str) -> dict:
    """캐시에 없을 때 단건 조회 (드문 케이스)"""
    sym_lc = symbol.lower()
    try:
        r = requests.get(
            f'{_BASE}/coins/{sym_lc}/v1',
            headers=_HEADERS,
            timeout=10,
        )
        if r.status_code == 200:
            d = r.json().get('data') or {}
            return {
                'galaxy_score':          d.get('galaxy_score', 0) or 0,
                'alt_rank':              d.get('alt_rank', 9999) or 9999,
                'social_volume':         d.get('social_volume', 0) or 0,
                'social_volume_24h_chg': d.get('social_volume_24h_change', 0) or 0,
                'social_dominance':      d.get('social_dominance', 0) or 0,
                'social_contributors':   d.get('social_contributors', 0) or 0,
                'sentiment':             d.get('sentiment', 3) or 3,
                'social_score':          d.get('social_score', 0) or 0,
            }
    except:
        pass
    return {}


# ─── 심볼 정규화 ─────────────────────────────────────────────────
def _normalize(symbol: str) -> str:
    """RAVEUSDT → RAVE, BTCUSDT.P → BTC"""
    sym = symbol.upper()
    for suffix in ('USDT', 'BUSD', 'PERP', '.P', '_PERP'):
        sym = sym.replace(suffix, '')
    return sym


# ─── 코인 조회 ──────────────────────────────────────────────────
def get_coin_social(symbol: str, allow_fetch: bool = True) -> dict:
    """
    심볼의 소셜 지표 반환.
    캐시에 있으면 캐시 반환, 없으면 단건 조회.
    """
    sym = _normalize(symbol)
    now = time.time()

    with _lock:
        entry = _cache.get(sym)

    if entry and (now - entry['ts']) < _CACHE_TTL:
        return entry['data']

    if allow_fetch:
        data = _fetch_single(sym)
        if data:
            with _lock:
                _cache[sym] = {'ts': now, 'data': data}
            return data

    return {}


# ─── 점수 분석 (signals.py 호출용) ─────────────────────────────
def analyze_social(symbol: str) -> dict:
    """
    소셜 지표 분석 → 점수 보정값 + 시그널 문자열 반환.

    Returns:
        social_adj    (int)  : -10 ~ +20 점 보정
        social_signals (list): 텍스트 시그널
        galaxy_score  (int)
        social_spike  (bool)
        sentiment     (float)
    """
    data = get_coin_social(symbol, allow_fetch=False)
    if not data:
        return {
            'social_adj': 0, 'social_signals': [],
            'galaxy_score': 0, 'social_spike': False, 'sentiment': 3,
        }

    galaxy    = data.get('galaxy_score', 0) or 0
    vol_chg   = data.get('social_volume_24h_chg', 0) or 0
    sentiment = data.get('sentiment', 3) or 3
    contrib   = data.get('social_contributors', 0) or 0

    adj = 0
    signals = []

    # ── 소셜 볼륨 급증 ──
    if vol_chg >= 400:
        adj += 18
        signals.append(f'🚀 소셜 폭증 +{round(vol_chg)}%')
    elif vol_chg >= 200:
        adj += 12
        signals.append(f'📢 소셜 급증 +{round(vol_chg)}%')
    elif vol_chg >= 100:
        adj += 7
        signals.append(f'📣 소셜 상승 +{round(vol_chg)}%')
    elif vol_chg <= -50:
        adj -= 5
        signals.append(f'📉 소셜 감소 {round(vol_chg)}%')

    # ── Galaxy Score ──
    if galaxy >= 75:
        adj += 6
        signals.append(f'⭐ Galaxy {galaxy}점')
    elif galaxy >= 60:
        adj += 3
    elif galaxy <= 30:
        adj -= 3

    # ── 감성 ──
    if sentiment >= 4.2:
        adj += 4
        signals.append(f'😊 긍정감성 {round(sentiment,1)}')
    elif sentiment <= 1.8:
        adj -= 5
        signals.append(f'😟 부정감성 {round(sentiment,1)}')

    # ── KOL 활성도 (고유 계정 수 많으면 다수가 언급) ──
    if contrib >= 1000:
        adj += 3
        signals.append(f'👥 {contrib:,}명 언급')
    elif contrib >= 500:
        adj += 1

    social_spike = vol_chg >= 100

    return {
        'social_adj':     max(-10, min(20, adj)),
        'social_signals': signals,
        'galaxy_score':   galaxy,
        'social_spike':   social_spike,
        'sentiment':      sentiment,
        'social_vol_chg': vol_chg,
        'social_contributors': contrib,
    }


# ─── 트렌딩 조회 (웹 대시보드용) ───────────────────────────────
def get_trending(limit: int = 20) -> list:
    """소셜볼륨 급증 상위 코인 목록 반환 (캐시 기반)"""
    with _lock:
        entries = list(_cache.items())

    now = time.time()
    valid = [
        (sym, e['data'])
        for sym, e in entries
        if (now - e['ts']) < _CACHE_TTL * 2   # 2h 이내
    ]
    # 소셜볼륨 변화율 기준 정렬
    valid.sort(key=lambda x: -(x[1].get('social_volume_24h_chg', 0) or 0))
    return [{'symbol': sym, **data} for sym, data in valid[:limit]]

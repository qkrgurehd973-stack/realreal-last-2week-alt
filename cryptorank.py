"""
CryptoRank API 모듈 — VC 티어 분류 + Tobi 전략 점수
Free tier: v1 market data, v2 detail (hasFundingRounds, ATH, FDV, createdAt)
하루 400 호출 제한 → 디스크 캐시 (24h TTL)
"""
import requests
import time
import json
import os
from config import CRYPTORANK_API_KEY

_V1 = "https://api.cryptorank.io/v1"
_V2 = "https://api.cryptorank.io/v2"
_V2_HEADERS = {"X-Api-Key": CRYPTORANK_API_KEY}

# ── 디스크 캐시 (24시간 TTL) ─────────────────────────
_DISK_CACHE_FILE = os.path.join(os.path.dirname(__file__), 'cache_cryptorank.json')
_DISK_CACHE_TTL = 86400  # 24시간
_cache = {}       # {symbol: {data, ts}}  — 메모리 미러
_id_cache = {}    # {symbol: cryptorank_id}

def _load_disk_cache():
    global _cache, _id_cache
    try:
        if os.path.exists(_DISK_CACHE_FILE):
            with open(_DISK_CACHE_FILE, 'r', encoding='utf-8') as f:
                saved = json.load(f)
            _cache = saved.get('cache', {})
            _id_cache = saved.get('id_cache', {})
            print("[CryptoRank] 디스크 캐시 로드: " + str(len(_cache)) + "개 코인")
    except:
        _cache = {}
        _id_cache = {}

def _save_disk_cache():
    try:
        with open(_DISK_CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump({'cache': _cache, 'id_cache': _id_cache}, f, ensure_ascii=False)
    except:
        pass

_load_disk_cache()

# ── VC 티어 분류 (하드코딩 — Arkham entity 크로스체크용) ──
TIER1_VCS = {
    'a16z', 'andreessen horowitz', 'paradigm', 'pantera', 'pantera capital',
    'dragonfly', 'dragonfly capital', 'coinbase ventures', 'yzi labs',
    'binance labs', 'polychain', 'polychain capital', 'sequoia',
    'lightspeed', 'lightspeed venture', 'multicoin', 'multicoin capital',
    'framework ventures', 'electric capital', 'galaxy digital',
    'hashkey capital', 'spartan group',
}
TIER2_VCS = {
    'animoca', 'animoca brands', 'okx ventures', 'dwf labs', 'wintermute',
    'wintermute ventures', 'jump crypto', 'jump trading', 'delphi digital',
    'delphi ventures', 'mechanism capital', 'iosg ventures', 'hashed',
    'fenbushi capital', 'dao5', 'cms holdings', 'amber group',
    'gsr', 'gsr markets', 'shima capital', 'maven 11', 'blockchain capital',
    'placeholder', 'placeholder ventures', 'nascent', 'variant fund',
    'coinfund', 'hack vc', '1kx', 'robot ventures',
}
TIER3_VCS = {
    'gate labs', 'huobi ventures', 'htx ventures', 'bitget',
    'kucoin ventures', 'mexc ventures', 'bybit', 'lbank labs',
    'sns holdings', 'fundamental labs', 'ngc ventures', 'du capital',
    'jdi ventures', 'waterdrip capital', 'bixin ventures',
    'everest ventures', 'ld capital', 'token bay capital',
}

# Tobi 전략 우선 섹터
PRIORITY_SECTORS = {'AI', 'DeFi', 'Prediction Markets', 'RWA', 'Gaming', 'SocialFi', 'DePin'}
PRIORITY_CATEGORIES = {65, 54, 21, 36}  # CryptoRank categoryId: AI, DeFi, etc.


def classify_vc_tier(name):
    """엔티티/펀드명 → VC 티어 (1~4)"""
    n = (name or '').lower().strip()
    if not n:
        return 4
    for vc in TIER1_VCS:
        if vc in n or n in vc:
            return 1
    for vc in TIER2_VCS:
        if vc in n or n in vc:
            return 2
    for vc in TIER3_VCS:
        if vc in n or n in vc:
            return 3
    return 4


def _v1_search(symbol):
    """v1 심볼 검색 → id + 기본 마켓 데이터
    alias_map의 cr_ticker가 있으면 그 값으로도 시도 (SPORTFUN → FUN 등)
    """
    # alias_map에 cr_ticker 있으면 함께 시도
    alt_ticker = None
    try:
        from resolver import get_alias
        alias = get_alias(symbol)
        if alias:
            alt_ticker = alias.get('cr_ticker') or None
    except Exception:
        pass

    candidates = [symbol.upper()]
    if alt_ticker and alt_ticker.upper() != symbol.upper():
        candidates.append(alt_ticker.upper())

    for sym_try in candidates:
        try:
            r = requests.get(_V1 + "/currencies",
                             params={"api_key": CRYPTORANK_API_KEY, "limit": 5, "symbols": sym_try},
                             timeout=10)
            data = r.json().get("data", [])
            # 원래 티커 또는 대체 티커로 일치 검색
            for coin in data:
                csym = coin.get("symbol", "").upper()
                if csym == sym_try or csym == symbol.upper():
                    return coin
            if data:
                return data[0]
        except Exception:
            continue
    return None


def _v2_detail(coin_id):
    """v2 상세 조회 — hasFundingRounds, ATH, FDV"""
    try:
        r = requests.get(_V2 + "/currencies/" + str(coin_id),
                         headers=_V2_HEADERS, timeout=10)
        return r.json().get("data", {})
    except:
        return {}


def _v2_list_search(symbol):
    """v2 리스트 검색 — createdAt 필드는 여기서만 제공"""
    try:
        r = requests.get(_V2 + "/currencies",
                         headers=_V2_HEADERS,
                         params={"limit": 100, "symbol": symbol.upper()},
                         timeout=10)
        data = r.json().get("data", [])
        for coin in data:
            if coin.get("symbol", "").upper() == symbol.upper():
                return coin
        return data[0] if data else None
    except:
        return None


def get_coin_intel(symbol):
    """
    CryptoRank 종합 인텔리전스 조회 (캐시)
    반환: {
        id, rank, name, category, hasFundingRounds, hasCrowdsales,
        hasTeam, hasVesting, ath_date, ath_price, ath_drop_pct,
        fdv, mcap, created_at, age_days, ...
    }
    """
    sym = symbol.upper()
    cached = _cache.get(sym)
    if cached and (time.time() - cached['ts']) < _DISK_CACHE_TTL:
        return cached['data']

    v1 = _v1_search(sym)
    if not v1:
        return None

    coin_id = v1['id']
    _id_cache[sym] = coin_id

    v2 = _v2_detail(coin_id)
    v2_list = _v2_list_search(sym)

    now = time.time()
    created_ms = (v2_list or {}).get('createdAt', 0) or v2.get('createdAt', 0) or 0
    created_ts = created_ms / 1000 if created_ms > 1e12 else created_ms
    age_days = int((now - created_ts) / 86400) if created_ts > 0 else -1

    ath = v2.get('ath', {}) or {}
    ath_drop = abs(float(ath.get('percentChange', 0) or 0))

    # v1에서 마켓 데이터
    values = v1.get('values', {}).get('USD', {})
    mcap = float(values.get('marketCap', 0) or 0)
    fdv = float(v2.get('fullyDilutedValuation', 0) or 0)

    # 바이낸스 선물 상장일 (통일 기준)
    futures_days = get_futures_listing_days(sym)
    futures_date_str = get_futures_listing_date_str(sym)

    result = {
        'id': coin_id,
        'symbol': sym,
        'name': v1.get('name', ''),
        'rank': v1.get('rank', 0) or v2.get('rank', 0),
        'category': v1.get('category', ''),
        'category_id': v2.get('categoryId', 0),
        'type': v1.get('type', ''),
        'mcap': mcap,
        'fdv': fdv,
        'fdv_mcap_ratio': round(fdv / mcap, 2) if mcap > 0 else 0,
        'price': float(values.get('price', 0) or 0),
        'pct_24h': float(values.get('percentChange24h', 0) or 0),
        'pct_7d': float(values.get('percentChange7d', 0) or 0),
        'pct_30d': float(values.get('percentChange30d', 0) or 0),
        'pct_3m': float(values.get('percentChange3m', 0) or 0),
        'volume_24h': float(values.get('volume24h', 0) or 0),
        'has_funding_rounds': v2.get('hasFundingRounds', False),
        'has_crowdsales': v2.get('hasCrowdsales', False),
        'has_team': v2.get('hasTeam', False),
        'has_vesting': v2.get('hasVesting', False),
        'has_next_unlock': v2.get('hasNextUnlock', False),
        'ath_price': float(ath.get('value', 0) or 0),
        'ath_drop_pct': round(ath_drop, 1),
        'ath_date': ath.get('date', 0),
        # 코인 상장일 (CryptoRank createdAt) — 레거시, 내부 참조용
        'coin_age_days': age_days,
        'created_at': created_ts,
        # 바이낸스 선물 상장일 (통일 기준) — age_days 는 이걸로 통일
        'age_days': futures_days,           # 선물 상장 경과일 (없으면 코인 생성일 fallback)
        'futures_listing_days': futures_days,
        'futures_listing_date': futures_date_str,
        'contracts': v2.get('contracts', []),
    }

    # 선물 상장일이 없으면 코인 생성일로 fallback
    if futures_days < 0:
        result['age_days'] = age_days

    _cache[sym] = {'data': result, 'ts': now}
    _save_disk_cache()
    return result


_investor_cache = {}   # {coin_id: {investors: [...], ts: float}}
_INVESTOR_TTL = 86400  # 24시간

def get_investors(symbol):
    """
    CryptoRank v1 펀딩라운드 투자사 목록 조회.
    Returns list of {'name': str, 'tier': int} sorted by tier.
    캐시 24시간.
    """
    sym = symbol.upper()
    coin_id = _id_cache.get(sym)
    if not coin_id:
        intel = get_coin_intel(sym)
        if not intel:
            return []
        coin_id = intel.get('id')
    if not coin_id:
        return []

    cached = _investor_cache.get(coin_id)
    if cached and (time.time() - cached['ts']) < _INVESTOR_TTL:
        return cached['investors']

    investors = []
    try:
        r = requests.get(
            _V1 + "/currencies/" + str(coin_id) + "/fundraising",
            params={"api_key": CRYPTORANK_API_KEY},
            timeout=10
        )
        if r.status_code == 200:
            rounds = r.json().get("data") or []
            seen = set()
            for rnd in rounds:
                for inv in (rnd.get("investors") or []):
                    name = (inv.get("name") or "").strip()
                    if name and name not in seen:
                        seen.add(name)
                        investors.append({
                            'name': name,
                            'tier': classify_vc_tier(name),
                        })
            investors.sort(key=lambda x: x['tier'])
    except Exception as e:
        pass

    _investor_cache[coin_id] = {'investors': investors, 'ts': time.time()}
    return investors


def get_batch_intel(symbols):
    """여러 심볼 일괄 조회 — 캐시 있는 건 스킵, 새로 조회한 건만 API 호출"""
    results = {}
    api_called = 0
    for sym in symbols:
        s = sym.upper()
        cached = _cache.get(s)
        if cached and (time.time() - cached['ts']) < _DISK_CACHE_TTL:
            results[s] = cached['data']
            continue
        intel = get_coin_intel(sym)
        if intel:
            results[s] = intel
            api_called += 1
    if api_called > 0:
        print("[CryptoRank] 배치 조회: " + str(api_called) + "건 API / " + str(len(results) - api_called) + "건 캐시")
    return results


def tobi_score(intel, arkham_smart_names=None):
    """
    Tobi 전략 점수 (100점 만점)
    - 바이낸스 신규 상장 + 소형 시총 + 상장 후 눌림 + VC 배킹
    """
    if not intel:
        return {'score': 0, 'criteria': [], 'grade': '❌'}

    score = 0
    criteria = []

    # 1. 소형 시총 (최대 25점)
    mcap = intel.get('mcap', 0)
    if 0 < mcap < 30_000_000:
        score += 25
        criteria.append({'name': '초소형 시총', 'met': True, 'pts': 25,
                         'detail': '$' + str(round(mcap / 1_000_000, 1)) + 'M'})
    elif mcap < 50_000_000:
        score += 20
        criteria.append({'name': '소형 시총', 'met': True, 'pts': 20,
                         'detail': '$' + str(round(mcap / 1_000_000, 1)) + 'M'})
    elif mcap < 100_000_000:
        score += 12
        criteria.append({'name': '중소형 시총', 'met': True, 'pts': 12,
                         'detail': '$' + str(round(mcap / 1_000_000, 1)) + 'M'})
    elif mcap < 300_000_000:
        score += 5
        criteria.append({'name': '중형 시총', 'met': False, 'pts': 5,
                         'detail': '$' + str(round(mcap / 1_000_000, 1)) + 'M'})
    else:
        criteria.append({'name': '시총 초과', 'met': False, 'pts': 0,
                         'detail': '$' + str(round(mcap / 1_000_000, 1)) + 'M (>$300M)'})

    # 2. 상장 후 눌림 = ATH 대비 하락률 (최대 25점)
    ath_drop = intel.get('ath_drop_pct', 0)
    if ath_drop >= 90:
        score += 25
        criteria.append({'name': 'ATH -90%+ 눌림', 'met': True, 'pts': 25,
                         'detail': '-' + str(round(ath_drop, 1)) + '%'})
    elif ath_drop >= 70:
        score += 20
        criteria.append({'name': 'ATH -70%+ 눌림', 'met': True, 'pts': 20,
                         'detail': '-' + str(round(ath_drop, 1)) + '%'})
    elif ath_drop >= 50:
        score += 12
        criteria.append({'name': 'ATH -50%+ 눌림', 'met': True, 'pts': 12,
                         'detail': '-' + str(round(ath_drop, 1)) + '%'})
    elif ath_drop >= 30:
        score += 5
        criteria.append({'name': 'ATH -30%+ 눌림', 'met': False, 'pts': 5,
                         'detail': '-' + str(round(ath_drop, 1)) + '%'})
    else:
        criteria.append({'name': 'ATH 눌림 부족', 'met': False, 'pts': 0,
                         'detail': '-' + str(round(ath_drop, 1)) + '%'})

    # 3. VC/펀딩 배킹 (최대 20점)
    has_funding = intel.get('has_funding_rounds', False)
    if has_funding:
        score += 12
        criteria.append({'name': 'VC 펀딩 확인', 'met': True, 'pts': 12,
                         'detail': 'hasFundingRounds=True'})
    else:
        criteria.append({'name': 'VC 펀딩 없음', 'met': False, 'pts': 0,
                         'detail': '펀딩라운드 미확인'})

    # Arkham 스마트머니 크로스체크 → VC 티어 보너스
    best_tier = 4
    vc_names = []
    if arkham_smart_names:
        for name in arkham_smart_names:
            tier = classify_vc_tier(name)
            if tier < best_tier:
                best_tier = tier
                vc_names.append(name)

    if best_tier == 1:
        score += 8
        criteria.append({'name': 'Tier1 VC 감지', 'met': True, 'pts': 8,
                         'detail': ', '.join(vc_names[:3])})
    elif best_tier == 2:
        score += 5
        criteria.append({'name': 'Tier2 VC 감지', 'met': True, 'pts': 5,
                         'detail': ', '.join(vc_names[:3])})
    elif best_tier == 3:
        score += 2
        criteria.append({'name': 'Tier3 VC 감지', 'met': True, 'pts': 2,
                         'detail': ', '.join(vc_names[:3])})

    # 4. 바이낸스 선물 신규 상장 (최대 15점) — 선물 상장일 기준 (없으면 코인 생성일 fallback)
    age = intel.get('futures_listing_days', -1)
    if age < 0:
        age = intel.get('coin_age_days', intel.get('age_days', -1))
    age_label = '선물 ' if intel.get('futures_listing_days', -1) >= 0 else '코인 '
    if 0 <= age <= 90:
        score += 15
        criteria.append({'name': age_label + '신규 상장 3개월 이내', 'met': True, 'pts': 15,
                         'detail': str(age) + '일'})
    elif 0 <= age <= 180:
        score += 10
        criteria.append({'name': age_label + '상장 6개월 이내', 'met': True, 'pts': 10,
                         'detail': str(age) + '일'})
    elif 0 <= age <= 365:
        score += 5
        criteria.append({'name': age_label + '상장 1년 이내', 'met': True, 'pts': 5,
                         'detail': str(age) + '일'})
    else:
        criteria.append({'name': age_label + '상장 기간', 'met': False, 'pts': 0,
                         'detail': str(age) + '일' if age >= 0 else '불명'})

    # 5. 우선 섹터 (최대 10점)
    cat = intel.get('category', '')
    cat_id = intel.get('category_id', 0)
    is_priority = cat_id in PRIORITY_CATEGORIES or cat in PRIORITY_SECTORS
    if is_priority:
        score += 10
        criteria.append({'name': '우선 섹터', 'met': True, 'pts': 10,
                         'detail': cat})
    else:
        criteria.append({'name': '일반 섹터', 'met': False, 'pts': 0,
                         'detail': cat or '불명'})

    # 6. FDV/시총 비율 = 잠재적 언락 리스크 (최대 5점 감점 또는 +5점)
    fdv_ratio = intel.get('fdv_mcap_ratio', 0)
    if 0 < fdv_ratio <= 2:
        score += 5
        criteria.append({'name': 'FDV 건전', 'met': True, 'pts': 5,
                         'detail': 'FDV/MC ' + str(fdv_ratio) + 'x'})
    elif fdv_ratio > 5:
        score -= 5
        criteria.append({'name': 'FDV 과다', 'met': False, 'pts': -5,
                         'detail': 'FDV/MC ' + str(fdv_ratio) + 'x (언락 리스크)'})
    elif fdv_ratio > 0:
        criteria.append({'name': 'FDV 보통', 'met': False, 'pts': 0,
                         'detail': 'FDV/MC ' + str(fdv_ratio) + 'x'})

    score = max(0, min(100, score))

    if score >= 75:
        grade = '🔥 강력'
    elif score >= 55:
        grade = '🟢 유망'
    elif score >= 35:
        grade = '🟡 관심'
    else:
        grade = '🔴 부적합'

    return {
        'score': score,
        'criteria': criteria,
        'grade': grade,
        'best_vc_tier': best_tier,
        'vc_names': vc_names,
    }


def fmt_tobi_report(symbol, intel, tobi, arkham_names=None):
    """텔레그램 Tobi 전략 리포트 포맷"""
    if not intel:
        return "❌ " + symbol + " CryptoRank 데이터 없음"

    lines = [
        "📊 <b>[" + symbol + "] Tobi 전략 분석</b>",
        "",
        tobi['grade'] + " <b>" + str(tobi['score']) + "점</b> / 100",
        "",
        "💰 시총: $" + str(round(intel['mcap'] / 1_000_000, 1)) + "M" + (" | FDV: $" + str(round(intel['fdv'] / 1_000_000, 1)) + "M" if intel.get('fdv') else ""),
        "📉 ATH 대비: -" + str(intel.get('ath_drop_pct', 0)) + "%",
        "📅 바낸선물: " + (
            intel['futures_listing_date'] + " (" + str(intel['futures_listing_days']) + "일)"
            if intel.get('futures_listing_days', -1) >= 0
            else "미상장"
        ),
        "🏷️ 섹터: " + (intel.get('category', '불명') or '불명'),
        "💼 VC 펀딩: " + ("✅" if intel.get('has_funding_rounds') else "❌"),
    ]

    if tobi.get('vc_names'):
        tier = tobi['best_vc_tier']
        lines.append("🏦 VC Tier " + str(tier) + ": " + ", ".join(tobi['vc_names'][:5]))

    if arkham_names:
        lines.append("💎 Arkham SM: " + ", ".join(arkham_names[:5]))

    lines.append("")
    lines.append("<b>체크리스트</b>")
    for c in tobi.get('criteria', []):
        icon = "✅" if c['met'] else "❌"
        pts_txt = "+" + str(c['pts']) + "p" if c['pts'] > 0 else str(c['pts']) + "p" if c['pts'] < 0 else ""
        lines.append(icon + " " + c['name'] + " — " + c['detail'] + (" (" + pts_txt + ")" if pts_txt else ""))

    fdv_ratio = intel.get('fdv_mcap_ratio', 0)
    if fdv_ratio > 5:
        lines.append("")
        lines.append("⚠️ FDV/MC " + str(fdv_ratio) + "x — 대규모 토큰 언락 리스크")
    if intel.get('has_vesting'):
        lines.append("🔒 베스팅 스케줄 존재")
    if intel.get('has_next_unlock'):
        lines.append("🔓 다음 언락 예정")

    return "\n".join(lines)


# ── 바이낸스 선물 상장일 캐시 (2-8) ─────────────────────────────────
_FAPI_ONBOARD_CACHE = {}      # {symbol: onboard_ts_ms}
_FAPI_ONBOARD_LOADED = False  # 한 번만 fetch

def _load_futures_onboard():
    """바이낸스 선물 exchangeInfo에서 onboardDate 일괄 로드 (캐시)"""
    global _FAPI_ONBOARD_CACHE, _FAPI_ONBOARD_LOADED
    if _FAPI_ONBOARD_LOADED:
        return
    # state 캐시 먼저 확인
    try:
        import state as _st
        cached = _st.get_futures_onboard_cache()
        if cached:
            _FAPI_ONBOARD_CACHE = cached
            _FAPI_ONBOARD_LOADED = True
            return
    except Exception:
        pass
    try:
        r = requests.get('https://fapi.binance.com/fapi/v1/exchangeInfo', timeout=10)
        if r.status_code != 200:
            return
        symbols = r.json().get('symbols', [])
        cache = {}
        for s in symbols:
            sym = s.get('symbol', '')
            if sym.endswith('USDT'):
                ob = s.get('onboardDate')
                if ob:
                    cache[sym.replace('USDT', '')] = int(ob)
        _FAPI_ONBOARD_CACHE = cache
        _FAPI_ONBOARD_LOADED = True
        try:
            import state as _st
            _st.set_futures_onboard_cache(cache)
        except Exception:
            pass
        print(f'[FAPI] 선물 상장일 {len(cache)}개 로드 완료')
    except Exception as e:
        print(f'[FAPI] 상장일 로드 실패: {e}')

def get_futures_listing_days(symbol: str) -> int:
    """바이낸스 선물 상장 후 경과 일수 반환. 없으면 -1"""
    _load_futures_onboard()
    sym = symbol.upper().replace('USDT', '')
    ob_ms = _FAPI_ONBOARD_CACHE.get(sym)
    if not ob_ms:
        return -1
    elapsed = int((time.time() * 1000 - ob_ms) / 86400000)
    return max(0, elapsed)

def get_futures_listing_date_str(symbol: str) -> str:
    """바이낸스 선물 상장일 문자열 반환 (YYYY-MM-DD)"""
    _load_futures_onboard()
    sym = symbol.upper().replace('USDT', '')
    ob_ms = _FAPI_ONBOARD_CACHE.get(sym)
    if not ob_ms:
        return ''
    import datetime
    dt = datetime.datetime.utcfromtimestamp(ob_ms / 1000)
    return dt.strftime('%Y-%m-%d')

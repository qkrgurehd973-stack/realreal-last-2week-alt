import requests
import time
from datetime import datetime, timezone
from config import CMC_API_KEY, MAX_AGE_DAYS, MAX_TOTAL_SUPPLY

# 캐시
_tier1_cache = {}
supply_cache = {}  # {symbol: {'circulating': N, 'total': N, 'max': N}}

BINANCE_FUTURES_URLS = [
    "https://fapi.binance.com/fapi/v1/exchangeInfo",
    "https://fapi1.binance.com/fapi/v1/exchangeInfo",
    "https://fapi2.binance.com/fapi/v1/exchangeInfo",
]
BINANCE_SPOT_URLS = [
    "https://api.binance.com/api/v3/exchangeInfo",
    "https://api1.binance.com/api/v3/exchangeInfo",
    "https://api2.binance.com/api/v3/exchangeInfo",
    "https://api3.binance.com/api/v3/exchangeInfo",
]
_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Accept': 'application/json',
}

def get_binance_futures_symbols():
    """바이낸스 선물 심볼 — 실패 시 Bybit 선물로 폴백"""
    now = datetime.now(timezone.utc)
    for url in BINANCE_FUTURES_URLS:
        try:
            r = requests.get(url, headers=_HEADERS, timeout=15)
            data = r.json()
            if 'symbols' not in data:
                print("  선물 응답 오류: " + str(data.get('msg', data))[:80])
                continue
            symbols = {}
            for s in data['symbols']:
                if s['quoteAsset'] == 'USDT' and s['status'] == 'TRADING' and s['contractType'] == 'PERPETUAL':
                    coin = s['baseAsset']
                    onboard_ms = s.get('onboardDate', 0)
                    onboard_dt = datetime.fromtimestamp(onboard_ms / 1000, tz=timezone.utc)
                    age_days = (now - onboard_dt).days
                    symbols[coin] = age_days
            print("  바이낸스 선물: " + str(len(symbols)) + "개 (" + url.split('/')[2] + ")")
            return symbols
        except Exception as e:
            print("  선물 시도 실패 (" + url.split('/')[2] + "): " + str(e))

    # ── Bybit 폴백 (Binance IP 차단 시) ──
    print("  → Bybit 선물로 폴백...")
    return _get_bybit_futures_symbols()

def _get_bybit_futures_symbols():
    """Bybit 선물 심볼 (Binance 지역차단 시 폴백)"""
    now = datetime.now(timezone.utc)
    try:
        url = "https://api.bybit.com/v5/market/instruments-info?category=linear&limit=1000"
        r = requests.get(url, headers=_HEADERS, timeout=15)
        items = r.json().get('result', {}).get('list', [])
        symbols = {}
        for s in items:
            if s.get('quoteCoin') == 'USDT' and s.get('status') == 'Trading' and s.get('contractType') == 'LinearPerpetual':
                coin = s.get('baseCoin', '')
                if not coin:
                    continue
                launch_ts = int(s.get('launchTime', '0')) / 1000
                if launch_ts > 0:
                    launch_dt = datetime.fromtimestamp(launch_ts, tz=timezone.utc)
                    age_days = (now - launch_dt).days
                else:
                    age_days = 0
                symbols[coin] = age_days
        print("  Bybit 선물 (폴백): " + str(len(symbols)) + "개")
        return symbols
    except Exception as e:
        print("  Bybit 선물 오류: " + str(e))
        return {}

def get_binance_spot_symbols():
    """바이낸스 현물 심볼 — 실패 시 빈 셋 반환 (Bybit엔 현물 미포함으로 필터 완화)"""
    for url in BINANCE_SPOT_URLS:
        try:
            r = requests.get(url, headers=_HEADERS, timeout=15)
            data = r.json()
            if 'symbols' not in data:
                print("  현물 응답 오류: " + str(data.get('msg', data))[:80])
                continue
            symbols = set()
            for s in data['symbols']:
                if s['quoteAsset'] == 'USDT' and s['status'] == 'TRADING':
                    symbols.add(s['baseAsset'])
            print("  바이낸스 현물: " + str(len(symbols)) + "개 (" + url.split('/')[2] + ")")
            return symbols
        except Exception as e:
            print("  현물 시도 실패 (" + url.split('/')[2] + "): " + str(e))
    print("  바이낸스 현물 차단 → 현물 필터 스킵")
    return None  # None = 차단됨을 표시 (빈 셋과 구분)

def get_upbit_symbols():
    try:
        url = "https://api.upbit.com/v1/market/all"
        r = requests.get(url, timeout=10)
        symbols = set()
        for item in r.json():
            coin = item['market'].split('-')[-1]
            symbols.add(coin)
        print("  업비트: " + str(len(symbols)) + "개")
        return symbols
    except Exception as e:
        print("업비트 오류: " + str(e))
        return set()

def get_bithumb_symbols():
    try:
        url = "https://api.bithumb.com/public/ticker/ALL_KRW"
        r = requests.get(url, timeout=10)
        data = r.json().get('data', {})
        symbols = set(k.upper() for k in data.keys() if k != 'date')
        print("  빗썸: " + str(len(symbols)) + "개")
        return symbols
    except Exception as e:
        print("  빗썸 오류: " + str(e))
        return set()

def get_coinbase_symbols():
    try:
        url = "https://api.exchange.coinbase.com/products"
        r = requests.get(url, timeout=10)
        symbols = set()
        for s in r.json():
            if isinstance(s, dict) and s.get('quote_currency') == 'USDT':
                symbols.add(s.get('base_currency', ''))
            elif isinstance(s, dict) and s.get('quote_currency') == 'USD':
                symbols.add(s.get('base_currency', ''))
        return symbols
    except:
        return set()

def get_okx_symbols():
    try:
        url = "https://www.okx.com/api/v5/public/instruments?instType=SPOT"
        r = requests.get(url, timeout=10)
        symbols = set()
        for s in r.json().get('data', []):
            if s.get('quoteCcy') in ('USDT', 'USDC'):
                symbols.add(s.get('baseCcy', ''))
        return symbols
    except:
        return set()

def get_bybit_symbols():
    try:
        url = "https://api.bybit.com/v5/market/instruments-info?category=spot"
        r = requests.get(url, timeout=10)
        symbols = set()
        for s in r.json().get('result', {}).get('list', []):
            if s.get('quoteCoin') == 'USDT':
                symbols.add(s.get('baseCoin', ''))
        return symbols
    except:
        return set()

def load_tier1_cache():
    global _tier1_cache
    print("  1티어 거래소 목록 가져오는 중...")
    _tier1_cache = {
        'coinbase': get_coinbase_symbols(),
        'okx':      get_okx_symbols(),
        'bybit':    get_bybit_symbols(),
    }
    print("  코인베이스: " + str(len(_tier1_cache['coinbase'])) + "개")
    print("  OKX: " + str(len(_tier1_cache['okx'])) + "개")
    print("  바이빗: " + str(len(_tier1_cache['bybit'])) + "개")

def count_tier1_exchanges(symbol):
    count = 0
    for ex, symbols in _tier1_cache.items():
        if symbol in symbols:
            count += 1
    return count

def get_cmc_data(symbols):
    try:
        headers = {'X-CMC_PRO_API_KEY': CMC_API_KEY}
        url = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest"
        params = {
            'limit': 5000,
            'convert': 'USD',
            'aux': 'date_added,total_supply,max_supply,circulating_supply'
        }
        r = requests.get(url, headers=headers, params=params, timeout=30)
        data = r.json()

        cmc_map = {}
        for coin in data.get('data', []):
            sym = coin['symbol'].upper()
            if sym in symbols:
                max_s  = coin.get('max_supply') or 0
                total_s = coin.get('total_supply') or 0
                circ_s  = coin.get('circulating_supply') or 0
                supply = max_s or total_s or circ_s or 0
                cmc_map[sym] = {
                    'name':    coin.get('name', ''),
                    'supply':  supply
                }
                supply_cache[sym] = {
                    'circulating': circ_s,
                    'total': total_s,
                    'max': max_s,
                }
                circ_m = round(circ_s / 1_000_000) if circ_s else 0
                print("  CMC [" + sym + "] 유통: " + str(circ_m) + "M | 총: " + str(int(supply/1_000_000_000 if supply else 0)) + "B")
        print("  CMC 매칭: " + str(len(cmc_map)) + "개")
        return cmc_map
    except Exception as e:
        print("CMC 오류: " + str(e))
        return {}

def is_within_age_limit(date_added_str):
    if not date_added_str:
        return True
    try:
        dt = datetime.fromisoformat(date_added_str.replace('Z', '+00:00'))
        now = datetime.now(timezone.utc)
        age_days = (now - dt).days
        return age_days <= MAX_AGE_DAYS
    except:
        return True

def filter_coins():
    import blacklist as bl_mod
    print("\n[1단계] 거래소 목록 수집")
    futures = get_binance_futures_symbols()  # {coin: age_days}
    spot    = get_binance_spot_symbols()
    upbit   = get_upbit_symbols()
    bithumb = get_bithumb_symbols()
    load_tier1_cache()

    blacklisted = set(bl_mod.get_list()['blacklist'])
    whitelisted = set(bl_mod.get_list()['whitelist'])
    skip = {'BTC', 'ETH', 'BNB', 'USDC', 'USDT', 'BUSD', 'FDUSD',
            'MYX', 'RAVE', 'SIREN', 'COAI', 'RIVER', 'AIA'}  # 분석 라인업 코인
    skip |= blacklisted  # 블랙리스트 = 필터에서 스킵
    if blacklisted:
        print('  🚫 블랙리스트 제외: ' + ', '.join(sorted(blacklisted)))

    # 1차 필터: 바이낸스 퓨처 상장일 기준 2년 이내 + 숫자 시작 코인 제거
    print("\n[2단계] 바이낸스 퓨처 상장일 필터 (2년 이내)")
    age_filtered = []
    for coin, age_days in futures.items():
        if coin in skip:
            continue
        if coin[0].isdigit():  # 1000BONK, 1000000BOB 등 제거
            continue
        if age_days > MAX_AGE_DAYS:
            continue
        age_filtered.append(coin)
    print("상장일 필터 후: " + str(len(age_filtered)) + "개")

    # 2차 필터: 현물 미상장 + 업비트/빗썸 미상장
    print("\n[3단계] 현물/업비트/빗썸 필터")
    binance_blocked = (spot is None)  # None = Binance 지역차단
    if binance_blocked:
        print("  바이낸스 현물 차단됨 → 업비트/빗썸 필터만 적용")

    candidates = []
    for coin in age_filtered:
        if not binance_blocked and coin in spot:
            continue
        if coin in upbit:
            continue
        if coin in bithumb:
            continue
        candidates.append(coin)
    print("현물/업비트/빗썸 미상장: " + str(len(candidates)) + "개")

    # 결과 없으면 현물 조건 완화
    if len(candidates) < 5 and not binance_blocked:
        print("-> 현물 조건 완화 (업비트/빗썸 미상장만 유지)")
        candidates = []
        for coin in age_filtered:
            if coin in upbit:
                continue
            if coin in bithumb:
                continue
            candidates.append(coin)
        print("완화 후: " + str(len(candidates)) + "개")

    # 3차 필터: 1티어 거래소
    print("\n[4단계] 1티어 거래소 필터")
    candidates2 = []
    for coin in candidates:
        count = count_tier1_exchanges(coin)
        if count <= 2:
            candidates2.append(coin)
        else:
            print("  " + coin + " - 1티어 " + str(count) + "개 제거")
    print("1티어 필터 후: " + str(len(candidates2)) + "개")

    # 4차 필터: CMC 총발행량 50B 이하
    print("\n[5단계] CMC 총발행량 필터 (50B 이하)")
    cmc_data = get_cmc_data(set(candidates2))
    final = []
    for coin in candidates2:
        if coin in cmc_data:
            supply = cmc_data[coin]['supply']
            if supply and supply > MAX_TOTAL_SUPPLY:
                print("  " + coin + " - 발행량 초과 (" + str(int(supply/1_000_000_000)) + "B) 제거")
                continue
        final.append(coin)

    # 화이트리스트: 필터 결과 무관하게 강제 포함 (바이낸스 선물 상장 확인)
    if whitelisted:
        for coin in whitelisted:
            if coin not in final and coin in futures:
                final.append(coin)
                print('  ✅ 화이트리스트 강제 포함: ' + coin)
            elif coin not in futures:
                print('  ⚠️ 화이트리스트 [' + coin + '] 바이낸스 선물 미상장 — 스킵')

    print("\n최종 후보: " + str(len(final)) + "개")
    print(final)
    return final

if __name__ == "__main__":
    filter_coins()

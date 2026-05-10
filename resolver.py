"""
유니버셜 심볼 리졸버 — Binance Futures 티커 → contract/CG/CMC 매핑
alias_map.json에 영구 저장, 한번 찾으면 재조회 없음

우선순위:
  1. alias_map.json (로컬 캐시)
  2. CoinGecko /search (API Key 불필요)
  3. CMC /cryptocurrency/info (API Key 필요)
  4. 수동 alias 명령어 (/alias)
"""
import requests
import json
import os
import time

from config import CMC_API_KEY

_ALIAS_FILE = os.path.join(os.path.dirname(__file__), 'alias_map.json')
_alias_map = {}   # {BINANCE_TICKER: {cg_id, cmc_slug, contract, chain_id, name, arkham_name}}

_SESSION = requests.Session()
_SESSION.headers.update({'Accept': 'application/json',
                          'User-Agent': 'Mozilla/5.0'})

CHAIN_SLUG_MAP = {
    'binance-smart-chain': '56', 'bsc': '56',
    'ethereum': '1', 'eth': '1',
    'arbitrum-one': '42161', 'arbitrum': '42161',
    'base': '8453',
    'solana': 'solana',
    'polygon-pos': '137', 'polygon': '137',
    'optimistic-ethereum': '10', 'optimism': '10',
    'avalanche': '43114',
}

# ── 초기 로드 ──────────────────────────────────────────
def _load():
    global _alias_map
    try:
        if os.path.exists(_ALIAS_FILE):
            with open(_ALIAS_FILE, 'r', encoding='utf-8') as f:
                _alias_map = json.load(f)
            print("[Resolver] alias_map 로드: " + str(len(_alias_map)) + "개")
    except:
        _alias_map = {}

def _save():
    try:
        with open(_ALIAS_FILE, 'w', encoding='utf-8') as f:
            json.dump(_alias_map, f, ensure_ascii=False, indent=2)
    except:
        pass

_load()


# ── 심볼 → 검색 쿼리 variants 생성 ────────────────────
# 예: SPORTFUN → ['sportfun', 'sport.fun', 'sport fun']
#     SOMAI    → ['somai', 'som.ai', 'som ai']
_DOT_ENDINGS = [
    'fun', 'ai', 'io', 'fi', 'xyz', 'gg', 'app', 'pro', 'net', 'org',
    'club', 'dao', 'dex', 'nft', 'inu', 'cat', 'dog', 'meme', 'pepe',
    'world', 'labs', 'protocol', 'finance', 'chain', 'swap', 'farm',
    'sol', 'eth', 'btc', 'bnb', 'base', 'sui', 'apt', 'near',
]

def _gen_variants(ticker: str) -> list:
    """
    Binance ticker → CoinGecko 검색 쿼리 후보 목록.
    USDT/PERP 제거 후 dot 삽입 패턴 생성.
    """
    raw = ticker.upper()
    for sfx in ('USDT', 'BUSD', 'PERP', '.P', '_PERP'):
        raw = raw.replace(sfx, '')
    raw_lc = raw.lower()

    variants = [raw_lc]   # 기본: 소문자 그대로

    # 알려진 접미사 기반 dot 삽입
    for ending in _DOT_ENDINGS:
        if raw_lc.endswith(ending) and len(raw_lc) > len(ending) + 1:
            prefix = raw_lc[:-len(ending)]
            dot_ver   = prefix + '.' + ending    # sport.fun
            space_ver = prefix + ' ' + ending    # sport fun
            if dot_ver   not in variants: variants.append(dot_ver)
            if space_ver not in variants: variants.append(space_ver)
            break  # 첫 매칭만

    # 추가: 중간 dot 자동 탐색 (4글자 이상 prefix, 2-4글자 suffix)
    for split in range(3, len(raw_lc) - 1):
        candidate = raw_lc[:split] + '.' + raw_lc[split:]
        if candidate not in variants:
            variants.append(candidate)
        if len(variants) >= 8:
            break

    return variants


# ── CoinGecko 검색 ─────────────────────────────────────
def _cg_search(query):
    """
    CoinGecko search → {cg_id, name, symbol, contract, chain_id}
    variants를 순서대로 시도하여 첫 성공 결과 반환.
    """
    variants = _gen_variants(query)
    q_upper  = query.upper().replace('USDT', '').replace('PERP', '')

    for variant in variants:
        try:
            r = _SESSION.get("https://api.coingecko.com/api/v3/search",
                             params={"query": variant}, timeout=10)
            if r.status_code != 200:
                continue
            coins = r.json().get('coins', [])
            if not coins:
                continue

            # 심볼 정확히 일치하는 것 우선
            match = None
            for c in coins[:10]:
                csym = c.get('symbol', '').upper()
                if csym == q_upper:
                    match = c
                    break
            # 이름이 variant와 유사한 것 차선
            if not match:
                for c in coins[:5]:
                    cname = c.get('name', '').lower().replace(' ', '').replace('.', '')
                    if cname == query.lower().replace('usdt',''):
                        match = c
                        break
            if not match:
                match = coins[0]

            cg_id = match['id']
            result = _cg_detail(cg_id)
            if result:
                return result
        except:
            continue
        time.sleep(0.3)  # rate limit 여유

    return None


def _cg_detail(cg_id):
    """CoinGecko coin detail → contract, chain_id 추출"""
    try:
        r = _SESSION.get(
            "https://api.coingecko.com/api/v3/coins/" + cg_id,
            params={"localization": "false", "tickers": "false",
                    "market_data": "false", "community_data": "false"},
            timeout=12
        )
        if r.status_code != 200:
            return None
        data = r.json()
        name = data.get('name', '')
        symbol = data.get('symbol', '').upper()

        # contract 추출 (BNB Chain 우선)
        platforms = data.get('platforms', {})
        contract = None
        chain_id = None
        for platform, addr in platforms.items():
            if not addr:
                continue
            cid = CHAIN_SLUG_MAP.get(platform.lower())
            if cid == '56':           # BNB Chain 최우선
                contract = addr
                chain_id = '56'
                break
            if cid and not chain_id:
                contract = addr
                chain_id = cid

        return {
            'cg_id': cg_id,
            'name': name,
            'symbol': symbol,
            'contract': contract,
            'chain_id': chain_id,
        }
    except:
        return None


# ── CMC 검색 ───────────────────────────────────────────
def _cmc_search(symbol):
    """CMC info API → contract, chain_id"""
    try:
        headers = {'X-CMC_PRO_API_KEY': CMC_API_KEY}
        r = _SESSION.get(
            "https://pro-api.coinmarketcap.com/v2/cryptocurrency/info",
            params={"symbol": symbol}, headers=headers, timeout=10
        )
        data = r.json().get('data', {})
        if not data:
            return None
        coin_data = list(data.values())[0]
        if isinstance(coin_data, list):
            coin_data = coin_data[0]

        name = coin_data.get('name', '')
        slug = coin_data.get('slug', '')

        platforms = coin_data.get('contract_address', [])
        contract = None
        chain_id = None
        for p in platforms:
            plat = p.get('platform', {}) or {}
            pname = ((plat.get('coin', {}) or {}).get('slug', '')
                     or plat.get('name', '') or plat.get('slug', '')).lower()
            cid = CHAIN_SLUG_MAP.get(pname) or CHAIN_SLUG_MAP.get(pname.replace(' ', '-'))
            addr = p.get('contract_address', '')
            if cid == '56':
                contract = addr
                chain_id = '56'
                break
            if cid and not chain_id:
                contract = addr
                chain_id = cid

        return {
            'cmc_slug': slug,
            'name': name,
            'symbol': symbol.upper(),
            'contract': contract,
            'chain_id': chain_id,
        }
    except:
        return None


# ── 메인 리졸버 ────────────────────────────────────────
def resolve(binance_ticker, force=False):
    """
    Binance Futures 티커 → 유니버셜 정보 딕셔너리
    반환: {symbol, name, cg_id, cmc_slug, contract, chain_id} 또는 None

    force=True: 캐시 무시하고 재조회
    """
    key = binance_ticker.upper().strip()

    if not force and key in _alias_map:
        return _alias_map[key]

    print("[Resolver] 조회 중: " + key)
    result = {'symbol': key, 'name': '', 'cg_id': '', 'cmc_slug': '',
              'contract': None, 'chain_id': None}

    # 1차: CoinGecko (API Key 불필요)
    cg = _cg_search(key)
    if cg:
        result['cg_id']    = cg.get('cg_id', '')
        result['name']     = cg.get('name', '')
        result['contract'] = cg.get('contract')
        result['chain_id'] = cg.get('chain_id')
        print("  [CG] " + result['name'] + " | contract: " + str(result['contract']))

    # 2차: CMC (contract 없거나 보완용)
    if not result['contract'] or not result['name']:
        time.sleep(0.3)
        cmc = _cmc_search(key)
        if cmc:
            if not result['name']:
                result['name'] = cmc.get('name', '')
            result['cmc_slug'] = cmc.get('cmc_slug', '')
            if not result['contract'] and cmc.get('contract'):
                result['contract'] = cmc['contract']
                result['chain_id'] = cmc['chain_id']
            print("  [CMC] " + result['name'] + " slug=" + result['cmc_slug'])

    if not result['name']:
        print("  [Resolver] 찾지 못함: " + key)
        return None

    _alias_map[key] = result
    _save()
    return result


def resolve_bulk(symbols):
    """여러 심볼 일괄 해석 — 캐시 있는 건 API 없이"""
    results = {}
    for sym in symbols:
        r = resolve(sym)
        if r:
            results[sym.upper()] = r
    return results


def set_alias(binance_ticker, **kwargs):
    """
    수동 alias 등록 (/alias 명령어용)
    kwargs: cg_id, cmc_slug, contract, chain_id, name 중 하나 이상
    """
    key = binance_ticker.upper().strip()
    if key not in _alias_map:
        _alias_map[key] = {'symbol': key, 'name': '', 'cg_id': '',
                           'cmc_slug': '', 'contract': None, 'chain_id': None}
    _alias_map[key].update(kwargs)
    _save()
    return _alias_map[key]


def get_alias(binance_ticker):
    return _alias_map.get(binance_ticker.upper().strip())


def get_contract(binance_ticker):
    """contract + chain_id 빠른 조회"""
    r = resolve(binance_ticker)
    if not r:
        return None, None
    return r.get('contract'), r.get('chain_id')

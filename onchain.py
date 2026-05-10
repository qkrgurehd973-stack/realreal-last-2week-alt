import requests
import time
import json
import os
from collections import defaultdict
from config import CMC_API_KEY, BSCSCAN_API_KEY, ARKHAM_API_KEY

CHAIN_MAP = {
    'binance-smart-chain': '56',
    'bsc':                 '56',
    'bnb':                 '56',
    'ethereum':            '1',
    'eth':                 '1',
    'arbitrum-one':        '42161',
    'arbitrum':            '42161',
    'base':                '8453',
    'solana':              'solana',
    'sol':                 'solana',
    'polygon':             '137',
    'matic':               '137',
    'optimism':            '10',
    'avalanche':           '43114',
    'avalanche-c-chain':   '43114',
    'avax':                '43114',
    'tron':                'tron',
    'fantom':              '250',
    'sui':                 'sui',
    'aptos':               'aptos',
    'ton':                 'ton',
    'near':                'near',
}

EXPLORER_MAP = {
    '56':    'https://api.bscscan.com/api',
    '1':     'https://api.etherscan.io/api',
    '42161': 'https://api.arbiscan.io/api',
    '8453':  'https://api.basescan.org/api',
}

EXCHANGE_WALLETS = {
    '0x3f5ce5fbfe3e9af3971dd833d26ba9b5c936f0be': 'Binance',
    '0xd551234ae421e3bcba99a0da6d736074f22192ff': 'Binance',
    '0x564286362092d8e7936f0549571a803b203aaced': 'Binance',
    '0x0681d8db095565fe8a346fa0277bffde9c0edbbf': 'Binance',
    '0xfe9e8709d3215310075d67e3ed32a380ccf451c8': 'Binance',
    '0x4e9ce36e442e55ecd9025b9a6e0d88485d628a67': 'Binance',
    '0xbe0eb53f46cd790cd13851d5eff43d12404d33e8': 'Binance',
    '0xf977814e90da44bfa03b6295a0616a897441acec': 'Binance',
    '0x001866ae5b3de6caa5a51543fd9fb64f524f5478': 'Binance',
    '0xab5c66752a9e8167967685f1450532fb96d5d24f': 'OKX',
    '0x6cc5f688a315f3dc28a7781717a9a798a59fda7b': 'OKX',
    '0xa7efae728d2936e78bda97dc267687568dd593f3': 'Bybit',
    '0xf89d7b9c864f589bbf53a82105107622b35eaa40': 'Bybit',
    '0x8894e0a0c962cb723c1976a4421c95949be2d4e3': 'Binance',
    '0x2b5634c42055806a59e9107ed44d43c426e58258': 'KuCoin',
    '0xe79eef9b9388a4ff70ed7ec5bccd5b928ebb8bd1': 'Bitget',
}

# 체인 ID → 표시명
CHAIN_DISPLAY = {
    '56': 'BNB', '1': 'ETH', '42161': 'ARB',
    '8453': 'BASE', 'solana': 'SOL', '137': 'POL',
    '10': 'OP', '43114': 'AVAX', '250': 'FTM',
    'tron': 'TRX', 'sui': 'SUI', 'aptos': 'APT',
    'ton': 'TON', 'near': 'NEAR',
}

# CMC 태그 → 섹터 (우선순위 순)
SECTOR_PRIORITY = [
    ('ai', 'AI'), ('artificial-intelligence', 'AI'), ('ai-big-data', 'AI'),
    ('large-language-models', 'AI'), ('ai-agents', 'AI'),
    ('memes', '밈'), ('meme-token', '밈'),
    ('real-world-assets', 'RWA'), ('rwa', 'RWA'),
    ('restaking', '리스테이킹'),
    ('decentralized-exchange', 'DEX'), ('dex', 'DEX'),
    ('decentralized-finance-defi', 'DeFi'), ('defi', 'DeFi'),
    ('gaming', '게임'), ('play-to-earn', 'P2E'), ('move-to-earn', 'Move2Earn'),
    ('metaverse', '메타버스'),
    ('nonfungible-tokens', 'NFT'), ('nft', 'NFT'),
    ('socialfi', 'SocialFi'),
    ('layer-2', 'L2'), ('layer-1', 'L1'),
    ('oracle', '오라클'),
    ('privacy', '프라이버시'),
    ('storage', '스토리지'),
    ('modular-blockchain', '모듈형'),
    ('infrastructure', '인프라'),
]

_contract_cache = {}
_meta_cache = {}   # {symbol: {'chain': str, 'sector': str}}
_mcap_cache = {}   # {symbol: float(USD)}
_onchain_cache = {}  # {symbol: {'result': dict, 'ts': float}}
_ONCHAIN_CACHE_TTL = 1800  # 30분

# ── Arkham 홀더 디스크 캐시 (24시간 TTL) ──
_HOLDER_CACHE_FILE = os.path.join(os.path.dirname(__file__), 'cache_holders.json')
_HOLDER_CACHE_TTL = 86400  # 24시간
_holder_disk_cache = {}  # {symbol: {'data': dict, 'ts': float}}

def _load_holder_cache():
    global _holder_disk_cache
    try:
        if os.path.exists(_HOLDER_CACHE_FILE):
            with open(_HOLDER_CACHE_FILE, 'r', encoding='utf-8') as f:
                _holder_disk_cache = json.load(f)
            print("[Arkham] 홀더 디스크 캐시 로드: " + str(len(_holder_disk_cache)) + "개 코인")
    except:
        _holder_disk_cache = {}

def _save_holder_cache():
    try:
        with open(_HOLDER_CACHE_FILE, 'w', encoding='utf-8') as f:
            json.dump(_holder_disk_cache, f, ensure_ascii=False)
    except:
        pass

def get_cached_holders(symbol):
    s = symbol.upper()
    cached = _holder_disk_cache.get(s)
    if cached and (time.time() - cached['ts']) < _HOLDER_CACHE_TTL:
        return cached['data']
    return None

def save_holders_to_cache(symbol, holder_data):
    s = symbol.upper()
    _holder_disk_cache[s] = {'data': holder_data, 'ts': time.time()}
    _save_holder_cache()

_load_holder_cache()

def get_market_cap(symbol):
    """CMC에서 시총 조회 (캐시)"""
    if symbol in _mcap_cache:
        return _mcap_cache[symbol]
    try:
        headers = {'X-CMC_PRO_API_KEY': CMC_API_KEY}
        url = "https://pro-api.coinmarketcap.com/v1/cryptocurrency/quotes/latest?symbol=" + symbol + "&convert=USD"
        r = requests.get(url, headers=headers, timeout=10)
        data = r.json().get('data', {})
        if not data:
            _mcap_cache[symbol] = 0
            return 0
        coin = list(data.values())[0]
        if isinstance(coin, list):
            coin = coin[0]
        mcap = float((coin.get('quote', {}).get('USD', {}).get('market_cap', 0)) or 0)
        _mcap_cache[symbol] = mcap
        return mcap
    except:
        _mcap_cache[symbol] = 0
        return 0

def _dynamic_thresholds(mcap):
    """시총 기반 동적 임계값 — 소형알트에서도 정상 작동하도록"""
    if mcap <= 0:
        mcap = 5_000_000  # 시총 불명 시 $5M 가정
    if mcap < 5_000_000:
        return {'min_usd': 1000, 'net_strong': 50_000, 'net_mid': 15_000, 'net_weak': 3_000,
                'sm_strong': 20_000, 'sm_mid': 5_000, 'otc_usd': 10_000, 'lg_tx': 20_000}
    elif mcap < 20_000_000:
        return {'min_usd': 3000, 'net_strong': 150_000, 'net_mid': 40_000, 'net_weak': 8_000,
                'sm_strong': 50_000, 'sm_mid': 15_000, 'otc_usd': 30_000, 'lg_tx': 50_000}
    elif mcap < 100_000_000:
        return {'min_usd': 10000, 'net_strong': 400_000, 'net_mid': 100_000, 'net_weak': 20_000,
                'sm_strong': 80_000, 'sm_mid': 25_000, 'otc_usd': 50_000, 'lg_tx': 80_000}
    else:
        return {'min_usd': 30000, 'net_strong': 500_000, 'net_mid': 100_000, 'net_weak': 30_000,
                'sm_strong': 100_000, 'sm_mid': 30_000, 'otc_usd': 100_000, 'lg_tx': 100_000}

def _extract_sector(tags):
    tags_lower = [t.lower() for t in (tags or [])]
    for key, label in SECTOR_PRIORITY:
        if any(key in t for t in tags_lower):
            return label
    return ''

def get_contract_info(symbol):
    if symbol in _contract_cache:
        return _contract_cache[symbol]
    try:
        headers = {'X-CMC_PRO_API_KEY': CMC_API_KEY}
        url = "https://pro-api.coinmarketcap.com/v2/cryptocurrency/info?symbol=" + symbol
        r = requests.get(url, headers=headers, timeout=10)
        data = r.json().get('data', {})
        sector = ''
        result = None

        if data:
            coin_data = list(data.values())[0]
            if isinstance(coin_data, list):
                coin_data = coin_data[0]
            sector = _extract_sector(coin_data.get('tags', []))
            platforms = coin_data.get('contract_address', [])
            for p in platforms:
                plat = p.get('platform', {}) or {}
                platform_name = (plat.get('coin', {}) or {}).get('slug', '').lower()
                if not platform_name:
                    platform_name = (plat.get('name', '') or '').lower().replace(' ', '-')
                if not platform_name:
                    platform_name = (plat.get('slug', '') or '').lower()
                contract = p.get('contract_address', '')
                chain_id = CHAIN_MAP.get(platform_name)
                if chain_id == '56':
                    result = {'chain_id': chain_id, 'contract': contract}
                    break
                if chain_id and not result:
                    result = {'chain_id': chain_id, 'contract': contract}

        # CMC에서 못 찾으면 resolver(CoinGecko) 폴백
        if not result:
            try:
                from resolver import resolve
                resolved = resolve(symbol)
                if resolved and resolved.get('contract') and resolved.get('chain_id'):
                    result = {'chain_id': resolved['chain_id'], 'contract': resolved['contract']}
                    print("  [Resolver 폴백] " + symbol + " → " + resolved.get('name', ''))
            except:
                pass

        chain_name = CHAIN_DISPLAY.get(result['chain_id'], result['chain_id']) if result else ''
        _meta_cache[symbol] = {'chain': chain_name, 'sector': sector}
        _contract_cache[symbol] = result
        return result
    except:
        return None

def get_coin_meta(symbol):
    """체인 + 섹터 반환 (캐시 우선, 없으면 CMC 조회)"""
    if symbol in _meta_cache:
        return _meta_cache[symbol]
    get_contract_info(symbol)   # 사이드이펙트로 _meta_cache 채움
    return _meta_cache.get(symbol, {'chain': '', 'sector': ''})

def get_holder_data(contract, chain_id):
    try:
        if chain_id == 'solana':
            return None

        url = "https://api.gopluslabs.io/api/v1/token_security/" + chain_id
        r = requests.get(url, params={'contract_addresses': contract}, timeout=15)
        data = r.json()
        token_data = data.get('result', {}).get(contract.lower(), {})
        if not token_data:
            return None

        holders = token_data.get('holders', [])
        if not holders:
            return None

        top10_pct      = sum(float(h.get('percent', 0)) for h in holders[:10]) * 100
        exchange_pct   = 0
        locked_pct     = 0
        whale_addrs    = set()

        for h in holders:
            addr = h.get('address', '').lower()
            tag  = h.get('tag', '').lower()
            pct  = float(h.get('percent', 0)) * 100

            if addr in EXCHANGE_WALLETS or 'exchange' in tag or 'binance' in tag:
                exchange_pct += pct
            if h.get('is_locked') == '1':
                locked_pct += pct
            if pct >= 1.0:  # 1% 이상 보유 = 고래
                whale_addrs.add(addr)

        return {
            'top10_concentration': round(top10_pct, 1),
            'exchange_holdings':   round(exchange_pct, 1),
            'locked_pct':          round(locked_pct, 1),
            'holder_count':        token_data.get('holder_count', 'N/A'),
            'whale_addrs':         whale_addrs,
            'holders_raw':         holders,
        }
    except:
        return None

def get_token_transfers(contract, chain_id, days=30):
    try:
        if chain_id not in EXPLORER_MAP:
            return []

        base_url = EXPLORER_MAP[chain_id]
        params = {
            'module':          'account',
            'action':          'tokentx',
            'contractaddress': contract,
            'sort':            'desc',
            'page':            1,
            'offset':          500,  # 최대 500개
            'apikey':          BSCSCAN_API_KEY,
        }
        r = requests.get(base_url, params=params, timeout=15)
        txs = r.json().get('result', [])
        if not isinstance(txs, list):
            return []

        cutoff = int(time.time()) - (days * 86400)
        return [tx for tx in txs if int(tx.get('timeStamp', 0)) >= cutoff]
    except:
        return []

def analyze_whale_movements(txs, whale_addrs, holders_raw):
    result = {
        'whale_accumulating':  False,  # 고래가 매집 중
        'whale_distributing':  False,  # 고래가 분배 중 (펌핑 준비)
        'dump_warning':        False,  # 거래소 대량 입금
        'large_transfers':     [],
        'whale_summary':       '',
    }

    if not txs:
        return result

    now = int(time.time())

    # 각 주소의 순 수신량 계산
    net_flow = defaultdict(float)
    send_targets = defaultdict(set)  # 주소 → 보낸 대상들

    for tx in txs:
        try:
            value    = int(tx.get('value', 0))
            decimals = int(tx.get('tokenDecimal', 18))
            amount   = value / (10 ** decimals)
            to_addr  = tx.get('to', '').lower()
            from_addr = tx.get('from', '').lower()
            ts       = int(tx.get('timeStamp', 0))

            net_flow[to_addr]   += amount
            net_flow[from_addr] -= amount
            send_targets[from_addr].add(to_addr)

            to_ex   = EXCHANGE_WALLETS.get(to_addr)
            from_ex = EXCHANGE_WALLETS.get(from_addr)
            age_h   = (now - ts) / 3600

            # 대형 이체 감지 (최근 7일)
            if age_h <= 168:
                total_supply_proxy = sum(
                    float(h.get('percent', 0)) * amount / max(float(h.get('percent', 0.001)), 0.001)
                    for h in holders_raw[:1]
                ) if holders_raw else 0

                # 거래소 입금/출금
                if to_ex or from_ex or amount > 0:
                    result['large_transfers'].append({
                        'age_h':     round(age_h, 1),
                        'amount':    round(amount, 0),
                        'to_ex':     to_ex,
                        'from_ex':   from_ex,
                        'to':        to_addr[:8] + '...',
                        'from':      from_addr[:8] + '...',
                    })
                    if to_ex:
                        result['dump_warning'] = True
        except:
            continue

    # 고래 매집 감지: 고래 지갑의 순 수신량이 양수
    accumulating_whales = []
    distributing_whales = []

    for addr in whale_addrs:
        net = net_flow.get(addr, 0)
        targets = send_targets.get(addr, set())

        if net > 0:
            accumulating_whales.append(addr)

        # 분배 패턴: 1개 지갑이 5개 이상 다른 지갑에 전송
        if len(targets) >= 5 and net < 0:
            # 거래소가 아닌 지갑들에 분배
            non_ex_targets = [t for t in targets if t not in EXCHANGE_WALLETS]
            if len(non_ex_targets) >= 5:
                distributing_whales.append(addr)

    result['whale_accumulating'] = len(accumulating_whales) > 0
    result['whale_distributing'] = len(distributing_whales) > 0

    # 요약 텍스트
    summary_parts = []
    if accumulating_whales:
        summary_parts.append("고래 " + str(len(accumulating_whales)) + "개 매집 중")
    if distributing_whales:
        summary_parts.append("⚡ 고래 " + str(len(distributing_whales)) + "개 분배 중 (펌핑 준비 가능)")
    if result['dump_warning']:
        summary_parts.append("🚨 거래소 대량 입금")

    result['whale_summary'] = " | ".join(summary_parts) if summary_parts else ""

    # 대형 이체 최근 5개만
    result['large_transfers'] = sorted(
        result['large_transfers'], key=lambda x: x['age_h']
    )[:5]

    return result

ARKHAM_CHAIN_MAP = {
    '1':      'ethereum',
    '56':     'bsc',
    '42161':  'arbitrum_one',
    '8453':   'base',
    'solana': 'solana',
    '137':    'polygon',
    '10':     'optimism',
    '43114':  'avalanche',
    'tron':   'tron',
    '250':    'fantom',
    'sui':    'sui',
    'aptos':  'aptos',
    'ton':    'ton',
    'near':   'near',
}

# 알려진 스마트머니 엔티티 타입 (Arkham entity.type 기준)
SMART_MONEY_TYPES = {'fund', 'vc', 'investment', 'hedge_fund', 'market_maker', 'defi', 'dao'}
EXCHANGE_KEYWORDS = ['binance', 'okx', 'bybit', 'coinbase', 'kucoin', 'bitget', 'gate', 'htx', 'mexc', 'kraken', 'huobi']

# 딥스캔: 거래소별 세부 키워드 (콜드/핫 구분용)
EXCHANGE_ENTITY_MAP = {
    'bitget':  {'keywords': ['bitget'], 'label': 'Bitget'},
    'gate':    {'keywords': ['gate.io', 'gate io', 'gateio', 'gate'], 'label': 'Gate'},
    'binance': {'keywords': ['binance'], 'label': 'Binance'},
    'okx':     {'keywords': ['okx', 'okex'], 'label': 'OKX'},
    'bybit':   {'keywords': ['bybit'], 'label': 'Bybit'},
    'kucoin':  {'keywords': ['kucoin'], 'label': 'KuCoin'},
    'mexc':    {'keywords': ['mexc'], 'label': 'MEXC'},
    'htx':     {'keywords': ['htx', 'huobi'], 'label': 'HTX'},
}
_ARK_HEADERS = {'API-Key': ARKHAM_API_KEY}

def _is_exchange(name, typ):
    typ = (typ or '').lower()
    name = (name or '').lower()
    return typ in ('exchange', 'cex') or any(ex in name for ex in EXCHANGE_KEYWORDS)

def _is_smart_money(name, typ):
    typ = (typ or '').lower()
    name = (name or '').lower()
    return typ in SMART_MONEY_TYPES or any(k in name for k in ['capital', 'ventures', 'fund', 'trading', 'wintermute', 'jump', 'alameda', 'paradigm', 'multicoin', 'pantera', 'a16z', 'three arrow'])

def _parse_ts(ts):
    """타임스탬프 → 유닉스 초"""
    if not ts:
        return 0
    if isinstance(ts, (int, float)):
        return int(ts) // 1000 if ts > 1e12 else int(ts)
    if isinstance(ts, str) and 'T' in ts:
        try:
            return int(time.mktime(time.strptime(ts[:19], '%Y-%m-%dT%H:%M:%S')))
        except:
            return 0
    return 0

def arkham_get_token_holders(contract, chain_id):
    try:
        chain = ARKHAM_CHAIN_MAP.get(chain_id)
        if not chain:
            return None

        url = "https://api.arkhamintelligence.com/token/holders/" + chain + "/" + contract
        r = requests.get(url, headers=_ARK_HEADERS, timeout=15)
        if r.status_code != 200:
            print("  Arkham holders HTTP " + str(r.status_code))
            return None

        data = r.json()

        # Arkham 응답 구조: {addressTopHolders: {chain: [...]}, entityTopHolders: {...}}
        holders = []
        if isinstance(data, dict) and 'addressTopHolders' in data:
            ath = data['addressTopHolders']
            holders = ath.get(chain, [])
            if not holders:
                for v in ath.values():
                    if isinstance(v, list) and v:
                        holders = v
                        break
        elif isinstance(data, list):
            holders = data
        else:
            holders = data.get('holders', data.get('data', data.get('tokens', data.get('results', []))))

        if not holders:
            print("  [Arkham] holders 응답 키: " + str(list(data.keys()) if isinstance(data, dict) else 'list[' + str(len(data)) + ']'))
            return None

        top10_pct = 0.0
        exchange_pct = 0.0
        smart_money_pct = 0.0
        smart_money_names = []
        whale_entities = []

        for i, h in enumerate(holders[:50]):
            # pctOfCap (소수: 0.01 = 1%) 또는 percentage 등 폴백
            raw_pct = h.get('pctOfCap', h.get('percentage', h.get('share', h.get('percentOwnership', h.get('pct', h.get('ownership', 0)))))) or 0
            raw_pct = float(raw_pct)
            pct = raw_pct * 100 if raw_pct <= 1.0 else raw_pct

            # 엔티티: address.arkhamEntity 또는 직접 entity 필드
            addr_obj = h.get('address', {})
            if isinstance(addr_obj, dict):
                entity = addr_obj.get('arkhamEntity', addr_obj.get('entity', {})) or {}
                addr = addr_obj.get('address', '') or 'Unknown'
            else:
                entity = h.get('entity', h.get('arkhamEntity', {})) or {}
                addr = str(addr_obj) if addr_obj else 'Unknown'

            name = entity.get('name', entity.get('label', '')) or ''
            typ  = entity.get('type', entity.get('category', '')) or ''

            if i < 10:
                top10_pct += pct

            if _is_exchange(name, typ):
                exchange_pct += pct
            elif _is_smart_money(name, typ):
                smart_money_pct += pct
                if name:
                    smart_money_names.append(name)

            if pct >= 1.0 and not _is_exchange(name, typ):
                whale_entities.append({
                    'name': name or addr[:10] + '...',
                    'pct': round(pct, 2),
                    'type': typ,
                    'is_smart': _is_smart_money(name, typ),
                })

        return {
            'top10_concentration': round(top10_pct, 1),
            'exchange_holdings':   round(exchange_pct, 1),
            'smart_money_pct':     round(smart_money_pct, 1),
            'smart_money_names':   smart_money_names[:5],
            'whale_entities':      whale_entities,
        }
    except Exception as e:
        print("  Arkham holders 오류: " + str(e))
        return None

def arkham_get_entity_portfolio(entity_name):
    """Arkham 엔티티 포트폴리오 조회 — 특정 펀드/VC의 보유 현황"""
    try:
        url = "https://api.arkhamintelligence.com/intelligence/entity/" + entity_name
        r = requests.get(url, headers=_ARK_HEADERS, timeout=15)
        if r.status_code != 200:
            return None
        data = r.json()
        portfolio = data.get('portfolio', data.get('holdings', data.get('tokens', [])))
        if not portfolio:
            return None
        return {
            'name': data.get('name', entity_name),
            'type': data.get('type', ''),
            'holdings': portfolio[:20],
            'total_usd': sum(float(h.get('valueUSD', h.get('usd', 0)) or 0) for h in portfolio[:50]),
        }
    except:
        return None

def arkham_get_address_info(address, chain='ethereum'):
    """Arkham 주소 인텔리전스 — 라벨링 안 된 고래 지갑 정체 파악"""
    try:
        url = "https://api.arkhamintelligence.com/intelligence/address/" + address
        params = {'chain': chain}
        r = requests.get(url, headers=_ARK_HEADERS, params=params, timeout=15)
        if r.status_code != 200:
            return None
        data = r.json()
        entity = data.get('entity', data.get('arkhamEntity', {})) or {}
        return {
            'address': address,
            'entity_name': entity.get('name', ''),
            'entity_type': entity.get('type', ''),
            'labels': data.get('labels', data.get('tags', [])),
            'is_contract': data.get('isContract', data.get('is_contract', False)),
            'first_seen': data.get('firstSeen', ''),
        }
    except:
        return None

def arkham_get_transfers(contract, chain_id, min_usd=30000):
    try:
        chain = ARKHAM_CHAIN_MAP.get(chain_id)
        if not chain:
            return []

        url = "https://api.arkhamintelligence.com/transfers"
        params = {
            'tokenAddress': contract,
            'chain': chain,
            'usdGte': min_usd,
            'limit': 200,
            'sortKey': 'time',
            'sortDir': 'desc',
        }
        r = requests.get(url, headers=_ARK_HEADERS, params=params, timeout=15)
        if r.status_code == 429:
            global _transfers_limited
            _transfers_limited = True
            print("  [Arkham] transfers 한도 초과 (429) — holders 데이터만 사용")
            return []
        if r.status_code != 200:
            print("  Arkham transfers HTTP " + str(r.status_code))
            return []

        data = r.json()
        return data if isinstance(data, list) else data.get('transfers', data.get('data', []))
    except Exception as e:
        print("  Arkham transfers 오류: " + str(e))
        return []

_transfers_limited = False  # 429 한도 초과 시 나머지 코인 transfer 건너뛰기

def arkham_get_transfers_by_symbol(symbol, min_usd=30000):
    """contract 없이 심볼명으로 Arkham transfer 검색 (폴백용)"""
    global _transfers_limited
    if _transfers_limited:
        return []
    try:
        url = "https://api.arkhamintelligence.com/transfers"
        params = {
            'base': symbol.lower(),
            'usdGte': min_usd,
            'limit': 200,
            'sortKey': 'time',
            'sortDir': 'desc',
        }
        r = requests.get(url, headers=_ARK_HEADERS, params=params, timeout=15)
        if r.status_code == 429:
            _transfers_limited = True
            return []
        if r.status_code != 200:
            return []
        data = r.json()
        result = data if isinstance(data, list) else data.get('transfers', data.get('data', []))
        if result:
            print("  [Arkham] " + symbol + " 심볼 검색 성공 (" + str(len(result)) + "건)")
        return result
    except:
        return []

def arkham_analyze_movements(transfers, mcap=0):
    """
    72h / 7d 구간별 거래소 순유출 + 스마트머니 움직임 분석
    반환값에 arkham_score (-50~+50) 포함 — signals.py 온체인 점수에 반영
    mcap: 시총 (USD) — 동적 임계값 산출에 사용
    """
    th = _dynamic_thresholds(mcap)
    result = {
        'has_arkham_data':       True,
        'whale_accumulating':    False,
        'whale_distributing':    False,
        'dump_warning':          False,
        'large_transfers':       [],
        'whale_summary':         '',
        'exchange_inflow_usd':   0,
        'exchange_outflow_usd':  0,
        'net_flow_72h':          0,
        'net_flow_24h':          0,
        'net_flow_7d':           0,
        'smart_money_buying':    False,
        'smart_money_selling':   False,
        'arkham_score':          0,
        'arkham_signals':        [],
        'whale_movements':       [],
        'flow_acceleration':     0,
    }
    if not transfers:
        return result

    now = time.time()
    # 멀티윈도우: 24h / 72h / 7d
    inflow_24h = outflow_24h = 0.0
    inflow_72h = outflow_72h = 0.0
    inflow_7d  = outflow_7d  = 0.0
    sm_buy_usd = sm_sell_usd = 0.0
    smart_buyers  = []
    smart_sellers = []
    otc_count = 0
    distribute_count = defaultdict(int)
    arkham_score = 0
    signals = []

    # 거래소 유입 세분화 (시총 기반 동적 기준)
    lg_tx_threshold = th['lg_tx']
    inflow_large_txs = []   # 건당 lg_tx_threshold+ (고래)
    inflow_small_cnt = 0    # 건당 lg_tx_threshold 미만 (소액 다수)

    # 릴레이 감지용: 출처 주소별 그룹
    source_to_exchange = defaultdict(list)  # from_addr → [usd, usd, ...]
    inflow_amounts_24h = []                  # 금액 클러스터링용

    # 개별 고래/엔티티 추적
    entity_flows = defaultdict(lambda: {'buy_usd': 0, 'sell_usd': 0, 'tx_count': 0, 'type': ''})

    for tx in transfers:
        try:
            usd = float(tx.get('unitValue', tx.get('historicalUSD', tx.get('valueUSD', tx.get('usd', 0)))) or 0)
            if usd <= 0:
                token_amt = float(tx.get('tokenAmount', tx.get('amount', tx.get('value', 0))) or 0)
                token_price = float(tx.get('tokenPrice', tx.get('unitPrice', 0)) or 0)
                if token_amt > 0 and token_price > 0:
                    usd = token_amt * token_price
            ts  = _parse_ts(tx.get('blockTimestamp', tx.get('timestamp', tx.get('time', 0))))
            age_h = (now - ts) / 3600 if ts > 0 else 9999

            from_addr_obj = tx.get('fromAddress', {}) or {}
            to_addr_obj   = tx.get('toAddress', {})   or {}
            from_ent = from_addr_obj.get('entity', from_addr_obj.get('arkhamEntity', {})) or {}
            to_ent   = to_addr_obj.get('entity', to_addr_obj.get('arkhamEntity', {}))   or {}
            from_name = from_ent.get('name', from_ent.get('label', '')) or ''
            to_name   = to_ent.get('name', to_ent.get('label', ''))   or ''
            from_type = from_ent.get('type', from_ent.get('category', '')) or ''
            to_type   = to_ent.get('type', to_ent.get('category', ''))   or ''

            from_ex = _is_exchange(from_name, from_type)
            to_ex   = _is_exchange(to_name,   to_type)
            from_sm = _is_smart_money(from_name, from_type)
            to_sm   = _is_smart_money(to_name,   to_type)

            # 거래소 유입/유출 (멀티윈도우)
            if to_ex and not from_ex:
                if age_h <= 24:
                    inflow_24h += usd
                    inflow_amounts_24h.append(round(usd / 1000) * 1000)  # $1K 단위 반올림
                    from_raw = from_addr_obj.get('address', '') or ''
                    if from_raw:
                        source_to_exchange[from_raw].append(usd)
                if age_h <= 72:
                    inflow_72h += usd
                    if usd >= lg_tx_threshold:
                        inflow_large_txs.append({'usd': usd, 'from': from_name or 'Unknown', 'age_h': age_h})
                    else:
                        inflow_small_cnt += 1
                inflow_7d += usd

            elif from_ex and not to_ex:
                if age_h <= 24:
                    outflow_24h += usd
                if age_h <= 72:
                    outflow_72h += usd
                outflow_7d += usd

            # 스마트머니 (시총 기반 임계값)
            sm_min = th['sm_mid'] * 0.5
            if to_sm and not from_sm and usd >= sm_min:
                sm_buy_usd += usd
                if to_name and to_name not in smart_buyers:
                    smart_buyers.append(to_name)
            if from_sm and not to_sm and usd >= sm_min:
                sm_sell_usd += usd
                if from_name and from_name not in smart_sellers:
                    smart_sellers.append(from_name)

            # 개별 엔티티 추적 (72h 이내, 이름 있는 엔티티만)
            if age_h <= 72:
                if to_name and not to_ex:
                    entity_flows[to_name]['buy_usd'] += usd
                    entity_flows[to_name]['tx_count'] += 1
                    entity_flows[to_name]['type'] = to_type
                if from_name and not from_ex:
                    entity_flows[from_name]['sell_usd'] += usd
                    entity_flows[from_name]['tx_count'] += 1
                    entity_flows[from_name]['type'] = from_type

            # OTC (지갑→지갑, 동적 임계값, 7일 이내)
            if not from_ex and not to_ex and usd >= th['otc_usd'] and age_h <= 168:
                otc_count += 1
                from_raw = from_addr_obj.get('address', '') or ''
                distribute_count[from_raw] += 1

            # large_transfers 기록
            if age_h <= 168 and usd >= 30_000:
                result['large_transfers'].append({
                    'age_h':   round(age_h, 1),
                    'usd':     round(usd),
                    'from':    from_name or ((from_addr_obj.get('address', '') or '')[:10] + '...'),
                    'to':      to_name   or ((to_addr_obj.get('address',   '') or '')[:10] + '...'),
                    'from_ex': from_name if from_ex else None,
                    'to_ex':   to_name   if to_ex   else None,
                    'from_sm': from_name if from_sm else None,
                    'to_sm':   to_name   if to_sm   else None,
                })
        except:
            continue

    # 개별 고래/엔티티 결과 정리
    whale_movements = []
    for name, flows in entity_flows.items():
        net = flows['buy_usd'] - flows['sell_usd']
        if abs(net) >= 30_000:  # $30K 이상만 의미 있음
            action = '매수' if net > 0 else '매도'
            whale_movements.append({
                'name': name,
                'action': action,
                'usd': round(abs(net)),
                'tx_count': flows['tx_count'],
                'type': flows['type'],
                'is_smart': _is_smart_money(name, flows['type']),
            })
    # 금액 순 정렬, 상위 10개
    whale_movements.sort(key=lambda x: x['usd'], reverse=True)
    result['whale_movements'] = whale_movements[:10]

    # 분배 패턴
    for addr, cnt in distribute_count.items():
        if cnt >= 5:
            result['whale_distributing'] = True
            break

    net_24h = outflow_24h - inflow_24h
    net_72h = outflow_72h - inflow_72h
    net_7d  = outflow_7d  - inflow_7d
    result['net_flow_72h']         = round(net_72h)
    result['net_flow_24h']         = round(net_24h)
    result['net_flow_7d']          = round(net_7d)
    result['exchange_inflow_usd']  = round(inflow_7d)
    result['exchange_outflow_usd'] = round(outflow_7d)

    # 플로우 가속도
    avg_72h_per_day_flow = abs(net_72h) / 3 if net_72h != 0 else 0
    result['flow_acceleration'] = round(abs(net_24h) / avg_72h_per_day_flow, 1) if avg_72h_per_day_flow > 0 else 0

    # ── 릴레이 지갑 감지 ────────────────────────────────
    # 같은 출처에서 여러 지갑이 비슷한 금액으로 거래소에 보냄 → 세력 분산 패턴
    relay_suspicious = False
    relay_total_usd  = 0.0
    for addr, amounts in source_to_exchange.items():
        if len(amounts) >= 3:  # 같은 주소에서 3건 이상 거래소로
            relay_suspicious = True
            relay_total_usd += sum(amounts)

    # 금액 클러스터링: 24h 유입 중 비슷한 금액이 3건+ 반복
    cluster_suspicious = False
    if len(inflow_amounts_24h) >= 3:
        from collections import Counter
        amount_counts = Counter(inflow_amounts_24h)
        most_common_cnt = amount_counts.most_common(1)[0][1]
        if most_common_cnt >= 3:  # 같은 금액이 3번 이상
            cluster_suspicious = True

    # ── 멀티윈도우 가속도 감지 ──────────────────────────
    # 24h 속도가 72h 평균보다 갑자기 빠르면 = 세력 막판 이동
    avg_72h_per_day = inflow_72h / 3 if inflow_72h > 0 else 0
    if avg_72h_per_day > 0 and inflow_24h > avg_72h_per_day * 2.5:
        arkham_score -= 15
        signals.append("⚡ 거래소 유입 가속 (24h $" + str(round(inflow_24h/1000)) + "K = 72h 평균 " + str(round(inflow_24h/avg_72h_per_day, 1)) + "배)")

    # ── 릴레이 지갑 패턴 ────────────────────────────────
    if relay_suspicious:
        arkham_score -= 15
        signals.append("🕸️ 릴레이 지갑 의심 ($" + str(round(relay_total_usd/1000)) + "K, 동일출처 분산입금)")
    if cluster_suspicious:
        arkham_score -= 10
        signals.append("🕸️ 동일금액 반복 유입 (COAI형 봇 패턴)")

    # ── 거래소 유입 해석 (핵심 개선) ────────────────────
    # 고래 단일 대량 유입 → 펌핑 포지셔닝일 수 있음
    # 소액 다수 유입 → 개인 매도 → 진짜 덤프 신호
    whale_inflow_usd  = sum(t['usd'] for t in inflow_large_txs)
    whale_inflow_cnt  = len(inflow_large_txs)

    if inflow_small_cnt >= 5 and whale_inflow_cnt == 0:
        # 소액 다수 → 개인 매도 러시 → 하락 신호
        result['dump_warning'] = True
        arkham_score -= 20
        signals.append("🚨 소액 다수 거래소 유입 " + str(inflow_small_cnt) + "건 (개인 매도압력)")

    elif whale_inflow_cnt >= 1 and inflow_small_cnt <= 2:
        # 고래 1~2건 단독 유입 → 포지셔닝 (펌핑 준비 가능)
        # 순유출과 함께 판단
        if net_72h > 0:
            # 유출이 더 많음 = 그래도 전체적으론 매집
            arkham_score += 10
            signals.append("🔄 고래 거래소 이동 $" + str(round(whale_inflow_usd/1000)) + "K (포지셔닝 가능)")
        else:
            # 유입이 더 많음이지만 고래 단건 = 중립
            signals.append("⚠️ 고래 거래소 유입 $" + str(round(whale_inflow_usd/1000)) + "K (매도/포지셔닝 불분명)")

    elif whale_inflow_cnt >= 2 and inflow_small_cnt >= 3:
        # 고래 + 개인 동시 유입 → 진짜 매도 압력
        result['dump_warning'] = True
        arkham_score -= 25
        signals.append("🚨 복합 거래소 유입 $" + str(round(inflow_72h/1000)) + "K (고래+개인 매도)")

    # ── 매집 신호 (시총 기반 동적 임계값) ─────────────────
    if net_72h > th['net_strong']:
        arkham_score += 30
        signals.append("🐋 72h 순유출 $" + str(round(net_72h/1000)) + "K (강한 매집)")
        result['whale_accumulating'] = True
    elif net_72h > th['net_mid']:
        arkham_score += 15
        signals.append("🐋 72h 순유출 $" + str(round(net_72h/1000)) + "K (매집)")
        result['whale_accumulating'] = True
    elif net_72h > th['net_weak']:
        arkham_score += 8
        signals.append("🐋 72h 순유출 $" + str(round(net_72h/1000)) + "K (소규모 매집)")
        result['whale_accumulating'] = True
    elif net_72h < -(th['net_strong']) and result['dump_warning']:
        arkham_score -= 10

    # ── 스마트머니 (시총 기반 동적 임계값) ─────────────────
    if sm_buy_usd >= th['sm_strong']:
        arkham_score += 25
        names_txt = ", ".join(smart_buyers[:3]) if smart_buyers else "스마트머니"
        signals.append("💎 스마트머니 매수 $" + str(round(sm_buy_usd/1000)) + "K (" + names_txt + ")")
        result['smart_money_buying'] = True
    elif sm_buy_usd >= th['sm_mid']:
        arkham_score += 10
        names_txt = ", ".join(smart_buyers[:3]) if smart_buyers else "스마트머니"
        signals.append("💎 스마트머니 매수 $" + str(round(sm_buy_usd/1000)) + "K (" + names_txt + ")")
        result['smart_money_buying'] = True

    if sm_sell_usd >= th['sm_strong']:
        arkham_score -= 20
        names_txt = ", ".join(smart_sellers[:3]) if smart_sellers else "스마트머니"
        signals.append("⚠️ 스마트머니 매도 $" + str(round(sm_sell_usd/1000)) + "K (" + names_txt + ")")
        result['smart_money_selling'] = True
    elif sm_sell_usd >= th['sm_mid']:
        arkham_score -= 10
        names_txt = ", ".join(smart_sellers[:3]) if smart_sellers else "스마트머니"
        signals.append("⚠️ 스마트머니 매도 $" + str(round(sm_sell_usd/1000)) + "K (" + names_txt + ")")
        result['smart_money_selling'] = True

    # ── OTC 대량 이동 ───────────────────────────────────
    if otc_count >= 5:
        arkham_score += 15
        signals.append("🔄 OTC 대량이동 " + str(otc_count) + "건 (거래소 외)")
    elif otc_count >= 3:
        arkham_score += 8
        signals.append("🔄 OTC 이동 " + str(otc_count) + "건")

    result['arkham_score'] = max(-50, min(50, arkham_score))
    result['arkham_signals'] = signals
    result['large_transfers'] = sorted(result['large_transfers'], key=lambda x: x['age_h'])[:5]

    # 요약 (하위호환)
    result['whale_summary'] = " | ".join(signals) if signals else ""

    return result

def analyze_onchain(symbol, mcap=0, force=False):
    # 캐시 확인 (30분 TTL) — Arkham API 호출 절약
    cached = _onchain_cache.get(symbol)
    if not force and cached and (time.time() - cached['ts']) < _ONCHAIN_CACHE_TTL:
        return dict(cached['result'])

    empty = {
        'top10_concentration': None,
        'exchange_holdings':   None,
        'locked_pct':          None,
        'whale_accumulating':  False,
        'whale_distributing':  False,
        'dump_warning':        False,
        'large_transfers':     [],
        'whale_summary':       '',
        # Arkham 전용 필드
        'has_arkham_data':     False,
        'arkham_score':        0,
        'arkham_signals':      [],
        'smart_money_pct':     0,
        'smart_money_names':   [],
        'smart_money_buying':  False,
        'smart_money_selling': False,
        'net_flow_72h':        0,
        'exchange_inflow_usd': 0,
        'exchange_outflow_usd':0,
    }

    info = get_contract_info(symbol)
    contract = info['contract'] if info else None
    chain_id = info['chain_id'] if info else None

    # 시총 조회 (전달받지 못한 경우)
    if mcap <= 0:
        mcap = get_market_cap(symbol)
    th = _dynamic_thresholds(mcap)
    min_usd = th['min_usd']

    # ── Arkham 우선 ──────────────────────────────────
    if ARKHAM_API_KEY:
        arkham_holders = None
        arkham_txs = []

        if contract and chain_id:
            arkham_holders = get_cached_holders(symbol)
            if not arkham_holders:
                arkham_holders = arkham_get_token_holders(contract, chain_id)
                if arkham_holders:
                    save_holders_to_cache(symbol, arkham_holders)
            arkham_txs = arkham_get_transfers(contract, chain_id, min_usd=min_usd)

        # contract 없거나 Arkham 결과 없으면 심볼명으로 폴백 검색
        if not arkham_txs:
            arkham_txs = arkham_get_transfers_by_symbol(symbol, min_usd=min_usd)

        if arkham_holders:
            empty['top10_concentration'] = arkham_holders['top10_concentration']
            empty['exchange_holdings']   = arkham_holders['exchange_holdings']
            empty['smart_money_pct']     = arkham_holders.get('smart_money_pct', 0)
            empty['smart_money_names']   = arkham_holders.get('smart_money_names', [])
            empty['has_arkham_data']     = True

        if arkham_txs:
            movement = arkham_analyze_movements(arkham_txs, mcap=mcap)
            empty.update(movement)
            empty['has_arkham_data'] = True
        elif arkham_holders:
            # transfers 한도 초과 시 holders 기반 점수 산출
            holder_score = 0
            holder_signals = list(empty.get('arkham_signals', []))
            sm_pct = arkham_holders.get('smart_money_pct', 0)
            sm_names = arkham_holders.get('smart_money_names', [])
            ex_pct = arkham_holders.get('exchange_holdings', 0)
            whale_ents = arkham_holders.get('whale_entities', [])
            if sm_pct >= 3.0:
                holder_score += 15
                holder_signals.append("💎 스마트머니 " + str(sm_pct) + "% 보유 (" + ", ".join(sm_names[:3]) + ")")
            elif sm_pct >= 1.0:
                holder_score += 8
                holder_signals.append("💎 스마트머니 " + str(sm_pct) + "% 보유 (" + ", ".join(sm_names[:3]) + ")")
            elif sm_names:
                holder_score += 3
                holder_signals.append("💎 " + ", ".join(sm_names[:3]) + " 보유 확인")
            if ex_pct >= 10:
                holder_signals.append("🏦 거래소 " + str(ex_pct) + "% 보유")
            smart_whales = [w for w in whale_ents if w.get('is_smart')]
            if smart_whales:
                for sw in smart_whales[:3]:
                    holder_signals.append("🏦 " + sw['name'] + " " + str(sw['pct']) + "% 보유 (" + (sw.get('type') or 'fund') + ")")
            empty['arkham_score'] = max(-50, min(50, holder_score))
            empty['arkham_signals'] = holder_signals

        # ── 미확인 고래 지갑 정체 파악 (Arkham Intelligence 핵심) ──
        whale_moves = empty.get('whale_movements', [])
        unknown_whales = [w for w in whale_moves if not w.get('name') or w['name'].endswith('...')]
        if arkham_holders and arkham_holders.get('whale_entities'):
            for we in arkham_holders['whale_entities'][:5]:
                if we.get('is_smart') and we['name'] not in empty.get('smart_money_names', []):
                    empty['smart_money_names'].append(we['name'])
                    if we['pct'] >= 1.0:
                        empty['arkham_signals'].append("🏦 " + we['name'] + " " + str(we['pct']) + "% 보유 (" + (we.get('type') or 'fund') + ")")

        if empty['has_arkham_data']:
            mcap_txt = "$" + str(round(mcap/1_000_000, 1)) + "M" if mcap > 0 else "N/A"
            print("  [Arkham] " + symbol + " (mcap:" + mcap_txt + " min:$" + str(min_usd) + ") | 순유출72h: $" + str(round(empty.get('net_flow_72h', 0)/1000)) + "K | SM: " + str(empty.get('smart_money_pct', 0)) + "% | 아캄점수: " + str(empty.get('arkham_score', 0)))
            _onchain_cache[symbol] = {'result': dict(empty), 'ts': time.time()}
            return empty

    # ── GoPlus + BSCScan 폴백 ────────────────────────
    if contract and chain_id:
        holder_data = get_holder_data(contract, chain_id)
        if holder_data:
            if not empty['top10_concentration']:
                empty['top10_concentration'] = holder_data['top10_concentration']
                empty['exchange_holdings']   = holder_data['exchange_holdings']
            empty['locked_pct'] = holder_data['locked_pct']

            txs = get_token_transfers(contract, chain_id, days=30)
            whale_result = analyze_whale_movements(
                txs,
                holder_data.get('whale_addrs', set()),
                holder_data.get('holders_raw', [])
            )
            empty.update(whale_result)

    _onchain_cache[symbol] = {'result': dict(empty), 'ts': time.time()}
    return empty


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 딥스캔: RAVE/LAB 패턴 감지 (거래소별 콜드월렛 축적 추적)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _classify_exchange_entity(name, typ):
    """엔티티명 → 거래소키 + 서브타입(cold/hot/deposit/unknown) 분류"""
    name_lower = (name or '').lower()

    for ex_key, info in EXCHANGE_ENTITY_MAP.items():
        if any(kw in name_lower for kw in info['keywords']):
            if 'cold' in name_lower:
                sub = 'cold'
            elif 'hot' in name_lower:
                sub = 'hot'
            elif 'deposit' in name_lower:
                sub = 'deposit'
            elif 'withdrawal' in name_lower:
                sub = 'withdrawal'
            else:
                sub = 'unknown'
            return ex_key, sub, info['label']
    return None, None, None


def _get_spot_exchange_dominance(symbol):
    """CoinGecko tickers로 Spot 거래소별 거래량 비중 조회"""
    try:
        url = "https://api.coingecko.com/api/v3/coins/" + symbol.lower() + "/tickers"
        r = requests.get(url, timeout=12, headers={'Accept': 'application/json'})
        if r.status_code != 200:
            cg_id = _coingecko_id_search(symbol)
            if cg_id:
                url = "https://api.coingecko.com/api/v3/coins/" + cg_id + "/tickers"
                r = requests.get(url, timeout=12, headers={'Accept': 'application/json'})
        if r.status_code != 200:
            return {}
        tickers = r.json().get('tickers', [])
        exchange_vol = {}
        for t in tickers:
            if t.get('target', '') != 'USDT':
                continue
            ex = (t.get('market', {}).get('identifier', '') or '').lower()
            vol = float(t.get('converted_volume', {}).get('usd', 0) or 0)
            if ex and vol > 0:
                exchange_vol[ex] = exchange_vol.get(ex, 0) + vol
        total = sum(exchange_vol.values())
        if total <= 0:
            return {}
        result = {}
        for ex, vol in sorted(exchange_vol.items(), key=lambda x: -x[1]):
            result[ex] = {'volume_usd': vol, 'pct': round(vol / total * 100, 1)}
        return result
    except:
        return {}

def _coingecko_id_search(symbol):
    """CoinGecko에서 심볼로 id 검색"""
    try:
        url = "https://api.coingecko.com/api/v3/search?query=" + symbol
        r = requests.get(url, timeout=10)
        if r.status_code == 200:
            coins = r.json().get('coins', [])
            for c in coins:
                if c.get('symbol', '').upper() == symbol.upper():
                    return c.get('id', '')
    except:
        pass
    return None


def deep_scan_exchange_flows(symbol, min_usd=None):
    """
    RAVE/LAB 패턴 딥스캔 (v2):
    - 아캄 홀더 분석 (거래소/SM/집중도)
    - 아캄 transfer (가능할 때만)
    - CryptoRank VC 인텔 (Binance Labs 등)
    - Spot 거래소 거래량 비중 (Bitget/Gate 지배력)
    - Binance Alpha 여부
    """
    if min_usd is None:
        mcap = get_market_cap(symbol)
        th = _dynamic_thresholds(mcap)
        min_usd = max(th['min_usd'], 3000)
    print("\n🔬 [딥스캔] " + symbol + " 분석 시작 (min_usd=$" + str(min_usd) + ")...")

    result = {
        'symbol': symbol,
        'score': 0,
        'exchange_flows': {},
        'holder_data': None,
        'criteria': [],
        'summary': '',
        'chain': '',
        'sector': '',
        'top_entities': [],
        'supply_control': 0,
        'total_transfers': 0,
        'vc_intel': None,
        'spot_dominance': {},
    }

    # 1) 메타 정보
    meta = get_coin_meta(symbol)
    result['chain'] = meta.get('chain', '')
    result['sector'] = meta.get('sector', '')

    info = get_contract_info(symbol)
    contract = info['contract'] if info else None
    chain_id = info['chain_id'] if info else None

    # 2) 아캄 홀더 조회 (디스크 캐시 우선)
    holders = get_cached_holders(symbol)
    if not holders and contract and chain_id:
        holders = arkham_get_token_holders(contract, chain_id)
        if holders:
            save_holders_to_cache(symbol, holders)
    result['holder_data'] = holders

    # 3) 아캄 transfer 조회 (min_usd 낮춰서 더 많이)
    transfers = []
    if contract and chain_id:
        transfers = arkham_get_transfers(contract, chain_id, min_usd=min_usd)
    if not transfers:
        transfers = arkham_get_transfers_by_symbol(symbol, min_usd=min_usd)

    result['total_transfers'] = len(transfers)
    print("  📊 transfer " + str(len(transfers)) + "건 수집")

    # 4) 거래소별 유입/유출 분석
    now = time.time()
    exchange_flows = {}
    entity_tracker = defaultdict(lambda: {
        'in_usd_24h': 0, 'in_usd_72h': 0, 'in_usd_7d': 0,
        'out_usd_24h': 0, 'out_usd_72h': 0, 'out_usd_7d': 0,
        'in_count': 0, 'out_count': 0,
        'name': '', 'type': '',
    })

    def _ensure_ef(key, label):
        if key not in exchange_flows:
            exchange_flows[key] = {
                'label': label,
                'cold_in_24h': 0, 'cold_in_72h': 0, 'cold_in_7d': 0,
                'hot_in_24h': 0, 'hot_in_72h': 0, 'hot_in_7d': 0,
                'total_in_24h': 0, 'total_in_72h': 0, 'total_in_7d': 0,
                'cold_out_24h': 0, 'cold_out_72h': 0, 'cold_out_7d': 0,
                'hot_out_24h': 0, 'hot_out_72h': 0, 'hot_out_7d': 0,
                'total_out_24h': 0, 'total_out_72h': 0, 'total_out_7d': 0,
                'in_count': 0, 'out_count': 0,
            }

    for tx in transfers:
        try:
            usd = float(tx.get('unitValue', tx.get('historicalUSD', tx.get('usd', 0))) or 0)
            ts = _parse_ts(tx.get('blockTimestamp', tx.get('timestamp', 0)))
            age_h = (now - ts) / 3600 if ts > 0 else 9999

            from_obj = tx.get('fromAddress', {}) or {}
            to_obj = tx.get('toAddress', {}) or {}
            from_ent = from_obj.get('entity', {}) or {}
            to_ent = to_obj.get('entity', {}) or {}
            from_name = from_ent.get('name', '') or ''
            to_name = to_ent.get('name', '') or ''
            from_type = from_ent.get('type', '') or ''
            to_type = to_ent.get('type', '') or ''

            to_ex, to_sub, to_label = _classify_exchange_entity(to_name, to_type)
            from_ex, from_sub, from_label = _classify_exchange_entity(from_name, from_type)

            # 거래소 유입 (→ exchange)
            if to_ex:
                _ensure_ef(to_ex, to_label)
                ef = exchange_flows[to_ex]
                ef['in_count'] += 1
                for period, hours in [('7d', 168), ('72h', 72), ('24h', 24)]:
                    if age_h <= hours:
                        ef['total_in_' + period] += usd
                        if to_sub == 'cold':
                            ef['cold_in_' + period] += usd
                        elif to_sub == 'hot':
                            ef['hot_in_' + period] += usd

            # 거래소 유출 (exchange →)
            if from_ex:
                _ensure_ef(from_ex, from_label)
                ef = exchange_flows[from_ex]
                ef['out_count'] += 1
                for period, hours in [('7d', 168), ('72h', 72), ('24h', 24)]:
                    if age_h <= hours:
                        ef['total_out_' + period] += usd
                        if from_sub == 'cold':
                            ef['cold_out_' + period] += usd
                        elif from_sub == 'hot':
                            ef['hot_out_' + period] += usd

            # 엔티티 추적 (7일)
            if to_name and age_h <= 168:
                et = entity_tracker[to_name]
                et['name'] = to_name
                et['type'] = to_type
                for period, hours in [('7d', 168), ('72h', 72), ('24h', 24)]:
                    if age_h <= hours:
                        et['in_usd_' + period] += usd
                et['in_count'] += 1
            if from_name and age_h <= 168:
                et = entity_tracker[from_name]
                et['name'] = from_name
                et['type'] = from_type
                for period, hours in [('7d', 168), ('72h', 72), ('24h', 24)]:
                    if age_h <= hours:
                        et['out_usd_' + period] += usd
                et['out_count'] += 1
        except:
            continue

    result['exchange_flows'] = exchange_flows

    # 5) 상위 엔티티 정리
    top_entities = []
    for name, data in entity_tracker.items():
        net_7d = data['in_usd_7d'] - data['out_usd_7d']
        net_72h = data['in_usd_72h'] - data['out_usd_72h']
        total_vol = data['in_usd_7d'] + data['out_usd_7d']
        if total_vol >= 10000:
            ex_key, sub, _ = _classify_exchange_entity(name, data['type'])
            top_entities.append({
                'name': name, 'type': data['type'],
                'is_exchange': ex_key is not None, 'exchange_key': ex_key, 'sub_type': sub,
                'net_7d': round(net_7d), 'net_72h': round(net_72h),
                'in_7d': round(data['in_usd_7d']), 'out_7d': round(data['out_usd_7d']),
                'tx_count': data['in_count'] + data['out_count'],
            })
    top_entities.sort(key=lambda x: abs(x['net_7d']), reverse=True)
    result['top_entities'] = top_entities[:20]

    # ── CryptoRank VC 인텔 조회 ──
    vc_intel = None
    try:
        from cryptorank import get_coin_intel, classify_vc_tier
        vc_intel = get_coin_intel(symbol)
        result['vc_intel'] = vc_intel
    except:
        pass
    print("  📡 CryptoRank: " + ("OK" if vc_intel else "없음"))

    # ── Spot 거래소 거래량 비중 ──
    spot_dom = _get_spot_exchange_dominance(symbol)
    result['spot_dominance'] = spot_dom
    print("  📊 Spot 거래소: " + (str(len(spot_dom)) + "개" if spot_dom else "없음"))

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # RAVE/LAB 패턴 기준 체크 (100점 만점)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    score = 0
    criteria = []

    # ── 기준 1: 공급 집중도 95%+ (15점) ──
    supply_ctrl = 0
    if holders:
        top10 = holders.get('top10_concentration', 0) or 0
        supply_ctrl = top10
        result['supply_control'] = round(supply_ctrl, 1)
        if supply_ctrl >= 95:
            score += 15
            criteria.append({'name': '공급 집중도 95%+', 'met': True, 'detail': 'TOP10 ' + str(round(supply_ctrl, 1)) + '%'})
        elif supply_ctrl >= 85:
            score += 10
            criteria.append({'name': '공급 집중도 85%+', 'met': True, 'detail': 'TOP10 ' + str(round(supply_ctrl, 1)) + '%'})
        elif supply_ctrl >= 70:
            score += 5
            criteria.append({'name': '공급 집중도', 'met': False, 'detail': 'TOP10 ' + str(round(supply_ctrl, 1)) + '% (기준 95% 미달)'})
        else:
            criteria.append({'name': '공급 집중도', 'met': False, 'detail': 'TOP10 ' + str(round(supply_ctrl, 1)) + '% (분산됨)'})
    else:
        criteria.append({'name': '공급 집중도', 'met': False, 'detail': '홀더 데이터 없음'})

    # ── 기준 2: BNB Chain (10점) ──
    chain = result['chain']
    if chain == 'BNB':
        score += 10
        criteria.append({'name': 'BNB Chain', 'met': True, 'detail': 'BNB Chain'})
    else:
        criteria.append({'name': 'BNB Chain', 'met': False, 'detail': chain or '체인 정보 없음'})

    # ── 기준 3: Binance Labs / Tier1 VC 투자 (15점) ──
    has_binance_labs = False
    vc_tier = 0
    vc_names_found = []
    if vc_intel:
        has_funding = vc_intel.get('has_funding_rounds', False)
        if has_funding:
            score += 5
        # 홀더에서 VC/SM 이름 크로스체크
        sm_names = (holders or {}).get('smart_money_names', [])
        for name in sm_names:
            n_lower = name.lower()
            if 'binance' in n_lower and ('lab' in n_lower or 'venture' in n_lower):
                has_binance_labs = True
            tier = classify_vc_tier(name)
            if tier < 4:
                vc_tier = min(vc_tier, tier) if vc_tier > 0 else tier
                vc_names_found.append(name)
    if has_binance_labs:
        score += 15
        criteria.append({'name': 'Binance Labs 투자', 'met': True, 'detail': '홀더에서 Binance Labs 확인'})
    elif vc_tier == 1:
        score += 12
        criteria.append({'name': 'Tier1 VC 투자', 'met': True, 'detail': ', '.join(vc_names_found[:3])})
    elif vc_tier == 2:
        score += 8
        criteria.append({'name': 'Tier2 VC 투자', 'met': True, 'detail': ', '.join(vc_names_found[:3])})
    elif vc_intel and vc_intel.get('has_funding_rounds'):
        score += 5
        criteria.append({'name': 'VC 투자', 'met': True, 'detail': '펀딩 라운드 확인 (세부 불명)'})
    else:
        criteria.append({'name': 'VC 투자', 'met': False, 'detail': 'VC/펀딩 정보 없음'})

    # ── 기준 4: 언락 없음 (10점) ──
    has_unlock = (vc_intel or {}).get('has_next_unlock', False)
    has_vesting = (vc_intel or {}).get('has_vesting', False)
    if vc_intel:
        if not has_unlock and not has_vesting:
            score += 10
            criteria.append({'name': '언락 없음', 'met': True, 'detail': '예정된 언락/베스팅 없음'})
        elif not has_unlock and has_vesting:
            score += 5
            criteria.append({'name': '단기 언락 없음', 'met': True, 'detail': '베스팅 있으나 다음 언락 없음'})
        else:
            criteria.append({'name': '언락 없음', 'met': False, 'detail': '다음 언락 예정'})
    else:
        criteria.append({'name': '언락 없음', 'met': False, 'detail': '데이터 없음'})

    # ── 기준 5: 홀더 기반 매집 신호 (15점) ──
    # holders에서 거래소 비중 낮고 SM 비중 높으면 매집
    holder_accum_score = 0
    if holders:
        exchange_pct = holders.get('exchange_holdings', 0) or 0
        sm_pct = holders.get('smart_money_pct', 0) or 0
        whale_ents = holders.get('whale_entities', [])
        non_ex_whales = [w for w in whale_ents if not _is_exchange(w.get('name', ''), w.get('type', ''))]

        if exchange_pct <= 10 and supply_ctrl >= 80:
            holder_accum_score += 5
        if sm_pct >= 3:
            holder_accum_score += 5
        elif sm_pct >= 1:
            holder_accum_score += 3
        if len(non_ex_whales) >= 3:
            holder_accum_score += 5
        elif len(non_ex_whales) >= 1:
            holder_accum_score += 3

        if holder_accum_score >= 10:
            score += 15
            criteria.append({'name': '온체인 매집 신호', 'met': True,
                             'detail': 'SM ' + str(sm_pct) + '% | 거래소 ' + str(exchange_pct) + '% | 고래 ' + str(len(non_ex_whales)) + '개'})
        elif holder_accum_score >= 5:
            score += 8
            criteria.append({'name': '온체인 매집 일부', 'met': True,
                             'detail': 'SM ' + str(sm_pct) + '% | 거래소 ' + str(exchange_pct) + '%'})
        else:
            criteria.append({'name': '온체인 매집', 'met': False,
                             'detail': 'SM ' + str(sm_pct) + '% | 거래소 ' + str(exchange_pct) + '%'})
    else:
        # transfer 기반 폴백
        accumulating = [e for e in top_entities if not e['is_exchange'] and e['net_7d'] > 30_000]
        if len(accumulating) >= 5:
            score += 15
            criteria.append({'name': '다수 지갑 매집', 'met': True,
                             'detail': str(len(accumulating)) + '개 엔티티 순매수'})
        elif len(accumulating) >= 2:
            score += 8
            criteria.append({'name': '일부 지갑 매집', 'met': True,
                             'detail': str(len(accumulating)) + '개 엔티티 순매수'})
        else:
            criteria.append({'name': '온체인 매집', 'met': False, 'detail': '데이터 부족'})

    # ── 기준 6: Spot 거래량 Bitget/Gate 지배 (15점) ──
    bitget_pct = (spot_dom.get('bitget', {}) or {}).get('pct', 0)
    gate_pct = (spot_dom.get('gate_io', spot_dom.get('gate-io', spot_dom.get('gateio', {}))) or {}).get('pct', 0)
    # 대체 키 검색
    for k, v in spot_dom.items():
        if 'bitget' in k and v.get('pct', 0) > bitget_pct:
            bitget_pct = v['pct']
        if 'gate' in k and v.get('pct', 0) > gate_pct:
            gate_pct = v['pct']
    mid_ex_pct = bitget_pct + gate_pct

    if mid_ex_pct >= 50:
        score += 15
        criteria.append({'name': 'Bitget/Gate Spot 지배', 'met': True,
                         'detail': 'Bitget ' + str(bitget_pct) + '% + Gate ' + str(gate_pct) + '% = ' + str(round(mid_ex_pct, 1)) + '%'})
    elif mid_ex_pct >= 30:
        score += 10
        criteria.append({'name': 'Bitget/Gate Spot 비중', 'met': True,
                         'detail': 'Bitget ' + str(bitget_pct) + '% + Gate ' + str(gate_pct) + '% = ' + str(round(mid_ex_pct, 1)) + '%'})
    elif mid_ex_pct >= 15:
        score += 5
        criteria.append({'name': 'Bitget/Gate 일부', 'met': False,
                         'detail': str(round(mid_ex_pct, 1)) + '%'})
    elif spot_dom:
        top_ex = list(spot_dom.keys())[:3]
        criteria.append({'name': 'Bitget/Gate Spot', 'met': False,
                         'detail': '주요: ' + ', '.join(top_ex)})
    else:
        criteria.append({'name': 'Bitget/Gate Spot', 'met': False, 'detail': '거래량 데이터 없음'})

    # ── 기준 7: Binance Alpha (10점) ──
    is_alpha = False
    sector = result.get('sector', '')
    category = (vc_intel or {}).get('category', '')
    # Binance Alpha는 보통 BNB Chain + 소형알트 + Binance 리스팅 전 단계
    binance_pct = 0
    for k, v in spot_dom.items():
        if 'binance' in k:
            binance_pct = v.get('pct', 0)
    # Binance에서 거래되는데 소규모 → Alpha 가능성
    mcap_val = (vc_intel or {}).get('mcap', 0) or get_market_cap(symbol)
    if chain == 'BNB' and binance_pct > 0 and mcap_val < 200_000_000:
        is_alpha = True
    # 또는 이름에 alpha 관련 태그
    if 'alpha' in sector.lower() or 'alpha' in category.lower():
        is_alpha = True

    if is_alpha:
        score += 10
        criteria.append({'name': 'Binance Alpha', 'met': True,
                         'detail': 'BNB Chain + Binance 거래 + 소형' if chain == 'BNB' else 'Alpha 태그'})
    else:
        criteria.append({'name': 'Binance Alpha', 'met': False,
                         'detail': '해당 없음'})

    # ── 기준 8: 거래소 Transfer 흐름 (보너스, transfer 가능 시) ──
    bitget_flow = exchange_flows.get('bitget', {})
    bitget_net_7d = bitget_flow.get('total_in_7d', 0) - bitget_flow.get('total_out_7d', 0)
    gate_flow = exchange_flows.get('gate', {})
    gate_net_7d = gate_flow.get('total_in_7d', 0) - gate_flow.get('total_out_7d', 0)

    if transfers:
        if bitget_net_7d > 200_000:
            score += 5
            criteria.append({'name': '비트겟 온체인 유입', 'met': True,
                             'detail': '7일 순유입 $' + str(round(bitget_net_7d/1000)) + 'K'})
        elif bitget_net_7d > 50_000:
            score += 3
            criteria.append({'name': '비트겟 온체인', 'met': True,
                             'detail': '순유입 $' + str(round(bitget_net_7d/1000)) + 'K'})

        # OTC 분배 패턴 (보너스)
        distributing = [e for e in top_entities if not e['is_exchange'] and e['net_7d'] < -50_000 and e['tx_count'] >= 3]
        if distributing:
            score += 5
            names = ", ".join(e['name'][:12] for e in distributing[:3])
            criteria.append({'name': 'OTC 분배 패턴', 'met': True,
                             'detail': str(len(distributing)) + '개 유출 (' + names + ')'})
    elif not transfers:
        criteria.append({'name': '온체인 Transfer', 'met': False, 'detail': 'Arkham 한도 초과 — 홀더 기반 분석'})

    result['score'] = min(100, score)
    result['criteria'] = criteria

    # 요약
    met_count = sum(1 for c in criteria if c['met'])
    total_count = len(criteria)
    grade = '🔴 위험' if score < 30 else '🟡 관심' if score < 60 else '🟢 유망' if score < 80 else '🔥 강력'

    parts = [grade + ' ' + str(score) + '점 (' + str(met_count) + '/' + str(total_count) + ')']
    if has_binance_labs:
        parts.append('Binance Labs')
    elif vc_names_found:
        parts.append(vc_names_found[0])
    if mid_ex_pct >= 30:
        parts.append('Bitget/Gate ' + str(round(mid_ex_pct)) + '%')
    if supply_ctrl >= 85:
        parts.append('공급 ' + str(round(supply_ctrl)) + '%')
    if is_alpha:
        parts.append('Alpha')

    result['summary'] = ' | '.join(parts)
    print("  🔬 " + symbol + " → " + result['summary'])
    return result

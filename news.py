"""
크립토 뉴스 RSS 수집 모듈
소스: CoinDesk, CoinTelegraph, The Block, Decrypt, Bitcoinist, NewsBTC
번역: MyMemory API (무료, 키 없음, 제목만)
"""

import time
import threading
import urllib.request
import urllib.parse
import json
import re
import html as _html
from xml.etree import ElementTree as ET
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# RSS 소스 목록
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_SOURCES = [
    {'id': 'coindesk',      'name': 'CoinDesk',      'tier': 1,
     'url': 'https://www.coindesk.com/arc/outboundfeeds/rss/'},
    {'id': 'cointelegraph', 'name': 'CoinTelegraph',  'tier': 1,
     'url': 'https://cointelegraph.com/rss'},
    {'id': 'theblock',      'name': 'The Block',      'tier': 1,
     'url': 'https://www.theblock.co/rss.xml'},
    {'id': 'decrypt',       'name': 'Decrypt',        'tier': 2,
     'url': 'https://decrypt.co/feed'},
    {'id': 'bitcoinist',    'name': 'Bitcoinist',     'tier': 2,
     'url': 'https://bitcoinist.com/feed/'},
    {'id': 'newsbtc',       'name': 'NewsBTC',        'tier': 2,
     'url': 'https://www.newsbtc.com/feed/'},
]

# 중요 키워드 (제목에 있으면 important 태그)
_IMPORTANT_KW = [
    'sec', 'etf', 'fed', 'federal reserve', 'regulation', 'regulated',
    'ban', 'banned', 'lawsuit', 'indictment', 'hack', 'exploit', 'breach',
    'stolen', 'billion', 'partnership', 'acquisition', 'acquired',
    'launch', 'mainnet', 'halving', 'approved', 'approval', 'rejected',
    'senate', 'congress', 'white house', 'trump', 'blackrock', 'fidelity',
    'jpmorgan', 'goldman', 'coinbase', 'binance', 'tether', 'stablecoin',
    'ipo', 'delisting', 'delisted', 'custody', 'institutional',
]

# 코인 심볼 → 검색 키워드 매핑
_COIN_KW: dict = {
    'BTC':  ['bitcoin', 'btc'],
    'ETH':  ['ethereum', 'eth', 'ether'],
    'BNB':  ['bnb', 'binance coin', 'binance smart chain'],
    'SOL':  ['solana', 'sol'],
    'XRP':  ['xrp', 'ripple'],
    'ADA':  ['cardano', 'ada'],
    'DOGE': ['dogecoin', 'doge'],
    'AVAX': ['avalanche', 'avax'],
    'DOT':  ['polkadot', 'dot'],
    'MATIC':['polygon', 'matic'],
    'LINK': ['chainlink', 'link'],
    'UNI':  ['uniswap', 'uni'],
    'ATOM': ['cosmos', 'atom'],
    'LTC':  ['litecoin', 'ltc'],
    'NEAR': ['near protocol', 'near'],
    'ARB':  ['arbitrum', 'arb'],
    'OP':   ['optimism'],
    'SUI':  ['sui network', ' sui '],
    'APT':  ['aptos', 'apt'],
    'INJ':  ['injective', 'inj'],
    'TIA':  ['celestia', 'tia'],
    'SEI':  ['sei network', ' sei '],
    'PEPE': ['pepe'],
    'WIF':  ['dogwifhat', 'wif'],
    'BONK': ['bonk'],
    'FLOKI':['floki'],
    'TON':  ['toncoin', 'ton network', 'the open network'],
    'SUI':  ['sui'],
    'HYPE': ['hyperliquid', 'hype'],
    'JUP':  ['jupiter', 'jup'],
    'W':    ['wormhole'],
    'STRK': ['starknet', 'strk'],
    'ZK':   ['zksync', 'zk sync'],
    'TRUMP':['trump coin', 'official trump'],
}

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 캐시 & 잠금
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
_cache:      list  = []
_cache_ts:   float = 0.0
_trans_cache: dict = {}   # 원문 제목 → 한국어 제목
_lock = threading.Lock()
_CACHE_TTL  = 1800   # 30분
_FETCH_TIMEOUT = 10  # 소스당 10초 타임아웃


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# RSS 파싱 헬퍼
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _clean(text: str) -> str:
    """HTML 태그 제거 + 공백 정리"""
    if not text:
        return ''
    text = _html.unescape(text)
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:300]


def _parse_time(s: str) -> float:
    """RFC 2822 / ISO 8601 시간 문자열 → unix timestamp"""
    if not s:
        return time.time()
    s = s.strip()
    try:
        # RFC 2822: "Mon, 01 Jan 2024 12:00:00 +0000"
        dt = parsedate_to_datetime(s)
        return dt.timestamp()
    except Exception:
        pass
    try:
        # ISO 8601: "2024-01-01T12:00:00Z" or "+00:00"
        s2 = s.replace('Z', '+00:00')
        dt = datetime.fromisoformat(s2)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        pass
    return time.time()


def _get_text(elem, *tags) -> str:
    """element 에서 태그 우선순위로 텍스트 추출"""
    for tag in tags:
        child = elem.find(tag)
        if child is not None and child.text:
            return child.text.strip()
    return ''


def _parse_rss(xml_bytes: bytes, source: dict) -> list:
    """RSS 2.0 파싱"""
    items = []
    try:
        # 네임스페이스 제거 (간단 처리)
        xml_str = re.sub(r' xmlns[^"]*"[^"]*"', '', xml_bytes.decode('utf-8', errors='replace'))
        root = ET.fromstring(xml_str)
    except Exception:
        return items

    # RSS vs Atom 판별
    is_atom = 'feed' in root.tag.lower() or root.find('entry') is not None

    if is_atom:
        entries = root.findall('.//{http://www.w3.org/2005/Atom}entry') or root.findall('.//entry')
    else:
        entries = root.findall('.//item')

    for entry in entries[:20]:
        if is_atom:
            title = _clean(_get_text(entry, 'title',
                            '{http://www.w3.org/2005/Atom}title'))
            link_el = entry.find('link') or entry.find('{http://www.w3.org/2005/Atom}link')
            link = ''
            if link_el is not None:
                link = link_el.get('href', '') or (link_el.text or '')
            pub = _get_text(entry, 'published', 'updated',
                            '{http://www.w3.org/2005/Atom}published',
                            '{http://www.w3.org/2005/Atom}updated')
            summary = _clean(_get_text(entry, 'summary', 'content',
                             '{http://www.w3.org/2005/Atom}summary',
                             '{http://www.w3.org/2005/Atom}content'))
        else:
            title   = _clean(_get_text(entry, 'title'))
            link    = _get_text(entry, 'link', 'guid')
            pub     = _get_text(entry, 'pubDate', 'dc:date', 'date')
            summary = _clean(_get_text(entry, 'description',
                             '{http://purl.org/rss/1.0/modules/content/}encoded',
                             'content:encoded'))

        if not title or not link:
            continue
        if not link.startswith('http'):
            continue

        ts = _parse_time(pub)
        # 7일보다 오래된 뉴스 제외
        if time.time() - ts > 7 * 86400:
            continue

        items.append({
            'id':       link,
            'title':    title,
            'title_ko': '',        # 번역 후 채워짐
            'summary':  summary,
            'url':      link,
            'source':   source['name'],
            'source_id':source['id'],
            'tier':     source['tier'],
            'ts':       ts,
            'tags':     _classify_tags(title, source['tier'], ts),
        })

    return items


def _classify_tags(title: str, tier: int, ts: float) -> list:
    """뉴스 항목 태그 분류"""
    tags = []
    title_lower = title.lower()
    age_h = (time.time() - ts) / 3600

    # hot: 2시간 이내
    if age_h < 2:
        tags.append('hot')

    # important: tier1 소스 + 중요 키워드
    kw_hit = any(kw in title_lower for kw in _IMPORTANT_KW)
    if kw_hit:
        tags.append('important')
    if tier == 1 and kw_hit:
        tags.append('top')

    # 감정 (간단 키워드 기반)
    bull_kw = ['surge', 'soar', 'rally', 'bullish', 'breakout', 'record', 'all-time high', 'ath', 'pump', 'gain', 'rise']
    bear_kw = ['crash', 'dump', 'plunge', 'bearish', 'fall', 'drop', 'hack', 'ban', 'reject', 'collapse', 'fear', 'warning']
    if any(k in title_lower for k in bull_kw):
        tags.append('bullish')
    elif any(k in title_lower for k in bear_kw):
        tags.append('bearish')

    return tags


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 소스별 수집
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _fetch_one(source: dict) -> list:
    try:
        req = urllib.request.Request(
            source['url'],
            headers={
                'User-Agent': 'Mozilla/5.0 (compatible; AltcoinScanner/1.0)',
                'Accept': 'application/rss+xml, application/xml, text/xml, */*',
            }
        )
        with urllib.request.urlopen(req, timeout=_FETCH_TIMEOUT) as resp:
            raw = resp.read()
        items = _parse_rss(raw, source)
        print(f'[news] {source["name"]:16s} → {len(items)}개')
        return items
    except Exception as e:
        print(f'[news] {source["name"]} 실패: {e}')
        return []


def refresh_news():
    """모든 소스에서 뉴스 수집 (스레드 병렬)"""
    results = []
    threads = []
    lock = threading.Lock()

    def worker(src):
        items = _fetch_one(src)
        with lock:
            results.extend(items)

    for src in _SOURCES:
        t = threading.Thread(target=worker, args=(src,), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(timeout=_FETCH_TIMEOUT + 2)

    # 중복 제거 + 시간순 정렬
    seen = set()
    unique = []
    for item in sorted(results, key=lambda x: -x['ts']):
        key = item['url']
        if key not in seen:
            seen.add(key)
            unique.append(item)

    with _lock:
        _cache.clear()
        _cache.extend(unique[:200])
        global _cache_ts
        _cache_ts = time.time()

    print(f'[news] 수집 완료: {len(unique)}개')

    # 번역 (백그라운드)
    threading.Thread(target=_translate_batch, args=(unique[:60],), daemon=True).start()

    return unique


def get_news_cache() -> list:
    """캐시에서 뉴스 반환, 오래됐으면 백그라운드 갱신"""
    with _lock:
        age = time.time() - _cache_ts
        cached = list(_cache)

    if age > _CACHE_TTL:
        threading.Thread(target=refresh_news, daemon=True).start()

    return cached


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 뉴스 조회
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_news(limit: int = 30, source_id: str = '', tag: str = '', symbol: str = '') -> list:
    """캐시에서 뉴스 필터링해서 반환"""
    items = get_news_cache()

    if source_id:
        items = [i for i in items if i['source_id'] == source_id]

    if tag:
        items = [i for i in items if tag in i['tags']]

    if symbol:
        sym = symbol.upper()
        kws = _COIN_KW.get(sym, [sym.lower()])
        kws_set = [k.lower() for k in kws] + [sym.lower()]
        def matches(item):
            text = (item['title'] + ' ' + item['summary']).lower()
            return any(k in text for k in kws_set)
        items = [i for i in items if matches(i)]

    # 번역 채우기
    with _lock:
        for item in items:
            if not item['title_ko']:
                item['title_ko'] = _trans_cache.get(item['title'], '')

    return items[:limit]


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 번역 (MyMemory API — 무료, 키 없음)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _translate(text: str) -> str:
    """단일 텍스트 EN→KO 번역 (MyMemory)"""
    if not text or len(text) < 5:
        return text
    # 이미 한글이 많으면 번역 스킵
    ko_chars = sum(1 for c in text if '가' <= c <= '힣')
    if ko_chars > len(text) * 0.3:
        return text
    try:
        # 100자 초과 시 자름 (MyMemory 안정성)
        q = text[:120]
        encoded = urllib.parse.quote(q)
        url = f'https://api.mymemory.translated.net/get?q={encoded}&langpair=en|ko'
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        translated = data.get('responseData', {}).get('translatedText', '')
        # 번역 실패 케이스 (원문 그대로 돌아오는 경우)
        if translated and translated.lower() != text.lower() and len(translated) > 3:
            return translated
    except Exception:
        pass
    return ''


def _translate_batch(items: list):
    """백그라운드에서 번역 배치 처리"""
    for item in items:
        title = item['title']
        with _lock:
            if title in _trans_cache:
                item['title_ko'] = _trans_cache[title]
                continue
        result = _translate(title)
        with _lock:
            _trans_cache[title] = result
            item['title_ko'] = result
        if result:
            time.sleep(0.3)   # MyMemory 레이트 리밋 방지
        else:
            time.sleep(0.1)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 포맷 헬퍼 (API 응답용)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _fmt_age(ts: float) -> str:
    diff = int(time.time() - ts)
    if diff < 60:    return f'{diff}초 전'
    if diff < 3600:  return f'{diff // 60}분 전'
    if diff < 86400: return f'{diff // 3600}시간 전'
    return f'{diff // 86400}일 전'


def serialize_item(item: dict) -> dict:
    return {
        'title':     item['title'],
        'title_ko':  item.get('title_ko', ''),
        'url':       item['url'],
        'source':    item['source'],
        'source_id': item['source_id'],
        'tags':      item['tags'],
        'age':       _fmt_age(item['ts']),
        'ts':        item['ts'],
        'summary':   item.get('summary', '')[:200],
        'is_hot':      'hot'      in item['tags'],
        'is_important':'important' in item['tags'],
        'is_bullish':  'bullish'  in item['tags'],
        'is_bearish':  'bearish'  in item['tags'],
    }

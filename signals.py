import requests
import time
import pandas as pd
from onchain import analyze_onchain, get_coin_meta, get_market_cap
from state import get_score_diff, update_score_history, update_phase_history, get_phase_transition
from filter import supply_cache
from config import (
    BINANCE_API_KEY, BINANCE_SECRET_KEY,
    CMC_API_KEY,
    FUNDING_RATE_THRESHOLD,
    OI_CHANGE_THRESHOLD, LONGRATIO_THRESHOLD,
    RSI_THRESHOLD, SIGNAL_WEIGHTS,
    ATH_DRAWDOWN_THRESHOLD, VOLUME_DRYUP_THRESHOLD, VOLUME_SPIKE_THRESHOLD,
    EXHAUST_ALERT_THRESHOLD, EXHAUST_WARNING_THRESHOLD
)

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Binance API 세션 (IP 차단 우회 헤더 + 미러 엔드포인트)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

_SESSION = requests.Session()
_SESSION.headers.update({
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
    'Accept': 'application/json',
})

_FAPI_HOSTS = ['fapi.binance.com', 'fapi1.binance.com', 'fapi2.binance.com', 'fapi3.binance.com']
_WORKING_HOST = None

def _fapi_get(url, timeout=10):
    """fapi 미러 자동 전환 (fapi.binance.com → fapi1/2/3 폴백)"""
    global _WORKING_HOST
    prefix = "https://fapi.binance.com"
    path = url[len(prefix):] if url.startswith(prefix) else url
    hosts = ([_WORKING_HOST] if _WORKING_HOST else []) + [h for h in _FAPI_HOSTS if h != _WORKING_HOST]
    last_r = None
    for host in hosts:
        try:
            r = _SESSION.get("https://" + host + path, timeout=timeout)
            last_r = r
            if r.status_code == 200:
                _WORKING_HOST = host
                return r
        except Exception:
            continue
    return last_r or requests.Response()

_BINANCE_BLOCKED = False  # Binance 지역차단 감지 플래그

def _get(url, timeout=10, headers=None):
    """전체 URL 라우팅 — fapi는 미러 전환, 나머지는 세션 직접 호출"""
    if 'fapi.binance.com' in url:
        r = _fapi_get(url, timeout=timeout)
        # 차단 감지: 응답이 있지만 restricted location 에러
        try:
            txt = r.text if r else ''
            if 'restricted location' in txt or 'Eligibility' in txt:
                global _BINANCE_BLOCKED
                _BINANCE_BLOCKED = True
        except:
            pass
        return r
    if headers:
        return _SESSION.get(url, headers=headers, timeout=timeout)
    return _SESSION.get(url, timeout=timeout)

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Bybit 폴백 (Binance 지역차단 시)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

_BYBIT = "https://api.bybit.com"

def _bybit_get_klines(symbol, interval, limit):
    """Bybit kline → Binance kline 포맷으로 변환 [o,h,l,c,v,...]"""
    # Bybit interval: 1/3/5/15/30/60/120/240/360/720/D/W/M
    bybit_interval = {
        '15m': '15', '1h': '60', '4h': '240', '1d': 'D'
    }.get(interval, interval.replace('m', '').replace('h', '60'))
    try:
        url = _BYBIT + "/v5/market/kline"
        r = _SESSION.get(url, params={
            'category': 'linear', 'symbol': symbol + 'USDT',
            'interval': bybit_interval, 'limit': limit
        }, timeout=10)
        data = r.json().get('result', {}).get('list', [])
        # Bybit: [startTime, open, high, low, close, volume, turnover]
        # Binance: [openTime, open, high, low, close, volume, ...]
        result = []
        for k in reversed(data):  # Bybit은 최신→과거 순
            result.append([int(k[0]), k[1], k[2], k[3], k[4], k[5]])
        return result
    except:
        return []

def _bybit_funding(symbol):
    try:
        url = _BYBIT + "/v5/market/funding/history"
        r = _SESSION.get(url, params={
            'category': 'linear', 'symbol': symbol + 'USDT', 'limit': 10
        }, timeout=10)
        data = r.json().get('result', {}).get('list', [])
        if len(data) >= 2:
            rates = [float(d['fundingRate']) for d in data]
            return rates[0], rates[1], sum(rates)/len(rates), sum(1 for x in rates if x > 0.0003)
        return None, None, None, 0
    except:
        return None, None, None, 0

def _bybit_oi(symbol):
    try:
        url = _BYBIT + "/v5/market/open-interest"
        r = _SESSION.get(url, params={
            'category': 'linear', 'symbol': symbol + 'USDT',
            'intervalTime': '1h', 'limit': 25
        }, timeout=10)
        data = r.json().get('result', {}).get('list', [])
        if len(data) >= 24:
            oi_now  = float(data[0]['openInterest'])
            oi_24h  = float(data[-1]['openInterest'])
            change  = (oi_now - oi_24h) / oi_24h if oi_24h > 0 else 0
            return oi_now, change
        return None, None
    except:
        return None, None

def _bybit_long_short(symbol):
    try:
        url = _BYBIT + "/v5/market/account-ratio"
        r = _SESSION.get(url, params={
            'category': 'linear', 'symbol': symbol + 'USDT',
            'period': '1h', 'limit': 1
        }, timeout=10)
        data = r.json().get('result', {}).get('list', [])
        if data:
            return float(data[0].get('buyRatio', 0.5))
        return None
    except:
        return None

def _bybit_ticker(symbol):
    try:
        url = _BYBIT + "/v5/market/tickers"
        r = _SESSION.get(url, params={
            'category': 'linear', 'symbol': symbol + 'USDT'
        }, timeout=10)
        data = r.json().get('result', {}).get('list', [])
        if data:
            return data[0]
        return None
    except:
        return None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 기본 데이터 수집
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_funding_rate(symbol):
    try:
        url = "https://fapi.binance.com/fapi/v1/fundingRate?symbol=" + symbol + "USDT&limit=10"
        r = _get(url, timeout=10)
        data = r.json()
        if isinstance(data, list) and len(data) >= 2:
            current = float(data[-1]['fundingRate'])
            prev = float(data[-2]['fundingRate'])
            rates = [float(d['fundingRate']) for d in data]
            avg = sum(rates) / len(rates)
            positive_streak = 0
            for rate in reversed(rates):
                if rate > 0.0003:
                    positive_streak += 1
                else:
                    break
            return current, prev, avg, positive_streak
    except:
        pass
    if _BINANCE_BLOCKED:
        return _bybit_funding(symbol)
    return None, None, None, 0

def get_open_interest(symbol):
    try:
        url = "https://fapi.binance.com/fapi/v1/openInterest?symbol=" + symbol + "USDT"
        r = _get(url, timeout=10)
        data = r.json()
        if 'openInterest' in data:
            oi_now = float(data['openInterest'])
            url2 = "https://fapi.binance.com/futures/data/openInterestHist?symbol=" + symbol + "USDT&period=1h&limit=25"
            r2 = _get(url2, timeout=10)
            hist = r2.json()
            if isinstance(hist, list) and len(hist) >= 24:
                oi_24h_ago = float(hist[0]['sumOpenInterest'])
                change_pct = (oi_now - oi_24h_ago) / oi_24h_ago if oi_24h_ago > 0 else 0
                return oi_now, change_pct
            return oi_now, 0
    except:
        pass
    if _BINANCE_BLOCKED:
        return _bybit_oi(symbol)
    return None, None

def get_long_short_ratio(symbol):
    try:
        url = "https://fapi.binance.com/futures/data/globalLongShortAccountRatio?symbol=" + symbol + "USDT&period=5m&limit=1"
        r = _get(url, timeout=10)
        data = r.json()
        if isinstance(data, list) and data:
            return float(data[0]['longAccount'])
    except:
        pass
    if _BINANCE_BLOCKED:
        return _bybit_long_short(symbol)
    return None

def get_volume_ratio(symbol):
    try:
        url_f = "https://fapi.binance.com/fapi/v1/ticker/24hr?symbol=" + symbol + "USDT"
        r_f = _get(url_f, timeout=10)
        data_f = r_f.json()
        if 'quoteVolume' in data_f:
            futures_vol = float(data_f['quoteVolume'])
            try:
                url_s = "https://api.binance.com/api/v3/ticker/24hr?symbol=" + symbol + "USDT"
                r_s = _get(url_s, timeout=10)
                spot_vol = float(r_s.json()['quoteVolume'])
                if spot_vol > 0:
                    return futures_vol / spot_vol
            except:
                pass
            return None
    except:
        pass
    return None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# Volume/OI 비율 + 오더북 불균형 (MYX/COAI 패턴 감지)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_volume_oi_ratio(symbol):
    """
    Volume/OI 비율 — 정상 3~8배, 24배+ = 물량조절(좌우지간) 의심
    MYX 사례: 挤仓 기간 24배 달성
    """
    try:
        url_t = "https://fapi.binance.com/fapi/v1/ticker/24hr?symbol=" + symbol + "USDT"
        r_t = _get(url_t, timeout=8)
        data_t = r_t.json()
        vol_24h = float(data_t.get('quoteVolume', 0))

        url_oi = "https://fapi.binance.com/fapi/v1/openInterest?symbol=" + symbol + "USDT"
        r_oi = _get(url_oi, timeout=8)
        data_oi = r_oi.json()
        oi = float(data_oi.get('openInterest', 0)) * float(data_t.get('lastPrice', 1))

        if oi > 0:
            return round(vol_24h / oi, 1)
        return None
    except:
        return None


def get_orderbook_imbalance(symbol):
    """
    오더북 불균형 (매수압력 비율)
    = (bid_vol - ask_vol) / (bid_vol + ask_vol)
    > 0.4 → 매수 70%+ → TWAP 매집 패턴 (세력 흡수)
    < -0.4 → 매도 70%+ → 세력 분배/덤핑
    """
    try:
        url = "https://fapi.binance.com/fapi/v1/depth?symbol=" + symbol + "USDT&limit=20"
        r = _get(url, timeout=8)
        data = r.json()
        bids = data.get('bids', [])
        asks = data.get('asks', [])
        if not bids or not asks:
            return None
        bid_vol = sum(float(b[1]) for b in bids)
        ask_vol = sum(float(a[1]) for a in asks)
        total = bid_vol + ask_vol
        if total == 0:
            return None
        imbalance = round((bid_vol - ask_vol) / total, 3)
        return imbalance
    except:
        return None


def get_funding_trend(symbol):
    """
    펀딩비 추세 분석 (글 핵심 신호)
    - 연속 음수 → 공매도 과다 → 숏스퀴즈 연료
    - 음수에서 0으로 수렴 → 공매도 항복 → 스퀴즈 마무리
    - 양수 전환 → 공매도 소멸, 롱 과다 → 고점 신호
    반환: (trend, neg_streak, pos_streak, reversal)
    """
    try:
        url = "https://fapi.binance.com/fapi/v1/fundingRate?symbol=" + symbol + "USDT&limit=20"
        r = _get(url, timeout=8)
        data = r.json()
        if not isinstance(data, list) or len(data) < 3:
            return None, 0, 0, False

        rates = [float(d['fundingRate']) for d in data]
        recent = rates[-5:]  # 최근 5개

        neg_streak = 0
        pos_streak = 0
        for rate in reversed(rates):
            if rate < -0.0001:
                neg_streak += 1
            else:
                break
        for rate in reversed(rates):
            if rate > 0.0003:
                pos_streak += 1
            else:
                break

        # 반전 감지: 이전엔 음수였다가 최근 양수로 전환
        was_neg = any(r < -0.0001 for r in rates[-8:-3])
        now_pos = recent[-1] > 0.0001
        reversal = was_neg and now_pos  # 공매도 소멸 → 고점 경고

        if neg_streak >= 3:
            trend = 'squeeze_fuel'   # 숏스퀴즈 연료 충분
        elif reversal:
            trend = 'top_signal'     # 고점 신호
        elif pos_streak >= 3:
            trend = 'long_crowded'   # 롱 과밀
        else:
            trend = 'neutral'

        return trend, neg_streak, pos_streak, reversal
    except:
        return None, 0, 0, False

def _klines(symbol, interval, limit):
    """kline 데이터 — Binance 차단 시 Bybit 폴백"""
    try:
        url = "https://fapi.binance.com/fapi/v1/klines?symbol=" + symbol + "USDT&interval=" + interval + "&limit=" + str(limit)
        r = _get(url, timeout=10)
        data = r.json()
        if isinstance(data, list) and data:
            return data
    except:
        pass
    if _BINANCE_BLOCKED:
        return _bybit_get_klines(symbol, interval, limit)
    return []

def get_rsi(symbol, period=14):
    try:
        klines = _klines(symbol, '1h', 100)
        closes = [float(k[4]) for k in klines]
        df = pd.Series(closes)
        delta = df.diff()
        gain = delta.where(delta > 0, 0).rolling(period).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(period).mean()
        rs = gain / loss
        rsi = 100 - (100 / (1 + rs))
        return round(rsi.iloc[-1], 2)
    except:
        return None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CVD + Taker Buy/Sell Ratio
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_taker_volume(symbol):
    try:
        url = "https://fapi.binance.com/futures/data/takerlongshortRatio?symbol=" + symbol + "USDT&period=1h&limit=24"
        r = _get(url, timeout=10)
        data = r.json()
        if not data:
            return None, None

        buy_vols = []
        sell_vols = []
        for d in data:
            buy_vols.append(float(d.get('buyVol', 0)))
            sell_vols.append(float(d.get('sellVol', 0)))

        total_buy = sum(buy_vols)
        total_sell = sum(sell_vols)
        taker_ratio = total_buy / total_sell if total_sell > 0 else 1.0

        recent_buy = sum(buy_vols[-4:])
        recent_sell = sum(sell_vols[-4:])
        recent_ratio = recent_buy / recent_sell if recent_sell > 0 else 1.0

        return round(taker_ratio, 3), round(recent_ratio, 3)
    except:
        return None, None

def get_cvd(symbol):
    try:
        klines = _klines(symbol, '1h', 24)

        cvd = 0
        cvd_values = []
        for k in klines:
            close = float(k[4])
            open_p = float(k[1])
            volume = float(k[5])
            if close >= open_p:
                cvd += volume
            else:
                cvd -= volume
            cvd_values.append(cvd)

        if len(cvd_values) < 2:
            return None, None

        cvd_now = cvd_values[-1]
        cvd_12h = cvd_values[-13] if len(cvd_values) >= 13 else cvd_values[0]
        cvd_direction = "up" if cvd_now > cvd_12h else "down"

        return round(cvd_now, 2), cvd_direction
    except:
        return None, None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 멀티 타임프레임 분석
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_multi_timeframe(symbol, include_short=False):
    result = {}
    intervals = [('4h', 50), ('1h', 50)]
    if include_short:
        intervals.append(('15m', 50))

    for interval, limit in intervals:
        try:
            klines = _klines(symbol, interval, limit)
            if not klines:
                continue

            closes = [float(k[4]) for k in klines]
            volumes = [float(k[5]) for k in klines]
            current = closes[-1]

            price_3 = closes[-4] if len(closes) >= 4 else closes[0]
            price_6 = closes[-7] if len(closes) >= 7 else closes[0]
            change_3 = round((current - price_3) / price_3 * 100, 2) if price_3 > 0 else 0
            change_6 = round((current - price_6) / price_6 * 100, 2) if price_6 > 0 else 0

            vol_recent = sum(volumes[-3:]) / 3 if len(volumes) >= 3 else 0
            vol_avg = sum(volumes[-12:]) / 12 if len(volumes) >= 12 else 1
            vol_ratio = round(vol_recent / vol_avg, 2) if vol_avg > 0 else 1

            df = pd.Series(closes)
            delta = df.diff()
            gain = delta.where(delta > 0, 0).rolling(14).mean()
            loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
            rs = gain / loss
            rsi = 100 - (100 / (1 + rs))
            rsi_val = round(rsi.iloc[-1], 1) if not pd.isna(rsi.iloc[-1]) else None

            result[interval] = {
                'change_3': change_3,
                'change_6': change_6,
                'vol_ratio': vol_ratio,
                'rsi': rsi_val,
            }
        except:
            continue

    return result


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# BTC 도미넌스 + 크립토 토탈
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

_last_overview = None  # 캐시 — 전부 실패 시 이전 값 반환

def get_market_overview():
    global _last_overview
    result = _get_market_overview_coingecko()
    if not result:
        result = _get_market_overview_cmc()
    if result:
        # 주요 코인 가격 (BTC/ETH/SOL/SUI/TON)
        prices = _get_major_prices()
        if prices:
            result.update(prices)
        # 알트 시즌 지수 (재보정 — CryptoRank 41 / CMC 48 기준에 맞춤)
        # 공식: 150 - 1.67 * btc_dom
        # BTC dom 65% → 41(CR 일치), 60% → 50, 55% → 58, 50% → 67
        btc_dom = result.get('btc_dominance', 50)
        alt_idx = max(0, min(100, round(150 - 1.67 * btc_dom)))
        result['alt_season_index'] = alt_idx
        # 알트시즌 히스토리 저장
        try:
            import state as _st
            _st.push_alt_season_history(alt_idx)
        except Exception:
            pass
        # 공포탐욕 지수 (무료 API)
        fng = _get_fear_greed()
        if fng:
            result.update(fng)
        _last_overview = result
    return result or _last_overview

# 주요 코인 목록 (Binance 선물 심볼)
_MAJOR_SYMBOLS = {
    'BTC':  ('btc_price',  'btc_change_24h'),
    'ETH':  ('eth_price',  'eth_change_24h'),
    'SOL':  ('sol_price',  'sol_change_24h'),
    'SUI':  ('sui_price',  'sui_change_24h'),
    'TON':  ('ton_price',  'ton_change_24h'),
}

def _get_major_prices():
    """BTC/ETH/SOL/SUI/TON 가격 + 24h 변동 한번에 조회"""
    try:
        # 선물(fapi) 우선, 없으면 스팟(api) 폴백
        symbols = [s + 'USDT' for s in _MAJOR_SYMBOLS]
        import urllib.parse
        encoded = urllib.parse.quote(str(symbols).replace("'", '"'))
        url = "https://api.binance.com/api/v3/ticker/24hr?symbols=" + encoded
        r = requests.get(url, timeout=8)
        items = r.json() if r.status_code == 200 else []
        if not isinstance(items, list):
            items = []

        result = {}
        for item in items:
            sym_full = item.get('symbol', '')
            sym = sym_full.replace('USDT', '')
            if sym not in _MAJOR_SYMBOLS:
                continue
            price_key, change_key = _MAJOR_SYMBOLS[sym]
            price = float(item.get('lastPrice', 0))
            change = round(float(item.get('priceChangePercent', 0)), 1)
            if price > 0:
                # 가격 포맷: BTC는 정수, 나머지는 소수점 유지
                result[price_key] = round(price, 1) if price >= 100 else round(price, 4) if price < 1 else round(price, 2)
                result[change_key] = change
        return result if result else None
    except:
        return None

def _get_btc_price():
    """하위호환용 — _get_major_prices 사용 권장"""
    r = _get_major_prices()
    if r:
        return {'btc_price': r.get('btc_price'), 'btc_change_24h': r.get('btc_change_24h')}
    return None

def _get_fear_greed():
    """공포탐욕 지수 — alternative.me 무료 API"""
    try:
        r = requests.get("https://api.alternative.me/fng/?limit=2", timeout=6)
        data = r.json().get('data', [])
        if not data:
            return None
        today = data[0]
        yesterday = data[1] if len(data) > 1 else None
        value = int(today.get('value', 50))
        label = today.get('value_classification', '')
        label_map = {
            'Extreme Fear': '극도공포', 'Fear': '공포',
            'Neutral': '중립', 'Greed': '탐욕', 'Extreme Greed': '극도탐욕'
        }
        label_kr = label_map.get(label, label)
        yesterday_val = int(yesterday['value']) if yesterday else None
        return {
            'fear_greed': value,
            'fear_greed_label': label_kr,
            'fear_greed_yesterday': yesterday_val,
        }
    except:
        return None


def _get_market_overview_coingecko():
    try:
        url = "https://api.coingecko.com/api/v3/global"
        r = _get(url, timeout=10)
        data = r.json().get('data', {})

        mc_pct = data.get('market_cap_percentage', {})
        btc_dom  = round(mc_pct.get('btc', 0), 1)
        eth_dom  = round(mc_pct.get('eth', 0), 1)
        usdt_dom = round(mc_pct.get('usdt', 0), 1)
        total_mc = data.get('total_market_cap', {}).get('usd', 0)
        total_mc_change = round(data.get('market_cap_change_percentage_24h_usd', 0), 1)

        if btc_dom == 0:
            return None

        total_txt = str(round(total_mc / 1_000_000_000_000, 2)) + "T" if total_mc >= 1_000_000_000_000 else str(round(total_mc / 1_000_000_000)) + "B"

        result = {
            'btc_dominance':      btc_dom,
            'eth_dominance':      eth_dom,
            'usdt_dominance':     usdt_dom,
            'total_market_cap':   total_txt,
            'total_mc_change_24h': total_mc_change,
            'btc_dom_change_24h': None,
            'eth_dom_change_24h': None,
        }
        return result
    except:
        return None

def _get_market_overview_cmc():
    try:
        headers = {'X-CMC_PRO_API_KEY': CMC_API_KEY}
        url = "https://pro-api.coinmarketcap.com/v1/global-metrics/quotes/latest"
        r = requests.get(url, headers=headers, timeout=10)
        data = r.json().get('data', {})

        btc_dom = round(data.get('btc_dominance', 0), 1)
        eth_dom = round(data.get('eth_dominance', 0), 1)
        btc_dom_chg = round(data.get('btc_dominance_24h_percentage_change', 0), 2)
        eth_dom_chg = round(data.get('eth_dominance_24h_percentage_change', 0), 2)
        quote = data.get('quote', {}).get('USD', {})
        total_mc = quote.get('total_market_cap', 0)
        total_mc_change = round(quote.get('total_market_cap_yesterday_percentage_change', 0), 1)

        if btc_dom == 0:
            return None

        total_txt = str(round(total_mc / 1_000_000_000_000, 2)) + "T" if total_mc >= 1_000_000_000_000 else str(round(total_mc / 1_000_000_000)) + "B"

        return {
            'btc_dominance': btc_dom,
            'eth_dominance': eth_dom,
            'btc_dom_change_24h': btc_dom_chg if btc_dom_chg != 0 else None,
            'eth_dom_change_24h': eth_dom_chg if eth_dom_chg != 0 else None,
            'total_market_cap': total_txt,
            'total_mc_change_24h': total_mc_change,
        }
    except:
        return None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 롱/숏 TOP5
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_long_short_top5(symbols):
    ratios = []
    for sym in symbols:
        try:
            lr = get_long_short_ratio(sym)
            if lr is not None:
                ratios.append((sym, lr))
        except:
            continue

    ratios.sort(key=lambda x: x[1])
    short_heavy = ratios[:5]
    long_heavy = ratios[-5:]
    long_heavy.reverse()

    return long_heavy, short_heavy


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 차트 데이터 (일봉)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_chart_data(symbol):
    try:
        klines = _klines(symbol, '1d', 180)
        if not klines:
            return {}

        closes = [float(k[4]) for k in klines]
        highs = [float(k[2]) for k in klines]
        lows = [float(k[3]) for k in klines]
        volumes = [float(k[5]) for k in klines]
        current = closes[-1]

        ath = max(highs)
        atl = min(lows)
        ath_drawdown = (ath - current) / ath * 100 if ath > 0 else 0

        price_24h_ago = closes[-2] if len(closes) >= 2 else current
        price_change_24h = (current - price_24h_ago) / price_24h_ago * 100 if price_24h_ago > 0 else 0

        price_7d_ago = closes[-8] if len(closes) >= 8 else current
        price_change_7d = (current - price_7d_ago) / price_7d_ago * 100 if price_7d_ago > 0 else 0

        vol_30d_avg = sum(volumes[-30:]) / 30 if len(volumes) >= 30 else None
        vol_7d_avg = sum(volumes[-7:]) / 7 if len(volumes) >= 7 else None
        vol_current = volumes[-1]
        volume_dryup = (vol_7d_avg / vol_30d_avg) if (vol_7d_avg and vol_30d_avg and vol_30d_avg > 0) else None
        volume_spike = (vol_current / vol_7d_avg) if (vol_7d_avg and vol_7d_avg > 0) else None

        position = round((current - atl) / (ath - atl) * 100, 1) if ath != atl else None

        # 30일 데이터
        recent_highs = highs[-30:] if len(highs) >= 30 else highs
        recent_lows = lows[-30:] if len(lows) >= 30 else lows
        recent_high_30d = max(recent_highs)
        recent_low_30d = min(recent_lows)
        recent_pump_ratio = round(recent_high_30d / recent_low_30d, 2) if recent_low_30d > 0 else 1
        cooldown_from_recent = round((recent_high_30d - current) / recent_high_30d * 100, 1) if recent_high_30d > 0 else 0

        vol_3d_avg = sum(volumes[-3:]) / 3 if len(volumes) >= 3 else None
        vol_trend = round(vol_3d_avg / vol_7d_avg, 2) if (vol_3d_avg and vol_7d_avg and vol_7d_avg > 0) else None

        # 7일 지지/저항
        recent_7d_lows = lows[-7:] if len(lows) >= 7 else lows
        recent_7d_highs = highs[-7:] if len(highs) >= 7 else highs
        low_7d = min(recent_7d_lows)
        high_7d = max(recent_7d_highs)
        move_from_low = round(current / low_7d, 2) if low_7d > 0 else 1

        prior_highs = []
        for i in range(max(0, len(highs) - 180), len(highs) - 7):
            prior_highs.append(highs[i])
        prior_resistance = max(prior_highs) if prior_highs else ath

        # 30일 가격 변화
        price_30d_ago = closes[-31] if len(closes) >= 31 else closes[0]
        price_change_30d = (current - price_30d_ago) / price_30d_ago * 100 if price_30d_ago > 0 else 0

        # 거래량-가격 다이버전스 (가격 하락 + 거래량 증가 = 매집)
        vol_price_divergence = False
        if len(closes) >= 7 and len(volumes) >= 7:
            price_falling = price_change_7d < -5
            vol_increasing = vol_7d_avg and vol_30d_avg and vol_7d_avg > vol_30d_avg * 1.2
            if price_falling and vol_increasing:
                vol_price_divergence = True

        # OBV 패턴 (누적 거래량)
        obv_trend = None
        if len(closes) >= 14:
            obv = 0
            obv_values = []
            for i in range(1, len(closes)):
                if closes[i] > closes[i - 1]:
                    obv += volumes[i]
                elif closes[i] < closes[i - 1]:
                    obv -= volumes[i]
                obv_values.append(obv)
            if len(obv_values) >= 7:
                obv_7d = obv_values[-1] - obv_values[-8]
                obv_prev = obv_values[-8] - obv_values[-15] if len(obv_values) >= 15 else 0
                if obv_7d > 0 and price_change_7d < 0:
                    obv_trend = 'accumulation'
                elif obv_7d < 0 and price_change_7d > 0:
                    obv_trend = 'distribution'
                elif obv_7d > 0:
                    obv_trend = 'bullish'

        # ── 바닥 지속성 메트릭 (며칠째 바닥 신호가 유지되는지) ──
        # 거래량 고갈 지속일수
        vol_dryup_days = 0
        if len(volumes) >= 30 and vol_30d_avg and vol_30d_avg > 0:
            for i in range(len(volumes) - 1, max(len(volumes) - 31, -1), -1):
                window_start = max(0, i - 6)
                window_avg = sum(volumes[window_start:i + 1]) / (i + 1 - window_start)
                if window_avg < vol_30d_avg * 0.6:
                    vol_dryup_days += 1
                else:
                    break

        # 가격 저점권 지속일수 (ATH 대비 70%+ 하락 상태 유지)
        price_bottom_days = 0
        if ath > 0:
            for i in range(len(closes) - 1, max(len(closes) - 31, -1), -1):
                dd = (ath - closes[i]) / ath
                if dd >= 0.60:
                    price_bottom_days += 1
                else:
                    break

        # RSI 저점권 지속 (일봉 RSI < 45 유지일수)
        rsi_bottom_days = 0
        if len(closes) >= 20:
            df_c = pd.Series(closes)
            delta_c = df_c.diff()
            gain_c = delta_c.where(delta_c > 0, 0).rolling(14).mean()
            loss_c = (-delta_c.where(delta_c < 0, 0)).rolling(14).mean()
            rs_c = gain_c / loss_c
            rsi_daily = 100 - (100 / (1 + rs_c))
            for i in range(len(rsi_daily) - 1, max(len(rsi_daily) - 15, -1), -1):
                if not pd.isna(rsi_daily.iloc[i]) and rsi_daily.iloc[i] < 45:
                    rsi_bottom_days += 1
                else:
                    break

        # 거래량 계단 패턴 (최근 3일 > 이전 3일 > 그 이전 3일 — 점진적 증가)
        vol_staircase = False
        if len(volumes) >= 9:
            v1 = sum(volumes[-9:-6]) / 3
            v2 = sum(volumes[-6:-3]) / 3
            v3 = sum(volumes[-3:]) / 3
            if v1 > 0 and v2 > v1 * 1.1 and v3 > v2 * 1.1:
                vol_staircase = True

        return {
            'ath_drawdown': round(ath_drawdown, 1),
            'ath_price': ath,
            'price_change_24h': round(price_change_24h, 1),
            'price_change_7d': round(price_change_7d, 1),
            'price_change_30d': round(price_change_30d, 1),
            'recent_high_30d': recent_high_30d,
            'volume_dryup': round(volume_dryup, 3) if volume_dryup else None,
            'volume_spike': round(volume_spike, 2) if volume_spike else None,
            'volume_trend': vol_trend,
            'price_position': position,
            'current_price': current,
            'recent_pump_ratio': recent_pump_ratio,
            'cooldown_from_recent': cooldown_from_recent,
            'low_7d': low_7d,
            'high_7d': high_7d,
            'low_30d': recent_low_30d,
            'move_from_low': move_from_low,
            'prior_resistance': prior_resistance,
            'vol_price_divergence': vol_price_divergence,
            'obv_trend': obv_trend,
            'vol_dryup_days': vol_dryup_days,
            'price_bottom_days': price_bottom_days,
            'rsi_bottom_days': rsi_bottom_days,
            'vol_staircase': vol_staircase,
            **_calc_volume_profile(highs, lows, volumes, current),
        }
    except:
        return {}


def _calc_volume_profile(highs: list, lows: list, volumes: list, current: float,
                          n_buckets: int = 24) -> dict:
    """
    최근 30일 볼륨 프로파일 — 주요 지지/저항 레벨 계산.
    고가-저가 사이에 거래량을 균등 분배하여 가격대별 볼륨 집계.
    """
    try:
        h30 = highs[-30:] if len(highs) >= 30 else highs
        l30 = lows[-30:]  if len(lows)  >= 30 else lows
        v30 = volumes[-30:] if len(volumes) >= 30 else volumes

        p_min = min(l30)
        p_max = max(h30)
        if p_max <= p_min:
            return {}

        bucket_size = (p_max - p_min) / n_buckets
        buckets = [0.0] * n_buckets

        for lo, hi, vol in zip(l30, h30, v30):
            candle_range = hi - lo or bucket_size * 0.01
            for b in range(n_buckets):
                b_lo = p_min + b * bucket_size
                b_hi = b_lo + bucket_size
                overlap = max(0.0, min(hi, b_hi) - max(lo, b_lo))
                buckets[b] += vol * (overlap / candle_range)

        # Point of Control (거래량 최고 버킷)
        poc_idx = buckets.index(max(buckets))
        poc = p_min + (poc_idx + 0.5) * bucket_size

        # 상위 5개 레벨
        sorted_b = sorted(enumerate(buckets), key=lambda x: -x[1])
        key_levels = sorted(
            [p_min + (i + 0.5) * bucket_size for i, _ in sorted_b[:5]]
        )

        # 현재가 기준 가장 가까운 레벨
        nearest = min(key_levels, key=lambda p: abs(p - current))
        dist_pct = (current - nearest) / nearest * 100 if nearest > 0 else 0

        # 지지: 현재가 아래에서 볼륨 높은 레벨 (5% 이내)
        supports = [p for p in key_levels if p < current and (current - p) / current < 0.08]
        near_support = bool(supports and (current - supports[-1]) / current < 0.05)

        # 저항: 현재가 위에서 볼륨 높은 레벨 (8% 이내)
        resistances = [p for p in key_levels if p > current and (p - current) / current < 0.08]
        near_resistance = bool(resistances)

        return {
            'vol_poc':        round(poc, 6),
            'vol_key_levels': [round(p, 6) for p in key_levels[:3]],
            'vol_near_support':    near_support,
            'vol_near_resistance': near_resistance,
            'vol_dist_to_poc_pct': round(dist_pct, 1),
        }
    except:
        return {}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 펌핑 단계 분류 (LAB 버그 수정: 7d 폭등 고려)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def detect_phase(signals):
    price_24h = signals.get('price_change_24h', 0) or 0
    price_7d = signals.get('price_change_7d', 0) or 0
    vol_spike = signals.get('volume_spike', 0) or 0
    vol_trend = signals.get('volume_trend', 1) or 1
    funding = signals.get('funding_rate', 0) or 0
    oi_change = signals.get('oi_change', 0) or 0
    long_ratio = signals.get('long_ratio')
    move_x = signals.get('move_from_low', 1) or 1

    # 펌핑 중인가?
    is_pumping = (
        (price_24h > 20 and vol_spike > 2) or
        price_24h > 40 or
        (price_7d > 80 and move_x >= 2.5)  # LAB 수정: 7일 폭등이면 펌핑
    )

    if not is_pumping:
        return 'bottom'

    heat = 0

    if funding >= 0.001:
        heat += 1
    if funding >= 0.003:
        heat += 1

    if oi_change is not None and oi_change < -0.05:
        heat += 1
    if oi_change is not None and oi_change < -0.15:
        heat += 1

    if vol_trend is not None and vol_trend < 0.7:
        heat += 1

    if long_ratio is not None and long_ratio > 0.55:
        heat += 1

    if move_x >= 10:
        heat += 1

    # 7d 폭등 후 횡보 (24h 약함) → 이미 많이 간 상태
    if price_7d > 100 and price_24h < 10:
        heat += 1

    if heat >= 3:
        return 'pump_late'
    if heat >= 2 or move_x >= 5 or price_24h > 50:
        return 'pump_mid'
    return 'pump_early'


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TP/SL 계산 (TP 4단계: $300M/$500M/$1B/$3B)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_supply(symbol):
    if symbol in supply_cache:
        return supply_cache[symbol]
    try:
        headers = {'X-CMC_PRO_API_KEY': CMC_API_KEY}
        url = "https://pro-api.coinmarketcap.com/v2/cryptocurrency/quotes/latest?symbol=" + symbol + "&convert=USD"
        r = _get(url, headers=headers, timeout=10)
        data = r.json().get('data', {})
        if not data:
            return None
        coin = list(data.values())[0]
        if isinstance(coin, list):
            coin = coin[0]
        result = {
            'circulating': coin.get('circulating_supply', 0) or 0,
            'total': coin.get('total_supply', 0) or 0,
            'max': coin.get('max_supply', 0) or 0,
        }
        supply_cache[symbol] = result
        return result
    except:
        return None

def fmt_price(price):
    if price >= 100:
        return str(round(price, 2))
    elif price >= 1:
        return str(round(price, 3))
    elif price >= 0.01:
        return str(round(price, 4))
    else:
        return str(round(price, 6))

def fmt_mc(mc):
    if mc >= 1_000_000_000:
        return str(round(mc / 1_000_000_000, 2)) + "B"
    return str(round(mc / 1_000_000)) + "M"

def calculate_targets(signals, phase, symbol):
    current = signals.get('current_price', 0) or 0
    low_7d = signals.get('low_7d', current) or current
    move_x = signals.get('move_from_low', 1) or 1
    funding = signals.get('funding_rate', 0) or 0
    oi_change = signals.get('oi_change', 0) or 0

    if current <= 0:
        return None

    supply_data = get_supply(symbol)
    circ = supply_data.get('circulating', 0) if supply_data else 0

    if not circ or circ <= 0:
        return None

    current_mc = current * circ

    # TP 4단계 — 시총 tier 기반 동적 배수
    # 소형알트(<$30M): 상승 여력 크므로 공격적 배수
    # 중소형($30M-$100M): 중간 배수
    # 중형($100M-$500M): 보수적 배수
    # 대형(>$500M): 매우 보수적
    if current_mc < 30_000_000:
        tp1_x, tp2_x, tp3_x, tp4_x = 2.0, 4.0, 8.0, 15.0
        tier_label = "소형알트"
    elif current_mc < 100_000_000:
        tp1_x, tp2_x, tp3_x, tp4_x = 1.5, 2.5, 4.0, 7.0
        tier_label = "중소형"
    elif current_mc < 500_000_000:
        tp1_x, tp2_x, tp3_x, tp4_x = 1.3, 1.8, 2.5, 4.0
        tier_label = "중형"
    else:
        tp1_x, tp2_x, tp3_x, tp4_x = 1.2, 1.5, 2.0, 3.0
        tier_label = "대형"

    tp1_mc = current_mc * tp1_x
    tp2_mc = current_mc * tp2_x
    tp3_mc = current_mc * tp3_x
    tp4_mc = current_mc * tp4_x

    tp1 = tp1_mc / circ
    tp2 = tp2_mc / circ
    tp3 = tp3_mc / circ
    tp4 = tp4_mc / circ

    # SL
    if phase == 'trigger':
        sl = low_7d * 0.90
        strategy = "방아쇠 단계 | 소량 선진입 or 펌핑 확인 후 진입"
    elif phase == 'pump_early':
        sl = low_7d * 0.93
        strategy = "진입 가능 | 분할 매수 추천"
    elif phase == 'pump_mid':
        sl = current * 0.78
        strategy = "보유 유지 | TP1에서 30% 익절"
        if oi_change is not None and oi_change < -0.05:
            strategy = "OI 감소 주의 | 분할 익절 시작"
    elif phase == 'pump_late':
        sl = current * 0.88
        tp4 = None
        tp4_mc = None
        strategy = "🚨 추격 금지 | 보유자 50%+ 익절"
        if funding >= 0.003:
            strategy = "🚨🚨 즉시 익절 | 펀딩비 극단 과열"
    else:
        return None

    targets = {
        'current_mc': current_mc,
        'mcap_tier': tier_label,
        'circulating': circ,
        'sl': round(sl, 6),
        'sl_pct': round((sl - current) / current * 100, 1),
        'tp1': round(tp1, 6),
        'tp1_pct': round((tp1 - current) / current * 100, 1),
        'tp1_mc': tp1_mc,
        'tp2': round(tp2, 6),
        'tp2_pct': round((tp2 - current) / current * 100, 1),
        'tp2_mc': tp2_mc,
        'tp3': round(tp3, 6),
        'tp3_pct': round((tp3 - current) / current * 100, 1),
        'tp3_mc': tp3_mc,
        'move_x': move_x,
        'strategy': strategy,
    }
    if tp4 and tp4_mc:
        targets['tp4'] = round(tp4, 6)
        targets['tp4_pct'] = round((tp4 - current) / current * 100, 1)
        targets['tp4_mc'] = tp4_mc

    return targets


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 진입 타이밍 점수 (지지선 근접 + MTF RSI 수렴 + 거래량 계단)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def calculate_entry_timing(signals):
    score = 0
    timing_signals = []

    current = signals.get('current_price', 0) or 0
    low_7d = signals.get('low_7d', 0) or 0
    low_30d = signals.get('low_30d', 0) or 0

    # ① 지지선 근접도 (7일/30일 저점 대비 현재가 위치)
    if current > 0 and low_7d > 0:
        pct_from_7d_low = (current - low_7d) / low_7d
        if pct_from_7d_low <= 0.03:
            score += 12
            timing_signals.append("📍 7일 저점 근접 (+" + str(round(pct_from_7d_low * 100, 1)) + "%)")
        elif pct_from_7d_low <= 0.08:
            score += 6
            timing_signals.append("📍 7일 저점 부근 (+" + str(round(pct_from_7d_low * 100, 1)) + "%)")

    if current > 0 and low_30d > 0:
        pct_from_30d_low = (current - low_30d) / low_30d
        if pct_from_30d_low <= 0.05:
            score += 10
            timing_signals.append("📍 30일 저점 근접 (+" + str(round(pct_from_30d_low * 100, 1)) + "%)")
        elif pct_from_30d_low <= 0.12:
            score += 4
            timing_signals.append("📍 30일 저점 부근 (+" + str(round(pct_from_30d_low * 100, 1)) + "%)")

    # ② MTF RSI 수렴 (4h RSI 낮은데 1h RSI 반등 시작 = 타이밍)
    mtf = signals.get('mtf', {})
    rsi_4h = mtf.get('4h', {}).get('rsi')
    rsi_1h = mtf.get('1h', {}).get('rsi')
    rsi_main = signals.get('rsi')

    if rsi_4h is not None and rsi_1h is not None:
        if rsi_4h <= 35 and rsi_1h >= 40 and rsi_1h <= 55:
            score += 15
            timing_signals.append("🎯 MTF RSI 수렴 (4h:" + str(rsi_4h) + " → 1h:" + str(rsi_1h) + " 반등)")
        elif rsi_4h <= 40 and rsi_1h > rsi_4h:
            score += 8
            timing_signals.append("🎯 MTF RSI 회복 (4h:" + str(rsi_4h) + " → 1h:" + str(rsi_1h) + ")")
    elif rsi_main is not None and rsi_main <= 30:
        score += 6
        timing_signals.append("🎯 RSI 극과매도: " + str(rsi_main))

    # ③ 거래량 계단 패턴 (점진적 증가 = 세력 매집)
    if signals.get('vol_staircase'):
        score += 10
        timing_signals.append("📶 거래량 계단 상승 (점진 매집)")

    # ④-b 피보나치 되돌림 (30일 고점→저점 기준)
    high_30d = signals.get('recent_high_30d', 0) or 0
    low_30d  = signals.get('low_30d', 0) or 0
    if current > 0 and high_30d > 0 and low_30d > 0 and high_30d > low_30d * 1.3:
        move = high_30d - low_30d
        fib_382 = high_30d - move * 0.382
        fib_500 = high_30d - move * 0.500
        fib_618 = high_30d - move * 0.618
        fib_786 = high_30d - move * 0.786
        margin  = 0.05  # 5% 오차 허용

        if abs(current - fib_382) / max(fib_382, 1e-9) <= margin:
            score += 14
            timing_signals.append("📐 피보 38.2% 지지 $" + _fmt_fib(fib_382) + " (강한 추세 유지)")
        elif abs(current - fib_500) / max(fib_500, 1e-9) <= margin:
            score += 10
            timing_signals.append("📐 피보 50% 지지 $" + _fmt_fib(fib_500) + " (중간 되돌림)")
        elif abs(current - fib_618) / max(fib_618, 1e-9) <= margin:
            score += 6
            timing_signals.append("📐 피보 61.8% 지지 $" + _fmt_fib(fib_618) + " (황금비율)")
        elif abs(current - fib_786) / max(fib_786, 1e-9) <= margin:
            score += 3
            timing_signals.append("📐 피보 78.6% 지지 $" + _fmt_fib(fib_786) + " (깊은 되돌림)")

    # ④ 1h 거래량 깨어남 (MTF 거래량 비율)
    vol_ratio_1h = mtf.get('1h', {}).get('vol_ratio', 1)
    if vol_ratio_1h >= 1.5:
        score += 8
        timing_signals.append("📶 1h 거래량 깨어남: " + str(vol_ratio_1h) + "배")
    elif vol_ratio_1h >= 1.2:
        score += 4
        timing_signals.append("📶 1h 거래량 증가: " + str(vol_ratio_1h) + "배")

    return min(50, score), timing_signals


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 방아쇠 감지 — 100점 만점
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def detect_trigger(signals):
    score = 0
    trigger_signals = []
    is_second = False

    funding  = signals.get('funding_rate', 0) or 0
    oi_change = signals.get('oi_change', 0) or 0
    long_ratio = signals.get('long_ratio')
    vol_spike  = signals.get('volume_spike', 0) or 0
    vol_dry    = signals.get('volume_dryup')
    price_24h  = signals.get('price_change_24h', 0) or 0
    taker_ratio = signals.get('taker_ratio')
    cvd_dir    = signals.get('cvd_direction')
    obv_trend  = signals.get('obv_trend')

    # ① 숏 과밀 (공매도 연료)
    if long_ratio is not None and long_ratio <= 0.42:
        score += 20
        trigger_signals.append("숏 과밀: 롱" + str(round(long_ratio * 100, 1)) + "%")
    elif long_ratio is not None and long_ratio <= 0.45:
        score += 12
        trigger_signals.append("숏 비중: 롱" + str(round(long_ratio * 100, 1)) + "%")

    # ② 숏스퀴즈 연료 (펀딩 지속 음수)
    f_trend = signals.get('funding_trend')
    f_neg_streak = signals.get('funding_neg_streak', 0) or 0
    if f_trend == 'squeeze_fuel' and f_neg_streak >= 5:
        score += 18
        trigger_signals.append("🔥 숏스퀴즈 연료 (펀딩 음수 " + str(f_neg_streak) + "연속)")
    elif f_trend == 'squeeze_fuel' and f_neg_streak >= 3:
        score += 10
        trigger_signals.append("⚡ 펀딩 음수 " + str(f_neg_streak) + "회")

    # ③ 펀딩비 상태
    if funding < -0.0003:
        score += 14
        trigger_signals.append("펀딩비 음수: " + str(round(funding * 100, 4)) + "%")
    elif -0.0003 <= funding < 0.0005:
        score += 7
        trigger_signals.append("펀딩비 중립: " + str(round(funding * 100, 4)) + "%")

    # ④ OI 증가 (신규 포지션 유입)
    if oi_change is not None and oi_change >= 0.05:
        score += 14
        trigger_signals.append("OI 증가: +" + str(round(oi_change * 100, 1)) + "%")
    elif oi_change is not None and oi_change >= 0.02:
        score += 7
        trigger_signals.append("OI 소폭 증가: +" + str(round(oi_change * 100, 1)) + "%")

    # ⑤ 오더북 매수벽 (TWAP 매집 패턴)
    imbalance = signals.get('orderbook_imbalance')
    if imbalance is not None and imbalance >= 0.4:
        score += 12
        trigger_signals.append("📊 매수벽 강함 (오더북 " + str(round((imbalance + 1) / 2 * 100)) + "% 매수)")

    # ⑥ 거래량 깨어남 (가격 안 오르고 거래량 증가)
    if vol_spike is not None and vol_spike >= 1.3 and price_24h < 15:
        score += 12
        trigger_signals.append("거래량 깨어남: " + str(vol_spike) + "배")

    # ⑦ OBV 매집 패턴 (가격↓ 거래량↑)
    if obv_trend == 'accumulation':
        score += 10
        trigger_signals.append("OBV 매집 (가격↓거래량↑)")

    # ⑧ Taker 매수 우세
    if taker_ratio is not None and taker_ratio >= 1.15:
        score += 8
        trigger_signals.append("Taker매수: " + str(taker_ratio) + "배")

    # ⑨ CVD 상승 (누적 매수압력)
    if cvd_dir == 'up' and price_24h < 10:
        score += 6
        trigger_signals.append("CVD 상승")

    # ━━━━ Arkham 온체인 ━━━━
    net_flow_72h = signals.get('net_flow_72h', 0) or 0
    sm_buying    = signals.get('smart_money_buying', False)
    sm_pct       = signals.get('smart_money_pct', 0) or 0
    sm_names     = signals.get('smart_money_names', [])

    # ⑩ 72h 거래소 순유출 (고래 거래소 밖으로 = 매집)
    if net_flow_72h > 500_000:
        score += 18
        trigger_signals.append("🐋 72h 순유출 $" + str(round(net_flow_72h / 1000)) + "K (강한 매집)")
    elif net_flow_72h > 100_000:
        score += 10
        trigger_signals.append("🐋 72h 순유출 $" + str(round(net_flow_72h / 1000)) + "K (매집)")
    elif signals.get('whale_accumulating'):   # Arkham 없어도 GoPlus 감지
        score += 8
        trigger_signals.append("🐋 고래 매집 중")

    # ⑪ 스마트머니 매수 (Arkham — 펀드/VC 진입)
    if sm_buying:
        score += 14
        trigger_signals.append("💎 스마트머니 매수 포착")

    # ⑫ 스마트머니 보유 비율 (홀더 분석)
    if sm_pct >= 5:
        score += 10
        names_txt = ", ".join(sm_names[:2]) if sm_names else "VC/펀드"
        trigger_signals.append("💎 스마트머니 보유 " + str(sm_pct) + "% (" + names_txt + ")")
    elif sm_pct >= 2:
        score += 5
        trigger_signals.append("💎 스마트머니 보유 " + str(sm_pct) + "%")

    # dump_warning = 온체인 위험 신호 → 방아쇠 점수 약화
    if signals.get('dump_warning'):
        score -= 10
        trigger_signals.append("⚠️ 거래소 입금 감지 (매집 신호 약화)")

    # ── 2차 펌핑 보너스 ──
    recent_pump = signals.get('recent_pump_ratio', 1) or 1
    cooldown    = signals.get('cooldown_from_recent', 0) or 0

    if recent_pump >= 3:
        score += 20
        trigger_signals.append("🔄 30일내 " + str(recent_pump) + "배 이력 (세력 검증)")
        is_second = True
    elif recent_pump >= 2:
        score += 12
        trigger_signals.append("🔄 30일내 " + str(recent_pump) + "배 변동")
        is_second = True

    if is_second and cooldown >= 50:
        score += 10
        trigger_signals.append("쿨다운 -" + str(round(cooldown)) + "%")
    elif is_second and cooldown >= 30:
        score += 6
        trigger_signals.append("쿨다운 -" + str(round(cooldown)) + "%")

    if is_second and vol_dry is not None and vol_dry <= 0.5:
        score += 6
        trigger_signals.append("거래량 바닥권")

    # ── 진입 타이밍 점수 통합 ──
    timing_score, timing_sigs = calculate_entry_timing(signals)
    score += timing_score
    trigger_signals.extend(timing_sigs)

    return min(100, max(0, score)), trigger_signals, is_second


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 끝물 감지 — 100점 만점
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def detect_exhaustion(signals):
    score = 0
    signals_list = []

    price_7d     = signals.get('price_change_7d', 0) or 0
    price_24h    = signals.get('price_change_24h', 0) or 0
    funding      = signals.get('funding_rate', 0) or 0
    funding_prev = signals.get('funding_prev', 0) or 0
    oi_change    = signals.get('oi_change', 0) or 0
    vol_trend    = signals.get('volume_trend', 1) or 1
    long_ratio   = signals.get('long_ratio')
    cvd_dir      = signals.get('cvd_direction')
    taker_ratio  = signals.get('taker_ratio')

    # ① 거래소 대량 입금 (가장 강한 신호)
    if signals.get('dump_warning'):
        score += 20
        signals_list.append("🚨 거래소 대량 입금")

    # ② 펀딩비 과열
    if funding >= 0.005:
        score += 18
        signals_list.append("펀딩비 극과열: " + str(round(funding * 100, 3)) + "%")
    elif funding >= 0.002:
        score += 12
        signals_list.append("펀딩비 과열: " + str(round(funding * 100, 3)) + "%")
    elif funding >= 0.001:
        score += 6
        signals_list.append("펀딩비 상승: " + str(round(funding * 100, 3)) + "%")

    # ③ 펀딩 반전 — 공매도 소멸 = 고점 핵심 신호
    if signals.get('funding_reversal'):
        score += 16
        signals_list.append("🔴 펀딩 음수→양수 반전 (공매도 소멸)")

    # ④ Arkham: 스마트머니 매도 (가장 확실한 끝물)
    if signals.get('smart_money_selling'):
        score += 16
        signals_list.append("💎 스마트머니 매도 포착")

    # ⑤ OI 급감 + 가격 고점 (고래 청산)
    if oi_change is not None and oi_change < -0.15 and price_24h > 5:
        score += 14
        signals_list.append("OI 급감+가격 고점 (고래 청산)")
    elif oi_change is not None and oi_change < -0.10 and price_24h > 0:
        score += 8
        signals_list.append("OI 감소+가격 상승")

    # ⑥ 롱 극과밀 (연료 소진)
    if long_ratio is not None and long_ratio > 0.60:
        score += 14
        signals_list.append("롱 극과밀: " + str(round(long_ratio * 100, 1)) + "% (연료 소진)")
    elif long_ratio is not None and long_ratio > 0.55:
        score += 8
        signals_list.append("롱 과밀: " + str(round(long_ratio * 100, 1)) + "%")

    # ⑦ 7일 폭등
    if price_7d >= 500:
        score += 14
        signals_list.append("7일 " + str(round(price_7d)) + "% 폭등")
    elif price_7d >= 200:
        score += 8
        signals_list.append("7일 " + str(round(price_7d)) + "% 급등")

    # ⑧ Volume/OI 극단 (조작/스퀴즈 막판 의심)
    vol_oi = signals.get('volume_oi_ratio')
    if vol_oi is not None:
        if vol_oi >= 20:
            score += 12
            signals_list.append("⚠️ Volume/OI " + str(vol_oi) + "배 (정상 3~8배, 조작 의심)")
        elif vol_oi >= 10:
            score += 6
            signals_list.append("Volume/OI " + str(vol_oi) + "배 (과열)")

    # ⑨ Arkham: 72h 대량 거래소 순유입 (dump_warning과 별개로 규모 확인)
    net_flow_72h = signals.get('net_flow_72h', 0) or 0
    if net_flow_72h < -500_000:
        score += 12
        signals_list.append("⛓️ 72h 대규모 거래소 유입 $" + str(round(abs(net_flow_72h) / 1000)) + "K")
    elif net_flow_72h < -200_000 and not signals.get('dump_warning'):
        score += 7
        signals_list.append("⛓️ 72h 거래소 유입 $" + str(round(abs(net_flow_72h) / 1000)) + "K")

    # ⑩ 오더북 매도벽 (분배 중)
    imbalance = signals.get('orderbook_imbalance')
    if imbalance is not None and imbalance <= -0.4:
        score += 10
        signals_list.append("📊 매도벽 강함 (오더북 " + str(round((1 - imbalance) / 2 * 100)) + "% 매도)")

    # ⑪ 거래량 급감 (매수 소진)
    if vol_trend is not None and vol_trend < 0.5 and price_7d > 50:
        score += 10
        signals_list.append("거래량 급감 (매수 소진)")

    # ⑫ Arkham 전반 위험 (온체인 종합)
    arkham_score = signals.get('arkham_score', 0) or 0
    if arkham_score <= -20:
        score += 8
        signals_list.append("⛓️ 온체인 위험 (아캄 점수 " + str(arkham_score) + ")")
    elif arkham_score <= -10:
        score += 4

    # ⑬ 펀딩비 급등 (가속)
    if funding > 0 and funding_prev is not None and funding_prev > 0 and funding > funding_prev * 2:
        score += 8
        signals_list.append("펀딩비 급등 중")

    # ⑭ CVD 하락 (매도압력)
    if cvd_dir == 'down' and price_24h > 0:
        score += 6
        signals_list.append("CVD 하락 (매도압력)")

    # ⑮ Taker 매도 우세
    if taker_ratio is not None and taker_ratio < 0.85:
        score += 6
        signals_list.append("Taker 매도: " + str(taker_ratio))

    return min(100, max(0, score)), signals_list


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 바닥 스코어 — 100점 만점
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def calculate_score(signals):
    chart_score = 0
    onchain_score = 0
    chart_signals = []
    onchain_signals = []

    # ── 차트 신호 (가중치 합계 ~110, 실전 동시달성 어려워 자연스럽게 캡) ──
    funding = signals.get('funding_rate', 0) or 0
    if funding <= FUNDING_RATE_THRESHOLD:
        chart_score += SIGNAL_WEIGHTS['funding_rate']   # 15
        chart_signals.append("펀딩비: " + str(round(funding, 4)))

    oi_change = signals.get('oi_change')
    if oi_change and oi_change >= OI_CHANGE_THRESHOLD:
        chart_score += SIGNAL_WEIGHTS['oi_increase']    # 12
        chart_signals.append("OI증가: +" + str(round(oi_change * 100, 1)) + "%")

    long_ratio = signals.get('long_ratio')
    if long_ratio and long_ratio <= LONGRATIO_THRESHOLD:
        chart_score += SIGNAL_WEIGHTS['long_short_ratio']  # 12
        chart_signals.append("롱비율: " + str(round(long_ratio * 100, 1)) + "% (숏과밀)")

    rsi = signals.get('rsi')
    if rsi and rsi <= RSI_THRESHOLD:
        chart_score += SIGNAL_WEIGHTS['rsi_oversold']   # 12
        chart_signals.append("RSI: " + str(rsi))

    ath_dd = signals.get('ath_drawdown')
    if ath_dd and ath_dd >= ATH_DRAWDOWN_THRESHOLD * 100:
        chart_score += SIGNAL_WEIGHTS['ath_drawdown']   # 12
        chart_signals.append("ATH낙폭: -" + str(ath_dd) + "%")

    vol_dry = signals.get('volume_dryup')
    if vol_dry and vol_dry <= VOLUME_DRYUP_THRESHOLD:
        chart_score += SIGNAL_WEIGHTS['volume_dryup']   # 10
        chart_signals.append("거래량고갈: " + str(round(vol_dry * 100)) + "%")

    vol_spk = signals.get('volume_spike')
    if vol_spk and vol_spk >= VOLUME_SPIKE_THRESHOLD:
        chart_score += SIGNAL_WEIGHTS['volume_spike']   # 10
        chart_signals.append("거래량스파이크: " + str(vol_spk) + "배")

    obv_trend = signals.get('obv_trend')
    if obv_trend == 'accumulation':
        chart_score += 10
        chart_signals.append("OBV 매집 패턴")

    if signals.get('vol_price_divergence'):
        chart_score += 8
        chart_signals.append("거래량-가격 다이버전스")

    cvd_dir = signals.get('cvd_direction')
    if cvd_dir == 'up':
        chart_score += 5
        chart_signals.append("CVD 상승")

    taker_ratio = signals.get('taker_ratio')
    if taker_ratio and taker_ratio >= 1.1:
        chart_score += 5
        chart_signals.append("Taker매수: " + str(taker_ratio) + "배")

    # ── 바닥 지속성 보너스 (며칠째 바닥인지 가중치) ──
    persistence_bonus = 0
    f_neg_streak = signals.get('funding_neg_streak', 0) or 0
    vol_dryup_days = signals.get('vol_dryup_days', 0) or 0
    price_bottom_days = signals.get('price_bottom_days', 0) or 0
    rsi_bottom_days = signals.get('rsi_bottom_days', 0) or 0

    if f_neg_streak >= 8:
        persistence_bonus += 8
        chart_signals.append("⏳ 펀딩 음수 " + str(f_neg_streak) + "연속 (장기 바닥)")
    elif f_neg_streak >= 5:
        persistence_bonus += 5
        chart_signals.append("⏳ 펀딩 음수 " + str(f_neg_streak) + "연속")

    if vol_dryup_days >= 10:
        persistence_bonus += 6
        chart_signals.append("⏳ 거래량 고갈 " + str(vol_dryup_days) + "일 지속")
    elif vol_dryup_days >= 5:
        persistence_bonus += 3
        chart_signals.append("⏳ 거래량 고갈 " + str(vol_dryup_days) + "일")

    if price_bottom_days >= 14:
        persistence_bonus += 6
        chart_signals.append("⏳ 저점권 " + str(price_bottom_days) + "일 유지")
    elif price_bottom_days >= 7:
        persistence_bonus += 3
        chart_signals.append("⏳ 저점권 " + str(price_bottom_days) + "일")

    if rsi_bottom_days >= 5:
        persistence_bonus += 5
        chart_signals.append("⏳ RSI 저점 " + str(rsi_bottom_days) + "일 지속")
    elif rsi_bottom_days >= 3:
        persistence_bonus += 3
        chart_signals.append("⏳ RSI 저점 " + str(rsi_bottom_days) + "일")

    chart_score += persistence_bonus

    # ── 온체인 신호 ──
    top10 = signals.get('top10_concentration')
    if top10:
        if top10 >= 80:
            onchain_score += 25
            onchain_signals.append("홀더집중: 상위10개 " + str(top10) + "% (극집중)")
        elif top10 >= 60:
            onchain_score += 15
            onchain_signals.append("홀더집중: 상위10개 " + str(top10) + "%")

    has_arkham = signals.get('has_arkham_data', False)
    arkham_score = signals.get('arkham_score', 0)
    arkham_sigs  = signals.get('arkham_signals', [])

    if has_arkham:
        # Arkham 데이터 있음 → arkham_score 0이어도 시그널은 반영
        onchain_score += arkham_score
        onchain_signals.extend(arkham_sigs)
        # dump_warning은 arkham_score 안에 이미 반영됨 → 이중 패널티 방지
    else:
        # Arkham 없음 → GoPlus 폴백
        if signals.get('whale_accumulating'):
            onchain_score += 20
            onchain_signals.append("🐋 고래 매집")
        if signals.get('whale_distributing'):
            onchain_score += 20
            onchain_signals.append("⚡ 고래 분배 (펌핑 준비)")
        if signals.get('dump_warning'):
            onchain_score -= 20
            onchain_signals.append("🚨 거래소 대량 입금")

    sm_pct   = signals.get('smart_money_pct', 0) or 0
    sm_names = signals.get('smart_money_names', [])
    if sm_pct >= 5:
        onchain_score += 20
        names_txt = ", ".join(sm_names[:3]) if sm_names else "VC/펀드"
        onchain_signals.append("💎 스마트머니 " + str(sm_pct) + "% (" + names_txt + ")")
    elif sm_pct >= 2:
        onchain_score += 10
        onchain_signals.append("💎 스마트머니 " + str(sm_pct) + "%")
    elif sm_pct >= 0.5 and sm_names:
        onchain_score += 5
        onchain_signals.append("💎 스마트머니 " + str(sm_pct) + "% (" + ", ".join(sm_names[:2]) + ")")

    total_score = chart_score + onchain_score
    triggered = chart_signals + onchain_signals

    return min(100, total_score), chart_score, onchain_score, triggered, chart_signals, onchain_signals


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 시간대별 변동률 (랭킹용)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def get_timeframe_changes(symbol):
    """
    15m / 1h / 4h / 24h 변동률 반환
    반환: {'15m': float, '1h': float, '4h': float, '24h': float, 'price': float}
    """
    result = {}
    try:
        # 1h klines 5개 → 1h(1봉), 4h(4봉) 변동
        klines_1h = _klines(symbol, '1h', 5)
        if klines_1h and len(klines_1h) >= 2:
            curr = float(klines_1h[-1][4])
            result['price'] = curr
            prev_1h = float(klines_1h[-2][4])
            result['1h'] = round((curr - prev_1h) / prev_1h * 100, 2) if prev_1h > 0 else 0
            if len(klines_1h) >= 5:
                prev_4h = float(klines_1h[-5][4])
                result['4h'] = round((curr - prev_4h) / prev_4h * 100, 2) if prev_4h > 0 else 0

        # 15m klines 2개 → 최근 15분 변동
        klines_15m = _klines(symbol, '15m', 2)
        if klines_15m and len(klines_15m) >= 2:
            c = float(klines_15m[-1][4])
            p = float(klines_15m[-2][4])
            result['15m'] = round((c - p) / p * 100, 2) if p > 0 else 0

        # 24h ticker
        url = "https://fapi.binance.com/fapi/v1/ticker/24hr?symbol=" + symbol + "USDT"
        r = _get(url, timeout=5)
        data = r.json()
        if 'priceChangePercent' in data:
            result['24h'] = round(float(data['priceChangePercent']), 2)
        if 'lastPrice' in data and 'price' not in result:
            result['price'] = float(data['lastPrice'])
    except:
        pass
    return result


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 폭락 감지
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def detect_crash(signals):
    """
    폭락 감지
    반환: (is_crashing, crash_phase, crash_signals)
    crash_phase: 'crash_panic' (패닉셀) | 'crash_bleed' (지속하락) | 'crash_watch' (하락감지)
    """
    price_24h   = signals.get('price_change_24h', 0) or 0
    price_7d    = signals.get('price_change_7d', 0) or 0
    vol_spike   = signals.get('volume_spike', 0) or 0
    funding     = signals.get('funding_rate', 0) or 0
    long_ratio  = signals.get('long_ratio')
    dump_warning = signals.get('dump_warning', False)
    oi_change   = signals.get('oi_change', 0) or 0
    cvd_dir     = signals.get('cvd_direction')
    taker_ratio = signals.get('taker_ratio')

    is_crashing = (
        (price_24h <= -20 and vol_spike >= 2) or
        price_24h <= -35 or
        (price_7d <= -50 and price_24h <= -10)
    )
    if not is_crashing:
        return False, None, []

    crash_signals = []
    danger = 0

    # 낙폭 규모
    if price_24h <= -35:
        danger += 2
        crash_signals.append("24h " + str(round(price_24h, 1)) + "% 폭락")
    elif price_24h <= -20:
        danger += 1
        crash_signals.append("24h " + str(round(price_24h, 1)) + "% 급락")

    if price_7d <= -60:
        danger += 2
        crash_signals.append("7d " + str(round(price_7d, 1)) + "% 폭락")
    elif price_7d <= -40:
        danger += 1
        crash_signals.append("7d " + str(round(price_7d, 1)) + "% 급락")

    # 거래량 (패닉셀 여부)
    if vol_spike >= 3:
        danger += 1
        crash_signals.append("거래량 " + str(vol_spike) + "배 (패닉셀)")
    elif vol_spike >= 1.5:
        crash_signals.append("거래량 " + str(vol_spike) + "배 증가")

    # 거래소 입금 (덤프 진행 중)
    if dump_warning:
        danger += 2
        crash_signals.append("🚨 거래소 대량 입금 (덤프 진행)")

    # 펀딩/롱비율 (추가 청산 위험)
    if funding >= 0.002:
        danger += 1
        crash_signals.append("펀딩 양수 과열 (롱 청산 캐스케이드 위험)")
    elif funding >= 0.0005:
        crash_signals.append("펀딩 양수 (롱 잔존)")

    if long_ratio is not None and long_ratio > 0.58:
        danger += 1
        crash_signals.append("롱 과밀 " + str(round(long_ratio * 100, 1)) + "% (강제청산 위험)")

    # OI 급감 (대량 청산)
    if oi_change < -0.15:
        danger += 1
        crash_signals.append("OI 급감 " + str(round(oi_change * 100, 1)) + "% (청산 중)")

    # CVD/Taker 매도압력
    if cvd_dir == 'down':
        crash_signals.append("CVD 하락 (매도압력 지속)")
    if taker_ratio is not None and taker_ratio < 0.8:
        crash_signals.append("Taker 매도 우세 " + str(taker_ratio))

    # 스마트머니 매도 (온체인)
    if signals.get('smart_money_selling'):
        danger += 1
        crash_signals.append("💎 스마트머니 매도 포착")

    if danger >= 5:
        phase = 'crash_panic'   # 패닉셀 — 절대 진입 금지
    elif danger >= 3:
        phase = 'crash_bleed'   # 지속 하락 — 관망
    else:
        phase = 'crash_watch'   # 하락 감지 — 주시

    return True, phase, crash_signals


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 진입 신뢰도 등급 (A/B/C) — 바닥+방아쇠+타이밍+끝물 종합
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def calculate_entry_grade(phase, bottom_score, trigger_score, entry_timing_score, exhaust_score, is_second, prev_grade=''):
    """
    진입 등급 계산.
    prev_grade: 이전 스캔 등급 (score_history에서 가져옴).
    A등급 확인제: 이전 스캔이 A- 이상이어야 A 인정.
    처음 A조건 충족 시 → A- (다음 스캔에서도 A조건 유지 시 → A).
    """
    if phase in ('pump_late', 'crash_panic', 'crash_bleed'):
        return 'D', '진입 금지'

    if phase == 'pump_mid':
        if exhaust_score >= 50:
            return 'D', '끝물 위험 — 익절 구간'
        return 'C', '보유 유지 — 신규 진입 비추'

    # bottom / trigger / pump_early
    positive = 0

    # 바닥 점수 기여
    if bottom_score >= 60:
        positive += 3
    elif bottom_score >= 40:
        positive += 2
    elif bottom_score >= 25:
        positive += 1

    # 방아쇠 점수 기여
    if trigger_score >= 65:
        positive += 3
    elif trigger_score >= 45:
        positive += 2
    elif trigger_score >= 30:
        positive += 1

    # 진입 타이밍 기여
    if entry_timing_score >= 30:
        positive += 2
    elif entry_timing_score >= 15:
        positive += 1

    # 2차 펌핑 보너스
    if is_second:
        positive += 1

    # 끝물 페널티
    if exhaust_score >= 40:
        positive -= 2
    elif exhaust_score >= 25:
        positive -= 1

    if positive >= 7:
        # ── A등급 2회 확인제 ──
        # 이전 스캔이 A- 이상이어야 A 인정. 처음 A조건 충족이면 A-로 강등.
        if prev_grade in ('A', 'A-'):
            return 'A', '확신 진입 — 분할 매수 적극 추천 (2회 확인)'
        else:
            return 'A-', '강한 신호 — 다음 스캔 유지 시 A 확정 (첫 확인)'
    elif positive >= 5:
        return 'A-', '강한 신호 — 분할 매수 추천'
    elif positive >= 4:
        return 'B+', '양호 — 소량 선진입 가능'
    elif positive >= 3:
        return 'B', '관심 — 소량 시험 매수'
    elif positive >= 2:
        return 'C+', '약한 신호 — 추가 확인 필요'
    else:
        return 'C', '관망 — 신호 부족'


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 코인 종합 분석
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def analyze_coin(symbol, include_short_tf=False):
    signals = {}

    funding, funding_prev, funding_avg, funding_streak = get_funding_rate(symbol)
    signals['funding_rate'] = funding
    signals['funding_prev'] = funding_prev
    signals['funding_avg'] = funding_avg
    signals['funding_positive_streak'] = funding_streak
    signals['oi'], signals['oi_change'] = get_open_interest(symbol)
    signals['long_ratio'] = get_long_short_ratio(symbol)
    signals['futures_spot_ratio'] = get_volume_ratio(symbol)
    signals['rsi'] = get_rsi(symbol)
    chart = get_chart_data(symbol)
    signals.update(chart)

    # CVD + Taker
    signals['taker_ratio'], signals['taker_ratio_recent'] = get_taker_volume(symbol)
    signals['cvd'], signals['cvd_direction'] = get_cvd(symbol)

    # Volume/OI 비율 (조작 감지)
    signals['volume_oi_ratio'] = get_volume_oi_ratio(symbol)

    # 오더북 불균형 (TWAP 매집 감지)
    signals['orderbook_imbalance'] = get_orderbook_imbalance(symbol)

    # 펀딩비 추세 (숏스퀴즈 연료/고점 감지)
    signals['funding_trend'], signals['funding_neg_streak'], signals['funding_pos_streak'], signals['funding_reversal'] = get_funding_trend(symbol)

    # 멀티타임프레임
    mtf = get_multi_timeframe(symbol, include_short=include_short_tf)
    signals['mtf'] = mtf

    # 시총 조회 → 온체인에 전달 (동적 임계값 산출)
    mcap = get_market_cap(symbol)
    signals['market_cap'] = mcap

    # 온체인 데이터 (시총 기반 동적 분석)
    onchain = analyze_onchain(symbol, mcap=mcap)
    signals.update(onchain)

    # 메타 (섹터 / 체인) — CMC 캐시 재사용, 추가 API 호출 없음
    meta = get_coin_meta(symbol)
    # 섹터 수동 오버라이드 적용
    try:
        import blacklist as _bl
        _sector_ov = _bl.get_sector_override(symbol)
        if _sector_ov:
            meta = dict(meta) if meta else {}
            meta['sector'] = _sector_ov
    except Exception:
        pass

    phase = detect_phase(signals)
    total, chart_score, onchain_score, triggered, chart_signals, onchain_signals = calculate_score(signals)
    trigger_score, trigger_signals, is_second = detect_trigger(signals)
    entry_timing_score, entry_timing_signals = calculate_entry_timing(signals)
    exhaust_score, exhaust_signals = detect_exhaustion(signals)
    is_crash, crash_phase, crash_signals = detect_crash(signals)

    if phase == 'bottom' and trigger_score >= 50:
        phase = 'trigger'

    targets = None
    if phase in ('trigger', 'pump_early', 'pump_mid', 'pump_late'):
        targets = calculate_targets(signals, phase, symbol)

    # ── 소셜 점수 보정 ──
    try:
        from social import analyze_social
        _social = analyze_social(symbol)
    except Exception:
        _social = {}
    social_adj      = _social.get('social_adj', 0) or 0
    social_signals  = _social.get('social_signals', [])
    galaxy_score    = _social.get('galaxy_score', 0)
    social_spike    = _social.get('social_spike', False)
    if social_adj:
        total = max(0, total + social_adj)

    # ── 볼륨 클러스터 점수 보정 ──
    vol_near_support    = signals.get('vol_near_support', False)
    vol_near_resistance = signals.get('vol_near_resistance', False)
    vol_cluster_adj = 0
    vol_cluster_signals = []
    if vol_near_support and phase in ('bottom', 'trigger'):
        vol_cluster_adj += 5
        vol_cluster_signals.append('📊 볼륨 지지구간')
        total = min(130, total + vol_cluster_adj)
    if vol_near_resistance:
        vol_cluster_signals.append('🧱 볼륨 저항구간')

    # ── BTC 상관도 점수 보정 (entry_grade 계산 전에 total에 반영) ──
    _market_ov = signals.get('_market_overview', {}) or {}
    _btc_24h = _market_ov.get('btc_change_24h', 0) or 0
    _price_24h_chg = signals.get('price_change_24h', 0) or 0
    btc_adj = 0
    if _btc_24h >= 5 and _price_24h_chg >= 0:
        btc_adj = -8   # BTC 강세장에 올라탄 상승 → 바닥 신호 할인
    elif _btc_24h <= -5 and phase in ('bottom', 'trigger'):
        btc_adj = -5   # BTC 하락장 + 바닥 신호 → 신중하게 디스카운트
    if btc_adj:
        total = max(0, total + btc_adj)

    # ── 신호 보너스 (감지 신호 → 점수 반영, 최대 130pt) ──
    # 수렴 사전계산 (entry_grade 계산 전에 total 반영하기 위함)
    bonus_adj = 0
    bonus_signals = []
    _cond_bottom  = total >= 55
    _cond_trigger = trigger_score >= 55
    _cond_timing  = entry_timing_score >= 20
    _cond_persist = (signals.get('vol_dryup_days', 0) or 0) >= 5 or (signals.get('funding_neg_streak', 0) or 0) >= 5
    _cond_ok = sum([_cond_bottom, _cond_trigger, _cond_timing, _cond_persist])
    if phase in ('bottom', 'trigger'):
        if _cond_ok >= 4:
            bonus_adj += 10
            bonus_signals.append('💥4중수렴 +10')
        elif _cond_ok >= 3:
            bonus_adj += 7
            bonus_signals.append('⚡삼중수렴 +7')

    # OI 이상 (가격 안 움직이는데 OI 급증 → 비공개 포지셔닝)
    _oi_chg = signals.get('oi_change', 0) or 0
    _pr_24h = signals.get('price_change_24h', 0) or 0
    if _oi_chg >= 0.20 and abs(_pr_24h) < 5:
        bonus_adj += 5
        bonus_signals.append('📈OI이상 +5')

    # 고래 매집
    if signals.get('whale_accumulating', False):
        bonus_adj += 7
        bonus_signals.append('🐋고래매집 +7')

    # 스마트머니 매수
    if signals.get('smart_money_buying', False):
        bonus_adj += 5
        bonus_signals.append('💎SM매수 +5')

    # 펀딩 음수 연속 (≥5회) — 강제 청산 압력 해소 임박
    if (signals.get('funding_neg_streak', 0) or 0) >= 5:
        bonus_adj += 5
        bonus_signals.append('💰펀딩음수 +5')

    # OBV 매집 추세
    if signals.get('obv_trend') == 'accumulation':
        bonus_adj += 4
        bonus_signals.append('OBV매집 +4')

    # 거래량 계단식 상승
    if signals.get('vol_staircase', False):
        bonus_adj += 3
        bonus_signals.append('📶계단식 +3')

    base_score = total  # 보너스 전 원점수 (표시용: "base_score + bonus_adj")
    if bonus_adj > 0:
        total = min(total + bonus_adj, 130)

    # ── 이전 스캔 대비 변화 감지 (grade 계산 전에 먼저 조회) ──
    score_diff = get_score_diff(symbol, total, trigger_score, exhaust_score)
    prev_grade = score_diff.get('prev_grade', '') if score_diff else ''

    entry_grade, entry_advice = calculate_entry_grade(
        phase, total, trigger_score, entry_timing_score, exhaust_score, is_second,
        prev_grade=prev_grade
    )

    momentum = None
    momentum_signals = []
    if score_diff:
        bd = score_diff['bottom_diff']
        td = score_diff['trigger_diff']
        ed = score_diff['exhaust_diff']
        mins = score_diff['age_min']
        if bd >= 15 or td >= 20:
            momentum = 'strengthening'
            if bd >= 15:
                momentum_signals.append("📈 바닥 +" + str(bd) + "pt (" + str(mins) + "분전 대비)")
            if td >= 20:
                momentum_signals.append("📈 방아쇠 +" + str(td) + "pt")
        elif bd <= -15 or td <= -20:
            momentum = 'weakening'
            if bd <= -15:
                momentum_signals.append("📉 바닥 " + str(bd) + "pt")
            if td <= -20:
                momentum_signals.append("📉 방아쇠 " + str(td) + "pt")
        if ed >= 20:
            momentum = 'exhausting'
            momentum_signals.append("🔥 끝물 +" + str(ed) + "pt (과열 가속)")
        if prev_grade and entry_grade != prev_grade:
            momentum_signals.append("등급 " + prev_grade + " → " + entry_grade)

    update_score_history(symbol, total, trigger_score, exhaust_score, entry_grade)
    update_phase_history(symbol, phase, total, trigger_score, entry_grade)

    # ── 수렴 알림 (bonus_adj 계산 시 사전 계산한 _cond_ok 재사용) ──
    convergence = None
    convergence_signals = []
    conv_level = 0       # 실제 수렴 중수 (3 또는 4)
    conv_met   = []      # 충족된 조건 목록 (UI 표시용)
    conv_miss  = []      # 미충족 조건 목록
    if phase in ('bottom', 'trigger') and _cond_ok >= 3:
        conv_level = _cond_ok
        convergence = 'triple' if _cond_ok >= 4 else 'double'
        convergence_signals.append("💥 4중 수렴 — 최고 신뢰도 진입" if _cond_ok >= 4 else "⚡ 삼중 수렴 — 강한 진입 신호")
        convergence_signals.append("바닥" + str(total) + " | 방아쇠" + str(trigger_score) + " | 타이밍" + str(entry_timing_score))
        # 조건별 충족/미충족
        if _cond_bottom:  conv_met.append('바닥 ' + str(total) + 'pt')
        else:             conv_miss.append('바닥 ' + str(total) + 'pt')
        if _cond_trigger: conv_met.append('방아쇠 ' + str(trigger_score) + 'pt')
        else:             conv_miss.append('방아쇠 ' + str(trigger_score) + 'pt')
        if _cond_timing:  conv_met.append('타이밍 ' + str(entry_timing_score) + 'pt')
        else:             conv_miss.append('타이밍 ' + str(entry_timing_score) + 'pt')
        if _cond_persist: conv_met.append('지속성')
        else:             conv_miss.append('지속성')

    # ── OI 이상 감지 (bonus_adj 계산 시 사전 계산한 변수 재사용) ──
    oi_anomaly = (_oi_chg >= 0.20 and abs(_pr_24h) < 5)

    # ── 페이즈 전환 감지 ──
    prev_phase, cur_phase = get_phase_transition(symbol)
    phase_transition = None
    if prev_phase and cur_phase and prev_phase != cur_phase:
        phase_transition = prev_phase + ' → ' + cur_phase

    # ── 포스트펌프 수렴 감지 (3-2) ──
    pp_score, is_post_pump, pp_sub, pp_reasons = detect_post_pump_consolidation(signals)

    # ── 설거지 코인 감지 (kline 기반 180일 한정 — main.py에서 CryptoRank로 재검증) ──
    # 180일 kline ATH + 현재 시총으로 1차 판단 (CryptoRank 없을 때 fallback)
    _ath_dd_pct    = signals.get('ath_drawdown', 0) or 0
    _current_mcap  = signals.get('market_cap', 0) or 0
    _ath_mcap_est  = (_current_mcap / (1.0 - _ath_dd_pct / 100.0)) if 0 < _ath_dd_pct < 100 and _current_mcap > 0 else 0
    is_washed_out  = _ath_mcap_est >= 1_000_000_000 and _ath_dd_pct >= 70

    # ── 자연어 이유/근거 생성 (4-2) — 임시 결과 dict 구성 후 호출 ──
    _tmp_r = {
        'phase': phase, 'score': total, 'trigger_score': trigger_score,
        'exhaust_score': exhaust_score, 'entry_timing_score': entry_timing_score,
        'entry_grade': entry_grade, 'is_second': is_second,
        'signals': signals, 'targets': targets,
    }
    try:
        reason_text = generate_reason_text(_tmp_r)
    except Exception:
        reason_text = ''

    return {
        'symbol': symbol,
        'phase': phase,
        'score': total,
        'chart_score': chart_score,
        'onchain_score': onchain_score,
        'triggered': triggered,
        'chart_signals': chart_signals,
        'onchain_signals': onchain_signals,
        'signals': signals,
        'trigger_score': trigger_score,
        'trigger_signals': trigger_signals,
        'is_second': is_second,
        'entry_timing_score': entry_timing_score,
        'entry_timing_signals': entry_timing_signals,
        'exhaust_score': exhaust_score,
        'exhaust_signals': exhaust_signals,
        'crash_phase': crash_phase,
        'crash_signals': crash_signals,
        'targets': targets,
        'entry_grade': entry_grade,
        'grade_confirmed': prev_grade in ('A', 'A-') and entry_grade == 'A',
        'prev_grade': prev_grade,
        'is_washed_out': is_washed_out,       # 설거지 코인 플래그
        'ath_mcap_est': round(_ath_mcap_est),  # ATH 시총 추정치 (UI 표시용)
        'entry_advice': entry_advice,
        'momentum': momentum,
        'momentum_signals': momentum_signals,
        'convergence': convergence,
        'convergence_signals': convergence_signals,
        'conv_level': conv_level,   # 수렴 중수 (3 또는 4, 없으면 0)
        'conv_met':   conv_met,     # 충족 조건 목록
        'conv_miss':  conv_miss,    # 미충족 조건 목록
        'reason_text': reason_text,
        'post_pump_score': pp_score,
        'is_post_pump': is_post_pump,
        'post_pump_sub': pp_sub,
        'post_pump_reasons': pp_reasons,
        'oi_anomaly': oi_anomaly,
        'btc_adj': btc_adj,
        'base_score': base_score,
        'bonus_adj': bonus_adj,
        'bonus_signals': bonus_signals,
        'phase_transition': phase_transition,
        'chain': meta.get('chain', ''),
        'sector': meta.get('sector', ''),
        # 소셜
        'social_adj':      social_adj,
        'social_signals':  social_signals,
        'galaxy_score':    galaxy_score,
        'social_spike':    social_spike,
        # 볼륨 클러스터
        'vol_cluster_adj':     vol_cluster_adj,
        'vol_cluster_signals': vol_cluster_signals,
        'vol_near_support':    vol_near_support,
        'vol_near_resistance': vol_near_resistance,
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 유틸: 피보나치 가격 포맷
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _fmt_fib(price):
    if price >= 100: return str(round(price, 1))
    if price >= 1:   return str(round(price, 3))
    return str(round(price, 5))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 포스트펌프 수렴 감지 (3-2)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def detect_post_pump_consolidation(signals):
    """
    1차 펌핑 후 횡보/수렴 중 감지 — "테스트펌핑 → 조정 → 재진입" 패턴
    반환: (pp_score, is_consolidating, sub_phase, reasons)
      sub_phase: 'fib_support' | 'tight_range' | 'reaccum' | None
    """
    recent_pump   = signals.get('recent_pump_ratio', 1) or 1
    cooldown      = signals.get('cooldown_from_recent', 0) or 0
    current       = signals.get('current_price', 0) or 0
    high_30d      = signals.get('recent_high_30d', 0) or 0
    low_30d       = signals.get('low_30d', 0) or 0
    price_7d      = signals.get('price_change_7d', 0) or 0
    vol_dryup_d   = signals.get('vol_dryup_days', 0) or 0
    vol_dryup     = signals.get('volume_dryup')
    rsi           = signals.get('rsi')
    funding       = signals.get('funding_rate', 0) or 0
    convergence   = signals.get('convergence')
    obv_trend     = signals.get('obv_trend')

    # 전제 조건: 30일 내 최소 60% 상승 이력 + 현재 조정 15% 이상
    if recent_pump < 1.6 or cooldown < 15:
        return 0, False, None, []

    score   = 0
    reasons = []

    # ① 펌핑 이력 자체 (세력 존재 확인)
    score += 10
    reasons.append(f"30일내 {recent_pump:.1f}배 펌핑 이력")

    # ② 피보나치 되돌림 구간 판별
    fib_sub = None
    if high_30d > 0 and low_30d > 0 and high_30d > low_30d * 1.1 and current > 0:
        move    = high_30d - low_30d
        fib_236 = high_30d - move * 0.236
        fib_382 = high_30d - move * 0.382
        fib_500 = high_30d - move * 0.500
        fib_618 = high_30d - move * 0.618
        fib_786 = high_30d - move * 0.786
        signals['_fib_382'] = round(fib_382, 6)
        signals['_fib_618'] = round(fib_618, 6)

        if current >= fib_236 * 0.95:
            score += 14; reasons.append(f"피보 23.6% 이상 — 강한 추세 유지 (${_fmt_fib(fib_236)} 위)")
            fib_sub = 'tight_range'
        elif current >= fib_382 * 0.95:
            score += 12; reasons.append(f"피보 38.2% 구간 — 강한 지지 (${_fmt_fib(fib_382)})")
            fib_sub = 'fib_support'
        elif current >= fib_500 * 0.95:
            score += 8;  reasons.append(f"피보 50% 구간 — 중간 지지 (${_fmt_fib(fib_500)})")
            fib_sub = 'fib_support'
        elif current >= fib_618 * 0.95:
            score += 4;  reasons.append(f"피보 61.8% 구간 — 깊은 되돌림 (${_fmt_fib(fib_618)})")
            fib_sub = 'fib_support'
        else:
            score -= 5;  reasons.append(f"피보 78.6% 이하 — 추세 약화 가능")

    # ③ 횡보/수렴 중 확인
    if abs(price_7d) < 8:
        score += 12; reasons.append(f"7d {price_7d:+.1f}% 횡보 (수렴 중)")
    elif abs(price_7d) < 18:
        score += 6;  reasons.append(f"7d {price_7d:+.1f}% (소폭 수렴)")

    # ④ 거래량 고갈 (매도 소진)
    if vol_dryup_d >= 7:
        score += 10; reasons.append(f"거래량 {vol_dryup_d}일 고갈 — 매도 소진, 바닥 다지기")
    elif vol_dryup_d >= 4:
        score += 5;  reasons.append(f"거래량 {vol_dryup_d}일 감소")
    elif vol_dryup and vol_dryup < 0.7:
        score += 3;  reasons.append("거래량 감소 중")

    # ⑤ RSI 중립 (재매집 최적 구간)
    if rsi is not None:
        if 35 <= rsi <= 55:
            score += 8;  reasons.append(f"RSI {rsi} — 중립권 (재진입 적기)")
        elif rsi < 35:
            score += 5;  reasons.append(f"RSI {rsi} — 과매도 접근 (과매도 눌림)")
        elif rsi > 65:
            score -= 5;  reasons.append(f"RSI {rsi} — 고점권 (과열)")

    # ⑥ 펀딩 정상화 (너무 뜨겁지 않음)
    if -0.001 <= funding <= 0.001:
        score += 5;  reasons.append(f"펀딩 {funding*100:.4f}% 중립 — 과열 없음")

    # ⑦ OBV 매집 패턴 (가격 내려가도 거래량 올라감)
    if obv_trend == 'accumulation':
        score += 8;  reasons.append("OBV 매집 추세 — 가격↓거래량↑ (세력 흡수)")

    # ⑧ 수렴 신호 (BB 스퀴즈)
    if convergence in ('triple', 'double'):
        score += 10; reasons.append("BB 수렴 감지 — 폭발적 움직임 임박")

    is_pp = score >= 25
    # 서브페이즈 결정
    sub = None
    if is_pp:
        if obv_trend == 'accumulation' or vol_dryup_d >= 7:
            sub = 'reaccum'   # 재매집 (가장 강한 신호)
        elif fib_sub == 'tight_range':
            sub = 'tight_range'
        elif fib_sub:
            sub = 'fib_support'

    return min(60, score), is_pp, sub, reasons


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 자연어 이유/근거 텍스트 생성 (4-1~4-4)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def generate_reason_text(r):
    """
    scan_coin() 결과 r에서 한국어 이유/근거 텍스트 생성
    AI 없이 룰 기반으로 생성 — 참고용
    """
    phase         = r.get('phase', '')
    score         = r.get('score', 0)
    trigger_score = r.get('trigger_score', 0)
    exhaust_score = r.get('exhaust_score', 0)
    timing_score  = r.get('entry_timing_score', 0)
    entry_grade   = r.get('entry_grade', '')
    is_second     = r.get('is_second', False)
    s             = r.get('signals', {})

    lines = []

    # ── 1. 현재 페이즈 요약 ──
    phase_desc = {
        'bottom':     f'바닥 매집 단계 (바닥점수 {score}점)',
        'trigger':    f'방아쇠 발화 조건 (방아쇠 {trigger_score}점)',
        'pump_early': '초기 펌핑 시작 — 진입 가능 구간',
        'pump_mid':   '중기 펌핑 진행 중 — TP 관리',
        'pump_late':  '끝물 경고 구간 — 신규 진입 금지',
        'exhausted':  '끝물/분배 확정 — 청산 검토',
        'crashing':   '급락 진행 중 — 대응 우선',
    }
    lines.append("📌 " + phase_desc.get(phase, phase))
    if is_second:
        lines.append("🔄 1차 펌핑 후 조정 완료 — 2차 재진입 구간")

    # ── 2. 핵심 근거 (데이터 기반) ──
    key = []
    funding    = s.get('funding_rate', 0) or 0
    f_streak   = s.get('funding_neg_streak', 0) or 0
    oi         = s.get('oi_change', 0) or 0
    lr         = s.get('long_ratio')
    rsi        = s.get('rsi')
    ath_dd     = s.get('ath_drawdown', 0) or 0
    vol_dry_d  = s.get('vol_dryup_days', 0) or 0
    net_flow   = s.get('net_flow_72h', 0) or 0
    recent_pump = s.get('recent_pump_ratio', 1) or 1
    cooldown   = s.get('cooldown_from_recent', 0) or 0
    mcap       = s.get('market_cap', 0) or 0

    if funding < -0.0003:
        key.append(f"펀딩비 {funding*100:.4f}% 음수 — 숏 과밀, 숏스퀴즈 연료 누적")
    elif funding > 0.003:
        key.append(f"펀딩비 {funding*100:.3f}% 과열 — 롱 청산 위험")

    if f_streak >= 5:
        key.append(f"펀딩 음수 {f_streak}회 연속 — 장기 매도 포화 상태")
    elif f_streak >= 3:
        key.append(f"펀딩 음수 {f_streak}회 연속 유지")

    if oi > 0.08:
        key.append(f"OI {oi*100:.1f}% 증가 — 신규 포지션 강하게 유입")
    elif oi > 0.03:
        key.append(f"OI {oi*100:.1f}% 증가 — 매수 포지션 진입 중")
    elif oi < -0.12:
        key.append(f"OI {oi*100:.1f}% 급감 — 대량 청산 발생")

    if lr is not None and lr <= 0.42:
        key.append(f"롱비율 {lr*100:.1f}% — 공매도 과밀, 숏스퀴즈 발동 조건")
    elif lr is not None and lr > 0.62:
        key.append(f"롱비율 {lr*100:.1f}% — 롱 극과밀, 청산 캐스케이드 위험")

    if rsi is not None and rsi <= 28:
        key.append(f"RSI {rsi} — 극과매도 (기술적 반등 거의 확실)")
    elif rsi is not None and rsi <= 35:
        key.append(f"RSI {rsi} — 과매도 구간 (반등 조건 형성)")
    elif rsi is not None and rsi >= 78:
        key.append(f"RSI {rsi} — 과매수 (고점 위험)")

    if ath_dd >= 85:
        key.append(f"ATH 대비 -{ath_dd:.0f}% — 사실상 역대 최저점")
    elif ath_dd >= 70:
        key.append(f"ATH 대비 -{ath_dd:.0f}% — 깊은 눌림 구간")

    if vol_dry_d >= 10:
        key.append(f"거래량 {vol_dry_d}일 연속 고갈 — 매도 완전 소진")
    elif vol_dry_d >= 5:
        key.append(f"거래량 {vol_dry_d}일 고갈 — 매도세 약화")

    if net_flow > 500_000:
        key.append(f"72h 거래소 순유출 ${net_flow/1000:.0f}K — 고래 이동 포착")
    elif net_flow < -500_000:
        key.append(f"72h 거래소 순유입 ${abs(net_flow)/1000:.0f}K — 덤프 경계")

    if recent_pump >= 2 and cooldown >= 25:
        key.append(f"30일내 {recent_pump:.1f}배 이후 -{cooldown:.0f}% 조정 완료")

    if s.get('vol_staircase'):
        key.append("거래량 계단 상승 — 세력이 3~5일에 걸쳐 점진 매집 중")

    if s.get('whale_accumulating'):
        key.append("고래 매집 감지 — 대형 주소가 지속 매수 중")

    if s.get('smart_money_buying'):
        sm_names = s.get('smart_money_names', [])
        tag = ' (' + ', '.join(sm_names[:2]) + ')' if sm_names else ''
        key.append(f"스마트머니 매수 포착{tag}")

    if s.get('dump_warning'):
        key.append("거래소 대량 입금 감지 — 세력 덤프 경계")

    # 시총 기반 상승 여력
    if mcap > 0:
        mcap_m = mcap / 1_000_000
        if mcap_m < 30:
            key.append(f"시총 ${mcap_m:.0f}M 소형 — 10~50배 상승 잠재력 있음")
        elif mcap_m < 200:
            key.append(f"시총 ${mcap_m:.0f}M 중소형 — 3~10배 상승 가능")
        elif mcap_m < 1000:
            key.append(f"시총 ${mcap_m:.0f}M 중형 — 2~3배 상승 현실적")

    # MTF RSI
    mtf = s.get('mtf', {})
    rsi_4h = mtf.get('4h', {}).get('rsi')
    rsi_1h = mtf.get('1h', {}).get('rsi')
    if rsi_4h is not None and rsi_1h is not None and rsi_4h <= 38 and rsi_1h > rsi_4h:
        key.append(f"4h RSI {rsi_4h} 과매도 — 1h RSI {rsi_1h} 선행 반등 (타이밍 최적)")

    if key:
        lines.append("\n📊 근거:")
        for k in key[:7]:
            lines.append(f"  • {k}")

    # ── 3. 전략 권고 ──
    lines.append("\n💡 전략:")
    t = r.get('targets', {}) or {}
    sl_str  = f"${ t.get('sl','?') } ({t.get('sl_pct','?')}%)" if t.get('sl') else '?'
    tp1_str = f"${ t.get('tp1','?') } (+{t.get('tp1_pct','?')}%)" if t.get('tp1') else '?'

    if phase == 'bottom':
        if trigger_score >= 60:
            lines.append(f"  바닥+방아쇠 동시 — 분할 진입 권장. SL {sl_str}, TP1 {tp1_str}")
        elif score >= 65:
            lines.append(f"  바닥 강함 — 소량 선진입 후 방아쇠 신호 확인 시 추가. SL {sl_str}")
        else:
            lines.append(f"  바닥 신호 감지 중 — OI 증가/거래량 스파이크 확인 후 진입")
    elif phase == 'trigger':
        if trigger_score >= 70:
            lines.append(f"  방아쇠 강도 높음 — 즉시 진입 가능. SL {sl_str}, 1차 TP {tp1_str}")
        else:
            lines.append(f"  방아쇠 조건 형성 중 — 거래량 스파이크 또는 가격 돌파 확인 후 진입")
    elif phase in ('pump_early', 'pump_mid'):
        lines.append(f"  펌핑 진행 중 — TP 순차 익절 유지. 끝물 신호(펀딩 과열/OI 급감) 모니터링")
    elif phase in ('pump_late', 'exhausted'):
        lines.append(f"  신규 진입 금지. 보유 포지션 TP1 도달 시 50%+ 청산 권고")
    elif phase == 'crashing':
        lines.append(f"  보유 포지션 손절 검토. 바닥 신호 발생 시 재진입 대기")
    else:
        if entry_grade in ('A', 'A-', 'B'):
            lines.append(f"  {entry_grade}등급 — 진입 조건 충족. SL {sl_str}, TP1 {tp1_str}")
        else:
            lines.append(f"  대기 관찰 권고 (추가 확인 신호 필요)")

    return "\n".join(lines)

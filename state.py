import threading
import time

_lock = threading.Lock()

_state = {
    'last_scan': None,
    'market': None,
    'bottom': [],
    'trigger': [],
    'pumping': [],
    'exhausted': [],
    'crashing': [],
    'watchlist': {},
    'long_top': [],
    'short_top': [],
    'scan_count': 0,
    'entry_recommendations': [],
    'timeframe_rankings': {},
    'deep_scan_results': {},      # {symbol: deep_scan_result}
    'deep_scan_last': None,       # 마지막 딥스캔 시간
    'price_alerts': [],           # 최근 급등락 히스토리 [{symbol, type, price, change, timestamp}]
    'onchain_cache': {},          # {symbol: {arkham_score, net_flow_72h, sm_pct, ...}}
    'whale_feed': [],             # 최근 고래 이체 [{symbol, from, to, usd, age_h, is_exchange, timestamp}]
    'smart_money_tracker': {},    # {entity_name: {holdings: [{symbol, pct, action}], type, total_usd}}
    'vc_intel_cache': {},         # {symbol: {intel, tobi, ts}}
    'user_price_alerts': {},      # {symbol: [{target, direction, note, created}]}
    'phase_history': {},          # {symbol: [{phase, score, ts}]}  최근 10개 유지
    'sector_stats': {},           # {sector: {avg_score, count, hot_coins}}
    'last_6h_report': 0,          # 마지막 6시간 리포트 시각
    'alt_season_history': [],     # [{idx, ts}] 최근 48개 (≈2일/30분 간격)
    'futures_onboard_cache': {},  # {symbol: onboard_ts}  바이낸스 선물 상장일 캐시
    'scan_all_cache': {},         # {symbol: scan_result}  전체 스캔 결과 (phase/score 무관)
}

# ── 알림 중복 방지용 이전 상태 ──
_prev = {
    'trigger_set': set(),        # 이전 방아쇠 코인 심볼들
    'pumping_set': set(),
    'bottom_set': set(),
    'exhaust_set': set(),
    'crash_set': set(),
    'market_btc_dom': None,
    'market_btc_price': None,
    'deep_scores': {},           # {symbol: score}
    'score_history': {},         # {symbol: {bottom, trigger, exhaust, grade, ts}}
}

def update_scan(market, bottom, trigger, pumping, exhausted, crashing, long_top, short_top):
    with _lock:
        _state['last_scan'] = time.time()
        _state['market'] = market
        _state['bottom'] = bottom
        _state['trigger'] = trigger
        _state['pumping'] = pumping
        _state['exhausted'] = exhausted
        _state['crashing'] = crashing
        _state['long_top'] = long_top
        _state['short_top'] = short_top
        _state['scan_count'] += 1

def update_scan_all_cache(results_list):
    """모든 스캔 결과를 심볼별로 저장 — phase/score 필터 무관하게 coin-detail 조회에 사용"""
    with _lock:
        for r in results_list:
            sym = r.get('symbol', '').upper()
            if sym:
                _state['scan_all_cache'][sym] = r

def update_entry_recommendations(recs):
    with _lock:
        _state['entry_recommendations'] = list(recs)

def update_timeframe_rankings(rankings):
    with _lock:
        _state['timeframe_rankings'] = dict(rankings)

def update_watchlist(watchlist):
    with _lock:
        _state['watchlist'] = dict(watchlist)

def update_deep_scan(symbol, result):
    with _lock:
        _state['deep_scan_results'][symbol] = result
        _state['deep_scan_last'] = time.time()

def add_price_alert(symbol, alert_type, price, change):
    """급등락 이벤트 기록 (최대 100개 유지)"""
    with _lock:
        _state['price_alerts'].insert(0, {
            'symbol': symbol,
            'type': alert_type,   # 'surge'|'rise'|'crash'|'drop'
            'price': price,
            'change': change,
            'timestamp': time.time(),
        })
        _state['price_alerts'] = _state['price_alerts'][:100]

def update_onchain_cache(symbol, data):
    with _lock:
        _state['onchain_cache'][symbol] = data

def update_onchain_cache_bulk(cache_dict):
    with _lock:
        _state['onchain_cache'].update(cache_dict)

def add_whale_feed(entries):
    """고래 이체 피드 추가 (최대 200개 유지)"""
    with _lock:
        for e in entries:
            e['timestamp'] = time.time()
        _state['whale_feed'] = (entries + _state['whale_feed'])[:200]

def update_smart_money_tracker(tracker):
    with _lock:
        _state['smart_money_tracker'].update(tracker)

def update_vc_intel(symbol, intel, tobi):
    with _lock:
        _state['vc_intel_cache'][symbol.upper()] = {
            'intel': intel, 'tobi': tobi, 'ts': time.time()
        }

def update_vc_intel_bulk(data):
    with _lock:
        _state['vc_intel_cache'].update(data)

def get_deep_scan_results():
    with _lock:
        return dict(_state.get('deep_scan_results', {}))

def get_state():
    with _lock:
        return dict(_state)

def get_prev():
    return dict(_prev)

def update_prev(**kwargs):
    _prev.update(kwargs)

# ── 가격 알림 ──────────────────────────────────────────
def add_price_alert_user(symbol, target, direction, note=''):
    """direction: 'above'(돌파) | 'below'(하락)"""
    with _lock:
        sym = symbol.upper()
        if sym not in _state['user_price_alerts']:
            _state['user_price_alerts'][sym] = []
        _state['user_price_alerts'][sym].append({
            'target': float(target),
            'direction': direction,
            'note': note,
            'created': time.time(),
        })

def remove_price_alert_user(symbol, index=None):
    with _lock:
        sym = symbol.upper()
        if sym not in _state['user_price_alerts']:
            return False
        if index is None:
            del _state['user_price_alerts'][sym]
        else:
            lst = _state['user_price_alerts'][sym]
            if 0 <= index < len(lst):
                lst.pop(index)
                if not lst:
                    del _state['user_price_alerts'][sym]
        return True

def get_price_alerts():
    with _lock:
        return dict(_state['user_price_alerts'])

def check_price_alerts(symbol, current_price):
    """현재가로 알림 체크 — 발동된 알림 반환 후 제거"""
    fired = []
    with _lock:
        sym = symbol.upper()
        alerts = _state['user_price_alerts'].get(sym, [])
        remaining = []
        for a in alerts:
            hit = (a['direction'] == 'above' and current_price >= a['target']) or \
                  (a['direction'] == 'below' and current_price <= a['target'])
            if hit:
                fired.append(a)
            else:
                remaining.append(a)
        if fired:
            if remaining:
                _state['user_price_alerts'][sym] = remaining
            else:
                _state['user_price_alerts'].pop(sym, None)
    return fired

# ── 페이즈 히스토리 추적 ───────────────────────────────
def update_phase_history(symbol, phase, score, trigger_score, grade):
    with _lock:
        sym = symbol.upper()
        hist = _state['phase_history'].setdefault(sym, [])
        hist.append({
            'phase': phase, 'score': score,
            'trigger': trigger_score, 'grade': grade,
            'ts': time.time()
        })
        _state['phase_history'][sym] = hist[-10:]  # 최근 10개만

def get_phase_history(symbol):
    with _lock:
        return list(_state['phase_history'].get(symbol.upper(), []))

def get_phase_transition(symbol):
    """직전 페이즈 → 현재 페이즈 변화 감지"""
    hist = get_phase_history(symbol)
    if len(hist) < 2:
        return None, None
    return hist[-2]['phase'], hist[-1]['phase']

# ── 섹터 통계 ──────────────────────────────────────────
def update_sector_stats(results):
    """스캔 결과에서 섹터별 평균 점수 집계"""
    stats = {}
    for r in results:
        sector = r.get('sector', '') or 'Unknown'
        if sector not in stats:
            stats[sector] = {'scores': [], 'triggers': [], 'coins': []}
        stats[sector]['scores'].append(r.get('score', 0))
        stats[sector]['triggers'].append(r.get('trigger_score', 0))
        stats[sector]['coins'].append({
            'symbol': r['symbol'], 'score': r.get('score', 0),
            'phase': r.get('phase', ''), 'grade': r.get('entry_grade', ''),
        })
    summary = {}
    for sector, data in stats.items():
        sc = data['scores']
        tr = data['triggers']
        summary[sector] = {
            'avg_score': round(sum(sc) / len(sc), 1),
            'avg_trigger': round(sum(tr) / len(tr), 1),
            'count': len(sc),
            'max_score': max(sc),
            'coins': sorted(data['coins'], key=lambda x: -x['score'])[:5],
        }
    with _lock:
        _state['sector_stats'] = summary

def get_sector_stats():
    with _lock:
        return dict(_state['sector_stats'])

# ── 6h 리포트 타이밍 ───────────────────────────────────
def should_send_6h_report():
    with _lock:
        elapsed = time.time() - _state.get('last_6h_report', 0)
        return elapsed >= 21600  # 6시간

def mark_6h_report_sent():
    with _lock:
        _state['last_6h_report'] = time.time()

def set_briefing(text: str):
    """6h 브리핑 텍스트를 상태에 저장 (웹 UI 표시용)"""
    with _lock:
        _state['last_briefing'] = text
        _state['last_briefing_ts'] = time.time()

def get_briefing() -> str:
    with _lock:
        return _state.get('last_briefing', '')

def set_briefing_data(data: dict):
    """6h 브리핑 구조화 데이터 저장 (웹 UI 카드 렌더링용)"""
    with _lock:
        _state['last_briefing_data'] = data

def get_briefing_data() -> dict:
    with _lock:
        return dict(_state.get('last_briefing_data', {}))

def push_alt_season_history(idx: int):
    """알트시즌 지수 히스토리 저장 (최대 48포인트 유지)"""
    with _lock:
        hist = _state.setdefault('alt_season_history', [])
        # 30분 간격으로만 저장
        if hist and (time.time() - hist[-1]['ts']) < 1800:
            return
        hist.append({'idx': idx, 'ts': time.time()})
        _state['alt_season_history'] = hist[-48:]  # 최대 48개 유지

def get_alt_season_history() -> list:
    with _lock:
        return list(_state.get('alt_season_history', []))

def get_futures_onboard_cache() -> dict:
    with _lock:
        return dict(_state.get('futures_onboard_cache', {}))

def set_futures_onboard_cache(cache: dict):
    with _lock:
        _state['futures_onboard_cache'] = cache

def update_score_history(symbol, bottom, trigger, exhaust, grade):
    _prev['score_history'][symbol] = {
        'bottom': bottom, 'trigger': trigger,
        'exhaust': exhaust, 'grade': grade, 'ts': time.time()
    }

def get_score_diff(symbol, bottom, trigger, exhaust):
    prev = _prev['score_history'].get(symbol)
    if not prev:
        return None
    age = time.time() - prev['ts']
    if age > 7200:
        return None
    return {
        'bottom_diff': bottom - prev['bottom'],
        'trigger_diff': trigger - prev['trigger'],
        'exhaust_diff': exhaust - prev['exhaust'],
        'prev_grade': prev['grade'],
        'age_min': round(age / 60),
    }

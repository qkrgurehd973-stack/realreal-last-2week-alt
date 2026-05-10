import os
import time
import threading
from flask import Flask, jsonify, send_from_directory, request
import state
import backtest as bt
import social as social_mod
import news as news_mod

_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, static_folder=_DIR, static_url_path='')


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 포맷 헬퍼
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _fmt_price(price):
    if not price or price <= 0:
        return '?'
    if price >= 100:
        return str(round(price, 2))
    elif price >= 1:
        return str(round(price, 3))
    elif price >= 0.01:
        return str(round(price, 4))
    else:
        return str(round(price, 6))

def _fmt_mc(mc):
    if not mc:
        return '?'
    if mc >= 1_000_000_000:
        return str(round(mc / 1_000_000_000, 2)) + 'B'
    return str(round(mc / 1_000_000)) + 'M'


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 직렬화
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _serialize_coin(r):
    # ── reason_text 생성 (캐시 없으면 즉시 생성) ──
    if 'reason_text' not in r:
        try:
            from signals import generate_reason_text, detect_post_pump_consolidation
            r['reason_text'] = generate_reason_text(r)
            # 포스트펌프 수렴 감지
            s_raw = r.get('signals', {})
            pp_score, is_pp, pp_sub, pp_reasons = detect_post_pump_consolidation(s_raw)
            r['post_pump_score'] = pp_score
            r['is_post_pump']    = is_pp
            r['post_pump_sub']   = pp_sub
            r['post_pump_reasons'] = pp_reasons
        except Exception:
            r.setdefault('reason_text', '')
            r.setdefault('post_pump_score', 0)
            r.setdefault('is_post_pump', False)
            r.setdefault('post_pump_sub', None)
            r.setdefault('post_pump_reasons', [])

    s = r.get('signals', {})
    t = r.get('targets')
    targets = None
    if t:
        targets = {
            'current_mc': _fmt_mc(t.get('current_mc')),
            'circulating': str(round(t.get('circulating', 0) / 1_000_000)) + 'M' if t.get('circulating') else '?',
            'sl': _fmt_price(t.get('sl')),
            'sl_pct': t.get('sl_pct'),
            'tp1': _fmt_price(t.get('tp1')),
            'tp1_pct': t.get('tp1_pct'),
            'tp1_mc': _fmt_mc(t.get('tp1_mc')),
            'tp2': _fmt_price(t.get('tp2')),
            'tp2_pct': t.get('tp2_pct'),
            'tp2_mc': _fmt_mc(t.get('tp2_mc')),
            'tp3': _fmt_price(t.get('tp3')),
            'tp3_pct': t.get('tp3_pct'),
            'tp3_mc': _fmt_mc(t.get('tp3_mc')),
            'tp4': _fmt_price(t.get('tp4')) if t.get('tp4') else None,
            'tp4_pct': t.get('tp4_pct'),
            'tp4_mc': _fmt_mc(t.get('tp4_mc')) if t.get('tp4_mc') else None,
            'strategy': t.get('strategy', ''),
        }
    # 크래시 정보
    crash_phase = r.get('crash_phase')
    crash_names = {
        'crash_panic': '🆘 패닉셀',
        'crash_bleed': '📉 하락세',
        'crash_watch': '⚠️ 관찰',
    }

    return {
        'symbol': r.get('symbol'),
        'phase': r.get('phase'),
        'score': r.get('score', 0),
        'chart_score': r.get('chart_score', 0),
        'onchain_score': r.get('onchain_score', 0),
        'trigger_score': r.get('trigger_score', 0),
        'exhaust_score': r.get('exhaust_score', 0),
        'is_second': r.get('is_second', False),
        'crash_phase': crash_phase,
        'crash_name': crash_names.get(crash_phase, ''),
        'price': _fmt_price(s.get('current_price')),
        'price_raw': s.get('current_price', 0),
        'change_24h': s.get('price_change_24h'),
        'change_7d': s.get('price_change_7d'),
        'change_30d': s.get('price_change_30d'),
        'recent_high': _fmt_price(s.get('recent_high_30d')),
        'ath_price': _fmt_price(s.get('ath_price')),
        'ath_drawdown': s.get('ath_drawdown'),
        'sector': r.get('sector', ''),
        'chain': r.get('chain', ''),
        'funding': round(s.get('funding_rate', 0) or 0, 4),
        'long_ratio': round((s.get('long_ratio', 0.5) or 0.5) * 100, 1),
        'oi_change': round((s.get('oi_change', 0) or 0) * 100, 1),
        'move_from_low': s.get('move_from_low'),
        'rsi': s.get('rsi'),
        'volume_spike': s.get('volume_spike'),
        'cvd_direction': s.get('cvd_direction'),
        'taker_ratio': s.get('taker_ratio'),
        'obv_trend': s.get('obv_trend'),
        'whale_accumulating': s.get('whale_accumulating', False),
        'whale_distributing': s.get('whale_distributing', False),
        'dump_warning': s.get('dump_warning', False),
        'smart_money_buying': s.get('smart_money_buying', False),
        'smart_money_selling': s.get('smart_money_selling', False),
        'has_arkham_data': s.get('has_arkham_data', False),
        'arkham_score': s.get('arkham_score', 0),
        'smart_money_pct': s.get('smart_money_pct', 0),
        'smart_money_names': s.get('smart_money_names', [])[:3],
        'net_flow_72h': s.get('net_flow_72h', 0),
        'net_flow_24h': s.get('net_flow_24h', 0),
        'exchange_inflow_usd': s.get('exchange_inflow_usd', 0),
        'exchange_outflow_usd': s.get('exchange_outflow_usd', 0),
        'market_cap': s.get('market_cap', 0),
        'whale_movements': [{'name': w['name'], 'action': w['action'], 'usd': w['usd'],
                             'is_smart': w.get('is_smart', False)} for w in s.get('whale_movements', [])[:5]],
        'trigger_signals': r.get('trigger_signals', [])[:5],
        'exhaust_signals': r.get('exhaust_signals', [])[:3],
        'chart_signals': r.get('chart_signals', []),
        'onchain_signals': r.get('onchain_signals', []),
        'targets': targets,
        # 추가 필드 (수렴/등급/UI)
        'convergence': r.get('convergence'),
        'convergence_signals': r.get('convergence_signals', []),
        'conv_level': r.get('conv_level', 0),
        'conv_met':   r.get('conv_met', []),
        'conv_miss':  r.get('conv_miss', []),
        'entry_grade': r.get('entry_grade', ''),
        'grade_confirmed': r.get('grade_confirmed', False),
        'prev_grade': r.get('prev_grade', ''),
        'is_washed_out': r.get('is_washed_out', False),      # 설거지 코인 플래그
        'ath_mcap_est': r.get('ath_mcap_est', 0),            # ATH 시총 추정 (UI 표시)
        'entry_advice': r.get('entry_advice', ''),
        'entry_timing_score': r.get('entry_timing_score', 0),
        'base_score': r.get('base_score', r.get('score', 0)),
        'bonus_adj': r.get('bonus_adj', 0),
        'bonus_signals': r.get('bonus_signals', []),
        'is_alpha': r.get('is_alpha', False),
        'social_spike': s.get('social_spike', False),
        'galaxy_score': s.get('galaxy_score'),
        'social_signals': r.get('social_signals', []),
        'oi_anomaly': s.get('oi_anomaly', False),
        'funding_neg_streak': s.get('funding_neg_streak', 0),
        'vol_spike': s.get('volume_spike'),
        'vol_dryup_days': s.get('vol_dryup_days'),
        'vol_staircase': s.get('vol_staircase', False),
        'top10_concentration': s.get('top10_concentration', 0),
        'momentum': r.get('momentum'),
        'momentum_signals': r.get('momentum_signals', [])[:3],
        'phase_transition': r.get('phase_transition'),
        'lead_signal': r.get('lead_signal'),
        'sector_overridden': r.get('sector_overridden', False),
        # ── 새 필드 ──
        'reason_text':      r.get('reason_text', ''),
        'post_pump_score':  r.get('post_pump_score', 0),
        'is_post_pump':     r.get('is_post_pump', False),
        'post_pump_sub':    r.get('post_pump_sub'),
        'post_pump_reasons': r.get('post_pump_reasons', []),
        # MTF RSI (4h/1h)
        'rsi_4h': (s.get('mtf') or {}).get('4h', {}).get('rsi'),
        'rsi_1h': (s.get('mtf') or {}).get('1h', {}).get('rsi'),
        # 피보나치 레벨 (30일 기준)
        'fib_382': s.get('_fib_382'),
        'fib_618': s.get('_fib_618'),
        'price_change_24h': s.get('price_change_24h'),
        'price_change_7d':  s.get('price_change_7d'),
        'price_change_30d': s.get('price_change_30d'),
        # 바닥 지속성
        'price_bottom_days': s.get('price_bottom_days', 0),
        'rsi_bottom_days':   s.get('rsi_bottom_days', 0),
        'recent_pump_ratio': s.get('recent_pump_ratio', 1),
        'cooldown_from_recent': s.get('cooldown_from_recent', 0),
        'entry_timing_signals': r.get('entry_timing_signals', []),
    }

def _serialize_watchlist(wl):
    result = []
    now = time.time()
    phase_names = {
        'bottom': '바닥', 'trigger': '방아쇠', 'pump_early': '펌핑초기',
        'pump_mid': '펌핑중기', 'pump_late': '펌핑후기'
    }
    for sym, info in wl.items():
        mins = round((now - info.get('added_at', now)) / 60)
        t = info.get('targets')
        result.append({
            'symbol': sym,
            'phase': info.get('last_phase', ''),
            'phase_name': phase_names.get(info.get('last_phase', ''), '?'),
            'price': _fmt_price(info.get('last_price', 0)),
            'peak': _fmt_price(info.get('peak_price', 0)),
            'minutes': mins,
            'tp1': _fmt_price(t.get('tp1')) if t else None,
            'tp2': _fmt_price(t.get('tp2')) if t else None,
            'sl': _fmt_price(t.get('sl')) if t else None,
        })
    return result


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 라우트
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@app.route('/health')
def health():
    return 'ok', 200

@app.route('/')
def index():
    return send_from_directory(_DIR, 'index.html')

@app.route('/api/state')
def api_state():
    s = state.get_state()
    last_scan = s.get('last_scan')
    last_scan_txt = None
    if last_scan:
        mins_ago = round((time.time() - last_scan) / 60)
        last_scan_txt = str(mins_ago) + '분 전' if mins_ago > 0 else '방금'

    # 시간대별 랭킹 포맷
    rankings = s.get('timeframe_rankings', {})
    tf_ranking = {}
    for tf in ['15m', '1h', '4h', '24h']:
        valid = [(sym, d[tf]) for sym, d in rankings.items() if tf in d]
        if not valid:
            continue
        valid.sort(key=lambda x: x[1], reverse=True)
        tf_ranking[tf] = {
            'up': [[sym, pct] for sym, pct in valid[:3] if pct > 0],
            'down': [[sym, pct] for sym, pct in reversed(valid[-3:]) if pct < 0],
        }

    return jsonify({
        'last_scan': last_scan_txt,
        'scan_count': s.get('scan_count', 0),
        'market': s.get('market'),
        'bottom': [_serialize_coin(r) for r in s.get('bottom', [])],
        'trigger': [_serialize_coin(r) for r in s.get('trigger', [])],
        'pumping': [_serialize_coin(r) for r in s.get('pumping', [])],
        'exhausted': [_serialize_coin(r) for r in s.get('exhausted', [])],
        'crashing': [_serialize_coin(r) for r in s.get('crashing', [])],
        'long_top': s.get('long_top', []),
        'short_top': s.get('short_top', []),
        'watchlist': _serialize_watchlist(s.get('watchlist', {})),
        'entry_recommendations': [_serialize_coin(r) for r in s.get('entry_recommendations', [])],
        'timeframe_rankings': tf_ranking,
        'deep_scan_results': {sym: {
            'score': r.get('score', 0),
            'summary': r.get('summary', ''),
            'chain': r.get('chain', ''),
            'sector': r.get('sector', ''),
            'criteria_met': sum(1 for c in r.get('criteria', []) if c.get('met')),
            'criteria_total': len(r.get('criteria', [])),
        } for sym, r in s.get('deep_scan_results', {}).items()},
        'deep_scan_last': s.get('deep_scan_last'),
        'briefing': state.get_briefing() if hasattr(state, 'get_briefing') else '',
        'last_briefing_ts': s.get('last_briefing_ts'),
    })


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 타이밍 분석 API
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@app.route('/api/timing/<symbol>')
def api_timing(symbol):
    sym = symbol.upper()
    try:
        from signals import analyze_coin
        r = analyze_coin(sym, include_short_tf=True)
        s = r['signals']
        phase = r['phase']
        price = s.get('current_price', 0)

        # 추천 방향
        exhaust = r['exhaust_score']
        trigger_sc = r['trigger_score']

        if phase == 'pump_late' or exhaust >= 65:
            advice = {'direction': '즉시 익절', 'emoji': '🔴', 'detail': '후기 단계. 50%+ 즉시 익절, 추격 절대 금지'}
        elif phase == 'pump_mid':
            if exhaust >= 45:
                advice = {'direction': '분할 익절', 'emoji': '🟡', 'detail': '중기 + 끝물 징후. TP1에서 30~50% 익절'}
            else:
                advice = {'direction': '보유/일부 익절', 'emoji': '🟠', 'detail': '중기 펌핑. TP1에서 30% 익절 추천'}
        elif phase == 'pump_early':
            advice = {'direction': '적극 진입', 'emoji': '🟢', 'detail': '초기 펌핑. 총자금 30-50% 진입'}
        elif phase == 'trigger':
            advice = {'direction': '소량 선진입', 'emoji': '🟡', 'detail': '방아쇠 단계. 총자금 10-20% 분할 진입'}
        elif trigger_sc >= 40:
            advice = {'direction': '관망→준비', 'emoji': '🔵', 'detail': '방아쇠 근접 (' + str(trigger_sc) + '점). 소량 관찰 진입 가능'}
        else:
            advice = {'direction': '관망', 'emoji': '⚪', 'detail': '아직 시그널 부족. 매수 보류'}

        # MTF 데이터
        mtf = s.get('mtf', {})
        mtf_data = {}
        for tf, data in mtf.items():
            mtf_data[tf] = {
                'change_3': data.get('change_3', 0),
                'vol_ratio': data.get('vol_ratio', 0),
                'rsi': data.get('rsi'),
            }

        result = _serialize_coin(r)
        result['advice'] = advice
        result['mtf'] = mtf_data
        result['cvd_direction'] = s.get('cvd_direction')
        result['taker_ratio'] = s.get('taker_ratio')

        return jsonify({'ok': True, 'data': result})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 포트폴리오 분석 API
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@app.route('/api/portfolio/<symbol>')
def api_portfolio(symbol):
    sym = symbol.upper()
    try:
        import json
        pf_path = os.path.join(_DIR, 'portfolio.json')
        portfolio = {}
        if os.path.exists(pf_path):
            with open(pf_path, 'r') as f:
                portfolio = json.load(f)

        pf = portfolio.get(sym)
        if not pf:
            return jsonify({'ok': False, 'error': sym + ' 포트폴리오에 없음'}), 404

        from signals import analyze_coin
        r = analyze_coin(sym, include_short_tf=True)
        s = r['signals']
        price = s.get('current_price', 0) or 0
        avg = pf['avg_price']
        pnl = round((price - avg) / avg * 100, 1) if avg > 0 and price > 0 else 0

        result = _serialize_coin(r)
        result['avg_price'] = _fmt_price(avg)
        result['avg_price_raw'] = avg
        result['pnl'] = pnl

        # 추천 방향
        phase = r['phase']
        exhaust = r['exhaust_score']
        trigger_sc = r['trigger_score']

        if phase == 'pump_late' or exhaust >= 65:
            if pnl > 30:
                advice = {'direction': '익절 권고', 'emoji': '🔴', 'detail': '+' + str(pnl) + '% 수익 — 50%+ 즉시 익절'}
            elif pnl > 0:
                advice = {'direction': '익절 권고', 'emoji': '🔴', 'detail': '소폭 수익 — 전량 익절 고려'}
            else:
                advice = {'direction': '손절 검토', 'emoji': '🔴', 'detail': '손실 중이나 끝물 신호 강함'}
        elif phase == 'pump_mid':
            if exhaust >= 45:
                advice = {'direction': '분할 익절', 'emoji': '🟡', 'detail': 'TP1에서 30~50% 익절 추천'}
            else:
                advice = {'direction': '보유 유지', 'emoji': '🟠', 'detail': '중기 펌핑 지속 중 — TP1 대기'}
        elif phase == 'pump_early':
            if pnl < -15:
                advice = {'direction': '추가 매수 가능', 'emoji': '🟢', 'detail': '펌핑 초기 + 손실 중 — 소량 물타기'}
            else:
                advice = {'direction': '보유/추가 매수', 'emoji': '🟢', 'detail': '펌핑 초기 — TP1 대기'}
        elif phase == 'trigger':
            if pnl < -20:
                advice = {'direction': '추가 매수 고려', 'emoji': '🟡', 'detail': '방아쇠 ' + str(trigger_sc) + '점 — 소량 추가'}
            else:
                advice = {'direction': '보유 유지', 'emoji': '🟡', 'detail': '방아쇠 단계 — 펌핑 대기'}
        else:
            if pnl < -25:
                advice = {'direction': '손절 검토', 'emoji': '🔴', 'detail': str(pnl) + '% 손실 + 바닥 — 손절 후 재진입'}
            elif trigger_sc >= 40:
                advice = {'direction': '보유', 'emoji': '🔵', 'detail': '방아쇠 근접 — 기다리기'}
            else:
                advice = {'direction': '관망', 'emoji': '⚪', 'detail': '바닥 단계 — 추가 매수 보류'}

        result['advice'] = advice
        return jsonify({'ok': True, 'data': result})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/gainers-losers')
def api_gainers_losers():
    """바이낸스 선물 24h 상승/하락 TOP10"""
    import requests as req
    try:
        r = req.get('https://fapi.binance.com/fapi/v1/ticker/24hr', timeout=8)
        if r.status_code != 200:
            return jsonify({'ok': False, 'gainers': [], 'losers': []})
        tickers = r.json()
        usdt = [t for t in tickers if t.get('symbol', '').endswith('USDT')
                and '_' not in t.get('symbol', '')]
        def fmt(t):
            sym = t['symbol'].replace('USDT', '')
            chg = round(float(t.get('priceChangePercent', 0)), 1)
            price = float(t.get('lastPrice', 0))
            vol = round(float(t.get('quoteVolume', 0)) / 1_000_000, 1)
            return {'symbol': sym, 'change': chg,
                    'price': round(price, 1) if price >= 100 else round(price, 4) if price < 1 else round(price, 2),
                    'volume_m': vol}
        sorted_all = sorted(usdt, key=lambda x: float(x.get('priceChangePercent', 0)))
        losers = [fmt(t) for t in sorted_all[:10]]
        gainers = [fmt(t) for t in reversed(sorted_all[-10:])]
        return jsonify({'ok': True, 'gainers': gainers, 'losers': losers})
    except Exception as e:
        return jsonify({'ok': False, 'gainers': [], 'losers': [], 'error': str(e)})


@app.route('/api/alt-season-history')
def api_alt_season_history():
    """알트시즌 지수 히스토리"""
    hist = state.get_alt_season_history() if hasattr(state, 'get_alt_season_history') else []
    return jsonify({'ok': True, 'history': hist})


@app.route('/api/prices')
def api_prices():
    """BTC/ETH/SOL/SUI/TON 실시간 가격 (Binance spot) + 급등락 히스토리"""
    import requests as req, json as _json
    symbols = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'SUIUSDT', 'TONUSDT']
    prices = {}
    try:
        # separators=(',',':') 로 공백 없는 JSON → 바이낸스가 올바르게 파싱
        r = req.get(
            'https://api.binance.com/api/v3/ticker/24hr',
            params={'symbols': _json.dumps(symbols, separators=(',', ':'))},
            timeout=8
        )
        if r.status_code == 200:
            for item in r.json():
                sym = item['symbol'].replace('USDT', '')
                p = float(item.get('lastPrice', 0))
                prices[sym] = {
                    'price': round(p, 1) if p >= 100 else round(p, 4) if p < 1 else round(p, 2),
                    'change': round(float(item.get('priceChangePercent', 0)), 2),
                    'high': round(float(item.get('highPrice', 0)), 4),
                    'low': round(float(item.get('lowPrice', 0)), 4),
                    'volume': round(float(item.get('quoteVolume', 0)) / 1_000_000, 1),
                }
        else:
            # 배치 실패 시 개별 fallback
            for sym_pair in symbols:
                try:
                    fr = req.get(f'https://api.binance.com/api/v3/ticker/24hr?symbol={sym_pair}', timeout=4)
                    if fr.status_code == 200:
                        item = fr.json()
                        sym = sym_pair.replace('USDT', '')
                        p = float(item.get('lastPrice', 0))
                        prices[sym] = {
                            'price': round(p, 1) if p >= 100 else round(p, 4) if p < 1 else round(p, 2),
                            'change': round(float(item.get('priceChangePercent', 0)), 2),
                        }
                except Exception:
                    pass
    except Exception:
        pass

    # 급등락 히스토리 (최근 20개)
    s = state.get_state()
    alerts = s.get('price_alerts', [])[:20]
    alert_list = []
    for a in alerts:
        ts = a.get('timestamp', 0)
        mins_ago = round((time.time() - ts) / 60)
        type_map = {'surge': '🚀급등', 'rise': '📈상승', 'crash': '🆘폭락', 'drop': '📉급락'}
        alert_list.append({
            'symbol': a['symbol'],
            'type': a['type'],
            'label': type_map.get(a['type'], a['type']),
            'price': _fmt_price(a.get('price', 0)),
            'change': a.get('change', 0),
            'mins_ago': mins_ago,
        })

    # 도미넌스 정보
    market = s.get('market') or {}

    return jsonify({
        'prices': prices,
        'alerts': alert_list,
        'market': {
            'btc_dominance': market.get('btc_dominance'),
            'eth_dominance': market.get('eth_dominance'),
            'usdt_dominance': market.get('usdt_dominance'),
            'btc_dom_change_24h': market.get('btc_dom_change_24h'),
            'eth_dom_change_24h': market.get('eth_dom_change_24h'),
            'alt_season_index': market.get('alt_season_index'),
            'total_market_cap': market.get('total_market_cap'),
            'total_mc_change_24h': market.get('total_mc_change_24h'),
            'fear_greed': market.get('fear_greed'),
            'fear_greed_label': market.get('fear_greed_label'),
            'fear_greed_yesterday': market.get('fear_greed_yesterday'),
            'alt_season_history': (state.get_alt_season_history() if hasattr(state, 'get_alt_season_history') else [])[-7:],
        }
    })


@app.route('/api/onchain/<symbol>')
def api_onchain(symbol):
    """온체인 분석 단독 API — 시총 기반 동적 분석"""
    sym = symbol.upper()
    try:
        from onchain import analyze_onchain, get_market_cap
        mcap = get_market_cap(sym)
        onchain = analyze_onchain(sym, mcap=mcap)
        return jsonify({
            'ok': True,
            'data': {
                'symbol': sym,
                'market_cap': mcap,
                'has_arkham_data': onchain.get('has_arkham_data', False),
                'arkham_score': onchain.get('arkham_score', 0),
                'top10_concentration': onchain.get('top10_concentration'),
                'exchange_holdings': onchain.get('exchange_holdings'),
                'smart_money_pct': onchain.get('smart_money_pct', 0),
                'smart_money_names': onchain.get('smart_money_names', []),
                'smart_money_buying': onchain.get('smart_money_buying', False),
                'smart_money_selling': onchain.get('smart_money_selling', False),
                'whale_accumulating': onchain.get('whale_accumulating', False),
                'dump_warning': onchain.get('dump_warning', False),
                'net_flow_24h': onchain.get('net_flow_24h', 0),
                'net_flow_72h': onchain.get('net_flow_72h', 0),
                'exchange_inflow_usd': onchain.get('exchange_inflow_usd', 0),
                'exchange_outflow_usd': onchain.get('exchange_outflow_usd', 0),
                'arkham_signals': onchain.get('arkham_signals', []),
                'whale_movements': [{'name': w['name'], 'action': w['action'], 'usd': w['usd'],
                                     'tx_count': w['tx_count'], 'is_smart': w.get('is_smart', False)}
                                    for w in onchain.get('whale_movements', [])[:10]],
            }
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/deepscan/<symbol>')
def api_deepscan(symbol):
    sym = symbol.upper()
    try:
        from onchain import deep_scan_exchange_flows
        r = deep_scan_exchange_flows(sym)

        # exchange_flows 직렬화 (값 $K 단위)
        ef_serialized = {}
        for ex_key, data in r.get('exchange_flows', {}).items():
            ef_serialized[ex_key] = {
                'label': data['label'],
                'total_in_7d': round(data.get('total_in_7d', 0)),
                'total_out_7d': round(data.get('total_out_7d', 0)),
                'net_7d': round(data.get('total_in_7d', 0) - data.get('total_out_7d', 0)),
                'cold_in_7d': round(data.get('cold_in_7d', 0)),
                'hot_in_7d': round(data.get('hot_in_7d', 0)),
                'total_in_72h': round(data.get('total_in_72h', 0)),
                'total_out_72h': round(data.get('total_out_72h', 0)),
                'net_72h': round(data.get('total_in_72h', 0) - data.get('total_out_72h', 0)),
                'total_in_24h': round(data.get('total_in_24h', 0)),
                'total_out_24h': round(data.get('total_out_24h', 0)),
                'net_24h': round(data.get('total_in_24h', 0) - data.get('total_out_24h', 0)),
                'in_count': data.get('in_count', 0),
                'out_count': data.get('out_count', 0),
            }

        return jsonify({
            'ok': True,
            'data': {
                'symbol': r['symbol'],
                'score': r['score'],
                'chain': r['chain'],
                'sector': r['sector'],
                'supply_control': r['supply_control'],
                'total_transfers': r['total_transfers'],
                'criteria': r['criteria'],
                'summary': r['summary'],
                'exchange_flows': ef_serialized,
                'top_entities': r['top_entities'][:15],
                'holder_data': r.get('holder_data'),
            }
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/portfolio')
def api_portfolio_list():
    try:
        import json
        import requests as req
        pf_path = os.path.join(_DIR, 'portfolio.json')
        portfolio = {}
        if os.path.exists(pf_path):
            with open(pf_path, 'r') as f:
                portfolio = json.load(f)
        if not portfolio:
            return jsonify({'ok': True, 'data': [], 'evaluation': None})

        s = state.get_state()
        # 스캔 데이터 인덱스 구축
        scan_map = {}
        for phase_key in ['bottom', 'trigger', 'pumping', 'exhausted', 'crashing']:
            for r in s.get(phase_key, []):
                scan_map[r.get('symbol', '').upper()] = r

        items = []
        total_invested = 0
        total_current = 0
        for sym, info in portfolio.items():
            sym = sym.upper()
            avg = info.get('avg_price', 0)
            amount = info.get('amount', 1)  # 보유 수량 (없으면 1로 가정)
            invested = avg * amount
            current = 0
            pnl = 0
            try:
                url = 'https://fapi.binance.com/fapi/v1/ticker/price?symbol=' + sym + 'USDT'
                r = req.get(url, timeout=5)
                current = float(r.json()['price'])
                pnl = round((current - avg) / avg * 100, 1) if avg > 0 else 0
            except:
                pass

            current_val = current * amount
            total_invested += invested
            total_current += current_val

            # 스캔 데이터 병합
            scan = scan_map.get(sym, {})
            sig = scan.get('signals', {}) or {}
            phase = scan.get('phase', '')
            score = scan.get('score', 0)
            trigger_sc = scan.get('trigger_score', 0)
            exhaust_sc = scan.get('exhaust_score', 0)
            entry_grade = scan.get('entry_grade', '')
            convergence = scan.get('convergence')
            targets = None
            t = scan.get('targets')
            if t:
                targets = {
                    'sl': _fmt_price(t.get('sl')), 'sl_pct': t.get('sl_pct'),
                    'tp1': _fmt_price(t.get('tp1')), 'tp1_pct': t.get('tp1_pct'),
                    'tp2': _fmt_price(t.get('tp2')), 'tp2_pct': t.get('tp2_pct'),
                    'tp3': _fmt_price(t.get('tp3')), 'tp3_pct': t.get('tp3_pct'),
                    'strategy': t.get('strategy', ''),
                }

            # 추천 전략 생성 (2-6)
            strategy_text = ''
            strategy_reason = ''
            if exhaust_sc >= 70:
                strategy_text = '즉시 익절 / 분할 매도'
                strategy_reason = f'끝물 지수 {exhaust_sc}점 — 하락 전환 임박. TP 근처에서 분할 청산.'
            elif exhaust_sc >= 55 and pnl > 20:
                strategy_text = '50% 익절 후 대기'
                strategy_reason = f'끝물 {exhaust_sc}점 + {pnl}% 수익 — 절반 청산하고 나머지 TP2 대기.'
            elif phase == 'pump_late':
                strategy_text = '즉시 청산 or 손절 기준 타이트 조정'
                strategy_reason = '펌핑 후기 — 급락 전환 가능. 손절가 위로 올리고 TP1 적중 시 전량 청산.'
            elif phase == 'pump_mid':
                strategy_text = 'TP1 대기 / 트레일링 스탑'
                strategy_reason = '펌핑 중기 — 상승 추세 유지 중. TP1 도달 시 절반 청산.'
            elif phase == 'pump_early':
                strategy_text = '보유 / 추가 매수 소량'
                strategy_reason = '펌핑 초기 — 모멘텀 강화 중. TP1까지 보유.'
            elif phase == 'trigger' and trigger_sc >= 60:
                strategy_text = '소량 추가 매수 고려'
                strategy_reason = f'방아쇠 {trigger_sc}점 — 진입 신호 강함. 평단 낮추기 적합.'
            elif phase == 'bottom' and pnl < -15:
                strategy_text = '추가 매수 or 손절 결정'
                strategy_reason = f'바닥 단계 + {pnl}% 손실. 방아쇠 점수({trigger_sc}) 높으면 물타기, 낮으면 손절.'
            elif pnl > 50:
                strategy_text = '분할 익절 (50% 청산)'
                strategy_reason = f'{pnl}% 수익 달성 — 리스크 줄이고 나머지 보유.'
            elif pnl < -30:
                strategy_text = '손절 강력 권고'
                strategy_reason = f'{pnl}% 손실 + 기술적 회복 신호 약함. 재진입 기회 대기.'
            else:
                strategy_text = '보유 유지'
                strategy_reason = '현재 단계에서 보유 적합. 방아쇠 신호 발생 시 재평가.'

            items.append({
                'symbol': sym,
                'avg_price': _fmt_price(avg),
                'avg_price_raw': avg,
                'current_price': _fmt_price(current),
                'current_price_raw': current,
                'pnl': pnl,
                'invested': round(invested, 2),
                'current_val': round(current_val, 2),
                # 스캔 데이터
                'phase': phase,
                'score': score,
                'trigger_score': trigger_sc,
                'exhaust_score': exhaust_sc,
                'entry_grade': entry_grade,
                'convergence': convergence,
                'chart_score': scan.get('chart_score', 0),
                'onchain_score': scan.get('onchain_score', 0),
                'whale_accumulating': sig.get('whale_accumulating', False),
                'smart_money_buying': sig.get('smart_money_buying', False),
                'dump_warning': sig.get('dump_warning', False),
                'funding': round(sig.get('funding_rate', 0) or 0, 4),
                'targets': targets,
                'momentum': scan.get('momentum'),
                'lead_signal': scan.get('lead_signal'),
                'trigger_signals': scan.get('trigger_signals', [])[:4],
                # 추천 전략
                'strategy_text': strategy_text,
                'strategy_reason': strategy_reason,
                'change_24h': sig.get('price_change_24h'),
                'sector': scan.get('sector', ''),
                'chain': scan.get('chain', ''),
            })

        # 포트폴리오 종합 평가 (2-6)
        total_pnl_pct = round((total_current - total_invested) / total_invested * 100, 1) if total_invested > 0 else 0
        danger_items = [i for i in items if i['exhaust_score'] >= 65 or i['pnl'] < -25]
        good_items   = [i for i in items if i['phase'] in ('trigger', 'pump_early') and i['pnl'] > 0]
        if total_pnl_pct >= 30:
            eval_text = '🟢 우수한 포트폴리오 — 분할 익절 권장'
            eval_color = '#3fb950'
        elif total_pnl_pct >= 10:
            eval_text = '🟡 수익 중 — 끝물 코인 청산 고려'
            eval_color = '#d29922'
        elif total_pnl_pct >= -10:
            eval_text = '⚪ 횡보 구간 — 보유 유지'
            eval_color = '#8b949e'
        elif total_pnl_pct >= -25:
            eval_text = '🟠 손실 구간 — 방아쇠 신호 대기'
            eval_color = '#f0883e'
        else:
            eval_text = '🔴 큰 손실 — 손절 후 재진입 검토'
            eval_color = '#f85149'

        evaluation = {
            'total_invested': round(total_invested, 2),
            'total_current': round(total_current, 2),
            'total_pnl_pct': total_pnl_pct,
            'total_pnl_usdt': round(total_current - total_invested, 2),
            'eval_text': eval_text,
            'eval_color': eval_color,
            'danger_count': len(danger_items),
            'danger_syms': [i['symbol'] for i in danger_items],
            'good_count': len(good_items),
        }

        items.sort(key=lambda x: x['pnl'], reverse=True)
        return jsonify({'ok': True, 'data': items, 'evaluation': evaluation})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@app.route('/api/onchain-dashboard')
def api_onchain_dashboard():
    """온체인 대시보드 — 전 코인 히트맵 데이터"""
    s = state.get_state()
    cache = s.get('onchain_cache', {})
    items = []
    for sym, data in cache.items():
        mcap = data.get('market_cap', 0)
        net72 = data.get('net_72h', 0)
        activity_ratio = round(abs(net72) / mcap * 100, 3) if mcap > 0 and net72 != 0 else 0
        items.append({
            'symbol': sym,
            'arkham_score': data.get('arkham_score', 0),
            'top10': data.get('top10'),
            'sm_pct': data.get('sm_pct', 0),
            'sm_names': data.get('sm_names', [])[:3],
            'net_72h': net72,
            'net_24h': data.get('net_24h', 0),
            'whale_acc': data.get('whale_acc', False),
            'sm_buy': data.get('sm_buy', False),
            'dump': data.get('dump', False),
            'market_cap': mcap,
            'activity_ratio': activity_ratio,
            'phase': data.get('phase', ''),
            'score': data.get('score', 0),
        })
    items.sort(key=lambda x: x['arkham_score'], reverse=True)
    return jsonify({'ok': True, 'data': items})


@app.route('/api/whale-feed')
def api_whale_feed():
    """고래 피드 — 최근 대형 이체"""
    s = state.get_state()
    feed = s.get('whale_feed', [])[:50]
    now = time.time()
    items = []
    for f in feed:
        mins = round((now - f.get('timestamp', now)) / 60)
        items.append({
            'symbol': f.get('symbol', ''),
            'name': f.get('name', '?'),
            'action': f.get('action', ''),
            'usd': f.get('usd', 0),
            'is_smart': f.get('is_smart', False),
            'mins_ago': mins,
        })
    return jsonify({'ok': True, 'data': items})


@app.route('/api/news')
def api_news():
    """크립토 뉴스 — RSS 수집 기반"""
    symbol    = request.args.get('symbol', '').upper()
    source_id = request.args.get('source', '')
    tag       = request.args.get('tag', '')       # hot | important | bullish | bearish
    limit     = min(int(request.args.get('limit', 30)), 100)

    items = news_mod.get_news(limit=limit, source_id=source_id, tag=tag, symbol=symbol)
    serialized = [news_mod.serialize_item(i) for i in items]

    return jsonify({
        'ok':      True,
        'items':   serialized,
        'total':   len(serialized),
        'sources': [{'id': s['id'], 'name': s['name']} for s in news_mod._SOURCES],
        'cached_at': news_mod._cache_ts,
    })


@app.route('/api/briefing')
def api_briefing():
    """6시간 브리핑 구조화 데이터"""
    import time as _t
    data = state.get_briefing_data() if hasattr(state, 'get_briefing_data') else {}
    if not data:
        return jsonify({'ok': False, 'error': '브리핑 없음 — 6시간 주기로 생성됩니다'})
    gen_at = data.get('generated_at', 0)
    ago_m  = int((_t.time() - gen_at) / 60) if gen_at else None
    return jsonify({'ok': True, 'data': data, 'ago_minutes': ago_m})


@app.route('/api/smart-money')
def api_smart_money():
    """
    스마트머니 = CryptoRank VC 펀딩 코인 목록 + 투자사별 포트폴리오 + 온체인 SM 신호.
    """
    from cryptorank import get_investors, classify_vc_tier

    s = state.get_state()
    vc_cache   = s.get('vc_intel_cache', {})
    scan_cache = s.get('scan_all_cache', {})

    # ── 1) 펀딩 코인 목록 (41개 직접 표시) ──────────────────────
    funded_list = []
    for sym, data in vc_cache.items():
        intel = data.get('intel', {}) or {}
        tobi  = data.get('tobi', {}) or {}
        if not intel.get('has_funding_rounds'):
            continue
        scan = scan_cache.get(sym, {})
        sig  = (scan.get('signals', {}) or {})
        funded_list.append({
            'symbol':      sym,
            'name':        intel.get('name', sym),
            'category':    intel.get('category', ''),
            'mcap':        intel.get('mcap', 0),
            'ath_drop':    intel.get('ath_drop_pct', 0),
            'age_days':    intel.get('futures_listing_days', -1),
            'tobi_score':  tobi.get('score', 0),
            'tobi_grade':  tobi.get('grade', ''),
            'phase':       scan.get('phase', ''),
            'score':       scan.get('score', 0),
            'entry_grade': scan.get('entry_grade', ''),
            'convergence': scan.get('convergence'),
            'sm_buying':   sig.get('smart_money_buying', False),
            'pct_24h':     sig.get('price_change_24h', sig.get('change_24h', 0)),
        })
    # Tobi점수 → phase → score 순 정렬
    funded_list.sort(key=lambda x: (-x['tobi_score'], x['phase'] != 'bottom', -x['score']))

    # ── 2) 투자사별 포트폴리오 (get_investors 성공한 것만) ──────
    vc_portfolio = {}
    for item in funded_list[:60]:   # 상위 60개만 API 호출
        try:
            investors = get_investors(item['symbol'])
        except Exception:
            investors = []
        for inv in investors:
            name = inv['name']
            tier = inv['tier']
            if name not in vc_portfolio:
                vc_portfolio[name] = {'tier': tier, 'coins': []}
            vc_portfolio[name]['coins'].append(item)

    vc_list = []
    for name, data in sorted(vc_portfolio.items(),
                              key=lambda x: (x[1]['tier'], -len(x[1]['coins']))):
        vc_list.append({
            'name':  name,
            'tier':  data['tier'],
            'coins': sorted(data['coins'],
                            key=lambda c: c.get('tobi_score', 0), reverse=True)[:8],
        })

    # ── 3) 온체인 SM 신호 코인 ──────────────────────────────────
    sm_signal_coins = []
    for sym, r in scan_cache.items():
        sig = (r.get('signals', {}) or {})
        if sig.get('smart_money_buying') or sig.get('whale_accumulating'):
            intel = (vc_cache.get(sym, {}) or {}).get('intel', {})
            sm_signal_coins.append({
                'symbol':      sym,
                'phase':       r.get('phase', ''),
                'score':       r.get('score', 0),
                'entry_grade': r.get('entry_grade', ''),
                'convergence': r.get('convergence'),
                'sm_buying':   sig.get('smart_money_buying', False),
                'whale_acc':   sig.get('whale_accumulating', False),
                'sm_names':    sig.get('smart_money_names', [])[:3],
                'pct_24h':     sig.get('price_change_24h', sig.get('change_24h', 0)),
                'mcap':        sig.get('market_cap', 0),
                'has_vc':      intel.get('has_funding_rounds', False),
            })
    sm_signal_coins.sort(
        key=lambda x: (x.get('sm_buying', False), x.get('score', 0)), reverse=True)

    return jsonify({
        'ok':            True,
        'funded_list':   funded_list[:80],      # ← 펀딩 코인 목록 (NEW)
        'vc_portfolio':  vc_list[:30],
        'sm_signals':    sm_signal_coins[:20],
        'total_vc_coins': len(vc_cache),
        'funded_coins':  len(funded_list),
    })


@app.route('/api/vc/<symbol>')
def api_vc(symbol):
    """개별 코인 Tobi 전략 분석"""
    try:
        from cryptorank import get_coin_intel, tobi_score
        from onchain import analyze_onchain, get_market_cap
        sym = symbol.upper()
        intel = get_coin_intel(sym)
        if not intel:
            return jsonify({'ok': False, 'error': 'CryptoRank 데이터 없음'})
        mcap = get_market_cap(sym)
        onchain = analyze_onchain(sym, mcap=mcap)
        sm_names = onchain.get('smart_money_names', [])
        tobi = tobi_score(intel, arkham_smart_names=sm_names)
        state.update_vc_intel(sym, intel, tobi)
        return jsonify({
            'ok': True,
            'intel': intel,
            'tobi': tobi,
            'smart_money_names': sm_names,
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})


@app.route('/api/vc-dashboard')
def api_vc_dashboard():
    """VC 대시보드 — 캐시된 Tobi 데이터"""
    s = state.get_state()
    vc_cache = s.get('vc_intel_cache', {})
    items = []
    for sym, data in vc_cache.items():
        intel = data.get('intel', {})
        tobi = data.get('tobi', {})
        items.append({
            'symbol': sym,
            'name': intel.get('name', ''),
            'tobi_score': tobi.get('score', 0),
            'grade': tobi.get('grade', ''),
            'mcap': intel.get('mcap', 0),
            'fdv': intel.get('fdv', 0),
            'fdv_mcap_ratio': intel.get('fdv_mcap_ratio', 0),
            'ath_drop_pct': intel.get('ath_drop_pct', 0),
            # age_days = 선물 상장일 기준 (cryptorank.get_full_intel 에서 통일됨)
            'age_days': intel.get('futures_listing_days', intel.get('age_days', -1)),
            'futures_listing_days': intel.get('futures_listing_days', -1),
            'futures_listing_date': intel.get('futures_listing_date', ''),
            'coin_age_days': intel.get('coin_age_days', -1),
            'category': intel.get('category', ''),
            'has_funding': intel.get('has_funding_rounds', False),
            'has_vesting': intel.get('has_vesting', False),
            'best_vc_tier': tobi.get('best_vc_tier', 4),
            'vc_names': tobi.get('vc_names', []),
            'criteria': tobi.get('criteria', []),
            'pct_24h': intel.get('pct_24h', 0),
            'pct_7d': intel.get('pct_7d', 0),
            'pct_30d': intel.get('pct_30d', 0),
            'ts': data.get('ts', 0),
        })
    items.sort(key=lambda x: x['tobi_score'], reverse=True)
    return jsonify({'ok': True, 'data': items})


@app.route('/api/sector-heatmap')
def api_sector_heatmap():
    """섹터별 평균 바닥점수 히트맵"""
    stats = state.get_sector_stats()
    items = []
    for sector, data in stats.items():
        items.append({
            'sector': sector,
            'avg_score': data['avg_score'],
            'avg_trigger': data['avg_trigger'],
            'count': data['count'],
            'max_score': data['max_score'],
            'coins': data['coins'],
        })
    items.sort(key=lambda x: -x['avg_score'])
    return jsonify({'ok': True, 'data': items})


@app.route('/api/unlock-calendar')
def api_unlock_calendar():
    """FDV 언락 캘린더 — VC 인텔 기반 + 바이낸스 선물 상장일"""
    try:
        from cryptorank import get_futures_listing_days, get_futures_listing_date_str
    except Exception:
        get_futures_listing_days = lambda s: -1
        get_futures_listing_date_str = lambda s: ''
    s = state.get_state()
    vc_cache = s.get('vc_intel_cache', {})
    items = []
    for sym, data in vc_cache.items():
        intel = data.get('intel', {})
        if not intel:
            continue
        has_unlock = intel.get('has_next_unlock', False)
        has_vesting = intel.get('has_vesting', False)
        fdv_ratio = intel.get('fdv_mcap_ratio', 0)
        if not has_vesting and fdv_ratio <= 1.1:
            continue
        # 현재 스캔 데이터에서 가격/점수 보완
        scan_data = {}
        for phase_key in ['bottom', 'trigger', 'pumping', 'exhausted']:
            for r in s.get(phase_key, []):
                if r.get('symbol') == sym:
                    scan_data = r
                    break
        # 바이낸스 선물 상장일 (2-8)
        futures_days = get_futures_listing_days(sym)
        futures_date = get_futures_listing_date_str(sym)
        items.append({
            'symbol': sym,
            'name': intel.get('name', ''),
            'has_next_unlock': has_unlock,
            'has_vesting': has_vesting,
            'fdv_mcap_ratio': fdv_ratio,
            'fdv': intel.get('fdv', 0),
            'mcap': intel.get('mcap', 0),
            'age_days': intel.get('age_days', -1),
            'futures_listing_days': futures_days,   # 2-8: 선물 상장 경과일
            'futures_listing_date': futures_date,    # 2-8: 선물 상장일 문자열
            'category': intel.get('category', ''),
            'risk': 'high' if has_unlock and fdv_ratio > 3 else 'medium' if has_unlock else 'low',
            'current_score': scan_data.get('score', 0),
            'phase': scan_data.get('phase', ''),
            'entry_grade': scan_data.get('entry_grade', ''),
        })
    items.sort(key=lambda x: (-int(x['has_next_unlock']), -x['fdv_mcap_ratio']))
    return jsonify({'ok': True, 'data': items})


@app.route('/api/scan-full')
def api_scan_full():
    """전체 스캔 결과 — 등급/수렴/OI이상/페이즈전환 포함"""
    s = state.get_state()
    result = {}
    for phase_key in ['bottom', 'trigger', 'pumping', 'exhausted', 'crashing']:
        coins = []
        for r in s.get(phase_key, []):
            sig = r.get('signals', {})
            coins.append({
                'symbol': r.get('symbol', ''),
                'phase': r.get('phase', ''),
                'score': r.get('score', 0),
                'chart_score': r.get('chart_score', 0),
                'onchain_score': r.get('onchain_score', 0),
                'trigger_score': r.get('trigger_score', 0),
                'exhaust_score': r.get('exhaust_score', 0),
                'entry_grade': r.get('entry_grade', ''),
                'entry_advice': r.get('entry_advice', ''),
                'entry_timing_score': r.get('entry_timing_score', 0),
                'convergence': r.get('convergence'),
                'convergence_signals': r.get('convergence_signals', []),
                'oi_anomaly': r.get('oi_anomaly', False),
                'phase_transition': r.get('phase_transition'),
                'momentum': r.get('momentum'),
                'momentum_signals': r.get('momentum_signals', []),
                'is_second': r.get('is_second', False),
                'chain': r.get('chain', ''),
                'sector': r.get('sector', ''),
                'price': sig.get('current_price', 0),
                'price_24h': sig.get('price_change_24h', 0),
                'price_7d': sig.get('price_change_7d', 0),
                'ath_drawdown': sig.get('ath_drawdown', 0),
                'rsi': sig.get('rsi'),
                'funding': sig.get('funding_rate', 0),
                'funding_neg_streak': sig.get('funding_neg_streak', 0),
                'vol_dryup_days': sig.get('vol_dryup_days', 0),
                'chart_signals': r.get('chart_signals', []),
                'onchain_signals': r.get('onchain_signals', []),
                'trigger_signals': r.get('trigger_signals', []),
                'entry_timing_signals': r.get('entry_timing_signals', []),
                'targets': r.get('targets'),
            })
        result[phase_key] = coins
    result['sector_stats'] = state.get_sector_stats()
    result['last_scan'] = s.get('last_scan', 0)
    result['scan_count'] = s.get('scan_count', 0)
    return jsonify({'ok': True, 'data': result})


@app.route('/api/radar')
def api_radar():
    """종합 신호 레이더 — 모든 코인을 신호 겹침 갯수로 정렬"""
    s = state.get_state()
    all_coins = []

    _SIGNAL_CHECKS = [
        ('score',             lambda r, _: r.get('score', 0) >= 60,          '🔵바닥'),
        ('trigger_score',     lambda r, _: r.get('trigger_score', 0) >= 60,  '🟡방아쇠'),
        ('entry_timing',      lambda r, _: r.get('entry_timing_score', 0) >= 20, '⏱타이밍'),
        ('convergence',       lambda r, _: bool(r.get('convergence')),         '💥수렴'),
        ('social_spike',      lambda r, _: r.get('social_spike', False),       '📢소셜'),
        ('vol_support',       lambda r, _: r.get('vol_near_support', False),   '📊볼클'),
        ('is_alpha',          lambda r, _: r.get('is_alpha', False),           '🔶Alpha'),
        ('lead_signal',       lambda r, _: bool(r.get('lead_signal')),         '⚡선행'),
        ('oi_anomaly',        lambda r, _: r.get('oi_anomaly', False),         '📈OI이상'),
        ('whale_acc',         lambda r, sig: sig.get('whale_accumulating', False), '🐋고래'),
        ('sm_buy',            lambda r, sig: sig.get('smart_money_buying', False), '💎SM'),
        ('obv_acc',           lambda r, sig: sig.get('obv_trend') == 'accumulation', 'OBV매집'),
        ('vol_staircase',     lambda r, sig: sig.get('vol_staircase', False),  '📶거래량계단'),
        ('funding_neg',       lambda r, sig: (sig.get('funding_neg_streak') or 0) >= 5, '💰펀딩음수'),
    ]

    for phase_key in ['trigger', 'bottom', 'pumping', 'exhausted', 'crashing']:
        for r in s.get(phase_key, []):
            sig = r.get('signals', {}) or {}
            active = []
            for key, check_fn, label in _SIGNAL_CHECKS:
                try:
                    if check_fn(r, sig):
                        active.append(label)
                except:
                    pass

            # 페이즈별 가중치 (trigger가 더 액션어블)
            phase_bonus = 1 if r.get('phase') == 'trigger' else 0

            all_coins.append({
                'symbol':             r.get('symbol', ''),
                'phase':              r.get('phase', ''),
                'score':              r.get('score', 0),
                'trigger_score':      r.get('trigger_score', 0),
                'entry_timing_score': r.get('entry_timing_score', 0),
                'entry_grade':        r.get('entry_grade', ''),
                'exhaust_score':      r.get('exhaust_score', 0),
                'signal_count':       len(active) + phase_bonus,
                'signal_count_raw':   len(active),
                'active_signals':     active,
                'convergence':        r.get('convergence'),
                'social_spike':       r.get('social_spike', False),
                'galaxy_score':       r.get('galaxy_score', 0),
                'is_alpha':           r.get('is_alpha', False),
                'lead_signal':        r.get('lead_signal', ''),
                'oi_anomaly':         r.get('oi_anomaly', False),
                'vol_near_support':   r.get('vol_near_support', False),
                'vol_near_resistance':r.get('vol_near_resistance', False),
                'momentum':           r.get('momentum', ''),
                'btc_adj':            r.get('btc_adj', 0),
                'price':              sig.get('current_price', 0),
                'change_24h':         sig.get('price_change_24h', 0),
                'sector':             r.get('sector', ''),
                'chain':              r.get('chain', ''),
                'targets':            r.get('targets'),
            })

    # 신호수 DESC → 총점 DESC
    all_coins.sort(key=lambda x: (-x['signal_count'], -x['score']))
    return jsonify({'ok': True, 'data': all_coins, 'total': len(all_coins)})


@app.route('/api/social-trending')
def api_social_trending():
    """소셜 트렌딩 — LunarCrush 캐시 기반"""
    import threading as _th
    trending = social_mod.get_trending(limit=50)

    # 캐시 비어있으면 백그라운드에서 즉시 수집 시작
    if not trending:
        def _bg_refresh():
            count = social_mod.refresh_batch(limit=500)
            print(f'[social] 즉시 수집 완료 — {count}개')
        t = _th.Thread(target=_bg_refresh, daemon=True)
        t.start()
        return jsonify({'ok': True, 'data': [], 'status': 'collecting',
                        'msg': 'LunarCrush 데이터 수집 중... 30초 후 새로고침하세요'})

    # 스캔된 코인과 조인해서 현재 페이즈/점수 첨부
    s = state.get_state()
    result_map = {}
    for phase_key in ['bottom', 'trigger', 'pumping', 'exhausted']:
        for r in s.get(phase_key, []):
            sym = r.get('symbol', '').upper().replace('USDT', '')
            result_map[sym] = {
                'phase': r.get('phase', ''),
                'score': r.get('score', 0),
                'entry_grade': r.get('entry_grade', ''),
                'convergence': r.get('convergence'),
            }
    for t in trending:
        scan = result_map.get(t['symbol'].upper(), {})
        t.update(scan)
    return jsonify({'ok': True, 'data': trending})


@app.route('/api/backtest')
def api_backtest():
    """페이퍼 트레이딩 백테스트 통계"""
    stats = bt.get_stats()
    # timestamp → 상대시간 변환
    now = time.time()
    for t in stats.get('open_trades', []):
        t['age_h'] = round((now - t.get('entry_time', now)) / 3600, 1)
    for t in stats.get('recent', []):
        t['age_h'] = round((now - t.get('exit_time', now)) / 3600, 1)
        t['hold_h'] = t.get('hold_hours', 0)
    return jsonify({'ok': True, 'stats': stats})


@app.route('/api/coin-detail/<symbol>')
def api_coin_detail(symbol):
    """
    코인 종합 상세 데이터 — 클릭 시 모달에 표시
    스캔 캐시 + VC intel + 백테스트 포지션 통합
    """
    sym = symbol.upper()
    s = state.get_state()

    # 1) 활성 페이즈 리스트에서 먼저 찾기
    r = None
    for phase_key in ['trigger', 'bottom', 'pumping', 'exhausted', 'crashing', 'entry_recommendations']:
        for item in s.get(phase_key, []):
            if item.get('symbol', '').upper() == sym:
                r = item
                break
        if r:
            break

    # 2) 없으면 전체 스캔 캐시(phase/score 필터 미적용)에서 폴백
    if not r:
        r = s.get('scan_all_cache', {}).get(sym)

    # 3) 그래도 없으면 딥스캔 결과에서 시도
    if not r:
        r = s.get('deep_scan_results', {}).get(sym)

    if not r:
        return jsonify({'ok': False, 'error': sym + ' 스캔 데이터 없음 — 다음 스캔 후 재시도하거나 딥스캔을 사용하세요'}), 404

    sig = r.get('signals', {}) or {}

    # VC intel (캐시에서)
    vc_data = state.get_vc_intel(sym) if hasattr(state, 'get_vc_intel') else None

    # 백테스트 열린 포지션 확인
    open_pos = None
    for t in bt.get_open_trades():
        if t.get('symbol', '').upper() == sym:
            open_pos = t
            break

    # 섹터 오버라이드 여부
    sector_overridden = False
    try:
        import blacklist as bl_mod
        sector_overridden = bl_mod.get_sector_override(sym) is not None
    except Exception:
        pass

    detail = {
        # 기본 정보
        'symbol':           sym,
        'phase':            r.get('phase', ''),
        'sector':           r.get('sector', ''),
        'chain':            r.get('chain', ''),
        'sector_overridden': sector_overridden,

        # 점수 (보너스 분리 표시)
        'score':            r.get('score', 0),
        'base_score':       r.get('base_score', r.get('score', 0)),
        'bonus_adj':        r.get('bonus_adj', 0),
        'bonus_signals':    r.get('bonus_signals', []),
        'chart_score':      r.get('chart_score', 0),
        'onchain_score':    r.get('onchain_score', 0),
        'trigger_score':    r.get('trigger_score', 0),
        'entry_timing_score': r.get('entry_timing_score', 0),
        'exhaust_score':    r.get('exhaust_score', 0),
        'entry_grade':      r.get('entry_grade', ''),
        'entry_advice':     r.get('entry_advice', ''),

        # 수렴
        'convergence':          r.get('convergence'),
        'convergence_signals':  r.get('convergence_signals', []),

        # 시그널 목록
        'chart_signals':        r.get('chart_signals', []),
        'onchain_signals':      r.get('onchain_signals', []),
        'trigger_signals':      r.get('trigger_signals', []),
        'entry_timing_signals': r.get('entry_timing_signals', []),
        'exhaust_signals':      r.get('exhaust_signals', []),

        # 모멘텀 / 전환
        'momentum':             r.get('momentum'),
        'momentum_signals':     r.get('momentum_signals', []),
        'phase_transition':     r.get('phase_transition'),
        'is_second':            r.get('is_second', False),
        'oi_anomaly':           r.get('oi_anomaly', False),

        # 가격 / 시장 데이터
        'price':            sig.get('current_price', 0),
        'price_24h':        sig.get('price_change_24h', 0),
        'price_7d':         sig.get('price_change_7d', 0),
        'ath_drawdown':     sig.get('ath_drawdown', 0),
        'rsi':              sig.get('rsi'),
        'funding':          sig.get('funding_rate', 0),
        'funding_avg':      sig.get('funding_avg', 0),
        'funding_neg_streak': sig.get('funding_neg_streak', 0),
        'oi_change':        sig.get('oi_change', 0),
        'long_ratio':       sig.get('long_ratio'),
        'vol_spike':        sig.get('vol_spike', 0),
        'vol_dryup_days':   sig.get('vol_dryup_days', 0),
        'vol_staircase':    sig.get('vol_staircase', False),
        'obv_trend':        sig.get('obv_trend', ''),
        'market_cap':       sig.get('market_cap', 0),

        # 온체인
        'whale_accumulating':   sig.get('whale_accumulating', False),
        'smart_money_buying':   sig.get('smart_money_buying', False),
        'smart_money_selling':  sig.get('smart_money_selling', False),
        'dump_warning':         sig.get('dump_warning', False),
        'smart_money_pct':      sig.get('smart_money_pct', 0),
        'smart_money_names':    sig.get('smart_money_names', []),
        'top10_concentration':  sig.get('top10_concentration', 0),

        # 소셜
        'galaxy_score':     r.get('galaxy_score', 0),
        'social_spike':     r.get('social_spike', False),
        'social_adj':       r.get('social_adj', 0),
        'social_signals':   r.get('social_signals', []),

        # 볼륨 클러스터
        'vol_cluster_adj':      r.get('vol_cluster_adj', 0),
        'vol_cluster_signals':  r.get('vol_cluster_signals', []),
        'vol_near_support':     r.get('vol_near_support', False),
        'vol_near_resistance':  r.get('vol_near_resistance', False),

        # TP/SL 타겟
        'targets':          r.get('targets'),

        # VC intel
        'vc': vc_data,

        # 백테스트 포지션
        'open_position': open_pos,
    }

    return jsonify({'ok': True, 'data': detail})


@app.route('/api/blacklist', methods=['GET'])
def api_blacklist_get():
    """블랙/화이트리스트 현황"""
    import blacklist as bl_mod
    return jsonify({'ok': True, 'data': bl_mod.get_list()})


@app.route('/api/blacklist/add', methods=['POST'])
def api_blacklist_add():
    import blacklist as bl_mod
    data = request.get_json() or {}
    sym = (data.get('symbol') or '').upper().strip()
    action = data.get('action', 'blacklist')  # 'blacklist' or 'whitelist'
    if not sym:
        return jsonify({'ok': False, 'error': '코인명 필요'}), 400
    if action == 'whitelist':
        msg = bl_mod.whitelist_add(sym)
    else:
        msg = bl_mod.blacklist_add(sym)
    return jsonify({'ok': True, 'message': msg})


@app.route('/api/blacklist/remove', methods=['POST'])
def api_blacklist_remove():
    import blacklist as bl_mod
    data = request.get_json() or {}
    sym = (data.get('symbol') or '').upper().strip()
    action = data.get('action', 'blacklist')
    if not sym:
        return jsonify({'ok': False, 'error': '코인명 필요'}), 400
    if action == 'whitelist':
        msg = bl_mod.whitelist_remove(sym)
    else:
        msg = bl_mod.blacklist_remove(sym)
    return jsonify({'ok': True, 'message': msg})


@app.route('/api/sector-override', methods=['POST'])
def api_sector_override():
    import blacklist as bl_mod
    data = request.get_json() or {}
    sym = (data.get('symbol') or '').upper().strip()
    sector = (data.get('sector') or '').strip()
    if not sym or not sector:
        return jsonify({'ok': False, 'error': '코인명과 섹터명 필요'}), 400
    msg = bl_mod.sector_override_set(sym, sector)
    return jsonify({'ok': True, 'message': msg})


def run_web(port=5000):
    # 서버 시작 시 소셜 데이터 즉시 백그라운드 수집 (캐시 비어있을 때)
    import threading as _th
    def _startup_social():
        time.sleep(5)  # 서버 완전 시작 대기
        if not social_mod.get_trending(limit=1):
            print('[startup] 소셜 데이터 없음 → LunarCrush 즉시 수집 시작')
            count = social_mod.refresh_batch(limit=500)
            print(f'[startup] 소셜 수집 완료 — {count}개')
        else:
            print('[startup] 소셜 캐시 있음 — 수집 스킵')
    _th.Thread(target=_startup_social, daemon=True).start()

    # 뉴스 초기 수집 (백그라운드)
    def _startup_news():
        time.sleep(8)
        print('[startup] 뉴스 RSS 초기 수집 시작')
        news_mod.refresh_news()
    _th.Thread(target=_startup_news, daemon=True).start()

    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)

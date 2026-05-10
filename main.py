import time
import threading
import schedule
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from filter import filter_coins
from signals import analyze_coin, get_market_overview, get_long_short_top5, detect_crash, get_timeframe_changes
from onchain import deep_scan_exchange_flows, _is_smart_money
from bot import send_scan_start, send_scan_summary, send_message, fmt_price, fmt_mc, fmt_onchain, fmt_whales, fmt_flow, fmt_compare, fmt_entity, fmt_mcap_ranking
from cryptorank import get_coin_intel, get_batch_intel, tobi_score, fmt_tobi_report, classify_vc_tier
from resolver import resolve, set_alias, get_alias
import backtest as bt
import social as social_mod
import blacklist as bl_mod
from config import (
    SCAN_INTERVAL_MINUTES, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID,
    EXHAUST_ALERT_THRESHOLD, EXHAUST_WARNING_THRESHOLD
)
import requests
import state as scan_state

MAX_WORKERS = 10
WATCH_INTERVAL = 600  # 10분
PRICE_CHECK_INTERVAL = 60  # 1분 (급변 감지)

# 워치리스트
_watchlist = {}
_watchlist_lock = threading.Lock()

# 스캔 중복 방지 락
_scan_lock = threading.Lock()
_is_scanning = False

# 포트폴리오
PORTFOLIO_FILE = os.path.join(os.path.dirname(__file__), 'portfolio.json')
_portfolio = {}
_portfolio_lock = threading.Lock()

def load_portfolio():
    global _portfolio
    try:
        if os.path.exists(PORTFOLIO_FILE):
            with open(PORTFOLIO_FILE, 'r') as f:
                _portfolio = json.load(f)
    except:
        _portfolio = {}

def save_portfolio():
    try:
        with open(PORTFOLIO_FILE, 'w') as f:
            json.dump(_portfolio, f, indent=2)
    except:
        pass


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 경량 분석 (워치리스트용, 15m 타임프레임 포함)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def analyze_coin_light(symbol):
    from signals import (
        get_funding_rate, get_open_interest, get_long_short_ratio,
        get_volume_ratio, get_rsi, get_chart_data,
        detect_phase, calculate_score, detect_trigger, detect_exhaustion,
        calculate_targets, get_taker_volume, get_cvd, get_multi_timeframe
    )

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

    signals['taker_ratio'], signals['taker_ratio_recent'] = get_taker_volume(symbol)
    signals['cvd'], signals['cvd_direction'] = get_cvd(symbol)

    # 특별감시: 15m까지 포함
    mtf = get_multi_timeframe(symbol, include_short=True)
    signals['mtf'] = mtf

    phase = detect_phase(signals)
    total, chart_score, onchain_score, triggered, chart_signals, onchain_signals = calculate_score(signals)
    trigger_score, trigger_signals, is_second = detect_trigger(signals)
    exhaust_score, exhaust_signals = detect_exhaustion(signals)

    if phase == 'bottom' and trigger_score >= 50:
        phase = 'trigger'

    targets = None
    if phase in ('trigger', 'pump_early', 'pump_mid', 'pump_late'):
        targets = calculate_targets(signals, phase, symbol)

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
        'exhaust_score': exhaust_score,
        'exhaust_signals': exhaust_signals,
        'targets': targets,
    }


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 워치리스트 관리
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def update_watchlist(trigger, pumping):
    with _watchlist_lock:
        now = time.time()
        new_coins = []
        for r in trigger + pumping:
            sym = r['symbol']
            price = r['signals'].get('current_price', 0) or 0
            if sym not in _watchlist:
                new_coins.append(sym)
            _watchlist[sym] = {
                'peak_price': max(price, _watchlist.get(sym, {}).get('peak_price', 0)),
                'added_at': _watchlist.get(sym, {}).get('added_at', now),
                'last_phase': r['phase'],
                'last_price': price,
                'targets': r.get('targets'),
                'tp_alerted': _watchlist.get(sym, {}).get('tp_alerted', set()),
            }
        if new_coins:
            print("\n🔔 워치리스트 추가: " + ", ".join(new_coins))
            send_message("🔔 <b>워치리스트 등록</b>\n" + ", ".join(new_coins) + "\n10분마다 특별 감시 시작")

def send_watchlist_status():
    with _watchlist_lock:
        coins = dict(_watchlist)
    if not coins:
        send_message("📋 워치리스트 비어있음")
        return

    lines = ["📋 <b>특별감시 현황</b> (" + str(len(coins)) + "개)\n"]
    phase_names = {
        'bottom': '🔵바닥', 'trigger': '🟡방아쇠', 'pump_early': '🟢초기',
        'pump_mid': '🟠중기', 'pump_late': '🔴후기'
    }
    for sym, info in coins.items():
        phase = phase_names.get(info.get('last_phase', ''), '?')
        peak = info.get('peak_price', 0)
        last_price = info.get('last_price', 0)
        mins = round((time.time() - info.get('added_at', time.time())) / 60)

        price_txt = "$" + fmt_price(last_price) if last_price else "?"
        peak_txt = "$" + fmt_price(peak) if peak else "?"

        line = phase + " <b>" + sym + "</b> | " + price_txt + " | 고점:" + peak_txt + " | " + str(mins) + "분째"

        t = info.get('targets')
        if t:
            line += "\n  시총:$" + fmt_mc(t['current_mc']) + " → TP1:$" + fmt_price(t['tp1']) + " TP2:$" + fmt_price(t['tp2'])

        lines.append(line)

    send_message("\n".join(lines))

def watchlist_add(symbol):
    sym = symbol.upper()
    with _watchlist_lock:
        if sym in _watchlist:
            return "이미 워치리스트에 있음: " + sym
        _watchlist[sym] = {
            'peak_price': 0,
            'added_at': time.time(),
            'last_phase': 'bottom',
            'last_price': 0,
            'targets': None,
            'tp_alerted': set(),
        }
    send_message("🔔 <b>" + sym + "</b> 워치리스트 수동 등록")
    return "추가됨: " + sym

def watchlist_remove(symbol):
    sym = symbol.upper()
    with _watchlist_lock:
        if sym not in _watchlist:
            return "워치리스트에 없음: " + sym
        _watchlist.pop(sym)
    send_message("🔕 <b>" + sym + "</b> 워치리스트 제거")
    return "제거됨: " + sym


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 워치리스트 10분 스캔 (강화: 상세정보, TP도달알림)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def run_watchlist_scan():
    with _watchlist_lock:
        coins = list(_watchlist.keys())
    if not coins:
        return  # 비어있으면 조용히 스킵

    print("\n⏱️ 워치리스트 스캔 (" + str(len(coins)) + "개): " + ", ".join(coins))

    remove_list = []
    alerts = []

    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = {executor.submit(analyze_coin_light, coin): coin for coin in coins}
        for future in as_completed(futures):
            coin = futures[future]
            try:
                r = future.result()
                price = r['signals'].get('current_price', 0) or 0
                phase = r['phase']
                rsi = r['signals'].get('rsi', '?')
                funding = r['signals'].get('funding_rate', 0) or 0

                with _watchlist_lock:
                    info = _watchlist.get(coin, {})
                    peak = info.get('peak_price', price)
                    last_phase = info.get('last_phase', '')
                    tp_alerted = info.get('tp_alerted', set())

                    if price > peak:
                        _watchlist[coin]['peak_price'] = price

                # TP 도달 알림
                t = r.get('targets')
                if t and price > 0:
                    for tp_key, tp_label in [('tp1', 'TP1'), ('tp2', 'TP2'), ('tp3', 'TP3'), ('tp4', 'TP4')]:
                        tp_price = t.get(tp_key)
                        if tp_price and price >= tp_price and tp_key not in tp_alerted:
                            alerts.append(
                                "🎯 <b>[" + coin + "] " + tp_label + " 도달!</b>\n"
                                "현재가: $" + str(price) + " (타겟: $" + fmt_price(tp_price) + " → $" + fmt_mc(t[tp_key + '_mc']) + ")\n"
                                "💡 " + t['strategy']
                            )
                            with _watchlist_lock:
                                if coin in _watchlist:
                                    if not isinstance(_watchlist[coin].get('tp_alerted'), set):
                                        _watchlist[coin]['tp_alerted'] = set()
                                    _watchlist[coin]['tp_alerted'].add(tp_key)

                # 등급 전환
                phase_order = {'bottom': 0, 'trigger': 1, 'pump_early': 2, 'pump_mid': 3, 'pump_late': 4}
                old_rank = phase_order.get(last_phase, 0)
                new_rank = phase_order.get(phase, 0)
                phase_names = {
                    'bottom': '🔵바닥', 'trigger': '🟡방아쇠', 'pump_early': '🟢펌핑초기',
                    'pump_mid': '🟠펌핑중기', 'pump_late': '🔴펌핑후기'
                }

                if new_rank > old_rank:
                    alert_line = (
                        "⬆️ <b>[" + coin + "]</b> " + phase_names.get(last_phase, last_phase) +
                        " → " + phase_names.get(phase, phase) +
                        " | $" + str(price) + " | RSI:" + str(rsi)
                    )
                    if t:
                        alert_line += "\n🎯 TP1:$" + fmt_price(t['tp1']) + "→$" + fmt_mc(t['tp1_mc'])
                        alert_line += " | TP2:$" + fmt_price(t['tp2']) + "→$" + fmt_mc(t['tp2_mc'])
                        alert_line += "\n💡 " + t['strategy']
                    alerts.append(alert_line)

                if new_rank < old_rank and old_rank >= 2:
                    strategy_hint = ""
                    if old_rank >= 3 and new_rank <= 1:
                        strategy_hint = "\n💡 모멘텀 급약화 | 보유시 분할 익절 추천"
                    elif old_rank >= 2 and new_rank == 1:
                        strategy_hint = "\n💡 방아쇠로 복귀 | 재진입 구간 관찰"
                    alerts.append(
                        "⬇️ <b>[" + coin + "]</b> " + phase_names.get(last_phase, last_phase) +
                        " → " + phase_names.get(phase, phase) +
                        " | $" + str(price) + " (모멘텀 약화)" + strategy_hint
                    )

                # 끝물 경고 (완화된 임계값)
                if r['exhaust_score'] >= EXHAUST_ALERT_THRESHOLD:
                    alerts.append(
                        "🔴 <b>[" + coin + "] 끝물 경고!</b> (" + str(r['exhaust_score']) + "점)\n"
                        "$" + str(price) + " | RSI:" + str(rsi) +
                        " | 펀딩:" + str(round(funding, 4)) +
                        "\n⚠️ " + " | ".join(r['exhaust_signals'][:3])
                    )

                # -30% 하락 제거
                if peak > 0 and price < peak * 0.7:
                    remove_list.append(coin)
                    alerts.append("📉 [" + coin + "] 고점 대비 -" + str(round((1 - price / peak) * 100)) + "% 하락 → 감시 해제")

                with _watchlist_lock:
                    if coin in _watchlist:
                        _watchlist[coin]['last_phase'] = phase
                        _watchlist[coin]['last_price'] = price
                        _watchlist[coin]['targets'] = t

                exhaust_tag = (" 🔴끝물:" + str(r['exhaust_score'])) if r['exhaust_score'] >= EXHAUST_WARNING_THRESHOLD else ""
                print("  ⏱️ [" + coin + "] " + phase + " | 차트:" + str(r['chart_score']) + " 총:" + str(r['score']) + exhaust_tag)

            except Exception as e:
                print("  ⏱️ [" + coin + "] 오류: " + str(e))

    with _watchlist_lock:
        for coin in remove_list:
            _watchlist.pop(coin, None)

    if alerts:
        msg = "⏱️ <b>워치리스트 업데이트</b>\n\n" + "\n\n".join(alerts)
        send_message(msg)
    # 변동 없으면 워치리스트 현황 생략 (알림 노이즈 제거)

    # ── 방아쇠/펌핑/바닥 가격 실시간 업데이트 ──
    _refresh_scan_prices()

    # ── 시간대별 변동 랭킹 ──
    _send_price_ranking()

    # ── 거래소 월렛 실시간 감시 ──
    try:
        _realtime_exchange_monitor()
    except Exception as e:
        print("  🔬 실시간 감시 오류: " + str(e))


def _refresh_scan_prices():
    """방아쇠/펌핑/바닥 코인의 현재가를 빠르게 업데이트 (온체인 생략)"""
    s = scan_state.get_state()
    updated_lists = {}
    for category in ('trigger', 'pumping', 'bottom', 'crashing'):
        coins = s.get(category, [])
        if not coins:
            updated_lists[category] = coins
            continue
        updated = []
        for r in coins:
            sym = r['symbol']
            try:
                url = "https://fapi.binance.com/fapi/v1/ticker/24hr?symbol=" + sym + "USDT"
                resp = requests.get(url, timeout=5)
                if resp.status_code == 200:
                    data = resp.json()
                    new_price = float(data.get('lastPrice', 0))
                    new_change = round(float(data.get('priceChangePercent', 0)), 1)
                    if new_price > 0:
                        r['signals']['current_price'] = new_price
                        r['signals']['price_change_24h'] = new_change
            except:
                pass
            updated.append(r)
        updated_lists[category] = updated
    # state 업데이트
    with scan_state._lock:
        for category, coins in updated_lists.items():
            scan_state._state[category] = coins
    print("  📊 스캔 코인 가격 업데이트 완료 (" + str(sum(len(v) for v in updated_lists.values())) + "개)")

def _send_price_ranking():
    """10분/1시간/4시간/24시간 상승/하락 랭킹"""
    # 대상: 워치리스트 + 마지막 스캔의 방아쇠/펌핑 코인 (최대 30개)
    s = scan_state.get_state()
    candidates = set()
    with _watchlist_lock:
        candidates.update(_watchlist.keys())
    for r in s.get('trigger', []) + s.get('pumping', []) + s.get('crashing', []):
        candidates.add(r['symbol'])
    candidates = list(candidates)[:30]

    if not candidates:
        return

    print("\n📊 가격 랭킹 계산 중 (" + str(len(candidates)) + "개)...")
    data = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        futures = {executor.submit(get_timeframe_changes, sym): sym for sym in candidates}
        for future in as_completed(futures):
            sym = futures[future]
            try:
                result = future.result()
                if result:
                    data[sym] = result
            except:
                pass

    if not data:
        return

    # state에 랭킹 저장 (웹 대시보드용)
    scan_state.update_timeframe_rankings(data)

    timeframes = [('15m', '⏱️ 10~15분'), ('1h', '🕐 1시간'), ('4h', '🕓 4시간'), ('24h', '📅 24시간')]

    # 큰 변동 감지: 1h 이상에서 10%+ 움직임이 있으면 알림
    big_movers = []
    for tf in ['1h', '4h', '24h']:
        for sym, d in data.items():
            if tf in d and abs(d[tf]) >= 10:
                big_movers.append((sym, tf, d[tf]))

    if not big_movers:
        print("  📊 랭킹: 큰 변동 없음 — 알림 생략")
        return

    lines = ["📊 <b>시간대별 변동 랭킹</b>\n"]
    for tf, label in timeframes:
        valid = [(sym, d[tf]) for sym, d in data.items() if tf in d]
        if not valid:
            continue
        valid.sort(key=lambda x: x[1], reverse=True)

        top3_up   = valid[:3]
        top3_down = valid[-3:][::-1]

        lines.append(label)
        lines.append("  🚀 상승: " + ("  ".join(
            "<b>" + sym + "</b> " + ("+" if pct >= 0 else "") + str(pct) + "%"
            for sym, pct in top3_up if pct > 0
        ) or "없음"))
        lines.append("  📉 하락: " + ("  ".join(
            "<b>" + sym + "</b> " + str(pct) + "%"
            for sym, pct in top3_down if pct < 0
        ) or "없음"))
        lines.append("")

    send_message("\n".join(lines).strip())

def watchlist_loop():
    while True:
        time.sleep(WATCH_INTERVAL)
        try:
            run_watchlist_scan()
        except Exception as e:
            print("워치리스트 오류: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 1분 급변 감지 루프 (워치리스트 + 전체 모니터링)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

_last_prices = {}

def price_alert_loop():
    global _last_prices
    while True:
        time.sleep(PRICE_CHECK_INTERVAL)
        try:
            with _watchlist_lock:
                coins = list(_watchlist.keys())
            if not coins:
                continue

            for coin in coins:
                try:
                    url = "https://fapi.binance.com/fapi/v1/ticker/24hr?symbol=" + coin + "USDT"
                    r = requests.get(url, timeout=5)
                    data = r.json()
                    price = float(data['lastPrice'])
                    change_pct = float(data['priceChangePercent'])

                    last = _last_prices.get(coin, price)
                    short_change = (price - last) / last * 100 if last > 0 else 0
                    _last_prices[coin] = price

                    # 1분 내 급변 알림 (5%+ 상승 / -5%+ 하락)
                    sc1 = round(short_change, 1)
                    if short_change >= 8:
                        scan_state.add_price_alert(coin, 'surge', price, sc1)
                        send_message(
                            "🚀 <b>급등 [" + coin + "]</b>\n"
                            "$" + str(price) + " (+" + str(sc1) + "% / 1분)\n"
                            "24h: +" + str(change_pct) + "%"
                        )
                    elif short_change >= 5:
                        scan_state.add_price_alert(coin, 'rise', price, sc1)
                        send_message(
                            "📈 <b>상승 [" + coin + "]</b>\n"
                            "$" + str(price) + " (+" + str(sc1) + "% / 1분)\n"
                            "24h: " + str(change_pct) + "%"
                        )
                    elif short_change <= -10:
                        scan_state.add_price_alert(coin, 'crash', price, sc1)
                        send_message(
                            "🆘 <b>폭락 경보 [" + coin + "]</b>\n"
                            "$" + str(price) + " (" + str(sc1) + "% / 1분)\n"
                            "24h: " + str(change_pct) + "% | ⚠️ 보유 중이라면 손절 검토"
                        )
                    elif short_change <= -5:
                        scan_state.add_price_alert(coin, 'drop', price, sc1)
                        send_message(
                            "📉 <b>급락 [" + coin + "]</b>\n"
                            "$" + str(price) + " (" + str(sc1) + "% / 1분)\n"
                            "24h: " + str(change_pct) + "%"
                        )

                    # TP 도달 실시간 체크
                    with _watchlist_lock:
                        info = _watchlist.get(coin, {})
                        t = info.get('targets')
                        tp_alerted = info.get('tp_alerted', set())
                    if t:
                        for tp_key, tp_label in [('tp1', 'TP1'), ('tp2', 'TP2'), ('tp3', 'TP3'), ('tp4', 'TP4')]:
                            tp_price = t.get(tp_key)
                            if tp_price and price >= tp_price and tp_key not in tp_alerted:
                                send_message(
                                    "🎯 <b>[" + coin + "] " + tp_label + " 도달!</b>\n"
                                    "$" + str(price) + " → $" + fmt_mc(t[tp_key + '_mc'])
                                )
                                with _watchlist_lock:
                                    if coin in _watchlist:
                                        if not isinstance(_watchlist[coin].get('tp_alerted'), set):
                                            _watchlist[coin]['tp_alerted'] = set()
                                        _watchlist[coin]['tp_alerted'].add(tp_key)

                except:
                    continue
        except:
            pass


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 포트폴리오 명령어
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def portfolio_add(symbol, avg_price):
    sym = symbol.upper()
    with _portfolio_lock:
        _portfolio[sym] = {'avg_price': avg_price, 'added_at': time.time()}
        save_portfolio()
    send_message("💼 <b>" + sym + "</b> 평단 $" + str(avg_price) + " 등록")

def portfolio_remove(symbol):
    sym = symbol.upper()
    with _portfolio_lock:
        if sym not in _portfolio:
            send_message("포트폴리오에 없음: " + sym)
            return
        _portfolio.pop(sym)
        save_portfolio()
    send_message("💼 <b>" + sym + "</b> 포트폴리오 제거")

def portfolio_show():
    with _portfolio_lock:
        coins = dict(_portfolio)
    if not coins:
        send_message("💼 포트폴리오 비어있음")
        return

    lines = ["💼 <b>포트폴리오</b> (" + str(len(coins)) + "개)\n"]

    for sym, info in coins.items():
        avg = info['avg_price']
        try:
            url = "https://fapi.binance.com/fapi/v1/ticker/price?symbol=" + sym + "USDT"
            r = requests.get(url, timeout=5)
            current = float(r.json()['price'])
            pnl = round((current - avg) / avg * 100, 1)
            pnl_txt = ("+" if pnl > 0 else "") + str(pnl) + "%"
            pnl_emoji = "🟢" if pnl > 0 else "🔴"

            line = pnl_emoji + " <b>" + sym + "</b> | 평단:$" + fmt_price(avg) + " → $" + fmt_price(current) + " (" + pnl_txt + ")"

            # TP까지 거리
            from signals import get_supply, calculate_targets, get_chart_data, detect_phase, get_funding_rate, get_open_interest
            supply_data = get_supply(sym)
            if supply_data and supply_data.get('circulating'):
                circ = supply_data['circulating']
                mc = current * circ
                tp1_price = 300_000_000 / circ
                tp2_price = 500_000_000 / circ
                tp3_price = 1_000_000_000 / circ
                tp1_left = round((tp1_price - current) / current * 100, 1) if current < tp1_price else 0
                line += "\n  시총:$" + fmt_mc(mc) + " | TP1까지:" + ("+" + str(tp1_left) + "%" if tp1_left > 0 else "도달✅")

            lines.append(line)
        except:
            lines.append("❓ <b>" + sym + "</b> | 평단:$" + str(avg) + " (가격 조회 실패)")

    send_message("\n".join(lines))

def portfolio_detail(symbol):
    """특정 코인의 포트폴리오 분석 — 평단 + 현재 흐름 + 추천 방향"""
    sym = symbol.upper()
    with _portfolio_lock:
        pf = _portfolio.get(sym)

    if not pf:
        send_message(
            "💼 [" + sym + "] 포트폴리오에 없음.\n"
            "먼저 <b>/평단 " + sym + " 가격</b> 으로 등록하세요."
        )
        return

    send_message("📊 <b>[" + sym + "]</b> 분석 중...")
    try:
        r = analyze_coin(sym, include_short_tf=True)
        s = r['signals']
        phase = r['phase']
        price = s.get('current_price', 0) or 0
        avg   = pf['avg_price']
        pnl   = round((price - avg) / avg * 100, 1) if avg > 0 and price > 0 else 0

        phase_names = {
            'bottom': '🔵 바닥', 'trigger': '🟡 방아쇠',
            'pump_early': '🟢 펌핑초기', 'pump_mid': '🟠 펌핑중기', 'pump_late': '🔴 펌핑후기'
        }
        pnl_emoji = "🟢" if pnl >= 10 else "🔴" if pnl < -10 else "⚪"

        meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
        meta_txt = " <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""
        lines = [
            "💼 <b>[" + sym + "]</b> 포트폴리오 분석" + meta_txt,
            "━━━━━━━━━━━━━━━━",
            "",
            pnl_emoji + " 평단: $" + fmt_price(avg) + "  →  현재: $" + fmt_price(price),
            "   수익률: " + ("+" if pnl >= 0 else "") + str(pnl) + "%",
            "",
            "단계: " + phase_names.get(phase, phase),
            "📊 차트 " + str(r['chart_score']) + "점  |  ⛓️ 온체인 " + str(r['onchain_score']) + "점  |  🎯 총 " + str(r['score']) + "점",
            "방아쇠 " + str(r['trigger_score']) + "점  |  끝물 " + str(r['exhaust_score']) + "점",
        ]

        # 핵심 지표
        funding  = s.get('funding_rate', 0) or 0
        long_r   = s.get('long_ratio')
        oi_change = s.get('oi_change')
        detail = ["펀딩: " + str(round(funding, 4))]
        if long_r is not None:
            detail.append("롱: " + str(round(long_r * 100, 1)) + "%")
        if oi_change is not None:
            detail.append("OI: " + ("+" if oi_change >= 0 else "") + str(round(oi_change * 100, 1)) + "%")
        lines.append("  ".join(detail))

        # 온체인 요약
        onchain_pts = []
        if s.get('smart_money_buying'):
            onchain_pts.append("💎 스마트머니 매수")
        if s.get('smart_money_selling'):
            onchain_pts.append("⚠️ 스마트머니 매도")
        if s.get('whale_accumulating'):
            onchain_pts.append("🐋 고래매집")
        if s.get('dump_warning'):
            onchain_pts.append("🚨 거래소입금")
        if onchain_pts:
            lines.append("⛓️ " + " | ".join(onchain_pts))
        elif not (s.get('top10_concentration') or s.get('arkham_score')):
            lines.append("⛓️ 온체인 데이터 없음 (체인 미지원)")

        # 핵심 시그널 (방아쇠 or 끝물)
        key_sigs = r.get('trigger_signals') or r.get('exhaust_signals') or []
        if key_sigs:
            lines.append("📌 " + " | ".join(key_sigs[:3]))

        # ── 추천 방향 (평단 고려) ──
        exhaust = r['exhaust_score']
        trigger_sc = r['trigger_score']
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━")

        crash_ph = r.get('crash_phase')
        if crash_ph == 'crash_panic':
            lines.append("🆘 <b>패닉셀 진행 중</b>")
            lines.append("   즉시 손절 or 전량 정리 강력 권고")
        elif phase == 'pump_late' or exhaust >= 65:
            lines.append("🔴 <b>익절 권고</b>")
            if pnl > 30:
                lines.append("   +" + str(pnl) + "% 수익 — 50%+ 즉시 익절")
            elif pnl > 0:
                lines.append("   소폭 수익 — 전량 익절 고려")
            else:
                lines.append("   손실 중이나 끝물 신호 강함 — 손절 검토")
            if r.get('exhaust_signals'):
                lines.append("   ⚠️ " + " | ".join(r['exhaust_signals'][:3]))
        elif phase == 'pump_mid':
            if exhaust >= 45:
                lines.append("🟡 <b>분할 익절 시작</b>")
                t = r.get('targets')
                lines.append("   TP1에서 30~50% 익절 추천" + (" | TP1: $" + fmt_price(t['tp1']) if t else ""))
            else:
                lines.append("🟠 <b>보유 유지</b>")
                lines.append("   중기 펌핑 지속 중 — TP1 도달 시 30% 익절")
        elif phase == 'pump_early':
            if pnl < -15:
                lines.append("🟢 <b>추가 매수 가능</b> (위험 분산 주의)")
                lines.append("   펌핑 초기 + 손실 중 — 소량 물타기 가능하나 리스크 존재")
            else:
                lines.append("🟢 <b>보유/추가 매수</b>")
                lines.append("   펌핑 초기 — TP1 대기 or 소량 추가")
        elif phase == 'trigger':
            if pnl < -20:
                lines.append("🟡 <b>추가 매수 고려</b> (평단 낮추기)")
                lines.append("   방아쇠 " + str(trigger_sc) + "점 — 소량 추가 후 TP 대기")
            else:
                lines.append("🟡 <b>보유 유지</b>")
                lines.append("   방아쇠 단계 — 펌핑 진입 대기 중")
        else:  # bottom
            if pnl < -25:
                lines.append("🔴 <b>손절 검토</b>")
                lines.append("   -" + str(abs(pnl)) + "% 손실 + 바닥 단계 — 손절 후 재진입 전략 고려")
            elif trigger_sc >= 40:
                lines.append("🔵 <b>보유</b> (방아쇠 근접)")
                lines.append("   방아쇠 " + str(trigger_sc) + "점 — 조금만 더 기다리면 신호 올 수 있음")
            else:
                lines.append("🔵 <b>관망</b>")
                lines.append("   아직 바닥 단계 — 방아쇠 신호 대기, 추가 매수 보류")

        # TP/SL
        t = r.get('targets')
        if t:
            lines.append("")
            lines.append("🎯 TP1: $" + fmt_price(t['tp1']) + " (+" + str(t['tp1_pct']) + "%) → $" + fmt_mc(t['tp1_mc']))
            lines.append("   TP2: $" + fmt_price(t['tp2']) + " (+" + str(t['tp2_pct']) + "%) → $" + fmt_mc(t['tp2_mc']))
            lines.append("🛑 SL: $" + fmt_price(t['sl']) + " (" + str(t['sl_pct']) + "%)")
            lines.append("💡 " + t['strategy'])

        send_message("\n".join(lines))
    except Exception as e:
        send_message("❌ [" + sym + "] 분석 실패: " + str(e))


def timing_check(symbol):
    sym = symbol.upper()
    send_message("⏰ <b>[" + sym + "]</b> 타이밍 분석 중...")

    try:
        r = analyze_coin(sym, include_short_tf=True)
        phase = r['phase']
        s = r['signals']
        price = s.get('current_price', 0)

        phase_names = {
            'bottom': '🔵바닥', 'trigger': '🟡방아쇠', 'pump_early': '🟢펌핑초기',
            'pump_mid': '🟠펌핑중기', 'pump_late': '🔴펌핑후기'
        }

        meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
        meta_txt = " <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""
        lines = [
            "⏰ <b>[" + sym + "]</b> 타이밍 분석" + meta_txt,
            "━━━━━━━━━━━━━━━━",
            "",
            "단계: " + phase_names.get(phase, phase),
            "현재가: $" + str(price),
        ]

        # 멀티타임프레임 요약
        mtf = s.get('mtf', {})
        if mtf:
            lines.append("")
            lines.append("📊 <b>타임프레임</b>")
            for tf, data in sorted(mtf.items()):
                rsi_txt = "RSI:" + str(data['rsi']) if data.get('rsi') else ""
                lines.append("  " + tf + ": " + ("+" if data['change_3'] >= 0 else "") +
                           str(data['change_3']) + "%(3봉) | 거래량:" + str(data['vol_ratio']) + "배 | " + rsi_txt)

        # CVD/Taker
        cvd_dir = s.get('cvd_direction', '?')
        taker = s.get('taker_ratio', '?')
        lines.append("")
        lines.append("CVD: " + str(cvd_dir) + " | Taker: " + str(taker))

        # 추천 방향
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━")

        if phase == 'bottom':
            if r['trigger_score'] >= 40:
                lines.append("💡 <b>관망→준비</b>: 방아쇠 근접 (" + str(r['trigger_score']) + "점). 소량 관찰 진입 가능")
            else:
                lines.append("💡 <b>관망</b>: 아직 시그널 부족. 매수 보류")
        elif phase == 'trigger':
            lines.append("💡 <b>소량 선진입</b>: 방아쇠 단계. 총자금 10-20% 분할 진입 추천")
        elif phase == 'pump_early':
            lines.append("💡 <b>적극 진입</b>: 초기 펌핑. 총자금 30-50% 진입")
        elif phase == 'pump_mid':
            exhaust = r['exhaust_score']
            if exhaust >= EXHAUST_WARNING_THRESHOLD:
                lines.append("💡 <b>분할 익절</b>: 중기 + 끝물징후 (" + str(exhaust) + "점). 30-50% 익절")
            else:
                lines.append("💡 <b>보유/일부 익절</b>: 중기 펌핑. TP1에서 30% 익절 추천")
        elif phase == 'pump_late':
            lines.append("💡 <b>즉시 익절</b>: 후기 단계. 50%+ 즉시 익절, 추격 절대 금지")

        # 포트폴리오 연동
        with _portfolio_lock:
            pf = _portfolio.get(sym)
        if pf:
            avg = pf['avg_price']
            pnl = round((price - avg) / avg * 100, 1)
            lines.append("")
            lines.append("💼 평단: $" + str(avg) + " | 수익: " + ("+" if pnl > 0 else "") + str(pnl) + "%")

        t = r.get('targets')
        if t:
            lines.append("")
            lines.append("🎯 TP1:$" + fmt_price(t['tp1']) + "(+" + str(t['tp1_pct']) + "%) | TP2:$" + fmt_price(t['tp2']) + "(+" + str(t['tp2_pct']) + "%)")
            lines.append("🛑 SL:$" + fmt_price(t['sl']) + "(" + str(t['sl_pct']) + "%)")

        send_message("\n".join(lines))
    except Exception as e:
        send_message("❌ 타이밍 분석 실패: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /딥스캔 — RAVE/LAB 패턴 거래소 월렛 추적
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /온체인 — 온체인 점수 단독 조회
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_onchain(symbol):
    sym = symbol.upper()
    send_message("⛓️ <b>[" + sym + "]</b> 온체인 분석 중...")
    try:
        from onchain import analyze_onchain, get_market_cap
        mcap = get_market_cap(sym)
        onchain = analyze_onchain(sym, mcap=mcap, force=True)
        msg = fmt_onchain(sym, onchain, mcap)
        send_message(msg)
    except Exception as e:
        send_message("❌ 온체인 분석 실패: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /고래 — 고래 엔티티 TOP
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_whales(symbol):
    sym = symbol.upper()
    send_message("🐋 <b>[" + sym + "]</b> 고래 추적 중...")
    try:
        from onchain import analyze_onchain, get_market_cap
        mcap = get_market_cap(sym)
        onchain = analyze_onchain(sym, mcap=mcap, force=True)
        msg = fmt_whales(sym, onchain)
        send_message(msg)
    except Exception as e:
        send_message("❌ 고래 분석 실패: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /흐름 — 거래소별 유입/유출
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_flow(symbol):
    sym = symbol.upper()
    send_message("💰 <b>[" + sym + "]</b> 거래소 흐름 분석 중...")
    try:
        r = deep_scan_exchange_flows(sym)
        msg = fmt_flow(sym, r)
        while msg:
            if len(msg) <= 3800:
                send_message(msg)
                break
            cut = msg.rfind('\n', 0, 3800)
            if cut == -1:
                cut = 3800
            send_message(msg[:cut])
            msg = msg[cut:].lstrip('\n')
    except Exception as e:
        send_message("❌ 흐름 분석 실패: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /비교 — 멀티 코인 온체인 비교표
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_compare(symbols):
    syms = [s.upper() for s in symbols if s.strip()]
    if len(syms) < 2:
        send_message("형식: /비교 RAVE MYX COAI (2개 이상)")
        return
    send_message("📊 <b>" + " vs ".join(syms) + "</b> 비교 중...")
    try:
        from onchain import analyze_onchain, get_market_cap
        results = []
        for sym in syms[:8]:
            mcap = get_market_cap(sym)
            onchain = analyze_onchain(sym, mcap=mcap)
            results.append({
                'symbol': sym,
                'arkham_score': onchain.get('arkham_score', 0),
                'top10': onchain.get('top10_concentration', '-'),
                'sm_pct': onchain.get('smart_money_pct', 0),
                'net_72h': onchain.get('net_flow_72h', 0),
                'whale_acc': onchain.get('whale_accumulating', False),
                'sm_buy': onchain.get('smart_money_buying', False),
                'dump': onchain.get('dump_warning', False),
            })
        msg = fmt_compare(results)
        send_message(msg)
    except Exception as e:
        send_message("❌ 비교 분석 실패: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /세력 — 엔티티 포트폴리오 크로스체크
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_entity(symbol):
    sym = symbol.upper()
    send_message("🏦 <b>[" + sym + "]</b> 세력 크로스체크 중...")
    try:
        from onchain import arkham_get_token_holders, arkham_get_entity_portfolio, get_contract_info, get_market_cap, ARKHAM_CHAIN_MAP
        info = get_contract_info(sym)
        if not info:
            send_message("❌ " + sym + " 계약 정보 없음")
            return

        holders = arkham_get_token_holders(info['contract'], info['chain_id'])
        if not holders or not holders.get('whale_entities'):
            send_message("❌ " + sym + " 홀더 데이터 없음")
            return

        whale_holdings = []
        for wh in holders['whale_entities'][:8]:
            entry = dict(wh)
            if wh.get('name') and wh.get('is_smart'):
                portfolio = arkham_get_entity_portfolio(wh['name'])
                if portfolio and portfolio.get('holdings'):
                    entry['portfolio'] = [
                        {'symbol': h.get('token', {}).get('symbol', h.get('symbol', '?')),
                         'usd': float(h.get('valueUSD', h.get('usd', 0)) or 0)}
                        for h in portfolio['holdings'][:5]
                    ]
                else:
                    entry['portfolio'] = []
            else:
                entry['portfolio'] = []
            whale_holdings.append(entry)

        sm_tracker = {}
        for wh in whale_holdings:
            if wh.get('is_smart') and wh.get('portfolio'):
                sm_tracker[wh['name']] = {
                    'type': wh.get('type', ''),
                    'holdings': [{'symbol': h.get('symbol', '?'), 'usd': h.get('usd', 0)} for h in wh['portfolio']],
                    'source_coin': sym,
                }
        if sm_tracker:
            scan_state.update_smart_money_tracker(sm_tracker)

        msg = fmt_entity(sym, None, whale_holdings)
        while msg:
            if len(msg) <= 3800:
                send_message(msg)
                break
            cut = msg.rfind('\n', 0, 3800)
            if cut == -1:
                cut = 3800
            send_message(msg[:cut])
            msg = msg[cut:].lstrip('\n')
    except Exception as e:
        send_message("❌ 세력 분석 실패: " + str(e))
        import traceback
        traceback.print_exc()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /시총 — 레퍼런스 코인 시총 순위 + 온체인 활동비
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_mcap():
    send_message("📊 시총 순위 조회 중...")
    try:
        from onchain import analyze_onchain, get_market_cap
        from config import REFERENCE_COINS
        results = []
        for sym in REFERENCE_COINS:
            mcap = get_market_cap(sym)
            onchain = analyze_onchain(sym, mcap=mcap)
            results.append({
                'symbol': sym,
                'mcap': mcap,
                'arkham_score': onchain.get('arkham_score', 0),
                'net_72h': onchain.get('net_flow_72h', 0),
                'sm_pct': onchain.get('smart_money_pct', 0),
            })
        msg = fmt_mcap_ranking(results)
        send_message(msg)
    except Exception as e:
        send_message("❌ 시총 조회 실패: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /vc — Tobi 전략 VC 분석
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_vc(symbol):
    sym = symbol.upper()
    send_message("📊 <b>[" + sym + "]</b> Tobi 전략 분석 중...")
    try:
        from onchain import analyze_onchain, get_market_cap
        intel = get_coin_intel(sym)
        if not intel:
            send_message("❌ " + sym + " CryptoRank 데이터 없음")
            return
        mcap = get_market_cap(sym)
        onchain = analyze_onchain(sym, mcap=mcap)
        sm_names = onchain.get('smart_money_names', [])
        tobi = tobi_score(intel, arkham_smart_names=sm_names)
        msg = fmt_tobi_report(sym, intel, tobi, arkham_names=sm_names)
        send_message(msg)
        scan_state.update_vc_intel(sym, intel, tobi)
    except Exception as e:
        send_message("❌ VC 분석 실패: " + str(e))
        import traceback
        traceback.print_exc()


def cmd_vc_ranking():
    send_message("📊 Tobi 전략 일괄 분석 중...")
    try:
        from onchain import analyze_onchain, get_market_cap
        from config import REFERENCE_COINS
        results = []
        for sym in REFERENCE_COINS:
            intel = get_coin_intel(sym)
            if not intel:
                continue
            mcap = get_market_cap(sym)
            onchain = analyze_onchain(sym, mcap=mcap)
            sm_names = onchain.get('smart_money_names', [])
            tobi = tobi_score(intel, arkham_smart_names=sm_names)
            results.append({'symbol': sym, 'intel': intel, 'tobi': tobi})
            scan_state.update_vc_intel(sym, intel, tobi)

        results.sort(key=lambda x: x['tobi']['score'], reverse=True)
        lines = [
            "📊 <b>Tobi 전략 랭킹</b>",
            "━━━━━━━━━━━━",
            "",
        ]
        header = "코인     | Tobi | 시총       | ATH%  | VC  | 섹터"
        lines.append("<code>" + header + "</code>")
        lines.append("<code>" + "─" * len(header) + "</code>")
        for r in results:
            i = r['intel']
            t = r['tobi']
            sym = r['symbol'].ljust(8)
            sc = str(t['score']).rjust(4)
            mcap = i.get('mcap', 0)
            mc_txt = ("$" + str(round(mcap / 1e6)) + "M").rjust(10) if mcap > 0 else "N/A".rjust(10)
            ath = ("-" + str(round(i.get('ath_drop_pct', 0))) + "%").rjust(5)
            vc_txt = ("T" + str(t.get('best_vc_tier', 4))).rjust(3) if t.get('vc_names') else "  -"
            cat = (i.get('category', '') or '?')[:6].ljust(6)
            lines.append("<code>" + sym + " | " + sc + " | " + mc_txt + " | " + ath + " | " + vc_txt + " | " + cat + "</code>")

        lines.append("")
        lines.append("💡 Tobi: 소형시총 + ATH 눌림 + VC배킹 + 신규상장")
        send_message("\n".join(lines))
    except Exception as e:
        send_message("❌ VC 랭킹 실패: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /alias — 심볼 수동 매핑
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_alias(args_text):
    """
    /alias SPORTFUN         → 자동 조회 후 결과 표시
    /alias SPORTFUN sport-fun → CoinGecko ID 수동 지정
    /alias SPORTFUN contract=0x... chain=56 → 직접 등록
    """
    parts = args_text.strip().split()
    if not parts:
        send_message("사용법: /alias SPORTFUN  또는  /alias SPORTFUN contract=0x... chain=56")
        return

    ticker = parts[0].upper()

    # 키=값 파싱
    kwargs = {}
    for p in parts[1:]:
        if '=' in p:
            k, v = p.split('=', 1)
            kwargs[k.strip()] = v.strip()

    if kwargs:
        r = set_alias(ticker, **kwargs)
        lines = ["✅ <b>[" + ticker + "]</b> alias 수동 등록"]
        if r.get('contract'):
            lines.append("📝 contract: " + r['contract'])
        if r.get('chain_id'):
            lines.append("📝 chain_id: " + r['chain_id'])
        if r.get('cg_id'):
            lines.append("📝 CoinGecko: " + r['cg_id'])
        send_message("\n".join(lines))
        return

    # 자동 조회
    send_message("🔍 <b>[" + ticker + "]</b> 심볼 자동 조회 중...")
    r = resolve(ticker, force=True)
    if not r:
        send_message("❌ " + ticker + " — CoinGecko/CMC에서 찾지 못함\n수동 등록: /alias " + ticker + " contract=0x... chain=56")
        return
    lines = [
        "✅ <b>[" + ticker + "]</b> → <b>" + r.get('name', '?') + "</b>",
        "CoinGecko ID: " + (r.get('cg_id') or '없음'),
        "CMC Slug: " + (r.get('cmc_slug') or '없음'),
        "Contract: " + (r.get('contract') or '없음'),
        "Chain ID: " + str(r.get('chain_id') or '없음'),
    ]
    send_message("\n".join(lines))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 가격 알림
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_alert_set(args_text):
    """
    /알람 RAVE 0.05         → $0.05 돌파 시 알림
    /알람 RAVE 0.02 하락    → $0.02 아래 시 알림
    """
    parts = args_text.strip().split()
    if len(parts) < 2:
        send_message("사용법: /알람 RAVE 0.05  또는  /알람 RAVE 0.02 하락")
        return
    sym = parts[0].upper()
    try:
        target = float(parts[1])
    except:
        send_message("❌ 가격이 올바르지 않음: " + parts[1])
        return
    direction = 'below' if len(parts) >= 3 and '하락' in parts[2] else 'above'
    dir_txt = "이하" if direction == 'below' else "돌파"
    scan_state.add_price_alert_user(sym, target, direction)
    send_message("🔔 <b>[" + sym + "]</b> $" + str(target) + " " + dir_txt + " 시 알림 등록")

def cmd_alert_list():
    alerts = scan_state.get_price_alerts()
    if not alerts:
        send_message("🔔 등록된 가격 알림 없음")
        return
    lines = ["🔔 <b>가격 알림 목록</b>"]
    for sym, lst in alerts.items():
        for i, a in enumerate(lst):
            dir_txt = "이하" if a['direction'] == 'below' else "돌파"
            lines.append("[" + str(i) + "] <b>" + sym + "</b> $" + str(a['target']) + " " + dir_txt)
    send_message("\n".join(lines))

def cmd_alert_remove(args_text):
    parts = args_text.strip().split()
    sym = parts[0].upper() if parts else ''
    idx = int(parts[1]) if len(parts) >= 2 else None
    ok = scan_state.remove_price_alert_user(sym, idx)
    send_message("✅ 알림 제거" if ok else "❌ 해당 알림 없음")


def _check_all_price_alerts(results):
    """스캔마다 호출 — 현재가로 알림 체크"""
    for r in results:
        sym = r['symbol']
        price = r['signals'].get('current_price', 0) or 0
        if price <= 0:
            continue
        fired = scan_state.check_price_alerts(sym, price)
        for a in fired:
            dir_txt = "이하" if a['direction'] == 'below' else "돌파"
            send_message(
                "🔔 <b>[" + sym + "] 가격 알림 발동!</b>\n"
                "현재가: $" + fmt_price(price) + "\n"
                "목표: $" + str(a['target']) + " " + dir_txt
            )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 섹터 히트맵
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def cmd_sector_heatmap():
    stats = scan_state.get_sector_stats()
    if not stats:
        send_message("📊 섹터 데이터 없음 — 스캔 후 재시도")
        return
    sorted_sectors = sorted(stats.items(), key=lambda x: -x[1]['avg_score'])
    lines = ["📊 <b>섹터 히트맵</b> (바닥점수 평균)"]
    for sector, data in sorted_sectors[:10]:
        avg = data['avg_score']
        count = data['count']
        bar = "█" * int(avg / 10) + "░" * (10 - int(avg / 10))
        emoji = "🔥" if avg >= 60 else "🟢" if avg >= 45 else "🟡" if avg >= 30 else "🔵"
        top = ", ".join(c['symbol'] for c in data['coins'][:3])
        lines.append(emoji + " <b>" + sector[:18] + "</b> " + bar + " " + str(avg) + "점 (" + str(count) + "개)")
        lines.append("   └ " + top)
    send_message("\n".join(lines))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 6시간 요약 리포트
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def send_6h_report(state_data):
    import time as _time
    import re as _re

    bottom    = state_data.get('bottom', [])
    trigger   = state_data.get('trigger', [])
    pumping   = state_data.get('pumping', [])
    exhausted = state_data.get('exhausted', [])
    market    = state_data.get('market', {}) or {}
    sector_stats = scan_state.get_sector_stats()
    now_str   = _time.strftime('%Y-%m-%d %H:%M', _time.localtime())

    lines = ["📋 <b>6시간 요약 리포트</b>  <code>" + now_str + "</code>", ""]

    # ── 1) 시장 스냅샷 ─────────────────────────────────────────
    btc_dom   = market.get('btc_dominance')
    fg        = market.get('fear_greed')
    fg_label  = market.get('fear_greed_label', '')
    total_mc  = market.get('total_market_cap')
    try:
        total_mc = float(total_mc) if total_mc is not None else None
    except (ValueError, TypeError):
        total_mc = None
    snap_parts = []
    if btc_dom:
        snap_parts.append("BTC도미 " + str(round(float(btc_dom), 1)) + "%")
    if fg is not None:
        snap_parts.append("공탐 " + str(fg) + " (" + fg_label + ")")
    if total_mc:
        if total_mc >= 1e12:
            snap_parts.append("시총 $" + str(round(total_mc / 1e12, 2)) + "T")
        else:
            snap_parts.append("시총 $" + str(round(total_mc / 1e9, 0)) + "B")
    if snap_parts:
        lines.append("📊 " + " | ".join(snap_parts))
        lines.append("")

    # ── 2) 봇 현황 ─────────────────────────────────────────────
    bot_data = {}
    try:
        stats = bt.get_stats()
        open_trades = stats.get('open_trades', [])
        bot_parts = []
        bot_parts.append("포지션 " + str(stats['open_count']) + "개")
        bot_parts.append("청산 " + str(stats['total']) + "건")
        if stats['total'] > 0:
            bot_parts.append("승률 " + str(stats['win_rate']) + "%")
            bot_parts.append("누적PnL " + ("+" if stats['total_pnl'] >= 0 else "") + str(stats['total_pnl']) + "%")
        bot_parts.append("자본 $" + str(round(stats['capital'])))
        lines.append("🤖 <b>봇 현황</b>: " + " | ".join(bot_parts))
        for t in open_trades[:4]:
            age_h = t.get('age_h', 0)
            lines.append("  └ " + t['symbol'] + " [" + t.get('entry_grade', '?') + "] " + str(age_h) + "h 보유")
        lines.append("")
        bot_data = {
            'open_count':        stats['open_count'],
            'total_closed':      stats['total'],
            'win_rate':          stats['win_rate'],
            'avg_pnl':           stats['avg_pnl'],
            'total_pnl':         stats['total_pnl'],
            'capital':           stats['capital'],
            'capital_return_pct': stats['capital_return_pct'],
            'open_trades':       [{'symbol': t['symbol'], 'grade': t.get('entry_grade', '?'),
                                   'age_h': t.get('age_h', 0)} for t in open_trades],
        }
    except Exception:
        pass

    # ── 3) 등급 분포 ────────────────────────────────────────────
    all_scanned = trigger + bottom + pumping + exhausted
    grade_dist: dict = {}
    for r in all_scanned:
        g = r.get('entry_grade', '')
        if g:
            grade_dist[g] = grade_dist.get(g, 0) + 1
    if grade_dist:
        grade_str = "  ".join(g + ":" + str(v) + "개" for g, v in sorted(grade_dist.items()))
        lines.append("📈 <b>등급분포</b>: " + grade_str + "  (스캔 " + str(len(all_scanned)) + "개)")
        lines.append("")

    # ── 4) 방아쇠 코인 (상세) ───────────────────────────────────
    top_triggers = []
    if trigger:
        lines.append("🟡 <b>방아쇠 코인</b>")
        for r in trigger[:6]:
            sig    = r.get('signals', {}) or {}
            grade  = r.get('entry_grade', '')
            score  = r.get('trigger_score', 0)
            chg24  = sig.get('change_24h', 0) or 0
            mc     = sig.get('market_cap', 0) or 0
            vol    = sig.get('volume_24h', 0) or 0
            price  = sig.get('price', 0) or 0
            mc_str = ("$" + str(round(mc / 1e9, 2)) + "B") if mc >= 1e9 else ("$" + str(round(mc / 1e6)) + "M") if mc > 0 else "?"
            vol_str = ("$" + str(round(vol / 1e6)) + "M") if vol > 0 else "?"
            chg_sign = "+" if chg24 >= 0 else ""
            active = (r.get('active_signals') or [])[:3]
            sig_str = " / ".join(active) if active else ""
            conv   = " 💥수렴" if r.get('convergence') else ""
            conf   = " ✅확정" if r.get('grade_confirmed') else ""
            lines.append("  [" + grade + "] <b>" + r['symbol'] + "</b> " + str(score) + "pt"
                         + "  24h:" + chg_sign + str(round(chg24, 1)) + "%"
                         + "  시총:" + mc_str + "  거래량:" + vol_str + conv + conf)
            if sig_str:
                lines.append("    └ " + sig_str)
            top_triggers.append({
                'symbol': r['symbol'], 'grade': grade, 'score': score,
                'change_24h': round(chg24, 1), 'market_cap': mc, 'volume_24h': vol,
                'price': price, 'signals': active[:3], 'convergence': bool(r.get('convergence')),
                'grade_confirmed': bool(r.get('grade_confirmed')),
            })
        lines.append("")

    # ── 5) 바닥 코인 상위 5 ─────────────────────────────────────
    top_bottoms = []
    if bottom:
        lines.append("🔵 <b>바닥 주목</b>")
        for r in sorted(bottom, key=lambda x: -x.get('score', 0))[:5]:
            sig   = r.get('signals', {}) or {}
            chg24 = sig.get('change_24h', 0) or 0
            mc    = sig.get('market_cap', 0) or 0
            mc_str = ("$" + str(round(mc / 1e9, 2)) + "B") if mc >= 1e9 else ("$" + str(round(mc / 1e6)) + "M") if mc > 0 else "?"
            score = r.get('score', 0)
            chg_sign = "+" if chg24 >= 0 else ""
            grade = r.get('entry_grade', '')
            lines.append("  [" + grade + "] " + r['symbol'] + " " + str(score) + "pt"
                         + "  24h:" + chg_sign + str(round(chg24, 1)) + "%"
                         + "  시총:" + mc_str)
            top_bottoms.append({
                'symbol': r['symbol'], 'grade': grade, 'score': score,
                'change_24h': round(chg24, 1), 'market_cap': mc,
            })
        lines.append("")

    # ── 6) 펌핑 중 ──────────────────────────────────────────────
    pumping_list = []
    if pumping:
        lines.append("🚀 <b>펌핑 중</b>")
        for r in pumping[:4]:
            sig   = r.get('signals', {}) or {}
            chg24 = sig.get('change_24h', 0) or 0
            chg_sign = "+" if chg24 >= 0 else ""
            lines.append("  " + r['symbol'] + "  24h:" + chg_sign + str(round(chg24, 1)) + "%  " + r.get('phase', ''))
            pumping_list.append({'symbol': r['symbol'], 'change_24h': round(chg24, 1), 'phase': r.get('phase', '')})
        lines.append("")

    # ── 7) 끝물 경고 ────────────────────────────────────────────
    exhausted_list = []
    if exhausted:
        lines.append("🔴 <b>끝물 경고</b>")
        for r in exhausted[:4]:
            sig   = r.get('signals', {}) or {}
            chg24 = sig.get('change_24h', 0) or 0
            chg_sign = "+" if chg24 >= 0 else ""
            ex_score = r.get('exhaust_score', 0)
            active = (r.get('active_signals') or [])[:2]
            reason = " / ".join(active) if active else ""
            lines.append("  " + r['symbol'] + " " + str(ex_score) + "pt"
                         + "  24h:" + chg_sign + str(round(chg24, 1)) + "%"
                         + ("  " + reason if reason else ""))
            exhausted_list.append({'symbol': r['symbol'], 'exhaust_score': ex_score,
                                   'change_24h': round(chg24, 1), 'reason': reason})
        lines.append("")

    # ── 8) 핫 섹터 ──────────────────────────────────────────────
    hot_sectors = []
    if sector_stats:
        top_sectors = sorted(sector_stats.items(), key=lambda x: -x[1]['avg_score'])[:4]
        lines.append("🔥 <b>핫 섹터</b>")
        for s_name, s_data in top_sectors:
            avg       = s_data['avg_score']
            cnt       = s_data['count']
            top_coins = ", ".join(c['symbol'] for c in s_data['coins'][:3])
            lines.append("  " + s_name[:16] + "  avg " + str(avg) + "pt  (" + str(cnt) + "개)  → " + top_coins)
            hot_sectors.append({'sector': s_name, 'avg_score': avg, 'count': cnt,
                                'top_coins': [c['symbol'] for c in s_data['coins'][:3]]})
        lines.append("")

    # ── 9) 소셜 급증 ────────────────────────────────────────────
    social_hot = []
    try:
        trending = social_mod.get_trending(limit=10)
        hot = [t for t in trending if (t.get('social_volume_24h_chg') or 0) >= 30]
        if hot:
            lines.append("📢 <b>소셜 급증</b>")
            for t in hot[:4]:
                chg = t.get('social_volume_24h_chg', 0) or 0
                gs  = t.get('galaxy_score', 0) or 0
                lines.append("  " + t['symbol'] + "  소셜 +" + str(round(chg)) + "%  Galaxy " + str(gs))
                social_hot.append({'symbol': t['symbol'], 'social_chg': round(chg), 'galaxy_score': gs})
            lines.append("")
    except Exception:
        pass

    # ── 10) 백테스트 성과 분석 ──────────────────────────────────
    tuning_info = {}
    try:
        tuning = bt.get_tuning_report()
        if tuning and tuning.get('recommendations'):
            lines.append("🔬 <b>성과 분석</b> (" + str(tuning['total']) + "건 기준)")
            for rec in tuning['recommendations'][:3]:
                lines.append("  → " + rec)
            tuning_info = {'total': tuning['total'], 'recommendations': tuning['recommendations'][:3]}
    except Exception:
        pass

    # ── 저장 및 발송 ────────────────────────────────────────────
    scan_state.mark_6h_report_sent()
    report_text = "\n".join(lines)
    plain_text  = _re.sub(r'<[^>]+>', '', report_text)
    try:
        scan_state.set_briefing(plain_text)
    except Exception:
        pass

    # 구조화 데이터 저장 (웹 UI 카드 렌더링용)
    try:
        scan_state.set_briefing_data({
            'generated_at': _time.time(),
            'market': {
                'btc_dominance':    btc_dom,
                'fear_greed':       fg,
                'fear_greed_label': fg_label,
                'total_market_cap': total_mc,
            },
            'bot':         bot_data,
            'scan': {
                'total':           len(all_scanned),
                'trigger_count':   len(trigger),
                'bottom_count':    len(bottom),
                'pumping_count':   len(pumping),
                'exhausted_count': len(exhausted),
                'grade_dist':      grade_dist,
            },
            'top_triggers':  top_triggers,
            'top_bottoms':   top_bottoms,
            'pumping':       pumping_list,
            'exhausted':     exhausted_list,
            'hot_sectors':   hot_sectors,
            'social_hot':    social_hot,
            'tuning':        tuning_info,
        })
    except Exception:
        pass

    send_message(report_text)


def deep_scan(symbol):
    sym = symbol.upper()
    send_message("🔬 <b>[" + sym + "]</b> 딥스캔 중... (홀더+VC+거래소 종합분석)")

    try:
        r = deep_scan_exchange_flows(sym)
        score = r['score']
        criteria = r['criteria']
        ef = r['exchange_flows']
        entities = r['top_entities']

        # 등급 이모지
        grade = '🔴' if score < 30 else '🟡' if score < 60 else '🟢' if score < 80 else '🔥'

        meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
        meta_txt = " <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""

        lines = [
            "🔬 <b>[" + sym + "] 딥스캔 결과</b>" + meta_txt,
            "━━━━━━━━━━━━━━━━",
            "",
            grade + " <b>RAVE/LAB 유사도: " + str(score) + "점</b>",
            "",
        ]

        # 기준 체크리스트
        lines.append("📋 <b>패턴 체크리스트</b>")
        for c in criteria:
            icon = "✅" if c['met'] else "❌"
            lines.append(icon + " " + c['name'] + ": " + c['detail'])

        # 거래소별 흐름
        if ef:
            lines.append("")
            lines.append("📊 <b>거래소별 흐름 (7일)</b>")
            for ex_key, data in sorted(ef.items(), key=lambda x: abs(x[1].get('total_in_7d', 0) - x[1].get('total_out_7d', 0)), reverse=True):
                label = data['label']
                net = data['total_in_7d'] - data['total_out_7d']
                net_emoji = "🟢" if net > 0 else "🔴"
                line = net_emoji + " <b>" + label + "</b>: "
                line += "유입 $" + str(round(data['total_in_7d'] / 1000)) + "K"
                line += " | 유출 $" + str(round(data['total_out_7d'] / 1000)) + "K"
                line += " | 순 $" + str(round(net / 1000)) + "K"

                cold_in = data.get('cold_in_7d', 0)
                if cold_in > 0:
                    line += "\n   🧊 콜드 유입: $" + str(round(cold_in / 1000)) + "K"

                hot_in = data.get('hot_in_7d', 0)
                if hot_in > 0:
                    line += " | 핫 유입: $" + str(round(hot_in / 1000)) + "K"

                # 72h 가속
                net_72h = data.get('total_in_72h', 0) - data.get('total_out_72h', 0)
                net_24h = data.get('total_in_24h', 0) - data.get('total_out_24h', 0)
                if net_72h > 0 or net_24h > 0:
                    line += "\n   ⏱️ 72h: $" + str(round(net_72h / 1000)) + "K | 24h: $" + str(round(net_24h / 1000)) + "K"

                lines.append(line)

        # 상위 엔티티 (비거래소)
        non_ex = [e for e in entities if not e['is_exchange']][:8]
        if non_ex:
            lines.append("")
            lines.append("👥 <b>주요 엔티티 (7일)</b>")
            for e in non_ex:
                net = e['net_7d']
                emoji = "🟢매수" if net > 0 else "🔴매도"
                sm_tag = " 💎" if _is_smart_money(e['name'], e['type']) else ""
                lines.append("  " + emoji + " <b>" + e['name'][:20] + "</b>" + sm_tag +
                             " $" + str(round(abs(net) / 1000)) + "K (" + str(e['tx_count']) + "건)")

        # 거래소 엔티티 상세
        ex_ent = [e for e in entities if e['is_exchange']][:6]
        if ex_ent:
            lines.append("")
            lines.append("🏦 <b>거래소 월렛 상세</b>")
            for e in ex_ent:
                net = e['net_7d']
                sub = e.get('sub_type', '')
                sub_txt = " (" + sub + ")" if sub and sub != 'unknown' else ""
                emoji = "🟢" if net > 0 else "🔴"
                lines.append("  " + emoji + " " + e['name'][:25] + sub_txt +
                             " | 순 $" + str(round(net / 1000)) + "K" +
                             " (in $" + str(round(e['in_7d'] / 1000)) + "K / out $" + str(round(e['out_7d'] / 1000)) + "K)")

        # 공급 집중도
        h = r.get('holder_data')
        if h:
            lines.append("")
            lines.append("📊 <b>공급 분석</b>")
            lines.append("  TOP10 보유: " + str(h.get('top10_concentration', '?')) + "%")
            lines.append("  거래소 보유: " + str(h.get('exchange_holdings', '?')) + "%")
            if h.get('smart_money_pct'):
                lines.append("  스마트머니: " + str(h['smart_money_pct']) + "%")
                if h.get('smart_money_names'):
                    lines.append("  💎 " + ", ".join(h['smart_money_names'][:5]))

        # VC 인텔
        vi = r.get('vc_intel')
        if vi:
            lines.append("")
            lines.append("🏦 <b>VC/프로젝트 인텔</b>")
            vi_parts = []
            if vi.get('has_funding_rounds'):
                vi_parts.append("✅ 펀딩라운드")
            if vi.get('has_vesting'):
                vi_parts.append("📅 베스팅")
            if vi.get('has_next_unlock'):
                vi_parts.append("🔓 언락예정")
            else:
                vi_parts.append("🔒 언락없음")
            # 선물 상장일 우선, 없으면 코인 생성일 fallback
            _fdays = vi.get('futures_listing_days', -1)
            if _fdays >= 0:
                vi_parts.append("선물상장 " + str(_fdays) + "일")
            elif vi.get('coin_age_days', vi.get('age_days', -1)) >= 0:
                vi_parts.append("코인상장 " + str(vi.get('coin_age_days', vi['age_days'])) + "일")
            if vi.get('fdv_mcap_ratio', 0) > 0:
                vi_parts.append("FDV/MC " + str(vi['fdv_mcap_ratio']) + "배")
            lines.append("  " + " | ".join(vi_parts))

        # Spot 거래소 거래량 비중
        spot = r.get('spot_dominance', {})
        if spot:
            lines.append("")
            lines.append("📊 <b>Spot 거래소 비중</b>")
            for ex_name, data in list(spot.items())[:5]:
                bar_len = int(data['pct'] / 5)
                bar = "█" * bar_len
                lines.append("  " + ex_name + ": " + str(data['pct']) + "% " + bar)

        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━")
        if score >= 70:
            lines.append("🔥 <b>RAVE/LAB 패턴 강하게 감지</b> — 면밀 추적 필요")
        elif score >= 50:
            lines.append("🟢 일부 패턴 일치 — 축적 추이 지켜보기")
        elif score >= 30:
            lines.append("🟡 약한 신호 — 아직 확실하지 않음")
        else:
            lines.append("🔴 패턴 불일치 — 현재 RAVE/LAB형 아님")

        # 메시지 분할 전송
        msg = "\n".join(lines)
        while msg:
            if len(msg) <= 3800:
                send_message(msg)
                break
            cut = msg.rfind('\n', 0, 3800)
            if cut == -1:
                cut = 3800
            send_message(msg[:cut])
            msg = msg[cut:].lstrip('\n')

    except Exception as e:
        send_message("❌ 딥스캔 실패: " + str(e))
        import traceback
        traceback.print_exc()


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# /추천 — 롱/익절 추천 메시지 생성
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def _recommend_reason(r):
    """핵심 이유 문장 생성 (방아쇠/끝물 신호 → 자연어)"""
    sigs = r.get('trigger_signals') or r.get('exhaust_signals') or []
    if not sigs:
        sigs = r.get('chart_signals', []) + r.get('onchain_signals', [])

    # 신호 텍스트를 한 줄 요약으로 줄이기
    clean = []
    for s in sigs[:4]:
        # 이모지 앞까지만 or 그냥 전체
        s = s.replace('📊 ', '').replace('⛓️ ', '').replace('🔄 ', '').replace('🔥 ', '').replace('💎 ', '').replace('🐋 ', '').replace('⚡ ', '').replace('🚨 ', '').replace('🔴 ', '').replace('⚠️ ', '')
        clean.append(s.strip())
    return " → ".join(clean[:3])

def _direction_label(phase, trigger_score, exhaust_score):
    if phase in ('pump_late',) or exhaust_score >= 65:
        return "🔴 익절/매도"
    if phase in ('pump_early', 'pump_mid'):
        return "🟠 보유/추가"
    if phase == 'trigger':
        return "🟢 롱 진입"
    return "🔵 관찰"

def send_recommendation():
    s = scan_state.get_state()
    last_scan = s.get('last_scan')

    if not last_scan:
        send_message("⚠️ 아직 스캔 데이터가 없어요. /스캔 을 먼저 실행해주세요.")
        return

    mins_ago = round((time.time() - last_scan) / 60)
    scan_txt = (str(mins_ago) + "분 전") if mins_ago > 0 else "방금"

    # ── 롱 추천: 방아쇠 + 펌핑초기 (trigger_score 높은 순)
    trigger = sorted(s.get('trigger', []), key=lambda x: x.get('trigger_score', 0), reverse=True)
    pump_early = [r for r in s.get('pumping', []) if r.get('phase') == 'pump_early']
    long_candidates = trigger + pump_early   # 전부 표시

    # ── 익절 경고: 끝물 (exhaust_score 높은 순, 전부 표시)
    exhausted = sorted(s.get('exhausted', []), key=lambda x: x.get('exhaust_score', 0), reverse=True)

    # ── 관찰 후보: 바닥 중 총점 높은 것 (전부 표시)
    bottom = sorted(s.get('bottom', []), key=lambda x: x.get('score', 0), reverse=True)

    lines = [
        "📊 <b>코인 추천</b>  <i>(스캔: " + scan_txt + ")</i>",
        "",
    ]

    # ── 롱 추천 섹션
    if long_candidates:
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append("🟢 <b>롱 진입 추천</b>")
        lines.append("")
        for i, r in enumerate(long_candidates, 1):
            sym = r['symbol']
            sig = r['signals']
            phase = r['phase']
            price = sig.get('current_price', 0)
            t = r.get('targets')

            phase_names = {
                'trigger': '방아쇠', 'pump_early': '펌핑초기',
                'pump_mid': '펌핑중기', 'bottom': '바닥'
            }
            direction = _direction_label(phase, r.get('trigger_score', 0), r.get('exhaust_score', 0))
            score_txt = str(r.get('trigger_score', r.get('score', 0))) + "점"
            meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
            meta_txt = "  <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""

            lines.append(str(i) + ". <b>[" + sym + "]</b>" + meta_txt + " " + direction + "  (" + phase_names.get(phase, phase) + " " + score_txt + ")")
            lines.append("   현재가: $" + fmt_price(price) if price else "   현재가: ?")

            # 핵심 이유
            reason = _recommend_reason(r)
            if reason:
                lines.append("   📌 " + reason)

            # 온체인 요약
            onchain_pts = []
            if sig.get('smart_money_buying'):
                onchain_pts.append("💎스마트머니매수")
            if sig.get('whale_accumulating'):
                onchain_pts.append("🐋고래매집")
            if sig.get('dump_warning'):
                onchain_pts.append("⚠️거래소입금")
            if onchain_pts:
                lines.append("   ⛓️ " + " | ".join(onchain_pts))

            # TP/SL
            if t:
                mc_txt = "$" + fmt_mc(t['current_mc'])
                lines.append(
                    "   🎯 TP1 +" + str(t['tp1_pct']) + "%(→" + fmt_mc(t['tp1_mc']) + ")"
                    "  TP2 +" + str(t['tp2_pct']) + "%(→" + fmt_mc(t['tp2_mc']) + ")"
                    "  SL " + str(t['sl_pct']) + "%"
                )
                lines.append("   💡 " + t['strategy'])

            # 2차 여부
            if r.get('is_second'):
                pump = sig.get('recent_pump_ratio', 1)
                cool = sig.get('cooldown_from_recent', 0)
                lines.append("   🔄 2차 펌핑 후보 (" + str(pump) + "배 이력 / 쿨다운 -" + str(round(cool)) + "%)")

            lines.append("")

    else:
        lines.append("🟢 현재 롱 진입 추천 코인 없음 (다음 스캔 대기)")
        lines.append("")

    # ── 관찰 후보 (바닥)
    if bottom:
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append("🔵 <b>관찰 후보</b> (아직 방아쇠 안 당겨짐)")
        lines.append("")
        for r in bottom:
            sym = r['symbol']
            sig = r['signals']
            price = sig.get('current_price', 0)
            ath_dd = sig.get('ath_drawdown', 0)
            onchain_note = ""
            if sig.get('smart_money_pct', 0) >= 2:
                onchain_note = " | 💎스마트머니 " + str(sig.get('smart_money_pct')) + "%"
            if sig.get('whale_accumulating'):
                onchain_note += " | 🐋고래매집"
            meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
            meta_txt = "  <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""
            lines.append(
                "• <b>" + sym + "</b>" + meta_txt + "  총점 " + str(r.get('score', 0)) + "점"
                "  현재가 $" + (fmt_price(price) if price else "?") +
                "  ATH -" + str(ath_dd) + "%" + onchain_note
            )
        lines.append("")

    # ── 익절/경고 섹션
    if exhausted:
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append("🔴 <b>익절 / 매도 경고</b>")
        lines.append("")
        for i, r in enumerate(exhausted, 1):
            sym = r['symbol']
            sig = r['signals']
            price = sig.get('current_price', 0)
            score = r.get('exhaust_score', 0)

            meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
            meta_txt = "  <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""
            lines.append(str(i) + ". <b>[" + sym + "]</b>" + meta_txt + " 🔴 끝물 " + str(score) + "점")
            lines.append("   현재가: $" + (fmt_price(price) if price else "?"))

            reason = _recommend_reason(r)
            if reason:
                lines.append("   📌 " + reason)

            # 온체인 위험
            if sig.get('smart_money_selling'):
                lines.append("   💎 스마트머니 매도 포착 → 강한 고점 신호")
            if sig.get('dump_warning'):
                lines.append("   🚨 거래소 대량 입금 → 덤프 위험")

            funding = sig.get('funding_rate', 0) or 0
            long_r = sig.get('long_ratio')
            lines.append(
                "   펀딩 " + str(round(funding * 100, 3)) + "%" +
                (" | 롱 " + str(round(long_r * 100, 1)) + "%" if long_r else "")
            )
            lines.append("   ⚠️ 보유 중이라면 50%+ 익절 권고")
            lines.append("")

    if not long_candidates and not exhausted:
        lines.append("✅ 현재 특별한 추천 없음. 시장 관망 추천")

    # 마지막 안내
    lines.append("━━━━━━━━━━━━━━━━")
    lines.append("💬 <i>개별 분석: /타이밍 [코인명]</i>")

    msg = "\n".join(lines)
    # 3800자 단위로 분할 전송 (Telegram 4096자 제한)
    while msg:
        if len(msg) <= 3800:
            send_message(msg)
            break
        # 3800자 이내 마지막 줄바꿈에서 자르기
        cut = msg.rfind('\n', 0, 3800)
        if cut == -1:
            cut = 3800
        send_message(msg[:cut])
        msg = msg[cut:].lstrip('\n')


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 텔레그램 명령어
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

_last_update_id = 0

def check_telegram_commands():
    global _last_update_id
    try:
        url = "https://api.telegram.org/bot" + TELEGRAM_TOKEN + "/getUpdates"
        params = {'offset': _last_update_id + 1, 'timeout': 0, 'limit': 10}
        r = requests.get(url, params=params, timeout=5)
        updates = r.json().get('result', [])

        for update in updates:
            _last_update_id = update['update_id']
            msg = update.get('message', {})
            text = msg.get('text', '').strip()
            chat_id = str(msg.get('chat', {}).get('id', ''))

            if chat_id != TELEGRAM_CHAT_ID:
                continue

            if text == '/추천' or text == '/pick':
                threading.Thread(target=send_recommendation, daemon=True).start()
            elif text == '/감시' or text == '/watch':
                send_watchlist_status()
            elif text.startswith('/감시추가 ') or text.startswith('/add '):
                sym = text.split(' ', 1)[1].strip()
                result = watchlist_add(sym)
                print("📱 " + result)
            elif text.startswith('/감시제거 ') or text.startswith('/remove '):
                sym = text.split(' ', 1)[1].strip()
                result = watchlist_remove(sym)
                print("📱 " + result)
            elif text == '/스캔' or text == '/scan':
                send_message("🔍 수동 풀스캔 시작...")
                threading.Thread(target=run_scan, daemon=True).start()
            elif text.startswith('/스캔 ') or text.startswith('/scan '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=run_coin_scan, args=(sym,), daemon=True).start()
            elif text.startswith('/평단 '):
                parts = text.split()
                if len(parts) >= 3:
                    sym = parts[1].upper()
                    try:
                        avg = float(parts[2])
                        portfolio_add(sym, avg)
                    except:
                        send_message("형식: /평단 LAB 2.1")
                else:
                    send_message("형식: /평단 LAB 2.1")
            elif text.startswith('/평단제거 '):
                sym = text.split(' ', 1)[1].strip()
                portfolio_remove(sym)
            elif text == '/포폴' or text == '/portfolio':
                portfolio_show()
            elif text.startswith('/포폴 ') or text.startswith('/portfolio '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=portfolio_detail, args=(sym,), daemon=True).start()
            elif text.startswith('/온체인 ') or text.startswith('/onchain '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=cmd_onchain, args=(sym,), daemon=True).start()
            elif text.startswith('/고래 ') or text.startswith('/whale '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=cmd_whales, args=(sym,), daemon=True).start()
            elif text.startswith('/흐름 ') or text.startswith('/flow '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=cmd_flow, args=(sym,), daemon=True).start()
            elif text.startswith('/비교 ') or text.startswith('/compare '):
                parts = text.split()[1:]
                threading.Thread(target=cmd_compare, args=(parts,), daemon=True).start()
            elif text.startswith('/세력 ') or text.startswith('/entity '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=cmd_entity, args=(sym,), daemon=True).start()
            elif text == '/시총' or text == '/mcap':
                threading.Thread(target=cmd_mcap, daemon=True).start()
            elif text.startswith('/vc ') or text.startswith('/토비 '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=cmd_vc, args=(sym,), daemon=True).start()
            elif text == '/vc' or text == '/토비':
                threading.Thread(target=cmd_vc_ranking, daemon=True).start()
            elif text.startswith('/딥스캔 ') or text.startswith('/deep '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=deep_scan, args=(sym,), daemon=True).start()
            elif text.startswith('/타이밍 ') or text.startswith('/timing '):
                sym = text.split(' ', 1)[1].strip().upper()
                threading.Thread(target=timing_check, args=(sym,), daemon=True).start()
            elif text.startswith('/alias ') or text.startswith('/별명 '):
                args = text.split(' ', 1)[1]
                threading.Thread(target=cmd_alias, args=(args,), daemon=True).start()
            elif text.startswith('/알람 ') or text.startswith('/alert '):
                args = text.split(' ', 1)[1]
                threading.Thread(target=cmd_alert_set, args=(args,), daemon=True).start()
            elif text == '/알람' or text == '/알람목록':
                threading.Thread(target=cmd_alert_list, daemon=True).start()
            elif text.startswith('/알람제거 ') or text.startswith('/알람삭제 '):
                args = text.split(' ', 1)[1]
                threading.Thread(target=cmd_alert_remove, args=(args,), daemon=True).start()
            elif text == '/섹터' or text == '/sector':
                threading.Thread(target=cmd_sector_heatmap, daemon=True).start()

            # ── 블랙리스트 / 화이트리스트 ──
            elif text.startswith('/제거 '):
                sym = text.split(' ', 1)[1].strip().upper()
                result = bl_mod.blacklist_add(sym)
                send_message(result)
                print('📱 ' + result)
            elif text.startswith('/추가 '):
                sym = text.split(' ', 1)[1].strip().upper()
                result = bl_mod.whitelist_add(sym)
                send_message(result)
                print('📱 ' + result)
            elif text == '/목록' or text == '/블랙리스트':
                send_message(bl_mod.format_list())
            elif text.startswith('/제거해제 '):
                sym = text.split(' ', 1)[1].strip().upper()
                result = bl_mod.blacklist_remove(sym)
                send_message(result)
            elif text.startswith('/추가해제 '):
                sym = text.split(' ', 1)[1].strip().upper()
                result = bl_mod.whitelist_remove(sym)
                send_message(result)
            elif text.startswith('/섹터수정 '):
                # /섹터수정 BULLA meme
                parts = text.split()
                if len(parts) >= 3:
                    sym = parts[1].upper()
                    sector = ' '.join(parts[2:])
                    result = bl_mod.sector_override_set(sym, sector)
                    send_message(result)
                else:
                    send_message('형식: /섹터수정 BULLA meme')

            elif text == '/리포트' or text == '/report':
                threading.Thread(target=send_6h_report, args=(scan_state.get_state(),), daemon=True).start()
            elif text == '/도움' or text == '/help':
                help_text = (
                    "📖 <b>명령어 목록</b>\n\n"
                    "<b>추천/분석</b>\n"
                    "/추천 - 롱/익절 코인 추천 + 이유\n"
                    "/타이밍 LAB - 개별 코인 매매 타이밍\n"
                    "/딥스캔 TAG - RAVE/LAB 패턴 거래소월렛 추적\n"
                    "/스캔 - 풀스캔 (전체 재분석)\n"
                    "/스캔 BSB - 개별 코인 스캔\n\n"
                    "<b>온체인 (NEW)</b>\n"
                    "/온체인 RAVE - 온체인 점수·흐름·시그널 단독 조회\n"
                    "/고래 RAVE - 고래 엔티티 TOP10 (매수/매도/정체)\n"
                    "/흐름 RAVE - 거래소별 유입/유출 72h 서머리\n"
                    "/비교 RAVE MYX COAI - 온체인 비교표\n"
                    "/세력 RAVE - 세력 포트폴리오 크로스체크\n"
                    "/시총 - 레퍼런스 코인 시총 순위 + 온체인 활동비\n\n"
                    "<b>VC/Tobi 전략</b>\n"
                    "/vc RAVE - Tobi 전략 점수 (시총+눌림+VC+상장일)\n"
                    "/vc - 레퍼런스 코인 Tobi 랭킹\n\n"
                    "<b>감시</b>\n"
                    "/감시 - 워치리스트 현황\n"
                    "/감시추가 BSB - 수동 등록\n"
                    "/감시제거 BSB - 수동 제거\n\n"
                    "<b>포트폴리오</b>\n"
                    "/평단 LAB 2.1 - 평단가 등록\n"
                    "/평단제거 LAB - 제거\n"
                    "/포폴 - 전체 포트폴리오 현황\n"
                    "/포폴 LAB - 개별 코인 흐름 분석 + 추천\n\n"
                    "<b>알림/심볼</b>\n"
                    "/알람 RAVE 0.05 - $0.05 돌파 시 알림\n"
                    "/알람 RAVE 0.02 하락 - $0.02 하락 시 알림\n"
                    "/알람 - 등록된 알림 목록\n"
                    "/알람제거 RAVE - 알림 제거\n"
                    "/alias SPORTFUN - 심볼 자동 조회/등록\n\n"
                    "<b>시장 분석</b>\n"
                    "/섹터 - 섹터별 히트맵 (바닥점수 평균)\n"
                    "/리포트 - 즉시 요약 리포트\n\n"
                    "<b>코인 관리</b>\n"
                    "/제거 BULLA - 스캔목록에서 완전 제외\n"
                    "/추가 SPORTFUN - 필터 무시하고 강제 포함\n"
                    "/목록 - 블랙/화이트리스트 현황\n"
                    "/제거해제 BULLA - 블랙리스트 해제\n"
                    "/추가해제 SPORTFUN - 화이트리스트 해제\n"
                    "/섹터수정 BULLA meme - 섹터 수동 지정\n\n"
                    "/도움 - 이 메시지"
                )
                send_message(help_text)
    except:
        pass

def command_loop():
    while True:
        try:
            check_telegram_commands()
        except:
            pass
        time.sleep(3)


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 개별 코인 스캔
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def run_coin_scan(symbol):
    sym = symbol.upper()
    print("\n🔍 개별 스캔: " + sym)
    send_message("🔍 <b>[" + sym + "]</b> 스캔 중...")

    try:
        r = analyze_coin(sym, include_short_tf=True)
        phase = r['phase']
        s = r['signals']
        price = s.get('current_price', 'N/A')

        phase_names = {
            'bottom': '🔵바닥', 'trigger': '🟡방아쇠', 'pump_early': '🟢펌핑초기',
            'pump_mid': '🟠펌핑중기', 'pump_late': '🔴펌핑후기'
        }

        meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
        meta_txt = " <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""
        lines = [
            "🔍 <b>[" + sym + "]</b> 개별 스캔 결과" + meta_txt,
            "━━━━━━━━━━━━━━━━",
            "",
            "단계: " + phase_names.get(phase, phase),
            "현재가: $" + str(price) + "  |  30d 고점: $" + str(round(s.get('recent_high_30d', 0), 4) if s.get('recent_high_30d') else 'N/A'),
            "24h: " + str(s.get('price_change_24h', 'N/A')) + "% | 7d: " + str(s.get('price_change_7d', 'N/A')) + "% | 30d: " + str(s.get('price_change_30d', 'N/A')) + "%",
            "",
            "📊 차트:" + str(r['chart_score']) + " | ⛓️ 온체인:" + str(r['onchain_score']) + " | 🎯 총:" + str(r['score']) + "점",
            "펀딩: " + str(round(s.get('funding_rate', 0) or 0, 4)) + " | 롱: " + str(round((s.get('long_ratio', 0.5) or 0.5) * 100, 1)) + "%",
        ]

        oi_change = s.get('oi_change')
        if oi_change is not None:
            lines.append("OI: " + ("+" if oi_change >= 0 else "") + str(round(oi_change * 100, 1)) + "%")

        vol_spike = s.get('volume_spike')
        if vol_spike:
            lines.append("거래량: " + str(vol_spike) + "배 스파이크")

        # CVD + Taker
        cvd_dir = s.get('cvd_direction')
        taker = s.get('taker_ratio')
        if cvd_dir or taker:
            lines.append("CVD: " + str(cvd_dir or '?') + " | Taker: " + str(taker or '?'))

        # OBV
        obv = s.get('obv_trend')
        if obv:
            obv_map = {'accumulation': '📊매집', 'distribution': '📉분배', 'bullish': '📈강세'}
            lines.append("OBV: " + obv_map.get(obv, obv))

        # 멀티타임프레임
        mtf = s.get('mtf', {})
        if mtf:
            lines.append("")
            lines.append("📊 <b>타임프레임</b>")
            for tf, data in sorted(mtf.items()):
                rsi_txt = "RSI:" + str(data['rsi']) if data.get('rsi') else ""
                lines.append("  " + tf + ": " + ("+" if data['change_3'] >= 0 else "") +
                           str(data['change_3']) + "%(3봉) | 거래량:" + str(data['vol_ratio']) + "배 | " + rsi_txt)

        if r.get('chart_signals'):
            lines.append("")
            lines.append("📊 " + " | ".join(r['chart_signals']))
        if r.get('onchain_signals'):
            lines.append("⛓️ " + " | ".join(r['onchain_signals']))

        if phase == 'trigger' and r.get('trigger_signals'):
            lines.append("")
            lines.append("🟡 방아쇠 " + str(r['trigger_score']) + "점")
            lines.append("🎯 " + " | ".join(r['trigger_signals'][:5]))

        if r.get('exhaust_score', 0) >= EXHAUST_WARNING_THRESHOLD:
            lines.append("")
            lines.append("⚠️ 끝물점수: " + str(r['exhaust_score']) + "점")
            if r.get('exhaust_signals'):
                lines.append("  " + " | ".join(r['exhaust_signals'][:3]))

        t = r.get('targets')
        if t:
            circ = t.get('circulating', 0)
            circ_txt = str(round(circ / 1_000_000)) + "M" if circ else "?"
            lines.append("")
            lines.append("🎯 <b>타겟</b> (유통량: " + circ_txt + "개)")
            lines.append("  현재 시총: <b>$" + fmt_mc(t['current_mc']) + "</b>")
            lines.append("  🟢 TP1: $" + fmt_price(t['tp1']) + " (+" + str(t['tp1_pct']) + "%) → $" + fmt_mc(t['tp1_mc']))
            lines.append("  🟡 TP2: $" + fmt_price(t['tp2']) + " (+" + str(t['tp2_pct']) + "%) → $" + fmt_mc(t['tp2_mc']))
            lines.append("  🔴 TP3: $" + fmt_price(t['tp3']) + " (+" + str(t['tp3_pct']) + "%) → $" + fmt_mc(t['tp3_mc']))
            if t.get('tp4'):
                lines.append("  💎 TP4: $" + fmt_price(t['tp4']) + " (+" + str(t['tp4_pct']) + "%) → $" + fmt_mc(t['tp4_mc']))
            lines.append("  🛑 SL: $" + fmt_price(t['sl']) + " (" + str(t['sl_pct']) + "%)")
            lines.append("")
            lines.append("💡 " + t['strategy'])

        send_message("\n".join(lines))
        print("  ✅ " + sym + " → " + phase + " | 차트:" + str(r['chart_score']) + " 총:" + str(r['score']))

    except Exception as e:
        send_message("❌ [" + sym + "] 스캔 실패: " + str(e))
        print("  ❌ " + sym + " 오류: " + str(e))


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 메인 스캔 (도미넌스 + 롱숏TOP5 추가)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

def run_scan():
    global _is_scanning
    with _scan_lock:
        if _is_scanning:
            print("⚠️ 스캔 이미 진행 중 — 건너뜀")
            return
        _is_scanning = True
    try:
        _run_scan_body()
    except Exception as e:
        import traceback
        print(f'[scan] ❌ 스캔 오류: {e}')
        traceback.print_exc()
    finally:
        _is_scanning = False

_last_daily_collect   = 0   # 마지막 일일 수집 시각
_last_social_refresh  = 0   # 마지막 소셜 배치 시각
_last_alpha_check     = 0   # 마지막 알파 리스트 갱신
_alpha_set: set       = set()
_known_futures: set   = set()  # 신규 상장 감지용


# ── 소셜 배치 수집 (1시간마다) ───────────────────────────────
def _social_refresh_if_needed():
    global _last_social_refresh
    if time.time() - _last_social_refresh < 3600:
        return
    _last_social_refresh = time.time()
    count = social_mod.refresh_batch(limit=500)
    if count:
        print(f'  [소셜] LunarCrush {count}개 갱신')


# ── 바이낸스 알파 리스트 (6시간마다) ────────────────────────
_ALPHA_ENDPOINTS = [
    'https://www.binance.com/bapi/earn/v1/friendly/alpha/list',
    'https://www.binance.com/bapi/capital/v1/public/alpha/coin/list',
]

def _refresh_alpha_if_needed():
    global _last_alpha_check, _alpha_set
    if time.time() - _last_alpha_check < 21600:
        return
    _last_alpha_check = time.time()
    for url in _ALPHA_ENDPOINTS:
        try:
            r = requests.get(url, headers={'User-Agent': 'Mozilla/5.0'}, timeout=12)
            if r.status_code == 200:
                data = r.json()
                items = data.get('data') or []
                if items:
                    _alpha_set = {
                        (item.get('coin') or item.get('symbol') or '').upper()
                        for item in items
                    }
                    print(f'  [알파] 바이낸스 알파 {len(_alpha_set)}개 갱신')
                    return
        except:
            continue
    print('  [알파] 알파 리스트 조회 실패 (엔드포인트 변경 가능성)')


def is_binance_alpha(symbol: str) -> bool:
    sym = symbol.upper().replace('USDT', '').replace('PERP', '').replace('.P', '')
    return sym in _alpha_set


# ── 신규 바이낸스 선물 상장 감지 ─────────────────────────────
_NEW_LISTINGS_FILE = 'new_listings.json'

def _init_known_futures(candidates):
    global _known_futures
    if _known_futures:
        return
    # 파일에서 로드
    if os.path.exists(_NEW_LISTINGS_FILE):
        try:
            with open(_NEW_LISTINGS_FILE, 'r') as f:
                _known_futures = set(json.load(f))
            return
        except:
            pass
    # 최초 실행: 현재 목록을 기준점으로
    _known_futures = set(candidates)
    try:
        with open(_NEW_LISTINGS_FILE, 'w') as f:
            json.dump(list(_known_futures), f)
    except:
        pass


def check_new_listings(candidates: list) -> list:
    global _known_futures
    current = set(candidates)
    _init_known_futures(candidates)
    new_syms = [s for s in current - _known_futures
                if not s.startswith('1000')]  # 1000PEPE 류 제외
    if new_syms:
        _known_futures = _known_futures | set(new_syms)
        try:
            with open(_NEW_LISTINGS_FILE, 'w') as f:
                json.dump(list(_known_futures), f)
        except:
            pass
    return new_syms


def _daily_collect_if_needed(candidates):
    """하루 1회 CryptoRank + Arkham 홀더 일괄 수집 (정적 데이터 디스크 캐시)"""
    global _last_daily_collect
    if time.time() - _last_daily_collect < 82800:  # 23시간
        return
    _last_daily_collect = time.time()
    print("\n📦 [일일 수집] CryptoRank + Arkham 홀더 디스크 캐시 갱신 중...")

    from cryptorank import get_batch_intel
    from onchain import get_cached_holders, arkham_get_token_holders, save_holders_to_cache, get_contract_info

    # CryptoRank 일괄 (캐시 만료된 것만 API 호출)
    try:
        intel_results = get_batch_intel(candidates)
        print("  [CryptoRank] " + str(len(intel_results)) + "개 코인 캐시 완료")
    except Exception as e:
        print("  [CryptoRank] 일괄 수집 실패: " + str(e))

    # Arkham 홀더 일괄 (캐시 만료된 것만 API 호출)
    holder_count = 0
    for sym in candidates:
        try:
            cached = get_cached_holders(sym)
            if cached:
                continue
            info = get_contract_info(sym)
            if not info or not info.get('contract') or not info.get('chain_id'):
                continue
            holders = arkham_get_token_holders(info['contract'], info['chain_id'])
            if holders:
                save_holders_to_cache(sym, holders)
                holder_count += 1
            time.sleep(0.3)
        except:
            continue
    print("  [Arkham] 홀더 " + str(holder_count) + "건 신규 수집")


def _run_scan_body():
    print("\n" + "=" * 50)
    print("스캔 시작")
    print("=" * 50)

    # 시장 개요 (변동 있을 때만 알림)
    overview = get_market_overview()
    if overview:
        prev = scan_state.get_prev()
        prev_btc = prev.get('market_btc_price')
        prev_dom = prev.get('market_btc_dom')
        btc_price = overview.get('btc_price', 0)
        btc_dom = overview.get('btc_dominance', 0)

        # 변동 체크: BTC ±3% 또는 도미넌스 ±1% 또는 첫 스캔
        btc_changed = prev_btc is None or (prev_btc > 0 and abs(btc_price - prev_btc) / prev_btc >= 0.03)
        dom_changed = prev_dom is None or abs(btc_dom - (prev_dom or 0)) >= 1.0
        is_first = scan_state.get_state().get('scan_count', 0) == 0

        if btc_changed or dom_changed or is_first:
            btc_line = ""
            if btc_price:
                btc_chg = overview.get('btc_change_24h', 0)
                btc_line = "₿ BTC: $" + str(btc_price) + " (" + ("+" if btc_chg >= 0 else "") + str(btc_chg) + "%)\n"
            alt_idx = overview.get('alt_season_index', '?')
            market_msg = (
                "📈 <b>시장 개요</b>\n"
                + btc_line +
                "BTC 도미: " + str(btc_dom) + "% | "
                "ETH 도미: " + str(overview['eth_dominance']) + "%\n"
                "크립토 토탈: $" + overview['total_market_cap'] + " (" +
                ("+" if overview['total_mc_change_24h'] >= 0 else "") +
                str(overview['total_mc_change_24h']) + "% 24h)\n"
                "🌡️ 알트시즌지수: " + str(alt_idx) + "/100"
            )
            send_message(market_msg)

        scan_state.update_prev(market_btc_price=btc_price, market_btc_dom=btc_dom)
        print("BTC: $" + str(btc_price or '?') + " | 도미: " + str(btc_dom) + "% | 토탈: $" + overview.get('total_market_cap', '?'))

    # 첫 스캔에만 시작 메시지
    if scan_state.get_state().get('scan_count', 0) == 0:
        send_scan_start()

    candidates = filter_coins()
    if not candidates:
        print("조건 맞는 코인 없음")
        return

    # 하루 1회 정적 데이터 일괄 수집 (CryptoRank + Arkham 홀더)
    _daily_collect_if_needed(candidates)

    # 1시간마다 소셜 데이터 배치 갱신
    _social_refresh_if_needed()

    # 6시간마다 바이낸스 알파 리스트 갱신
    _refresh_alpha_if_needed()

    # 신규 상장 감지
    new_listings = check_new_listings(candidates)
    if new_listings:
        for sym in new_listings:
            send_message(
                '🆕 <b>신규 바이낸스 선물 상장 감지!</b>\n'
                + sym + ' — 방금 선물 마켓에 추가됨\n'
                '초기 변동성 주의 | 다음 스캔에서 신호 분석'
            )

    print("\n" + str(len(candidates)) + "개 코인 분석 중... (병렬)")

    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(analyze_coin, coin): coin for coin in candidates}
        for future in as_completed(futures):
            coin = futures[future]
            try:
                result = future.result()
                # ── 바이낸스 알파 보너스 (+12pt) ──
                if is_binance_alpha(coin):
                    result['is_alpha'] = True
                    result['score'] = min(result.get('score', 0) + 12, 130)
                else:
                    result['is_alpha'] = False
                results.append(result)

                phase_emoji = {
                    'bottom': '🔵', 'trigger': '🟡', 'pump_early': '🟢',
                    'pump_mid': '🟠', 'pump_late': '🔴',
                }.get(result['phase'], '⚪')

                second_tag = " 🔄2차" if result.get('is_second') else ""
                exhaust_tag = (" 🔴끝물:" + str(result['exhaust_score'])) if result['exhaust_score'] >= EXHAUST_ALERT_THRESHOLD else ""
                trigger_tag = (" 🟡방아쇠:" + str(result['trigger_score'])) if result['phase'] == 'trigger' else ""

                print("  " + phase_emoji + " [" + coin + "] " + result['phase'] +
                      " | 차트:" + str(result['chart_score']) + " 온체인:" + str(result['onchain_score']) +
                      " 총:" + str(result['score']) + trigger_tag + second_tag + exhaust_tag)

                if result['phase'] == 'trigger' and result.get('trigger_signals'):
                    print("    🟡 " + " | ".join(result['trigger_signals'][:4]))

                if result.get('targets'):
                    t = result['targets']
                    mc_txt = "시총:$" + fmt_mc(t['current_mc'])
                    tp_line = "    🎯 " + mc_txt + " | SL:$" + fmt_price(t['sl']) + " | TP1:$" + fmt_price(t['tp1']) + "→$" + fmt_mc(t['tp1_mc']) + " | TP2:$" + fmt_price(t['tp2']) + "→$" + fmt_mc(t['tp2_mc'])
                    if t.get('tp3'):
                        tp_line += " | TP3:$" + fmt_price(t['tp3']) + "→$" + fmt_mc(t['tp3_mc'])
                    print(tp_line)
                    print("    💡 " + t['strategy'])

            except Exception as e:
                print("  [" + coin + "] 오류: " + str(e))

    # 롱/숏 TOP5
    long_top, short_top = [], []
    all_symbols = [r['symbol'] for r in results if r['signals'].get('long_ratio') is not None]
    if len(all_symbols) >= 5:
        long_top, short_top = get_long_short_top5(all_symbols)
        ls_lines = ["📊 <b>롱/숏 TOP5</b>\n"]
        ls_lines.append("🔴 <b>롱 과밀 (숏스퀴즈 주의)</b>")
        for sym, lr in long_top:
            ls_lines.append("  " + sym + ": 롱 " + str(round(lr * 100, 1)) + "%")
        ls_lines.append("")
        ls_lines.append("🟢 <b>숏 과밀 (펌핑 후보)</b>")
        for sym, lr in short_top:
            ls_lines.append("  " + sym + ": 롱 " + str(round(lr * 100, 1)) + "%")
        send_message("\n".join(ls_lines))

    # 단계별 분류
    bottom = [r for r in results if r['phase'] == 'bottom' and r['score'] >= 25]
    trigger = [r for r in results if r['phase'] == 'trigger']
    pumping = [r for r in results if r['phase'] in ('pump_early', 'pump_mid', 'pump_late')]
    exhausted = [r for r in results if r['exhaust_score'] >= EXHAUST_ALERT_THRESHOLD]

    # 폭락 감지 (crash_phase 있는 것 + 추가 체크)
    crashing = [r for r in results if r.get('crash_phase')]
    crash_order = {'crash_panic': 0, 'crash_bleed': 1, 'crash_watch': 2}
    crashing.sort(key=lambda x: crash_order.get(x.get('crash_phase', 'crash_watch'), 2))

    bottom.sort(key=lambda x: x['score'], reverse=True)
    trigger.sort(key=lambda x: x['trigger_score'], reverse=True)
    exhausted.sort(key=lambda x: x['exhaust_score'], reverse=True)

    print("\n===== 결과 =====")
    print("🔵 바닥: " + str(len(bottom)) + "개 (50점+)")
    print("🟡 방아쇠: " + str(len(trigger)) + "개")
    print("🚀 펌핑: " + str(len(pumping)) + "개")
    print("🔴 끝물: " + str(len(exhausted)) + "개")
    print("📉 폭락: " + str(len(crashing)) + "개")
    for r in crashing:
        print("  " + r.get('crash_phase', '?') + " [" + r['symbol'] + "] " + str(r['signals'].get('price_change_24h', 0)) + "%")

    trigger_watch = [r for r in trigger if r.get('trigger_score', 0) >= 80]
    update_watchlist(trigger_watch, pumping)

    # ── 선행/후행 분석 ──
    _compute_lead_lag(results)

    # ── 백테스트: 청산 체크 ──
    bt_closed = bt.check_exits(results)
    for ct in bt_closed:
        pnl_sign = '+' if ct['pnl_pct'] > 0 else ''
        send_message(
            '📊 <b>[백테스트] ' + ct['symbol'] + ' 청산</b>\n'
            + ct['exit_reason'] + '\n'
            + '진입 $' + str(round(ct['entry_price'], 6))
            + '  →  청산 $' + str(round(ct['exit_price'], 6)) + '\n'
            + '<b>' + pnl_sign + str(ct['pnl_pct']) + '%</b>  '
            + '보유 ' + str(ct['hold_hours']) + 'h'
        )

    # ── 백테스트: 신규 진입 (트리플 컨펌 전략) ──
    for r in trigger:
        grade = r.get('entry_grade', '')
        sig   = r.get('signals', {}) or {}
        price = sig.get('current_price', 0) or 0
        if not price:
            continue
        convergence  = r.get('convergence')
        signal_count = r.get('signal_count', 0) or 0
        bonus_sigs   = r.get('bonus_signals', [])
        bonus_adj    = r.get('bonus_adj', 0) or 0
        # signal_count 없으면 bonus_signals 길이로 근사
        if signal_count == 0:
            signal_count = len(bonus_sigs) + (3 if convergence else 1)
        # market_cap — signals 딕셔너리에서 추출
        market_cap = sig.get('market_cap', 0) or 0

        # ── 설거지 코인 탐지 — 다층 검증 ──
        # Layer 1: signals.py에서 kline 기반으로 이미 계산된 is_washed_out 플래그
        if r.get('is_washed_out', False):
            print(f'[backtest] 🚫 설거지 차단(kline) [{r["symbol"]}] '
                  f'ATH추정 ${r.get("ath_mcap_est", 0)/1e9:.1f}B')
            continue

        # Layer 2: CryptoRank 전체기간 ATH 기반 (더 정확)
        ath_mcap_est  = 0.0
        ath_drawdown  = 0.0
        try:
            cr_intel = get_coin_intel(r['symbol'])
            if cr_intel:
                cr_ath_drop = cr_intel.get('ath_drop_pct', 0) or 0
                cr_mcap     = cr_intel.get('mcap', 0) or 0
                # market_cap이 0이면 CryptoRank 자체 mcap 사용
                base_mc = market_cap if market_cap > 0 else cr_mcap
                if 0 < cr_ath_drop < 100 and base_mc > 0:
                    ath_mcap_est = base_mc / (1.0 - cr_ath_drop / 100.0)
                ath_drawdown = cr_ath_drop
                print(f'[backtest] [{r["symbol"]}] ATH drop={cr_ath_drop:.0f}% '
                      f'mcap=${base_mc/1e6:.0f}M ath_est=${ath_mcap_est/1e9:.2f}B')
            else:
                print(f'[backtest] [{r["symbol"]}] CryptoRank 데이터 없음 → 차단 불가')
        except Exception as e:
            print(f'[backtest] [{r["symbol"]}] CR intel 오류: {e}')

        opened = bt.try_open_trade(
            r['symbol'], price, grade,
            r.get('trigger_score', 0), r.get('phase', ''),
            r.get('targets'),
            convergence=convergence,
            signal_count=signal_count,
            bonus_signals=bonus_sigs,
            active_signals=r.get('active_signals', []),
            bonus_adj=bonus_adj,
            market_cap=market_cap,
            ath_mcap_est=ath_mcap_est,
            ath_drawdown=ath_drawdown,
        )
        if opened:
            conv_str = f'수렴:{convergence}' if convergence else '수렴없음'
            send_message(
                '🎯 <b>[백테스트 진입] ' + r['symbol'] + ' [' + grade + ']</b>\n'
                + conv_str + '  |  신호 ' + str(signal_count) + '개\n'
                + '방아쇠 ' + str(r.get('trigger_score', 0)) + 'pt'
                + '  |  타이밍 ' + str(r.get('entry_timing_score', 0)) + 'pt\n'
                + '진입가 $' + str(round(price, 6))
                + '  TP1 $' + str(round(price * 1.30, 6))
                + '  SL $' + str(round(price * 0.93, 6))
            )

    # 웹 대시보드 상태 업데이트
    scan_state.update_scan(overview, bottom, trigger, pumping, exhausted, crashing, long_top, short_top)
    # 전체 결과 캐시 (phase/score 필터 무관 — coin-detail 폴백 조회용)
    scan_state.update_scan_all_cache(results)
    with _watchlist_lock:
        scan_state.update_watchlist(_watchlist)

    # 온체인 캐시 + 고래 피드 업데이트
    onchain_bulk = {}
    whale_feed_new = []
    for r in (bottom + trigger + pumping + exhausted):
        s = r.get('signals', {})
        sym = r['symbol']
        if s.get('has_arkham_data'):
            onchain_bulk[sym] = {
                'arkham_score': s.get('arkham_score', 0),
                'top10': s.get('top10_concentration'),
                'sm_pct': s.get('smart_money_pct', 0),
                'sm_names': s.get('smart_money_names', []),
                'net_72h': s.get('net_flow_72h', 0),
                'net_24h': s.get('net_flow_24h', 0),
                'whale_acc': s.get('whale_accumulating', False),
                'sm_buy': s.get('smart_money_buying', False),
                'dump': s.get('dump_warning', False),
                'market_cap': s.get('market_cap', 0),
                'phase': r.get('phase', ''),
                'score': r.get('score', 0),
            }
            for w in s.get('whale_movements', [])[:3]:
                whale_feed_new.append({
                    'symbol': sym, 'name': w['name'], 'action': w['action'],
                    'usd': w['usd'], 'is_smart': w.get('is_smart', False),
                })
    if onchain_bulk:
        scan_state.update_onchain_cache_bulk(onchain_bulk)
    if whale_feed_new:
        scan_state.add_whale_feed(whale_feed_new)

    # ── VC/Tobi 자동 수집 (스캔 시 1회) ──
    try:
        vc_bulk = {}
        for sym in set(r['symbol'] for r in (bottom + trigger + pumping + exhausted)):
            intel = get_coin_intel(sym)
            if intel:
                sm_names = onchain_bulk.get(sym, {}).get('smart_money_names', [])
                tb = tobi_score(intel, arkham_smart_names=sm_names)
                vc_bulk[sym] = {'intel': intel, 'tobi': tb, 'ts': time.time()}
        if vc_bulk:
            scan_state.update_vc_intel_bulk(vc_bulk)
            print("  [VC] " + str(len(vc_bulk)) + "개 코인 Tobi 점수 캐시 완료")
    except Exception as e:
        print("  [VC] Tobi 수집 실패: " + str(e))

    # ── 스마트 알림: 변동 있는 것만 알림 ──
    prev = scan_state.get_prev()
    prev_trigger = prev.get('trigger_set', set())
    prev_pumping = prev.get('pumping_set', set())
    prev_exhaust = prev.get('exhaust_set', set())
    prev_crash = prev.get('crash_set', set())

    cur_trigger = set(r['symbol'] for r in trigger)
    cur_pumping = set(r['symbol'] for r in pumping)
    cur_exhaust = set(r['symbol'] for r in exhausted)
    cur_crash = set(r['symbol'] for r in crashing)

    new_trigger = cur_trigger - prev_trigger
    new_pumping = cur_pumping - prev_pumping
    new_exhaust = cur_exhaust - prev_exhaust
    new_crash = cur_crash - prev_crash
    gone_trigger = prev_trigger - cur_trigger
    gone_pumping = prev_pumping - cur_pumping

    has_changes = new_trigger or new_pumping or new_exhaust or new_crash or gone_trigger or gone_pumping
    is_first = scan_state.get_state().get('scan_count', 0) <= 1

    if is_first:
        # 첫 스캔: 전체 요약 전송
        send_scan_summary(bottom, trigger, pumping, exhausted, crashing)
    elif has_changes:
        # 변동 있을 때만 변동분 알림
        change_lines = ["📊 <b>스캔 변동 알림</b>\n"]

        if new_trigger:
            for sym in new_trigger:
                r = next((x for x in trigger if x['symbol'] == sym), None)
                if r:
                    price = r['signals'].get('current_price', 0)
                    change_lines.append("🟡 <b>NEW 방아쇠</b> " + sym + " " + str(r['trigger_score']) + "점 | $" + fmt_price(price))

        if new_pumping:
            for sym in new_pumping:
                r = next((x for x in pumping if x['symbol'] == sym), None)
                if r:
                    price = r['signals'].get('current_price', 0)
                    phase_names = {'pump_early': '초기', 'pump_mid': '중기', 'pump_late': '후기'}
                    change_lines.append("🚀 <b>NEW 펌핑</b> " + sym + " " + phase_names.get(r['phase'], '') + " | $" + fmt_price(price))

        if new_exhaust:
            for sym in new_exhaust:
                r = next((x for x in exhausted if x['symbol'] == sym), None)
                if r:
                    change_lines.append("🔴 <b>NEW 끝물</b> " + sym + " " + str(r['exhaust_score']) + "점")

        if new_crash:
            for sym in new_crash:
                r = next((x for x in crashing if x['symbol'] == sym), None)
                if r:
                    chg = r['signals'].get('price_change_24h', 0)
                    change_lines.append("📉 <b>NEW 급락</b> " + sym + " " + str(chg) + "%")

        if gone_trigger:
            change_lines.append("⬆️ 방아쇠 졸업: " + ", ".join(gone_trigger & cur_pumping))
            escaped = gone_trigger - cur_pumping
            if escaped:
                change_lines.append("↩️ 방아쇠 해제: " + ", ".join(escaped))

        change_lines.append("\n📋 현황: 방아쇠 " + str(len(trigger)) + " | 펌핑 " + str(len(pumping)) + " | 바닥 " + str(len(bottom)) + " | 끝물 " + str(len(exhausted)))
        send_message("\n".join(change_lines))
    else:
        # 변동 없음 → 콘솔에만 로그
        print("  ℹ️ 변동 없음 — 알림 생략")

    # 이전 상태 갱신
    scan_state.update_prev(
        trigger_set=cur_trigger,
        pumping_set=cur_pumping,
        exhaust_set=cur_exhaust,
        crash_set=cur_crash,
    )

    # ── 진입 추천 (변동 있을 때만) ──
    good_triggers = [r for r in trigger if r.get('trigger_score', 0) >= 60]
    scan_state.update_entry_recommendations(good_triggers)

    new_entries = [r for r in good_triggers if r['symbol'] in new_trigger] if not is_first else good_triggers
    if new_entries:
        entry_lines = ["⚡ <b>진입 추천</b> (" + str(len(new_entries)) + "개 NEW)\n"]
        for r in new_entries:
            sym = r['symbol']
            sc  = r['trigger_score']
            s   = r['signals']
            t   = r.get('targets')
            price = s.get('current_price', 0)
            key_sigs = r.get('trigger_signals', [])[:2]

            meta_parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
            meta_txt = "  <i>" + " · ".join(meta_parts) + "</i>" if meta_parts else ""
            line = "🟡 <b>" + sym + "</b>" + meta_txt + " " + str(sc) + "점"
            line += "  $" + (fmt_price(price) if price else "?")
            if t:
                line += "  → TP1 +" + str(t['tp1_pct']) + "%  SL " + str(t['sl_pct']) + "%"
            if r.get('is_second'):
                line += "  🔄2차"
            if key_sigs:
                line += "\n   " + " | ".join(key_sigs)
            entry_lines.append(line)
        send_message("\n".join(entry_lines))

    # ── 가격 알림 체크 ──
    _check_all_price_alerts(results)

    # ── 섹터 히트맵 업데이트 ──
    scan_state.update_sector_stats(results)

    # ── 수렴 알림 (삼중/사중 신호 발동) ──
    for r in results:
        if r.get('convergence') and r['symbol'] not in (prev_trigger | prev_pumping):
            sym = r['symbol']
            msgs = r.get('convergence_signals', [])
            grade = r.get('entry_grade', '')
            send_message(
                "💥 <b>[" + sym + "] 수렴 신호 감지!</b> [" + grade + "]\n"
                + "\n".join(msgs)
                + "\n방아쇠: " + str(r.get('trigger_score', 0)) + "pt"
                + " | 타이밍: " + str(r.get('entry_timing_score', 0)) + "pt"
            )

    # ── OI 이상 알림 ──
    for r in results:
        if r.get('oi_anomaly') and r['symbol'] not in (prev_trigger | prev_pumping):
            sym = r['symbol']
            oi_chg = r['signals'].get('oi_change', 0)
            price_chg = r['signals'].get('price_change_24h', 0)
            send_message(
                "📊 <b>[" + sym + "] OI 이상 감지</b>\n"
                "OI +" + str(round(oi_chg * 100, 1)) + "% | 가격 " + str(price_chg) + "% → 비공개 포지셔닝 의심"
            )

    # ── 페이즈 전환 알림 ──
    for r in results:
        trans = r.get('phase_transition')
        if trans and ('bottom' in trans or 'trigger' in trans):
            sym = r['symbol']
            grade = r.get('entry_grade', '')
            if '→ trigger' in trans or '→ pump_early' in trans:
                send_message(
                    "🚨 <b>[" + sym + "] " + trans + "</b> [" + grade + "]\n"
                    "방아쇠: " + str(r.get('trigger_score', 0)) + "pt"
                )

    # ── 6시간 요약 리포트 ──
    if scan_state.should_send_6h_report():
        send_6h_report(scan_state.get_state())

    # ── 자동 딥스캔 (방아쇠 + 펌핑 + 워치리스트) ──
    _auto_deep_scan(trigger, pumping)

    with _watchlist_lock:
        wl_count = len(_watchlist)
    if wl_count > 0 and is_first:
        send_watchlist_status()


def _compute_lead_lag(results: list):
    """
    같은 섹터 내에서 이미 펌핑 중인 코인(leader)과
    아직 바닥/방아쇠 단계인 코인(follower)을 연결.
    result dict에 인플레이스로 lead_signal 추가.
    """
    # 섹터별 그룹화
    sector_map: dict = {}
    for r in results:
        sec = r.get('sector') or ''
        if not sec or sec == 'Unknown':
            continue
        sector_map.setdefault(sec, []).append(r)

    for sec, coins in sector_map.items():
        if len(coins) < 2:
            continue
        leaders = [c for c in coins if c.get('phase') in ('pump_early', 'pump_mid')]
        if not leaders:
            continue
        followers = [c for c in coins if c.get('phase') in ('bottom', 'trigger')]
        if not followers:
            continue
        # 가장 스코어 높은 leader 사용
        top_leader = max(leaders, key=lambda x: x.get('score', 0))
        lead_sym = top_leader['symbol']
        lead_phase = top_leader.get('phase', '')
        phase_kor = {'pump_early': '펌핑초기', 'pump_mid': '펌핑중기'}.get(lead_phase, lead_phase)
        for f in followers:
            f['lead_signal'] = f'⚡선행: {lead_sym} ({sec} {phase_kor})'
            f['score'] = min(f.get('score', 0) + 5, 130)  # 선행신호 +5pt


def _auto_deep_scan(trigger_list, pumping_list):
    """30분 스캔 후 자동 딥스캔 — 방아쇠/펌핑/워치리스트 대상"""
    with _watchlist_lock:
        wl_coins = list(_watchlist.keys())

    targets = set()
    for r in trigger_list:
        targets.add(r['symbol'])
    for r in pumping_list:
        targets.add(r['symbol'])
    targets.update(wl_coins)
    targets = list(targets)[:15]  # API 부하 제한

    if not targets:
        return

    print("\n🔬 자동 딥스캔 시작 (" + str(len(targets)) + "개)...")

    prev_scores = scan_state.get_prev().get('deep_scores', {})
    alerts = []

    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = {executor.submit(deep_scan_exchange_flows, sym): sym for sym in targets}
        for future in as_completed(futures):
            sym = futures[future]
            try:
                r = future.result()
                score = r['score']
                scan_state.update_deep_scan(sym, r)

                prev_score = prev_scores.get(sym, 0)
                score_change = score - prev_score
                prev_scores[sym] = score

                # 유의미한 변동만 알림: 점수 15점+ 변화 또는 60점+ 신규 감지
                if score_change >= 15 and score >= 40:
                    alerts.append(
                        "🔬 <b>[" + sym + "]</b> 딥스캔 " +
                        str(prev_score) + "→" + str(score) + "점 (+" + str(score_change) + ")\n" +
                        "   " + r['summary']
                    )
                elif score >= 60 and prev_score < 60:
                    alerts.append(
                        "🔬🔥 <b>[" + sym + "]</b> RAVE/LAB 패턴 강화! " + str(score) + "점\n" +
                        "   " + r['summary']
                    )

                print("  🔬 " + sym + ": " + str(score) + "점" + (" (+" + str(score_change) + ")" if score_change else ""))
            except Exception as e:
                print("  🔬 " + sym + " 오류: " + str(e))

    scan_state.update_prev(deep_scores=prev_scores)

    if alerts:
        msg = "🔬 <b>딥스캔 변동 알림</b>\n\n" + "\n\n".join(alerts)
        send_message(msg)
    else:
        print("  🔬 딥스캔 변동 없음")


def _realtime_exchange_monitor():
    """워치리스트 스캔 시 호출 — 거래소 월렛 급변 감시"""
    prev_scores = scan_state.get_prev().get('deep_scores', {})
    deep_results = scan_state.get_deep_scan_results()

    if not deep_results:
        return

    # 이전 딥스캔에서 40점+ 코인만 실시간 체크 (API 절약)
    targets = [sym for sym, r in deep_results.items() if r.get('score', 0) >= 40]
    if not targets:
        return

    targets = targets[:5]  # 최대 5개
    print("  🔬 거래소 월렛 실시간 체크 (" + str(len(targets)) + "개)...")

    alerts = []
    for sym in targets:
        try:
            from onchain import arkham_get_transfers_by_symbol
            # 최근 이동만 빠르게 체크
            txs = arkham_get_transfers_by_symbol(sym, min_usd=50000)
            if not txs:
                continue

            # 최근 2시간 내 대형 이동 카운트
            now = time.time()
            from onchain import _parse_ts, _classify_exchange_entity
            recent_big = []
            for tx in txs[:20]:
                ts = _parse_ts(tx.get('blockTimestamp', tx.get('timestamp', 0)))
                age_h = (now - ts) / 3600 if ts > 0 else 9999
                if age_h > 2:
                    continue
                usd = float(tx.get('unitValue', tx.get('historicalUSD', 0)) or 0)
                if usd < 50000:
                    continue

                to_ent = (tx.get('toAddress', {}) or {}).get('entity', {}) or {}
                from_ent = (tx.get('fromAddress', {}) or {}).get('entity', {}) or {}
                to_name = to_ent.get('name', '') or ''
                from_name = from_ent.get('name', '') or ''
                to_ex, to_sub, to_label = _classify_exchange_entity(to_name, to_ent.get('type', ''))
                from_ex, from_sub, from_label = _classify_exchange_entity(from_name, from_ent.get('type', ''))

                if to_ex or from_ex:
                    recent_big.append({
                        'usd': usd,
                        'to_ex': to_label if to_ex else None,
                        'from_ex': from_label if from_ex else None,
                        'to_sub': to_sub,
                        'from_sub': from_sub,
                        'age_min': round(age_h * 60),
                    })

            if recent_big:
                total_usd = sum(t['usd'] for t in recent_big)
                detail_parts = []
                for t in recent_big[:3]:
                    if t['to_ex']:
                        sub = " " + t['to_sub'] if t['to_sub'] != 'unknown' else ""
                        detail_parts.append("→" + t['to_ex'] + sub + " $" + str(round(t['usd']/1000)) + "K (" + str(t['age_min']) + "분전)")
                    elif t['from_ex']:
                        sub = " " + t['from_sub'] if t['from_sub'] != 'unknown' else ""
                        detail_parts.append(t['from_ex'] + sub + "→ $" + str(round(t['usd']/1000)) + "K (" + str(t['age_min']) + "분전)")

                alerts.append(
                    "⚡ <b>[" + sym + "]</b> 2h내 대형이동 " + str(len(recent_big)) + "건 $" + str(round(total_usd/1000)) + "K\n" +
                    "   " + " | ".join(detail_parts)
                )
        except:
            continue

    if alerts:
        msg = "🔬 <b>거래소 월렛 실시간 감지</b>\n\n" + "\n\n".join(alerts)
        send_message(msg)


def scanner_loop():
    """스캔 + 스케줄 루프 (별도 스레드에서 실행)"""
    # 스케줄 먼저 등록 — 초기 스캔 실패해도 주기 스캔 보장
    schedule.every(SCAN_INTERVAL_MINUTES).minutes.do(run_scan)
    print(f'[scanner] {SCAN_INTERVAL_MINUTES}분 주기 스케줄 등록 완료')
    try:
        run_scan()  # 즉시 1회 실행
    except Exception as e:
        print(f'[scanner] 초기 스캔 오류 (스케줄은 유지됨): {e}')
    while True:
        try:
            schedule.run_pending()
        except Exception as e:
            print(f'[scanner] 스케줄 실행 오류: {e}')
        time.sleep(3)


if __name__ == "__main__":
    import os
    web_port = int(os.environ.get('PORT', 5000))

    print("알트코인 스캐너 시작")
    print("스캔 주기: " + str(SCAN_INTERVAL_MINUTES) + "분마다")
    print("워치리스트: 10분마다 특별 감시 (15m 포함)")
    print("급변 감지: 1분마다 가격 체크")
    print("웹 대시보드: http://localhost:" + str(web_port))
    print("명령어: /감시 /감시추가 /감시제거 /스캔 /평단 /평단제거 /포폴 /타이밍 /도움")

    load_portfolio()

    # 백그라운드 스레드들 먼저 시작
    threading.Thread(target=watchlist_loop, daemon=True).start()
    threading.Thread(target=command_loop, daemon=True).start()
    threading.Thread(target=price_alert_loop, daemon=True).start()

    # 스캔 루프 (백그라운드) — 웹서버보다 먼저 블로킹되면 안 됨
    threading.Thread(target=scanner_loop, daemon=True).start()

    # 웹서버 (메인 스레드에서 실행 — Railway health check 통과)
    from web import run_web
    run_web(web_port)

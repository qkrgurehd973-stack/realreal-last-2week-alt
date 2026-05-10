"""
backtest.py — 다이나믹 슬롯 롱 전략 백테스트
=====================================================
전략: "Dynamic Slot Long Strategy"
목표 승률: 80%+ (기본) / 90%+ (보너스 슬롯)
방향: 롱(Long) 전용

【기본 슬롯 1~5 진입 조건】 — AND 전부 충족
  ① phase == 'trigger'
  ② entry_grade in {'A', 'A-'}
  ③ convergence is not None             (삼중수렴 이상 필수)
  ④ signal_count >= 4                   (레이더 4신호 이상)
  ⑤ trigger_score >= 60

【보너스 슬롯 6~10 진입 조건】 — 기본 풀 차있을 때 추가
  ① entry_grade == 'A'                  (A등급만, A- 불가)
  ② convergence == 'triple'             (4중수렴만)
  ③ signal_count >= 7                   (레이더 7신호 이상)
  ④ trigger_score >= 70
  ⑤ bonus_adj >= 14                     (고래·SM·OI 등 보너스 합산)
  → "이건 진짜다" 싶을 때만 추가 슬롯 열림

【TP / SL 기준】
  시총 < 100M   : TP1 +35%, TP2 +60%, SL -9%
  시총 100~300M : TP1 +22%, TP2 +45%, SL -7%
  시총 300M~1B  : TP1 +15%, TP2 +30%, SL -6%
  시총 1B+      : TP1 +10%, TP2 +22%, SL -5%
  (signals.py targets가 있으면 해당 값 우선 사용)

【매도 조건】 — 먼저 걸리는 순
  ① price >= TP1                        → 1차 익절 ✅ (절반 청산 개념)
  ② price >= TP2                        → 전량 익절 ✅✅
  ③ price <= SL                         → 손절 ❌
  ④ pump_late AND exhaust_score >= 55   → 끝물 강제청산 ⚠️
  ⑤ phase in crash                      → 긴급청산 🚨
  ⑥ 48h 초과                           → 타임아웃 ⏱️

【자본 관리】
  시작 자본: 10,000 USDT (가상)
  기본 슬롯 트레이드당: 1,000 USDT
  보너스 슬롯 트레이드당: 1,500 USDT  (확신도 높으니 비중 추가)
  레버리지: 없음 (순수 승률 검증 → 봇 전환 후 적용)

저장소: backtest_log.json (영속)
"""

import json
import os
import time
import threading

_BACKTEST_FILE = 'backtest_log.json'
_lock = threading.Lock()

# ─── 전략 파라미터 ─────────────────────────────────────────────
STRATEGY = {
    'name':               'Dynamic Slot Long',
    'direction':          'LONG',

    # ── 기본 슬롯 (1~5번째 포지션) ──
    'base_max_open':       5,
    'base_grades':         ['A', 'A-'],
    'base_require_conv':   True,           # 삼중수렴 이상 필수
    'base_min_signals':    4,
    'base_min_trigger':    60,

    # ── 보너스 슬롯 (6~10번째, 더 엄격) ──
    'bonus_max_open':      10,             # 총 최대 포지션
    'bonus_grades':        ['A'],           # A등급만
    'bonus_conv_type':     'triple',       # 4중수렴만 (triple = _cond_ok >= 4)
    'bonus_min_signals':   7,
    'bonus_min_trigger':   70,
    'bonus_min_bonus_adj': 14,             # 보너스 합산 14점+ (고래+SM 등)

    # ── TP/SL (시총 기반 — signals.py targets 없을 때 fallback) ──
    'tp_sl_by_mcap': [
        # (시총상한_B, tp1_pct, tp2_pct, sl_pct)
        (0.10,  35.0, 60.0, 9.0),   # < 100M
        (0.30,  22.0, 45.0, 7.0),   # 100~300M
        (1.00,  15.0, 30.0, 6.0),   # 300M~1B
        (999,   10.0, 22.0, 5.0),   # 1B+
    ],

    # ── 청산 조건 ──
    'exhaust_exit':    55,
    'timeout_hours':   48,

    # ── 설거지 코인 차단 ──
    # ATH 시총이 이 값 이상이었고 ATH 대비 이 % 이상 하락한 코인은 진입 차단
    # 예: BEAT — 1B+ 갔다가 -80% 설거지 → 차단
    'washed_out_ath_mcap':  1_000_000_000,   # ATH 추정 시총 1B 이상
    'washed_out_drawdown':  70,              # ATH 대비 70%+ 하락

    # ── 자본 ──
    'base_trade_usdt':   1000.0,    # 기본 슬롯당
    'bonus_trade_usdt':  1500.0,    # 보너스 슬롯당 (확신도 높음)
    'start_capital':    10000.0,
}

# ─── 메모리 + 디스크 구조 ──────────────────────────────────────
_data: dict = {
    'open':    {},      # {symbol: trade_dict}
    'closed':  [],      # [trade_dict, ...]  최신순
    'capital': STRATEGY['start_capital'],   # 현재 가상 자본
    'strategy': STRATEGY['name'],
}


def _load():
    global _data
    if os.path.exists(_BACKTEST_FILE):
        try:
            with open(_BACKTEST_FILE, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
                _data['open']    = loaded.get('open', {})
                _data['closed']  = loaded.get('closed', [])
                _data['capital'] = loaded.get('capital', STRATEGY['start_capital'])
        except Exception as e:
            print('[backtest] load error:', e)


def _save():
    try:
        with open(_BACKTEST_FILE, 'w', encoding='utf-8') as f:
            json.dump(_data, f, ensure_ascii=False, indent=None)
    except Exception as e:
        print('[backtest] save error:', e)


_load()


# ─── 시총 기반 TP/SL 계산 ──────────────────────────────────────
def _calc_tp_sl(price: float, targets: dict | None, market_cap: float = 0):
    """
    signals.py targets 우선 사용. 없으면 시총 기반 fallback.
    Returns (tp1, tp2, sl)
    """
    if targets:
        tp1 = float(targets.get('tp1') or 0)
        tp2 = float(targets.get('tp2') or 0)
        sl  = float(targets.get('sl')  or 0)
        if tp1 and sl:
            tp2 = tp2 or round(price * 1.45, 8)
            return tp1, tp2, sl

    # fallback: 시총 기반
    mcap_b = (market_cap or 0) / 1e9  # USD → B
    tp1_pct, tp2_pct, sl_pct = 22.0, 45.0, 7.0  # 기본값 (100~300M)
    for mcap_limit, tp1p, tp2p, slp in STRATEGY['tp_sl_by_mcap']:
        if mcap_b <= mcap_limit:
            tp1_pct, tp2_pct, sl_pct = tp1p, tp2p, slp
            break

    tp1 = round(price * (1 + tp1_pct / 100), 8)
    tp2 = round(price * (1 + tp2_pct / 100), 8)
    sl  = round(price * (1 - sl_pct  / 100), 8)
    return tp1, tp2, sl


# ─── 진입 조건 검사 (2티어) ─────────────────────────────────────
def _check_base_entry(grade, trigger_score, convergence, signal_count):
    """기본 슬롯 (1~5번째) 진입 조건. (True, '') or (False, reason)"""
    if grade not in STRATEGY['base_grades']:
        return False, f'등급 {grade} — A/A- 필요'
    if STRATEGY['base_require_conv'] and not convergence:
        return False, '수렴 없음 (삼중수렴 이상 필수)'
    if signal_count < STRATEGY['base_min_signals']:
        return False, f'신호 {signal_count}개 < {STRATEGY["base_min_signals"]}개'
    if trigger_score < STRATEGY['base_min_trigger']:
        return False, f'방아쇠 {trigger_score}pt < {STRATEGY["base_min_trigger"]}pt'
    return True, ''


def _check_bonus_entry(grade, trigger_score, convergence, signal_count, bonus_adj):
    """
    보너스 슬롯 (6~10번째) 진입 조건. 더 엄격.
    (True, 'bonus') or (False, reason)
    """
    if grade not in STRATEGY['bonus_grades']:
        return False, f'등급 {grade} — 보너스 슬롯은 A등급만'
    if convergence != STRATEGY['bonus_conv_type']:
        return False, f'수렴 {convergence} — 보너스는 4중수렴(triple)만'
    if signal_count < STRATEGY['bonus_min_signals']:
        return False, f'신호 {signal_count}개 < {STRATEGY["bonus_min_signals"]}개 (보너스 기준)'
    if trigger_score < STRATEGY['bonus_min_trigger']:
        return False, f'방아쇠 {trigger_score}pt < {STRATEGY["bonus_min_trigger"]}pt (보너스 기준)'
    if (bonus_adj or 0) < STRATEGY['bonus_min_bonus_adj']:
        return False, f'보너스점수 {bonus_adj}pt < {STRATEGY["bonus_min_bonus_adj"]}pt'
    return True, 'bonus'


# ─── 진입 ──────────────────────────────────────────────────────
def try_open_trade(symbol: str, price: float, grade: str,
                   trigger_score: int, phase: str, targets: dict | None,
                   convergence=None, signal_count: int = 0,
                   bonus_signals: list | None = None,
                   active_signals: list | None = None,
                   bonus_adj: int = 0,
                   market_cap: float = 0,
                   ath_mcap_est: float = 0,
                   ath_drawdown: float = 0) -> bool:
    """
    다이나믹 슬롯 전략:
    - 기본 슬롯 (1~5): 표준 조건으로 진입 (80% 목표)
    - 보너스 슬롯 (6~10): 초강력 조건일 때만 추가 (90% 목표)
    Returns True if new trade opened.
    """
    if phase != 'trigger':
        return False
    if not price:
        return False

    # ── 설거지 코인 차단 ──
    # ATH 시총 1B+ 이었고 현재 ATH 대비 70%+ 하락 → 진입 불가
    washed_ath_threshold = STRATEGY['washed_out_ath_mcap']
    washed_dd_threshold  = STRATEGY['washed_out_drawdown']
    if ath_mcap_est >= washed_ath_threshold and ath_drawdown >= washed_dd_threshold:
        print(f'[backtest] 🚫 설거지 차단 [{symbol}] '
              f'ATH시총 추정 ${ath_mcap_est/1e9:.1f}B / ATH대비 -{ath_drawdown:.0f}% 하락')
        return False

    with _lock:
        if symbol in _data['open']:
            return False  # 중복 방지

        open_count = len(_data['open'])
        slot_type  = None

        if open_count < STRATEGY['base_max_open']:
            # 기본 슬롯 시도
            ok, reason = _check_base_entry(grade, trigger_score, convergence, signal_count)
            if ok:
                slot_type  = 'base'
                trade_usdt = STRATEGY['base_trade_usdt']
            else:
                print(f'[backtest] 진입 불가 [{symbol}] {reason}')
                return False

        elif open_count < STRATEGY['bonus_max_open']:
            # 보너스 슬롯 시도 (기본 슬롯 풀)
            ok, reason = _check_bonus_entry(grade, trigger_score, convergence,
                                             signal_count, bonus_adj)
            if ok:
                slot_type  = 'bonus'
                trade_usdt = STRATEGY['bonus_trade_usdt']
            else:
                print(f'[backtest] 보너스 슬롯 불가 [{symbol}] {reason}')
                return False
        else:
            return False  # 10개 초과 절대 불가

        # ── TP / SL 계산 (signals.py targets 우선, 없으면 시총 기반) ──
        tp1, tp2, sl = _calc_tp_sl(price, targets, market_cap)

        # 자본 체크
        trade_usdt = min(trade_usdt, max(0, _data['capital']))
        if trade_usdt <= 0:
            print(f'[backtest] 자본 부족 ({_data["capital"]:.0f} USDT)')
            return False

        _data['open'][symbol] = {
            'symbol':         symbol,
            'entry_price':    price,
            'entry_time':     time.time(),
            'entry_grade':    grade,
            'trigger_score':  trigger_score,
            'convergence':    convergence,
            'signal_count':   signal_count,
            'bonus_adj':      bonus_adj,
            'bonus_signals':  bonus_signals or [],
            'active_signals': active_signals or [],
            'phase':          phase,
            'tp1':            tp1,
            'tp2':            tp2,
            'sl':             sl,
            'trade_usdt':     trade_usdt,
            'slot_type':      slot_type,   # 'base' or 'bonus'
            'market_cap':     market_cap,
            'status':         'open',
        }
        _save()
        slot_emoji = '⭐' if slot_type == 'bonus' else '•'
        print(f'[backtest] {slot_emoji} 진입 [{grade}|{convergence}|신호{signal_count}|슬롯{open_count+1}] '
              f'{symbol} @ ${price:.6f}  TP1=${tp1:.6f}  TP2=${tp2:.6f}  SL=${sl:.6f}  '
              f'({trade_usdt:.0f} USDT / {slot_type}슬롯)')
        return True


# ─── 청산 체크 (매 스캔마다 호출) ─────────────────────────────
def check_exits(scan_results: list) -> list:
    """
    열린 포지션을 스캔 결과로 청산 여부 확인.
    청산된 trade 리스트 반환 (텔레그램 알림용).
    """
    closed_now = []
    result_map = {r['symbol']: r for r in scan_results}

    with _lock:
        to_close = []
        for sym, trade in _data['open'].items():
            r = result_map.get(sym)
            age_h = (time.time() - trade['entry_time']) / 3600

            if not r:
                if age_h >= STRATEGY['timeout_hours']:
                    to_close.append((sym, trade['entry_price'], '⏱️ 타임아웃'))
                continue

            sig = r.get('signals', {}) or {}
            current_price = sig.get('current_price', 0) or 0
            phase = r.get('phase', '')
            exhaust = r.get('exhaust_score', 0) or 0

            if not current_price:
                continue

            tp2 = trade.get('tp2', trade['tp1'] * 1.3)
            exit_reason = None
            if current_price >= tp2:
                exit_reason = 'TP2 전량익절 ✅✅'
            elif current_price >= trade['tp1']:
                exit_reason = 'TP1 익절 ✅'
            elif current_price <= trade['sl']:
                exit_reason = 'SL 손절 ❌'
            elif phase == 'pump_late' and exhaust >= STRATEGY['exhaust_exit']:
                exit_reason = f'끝물 강제청산 ⚠️'
            elif phase in ('crash', 'crash_panic', 'crash_bleed'):
                exit_reason = '급락 긴급청산 🚨'
            elif age_h >= STRATEGY['timeout_hours']:
                exit_reason = f'⏱️ {int(STRATEGY["timeout_hours"])}h 타임아웃'

            if exit_reason:
                to_close.append((sym, current_price, exit_reason))

        for sym, exit_price, exit_reason in to_close:
            if sym not in _data['open']:
                continue
            trade = _data['open'].pop(sym)
            entry_p    = trade['entry_price']
            trade_usdt = trade.get('trade_usdt', STRATEGY['trade_size_usdt'])

            pnl_pct  = round((exit_price - entry_p) / entry_p * 100, 2) if entry_p > 0 else 0
            pnl_usdt = round(trade_usdt * pnl_pct / 100, 2)

            # 자본 업데이트
            _data['capital'] = round(_data['capital'] + pnl_usdt, 2)

            closed_trade = {
                **trade,
                'exit_price':  exit_price,
                'exit_time':   time.time(),
                'exit_reason': exit_reason,
                'pnl_pct':     pnl_pct,
                'pnl_usdt':    pnl_usdt,
                'hold_hours':  round(age_h, 1),
                'capital_after': _data['capital'],
                'status':      'closed',
            }
            _data['closed'].insert(0, closed_trade)
            closed_now.append(closed_trade)
            print(f'[backtest] 청산 {sym} @ ${exit_price:.6f}  '
                  f'PnL {pnl_pct:+.2f}% ({pnl_usdt:+.2f} USDT)  ({exit_reason})')

        _data['closed'] = _data['closed'][:500]
        if to_close:
            _save()

    return closed_now


# ─── 통계 조회 ─────────────────────────────────────────────────
def get_stats() -> dict:
    with _lock:
        closed     = list(_data['closed'])
        open_trades = list(_data['open'].values())
        capital    = _data['capital']

    start_cap = STRATEGY['start_capital']

    # 열린 포지션에 age_h 추가
    for t in open_trades:
        t['age_h'] = round((time.time() - t['entry_time']) / 3600, 1)

    if not closed:
        return {
            'total': 0, 'wins': 0, 'losses': 0,
            'win_rate': 0.0, 'avg_pnl': 0.0,
            'best': 0.0, 'worst': 0.0,
            'total_pnl': 0.0,
            'total_pnl_usdt': 0.0,
            'capital': capital,
            'capital_return_pct': round((capital - start_cap) / start_cap * 100, 2),
            'start_capital': start_cap,
            'by_grade': {},
            'by_exit': {},
            'open_count': len(open_trades),
            'open_trades': open_trades,
            'recent': [],
            'strategy': STRATEGY,
        }

    pnls      = [t['pnl_pct'] for t in closed]
    pnls_usdt = [t.get('pnl_usdt', 0) for t in closed]
    wins      = [t for t in closed if t['pnl_pct'] > 0]
    losses    = [t for t in closed if t['pnl_pct'] <= 0]

    # 등급별 통계
    by_grade: dict = {}
    for t in closed:
        g = t.get('entry_grade', '?')
        by_grade.setdefault(g, {'count': 0, 'wins': 0, 'pnls': []})
        by_grade[g]['count'] += 1
        by_grade[g]['pnls'].append(t['pnl_pct'])
        if t['pnl_pct'] > 0:
            by_grade[g]['wins'] += 1
    grade_summary = {}
    for g, d in by_grade.items():
        grade_summary[g] = {
            'count':    d['count'],
            'win_rate': round(d['wins'] / d['count'] * 100, 1),
            'avg_pnl':  round(sum(d['pnls']) / len(d['pnls']), 2),
        }

    # 청산 사유별 통계
    by_exit: dict = {}
    for t in closed:
        reason_key = t.get('exit_reason', '?').split(' ')[0]  # TP1/SL/끝물/급락/⏱️
        by_exit.setdefault(reason_key, {'count': 0, 'pnls': []})
        by_exit[reason_key]['count'] += 1
        by_exit[reason_key]['pnls'].append(t['pnl_pct'])
    exit_summary = {}
    for k, d in by_exit.items():
        exit_summary[k] = {
            'count':   d['count'],
            'avg_pnl': round(sum(d['pnls']) / len(d['pnls']), 2),
        }

    return {
        'total':             len(closed),
        'wins':              len(wins),
        'losses':            len(losses),
        'win_rate':          round(len(wins) / len(closed) * 100, 1),
        'avg_pnl':           round(sum(pnls) / len(pnls), 2),
        'best':              max(pnls),
        'worst':             min(pnls),
        'total_pnl':         round(sum(pnls), 2),
        'total_pnl_usdt':    round(sum(pnls_usdt), 2),
        'capital':           capital,
        'capital_return_pct': round((capital - start_cap) / start_cap * 100, 2),
        'start_capital':     start_cap,
        'by_grade':          grade_summary,
        'by_exit':           exit_summary,
        'open_count':        len(open_trades),
        'open_trades':       open_trades,
        'recent':            closed[:50],
        'strategy':          STRATEGY,
    }


def get_open_trades() -> list:
    with _lock:
        trades = list(_data['open'].values())
    for t in trades:
        t['age_h'] = round((time.time() - t['entry_time']) / 3600, 1)
    return trades


def get_closed_trades(limit: int = 100) -> list:
    with _lock:
        return list(_data['closed'][:limit])


# ─── 파라미터 오토튜닝 분석 ────────────────────────────────────
def get_tuning_report() -> dict | None:
    with _lock:
        closed = list(_data['closed'])

    if len(closed) < 10:
        return None

    def _stats(trades):
        if not trades:
            return None
        pnls = [t['pnl_pct'] for t in trades]
        wins = [p for p in pnls if p > 0]
        return {
            'count':    len(trades),
            'win_rate': round(len(wins) / len(pnls) * 100, 1),
            'avg_pnl':  round(sum(pnls) / len(pnls), 2),
            'best':     max(pnls),
            'worst':    min(pnls),
        }

    # 등급별
    by_grade = {}
    for t in closed:
        by_grade.setdefault(t.get('entry_grade', '?'), []).append(t)
    grade_stats = {g: _stats(v) for g, v in by_grade.items()}

    # 방아쇠 점수 구간별
    buckets = {'63-69': [], '70-74': [], '75-79': [], '80+': []}
    for t in closed:
        ts = t.get('trigger_score', 0) or 0
        if ts >= 80:   buckets['80+'].append(t)
        elif ts >= 75: buckets['75-79'].append(t)
        elif ts >= 70: buckets['70-74'].append(t)
        else:          buckets['63-69'].append(t)
    trigger_stats = {k: _stats(v) for k, v in buckets.items() if v}

    # 신호 개수별
    sig_buckets = {'5': [], '6': [], '7': [], '8+': []}
    for t in closed:
        sc = t.get('signal_count', 0) or 0
        if sc >= 8:   sig_buckets['8+'].append(t)
        elif sc >= 7: sig_buckets['7'].append(t)
        elif sc >= 6: sig_buckets['6'].append(t)
        else:         sig_buckets['5'].append(t)
    signal_stats = {k: _stats(v) for k, v in sig_buckets.items() if v}

    # 수렴 타입별
    conv_buckets = {}
    for t in closed:
        c = t.get('convergence') or 'none'
        conv_buckets.setdefault(c, []).append(t)
    conv_stats = {k: _stats(v) for k, v in conv_buckets.items() if v}

    # 보유 시간별
    hold_buckets = {'<6h': [], '6-12h': [], '12-24h': [], '>24h': []}
    for t in closed:
        h = t.get('hold_hours', 0) or 0
        if h < 6:    hold_buckets['<6h'].append(t)
        elif h < 12: hold_buckets['6-12h'].append(t)
        elif h < 24: hold_buckets['12-24h'].append(t)
        else:        hold_buckets['>24h'].append(t)
    hold_stats = {k: _stats(v) for k, v in hold_buckets.items() if v}

    # 추천
    recommendations = []
    best_sig = max(
        [(k, s) for k, s in signal_stats.items() if s and s['count'] >= 3],
        key=lambda x: x[1]['win_rate'], default=(None, None)
    )
    if best_sig[0]:
        k, s = best_sig
        recommendations.append(f'최적 신호수: {k}개 이상 (승률 {s["win_rate"]}%)')

    best_trig = max(
        [(k, s) for k, s in trigger_stats.items() if s and s['count'] >= 3],
        key=lambda x: x[1]['win_rate'], default=(None, None)
    )
    if best_trig[0]:
        k, s = best_trig
        recommendations.append(f'최적 방아쇠 범위: {k} (승률 {s["win_rate"]}%)')

    # 현재 승률 기반 전략 조정 제안
    all_wr = round(len([t for t in closed if t['pnl_pct'] > 0]) / len(closed) * 100, 1)
    if all_wr < 70:
        recommendations.append('⚠️ 승률 70% 미만 — signal_count 최소값 +1 상향 검토')
    elif all_wr >= 90:
        recommendations.append('✅ 목표 승률 90%+ 달성! 봇 운용 조건 충족')
    elif all_wr >= 80:
        recommendations.append('📈 승률 80%+ — 데이터 20건+ 모이면 봇 검토 가능')

    return {
        'total':         len(closed),
        'win_rate':      all_wr,
        'by_grade':      grade_stats,
        'by_trigger':    trigger_stats,
        'by_signal_count': signal_stats,
        'by_convergence': conv_stats,
        'by_hold_time':  hold_stats,
        'recommendations': recommendations,
        'current_strategy': STRATEGY,
    }


# ─── 자본 리셋 (테스트용) ──────────────────────────────────────
def reset_capital():
    """가상 자본을 시작값으로 리셋 (열린 포지션도 닫음)"""
    with _lock:
        _data['capital'] = STRATEGY['start_capital']
        _data['open']    = {}
        _data['closed']  = []
        _save()
    print('[backtest] 자본 및 히스토리 리셋 완료')

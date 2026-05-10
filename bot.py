import requests
from config import TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, EXHAUST_ALERT_THRESHOLD, EXHAUST_WARNING_THRESHOLD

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

def send_message(text):
    url = "https://api.telegram.org/bot" + TELEGRAM_TOKEN + "/sendMessage"
    MAX = 4000
    chunks = []
    while len(text) > MAX:
        # 줄바꿈 경계에서 자르기
        cut = text.rfind('\n', 0, MAX)
        if cut < 1:
            cut = MAX
        chunks.append(text[:cut])
        text = text[cut:].lstrip('\n')
    chunks.append(text)
    for chunk in chunks:
        if not chunk.strip():
            continue
        payload = {"chat_id": TELEGRAM_CHAT_ID, "text": chunk, "parse_mode": "HTML"}
        try:
            resp = requests.post(url, json=payload, timeout=10)
            if not resp.ok:
                print("텔레그램 전송 실패:", resp.status_code, resp.text[:200])
        except Exception as e:
            print("텔레그램 전송 실패: " + str(e))

def send_scan_start():
    send_message("🔍 스캔 시작...")

def fmt_targets(t):
    if not t:
        return ""
    circ = t.get('circulating', 0)
    circ_txt = str(round(circ / 1_000_000)) + "M" if circ else "?"
    lines = [
        "",
        "🎯 <b>타겟</b> (유통량: " + circ_txt + "개)",
        "  현재 시총: <b>$" + fmt_mc(t['current_mc']) + "</b>" + (" [" + t['mcap_tier'] + "]" if t.get('mcap_tier') else ""),
        "  🟢 TP1: $" + fmt_price(t['tp1']) + " (+" + str(t['tp1_pct']) + "%) → $" + fmt_mc(t['tp1_mc']),
        "  🟡 TP2: $" + fmt_price(t['tp2']) + " (+" + str(t['tp2_pct']) + "%) → $" + fmt_mc(t['tp2_mc']),
        "  🔴 TP3: $" + fmt_price(t['tp3']) + " (+" + str(t['tp3_pct']) + "%) → $" + fmt_mc(t['tp3_mc']),
    ]
    if t.get('tp4'):
        lines.append("  💎 TP4: $" + fmt_price(t['tp4']) + " (+" + str(t['tp4_pct']) + "%) → $" + fmt_mc(t['tp4_mc']))
    lines.append("  🛑 SL: $" + fmt_price(t['sl']) + " (" + str(t['sl_pct']) + "%)")
    lines.append("")
    lines.append("💡 " + t['strategy'])
    return "\n".join(lines)

def _meta_tag(r):
    """섹터·체인 태그 문자열 — 있을 때만 반환, 없으면 빈 문자열"""
    parts = [p for p in [r.get('sector', ''), r.get('chain', '')] if p]
    return ("<i>" + " · ".join(parts) + "</i>") if parts else ""

def _has_onchain_data(r):
    """온체인 데이터 유무 판별"""
    s = r.get('signals', {})
    return (
        r.get('onchain_score', 0) != 0 or
        bool(s.get('top10_concentration')) or
        bool(s.get('arkham_signals')) or
        s.get('smart_money_pct', 0) > 0 or
        s.get('whale_accumulating') or
        s.get('dump_warning')
    )

def fmt_coin(r, emoji):
    s = r['signals']
    has_onchain = _has_onchain_data(r)
    onchain_txt = str(r.get('onchain_score', 0)) + "점" if has_onchain else "데이터없음"

    meta = _meta_tag(r)
    grade = r.get('entry_grade', '')
    grade_txt = "  [" + grade + "]" if grade else ""
    lines = [
        emoji + " <b>[" + r['symbol'] + "]</b>" + grade_txt + ("  " + meta if meta else ""),
        "📊 차트: " + str(r.get('chart_score', 0)) + "점  ⛓️ 온체인: " + onchain_txt + "  🎯 총점: " + str(r['score']) + "점",
        "━━━━━━━━━━━━",
        "현재가: $" + str(s.get('current_price', 'N/A')) + "  |  고점: $" + str(round(s.get('recent_high_30d', 0), 4) if s.get('recent_high_30d') else 'N/A'),
        "24h: " + str(s.get('price_change_24h', 'N/A')) + "%  |  7d: " + str(s.get('price_change_7d', 'N/A')) + "%  |  30d: " + str(s.get('price_change_30d', 'N/A')) + "%",
        "ATH낙폭: -" + str(s.get('ath_drawdown', 'N/A')) + "%  |  RSI: " + str(s.get('rsi', 'N/A')) + "  |  펀딩: " + str(round(s.get('funding_rate', 0) or 0, 4)),
    ]

    cvd_dir = s.get('cvd_direction')
    taker = s.get('taker_ratio')
    if cvd_dir or taker:
        lines.append("CVD: " + str(cvd_dir or '?') + " | Taker: " + str(taker or '?'))

    obv = s.get('obv_trend')
    if obv:
        obv_map = {'accumulation': '📊매집', 'distribution': '📉분배', 'bullish': '📈강세'}
        lines.append("OBV: " + obv_map.get(obv, obv))

    if has_onchain:
        top10 = s.get('top10_concentration')
        if top10:
            lines.append("홀더집중: 상위10개 " + str(top10) + "%")
        if s.get('whale_accumulating'):
            lines.append("🐋 고래 매집 중")
        if s.get('whale_distributing'):
            lines.append("⚡ 고래 분배 중 (펌핑 준비)")
        if s.get('dump_warning'):
            lines.append("🚨 거래소 대량입금 감지")
        # 개별 고래 엔티티 표시 (상위 3개)
        whales = s.get('whale_movements', [])
        if whales:
            whale_parts = []
            for w in whales[:3]:
                tag = "💎" if w.get('is_smart') else "🐋"
                whale_parts.append(tag + w['name'] + " " + w['action'] + " $" + str(round(w['usd']/1000)) + "K")
            lines.append("👥 " + " | ".join(whale_parts))
    else:
        lines.append("⛓️ 온체인 데이터 없음 (체인 미지원 or 신규)")

    if r.get('chart_signals'):
        lines.append("📊 " + " | ".join(r['chart_signals']))
    if r.get('onchain_signals') and has_onchain:
        lines.append("⛓️ " + " | ".join(r['onchain_signals']))
    if r.get('momentum_signals'):
        lines.append("⚡ " + " | ".join(r['momentum_signals']))
    if r.get('entry_advice'):
        lines.append("💡 " + r['entry_advice'])
    return "\n".join(lines)

def fmt_trigger(r):
    s = r['signals']
    second_tag = " 🔄2차" if r.get('is_second') else ""
    meta = _meta_tag(r)
    grade = r.get('entry_grade', '')
    grade_txt = " [" + grade + "]" if grade else ""
    lines = [
        "🟡 <b>[" + r['symbol'] + "]</b> 방아쇠 " + str(r.get('trigger_score', 0)) + "점" + second_tag + grade_txt + ("  " + meta if meta else ""),
        "━━━━━━━━━━━━",
        "현재가: $" + str(s.get('current_price', 'N/A')) + "  |  고점: $" + str(round(s.get('recent_high_30d', 0), 4) if s.get('recent_high_30d') else 'N/A'),
        "24h: " + str(s.get('price_change_24h', 'N/A')) + "% | 7d: " + str(s.get('price_change_7d', 'N/A')) + "% | 30d: " + str(s.get('price_change_30d', 'N/A')) + "%",
        "펀딩: " + str(round(s.get('funding_rate', 0) or 0, 4)) + " | 롱비율: " + str(round((s.get('long_ratio', 0.5) or 0.5) * 100, 1)) + "%",
    ]

    oi_change = s.get('oi_change')
    if oi_change is not None:
        lines.append("OI 변화: " + ("+" if oi_change >= 0 else "") + str(round(oi_change * 100, 1)) + "%")

    # CVD/Taker
    cvd_dir = s.get('cvd_direction')
    taker = s.get('taker_ratio')
    if cvd_dir or taker:
        lines.append("CVD: " + str(cvd_dir or '?') + " | Taker: " + str(taker or '?'))

    if r.get('is_second'):
        pump_ratio = s.get('recent_pump_ratio', 1)
        cooldown = s.get('cooldown_from_recent', 0)
        lines.append("📈 최근30일 " + str(pump_ratio) + "배 펌핑 이력 | 쿨다운 -" + str(round(cooldown)) + "%")

    if r.get('trigger_signals'):
        lines.append("🎯 " + " | ".join(r['trigger_signals'][:5]))

    timing = r.get('entry_timing_score', 0)
    if timing > 0:
        lines.append("⏱️ 타이밍: " + str(timing) + "점" + (" | " + " | ".join(r['entry_timing_signals'][:3]) if r.get('entry_timing_signals') else ""))

    if r.get('momentum_signals'):
        lines.append("⚡ " + " | ".join(r['momentum_signals']))

    if r.get('entry_advice'):
        lines.append("💡 " + r['entry_advice'])

    lines.append(fmt_targets(r.get('targets')))
    return "\n".join(lines)

def fmt_crash(r):
    s = r['signals']
    phase_map = {
        'crash_panic': '🆘 패닉셀',
        'crash_bleed': '📉 지속하락',
        'crash_watch': '⚠️ 하락감지',
    }
    advice_map = {
        'crash_panic': '절대 진입 금지 | 패닉 진정 후 바닥 확인',
        'crash_bleed': '관망 | 반등 시도 확인 후 재진입 검토',
        'crash_watch': '주시 | 지지선 확인 후 소량 접근 가능',
    }
    phase = r.get('crash_phase', 'crash_watch')
    crash_sigs = r.get('crash_signals', [])
    price_24h = s.get('price_change_24h', 0) or 0
    price_7d  = s.get('price_change_7d', 0) or 0
    funding   = s.get('funding_rate', 0) or 0
    long_r    = s.get('long_ratio')
    oi_change = s.get('oi_change')

    meta = _meta_tag(r)
    lines = [
        phase_map.get(phase, '📉') + " <b>[" + r['symbol'] + "]</b>" + ("  " + meta if meta else ""),
        "━━━━━━━━━━━━",
        "현재가: $" + str(s.get('current_price', 'N/A')) + "  |  고점: $" + str(round(s.get('recent_high_30d', 0), 4) if s.get('recent_high_30d') else 'N/A'),
        "24h: " + str(price_24h) + "%  |  7d: " + str(price_7d) + "%  |  30d: " + str(s.get('price_change_30d', 'N/A')) + "%",
    ]
    detail = []
    if funding is not None:
        detail.append("펀딩: " + str(round(funding, 4)))
    if long_r is not None:
        detail.append("롱: " + str(round(long_r * 100, 1)) + "%")
    if oi_change is not None:
        detail.append("OI: " + ("+" if oi_change >= 0 else "") + str(round(oi_change * 100, 1)) + "%")
    if detail:
        lines.append("  ".join(detail))
    if crash_sigs:
        lines.append("⚡ " + " | ".join(crash_sigs[:4]))
    onchain_warn = []
    if s.get('dump_warning'):
        onchain_warn.append("🚨 거래소 대량 입금")
    if s.get('smart_money_selling'):
        onchain_warn.append("💎 스마트머니 매도")
    if onchain_warn:
        lines.append("⛓️ " + " | ".join(onchain_warn))
    lines.append("💡 " + advice_map.get(phase, '관망'))
    return "\n".join(lines)


def fmt_onchain(symbol, onchain, mcap=0):
    """온체인 단독 조회 포맷 — /온체인 RAVE"""
    mcap_txt = "$" + fmt_mc(mcap) if mcap > 0 else "N/A"
    has_data = onchain.get('has_arkham_data', False)
    score = onchain.get('arkham_score', 0)
    top10 = onchain.get('top10_concentration')
    sm_pct = onchain.get('smart_money_pct', 0)
    sm_names = onchain.get('smart_money_names', [])
    net72 = onchain.get('net_flow_72h', 0)
    net24 = onchain.get('net_flow_24h', 0)
    inflow = onchain.get('exchange_inflow_usd', 0)
    outflow = onchain.get('exchange_outflow_usd', 0)

    lines = [
        "⛓️ <b>[" + symbol + "] 온체인 분석</b>",
        "시총: " + mcap_txt,
        "━━━━━━━━━━━━",
    ]

    if not has_data:
        lines.append("❌ Arkham 데이터 없음 (체인 미지원 or 신규)")
        return "\n".join(lines)

    lines.append("🎯 아캄 점수: <b>" + str(score) + "점</b> (-50~+50)")

    if top10:
        tag = "🔴극집중" if top10 >= 80 else "🟡집중" if top10 >= 60 else "🟢분산"
        lines.append("👥 상위10 홀더: " + str(top10) + "% " + tag)

    if sm_pct > 0:
        names_txt = " (" + ", ".join(sm_names[:3]) + ")" if sm_names else ""
        lines.append("💎 스마트머니: " + str(sm_pct) + "%" + names_txt)

    lines.append("")
    lines.append("💰 <b>자금 흐름</b>")
    dir_24 = "유출(매집)" if net24 > 0 else "유입(매도)"
    dir_72 = "유출(매집)" if net72 > 0 else "유입(매도)"
    lines.append("  24h 순: $" + str(round(abs(net24)/1000)) + "K " + dir_24)
    lines.append("  72h 순: $" + str(round(abs(net72)/1000)) + "K " + dir_72)
    lines.append("  7d 유입: $" + str(round(inflow/1000)) + "K / 유출: $" + str(round(outflow/1000)) + "K")

    sigs = onchain.get('arkham_signals', [])
    if sigs:
        lines.append("")
        lines.append("📋 <b>시그널</b>")
        for sig in sigs[:6]:
            lines.append("  " + sig)

    if onchain.get('dump_warning'):
        lines.append("\n🚨 <b>덤프 경고 활성</b>")
    if onchain.get('whale_accumulating'):
        lines.append("🐋 고래 매집 패턴 감지")
    if onchain.get('smart_money_buying'):
        lines.append("💎 스마트머니 매수 중")

    return "\n".join(lines)


def fmt_whales(symbol, onchain):
    """고래 엔티티 리스트 포맷 — /고래 RAVE"""
    lines = [
        "🐋 <b>[" + symbol + "] 고래 엔티티 TOP</b>",
        "━━━━━━━━━━━━",
    ]

    whales = onchain.get('whale_movements', [])
    if not whales:
        lines.append("데이터 없음 (이체 내역 부족)")
        return "\n".join(lines)

    for i, w in enumerate(whales[:10]):
        tag = "💎" if w.get('is_smart') else "🐋"
        action_emoji = "🟢" if w['action'] == '매수' else "🔴"
        typ = w.get('type', '')
        typ_txt = " [" + typ + "]" if typ else ""
        lines.append(
            str(i+1) + ". " + tag + " <b>" + w['name'] + "</b>" + typ_txt + "\n"
            "   " + action_emoji + " " + w['action'] + " $" + str(round(w['usd']/1000)) + "K (" + str(w['tx_count']) + "건)"
        )

    return "\n".join(lines)


def fmt_flow(symbol, deep_result):
    """거래소별 유입/유출 서머리 — /흐름 RAVE"""
    lines = [
        "💰 <b>[" + symbol + "] 거래소별 자금 흐름 (72h)</b>",
        "━━━━━━━━━━━━",
    ]

    ef = deep_result.get('exchange_flows', {})
    if not ef:
        lines.append("거래소 유입/유출 데이터 없음")
        return "\n".join(lines)

    for ex_key in sorted(ef.keys(), key=lambda k: abs(ef[k].get('total_in_72h', 0) - ef[k].get('total_out_72h', 0)), reverse=True):
        data = ef[ex_key]
        net_72 = data.get('total_in_72h', 0) - data.get('total_out_72h', 0)
        net_24 = data.get('total_in_24h', 0) - data.get('total_out_24h', 0)
        cold_in = data.get('cold_in_72h', 0)

        if abs(net_72) < 100 and data.get('in_count', 0) + data.get('out_count', 0) == 0:
            continue

        dir_emoji = "🟢" if net_72 > 0 else "🔴" if net_72 < 0 else "⚪"
        lines.append("")
        lines.append(dir_emoji + " <b>" + data['label'] + "</b>")
        lines.append("  72h 순: $" + str(round(abs(net_72)/1000)) + "K " + ("유입" if net_72 > 0 else "유출"))
        lines.append("  24h 순: $" + str(round(abs(net_24)/1000)) + "K " + ("유입" if net_24 > 0 else "유출"))
        if cold_in > 0:
            lines.append("  🧊 콜드월렛 유입: $" + str(round(cold_in/1000)) + "K")
        lines.append("  건수: 유입 " + str(data.get('in_count', 0)) + "건 / 유출 " + str(data.get('out_count', 0)) + "건")

    entities = deep_result.get('top_entities', [])
    non_ex = [e for e in entities if not e.get('is_exchange')][:5]
    if non_ex:
        lines.append("")
        lines.append("👥 <b>주요 비거래소 엔티티</b>")
        for e in non_ex:
            net = e['net_7d']
            tag = "💎" if _is_entity_smart(e) else "🐋"
            dir_txt = "순매수" if net > 0 else "순매도"
            lines.append("  " + tag + " " + e['name'][:15] + " | $" + str(round(abs(net)/1000)) + "K " + dir_txt)

    return "\n".join(lines)


def _is_entity_smart(e):
    typ = (e.get('type', '') or '').lower()
    name = (e.get('name', '') or '').lower()
    return typ in ('fund', 'vc', 'investment', 'hedge_fund', 'market_maker') or any(k in name for k in ['capital', 'ventures', 'wintermute', 'jump', 'paradigm', 'a16z'])


def fmt_compare(results):
    """멀티 코인 온체인 비교표 — /비교 RAVE MYX COAI"""
    lines = [
        "📊 <b>온체인 비교</b>",
        "━━━━━━━━━━━━",
        "",
    ]

    header = "코인     | 아캄 | 홀더% | SM%  | 72h순    | 상태"
    lines.append("<code>" + header + "</code>")
    lines.append("<code>" + "─" * len(header) + "</code>")

    for r in results:
        sym = r['symbol'].ljust(8)
        score = str(r.get('arkham_score', 0)).rjust(4)
        top10 = str(r.get('top10', '-')).rjust(5)
        sm = str(r.get('sm_pct', 0)).rjust(4)
        net72 = r.get('net_72h', 0)
        net_txt = ("+" if net72 > 0 else "") + str(round(net72/1000)) + "K"
        net_txt = net_txt.rjust(8)
        status_parts = []
        if r.get('whale_acc'):
            status_parts.append("🐋")
        if r.get('sm_buy'):
            status_parts.append("💎")
        if r.get('dump'):
            status_parts.append("🚨")
        if not status_parts:
            status_parts.append("—")
        status = "".join(status_parts)
        lines.append("<code>" + sym + " | " + score + " | " + top10 + " | " + sm + " | " + net_txt + " | " + status + "</code>")

    return "\n".join(lines)


def fmt_entity(symbol, entity_data, whale_holdings):
    """세력 크로스체크 포맷 — /세력 RAVE"""
    lines = [
        "🏦 <b>[" + symbol + "] 세력 크로스체크</b>",
        "━━━━━━━━━━━━",
    ]

    if not whale_holdings:
        lines.append("데이터 없음 (Arkham 엔티티 정보 부족)")
        return "\n".join(lines)

    for wh in whale_holdings[:8]:
        name = wh['name']
        pct = wh.get('pct', 0)
        typ = wh.get('type', '')
        is_smart = wh.get('is_smart', False)
        tag = "💎" if is_smart else "🐋"
        typ_txt = " [" + typ + "]" if typ else ""

        lines.append("")
        lines.append(tag + " <b>" + name + "</b>" + typ_txt + " (" + str(pct) + "%)")

        portfolio = wh.get('portfolio', [])
        if portfolio:
            lines.append("  📦 포트폴리오:")
            for h in portfolio[:5]:
                lines.append("    · " + h.get('symbol', '?') + " $" + str(round(h.get('usd', 0)/1000)) + "K")
        else:
            lines.append("  📦 포트폴리오 조회 불가")

    return "\n".join(lines)


def fmt_mcap_ranking(results):
    """시총 순위 + 온체인 활동 비율 — /시총"""
    lines = [
        "📊 <b>레퍼런스 코인 시총 순위</b>",
        "━━━━━━━━━━━━",
        "",
    ]

    header = "코인     | 시총       | 아캄 | 72h순     | 활동비"
    lines.append("<code>" + header + "</code>")
    lines.append("<code>" + "─" * len(header) + "</code>")

    for r in sorted(results, key=lambda x: x.get('mcap', 0), reverse=True):
        sym = r['symbol'].ljust(8)
        mcap = r.get('mcap', 0)
        mcap_txt = ("$" + str(round(mcap/1e6)) + "M").rjust(10) if mcap > 0 else "N/A".rjust(10)
        score = str(r.get('arkham_score', 0)).rjust(4)
        net72 = r.get('net_72h', 0)
        net_txt = ("+" if net72 > 0 else "") + str(round(net72/1000)) + "K"
        net_txt = net_txt.rjust(9)
        ratio = round(abs(net72) / mcap * 100, 2) if mcap > 0 and net72 != 0 else 0
        ratio_txt = (str(ratio) + "%").rjust(5)
        lines.append("<code>" + sym + " | " + mcap_txt + " | " + score + " | " + net_txt + " | " + ratio_txt + "</code>")

    lines.append("")
    lines.append("💡 활동비 = |72h 순흐름| / 시총 × 100")
    return "\n".join(lines)


def send_scan_summary(bottom, trigger, pumping, exhausted=None, crashing=None):
    # 폭락 경고 (맨 먼저 — 긴급도 높음)
    if crashing:
        crash_order = {'crash_panic': 0, 'crash_bleed': 1, 'crash_watch': 2}
        crashing_sorted = sorted(crashing, key=lambda x: crash_order.get(x.get('crash_phase', 'crash_watch'), 2))
        msg = "📉 <b>폭락 감지 (" + str(len(crashing_sorted)) + "개)</b>\n\n"
        for r in crashing_sorted:
            msg += fmt_crash(r) + "\n\n"
            if len(msg) > 3500:
                send_message(msg.strip())
                msg = "📉 <b>폭락 감지 (계속)</b>\n\n"
        if msg.strip():
            send_message(msg.strip())

    # 방아쇠
    if trigger:
        msg = "🟡 <b>방아쇠 감지 - 곧 쏠 수 있음</b>\n\n"
        for r in trigger[:10]:
            msg += fmt_trigger(r) + "\n\n"
            if len(msg) > 3500:
                send_message(msg.strip())
                msg = "🟡 <b>방아쇠 감지 (계속)</b>\n\n"
        if msg.strip():
            send_message(msg.strip())

    # 펌핑 중
    if pumping:
        for r in pumping:
            phase_map = {'pump_early': '🟢 펌핑 초기', 'pump_mid': '🟠 펌핑 중기', 'pump_late': '🔴 펌핑 후기'}
            s = r['signals']
            t = r.get('targets')

            funding = s.get('funding_rate', 0) or 0
            oi_change = s.get('oi_change')
            long_ratio = s.get('long_ratio')
            vol_spike = s.get('volume_spike', 0) or 0
            vol_trend = s.get('volume_trend')
            move_x = s.get('move_from_low', 1) or 1
            ath_dd = s.get('ath_drawdown', 0)

            meta = _meta_tag(r)
            lines = [
                phase_map.get(r['phase'], '') + " <b>[" + r['symbol'] + "]</b>" + ("  " + meta if meta else ""),
                "━━━━━━━━━━━━━━━━",
                "",
                "💰 현재가: <b>$" + str(s.get('current_price', 'N/A')) + "</b>  |  고점: $" + str(round(s.get('recent_high_30d', 0), 4) if s.get('recent_high_30d') else 'N/A'),
                "📈 24h: " + str(s.get('price_change_24h', 'N/A')) + "% | 7d: " + str(s.get('price_change_7d', 'N/A')) + "% | 30d: " + str(s.get('price_change_30d', 'N/A')) + "%",
                "📊 7일 저점 대비: <b>" + str(move_x) + "배</b> | ATH 대비: -" + str(ath_dd) + "%",
                "",
                "⚡ <b>모멘텀</b>",
                "  펀딩: " + str(round(funding, 4)) + " (" + ("🔥과열" if funding >= 0.002 else "⚠️상승" if funding >= 0.0005 else "✅정상") + ")",
            ]

            if oi_change is not None:
                oi_dir = "📈증가" if oi_change > 0.03 else "📉감소" if oi_change < -0.03 else "➡️유지"
                lines.append("  OI: " + ("+" if oi_change >= 0 else "") + str(round(oi_change * 100, 1)) + "% " + oi_dir)

            if long_ratio is not None:
                lr_pct = round(long_ratio * 100, 1)
                lr_status = "🔥롱과밀" if lr_pct > 55 else "⚠️롱우세" if lr_pct > 50 else "✅숏우세"
                lines.append("  롱비율: " + str(lr_pct) + "% " + lr_status)

            lines.append("  거래량: " + str(vol_spike) + "배 스파이크" + (" | 추세: " + str(vol_trend) + "배" if vol_trend else ""))

            # CVD/Taker
            cvd_dir = s.get('cvd_direction')
            taker = s.get('taker_ratio')
            if cvd_dir or taker:
                lines.append("  CVD: " + str(cvd_dir or '?') + " | Taker: " + str(taker or '?'))

            # 온체인 요약
            onchain_items = []
            if s.get('whale_accumulating'):
                onchain_items.append("🐋매집중")
            if s.get('whale_distributing'):
                onchain_items.append("⚡분배중")
            if s.get('dump_warning'):
                onchain_items.append("🚨거래소입금")
            top10 = s.get('top10_concentration')
            if top10:
                onchain_items.append("홀더집중:" + str(top10) + "%")
            if onchain_items:
                lines.append("")
                lines.append("⛓️ " + " | ".join(onchain_items))

            # 끝물 경고
            if r.get('exhaust_score', 0) >= EXHAUST_WARNING_THRESHOLD:
                lines.append("")
                lines.append("⚠️ 끝물점수: " + str(r['exhaust_score']) + "점")
                if r.get('exhaust_signals'):
                    lines.append("  " + " | ".join(r['exhaust_signals'][:3]))

            # TP/SL
            lines.append(fmt_targets(t))

            send_message("\n".join(lines))

    # 끝물 경고
    if exhausted:
        msg = "🔴 <b>끝물 경고 - 익절 타이밍</b>\n\n"
        for r in exhausted:
            s = r['signals']
            meta = _meta_tag(r)
            msg += (
                "🔴 <b>[" + r['symbol'] + "]</b> 끝물점수: " + str(r['exhaust_score']) + "점" + ("  " + meta if meta else "") + "\n"
                "현재가: $" + str(s.get('current_price', 'N/A')) + "\n"
                "24h: " + str(s.get('price_change_24h', 'N/A')) + "% | "
                "7d: " + str(s.get('price_change_7d', 'N/A')) + "% | "
                "30d: " + str(s.get('price_change_30d', 'N/A')) + "%\n"
                "펀딩: " + str(round(s.get('funding_rate', 0) or 0, 4)) + " | "
                "롱: " + str(round((s.get('long_ratio', 0.5) or 0.5) * 100, 1)) + "%\n"
            )
            if r.get('exhaust_signals'):
                msg += "⚠️ " + " | ".join(r['exhaust_signals']) + "\n"
            msg += "\n"
        send_message(msg.strip())

    # 바닥
    if bottom:
        msg = "🔵 <b>바닥 확인 코인 (" + str(len(bottom)) + "개)</b>\n\n"
        for r in bottom:
            msg += fmt_coin(r, "🔵") + "\n\n"
            if len(msg) > 3500:
                send_message(msg.strip())
                msg = "🔵 <b>바닥 확인 코인 (계속)</b>\n\n"
        if msg.strip():
            send_message(msg.strip())

    if not trigger and not pumping and not bottom and not exhausted:
        send_message("✅ 스캔 완료. 특이사항 없음.")

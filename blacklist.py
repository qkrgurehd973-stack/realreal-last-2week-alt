"""
blacklist.py — 코인 블랙리스트 / 화이트리스트 관리
=====================================================
블랙리스트: 스캔 목록에서 완전 제외
화이트리스트: filter.py 필터 통과 여부 무관하게 강제 포함

저장: blacklist.json
명령어: /제거 COIN, /추가 COIN, /목록
"""
import json
import os
import threading

_FILE = os.path.join(os.path.dirname(__file__), 'blacklist.json')
_lock = threading.Lock()

_data = {
    'blacklist': [],   # 완전 제외 코인 (대문자)
    'whitelist': [],   # 강제 포함 코인 (대문자)
    'sector_override': {},  # {COIN: 'sector'} 섹터 수동 오버라이드
}


def _load():
    global _data
    try:
        if os.path.exists(_FILE):
            with open(_FILE, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
                _data['blacklist']       = [s.upper() for s in loaded.get('blacklist', [])]
                _data['whitelist']       = [s.upper() for s in loaded.get('whitelist', [])]
                _data['sector_override'] = {k.upper(): v for k, v in loaded.get('sector_override', {}).items()}
    except Exception as e:
        print('[blacklist] load error:', e)


def _save():
    try:
        with open(_FILE, 'w', encoding='utf-8') as f:
            json.dump(_data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print('[blacklist] save error:', e)


_load()


# ── 블랙리스트 ───────────────────────────────────────────
def blacklist_add(symbol: str) -> str:
    sym = symbol.upper().strip()
    with _lock:
        if sym in _data['blacklist']:
            return f'{sym} 이미 블랙리스트에 있음'
        _data['blacklist'].append(sym)
        # 화이트리스트에서 제거 (충돌 방지)
        if sym in _data['whitelist']:
            _data['whitelist'].remove(sym)
        _save()
    return f'🚫 {sym} 블랙리스트 추가 (스캔 완전 제외)'


def blacklist_remove(symbol: str) -> str:
    sym = symbol.upper().strip()
    with _lock:
        if sym not in _data['blacklist']:
            return f'{sym} 블랙리스트에 없음'
        _data['blacklist'].remove(sym)
        _save()
    return f'✅ {sym} 블랙리스트 해제'


def is_blacklisted(symbol: str) -> bool:
    return symbol.upper() in _data['blacklist']


# ── 화이트리스트 ─────────────────────────────────────────
def whitelist_add(symbol: str) -> str:
    sym = symbol.upper().strip()
    with _lock:
        if sym in _data['whitelist']:
            return f'{sym} 이미 화이트리스트에 있음'
        _data['whitelist'].append(sym)
        # 블랙리스트에서 제거 (충돌 방지)
        if sym in _data['blacklist']:
            _data['blacklist'].remove(sym)
        _save()
    return f'✅ {sym} 화이트리스트 추가 (필터 무시하고 강제 포함)'


def whitelist_remove(symbol: str) -> str:
    sym = symbol.upper().strip()
    with _lock:
        if sym not in _data['whitelist']:
            return f'{sym} 화이트리스트에 없음'
        _data['whitelist'].remove(sym)
        _save()
    return f'🔕 {sym} 화이트리스트 해제'


def get_whitelist() -> list:
    with _lock:
        return list(_data['whitelist'])


# ── 섹터 오버라이드 ───────────────────────────────────────
def sector_override_set(symbol: str, sector: str) -> str:
    sym = symbol.upper().strip()
    with _lock:
        _data['sector_override'][sym] = sector
        _save()
    return f'🏷️ {sym} 섹터 → {sector} 수동 설정'


def get_sector_override(symbol: str):
    return _data['sector_override'].get(symbol.upper())


# ── 전체 목록 ────────────────────────────────────────────
def get_list() -> dict:
    with _lock:
        return {
            'blacklist':       list(_data['blacklist']),
            'whitelist':       list(_data['whitelist']),
            'sector_override': dict(_data['sector_override']),
        }


def format_list() -> str:
    d = get_list()
    lines = ['📋 <b>코인 관리 목록</b>\n']
    bl = d['blacklist']
    wl = d['whitelist']
    so = d['sector_override']
    lines.append('🚫 블랙리스트 (' + str(len(bl)) + '개): ' + (', '.join(bl) if bl else '없음'))
    lines.append('✅ 화이트리스트 (' + str(len(wl)) + '개): ' + (', '.join(wl) if wl else '없음'))
    if so:
        lines.append('🏷️ 섹터 오버라이드: ' + ', '.join(f'{k}→{v}' for k, v in so.items()))
    lines.append('\n명령어: /제거 코인 | /추가 코인 | /섹터 코인 섹터명')
    return '\n'.join(lines)

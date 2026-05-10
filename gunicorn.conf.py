import threading

workers = 1
timeout = 120
loglevel = "info"

_bg_started = False
_bg_lock = threading.Lock()

def post_fork(server, worker):
    """워커 프로세스에서만 백그라운드 스레드 시작"""
    global _bg_started
    with _bg_lock:
        if _bg_started:
            return
        _bg_started = True

    def _start():
        try:
            from main import (
                scanner_loop, watchlist_loop, command_loop,
                price_alert_loop, load_portfolio
            )
            load_portfolio()
            threading.Thread(target=watchlist_loop, daemon=True).start()
            threading.Thread(target=command_loop, daemon=True).start()
            threading.Thread(target=price_alert_loop, daemon=True).start()
            threading.Thread(target=scanner_loop, daemon=True).start()
            server.log.info("[gunicorn] 백그라운드 스레드 시작 완료")
        except Exception as e:
            server.log.error("[gunicorn] 백그라운드 스레드 오류: " + str(e))

    threading.Thread(target=_start, daemon=True).start()

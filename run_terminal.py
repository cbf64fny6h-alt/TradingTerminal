"""Start the local-only CryptET/BingX terminal.

Режим разработки. Обычный пользователь запускает собранное приложение
`CryptET Trader.app`: там нативная оболочка сама поднимает backend и передаёт
токен сессии через stdin.

Здесь backend поднимается «голым», поэтому браузеру через строку запроса
передаётся отдельный одноразовый bootstrap nonce. Он обменивается на cookie с
токеном сессии. Без этой защиты любой процесс на машине мог бы обратиться к
локальному API и отправить биржевую заявку.
"""

from __future__ import annotations

import secrets
import threading
import webbrowser

import uvicorn

from trading_app.api import BOOTSTRAP_QUERY_PARAMETER, create_app


HOST = "127.0.0.1"
PORT = 8765
# Пауза перед открытием браузера: uvicorn должен успеть занять сокет.
BROWSER_DELAY_SECONDS = 1.0


def main() -> None:
    # 64 hex-символа — столько же энтропии, сколько выдаёт нативная оболочка.
    session_token = secrets.token_hex(32)
    bootstrap_token = secrets.token_hex(32)
    application = create_app(
        session_token=session_token,
        bootstrap_token=bootstrap_token,
    )

    # В URL уходит только одноразовый nonce: middleware атомарно гасит его,
    # выдаёт токен сессии в httpOnly-cookie и убирает параметр redirect-ом.
    entry_url = (
        f"http://{HOST}:{PORT}/?"
        f"{BOOTSTRAP_QUERY_PARAMETER}={bootstrap_token}"
    )

    print("CryptET Terminal (режим разработки)")
    print(f"Откройте: {entry_url}")
    print(
        "После открытия одноразовый nonce исчезнет из адресной строки, "
        "а сессия останется в httpOnly-cookie."
    )

    threading.Timer(
        BROWSER_DELAY_SECONDS, lambda: webbrowser.open(entry_url)
    ).start()

    uvicorn.run(
        application,
        host=HOST,
        port=PORT,
        log_level="info",
        access_log=True,
    )


if __name__ == "__main__":
    main()

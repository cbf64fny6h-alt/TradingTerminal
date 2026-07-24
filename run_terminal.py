"""Start the local-only CryptET/BingX terminal.

Режим разработки. Обычный пользователь запускает собранное приложение
`CryptET Trader.app`: там нативная оболочка сама поднимает backend и передаёт
токен сессии через stdin.

Здесь backend поднимается «голым», поэтому токен сессии генерируется прямо тут
и передаётся браузеру один раз через строку запроса. Без него любой процесс на
машине мог бы обратиться к локальному API и отправить биржевую заявку.
"""

from __future__ import annotations

import secrets
import threading
import webbrowser

import uvicorn

from trading_app.api import SESSION_QUERY_PARAMETER, create_app


HOST = "127.0.0.1"
PORT = 8765
# Пауза перед открытием браузера: uvicorn должен успеть занять сокет.
BROWSER_DELAY_SECONDS = 1.0


def main() -> None:
    # 64 hex-символа — столько же энтропии, сколько выдаёт нативная оболочка.
    session_token = secrets.token_hex(32)
    application = create_app(session_token=session_token)

    # Токен уходит в URL ровно один раз: middleware обменивает его на
    # httpOnly-cookie и делает redirect на адрес без параметра.
    entry_url = (
        f"http://{HOST}:{PORT}/?{SESSION_QUERY_PARAMETER}={session_token}"
    )

    print("CryptET Terminal (режим разработки)")
    print(f"Откройте: {entry_url}")
    print("После открытия токен переедет в cookie и исчезнет из адресной строки.")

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

#!/bin/zsh

set -euo pipefail
unsetopt BG_NICE

SCRIPT_DIR="${0:A:h}"
cd "$SCRIPT_DIR"

if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Нужен Python 3.11 или новее. Установите его и запустите файл снова."
  read -r "REPLY?Нажмите Enter, чтобы закрыть окно..."
  exit 1
fi

if [[ ! -x .venv/bin/python ]]; then
  echo "Первый запуск: создаю локальное окружение..."
  python3 -m venv .venv
fi

if ! .venv/bin/python -c 'import fastapi, uvicorn' 2>/dev/null; then
  echo "Устанавливаю зависимости терминала..."
  .venv/bin/python -m pip install -r requirements.txt
fi

(
  for _ in {1..60}; do
    if curl -fsS http://127.0.0.1:8765/api/status >/dev/null 2>&1; then
      open http://127.0.0.1:8765
      exit 0
    fi
    sleep 0.25
  done
) &

echo "CryptET Trader запускается. Для остановки нажмите Ctrl+C."
exec .venv/bin/python run_terminal.py

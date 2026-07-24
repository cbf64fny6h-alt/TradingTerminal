"""Start the local-only CryptET/BingX terminal."""

from __future__ import annotations

import uvicorn

from trading_app.api import create_app


if __name__ == "__main__":
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=8765,
        log_level="info",
        access_log=True,
    )

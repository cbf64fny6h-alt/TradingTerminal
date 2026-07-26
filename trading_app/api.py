"""Local-only FastAPI surface for the CryptET/BingX terminal."""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .charts import BingXChartClient, ChartDataError
from .config import ConfigError
from .credentials import CredentialStoreError
from .models import AppConfig, TradingModelError
from .market_stream import BingXMarketStream, sse_market_events
from .paths import audit_path, config_path
from .profile import ProfileStoreError
from .schemas import (
    CancelOrderInput,
    ClosePositionInput,
    ConfirmationInput,
    CopyArmInput,
    CredentialsInput,
    CryptETCredentialsInput,
    FuturesOrderInput,
    ForceCloseSignalInput,
    KillSwitchInput,
    PositionProtectionInput,
    ProfileInput,
    SpotOrderInput,
    TerminalConfig,
    UIPreferencesInput,
)
from .service import TerminalService, TerminalServiceError, create_default_service
from .ui_preferences import UIPreferencesStoreError


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}
STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
SESSION_COOKIE = "cryptet_terminal_session"
# Одноразовый секрет начальной выдачи сессии (см. middleware ниже).
BOOTSTRAP_QUERY_PARAMETER = "bootstrap"
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "manifest-src 'self'",
        "media-src 'none'",
        "frame-src 'none'",
        "child-src 'none'",
        "worker-src 'none'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    )
)


def _apply_security_headers(response, *, api_response: bool):
    response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
    response.headers["Permissions-Policy"] = (
        "camera=(), geolocation=(), microphone=(), payment=(), usb=()"
    )
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if api_response:
        response.headers["Cache-Control"] = "no-store"
    return response


def create_app(
    service: TerminalService | None = None,
    *,
    session_token: str | None = None,
    bootstrap_token: str | None = None,
    market_stream: BingXMarketStream | None = None,
    chart_data_client: BingXChartClient | None = None,
) -> FastAPI:
    if session_token is not None:
        session_token = session_token.strip()
        if len(session_token) < 32 or any(
            character in session_token for character in "\r\n\x00"
        ):
            raise ValueError("Некорректный токен сессии приложения")
    if bootstrap_token is not None:
        bootstrap_token = bootstrap_token.strip()
        if len(bootstrap_token) < 32 or any(
            character in bootstrap_token for character in "\r\n\x00"
        ):
            raise ValueError("Некорректный bootstrap-токен приложения")
        if session_token is None:
            raise ValueError(
                "Bootstrap-токен требует токен сессии приложения"
            )
        if hmac.compare_digest(bootstrap_token, session_token):
            raise ValueError(
                "Bootstrap-токен должен отличаться от токена сессии"
            )
    bootstrap_lock = Lock()
    bootstrap_available = bootstrap_token is not None

    def consume_bootstrap_token(candidate: str) -> bool:
        """Atomically validate and invalidate the browser bootstrap nonce."""

        nonlocal bootstrap_available
        if bootstrap_token is None or not candidate:
            return False
        with bootstrap_lock:
            if not bootstrap_available:
                return False
            if not hmac.compare_digest(candidate, bootstrap_token):
                return False
            bootstrap_available = False
            return True

    terminal = service or create_default_service(config_path(), audit_path())
    live_market = market_stream or BingXMarketStream()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        terminal.start()
        try:
            yield
        finally:
            try:
                await live_market.close()
            finally:
                terminal.stop()

    application = FastAPI(
        title="CryptET Local Terminal",
        version="0.9.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.terminal = terminal

    @application.middleware("http")
    async def local_only(request: Request, call_next):
        api_response = request.url.path.startswith("/api/")

        def reject(detail: str):
            return _apply_security_headers(
                JSONResponse({"detail": detail}, 403), api_response=api_response
            )

        header_token = request.headers.get("x-terminal-session", "")
        cookie_token = request.cookies.get(SESSION_COOKIE, "")
        query_token = request.query_params.get(BOOTSTRAP_QUERY_PARAMETER, "")
        header_authenticated = bool(
            session_token
            and header_token
            and hmac.compare_digest(header_token, session_token)
        )
        cookie_authenticated = bool(
            session_token
            and cookie_token
            and hmac.compare_digest(cookie_token, session_token)
        )

        host = (request.url.hostname or "").lower()
        header_value = request.headers.get("host", "")
        header_host = (urlsplit(f"//{header_value}").hostname or "").lower()
        if host not in LOCAL_HOSTS or header_host not in LOCAL_HOSTS:
            return reject("Терминал доступен только локально")

        # Браузер режима разработки получает отдельный одноразовый nonce, а не
        # bearer-токен сессии. Обмен атомарно гасит nonce и выдаёт bearer только
        # в httpOnly-cookie. Повтор, API-запрос или иной HTTP-метод отклоняется.
        if query_token:
            if (
                request.method != "GET"
                or api_response
                or not consume_bootstrap_token(query_token)
            ):
                return reject("Bootstrap-сессия приложения недействительна")
            clean_url = request.url.remove_query_params(
                BOOTSTRAP_QUERY_PARAMETER
            )
            redirect = RedirectResponse(str(clean_url), status_code=303)
            redirect.set_cookie(
                key=SESSION_COOKIE,
                value=session_token,
                httponly=True,
                secure=False,
                samesite="strict",
                path="/",
            )
            redirect.headers["Cache-Control"] = "no-store"
            return _apply_security_headers(redirect, api_response=False)

        if session_token is not None and not (
            header_authenticated or cookie_authenticated
        ):
            return reject("Сессия приложения недействительна")

        if request.method in STATE_CHANGING_METHODS and api_response:
            if request.headers.get("x-terminal-request") != "1":
                return reject("Запрос отклонён защитой терминала")
            origin = request.headers.get("origin")
            if origin:
                origin_host = (urlsplit(origin).hostname or "").lower()
                if origin_host not in LOCAL_HOSTS:
                    return reject("Недопустимый источник запроса")

        response = await call_next(request)
        if session_token is not None and header_authenticated:
            response.set_cookie(
                key=SESSION_COOKIE,
                value=session_token,
                httponly=True,
                secure=False,
                samesite="strict",
                path="/",
            )
            response.headers["Cache-Control"] = "no-store"
        return _apply_security_headers(response, api_response=api_response)

    @application.exception_handler(RequestValidationError)
    async def validation_error(_: Request, __: RequestValidationError):
        # Do not echo Pydantic's ``input`` field: it can contain an API secret.
        return JSONResponse({"detail": "Некорректные параметры запроса"}, 422)

    @application.exception_handler(TerminalServiceError)
    async def service_error(_: Request, error: TerminalServiceError):
        return JSONResponse({"detail": str(error)}, 400)

    @application.exception_handler(ConfigError)
    async def config_error(_: Request, error: ConfigError):
        return JSONResponse({"detail": str(error)}, 400)

    @application.exception_handler(CredentialStoreError)
    async def credential_error(_: Request, error: CredentialStoreError):
        return JSONResponse({"detail": str(error)}, 400)

    @application.exception_handler(TradingModelError)
    async def model_error(_: Request, error: TradingModelError):
        return JSONResponse({"detail": str(error)}, 400)

    @application.exception_handler(ProfileStoreError)
    async def profile_error(_: Request, error: ProfileStoreError):
        return JSONResponse({"detail": str(error)}, 400)

    @application.exception_handler(UIPreferencesStoreError)
    async def ui_preferences_error(
        _: Request, error: UIPreferencesStoreError
    ):
        return JSONResponse({"detail": str(error)}, 400)

    chart_client = chart_data_client or BingXChartClient(testnet=False)

    @application.get("/api/status")
    async def get_status():
        return await run_in_threadpool(terminal.status)

    @application.get("/api/config")
    async def get_config():
        config = await run_in_threadpool(terminal.get_config)
        return config.to_dict()

    @application.put("/api/config")
    async def put_config(payload: TerminalConfig):
        config = AppConfig.from_dict(payload.model_dump(mode="json"))
        saved = await run_in_threadpool(terminal.update_config, config)
        return saved.to_dict()

    @application.get("/api/ui/preferences")
    async def get_ui_preferences():
        return await run_in_threadpool(terminal.get_ui_preferences)

    @application.put("/api/ui/preferences")
    async def put_ui_preferences(payload: UIPreferencesInput):
        return await run_in_threadpool(
            terminal.update_ui_preferences,
            payload.model_dump(mode="json"),
        )

    @application.get("/api/profile")
    async def get_profile():
        return await run_in_threadpool(terminal.get_profile)

    @application.put("/api/profile")
    async def put_profile(payload: ProfileInput):
        return await run_in_threadpool(
            terminal.update_profile,
            first_name=payload.first_name,
            last_name=payload.last_name,
            avatar_data_url=payload.avatar_data_url,
            remove_avatar=payload.remove_avatar,
        )

    @application.get("/api/profile/avatar")
    async def get_profile_avatar():
        avatar = await run_in_threadpool(terminal.profile_avatar)
        if avatar is None:
            raise HTTPException(status_code=404, detail="Аватар не установлен")
        data, mime_type = avatar
        return Response(content=data, media_type=mime_type)

    @application.put("/api/credentials")
    async def put_credentials(payload: CredentialsInput):
        await run_in_threadpool(
            terminal.save_bingx_credentials, payload.api_key, payload.api_secret
        )
        return {"configured": True}

    @application.delete("/api/credentials")
    async def delete_credentials():
        await run_in_threadpool(terminal.delete_bingx_credentials)
        return {"configured": False}

    @application.post("/api/credentials/validate")
    async def validate_credentials():
        return await run_in_threadpool(terminal.validate_bingx_credentials)

    @application.put("/api/cryptet/credentials")
    async def put_cryptet_credentials(payload: CryptETCredentialsInput):
        await run_in_threadpool(
            terminal.save_cryptet_credentials, payload.login, payload.password
        )
        return {"configured": True}

    @application.delete("/api/cryptet/credentials")
    async def delete_cryptet_credentials():
        await run_in_threadpool(terminal.delete_cryptet_credentials)
        return {"configured": False}

    @application.post("/api/cryptet/credentials/validate")
    async def validate_cryptet_credentials():
        return await run_in_threadpool(terminal.validate_cryptet_credentials)

    @application.get("/api/signals")
    async def get_signals(limit: int = 100):
        return {"items": await run_in_threadpool(terminal.signals, limit)}

    @application.get("/api/positions")
    async def get_positions():
        return {"items": await run_in_threadpool(terminal.positions)}

    @application.get("/api/orders")
    async def get_orders():
        return {"items": await run_in_threadpool(terminal.orders)}

    @application.get("/api/balances")
    async def get_balances():
        return {"items": await run_in_threadpool(terminal.balances)}

    @application.get("/api/account/summary")
    async def get_account_summary():
        return await run_in_threadpool(terminal.account_summary)

    @application.get("/api/events")
    async def get_events(limit: int = 200):
        return {"items": await run_in_threadpool(terminal.events, limit)}

    @application.get("/api/trades/history")
    async def get_trade_history(symbol: str, limit: int = 500):
        return {
            "items": await run_in_threadpool(
                terminal.trade_history, symbol, limit
            )
        }

    @application.get("/api/market/candles")
    async def market_candles(
        symbol: str,
        interval: str = "15m",
        market: str = "futures",
        limit: int = 180,
    ):
        try:
            return await run_in_threadpool(
                chart_client.candle_payload,
                symbol,
                interval,
                market=market,
                limit=limit,
                include_indicators=True,
            )
        except (ChartDataError, ValueError) as error:
            raise TerminalServiceError(str(error)) from None

    @application.get("/api/market/symbols")
    async def market_symbols(market: str = "futures"):
        try:
            symbols = await run_in_threadpool(
                chart_client.list_symbols, market=market
            )
        except (ChartDataError, ValueError) as error:
            raise TerminalServiceError(str(error)) from None
        return {"items": [item.to_api_dict() for item in symbols]}

    @application.get("/api/market/depth")
    async def market_depth(
        symbol: str,
        market: str = "futures",
        limit: int = 20,
    ):
        try:
            snapshot = await run_in_threadpool(
                chart_client.order_book,
                symbol,
                market=market,
                limit=limit,
            )
        except (ChartDataError, ValueError) as error:
            raise TerminalServiceError(str(error)) from None
        return snapshot.to_api_dict()

    @application.get("/api/market/funding")
    async def market_funding(symbol: str):
        try:
            snapshot = await run_in_threadpool(chart_client.funding, symbol)
        except (ChartDataError, ValueError) as error:
            raise TerminalServiceError(str(error)) from None
        return snapshot.to_api_dict()

    @application.get("/api/trading/costs")
    async def trading_costs(symbol: str, market: str = "futures"):
        costs = await run_in_threadpool(
            terminal.trading_costs, symbol, market
        )
        if costs.get("maker_rate") is not None and costs.get("taker_rate") is not None:
            return costs
        try:
            symbols = await run_in_threadpool(
                chart_client.list_symbols, market=market
            )
        except (ChartDataError, ValueError):
            return costs
        compact = symbol.replace("/", "").replace("_", "").replace("-", "").upper()
        matches = [item for item in symbols if item.compact == compact]
        if len(matches) == 1:
            item = matches[0]
            if (
                item.maker_fee_rate is not None
                and item.taker_fee_rate is not None
            ):
                return {
                    **costs,
                    "maker_rate": format(item.maker_fee_rate, "f"),
                    "taker_rate": format(item.taker_fee_rate, "f"),
                    "source": "bingx-contract-default",
                    "account_specific": False,
                }
        return costs

    @application.get("/api/market/stream")
    async def market_stream_events(
        symbol: str,
        interval: str = "15m",
        market: str = "futures",
    ):
        try:
            subscription = live_market.subscription(
                symbol, interval, market=market
            )
        except ValueError as error:
            raise TerminalServiceError(str(error)) from None
        return StreamingResponse(
            sse_market_events(live_market, subscription),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    @application.get("/api/copy/arms")
    async def copy_arms():
        return {"items": await run_in_threadpool(terminal.copy_arms)}

    @application.post("/api/copy/arms")
    async def set_copy_arm(payload: CopyArmInput):
        arm = await run_in_threadpool(
            terminal.set_copy_arm, payload.symbol, payload.enabled
        )
        return {"ok": True, "arm": arm}

    @application.get("/api/copy/history")
    async def copy_history(symbol: str, limit: int = 100):
        return {
            "items": await run_in_threadpool(
                terminal.copy_history, symbol, limit
            )
        }

    @application.get("/api/copy/activity")
    async def copy_activity(limit: int = 100):
        activity = await run_in_threadpool(terminal.copy_activity, limit)
        return {
            "server_time": terminal.status().get("server_time"),
            **activity,
        }

    @application.get("/api/copy/signal-cards")
    async def copy_signal_cards(limit: int = 100):
        status = terminal.status()
        return {
            "server_time": status.get("server_time"),
            "items": await run_in_threadpool(terminal.copy_signal_cards, limit),
        }

    @application.post("/api/copy/signals/force-close")
    async def force_close_signal(payload: ForceCloseSignalInput):
        signal = await run_in_threadpool(
            terminal.force_close_signal,
            payload.source_id,
            payload.confirmation,
        )
        return {"ok": True, "signal": signal, "action": signal}

    @application.post("/api/poll")
    async def poll_now():
        await run_in_threadpool(terminal.poll_once)
        return {"ok": True}

    @application.post("/api/automation/start")
    async def automation_start(payload: ConfirmationInput):
        await run_in_threadpool(terminal.start_automation, payload.confirmation)
        return {"ok": True}

    @application.post("/api/automation/stop")
    async def automation_stop():
        await run_in_threadpool(terminal.stop_automation)
        return {"ok": True}

    @application.post("/api/kill-switch")
    async def kill_switch(payload: KillSwitchInput):
        result = await run_in_threadpool(
            terminal.kill_switch,
            cancel_orders=payload.cancel_orders,
            close_positions=payload.close_positions,
            confirmation=payload.confirmation,
        )
        return {"ok": True, **result}

    @application.post("/api/spot/order")
    async def spot_order(payload: SpotOrderInput):
        result = await run_in_threadpool(
            terminal.place_spot_order,
            symbol=payload.symbol,
            side=payload.side,
            order_type=payload.order_type,
            qty=payload.qty,
            quote_order_qty=payload.quote_order_qty,
            price=payload.price,
            confirmation=payload.confirmation,
        )
        return {"ok": True, "order": result}

    @application.post("/api/futures/order")
    async def futures_order(payload: FuturesOrderInput):
        result = await run_in_threadpool(
            terminal.place_futures_order,
            symbol=payload.symbol,
            side=payload.side,
            order_type=payload.order_type,
            margin_usdt=payload.margin_usdt,
            leverage=payload.leverage,
            margin_mode=payload.margin_mode,
            price=payload.price,
            stop_loss=payload.stop_loss,
            take_profit=payload.take_profit,
            confirmation=payload.confirmation,
        )
        return {"ok": True, "order": result}

    @application.post("/api/orders/{order_id}/cancel")
    async def cancel_order(order_id: str, payload: CancelOrderInput):
        result = await run_in_threadpool(
            terminal.cancel_order,
            order_id,
            symbol=payload.symbol,
            market=payload.market,
            confirmation=payload.confirmation,
        )
        return {"ok": True, "action": result}

    @application.post("/api/positions/{position_id}/close")
    async def close_position(position_id: str, payload: ClosePositionInput):
        result = await run_in_threadpool(
            terminal.close_position,
            position_id,
            symbol=payload.symbol,
            confirmation=payload.confirmation,
        )
        return {"ok": True, "action": result}

    @application.patch("/api/positions/{position_id}/protection")
    async def update_position_protection(
        position_id: str, payload: PositionProtectionInput
    ):
        result = await run_in_threadpool(
            terminal.update_position_protection,
            position_id,
            symbol=payload.symbol,
            stop_loss=payload.stop_loss,
            take_profit=payload.take_profit,
            confirmation=payload.confirmation,
        )
        return {"ok": True, "action": result}

    web_directory = Path(__file__).resolve().parent.parent / "web"
    application.mount("/", StaticFiles(directory=web_directory, html=True), name="web")
    return application

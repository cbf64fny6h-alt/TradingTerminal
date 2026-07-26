"""Validated request/response models for the local HTTP API."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class PairSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    leverage: int | None = Field(default=None, ge=1, le=100)
    order_usdt: float | None = Field(default=None, gt=0, le=1_000_000)


class RiskSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_position_usdt: float = Field(default=100, gt=0, le=10_000_000)
    max_total_exposure_usdt: float = Field(default=300, gt=0, le=100_000_000)
    max_daily_loss_usdt: float = Field(default=50, gt=0, le=10_000_000)
    max_open_positions: int = Field(default=3, ge=1, le=100)
    max_slippage_percent: float = Field(default=0.5, ge=0, le=20)
    max_signal_age_seconds: int = Field(default=180, ge=5, le=86_400)
    max_leverage: int = Field(default=10, ge=1, le=100)

    @model_validator(mode="after")
    def validate_exposure(self) -> "RiskSettings":
        if self.max_total_exposure_usdt < self.max_position_usdt:
            raise ValueError(
                "Общий лимит экспозиции не может быть меньше лимита одной позиции"
            )
        return self


def default_pairs() -> dict[str, PairSettings]:
    return {
        symbol: PairSettings()
        for symbol in (
            "BTCUSDT",
            "ETHUSDT",
            "XRPUSDT",
            "ADAUSDT",
            "SOLUSDT",
            "DOGEUSDT",
            "LTCUSDT",
            "TRXUSDT",
            "LINKUSDT",
        )
    }


class TerminalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["paper", "testnet", "live"] = "paper"
    exchange: Literal["bingx"] = "bingx"
    poll_interval_seconds: int = Field(default=15, ge=5, le=60)
    global_leverage: int = Field(default=3, ge=1, le=100)
    global_order_usdt: float = Field(default=25, gt=0, le=1_000_000)
    pairs: dict[str, PairSettings] = Field(default_factory=default_pairs)
    risk: RiskSettings = Field(default_factory=RiskSettings)

    @field_validator("pairs")
    @classmethod
    def validate_pairs(cls, pairs: dict[str, PairSettings]) -> dict[str, PairSettings]:
        if not pairs:
            raise ValueError("Нужна хотя бы одна торговая пара")
        if len(pairs) > 100:
            raise ValueError("Слишком много торговых пар")
        normalized: dict[str, PairSettings] = {}
        for raw_symbol, settings in pairs.items():
            symbol = raw_symbol.replace("/", "").replace("_", "").upper().strip()
            if not 5 <= len(symbol) <= 20 or not symbol.isalnum():
                raise ValueError(f"Некорректный символ пары: {raw_symbol}")
            normalized[symbol] = settings
        return normalized

    @model_validator(mode="after")
    def validate_leverage_and_notional(self) -> "TerminalConfig":
        if self.global_leverage > self.risk.max_leverage:
            raise ValueError("Глобальное плечо выше установленного лимита")
        if self.global_order_usdt > self.risk.max_position_usdt:
            raise ValueError("Глобальный объём выше лимита одной позиции")
        for symbol, settings in self.pairs.items():
            if settings.leverage and settings.leverage > self.risk.max_leverage:
                raise ValueError(f"Плечо {symbol} выше установленного лимита")
            if settings.order_usdt and settings.order_usdt > self.risk.max_position_usdt:
                raise ValueError(f"Объём {symbol} выше лимита одной позиции")
        return self


class CredentialsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: str = Field(min_length=8, max_length=256)
    api_secret: str = Field(min_length=8, max_length=512)

    @field_validator("api_key", "api_secret")
    @classmethod
    def reject_whitespace_only(cls, value: str) -> str:
        clean = value.strip()
        if not clean or any(character in clean for character in "\r\n\x00"):
            raise ValueError("Ключ содержит недопустимые символы")
        return clean


class CryptETCredentialsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    login: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=6, max_length=512)

    @field_validator("login", "password")
    @classmethod
    def validate_credential(cls, value: str) -> str:
        clean = value.strip()
        if not clean or any(character in clean for character in "\r\n\x00"):
            raise ValueError("Учётные данные содержат недопустимые символы")
        return clean


class ConfirmationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation: str | None = Field(default=None, max_length=16)


class KillSwitchInput(ConfirmationInput):
    cancel_orders: bool = True
    close_positions: bool = False


class SpotOrderInput(ConfirmationInput):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=5, max_length=20)
    side: Literal["Buy", "Sell"]
    order_type: Literal["Market", "Limit"]
    qty: float | None = Field(default=None, gt=0, le=1_000_000_000)
    quote_order_qty: float | None = Field(
        default=None, gt=0, le=1_000_000_000
    )
    price: float | None = Field(default=None, gt=0)

    @field_validator("qty", "quote_order_qty", "price", mode="before")
    @classmethod
    def reject_boolean_amounts(cls, value):
        if isinstance(value, bool):
            raise ValueError("Числовое поле не может быть логическим значением")
        return value

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        symbol = value.replace("/", "").replace("_", "").upper().strip()
        if not symbol.isalnum():
            raise ValueError("Некорректная торговая пара")
        return symbol

    @model_validator(mode="after")
    def require_limit_price(self) -> "SpotOrderInput":
        if (self.qty is None) == (self.quote_order_qty is None):
            raise ValueError("Укажите количество монет или сумму в котируемой валюте")
        if self.order_type == "Limit" and self.price is None:
            raise ValueError("Для лимитного ордера нужна цена")
        if self.order_type == "Market" and self.price is not None:
            raise ValueError("Для рыночного ордера цена не задаётся")
        return self


class FuturesOrderInput(ConfirmationInput):
    """One operator-created USDT-M perpetual order.

    ``margin_usdt`` is the allocated margin and ``margin_usdt * leverage`` is
    the requested notional. Manual orders are intentionally independent from
    the CryptET copy-trading risk limits; the exchange balance and contract
    rules remain authoritative.
    """

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    symbol: str = Field(min_length=5, max_length=20)
    side: Literal["Long", "Short"]
    order_type: Literal["Market", "Limit"]
    margin_usdt: float = Field(gt=0)
    leverage: int = Field(ge=1, le=1_000)
    margin_mode: Literal["Isolated", "Cross", "Separate"] = "Isolated"
    price: float | None = Field(default=None, gt=0)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)

    @field_validator(
        "margin_usdt",
        "leverage",
        "price",
        "stop_loss",
        "take_profit",
        mode="before",
    )
    @classmethod
    def reject_boolean_order_numbers(cls, value):
        if isinstance(value, bool):
            raise ValueError("Числовое поле не может быть логическим значением")
        return value

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        symbol = (
            value.replace("/", "")
            .replace("_", "")
            .replace("-", "")
            .upper()
            .strip()
        )
        if not symbol.isalnum() or not symbol.endswith("USDT"):
            raise ValueError("Поддерживаются фьючерсные пары вида BTCUSDT")
        return symbol

    @model_validator(mode="after")
    def validate_order_prices(self) -> "FuturesOrderInput":
        if self.order_type == "Limit" and self.price is None:
            raise ValueError("Для лимитного ордера нужна цена")
        if self.order_type == "Market" and self.price is not None:
            raise ValueError("Для рыночного ордера цена не задаётся")
        reference = self.price
        if reference is not None:
            if self.side == "Long":
                if self.stop_loss is not None and self.stop_loss >= reference:
                    raise ValueError("Для Long стоп-лосс должен быть ниже цены входа")
                if self.take_profit is not None and self.take_profit <= reference:
                    raise ValueError("Для Long тейк-профит должен быть выше цены входа")
            else:
                if self.stop_loss is not None and self.stop_loss <= reference:
                    raise ValueError("Для Short стоп-лосс должен быть выше цены входа")
                if self.take_profit is not None and self.take_profit >= reference:
                    raise ValueError("Для Short тейк-профит должен быть ниже цены входа")
        return self


class CopyArmInput(BaseModel):
    """Enable or disable copying for one pair.

    ``armed_after`` is accepted for UI round-tripping only.  The service always
    records its own trusted server timestamp so a client cannot make an old
    signal eligible for execution.
    """

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=5, max_length=20)
    enabled: bool
    armed_after: datetime | None = None
    skip_current: bool = True

    @field_validator("symbol")
    @classmethod
    def normalize_symbol(cls, value: str) -> str:
        symbol = (
            value.replace("/", "")
            .replace("_", "")
            .replace("-", "")
            .upper()
            .strip()
        )
        if not symbol.isalnum() or not symbol.endswith("USDT"):
            raise ValueError("Поддерживаются пары вида BTCUSDT")
        return symbol

    @model_validator(mode="after")
    def require_skip_current(self) -> "CopyArmInput":
        if self.enabled and not self.skip_current:
            raise ValueError("Текущий сигнал нельзя копировать задним числом")
        return self


class ForceCloseSignalInput(ConfirmationInput):
    """Terminate only resources durably linked to one copied signal."""

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(min_length=1, max_length=4096)

    @field_validator("source_id")
    @classmethod
    def normalize_source_id(cls, value: str) -> str:
        identifier = value.strip()
        if not identifier or any(ord(character) < 32 for character in identifier):
            raise ValueError("Некорректный идентификатор сигнала")
        return identifier


class ProfileInput(BaseModel):
    """Credential-free display profile.

    The optional avatar is a bounded base64 data URL.  A missing/null avatar
    leaves the current image unchanged; ``remove_avatar`` deletes it.
    """

    model_config = ConfigDict(extra="forbid")

    first_name: str = Field(default="", max_length=80)
    last_name: str = Field(default="", max_length=80)
    avatar_data_url: str | None = Field(default=None, max_length=2_796_400)
    remove_avatar: bool = False

    @field_validator("first_name", "last_name")
    @classmethod
    def validate_profile_name(cls, value: str) -> str:
        clean = value.strip()
        if any(ord(character) < 32 or ord(character) == 127 for character in clean):
            raise ValueError("Имя содержит управляющий символ")
        return clean

    @model_validator(mode="after")
    def validate_avatar_action(self) -> "ProfileInput":
        if self.avatar_data_url is not None and self.remove_avatar:
            raise ValueError("Нельзя одновременно загрузить и удалить аватар")
        return self


class ManualLayoutInput(BaseModel):
    """Validated resize ratios for the desktop four-panel workspace."""

    model_config = ConfigDict(extra="forbid")

    column_percent: int = Field(ge=35, le=75, strict=True)
    row_percent: int = Field(ge=50, le=75, strict=True)

    @field_validator("column_percent", "row_percent", mode="before")
    @classmethod
    def reject_boolean_layout_numbers(cls, value):
        if isinstance(value, bool):
            raise ValueError("Размер области не может быть логическим значением")
        return value


class UIPreferencesInput(BaseModel):
    """Credential-free UI preferences persisted by the native backend."""

    model_config = ConfigDict(extra="forbid")

    manual_symbol: str = Field(min_length=5, max_length=24)
    manual_market: Literal["spot", "futures"]
    manual_timeframe: Literal["1m", "5m", "15m", "1h", "4h", "1d"]
    active_indicators: list[Literal["MA", "EMA", "BOLL", "SAR", "AVL"]] = Field(
        max_length=5
    )
    sidebar_collapsed: bool
    chart_refresh_ms: Literal[1000, 2000, 5000]
    saved_manual_leverage: int | None = Field(ge=1, le=1_000)
    manual_layout: ManualLayoutInput

    @field_validator("manual_symbol")
    @classmethod
    def normalize_manual_symbol(cls, value: str) -> str:
        symbol = (
            value.replace("/", "")
            .replace("_", "")
            .replace("-", "")
            .upper()
            .strip()
        )
        if (
            not 5 <= len(symbol) <= 20
            or not symbol.isalnum()
            or not symbol.endswith("USDT")
        ):
            raise ValueError("Поддерживаются пары вида BTCUSDT")
        return symbol

    @field_validator("active_indicators")
    @classmethod
    def reject_duplicate_indicators(
        cls, indicators: list[str]
    ) -> list[str]:
        if len(indicators) != len(set(indicators)):
            raise ValueError("Индикаторы не должны повторяться")
        return indicators

    @field_validator("sidebar_collapsed", mode="before")
    @classmethod
    def require_boolean_sidebar_state(cls, value):
        if not isinstance(value, bool):
            raise ValueError("sidebar_collapsed должно быть логическим значением")
        return value

    @field_validator(
        "chart_refresh_ms",
        "saved_manual_leverage",
        mode="before",
    )
    @classmethod
    def reject_boolean_ui_numbers(cls, value):
        if isinstance(value, bool):
            raise ValueError("Числовое поле не может быть логическим значением")
        return value


class CancelOrderInput(ConfirmationInput):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=5, max_length=20)
    market: Literal["futures", "spot"]

    @field_validator("symbol")
    @classmethod
    def normalize_order_symbol(cls, value: str) -> str:
        symbol = (
            value.replace("/", "")
            .replace("_", "")
            .replace("-", "")
            .upper()
            .strip()
        )
        if not symbol.isalnum() or not symbol.endswith("USDT"):
            raise ValueError("Поддерживаются пары вида BTCUSDT")
        return symbol


class ClosePositionInput(ConfirmationInput):
    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=5, max_length=20)

    @field_validator("symbol")
    @classmethod
    def normalize_position_symbol(cls, value: str) -> str:
        symbol = (
            value.replace("/", "")
            .replace("_", "")
            .replace("-", "")
            .upper()
            .strip()
        )
        if not symbol.isalnum() or not symbol.endswith("USDT"):
            raise ValueError("Поддерживаются пары вида BTCUSDT")
        return symbol


class PositionProtectionInput(ConfirmationInput):
    """Add or replace one or both protection levels of an open position.

    A missing value means "leave this level unchanged".  Clearing an existing
    exchange protection order is intentionally a separate concern: treating
    JSON ``null`` as deletion here could leave a Live position unprotected
    after an ambiguous network response.
    """

    model_config = ConfigDict(extra="forbid")

    symbol: str = Field(min_length=5, max_length=20)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)

    @field_validator("stop_loss", "take_profit", mode="before")
    @classmethod
    def reject_boolean_levels(cls, value):
        if isinstance(value, bool):
            raise ValueError("Числовое поле не может быть логическим значением")
        return value

    @field_validator("symbol")
    @classmethod
    def normalize_position_symbol(cls, value: str) -> str:
        symbol = (
            value.replace("/", "")
            .replace("_", "")
            .replace("-", "")
            .upper()
            .strip()
        )
        if not symbol.isalnum() or not symbol.endswith("USDT"):
            raise ValueError("Поддерживаются пары вида BTCUSDT")
        return symbol

    @model_validator(mode="after")
    def require_a_level(self) -> "PositionProtectionInput":
        if self.stop_loss is None and self.take_profit is None:
            raise ValueError("Укажите стоп-лосс или тейк-профит")
        return self

"""Domain models shared by the signal source and trading engines.

The module deliberately contains no exchange credentials.  Numeric trading values
use :class:`~decimal.Decimal` so a paper run does not accumulate binary floating
point errors.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Mapping


class TradingModelError(ValueError):
    """Raised when a domain model receives an unsafe or inconsistent value."""


# BingX publishes the executable maximum per contract.  This high parser
# ceiling merely keeps exchange responses and operator-created Paper positions
# representable; the selected contract and BingX remain the execution limit.
MAX_SUPPORTED_EXCHANGE_LEVERAGE = 1_000


class TradingMode(str, Enum):
    """Execution environment selected by the operator."""

    PAPER = "paper"
    TESTNET = "testnet"
    LIVE = "live"


class Side(str, Enum):
    """Direction of a signal or position."""

    LONG = "long"
    SHORT = "short"

    @property
    def entry_order_side(self) -> "OrderSide":
        """Return the exchange order side needed to open this direction."""

        return OrderSide.BUY if self is Side.LONG else OrderSide.SELL

    @classmethod
    def parse(cls, value: "Side | str") -> "Side":
        """Parse common English, Russian, and exchange direction labels."""

        if isinstance(value, cls):
            return value
        normalized = str(value).strip().casefold()
        if normalized in {"long", "buy", "покупать", "покупка", "купить"}:
            return cls.LONG
        if normalized in {"short", "sell", "продавать", "продажа", "продать"}:
            return cls.SHORT
        raise TradingModelError(f"Unsupported trading side: {value!r}")


class OrderSide(str, Enum):
    """Side of an exchange order."""

    BUY = "buy"
    SELL = "sell"

    @classmethod
    def parse(cls, value: "OrderSide | str") -> "OrderSide":
        if isinstance(value, cls):
            return value
        normalized = str(value).strip().casefold()
        if normalized in {"buy", "long", "покупать", "купить"}:
            return cls.BUY
        if normalized in {"sell", "short", "продавать", "продать"}:
            return cls.SELL
        raise TradingModelError(f"Unsupported order side: {value!r}")


class OrderType(str, Enum):
    """Order types understood by the local paper engine."""

    MARKET = "market"
    LIMIT = "limit"
    STOP_MARKET = "stop_market"
    TAKE_PROFIT_MARKET = "take_profit_market"


class OrderStatus(str, Enum):
    """Lifecycle state of an order."""

    NEW = "new"
    FILLED = "filled"
    CANCELED = "canceled"
    EXPIRED = "expired"
    REJECTED = "rejected"


class PositionStatus(str, Enum):
    """Lifecycle state of a position."""

    OPEN = "open"
    CLOSED = "closed"


class MarketType(str, Enum):
    """Exchange market family."""

    SPOT = "spot"
    FUTURES = "futures"


class MarginMode(str, Enum):
    """Futures margin allocation mode."""

    ISOLATED = "isolated"
    CROSS = "cross"


def utc_now() -> datetime:
    """Return a timezone-aware current UTC timestamp."""

    return datetime.now(UTC)


def normalize_symbol(value: str) -> str:
    """Normalize ``BTC/USDT`` and similar forms to exchange form ``BTCUSDT``."""

    symbol = str(value).strip().upper()
    for separator in ("/", "_", "-", " "):
        symbol = symbol.replace(separator, "")
    if not 5 <= len(symbol) <= 24 or not symbol.isalnum():
        raise TradingModelError(f"Invalid trading pair: {value!r}")
    return symbol


def as_decimal(value: Decimal | int | float | str, *, name: str) -> Decimal:
    """Convert a finite numeric value to :class:`Decimal`."""

    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise TradingModelError(f"{name} must be numeric") from exc
    if not result.is_finite():
        raise TradingModelError(f"{name} must be finite")
    return result


def positive_decimal(value: Decimal | int | float | str, *, name: str) -> Decimal:
    """Convert a numeric value to a strictly positive :class:`Decimal`."""

    result = as_decimal(value, name=name)
    if result <= 0:
        raise TradingModelError(f"{name} must be greater than zero")
    return result


def aware_utc(value: datetime, *, name: str) -> datetime:
    """Normalize a datetime to UTC, treating a naive value as UTC."""

    if not isinstance(value, datetime):
        raise TradingModelError(f"{name} must be a datetime")
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class Signal:
    """A normalized CryptET trading signal.

    ``entry``, ``tp`` and ``sl`` are absolute prices.  ``close_at`` is the
    provider's mandatory cancellation/close deadline.
    """

    pair: str
    side: Side
    entry: Decimal
    tp: Decimal
    sl: Decimal
    valid_from: datetime
    close_at: datetime
    source_id: str
    source_url: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "pair", normalize_symbol(self.pair))
        object.__setattr__(self, "side", Side.parse(self.side))
        object.__setattr__(self, "entry", positive_decimal(self.entry, name="entry"))
        object.__setattr__(self, "tp", positive_decimal(self.tp, name="tp"))
        object.__setattr__(self, "sl", positive_decimal(self.sl, name="sl"))
        object.__setattr__(
            self, "valid_from", aware_utc(self.valid_from, name="valid_from")
        )
        object.__setattr__(self, "close_at", aware_utc(self.close_at, name="close_at"))
        source_id = str(self.source_id).strip()
        if not source_id:
            raise TradingModelError("source_id cannot be empty")
        object.__setattr__(self, "source_id", source_id)
        if self.source_url is not None:
            object.__setattr__(self, "source_url", str(self.source_url).strip() or None)

        if self.close_at <= self.valid_from:
            raise TradingModelError("close_at must be later than valid_from")
        if self.side is Side.LONG and not (self.sl < self.entry < self.tp):
            raise TradingModelError("LONG prices must satisfy sl < entry < tp")
        if self.side is Side.SHORT and not (self.tp < self.entry < self.sl):
            raise TradingModelError("SHORT prices must satisfy tp < entry < sl")

    @property
    def take_profit(self) -> Decimal:
        """Readable alias for ``tp``."""

        return self.tp

    @property
    def stop_loss(self) -> Decimal:
        """Readable alias for ``sl``."""

        return self.sl

    def is_active(self, at: datetime | None = None) -> bool:
        """Return whether the signal is within its provider validity window."""

        moment = aware_utc(at or utc_now(), name="at")
        return self.valid_from <= moment < self.close_at

    def to_dict(self) -> dict[str, Any]:
        """Return a credential-free, JSON-ready representation."""

        return {
            "pair": self.pair,
            "side": self.side.value,
            "entry": str(self.entry),
            "tp": str(self.tp),
            "sl": str(self.sl),
            "valid_from": self.valid_from.isoformat(),
            "close_at": self.close_at.isoformat(),
            "source_id": self.source_id,
            "source_url": self.source_url,
        }


@dataclass(slots=True)
class Order:
    """An order known to a broker implementation."""

    id: str
    pair: str
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None = None
    status: OrderStatus = OrderStatus.NEW
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    filled_price: Decimal | None = None
    filled_at: datetime | None = None
    signal_id: str | None = None
    market_type: MarketType = MarketType.FUTURES
    leverage: int = 1
    margin_mode: MarginMode = MarginMode.ISOLATED
    reduce_only: bool = False

    def __post_init__(self) -> None:
        self.id = str(self.id).strip()
        if not self.id:
            raise TradingModelError("order id cannot be empty")
        self.pair = normalize_symbol(self.pair)
        self.side = OrderSide.parse(self.side)
        self.order_type = _coerce_enum(OrderType, self.order_type, "order_type")
        self.quantity = positive_decimal(self.quantity, name="quantity")
        if self.price is not None:
            self.price = positive_decimal(self.price, name="price")
        if self.order_type is not OrderType.MARKET and self.price is None:
            raise TradingModelError("non-market orders require a price")
        self.status = _coerce_enum(OrderStatus, self.status, "status")
        self.created_at = aware_utc(self.created_at, name="created_at")
        self.updated_at = aware_utc(self.updated_at, name="updated_at")
        if self.filled_price is not None:
            self.filled_price = positive_decimal(self.filled_price, name="filled_price")
        if self.filled_at is not None:
            self.filled_at = aware_utc(self.filled_at, name="filled_at")
        self.market_type = _coerce_enum(MarketType, self.market_type, "market_type")
        self.margin_mode = _coerce_enum(MarginMode, self.margin_mode, "margin_mode")
        if (
            isinstance(self.leverage, bool)
            or not 1 <= int(self.leverage) <= MAX_SUPPORTED_EXCHANGE_LEVERAGE
        ):
            raise TradingModelError(
                "leverage is outside the supported exchange range"
            )
        self.leverage = int(self.leverage)

    @property
    def type(self) -> OrderType:
        """Compatibility alias for clients that call the field ``type``."""

        return self.order_type

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready representation."""

        return {
            "id": self.id,
            "pair": self.pair,
            "side": self.side.value,
            "order_type": self.order_type.value,
            "quantity": str(self.quantity),
            "price": None if self.price is None else str(self.price),
            "status": self.status.value,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "filled_price": (
                None if self.filled_price is None else str(self.filled_price)
            ),
            "filled_at": None if self.filled_at is None else self.filled_at.isoformat(),
            "signal_id": self.signal_id,
            "market_type": self.market_type.value,
            "leverage": self.leverage,
            "margin_mode": self.margin_mode.value,
            "reduce_only": self.reduce_only,
        }


@dataclass(slots=True)
class Position:
    """A futures or spot position tracked by a broker."""

    id: str
    pair: str
    side: Side
    quantity: Decimal
    entry_price: Decimal
    leverage: int = 1
    margin_mode: MarginMode = MarginMode.ISOLATED
    market_type: MarketType = MarketType.FUTURES
    opened_at: datetime = field(default_factory=utc_now)
    status: PositionStatus = PositionStatus.OPEN
    current_price: Decimal | None = None
    close_price: Decimal | None = None
    closed_at: datetime | None = None
    realized_pnl: Decimal = Decimal("0")
    source_id: str | None = None
    tp: Decimal | None = None
    sl: Decimal | None = None
    close_at: datetime | None = None

    def __post_init__(self) -> None:
        self.id = str(self.id).strip()
        if not self.id:
            raise TradingModelError("position id cannot be empty")
        self.pair = normalize_symbol(self.pair)
        self.side = Side.parse(self.side)
        self.quantity = positive_decimal(self.quantity, name="quantity")
        self.entry_price = positive_decimal(self.entry_price, name="entry_price")
        if (
            isinstance(self.leverage, bool)
            or not 1 <= int(self.leverage) <= MAX_SUPPORTED_EXCHANGE_LEVERAGE
        ):
            raise TradingModelError(
                "leverage is outside the supported exchange range"
            )
        self.leverage = int(self.leverage)
        self.margin_mode = _coerce_enum(MarginMode, self.margin_mode, "margin_mode")
        self.market_type = _coerce_enum(MarketType, self.market_type, "market_type")
        self.opened_at = aware_utc(self.opened_at, name="opened_at")
        self.status = _coerce_enum(PositionStatus, self.status, "status")
        if self.current_price is not None:
            self.current_price = positive_decimal(self.current_price, name="current_price")
        if self.close_price is not None:
            self.close_price = positive_decimal(self.close_price, name="close_price")
        if self.closed_at is not None:
            self.closed_at = aware_utc(self.closed_at, name="closed_at")
        self.realized_pnl = as_decimal(self.realized_pnl, name="realized_pnl")
        if self.tp is not None:
            self.tp = positive_decimal(self.tp, name="tp")
        if self.sl is not None:
            self.sl = positive_decimal(self.sl, name="sl")
        if self.close_at is not None:
            self.close_at = aware_utc(self.close_at, name="close_at")

    @property
    def unrealized_pnl(self) -> Decimal:
        """Return mark-to-market PnL without leverage multiplication."""

        if self.status is PositionStatus.CLOSED or self.current_price is None:
            return Decimal("0")
        difference = self.current_price - self.entry_price
        if self.side is Side.SHORT:
            difference = -difference
        return difference * self.quantity

    @property
    def notional(self) -> Decimal:
        """Return current position notional (not margin)."""

        mark = self.current_price or self.entry_price
        return mark * self.quantity

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready representation."""

        return {
            "id": self.id,
            "pair": self.pair,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "entry_price": str(self.entry_price),
            "leverage": self.leverage,
            "margin_mode": self.margin_mode.value,
            "market_type": self.market_type.value,
            "opened_at": self.opened_at.isoformat(),
            "status": self.status.value,
            "current_price": (
                None if self.current_price is None else str(self.current_price)
            ),
            "close_price": None if self.close_price is None else str(self.close_price),
            "closed_at": None if self.closed_at is None else self.closed_at.isoformat(),
            "realized_pnl": str(self.realized_pnl),
            "unrealized_pnl": str(self.unrealized_pnl),
            "notional": str(self.notional),
            "source_id": self.source_id,
            "tp": None if self.tp is None else str(self.tp),
            "sl": None if self.sl is None else str(self.sl),
            "close_at": None if self.close_at is None else self.close_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class PairConfig:
    """Per-symbol overrides; ``order_usdt`` is position notional, not margin."""

    enabled: bool = True
    leverage: int | None = None
    order_usdt: Decimal | None = None

    def __post_init__(self) -> None:
        if self.leverage is not None:
            if isinstance(self.leverage, bool) or not 1 <= int(self.leverage) <= 100:
                raise TradingModelError("pair leverage must be between 1 and 100")
            object.__setattr__(self, "leverage", int(self.leverage))
        if self.order_usdt is not None:
            object.__setattr__(
                self,
                "order_usdt",
                positive_decimal(self.order_usdt, name="pair order_usdt"),
            )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PairConfig":
        """Create an override from persisted JSON values."""

        _reject_unknown(data, {"enabled", "leverage", "order_usdt"}, "pair")
        return cls(
            enabled=bool(data.get("enabled", True)),
            leverage=data.get("leverage"),
            order_usdt=data.get("order_usdt"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "leverage": self.leverage,
            "order_usdt": (
                None if self.order_usdt is None else float(self.order_usdt)
            ),
        }


@dataclass(frozen=True, slots=True)
class RiskConfig:
    """Hard safety limits used before an order reaches a broker."""

    max_position_usdt: Decimal = Decimal("100")
    max_total_exposure_usdt: Decimal = Decimal("300")
    max_daily_loss_usdt: Decimal = Decimal("50")
    max_open_positions: int = 3
    max_slippage_percent: Decimal = Decimal("0.5")
    max_signal_age_seconds: int = 180
    max_leverage: int = 10

    def __post_init__(self) -> None:
        for name in (
            "max_position_usdt",
            "max_total_exposure_usdt",
            "max_daily_loss_usdt",
        ):
            object.__setattr__(
                self, name, positive_decimal(getattr(self, name), name=name)
            )
        slippage = as_decimal(self.max_slippage_percent, name="max_slippage_percent")
        if not Decimal("0") <= slippage <= Decimal("20"):
            raise TradingModelError("max_slippage_percent must be between 0 and 20")
        object.__setattr__(self, "max_slippage_percent", slippage)
        if not 1 <= int(self.max_open_positions) <= 100:
            raise TradingModelError("max_open_positions must be between 1 and 100")
        object.__setattr__(self, "max_open_positions", int(self.max_open_positions))
        if not 5 <= int(self.max_signal_age_seconds) <= 86_400:
            raise TradingModelError("max_signal_age_seconds must be between 5 and 86400")
        object.__setattr__(
            self, "max_signal_age_seconds", int(self.max_signal_age_seconds)
        )
        if not 1 <= int(self.max_leverage) <= 100:
            raise TradingModelError("max_leverage must be between 1 and 100")
        object.__setattr__(self, "max_leverage", int(self.max_leverage))
        if self.max_total_exposure_usdt < self.max_position_usdt:
            raise TradingModelError(
                "max_total_exposure_usdt cannot be below max_position_usdt"
            )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RiskConfig":
        """Create limits from persisted JSON values."""

        allowed = {
            "max_position_usdt",
            "max_total_exposure_usdt",
            "max_daily_loss_usdt",
            "max_open_positions",
            "max_slippage_percent",
            "max_signal_age_seconds",
            "max_leverage",
        }
        _reject_unknown(data, allowed, "risk")
        defaults = cls()
        return cls(**{key: data.get(key, getattr(defaults, key)) for key in allowed})

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_position_usdt": float(self.max_position_usdt),
            "max_total_exposure_usdt": float(self.max_total_exposure_usdt),
            "max_daily_loss_usdt": float(self.max_daily_loss_usdt),
            "max_open_positions": self.max_open_positions,
            "max_slippage_percent": float(self.max_slippage_percent),
            "max_signal_age_seconds": self.max_signal_age_seconds,
            "max_leverage": self.max_leverage,
        }


def default_pairs() -> dict[str, PairConfig]:
    """Return a fresh conservative default symbol map."""

    return {
        symbol: PairConfig()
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


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Credential-free terminal configuration.

    ``global_order_usdt`` and every pair ``order_usdt`` value are position
    notional amounts.  Effective margin is ``notional / leverage``.
    """

    mode: TradingMode = TradingMode.PAPER
    exchange: str = "bingx"
    poll_interval_seconds: int = 15
    global_leverage: int = 3
    global_order_usdt: Decimal = Decimal("25")
    pairs: dict[str, PairConfig] = field(default_factory=default_pairs)
    risk: RiskConfig = field(default_factory=RiskConfig)

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", _coerce_enum(TradingMode, self.mode, "mode"))
        exchange = str(self.exchange).strip().lower()
        if exchange != "bingx":
            raise TradingModelError("only the bingx exchange is currently supported")
        object.__setattr__(self, "exchange", exchange)
        if not 5 <= int(self.poll_interval_seconds) <= 60:
            raise TradingModelError("poll_interval_seconds must be between 5 and 60")
        object.__setattr__(
            self, "poll_interval_seconds", int(self.poll_interval_seconds)
        )
        if isinstance(self.global_leverage, bool):
            raise TradingModelError("global_leverage must be an integer")
        object.__setattr__(self, "global_leverage", int(self.global_leverage))
        object.__setattr__(
            self,
            "global_order_usdt",
            positive_decimal(self.global_order_usdt, name="global_order_usdt"),
        )
        risk = self.risk
        if isinstance(risk, Mapping):
            risk = RiskConfig.from_dict(risk)
            object.__setattr__(self, "risk", risk)
        if not isinstance(risk, RiskConfig):
            raise TradingModelError("risk must be a RiskConfig")

        normalized_pairs: dict[str, PairConfig] = {}
        if not isinstance(self.pairs, Mapping) or not self.pairs:
            raise TradingModelError("at least one pair must be configured")
        if len(self.pairs) > 100:
            raise TradingModelError("no more than 100 pairs can be configured")
        for raw_symbol, raw_config in self.pairs.items():
            symbol = normalize_symbol(raw_symbol)
            pair_config = (
                PairConfig.from_dict(raw_config)
                if isinstance(raw_config, Mapping)
                else raw_config
            )
            if not isinstance(pair_config, PairConfig):
                raise TradingModelError(f"invalid pair config for {symbol}")
            normalized_pairs[symbol] = pair_config
        object.__setattr__(self, "pairs", normalized_pairs)

        if not 1 <= self.global_leverage <= risk.max_leverage:
            raise TradingModelError("global_leverage exceeds the risk limit")
        if self.global_order_usdt > risk.max_position_usdt:
            raise TradingModelError("global_order_usdt exceeds the position limit")
        for symbol, pair_config in normalized_pairs.items():
            if pair_config.leverage and pair_config.leverage > risk.max_leverage:
                raise TradingModelError(f"leverage for {symbol} exceeds the risk limit")
            if (
                pair_config.order_usdt
                and pair_config.order_usdt > risk.max_position_usdt
            ):
                raise TradingModelError(f"order_usdt for {symbol} exceeds the risk limit")

    def effective_leverage(self, pair: str) -> int:
        """Return the pair override or global leverage."""

        pair_config = self.pairs.get(normalize_symbol(pair))
        return pair_config.leverage if pair_config and pair_config.leverage else self.global_leverage

    def effective_order_usdt(self, pair: str) -> Decimal:
        """Return the pair override or global position notional."""

        pair_config = self.pairs.get(normalize_symbol(pair))
        if pair_config and pair_config.order_usdt is not None:
            return pair_config.order_usdt
        return self.global_order_usdt

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AppConfig":
        """Validate and construct a config from persisted JSON."""

        allowed = {
            "mode",
            "exchange",
            "poll_interval_seconds",
            "global_leverage",
            "global_order_usdt",
            "pairs",
            "risk",
        }
        _reject_unknown(data, allowed, "config")
        defaults = cls()
        return cls(
            mode=data.get("mode", defaults.mode),
            exchange=data.get("exchange", defaults.exchange),
            poll_interval_seconds=data.get(
                "poll_interval_seconds", defaults.poll_interval_seconds
            ),
            global_leverage=data.get("global_leverage", defaults.global_leverage),
            global_order_usdt=data.get(
                "global_order_usdt", defaults.global_order_usdt
            ),
            pairs=data.get("pairs", defaults.pairs),
            risk=RiskConfig.from_dict(data.get("risk", {})),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready mapping that never contains credentials."""

        return {
            "mode": self.mode.value,
            "exchange": self.exchange,
            "poll_interval_seconds": self.poll_interval_seconds,
            "global_leverage": self.global_leverage,
            "global_order_usdt": float(self.global_order_usdt),
            "pairs": {symbol: value.to_dict() for symbol, value in self.pairs.items()},
            "risk": self.risk.to_dict(),
        }


def _coerce_enum(enum_type: type[Enum], value: Any, name: str) -> Any:
    if isinstance(value, enum_type):
        return value
    try:
        return enum_type(str(value).strip().lower())
    except (ValueError, TypeError) as exc:
        raise TradingModelError(f"invalid {name}: {value!r}") from exc


def _reject_unknown(data: Mapping[str, Any], allowed: set[str], context: str) -> None:
    if not isinstance(data, Mapping):
        raise TradingModelError(f"{context} must be an object")
    unknown = set(data) - allowed
    if unknown:
        raise TradingModelError(
            f"unknown {context} field(s): {', '.join(sorted(map(str, unknown)))}"
        )


# Concise aliases for callers that prefer the requirement-level names.
Config = AppConfig
SignalSide = Side


__all__ = [
    "AppConfig",
    "Config",
    "MarginMode",
    "MarketType",
    "Order",
    "OrderSide",
    "OrderStatus",
    "OrderType",
    "PairConfig",
    "Position",
    "PositionStatus",
    "RiskConfig",
    "Side",
    "Signal",
    "SignalSide",
    "TradingMode",
    "TradingModelError",
    "aware_utc",
    "as_decimal",
    "default_pairs",
    "normalize_symbol",
    "positive_decimal",
    "utc_now",
]

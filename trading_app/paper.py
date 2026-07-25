"""Deterministic in-memory broker for safe signal and UI testing."""

from __future__ import annotations

import copy
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from .models import (
    MarginMode,
    MAX_SUPPORTED_EXCHANGE_LEVERAGE,
    MarketType,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    PositionStatus,
    Side,
    Signal,
    aware_utc,
    as_decimal,
    normalize_symbol,
    positive_decimal,
    utc_now,
)

PAPER_STATE_SCHEMA = "cryptet-paper-state"
PAPER_STATE_VERSION = 1
DEFAULT_PAPER_FEE_BPS = Decimal("5")


class PaperBrokerError(RuntimeError):
    """Raised when a simulated operation is invalid or unsafe."""


class PaperStateStore(Protocol):
    """Minimal persistence interface accepted by :class:`PaperBroker`."""

    def load(self) -> dict[str, Any] | None:
        """Return one previously committed state object."""

    def save(self, payload: Mapping[str, Any]) -> None:
        """Atomically commit one state object."""


@dataclass(frozen=True, slots=True)
class PaperEvent:
    """One immutable event produced by the paper matching engine."""

    timestamp: datetime
    kind: str
    pair: str
    reason: str | None = None
    order_id: str | None = None
    position_id: str | None = None
    price: Decimal | None = None
    pnl: Decimal | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "kind": self.kind,
            "pair": self.pair,
            "reason": self.reason,
            "order_id": self.order_id,
            "position_id": self.position_id,
            "price": None if self.price is None else str(self.price),
            "pnl": None if self.pnl is None else str(self.pnl),
        }


@dataclass(frozen=True, slots=True)
class PaperState:
    """A detached point-in-time copy of paper broker state."""

    initial_balance: Decimal
    balance: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    orders: tuple[Order, ...]
    positions: tuple[Position, ...]
    prices: dict[str, Decimal]
    events: tuple[PaperEvent, ...]
    fees_paid: Decimal = Decimal("0")

    @property
    def equity(self) -> Decimal:
        """Return simulated balance plus mark-to-market PnL."""

        return self.balance + self.unrealized_pnl


@dataclass(frozen=True, slots=True)
class _ManualPlan:
    side: Side
    tp: Decimal | None
    sl: Decimal | None


class PaperBroker:
    """Execute CryptET entry/TP/SL/deadline rules against supplied price ticks.

    The broker has no background clock or network access.  Tests and the runtime
    call :meth:`update_price`; therefore identical ticks always produce identical
    state transitions.
    """

    def __init__(
        self,
        *,
        initial_balance: Decimal | int | float | str = Decimal("10000"),
        fee_bps: Decimal | int | float | str = DEFAULT_PAPER_FEE_BPS,
        state_store: PaperStateStore | None = None,
    ) -> None:
        self.initial_balance = positive_decimal(initial_balance, name="initial_balance")
        self.fee_bps = as_decimal(fee_bps, name="fee_bps")
        if not Decimal("0") <= self.fee_bps <= Decimal("1000"):
            raise PaperBrokerError("fee_bps must be between 0 and 1000")
        self._realized_pnl = Decimal("0")
        self._orders: dict[str, Order] = {}
        self._positions: dict[str, Position] = {}
        self._signals_by_order: dict[str, Signal] = {}
        self._manual_by_order: dict[str, _ManualPlan] = {}
        self._seen_signal_ids: set[str] = set()
        self._prices: dict[str, Decimal] = {}
        self._events: list[PaperEvent] = []
        self._sequence = 0
        self._fees_paid = Decimal("0")
        self._position_entry_fees: dict[str, Decimal] = {}
        self._lock = threading.RLock()
        self._state_store = state_store
        self._committed_state = self._export_state_locked()
        if state_store is not None:
            try:
                restored = state_store.load()
            except Exception as exc:
                raise PaperBrokerError(
                    "Не удалось восстановить состояние Paper; данные не были сброшены"
                ) from exc
            if restored is not None:
                self._restore_state(restored)
                self._committed_state = self._export_state_locked()

    def submit_signal(
        self,
        signal: Signal,
        *,
        quantity: Decimal | int | float | str | None = None,
        notional: Decimal | int | float | str | None = None,
        leverage: int = 1,
        margin_mode: MarginMode | str = MarginMode.ISOLATED,
        at: datetime | None = None,
    ) -> Order:
        """Create a pending limit entry for a normalized signal.

        Exactly one of ``quantity`` or position ``notional`` must be supplied.
        ``notional`` is never interpreted as margin.
        """

        if not isinstance(signal, Signal):
            raise PaperBrokerError("signal must be a Signal")
        if (quantity is None) == (notional is None):
            raise PaperBrokerError("provide exactly one of quantity or notional")
        resolved_quantity = (
            positive_decimal(quantity, name="quantity")
            if quantity is not None
            else positive_decimal(notional, name="notional") / signal.entry
        )
        if isinstance(leverage, bool) or not 1 <= int(leverage) <= 100:
            raise PaperBrokerError("leverage must be between 1 and 100")
        try:
            resolved_margin = (
                margin_mode
                if isinstance(margin_mode, MarginMode)
                else MarginMode(str(margin_mode).strip().lower())
            )
        except ValueError as exc:
            raise PaperBrokerError("invalid margin mode") from exc
        moment = aware_utc(at or signal.valid_from, name="at")
        if not signal.valid_from <= moment < signal.close_at:
            raise PaperBrokerError("signal is outside its validity window")

        with self._lock:
            if signal.source_id in self._seen_signal_ids:
                raise PaperBrokerError("signal has already been submitted")
            if self._has_active_signal_pair(signal.pair):
                raise PaperBrokerError(f"an active order or position already exists for {signal.pair}")
            order_id = self._next_id("paper-order")
            order = Order(
                id=order_id,
                pair=signal.pair,
                side=signal.side.entry_order_side,
                order_type=OrderType.LIMIT,
                quantity=resolved_quantity,
                price=signal.entry,
                created_at=moment,
                updated_at=moment,
                signal_id=signal.source_id,
                leverage=int(leverage),
                margin_mode=resolved_margin,
            )
            self._orders[order.id] = order
            self._signals_by_order[order.id] = signal
            self._seen_signal_ids.add(signal.source_id)
            self._events.append(
                PaperEvent(moment, "order_created", signal.pair, order_id=order.id, price=signal.entry)
            )
            self._persist_locked()
            return copy.deepcopy(order)

    place_signal = submit_signal

    def submit_manual_futures_order(
        self,
        pair: str,
        side: Side | str,
        order_type: OrderType | str,
        *,
        margin_usdt: Decimal | int | float | str,
        leverage: int,
        mark_price: Decimal | int | float | str,
        limit_price: Decimal | int | float | str | None = None,
        margin_mode: MarginMode | str = MarginMode.ISOLATED,
        take_profit: Decimal | int | float | str | None = None,
        stop_loss: Decimal | int | float | str | None = None,
        at: datetime | None = None,
    ) -> Order:
        """Create a MARKET or LIMIT futures order from explicit operator input."""

        symbol = normalize_symbol(pair)
        resolved_side = Side.parse(side)
        try:
            resolved_type = (
                order_type
                if isinstance(order_type, OrderType)
                else OrderType(str(order_type).strip().lower())
            )
        except ValueError as exc:
            raise PaperBrokerError("invalid manual order type") from exc
        if resolved_type not in {OrderType.MARKET, OrderType.LIMIT}:
            raise PaperBrokerError("manual futures order must be market or limit")
        if (
            isinstance(leverage, bool)
            or not 1 <= int(leverage) <= MAX_SUPPORTED_EXCHANGE_LEVERAGE
        ):
            raise PaperBrokerError(
                "Плечо выходит за поддерживаемый биржей диапазон"
            )
        try:
            resolved_margin_mode = (
                margin_mode
                if isinstance(margin_mode, MarginMode)
                else MarginMode(str(margin_mode).strip().lower())
            )
        except ValueError as exc:
            raise PaperBrokerError("invalid margin mode") from exc

        margin = positive_decimal(margin_usdt, name="margin_usdt")
        mark = positive_decimal(mark_price, name="mark_price")
        if resolved_type is OrderType.LIMIT:
            if limit_price is None:
                raise PaperBrokerError("limit price is required")
            entry_reference = positive_decimal(limit_price, name="limit_price")
        else:
            if limit_price is not None:
                raise PaperBrokerError("market order cannot contain a limit price")
            entry_reference = mark
        tp = (
            None
            if take_profit is None
            else positive_decimal(take_profit, name="take_profit")
        )
        sl = (
            None
            if stop_loss is None
            else positive_decimal(stop_loss, name="stop_loss")
        )
        self._validate_manual_levels(resolved_side, entry_reference, tp=tp, sl=sl)
        quantity = margin * Decimal(int(leverage)) / entry_reference
        moment = aware_utc(at or utc_now(), name="at")

        with self._lock:
            unrealized = sum(
                (
                    position.unrealized_pnl
                    for position in self._positions.values()
                    if position.status is PositionStatus.OPEN
                ),
                Decimal("0"),
            )
            used_position_margin = sum(
                (
                    position.entry_price
                    * position.quantity
                    / Decimal(position.leverage)
                    for position in self._positions.values()
                    if position.status is PositionStatus.OPEN
                ),
                Decimal("0"),
            )
            reserved_order_margin = sum(
                (
                    (
                        order.price
                        * order.quantity
                        / Decimal(order.leverage)
                    )
                    + (
                        order.price
                        * order.quantity
                        * self._fee_rate
                    )
                    for order in self._orders.values()
                    if order.status is OrderStatus.NEW
                    and order.price is not None
                ),
                Decimal("0"),
            )
            equity = self.initial_balance + self._realized_pnl + unrealized
            available_margin = max(
                Decimal("0"),
                equity - used_position_margin - reserved_order_margin,
            )
            estimated_entry_fee = (
                entry_reference * quantity * self._fee_rate
            )
            if margin + estimated_entry_fee > available_margin:
                raise PaperBrokerError(
                    "Недостаточно доступной маржи на Paper-счёте"
                )
            order_id = self._next_id("paper-manual-order")
            order = Order(
                id=order_id,
                pair=symbol,
                side=resolved_side.entry_order_side,
                order_type=resolved_type,
                quantity=quantity,
                price=entry_reference if resolved_type is OrderType.LIMIT else None,
                created_at=moment,
                updated_at=moment,
                signal_id=f"manual:{order_id}",
                leverage=int(leverage),
                margin_mode=resolved_margin_mode,
            )
            self._orders[order.id] = order
            self._manual_by_order[order.id] = _ManualPlan(resolved_side, tp, sl)
            self._prices[symbol] = mark
            self._events.append(
                PaperEvent(
                    moment,
                    "order_created",
                    symbol,
                    reason="manual",
                    order_id=order.id,
                    price=entry_reference,
                )
            )
            if resolved_type is OrderType.MARKET:
                self._fill_manual_order(
                    order, self._manual_by_order[order.id], mark, moment
                )
            self._persist_locked()
            return copy.deepcopy(order)

    def update_price(
        self,
        pair: str,
        price: Decimal | int | float | str,
        *,
        at: datetime | None = None,
    ) -> tuple[PaperEvent, ...]:
        """Apply one market tick and return only the events caused by that tick."""

        symbol = normalize_symbol(pair)
        mark = positive_decimal(price, name="price")
        moment = aware_utc(at or utc_now(), name="at")
        with self._lock:
            event_start = len(self._events)
            self._prices[symbol] = mark

            for order in list(self._orders.values()):
                if order.pair != symbol or order.status is not OrderStatus.NEW:
                    continue
                signal = self._signals_by_order.get(order.id)
                manual = self._manual_by_order.get(order.id)
                if signal is None and manual is None:
                    continue
                if manual is not None:
                    assert order.price is not None
                    should_fill = (
                        manual.side is Side.LONG and mark <= order.price
                    ) or (manual.side is Side.SHORT and mark >= order.price)
                    if should_fill:
                        self._fill_manual_order(order, manual, mark, moment)
                    continue
                assert signal is not None
                if moment >= signal.close_at:
                    order.status = OrderStatus.EXPIRED
                    order.updated_at = moment
                    self._events.append(
                        PaperEvent(moment, "order_expired", symbol, "signal_deadline", order_id=order.id)
                    )
                    continue
                if moment < signal.valid_from:
                    continue
                should_fill = (
                    signal.side is Side.LONG and mark <= signal.entry
                ) or (signal.side is Side.SHORT and mark >= signal.entry)
                if should_fill:
                    self._fill_order(order, signal, mark, moment)

            for position in list(self._positions.values()):
                if position.pair != symbol or position.status is not PositionStatus.OPEN:
                    continue
                position.current_price = mark
                reason: str | None = None
                if position.close_at is not None and moment >= position.close_at:
                    reason = "signal_deadline"
                elif position.side is Side.LONG:
                    if position.sl is not None and mark <= position.sl:
                        reason = "stop_loss"
                    elif position.tp is not None and mark >= position.tp:
                        reason = "take_profit"
                else:
                    if position.sl is not None and mark >= position.sl:
                        reason = "stop_loss"
                    elif position.tp is not None and mark <= position.tp:
                        reason = "take_profit"
                if reason:
                    self._close_position(position, mark, moment, reason)
            self._persist_locked()
            return tuple(copy.deepcopy(self._events[event_start:]))

    process_price = update_price

    def cancel_order(
        self,
        order_id: str,
        *,
        at: datetime | None = None,
        reason: str = "operator",
    ) -> Order:
        """Cancel a pending entry order."""

        moment = aware_utc(at or utc_now(), name="at")
        clean_reason = str(reason).strip()
        if not clean_reason:
            raise PaperBrokerError("cancel reason cannot be empty")
        with self._lock:
            order = self._orders.get(str(order_id))
            if order is None:
                raise PaperBrokerError("order was not found")
            if order.status is not OrderStatus.NEW:
                raise PaperBrokerError("only a new order can be canceled")
            order.status = OrderStatus.CANCELED
            order.updated_at = moment
            self._events.append(
                PaperEvent(
                    moment,
                    "order_canceled",
                    order.pair,
                    clean_reason,
                    order_id=order.id,
                )
            )
            self._persist_locked()
            return copy.deepcopy(order)

    def rebind_signal_deadline(
        self, source_id: str, close_at: datetime
    ) -> bool:
        """Replace a restored provider deadline with the terminal-owned one."""

        identifier = str(source_id).strip()
        if not identifier:
            raise PaperBrokerError("source_id cannot be empty")
        deadline = aware_utc(close_at, name="close_at")
        changed = False
        with self._lock:
            for order_id, signal in tuple(self._signals_by_order.items()):
                if signal.source_id != identifier or signal.close_at == deadline:
                    continue
                if deadline <= signal.valid_from:
                    raise PaperBrokerError(
                        "terminal deadline must be later than signal valid_from"
                    )
                self._signals_by_order[order_id] = replace(
                    signal, close_at=deadline
                )
                changed = True
            for position in self._positions.values():
                if (
                    position.source_id == identifier
                    and position.close_at != deadline
                ):
                    position.close_at = deadline
                    changed = True
            if changed:
                self._persist_locked()
        return changed

    def close_position(
        self,
        position_or_pair: str,
        *,
        price: Decimal | int | float | str | None = None,
        at: datetime | None = None,
        reason: str = "operator",
    ) -> Position:
        """Close an open position by id or pair at an explicit/current mark."""

        moment = aware_utc(at or utc_now(), name="at")
        with self._lock:
            position = self._positions.get(str(position_or_pair))
            if position is None:
                try:
                    symbol = normalize_symbol(position_or_pair)
                except ValueError as exc:
                    raise PaperBrokerError("position was not found") from exc
                matches = [
                    item
                    for item in self._positions.values()
                    if item.pair == symbol and item.status is PositionStatus.OPEN
                ]
                if len(matches) > 1:
                    raise PaperBrokerError(
                        "Для пары открыто несколько позиций; укажите id позиции"
                    )
                position = matches[0] if matches else None
            if position is None or position.status is not PositionStatus.OPEN:
                raise PaperBrokerError("open position was not found")
            mark = (
                positive_decimal(price, name="price")
                if price is not None
                else self._prices.get(position.pair)
            )
            if mark is None:
                raise PaperBrokerError("a current price is required to close the position")
            self._close_position(position, mark, moment, str(reason).strip() or "operator")
            self._persist_locked()
            return copy.deepcopy(position)

    def set_position_protection(
        self,
        position_id: str,
        *,
        pair: str,
        stop_loss: Decimal | int | float | str | None = None,
        take_profit: Decimal | int | float | str | None = None,
        at: datetime | None = None,
    ) -> Position:
        """Add or replace protection levels on one exact open Paper position.

        ``None`` means that the corresponding existing level is preserved.
        The validation reference is the current mark rather than the original
        entry, so an operator may move a profitable stop beyond break-even.
        """

        symbol = normalize_symbol(pair)
        if stop_loss is None and take_profit is None:
            raise PaperBrokerError("at least one protection level is required")
        resolved_sl = (
            None
            if stop_loss is None
            else positive_decimal(stop_loss, name="stop_loss")
        )
        resolved_tp = (
            None
            if take_profit is None
            else positive_decimal(take_profit, name="take_profit")
        )
        moment = aware_utc(at or utc_now(), name="at")

        with self._lock:
            position = self._positions.get(str(position_id))
            if (
                position is None
                or position.pair != symbol
                or position.status is not PositionStatus.OPEN
            ):
                raise PaperBrokerError(
                    "open position with this id and pair was not found"
                )
            mark = position.current_price or self._prices.get(symbol)
            if mark is None:
                raise PaperBrokerError(
                    "a current price is required to set position protection"
                )
            next_sl = position.sl if resolved_sl is None else resolved_sl
            next_tp = position.tp if resolved_tp is None else resolved_tp
            self._validate_manual_levels(
                position.side,
                mark,
                tp=next_tp,
                sl=next_sl,
            )
            position.sl = next_sl
            position.tp = next_tp
            self._events.append(
                PaperEvent(
                    moment,
                    "position_protection_updated",
                    symbol,
                    reason="operator",
                    position_id=position.id,
                    price=mark,
                )
            )
            self._persist_locked()
            return copy.deepcopy(position)

    def snapshot(self) -> PaperState:
        """Return detached orders, positions, prices, and recent event history."""

        with self._lock:
            orders = tuple(copy.deepcopy(list(self._orders.values())))
            positions = tuple(copy.deepcopy(list(self._positions.values())))
            unrealized = sum(
                (
                    position.unrealized_pnl
                    for position in positions
                    if position.status is PositionStatus.OPEN
                ),
                Decimal("0"),
            )
            return PaperState(
                initial_balance=self.initial_balance,
                balance=self.initial_balance + self._realized_pnl,
                realized_pnl=self._realized_pnl,
                unrealized_pnl=unrealized,
                orders=orders,
                positions=positions,
                prices=dict(self._prices),
                events=tuple(copy.deepcopy(self._events)),
                fees_paid=self._fees_paid,
            )

    @property
    def state(self) -> PaperState:
        """Compatibility property returning :meth:`snapshot`."""

        return self.snapshot()

    @property
    def _fee_rate(self) -> Decimal:
        return self.fee_bps / Decimal("10000")

    def _has_active_signal_pair(self, pair: str) -> bool:
        """Keep copy-signal dedupe independent from operator-created positions."""

        return any(
            order.pair == pair
            and order.status is OrderStatus.NEW
            and order.id in self._signals_by_order
            for order in self._orders.values()
        ) or any(
            position.pair == pair
            and position.status is PositionStatus.OPEN
            and position.source_id in self._seen_signal_ids
            for position in self._positions.values()
        )

    def _fill_order(
        self, order: Order, signal: Signal, mark: Decimal, moment: datetime
    ) -> None:
        order.status = OrderStatus.FILLED
        order.updated_at = moment
        order.filled_at = moment
        order.filled_price = mark
        position = Position(
            id=self._next_id("paper-position"),
            pair=order.pair,
            side=signal.side,
            quantity=order.quantity,
            entry_price=mark,
            leverage=order.leverage,
            margin_mode=order.margin_mode,
            opened_at=moment,
            current_price=mark,
            source_id=signal.source_id,
            tp=signal.tp,
            sl=signal.sl,
            close_at=signal.close_at,
        )
        self._positions[position.id] = position
        self._charge_entry_fee(position)
        self._events.append(
            PaperEvent(
                moment,
                "order_filled",
                order.pair,
                order_id=order.id,
                position_id=position.id,
                price=mark,
            )
        )

    @staticmethod
    def _validate_manual_levels(
        side: Side,
        entry: Decimal,
        *,
        tp: Decimal | None,
        sl: Decimal | None,
    ) -> None:
        if side is Side.LONG:
            if tp is not None and tp <= entry:
                raise PaperBrokerError("long take-profit must be above entry")
            if sl is not None and sl >= entry:
                raise PaperBrokerError("long stop-loss must be below entry")
        else:
            if tp is not None and tp >= entry:
                raise PaperBrokerError("short take-profit must be below entry")
            if sl is not None and sl <= entry:
                raise PaperBrokerError("short stop-loss must be above entry")

    def _fill_manual_order(
        self,
        order: Order,
        plan: _ManualPlan,
        mark: Decimal,
        moment: datetime,
    ) -> None:
        order.status = OrderStatus.FILLED
        order.updated_at = moment
        order.filled_at = moment
        order.filled_price = mark
        position = Position(
            id=self._next_id("paper-manual-position"),
            pair=order.pair,
            side=plan.side,
            quantity=order.quantity,
            entry_price=mark,
            leverage=order.leverage,
            margin_mode=order.margin_mode,
            opened_at=moment,
            current_price=mark,
            source_id=order.signal_id,
            tp=plan.tp,
            sl=plan.sl,
        )
        self._positions[position.id] = position
        self._charge_entry_fee(position)
        self._events.append(
            PaperEvent(
                moment,
                "order_filled",
                order.pair,
                reason="manual",
                order_id=order.id,
                position_id=position.id,
                price=mark,
            )
        )

    def _close_position(
        self, position: Position, mark: Decimal, moment: datetime, reason: str
    ) -> None:
        difference = mark - position.entry_price
        if position.side is Side.SHORT:
            difference = -difference
        gross = difference * position.quantity
        entry_was_charged = position.id in self._position_entry_fees
        entry_fee = self._position_entry_fees.get(
            position.id,
            position.entry_price * position.quantity * self._fee_rate,
        )
        exit_fee = mark * position.quantity * self._fee_rate
        pnl = gross - entry_fee - exit_fee
        position.current_price = mark
        position.close_price = mark
        position.closed_at = moment
        position.status = PositionStatus.CLOSED
        position.realized_pnl = pnl
        # New positions pay their entry commission at fill time, making open
        # balance/equity immediately truthful.  The fallback branch supports
        # legacy restored positions that predate entry-fee bookkeeping.
        self._realized_pnl += gross - exit_fee
        if not entry_was_charged:
            self._realized_pnl -= entry_fee
            self._position_entry_fees[position.id] = entry_fee
            self._fees_paid += entry_fee
        self._fees_paid += exit_fee
        self._events.append(
            PaperEvent(
                moment,
                "position_closed",
                position.pair,
                reason,
                position_id=position.id,
                price=mark,
                pnl=pnl,
            )
        )

    def _charge_entry_fee(self, position: Position) -> None:
        entry_fee = position.entry_price * position.quantity * self._fee_rate
        self._position_entry_fees[position.id] = entry_fee
        self._fees_paid += entry_fee
        self._realized_pnl -= entry_fee

    def export_state(self) -> dict[str, Any]:
        """Return a complete credential-free JSON-ready broker checkpoint."""

        with self._lock:
            return copy.deepcopy(self._export_state_locked())

    def restore_state(self, payload: Mapping[str, Any]) -> None:
        """Replace broker state with one validated checkpoint and persist it."""

        self._restore_state(payload, persist=True)

    def _export_state_locked(self) -> dict[str, Any]:
        return {
            "schema": PAPER_STATE_SCHEMA,
            "version": PAPER_STATE_VERSION,
            "initial_balance": str(self.initial_balance),
            "fee_bps": str(self.fee_bps),
            "realized_pnl": str(self._realized_pnl),
            "fees_paid": str(self._fees_paid),
            "sequence": self._sequence,
            "orders": [order.to_dict() for order in self._orders.values()],
            "positions": [
                position.to_dict() for position in self._positions.values()
            ],
            "prices": {
                pair: str(price) for pair, price in self._prices.items()
            },
            "events": [event.to_dict() for event in self._events],
            "signals_by_order": {
                order_id: signal.to_dict()
                for order_id, signal in self._signals_by_order.items()
            },
            "manual_by_order": {
                order_id: {
                    "side": plan.side.value,
                    "tp": None if plan.tp is None else str(plan.tp),
                    "sl": None if plan.sl is None else str(plan.sl),
                }
                for order_id, plan in self._manual_by_order.items()
            },
            "seen_signal_ids": sorted(self._seen_signal_ids),
            "position_entry_fees": {
                position_id: str(fee)
                for position_id, fee in self._position_entry_fees.items()
            },
        }

    def _restore_state(
        self, payload: Mapping[str, Any], *, persist: bool = False
    ) -> None:
        try:
            decoded = self._decode_state(payload)
        except PaperBrokerError:
            raise
        except Exception as exc:
            raise PaperBrokerError("Состояние Paper повреждено") from exc
        with self._lock:
            self.initial_balance = decoded["initial_balance"]
            self.fee_bps = decoded["fee_bps"]
            self._realized_pnl = decoded["realized_pnl"]
            self._fees_paid = decoded["fees_paid"]
            self._sequence = decoded["sequence"]
            self._orders = decoded["orders"]
            self._positions = decoded["positions"]
            self._prices = decoded["prices"]
            self._events = decoded["events"]
            self._signals_by_order = decoded["signals_by_order"]
            self._manual_by_order = decoded["manual_by_order"]
            self._seen_signal_ids = decoded["seen_signal_ids"]
            self._position_entry_fees = decoded["position_entry_fees"]
            if persist:
                self._persist_locked()

    @classmethod
    def _decode_state(cls, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise PaperBrokerError("Состояние Paper должно быть объектом")
        if payload.get("schema") != PAPER_STATE_SCHEMA:
            raise PaperBrokerError("Неизвестный формат состояния Paper")
        version = payload.get("version")
        if isinstance(version, bool) or version != PAPER_STATE_VERSION:
            raise PaperBrokerError("Неподдерживаемая версия состояния Paper")

        initial_balance = positive_decimal(
            payload.get("initial_balance"), name="initial_balance"
        )
        fee_bps = as_decimal(payload.get("fee_bps"), name="fee_bps")
        if not Decimal("0") <= fee_bps <= Decimal("1000"):
            raise PaperBrokerError("fee_bps must be between 0 and 1000")
        realized_pnl = as_decimal(
            payload.get("realized_pnl"), name="realized_pnl"
        )
        fees_paid = as_decimal(payload.get("fees_paid", "0"), name="fees_paid")
        if fees_paid < 0:
            raise PaperBrokerError("fees_paid cannot be negative")
        raw_sequence = payload.get("sequence")
        if (
            isinstance(raw_sequence, bool)
            or not isinstance(raw_sequence, int)
            or raw_sequence < 0
        ):
            raise PaperBrokerError("invalid Paper sequence")

        raw_orders = payload.get("orders")
        raw_positions = payload.get("positions")
        raw_events = payload.get("events")
        if not isinstance(raw_orders, list):
            raise PaperBrokerError("orders must be a list")
        if not isinstance(raw_positions, list):
            raise PaperBrokerError("positions must be a list")
        if not isinstance(raw_events, list):
            raise PaperBrokerError("events must be a list")
        orders: dict[str, Order] = {}
        for raw in raw_orders:
            order = cls._order_from_state(raw)
            if order.id in orders:
                raise PaperBrokerError("duplicate order id in Paper state")
            orders[order.id] = order
        positions: dict[str, Position] = {}
        for raw in raw_positions:
            position = cls._position_from_state(raw)
            if position.id in positions:
                raise PaperBrokerError("duplicate position id in Paper state")
            positions[position.id] = position
        events = [cls._event_from_state(raw) for raw in raw_events]

        raw_prices = payload.get("prices")
        if not isinstance(raw_prices, Mapping):
            raise PaperBrokerError("prices must be an object")
        prices: dict[str, Decimal] = {}
        for raw_pair, raw_price in raw_prices.items():
            pair = normalize_symbol(str(raw_pair))
            if pair in prices:
                raise PaperBrokerError("duplicate normalized price pair")
            prices[pair] = positive_decimal(raw_price, name=f"price.{pair}")

        raw_signals = payload.get("signals_by_order")
        if not isinstance(raw_signals, Mapping):
            raise PaperBrokerError("signals_by_order must be an object")
        signals_by_order: dict[str, Signal] = {}
        for raw_order_id, raw_signal in raw_signals.items():
            order_id = str(raw_order_id).strip()
            if order_id not in orders:
                raise PaperBrokerError("signal metadata references unknown order")
            signal = cls._signal_from_state(raw_signal)
            if orders[order_id].signal_id != signal.source_id:
                raise PaperBrokerError("signal metadata does not match its order")
            signals_by_order[order_id] = signal

        raw_manual = payload.get("manual_by_order")
        if not isinstance(raw_manual, Mapping):
            raise PaperBrokerError("manual_by_order must be an object")
        manual_by_order: dict[str, _ManualPlan] = {}
        for raw_order_id, raw_plan in raw_manual.items():
            order_id = str(raw_order_id).strip()
            if order_id not in orders:
                raise PaperBrokerError("manual metadata references unknown order")
            if order_id in signals_by_order:
                raise PaperBrokerError("order cannot be manual and signal-driven")
            if not isinstance(raw_plan, Mapping):
                raise PaperBrokerError("manual plan must be an object")
            manual_by_order[order_id] = _ManualPlan(
                side=Side.parse(raw_plan.get("side")),
                tp=cls._optional_positive_decimal(raw_plan.get("tp"), "tp"),
                sl=cls._optional_positive_decimal(raw_plan.get("sl"), "sl"),
            )

        raw_seen = payload.get("seen_signal_ids")
        if not isinstance(raw_seen, list):
            raise PaperBrokerError("seen_signal_ids must be a list")
        seen_signal_ids: set[str] = set()
        for raw_source_id in raw_seen:
            source_id = cls._required_text(
                raw_source_id, "seen signal id"
            )
            seen_signal_ids.add(source_id)
        if any(
            signal.source_id not in seen_signal_ids
            for signal in signals_by_order.values()
        ):
            raise PaperBrokerError("signal metadata is missing from dedupe state")

        raw_entry_fees = payload.get("position_entry_fees", {})
        if not isinstance(raw_entry_fees, Mapping):
            raise PaperBrokerError("position_entry_fees must be an object")
        position_entry_fees: dict[str, Decimal] = {}
        for raw_position_id, raw_fee in raw_entry_fees.items():
            position_id = str(raw_position_id).strip()
            if position_id not in positions:
                raise PaperBrokerError("entry fee references unknown position")
            fee = as_decimal(raw_fee, name="entry_fee")
            if fee < 0:
                raise PaperBrokerError("entry fee cannot be negative")
            position_entry_fees[position_id] = fee
        if sum(position_entry_fees.values(), Decimal("0")) > fees_paid:
            raise PaperBrokerError("entry fees exceed total paid fees")
        cls._validate_accounting(
            positions,
            position_entry_fees,
            fee_bps=fee_bps,
            fees_paid=fees_paid,
            realized_pnl=realized_pnl,
        )

        classified_orders = set(signals_by_order) | set(manual_by_order)
        if classified_orders != set(orders):
            raise PaperBrokerError("order metadata is incomplete")

        greatest_suffix = max(
            (
                cls._id_sequence(identifier)
                for identifier in (*orders.keys(), *positions.keys())
            ),
            default=0,
        )
        sequence = max(raw_sequence, greatest_suffix)
        return {
            "initial_balance": initial_balance,
            "fee_bps": fee_bps,
            "realized_pnl": realized_pnl,
            "fees_paid": fees_paid,
            "sequence": sequence,
            "orders": orders,
            "positions": positions,
            "prices": prices,
            "events": events,
            "signals_by_order": signals_by_order,
            "manual_by_order": manual_by_order,
            "seen_signal_ids": seen_signal_ids,
            "position_entry_fees": position_entry_fees,
        }

    @staticmethod
    def _order_from_state(raw: Any) -> Order:
        if not isinstance(raw, Mapping):
            raise PaperBrokerError("order must be an object")
        reduce_only = raw.get("reduce_only", False)
        if not isinstance(reduce_only, bool):
            raise PaperBrokerError("order reduce_only must be boolean")
        return Order(
            id=PaperBroker._required_text(raw.get("id"), "order id"),
            pair=PaperBroker._required_text(raw.get("pair"), "order pair"),
            side=OrderSide(raw.get("side")),
            order_type=OrderType(raw.get("order_type")),
            quantity=raw.get("quantity"),
            price=raw.get("price"),
            status=OrderStatus(raw.get("status")),
            created_at=PaperBroker._datetime_from_state(
                raw.get("created_at"), "created_at"
            ),
            updated_at=PaperBroker._datetime_from_state(
                raw.get("updated_at"), "updated_at"
            ),
            filled_price=raw.get("filled_price"),
            filled_at=PaperBroker._optional_datetime_from_state(
                raw.get("filled_at"), "filled_at"
            ),
            signal_id=raw.get("signal_id"),
            market_type=MarketType(raw.get("market_type", MarketType.FUTURES.value)),
            leverage=raw.get("leverage", 1),
            margin_mode=MarginMode(
                raw.get("margin_mode", MarginMode.ISOLATED.value)
            ),
            reduce_only=reduce_only,
        )

    @staticmethod
    def _position_from_state(raw: Any) -> Position:
        if not isinstance(raw, Mapping):
            raise PaperBrokerError("position must be an object")
        return Position(
            id=PaperBroker._required_text(raw.get("id"), "position id"),
            pair=PaperBroker._required_text(raw.get("pair"), "position pair"),
            side=Side(raw.get("side")),
            quantity=raw.get("quantity"),
            entry_price=raw.get("entry_price"),
            leverage=raw.get("leverage", 1),
            margin_mode=MarginMode(
                raw.get("margin_mode", MarginMode.ISOLATED.value)
            ),
            market_type=MarketType(
                raw.get("market_type", MarketType.FUTURES.value)
            ),
            opened_at=PaperBroker._datetime_from_state(
                raw.get("opened_at"), "opened_at"
            ),
            status=PositionStatus(raw.get("status")),
            current_price=raw.get("current_price"),
            close_price=raw.get("close_price"),
            closed_at=PaperBroker._optional_datetime_from_state(
                raw.get("closed_at"), "closed_at"
            ),
            realized_pnl=raw.get("realized_pnl", "0"),
            source_id=raw.get("source_id"),
            tp=raw.get("tp"),
            sl=raw.get("sl"),
            close_at=PaperBroker._optional_datetime_from_state(
                raw.get("close_at"), "close_at"
            ),
        )

    @staticmethod
    def _signal_from_state(raw: Any) -> Signal:
        if not isinstance(raw, Mapping):
            raise PaperBrokerError("signal must be an object")
        return Signal(
            pair=PaperBroker._required_text(raw.get("pair"), "signal pair"),
            side=Side(raw.get("side")),
            entry=raw.get("entry"),
            tp=raw.get("tp"),
            sl=raw.get("sl"),
            valid_from=PaperBroker._datetime_from_state(
                raw.get("valid_from"), "valid_from"
            ),
            close_at=PaperBroker._datetime_from_state(
                raw.get("close_at"), "close_at"
            ),
            source_id=PaperBroker._required_text(
                raw.get("source_id"), "signal source id"
            ),
            source_url=raw.get("source_url"),
        )

    @staticmethod
    def _event_from_state(raw: Any) -> PaperEvent:
        if not isinstance(raw, Mapping):
            raise PaperBrokerError("event must be an object")
        kind = str(raw.get("kind") or "").strip()
        if not kind:
            raise PaperBrokerError("event kind cannot be empty")
        reason = raw.get("reason")
        return PaperEvent(
            timestamp=PaperBroker._datetime_from_state(
                raw.get("timestamp"), "event.timestamp"
            ),
            kind=kind,
            pair=normalize_symbol(
                PaperBroker._required_text(raw.get("pair"), "event pair")
            ),
            reason=None if reason is None else str(reason),
            order_id=(
                None if raw.get("order_id") is None else str(raw.get("order_id"))
            ),
            position_id=(
                None
                if raw.get("position_id") is None
                else str(raw.get("position_id"))
            ),
            price=PaperBroker._optional_positive_decimal(
                raw.get("price"), "event.price"
            ),
            pnl=(
                None
                if raw.get("pnl") is None
                else as_decimal(raw.get("pnl"), name="event.pnl")
            ),
        )

    @staticmethod
    def _datetime_from_state(raw: Any, name: str) -> datetime:
        if not isinstance(raw, str):
            raise PaperBrokerError(f"{name} must be an ISO datetime")
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise PaperBrokerError(f"{name} must be an ISO datetime") from exc
        return aware_utc(parsed, name=name)

    @staticmethod
    def _optional_datetime_from_state(raw: Any, name: str) -> datetime | None:
        if raw is None:
            return None
        return PaperBroker._datetime_from_state(raw, name)

    @staticmethod
    def _optional_positive_decimal(raw: Any, name: str) -> Decimal | None:
        if raw is None:
            return None
        return positive_decimal(raw, name=name)

    @staticmethod
    def _id_sequence(identifier: str) -> int:
        suffix = str(identifier).rpartition("-")[2]
        return int(suffix) if suffix.isdigit() else 0

    @staticmethod
    def _required_text(raw: Any, name: str) -> str:
        if not isinstance(raw, str):
            raise PaperBrokerError(f"{name} must be text")
        value = raw.strip()
        if not value:
            raise PaperBrokerError(f"{name} cannot be empty")
        return value

    @staticmethod
    def _validate_accounting(
        positions: Mapping[str, Position],
        entry_fees: Mapping[str, Decimal],
        *,
        fee_bps: Decimal,
        fees_paid: Decimal,
        realized_pnl: Decimal,
    ) -> None:
        fee_rate = fee_bps / Decimal("10000")
        expected_fees = Decimal("0")
        expected_realized = Decimal("0")
        for position in positions.values():
            expected_entry_fee = (
                position.entry_price * position.quantity * fee_rate
            )
            if entry_fees.get(position.id) != expected_entry_fee:
                raise PaperBrokerError("position entry fee is inconsistent")
            expected_fees += expected_entry_fee
            if position.status is PositionStatus.OPEN:
                if position.realized_pnl != 0:
                    raise PaperBrokerError(
                        "open position cannot have realized PnL"
                    )
                expected_realized -= expected_entry_fee
                continue
            if position.close_price is None or position.closed_at is None:
                raise PaperBrokerError(
                    "closed position is missing close details"
                )
            difference = position.close_price - position.entry_price
            if position.side is Side.SHORT:
                difference = -difference
            gross = difference * position.quantity
            exit_fee = position.close_price * position.quantity * fee_rate
            expected_position_pnl = (
                gross - expected_entry_fee - exit_fee
            )
            if position.realized_pnl != expected_position_pnl:
                raise PaperBrokerError("position realized PnL is inconsistent")
            expected_fees += exit_fee
            expected_realized += expected_position_pnl
        if fees_paid != expected_fees:
            raise PaperBrokerError("total paid fees are inconsistent")
        if realized_pnl != expected_realized:
            raise PaperBrokerError("Paper realized PnL is inconsistent")

    def _persist_locked(self) -> None:
        if self._state_store is None:
            return
        candidate = self._export_state_locked()
        try:
            self._state_store.save(candidate)
        except Exception as exc:
            # A mutation is only successful when its checkpoint commits.  Roll
            # memory back to the last durable state so the caller cannot see a
            # "ghost" order/position that would disappear after restart.
            try:
                self._restore_state(
                    copy.deepcopy(self._committed_state),
                    persist=False,
                )
            except Exception as rollback_error:
                raise PaperBrokerError(
                    "Не удалось сохранить и восстановить состояние Paper"
                ) from rollback_error
            raise PaperBrokerError(
                "Не удалось сохранить состояние Paper"
            ) from exc
        self._committed_state = copy.deepcopy(candidate)

    def _next_id(self, prefix: str) -> str:
        self._sequence += 1
        return f"{prefix}-{self._sequence:08d}"


__all__ = [
    "PaperBroker",
    "PaperBrokerError",
    "PaperEvent",
    "PaperState",
    "PaperStateStore",
    "DEFAULT_PAPER_FEE_BPS",
    "PAPER_STATE_SCHEMA",
    "PAPER_STATE_VERSION",
]

(function signalCardsModule(root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.CryptETSignalCards = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, () => {
  'use strict';

  const SIGNAL_LIFETIME_MS = 4 * 60 * 60 * 1000;
  const TERMINAL_ACTIVE_STATUSES = new Set(['submitting', 'submitted', 'uncertain']);
  const TERMINAL_CLOSED_STATUSES = new Set([
    'provider_executed', 'provider_cancelled', 'expired', 'terminated',
    'user_closed', 'take_profit', 'stop_loss', 'closed'
  ]);

  function compactSymbol(value) {
    return String(value || '')
      .replace(/[/_-]/g, '')
      .trim()
      .toUpperCase();
  }

  function firstValue(item, fields, fallback = null) {
    if (!item || typeof item !== 'object') return fallback;
    for (const field of fields) {
      const value = item[field];
      if (value !== undefined && value !== null && value !== '') return value;
    }
    return fallback;
  }

  function timestamp(value) {
    if (value === null || value === undefined || value === '') return null;
    const parsed = value instanceof Date ? value.getTime() : new Date(value).getTime();
    return Number.isFinite(parsed) ? parsed : null;
  }

  function signalId(item) {
    return String(firstValue(item, ['source_id', 'signal_id', 'id'], '') || '');
  }

  function signalSymbol(item) {
    return compactSymbol(firstValue(item, ['symbol', 'pair', 'ticker'], ''));
  }

  function receivedAt(item) {
    return timestamp(firstValue(item, [
      'received_at', 'receivedAt', 'created_at', 'signal_time',
      'timestamp', 'valid_from', 'time'
    ]));
  }

  function expiresAt(item) {
    const explicit = timestamp(firstValue(item, [
      'expires_at', 'expiresAt', 'terminal_expires_at', 'terminalExpiresAt'
    ]));
    if (explicit !== null) return explicit;
    const received = receivedAt(item);
    return received === null ? null : received + SIGNAL_LIFETIME_MS;
  }

  function remainingMs(item, now = Date.now()) {
    const expiry = expiresAt(item);
    if (expiry === null) return null;
    return Math.max(0, expiry - Number(now));
  }

  function formatCountdown(milliseconds) {
    if (milliseconds === null || !Number.isFinite(milliseconds)) return '—:—:—';
    const seconds = Math.max(0, Math.ceil(milliseconds / 1000));
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const remainder = seconds % 60;
    return [hours, minutes, remainder].map((value) => String(value).padStart(2, '0')).join(':');
  }

  function countdownTone(milliseconds) {
    if (milliseconds === null || !Number.isFinite(milliseconds)) return 'unknown';
    if (milliseconds <= 0) return 'expired';
    if (milliseconds <= 10 * 60 * 1000) return 'danger';
    if (milliseconds <= 60 * 60 * 1000) return 'warning';
    return 'normal';
  }

  function latestSignalsBySymbol(items) {
    const latest = new Map();
    for (const item of Array.isArray(items) ? items : []) {
      const symbol = signalSymbol(item);
      if (!symbol) continue;
      const current = latest.get(symbol);
      if (!current || (receivedAt(item) || 0) > (receivedAt(current) || 0)) {
        latest.set(symbol, item);
      }
    }
    return latest;
  }

  function newestSignal(primary, fallback) {
    if (!primary) return fallback || null;
    if (!fallback) return primary;
    const primaryId = signalId(primary);
    const fallbackId = signalId(fallback);
    if (
      fallbackId
      && fallbackId !== primaryId
      && (receivedAt(fallback) || 0) >= (receivedAt(primary) || 0)
    ) {
      return fallback;
    }
    return primary;
  }

  function itemId(item, fields) {
    return String(firstValue(item, fields, '') || '');
  }

  function executionForSignal(signal, positions, orders) {
    if (!signal) return { position: null, order: null };
    const sourceId = signalId(signal);
    const positionId = itemId(signal, ['position_id', 'positionId', 'positionID']);
    const exchangeOrderId = itemId(signal, ['exchange_order_id', 'order_id', 'orderId', 'orderID']);
    const clientOrderId = itemId(signal, ['client_order_id', 'clientOrderId', 'clientOrderID']);

    const position = (Array.isArray(positions) ? positions : []).find((item) => {
      const itemSourceId = itemId(item, ['source_id', 'signal_id', 'signalId']);
      const candidateId = itemId(item, ['id', 'position_id', 'positionId', 'positionID']);
      return (sourceId && itemSourceId === sourceId) || (positionId && candidateId === positionId);
    }) || null;

    const order = (Array.isArray(orders) ? orders : []).find((item) => {
      const itemSourceId = itemId(item, ['signal_id', 'source_id', 'signalId']);
      const candidateId = itemId(item, ['id', 'order_id', 'orderId', 'orderID']);
      const candidateClientId = itemId(item, ['client_order_id', 'clientOrderId', 'clientOrderID']);
      return (sourceId && itemSourceId === sourceId)
        || (exchangeOrderId && candidateId === exchangeOrderId)
        || (clientOrderId && candidateClientId === clientOrderId);
    }) || null;

    return { position, order };
  }

  function terminalStatus(item) {
    return String(firstValue(item, ['terminal_status', 'status', 'state'], 'observed')).trim().toLowerCase();
  }

  function providerStatus(item) {
    return String(firstValue(item, ['provider_state', 'provider_status'], 'unknown')).trim().toLowerCase();
  }

  function canForceClose(item, execution = {}) {
    if (!item || !signalId(item)) return false;
    if (isTerminalClosed(item)) return false;
    const explicit = firstValue(item, ['can_force_close', 'canForceClose'], null);
    if (typeof explicit === 'boolean') return explicit;
    return Boolean(execution.position || execution.order);
  }

  function isTerminalClosed(item) {
    return TERMINAL_CLOSED_STATUSES.has(terminalStatus(item));
  }

  return Object.freeze({
    SIGNAL_LIFETIME_MS,
    TERMINAL_ACTIVE_STATUSES,
    compactSymbol,
    signalId,
    signalSymbol,
    receivedAt,
    expiresAt,
    remainingMs,
    formatCountdown,
    countdownTone,
    latestSignalsBySymbol,
    newestSignal,
    executionForSignal,
    terminalStatus,
    providerStatus,
    canForceClose,
    isTerminalClosed
  });
});

'use strict';

const assert = require('assert');
const cards = require('../web/signal_cards.js');

const HOUR = 60 * 60 * 1000;
const RECEIVED_AT = Date.parse('2026-07-25T12:00:00.000Z');
const EXPIRES_AT = RECEIVED_AT + 4 * HOUR;
const SOURCE_ID = 'https://cryptet.com/ru/signals/one/btc_usdt/2026/07/25/1200';

function signal(overrides = {}) {
  return {
    source_id: SOURCE_ID,
    pair: 'BTCUSDT',
    side: 'long',
    entry: '100',
    tp: '110',
    sl: '90',
    received_at: new Date(RECEIVED_AT).toISOString(),
    expires_at: new Date(EXPIRES_AT).toISOString(),
    status: 'submitted',
    ...overrides
  };
}

(function countdownUsesThePersistedFourHourDeadline() {
  assert.strictEqual(cards.SIGNAL_LIFETIME_MS, 4 * HOUR);
  assert.strictEqual(cards.expiresAt(signal()), EXPIRES_AT);
  assert.strictEqual(cards.remainingMs(signal(), RECEIVED_AT), 4 * HOUR);
  assert.strictEqual(
    cards.remainingMs(signal(), RECEIVED_AT + 3 * HOUR + 59 * 60 * 1000 + 59 * 1000),
    1000
  );
  assert.strictEqual(cards.remainingMs(signal(), EXPIRES_AT), 0);
  assert.strictEqual(cards.remainingMs(signal(), EXPIRES_AT + HOUR), 0);
  assert.strictEqual(cards.formatCountdown(4 * HOUR), '04:00:00');
  assert.strictEqual(cards.formatCountdown(1000), '00:00:01');
  assert.strictEqual(cards.formatCountdown(0), '00:00:00');
})();

(function explicitBackendDeadlineWinsOverAClientSideFallback() {
  const item = signal({
    received_at: new Date(RECEIVED_AT).toISOString(),
    terminal_expires_at: new Date(RECEIVED_AT + 2 * HOUR).toISOString(),
    expires_at: null
  });
  assert.strictEqual(cards.expiresAt(item), RECEIVED_AT + 2 * HOUR);

  const legacy = signal({ expires_at: null, terminal_expires_at: null });
  assert.strictEqual(cards.expiresAt(legacy), RECEIVED_AT + 4 * HOUR);
})();

(function countdownToneHasStableSafetyBoundaries() {
  assert.strictEqual(cards.countdownTone(null), 'unknown');
  assert.strictEqual(cards.countdownTone(2 * HOUR), 'normal');
  assert.strictEqual(cards.countdownTone(HOUR), 'warning');
  assert.strictEqual(cards.countdownTone(10 * 60 * 1000), 'danger');
  assert.strictEqual(cards.countdownTone(0), 'expired');
})();

(function latestCardPerCoinIsStableAcrossDuplicatePolls() {
  const older = signal({
    source_id: `${SOURCE_ID}-older`,
    received_at: new Date(RECEIVED_AT - HOUR).toISOString()
  });
  const newest = signal();
  const eth = signal({
    source_id: 'eth-signal',
    pair: 'ETH/USDT',
    received_at: new Date(RECEIVED_AT + 1000).toISOString()
  });
  const duplicate = { ...newest };

  const latest = cards.latestSignalsBySymbol([older, newest, duplicate, eth]);
  assert.strictEqual(latest.size, 2);
  assert.strictEqual(latest.get('BTCUSDT').source_id, SOURCE_ID);
  assert.strictEqual(latest.get('ETHUSDT').source_id, 'eth-signal');
})();

(function aNewSignalFeedRecordWinsOverAStaleDashboardSnapshot() {
  const staleDashboardSignal = signal({
    source_id: `${SOURCE_ID}-stale`,
    received_at: new Date(RECEIVED_AT - 1000).toISOString(),
    status: 'submitted',
    position_id: 'old-position'
  });
  const newestFeedSignal = signal({
    source_id: `${SOURCE_ID}-new`,
    received_at: new Date(RECEIVED_AT).toISOString(),
    status: 'received'
  });

  assert.strictEqual(
    cards.newestSignal(staleDashboardSignal, newestFeedSignal),
    newestFeedSignal
  );
  assert.strictEqual(
    cards.newestSignal(newestFeedSignal, staleDashboardSignal),
    newestFeedSignal
  );
})();

(function executionMappingUsesSourceOrPersistedIdsNeverJustThePair() {
  const item = signal({
    position_id: 'copied-position',
    exchange_order_id: 'copied-order',
    client_order_id: 'ct-exact'
  });
  const unrelatedSamePair = {
    id: 'manual-position',
    pair: 'BTCUSDT',
    source_id: 'manual'
  };
  const exactPosition = {
    id: 'copied-position',
    pair: 'BTCUSDT'
  };
  const unrelatedOrder = {
    id: 'manual-order',
    pair: 'BTCUSDT',
    client_order_id: 'manual-client'
  };
  const exactOrder = {
    id: 'copied-order',
    pair: 'BTCUSDT',
    client_order_id: 'ct-exact'
  };

  const execution = cards.executionForSignal(
    item,
    [unrelatedSamePair, exactPosition],
    [unrelatedOrder, exactOrder]
  );
  assert.strictEqual(execution.position, exactPosition);
  assert.strictEqual(execution.order, exactOrder);

  const noPersistedMapping = cards.executionForSignal(
    signal({ position_id: null, exchange_order_id: null, client_order_id: null }),
    [unrelatedSamePair],
    [unrelatedOrder]
  );
  assert.strictEqual(noPersistedMapping.position, null);
  assert.strictEqual(noPersistedMapping.order, null);
})();

(function everyTerminalClosureReasonDisablesForceClose() {
  for (const closureReason of [
    'take_profit',
    'stop_loss',
    'provider_executed',
    'signal_timeout',
    'operator'
  ]) {
    const item = signal({
      status: 'closed',
      closure_reason: closureReason,
      closed_at: new Date(RECEIVED_AT + HOUR).toISOString()
    });
    assert.strictEqual(cards.isTerminalClosed(item), true, closureReason);
    assert.strictEqual(
      cards.canForceClose(item, {
        // Closed Paper positions remain available for the back of the card;
        // their mere presence must not re-enable the destructive action.
        position: { id: 'closed-position', status: 'closed' },
        order: null
      }),
      false,
      closureReason
    );
  }
})();

(function onlyAnActiveExactlyLinkedExecutionCanBeForcedClosed() {
  const active = signal({ status: 'submitted' });
  assert.strictEqual(
    cards.canForceClose(active),
    false,
    'submitted status alone is not proof of an exact mutable resource'
  );
  assert.strictEqual(
    cards.canForceClose(active, { position: { id: 'position' }, order: null }),
    true
  );
  assert.strictEqual(
    cards.canForceClose(signal({ source_id: '', status: 'submitted' })),
    false
  );
})();

(function explicitBackendForceCloseDecisionWinsOverLocalInference() {
  const backendDenied = signal({
    status: 'submitted',
    can_force_close: false
  });
  assert.strictEqual(
    cards.canForceClose(
      backendDenied,
      {
        // Cached resources can be stale after a close or restart.  A fresh
        // backend decision is authoritative and must not be re-enabled here.
        position: { id: 'stale-position', status: 'open' },
        order: null
      }
    ),
    false
  );
})();

console.log('signal card vectors: OK');

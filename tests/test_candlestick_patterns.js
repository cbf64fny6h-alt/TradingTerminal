'use strict';

const assert = require('node:assert/strict');
const analysis = require('../web/candlestick_patterns.js');

const STEP = 60_000;
const START = Date.parse('2026-07-20T12:00:00Z');

function candles(rows, start = START) {
  return rows.map(([open, high, low, close], index) => ({
    time: start + (index * STEP),
    open,
    high,
    low,
    close,
    volume: 10 + index
  }));
}

function id(rows) {
  const series = candles(rows);
  return analysis.detectCandlestickPattern(series, series.length - 1)?.id || null;
}

const downtrend = [
  [111, 112, 108, 109],
  [109, 110, 106, 107],
  [107, 108, 104, 105],
  [105, 106, 101, 102]
];
const uptrend = [
  [89, 92, 88, 91],
  [91, 94, 90, 93],
  [93, 97, 92, 96],
  [96, 100, 95, 99]
];

const positiveFixtures = new Map([
  ['hammer', [...downtrend, [100, 101.4, 95, 101]]],
  ['hanging-man', [...uptrend, [100, 100.4, 94, 99]]],
  ['inverted-hammer', [...downtrend, [99, 105, 98.6, 100]]],
  ['shooting-star', [...uptrend, [100, 106, 99.6, 101]]],
  ['dragonfly-doji', [[100, 100.2, 94, 100.05]]],
  ['gravestone-doji', [[100, 106, 99.8, 100.05]]],
  ['long-legged-doji', [[100, 104, 96, 100.1]]],
  ['doji', [[100, 100.5, 99.9, 100.02]]],
  ['bullish-marubozu', [[100, 110.2, 99.8, 110]]],
  ['bearish-marubozu', [[110, 110.2, 99.8, 100]]],
  ['spinning-top', [[100, 104, 97, 101]]],
  ['bullish-engulfing', [...downtrend, [103, 104, 99, 100], [99.5, 104.5, 99, 104]]],
  ['bearish-engulfing', [...uptrend, [100, 104, 99, 103], [103.5, 104, 98.5, 99]]],
  ['bullish-harami', [...downtrend, [104, 105, 98, 99], [100, 102, 99.5, 101.5]]],
  ['bearish-harami', [...uptrend, [99, 105, 98, 104], [103, 103.5, 100, 101]]],
  ['bullish-harami-cross', [...downtrend, [104, 105, 98, 99], [101, 102, 100, 101.05]]],
  ['bearish-harami-cross', [...uptrend, [99, 105, 98, 104], [102, 103, 101, 102.05]]],
  ['three-white-soldiers', [
    ...downtrend,
    [101, 104.3, 100.8, 104],
    [103, 106.3, 102.8, 106],
    [105, 108.3, 104.8, 108]
  ]],
  ['three-black-crows', [
    ...uptrend,
    [100, 100.2, 96.7, 97],
    [98, 98.2, 94.7, 95],
    [96, 96.2, 92.7, 93]
  ]]
]);

for (const [expected, rows] of positiveFixtures) {
  assert.equal(id(rows), expected, expected);
  const detected = analysis.detectCandlestickPattern(
    candles(rows),
    rows.length - 1
  );
  assert.equal(typeof detected.name, 'string');
  assert.equal(typeof detected.description, 'string');
  assert.ok(['bullish', 'bearish', 'neutral'].includes(detected.direction));
  assert.ok([1, 2, 3].includes(detected.candles));
  assert.doesNotMatch(detected.description, /гарант|обязательно вырастет|обязательно упадёт/i);
}

assert.equal(id([[100, 100, 100, 100]]), 'doji');
assert.equal(id([[100, 102, 99, 101.5]]), null);
assert.equal(
  analysis.candleChangePercent({ open: 100, high: 104, low: 99, close: 103 }),
  3
);
assert.equal(
  analysis.candleChangePercent({ open: 100, high: 101, low: 96, close: 97 }),
  -3
);

const gappedHammer = candles(positiveFixtures.get('hammer'));
gappedHammer[gappedHammer.length - 1].time += STEP;
assert.equal(
  analysis.detectCandlestickPattern(gappedHammer, gappedHammer.length - 1),
  null
);

const uniformlyGappedHammer = candles(
  positiveFixtures.get('hammer')
).map((candle, index) => ({
  ...candle,
  time: START + (index * STEP * 2)
}));
assert.equal(
  analysis.detectCandlestickPattern(
    uniformlyGappedHammer,
    uniformlyGappedHammer.length - 1,
    { intervalMs: STEP }
  ),
  null,
  'a uniformly missing candle series must not be treated as continuous'
);

const tinyBodyEngulfing = candles([
  ...downtrend,
  [100, 105, 95, 99.99],
  [99.98, 105, 95, 100.01]
]);
assert.notEqual(
  analysis.detectCandlestickPattern(
    tinyBodyEngulfing,
    tinyBodyEngulfing.length - 1
  )?.id,
  'bullish-engulfing',
  'two doji-like bodies are not an engulfing pattern'
);

const zigzagShootingStar = candles([
  [99, 100.5, 98.5, 100],
  [100, 101.5, 99.5, 101],
  [101, 101.5, 99.5, 100],
  [100, 101.5, 99.5, 101],
  [101, 101.5, 99.5, 100],
  [100, 102.5, 99.5, 102],
  [102, 108, 101.8, 103]
]);
assert.notEqual(
  analysis.detectCandlestickPattern(
    zigzagShootingStar,
    zigzagShootingStar.length - 1
  )?.id,
  'shooting-star',
  'a zigzag is not a sufficiently directional uptrend'
);

const engulfing = candles(positiveFixtures.get('bullish-engulfing'));
const future = {
  time: engulfing[engulfing.length - 1].time + STEP,
  open: 100,
  high: 101,
  low: 99,
  close: 100
};
assert.equal(
  analysis.detectCandlestickPattern([...engulfing, future], engulfing.length - 1)?.id,
  'bullish-engulfing',
  'future candles must not affect the selected pattern'
);

for (const scale of [1e-6, 1e6]) {
  const scaled = candles(positiveFixtures.get('shooting-star')).map((candle) => ({
    ...candle,
    open: candle.open * scale,
    high: candle.high * scale,
    low: candle.low * scale,
    close: candle.close * scale
  }));
  assert.equal(
    analysis.detectCandlestickPattern(scaled, scaled.length - 1)?.id,
    'shooting-star'
  );
}

for (const scale of [1e-12, 1, 1e12]) {
  const scaledEngulfing = candles(
    positiveFixtures.get('bullish-engulfing')
  ).map((candle) => ({
    ...candle,
    open: candle.open * scale,
    high: candle.high * scale,
    low: candle.low * scale,
    close: candle.close * scale
  }));
  assert.equal(
    analysis.detectCandlestickPattern(
      scaledEngulfing,
      scaledEngulfing.length - 1
    )?.id,
    'bullish-engulfing'
  );

  const scaledNonOverlap = candles([
    ...downtrend,
    [103, 104, 99, 100],
    [90, 95, 89, 94.5]
  ]).map((candle) => ({
    ...candle,
    open: candle.open * scale,
    high: candle.high * scale,
    low: candle.low * scale,
    close: candle.close * scale
  }));
  assert.notEqual(
    analysis.detectCandlestickPattern(
      scaledNonOverlap,
      scaledNonOverlap.length - 1
    )?.id,
    'bullish-engulfing'
  );
}

const immutable = candles(positiveFixtures.get('hammer'));
const before = JSON.stringify(immutable);
analysis.detectCandlestickPattern(immutable, immutable.length - 1);
assert.equal(JSON.stringify(immutable), before);

assert.throws(
  () => analysis.detectCandlestickPattern([{ open: 2, high: 1, low: 0, close: 1 }]),
  /valid OHLC/
);
assert.throws(
  () => analysis.detectCandlestickPattern(candles([[1, 2, 0, 1]]), 4),
  /outside the series/
);

for (const [catalogId, metadata] of Object.entries(analysis.CATALOG)) {
  assert.equal(metadata.id, catalogId);
  assert.ok(metadata.name.trim());
  assert.ok(metadata.description.trim());
  assert.ok(['bullish', 'bearish', 'neutral'].includes(metadata.direction));
  assert.ok([1, 2, 3].includes(metadata.candles));
}

process.stdout.write('candlestick pattern vectors: OK\n');

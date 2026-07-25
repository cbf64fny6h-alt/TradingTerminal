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

function detected(rows, options = {}) {
  const series = candles(rows);
  return analysis.detectCandlestickPattern(series, series.length - 1, {
    intervalMs: STEP,
    tickSize: .01,
    ...options
  });
}

function id(rows, options = {}) {
  return detected(rows, options)?.id || null;
}

function expectPattern(expected, rows, message = expected, options = {}) {
  assert.equal(id(rows, options), expected, message);
}

function rejectPattern(rejected, rows, message = rejected, options = {}) {
  assert.notEqual(id(rows, options), rejected, message);
}

const flatBaseline = Array.from({ length: 10 }, (_, index) => (
  index % 2
    ? [101, 102, 99, 100]
    : [100, 102, 99, 101]
));
const downtrend = Array.from({ length: 12 }, (_, index) => {
  const open = 120 - index * 2;
  return [open, open + .4, open - 1.6, open - 1.2];
});
const uptrend = Array.from({ length: 12 }, (_, index) => {
  const open = 80 + index * 2;
  return [open, open + 1.6, open - .4, open + 1.2];
});
const downLast = downtrend[downtrend.length - 1][3];
const upLast = uptrend[uptrend.length - 1][3];

const positiveFixtures = new Map([
  ['hammer', [...downtrend, [downLast, downLast + .05, downLast - 1.3, downLast - .3]]],
  ['hanging-man', [...uptrend, [upLast, upLast + .3, upLast - 1, upLast + .25]]],
  ['inverted-hammer', [...downtrend, [downLast - .4, downLast + .9, downLast - .45, downLast - .1]]],
  ['shooting-star', [...uptrend, [upLast + .1, upLast + 1.25, upLast + .05, upLast + .4]]],
  ['dragonfly-doji', [...flatBaseline, [100, 100.2, 97.8, 100.1]]],
  ['gravestone-doji', [...flatBaseline, [100, 102.2, 99.9, 100.1]]],
  ['long-legged-doji', [...flatBaseline, [100, 102, 98, 100.1]]],
  ['doji', [...flatBaseline, [100, 100.6, 99.6, 100.2]]],
  ['bullish-marubozu', [...flatBaseline, [100, 102.1, 99.9, 102]]],
  ['bearish-marubozu', [...flatBaseline, [102, 102.1, 99.9, 100]]],
  ['spinning-top', [...flatBaseline, [100, 100.7, 99.9, 100.5]]],
  ['bullish-engulfing', [
    ...downtrend,
    [downLast, downLast + 3, downLast - 4, downLast - 1],
    [downLast - 1.01, downLast + 4, downLast - 5, downLast + .02]
  ]],
  ['bearish-engulfing', [
    ...uptrend,
    [upLast, upLast + 4, upLast - 3, upLast + 1],
    [upLast + 1.01, upLast + 5, upLast - 4, upLast - .02]
  ]],
  ['bullish-harami', [
    ...downtrend,
    [downLast, downLast + .2, downLast - 3, downLast - 2.8],
    [downLast - .9, downLast - .8, downLast - 1.5, downLast - 1.4]
  ]],
  ['bearish-harami', [
    ...uptrend,
    [upLast, upLast + 3, upLast - .2, upLast + 2.8],
    [upLast + 1.4, upLast + 1.5, upLast + .8, upLast + .9]
  ]],
  ['bullish-harami-cross', [
    ...downtrend,
    [downLast, downLast + .2, downLast - 3, downLast - 2.8],
    [downLast - 1.4, downLast - 1.2, downLast - 1.6, downLast - 1.35]
  ]],
  ['bearish-harami-cross', [
    ...uptrend,
    [upLast, upLast + 3, upLast - .2, upLast + 2.8],
    [upLast + 1.35, upLast + 1.6, upLast + 1.2, upLast + 1.4]
  ]],
  ['three-white-soldiers', [
    ...downtrend,
    [downLast, downLast + 1.5, downLast - .1, downLast + 1.4],
    [downLast + 1.4, downLast + 3, downLast + 1.3, downLast + 2.9],
    [downLast + 2.9, downLast + 4.5, downLast + 2.8, downLast + 4.4]
  ]],
  ['three-black-crows', [
    ...uptrend,
    [upLast, upLast + .1, upLast - 1.5, upLast - 1.4],
    [upLast - 1.4, upLast - 1.3, upLast - 3, upLast - 2.9],
    [upLast - 2.9, upLast - 2.8, upLast - 4.5, upLast - 4.4]
  ]]
]);

for (const [expected, rows] of positiveFixtures) {
  expectPattern(expected, rows);
  const match = detected(rows);
  assert.equal(typeof match.name, 'string');
  assert.equal(typeof match.description, 'string');
  assert.ok(['bullish', 'bearish', 'neutral'].includes(match.direction));
  assert.ok([1, 2, 3].includes(match.candles));
  assert.doesNotMatch(match.description, /гарант|обязательно вырастет|обязательно упадёт/i);
}

// Nison: the second harami body can have either colour.
expectPattern('bullish-harami', [
  ...downtrend,
  [downLast, downLast + .2, downLast - 3, downLast - 2.8],
  [downLast - 1.5, downLast - .8, downLast - 1.6, downLast - .9]
], 'same-colour bullish harami');
expectPattern('bearish-harami', [
  ...uptrend,
  [upLast, upLast + 3, upLast - .2, upLast + 2.8],
  [upLast + 1.5, upLast + 1.6, upLast + .8, upLast + .9]
], 'same-colour bearish harami');

// Engulfing concerns real bodies, not shadows, and accepts one shared edge.
expectPattern('bullish-engulfing', [
  ...downtrend,
  [downLast, downLast + 8, downLast - 8, downLast - 1],
  [downLast - 1, downLast + 10, downLast - 10, downLast + .1]
], 'long shadows do not invalidate real-body engulfing');
rejectPattern('bullish-engulfing', [
  ...downtrend,
  [downLast, downLast + 1, downLast - 2, downLast - 1],
  [downLast, downLast + 1, downLast - 2, downLast - 1]
], 'equal bodies are not strict engulfing');

// A reversal shape detached from the relevant local extreme is not that
// reversal model (it may still be a Nison spinning top because its body is
// short relative to the preceding candles).
rejectPattern('hammer', [
  ...downtrend,
  [downLast + 12, downLast + 12.1, downLast + 7, downLast + 11]
], 'detached hammer');
rejectPattern('inverted-hammer', [
  ...downtrend,
  [downLast + 12, downLast + 18, downLast + 11.9, downLast + 13]
], 'detached inverted hammer');
rejectPattern('hanging-man', [
  ...uptrend,
  [upLast - 12, upLast - 11.9, upLast - 18, upLast - 13]
], 'detached hanging man');
rejectPattern('shooting-star', [
  ...uptrend,
  [upLast - 12, upLast - 6, upLast - 12.1, upLast - 11]
], 'detached shooting star');

const wideBaseline = Array.from({ length: 10 }, (_, index) => (
  index % 2
    ? [101, 106, 96, 100]
    : [100, 105, 95, 101]
));
expectPattern(
  'doji',
  [...wideBaseline, [100, 100.2, 100, 100.2]],
  'a tiny full-body candle is not a marubozu'
);

const narrowBaseline = Array.from({ length: 10 }, (_, index) => (
  index % 2
    ? [100.1, 100.6, 99.6, 100]
    : [100, 100.5, 99.5, 100.1]
));
rejectPattern(
  'long-legged-doji',
  [...narrowBaseline, [100, 200, 0, 107]],
  'doji body is measured against recent volatility, not its own extreme range'
);
rejectPattern(
  'spinning-top',
  [...narrowBaseline, [100, 166, 66, 132]],
  'a huge body is not a spinning top merely because its own range is larger'
);
assert.equal(
  id([...wideBaseline, [100, 140.8, 90.1, 121]]),
  null,
  'a long body with conspicuous shadows is not a marubozu even when prior volatility is high'
);
const volatilityContractionBaseline = Array.from({ length: 10 }, (_, index) => (
  index % 2 ? [120, 160, 60, 100] : [100, 160, 60, 120]
));
rejectPattern(
  'bullish-marubozu',
  [...volatilityContractionBaseline, [100, 130.9, 90.1, 121]],
  'adaptive shadow thresholds must not erase marubozu self-geometry',
  { tickSize: .1 }
);

const highVolDowntrend = Array.from({ length: 12 }, (_, index) => {
  const open = 1000 - index * 25;
  return [open, open + 40, open - 60, open - 20];
});
rejectPattern(
  'hammer',
  [...highVolDowntrend, [680, 700.9, 658, 691]],
  'adaptive shadow thresholds must not erase hammer self-geometry',
  { tickSize: .1 }
);

// Nison's spinning top is defined by a short body; both long shadows are not required.
expectPattern(
  'spinning-top',
  [...flatBaseline, [100, 100.55, 99.95, 100.5]],
  'short body with asymmetric shadows'
);

const zigzagDowntrend = [
  [119, 119.4, 117.6, 118],
  [117, 117.4, 115.6, 116],
  [115, 115.4, 113.6, 114],
  [114, 114.4, 112.6, 113],
  [113, 113.4, 111.6, 112],
  [111, 111.4, 109.6, 110],
  [109, 109.4, 107.6, 108],
  [110, 110.4, 108.6, 109],
  [107, 107.4, 105.6, 106],
  [105, 105.4, 103.6, 104],
  [106, 106.4, 104.5, 105]
];
expectPattern(
  'hammer',
  [...zigzagDowntrend, [104.5, 104.86, 99, 104.8]],
  'a directional zigzag still has a valid regression downtrend'
);
expectPattern(
  'hammer',
  [...downtrend, [downLast - .1, downLast + .25, downLast - 1, downLast + .2]],
  'the nearest body edge, not the far edge, anchors a hammer at the prior low'
);

const exactShortHaramiRows = [
  ...downtrend,
  [downLast, downLast + .2, downLast - 3, downLast - 2.8],
  [downLast - 2.5, downLast - 1.1, downLast - 2.6, downLast - 1.14]
];
const exactShortHaramiSeries = candles(exactShortHaramiRows);
const exactShortHaramiSettings = analysis.adaptiveCandleSettings(
  exactShortHaramiSeries,
  exactShortHaramiSeries.length - 1,
  STEP
);
assert.ok(
  Math.abs(exactShortHaramiSettings.bodyShort - 1.36) < 1e-12,
  'fixture body must land exactly on the adaptive BodyShort boundary'
);
expectPattern(
  'bullish-harami',
  exactShortHaramiRows,
  'harami includes a second body exactly equal to BodyShort'
);

const equalBodyHaramiBaseline = [
  [200, 200.5, 199.5, 200],
  ...Array.from({ length: 9 }, (_, index) => {
    const open = 199 - index * 11;
    return [open, open + .5, open - 10.5, open - 10];
  })
];
const equalBodyHaramiRows = [
  ...equalBodyHaramiBaseline,
  [100, 100.5, 90, 90.5],
  [90.5, 100.5, 90, 100]
];
rejectPattern(
  'bullish-harami',
  equalBodyHaramiRows,
  'equal real bodies are not harami'
);
expectPattern(
  'bullish-harami',
  [
    ...equalBodyHaramiBaseline,
    [100, 100.5, 90, 90.5],
    [90.51, 100.5, 90, 100]
  ],
  'a one-tick-smaller contained body remains harami'
);

// Soldier/crow openings may be near the preceding close, but not beyond the
// wrong side of the preceding real body.
rejectPattern('three-white-soldiers', [
  ...downtrend,
  [downLast, downLast + 1.5, downLast - .1, downLast + 1.4],
  [downLast - .3, downLast + 3, downLast - .4, downLast + 2.9],
  [downLast + 2.9, downLast + 4.5, downLast + 2.8, downLast + 4.4]
], 'a white soldier must not open below the prior real body');
rejectPattern('three-black-crows', [
  ...uptrend,
  [upLast, upLast + .1, upLast - 1.5, upLast - 1.4],
  [upLast + .3, upLast + .4, upLast - 3, upLast - 2.9],
  [upLast - 2.9, upLast - 2.8, upLast - 4.5, upLast - 4.4]
], 'a black crow must not open above the prior real body');

const gappedHammer = candles(positiveFixtures.get('hammer'));
gappedHammer[gappedHammer.length - 1].time += STEP;
assert.equal(
  analysis.detectCandlestickPattern(
    gappedHammer,
    gappedHammer.length - 1,
    { intervalMs: STEP, tickSize: .01 }
  ),
  null,
  'missing intervals invalidate contextual patterns'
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
    { intervalMs: STEP, tickSize: .01 }
  ),
  null,
  'a uniformly missing candle series must not be treated as continuous'
);

assert.equal(
  analysis.detectCandlestickPattern(
    candles([...flatBaseline.slice(0, 9), [100, 101, 99, 100.1]]),
    9,
    { intervalMs: STEP, tickSize: .01 }
  ),
  null,
  'adaptive models need ten preceding closed candles'
);

const engulfingRows = positiveFixtures.get('bullish-engulfing');
const engulfing = candles(engulfingRows);
const future = {
  time: engulfing[engulfing.length - 1].time + STEP,
  open: 100,
  high: 101,
  low: 99,
  close: 100
};
assert.equal(
  analysis.detectCandlestickPattern(
    [...engulfing, future],
    engulfing.length - 1,
    { intervalMs: STEP, tickSize: .01 }
  )?.id,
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
    analysis.detectCandlestickPattern(
      scaled,
      scaled.length - 1,
      { intervalMs: STEP, tickSize: .01 * scale }
    )?.id,
    'shooting-star'
  );
}

const priceOffset = 1e12;
const offsetRows = [
  ...downtrend.map((row) => row.map((value) => value + priceOffset)),
  [
    priceOffset + 5000,
    priceOffset + 5050,
    priceOffset + 4450,
    priceOffset + 4500
  ],
  [
    priceOffset + 5200,
    priceOffset + 5800,
    priceOffset + 5150,
    priceOffset + 5750
  ]
];
rejectPattern(
  'bullish-engulfing',
  offsetRows,
  'absolute price level must not create fake body overlap',
  { tickSize: 1 }
);
assert.equal(
  id(offsetRows, { tickSize: 1 }),
  id(offsetRows.map((row) => row.map((value) => value - priceOffset)), {
    tickSize: 1
  }),
  'classification is invariant under price translation'
);

assert.equal(
  analysis.candleChangePercent({ open: 100, high: 104, low: 99, close: 103 }),
  3
);
assert.equal(
  analysis.candleChangePercent({ open: 100, high: 101, low: 96, close: 97 }),
  -3
);

// Exact adaptive boundaries, then one tick on either side.
const rangeTenBodyOne = Array.from(
  { length: 10 },
  (_, index) => index % 2 ? [101, 106, 96, 100] : [100, 105, 95, 101]
);
expectPattern('doji', [...rangeTenBodyOne, [100, 101, 99, 101]], 'doji boundary');
rejectPattern(
  'doji',
  [...rangeTenBodyOne, [100, 101.01, 99, 101.01]],
  'one tick outside doji boundary'
);
rejectPattern(
  'bullish-marubozu',
  [...flatBaseline, [100, 101, 100, 101]],
  'body equal to recent average is not long'
);
expectPattern(
  'bullish-marubozu',
  [...flatBaseline, [100, 101.01, 100, 101.01]],
  'one tick above recent average is long'
);
rejectPattern(
  'spinning-top',
  [...flatBaseline, [100, 101, 100, 101]],
  'body equal to recent average is not short'
);
expectPattern(
  'spinning-top',
  [...flatBaseline, [100, 100.99, 100, 100.99]],
  'one tick below recent average is short'
);
rejectPattern(
  'bullish-marubozu',
  [...flatBaseline, [100, 110.3, 100, 110]],
  'shadow equal to the very-short threshold is not very short'
);
expectPattern(
  'bullish-marubozu',
  [...flatBaseline, [100, 110.29, 100, 110]],
  'shadow one tick below the threshold is very short'
);
const oneTickBodies = Array.from(
  { length: 10 },
  (_, index) => index % 2
    ? [1.01, 1.015, .995, 1]
    : [1, 1.015, .995, 1.01]
);
expectPattern(
  'bullish-marubozu',
  [...oneTickBodies, [1, 1.02, 1, 1.02]],
  'price-equality tolerance must not erase low-volatility candle shapes',
  { tickSize: .01 }
);

const immutable = candles(positiveFixtures.get('hammer'));
const before = JSON.stringify(immutable);
analysis.detectCandlestickPattern(
  immutable,
  immutable.length - 1,
  { intervalMs: STEP, tickSize: .01 }
);
assert.equal(JSON.stringify(immutable), before);

assert.throws(
  () => analysis.detectCandlestickPattern([
    { open: 2, high: 1, low: 0, close: 1 }
  ]),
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

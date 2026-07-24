'use strict';

const assert = require('node:assert/strict');
const math = require('../web/indicator_math.js');

function almostEqual(actual, expected, tolerance = 1e-12) {
  assert.equal(Number.isFinite(actual), true, `not finite: ${actual}`);
  assert.ok(
    Math.abs(actual - expected) <= tolerance,
    `${actual} differs from ${expected}`
  );
}

assert.deepEqual(
  math.simpleMovingAverage([1, 2, 3, 4], 3),
  [null, null, 2, 3]
);
assert.deepEqual(
  math.exponentialMovingAverage([1, 2, 3, 4], 3),
  [null, null, 2, 3]
);

const emaSeedRegression = math.exponentialMovingAverage([1, 2, 10, 4], 3);
almostEqual(emaSeedRegression[2], 13 / 3);
almostEqual(emaSeedRegression[3], 25 / 6);

const bands = math.bollingerBands([1, 2, 3], 3, 2);
assert.equal(bands[0], null);
assert.equal(bands[1], null);
almostEqual(bands[2].middle, 2);
almostEqual(bands[2].upper, 3.632993161855452);
almostEqual(bands[2].lower, 0.367006838144548);

const reversalCandles = [
  { high: 2, low: 0.5, close: 1.5 },
  { high: 3, low: 1, close: 2.5 },
  { high: 4, low: 2, close: 3.5 },
  { high: 2.5, low: 0.25, close: 0.5 },
  { high: 5, low: 0.5, close: 4.5 }
];
assert.deepEqual(
  math.parabolicSar(reversalCandles),
  [0.5, 0.5, 0.5, 4, 0.25]
);
assert.deepEqual(
  math.parabolicSar([
    { high: 4, low: 2.5, close: 3 },
    { high: 3.5, low: 2, close: 2.2 },
    { high: 3, low: 1, close: 1.5 },
    { high: 5, low: 1.5, close: 4.5 }
  ]),
  [4, 4, 4, 1]
);
assert.deepEqual(
  math.parabolicSar([{ high: 2, low: 1, close: 1.5 }]),
  [null]
);

const dayOne = Date.parse('2026-07-18T23:58:00Z');
const dayTwo = Date.parse('2026-07-19T00:00:00Z');
assert.deepEqual(
  math.averageValueLine([
    { time: dayOne, high: 12, low: 6, close: 9, volume: 10 },
    { time: dayOne + 60_000, high: 15, low: 9, close: 12, volume: 20 },
    { time: dayTwo, high: 21, low: 15, close: 18, volume: 5 },
    { time: dayTwo + 60_000, high: 101, low: 99, close: 100, volume: 0 }
  ]),
  [9, 11, 18, 18]
);

assert.throws(
  () => math.parabolicSar(reversalCandles, 0.3, 0.2),
  /SAR requires/
);

process.stdout.write('frontend indicator golden vectors: OK\n');

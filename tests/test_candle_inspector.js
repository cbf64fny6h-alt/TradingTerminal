'use strict';

const assert = require('node:assert/strict');
const {
  candleAnchorFromChart,
  computeInspectorPlacement
} = require('../web/candle_inspector.js');

const chart = {
  candleCount: 20,
  candleStart: 100,
  plotBottom: 390,
  plotLeft: 10,
  plotRight: 610,
  plotTop: 10,
  priceMaximum: 120,
  priceMinimum: 80
};

const center = candleAnchorFromChart({
  ...chart,
  candleIndex: 109,
  close: 102,
  open: 98
});
assert.equal(center.localIndex, 9);
assert.equal(center.candleWidth, 30);
assert.equal(center.x, 295);
assert.equal(center.y, 200);

const stable = candleAnchorFromChart({
  ...chart,
  candleIndex: 109,
  close: 102,
  open: 98
});
assert.deepEqual(
  stable,
  center,
  'the anchor belongs to the candle and must not follow pointer jitter'
);

const right = computeInspectorPlacement({
  anchorX: center.x,
  anchorY: center.y,
  candleWidth: center.candleWidth,
  cardHeight: 210,
  cardWidth: 250,
  containerHeight: 420,
  containerWidth: 700
});
assert.equal(right.side, 'right');
assert.ok(right.left > center.x);
assert.ok(right.left + right.cardWidth <= 692);
assert.ok(right.top >= 8);
assert.ok(right.top + right.cardHeight <= 412);
assert.equal(right.bridgeWidth, right.left - center.x);

const left = computeInspectorPlacement({
  anchorX: 660,
  anchorY: 210,
  candleWidth: 12,
  cardHeight: 220,
  cardWidth: 270,
  containerHeight: 440,
  containerWidth: 700
});
assert.equal(left.side, 'left');
assert.ok(left.left + left.cardWidth < 660);
assert.ok(left.left >= 8);

const topClamped = computeInspectorPlacement({
  anchorX: 300,
  anchorY: 2,
  candleWidth: 8,
  cardHeight: 230,
  cardWidth: 260,
  containerHeight: 400,
  containerWidth: 700
});
assert.equal(topClamped.top, 8);

const bottomClamped = computeInspectorPlacement({
  anchorX: 300,
  anchorY: 399,
  candleWidth: 8,
  cardHeight: 230,
  cardWidth: 260,
  containerHeight: 400,
  containerWidth: 700
});
assert.equal(bottomClamped.top, 162);
assert.ok(bottomClamped.caretY <= bottomClamped.cardHeight - 12);

const narrow = computeInspectorPlacement({
  anchorX: 120,
  anchorY: 90,
  candleWidth: 20,
  cardHeight: 300,
  cardWidth: 286,
  containerHeight: 180,
  containerWidth: 220
});
assert.equal(narrow.cardWidth, 204);
assert.equal(narrow.cardHeight, 164);
assert.ok(narrow.left >= 8);
assert.ok(narrow.left + narrow.cardWidth <= 212);
assert.ok(narrow.top >= 8);
assert.ok(narrow.top + narrow.cardHeight <= 172);
assert.equal(narrow.overlapsAnchor, true);
assert.equal(narrow.bridgeWidth, 0);

process.stdout.write('candle inspector vectors: OK\n');

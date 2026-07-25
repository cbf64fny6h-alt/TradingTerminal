'use strict';

const assert = require('node:assert/strict');
const layout = require('../web/workspace_layout.js');

assert.deepEqual(layout.normalizeManualLayout(), {
  columnPercent: 64,
  rowPercent: 66
});
assert.deepEqual(
  layout.normalizeManualLayout({ column_percent: 61, row_percent: 70 }),
  { columnPercent: 61, rowPercent: 70 }
);
assert.deepEqual(
  layout.normalizeManualLayout({ columnPercent: 99, rowPercent: 1 }),
  { columnPercent: 75, rowPercent: 50 }
);

const geometry = {
  left: 100,
  top: 50,
  width: 1220,
  height: 1030,
  paddingLeft: 10,
  paddingRight: 10,
  paddingTop: 10,
  paddingBottom: 10,
  columnGap: 10,
  rowGap: 10,
  leftMinimum: 460,
  rightMinimum: 400,
  topMinimum: 540,
  bottomMinimum: 320
};
const limits = layout.layoutLimits(geometry);
assert.ok(limits.columnMinimum > 35);
assert.ok(limits.columnMaximum < 75);
assert.ok(limits.rowMinimum >= 50);
assert.ok(limits.rowMaximum < 75);

assert.deepEqual(
  layout.ratiosFromPointer(
    { columnPercent: 64, rowPercent: 66 },
    'both',
    {
      clientX: geometry.left + geometry.paddingLeft + (limits.usableWidth * .6) + (geometry.columnGap / 2),
      clientY: geometry.top + geometry.paddingTop + (limits.usableHeight * .62) + (geometry.rowGap / 2)
    },
    geometry
  ),
  { columnPercent: 60, rowPercent: 62 }
);

const clamped = layout.ratiosFromPointer(
  { columnPercent: 64, rowPercent: 66 },
  'both',
  { clientX: -10_000, clientY: 10_000 },
  geometry
);
assert.equal(clamped.columnPercent, limits.columnMinimum);
assert.equal(clamped.rowPercent, limits.rowMaximum);

assert.deepEqual(
  layout.persistedManualLayout({ columnPercent: 61.4, rowPercent: 68.6 }),
  { column_percent: 61, row_percent: 69 }
);

const savedWideLayout = { columnPercent: 64, rowPercent: 66 };
const constrainedNarrow = layout.effectiveManualLayout(savedWideLayout, {
  ...geometry,
  width: 950
});
assert.ok(constrainedNarrow.columnPercent < savedWideLayout.columnPercent);
assert.deepEqual(savedWideLayout, { columnPercent: 64, rowPercent: 66 });
assert.deepEqual(
  layout.effectiveManualLayout(savedWideLayout, geometry),
  savedWideLayout,
  'expanding the workspace restores the persisted preference'
);

const tooSmall = layout.layoutLimits({
  ...geometry,
  width: 700,
  height: 700
});
assert.equal(tooSmall.columnMinimum, tooSmall.columnMaximum);
assert.equal(tooSmall.rowMinimum, tooSmall.rowMaximum);

process.stdout.write('workspace layout vectors: OK\n');

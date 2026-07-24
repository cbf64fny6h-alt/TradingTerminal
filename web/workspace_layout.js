(function exposeWorkspaceLayout(root, factory) {
  'use strict';

  const layoutMath = Object.freeze(factory());
  if (typeof module === 'object' && module?.exports) {
    module.exports = layoutMath;
  }
  if (root && typeof root === 'object') {
    Object.defineProperty(root, 'CryptETWorkspaceLayout', {
      configurable: false,
      enumerable: false,
      value: layoutMath,
      writable: false
    });
  }
}(typeof globalThis === 'object' ? globalThis : this, function createWorkspaceLayout() {
  'use strict';

  const DEFAULT_LAYOUT = Object.freeze({
    columnPercent: 64,
    rowPercent: 66
  });
  const PERSISTED_BOUNDS = Object.freeze({
    columnMinimum: 35,
    columnMaximum: 75,
    rowMinimum: 50,
    rowMaximum: 75
  });

  function finiteNumber(value, fallback) {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : fallback;
  }

  function clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  function normalizeManualLayout(value = {}) {
    const source = value && typeof value === 'object' && !Array.isArray(value)
      ? value
      : {};
    return {
      columnPercent: clamp(
        finiteNumber(
          source.columnPercent ?? source.column_percent,
          DEFAULT_LAYOUT.columnPercent
        ),
        PERSISTED_BOUNDS.columnMinimum,
        PERSISTED_BOUNDS.columnMaximum
      ),
      rowPercent: clamp(
        finiteNumber(
          source.rowPercent ?? source.row_percent,
          DEFAULT_LAYOUT.rowPercent
        ),
        PERSISTED_BOUNDS.rowMinimum,
        PERSISTED_BOUNDS.rowMaximum
      )
    };
  }

  function layoutLimits(geometry = {}) {
    const width = Math.max(1, finiteNumber(geometry.width, 1));
    const height = Math.max(1, finiteNumber(geometry.height, 1));
    const paddingLeft = Math.max(0, finiteNumber(geometry.paddingLeft, 0));
    const paddingRight = Math.max(0, finiteNumber(geometry.paddingRight, 0));
    const paddingTop = Math.max(0, finiteNumber(geometry.paddingTop, 0));
    const paddingBottom = Math.max(0, finiteNumber(geometry.paddingBottom, 0));
    const columnGap = Math.max(0, finiteNumber(geometry.columnGap, 0));
    const rowGap = Math.max(0, finiteNumber(geometry.rowGap, 0));
    const usableWidth = Math.max(1, width - paddingLeft - paddingRight - columnGap);
    const usableHeight = Math.max(1, height - paddingTop - paddingBottom - rowGap);
    const leftMinimum = Math.max(0, finiteNumber(geometry.leftMinimum, 460));
    const rightMinimum = Math.max(0, finiteNumber(geometry.rightMinimum, 400));
    const topMinimum = Math.max(0, finiteNumber(geometry.topMinimum, 540));
    const bottomMinimum = Math.max(0, finiteNumber(geometry.bottomMinimum, 320));

    let columnMinimum = Math.max(
      PERSISTED_BOUNDS.columnMinimum,
      (leftMinimum / usableWidth) * 100
    );
    let columnMaximum = Math.min(
      PERSISTED_BOUNDS.columnMaximum,
      100 - ((rightMinimum / usableWidth) * 100)
    );
    if (columnMinimum > columnMaximum) {
      const midpoint = clamp(
        (columnMinimum + columnMaximum) / 2,
        PERSISTED_BOUNDS.columnMinimum,
        PERSISTED_BOUNDS.columnMaximum
      );
      columnMinimum = midpoint;
      columnMaximum = midpoint;
    }

    let rowMinimum = Math.max(
      PERSISTED_BOUNDS.rowMinimum,
      (topMinimum / usableHeight) * 100
    );
    let rowMaximum = Math.min(
      PERSISTED_BOUNDS.rowMaximum,
      100 - ((bottomMinimum / usableHeight) * 100)
    );
    if (rowMinimum > rowMaximum) {
      const midpoint = clamp(
        (rowMinimum + rowMaximum) / 2,
        PERSISTED_BOUNDS.rowMinimum,
        PERSISTED_BOUNDS.rowMaximum
      );
      rowMinimum = midpoint;
      rowMaximum = midpoint;
    }

    return {
      usableWidth,
      usableHeight,
      columnMinimum,
      columnMaximum,
      rowMinimum,
      rowMaximum
    };
  }

  function ratiosFromPointer(current, axis, pointer, geometry = {}) {
    const normalized = normalizeManualLayout(current);
    const limits = layoutLimits(geometry);
    const next = { ...normalized };
    const left = finiteNumber(geometry.left, 0);
    const top = finiteNumber(geometry.top, 0);
    const paddingLeft = Math.max(0, finiteNumber(geometry.paddingLeft, 0));
    const paddingTop = Math.max(0, finiteNumber(geometry.paddingTop, 0));
    const columnGap = Math.max(0, finiteNumber(geometry.columnGap, 0));
    const rowGap = Math.max(0, finiteNumber(geometry.rowGap, 0));

    if (axis === 'column' || axis === 'both') {
      const boundary = finiteNumber(pointer?.clientX, left)
        - left
        - paddingLeft
        - (columnGap / 2);
      next.columnPercent = clamp(
        (boundary / limits.usableWidth) * 100,
        limits.columnMinimum,
        limits.columnMaximum
      );
    }
    if (axis === 'row' || axis === 'both') {
      const boundary = finiteNumber(pointer?.clientY, top)
        - top
        - paddingTop
        - (rowGap / 2);
      next.rowPercent = clamp(
        (boundary / limits.usableHeight) * 100,
        limits.rowMinimum,
        limits.rowMaximum
      );
    }
    return next;
  }

  function effectiveManualLayout(value, geometry = {}) {
    const normalized = normalizeManualLayout(value);
    const limits = layoutLimits(geometry);
    return {
      columnPercent: clamp(
        normalized.columnPercent,
        limits.columnMinimum,
        limits.columnMaximum
      ),
      rowPercent: clamp(
        normalized.rowPercent,
        limits.rowMinimum,
        limits.rowMaximum
      )
    };
  }

  function persistedManualLayout(value) {
    const normalized = normalizeManualLayout(value);
    return {
      column_percent: Math.round(normalized.columnPercent),
      row_percent: Math.round(normalized.rowPercent)
    };
  }

  return {
    DEFAULT_LAYOUT,
    PERSISTED_BOUNDS,
    effectiveManualLayout,
    layoutLimits,
    normalizeManualLayout,
    persistedManualLayout,
    ratiosFromPointer
  };
}));

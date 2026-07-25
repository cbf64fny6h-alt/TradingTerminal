(function exposeCandleInspector(root, factory) {
  'use strict';

  const inspectorMath = Object.freeze(factory());
  if (typeof module === 'object' && module?.exports) {
    module.exports = inspectorMath;
  }
  if (root && typeof root === 'object') {
    Object.defineProperty(root, 'CryptETCandleInspector', {
      configurable: false,
      enumerable: false,
      value: inspectorMath,
      writable: false
    });
  }
}(typeof globalThis === 'object' ? globalThis : this, function createCandleInspector() {
  'use strict';

  function finiteNumber(value, fallback = 0) {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : fallback;
  }

  function clamp(value, minimum, maximum) {
    return Math.max(minimum, Math.min(maximum, value));
  }

  function candleAnchorFromChart(geometry = {}) {
    const candleCount = Math.max(1, Math.floor(finiteNumber(geometry.candleCount, 1)));
    const candleStart = Math.floor(finiteNumber(geometry.candleStart, 0));
    const candleIndex = Math.floor(finiteNumber(geometry.candleIndex, candleStart));
    const localIndex = clamp(candleIndex - candleStart, 0, candleCount - 1);
    const plotLeft = finiteNumber(geometry.plotLeft, 0);
    const plotRight = Math.max(plotLeft + 1, finiteNumber(geometry.plotRight, plotLeft + 1));
    const plotTop = finiteNumber(geometry.plotTop, 0);
    const plotBottom = Math.max(plotTop + 1, finiteNumber(geometry.plotBottom, plotTop + 1));
    const priceMinimum = finiteNumber(geometry.priceMinimum, 0);
    const priceMaximum = finiteNumber(geometry.priceMaximum, priceMinimum + 1);
    const priceRange = Math.max(Number.EPSILON, priceMaximum - priceMinimum);
    const open = finiteNumber(geometry.open, priceMinimum);
    const close = finiteNumber(geometry.close, open);
    const bodyMidpoint = (open + close) / 2;
    const candleWidth = (plotRight - plotLeft) / candleCount;
    const x = plotLeft + (localIndex + .5) * candleWidth;
    const y = plotTop
      + ((priceMaximum - bodyMidpoint) / priceRange)
      * (plotBottom - plotTop);

    return {
      candleWidth,
      localIndex,
      x,
      y: clamp(y, plotTop, plotBottom)
    };
  }

  function computeInspectorPlacement(geometry = {}) {
    const containerWidth = Math.max(1, finiteNumber(geometry.containerWidth, 1));
    const containerHeight = Math.max(1, finiteNumber(geometry.containerHeight, 1));
    const margin = Math.max(0, finiteNumber(geometry.margin, 8));
    const cardWidth = Math.min(
      Math.max(1, finiteNumber(geometry.cardWidth, 1)),
      Math.max(1, containerWidth - margin * 2)
    );
    const cardHeight = Math.min(
      Math.max(1, finiteNumber(geometry.cardHeight, 1)),
      Math.max(1, containerHeight - margin * 2)
    );
    const anchorX = clamp(
      finiteNumber(geometry.anchorX, containerWidth / 2),
      0,
      containerWidth
    );
    const anchorY = clamp(
      finiteNumber(geometry.anchorY, containerHeight / 2),
      0,
      containerHeight
    );
    const candleWidth = Math.max(0, finiteNumber(geometry.candleWidth, 0));
    const gap = Math.max(4, finiteNumber(geometry.gap, 8));
    const anchorGap = clamp((candleWidth / 2) + gap, gap, 28);
    const rightCandidate = anchorX + anchorGap;
    const leftCandidate = anchorX - anchorGap - cardWidth;
    const rightFits = rightCandidate + cardWidth <= containerWidth - margin;
    const leftFits = leftCandidate >= margin;
    const roomRight = containerWidth - margin - anchorX;
    const roomLeft = anchorX - margin;
    const side = rightFits || (!leftFits && roomRight >= roomLeft)
      ? 'right'
      : 'left';
    const unclampedLeft = side === 'right' ? rightCandidate : leftCandidate;
    const left = clamp(
      unclampedLeft,
      margin,
      Math.max(margin, containerWidth - margin - cardWidth)
    );
    const top = clamp(
      anchorY - Math.min(36, cardHeight * .22),
      margin,
      Math.max(margin, containerHeight - margin - cardHeight)
    );
    const cardEdge = side === 'right' ? left : left + cardWidth;
    const overlapsAnchor = anchorX >= left && anchorX <= left + cardWidth;
    const bridgeWidth = overlapsAnchor
      ? 0
      : Math.max(0, Math.abs(cardEdge - anchorX));
    const caretY = clamp(anchorY - top, 12, Math.max(12, cardHeight - 12));

    return {
      bridgeWidth,
      cardHeight,
      cardWidth,
      caretY,
      left,
      overlapsAnchor,
      side,
      top
    };
  }

  return {
    candleAnchorFromChart,
    computeInspectorPlacement
  };
}));

(function exposeCandlestickPatterns(root, factory) {
  'use strict';

  const patterns = Object.freeze(factory());
  if (typeof module === 'object' && module?.exports) {
    module.exports = patterns;
  }
  if (root && typeof root === 'object') {
    Object.defineProperty(root, 'CryptETCandlestickPatterns', {
      configurable: false,
      enumerable: false,
      value: patterns,
      writable: false
    });
  }
}(typeof globalThis === 'object' ? globalThis : this, function createCandlestickPatterns() {
  'use strict';

  const CATALOG = Object.freeze({
    'hammer': Object.freeze({
      id: 'hammer',
      name: 'Молот',
      direction: 'bullish',
      candles: 1,
      description: 'Небольшое тело у верхней границы и длинная нижняя тень после снижения. Классически указывает на возможный бычий разворот, который требует подтверждения.'
    }),
    'hanging-man': Object.freeze({
      id: 'hanging-man',
      name: 'Повешенный',
      direction: 'bearish',
      candles: 1,
      description: 'Форма молота после роста: небольшое тело сверху и длинная нижняя тень. Предупреждает об ослаблении покупателей, но требует подтверждения.'
    }),
    'inverted-hammer': Object.freeze({
      id: 'inverted-hammer',
      name: 'Перевёрнутый молот',
      direction: 'bullish',
      candles: 1,
      description: 'Небольшое тело у нижней границы и длинная верхняя тень после снижения. Возможный разворот вверх подтверждается только последующими свечами.'
    }),
    'shooting-star': Object.freeze({
      id: 'shooting-star',
      name: 'Падающая звезда',
      direction: 'bearish',
      candles: 1,
      description: 'Небольшое тело внизу и длинная верхняя тень после роста. Показывает отбой от максимума и возможный медвежий разворот.'
    }),
    'dragonfly-doji': Object.freeze({
      id: 'dragonfly-doji',
      name: 'Доджи-стрекоза',
      direction: 'neutral',
      candles: 1,
      description: 'Открытие и закрытие почти совпадают у максимума, а нижняя тень очень длинная. Смысл зависит от предшествующего тренда и подтверждения.'
    }),
    'gravestone-doji': Object.freeze({
      id: 'gravestone-doji',
      name: 'Доджи-надгробие',
      direction: 'neutral',
      candles: 1,
      description: 'Открытие и закрытие почти совпадают у минимума, а верхняя тень очень длинная. Часто отражает отбой от максимума, но контекст обязателен.'
    }),
    'long-legged-doji': Object.freeze({
      id: 'long-legged-doji',
      name: 'Длинноногий доджи',
      direction: 'neutral',
      candles: 1,
      description: 'Почти равные открытие и закрытие при длинных тенях с обеих сторон. Показывает сильную внутрисвечную борьбу и неопределённость.'
    }),
    'doji': Object.freeze({
      id: 'doji',
      name: 'Доджи',
      direction: 'neutral',
      candles: 1,
      description: 'Цена открытия почти равна цене закрытия. Это признак равновесия или неопределённости, а не самостоятельный сигнал на вход.'
    }),
    'bullish-marubozu': Object.freeze({
      id: 'bullish-marubozu',
      name: 'Бычий марубозу',
      direction: 'bullish',
      candles: 1,
      description: 'Большое растущее тело почти без теней. Покупатели контролировали движение практически на всём диапазоне свечи.'
    }),
    'bearish-marubozu': Object.freeze({
      id: 'bearish-marubozu',
      name: 'Медвежий марубозу',
      direction: 'bearish',
      candles: 1,
      description: 'Большое падающее тело почти без теней. Продавцы контролировали движение практически на всём диапазоне свечи.'
    }),
    'spinning-top': Object.freeze({
      id: 'spinning-top',
      name: 'Волчок',
      direction: 'neutral',
      candles: 1,
      description: 'Небольшое тело и заметные тени с обеих сторон. Отражает неопределённость и ослабление направленного импульса.'
    }),
    'bullish-engulfing': Object.freeze({
      id: 'bullish-engulfing',
      name: 'Бычье поглощение',
      direction: 'bullish',
      candles: 2,
      description: 'После снижения растущее тело полностью перекрывает предыдущее падающее тело. Это возможная разворотная модель, требующая подтверждения.'
    }),
    'bearish-engulfing': Object.freeze({
      id: 'bearish-engulfing',
      name: 'Медвежье поглощение',
      direction: 'bearish',
      candles: 2,
      description: 'После роста падающее тело полностью перекрывает предыдущее растущее тело. Это возможная разворотная модель, требующая подтверждения.'
    }),
    'bullish-harami': Object.freeze({
      id: 'bullish-harami',
      name: 'Бычья харами',
      direction: 'bullish',
      candles: 2,
      description: 'После снижения небольшое растущее тело располагается внутри предыдущего крупного падающего тела. Модель указывает на ослабление продавцов.'
    }),
    'bearish-harami': Object.freeze({
      id: 'bearish-harami',
      name: 'Медвежья харами',
      direction: 'bearish',
      candles: 2,
      description: 'После роста небольшое падающее тело располагается внутри предыдущего крупного растущего тела. Модель указывает на ослабление покупателей.'
    }),
    'bullish-harami-cross': Object.freeze({
      id: 'bullish-harami-cross',
      name: 'Бычий крест харами',
      direction: 'bullish',
      candles: 2,
      description: 'После крупной падающей свечи внутри её тела появляется доджи. Это более выраженная форма бычьей харами, но подтверждение всё равно необходимо.'
    }),
    'bearish-harami-cross': Object.freeze({
      id: 'bearish-harami-cross',
      name: 'Медвежий крест харами',
      direction: 'bearish',
      candles: 2,
      description: 'После крупной растущей свечи внутри её тела появляется доджи. Это более выраженная форма медвежьей харами, но подтверждение всё равно необходимо.'
    }),
    'three-white-soldiers': Object.freeze({
      id: 'three-white-soldiers',
      name: 'Три белых солдата',
      direction: 'bullish',
      candles: 3,
      description: 'Три последовательные сильные растущие свечи после снижения, каждая закрывается выше предыдущей. Классическая бычья разворотная модель.'
    }),
    'three-black-crows': Object.freeze({
      id: 'three-black-crows',
      name: 'Три чёрные вороны',
      direction: 'bearish',
      candles: 3,
      description: 'Три последовательные сильные падающие свечи после роста, каждая закрывается ниже предыдущей. Классическая медвежья разворотная модель.'
    })
  });

  function normalizedCandle(value) {
    const open = Number(value?.open);
    const high = Number(value?.high);
    const low = Number(value?.low);
    const close = Number(value?.close);
    const time = Number(value?.time);
    if (
      ![open, high, low, close].every(Number.isFinite)
      || low > Math.min(open, close)
      || high < Math.max(open, close)
      || low > high
    ) {
      throw new TypeError('Candlestick patterns require valid OHLC candles');
    }
    return {
      open,
      high,
      low,
      close,
      time: Number.isFinite(time) ? time : null
    };
  }

  function candleMetrics(value) {
    const candle = normalizedCandle(value);
    const range = candle.high - candle.low;
    const body = Math.abs(candle.close - candle.open);
    const upper = candle.high - Math.max(candle.open, candle.close);
    const lower = Math.min(candle.open, candle.close) - candle.low;
    const divisor = range || 1;
    return {
      ...candle,
      range,
      body,
      upper,
      lower,
      bodyRatio: body / divisor,
      upperRatio: upper / divisor,
      lowerRatio: lower / divisor,
      bullish: candle.close > candle.open,
      bearish: candle.close < candle.open
    };
  }

  function trendBefore(candles, exclusiveIndex, expectedIntervalMs = null) {
    const end = Math.max(0, Math.min(candles.length, exclusiveIndex));
    const start = Math.max(0, end - 6);
    if (
      !hasContinuousTimes(
        candles,
        start,
        end - 1,
        expectedIntervalMs
      )
    ) return 'neutral';
    const sample = candles.slice(start, end).map(candleMetrics);
    if (sample.length < 3) return 'neutral';
    const first = sample[0].close;
    const last = sample[sample.length - 1].close;
    const averageRange = sample.reduce(
      (sum, candle) => sum + candle.range,
      0
    ) / sample.length;
    const netMove = last - first;
    let risingSteps = 0;
    let fallingSteps = 0;
    for (let index = 1; index < sample.length; index += 1) {
      if (sample[index].close > sample[index - 1].close) risingSteps += 1;
      if (sample[index].close < sample[index - 1].close) fallingSteps += 1;
    }
    const threshold = Math.max(averageRange * .65, Math.abs(first) * 1e-8);
    const requiredDirectionalSteps = Math.ceil((sample.length - 1) * .67);
    if (
      netMove >= threshold
      && risingSteps >= requiredDirectionalSteps
      && risingSteps > fallingSteps
    ) return 'up';
    if (
      netMove <= -threshold
      && fallingSteps >= requiredDirectionalSteps
      && fallingSteps > risingSteps
    ) return 'down';
    return 'neutral';
  }

  function hasContinuousTimes(
    candles,
    startIndex,
    endIndex,
    expectedIntervalMs = null
  ) {
    const start = Math.max(0, Number(startIndex) || 0);
    const end = Math.min(candles.length - 1, Number(endIndex));
    if (end <= start) return true;
    const times = candles
      .slice(start, end + 1)
      .map((candle) => Number(candle?.time));
    if (times.every((time) => !Number.isFinite(time))) return true;
    if (times.some((time) => !Number.isFinite(time))) return false;
    const deltas = times.slice(1).map((time, index) => time - times[index]);
    if (deltas.some((delta) => delta <= 0)) return false;
    const suppliedInterval = Number(expectedIntervalMs);
    const expected = Number.isFinite(suppliedInterval) && suppliedInterval > 0
      ? suppliedInterval
      : Math.min(...deltas);
    const tolerance = Math.max(1_000, expected * .02);
    return deltas.every((delta) => Math.abs(delta - expected) <= tolerance);
  }

  function realBodyBounds(candle) {
    return {
      bottom: Math.min(candle.open, candle.close),
      top: Math.max(candle.open, candle.close)
    };
  }

  function pattern(id) {
    return CATALOG[id] || null;
  }

  function detectThreeCandlePattern(candles, index, expectedIntervalMs) {
    if (index < 2) return null;
    if (
      !hasContinuousTimes(
        candles,
        Math.max(0, index - 8),
        index,
        expectedIntervalMs
      )
    ) return null;
    const first = candleMetrics(candles[index - 2]);
    const second = candleMetrics(candles[index - 1]);
    const third = candleMetrics(candles[index]);
    const trend = trendBefore(candles, index - 2, expectedIntervalMs);
    const firstBounds = realBodyBounds(first);
    const secondBounds = realBodyBounds(second);

    const whiteSoldiers = trend === 'down'
      && [first, second, third].every((item) => (
        item.bullish
        && item.bodyRatio >= .55
        && item.upper <= Math.max(item.body * .45, item.range * .08)
      ))
      && second.open > firstBounds.bottom
      && second.open < firstBounds.top
      && third.open > secondBounds.bottom
      && third.open < secondBounds.top
      && second.close > first.close
      && third.close > second.close;
    if (whiteSoldiers) return pattern('three-white-soldiers');

    const blackCrows = trend === 'up'
      && [first, second, third].every((item) => (
        item.bearish
        && item.bodyRatio >= .55
        && item.lower <= Math.max(item.body * .45, item.range * .08)
      ))
      && second.open > firstBounds.bottom
      && second.open < firstBounds.top
      && third.open > secondBounds.bottom
      && third.open < secondBounds.top
      && second.close < first.close
      && third.close < second.close;
    return blackCrows ? pattern('three-black-crows') : null;
  }

  function detectTwoCandlePattern(candles, index, expectedIntervalMs) {
    if (index < 1) return null;
    if (
      !hasContinuousTimes(
        candles,
        Math.max(0, index - 7),
        index,
        expectedIntervalMs
      )
    ) return null;
    const previous = candleMetrics(candles[index - 1]);
    const current = candleMetrics(candles[index]);
    const trend = trendBefore(candles, index - 1, expectedIntervalMs);
    const previousBounds = realBodyBounds(previous);
    const currentBounds = realBodyBounds(current);
    const priceScale = Math.max(
      previous.range,
      current.range,
      Math.abs(previous.open),
      Math.abs(previous.close),
      Math.abs(current.open),
      Math.abs(current.close),
      Number.EPSILON
    );
    const tolerance = priceScale * 1e-9;
    const engulfed = currentBounds.bottom <= previousBounds.bottom + tolerance
      && currentBounds.top >= previousBounds.top - tolerance
      && current.body >= previous.body * 1.05;

    if (
      trend === 'down'
      && previous.bearish
      && current.bullish
      && previous.bodyRatio >= .45
      && current.bodyRatio >= .45
      && engulfed
    ) return pattern('bullish-engulfing');
    if (
      trend === 'up'
      && previous.bullish
      && current.bearish
      && previous.bodyRatio >= .45
      && current.bodyRatio >= .45
      && engulfed
    ) return pattern('bearish-engulfing');

    const contained = currentBounds.bottom >= previousBounds.bottom - tolerance
      && currentBounds.top <= previousBounds.top + tolerance
      && previous.bodyRatio >= .5
      && current.body <= previous.body * .55;
    if (trend === 'down' && previous.bearish && contained) {
      if (current.bodyRatio <= .08) return pattern('bullish-harami-cross');
      if (current.bullish) return pattern('bullish-harami');
    }
    if (trend === 'up' && previous.bullish && contained) {
      if (current.bodyRatio <= .08) return pattern('bearish-harami-cross');
      if (current.bearish) return pattern('bearish-harami');
    }
    return null;
  }

  function detectSingleCandlePattern(candles, index, expectedIntervalMs) {
    const current = candleMetrics(candles[index]);
    if (current.range <= 0) return pattern('doji');
    const trend = hasContinuousTimes(
      candles,
      Math.max(0, index - 6),
      index,
      expectedIntervalMs
    )
      ? trendBefore(candles, index, expectedIntervalMs)
      : 'neutral';
    const doji = current.bodyRatio <= .08;

    if (doji && current.lowerRatio >= .65 && current.upperRatio <= .08) {
      return pattern('dragonfly-doji');
    }
    if (doji && current.upperRatio >= .65 && current.lowerRatio <= .08) {
      return pattern('gravestone-doji');
    }
    if (doji && current.upperRatio >= .32 && current.lowerRatio >= .32) {
      return pattern('long-legged-doji');
    }
    if (doji) return pattern('doji');

    if (
      current.bodyRatio >= .9
      && current.upperRatio <= .05
      && current.lowerRatio <= .05
    ) {
      return pattern(current.bullish ? 'bullish-marubozu' : 'bearish-marubozu');
    }

    const bodyAtTop = current.upperRatio <= .12;
    const bodyAtBottom = current.lowerRatio <= .12;
    const longLower = current.lower >= current.body * 2
      && current.lowerRatio >= .55
      && current.bodyRatio <= .35;
    const longUpper = current.upper >= current.body * 2
      && current.upperRatio >= .55
      && current.bodyRatio <= .35;
    if (bodyAtTop && longLower) {
      if (trend === 'down') return pattern('hammer');
      if (trend === 'up') return pattern('hanging-man');
    }
    if (bodyAtBottom && longUpper) {
      if (trend === 'down') return pattern('inverted-hammer');
      if (trend === 'up') return pattern('shooting-star');
    }

    if (
      current.bodyRatio >= .08
      && current.bodyRatio <= .32
      && current.upperRatio >= .2
      && current.lowerRatio >= .2
      && current.upper >= current.body * .75
      && current.lower >= current.body * .75
    ) return pattern('spinning-top');

    return null;
  }

  function detectCandlestickPattern(
    candles,
    requestedIndex = null,
    options = {}
  ) {
    if (!Array.isArray(candles)) {
      throw new TypeError('Candlestick patterns require an array');
    }
    if (!candles.length) return null;
    const index = requestedIndex === null
      ? candles.length - 1
      : Number(requestedIndex);
    if (!Number.isInteger(index) || index < 0 || index >= candles.length) {
      throw new RangeError('Candlestick pattern index is outside the series');
    }
    const expectedIntervalMs = Number(options?.intervalMs);
    const interval = Number.isFinite(expectedIntervalMs)
      && expectedIntervalMs > 0
      ? expectedIntervalMs
      : null;
    normalizedCandle(candles[index]);
    return detectThreeCandlePattern(candles, index, interval)
      || detectTwoCandlePattern(candles, index, interval)
      || detectSingleCandlePattern(candles, index, interval);
  }

  function candleChangePercent(value) {
    const candle = normalizedCandle(value);
    if (candle.open === 0) return null;
    return ((candle.close - candle.open) / candle.open) * 100;
  }

  return {
    CATALOG,
    candleChangePercent,
    candleMetrics,
    detectCandlestickPattern,
    hasContinuousTimes,
    trendBefore
  };
}));

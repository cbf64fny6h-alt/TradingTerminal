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
      description: 'После снижения продавцы уводили цену вниз, но покупатели вернули её к верхней части диапазона. Нижняя тень не короче двух тел; возможный разворот требует подтверждения.'
    }),
    'hanging-man': Object.freeze({
      id: 'hanging-man',
      name: 'Повешенный',
      direction: 'bearish',
      candles: 1,
      description: 'Та же форма, что у молота, но после роста: внутрисвечное падение показывает уязвимость покупателей, хотя цена восстановилась. Медвежье подтверждение обязательно.'
    }),
    'inverted-hammer': Object.freeze({
      id: 'inverted-hammer',
      name: 'Перевёрнутый молот',
      direction: 'bullish',
      candles: 1,
      description: 'После снижения покупатели заметно поднимали цену, но не удержали максимум. В непрерывном крипторынке вместо классического гэпа проверяется положение у локального минимума; нужно бычье подтверждение.'
    }),
    'shooting-star': Object.freeze({
      id: 'shooting-star',
      name: 'Падающая звезда',
      direction: 'bearish',
      candles: 1,
      description: 'После роста новый максимум был отвергнут, и цена вернулась к нижней части диапазона. В непрерывном крипторынке вместо классического гэпа проверяется положение у локального максимума.'
    }),
    'dragonfly-doji': Object.freeze({
      id: 'dragonfly-doji',
      name: 'Доджи-стрекоза',
      direction: 'neutral',
      candles: 1,
      description: 'Открытие и закрытие почти совпадают у максимума относительно обычной волатильности, верхняя тень мала, нижняя выражена. Значение задают контекст и подтверждение.'
    }),
    'gravestone-doji': Object.freeze({
      id: 'gravestone-doji',
      name: 'Доджи-надгробие',
      direction: 'neutral',
      candles: 1,
      description: 'Открытие и закрытие почти совпадают у минимума относительно обычной волатильности, нижняя тень мала, верхняя выражена. Контекст и подтверждение обязательны.'
    }),
    'long-legged-doji': Object.freeze({
      id: 'long-legged-doji',
      name: 'Длинноногий доджи',
      direction: 'neutral',
      candles: 1,
      description: 'Открытие и закрытие почти равны относительно недавней волатильности, а обе тени длинные. Это сильная внутрисвечная борьба и неопределённость.'
    }),
    'doji': Object.freeze({
      id: 'doji',
      name: 'Доджи',
      direction: 'neutral',
      candles: 1,
      description: 'Разница открытия и закрытия мала относительно среднего диапазона предыдущих свечей. Это потеря направленного импульса, а не самостоятельный сигнал.'
    }),
    'bullish-marubozu': Object.freeze({
      id: 'bullish-marubozu',
      name: 'Бычий марубозу',
      direction: 'bullish',
      candles: 1,
      description: 'Растущее тело длиннее среднего недавнего тела, а обе тени очень короткие. Покупатели контролировали почти весь период; продолжение зависит от контекста.'
    }),
    'bearish-marubozu': Object.freeze({
      id: 'bearish-marubozu',
      name: 'Медвежий марубозу',
      direction: 'bearish',
      candles: 1,
      description: 'Падающее тело длиннее среднего недавнего тела, а обе тени очень короткие. Продавцы контролировали почти весь период; продолжение зависит от контекста.'
    }),
    'spinning-top': Object.freeze({
      id: 'spinning-top',
      name: 'Волчок',
      direction: 'neutral',
      candles: 1,
      description: 'Тело короче среднего недавнего тела; длина теней может различаться. Малое изменение между открытием и закрытием показывает неопределённость и ослабление импульса.'
    }),
    'bullish-engulfing': Object.freeze({
      id: 'bullish-engulfing',
      name: 'Бычье поглощение',
      direction: 'bullish',
      candles: 2,
      description: 'После снижения растущее реальное тело полностью перекрывает предыдущее падающее тело; тени не обязаны перекрываться. Покупатели перехватили краткосрочный контроль.'
    }),
    'bearish-engulfing': Object.freeze({
      id: 'bearish-engulfing',
      name: 'Медвежье поглощение',
      direction: 'bearish',
      candles: 2,
      description: 'После роста падающее реальное тело полностью перекрывает предыдущее растущее тело; тени не обязаны перекрываться. Продавцы перехватили краткосрочный контроль.'
    }),
    'bullish-harami': Object.freeze({
      id: 'bullish-harami',
      name: 'Бычья харами',
      direction: 'bullish',
      candles: 2,
      description: 'После снижения малое тело любого цвета находится внутри предыдущего длинного падающего тела. Направленный импульс сжался, но разворот ещё не подтверждён.'
    }),
    'bearish-harami': Object.freeze({
      id: 'bearish-harami',
      name: 'Медвежья харами',
      direction: 'bearish',
      candles: 2,
      description: 'После роста малое тело любого цвета находится внутри предыдущего длинного растущего тела. Направленный импульс сжался, но разворот ещё не подтверждён.'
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
      description: 'После снижения три растущие свечи закрываются всё выше и около максимумов; открытия лежат внутри или рядом с предыдущими телами. Сокращение тел ослабляет модель.'
    }),
    'three-black-crows': Object.freeze({
      id: 'three-black-crows',
      name: 'Три чёрные вороны',
      direction: 'bearish',
      candles: 3,
      description: 'После роста три падающие свечи закрываются всё ниже и около минимумов; открытия лежат внутри или рядом с предыдущими телами. Сокращение тел ослабляет модель.'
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

  const ADAPTIVE_LOOKBACK = 10;
  const NEAR_LOOKBACK = 5;
  const EXTREME_SHADOW_RANGE_RATIO = .05;
  const OPPOSITE_SHADOW_BODY_RATIO = .25;
  const CLOSE_SHADOW_BODY_RATIO = .1;

  function averageMetric(candles, start, end, selector) {
    const sample = candles.slice(start, end).map(candleMetrics);
    if (!sample.length) return null;
    return sample.reduce((sum, candle) => sum + selector(candle), 0)
      / sample.length;
  }

  function adaptiveCandleSettings(
    candles,
    index,
    expectedIntervalMs = null
  ) {
    if (!Number.isInteger(index) || index < ADAPTIVE_LOOKBACK) return null;
    const longStart = index - ADAPTIVE_LOOKBACK;
    if (
      !hasContinuousTimes(
        candles,
        longStart,
        index,
        expectedIntervalMs
      )
    ) return null;
    const nearStart = index - NEAR_LOOKBACK;
    const averageBody = averageMetric(
      candles,
      longStart,
      index,
      (candle) => candle.body
    );
    const averageRange = averageMetric(
      candles,
      longStart,
      index,
      (candle) => candle.range
    );
    const nearAverageRange = averageMetric(
      candles,
      nearStart,
      index,
      (candle) => candle.range
    );
    if (
      !Number.isFinite(averageBody)
      || !Number.isFinite(averageRange)
      || !Number.isFinite(nearAverageRange)
    ) return null;
    return {
      averageBody,
      averageRange,
      bodyDoji: averageRange * .1,
      bodyLong: averageBody,
      bodyShort: averageBody,
      equal: nearAverageRange * .05,
      far: nearAverageRange * .6,
      near: nearAverageRange * .2,
      shadowVeryShort: averageRange * .1
    };
  }

  function trendBefore(candles, exclusiveIndex, expectedIntervalMs = null) {
    const end = Math.max(0, Math.min(candles.length, exclusiveIndex));
    const start = Math.max(0, end - 8);
    if (
      !hasContinuousTimes(
        candles,
        start,
        end - 1,
        expectedIntervalMs
      )
    ) return 'neutral';
    const sample = candles.slice(start, end).map(candleMetrics);
    if (sample.length < 6) return 'neutral';
    const first = sample[0].close;
    const last = sample[sample.length - 1].close;
    const averageRange = sample.reduce(
      (sum, candle) => sum + candle.range,
      0
    ) / sample.length;
    if (averageRange <= 0) return 'neutral';
    const netMove = last - first;
    const midpoint = (sample.length - 1) / 2;
    const denominator = sample.reduce(
      (sum, _, index) => sum + ((index - midpoint) ** 2),
      0
    );
    const meanClose = sample.reduce(
      (sum, candle) => sum + candle.close,
      0
    ) / sample.length;
    const slope = sample.reduce(
      (sum, candle, index) => (
        sum + (index - midpoint) * (candle.close - meanClose)
      ),
      0
    ) / Math.max(Number.EPSILON, denominator);
    const path = sample.slice(1).reduce(
      (sum, candle, index) => (
        sum + Math.abs(candle.close - sample[index].close)
      ),
      0
    );
    const normalizedMove = slope * (sample.length - 1) / averageRange;
    const efficiency = path > 0 ? Math.abs(netMove) / path : 0;
    if (
      normalizedMove >= .75
      && netMove >= averageRange * .75
      && efficiency >= .35
    ) return 'up';
    if (
      normalizedMove <= -.75
      && netMove <= -averageRange * .75
      && efficiency >= .35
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

  function machineTolerance(candles, index) {
    const start = Math.max(0, index - ADAPTIVE_LOOKBACK);
    const scale = candles.slice(start, index + 1).reduce(
      (maximum, candle) => Math.max(
        maximum,
        Math.abs(Number(candle?.open) || 0),
        Math.abs(Number(candle?.high) || 0),
        Math.abs(Number(candle?.low) || 0),
        Math.abs(Number(candle?.close) || 0)
      ),
      1
    );
    return Number.EPSILON * 16 * scale;
  }

  function comparisonTolerance(candles, index, tickSize = null) {
    const suppliedTick = Number(tickSize);
    const tickTolerance = Number.isFinite(suppliedTick) && suppliedTick > 0
      ? suppliedTick / 2
      : 0;
    return Math.max(tickTolerance, machineTolerance(candles, index));
  }

  function pattern(id) {
    return CATALOG[id] || null;
  }

  function detectThreeCandlePattern(
    candles,
    index,
    expectedIntervalMs,
    tickSize
  ) {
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
    const settings = [
      adaptiveCandleSettings(candles, index - 2, expectedIntervalMs),
      adaptiveCandleSettings(candles, index - 1, expectedIntervalMs),
      adaptiveCandleSettings(candles, index, expectedIntervalMs)
    ];
    if (settings.some((value) => !value)) return null;
    const priceTolerance = comparisonTolerance(candles, index, tickSize);
    const metricTolerance = machineTolerance(candles, index);
    const firstBounds = realBodyBounds(first);
    const secondBounds = realBodyBounds(second);
    const bodiesDoNotStall = (
      second.body + settings[0].far + metricTolerance >= first.body
      && third.body + settings[1].far + metricTolerance >= second.body
    );
    const whiteOpenWithinOrNear = (open, bounds, near) => (
      open >= bounds.bottom - priceTolerance
      && open <= bounds.top + near + priceTolerance
    );
    const blackOpenWithinOrNear = (open, bounds, near) => (
      open >= bounds.bottom - near - priceTolerance
      && open <= bounds.top + priceTolerance
    );

    const whiteSoldiers = trend === 'down'
      && [first, second, third].every((item, itemIndex) => (
        item.bullish
        && item.body + metricTolerance >= settings[itemIndex].bodyShort
        && item.upper
          < settings[itemIndex].shadowVeryShort - metricTolerance
        && item.upper
          <= item.body * CLOSE_SHADOW_BODY_RATIO + metricTolerance
      ))
      && whiteOpenWithinOrNear(second.open, firstBounds, settings[0].near)
      && whiteOpenWithinOrNear(third.open, secondBounds, settings[1].near)
      && second.close > first.close
      && third.close > second.close
      && bodiesDoNotStall;
    if (whiteSoldiers) return pattern('three-white-soldiers');

    const blackCrows = trend === 'up'
      && [first, second, third].every((item, itemIndex) => (
        item.bearish
        && item.body + metricTolerance >= settings[itemIndex].bodyShort
        && item.lower
          < settings[itemIndex].shadowVeryShort - metricTolerance
        && item.lower
          <= item.body * CLOSE_SHADOW_BODY_RATIO + metricTolerance
      ))
      && blackOpenWithinOrNear(second.open, firstBounds, settings[0].near)
      && blackOpenWithinOrNear(third.open, secondBounds, settings[1].near)
      && second.close < first.close
      && third.close < second.close
      && bodiesDoNotStall;
    return blackCrows ? pattern('three-black-crows') : null;
  }

  function detectTwoCandlePattern(
    candles,
    index,
    expectedIntervalMs,
    tickSize
  ) {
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
    const priceTolerance = comparisonTolerance(candles, index, tickSize);
    const metricTolerance = machineTolerance(candles, index);
    const engulfed = currentBounds.bottom
        <= previousBounds.bottom + priceTolerance
      && currentBounds.top >= previousBounds.top - priceTolerance
      && (
        currentBounds.bottom < previousBounds.bottom - priceTolerance
        || currentBounds.top > previousBounds.top + priceTolerance
      );

    if (
      trend === 'down'
      && previous.bearish
      && current.bullish
      && engulfed
    ) return pattern('bullish-engulfing');
    if (
      trend === 'up'
      && previous.bullish
      && current.bearish
      && engulfed
    ) return pattern('bearish-engulfing');

    const previousSettings = adaptiveCandleSettings(
      candles,
      index - 1,
      expectedIntervalMs
    );
    const currentSettings = adaptiveCandleSettings(
      candles,
      index,
      expectedIntervalMs
    );
    if (!previousSettings || !currentSettings) return null;
    const contained = currentBounds.bottom
        >= previousBounds.bottom - priceTolerance
      && currentBounds.top <= previousBounds.top + priceTolerance
      && previous.body > previousSettings.bodyLong + metricTolerance
      && current.body <= currentSettings.bodyShort + metricTolerance
      && current.body < previous.body - metricTolerance;
    if (trend === 'down' && previous.bearish && contained) {
      if (current.body <= currentSettings.bodyDoji + metricTolerance) {
        return pattern('bullish-harami-cross');
      }
      return pattern('bullish-harami');
    }
    if (trend === 'up' && previous.bullish && contained) {
      if (current.body <= currentSettings.bodyDoji + metricTolerance) {
        return pattern('bearish-harami-cross');
      }
      return pattern('bearish-harami');
    }
    return null;
  }

  function detectSingleCandlePattern(
    candles,
    index,
    expectedIntervalMs,
    tickSize
  ) {
    const current = candleMetrics(candles[index]);
    const settings = adaptiveCandleSettings(
      candles,
      index,
      expectedIntervalMs
    );
    if (!settings) return null;
    const priceTolerance = comparisonTolerance(candles, index, tickSize);
    const metricTolerance = machineTolerance(candles, index);
    if (current.range <= 0) return pattern('doji');
    const trend = hasContinuousTimes(
      candles,
      Math.max(0, index - 6),
      index,
      expectedIntervalMs
    )
      ? trendBefore(candles, index, expectedIntervalMs)
      : 'neutral';
    const doji = current.body <= settings.bodyDoji + metricTolerance;
    const adaptiveVeryShortUpper = current.upper
      < settings.shadowVeryShort - metricTolerance;
    const adaptiveVeryShortLower = current.lower
      < settings.shadowVeryShort - metricTolerance;
    const upperAtExtreme = adaptiveVeryShortUpper
      && current.upper
        <= current.range * EXTREME_SHADOW_RANGE_RATIO + metricTolerance;
    const lowerAtExtreme = adaptiveVeryShortLower
      && current.lower
        <= current.range * EXTREME_SHADOW_RANGE_RATIO + metricTolerance;
    const substantialShadow = settings.averageRange * .5;
    const longLeg = settings.averageRange * .3;

    if (
      doji
      && upperAtExtreme
      && current.lower >= Math.max(current.body * 2, substantialShadow)
    ) {
      return pattern('dragonfly-doji');
    }
    if (
      doji
      && lowerAtExtreme
      && current.upper >= Math.max(current.body * 2, substantialShadow)
    ) {
      return pattern('gravestone-doji');
    }
    if (
      doji
      && current.upper >= Math.max(current.body, longLeg)
      && current.lower >= Math.max(current.body, longLeg)
    ) {
      return pattern('long-legged-doji');
    }
    if (doji) return pattern('doji');

    if (
      current.body > settings.bodyLong + metricTolerance
      && upperAtExtreme
      && lowerAtExtreme
    ) {
      return pattern(current.bullish ? 'bullish-marubozu' : 'bearish-marubozu');
    }

    const previous = index > 0 ? candleMetrics(candles[index - 1]) : null;
    const previousSettings = index > 0
      ? adaptiveCandleSettings(
        candles,
        index - 1,
        expectedIntervalMs
      )
      : null;
    const shortBody = current.body < settings.bodyShort - metricTolerance;
    const longLower = current.lower + metricTolerance >= current.body * 2;
    const longUpper = current.upper + metricTolerance >= current.body * 2;
    const littleUpper = adaptiveVeryShortUpper
      && current.upper
        <= current.body * OPPOSITE_SHADOW_BODY_RATIO + metricTolerance;
    const littleLower = adaptiveVeryShortLower
      && current.lower
        <= current.body * OPPOSITE_SHADOW_BODY_RATIO + metricTolerance;
    const bodyBottom = Math.min(current.open, current.close);
    const bodyTop = Math.max(current.open, current.close);
    const nearPriorLow = previous && previousSettings
      && bodyBottom <= previous.low + previousSettings.near + priceTolerance;
    const nearPriorHigh = previous && previousSettings
      && bodyTop >= previous.high - previousSettings.near - priceTolerance;
    if (shortBody && littleUpper && longLower) {
      if (trend === 'down' && nearPriorLow) return pattern('hammer');
      if (trend === 'up' && nearPriorHigh) return pattern('hanging-man');
    }
    if (shortBody && littleLower && longUpper) {
      if (trend === 'down' && nearPriorLow) return pattern('inverted-hammer');
      if (trend === 'up' && nearPriorHigh) return pattern('shooting-star');
    }

    if (shortBody) return pattern('spinning-top');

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
    const suppliedTickSize = Number(options?.tickSize);
    const tickSize = Number.isFinite(suppliedTickSize) && suppliedTickSize > 0
      ? suppliedTickSize
      : null;
    normalizedCandle(candles[index]);
    return detectThreeCandlePattern(candles, index, interval, tickSize)
      || detectTwoCandlePattern(candles, index, interval, tickSize)
      || detectSingleCandlePattern(candles, index, interval, tickSize);
  }

  function candleChangePercent(value) {
    const candle = normalizedCandle(value);
    if (candle.open === 0) return null;
    return ((candle.close - candle.open) / candle.open) * 100;
  }

  return {
    ADAPTIVE_LOOKBACK,
    CATALOG,
    adaptiveCandleSettings,
    candleChangePercent,
    candleMetrics,
    detectCandlestickPattern,
    hasContinuousTimes,
    trendBefore
  };
}));

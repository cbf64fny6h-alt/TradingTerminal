(function exposeIndicatorMath(root, factory) {
  'use strict';

  const indicatorMath = Object.freeze(factory());
  if (typeof module === 'object' && module?.exports) {
    module.exports = indicatorMath;
  }
  if (root && typeof root === 'object') {
    Object.defineProperty(root, 'CryptETIndicatorMath', {
      configurable: false,
      enumerable: false,
      value: indicatorMath,
      writable: false
    });
  }
}(typeof globalThis === 'object' ? globalThis : this, function createIndicatorMath() {
  'use strict';

  function positivePeriod(value) {
    const period = Number(value);
    if (!Number.isInteger(period) || period < 1) {
      throw new TypeError('Indicator period must be a positive integer');
    }
    return period;
  }

  function finiteValues(values) {
    if (!Array.isArray(values)) {
      throw new TypeError('Indicator values must be an array');
    }
    return values.map((value) => {
      const numeric = Number(value);
      if (!Number.isFinite(numeric)) {
        throw new TypeError('Indicator values must be finite numbers');
      }
      return numeric;
    });
  }

  function simpleMovingAverage(values, requestedPeriod) {
    const period = positivePeriod(requestedPeriod);
    const normalized = finiteValues(values);
    const result = Array(normalized.length).fill(null);
    let sum = 0;
    normalized.forEach((value, index) => {
      sum += value;
      if (index >= period) sum -= normalized[index - period];
      if (index + 1 >= period) result[index] = sum / period;
    });
    return result;
  }

  function exponentialMovingAverage(values, requestedPeriod) {
    const period = positivePeriod(requestedPeriod);
    const normalized = finiteValues(values);
    const result = Array(normalized.length).fill(null);
    if (normalized.length < period) return result;

    let previous = normalized
      .slice(0, period)
      .reduce((sum, value) => sum + value, 0) / period;
    result[period - 1] = previous;
    const multiplier = 2 / (period + 1);
    for (let index = period; index < normalized.length; index += 1) {
      previous = (normalized[index] - previous) * multiplier + previous;
      result[index] = previous;
    }
    return result;
  }

  function bollingerBands(values, requestedPeriod = 20, deviations = 2) {
    const period = positivePeriod(requestedPeriod);
    const multiplier = Number(deviations);
    if (!Number.isFinite(multiplier) || multiplier <= 0) {
      throw new TypeError('Bollinger deviations must be a positive number');
    }
    const normalized = finiteValues(values);
    const average = simpleMovingAverage(normalized, period);
    return average.map((mean, index) => {
      if (mean === null) return null;
      const sample = normalized.slice(index - period + 1, index + 1);
      const variance = sample.reduce(
        (sum, value) => sum + ((value - mean) ** 2),
        0
      ) / period;
      const deviation = Math.sqrt(variance) * multiplier;
      return {
        upper: mean + deviation,
        middle: mean,
        lower: mean - deviation
      };
    });
  }

  function parabolicSar(candles, step = 0.02, maximum = 0.2) {
    if (!Array.isArray(candles)) {
      throw new TypeError('SAR candles must be an array');
    }
    const accelerationStep = Number(step);
    const accelerationMaximum = Number(maximum);
    if (
      !Number.isFinite(accelerationStep)
      || !Number.isFinite(accelerationMaximum)
      || accelerationStep <= 0
      || accelerationStep > accelerationMaximum
      || accelerationMaximum > 1
    ) {
      throw new TypeError('SAR requires 0 < step <= maximum <= 1');
    }
    if (!candles.length) return [];
    if (candles.length === 1) return [null];

    const normalized = candles.map((candle) => {
      const high = Number(candle?.high);
      const low = Number(candle?.low);
      const close = Number(candle?.close);
      if (
        !Number.isFinite(high)
        || !Number.isFinite(low)
        || !Number.isFinite(close)
        || low > high
      ) {
        throw new TypeError('SAR candles must contain valid high, low and close values');
      }
      return { high, low, close };
    });

    let rising = normalized[1].close >= normalized[0].close;
    let current = rising ? normalized[0].low : normalized[0].high;
    let extreme = rising ? normalized[0].high : normalized[0].low;
    let acceleration = accelerationStep;
    const result = [current];

    for (let index = 1; index < normalized.length; index += 1) {
      const candle = normalized[index];
      let candidate = current + acceleration * (extreme - current);
      if (rising) {
        candidate = Math.min(candidate, normalized[index - 1].low);
        if (index > 1) candidate = Math.min(candidate, normalized[index - 2].low);
        if (candle.low < candidate) {
          rising = false;
          candidate = extreme;
          extreme = candle.low;
          acceleration = accelerationStep;
        } else if (candle.high > extreme) {
          extreme = candle.high;
          acceleration = Math.min(
            acceleration + accelerationStep,
            accelerationMaximum
          );
        }
      } else {
        candidate = Math.max(candidate, normalized[index - 1].high);
        if (index > 1) candidate = Math.max(candidate, normalized[index - 2].high);
        if (candle.high > candidate) {
          rising = true;
          candidate = extreme;
          extreme = candle.high;
          acceleration = accelerationStep;
        } else if (candle.low < extreme) {
          extreme = candle.low;
          acceleration = Math.min(
            acceleration + accelerationStep,
            accelerationMaximum
          );
        }
      }
      current = candidate;
      result.push(current);
    }
    return result;
  }

  function averageValueLine(candles) {
    if (!Array.isArray(candles)) {
      throw new TypeError('AVL candles must be an array');
    }
    let priceVolume = 0;
    let cumulativeVolume = 0;
    let session = '';
    return candles.map((candle) => {
      const time = Number(candle?.time);
      const high = Number(candle?.high);
      const low = Number(candle?.low);
      const close = Number(candle?.close);
      const volume = Number(candle?.volume ?? 0);
      if (
        !Number.isFinite(time)
        || !Number.isFinite(high)
        || !Number.isFinite(low)
        || !Number.isFinite(close)
        || !Number.isFinite(volume)
        || volume < 0
      ) {
        throw new TypeError('AVL candles must contain valid OHLCV values');
      }
      const nextSession = new Date(time).toISOString().slice(0, 10);
      if (nextSession !== session) {
        session = nextSession;
        priceVolume = 0;
        cumulativeVolume = 0;
      }
      priceVolume += ((high + low + close) / 3) * volume;
      cumulativeVolume += volume;
      return cumulativeVolume > 0 ? priceVolume / cumulativeVolume : null;
    });
  }

  function calculateFullIndicatorSeries(candles) {
    if (!Array.isArray(candles) || !candles.length) return null;
    const closes = candles.map((item) => Number(item.close));
    const bands = bollingerBands(closes, 20, 2);
    return {
      ma: simpleMovingAverage(closes, 20),
      ema: exponentialMovingAverage(closes, 20),
      boll_upper: bands.map((item) => item?.upper ?? null),
      boll_middle: bands.map((item) => item?.middle ?? null),
      boll_lower: bands.map((item) => item?.lower ?? null),
      sar: parabolicSar(candles),
      avl: averageValueLine(candles)
    };
  }

  return {
    averageValueLine,
    bollingerBands,
    calculateFullIndicatorSeries,
    exponentialMovingAverage,
    parabolicSar,
    simpleMovingAverage
  };
}));

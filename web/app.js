(() => {
  'use strict';

  const API_BASE = '/api';
  const REQUEST_TIMEOUT_MS = 12_000;
  const REALTIME_POLL_MS = 5_000;
  const EVENTS_POLL_MS = 10_000;
  const DEFAULT_MARKET_POLL_MS = 2_000;
  const ORDER_BOOK_POLL_MS = 2_000;
  const FUNDING_POLL_MS = 30_000;
  const TRADE_HISTORY_POLL_MS = 10_000;
  const WATCHLIST_POLL_MS = 30_000;
  const CHART_HISTORY_LIMIT = 600;
  const COPY_SIGNAL_PAGE_SIZE = 9;
  const TERMINAL_SYMBOLS = [
    { symbol: 'BTCUSDT', coin: 'BTC', glyph: '₿', icon: '/assets/coins/btc.svg', base: 67420, change: 2.41 },
    { symbol: 'ETHUSDT', coin: 'ETH', glyph: 'Ξ', icon: '/assets/coins/eth.svg', base: 3510, change: 1.18 },
    { symbol: 'SOLUSDT', coin: 'SOL', glyph: 'S', icon: '/assets/coins/sol.svg', base: 148.6, change: 4.09 },
    { symbol: 'XRPUSDT', coin: 'XRP', glyph: 'X', icon: '/assets/coins/xrp.svg', base: .5742, change: -1.26 },
    { symbol: 'ADAUSDT', coin: 'ADA', glyph: 'A', icon: '/assets/coins/ada.svg', base: .4451, change: .82 },
    { symbol: 'DOGEUSDT', coin: 'DOGE', glyph: 'Ð', icon: '/assets/coins/doge.svg', base: .1345, change: -2.06 },
    { symbol: 'LINKUSDT', coin: 'LINK', glyph: '⬡', icon: '/assets/coins/link.svg', base: 14.72, change: 3.12 },
    { symbol: 'LTCUSDT', coin: 'LTC', glyph: 'Ł', icon: '/assets/coins/ltc.svg', base: 72.58, change: .39 },
    { symbol: 'TRXUSDT', coin: 'TRX', glyph: 'T', icon: '/assets/coins/trx.svg', base: .1342, change: .61 }
  ];

  const DEFAULT_CONFIG = {
    mode: 'paper',
    exchange: 'bingx',
    poll_interval_seconds: 15,
    global_leverage: 3,
    global_order_usdt: 25,
    pairs: {
      BTCUSDT: { enabled: true, leverage: null, order_usdt: null },
      ETHUSDT: { enabled: true, leverage: null, order_usdt: null },
      XRPUSDT: { enabled: true, leverage: null, order_usdt: null },
      ADAUSDT: { enabled: true, leverage: null, order_usdt: null },
      SOLUSDT: { enabled: true, leverage: null, order_usdt: null },
      DOGEUSDT: { enabled: true, leverage: null, order_usdt: null },
      LTCUSDT: { enabled: true, leverage: null, order_usdt: null },
      TRXUSDT: { enabled: true, leverage: null, order_usdt: null },
      LINKUSDT: { enabled: true, leverage: null, order_usdt: null }
    },
    risk: {
      max_position_usdt: 100,
      max_total_exposure_usdt: 300,
      max_daily_loss_usdt: 50,
      max_open_positions: 3,
      max_leverage: 10,
      max_slippage_percent: 0.5,
      max_signal_age_seconds: 180
    }
  };

  const state = {
    config: clone(DEFAULT_CONFIG),
    status: null,
    signals: [],
    positions: [],
    orders: [],
    balances: [],
    accountSummary: null,
    profile: { first_name: '', last_name: '', avatar_data_url: null },
    pendingProfileAvatar: undefined,
    events: [],
    cryptetConfigured: false,
    cryptetPremium: null,
    pendingSpotOrder: null,
    pendingManualOrder: null,
    pendingTradeAction: null,
    pendingProtection: null,
    deleteCredentialTarget: 'exchange',
    realtimeTimer: null,
    eventsTimer: null,
    marketTimer: null,
    orderBookTimer: null,
    fundingTimer: null,
    tradeHistoryTimer: null,
    watchlistTimer: null,
    isRefreshing: false,
    serverOfflineNotified: false,
    appScreen: 'manual',
    terminalView: 'manual',
    manualMarket: 'futures',
    manualSymbol: 'BTCUSDT',
    manualTimeframe: '15m',
    manualCandles: [],
    manualIndicators: null,
    manualMarketIsDemo: true,
    marketQuotes: new Map(),
    manualOrderBook: null,
    manualFunding: null,
    manualTradingCosts: null,
    manualTradeHistory: [],
    manualCandleRevision: 0,
    copyCandleRevision: 0,
    manualGapBackfill: null,
    copyGapBackfill: null,
    positionMarketContexts: new Map(),
    instrumentSpecs: { futures: new Map(), spot: new Map() },
    savedManualLeverage: null,
    activeIndicators: new Set(),
    chartPointerIndex: null,
    manualCandleInspectorIndex: null,
    manualCandleInspectorPointerInside: false,
    manualCandleInspectorSelectTimer: null,
    manualCandleInspectorCloseTimer: null,
    manualCandleInspectorPendingIndex: null,
    manualLayout: { columnPercent: 64, rowPercent: 66 },
    manualViewport: { visibleCount: 100, offsetFromLatest: 0, followLive: true },
    copyViewport: { visibleCount: 100, offsetFromLatest: 0, followLive: true },
    chartDrag: null,
    chartRefreshMs: DEFAULT_MARKET_POLL_MS,
    marketSubscriptionsReady: false,
    sidebarCollapsed: false,
    uiPreferencesLoaded: false,
    uiPreferencesWrite: Promise.resolve(null),
    uiPreferencesErrorNotified: false,
    marketRequestInFlight: false,
    lastMarketUpdateAt: null,
    copyArms: new Map(),
    activeCopySymbol: null,
    activeCopySourceId: null,
    copyHistory: new Map(),
    copySignalCards: [],
    copyActivity: { server_time: null, positions: [], orders: [], history: [] },
    copyActivityTab: 'positions',
    expandedCopyHistorySignals: new Set(),
    copyActivityRenderSignature: null,
    copySignalPage: 0,
    flippedCopySignals: new Set(),
    pendingCopyArmSymbols: new Set(),
    copySignalRenderSignature: null,
    copyCountdownTimer: null,
    pendingCopyForceClose: null,
    copyCandles: [],
    terminalInitialized: false
  };

  const $ = (id) => document.getElementById(id);
  const numberFormatter = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 8 });
  const moneyFormatter = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const signalCardMath = globalThis.CryptETSignalCards;
  if (!signalCardMath) throw new Error('Модуль карточек сигналов не загружен');

  class ApiError extends Error {
    constructor(message, status = 0) {
      super(message);
      this.name = 'ApiError';
      this.status = status;
    }
  }

  /*
   * A single market-data seam for the UI. Today it polls the read-only candle
   * endpoint; a WebSocket/SSE transport can replace these two methods without
   * changing chart, viewport or order-ticket code.
   */
  class MarketDataAdapter {
    constructor() {
      this.source = null;
      this.subscriptionGeneration = 0;
    }

    async snapshot({ symbol, interval, market = 'futures', limit = CHART_HISTORY_LIMIT }) {
      const payload = await api(
        `/market/candles?symbol=${encodeURIComponent(symbol)}&interval=${encodeURIComponent(interval)}&market=${encodeURIComponent(market)}&limit=${limit}`,
        { timeout: 7_000 }
      );
      const candles = validCandles(payload);
      return {
        candles,
        symbol: normalizeSymbol(payload?.symbol || symbol),
        market: String(payload?.market || market),
        indicators: normalizeIndicatorSeries(payload, candles)
      };
    }

    async latest({ symbol, interval, market = 'futures', limit = 4 }) {
      return this.snapshot({ symbol, interval, market, limit });
    }

    merge(existing, incoming, maximum = Math.max(CHART_HISTORY_LIMIT, existing.length)) {
      const oldLatest = existing[existing.length - 1]?.time ?? -Infinity;
      const byTime = new Map(existing.map((candle) => [candle.time, candle]));
      incoming.forEach((candle) => byTime.set(candle.time, candle));
      const merged = [...byTime.values()].sort((a, b) => a.time - b.time);
      const appended = incoming.filter((candle) => candle.time > oldLatest).length;
      return {
        candles: merged.slice(-maximum),
        appended
      };
    }

    closeStream() {
      this.subscriptionGeneration += 1;
      if (this.source) this.source.close();
      this.source = null;
    }

    subscribe({ symbol, interval, market = 'futures' }, handlers = {}) {
      this.closeStream();
      if (typeof window.EventSource !== 'function') return false;
      const generation = this.subscriptionGeneration;
      const url = `${API_BASE}/market/stream?symbol=${encodeURIComponent(symbol)}&interval=${encodeURIComponent(interval)}&market=${encodeURIComponent(market)}`;
      const source = new window.EventSource(url, { withCredentials: true });
      this.source = source;
      const parse = (event) => {
        if (generation !== this.subscriptionGeneration || this.source !== source) return null;
        try { return JSON.parse(event.data); } catch (_) { return null; }
      };
      const matches = (payload) => (
        payload
        && normalizeSymbol(payload.symbol || symbol) === normalizeSymbol(symbol)
        && String(payload.interval || interval) === interval
        && String(payload.market || market) === market
      );
      source.addEventListener('status', (event) => {
        const payload = parse(event);
        if (matches(payload)) handlers.onStatus?.(payload.status, payload);
      });
      source.addEventListener('candle', (event) => {
        const payload = parse(event);
        if (!matches(payload)) return;
        const candle = normalizeCandle(payload.candle);
        if (candle && [candle.time, candle.open, candle.high, candle.low, candle.close].every(Number.isFinite)) {
          handlers.onCandle?.(candle, payload);
        }
      });
      source.addEventListener('ticker', (event) => {
        const payload = parse(event);
        if (matches(payload) && payload.ticker && typeof payload.ticker === 'object') handlers.onTicker?.(payload.ticker, payload);
      });
      source.onerror = () => {
        if (generation === this.subscriptionGeneration && this.source === source) handlers.onStatus?.('reconnecting', null);
      };
      return true;
    }
  }

  const marketData = new MarketDataAdapter();

  function clone(value) {
    return JSON.parse(JSON.stringify(value));
  }

  function firstDefined(object, keys, fallback = null) {
    if (!object || typeof object !== 'object') return fallback;
    for (const key of keys) {
      if (object[key] !== undefined && object[key] !== null && object[key] !== '') return object[key];
    }
    return fallback;
  }

  function finiteNumber(value, fallback = 0) {
    const parsed = typeof value === 'number' ? value : Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  }

  function nullableNumber(value) {
    if (value === null || value === undefined || value === '') return null;
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : null;
  }

  function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>'"]/g, (char) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'
    })[char]);
  }

  function redact(value) {
    let text = String(value ?? 'Неизвестная ошибка');
    const secretValues = [
      $('apiKeyInput')?.value,
      $('apiSecretInput')?.value,
      $('cryptetPasswordInput')?.value
    ].filter((item) => typeof item === 'string' && item.length >= 4);

    for (const secret of secretValues) text = text.split(secret).join('[скрыто]');
    return text
      .replace(/((?:api[_\s-]?(?:key|secret)|password|cookie|token)\s*[:=]\s*)[^\s,;]+/gi, '$1[скрыто]')
      .slice(0, 500);
  }

  async function api(path, options = {}) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), options.timeout ?? REQUEST_TIMEOUT_MS);
    const method = (options.method || 'GET').toUpperCase();
    const headers = { Accept: 'application/json' };
    if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) headers['X-Terminal-Request'] = '1';
    const request = {
      method,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: controller.signal,
      headers
    };

    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      request.body = JSON.stringify(options.body);
    }

    try {
      const response = await fetch(`${API_BASE}${path}`, request);
      const contentType = response.headers.get('content-type') || '';
      let data = null;

      if (response.status !== 204) {
        data = contentType.includes('application/json')
          ? await response.json().catch(() => null)
          : await response.text().catch(() => '');
      }

      if (!response.ok) {
        const message = typeof data === 'string'
          ? data
          : firstDefined(data, ['message', 'detail', 'error'], `HTTP ${response.status}`);
        throw new ApiError(redact(message || `HTTP ${response.status}`), response.status);
      }

      return data ?? {};
    } catch (error) {
      if (error?.name === 'AbortError') throw new ApiError('Сервер не ответил вовремя');
      if (error instanceof ApiError) throw error;
      throw new ApiError(redact(error?.message || 'Не удалось связаться с локальным сервером'));
    } finally {
      window.clearTimeout(timeout);
    }
  }

  function normalizeConfig(raw) {
    const input = raw && typeof raw === 'object' ? raw : {};
    const riskInput = input.risk && typeof input.risk === 'object' ? input.risk : {};
    const pairInput = input.pairs && typeof input.pairs === 'object' && !Array.isArray(input.pairs)
      ? input.pairs
      : DEFAULT_CONFIG.pairs;
    const pairs = {};

    for (const [rawSymbol, rawSettings] of Object.entries(pairInput)) {
      const symbol = normalizeSymbol(rawSymbol);
      if (!symbol) continue;
      const settings = rawSettings && typeof rawSettings === 'object' ? rawSettings : {};
      pairs[symbol] = {
        enabled: Boolean(settings.enabled),
        leverage: nullableNumber(settings.leverage),
        order_usdt: nullableNumber(firstDefined(settings, ['order_usdt', 'amount_usdt'], null))
      };
    }

    return {
      mode: ['paper', 'testnet', 'live'].includes(input.mode) ? input.mode : DEFAULT_CONFIG.mode,
      exchange: 'bingx',
      poll_interval_seconds: finiteNumber(input.poll_interval_seconds, DEFAULT_CONFIG.poll_interval_seconds),
      global_leverage: finiteNumber(input.global_leverage, DEFAULT_CONFIG.global_leverage),
      global_order_usdt: finiteNumber(input.global_order_usdt, DEFAULT_CONFIG.global_order_usdt),
      pairs,
      risk: {
        max_position_usdt: finiteNumber(riskInput.max_position_usdt, DEFAULT_CONFIG.risk.max_position_usdt),
        max_total_exposure_usdt: finiteNumber(riskInput.max_total_exposure_usdt, DEFAULT_CONFIG.risk.max_total_exposure_usdt),
        max_daily_loss_usdt: finiteNumber(riskInput.max_daily_loss_usdt, DEFAULT_CONFIG.risk.max_daily_loss_usdt),
        max_open_positions: finiteNumber(riskInput.max_open_positions, DEFAULT_CONFIG.risk.max_open_positions),
        max_leverage: finiteNumber(riskInput.max_leverage, DEFAULT_CONFIG.risk.max_leverage),
        max_slippage_percent: finiteNumber(riskInput.max_slippage_percent, DEFAULT_CONFIG.risk.max_slippage_percent),
        max_signal_age_seconds: finiteNumber(riskInput.max_signal_age_seconds, DEFAULT_CONFIG.risk.max_signal_age_seconds)
      }
    };
  }

  function configPayload(config) {
    const normalized = normalizeConfig(config);
    return {
      mode: normalized.mode,
      exchange: 'bingx',
      poll_interval_seconds: normalized.poll_interval_seconds,
      global_leverage: normalized.global_leverage,
      global_order_usdt: normalized.global_order_usdt,
      pairs: normalized.pairs,
      risk: normalized.risk
    };
  }

  function normalizeSymbol(value) {
    return String(value ?? '').trim().toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 20);
  }

  function itemsFrom(payload) {
    if (Array.isArray(payload)) return payload;
    if (Array.isArray(payload?.items)) return payload.items;
    if (Array.isArray(payload?.data)) return payload.data;
    return [];
  }

  function parseDate(value) {
    if (value === null || value === undefined || value === '') return null;
    let candidate = value;
    if (typeof value === 'number' || /^\d+(?:\.\d+)?$/.test(String(value))) {
      const number = Number(value);
      candidate = number < 1e12 ? number * 1000 : number;
    }
    const date = new Date(candidate);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function formatDateTime(value, includeSeconds = false) {
    const date = parseDate(value);
    if (!date) return '—';
    return new Intl.DateTimeFormat('ru-RU', {
      day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit',
      second: includeSeconds ? '2-digit' : undefined
    }).format(date);
  }

  function relativeTime(value) {
    const date = parseDate(value);
    if (!date) return 'нет данных';
    const seconds = Math.round((Date.now() - date.getTime()) / 1000);
    if (seconds < 5) return 'только что';
    if (seconds < 60) return `${seconds} сек назад`;
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes} мин назад`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours} ч назад`;
    return formatDateTime(date);
  }

  function formatNumber(value, fallback = '—') {
    const number = Number(value);
    return Number.isFinite(number) ? numberFormatter.format(number) : fallback;
  }

  function formatOptionalNumber(value, fallback = '—') {
    return nullableNumber(value) === null ? fallback : formatNumber(value, fallback);
  }

  function formatMoney(value, signed = false) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    const prefix = signed && number > 0 ? '+' : '';
    return `${prefix}${moneyFormatter.format(number)} USDT`;
  }

  function setText(id, value) {
    const node = $(id);
    if (node) node.textContent = value;
  }

  function setIndicator(id, type) {
    const node = $(id);
    if (!node) return;
    node.className = `status-indicator is-${type}`;
  }

  function modeLabel(mode) {
    return ({ paper: 'Paper', testnet: 'Testnet', live: 'Live' })[mode] || 'Paper';
  }

  function renderMode(mode) {
    if ($('modeSelect')) $('modeSelect').value = mode;
    const banner = $('modeBanner');
    if (!banner) return;
    banner.className = `mode-banner is-${mode}`;
    if (mode === 'live') {
      setText('modeBannerTitle', 'Live trading');
      setText('modeBannerText', 'Все подтверждённые действия могут затронуть реальные средства на BingX.');
    } else if (mode === 'testnet') {
      setText('modeBannerTitle', 'BingX Testnet');
      setText('modeBannerText', 'Ордера отправляются в тестовую среду BingX и не затрагивают реальные средства.');
    } else {
      setText('modeBannerTitle', 'Paper trading');
      setText('modeBannerText', 'Ордера симулируются локально, реальные средства не затрагиваются.');
    }
    $('credentialsLivePanel').hidden = mode !== 'live';
    if ($('runtimeModeSelect')) $('runtimeModeSelect').value = mode;
    if ($('runtimeLivePanel')) $('runtimeLivePanel').hidden = mode !== 'live';
    const badge = $('terminalModeBadge');
    if (badge) {
      badge.textContent = mode === 'live' ? 'LIVE' : mode === 'testnet' ? 'VST / TESTNET' : 'PAPER';
      badge.className = `market-mode-badge${mode === 'live' ? ' is-live' : mode === 'testnet' ? ' is-testnet' : ''}`;
    }
  }

  function sourceStatePresentation(value, error) {
    const normalized = String(value ?? '').toLowerCase();
    if (error || ['error', 'failed', 'offline', 'disconnected'].includes(normalized)) return ['Ошибка источника', 'bad'];
    if (['ok', 'online', 'connected', 'ready', 'active'].includes(normalized)) return ['Источник доступен', 'good'];
    if (['polling', 'connecting', 'loading', 'starting'].includes(normalized)) return ['Подключение…', 'warning'];
    if (['stale', 'delayed'].includes(normalized)) return ['Данные устарели', 'warning'];
    return [value ? String(value) : 'Нет данных', 'neutral'];
  }

  function renderStatus(status) {
    state.status = status && typeof status === 'object' ? status : {};
    const source = state.status.source || {};
    const exchange = state.status.exchange || {};
    const automation = state.status.automation || {};
    const [sourceLabel, sourceIndicator] = sourceStatePresentation(source.state, source.error);

    setText('sourceStatus', sourceLabel);
    setText('sourceMeta', source.error ? redact(source.error) : `Последний опрос: ${relativeTime(source.last_poll)}`);
    setIndicator('sourceIndicator', sourceIndicator);
    if ($('copyPollState')) {
      const interval = Math.min(60, Math.max(5, Number(state.config.poll_interval_seconds) || 15));
      setText('copyPollState', source.error
        ? 'Мониторинг: ошибка источника'
        : source.last_poll
          ? `Проверено ${relativeTime(source.last_poll)} · каждые ${interval} сек`
          : `Мониторинг каждые ${interval} сек`);
      $('copyPollState').parentElement.classList.toggle('is-error', Boolean(source.error));
    }

    if (typeof source.configured === 'boolean') state.cryptetConfigured = source.configured;
    if (typeof source.premium === 'boolean') state.cryptetPremium = source.premium;
    if (typeof source.is_premium === 'boolean') state.cryptetPremium = source.is_premium;
    renderCryptetState();

    const configured = Boolean(exchange.configured);
    const connected = Boolean(exchange.connected);
    document.querySelector('#exchangeStatusCard .status-label').textContent = 'BingX';
    setText('exchangeStatus', connected ? 'Подключена' : configured ? 'Ключ сохранён' : 'Не настроено');
    setText('exchangeMeta', `Режим: ${modeLabel(exchange.mode || state.config.mode)}`);
    setIndicator('exchangeIndicator', connected ? 'good' : configured ? 'warning' : 'neutral');
    renderCredentialBadge(configured, connected && !exchange.error);

    const enabled = Boolean(automation.enabled);
    const killed = Boolean(automation.kill_switch);
    setText('automationStatus', killed ? 'Аварийно остановлена' : enabled ? 'Работает' : 'Остановлена');
    setText('automationMeta', killed ? 'Kill switch активен' : enabled ? 'Новые сигналы исполняются' : 'Новые сигналы не исполняются');
    setIndicator('automationIndicator', killed ? 'bad' : enabled ? 'good' : 'neutral');
    renderAutomationControl(enabled, killed);
    if (state.terminalInitialized) {
      renderCopyCoinSelector();
      renderCopyBrowserTabs();
      renderCopyAutomationState();
    }

    const serverTime = state.status.server_time || new Date();
    setText('lastUpdate', `Обновлено ${formatDateTime(serverTime, true)}`);
    const summary = $('connectionSummary');
    summary.className = 'connection-summary is-online';
    setText('serverState', 'Сервер подключён');
    state.serverOfflineNotified = false;
  }

  function renderServerOffline(message) {
    const summary = $('connectionSummary');
    summary.className = 'connection-summary is-offline';
    setText('serverState', 'Сервер недоступен');
    setText('lastUpdate', 'Нет соединения');
    setIndicator('sourceIndicator', 'bad');
    setIndicator('exchangeIndicator', 'bad');
    if (!state.serverOfflineNotified) {
      showToast('error', 'Нет связи с сервером', message || 'Проверьте, что локальное приложение запущено.');
      state.serverOfflineNotified = true;
    }
  }

  function renderCredentialBadge(configured, healthy = true) {
    const badge = $('credentialsBadge');
    if (!badge) return;
    badge.className = `credential-badge ${configured ? (healthy ? 'is-saved' : 'is-error') : 'is-empty'}`;
    badge.innerHTML = `<span></span>${configured ? (healthy ? 'Сохранён' : 'Требует проверки') : 'Не сохранён'}`;
    $('validateCredentialsButton').disabled = !configured;
    $('deleteCredentialsButton').disabled = !configured;
  }

  function renderCryptetState() {
    const badge = $('cryptetCredentialsBadge');
    const premiumBadge = $('sourcePremiumBadge');
    if (badge) {
      badge.className = `credential-badge ${state.cryptetConfigured ? 'is-saved' : 'is-empty'}`;
      badge.innerHTML = `<span></span>${state.cryptetConfigured ? 'Сохранён' : 'Не сохранён'}`;
    }
    $('validateCryptetCredentialsButton').disabled = !state.cryptetConfigured;
    $('deleteCryptetCredentialsButton').disabled = !state.cryptetConfigured;

    if (premiumBadge) {
      premiumBadge.className = `source-tier ${state.cryptetPremium === true ? 'is-premium' : state.cryptetPremium === false ? 'is-free' : 'is-unknown'}`;
      premiumBadge.textContent = state.cryptetPremium === true
        ? 'Premium: активен'
        : state.cryptetPremium === false ? 'Premium: не подтверждён' : 'Premium: неизвестно';
    }
  }

  function renderAutomationControl(enabled, killed) {
    const toggle = $('automationToggle');
    if (toggle) {
      toggle.checked = enabled;
      toggle.disabled = killed;
    }
    setText('automationToggleLabel', enabled ? 'Вкл' : 'Выкл');
    setText('automationControlText', killed
      ? 'Аварийная остановка активна. Новые сигналы заблокированы.'
      : enabled ? 'Включена. Новые разрешённые сигналы могут открывать позиции.' : 'Выключена. Новые сигналы не открывают позиции.');
    const card = $('automationControlCard');
    if (card) card.className = `control-card${killed ? ' is-killed' : enabled ? ' is-running' : ''}`;
    const killButton = $('killSwitchButton');
    if (killButton) {
      killButton.disabled = killed;
      const label = killButton.querySelector('span');
      if (label) label.textContent = killed ? 'Kill switch активен' : 'Kill switch';
    }
    const overview = $('copyOverviewPanel');
    if (overview) overview.className = `copy-overview-panel terminal-panel${killed ? ' is-killed' : enabled ? ' is-running' : ''}`;
    const startButton = $('copyMasterButton');
    if (startButton) {
      startButton.disabled = killed || enabled;
      startButton.className = `button copy-master-button ${killed ? 'is-killed' : enabled ? 'is-running' : 'primary'}`;
      startButton.textContent = killed ? 'Аварийная остановка активна' : enabled ? 'Копирование запущено' : 'Начать копирование';
    }
    const stopButton = $('copyStopButton');
    if (stopButton) {
      stopButton.disabled = killed || !enabled;
      stopButton.className = `button ${enabled ? 'danger-outline' : 'secondary'}`;
      stopButton.textContent = 'Закончить копирование';
    }
  }

  function renderConfig(config, renderPairRows = true) {
    state.config = normalizeConfig(config);
    $('modeSelect').value = state.config.mode;
    if ($('runtimeModeSelect')) $('runtimeModeSelect').value = state.config.mode;
    $('globalLeverage').value = state.config.global_leverage;
    $('globalOrderUsdt').value = state.config.global_order_usdt;
    $('pollInterval').value = state.config.poll_interval_seconds;
    $('riskMaxPosition').value = state.config.risk.max_position_usdt;
    $('riskMaxExposure').value = state.config.risk.max_total_exposure_usdt;
    $('riskMaxDailyLoss').value = state.config.risk.max_daily_loss_usdt;
    $('riskMaxOpenPositions').value = state.config.risk.max_open_positions;
    $('riskMaxLeverage').value = state.config.risk.max_leverage;
    $('riskMaxSlippage').value = state.config.risk.max_slippage_percent;
    $('riskMaxSignalAge').value = state.config.risk.max_signal_age_seconds;
    $('globalLeverage').max = String(state.config.risk.max_leverage);
    $('globalOrderUsdt').max = String(state.config.risk.max_position_usdt);
    renderActiveCopySizing();
    if ($('copyPollState') && !state.status?.source?.last_poll && !state.status?.source?.error) {
      setText('copyPollState', `Мониторинг каждые ${state.config.poll_interval_seconds} сек`);
    }
    renderMode(state.config.mode);
    if (renderPairRows) renderPairs(state.config.pairs);
    if (state.terminalInitialized) {
      renderManualPairList();
      updateManualNotional();
      renderCopyCoinSelector();
    }
  }

  function renderPairs(pairs) {
    const body = $('pairsBody');
    body.replaceChildren();
    const entries = Object.entries(pairs || {});
    if (!entries.length) addPairRow('', { enabled: true, leverage: null, order_usdt: null });
    else entries.sort(([a], [b]) => a.localeCompare(b)).forEach(([symbol, settings]) => addPairRow(symbol, settings));
  }

  function addPairRow(symbol = '', settings = {}) {
    const template = $('pairRowTemplate');
    const row = template.content.firstElementChild.cloneNode(true);
    row.querySelector('.pair-enabled').checked = Boolean(settings.enabled);
    row.querySelector('.pair-symbol').value = normalizeSymbol(symbol);
    row.querySelector('.pair-leverage').value = settings.leverage ?? '';
    row.querySelector('.pair-leverage').max = String(currentMaxLeverage());
    row.querySelector('.pair-order-usdt').value = settings.order_usdt ?? settings.amount_usdt ?? '';
    row.querySelector('.pair-order-usdt').max = String(state.config.risk.max_position_usdt);
    row.querySelector('.remove-pair').addEventListener('click', () => row.remove());
    row.querySelector('.pair-symbol').addEventListener('input', (event) => {
      const cursor = event.target.selectionStart;
      event.target.value = normalizeSymbol(event.target.value);
      try { event.target.setSelectionRange(cursor, cursor); } catch (_) { /* no-op */ }
    });
    $('pairsBody').append(row);
  }

  function currentMaxLeverage() {
    const draft = Number($('riskMaxLeverage')?.value);
    return Number.isFinite(draft) && draft >= 1 && draft <= 100
      ? draft
      : state.config.risk.max_leverage;
  }

  function syncLeverageMaximums() {
    const maximum = currentMaxLeverage();
    $('globalLeverage').max = String(maximum);
    document.querySelectorAll('.pair-leverage').forEach((input) => { input.max = String(maximum); });
  }

  function profileInitials(profile = state.profile) {
    const first = String(profile?.first_name || '').trim();
    const last = String(profile?.last_name || '').trim();
    return `${first.charAt(0)}${last.charAt(0)}`.toUpperCase() || 'П';
  }

  function renderProfile(profile) {
    const avatar = profile?.avatar && typeof profile.avatar === 'object' ? profile.avatar : {};
    const inlineAvatar = firstDefined(profile, ['avatar_data_url', 'avatarDataUrl'], null);
    const rawAvatarUrl = avatar.configured
      ? firstDefined(avatar, ['url'], '/api/profile/avatar')
      : firstDefined(profile, ['avatar_url', 'avatarUrl'], null);
    const avatarDigest = String(firstDefined(avatar, ['sha256'], '') || '');
    const avatarUrl = typeof rawAvatarUrl === 'string' && /^[0-9a-f]{64}$/.test(avatarDigest)
      ? `${rawAvatarUrl}?v=${avatarDigest.slice(0, 16)}`
      : rawAvatarUrl;
    state.profile = {
      first_name: String(firstDefined(profile, ['first_name', 'firstName'], '') || ''),
      last_name: String(firstDefined(profile, ['last_name', 'lastName'], '') || ''),
      avatar_data_url: typeof inlineAvatar === 'string' ? inlineAvatar : null,
      avatar_url: typeof avatarUrl === 'string' ? avatarUrl : null,
      avatar_configured: Boolean(avatar.configured || inlineAvatar || avatarUrl)
    };
    if ($('profileFirstName')) $('profileFirstName').value = state.profile.first_name;
    if ($('profileLastName')) $('profileLastName').value = state.profile.last_name;
    const image = $('profileAvatarImage');
    const fallback = $('profileAvatarFallback');
    if (fallback) fallback.textContent = profileInitials();
    if (image) {
      const source = state.profile.avatar_data_url || state.profile.avatar_url;
      const hasAvatar = typeof source === 'string' && (source.startsWith('data:image/') || source.startsWith('/api/'));
      image.hidden = !hasAvatar;
      if (hasAvatar) image.src = source;
      else image.removeAttribute('src');
    }
    if (fallback) fallback.hidden = Boolean(image && !image.hidden);
    if ($('removeProfileAvatarButton')) $('removeProfileAvatarButton').disabled = !state.profile.avatar_configured;
    state.pendingProfileAvatar = undefined;
  }

  async function loadProfile() {
    try {
      const profile = await api('/profile');
      renderProfile(profile);
      return profile;
    } catch (error) {
      if (error.status !== 404) showValidationResult('profileSaveResult', 'error', error.message);
      renderProfile({});
      return null;
    }
  }

  function selectedProfileAvatarDataUrl() {
    if (state.pendingProfileAvatar !== undefined) return state.pendingProfileAvatar;
    return undefined;
  }

  async function avatarFileToDataUrl(file) {
    if (!file || !['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) {
      throw new Error('Выберите изображение PNG, JPEG или WebP.');
    }
    if (file.size > 5 * 1024 * 1024) throw new Error('Размер аватара не должен превышать 5 МБ.');
    const source = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(new Error('Не удалось прочитать изображение.'));
      reader.onload = () => resolve(reader.result);
      reader.readAsDataURL(file);
    });
    const image = await new Promise((resolve, reject) => {
      const element = new Image();
      element.onload = () => resolve(element);
      element.onerror = () => reject(new Error('Файл не распознан как изображение.'));
      element.src = source;
    });
    const size = Math.min(512, Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = document.createElement('canvas');
    canvas.width = size;
    canvas.height = size;
    const context = canvas.getContext('2d');
    const sourceSize = Math.min(image.naturalWidth, image.naturalHeight);
    const sourceX = Math.max(0, (image.naturalWidth - sourceSize) / 2);
    const sourceY = Math.max(0, (image.naturalHeight - sourceSize) / 2);
    context.drawImage(image, sourceX, sourceY, sourceSize, sourceSize, 0, 0, size, size);
    return canvas.toDataURL('image/jpeg', .86);
  }

  async function selectProfileAvatar(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      state.pendingProfileAvatar = await avatarFileToDataUrl(file);
      const image = $('profileAvatarImage');
      image.src = state.pendingProfileAvatar;
      image.hidden = false;
      $('profileAvatarFallback').hidden = true;
      $('removeProfileAvatarButton').disabled = false;
      $('profileSaveResult').hidden = true;
    } catch (error) {
      event.target.value = '';
      showValidationResult('profileSaveResult', 'error', error.message);
    }
  }

  function removeProfileAvatar() {
    state.pendingProfileAvatar = null;
    const image = $('profileAvatarImage');
    image.hidden = true;
    image.removeAttribute('src');
    $('profileAvatarFallback').hidden = false;
    $('profileAvatarFallback').textContent = profileInitials({
      first_name: $('profileFirstName').value,
      last_name: $('profileLastName').value
    });
    $('removeProfileAvatarButton').disabled = true;
    $('profileAvatarInput').value = '';
  }

  async function saveProfile(event) {
    event.preventDefault();
    const firstName = $('profileFirstName').value.trim();
    const lastName = $('profileLastName').value.trim();
    if (firstName.length > 64 || lastName.length > 64) {
      showValidationResult('profileSaveResult', 'error', 'Имя и фамилия должны быть не длиннее 64 символов.');
      return;
    }
    const payload = { first_name: firstName, last_name: lastName };
    const avatarData = selectedProfileAvatarDataUrl();
    if (typeof avatarData === 'string') payload.avatar_data_url = avatarData;
    if (avatarData === null) payload.remove_avatar = true;
    try {
      const saved = await withBusy($('saveProfileButton'), 'Сохранение…', () => api('/profile', {
        method: 'PUT',
        body: payload,
        timeout: 20_000
      }));
      renderProfile(saved?.profile || saved || payload);
      showValidationResult('profileSaveResult', 'success', 'Профиль сохранён локально.');
    } catch (error) {
      showValidationResult('profileSaveResult', 'error', error.message);
    }
  }

  function collectPairs(maxLeverage = state.config.risk.max_leverage, maxPositionUsdt = state.config.risk.max_position_usdt) {
    const rows = [...document.querySelectorAll('.pair-row')];
    if (!rows.length) throw new Error('Добавьте хотя бы одну торговую пару.');
    const pairs = {};

    for (const row of rows) {
      const symbol = normalizeSymbol(row.querySelector('.pair-symbol').value);
      const leverageRaw = row.querySelector('.pair-leverage').value.trim();
      const orderRaw = row.querySelector('.pair-order-usdt').value.trim();
      const leverage = leverageRaw === '' ? null : Number(leverageRaw);
      const orderUsdt = orderRaw === '' ? null : Number(orderRaw);

      if (symbol.length < 4) throw new Error('Укажите корректное имя каждой торговой пары.');
      if (pairs[symbol]) throw new Error(`Пара ${symbol} добавлена дважды.`);
      if (leverage !== null && (!Number.isInteger(leverage) || leverage < 1 || leverage > maxLeverage)) {
        throw new Error(`Плечо ${symbol} должно быть целым числом от 1 до ${maxLeverage}.`);
      }
      if (orderUsdt !== null && (!Number.isFinite(orderUsdt) || orderUsdt <= 0)) {
        throw new Error(`Номинал позиции ${symbol} должен быть больше нуля.`);
      }
      if (orderUsdt !== null && orderUsdt > maxPositionUsdt) {
        throw new Error(`Номинал ${symbol} выше лимита одной позиции ${formatMoney(maxPositionUsdt)}.`);
      }

      pairs[symbol] = {
        enabled: row.querySelector('.pair-enabled').checked,
        leverage,
        order_usdt: orderUsdt
      };
    }
    return pairs;
  }

  function signalSide(item) {
    const raw = String(firstDefined(item, ['side', 'positionSide', 'direction', 'action', 'signal'], '')).toLowerCase();
    if (['buy', 'long', 'up', 'bull'].some((value) => raw.includes(value))) return ['LONG', 'buy'];
    if (['sell', 'short', 'down', 'bear'].some((value) => raw.includes(value))) return ['SHORT', 'sell'];
    return [raw ? raw.toUpperCase() : '—', ''];
  }

  function translatedStatus(value) {
    const raw = String(value ?? '').toLowerCase();
    const labels = {
      active: 'Активен', open: 'Открыт', opened: 'Открыт', pending: 'Ожидает',
      filled: 'Исполнен', executed: 'Исполнен', completed: 'Завершён', settled: 'Завершён',
      submitted: 'Отправлен', closed: 'Закрыт', success: 'Успешно',
      cancelled: 'Отменён', canceled: 'Отменён', rejected: 'Отклонён', error: 'Ошибка',
      expired: 'Истёк', skipped: 'Пропущен', delayed: 'С задержкой',
      unknown: 'Неизвестен', new: 'Новый'
    };
    return labels[raw] || (value ? String(value) : '—');
  }

  function statusPillClass(value) {
    const raw = String(value ?? '').toLowerCase();
    if (['filled', 'executed', 'completed', 'settled', 'closed', 'success', 'active', 'open', 'opened'].includes(raw)) return 'is-success';
    if (['pending', 'new', 'partially_filled', 'partial'].includes(raw)) return 'is-warning';
    if (['cancelled', 'canceled', 'rejected', 'error', 'expired'].includes(raw)) return 'is-error';
    return '';
  }

  function renderSignals(items) {
    state.signals = Array.isArray(items) ? items : [];
    const body = $('signalsBody');
    if (!state.signals.length) {
      body.innerHTML = '<tr class="empty-row"><td colspan="7">Сигналы пока не получены</td></tr>';
      syncCopyHistoryFromSignals();
      if (state.terminalInitialized) renderCopySignalCards();
      return;
    }

    body.innerHTML = state.signals.map((item) => {
      const [sideLabel, sideClass] = signalSide(item);
      const status = firstDefined(item, ['status', 'state'], 'new');
      return `<tr>
        <td class="muted-cell">${escapeHtml(formatDateTime(firstDefined(item, ['received_at', 'valid_from', 'created_at', 'signal_time', 'timestamp', 'time'])))}</td>
        <td class="symbol-cell">${escapeHtml(normalizeSymbol(firstDefined(item, ['symbol', 'pair', 'ticker'], '—')) || '—')}</td>
        <td><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span></td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['entry_price', 'entry', 'price'])))}</td>
        <td class="numeric-cell pnl-positive">${escapeHtml(formatNumber(firstDefined(item, ['take_profit', 'takeProfit', 'tp', 'target_price'])))}</td>
        <td class="numeric-cell pnl-negative">${escapeHtml(formatNumber(firstDefined(item, ['stop_loss', 'stopLoss', 'sl'])))}</td>
        <td><span class="status-pill ${statusPillClass(status)}">${escapeHtml(translatedStatus(status))}</span></td>
      </tr>`;
    }).join('');
    syncCopyHistoryFromSignals();
    if (state.terminalInitialized) renderCopySignalCards();
  }

  function positionReferencePrice(item, symbol = null) {
    const direct = nullableNumber(firstDefined(item, [
      'mark_price', 'markPrice', 'current_price', 'currentPrice'
    ], null));
    if (direct !== null && direct > 0) return direct;
    const normalized = normalizeSymbol(
      symbol || firstDefined(item, ['symbol', 'pair'], '')
    );
    const contextual = nullableNumber(
      state.positionMarketContexts.get(normalized)?.markPrice
    );
    if (contextual !== null && contextual > 0) return contextual;
    const quote = nullableNumber(state.marketQuotes.get(normalized)?.price);
    if (quote !== null && quote > 0) return quote;
    if (normalized && normalized === state.manualSymbol) {
      const selected = currentMarketPrice();
      return Number.isFinite(selected) && selected > 0 ? selected : null;
    }
    return null;
  }

  function positionEntryPrice(item) {
    return nullableNumber(firstDefined(item, [
      'entry_price', 'entryPrice', 'avg_price', 'avgPrice', 'averagePrice'
    ], null));
  }

  function positionNotional(item) {
    const explicit = nullableNumber(firstDefined(item, ['notional', 'notionalValue', 'position_value', 'value_usdt'], null));
    if (explicit !== null) return Math.abs(explicit);
    const qty = nullableNumber(firstDefined(item, ['qty', 'quantity', 'size', 'positionAmt', 'amount'], null));
    const reference = positionReferencePrice(item) ?? positionEntryPrice(item);
    return qty !== null && reference !== null ? Math.abs(qty * reference) : 0;
  }

  function renderPositions(items) {
    state.positions = Array.isArray(items) ? items : [];
    if (state.terminalInitialized) renderCopySignalCards();
    const body = $('positionsBody');
    setText('positionsCount', String(state.positions.length));
    setText('metricPositions', String(state.positions.length));
    setText('metricPositionsMeta', state.positions.length ? 'Фьючерсные позиции' : 'Нет открытых позиций');

    const exposure = state.positions.reduce((sum, item) => sum + positionNotional(item), 0);
    const pnl = state.positions.reduce((sum, item) => sum + finiteNumber(firstDefined(item, ['unrealized_pnl', 'unrealizedPnl', 'unrealizedProfit', 'pnl'], 0)), 0);
    setText('metricExposure', formatMoney(exposure));
    setText('metricPnl', formatMoney(pnl, true));
    $('metricPnl').className = pnl > 0 ? 'is-positive' : pnl < 0 ? 'is-negative' : '';

    if (!state.positions.length) {
      body.innerHTML = '<tr class="empty-row"><td colspan="8">Открытых позиций нет</td></tr>';
      renderManualPositions();
      if (state.terminalInitialized && state.manualCandles.length) redrawManualChart();
      return;
    }

    body.innerHTML = state.positions.map((item) => {
      const [sideLabel, sideClass] = signalSide(item);
      const itemPnl = finiteNumber(firstDefined(item, ['unrealized_pnl', 'unrealizedPnl', 'unrealizedProfit', 'pnl'], 0));
      const sl = formatNumber(firstDefined(item, ['stop_loss', 'stopLoss', 'sl']));
      const tp = formatNumber(firstDefined(item, ['take_profit', 'takeProfit', 'tp']));
      return `<tr>
        <td class="symbol-cell">${escapeHtml(normalizeSymbol(firstDefined(item, ['symbol', 'pair'], '—')) || '—')}</td>
        <td><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span></td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['qty', 'quantity', 'size', 'positionAmt', 'amount'])))}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['entry_price', 'entryPrice', 'avg_price', 'averagePrice'])))}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['mark_price', 'markPrice', 'current_price', 'price'])))}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['leverage'], 1)))}×</td>
        <td class="numeric-cell ${itemPnl > 0 ? 'pnl-positive' : itemPnl < 0 ? 'pnl-negative' : ''}">${escapeHtml(formatMoney(itemPnl, true))}</td>
        <td class="numeric-cell"><span class="pnl-negative">${escapeHtml(sl)}</span> / <span class="pnl-positive">${escapeHtml(tp)}</span></td>
      </tr>`;
    }).join('');
    renderManualPositions();
    if (state.terminalInitialized && state.manualCandles.length) redrawManualChart();
  }

  function renderOrders(items) {
    state.orders = Array.isArray(items) ? items : [];
    if (state.terminalInitialized) renderCopySignalCards();
    const body = $('ordersBody');
    setText('ordersCount', String(state.orders.length));
    setText('metricOrders', String(state.orders.length));
    setText('metricOrdersMeta', state.orders.length ? 'Ожидают исполнения' : 'Нет активных ордеров');

    if (!state.orders.length) {
      body.innerHTML = '<tr class="empty-row"><td colspan="7">Активных ордеров нет</td></tr>';
      renderManualOrders();
      if (state.terminalInitialized && state.manualCandles.length) redrawManualChart();
      return;
    }

    body.innerHTML = state.orders.map((item) => {
      const [sideLabel, sideClass] = signalSide(item);
      const status = firstDefined(item, ['status', 'state'], 'pending');
      const type = firstDefined(item, ['order_type', 'type', 'orderType'], '—');
      return `<tr>
        <td class="muted-cell">${escapeHtml(formatDateTime(firstDefined(item, ['created_at', 'timestamp', 'time', 'updated_at'])))}</td>
        <td class="symbol-cell">${escapeHtml(normalizeSymbol(firstDefined(item, ['symbol', 'pair'], '—')) || '—')}</td>
        <td><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span></td>
        <td><span class="type-pill">${escapeHtml(type)}</span></td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['price', 'order_price', 'trigger_price'])))}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['qty', 'quantity', 'size', 'amount'])))}</td>
        <td><span class="status-pill ${statusPillClass(status)}">${escapeHtml(translatedStatus(status))}</span></td>
      </tr>`;
    }).join('');
    renderManualOrders();
    if (state.terminalInitialized && state.manualCandles.length) redrawManualChart();
  }

  function renderEvents(items) {
    state.events = Array.isArray(items) ? items : [];
    const list = $('eventsList');
    if (!state.events.length) {
      list.innerHTML = '<div class="event-empty">Журнал пока пуст</div>';
      if (state.terminalInitialized && state.manualCandles.length) redrawManualChart();
      return;
    }

    list.innerHTML = state.events.map((item) => {
      const levelRaw = String(firstDefined(item, ['level', 'severity'], 'info')).toLowerCase();
      const allowedLevel = ['info', 'warning', 'warn', 'error', 'critical', 'success'].includes(levelRaw) ? levelRaw : 'info';
      const levelLabel = ({ info: 'Инфо', warning: 'Важно', warn: 'Важно', error: 'Ошибка', critical: 'Критично', success: 'Успех' })[allowedLevel];
      const title = firstDefined(item, ['type', 'event', 'category'], 'Система');
      const message = redact(firstDefined(item, ['message', 'detail', 'description'], 'Событие без описания'));
      return `<div class="event-row">
        <time class="event-time">${escapeHtml(formatDateTime(firstDefined(item, ['created_at', 'timestamp', 'time']), true))}</time>
        <span class="event-level ${allowedLevel}">${escapeHtml(levelLabel)}</span>
        <span class="event-message"><strong>${escapeHtml(title)}:</strong> ${escapeHtml(message)}</span>
      </div>`;
    }).join('');
    if (state.terminalInitialized && state.manualCandles.length) redrawManualChart();
  }

  async function loadStatus(options = {}) {
    try {
      const status = await api('/status');
      renderStatus(status);
      return status;
    } catch (error) {
      renderServerOffline(redact(error.message));
      if (!options.silent) throw error;
      return null;
    }
  }

  async function loadConfig() {
    const config = await api('/config');
    renderConfig(config);
    return config;
  }

  async function loadSignals() {
    const payload = await api('/signals');
    renderSignals(itemsFrom(payload));
    return payload;
  }

  async function loadCopySignalCards() {
    try {
      const payload = await api('/copy/signal-cards', { timeout: 7_000 });
      state.copySignalCards = itemsFrom(payload);
      renderCopySignalCards();
      return payload;
    } catch (error) {
      if (![404, 405, 501].includes(error.status)) {
        /* Preserve the last coherent dashboard snapshot on a transient backend failure. */
        return null;
      }
      state.copySignalCards = [];
      renderCopySignalCards();
      return null;
    }
  }

  async function loadCopyActivity() {
    try {
      const payload = await api('/copy/activity?limit=500', { timeout: 7_000 });
      state.copyActivity = {
        server_time: firstDefined(payload, ['server_time', 'serverTime'], null),
        positions: Array.isArray(payload?.positions) ? payload.positions : [],
        orders: Array.isArray(payload?.orders) ? payload.orders : [],
        history: Array.isArray(payload?.history) ? payload.history : []
      };
      renderCopyActivityPanel();
      return payload;
    } catch (error) {
      if ([404, 405, 501].includes(error.status)) {
        state.copyActivity = fallbackCopyActivityFromCards();
        renderCopyActivityPanel();
      }
      /* Keep the last coherent activity snapshot on transient failures. */
      return null;
    }
  }

  async function pollSignalSource() {
    await api('/poll', { method: 'POST', body: {} });
    return Promise.all([loadStatus({ silent: true }), loadSignals(), loadCopySignalCards(), loadCopyActivity()]);
  }

  async function loadPositions() {
    const payload = await api('/positions');
    renderPositions(itemsFrom(payload));
    refreshPositionMarketContexts(state.positions).catch(() => {});
    return payload;
  }

  async function loadOrders() {
    const payload = await api('/orders');
    renderOrders(itemsFrom(payload));
    return payload;
  }

  function itemMarketType(item) {
    const raw = String(firstDefined(item, [
      'market_type', 'marketType', 'market', 'account_type', 'accountType',
      'instrument_type', 'instrumentType', 'category'
    ], '')).trim().toLowerCase();
    if (raw.includes('spot')) return 'spot';
    if (['futures', 'future', 'swap', 'perpetual', 'linear', 'usdt-m', 'derivatives'].some((value) => raw.includes(value))) {
      return 'futures';
    }
    return null;
  }

  function matchesManualMarket(item) {
    const market = itemMarketType(item);
    if (state.manualMarket === 'spot') return market === 'spot';
    // Legacy BingX futures payloads do not carry a market discriminator.
    return market !== 'spot';
  }

  function renderTicketBalance() {
    const summaryAccount = state.accountSummary?.[state.manualMarket];
    const summaryAvailable = nullableNumber(firstDefined(summaryAccount, ['available', 'available_balance', 'equity'], null));
    const eligible = state.balances.filter(matchesManualMarket);
    const usdt = eligible.find((item) => String(firstDefined(item, ['asset', 'currency', 'coin'], '')).toUpperCase() === 'USDT')
      || eligible[0];
    const legacyAvailable = nullableNumber(firstDefined(usdt, [
      'availableMargin', 'available_margin', 'availableBalance', 'available_balance',
      'available', 'equity', 'balance'
    ]));
    const available = summaryAvailable ?? legacyAvailable;
    const isSpot = state.manualMarket === 'spot';
    setText('ticketBalanceLabel', isSpot ? 'Спотовый счёт' : 'Фьючерсный счёт');
    setText('ticketBalance', available === null ? '—' : formatMoney(available));
    const balanceNode = $('ticketBalance');
    if (balanceNode) {
      balanceNode.title = available === null
        ? `Баланс ${isSpot ? 'спотового' : 'фьючерсного'} счёта пока недоступен`
        : '';
    }
  }

  function renderAccountSummary(summary) {
    state.accountSummary = summary && typeof summary === 'object' ? summary : null;
    const total = nullableNumber(firstDefined(state.accountSummary, ['total_equity', 'totalEquity'], null));
    const change = nullableNumber(firstDefined(state.accountSummary, ['today_change_percent', 'todayChangePercent'], null));
    const basis = state.accountSummary?.today_change_basis;
    const isPaperAccountLifetime = basis === 'paper_account_start';
    setText('topbarEquity', total === null ? '— USDT' : formatMoney(total));
    const changeNode = $('topbarDailyChange');
    if (changeNode) {
      changeNode.className = change > 0 ? 'is-positive' : change < 0 ? 'is-negative' : '';
      const prefix = isPaperAccountLifetime ? 'С начала Paper-счёта' : 'За сегодня';
      const absoluteChange = Math.abs(change ?? 0);
      const changeDigits = absoluteChange === 0 || absoluteChange >= .01
        ? 2
        : absoluteChange >= .0001
          ? 4
          : 6;
      changeNode.textContent = change === null
        ? `${prefix} —`
        : `${prefix} ${change > 0 ? '+' : ''}${change.toFixed(changeDigits)}%`;
    }
    const widget = $('topbarEquityWidget');
    if (widget) {
      const partial = Boolean(state.accountSummary?.partial);
      const feesPaid = nullableNumber(firstDefined(
        state.accountSummary?.futures,
        ['fees_paid', 'feesPaid'],
        null
      ));
      widget.title = [
        'Общий equity Spot + Futures с учётом доступного нереализованного PnL.',
        partial ? 'Часть данных счёта недоступна.' : '',
        change === null && !isPaperAccountLifetime
          ? 'BingX не вернул надёжную базу equity на начало дня.'
          : '',
        isPaperAccountLifetime
          ? 'Изменение рассчитано от первоначального баланса сохранённого Paper-счёта, а не за календарный день.'
          : '',
        feesPaid === null
          ? ''
          : `Списано комиссий за всю историю Paper-счёта: ${formatMoney(feesPaid)}.`
      ].filter(Boolean).join(' ');
      widget.classList.toggle('is-partial', partial);
    }
    renderTicketBalance();
  }

  function legacyAccountSummary() {
    const account = (market) => {
      const matching = state.balances.filter((item) => {
        const itemMarket = itemMarketType(item);
        return market === 'spot' ? itemMarket === 'spot' : itemMarket !== 'spot';
      });
      const usdt = matching.find((item) => String(firstDefined(item, ['asset', 'currency', 'coin'], '')).toUpperCase() === 'USDT') || matching[0];
      const equity = nullableNumber(firstDefined(usdt, ['equity', 'balance', 'availableMargin', 'available'], null));
      return { equity, available: equity };
    };
    const spot = account('spot');
    const futures = account('futures');
    const parts = [spot.equity, futures.equity].filter((value) => value !== null);
    return {
      mode: state.config.mode,
      spot,
      futures,
      total_equity: parts.length ? parts.reduce((sum, value) => sum + value, 0) : null,
      today_change_percent: null,
      partial: true
    };
  }

  async function loadAccountSummary() {
    try {
      const summary = await api('/account/summary');
      renderAccountSummary(summary);
      return summary;
    } catch (error) {
      if (error.status !== 404) {
        const widget = $('topbarEquityWidget');
        if (widget) widget.title = `Баланс не обновлён: ${redact(error.message)}`;
      }
      const fallback = legacyAccountSummary();
      renderAccountSummary(fallback);
      return fallback;
    }
  }

  function renderBalances(items) {
    state.balances = Array.isArray(items) ? items : [];
    renderTicketBalance();
  }

  async function loadBalances() {
    const payload = await api('/balances');
    renderBalances(itemsFrom(payload));
    return payload;
  }

  async function loadEvents() {
    const payload = await api('/events');
    renderEvents(itemsFrom(payload));
    return payload;
  }

  async function refreshRealtime() {
    if (document.hidden || state.isRefreshing) return;
    state.isRefreshing = true;
    try {
      await Promise.allSettled([
        loadStatus({ silent: true }), loadSignals(), loadCopySignalCards(), loadCopyActivity(), loadPositions(), loadOrders(), loadBalances(), loadAccountSummary()
      ]);
    } finally {
      state.isRefreshing = false;
    }
  }

  async function refreshAll(showResult = false) {
    const button = $('refreshAllButton');
    button.classList.add('is-loading');
    button.disabled = true;
    const results = await Promise.allSettled([
      loadStatus({ silent: true }), loadConfig(), loadSignals(), loadCopySignalCards(), loadCopyActivity(), loadPositions(), loadOrders(), loadBalances(), loadAccountSummary(), loadEvents()
    ]);
    button.classList.remove('is-loading');
    button.disabled = false;
    const failures = results.filter((result) => result.status === 'rejected');
    if (showResult) {
      if (failures.length) showToast('warning', 'Обновлено частично', `Не удалось загрузить ${failures.length} раздел(а).`);
      else showToast('success', 'Данные обновлены', 'Получено актуальное состояние терминала.');
    }
  }

  async function withBusy(button, busyText, task) {
    const original = button.innerHTML;
    button.disabled = true;
    button.innerHTML = `<span class="button-spinner" aria-hidden="true"></span>${escapeHtml(busyText)}`;
    try {
      return await task();
    } finally {
      button.innerHTML = original;
      button.disabled = false;
    }
  }

  function showConfigState(type, message) {
    const node = $('configSaveState');
    node.className = `save-state is-${type}`;
    node.textContent = message;
    if (type !== 'saving') window.setTimeout(() => {
      if (node.textContent === message) node.textContent = '';
    }, 4_000);
  }

  async function persistConfig(nextConfig, button, busyText = 'Сохранение…', options = {}) {
    const normalized = normalizeConfig(nextConfig);
    showConfigState('saving', 'Сохранение…');
    try {
      const response = await withBusy(button, busyText, () => api('/config', { method: 'PUT', body: configPayload(normalized) }));
      state.config = normalizeConfig(response && response.mode ? response : normalized);
      showConfigState('saved', 'Сохранено');
      if (!options.silentToast) showToast('success', 'Настройки сохранены', 'Новая конфигурация передана торговому движку.');
      return state.config;
    } catch (error) {
      showConfigState('error', 'Ошибка сохранения');
      showToast('error', 'Не удалось сохранить', redact(error.message));
      throw error;
    }
  }

  async function saveGlobalConfig() {
    const leverage = Number($('globalLeverage').value);
    const orderUsdt = Number($('globalOrderUsdt').value);
    const maxLeverage = state.config.risk.max_leverage;
    if (!Number.isInteger(leverage) || leverage < 1 || leverage > maxLeverage) {
      showToast('error', 'Некорректное плечо', `Укажите целое значение от 1 до ${maxLeverage}.`);
      $('globalLeverage').focus();
      return;
    }
    if (!Number.isFinite(orderUsdt) || orderUsdt <= 0) {
      showToast('error', 'Некорректный номинал', 'Номинал позиции должен быть больше нуля.');
      $('globalOrderUsdt').focus();
      return;
    }
    if (orderUsdt > state.config.risk.max_position_usdt) {
      showToast('error', 'Номинал выше лимита', `Максимум для одной позиции: ${formatMoney(state.config.risk.max_position_usdt)}.`);
      $('globalOrderUsdt').focus();
      return;
    }
    const next = { ...state.config, global_leverage: leverage, global_order_usdt: orderUsdt };
    await persistConfig(next, $('saveGlobalButton'));
  }

  async function saveRuntimeMode() {
    const mode = $('runtimeModeSelect')?.value;
    if (!['paper', 'testnet', 'live'].includes(mode)) return;
    if (mode === 'live' && !liveConfirmed('runtimeLiveConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Для режима Live введите LIVE без пробелов.');
      $('runtimeLiveConfirmation').focus();
      return;
    }
    try {
      const saved = await persistConfig(
        { ...state.config, mode },
        $('saveRuntimeModeButton'),
        'Сохранение режима…'
      );
      renderConfig(saved, false);
      $('runtimeLiveConfirmation').value = '';
    } catch (_) {
      /* persistConfig already reports a redacted error. */
    }
  }

  async function saveTechnicalSettings() {
    const interval = Number($('pollInterval').value);
    const refreshMs = Number($('chartRefreshInterval').value);
    if (!Number.isInteger(interval) || interval < 5 || interval > 60) {
      showToast('error', 'Некорректный интервал', 'Допустимый интервал CryptET: от 5 до 60 секунд.');
      $('pollInterval').focus();
      return;
    }
    if (![1000, 2000, 5000].includes(refreshMs)) {
      showToast('error', 'Некорректное обновление', 'Выберите доступный интервал обновления графика.');
      return;
    }
    try {
      const saved = await persistConfig(
        { ...state.config, poll_interval_seconds: interval },
        $('saveTechnicalButton'),
        'Сохранение…'
      );
      renderConfig(saved, false);
      state.chartRefreshMs = refreshMs;
      await persistManualUiPreferences();
      restartMarketSubscription();
    } catch (_) {
      /* persistConfig already reports a redacted error. */
    }
  }

  async function savePairsConfig() {
    try {
      const pairs = collectPairs(state.config.risk.max_leverage, state.config.risk.max_position_usdt);
      const next = { ...state.config, pairs };
      await persistConfig(next, $('savePairsButton'));
      state.config.pairs = pairs;
    } catch (error) {
      showToast('error', 'Проверьте торговые пары', redact(error.message));
    }
  }

  function readPositiveNumber(id, label, options = {}) {
    const value = Number($(id).value);
    const minimum = options.minimum ?? 0;
    const maximum = options.maximum ?? Infinity;
    const validInteger = !options.integer || Number.isInteger(value);
    if (!Number.isFinite(value) || value < minimum || value > maximum || !validInteger) {
      throw new Error(`${label}: допустимое значение от ${minimum} до ${maximum === Infinity ? '∞' : maximum}.`);
    }
    return value;
  }

  async function saveRiskConfig() {
    try {
      const risk = {
        max_position_usdt: readPositiveNumber('riskMaxPosition', 'Максимальная позиция', { minimum: 1 }),
        max_total_exposure_usdt: readPositiveNumber('riskMaxExposure', 'Общая экспозиция', { minimum: 1 }),
        max_daily_loss_usdt: readPositiveNumber('riskMaxDailyLoss', 'Дневной убыток', { minimum: 1 }),
        max_open_positions: readPositiveNumber('riskMaxOpenPositions', 'Количество позиций', { minimum: 1, maximum: 100, integer: true }),
        max_leverage: readPositiveNumber('riskMaxLeverage', 'Максимальное плечо', { minimum: 1, maximum: 100, integer: true }),
        max_slippage_percent: readPositiveNumber('riskMaxSlippage', 'Проскальзывание', { minimum: 0, maximum: 20 }),
        max_signal_age_seconds: readPositiveNumber('riskMaxSignalAge', 'Возраст сигнала', { minimum: 5, maximum: 86400, integer: true })
      };
      if (risk.max_total_exposure_usdt < risk.max_position_usdt) {
        throw new Error('Общая экспозиция не может быть меньше лимита одной позиции.');
      }
      if (state.config.global_leverage > risk.max_leverage) {
        throw new Error(`Сначала уменьшите глобальное плечо до ${risk.max_leverage}× или ниже.`);
      }
      if (state.config.global_order_usdt > risk.max_position_usdt) {
        throw new Error(`Сначала уменьшите глобальный номинал до ${formatMoney(risk.max_position_usdt)} или ниже.`);
      }
      const excessivePair = Object.entries(state.config.pairs).find(([, settings]) => settings.leverage !== null && settings.leverage > risk.max_leverage);
      if (excessivePair) throw new Error(`Сначала уменьшите плечо ${excessivePair[0]} до ${risk.max_leverage}× или ниже.`);
      const oversizedPair = Object.entries(state.config.pairs).find(([, settings]) => settings.order_usdt !== null && settings.order_usdt > risk.max_position_usdt);
      if (oversizedPair) throw new Error(`Сначала уменьшите номинал ${oversizedPair[0]} до ${formatMoney(risk.max_position_usdt)} или ниже.`);

      const next = { ...state.config, risk };
      await persistConfig(next, $('saveRiskButton'));
      state.config.risk = risk;
      syncLeverageMaximums();
      $('globalOrderUsdt').max = String(risk.max_position_usdt);
      document.querySelectorAll('.pair-order-usdt').forEach((input) => { input.max = String(risk.max_position_usdt); });
    } catch (error) {
      showToast('error', 'Проверьте риск-лимиты', redact(error.message));
    }
  }

  function liveConfirmed(inputId) {
    return String($(inputId)?.value || '').trim().toUpperCase() === 'LIVE';
  }

  function showValidationResult(id, type, message) {
    const node = $(id);
    node.hidden = false;
    node.className = `validation-result is-${type}`;
    node.textContent = redact(message);
  }

  async function saveExchangeCredentials(event) {
    event.preventDefault();
    const apiKey = $('apiKeyInput').value.trim();
    const apiSecret = $('apiSecretInput').value.trim();
    const mode = $('modeSelect').value;
    if (apiKey.length < 8 || apiSecret.length < 8) {
      showValidationResult('credentialsResult', 'error', 'API Key и API Secret должны содержать не менее 8 символов.');
      return;
    }
    if (mode === 'live' && !liveConfirmed('credentialsLiveConfirmation')) {
      showValidationResult('credentialsResult', 'error', 'Для режима Live введите LIVE без пробелов.');
      $('credentialsLiveConfirmation').focus();
      return;
    }

    const button = $('saveCredentialsButton');
    try {
      const nextConfig = { ...state.config, mode, exchange: 'bingx' };
      await api('/config', { method: 'PUT', body: configPayload(nextConfig) });
      const response = await withBusy(button, 'Сохранение…', () => api('/credentials', {
        method: 'PUT', body: { api_key: apiKey, api_secret: apiSecret }
      }));
      state.config = normalizeConfig(nextConfig);
      renderMode(mode);
      renderCredentialBadge(Boolean(response.configured ?? true), true);
      showValidationResult('credentialsResult', 'success', 'Ключи сохранены локально. Теперь можно проверить соединение.');
      showToast('success', 'BingX подключён', 'API-данные сохранены в локальном защищённом хранилище.');
      await loadStatus({ silent: true });
    } catch (error) {
      renderCredentialBadge(false, false);
      showValidationResult('credentialsResult', 'error', error.message);
    } finally {
      $('apiKeyInput').value = '';
      $('apiSecretInput').value = '';
      $('credentialsLiveConfirmation').value = '';
    }
  }

  function permissionSummary(permissions) {
    if (!permissions || typeof permissions !== 'object') return '';
    const enabled = Object.entries(permissions)
      .filter(([, value]) => value === true || String(value).toLowerCase() === 'true')
      .map(([name]) => name.replaceAll('_', ' '))
      .slice(0, 6);
    return enabled.length ? ` Права: ${enabled.join(', ')}.` : '';
  }

  async function validateExchangeCredentials() {
    const button = $('validateCredentialsButton');
    try {
      const response = await withBusy(button, 'Проверка…', () => api('/credentials/validate', { method: 'POST', body: {} }));
      const ok = response.ok !== false;
      const message = redact(response.message || (ok ? 'Соединение с BingX установлено.' : 'BingX отклонила ключи.'));
      showValidationResult('credentialsResult', ok ? 'success' : 'error', `${message}${permissionSummary(response.permissions)}`);
      renderCredentialBadge(true, ok);
      showToast(ok ? 'success' : 'error', ok ? 'Соединение работает' : 'Ошибка проверки', message);
      await loadStatus({ silent: true });
    } catch (error) {
      renderCredentialBadge(true, false);
      showValidationResult('credentialsResult', 'error', error.message);
    }
  }

  async function saveCryptetCredentials(event) {
    event.preventDefault();
    const login = $('cryptetLoginInput').value.trim();
    const password = $('cryptetPasswordInput').value;
    if (login.length < 3 || password.trim().length < 6) {
      showValidationResult('cryptetCredentialsResult', 'error', 'Логин должен содержать не менее 3, пароль — не менее 6 символов.');
      return;
    }
    try {
      const response = await withBusy($('saveCryptetCredentialsButton'), 'Сохранение…', () => api('/cryptet/credentials', {
        method: 'PUT', body: { login, password }
      }));
      state.cryptetConfigured = Boolean(response.configured ?? true);
      state.cryptetPremium = null;
      renderCryptetState();
      showValidationResult('cryptetCredentialsResult', 'success', 'Данные сохранены локально. Выполните проверку Premium.');
      showToast('success', 'CryptET сохранён', 'Пароль помещён в локальное защищённое хранилище.');
      await loadStatus({ silent: true });
    } catch (error) {
      showValidationResult('cryptetCredentialsResult', 'error', error.message);
    } finally {
      $('cryptetLoginInput').value = '';
      $('cryptetPasswordInput').value = '';
    }
  }

  async function validateCryptetCredentials() {
    try {
      const response = await withBusy($('validateCryptetCredentialsButton'), 'Проверка…', () => api('/cryptet/credentials/validate', { method: 'POST', body: {} }));
      const ok = response.ok !== false;
      state.cryptetConfigured = true;
      if (typeof response.premium === 'boolean') state.cryptetPremium = response.premium;
      renderCryptetState();
      const defaultMessage = ok
        ? state.cryptetPremium ? 'Premium-доступ подтверждён.' : 'Вход выполнен, но Premium не подтверждён.'
        : 'Не удалось войти в CryptET.';
      showValidationResult('cryptetCredentialsResult', ok ? 'success' : 'error', response.message || defaultMessage);
      showToast(ok ? 'success' : 'error', ok ? 'CryptET доступен' : 'Ошибка CryptET', response.message || defaultMessage);
      await loadStatus({ silent: true });
    } catch (error) {
      showValidationResult('cryptetCredentialsResult', 'error', error.message);
    }
  }

  function openDeleteCredentialsDialog(target) {
    state.deleteCredentialTarget = target;
    const exchange = target === 'exchange';
    setText('deleteDialogTitle', exchange ? 'Удалить API-ключи BingX?' : 'Удалить данные CryptET?');
    $('deleteCredentialsDialog').querySelector('form > p').textContent = exchange
      ? 'Биржа будет отключена. Автоторговля не сможет исполнять сигналы.'
      : 'Источник потеряет Premium-сессию. Сохранённый пароль и cookie будут удалены локально.';
    openDialog($('deleteCredentialsDialog'));
  }

  async function confirmDeleteCredentials(event) {
    event.preventDefault();
    const target = state.deleteCredentialTarget;
    const endpoint = target === 'exchange' ? '/credentials' : '/cryptet/credentials';
    try {
      await withBusy($('confirmDeleteCredentialsButton'), 'Удаление…', () => api(endpoint, { method: 'DELETE' }));
      $('deleteCredentialsDialog').close();
      if (target === 'exchange') {
        renderCredentialBadge(false);
        $('apiKeyInput').value = '';
        $('apiSecretInput').value = '';
        showValidationResult('credentialsResult', 'success', 'API-ключи удалены.');
      } else {
        state.cryptetConfigured = false;
        state.cryptetPremium = null;
        renderCryptetState();
        $('cryptetLoginInput').value = '';
        $('cryptetPasswordInput').value = '';
        showValidationResult('cryptetCredentialsResult', 'success', 'Данные CryptET удалены.');
      }
      showToast('success', 'Данные удалены', target === 'exchange' ? 'BingX отключена.' : 'CryptET отключён.');
      await loadStatus({ silent: true });
    } catch (error) {
      showToast('error', 'Не удалось удалить', redact(error.message));
    }
  }

  async function setAutomation(enabled, confirmation) {
    const toggle = $('automationToggle');
    if (toggle) toggle.disabled = true;
    try {
      const body = enabled && confirmation ? { confirmation } : {};
      await api(enabled ? '/automation/start' : '/automation/stop', { method: 'POST', body });
      if (!state.status) state.status = {};
      state.status.automation = { ...(state.status.automation || {}), enabled };
      renderAutomationControl(enabled, Boolean(state.status.automation.kill_switch));
      if (state.terminalInitialized) {
        renderCopyCoinSelector();
        renderCopyBrowserTabs();
        renderCopyAutomationState();
      }
      showToast('success', enabled ? 'Автоторговля запущена' : 'Автоторговля остановлена', enabled
        ? 'Разрешённые сигналы могут открывать позиции.'
        : 'Новые позиции по сигналам открываться не будут.');
      await loadStatus({ silent: true });
    } catch (error) {
      renderAutomationControl(!enabled, Boolean(state.status?.automation?.kill_switch));
      if (state.terminalInitialized) renderCopyAutomationState();
      showToast('error', 'Команда не выполнена', redact(error.message));
    } finally {
      if (toggle) toggle.disabled = Boolean(state.status?.automation?.kill_switch);
    }
  }

  function handleAutomationToggle(event) {
    const requested = event.target.checked;
    const current = Boolean(state.status?.automation?.enabled);
    event.target.checked = current;
    if (!requested) {
      setAutomation(false);
      return;
    }
    if (state.config.mode === 'live') {
      $('automationLiveConfirmation').value = '';
      openDialog($('automationLiveDialog'));
      return;
    }
    setAutomation(true);
  }

  function handleCopyMasterButton() {
    if (copyAutomationEnabled()) return;
    if (state.config.mode === 'live') {
      $('automationLiveConfirmation').value = '';
      openDialog($('automationLiveDialog'));
      return;
    }
    setAutomation(true);
  }

  async function confirmLiveAutomation(event) {
    event.preventDefault();
    if (!liveConfirmed('automationLiveConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Введите LIVE без пробелов.');
      $('automationLiveConfirmation').focus();
      return;
    }
    $('automationLiveDialog').close();
    await setAutomation(true, 'LIVE');
    $('automationLiveConfirmation').value = '';
  }

  function openKillSwitchDialog() {
    $('killClosePositions').checked = false;
    $('killLiveConfirmation').value = '';
    $('killLivePanel').hidden = state.config.mode !== 'live';
    openDialog($('killSwitchDialog'));
  }

  async function activateKillSwitch(event) {
    event.preventDefault();
    if (state.config.mode === 'live' && !liveConfirmed('killLiveConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Для режима Live введите LIVE без пробелов.');
      $('killLiveConfirmation').focus();
      return;
    }
    const body = {
      cancel_orders: true,
      close_positions: $('killClosePositions').checked
    };
    if (state.config.mode === 'live') body.confirmation = 'LIVE';

    try {
      await withBusy($('confirmKillSwitchButton'), 'Остановка…', () => api('/kill-switch', { method: 'POST', body }));
      $('killSwitchDialog').close();
      if (!state.status) state.status = {};
      state.status.automation = { enabled: false, kill_switch: true };
      renderAutomationControl(false, true);
      showToast('warning', 'Kill switch активирован', body.close_positions
        ? 'Автоторговля остановлена, ордера отменены, позиции отправлены на закрытие.'
        : 'Автоторговля остановлена, активные ордера отменены.');
      await Promise.allSettled([loadStatus({ silent: true }), loadPositions(), loadOrders(), loadBalances(), loadEvents()]);
    } catch (error) {
      showToast('error', 'Аварийная остановка не подтверждена', redact(error.message));
    }
  }

  function updateSpotPriceVisibility() {
    const isLimit = $('spotOrderType').value === 'Limit';
    $('spotPriceField').hidden = !isLimit;
    $('spotPrice').required = isLimit;
    if (!isLimit) $('spotPrice').value = '';
    syncSpotOrderControls();
  }

  function syncSpotAmountMode({ clear = false } = {}) {
    const quoteMode = document.querySelector('input[name="spotAmountMode"]:checked')?.value === 'quote';
    setText('spotOrderAmountLabel', quoteMode ? 'Сумма заявки' : 'Количество в базовой валюте');
    setText('spotOrderAmountUnit', quoteMode ? 'USDT' : terminalSymbolMeta(state.manualSymbol).coin);
    if ($('spotQty')) {
      $('spotQty').step = String(quoteMode ? 1 : activeQuantityStep());
      $('spotQty').placeholder = quoteMode ? 'Например, 50' : 'Введите количество';
      if (clear) $('spotQty').value = '';
    }
  }

  function syncSpotOrderControls() {
    const button = $('spotOrderSubmit');
    if (!button) return;
    const side = document.querySelector('input[name="side"]:checked')?.value || 'Buy';
    button.className = `ticket-submit ${side === 'Buy' ? 'long' : 'short'}`;
    button.disabled = state.manualMarketIsDemo;
    button.title = state.manualMarketIsDemo ? 'Ожидаются реальные спотовые котировки BingX' : '';
    button.textContent = state.manualMarketIsDemo ? 'Реальные котировки недоступны' : 'Разместить заявку';
  }

  function prepareSpotOrder(event) {
    event.preventDefault();
    if (state.manualMarket !== 'spot') return;
    if (state.manualMarketIsDemo) {
      showToast('error', 'Ордер заблокирован', 'Нельзя отправлять заявку по синтетическим свечам. Дождитесь реальных котировок BingX.');
      return;
    }
    const symbol = normalizeSymbol($('spotSymbol').value);
    const side = document.querySelector('input[name="side"]:checked')?.value || 'Buy';
    const orderType = $('spotOrderType').value;
    const amountMode = document.querySelector('input[name="spotAmountMode"]:checked')?.value === 'quote' ? 'quote' : 'quantity';
    const amount = Number($('spotQty').value);
    const price = orderType === 'Limit' ? Number($('spotPrice').value) : null;

    if (symbol.length < 4) {
      showToast('error', 'Некорректная пара', 'Например: BTCUSDT.');
      $('spotSymbol').focus();
      return;
    }
    if (!Number.isFinite(amount) || amount <= 0) {
      showToast('error', amountMode === 'quote' ? 'Некорректная сумма' : 'Некорректное количество', amountMode === 'quote' ? 'Сумма в USDT должна быть больше нуля.' : 'Количество должно быть больше нуля.');
      $('spotQty').focus();
      return;
    }
    if (orderType === 'Limit' && (!Number.isFinite(price) || price <= 0)) {
      showToast('error', 'Некорректная цена', 'Лимитная цена должна быть больше нуля.');
      $('spotPrice').focus();
      return;
    }

    let orderAmountPayload;
    let calculatedQuantity = null;
    if (amountMode === 'quote' && orderType === 'Limit') {
      calculatedQuantity = roundToStep(amount / price, activeQuantityStep(), 'down');
      if (calculatedQuantity === null || calculatedQuantity <= 0) {
        return showToast('error', 'Сумма слишком мала', 'По этой цене сумма не образует минимальное количество выбранной валюты.');
      }
      orderAmountPayload = { qty: calculatedQuantity };
    } else if (amountMode === 'quote') {
      orderAmountPayload = { quote_order_qty: amount };
    } else {
      orderAmountPayload = { qty: amount };
    }
    state.pendingSpotOrder = { symbol, side, order_type: orderType, ...orderAmountPayload, ...(price !== null ? { price } : {}) };
    const summary = $('spotOrderSummary');
    const fields = [
      ['Пара', symbol], ['Сторона', side === 'Buy' ? 'Купить' : 'Продать'],
      ['Тип', orderType === 'Market' ? 'Рыночный' : 'Лимитный'],
      [amountMode === 'quote' ? 'Сумма' : 'Количество', amountMode === 'quote' ? formatMoney(amount) : formatNumber(amount)],
      ...(calculatedQuantity !== null ? [['Расчётное количество', formatNumber(calculatedQuantity)]] : []),
      ['Цена', price !== null ? `${formatNumber(price)} USDT` : 'По рынку'], ['Режим', modeLabel(state.config.mode)]
    ];
    summary.innerHTML = fields.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join('');
    $('spotLivePanel').hidden = state.config.mode !== 'live';
    $('spotLiveConfirmation').value = '';
    openDialog($('spotConfirmDialog'));
  }

  async function submitSpotOrder(event) {
    event.preventDefault();
    if (!state.pendingSpotOrder) return;
    if (state.config.mode === 'live' && !liveConfirmed('spotLiveConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Для режима Live введите LIVE без пробелов.');
      $('spotLiveConfirmation').focus();
      return;
    }

    const payload = { ...state.pendingSpotOrder };
    if (state.config.mode === 'live') payload.confirmation = 'LIVE';
    try {
      const response = await withBusy($('confirmSpotOrderButton'), 'Отправка…', () => api('/spot/order', { method: 'POST', body: payload }));
      $('spotConfirmDialog').close();
      resetSpotTicket();
      state.pendingSpotOrder = null;
      showToast('success', 'Ордер принят', response.message || `${payload.symbol}: заявка передана в торговый движок.`);
      await Promise.allSettled([loadOrders(), loadBalances(), loadAccountSummary(), loadEvents()]);
    } catch (error) {
      showToast('error', 'Ордер не отправлен', redact(error.message));
    }
  }

  function openTradeAction(button) {
    const action = button?.dataset.tradeAction;
    if (action === 'manage-protection') {
      openProtectionDialog(button);
      return;
    }
    const id = String(button?.dataset.tradeId || '').trim();
    const symbol = normalizeSymbol(button?.dataset.tradeSymbol);
    if (!['close-position', 'cancel-order'].includes(action) || !id || !symbol) return;
    const market = button.dataset.tradeMarket === 'spot' ? 'spot' : 'futures';
    state.pendingTradeAction = { action, id, symbol, market };
    const closing = action === 'close-position';
    setText('tradeActionTitle', closing ? 'Закрыть открытую позицию?' : 'Отменить открытую заявку?');
    setText('tradeActionText', closing
      ? `${symbol}: будет отправлена рыночная заявка на полное закрытие позиции. Возможно проскальзывание.`
      : `${symbol}: выбранная ${market === 'spot' ? 'спотовая' : 'фьючерсная'} заявка будет отменена.`);
    setText('confirmTradeActionButton', closing ? 'Закрыть ордер' : 'Отменить заявку');
    $('tradeActionLivePanel').hidden = state.config.mode !== 'live';
    $('tradeActionLiveConfirmation').value = '';
    openDialog($('tradeActionDialog'));
  }

  function pendingProtectionPosition() {
    const pending = state.pendingProtection;
    if (!pending) return null;
    const matches = state.positions.filter((item) => (
      String(firstDefined(item, ['id', 'positionId', 'positionID', 'position_id'], '') || '') === pending.id
      && normalizeSymbol(firstDefined(item, ['symbol', 'pair'], '')) === pending.symbol
      && matchesManualMarket(item)
    ));
    return matches.length === 1 ? matches[0] : null;
  }

  function syncProtectionSummary() {
    const position = pendingProtectionPosition();
    const summary = $('protectionSummary');
    if (!position || !summary) return;
    const [sideLabel] = signalSide(position);
    const mark = positionReferencePrice(position, state.pendingProtection.symbol);
    const stopLoss = nullableNumber($('protectionStopLoss')?.value);
    const takeProfit = nullableNumber($('protectionTakeProfit')?.value);
    const entryPrice = positionEntryPrice(position);
    const quantity = Math.abs(finiteNumber(firstDefined(
      position,
      ['qty', 'quantity', 'size', 'positionAmt', 'amount'],
      0
    )));
    summary.innerHTML = `<strong>${escapeHtml(state.pendingProtection.symbol)} · ${sideLabel === 'LONG' ? 'Лонг' : 'Шорт'}</strong>
      <span>${mark === null
        ? 'Марк-цену проверит BingX при сохранении'
        : `Марк-цена ${escapeHtml(compactPrice(mark))} USDT`}</span>
      <span>SL ${escapeHtml(stopLoss === null ? 'без изменения' : `${compactPrice(stopLoss)} USDT`)} · TP ${escapeHtml(takeProfit === null ? 'без изменения' : `${compactPrice(takeProfit)} USDT`)}</span>`;
    setRiskPnlPreview(
      'protectionStopLossPnl',
      'SL',
      stopLoss,
      estimatedPnlAtPrice({
        entryPrice,
        exitPrice: stopLoss,
        quantity,
        side: sideLabel
      }),
      'без изменения'
    );
    setRiskPnlPreview(
      'protectionTakeProfitPnl',
      'TP',
      takeProfit,
      estimatedPnlAtPrice({
        entryPrice,
        exitPrice: takeProfit,
        quantity,
        side: sideLabel
      }),
      'без изменения'
    );
  }

  async function openProtectionDialog(button) {
    const id = String(button?.dataset.tradeId || '').trim();
    const symbol = normalizeSymbol(button?.dataset.tradeSymbol);
    if (!id || !symbol) return;
    state.pendingProtection = { id, symbol };
    $('protectionPositionId').value = id;
    $('protectionSymbol').value = symbol;
    let position = pendingProtectionPosition();
    if (!position) {
      state.pendingProtection = null;
      showToast('error', 'Позиция не найдена', 'Состояние позиции уже изменилось. Обновите список.');
      return;
    }
    if (positionReferencePrice(position, symbol) === null) {
      button.disabled = true;
      try {
        await loadPositionMarketContext(symbol, { force: true });
      } finally {
        if (button.isConnected) button.disabled = false;
      }
      if (
        state.pendingProtection?.id !== id
        || state.pendingProtection?.symbol !== symbol
      ) {
        return;
      }
      position = pendingProtectionPosition();
      if (!position) {
        state.pendingProtection = null;
        showToast('error', 'Позиция не найдена', 'Состояние позиции изменилось во время обновления цены.');
        return;
      }
    }
    const stopLoss = firstDefined(position, ['stop_loss', 'stopLoss', 'sl'], '');
    const takeProfit = firstDefined(position, ['take_profit', 'takeProfit', 'tp'], '');
    $('protectionStopLoss').value = stopLoss ?? '';
    $('protectionTakeProfit').value = takeProfit ?? '';
    const step = priceStepForSymbol(symbol, 'futures');
    $('protectionStopLoss').step = String(step);
    $('protectionTakeProfit').step = String(step);
    setText(
      'protectionTitle',
      stopLoss || takeProfit ? 'Изменить защиту позиции' : 'Добавить защиту позиции'
    );
    $('protectionLivePanel').hidden = state.config.mode !== 'live';
    $('protectionLiveConfirmation').value = '';
    syncProtectionSummary();
    openDialog($('protectionDialog'));
  }

  async function submitProtection(event) {
    event.preventDefault();
    const pending = state.pendingProtection;
    const position = pendingProtectionPosition();
    if (!pending || !position) {
      closeDialogById('protectionDialog');
      return showToast('error', 'Позиция не найдена', 'Состояние позиции изменилось до отправки.');
    }
    if (state.config.mode === 'live' && !liveConfirmed('protectionLiveConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Для изменения защиты реальной позиции введите LIVE.');
      $('protectionLiveConfirmation').focus();
      return;
    }
    const stopLoss = nullableNumber($('protectionStopLoss').value);
    const takeProfit = nullableNumber($('protectionTakeProfit').value);
    if (stopLoss === null && takeProfit === null) {
      return showToast('error', 'Укажите защиту', 'Введите Stop Loss, Take Profit или оба уровня.');
    }
    if ((stopLoss !== null && stopLoss <= 0) || (takeProfit !== null && takeProfit <= 0)) {
      return showToast('error', 'Некорректная цена', 'Уровни защиты должны быть больше нуля.');
    }
    const [sideLabel] = signalSide(position);
    const mark = positionReferencePrice(position, pending.symbol);
    const valid = mark === null || (sideLabel === 'LONG'
      ? (stopLoss === null || stopLoss < mark) && (takeProfit === null || takeProfit > mark)
      : (stopLoss === null || stopLoss > mark) && (takeProfit === null || takeProfit < mark));
    if (!valid) {
      return showToast(
        'error',
        'Проверьте уровни',
        sideLabel === 'LONG'
          ? 'Для лонга Stop Loss должен быть ниже, а Take Profit выше текущей цены.'
          : 'Для шорта Take Profit должен быть ниже, а Stop Loss выше текущей цены.'
      );
    }
    const body = {
      symbol: pending.symbol,
      ...(stopLoss !== null ? { stop_loss: stopLoss } : {}),
      ...(takeProfit !== null ? { take_profit: takeProfit } : {}),
      ...(state.config.mode === 'live' ? { confirmation: 'LIVE' } : {})
    };
    try {
      await withBusy(
        $('saveProtectionButton'),
        'Сохранение…',
        () => api(`/positions/${encodeURIComponent(pending.id)}/protection`, {
          method: 'PATCH',
          body
        })
      );
      closeDialogById('protectionDialog');
      state.pendingProtection = null;
      showToast('success', 'Защита обновлена', `${pending.symbol}: новые уровни переданы торговому движку.`);
      await Promise.allSettled([loadPositions(), loadOrders(), loadEvents()]);
    } catch (error) {
      showToast('error', 'Защита не обновлена', error.message);
    }
  }

  async function submitTradeAction(event) {
    event.preventDefault();
    const action = state.pendingTradeAction;
    if (!action) return closeDialogById('tradeActionDialog');
    if (state.config.mode === 'live' && !liveConfirmed('tradeActionLiveConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Для действия с реальным счётом введите LIVE.');
      $('tradeActionLiveConfirmation').focus();
      return;
    }
    const body = {
      symbol: action.symbol,
      ...(action.action === 'cancel-order' ? { market: action.market } : {}),
      ...(state.config.mode === 'live' ? { confirmation: 'LIVE' } : {})
    };
    const endpoint = action.action === 'close-position'
      ? `/positions/${encodeURIComponent(action.id)}/close`
      : `/orders/${encodeURIComponent(action.id)}/cancel`;
    try {
      await withBusy($('confirmTradeActionButton'), 'Выполнение…', () => api(endpoint, { method: 'POST', body }));
      closeDialogById('tradeActionDialog');
      showToast('success', action.action === 'close-position' ? 'Позиция закрывается' : 'Заявка отменена', `${action.symbol}: команда принята торговым движком.`);
      state.pendingTradeAction = null;
      await Promise.allSettled([loadPositions(), loadOrders(), loadBalances(), loadAccountSummary(), loadEvents(), loadManualTradeHistory()]);
    } catch (error) {
      showToast('error', action.action === 'close-position' ? 'Позиция не закрыта' : 'Заявка не отменена', error.message);
    }
  }

  function openDialog(dialog) {
    if (!dialog) return;
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  }

  function closeDialogById(id) {
    const dialog = $(id);
    if (!dialog) return;
    if (typeof dialog.close === 'function') dialog.close();
    else dialog.removeAttribute('open');
  }

  function showToast(type, title, message) {
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.setAttribute('role', type === 'error' ? 'alert' : 'status');
    const iconPath = type === 'success'
      ? 'M9 16.2 4.8 12l-1.4 1.4L9 19 21 7l-1.4-1.4z'
      : type === 'error'
        ? 'M7 7l10 10m0-10L7 17'
        : 'M11 17h2v2h-2zm0-10h2v8h-2zm1-5a10 10 0 1 0 0 20 10 10 0 0 0 0-20';
    toast.innerHTML = `
      <span class="toast-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${iconPath}"${type === 'error' ? ' stroke="currentColor" stroke-width="2" fill="none"' : ''}/></svg></span>
      <div><strong>${escapeHtml(title)}</strong><p>${escapeHtml(redact(message))}</p></div>
      <button class="toast-close" type="button" aria-label="Закрыть"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10m0-10L7 17" stroke="currentColor" stroke-width="2" fill="none"/></svg></button>`;
    const remove = () => {
      if (!toast.isConnected) return;
      toast.classList.add('is-leaving');
      window.setTimeout(() => toast.remove(), 200);
    };
    toast.querySelector('.toast-close').addEventListener('click', remove);
    $('toastRegion').append(toast);
    window.setTimeout(remove, type === 'error' ? 8_000 : 5_000);
  }

  async function runSectionRefresh(button, tasks) {
    button.classList.add('is-loading');
    button.disabled = true;
    const results = await Promise.allSettled(tasks.map((task) => task()));
    button.classList.remove('is-loading');
    button.disabled = false;
    const failure = results.find((result) => result.status === 'rejected');
    if (failure) showToast('error', 'Не удалось обновить', redact(failure.reason?.message));
  }

  function terminalSymbolMeta(symbol) {
    return TERMINAL_SYMBOLS.find((item) => item.symbol === symbol)
      || { symbol, coin: symbol.replace(/USDT$/, ''), glyph: symbol.charAt(0), icon: null, base: 1, change: 0 };
  }

  function terminalSymbols() {
    const configured = Object.keys(state.config?.pairs || {}).map(normalizeSymbol).filter(Boolean);
    const merged = [...new Set([...configured, ...TERMINAL_SYMBOLS.map((item) => item.symbol)])];
    return merged.map(terminalSymbolMeta);
  }

  function manualAvailableSymbols() {
    const available = [...(state.instrumentSpecs[state.manualMarket]?.keys() || [])];
    const symbols = available.length
      ? available
      : terminalSymbols().map((item) => item.symbol);
    if (state.manualSymbol && !symbols.includes(state.manualSymbol)) symbols.unshift(state.manualSymbol);
    return [...new Set(symbols)].map(terminalSymbolMeta);
  }

  function currentInstrumentSpec(
    symbol = state.manualSymbol,
    market = state.manualMarket
  ) {
    return state.instrumentSpecs[market]?.get(normalizeSymbol(symbol)) || null;
  }

  function selectedManualSide() {
    return document.querySelector('input[name="manualSide"]:checked')?.value === 'Sell'
      ? 'Short'
      : 'Long';
  }

  function manualLeverageMaximum(side = selectedManualSide()) {
    const spec = currentInstrumentSpec();
    const field = side === 'Short' ? 'max_short_leverage' : 'max_long_leverage';
    const alias = side === 'Short' ? 'maxShortLeverage' : 'maxLongLeverage';
    const documented = nullableNumber(firstDefined(spec, [field, alias], null));
    return Number.isInteger(documented) && documented >= 1
      ? documented
      : 100;
  }

  function effectiveFeeRates() {
    const costs = state.manualTradingCosts;
    const spec = currentInstrumentSpec();
    const maker = nullableNumber(firstDefined(costs, [
      'maker_rate', 'maker_fee_rate', 'makerCommissionRate'
    ], firstDefined(spec, ['maker_fee_rate', 'makerFeeRate'], null)));
    const taker = nullableNumber(firstDefined(costs, [
      'taker_rate', 'taker_fee_rate', 'takerCommissionRate'
    ], firstDefined(spec, ['taker_fee_rate', 'takerFeeRate'], null)));
    return {
      maker: maker !== null && maker >= 0 ? maker : null,
      taker: taker !== null && taker >= 0 ? taker : null,
      source: firstDefined(costs, ['source'], maker !== null || taker !== null ? 'contract' : null)
    };
  }

  function estimatedRoundTripCommission(notional, orderType = 'Market') {
    if (!Number.isFinite(notional) || notional <= 0) return null;
    const rates = effectiveFeeRates();
    if (rates.taker === null) return null;
    // A regular limit can execute immediately as taker. Use the conservative
    // taker rate unless BingX later exposes a guaranteed PostOnly choice.
    const entryRate = orderType === 'Limit'
      ? Math.max(rates.maker ?? rates.taker, rates.taker)
      : rates.taker;
    return {
      entry: notional * entryRate,
      exit: notional * rates.taker,
      total: notional * (entryRate + rates.taker),
      entryRate,
      exitRate: rates.taker,
      source: rates.source
    };
  }

  function baseAssetUnit(symbol = state.manualSymbol) {
    const normalized = normalizeSymbol(symbol);
    const quoteAssets = ['USDT', 'USDC', 'FDUSD', 'BUSD', 'USD'];
    const quote = quoteAssets.find((asset) => normalized.endsWith(asset));
    return (quote ? normalized.slice(0, -quote.length) : normalized) || 'BASE';
  }

  function syncManualUnitLabels(symbol = state.manualSymbol) {
    const baseUnit = baseAssetUnit(symbol);
    setText('manualVolume24Label', `Объём (${baseUnit})`);
    setText('manualOrderBookQuantityLabel', `Объём (${baseUnit})`);
    setText('manualOrderBookTotalLabel', 'Накопл. (USDT)');
  }

  function tradeDirection(side) {
    const raw = String(side ?? '').toLowerCase();
    if (raw.includes('long') || raw.includes('buy')) return 1;
    if (raw.includes('short') || raw.includes('sell')) return -1;
    return 0;
  }

  function estimatedPnlAtPrice({
    entryPrice,
    exitPrice,
    quantity,
    side,
    orderType = 'Market'
  }) {
    const entry = nullableNumber(entryPrice);
    const exit = nullableNumber(exitPrice);
    const qty = nullableNumber(quantity);
    const direction = tradeDirection(side);
    if (
      entry === null || entry <= 0
      || exit === null || exit <= 0
      || qty === null || qty <= 0
      || direction === 0
    ) return null;
    const gross = (exit - entry) * qty * direction;
    const rates = effectiveFeeRates();
    let commission = null;
    if (rates.taker !== null) {
      const entryRate = orderType === 'Limit'
        ? Math.max(rates.maker ?? rates.taker, rates.taker)
        : rates.taker;
      commission = (entry * qty * entryRate) + (exit * qty * rates.taker);
    }
    return {
      gross,
      commission,
      net: gross - (commission ?? 0),
      feeKnown: commission !== null
    };
  }

  function formatHypotheticalPnl(outcome) {
    if (!outcome) return 'расчёт недоступен';
    return outcome.feeKnown
      ? `${formatMoney(outcome.net, true)} после расчётной комиссии ${formatMoney(outcome.commission)}`
      : `${formatMoney(outcome.gross, true)} без комиссии — ставка недоступна`;
  }

  function setRiskPnlPreview(id, label, level, outcome, emptyText = 'уровень не задан') {
    const node = $(id);
    if (!node) return;
    if (level === null) {
      node.textContent = `PnL при ${label} — ${emptyText}`;
      node.className = 'risk-pnl-preview is-neutral';
      node.removeAttribute('title');
      return;
    }
    if (!outcome) {
      node.textContent = `PnL при ${label} — укажите маржу и плечо`;
      node.className = 'risk-pnl-preview is-neutral';
      node.title = 'Для расчёта нужны цена входа, размер позиции и направление.';
      return;
    }
    const displayed = outcome.feeKnown ? outcome.net : outcome.gross;
    node.textContent = `PnL при ${label} ≈ ${formatMoney(displayed, true)}${outcome.feeKnown ? ' с комиссией' : ' без комиссии'}`;
    node.className = `risk-pnl-preview ${displayed > 0 ? 'is-positive' : displayed < 0 ? 'is-negative' : 'is-neutral'}`;
    node.title = `Движение цены: ${formatMoney(outcome.gross, true)}. ${
      outcome.feeKnown
        ? `Расчётная комиссия входа и выхода: ${formatMoney(outcome.commission)}.`
        : 'Ставка комиссии BingX недоступна.'
    } Funding не включён: момент срабатывания неизвестен.`;
  }

  function currentMarketPrice() {
    const candlePrice = nullableNumber(state.manualCandles[state.manualCandles.length - 1]?.close);
    if (candlePrice !== null && candlePrice > 0) return candlePrice;
    const quotePrice = nullableNumber(state.marketQuotes.get(state.manualSymbol)?.price);
    if (quotePrice !== null && quotePrice > 0) return quotePrice;
    return terminalSymbolMeta(state.manualSymbol).base;
  }

  function fallbackPriceStep(symbol, market = state.manualMarket) {
    const steps = {
      BTCUSDT: market === 'spot' ? .01 : .1,
      ETHUSDT: .01,
      SOLUSDT: .001,
      XRPUSDT: .0001,
      ADAUSDT: .0001,
      DOGEUSDT: .00001,
      LINKUSDT: .001,
      LTCUSDT: .01,
      TRXUSDT: .00001
    };
    return steps[symbol] || Math.max(1e-8, 10 ** (Math.floor(Math.log10(Math.max(currentMarketPrice(), 1e-8))) - 5));
  }

  function priceStepForSymbol(symbol = state.manualSymbol, market = state.manualMarket) {
    const spec = currentInstrumentSpec(symbol, market);
    const explicit = nullableNumber(firstDefined(spec, ['tick_size', 'tickSize'], null));
    if (explicit !== null && explicit > 0) return explicit;
    const precision = nullableNumber(firstDefined(spec, ['price_precision', 'pricePrecision'], null));
    if (precision !== null && Number.isInteger(precision) && precision >= 0 && precision <= 12) {
      return 10 ** -precision;
    }
    return fallbackPriceStep(symbol, market);
  }

  function activePriceStep() {
    return priceStepForSymbol();
  }

  function activeQuantityStep() {
    const spec = currentInstrumentSpec();
    const explicit = nullableNumber(firstDefined(spec, ['step_size', 'stepSize'], null));
    if (explicit !== null && explicit > 0) return explicit;
    const precision = nullableNumber(firstDefined(spec, ['quantity_precision', 'quantityPrecision'], null));
    if (precision !== null && Number.isInteger(precision) && precision >= 0 && precision <= 12) {
      return 10 ** -precision;
    }
    return .000001;
  }

  function decimalPlaces(value) {
    const text = Number(value).toFixed(12).replace(/0+$/, '');
    return text.includes('.') ? text.split('.')[1].length : 0;
  }

  function roundToStep(value, step, mode = 'nearest') {
    if (!Number.isFinite(value) || !Number.isFinite(step) || step <= 0) return null;
    const scaled = value / step;
    const rounded = mode === 'down' ? Math.floor(scaled + 1e-10) : Math.round(scaled);
    return Number((rounded * step).toFixed(Math.min(12, decimalPlaces(step))));
  }

  function applyInstrumentSpecToTicket() {
    const priceStep = activePriceStep();
    const quantityStep = activeQuantityStep();
    ['manualLimitPrice', 'manualStopLoss', 'manualTakeProfit', 'spotPrice'].forEach((id) => {
      const input = $(id);
      if (input) input.step = String(priceStep);
    });
    if ($('spotQty')) $('spotQty').step = String(quantityStep);
    setText('manualPriceStepHint', `Минимальный шаг ${compactPrice(priceStep)} USDT`);
    const maximum = manualLeverageMaximum();
    const leverageInput = $('manualLeverage');
    const leverageRange = $('manualLeverageRange');
    if (leverageInput) {
      leverageInput.max = String(maximum);
      leverageInput.placeholder = `1–${maximum}`;
    }
    if (leverageRange) {
      leverageRange.max = String(maximum);
      leverageRange.setAttribute(
        'aria-label', `Выбрать плечо от 1 до ${maximum}`
      );
    }
    setText('manualLeverageRangeLabel', `Плечо от 1× до ${maximum}×`);
    if (
      nullableNumber(leverageInput?.value) !== null
      && Number(leverageInput.value) > maximum
    ) {
      setManualLeverage(maximum);
    }
  }

  async function loadInstrumentSpecs(market = state.manualMarket, force = false) {
    if (!['spot', 'futures'].includes(market)) return null;
    if (!force && state.instrumentSpecs[market].size) {
      if (market === state.manualMarket) applyInstrumentSpecToTicket();
      return state.instrumentSpecs[market];
    }
    try {
      const payload = await api(`/market/symbols?market=${encodeURIComponent(market)}`, { timeout: 8_000 });
      const map = new Map();
      itemsFrom(payload).forEach((item) => {
        const symbol = normalizeSymbol(firstDefined(item, ['symbol', 'exchange_symbol']));
        if (symbol) map.set(symbol, item);
      });
      state.instrumentSpecs[market] = map;
      if (market === state.manualMarket) {
        applyInstrumentSpecToTicket();
        if (state.terminalInitialized) renderManualPairList($('pairSearchInput')?.value || '');
      }
      return map;
    } catch (_) {
      if (market === state.manualMarket) applyInstrumentSpecToTicket();
      return null;
    }
  }

  function normalizeOrderBookSide(levels, side) {
    let cumulativeQuantity = 0;
    let cumulativeQuote = 0;
    return levels.map((level) => {
      const price = Number(Array.isArray(level) ? level[0] : firstDefined(level, ['price', 'p']));
      const quantity = Number(Array.isArray(level) ? level[1] : firstDefined(level, ['quantity', 'qty', 'size', 'q']));
      if (!Number.isFinite(price) || price <= 0 || !Number.isFinite(quantity) || quantity <= 0) return null;
      return { price, quantity };
    }).filter(Boolean).sort((left, right) => (
      side === 'ask' ? left.price - right.price : right.price - left.price
    )).map(({ price, quantity }) => {
      cumulativeQuantity += quantity;
      cumulativeQuote += price * quantity;
      return { price, quantity, cumulativeQuantity, cumulativeQuote };
    });
  }

  function orderBookLevelMarkup(level, side, maximumCumulative, baseUnit) {
    const ratio = maximumCumulative > 0
      ? level.cumulativeQuantity / maximumCumulative
      : 0;
    const depth = Math.max(1, Math.min(100, ratio * 100));
    const sideLabel = side === 'ask' ? 'Продажа' : 'Покупка';
    const accessible = `${sideLabel}: цена ${compactPrice(level.price)} USDT, объём ${compactAmount(level.quantity)} ${baseUnit}, накоплено ${compactAmount(level.cumulativeQuote)} USDT`;
    return `<div class="orderbook-row ${side}" style="--depth:${depth.toFixed(2)}%" role="row" aria-label="${escapeHtml(accessible)}">
      <span>${escapeHtml(compactPrice(level.price))}</span>
      <span>${escapeHtml(compactAmount(level.quantity))}</span>
      <span>${escapeHtml(compactAmount(level.cumulativeQuote))}</span>
    </div>`;
  }

  function renderOrderBookPressure(bids, asks, baseUnit) {
    const bidQuantity = bids.reduce((sum, level) => sum + level.quantity, 0);
    const askQuantity = asks.reduce((sum, level) => sum + level.quantity, 0);
    const bidQuote = bids.reduce((sum, level) => sum + (level.price * level.quantity), 0);
    const askQuote = asks.reduce((sum, level) => sum + (level.price * level.quantity), 0);
    const totalQuote = bidQuote + askQuote;
    const buyerPercent = totalQuote > 0 ? (bidQuote / totalQuote) * 100 : 50;
    const sellerPercent = 100 - buyerPercent;
    const delta = buyerPercent - sellerPercent;
    const pressureText = Math.abs(delta) < 5
      ? 'Силы близки'
      : delta > 0
        ? `Покупатели +${Math.abs(delta).toFixed(0)} п.п.`
        : `Продавцы +${Math.abs(delta).toFixed(0)} п.п.`;
    setText('manualOrderBookBuyerPercent', `${buyerPercent.toFixed(0)}%`);
    setText('manualOrderBookSellerPercent', `${sellerPercent.toFixed(0)}%`);
    setText('manualOrderBookBuyerAmount', `${compactAmount(bidQuantity)} ${baseUnit} · ${compactAmount(bidQuote)} USDT`);
    setText('manualOrderBookSellerAmount', `${compactAmount(askQuantity)} ${baseUnit} · ${compactAmount(askQuote)} USDT`);
    setText('manualOrderBookPressureText', pressureText);
    const buyerBar = $('manualOrderBookBuyerBar');
    const sellerBar = $('manualOrderBookSellerBar');
    if (buyerBar) buyerBar.style.width = `${Math.max(1, buyerPercent).toFixed(2)}%`;
    if (sellerBar) sellerBar.style.width = `${Math.max(1, sellerPercent).toFixed(2)}%`;
    const pressure = $('manualOrderBookPressure');
    if (pressure) {
      pressure.setAttribute(
        'aria-label',
        `Видимая ликвидность: покупатели ${buyerPercent.toFixed(0)} процентов, ${compactAmount(bidQuantity)} ${baseUnit}; продавцы ${sellerPercent.toFixed(0)} процентов, ${compactAmount(askQuantity)} ${baseUnit}. Показаны только текущие лимитные заявки.`
      );
      pressure.title = 'Баланс рассчитан по видимой сумме лимитных заявок в выбранной глубине. Он не гарантирует направление следующего движения цены.';
    }
  }

  function renderManualOrderBook(payload) {
    state.manualOrderBook = payload && typeof payload === 'object' ? payload : null;
    const bidsNode = $('manualOrderBookBids');
    const asksNode = $('manualOrderBookAsks');
    if (!bidsNode || !asksNode) return;
    const bids = normalizeOrderBookSide(
      Array.isArray(payload?.bids) ? payload.bids : [],
      'bid'
    ).slice(0, 10);
    const asks = normalizeOrderBookSide(
      Array.isArray(payload?.asks) ? payload.asks : [],
      'ask'
    ).slice(0, 10);
    const maximumCumulative = Math.max(
      bids[bids.length - 1]?.cumulativeQuantity || 0,
      asks[asks.length - 1]?.cumulativeQuantity || 0
    );
    const baseUnit = baseAssetUnit(state.manualSymbol);
    asksNode.innerHTML = asks.slice().reverse().map((level) => (
      orderBookLevelMarkup(level, 'ask', maximumCumulative, baseUnit)
    )).join('') || '<div class="order-book-empty">Нет заявок на продажу</div>';
    bidsNode.innerHTML = bids.map((level) => (
      orderBookLevelMarkup(level, 'bid', maximumCumulative, baseUnit)
    )).join('') || '<div class="order-book-empty">Нет заявок на покупку</div>';
    renderOrderBookPressure(bids, asks, baseUnit);

    const midpoint = nullableNumber(firstDefined(payload, ['midpoint', 'mid_price'], null));
    const spread = nullableNumber(firstDefined(payload, ['spread'], null));
    setText('manualOrderBookMid', midpoint === null ? '—' : compactPrice(midpoint));
    setText('manualOrderBookSpread', spread === null ? '—' : compactPrice(spread));
    const timestamp = firstDefined(payload, ['timestamp', 'time', 'T', 'ts'], null);
    const statusNode = $('manualOrderBookStatus');
    if (statusNode) {
      statusNode.className = 'orderbook-status is-live';
      statusNode.innerHTML = `<i></i>${escapeHtml(timestamp ? `LIVE · ${formatDateTime(timestamp, true)}` : 'BingX · LIVE')}`;
    }
    setText('manualOrderBookSymbol', state.manualSymbol);
    setText('manualOrderBookQuantityLabel', `Объём (${baseUnit})`);
    setText('manualOrderBookTotalLabel', 'Накопл. (USDT)');
    setText('manualOrderBookDepth', `${asks.length} / ${bids.length}`);
    setText('manualOrderBookUpdated', timestamp ? `Обновлено ${formatDateTime(timestamp, true)}` : 'Обновлено сейчас');
    $('manualOrderBook')?.classList.remove('is-loading', 'is-error');
  }

  function renderManualFunding(payload) {
    state.manualFunding = payload && typeof payload === 'object' ? payload : null;
    if (state.manualMarket === 'futures' && state.manualFunding) {
      cachePositionMarketContext(state.manualSymbol, state.manualFunding);
    }
    const rate = nullableNumber(firstDefined(payload, [
      'funding_rate', 'lastFundingRate', 'fundingRate'
    ], null));
    const percent = nullableNumber(firstDefined(payload, ['funding_rate_percent'], null))
      ?? (rate === null ? null : rate * 100);
    const rateNode = $('manualFundingRate');
    if (rateNode) {
      rateNode.textContent = state.manualMarket === 'spot'
        ? 'Не применяется'
        : percent === null
          ? '—'
          : `${percent >= 0 ? '+' : ''}${percent.toFixed(4)}%`;
      rateNode.className = percent > 0 ? 'is-positive' : percent < 0 ? 'is-negative' : '';
    }
    const nextTime = firstDefined(payload, ['next_funding_time', 'nextFundingTime'], null);
    setText('manualFundingTime', state.manualMarket === 'spot'
      ? 'Только для perpetual'
      : nextTime ? `Следующее ${formatDateTime(nextTime, true)}` : 'Время расчёта —');
    updateManualNotional();
    renderManualPositions();
  }

  function cachePositionMarketContext(symbol, payload, fetchedAt = Date.now()) {
    const normalized = normalizeSymbol(symbol);
    if (!normalized) return null;
    const previous = state.positionMarketContexts.get(normalized) || {};
    const markPrice = nullableNumber(firstDefined(payload, [
      'mark_price', 'markPrice', 'index_price', 'indexPrice'
    ], null));
    const fundingRate = nullableNumber(firstDefined(payload, [
      'funding_rate', 'lastFundingRate', 'fundingRate'
    ], null));
    const context = {
      ...previous,
      ...(markPrice !== null && markPrice > 0 ? { markPrice } : {}),
      ...(fundingRate !== null ? { fundingRate } : {}),
      nextFundingTime: firstDefined(payload, [
        'next_funding_time', 'nextFundingTime'
      ], previous.nextFundingTime ?? null),
      fetchedAt
    };
    state.positionMarketContexts.set(normalized, context);
    return context;
  }

  function positionFundingRate(symbol) {
    const normalized = normalizeSymbol(symbol);
    if (normalized === state.manualSymbol) {
      const selected = nullableNumber(firstDefined(state.manualFunding, [
        'funding_rate', 'lastFundingRate', 'fundingRate'
      ], null));
      if (selected !== null) return selected;
    }
    return nullableNumber(
      state.positionMarketContexts.get(normalized)?.fundingRate
    );
  }

  async function loadPositionMarketContext(symbol, { force = false } = {}) {
    const normalized = normalizeSymbol(symbol);
    if (!normalized) return null;
    const existing = state.positionMarketContexts.get(normalized);
    if (
      !force
      && existing
      && Date.now() - finiteNumber(existing.fetchedAt, 0) < FUNDING_POLL_MS
    ) {
      return existing;
    }
    if (normalized === state.manualSymbol && state.manualFunding) {
      return cachePositionMarketContext(normalized, state.manualFunding);
    }
    try {
      const payload = await api(
        `/market/funding?symbol=${encodeURIComponent(normalized)}`,
        { timeout: 7_000 }
      );
      return cachePositionMarketContext(normalized, payload);
    } catch (_) {
      const fallback = { ...(existing || {}), fetchedAt: Date.now() };
      state.positionMarketContexts.set(normalized, fallback);
      return fallback;
    }
  }

  async function refreshPositionMarketContexts(items = state.positions) {
    if (state.appScreen !== 'manual' || state.manualMarket !== 'futures') return;
    const symbols = [...new Set(
      items
        .filter((item) => itemMarketType(item) !== 'spot')
        .map((item) => normalizeSymbol(firstDefined(item, ['symbol', 'pair'], '')))
        .filter(Boolean)
    )];
    if (!symbols.length) return;
    await Promise.allSettled(
      symbols.map((symbol) => loadPositionMarketContext(symbol))
    );
    renderManualPositions();
  }

  async function loadManualOrderBook() {
    const symbol = state.manualSymbol;
    const market = state.manualMarket;
    $('manualOrderBook')?.classList.add('is-loading');
    try {
      const payload = await api(
        `/market/depth?symbol=${encodeURIComponent(symbol)}&market=${encodeURIComponent(market)}&limit=20`,
        { timeout: 7_000 }
      );
      if (state.manualSymbol === symbol && state.manualMarket === market) {
        renderManualOrderBook(payload);
      }
      return payload;
    } catch (error) {
      if (state.manualSymbol === symbol && state.manualMarket === market) {
        $('manualOrderBook')?.classList.remove('is-loading');
        $('manualOrderBook')?.classList.add('is-error');
        const statusNode = $('manualOrderBookStatus');
        if (statusNode) {
          statusNode.className = 'orderbook-status is-error';
          statusNode.innerHTML = '<i></i>Стакан недоступен';
        }
      }
      throw error;
    }
  }

  async function loadManualFunding() {
    if (state.manualMarket === 'spot') {
      renderManualFunding(null);
      return null;
    }
    const symbol = state.manualSymbol;
    try {
      const payload = await api(
        `/market/funding?symbol=${encodeURIComponent(symbol)}`,
        { timeout: 7_000 }
      );
      if (state.manualSymbol === symbol && state.manualMarket === 'futures') {
        renderManualFunding(payload);
      }
      return payload;
    } catch (_) {
      if (state.manualSymbol === symbol && state.manualMarket === 'futures') {
        renderManualFunding(null);
      }
      return null;
    }
  }

  async function loadManualTradingCosts() {
    const symbol = state.manualSymbol;
    const market = state.manualMarket;
    try {
      const payload = await api(
        `/trading/costs?symbol=${encodeURIComponent(symbol)}&market=${encodeURIComponent(market)}`,
        { timeout: 7_000 }
      );
      if (state.manualSymbol === symbol && state.manualMarket === market) {
        state.manualTradingCosts = payload && typeof payload === 'object' ? payload : null;
        updateManualNotional();
        renderManualPositions();
      }
      return payload;
    } catch (_) {
      if (state.manualSymbol === symbol && state.manualMarket === market) {
        state.manualTradingCosts = null;
        updateManualNotional();
        renderManualPositions();
      }
      return null;
    }
  }

  async function loadManualTradeHistory() {
    if (state.manualMarket !== 'futures') {
      state.manualTradeHistory = [];
      if (state.manualCandles.length) redrawManualChart();
      return [];
    }
    const symbol = state.manualSymbol;
    try {
      const payload = await api(
        `/trades/history?symbol=${encodeURIComponent(symbol)}&limit=500`,
        { timeout: 9_000 }
      );
      if (state.manualSymbol !== symbol || state.manualMarket !== 'futures') return [];
      state.manualTradeHistory = itemsFrom(payload).filter((item) => (
        normalizeSymbol(firstDefined(item, ['symbol', 'pair'], symbol)) === symbol
      ));
      if (state.manualCandles.length) redrawManualChart();
      return state.manualTradeHistory;
    } catch (_) {
      // Keep the last factual snapshot during a temporary API failure. Never
      // synthesize fills from submitted or still-open orders.
      return state.manualTradeHistory;
    }
  }

  function stopManualContextPolling() {
    window.clearInterval(state.orderBookTimer);
    window.clearInterval(state.fundingTimer);
    window.clearInterval(state.tradeHistoryTimer);
    state.orderBookTimer = null;
    state.fundingTimer = null;
    state.tradeHistoryTimer = null;
  }

  function startManualContextPolling() {
    stopManualContextPolling();
    if (state.appScreen !== 'manual' || document.hidden) return;
    loadManualOrderBook().catch(() => {});
    Promise.allSettled([
      loadManualFunding(),
      loadManualTradingCosts(),
      loadManualTradeHistory()
    ]);
    state.orderBookTimer = window.setInterval(
      () => loadManualOrderBook().catch(() => {}),
      ORDER_BOOK_POLL_MS
    );
    state.fundingTimer = window.setInterval(
      () => loadManualFunding().catch(() => {}),
      FUNDING_POLL_MS
    );
    state.tradeHistoryTimer = window.setInterval(
      () => loadManualTradeHistory().catch(() => {}),
      TRADE_HISTORY_POLL_MS
    );
  }

  function coinAvatarMarkup(meta) {
    if (meta?.icon) {
      return `<span class="coin-avatar"><img class="coin-logo" src="${escapeHtml(meta.icon)}" alt="" aria-hidden="true"></span>`;
    }
    return `<span class="coin-avatar coin-avatar-fallback" aria-hidden="true">${escapeHtml(meta?.glyph || '?')}</span>`;
  }

  function renderCoinAvatar(id, meta) {
    const node = $(id);
    if (!node) return;
    node.className = `coin-avatar${meta?.icon ? '' : ' coin-avatar-fallback'}`;
    if (meta?.icon) {
      const image = document.createElement('img');
      image.className = 'coin-logo';
      image.src = meta.icon;
      image.alt = '';
      image.setAttribute('aria-hidden', 'true');
      node.replaceChildren(image);
    } else {
      node.textContent = meta?.glyph || '?';
    }
  }

  function compactPrice(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    const maximumFractionDigits = Math.abs(number) >= 1000 ? 2 : Math.abs(number) >= 1 ? 4 : 6;
    return new Intl.NumberFormat('ru-RU', { maximumFractionDigits }).format(number);
  }

  function compactAmount(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    if (Math.abs(number) >= 1_000_000) return `${(number / 1_000_000).toFixed(1)}M`;
    if (Math.abs(number) >= 1_000) return `${(number / 1_000).toFixed(1)}K`;
    return compactPrice(number);
  }

  function seededRandom(seedText) {
    let seed = 2166136261;
    for (const char of String(seedText)) {
      seed ^= char.charCodeAt(0);
      seed = Math.imul(seed, 16777619);
    }
    return () => {
      seed += 0x6D2B79F5;
      let value = seed;
      value = Math.imul(value ^ (value >>> 15), value | 1);
      value ^= value + Math.imul(value ^ (value >>> 7), value | 61);
      return ((value ^ (value >>> 14)) >>> 0) / 4294967296;
    };
  }

  function timeframeMilliseconds(timeframe) {
    return ({ '1m': 60_000, '5m': 300_000, '15m': 900_000, '1h': 3_600_000, '4h': 14_400_000, '1d': 86_400_000 })[timeframe] || 900_000;
  }

  function chartHistoryCount(timeframe) {
    const interval = timeframeMilliseconds(timeframe);
    return Math.min(
      1_440,
      Math.max(CHART_HISTORY_LIMIT, Math.ceil(86_400_000 / interval) + 1)
    );
  }

  function hasForwardCandleGap(existing, incoming, timeframe) {
    const latest = existing[existing.length - 1]?.time;
    if (!Number.isFinite(latest) || !incoming.length) return false;
    const futureTimes = incoming
      .map((candle) => candle.time)
      .filter((time) => Number.isFinite(time) && time > latest);
    if (!futureTimes.length) return false;
    const firstFuture = Math.min(...futureTimes);
    return firstFuture - latest > timeframeMilliseconds(timeframe) * 1.5;
  }

  function generateDemoCandles(symbol, timeframe, count = 150) {
    const meta = terminalSymbolMeta(symbol);
    const random = seededRandom(`${symbol}:${timeframe}:${new Date().toISOString().slice(0, 10)}`);
    const interval = timeframeMilliseconds(timeframe);
    const end = Math.floor(Date.now() / interval) * interval;
    const volatility = symbol === 'BTCUSDT' ? .006 : .012;
    let last = meta.base * (.97 + random() * .06);
    const candles = [];
    for (let index = count - 1; index >= 0; index -= 1) {
      const trend = Math.sin((count - index) / 17) * volatility * .18;
      const movement = (random() - .48) * volatility + trend;
      const open = last;
      const close = Math.max(meta.base * .02, open * (1 + movement));
      const high = Math.max(open, close) * (1 + random() * volatility * .48);
      const low = Math.min(open, close) * (1 - random() * volatility * .48);
      const volume = (70 + random() * 260) * Math.max(1, 50_000 / Math.max(meta.base, 1));
      const time = end - index * interval;
      candles.push({
        time,
        closeTime: time + interval - 1,
        open,
        high,
        low,
        close,
        volume
      });
      last = close;
    }
    return candles;
  }

  function normalizeCandle(item) {
    if (Array.isArray(item)) {
      const [time, open, high, low, close, volume, closeTime] = item;
      return {
        time: Number(time) < 1e12 ? Number(time) * 1000 : Number(time),
        closeTime: closeTime === undefined
          ? null
          : (Number(closeTime) < 1e12 ? Number(closeTime) * 1000 : Number(closeTime)),
        open: Number(open), high: Number(high), low: Number(low), close: Number(close), volume: Number(volume || 0)
      };
    }
    if (!item || typeof item !== 'object') return null;
    const time = firstDefined(item, ['time', 'timestamp', 'open_time', 'openTime', 'created_at']);
    const closeTime = firstDefined(item, ['close_time', 'closeTime', 'close_at', 'closeAt'], null);
    const normalizedCloseTime = closeTime === null
      ? null
      : (parseDate(closeTime)?.getTime() || Number(closeTime));
    return {
      time: parseDate(time)?.getTime() || Number(time),
      closeTime: Number.isFinite(normalizedCloseTime) ? normalizedCloseTime : null,
      open: Number(firstDefined(item, ['open', 'o'])),
      high: Number(firstDefined(item, ['high', 'h'])),
      low: Number(firstDefined(item, ['low', 'l'])),
      close: Number(firstDefined(item, ['close', 'c'])),
      volume: Number(firstDefined(item, ['volume', 'v', 'quote_volume'], 0))
    };
  }

  function validCandles(payload) {
    const candles = itemsFrom(payload).map(normalizeCandle);
    if (candles.some((item) => (
      !item
      || ![item.time, item.open, item.high, item.low, item.close, item.volume].every(Number.isFinite)
      || item.time <= 0
      || item.open <= 0
      || item.high <= 0
      || item.low <= 0
      || item.close <= 0
      || item.volume < 0
      || item.low > item.high
      || item.high < Math.max(item.open, item.close)
      || item.low > Math.min(item.open, item.close)
    ))) return [];
    candles.sort((a, b) => a.time - b.time);
    if (candles.some((item, index) => index > 0 && item.time === candles[index - 1].time)) {
      return [];
    }
    return candles;
  }

  function normalizeIndicatorSeries(payload, candles) {
    const source = payload?.indicators;
    if (!source || typeof source !== 'object' || !Array.isArray(candles)) return null;
    const candleTimes = candles.map((candle) => candle.time);
    const read = (key) => {
      const points = source[key];
      if (!Array.isArray(points) || points.length !== candleTimes.length) return null;
      const byTime = new Map();
      for (const point of points) {
        if (!point || typeof point !== 'object') return null;
        const time = parseDate(point.time)?.getTime();
        if (!Number.isFinite(time) || byTime.has(time)) return null;
        const value = nullableNumber(point.value);
        if (point.value !== null && point.value !== '' && value === null) return null;
        byTime.set(time, value);
      }
      if (byTime.size !== candleTimes.length || candleTimes.some((time) => !byTime.has(time))) {
        return null;
      }
      return candleTimes.map((time) => byTime.get(time));
    };
    const normalized = {
      ma: read('ma'),
      ema: read('ema'),
      boll_upper: read('boll_upper'),
      boll_middle: read('boll_middle'),
      boll_lower: read('boll_lower'),
      sar: read('sar'),
      avl: read('avl')
    };
    return Object.values(normalized).some(Array.isArray) ? normalized : null;
  }

  function sliceIndicatorSeries(series, offset) {
    if (!series || typeof series !== 'object') return null;
    const sliced = Object.fromEntries(Object.entries(series).map(([key, values]) => [
      key,
      Array.isArray(values) ? values.slice(offset) : values
    ]));
    return Object.values(sliced).some(Array.isArray) ? sliced : null;
  }

  async function fetchCandles(symbol, timeframe, count = 150, market = 'futures') {
    try {
      const result = await marketData.snapshot({ symbol, interval: timeframe, market, limit: count });
      if (result.candles.length >= 20) {
        return {
          candles: result.candles,
          demo: false,
          symbol: result.symbol,
          market: result.market,
          indicators: result.indicators
        };
      }
    } catch (_) {
      /* A deterministic local chart keeps the terminal usable before market-data support is configured. */
    }
    return {
      candles: generateDemoCandles(symbol, timeframe, count),
      demo: true,
      symbol: normalizeSymbol(symbol),
      market,
      indicators: null
    };
  }

  const indicatorMath = globalThis.CryptETIndicatorMath;
  if (!indicatorMath) {
    throw new Error('Модуль расчёта индикаторов не загружен');
  }
  const { calculateFullIndicatorSeries } = indicatorMath;
  const workspaceLayoutMath = globalThis.CryptETWorkspaceLayout;
  if (!workspaceLayoutMath) {
    throw new Error('Модуль компоновки торгового пространства не загружен');
  }
  const {
    DEFAULT_LAYOUT: DEFAULT_MANUAL_LAYOUT,
    effectiveManualLayout,
    layoutLimits,
    normalizeManualLayout,
    persistedManualLayout,
    ratiosFromPointer
  } = workspaceLayoutMath;
  const candlestickPatterns = globalThis.CryptETCandlestickPatterns;
  if (!candlestickPatterns) {
    throw new Error('Модуль анализа свечных моделей не загружен');
  }
  const { candleChangePercent, detectCandlestickPattern } = candlestickPatterns;
  const candleInspectorMath = globalThis.CryptETCandleInspector;
  if (!candleInspectorMath) {
    throw new Error('Модуль позиционирования карточки свечи не загружен');
  }
  const {
    candleAnchorFromChart,
    computeInspectorPlacement
  } = candleInspectorMath;

  function drawSeries(
    ctx,
    values,
    xForIndex,
    yForPrice,
    color,
    lineWidth = 1.25,
    dash = [],
    breakBefore = null
  ) {
    ctx.save();
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.lineWidth = lineWidth;
    ctx.setLineDash(dash);
    let started = false;
    values.forEach((value, index) => {
      if (!Number.isFinite(value)) {
        started = false;
        return;
      }
      if (typeof breakBefore === 'function' && breakBefore(index)) {
        started = false;
      }
      const x = xForIndex(index);
      const y = yForPrice(value);
      if (!started) {
        ctx.moveTo(x, y);
        started = true;
      } else ctx.lineTo(x, y);
    });
    if (started) ctx.stroke();
    ctx.restore();
  }

  function chartAxisLabel(timestamp, visibleSpan) {
    const options = visibleSpan >= 7 * 86_400_000
      ? { day: '2-digit', month: '2-digit' }
      : visibleSpan >= 86_400_000
        ? { day: '2-digit', month: '2-digit', hour: '2-digit' }
        : { hour: '2-digit', minute: '2-digit' };
    return new Intl.DateTimeFormat('ru-RU', options).format(timestamp);
  }

  function drawTerminalChart(canvas, candles, options = {}) {
    if (!canvas || !candles.length) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const width = rect.width;
    const height = rect.height;
    const plot = { left: 10, top: 13, right: width - 63, bottom: height - 23 };
    const levels = (options.levels || []).filter((level) => Number.isFinite(Number(level.value)));
    const markers = (options.markers || []).filter((marker) => Number.isFinite(Number(marker.value)));
    const closes = candles.map((item) => item.close);
    const indicators = options.indicators || new Set();
    const serverSeries = options.indicatorSeries || {};
    const fallbackSeries = indicators.size
      ? (calculateFullIndicatorSeries(candles) || {})
      : {};
    const alignedSeries = (key) => Array.isArray(serverSeries[key])
      && serverSeries[key].length === candles.length
      ? serverSeries[key]
      : (fallbackSeries[key] || []);
    const visibleIndicatorSeries = [];
    if (indicators.has('BOLL')) {
      visibleIndicatorSeries.push(
        alignedSeries('boll_upper'),
        alignedSeries('boll_middle'),
        alignedSeries('boll_lower')
      );
    }
    if (indicators.has('MA')) visibleIndicatorSeries.push(alignedSeries('ma'));
    if (indicators.has('EMA')) visibleIndicatorSeries.push(alignedSeries('ema'));
    if (indicators.has('AVL')) visibleIndicatorSeries.push(alignedSeries('avl'));
    if (indicators.has('SAR')) visibleIndicatorSeries.push(alignedSeries('sar'));
    const indicatorValues = visibleIndicatorSeries
      .flat()
      .filter((value) => Number.isFinite(value));
    const lows = candles.map((item) => item.low);
    const highs = candles.map((item) => item.high);
    lows.push(...indicatorValues);
    highs.push(...indicatorValues);
    levels.forEach((level) => {
      lows.push(Number(level.value));
      highs.push(Number(level.value));
    });
    markers.forEach((marker) => {
      lows.push(Number(marker.value));
      highs.push(Number(marker.value));
    });
    let minimum = Math.min(...lows);
    let maximum = Math.max(...highs);
    const padding = Math.max((maximum - minimum) * .09, Math.abs(maximum) * .001);
    minimum -= padding;
    maximum += padding;
    const range = maximum - minimum || 1;
    const xStep = (plot.right - plot.left) / candles.length;
    const xForIndex = (index) => plot.left + xStep * (index + .5);
    const yForPrice = (value) => plot.top + ((maximum - value) / range) * (plot.bottom - plot.top);
    const visibleSpan = Math.max(0, candles[candles.length - 1].time - candles[0].time);

    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = '#0a111a';
    ctx.fillRect(0, 0, width, height);
    ctx.strokeStyle = 'rgba(52,68,90,.32)';
    ctx.lineWidth = 1;
    ctx.font = '9px -apple-system, BlinkMacSystemFont, sans-serif';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    const axisLabels = [];
    for (let row = 0; row <= 5; row += 1) {
      const y = plot.top + ((plot.bottom - plot.top) / 5) * row;
      ctx.beginPath();
      ctx.moveTo(plot.left, y);
      ctx.lineTo(plot.right, y);
      ctx.stroke();
      const price = maximum - (range / 5) * row;
      ctx.fillStyle = '#708096';
      ctx.fillText(compactPrice(price), plot.right + 6, y);
    }
    for (let column = 0; column <= 6; column += 1) {
      const x = plot.left + ((plot.right - plot.left) / 6) * column;
      ctx.beginPath();
      ctx.moveTo(x, plot.top);
      ctx.lineTo(x, plot.bottom);
      ctx.stroke();
      const candle = candles[Math.min(candles.length - 1, Math.round((candles.length - 1) * column / 6))];
      ctx.fillStyle = '#617086';
      ctx.textAlign = column === 6 ? 'right' : column === 0 ? 'left' : 'center';
      const axisLabel = chartAxisLabel(candle.time, visibleSpan);
      axisLabels.push(axisLabel);
      ctx.fillText(axisLabel, x, plot.bottom + 13);
    }

    const volumeMax = Math.max(...candles.map((item) => item.volume || 0), 1);
    // Keep a small, stable visual gap at every zoom level.  Capping candle
    // bodies at a fixed width made zoomed candles appear to drift apart.
    const candleGap = Math.min(3.5, Math.max(1.2, xStep * .14));
    const candleWidth = Math.max(1, xStep - candleGap);
    candles.forEach((candle, index) => {
      const x = xForIndex(index);
      const rising = candle.close >= candle.open;
      const color = rising ? '#30d19b' : '#f2636b';
      const volumeHeight = ((candle.volume || 0) / volumeMax) * Math.min(43, (plot.bottom - plot.top) * .16);
      ctx.fillStyle = rising ? 'rgba(48,209,155,.12)' : 'rgba(242,99,107,.12)';
      ctx.fillRect(x - candleWidth / 2, plot.bottom - volumeHeight, candleWidth, volumeHeight);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x, yForPrice(candle.high));
      ctx.lineTo(x, yForPrice(candle.low));
      ctx.stroke();
      const top = yForPrice(Math.max(candle.open, candle.close));
      const bottom = yForPrice(Math.min(candle.open, candle.close));
      ctx.fillStyle = color;
      ctx.fillRect(x - candleWidth / 2, top, candleWidth, Math.max(1.2, bottom - top));
    });

    if (indicators.has('BOLL')) {
      drawSeries(ctx, alignedSeries('boll_upper'), xForIndex, yForPrice, 'rgba(92,141,246,.82)', 1);
      drawSeries(ctx, alignedSeries('boll_lower'), xForIndex, yForPrice, 'rgba(92,141,246,.82)', 1);
      drawSeries(ctx, alignedSeries('boll_middle'), xForIndex, yForPrice, 'rgba(92,141,246,.4)', 1, [3, 3]);
    }
    if (indicators.has('MA')) drawSeries(ctx, alignedSeries('ma'), xForIndex, yForPrice, '#f4b740', 1.35);
    if (indicators.has('EMA')) drawSeries(ctx, alignedSeries('ema'), xForIndex, yForPrice, '#a17af6', 1.35);
    if (indicators.has('AVL')) {
      drawSeries(
        ctx,
        alignedSeries('avl'),
        xForIndex,
        yForPrice,
        '#30d19b',
        1.1,
        [4, 2],
        (index) => index > 0
          && new Date(candles[index].time).toISOString().slice(0, 10)
            !== new Date(candles[index - 1].time).toISOString().slice(0, 10)
      );
    }
    if (indicators.has('SAR')) {
      ctx.save();
      ctx.fillStyle = '#4f8cff';
      ctx.strokeStyle = '#0a111a';
      ctx.lineWidth = .9;
      ctx.shadowColor = 'rgba(79,140,255,.6)';
      ctx.shadowBlur = 2.5;
      alignedSeries('sar').forEach((value, index) => {
        if (!Number.isFinite(value)) return;
        ctx.beginPath();
        ctx.arc(xForIndex(index), yForPrice(value), 2.25, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      });
      ctx.restore();
    }

    levels.forEach((level) => {
      const y = yForPrice(Number(level.value));
      ctx.save();
      ctx.strokeStyle = level.color;
      ctx.fillStyle = level.color;
      ctx.lineWidth = 1;
      ctx.setLineDash(level.dash || [5, 4]);
      ctx.beginPath();
      ctx.moveTo(plot.left, y);
      ctx.lineTo(plot.right, y);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.font = 'bold 9px -apple-system, BlinkMacSystemFont, sans-serif';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      ctx.fillText(`${level.label} ${compactPrice(level.value)}`, plot.left + 5, Math.max(plot.top + 7, y - 6));
      ctx.restore();
    });

    markers.forEach((marker) => {
      const index = Math.max(0, Math.min(candles.length - 1, marker.index ?? candles.length - 1));
      const x = xForIndex(index);
      const y = yForPrice(Number(marker.value));
      ctx.save();
      ctx.fillStyle = marker.color;
      if (marker.type === 'trade') {
        const isBuy = marker.label === 'B';
        const stack = Math.max(0, Number(marker.stack) || 0);
        const direction = isBuy ? 1 : -1;
        const badgeY = Math.max(
          plot.top + 9,
          Math.min(plot.bottom - 9, y + direction * (14 + stack * 17))
        );
        ctx.strokeStyle = marker.color;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.lineTo(x, badgeY - direction * 7);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(x, badgeY, 7.5, 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = '#081019';
        ctx.lineWidth = 1.4;
        ctx.stroke();
        ctx.fillStyle = '#ffffff';
        ctx.font = 'bold 8px -apple-system, BlinkMacSystemFont, sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(marker.label, x, badgeY + .3);
      } else {
        ctx.beginPath();
        if (marker.type === 'exit') {
          ctx.arc(x, y, 4, 0, Math.PI * 2);
        } else {
          ctx.moveTo(x, y - 5);
          ctx.lineTo(x - 4, y + 3);
          ctx.lineTo(x + 4, y + 3);
          ctx.closePath();
        }
        ctx.fill();
        ctx.font = 'bold 9px -apple-system, BlinkMacSystemFont, sans-serif';
        ctx.textAlign = 'left';
        ctx.fillText(marker.label, x + 6, y - 7);
      }
      ctx.restore();
    });

    if (Number.isInteger(options.pointerIndex)) {
      const index = Math.max(0, Math.min(candles.length - 1, options.pointerIndex));
      const candle = candles[index];
      const x = xForIndex(index);
      const y = yForPrice(candle.close);
      ctx.save();
      ctx.strokeStyle = 'rgba(165,177,194,.45)';
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(x, plot.top);
      ctx.lineTo(x, plot.bottom);
      ctx.moveTo(plot.left, y);
      ctx.lineTo(plot.right, y);
      ctx.stroke();
      ctx.restore();
    }
    canvas.dataset.plotLeft = String(plot.left);
    canvas.dataset.plotRight = String(plot.right);
    canvas.dataset.plotTop = String(plot.top);
    canvas.dataset.plotBottom = String(plot.bottom);
    canvas.dataset.candleCount = String(candles.length);
    canvas.dataset.tradeMarkerCount = String(markers.filter((marker) => marker.type === 'trade').length);
    canvas.dataset.protectionLevelCount = String(levels.filter((level) => ['SL', 'TP'].some((kind) => String(level.label).startsWith(kind))).length);
    canvas.dataset.priceMinimum = String(minimum);
    canvas.dataset.priceMaximum = String(maximum);
    canvas.dataset.indicatorValueCount = String(indicatorValues.length);
    canvas.dataset.axisLabels = axisLabels.join('|');
  }

  function chartWindow(candles, viewport) {
    if (!candles.length) return { candles: [], start: 0, end: 0 };
    const visibleCount = Math.max(20, Math.min(candles.length, Math.round(viewport.visibleCount || 100)));
    const maximumOffset = Math.max(0, candles.length - visibleCount);
    if (viewport.followLive) viewport.offsetFromLatest = 0;
    viewport.offsetFromLatest = Math.max(0, Math.min(maximumOffset, Math.round(viewport.offsetFromLatest || 0)));
    if (viewport.offsetFromLatest === 0) viewport.followLive = true;
    const end = candles.length - viewport.offsetFromLatest;
    const start = Math.max(0, end - visibleCount);
    return { candles: candles.slice(start, end), start, end };
  }

  function sliceIndicatorRange(series, start, end) {
    if (!series || typeof series !== 'object') return null;
    const sliced = Object.fromEntries(Object.entries(series).map(([key, values]) => [
      key,
      Array.isArray(values) ? values.slice(start, end) : values
    ]));
    return Object.values(sliced).some(Array.isArray) ? sliced : null;
  }

  function updateViewportUi(kind) {
    const viewport = kind === 'manual' ? state.manualViewport : state.copyViewport;
    const button = $(kind === 'manual' ? 'manualFollowButton' : 'copyFollowButton');
    if (button) {
      button.classList.toggle('is-active', viewport.followLive);
      button.setAttribute('aria-pressed', String(viewport.followLive));
      button.textContent = viewport.followLive ? 'Следим за рынком' : 'К последней свече';
      button.title = viewport.followLive ? 'График автоматически показывает последнюю свечу' : 'Вернуться к последней свече и включить автоследование';
    }
  }

  function manualPositionIdentifier(item, fallback = '') {
    const raw = String(firstDefined(
      item,
      ['id', 'positionId', 'positionID', 'position_id'],
      fallback
    ) || fallback);
    return raw.length > 6 ? raw.slice(-6) : raw;
  }

  function manualPositionIsOpen(item) {
    const status = String(firstDefined(item, ['status', 'state'], 'open')).toLowerCase();
    return !['closed', 'settled', 'completed', 'cancelled', 'canceled'].includes(status);
  }

  function selectedManualPositions() {
    return state.positions.filter((item) => (
      normalizeSymbol(firstDefined(item, ['symbol', 'pair'], '')) === state.manualSymbol
      && (itemMarketType(item) || 'futures') === state.manualMarket
    ));
  }

  function manualProtectionLevels() {
    const grouped = new Map();
    selectedManualPositions().filter(manualPositionIsOpen).forEach((item, index) => {
      const identifier = manualPositionIdentifier(item, String(index + 1));
      [
        ['SL', nullableNumber(firstDefined(item, ['stop_loss', 'stopLoss', 'sl'], null)), '#f2636b'],
        ['TP', nullableNumber(firstDefined(item, ['take_profit', 'takeProfit', 'tp'], null)), '#30d19b']
      ].forEach(([kind, value, color]) => {
        if (value === null || value <= 0) return;
        const key = `${kind}:${value}`;
        const existing = grouped.get(key) || { kind, value, color, identifiers: [] };
        existing.identifiers.push(identifier);
        grouped.set(key, existing);
      });
    });
    return [...grouped.values()].map((level) => ({
      value: level.value,
      label: level.identifiers.length > 1
        ? `${level.kind} ×${level.identifiers.length}`
        : `${level.kind} #${level.identifiers[0]}`,
      color: level.color,
      dash: level.kind === 'SL' ? [5, 4] : [7, 3]
    }));
  }

  function explicitTradeMarker({ price, timestamp, side, source, closing = false }) {
    const value = nullableNumber(price);
    const rawSide = String(side ?? '').toLowerCase();
    if (value === null || value <= 0 || !rawSide || !parseDate(timestamp)) return null;
    let label = null;
    if (closing && rawSide.includes('long')) label = 'S';
    else if (closing && rawSide.includes('short')) label = 'B';
    else if (rawSide === 'b' || rawSide.includes('buy') || rawSide.includes('long')) label = 'B';
    else if (rawSide === 's' || rawSide.includes('sell') || rawSide.includes('short')) label = 'S';
    if (!label) return null;
    const globalIndex = visibleCandleIndex(state.manualCandles, timestamp);
    if (globalIndex === null) return null;
    return {
      value,
      timestamp,
      globalIndex,
      label,
      type: 'trade',
      color: label === 'B' ? '#30d19b' : '#f2636b',
      source
    };
  }

  function manualTradeMarkers(windowed) {
    // Only factual exchange/Paper fills from /trades/history become B/S
    // markers. Submitted limit orders and inferred position transitions are
    // deliberately excluded.
    const candidates = state.manualTradeHistory.map((item) => explicitTradeMarker({
      price: firstDefined(item, ['price', 'fill_price', 'avgPrice']),
      timestamp: firstDefined(item, ['time', 'executed_at', 'filled_at', 'timestamp']),
      side: firstDefined(item, ['action', 'side']),
      source: `${firstDefined(item, ['source'], 'trade-history')}:${firstDefined(item, ['position_id'], '')}`
    })).filter(Boolean);

    const priceStep = activePriceStep();
    const seen = new Set();
    const stacks = new Map();
    return candidates
      .filter((marker) => marker.globalIndex >= windowed.start && marker.globalIndex < windowed.end)
      .sort((a, b) => a.globalIndex - b.globalIndex)
      .filter((marker) => {
        const priceBucket = Math.round(marker.value / Math.max(priceStep, 1e-12));
        const key = `${marker.source}:${parseDate(marker.timestamp)?.getTime()}:${marker.label}:${priceBucket}`;
        if (seen.has(key)) return false;
        seen.add(key);
        return true;
      })
      .map((marker) => {
        const stackKey = `${marker.label}:${marker.globalIndex}`;
        const stack = stacks.get(stackKey) || 0;
        stacks.set(stackKey, stack + 1);
        return { ...marker, index: marker.globalIndex - windowed.start, stack };
      });
  }

  function manualChartOptions(windowed) {
    const relativePointer = Number.isInteger(state.chartPointerIndex)
      ? state.chartPointerIndex - windowed.start
      : null;
    return {
      indicators: state.activeIndicators,
      indicatorSeries: sliceIndicatorRange(state.manualIndicators, windowed.start, windowed.end),
      levels: manualProtectionLevels(),
      markers: manualTradeMarkers(windowed),
      pointerIndex: Number.isInteger(relativePointer)
        && relativePointer >= 0
        && relativePointer < windowed.candles.length
        ? relativePointer
        : null
    };
  }

  function defaultManualChartHint() {
    return state.manualMarketIsDemo
      ? 'Демо-свечи · заявки заблокированы до восстановления котировок'
      : 'Magic Mouse: влево/вправо — время · вверх/вниз — масштаб';
  }

  function formatCandlePrice(value) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    const digits = Math.min(12, Math.max(0, decimalPlaces(activePriceStep())));
    return new Intl.NumberFormat('ru-RU', {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits
    }).format(number);
  }

  function cancelManualCandleInspectorTimer(name) {
    const timer = state[name];
    if (timer !== null) window.clearTimeout(timer);
    state[name] = null;
  }

  function cancelManualCandleInspectorTimers() {
    cancelManualCandleInspectorTimer('manualCandleInspectorSelectTimer');
    cancelManualCandleInspectorTimer('manualCandleInspectorCloseTimer');
    state.manualCandleInspectorPendingIndex = null;
  }

  function manualCandleInspectorIsEngaged() {
    const inspector = $('manualCandleInspector');
    return Boolean(
      state.manualCandleInspectorPointerInside
      || inspector?.matches?.(':hover')
      || inspector?.contains(document.activeElement)
    );
  }

  function clearManualCandleInspector({ redraw = false } = {}) {
    cancelManualCandleInspectorTimers();
    const hadPointer = Number.isInteger(state.chartPointerIndex);
    state.chartPointerIndex = null;
    state.manualCandleInspectorIndex = null;
    state.manualCandleInspectorPointerInside = false;
    const inspector = $('manualCandleInspector');
    if (inspector) {
      inspector.hidden = true;
      inspector.removeAttribute('data-candle-index');
    }
    setText('manualChartHint', defaultManualChartHint());
    if (redraw && hadPointer) redrawManualChart();
  }

  function positionManualCandleInspector(index) {
    const inspector = $('manualCandleInspector');
    const canvas = $('manualChart');
    const viewport = $('manualChartViewport');
    const candle = state.manualCandles[index];
    if (!inspector || !canvas || !viewport || !candle) return false;

    const candleStart = Number(canvas.dataset.candleStart || 0);
    const candleCount = Number(canvas.dataset.candleCount || 0);
    if (
      !Number.isInteger(candleStart)
      || !Number.isInteger(candleCount)
      || candleCount < 1
      || index < candleStart
      || index >= candleStart + candleCount
    ) return false;

    const canvasRect = canvas.getBoundingClientRect();
    const viewportRect = viewport.getBoundingClientRect();
    const offsetX = canvasRect.left - viewportRect.left;
    const offsetY = canvasRect.top - viewportRect.top;
    const anchor = candleAnchorFromChart({
      candleCount,
      candleIndex: index,
      candleStart,
      close: candle.close,
      open: candle.open,
      plotBottom: offsetY + Number(canvas.dataset.plotBottom || canvasRect.height - 23),
      plotLeft: offsetX + Number(canvas.dataset.plotLeft || 10),
      plotRight: offsetX + Number(canvas.dataset.plotRight || canvasRect.width - 63),
      plotTop: offsetY + Number(canvas.dataset.plotTop || 13),
      priceMaximum: Number(canvas.dataset.priceMaximum),
      priceMinimum: Number(canvas.dataset.priceMinimum)
    });

    inspector.hidden = false;
    inspector.style.visibility = 'hidden';
    inspector.style.setProperty('--candle-inspector-max-height', '10000px');
    inspector.classList.add('is-measuring-collapsed');
    const containerHeight = viewport.clientHeight || viewportRect.height;
    const placement = computeInspectorPlacement({
      anchorX: anchor.x,
      anchorY: anchor.y,
      candleWidth: anchor.candleWidth,
      cardHeight: inspector.offsetHeight || 180,
      cardWidth: inspector.offsetWidth || 286,
      containerHeight,
      containerWidth: viewport.clientWidth || viewportRect.width,
      gap: 7,
      margin: 8
    });
    inspector.classList.remove('is-measuring-collapsed');
    inspector.classList.toggle('is-anchor-right', placement.side === 'right');
    inspector.classList.toggle('is-anchor-left', placement.side === 'left');
    inspector.classList.toggle(
      'is-overlapping-anchor',
      placement.overlapsAnchor
    );
    inspector.style.left = `${placement.left}px`;
    inspector.style.right = 'auto';
    inspector.style.top = `${placement.top}px`;
    inspector.style.setProperty(
      '--candle-inspector-bridge',
      `${placement.bridgeWidth}px`
    );
    inspector.style.setProperty(
      '--candle-inspector-caret-y',
      `${placement.caretY}px`
    );
    inspector.style.setProperty(
      '--candle-inspector-max-height',
      `${Math.max(1, containerHeight - placement.top - 8)}px`
    );
    inspector.style.removeProperty('visibility');
    inspector.dataset.candleIndex = String(index);
    return true;
  }

  function selectManualCandleInspector(index) {
    cancelManualCandleInspectorTimer('manualCandleInspectorSelectTimer');
    state.manualCandleInspectorPendingIndex = null;
    if (!Number.isInteger(index) || !state.manualCandles[index]) return;
    state.chartPointerIndex = index;
    redrawManualChart();
  }

  function scheduleManualCandleInspectorSelection(index) {
    cancelManualCandleInspectorTimer('manualCandleInspectorCloseTimer');
    if (!Number.isInteger(state.chartPointerIndex)) {
      selectManualCandleInspector(index);
      return;
    }
    if (state.chartPointerIndex === index) {
      cancelManualCandleInspectorTimer('manualCandleInspectorSelectTimer');
      state.manualCandleInspectorPendingIndex = null;
      return;
    }
    if (manualCandleInspectorIsEngaged()) return;
    if (
      state.manualCandleInspectorPendingIndex === index
      && state.manualCandleInspectorSelectTimer !== null
    ) return;
    cancelManualCandleInspectorTimer('manualCandleInspectorSelectTimer');
    state.manualCandleInspectorPendingIndex = index;
    state.manualCandleInspectorSelectTimer = window.setTimeout(() => {
      state.manualCandleInspectorSelectTimer = null;
      const pendingIndex = state.manualCandleInspectorPendingIndex;
      state.manualCandleInspectorPendingIndex = null;
      if (manualCandleInspectorIsEngaged()) return;
      selectManualCandleInspector(pendingIndex);
    }, 90);
  }

  function scheduleManualCandleInspectorClose() {
    cancelManualCandleInspectorTimer('manualCandleInspectorSelectTimer');
    state.manualCandleInspectorPendingIndex = null;
    if (manualCandleInspectorIsEngaged()) return;
    cancelManualCandleInspectorTimer('manualCandleInspectorCloseTimer');
    state.manualCandleInspectorCloseTimer = window.setTimeout(() => {
      state.manualCandleInspectorCloseTimer = null;
      if (!manualCandleInspectorIsEngaged()) {
        clearManualCandleInspector({ redraw: true });
      }
    }, 180);
  }

  function renderManualCandleInspector(index) {
    const candle = state.manualCandles[index];
    const inspector = $('manualCandleInspector');
    if (!candle || !inspector) {
      clearManualCandleInspector();
      return;
    }
    const derivedCloseTime = candle.time
      + timeframeMilliseconds(state.manualTimeframe)
      - 1;
    const closeTime = Number.isFinite(candle.closeTime)
      ? candle.closeTime
      : derivedCloseTime;
    const nextCandle = state.manualCandles[index + 1];
    const hasFollowingCandle = Number.isFinite(nextCandle?.time)
      && nextCandle.time > candle.time;
    const awaitingFinalUpdate = closeTime <= Date.now()
      && !hasFollowingCandle;
    const forming = closeTime > Date.now() || awaitingFinalUpdate;
    let detected = null;
    if (!forming) {
      try {
        detected = detectCandlestickPattern(
          state.manualCandles,
          index,
          {
            intervalMs: timeframeMilliseconds(state.manualTimeframe),
            tickSize: activePriceStep()
          }
        );
      } catch (_) {
        detected = null;
      }
    }
    const change = candleChangePercent(candle);
    const changeDigits = Math.abs(change || 0) < .1 ? 3 : 2;
    const changeText = change === null
      ? '—'
      : `${change > 0 ? '+' : ''}${change.toFixed(changeDigits)}%`;
    const changeNode = $('manualCandleChange');
    if (changeNode) {
      changeNode.textContent = changeText;
      changeNode.className = change > 0
        ? 'is-positive'
        : change < 0
          ? 'is-negative'
          : '';
    }

    setText(
      'manualCandleTime',
      `${formatDateTime(candle.time, true)} · ${
        awaitingFinalUpdate
          ? 'ожидает финализации'
          : forming
            ? 'формируется'
            : 'закрыта'
      }${state.manualMarketIsDemo ? ' · демо' : ''}`
    );
    setText('manualCandleOpen', formatCandlePrice(candle.open));
    setText('manualCandleHigh', formatCandlePrice(candle.high));
    setText('manualCandleLow', formatCandlePrice(candle.low));
    setText('manualCandleClose', formatCandlePrice(candle.close));

    const patternNode = $('manualCandlePattern');
    const helpNode = $('manualCandlePatternHelp');
    const infoNode = $('manualCandlePatternInfo');
    const patternName = awaitingFinalUpdate
      ? 'Ожидается финализация'
      : forming
        ? 'Свеча формируется'
        : detected?.name || 'Нет выраженной модели';
    const description = awaitingFinalUpdate
      ? 'Интервал закончился, но терминал ещё не получил следующую свечу, подтверждающую финальный OHLC. Модель пока не присваивается.'
      : forming
        ? 'Форма текущей свечи меняется вместе с ценой. Модель будет оценена только после закрытия интервала.'
        : detected?.description
          || 'Строгие геометрические условия известных свечных моделей для этой закрытой свечи не выполнены.';
    if (patternNode) {
      patternNode.textContent = patternName;
      patternNode.className = detected?.direction === 'bullish'
        ? 'is-bullish'
        : detected?.direction === 'bearish'
          ? 'is-bearish'
          : '';
    }
    if (helpNode) {
      helpNode.textContent = `${description} Описание формы цены, не самостоятельный торговый сигнал.`;
    }
    if (infoNode) {
      infoNode.setAttribute('aria-label', `Что означает модель «${patternName}»`);
    }

    inspector.hidden = false;
    state.manualCandleInspectorIndex = index;
    if (!positionManualCandleInspector(index)) {
      clearManualCandleInspector();
    }
  }

  function redrawManualChart() {
    const windowed = chartWindow(state.manualCandles, state.manualViewport);
    const canvas = $('manualChart');
    drawTerminalChart(canvas, windowed.candles, manualChartOptions(windowed));
    if (canvas) {
      canvas.dataset.candleStart = String(windowed.start);
      canvas.dataset.candleCount = String(windowed.candles.length);
    }
    if (Number.isInteger(state.chartPointerIndex)) {
      renderManualCandleInspector(state.chartPointerIndex);
    }
    updateViewportUi('manual');
  }

  function nearestCandleIndex(candles, timestamp, fallback) {
    const target = parseDate(timestamp)?.getTime();
    if (!candles.length || !Number.isFinite(target)) return fallback;
    let closestIndex = 0;
    let closestDistance = Number.POSITIVE_INFINITY;
    candles.forEach((candle, index) => {
      const distance = Math.abs(candle.time - target);
      if (distance < closestDistance) {
        closestDistance = distance;
        closestIndex = index;
      }
    });
    return closestIndex;
  }

  function visibleCandleIndex(candles, timestamp) {
    const target = parseDate(timestamp)?.getTime();
    if (!candles.length || !Number.isFinite(target)) return null;
    const interval = candles.length > 1
      ? Math.max(1, candles[candles.length - 1].time - candles[candles.length - 2].time)
      : 1;
    if (target < candles[0].time || target >= candles[candles.length - 1].time + interval) return null;
    return nearestCandleIndex(candles, target, null);
  }

  function copySignalLevels(signal, candles = state.copyCandles) {
    if (!signal) return { levels: [], markers: [] };
    const entry = nullableNumber(firstDefined(signal, ['provider_entry_price', 'entry_price', 'entry', 'price']));
    const takeProfit = nullableNumber(firstDefined(signal, ['take_profit', 'takeProfit', 'tp', 'target_price']));
    const stopLoss = nullableNumber(firstDefined(signal, ['stop_loss', 'stopLoss', 'sl']));
    const exit = nullableNumber(firstDefined(signal, ['provider_exit_price', 'exit_price', 'exitPrice', 'close_price']));
    const entryTime = firstDefined(signal, ['valid_from', 'signal_time', 'received_at', 'created_at', 'timestamp', 'time']);
    const exitTime = firstDefined(signal, ['provider_checked_at', 'closed_at', 'close_at', 'updated_at', 'executed_at']);
    const levels = [];
    if (entry !== null) levels.push({ value: entry, label: 'ENTRY', color: '#5c8df6' });
    if (takeProfit !== null) levels.push({ value: takeProfit, label: 'TP', color: '#30d19b' });
    if (stopLoss !== null) levels.push({ value: stopLoss, label: 'SL', color: '#f2636b' });
    const markers = [];
    const entryIndex = visibleCandleIndex(candles, entryTime);
    if (entry !== null && entryIndex !== null) {
      markers.push({
        value: entry,
        label: 'Вход',
        color: '#5c8df6',
        index: entryIndex
      });
    }
    const exitIndex = visibleCandleIndex(candles, exitTime);
    if (exit !== null && exitIndex !== null) {
      markers.push({
        value: exit,
        label: 'Выход',
        color: '#f4b740',
        type: 'exit',
        index: exitIndex
      });
    }
    return { levels, markers };
  }

  function redrawCopyChart() {
    const history = state.copyHistory.get(state.activeCopySymbol) || [];
    const exactHistory = state.activeCopySourceId
      ? history.find((item) => signalCardMath.signalId(item) === state.activeCopySourceId)
      : null;
    const exactRecord = state.activeCopySourceId
      ? state.copySignalCards.find((item) => {
          const nested = firstDefined(item, ['signal', 'latest_signal', 'latestSignal'], null);
          return signalCardMath.signalId(nested || item) === state.activeCopySourceId;
        })
      : null;
    const exactActivity = state.activeCopySourceId
      ? [...(state.copyActivity.positions || []), ...(state.copyActivity.orders || []), ...(state.copyActivity.history || [])]
        .find((item) => copyActivitySourceId(item) === state.activeCopySourceId)
      : null;
    const activeSignal = normalizedCopyCardSignal(exactRecord || {}, exactHistory)
      || exactHistory
      || exactActivity
      || (state.activeCopySourceId ? null : history[0])
      || null;
    const windowed = chartWindow(state.copyCandles, state.copyViewport);
    const canvas = $('copyChart');
    drawTerminalChart(canvas, windowed.candles, copySignalLevels(activeSignal, windowed.candles));
    if (canvas) {
      canvas.dataset.candleStart = String(windowed.start);
      canvas.dataset.candleCount = String(windowed.candles.length);
    }
    updateViewportUi('copy');
  }

  function panChart(kind, candleDelta) {
    const candles = kind === 'manual' ? state.manualCandles : state.copyCandles;
    const viewport = kind === 'manual' ? state.manualViewport : state.copyViewport;
    const maximumOffset = Math.max(0, candles.length - Math.min(candles.length, viewport.visibleCount));
    viewport.offsetFromLatest = Math.max(0, Math.min(maximumOffset, viewport.offsetFromLatest + Math.round(candleDelta)));
    viewport.followLive = viewport.offsetFromLatest === 0;
    if (kind === 'manual') clearManualCandleInspector();
    else state.chartPointerIndex = null;
    if (kind === 'manual') redrawManualChart();
    else redrawCopyChart();
  }

  function zoomChart(kind, direction, requestedIntensity = 1) {
    const viewport = kind === 'manual' ? state.manualViewport : state.copyViewport;
    const candles = kind === 'manual' ? state.manualCandles : state.copyCandles;
    const oldCount = viewport.visibleCount;
    const intensity = Math.max(.04, Math.min(1, finiteNumber(requestedIntensity, 1)));
    const factor = direction > 0
      ? 1 + (.16 * intensity)
      : 1 / (1 + (.16 * intensity));
    let nextCount = Math.round(oldCount * factor);
    if (direction > 0 && nextCount === oldCount && oldCount < 240) nextCount += 1;
    if (direction < 0 && nextCount === oldCount && oldCount > 20) nextCount -= 1;
    viewport.visibleCount = Math.max(20, Math.min(240, nextCount));
    if (!viewport.followLive) {
      viewport.offsetFromLatest += Math.round((oldCount - viewport.visibleCount) / 2);
      viewport.offsetFromLatest = Math.max(0, Math.min(
        Math.max(0, candles.length - viewport.visibleCount),
        viewport.offsetFromLatest
      ));
    }
    if (kind === 'manual') clearManualCandleInspector();
    if (kind === 'manual') redrawManualChart();
    else redrawCopyChart();
  }

  function followLatestCandle(kind, resetZoom = false) {
    const viewport = kind === 'manual' ? state.manualViewport : state.copyViewport;
    viewport.followLive = true;
    viewport.offsetFromLatest = 0;
    if (resetZoom) viewport.visibleCount = 100;
    if (kind === 'manual') clearManualCandleInspector();
    if (kind === 'manual') redrawManualChart();
    else redrawCopyChart();
  }

  function setChartLiveState(kind, status) {
    const node = $(kind === 'manual' ? 'manualLiveStatus' : 'copyLiveStatus');
    if (!node) return;
    node.className = `chart-live-status${status === 'live' ? '' : ` is-${status}`}`;
    const label = status === 'live' ? 'LIVE' : status === 'offline' ? 'НЕТ КОТИРОВОК' : 'ОБНОВЛЕНИЕ…';
    node.innerHTML = `<i aria-hidden="true"></i>${label}`;
  }

  function shiftViewportForNewCandles(viewport, appended, candleCount) {
    if (viewport.followLive) {
      viewport.offsetFromLatest = 0;
      return;
    }
    viewport.offsetFromLatest = Math.min(
      Math.max(0, candleCount - viewport.visibleCount),
      viewport.offsetFromLatest + Math.max(0, appended)
    );
  }

  function updateManualQuoteFromCandles() {
    const candles = state.manualCandles;
    if (!candles.length) return;
    const last = candles[candles.length - 1];
    const cutoff = last.time - 86_400_000;
    const recent = candles.filter((item) => item.time >= cutoff);
    const first = recent[0] || candles[0];
    const change = first.open ? ((last.close - first.open) / first.open) * 100 : 0;
    state.marketQuotes.set(state.manualSymbol, {
      price: last.close,
      change,
      high: Math.max(...recent.map((item) => item.high)),
      low: Math.min(...recent.map((item) => item.low)),
      volume: recent.reduce((sum, item) => sum + item.volume, 0)
    });
    setText('manualLastPrice', compactPrice(last.close));
    setText('manualPriceChange', `${change >= 0 ? '+' : ''}${change.toFixed(2)}% за 24ч`);
    $('manualLastPrice').classList.toggle('is-negative', change < 0);
    $('manualPriceChange').classList.toggle('is-negative', change < 0);
    setText('manualHigh24', compactPrice(Math.max(...recent.map((item) => item.high))));
    setText('manualLow24', compactPrice(Math.min(...recent.map((item) => item.low))));
    setText('manualVolume24', compactAmount(recent.reduce((sum, item) => sum + item.volume, 0)));
  }

  function marketRequestStillActive(kind, request) {
    if (kind === 'manual') {
      return state.appScreen === 'manual'
        && state.manualSymbol === request.symbol
        && state.manualTimeframe === request.interval
        && state.manualMarket === request.market;
    }
    return state.appScreen === 'copy'
      && state.activeCopySymbol === request.symbol;
  }

  function queueCandleGapBackfill(kind, request, incoming) {
    const field = kind === 'manual' ? 'manualGapBackfill' : 'copyGapBackfill';
    const requestKey = `${request.market}:${request.symbol}:${request.interval}`;
    let holder = state[field];
    if (!holder || holder.requestKey !== requestKey) {
      holder = {
        requestKey,
        pending: new Map(),
        promise: null
      };
      state[field] = holder;
    }
    incoming.forEach((candle) => holder.pending.set(candle.time, candle));
    if (holder.promise) return holder.promise;

    setChartLiveState(kind, 'delayed');
    holder.promise = (async () => {
      const result = await fetchCandles(
        request.symbol,
        request.interval,
        kind === 'manual'
          ? chartHistoryCount(request.interval)
          : CHART_HISTORY_LIMIT,
        request.market
      );
      if (
        state[field] !== holder
        || !marketRequestStillActive(kind, request)
        || result.demo
      ) {
        if (state[field] === holder && result.demo) {
          setChartLiveState(kind, 'offline');
        }
        return;
      }

      const pending = [...holder.pending.values()];
      const previousCandles = kind === 'manual'
        ? state.manualCandles
        : state.copyCandles;
      const previousLatest = previousCandles[previousCandles.length - 1]?.time ?? -Infinity;
      const merged = marketData.merge(result.candles, pending);
      const appended = merged.candles.filter((candle) => candle.time > previousLatest).length;

      if (kind === 'manual') {
        shiftViewportForNewCandles(
          state.manualViewport,
          appended,
          merged.candles.length
        );
        state.manualCandles = merged.candles;
        state.manualIndicators = calculateFullIndicatorSeries(merged.candles);
        state.manualCandleRevision += 1;
        state.manualMarketIsDemo = false;
        state.lastMarketUpdateAt = Date.now();
        updateManualQuoteFromCandles();
        syncManualOrderControls();
        syncSpotOrderControls();
        renderManualPairList($('pairSearchInput')?.value || '');
        redrawManualChart();
      } else {
        shiftViewportForNewCandles(
          state.copyViewport,
          appended,
          merged.candles.length
        );
        state.copyCandles = merged.candles;
        state.copyCandleRevision += 1;
        state.lastMarketUpdateAt = Date.now();
        redrawCopyChart();
      }
      setChartLiveState(kind, 'live');
    })().catch(() => {
      if (state[field] === holder) setChartLiveState(kind, 'offline');
    }).finally(() => {
      if (state[field] === holder) state[field] = null;
    });
    return holder.promise;
  }

  async function pollActiveMarket() {
    if (document.hidden || state.marketRequestInFlight) return;
    const screen = state.appScreen;
    if (screen !== 'manual' && screen !== 'copy') return;
    state.marketRequestInFlight = true;
    const kind = screen === 'manual' ? 'manual' : 'copy';
    setChartLiveState(kind, 'delayed');
    try {
      if (screen === 'manual') {
        const request = {
          symbol: state.manualSymbol,
          interval: state.manualTimeframe,
          market: state.manualMarket
        };
        const candleRevision = state.manualCandleRevision;
        const result = await marketData.latest({ ...request, limit: 4 });
        if (
          state.appScreen !== 'manual'
          || state.manualSymbol !== request.symbol
          || state.manualTimeframe !== request.interval
          || state.manualMarket !== request.market
        ) return;
        if (state.manualCandleRevision !== candleRevision) return;
        if (hasForwardCandleGap(state.manualCandles, result.candles, request.interval)) {
          queueCandleGapBackfill('manual', request, result.candles);
          return;
        }
        const merged = marketData.merge(state.manualCandles, result.candles);
        shiftViewportForNewCandles(state.manualViewport, merged.appended, merged.candles.length);
        state.manualCandles = merged.candles;
        state.manualIndicators = calculateFullIndicatorSeries(state.manualCandles);
        state.manualCandleRevision += 1;
        state.manualMarketIsDemo = false;
        state.lastMarketUpdateAt = Date.now();
        updateManualQuoteFromCandles();
        syncManualOrderControls();
        syncSpotOrderControls();
        renderManualPairList($('pairSearchInput')?.value || '');
        redrawManualChart();
        setChartLiveState('manual', 'live');
      } else {
        if (!state.activeCopySymbol) return;
        const requestedSymbol = state.activeCopySymbol;
        const candleRevision = state.copyCandleRevision;
        const request = {
          symbol: requestedSymbol,
          interval: '15m',
          market: 'futures'
        };
        const result = await marketData.latest({
          ...request,
          limit: 4
        });
        if (state.appScreen !== 'copy' || state.activeCopySymbol !== requestedSymbol) return;
        if (state.copyCandleRevision !== candleRevision) return;
        if (hasForwardCandleGap(state.copyCandles, result.candles, request.interval)) {
          queueCandleGapBackfill('copy', request, result.candles);
          return;
        }
        const merged = marketData.merge(state.copyCandles, result.candles);
        shiftViewportForNewCandles(state.copyViewport, merged.appended, merged.candles.length);
        state.copyCandles = merged.candles;
        state.copyCandleRevision += 1;
        state.lastMarketUpdateAt = Date.now();
        redrawCopyChart();
        setChartLiveState('copy', 'live');
      }
    } catch (_) {
      setChartLiveState(kind, 'offline');
    } finally {
      state.marketRequestInFlight = false;
    }
  }

  function applyStreamCandle(kind, request, candle) {
    if (kind === 'manual') {
      if (
        state.appScreen !== 'manual'
        || state.manualSymbol !== request.symbol
        || state.manualTimeframe !== request.interval
        || state.manualMarket !== request.market
      ) return;
      if (state.manualGapBackfill?.requestKey === `${request.market}:${request.symbol}:${request.interval}`) {
        state.manualGapBackfill.pending.set(candle.time, candle);
        return;
      }
      if (hasForwardCandleGap(state.manualCandles, [candle], request.interval)) {
        queueCandleGapBackfill('manual', request, [candle]);
        return;
      }
      const merged = marketData.merge(state.manualCandles, [candle]);
      shiftViewportForNewCandles(state.manualViewport, merged.appended, merged.candles.length);
      state.manualCandles = merged.candles;
      state.manualIndicators = calculateFullIndicatorSeries(state.manualCandles);
      state.manualCandleRevision += 1;
      state.manualMarketIsDemo = false;
      state.lastMarketUpdateAt = Date.now();
      updateManualQuoteFromCandles();
      syncManualOrderControls();
      syncSpotOrderControls();
      redrawManualChart();
      setChartLiveState('manual', 'live');
      return;
    }
    if (state.appScreen !== 'copy' || state.activeCopySymbol !== request.symbol) return;
    if (state.copyGapBackfill?.requestKey === `${request.market}:${request.symbol}:${request.interval}`) {
      state.copyGapBackfill.pending.set(candle.time, candle);
      return;
    }
    if (hasForwardCandleGap(state.copyCandles, [candle], request.interval)) {
      queueCandleGapBackfill('copy', request, [candle]);
      return;
    }
    const merged = marketData.merge(state.copyCandles, [candle]);
    shiftViewportForNewCandles(state.copyViewport, merged.appended, merged.candles.length);
    state.copyCandles = merged.candles;
    state.copyCandleRevision += 1;
    state.lastMarketUpdateAt = Date.now();
    redrawCopyChart();
    setChartLiveState('copy', 'live');
  }

  function applyStreamTicker(kind, request, ticker) {
    if (
      kind !== 'manual'
      || state.appScreen !== 'manual'
      || state.manualSymbol !== request.symbol
      || state.manualTimeframe !== request.interval
      || state.manualMarket !== request.market
    ) return;
    const last = nullableNumber(ticker.last);
    const change = nullableNumber(ticker.price_change_percent);
    const high = nullableNumber(ticker.high_24h);
    const low = nullableNumber(ticker.low_24h);
    const volume = nullableNumber(ticker.volume_24h);
    if (last === null) return;
    const current = state.marketQuotes.get(request.symbol) || {};
    state.marketQuotes.set(request.symbol, {
      ...current,
      price: last,
      change: change ?? current.change,
      high: high ?? current.high,
      low: low ?? current.low,
      volume: volume ?? current.volume
    });
    setText('manualLastPrice', compactPrice(last));
    if (change !== null) {
      setText('manualPriceChange', `${change >= 0 ? '+' : ''}${change.toFixed(2)}% за 24ч`);
      $('manualLastPrice').classList.toggle('is-negative', change < 0);
      $('manualPriceChange').classList.toggle('is-negative', change < 0);
    }
    if (high !== null) setText('manualHigh24', compactPrice(high));
    if (low !== null) setText('manualLow24', compactPrice(low));
    if (volume !== null) setText('manualVolume24', compactAmount(volume));
    renderManualPairList($('pairSearchInput')?.value || '');
    updateManualNotional();
  }

  function closeMarketSubscription() {
    window.clearInterval(state.marketTimer);
    state.marketTimer = null;
    marketData.closeStream();
    state.chartDrag = null;
    $('manualChartViewport')?.classList.remove('is-dragging');
    $('copyChartViewport')?.classList.remove('is-dragging');
  }

  function restartMarketSubscription() {
    closeMarketSubscription();
    if (!state.marketSubscriptionsReady) return;
    if (state.appScreen !== 'manual' && state.appScreen !== 'copy') return;
    const kind = state.appScreen;
    const request = kind === 'manual'
      ? { symbol: state.manualSymbol, interval: state.manualTimeframe, market: state.manualMarket }
      : { symbol: state.activeCopySymbol, interval: '15m', market: 'futures' };
    if (!request.symbol) return;
    const ensureFallback = () => {
      if (state.marketTimer) return;
      pollActiveMarket().catch(() => {});
      state.marketTimer = window.setInterval(
        () => pollActiveMarket().catch(() => {}),
        state.chartRefreshMs
      );
    };
    const streaming = marketData.subscribe(request, {
      onStatus(status) {
        if (status === 'connected') {
          window.clearInterval(state.marketTimer);
          state.marketTimer = null;
          setChartLiveState(kind, 'live');
        } else {
          setChartLiveState(kind, status === 'reconnecting' ? 'offline' : 'delayed');
          ensureFallback();
        }
      },
      onCandle(candle) { applyStreamCandle(kind, request, candle); },
      onTicker(ticker) { applyStreamTicker(kind, request, ticker); }
    });
    if (!streaming) ensureFallback();
    else {
      /* REST bridges the short gap before BingX confirms the stream. */
      ensureFallback();
    }
  }

  async function loadManualCandles() {
    const requestedSymbol = state.manualSymbol;
    const requestedTimeframe = state.manualTimeframe;
    const requestedMarket = state.manualMarket;
    state.manualMarketIsDemo = true;
    clearManualCandleInspector();
    syncManualOrderControls();
    syncSpotOrderControls();
    $('manualChartLoading').classList.remove('is-hidden');
    $('manualChartViewport')?.setAttribute('aria-busy', 'true');
    const count = chartHistoryCount(requestedTimeframe);
    const result = await fetchCandles(requestedSymbol, requestedTimeframe, count, requestedMarket);
    if (
      state.manualSymbol !== requestedSymbol
      || state.manualTimeframe !== requestedTimeframe
      || state.manualMarket !== requestedMarket
      || (result.symbol && result.symbol !== requestedSymbol)
    ) return;
    state.manualCandles = result.candles;
    state.manualIndicators = result.indicators || calculateFullIndicatorSeries(result.candles);
    state.manualCandleRevision += 1;
    state.manualMarketIsDemo = result.demo;
    $('manualChartLoading').classList.add('is-hidden');
    $('manualChartViewport')?.setAttribute('aria-busy', 'false');
    const last = result.candles[result.candles.length - 1];
    const cutoff = last.time - 86_400_000;
    const recent = result.candles.filter((item) => item.time >= cutoff);
    const first = recent[0] || result.candles[0];
    const change = first?.open ? ((last.close - first.open) / first.open) * 100 : 0;
    if (!result.demo) {
      state.marketQuotes.set(requestedSymbol, {
        price: last.close,
        change,
        high: Math.max(...recent.map((item) => item.high)),
        low: Math.min(...recent.map((item) => item.low)),
        volume: recent.reduce((sum, item) => sum + item.volume, 0)
      });
    }
    setText('manualLastPrice', compactPrice(last.close));
    setText('manualPriceChange', `${change >= 0 ? '+' : ''}${change.toFixed(2)}% за 24ч${result.demo ? ' · демо-график' : ''}`);
    $('manualLastPrice').classList.toggle('is-negative', change < 0);
    $('manualPriceChange').classList.toggle('is-negative', change < 0);
    setText('manualHigh24', compactPrice(Math.max(...recent.map((item) => item.high))));
    setText('manualLow24', compactPrice(Math.min(...recent.map((item) => item.low))));
    setText('manualVolume24', compactAmount(recent.reduce((sum, item) => sum + item.volume, 0)));
    setText('manualChartHint', defaultManualChartHint());
    syncManualOrderControls();
    syncSpotOrderControls();
    applyInstrumentSpecToTicket();
    updateManualNotional();
    redrawManualChart();
    renderManualPairList();
    setChartLiveState('manual', result.demo ? 'offline' : 'live');
  }

  async function loadCopyCandles() {
    if (!state.activeCopySymbol) return;
    const requestedSymbol = state.activeCopySymbol;
    $('copyChartLoading').classList.remove('is-hidden');
    $('copyChartViewport')?.setAttribute('aria-busy', 'true');
    const result = await fetchCandles(requestedSymbol, '15m', CHART_HISTORY_LIMIT, 'futures');
    if (
      state.activeCopySymbol !== requestedSymbol
      || (result.symbol && result.symbol !== requestedSymbol)
    ) return;
    state.copyCandles = result.candles;
    state.copyCandleRevision += 1;
    $('copyChartLoading').classList.add('is-hidden');
    $('copyChartViewport')?.setAttribute('aria-busy', 'false');
    redrawCopyChart();
    setChartLiveState('copy', result.demo ? 'offline' : 'live');
  }

  async function loadWatchlistQuotes() {
    const symbols = terminalSymbols();
    const requestedMarket = state.manualMarket;
    await Promise.allSettled(symbols.map(async (item) => {
      const payload = await api(`/market/candles?symbol=${encodeURIComponent(item.symbol)}&interval=1h&market=${encodeURIComponent(requestedMarket)}&limit=25`, { timeout: 7_000 });
      if (state.manualMarket !== requestedMarket) return;
      const candles = validCandles(payload);
      if (candles.length < 2) return;
      const last = candles[candles.length - 1];
      const cutoff = last.time - 86_400_000;
      const recent = candles.filter((candle) => candle.time >= cutoff);
      const first = recent[0] || candles[0];
      const change = first.open ? ((last.close - first.open) / first.open) * 100 : null;
      state.marketQuotes.set(item.symbol, {
        price: last.close,
        change,
        high: Math.max(...recent.map((candle) => candle.high)),
        low: Math.min(...recent.map((candle) => candle.low)),
        volume: recent.reduce((sum, candle) => sum + candle.volume, 0)
      });
    }));
    if (state.manualMarket === requestedMarket) renderManualPairList($('pairSearchInput')?.value || '');
  }

  function setPairSelectorOpen(open, { focusSearch = false } = {}) {
    const button = $('pairSelectorButton');
    const dropdown = $('pairSelectorDropdown');
    if (!button || !dropdown) return;
    const expanded = Boolean(open);
    button.setAttribute('aria-expanded', String(expanded));
    button.classList.toggle('is-open', expanded);
    dropdown.hidden = !expanded;
    dropdown.classList.toggle('is-open', expanded);
    if (expanded && focusSearch) window.requestAnimationFrame(() => $('pairSearchInput')?.focus());
  }

  function closePairSelector() {
    setPairSelectorOpen(false);
  }

  function togglePairSelector() {
    const expanded = $('pairSelectorButton')?.getAttribute('aria-expanded') === 'true';
    setPairSelectorOpen(!expanded, { focusSearch: !expanded });
  }

  function renderManualPairList(filter = '') {
    const list = $('manualPairList');
    if (!list) return;
    const query = String(filter).trim().toUpperCase();
    const items = manualAvailableSymbols().filter((item) => item.symbol.includes(query) || item.coin.includes(query));
    list.innerHTML = items.map((item) => {
      const isActive = item.symbol === state.manualSymbol;
      const quote = state.marketQuotes.get(item.symbol);
      const price = quote?.price;
      const change = nullableNumber(quote?.change);
      return `<button class="watchlist-row${isActive ? ' is-active' : ''}" type="button" role="option" aria-selected="${isActive}" data-manual-symbol="${escapeHtml(item.symbol)}">
        <span class="watch-symbol">${coinAvatarMarkup(item)}<span><strong>${escapeHtml(item.coin)}/USDT</strong><small>${state.manualMarket === 'spot' ? 'Spot' : 'Perpetual'}</small></span></span>
        <span class="watch-price"><strong>${escapeHtml(compactPrice(price))}</strong><small class="${change !== null && change < 0 ? 'is-negative' : ''}">${change === null ? 'нет данных' : `${change >= 0 ? '+' : ''}${change.toFixed(2)}%`}</small></span>
      </button>`;
    }).join('') || '<div class="history-empty">Пары не найдены</div>';
  }

  async function selectManualSymbol(symbol) {
    const nextSymbol = normalizeSymbol(symbol);
    if (!nextSymbol) return;
    closeMarketSubscription();
    stopManualContextPolling();
    state.manualSymbol = nextSymbol;
    state.manualOrderBook = null;
    state.manualFunding = null;
    state.manualTradingCosts = null;
    state.manualTradeHistory = [];
    const preferencesSaved = persistManualUiPreferences();
    state.manualViewport = { visibleCount: 100, offsetFromLatest: 0, followLive: true };
    clearManualCandleInspector();
    const meta = terminalSymbolMeta(state.manualSymbol);
    setText('manualSymbolTitle', `${meta.coin} / USDT`);
    setText('ticketSymbol', state.manualSymbol);
    syncManualUnitLabels(state.manualSymbol);
    if ($('spotSymbol')) $('spotSymbol').value = state.manualSymbol;
    renderCoinAvatar('manualCoinAvatar', meta);
    closePairSelector();
    resetManualTicket();
    resetSpotTicket();
    await loadInstrumentSpecs(state.manualMarket);
    applyInstrumentSpecToTicket();
    syncSpotAmountMode();
    renderManualPairList($('pairSearchInput').value);
    await loadManualCandles();
    if (state.manualSymbol === nextSymbol) {
      restartMarketSubscription();
      startManualContextPolling();
    }
    await preferencesSaved;
  }

  async function selectManualMarket(market) {
    if (!['spot', 'futures'].includes(market) || market === state.manualMarket) return;
    closeMarketSubscription();
    stopManualContextPolling();
    state.manualMarket = market;
    state.manualOrderBook = null;
    state.manualFunding = null;
    state.manualTradingCosts = null;
    state.manualTradeHistory = [];
    const preferencesSaved = persistManualUiPreferences();
    state.manualViewport = { visibleCount: 100, offsetFromLatest: 0, followLive: true };
    clearManualCandleInspector();
    state.marketQuotes.clear();
    document.querySelectorAll('[data-manual-market]').forEach((button) => {
      const active = button.dataset.manualMarket === market;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', String(active));
    });
    const isSpot = market === 'spot';
    $('manualOrderForm').hidden = isSpot;
    $('spotOrderForm').hidden = !isSpot;
    setText('manualMarketLabel', 'Доступные торговые пары');
    setText('manualMarketDescription', isSpot ? 'Спотовый рынок · без плеча' : 'USDT Perpetual · маржинальная торговля');
    setText('manualInstrumentMeta', isSpot ? 'Спот · BingX' : 'Бессрочный · BingX');
    if (state.appScreen === 'manual') setText('screenEyebrow', isSpot ? 'BingX · Spot' : 'BingX · Futures');
    renderManualPairList($('pairSearchInput').value);
    renderManualPositions();
    renderManualOrders();
    renderTicketBalance();
    resetManualTicket();
    resetSpotTicket();
    await loadInstrumentSpecs(market);
    applyInstrumentSpecToTicket();
    syncSpotAmountMode();
    try {
      await loadManualCandles();
    } finally {
      if (state.manualMarket === market) {
        restartMarketSubscription();
        startManualContextPolling();
      }
    }
    loadWatchlistQuotes().catch(() => {});
    await preferencesSaved;
  }

  function restoreSavedManualLeverage() {
    const saved = Number.isInteger(state.savedManualLeverage)
      && state.savedManualLeverage >= 1
      && state.savedManualLeverage <= 1_000
      ? state.savedManualLeverage
      : null;
    state.savedManualLeverage = saved;
    const input = $('manualLeverage');
    const range = $('manualLeverageRange');
    if (input) input.value = saved === null ? '' : String(saved);
    if (range) {
      range.value = String(saved ?? 1);
      range.classList.toggle('is-unset', saved === null);
    }
    setText('manualLeverageRangeOutput', saved === null ? '—' : `${saved}×`);
  }

  function setManualLeverage(value, { fromRange = false } = {}) {
    const empty = value === null || value === undefined || String(value).trim() === '';
    const numeric = empty ? Number.NaN : Number(value);
    const maximum = manualLeverageMaximum();
    const leverage = Number.isInteger(numeric) ? Math.max(1, Math.min(maximum, numeric)) : null;
    if ($('manualLeverage')) $('manualLeverage').value = leverage === null ? '' : String(leverage);
    if ($('manualLeverageRange')) {
      $('manualLeverageRange').value = String(leverage ?? 1);
      $('manualLeverageRange').classList.toggle('is-unset', leverage === null);
    }
    setText('manualLeverageRangeOutput', leverage === null ? '—' : `${leverage}×`);
    if (!fromRange && leverage === null && $('manualLeverageRange')) $('manualLeverageRange').value = '1';
    updateManualNotional();
  }

  async function saveManualLeverageForAll() {
    const leverage = Number($('manualLeverage')?.value);
    const maximum = manualLeverageMaximum();
    if (!Number.isInteger(leverage) || leverage < 1 || leverage > maximum) {
      showToast('error', 'Плечо не сохранено', `Для выбранного контракта доступно плечо от 1× до ${maximum}×.`);
      return;
    }
    state.savedManualLeverage = leverage;
    const saved = await persistManualUiPreferences();
    if (!saved) return;
    showToast('success', 'Плечо сохранено', `${leverage}× будет подставляться для всех пар самостоятельной торговли.`);
  }

  function resetManualTicket({ preserveSavedLeverage = true } = {}) {
    ['manualMargin', 'manualLimitPrice', 'manualStopLoss', 'manualTakeProfit'].forEach((id) => {
      if ($(id)) $(id).value = '';
    });
    if (preserveSavedLeverage && state.savedManualLeverage !== null) setManualLeverage(state.savedManualLeverage);
    else setManualLeverage(null);
    updateManualNotional();
  }

  function resetSpotTicket() {
    if ($('spotQty')) $('spotQty').value = '';
    if ($('spotPrice')) $('spotPrice').value = '';
  }

  function manualOrderReferencePrice(orderType, limitPrice) {
    if (orderType === 'Limit' && Number.isFinite(limitPrice) && limitPrice > 0) return limitPrice;
    return currentMarketPrice();
  }

  function estimatedLiquidationPrice(reference, leverage, side, marginMode) {
    if (!Number.isFinite(reference) || reference <= 0 || !Number.isInteger(leverage) || leverage < 1) return null;
    if (marginMode === 'Cross') return null;
    const maintenanceRate = .004;
    const raw = side === 'Long'
      ? reference * (1 - (1 / leverage) + maintenanceRate)
      : reference * (1 + (1 / leverage) - maintenanceRate);
    return raw > 0 ? roundToStep(raw, activePriceStep()) : null;
  }

  function selectedMarginMode() {
    const value = $('manualMarginMode')?.value;
    return ['Isolated', 'Cross', 'Separate'].includes(value) ? value : 'Isolated';
  }

  function marginModeLabel(value) {
    const normalized = String(value || '').trim().toLowerCase();
    if (normalized === 'cross') return 'Кросс';
    if (normalized === 'separate') return 'Раздельная изолированная';
    return 'Изолированная';
  }

  function updateManualNotional() {
    const margin = nullableNumber($('manualMargin')?.value);
    const leverage = nullableNumber($('manualLeverage')?.value);
    const hasNotional = margin !== null && margin > 0 && Number.isInteger(leverage) && leverage >= 1;
    const notional = hasNotional ? margin * leverage : null;
    setText('manualNotionalPreview', notional === null ? '—' : formatMoney(notional));
    const orderType = document.querySelector('input[name="manualOrderType"]:checked')?.value || 'Market';
    const side = document.querySelector('input[name="manualSide"]:checked')?.value === 'Sell' ? 'Short' : 'Long';
    const marginMode = selectedMarginMode();
    const limit = nullableNumber($('manualLimitPrice')?.value);
    const reference = manualOrderReferencePrice(orderType, limit);
    const liquidation = estimatedLiquidationPrice(reference, Number(leverage), side, marginMode);
    setText('manualLiquidationPreview', marginMode === 'Cross'
      ? 'Рассчитает BingX'
      : liquidation === null ? '—' : `≈ ${compactPrice(liquidation)} USDT`);
    const commission = notional === null
      ? null
      : estimatedRoundTripCommission(notional, orderType);
    setText(
      'manualCommissionPreview',
      commission === null ? '—' : `≈ ${formatMoney(commission.total)}`
    );
    const commissionNode = $('manualCommissionPreview');
    if (commissionNode) {
      commissionNode.title = commission === null
        ? 'Ставка комиссии BingX пока недоступна'
        : `Оценка входа ${formatMoney(commission.entry)} + рыночного выхода ${formatMoney(commission.exit)}. Фактическая комиссия зависит от исполнения.`;
    }
    const stopLoss = nullableNumber($('manualStopLoss')?.value);
    const takeProfit = nullableNumber($('manualTakeProfit')?.value);
    const estimatedQuantity = notional !== null && reference > 0
      ? notional / reference
      : null;
    setRiskPnlPreview(
      'manualStopLossPnl',
      'SL',
      stopLoss,
      estimatedPnlAtPrice({
        entryPrice: reference,
        exitPrice: stopLoss,
        quantity: estimatedQuantity,
        side,
        orderType
      }),
      'уровень не задан'
    );
    setRiskPnlPreview(
      'manualTakeProfitPnl',
      'TP',
      takeProfit,
      estimatedPnlAtPrice({
        entryPrice: reference,
        exitPrice: takeProfit,
        quantity: estimatedQuantity,
        side,
        orderType
      }),
      'уровень не задан'
    );
    const liquidationBeforeStop = liquidation !== null && stopLoss !== null && stopLoss > 0 && (
      side === 'Long' ? liquidation >= stopLoss : liquidation <= stopLoss
    );
    const warning = $('manualLiquidationWarning');
    if (warning) warning.hidden = !liquidationBeforeStop;
  }

  function stepInput(id, direction, step, { base = 0, minimum = 0, maximum = Infinity, roundMode = 'nearest' } = {}) {
    const input = $(id);
    if (!input) return;
    const current = nullableNumber(input.value);
    const origin = current === null ? base : current;
    const next = Math.max(minimum, Math.min(maximum, origin + (direction * step)));
    const rounded = roundToStep(next, step, roundMode);
    if (rounded === null) return;
    input.value = String(rounded);
    input.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function stepPriceInput(id, direction) {
    const step = activePriceStep();
    const base = roundToStep(currentMarketPrice(), step) ?? currentMarketPrice();
    stepInput(id, direction, step, { base, minimum: step });
  }

  function stepProtectionInput(id, direction) {
    const position = pendingProtectionPosition();
    if (!position || !state.pendingProtection) return;
    const mark = positionReferencePrice(
      position,
      state.pendingProtection.symbol
    ) ?? positionEntryPrice(position);
    if (mark === null) {
      showToast(
        'error',
        'Цена позиции недоступна',
        'Введите уровень вручную — точную марк-цену проверит BingX.'
      );
      return;
    }
    const step = priceStepForSymbol(state.pendingProtection.symbol, 'futures');
    const base = roundToStep(mark, step) ?? mark;
    stepInput(id, direction, step, { base, minimum: step });
  }

  function stepSpotAmount(direction) {
    const quoteMode = document.querySelector('input[name="spotAmountMode"]:checked')?.value === 'quote';
    const step = quoteMode ? 1 : activeQuantityStep();
    stepInput('spotQty', direction, step, { base: 0, minimum: 0, roundMode: quoteMode ? 'nearest' : 'down' });
  }

  function syncManualOrderControls() {
    const type = document.querySelector('input[name="manualOrderType"]:checked')?.value || 'Market';
    $('manualLimitPriceField').hidden = type !== 'Limit';
    $('manualLimitPrice').required = type === 'Limit';
    const side = document.querySelector('input[name="manualSide"]:checked')?.value || 'Buy';
    const button = $('manualOrderSubmit');
    button.className = `ticket-submit ${side === 'Buy' ? 'long' : 'short'}`;
    button.disabled = state.manualMarketIsDemo;
    button.title = state.manualMarketIsDemo ? 'Ожидаются реальные котировки BingX' : '';
    button.textContent = state.manualMarketIsDemo ? 'Реальные котировки недоступны' : 'Разместить заявку';
    applyInstrumentSpecToTicket();
    updateManualNotional();
  }

  function prepareManualOrder(event) {
    event.preventDefault();
    if (state.manualMarket !== 'futures') return;
    if (state.manualMarketIsDemo) {
      return showToast(
        'error',
        'Заявка заблокирована',
        'Нельзя отправить ордер по синтетическим свечам. Дождитесь восстановления реальных котировок BingX.'
      );
    }
    const sideInput = document.querySelector('input[name="manualSide"]:checked')?.value || 'Buy';
    const side = sideInput === 'Buy' ? 'Long' : 'Short';
    const orderType = document.querySelector('input[name="manualOrderType"]:checked')?.value || 'Market';
    const margin = Number($('manualMargin').value);
    const leverage = Number($('manualLeverage').value);
    const marginMode = selectedMarginMode();
    const price = orderType === 'Limit' ? Number($('manualLimitPrice').value) : null;
    const stopLoss = nullableNumber($('manualStopLoss').value);
    const takeProfit = nullableNumber($('manualTakeProfit').value);
    if (!Number.isFinite(margin) || margin <= 0) return showToast('error', 'Проверьте заявку', 'Маржа должна быть больше нуля.');
    const maximumLeverage = manualLeverageMaximum(side);
    if (!Number.isInteger(leverage) || leverage < 1 || leverage > maximumLeverage) {
      return showToast('error', 'Проверьте заявку', `Для ${side === 'Long' ? 'лонга' : 'шорта'} ${state.manualSymbol} доступно плечо от 1 до ${maximumLeverage}.`);
    }
    if (orderType === 'Limit' && (!Number.isFinite(price) || price <= 0)) return showToast('error', 'Проверьте заявку', 'Укажите корректную лимитную цену.');
    if ((stopLoss !== null && stopLoss <= 0) || (takeProfit !== null && takeProfit <= 0)) {
      return showToast('error', 'Проверьте защиту', 'Цена Stop Loss и Take Profit должна быть больше нуля.');
    }
    const reference = manualOrderReferencePrice(orderType, price);
    const levelsValid = side === 'Long'
      ? (stopLoss === null || stopLoss < reference) && (takeProfit === null || takeProfit > reference)
      : (takeProfit === null || takeProfit < reference) && (stopLoss === null || stopLoss > reference);
    if (!levelsValid) {
      return showToast('error', 'Проверьте SL / TP', side === 'Long'
        ? 'Для Long: Stop Loss ниже цены входа, Take Profit выше.'
        : 'Для Short: Take Profit ниже цены входа, Stop Loss выше.');
    }
    state.pendingManualOrder = {
      symbol: state.manualSymbol,
      side,
      order_type: orderType,
      margin_usdt: margin,
      leverage,
      margin_mode: marginMode,
      ...(stopLoss !== null ? { stop_loss: stopLoss } : {}),
      ...(takeProfit !== null ? { take_profit: takeProfit } : {}),
      ...(orderType === 'Limit' ? { price } : {})
    };
    const liquidation = estimatedLiquidationPrice(reference, leverage, side, marginMode);
    const commission = estimatedRoundTripCommission(margin * leverage, orderType);
    const fundingRate = nullableNumber(firstDefined(state.manualFunding, [
      'funding_rate', 'lastFundingRate', 'fundingRate'
    ], null));
    const fundingCashflow = fundingRate === null
      ? null
      : (side === 'Long' ? -1 : 1) * margin * leverage * fundingRate;
    const rows = [
      ['Пара', state.manualSymbol], ['Направление', side === 'Long' ? 'Лонг' : 'Шорт'], ['Тип', orderType === 'Limit' ? 'Лимитная' : 'Рыночная'],
      ['Маржа', formatMoney(margin)], ['Плечо', `${leverage}×`], ['Режим маржи', marginModeLabel(marginMode)],
      ['Номинал', formatMoney(margin * leverage)],
      ['Комиссия вход + выход', commission === null ? 'Ставка недоступна' : `≈ ${formatMoney(commission.total)}`],
      ['Следующий funding', fundingCashflow === null ? 'Ставка недоступна' : `≈ ${formatMoney(fundingCashflow, true)}`],
      ['Оценка ликвидации', marginMode === 'Cross' ? 'Рассчитает BingX' : liquidation === null ? '—' : `≈ ${compactPrice(liquidation)} USDT`],
      ['Stop Loss', stopLoss === null ? 'Не задан' : compactPrice(stopLoss)],
      ['Take Profit', takeProfit === null ? 'Не задан' : compactPrice(takeProfit)]
    ];
    $('manualOrderSummary').innerHTML = rows.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join('');
    $('manualOrderLivePanel').hidden = state.config.mode !== 'live';
    $('manualOrderLiveConfirmation').value = '';
    openDialog($('manualOrderConfirmDialog'));
  }

  async function submitManualOrder(event) {
    event.preventDefault();
    if (!state.pendingManualOrder) return closeDialogById('manualOrderConfirmDialog');
    if (state.config.mode === 'live' && !liveConfirmed('manualOrderLiveConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Для Live-ордера введите LIVE без пробелов.');
      $('manualOrderLiveConfirmation').focus();
      return;
    }
    const confirmation = state.config.mode === 'live' ? 'LIVE' : undefined;
    try {
      await withBusy($('confirmManualOrderButton'), 'Отправка…', () => api('/futures/order', {
        method: 'POST',
        body: { ...state.pendingManualOrder, ...(confirmation ? { confirmation } : {}) }
      }));
      closeDialogById('manualOrderConfirmDialog');
      showToast('success', 'Заявка отправлена', `${state.pendingManualOrder.side === 'Long' ? 'Лонг' : 'Шорт'} ${state.pendingManualOrder.symbol} передана в торговый движок.`);
      state.pendingManualOrder = null;
      resetManualTicket();
      await Promise.allSettled([loadPositions(), loadOrders(), loadBalances(), loadAccountSummary(), loadManualTradeHistory()]);
    } catch (error) {
      showToast('error', 'Заявка не отправлена', error.message);
    }
  }

  function positionProtectionLevelMarkup(item, kind, level) {
    const label = kind === 'sl' ? 'SL' : 'TP';
    if (level === null) {
      return `<span class="position-protection-level is-empty"><b>${label}</b> —</span>`;
    }
    const [sideLabel] = signalSide(item);
    const entryPrice = positionEntryPrice(item);
    const quantity = Math.abs(finiteNumber(firstDefined(
      item,
      ['qty', 'quantity', 'size', 'positionAmt', 'amount'],
      0
    )));
    const outcome = estimatedPnlAtPrice({
      entryPrice,
      exitPrice: level,
      quantity,
      side: sideLabel
    });
    const explanation = `${label} ${compactPrice(level)} USDT · прогноз PnL ${formatHypotheticalPnl(outcome)}. Funding не включён: время срабатывания неизвестно.`;
    return `<span class="position-protection-level is-${kind}" tabindex="0" title="${escapeHtml(explanation)}" data-tooltip="${escapeHtml(explanation)}" aria-label="${escapeHtml(explanation)}"><b>${label}</b> ${escapeHtml(compactPrice(level))}</span>`;
  }

  function renderManualPositions() {
    const body = $('manualPositionsBody');
    if (!body) return;
    const positions = state.positions.filter(matchesManualMarket);
    setText('manualPositionsCount', String(positions.length));
    setText('manualPositionsPanelStatus', `Обновлено ${new Intl.DateTimeFormat('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(new Date())}`);
    if (!positions.length) {
      body.innerHTML = `<tr class="empty-row"><td colspan="11">${state.manualMarket === 'spot'
        ? 'Спотовые позиции отсутствуют или не предоставляются текущим API'
        : 'Открытых фьючерсных позиций нет'}</td></tr>`;
      return;
    }
    body.innerHTML = positions.map((item) => {
      const [sideLabel, sideClass] = signalSide(item);
      const grossPnl = finiteNumber(firstDefined(item, ['unrealized_pnl', 'unrealizedPnl', 'unrealizedProfit', 'pnl'], 0));
      const leverage = Math.max(1, finiteNumber(firstDefined(item, ['leverage'], 1), 1));
      const margin = nullableNumber(firstDefined(item, ['margin', 'initial_margin', 'position_margin']));
      const positionId = String(firstDefined(item, ['id', 'positionId', 'positionID', 'position_id'], '') || '');
      const symbol = normalizeSymbol(firstDefined(item, ['symbol', 'pair'], ''));
      const canClose = state.manualMarket === 'futures' && positionId && symbol;
      const quantity = Math.abs(finiteNumber(firstDefined(item, ['qty', 'quantity', 'size', 'positionAmt', 'amount'], 0)));
      const entryPrice = positionEntryPrice(item);
      const markPrice = positionReferencePrice(item, symbol);
      const currentNotional = quantity > 0 && markPrice !== null
        ? quantity * markPrice
        : positionNotional(item);
      const computedMargin = margin ?? currentNotional / leverage;
      const entryNotional = quantity > 0 && entryPrice !== null
        ? quantity * entryPrice
        : currentNotional;
      const rates = effectiveFeeRates();
      const commission = rates.taker === null
        ? null
        : (entryNotional + currentNotional) * rates.taker;
      const fundingRate = positionFundingRate(symbol);
      const fundingCashflow = fundingRate === null
        ? null
        : (sideLabel === 'LONG' ? -1 : 1) * currentNotional * fundingRate;
      const netPnl = grossPnl
        - (commission ?? 0)
        + (fundingCashflow ?? 0);
      const stopLoss = nullableNumber(firstDefined(item, ['stop_loss', 'stopLoss', 'sl'], null));
      const takeProfit = nullableNumber(firstDefined(item, ['take_profit', 'takeProfit', 'tp'], null));
      const protectionLabel = stopLoss !== null || takeProfit !== null
        ? 'Изменить SL / TP'
        : 'Добавить SL / TP';
      const baseUnit = baseAssetUnit(symbol);
      return `<tr>
        <td class="symbol-cell">${escapeHtml(symbol || '—')}</td>
        <td><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span></td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['qty', 'quantity', 'size', 'positionAmt', 'amount'])))} ${escapeHtml(baseUnit)}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['entry_price', 'entryPrice', 'avg_price', 'avgPrice', 'averagePrice'])))}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(markPrice))}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(leverage))}×</td>
        <td class="numeric-cell">${escapeHtml(formatMoney(computedMargin))}</td>
        <td class="numeric-cell position-net-pnl ${netPnl > 0 ? 'pnl-positive' : netPnl < 0 ? 'pnl-negative' : ''}" title="Прогноз: нереализованный PnL BingX минус оценка комиссии входа и выхода, плюс прогноз ближайшего funding.">
          <strong>${escapeHtml(formatMoney(netPnl, true))}</strong>
          <small>Биржевой PnL ${escapeHtml(formatMoney(grossPnl, true))}</small>
        </td>
        <td class="numeric-cell position-cost-breakdown">
          <small>Комиссия ≈ ${commission === null ? '—' : escapeHtml(`−${formatMoney(commission)}`)}</small>
          <small>След. funding ≈ ${fundingCashflow === null ? '—' : escapeHtml(formatMoney(fundingCashflow, true))}</small>
        </td>
        <td class="numeric-cell"><span class="position-protection-levels">
          ${positionProtectionLevelMarkup(item, 'sl', stopLoss)}
          ${positionProtectionLevelMarkup(item, 'tp', takeProfit)}
        </span></td>
        <td>${canClose ? `<div class="position-row-actions">
          <button class="trade-row-action protection-action" type="button" data-trade-action="manage-protection" data-trade-id="${escapeHtml(positionId)}" data-trade-symbol="${escapeHtml(symbol)}">${protectionLabel}</button>
          <button class="trade-row-action danger-action" type="button" data-trade-action="close-position" data-trade-id="${escapeHtml(positionId)}" data-trade-symbol="${escapeHtml(symbol)}">Закрыть позицию</button>
        </div>` : '—'}</td>
      </tr>`;
    }).join('');
  }

  function renderManualOrders() {
    const body = $('manualOrdersBody');
    if (!body) return;
    const terminalStatuses = new Set(['filled', 'cancelled', 'canceled', 'rejected', 'expired', 'closed']);
    const activeOrders = state.orders.filter((item) => (
      matchesManualMarket(item)
      && !terminalStatuses.has(String(firstDefined(item, ['status', 'state'], 'pending')).toLowerCase())
    ));
    setText('manualOrdersCount', String(activeOrders.length));
    if (!activeOrders.length) {
      body.innerHTML = `<tr class="empty-row"><td colspan="8">Активных ${state.manualMarket === 'spot' ? 'спотовых' : 'фьючерсных'} заявок нет</td></tr>`;
      return;
    }
    body.innerHTML = activeOrders.map((item) => {
      const [sideLabel, sideClass] = signalSide(item);
      const status = firstDefined(item, ['status', 'state'], 'pending');
      const orderId = String(firstDefined(item, ['id', 'orderId', 'orderID', 'order_id'], '') || '');
      const symbol = normalizeSymbol(firstDefined(item, ['symbol', 'pair'], ''));
      const market = itemMarketType(item) || state.manualMarket;
      const canCancel = orderId && symbol;
      const baseUnit = baseAssetUnit(symbol);
      return `<tr>
        <td class="muted-cell">${escapeHtml(formatDateTime(firstDefined(item, ['created_at', 'timestamp', 'time', 'updated_at'])))}</td>
        <td class="symbol-cell">${escapeHtml(normalizeSymbol(firstDefined(item, ['symbol', 'pair'], '—')) || '—')}</td>
        <td><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span></td>
        <td><span class="type-pill">${escapeHtml(firstDefined(item, ['order_type', 'type', 'orderType'], '—'))}</span></td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['price', 'order_price', 'trigger_price'])))}</td>
        <td class="numeric-cell">${escapeHtml(formatNumber(firstDefined(item, ['qty', 'quantity', 'size', 'amount'])))} ${escapeHtml(baseUnit)}</td>
        <td><span class="status-pill ${statusPillClass(status)}">${escapeHtml(translatedStatus(status))}</span></td>
        <td>${canCancel ? `<button class="trade-row-action" type="button" data-trade-action="cancel-order" data-trade-id="${escapeHtml(orderId)}" data-trade-symbol="${escapeHtml(symbol)}" data-trade-market="${escapeHtml(market)}">Отменить заявку</button>` : '—'}</td>
      </tr>`;
    }).join('');
  }

  function setMobileSidebarOpen(open) {
    const shell = $('appShell');
    const sidebar = $('appSidebar');
    const button = $('mobileSidebarToggle');
    if (!shell || !sidebar || !button) return;
    const mobile = typeof window.matchMedia === 'function'
      && window.matchMedia('(max-width: 900px)').matches;
    const actualOpen = mobile && Boolean(open);
    shell.classList.toggle('is-mobile-sidebar-open', actualOpen);
    button.setAttribute('aria-expanded', String(actualOpen));
    if (mobile && !actualOpen) {
      sidebar.setAttribute('aria-hidden', 'true');
      sidebar.setAttribute('inert', '');
    } else {
      sidebar.removeAttribute('aria-hidden');
      sidebar.removeAttribute('inert');
    }
  }

  function switchTerminalView(view, shouldFocus = false) {
    if (!['manual', 'copy'].includes(view)) return;
    switchAppScreen(view, shouldFocus);
  }

  function switchAppScreen(screen, shouldFocus = false) {
    const presentation = {
      profile: ['Профиль и подключения', 'BingX · CryptET Premium'],
      manual: ['Самостоятельная торговля', state.manualMarket === 'spot' ? 'BingX · Spot' : 'BingX · Futures'],
      copy: ['Сигнальная торговля', 'CryptET Premium · BingX'],
      settings: ['Настройки', 'Приложение · безопасность'],
      journal: ['Журнал', 'Аудит · диагностика']
    };
    if (!presentation[screen]) return;
    if (screen !== 'manual') clearManualCandleInspector();
    closeMarketSubscription();
    stopManualContextPolling();
    closePairSelector();
    state.appScreen = screen;
    if (screen === 'manual' || screen === 'copy') state.terminalView = screen;

    document.querySelectorAll('[data-app-screen]').forEach((panel) => {
      const active = panel.dataset.appScreen === screen;
      panel.hidden = !active;
      panel.classList.toggle('is-active', active);
    });
    document.querySelectorAll('[data-screen-target]').forEach((button) => {
      const active = button.dataset.screenTarget === screen;
      button.classList.toggle('is-active', active);
      if (active) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    });
    setText('screenTitle', presentation[screen][0]);
    setText('screenEyebrow', presentation[screen][1]);
    if (shouldFocus) {
      document.querySelector('.page-content')?.scrollTo({ top: 0, behavior: 'smooth' });
      $('screenTitle')?.focus({ preventScroll: true });
    }
    setMobileSidebarOpen(false);

    if (screen === 'manual') window.requestAnimationFrame(redrawManualChart);
    if (screen === 'copy') {
      renderCopyWorkspace();
      window.requestAnimationFrame(redrawCopyChart);
    }
    if (screen === 'journal') Promise.allSettled([loadEvents(), loadSignals()]);
    /* selectCopyTab starts its stream only after the full copy-chart history is ready. */
    if (screen !== 'copy') restartMarketSubscription();
    if (screen === 'manual') startManualContextPolling();
  }

  function copyArm(symbol) {
    return state.copyArms.get(symbol) || null;
  }

  function isCopyEnabled(symbol) {
    return Boolean(copyArm(symbol)?.enabled);
  }

  function copyAutomationEnabled() {
    return Boolean(state.status?.automation?.enabled);
  }

  function renderActiveCopySizing() {
    const leverageInput = $('copySignalLeverage');
    const marginInput = $('copySignalMargin');
    if (!leverageInput || !marginInput) return;
    const symbol = state.activeCopySymbol;
    const pair = symbol ? state.config.pairs?.[symbol] : null;
    const leverage = Math.max(1, finiteNumber(pair?.leverage ?? state.config.global_leverage, state.config.global_leverage));
    const notional = Math.max(0, finiteNumber(pair?.order_usdt ?? state.config.global_order_usdt, state.config.global_order_usdt));
    leverageInput.max = String(state.config.risk.max_leverage);
    leverageInput.value = String(leverage);
    marginInput.value = String(Number((notional / leverage).toFixed(8)));
  }

  function readCopySizing() {
    const margin = Number($('copySignalMargin').value);
    const leverage = Number($('copySignalLeverage').value);
    if (!Number.isFinite(margin) || margin <= 0) throw new Error('Маржа должна быть больше нуля.');
    if (!Number.isInteger(leverage) || leverage < 1 || leverage > state.config.risk.max_leverage) {
      throw new Error(`Плечо должно быть от 1 до ${state.config.risk.max_leverage}.`);
    }
    const notional = margin * leverage;
    if (notional > state.config.risk.max_position_usdt) {
      throw new Error(`Номинал не должен превышать ${formatMoney(state.config.risk.max_position_usdt)}.`);
    }
    return { margin, leverage, notional };
  }

  async function saveCopySizing(applyToAll) {
    const symbol = state.activeCopySymbol;
    if (!symbol) return;
    try {
      const { leverage, notional } = readCopySizing();
      let next;
      if (applyToAll) {
        const pairs = Object.fromEntries(Object.entries(state.config.pairs).map(([pairSymbol, settings]) => [
          pairSymbol,
          { ...settings, leverage: null, order_usdt: null }
        ]));
        next = {
          ...state.config,
          global_leverage: leverage,
          global_order_usdt: notional,
          pairs
        };
      } else {
        const settings = state.config.pairs[symbol] || { enabled: true, leverage: null, order_usdt: null };
        next = {
          ...state.config,
          pairs: {
            ...state.config.pairs,
            [symbol]: { ...settings, leverage, order_usdt: notional }
          }
        };
      }
      const button = applyToAll ? $('applyCopySizingAllButton') : $('saveCopySizingButton');
      await persistConfig(next, button, applyToAll ? 'Для всех…' : 'Сохранение…', { silentToast: true });
      renderActiveCopySizing();
      showToast('success', applyToAll ? 'Размер применён ко всем монетам' : `Размер сохранён для ${terminalSymbolMeta(symbol).coin}`,
        `Маржа ${formatMoney(notional / leverage)}, плечо ${leverage}×, номинал ${formatMoney(notional)}.`);
    } catch (error) {
      showToast('error', 'Размер не сохранён', redact(error.message));
    }
  }

  function renderCopyAutomationState() {
    const enabled = copyAutomationEnabled();
    const killed = Boolean(state.status?.automation?.kill_switch);
    const armedState = $('copyArmedState');
    const activeArm = state.activeCopySymbol ? copyArm(state.activeCopySymbol) : null;
    if (armedState) {
      const preview = Boolean(activeArm?.preview);
      const armed = Boolean(activeArm?.enabled);
      armedState.classList.toggle('is-disabled', !armed);
      armedState.classList.toggle('is-preview', preview);
      armedState.classList.toggle('is-paused', armed && !preview && !enabled);
      armedState.querySelector('strong').textContent = !armed
        ? 'Копирование новых сигналов выключено'
        : preview ? 'Ожидается подтверждение движка'
          : killed ? 'Копирование аварийно остановлено'
            : enabled ? 'Копирование включено' : 'Монета выбрана · мастер выключен';
      armedState.querySelector('span').textContent = !armed
        ? 'Текущий сигнал доступен только для просмотра'
        : preview ? 'Сервер не подтвердил постановку на контроль'
          : killed ? 'Сначала устраните причину и перезапустите терминал'
            : enabled ? 'Текущая сделка пропущена · ждём следующий сигнал'
              : 'Новые заявки не создаются до запуска копирования';
    }
    const armedCount = [...state.copyArms.values()].filter((arm) => arm?.enabled).length;
    if (killed) {
      setText('copySafetyTitle', 'Kill switch активен');
      setText('copySafetyText', 'Все новые сигналы заблокированы. Проверьте журнал и состояние заявок перед продолжением.');
    } else if (armedCount && !enabled) {
      setText('copySafetyTitle', 'Монеты выбраны, но мастер копирования выключен');
      setText('copySafetyText', 'Зелёная обводка сохраняет выбор монет. Нажмите «Запустить копирование», чтобы следующий новый сигнал мог открыть заявку.');
    } else {
      setText('copySafetyTitle', 'Защита от устаревшего сигнала');
      setText('copySafetyText', 'При включении монеты терминал фиксирует текущий сигнал. Рассматриваются только сигналы, появившиеся после этого момента.');
    }
  }

  function copyDashboardRecordsBySymbol() {
    const records = new Map();
    for (const item of state.copySignalCards) {
      const nested = firstDefined(item, ['signal', 'latest_signal', 'latestSignal'], null);
      const symbol = signalCardMath.signalSymbol(nested || item);
      if (!symbol) continue;
      const current = records.get(symbol);
      const candidateTime = signalCardMath.receivedAt(nested || item) || 0;
      const currentNested = firstDefined(current, ['signal', 'latest_signal', 'latestSignal'], null);
      const currentTime = signalCardMath.receivedAt(currentNested || current) || 0;
      if (!current || candidateTime > currentTime) records.set(symbol, item);
    }
    return records;
  }

  function normalizedCopyCardSignal(record, fallback) {
    const nested = firstDefined(record, ['signal', 'latest_signal', 'latestSignal'], null);
    const recordSignal = nested && typeof nested === 'object'
      ? nested
      : record && typeof record === 'object' && signalCardMath.signalId(record)
        ? record
        : null;
    const source = signalCardMath.newestSignal(recordSignal, fallback);
    const fallbackIsNewer = Boolean(
      source
      && fallback
      && source === fallback
      && signalCardMath.signalId(fallback) !== signalCardMath.signalId(recordSignal)
    );
    if (!source) return null;
    if (fallbackIsNewer) return source;
    const expiresAt = firstDefined(record, [
      'expires_at', 'expiresAt', 'terminal_expires_at', 'terminalExpiresAt'
    ], firstDefined(source, ['expires_at', 'expiresAt'], null));
    const terminalStatus = firstDefined(record, ['terminal_status', 'terminalStatus'], null);
    const providerState = firstDefined(record, ['provider_state', 'providerState'], null);
    return {
      ...source,
      ...(expiresAt ? { expires_at: expiresAt } : {}),
      ...(terminalStatus ? { terminal_status: terminalStatus } : {}),
      ...(providerState ? { provider_state: providerState } : {})
    };
  }

  function copyCardExecution(record, signal) {
    const execution = firstDefined(record, ['execution', 'trade'], null);
    const directPosition = firstDefined(record, ['position', 'open_position'], null)
      || firstDefined(execution, ['position'], null);
    const directOrder = firstDefined(record, ['order', 'entry_order'], null)
      || firstDefined(execution, ['order'], null);
    const correlated = signalCardMath.executionForSignal(signal, state.positions, state.orders);
    return {
      position: directPosition && typeof directPosition === 'object' ? directPosition : correlated.position,
      order: directOrder && typeof directOrder === 'object' ? directOrder : correlated.order
    };
  }

  function copyTerminalPresentation(signal, execution) {
    const status = signalCardMath.terminalStatus(signal);
    const closureReason = String(firstDefined(signal, ['closure_reason', 'close_reason'], '') || '').toLowerCase();
    if (status === 'closed') {
      const closures = {
        take_profit: ['Закрыт по Take Profit', 'is-good'],
        stop_loss: ['Закрыт по Stop Loss', 'is-bad'],
        provider_executed: ['Закрыт по CryptET', 'is-good'],
        provider_cancelled: ['Отменён CryptET', 'is-warning'],
        signal_timeout: ['Закрыт по таймеру', ''],
        signal_deadline: ['Закрыт по таймеру', ''],
        operator: ['Закрыт пользователем', '']
      };
      if (closures[closureReason]) return closures[closureReason];
    }
    const known = {
      received: ['Получен', ''],
      observed: ['Только наблюдение', ''],
      skipped_current: ['Текущий пропущен', ''],
      missed_automation_off: ['Мастер был выключен', 'is-warning'],
      submitting: ['Отправляем заявку', 'is-warning'],
      submitted: [execution.position ? 'Позиция открыта' : execution.order ? 'Заявка ожидает' : 'Заявка отправлена', 'is-good'],
      uncertain: ['Требует сверки', 'is-warning'],
      rejected: ['Отклонён', 'is-bad'],
      provider_executed: ['Закрыт по CryptET', 'is-good'],
      provider_cancelled: ['Отменён CryptET', 'is-warning'],
      expired: ['Время истекло', ''],
      terminated: ['Остановлен Kill switch', 'is-warning'],
      user_closed: ['Закрыт пользователем', ''],
      take_profit: ['Закрыт по Take Profit', 'is-good'],
      stop_loss: ['Закрыт по Stop Loss', 'is-bad'],
      closed: ['Закрыт', '']
    };
    return known[status] || [translatedStatus(status), ''];
  }

  function copyProviderPresentation(signal) {
    const status = signalCardMath.providerStatus(signal);
    const known = {
      active: ['Активен', 'is-good'],
      executed: ['Исполнен', 'is-good'],
      cancelled: ['Отменён', 'is-warning'],
      delayed: ['Задержан', 'is-warning'],
      unknown: ['Ожидаем проверку', '']
    };
    return known[status] || [translatedStatus(status), ''];
  }

  function copySignalDistance(entry, level, sideLabel) {
    const start = nullableNumber(entry);
    const target = nullableNumber(level);
    if (start === null || target === null || start <= 0) return '';
    const direction = sideLabel === 'SHORT' ? -1 : 1;
    const percent = ((target - start) / start) * direction * 100;
    return `${percent > 0 ? '+' : ''}${percent.toFixed(2)}%`;
  }

  function copyCardValue(record, signal, execution, fields, fallback = null) {
    const executionPayload = firstDefined(record, ['execution', 'trade'], null);
    for (const source of [execution.position, execution.order, executionPayload, record, signal]) {
      const value = firstDefined(source, fields, null);
      if (value !== null && value !== undefined && value !== '') return value;
    }
    return fallback;
  }

  function copyCardPositionRows(record, signal, execution) {
    const leverage = nullableNumber(copyCardValue(record, signal, execution, ['leverage'], null));
    const notional = nullableNumber(copyCardValue(record, signal, execution, [
      'reserved_notional', 'notional_usdt', 'notional', 'position_value', 'positionValue', 'order_usdt'
    ], null));
    const margin = nullableNumber(copyCardValue(record, signal, execution, [
      'margin_usdt', 'margin', 'initial_margin', 'position_margin'
    ], null)) ?? (notional !== null && leverage ? notional / leverage : null);
    const quantity = nullableNumber(copyCardValue(record, signal, execution, [
      'quantity', 'qty', 'size', 'positionAmt', 'amount'
    ], null));
    const fillPrice = copyCardValue(record, signal, execution, [
      'filled_price', 'avg_price', 'avgPrice', 'averagePrice', 'entry_price'
    ], null);
    const markPrice = copyCardValue(record, signal, execution, [
      'mark_price', 'markPrice', 'current_price', 'currentPrice'
    ], null);
    const pnl = nullableNumber(copyCardValue(record, signal, execution, [
      'unrealized_pnl', 'unrealizedPnl', 'unrealizedProfit', 'realized_pnl', 'pnl'
    ], null));
    const marginMode = copyCardValue(record, signal, execution, [
      'margin_mode', 'marginMode', 'marginType'
    ], null);
    const mode = String(copyCardValue(record, signal, execution, ['execution_mode', 'mode'], state.config.mode) || state.config.mode);
    const livePnl = mode !== 'paper';
    const orderStatus = firstDefined(execution.order, ['status', 'state'], execution.position ? 'filled' : null);
    return [
      ['Режим', modeLabel(mode)],
      ['Ордер', orderStatus ? translatedStatus(orderStatus) : '—'],
      ['Маржа', margin === null ? '—' : formatMoney(margin)],
      ['Номинал', notional === null ? '—' : formatMoney(notional)],
      ['Плечо', leverage === null ? '—' : `${formatNumber(leverage)}×`],
      ['Режим маржи', marginMode ? marginModeLabel(marginMode) : '—'],
      ['Количество', quantity === null ? '—' : formatNumber(quantity)],
      ['Цена входа', formatOptionalNumber(fillPrice)],
      [
        livePnl ? 'Mark / gross PnL*' : 'Mark / net PnL',
        `${formatOptionalNumber(markPrice)} / ${pnl === null ? '—' : formatMoney(pnl, true)}`
      ]
    ];
  }

  function copyCardCloseMeta(record, signal) {
    const reason = String(firstDefined(record, [
      'closure_reason', 'close_reason', 'closeReason', 'terminal_close_reason'
    ], firstDefined(signal, ['closure_reason', 'close_reason', 'closeReason'], '')) || '');
    const closedAt = firstDefined(record, ['closed_at', 'closedAt'], firstDefined(signal, ['closed_at', 'closedAt'], null));
    const error = firstDefined(record, ['error'], firstDefined(signal, ['error'], null));
    const mode = String(firstDefined(record, ['execution_mode', 'mode'], firstDefined(signal, ['execution_mode', 'mode'], state.config.mode)) || state.config.mode);
    const pnlNote = mode === 'paper'
      ? ''
      : ' · *gross без комиссий и funding';
    if (error) return `Сверка: ${redact(String(error))}${pnlNote}`;
    if (reason || closedAt) {
      const reasonLabels = {
        take_profit: 'Take Profit',
        stop_loss: 'Stop Loss',
        provider_executed: 'CryptET: исполнен',
        provider_cancelled: 'CryptET: отменён',
        expired: 'истёк таймер',
        user_closed: 'принудительно пользователем',
        signal_deadline: 'истёк таймер',
        signal_timeout: 'истёк таймер',
        operator: 'принудительно пользователем'
      };
      const label = reasonLabels[reason.toLowerCase()] || reason || 'завершено';
      return `Завершение: ${label}${closedAt ? ` · ${formatDateTime(closedAt, true)}` : ''}${pnlNote}`;
    }
    if (signalCardMath.isTerminalClosed(signal)) return `Связанные ресурсы закрыты или отменены.${pnlNote}`;
    return `Отключение монеты остановит только будущие входы — текущая позиция продолжит сопровождение.${pnlNote}`;
  }

  function copyActivitySourceId(item) {
    return String(firstDefined(item, ['source_id', 'sourceId', 'signal_id', 'signalId'], '') || '');
  }

  function copyActivitySymbol(item) {
    return normalizeSymbol(firstDefined(item, ['symbol', 'pair'], ''));
  }

  function copyActivityMode(item) {
    const mode = String(firstDefined(item, ['execution_mode', 'executionMode', 'mode'], state.config?.mode || 'paper') || 'paper').toLowerCase();
    return {
      mode,
      label: mode === 'live' ? 'LIVE' : mode === 'testnet' ? 'VST' : 'PAPER'
    };
  }

  function copyActivityModeMarkup(item) {
    const { mode, label } = copyActivityMode(item);
    return `<span class="copy-activity-mode is-${escapeHtml(mode)}" title="Режим исполнения: ${escapeHtml(modeLabel(mode))}">${escapeHtml(label)}</span>`;
  }

  function copyActivityTimestamp(item, kind) {
    const fields = kind === 'history'
      ? ['exit_filled_at', 'exitFilledAt', 'closed_at', 'closedAt']
      : kind === 'orders'
        ? ['created_at', 'createdAt', 'submitted_at', 'submittedAt', 'updated_at', 'updatedAt']
        : ['opened_at', 'openedAt', 'entry_filled_at', 'entryFilledAt'];
    return parseDate(firstDefined(item, fields, null))?.getTime() || 0;
  }

  function copyActivityPnl(item) {
    const payload = firstDefined(item, ['pnl'], null);
    if (payload && typeof payload === 'object') {
      return nullableNumber(firstDefined(payload, ['net', 'gross', 'realized', 'value'], null));
    }
    return nullableNumber(firstDefined(item, [
      'pnl', 'realized_pnl', 'realizedPnl', 'unrealized_pnl', 'unrealizedPnl'
    ], null));
  }

  function copyActivityPnlBasis(item) {
    const payload = firstDefined(item, ['pnl'], null);
    return String(firstDefined(
      payload && typeof payload === 'object' ? payload : item,
      ['basis', 'pnl_basis', 'pnlBasis'],
      firstDefined(item, ['pnl_basis', 'pnlBasis'], 'unknown')
    ) || 'unknown');
  }

  function formatCopyDuration(value) {
    const seconds = nullableNumber(value);
    if (seconds === null || seconds < 0) return '—';
    const rounded = Math.floor(seconds);
    const days = Math.floor(rounded / 86400);
    const hours = Math.floor((rounded % 86400) / 3600);
    const minutes = Math.floor((rounded % 3600) / 60);
    const tail = rounded % 60;
    if (days) return `${days} д ${hours} ч ${minutes} мин`;
    if (hours) return `${hours} ч ${minutes} мин`;
    if (minutes) return `${minutes} мин ${tail} сек`;
    return `${tail} сек`;
  }

  function copyClosureLabel(value) {
    const labels = {
      take_profit: 'Take Profit',
      stop_loss: 'Stop Loss',
      provider_executed: 'CryptET: исполнен',
      provider_cancelled: 'CryptET: отменён',
      signal_timeout: 'Истёк таймер',
      signal_deadline: 'Истёк таймер',
      operator: 'Закрыто пользователем'
    };
    const normalized = String(value || '').toLowerCase();
    return labels[normalized] || translatedStatus(value || 'closed');
  }

  function fallbackCopyActivityFromCards() {
    const activity = { server_time: null, positions: [], orders: [], history: [] };
    for (const record of state.copySignalCards) {
      if (!record || typeof record !== 'object') continue;
      const signal = normalizedCopyCardSignal(record, null) || record;
      const sourceId = copyActivitySourceId(signal);
      const symbol = copyActivitySymbol(signal);
      if (!sourceId || !symbol) continue;
      const execution = copyCardExecution(record, signal);
      const executionPayload = firstDefined(record, ['execution'], {}) || {};
      const executionMode = firstDefined(record, ['execution_mode'], firstDefined(executionPayload, ['mode'], null));
      const positionId = firstDefined(record, ['position_id'], firstDefined(executionPayload, ['position_id'], firstDefined(execution.position, ['id', 'position_id'], null)));
      const orderId = firstDefined(record, ['exchange_order_id'], firstDefined(executionPayload, ['exchange_order_id'], firstDefined(execution.order, ['id', 'order_id'], null)));
      const executionState = String(firstDefined(record, ['execution_state'], firstDefined(executionPayload, ['state'], '')) || '').toLowerCase();
      const common = {
        ...signal,
        ...record,
        source_id: sourceId,
        symbol,
        execution_mode: executionMode,
        position_id: positionId,
        order_id: orderId,
        can_force_close: firstDefined(record, ['can_force_close'], false)
      };
      if (executionState === 'position_open' && execution.position && positionId) {
        activity.positions.push({ ...common, ...execution.position });
      }
      if (executionState === 'entry_pending' && execution.order && orderId) {
        activity.orders.push({ ...common, ...execution.order });
      }
      const openedAt = firstDefined(record, ['opened_at', 'entry_filled_at'], firstDefined(execution.position, ['opened_at'], firstDefined(execution.order, ['filled_at'], null)));
      const closedAt = firstDefined(record, ['closed_at'], firstDefined(execution.position, ['closed_at'], null));
      if (signalCardMath.isTerminalClosed(record) && positionId && openedAt && closedAt) {
        activity.history.push({
          ...common,
          ...execution.position,
          opened_at: openedAt,
          closed_at: closedAt,
          entry_price: firstDefined(record, ['entry_fill_price'], firstDefined(execution.position, ['entry_price'], null)),
          exit_price: firstDefined(record, ['close_price'], firstDefined(execution.position, ['close_price'], null)),
          pnl: firstDefined(record, ['realized_pnl'], firstDefined(execution.position, ['realized_pnl'], null)),
          pnl_basis: firstDefined(executionPayload, ['pnl_basis'], 'unknown')
        });
      }
    }
    return activity;
  }

  function copyActivityForceButton(item, label) {
    const sourceId = copyActivitySourceId(item);
    const symbol = copyActivitySymbol(item);
    const canForceClose = firstDefined(item, ['can_force_close', 'canForceClose'], false) === true;
    if (!sourceId || !symbol || !canForceClose) return '';
    return `<button class="button danger-outline copy-activity-force" type="button" data-copy-force-close="${escapeHtml(sourceId)}" data-copy-symbol="${escapeHtml(symbol)}" data-copy-activity-focus="force:${escapeHtml(sourceId)}">${escapeHtml(label)}</button>`;
  }

  function copyActivityPositionMarkup(item) {
    const sourceId = copyActivitySourceId(item);
    const symbol = copyActivitySymbol(item);
    const meta = terminalSymbolMeta(symbol);
    const [sideLabel, sideClass] = signalSide(item);
    const openedAt = firstDefined(item, ['opened_at', 'openedAt', 'entry_filled_at', 'entryFilledAt'], null);
    const entry = firstDefined(item, ['entry_price', 'entryPrice', 'entry_fill_price', 'entryFillPrice'], null);
    const mark = firstDefined(item, ['mark_price', 'markPrice', 'current_price', 'currentPrice'], null);
    const quantity = firstDefined(item, ['quantity', 'qty', 'size', 'positionAmt'], null);
    const pnl = copyActivityPnl(item);
    return `<article class="copy-activity-row${state.activeCopySourceId === sourceId ? ' is-selected' : ''}" data-copy-activity-row="${escapeHtml(sourceId)}">
      <button class="copy-activity-row-main" type="button" data-copy-activity-source-id="${escapeHtml(sourceId)}" data-copy-activity-symbol="${escapeHtml(symbol)}" data-copy-activity-focus="row:${escapeHtml(sourceId)}" aria-label="${escapeHtml(`${meta.coin}, ${sideLabel}, открытая позиция`)}">
        <span><span class="copy-activity-primary"><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span>${copyActivityModeMarkup(item)}<strong>${escapeHtml(meta.coin)} / USDT</strong><time>${escapeHtml(formatDateTime(openedAt, true))}</time></span><span class="copy-activity-secondary"><span>Вход ${escapeHtml(formatOptionalNumber(entry))}</span><span>Марк ${escapeHtml(formatOptionalNumber(mark))}</span><span>${escapeHtml(formatOptionalNumber(quantity))} ${escapeHtml(meta.coin)}</span></span></span>
        <strong class="copy-activity-result${pnl === null ? ' is-neutral' : pnl < 0 ? ' is-negative' : ''}" title="${escapeHtml(copyActivityPnlBasis(item))}">${pnl === null ? '—' : escapeHtml(formatMoney(pnl, true))}</strong>
      </button>
      ${copyActivityForceButton(item, 'Закрыть позицию')}
    </article>`;
  }

  function copyActivityOrderMarkup(item) {
    const sourceId = copyActivitySourceId(item);
    const symbol = copyActivitySymbol(item);
    const meta = terminalSymbolMeta(symbol);
    const [sideLabel, sideClass] = signalSide(item);
    const createdAt = firstDefined(item, ['created_at', 'createdAt', 'submitted_at', 'submittedAt'], null);
    const price = firstDefined(item, ['price', 'order_price', 'requested_price', 'entry_price'], null);
    const quantity = firstDefined(item, ['quantity', 'qty', 'size', 'origQty'], null);
    const status = firstDefined(item, ['status', 'state'], 'pending');
    return `<article class="copy-activity-row${state.activeCopySourceId === sourceId ? ' is-selected' : ''}" data-copy-activity-row="${escapeHtml(sourceId)}">
      <button class="copy-activity-row-main" type="button" data-copy-activity-source-id="${escapeHtml(sourceId)}" data-copy-activity-symbol="${escapeHtml(symbol)}" data-copy-activity-focus="row:${escapeHtml(sourceId)}" aria-label="${escapeHtml(`${meta.coin}, ${sideLabel}, открытая заявка`)}">
        <span><span class="copy-activity-primary"><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span>${copyActivityModeMarkup(item)}<strong>${escapeHtml(meta.coin)} / USDT</strong><time>${escapeHtml(formatDateTime(createdAt, true))}</time></span><span class="copy-activity-secondary"><span>Лимит ${escapeHtml(formatOptionalNumber(price))}</span><span>${escapeHtml(formatOptionalNumber(quantity))} ${escapeHtml(meta.coin)}</span><span>${escapeHtml(translatedStatus(status))}</span></span></span>
        <strong class="copy-activity-result is-neutral">Ожидает</strong>
      </button>
      ${copyActivityForceButton(item, 'Отменить заявку')}
    </article>`;
  }

  function copyActivityHistoryMarkup(item, index) {
    const sourceId = copyActivitySourceId(item);
    const symbol = copyActivitySymbol(item);
    const meta = terminalSymbolMeta(symbol);
    const [sideLabel, sideClass] = signalSide(item);
    const openedAt = firstDefined(item, ['opened_at', 'openedAt', 'entry_filled_at', 'entryFilledAt'], null);
    const { mode } = copyActivityMode(item);
    const terminalClosedAt = firstDefined(item, ['closed_at', 'closedAt'], null);
    const exactClosedAt = firstDefined(item, ['exit_filled_at', 'exitFilledAt'], mode === 'paper' ? terminalClosedAt : null);
    const closedAt = exactClosedAt || terminalClosedAt;
    const entry = firstDefined(item, ['entry_price', 'entryPrice', 'entry_fill_price', 'entryFillPrice', 'entry'], null);
    const exitPrice = firstDefined(item, ['exit_price', 'exitPrice', 'close_price', 'closePrice', 'exit'], null);
    const duration = formatCopyDuration(firstDefined(item, ['duration_seconds', 'durationSeconds'], null));
    const pnl = copyActivityPnl(item);
    const closure = copyClosureLabel(firstDefined(item, ['closure_reason', 'closureReason'], 'closed'));
    const expanded = state.expandedCopyHistorySignals.has(sourceId);
    const detailsId = `copyActivityHistoryDetails${index}`;
    const basis = copyActivityPnlBasis(item);
    const basisLabel = basis === 'net_after_trading_fees'
      ? 'После торговых комиссий'
      : basis === 'gross_before_fees_and_funding' ? 'До комиссий и финансирования' : 'База PnL не подтверждена';
    return `<article class="copy-activity-row${state.activeCopySourceId === sourceId ? ' is-selected' : ''}" data-copy-activity-row="${escapeHtml(sourceId)}">
      <button class="copy-activity-row-main" type="button" aria-expanded="${expanded}" aria-controls="${detailsId}" data-copy-history-toggle="${escapeHtml(sourceId)}" data-copy-activity-source-id="${escapeHtml(sourceId)}" data-copy-activity-symbol="${escapeHtml(symbol)}" data-copy-activity-focus="row:${escapeHtml(sourceId)}" aria-label="${escapeHtml(`${meta.coin}, ${sideLabel}, закрыта ${formatDateTime(closedAt, true)}`)}">
        <span><span class="copy-activity-primary"><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span>${copyActivityModeMarkup(item)}<strong>${escapeHtml(meta.coin)} / USDT</strong><time>${escapeHtml(formatDateTime(closedAt, true))}</time></span><span class="copy-activity-secondary"><span>${escapeHtml(closure)}</span><span>${escapeHtml(basisLabel)}</span><span class="copy-activity-disclosure" aria-hidden="true">⌄</span></span></span>
        <strong class="copy-activity-result${pnl === null ? ' is-neutral' : pnl < 0 ? ' is-negative' : ''}">${pnl === null ? '—' : escapeHtml(formatMoney(pnl, true))}</strong>
      </button>
      <div class="copy-activity-history-details" id="${detailsId}"${expanded ? '' : ' hidden'}>
        <div><span>Точка входа</span><strong>${escapeHtml(formatOptionalNumber(entry))} USDT</strong></div>
        <div><span>Точка выхода</span><strong>${escapeHtml(formatOptionalNumber(exitPrice))} USDT</strong></div>
        <div><span>Продолжительность</span><strong${duration === '—' ? ' title="Точное время входа или выхода не подтверждено биржей"' : ''}>${escapeHtml(duration)}</strong></div>
        <div><span>Результат</span><strong>${pnl === null ? '—' : escapeHtml(formatMoney(pnl, true))}</strong></div>
        <div><span>Открыта</span><strong>${escapeHtml(formatDateTime(openedAt, true))}</strong></div>
        <div><span>${exactClosedAt ? 'Закрыта' : 'Завершение зафиксировано'}</span><strong>${escapeHtml(formatDateTime(closedAt, true))}</strong></div>
      </div>
    </article>`;
  }

  function setCopyActivityTab(tab, options = {}) {
    if (!['positions', 'orders', 'history'].includes(tab)) return;
    state.copyActivityTab = tab;
    document.querySelectorAll('[data-copy-activity-tab]').forEach((button) => {
      const active = button.dataset.copyActivityTab === tab;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', String(active));
      button.tabIndex = active ? 0 : -1;
      if (active && options.focus) button.focus();
    });
    document.querySelectorAll('[data-copy-activity-panel]').forEach((panel) => {
      panel.hidden = panel.dataset.copyActivityPanel !== tab;
    });
  }

  function renderCopyActivityPanel() {
    if (!$('copyActivityPanel')) return;
    const positions = [...(state.copyActivity.positions || [])].sort(
      (a, b) => copyActivityTimestamp(b, 'positions') - copyActivityTimestamp(a, 'positions')
    );
    const orders = [...(state.copyActivity.orders || [])].sort(
      (a, b) => copyActivityTimestamp(b, 'orders') - copyActivityTimestamp(a, 'orders')
    );
    const history = [...(state.copyActivity.history || [])].sort(
      (a, b) => copyActivityTimestamp(b, 'history') - copyActivityTimestamp(a, 'history')
    );
    setText('copyActivityPositionsCount', String(positions.length));
    setText('copyActivityOrdersCount', String(orders.length));
    setText('copyActivityHistoryCount', String(history.length));
    setText('copyActivityUpdated', state.copyActivity.server_time
      ? `Обновлено ${relativeTime(state.copyActivity.server_time)}`
      : 'Только подтверждённые исполнения');
    const signature = JSON.stringify({
      positions,
      orders,
      history,
      active: state.activeCopySourceId,
      expanded: [...state.expandedCopyHistorySignals].sort()
    });
    if (signature === state.copyActivityRenderSignature) {
      setCopyActivityTab(state.copyActivityTab);
      return;
    }
    state.copyActivityRenderSignature = signature;
    const focusedIdentity = document.activeElement?.closest?.('[data-copy-activity-focus]')?.dataset.copyActivityFocus || null;
    $('copyActivityPositionsList').innerHTML = positions.length
      ? positions.map(copyActivityPositionMarkup).join('')
      : '<div class="copy-activity-empty">Открытых позиций по сигналам нет</div>';
    $('copyActivityOrdersList').innerHTML = orders.length
      ? orders.map(copyActivityOrderMarkup).join('')
      : '<div class="copy-activity-empty">Открытых заявок по сигналам нет</div>';
    $('copyActivityHistoryList').innerHTML = history.length
      ? history.map(copyActivityHistoryMarkup).join('')
      : '<div class="copy-activity-empty">Закрытых сделок по сигналам пока нет</div>';
    setCopyActivityTab(state.copyActivityTab);
    if (focusedIdentity) {
      [...$('copyActivityPanel').querySelectorAll('[data-copy-activity-focus]')]
        .find((node) => node.dataset.copyActivityFocus === focusedIdentity && !node.closest('[hidden]'))
        ?.focus({ preventScroll: true });
    }
  }

  async function selectCopySignal(sourceId, symbol) {
    const normalized = normalizeSymbol(symbol);
    if (!normalized) return;
    const sameSymbol = state.activeCopySymbol === normalized;
    state.activeCopySourceId = String(sourceId || '') || null;
    renderCopyActivityPanel();
    if (sameSymbol) {
      renderCopySignalCards();
      renderCopyBrowserTabs();
      redrawCopyChart();
      return;
    }
    await selectCopyTab(normalized, state.activeCopySourceId);
  }

  function copySignalCardMarkup(meta, signal, record, index) {
    const arm = copyArm(meta.symbol) || firstDefined(record, ['arm', 'copy_arm'], null);
    const enabled = Boolean(firstDefined(arm, ['enabled', 'armed'], isCopyEnabled(meta.symbol)));
    const preview = Boolean(firstDefined(arm, ['preview'], false));
    const automationEnabled = copyAutomationEnabled();
    const paused = enabled && !automationEnabled && !preview;
    const armPending = state.pendingCopyArmSymbols.has(meta.symbol);
    const sourceId = signal ? signalCardMath.signalId(signal) : '';
    const selected = sourceId && state.activeCopySourceId
      ? state.activeCopySourceId === sourceId
      : state.activeCopySymbol === meta.symbol;
    const cardKey = sourceId || `waiting:${meta.symbol}`;
    const flipped = sourceId && state.flippedCopySignals.has(sourceId);
    const switchLabel = enabled
      ? `Отключить копирование новых сигналов ${meta.coin}`
      : `Включить копирование ${meta.coin} со следующего сигнала`;
    const switchClass = `copy-signal-switch${enabled ? ' is-enabled' : ''}${paused ? ' is-paused' : ''}`;
    const cardClasses = [
      'copy-signal-card',
      selected ? 'is-selected' : '',
      flipped ? 'is-flipped' : ''
    ].filter(Boolean);

    if (!signal) {
      return `<article class="${cardClasses.join(' ')}" role="listitem" data-copy-card-key="${escapeHtml(cardKey)}" data-copy-card-symbol="${escapeHtml(meta.symbol)}">
        <button class="${switchClass}" type="button" role="switch" aria-checked="${enabled}" aria-label="${escapeHtml(switchLabel)}" title="${escapeHtml(switchLabel)}" data-copy-switch="${escapeHtml(meta.symbol)}"${armPending ? ' disabled aria-busy="true"' : ''}></button>
        <div class="copy-signal-card-inner">
          <section class="copy-signal-card-face copy-signal-card-front">
            <button class="copy-signal-card-flip" type="button" aria-label="Показать график ${escapeHtml(meta.coin)}" data-copy-card-select="${escapeHtml(meta.symbol)}"></button>
            <div class="copy-signal-card-content">
              <div class="copy-signal-header">${coinAvatarMarkup(meta)}<div class="copy-signal-name"><strong>${escapeHtml(meta.coin)} / USDT</strong><span>CryptET Premium</span></div></div>
              <div class="copy-signal-placeholder"><span>◎</span><strong>Ожидаем сигнал</strong><p>${enabled ? 'Монета на контроле. Будет рассмотрен только следующий новый сигнал.' : 'Включите переключатель, чтобы поставить следующий сигнал на контроль.'}</p></div>
              <div class="copy-signal-hint"><span>${paused ? 'Мастер копирования выключен' : enabled ? 'Контроль включён' : 'Копирование выключено'}</span><span>Нажмите для графика →</span></div>
            </div>
          </section>
        </div>
      </article>`;
    }

    const [sideLabel, sideClass] = signalSide(signal);
    cardClasses.push(sideClass === 'buy' ? 'is-long' : sideClass === 'sell' ? 'is-short' : '');
    const recordSignal = firstDefined(record, ['signal', 'latest_signal', 'latestSignal'], null);
    const recordSourceId = signalCardMath.signalId(recordSignal || record);
    const exactRecord = recordSourceId && recordSourceId === sourceId ? record : {};
    const entry = firstDefined(signal, ['entry_price', 'entry', 'price']);
    const takeProfit = firstDefined(signal, ['take_profit', 'takeProfit', 'tp', 'target_price']);
    const stopLoss = firstDefined(signal, ['stop_loss', 'stopLoss', 'sl']);
    const expiresAt = signalCardMath.expiresAt(signal);
    const remaining = signalCardMath.remainingMs(signal);
    const tone = signalCardMath.countdownTone(remaining);
    const percent = remaining === null
      ? 0
      : Math.max(0, Math.min(100, remaining / signalCardMath.SIGNAL_LIFETIME_MS * 100));
    if (tone === 'warning') cardClasses.push('is-timer-warning');
    if (tone === 'danger' || tone === 'expired') cardClasses.push('is-timer-danger');
    const execution = copyCardExecution(exactRecord, signal);
    const [terminalLabel, terminalClass] = copyTerminalPresentation(signal, execution);
    const [providerLabel, providerClass] = copyProviderPresentation(signal);
    const rows = copyCardPositionRows(exactRecord, signal, execution);
    const backendCanForceClose = firstDefined(exactRecord, ['can_force_close', 'canForceClose'], null);
    const canForceClose = backendCanForceClose === null
      ? signalCardMath.canForceClose(signal, execution)
      : backendCanForceClose === true;
    const forceLabel = execution.position
      ? 'Принудительно закрыть позицию'
      : execution.order ? 'Отменить заявку' : canForceClose ? 'Завершить связанную сделку' : 'Активной позиции нет';
    const panelId = `copySignalCardPanel${index}`;
    return `<article class="${cardClasses.filter(Boolean).join(' ')}" role="listitem" data-copy-card-key="${escapeHtml(cardKey)}" data-copy-card-symbol="${escapeHtml(meta.symbol)}" data-copy-source-id="${escapeHtml(sourceId)}">
      <button class="${switchClass}" type="button" role="switch" aria-checked="${enabled}" aria-label="${escapeHtml(switchLabel)}" title="${escapeHtml(switchLabel)}" data-copy-switch="${escapeHtml(meta.symbol)}"${armPending ? ' disabled aria-busy="true"' : ''}></button>
      <div class="copy-signal-card-inner" id="${panelId}">
        <section class="copy-signal-card-face copy-signal-card-front" aria-hidden="${flipped}"${flipped ? ' inert' : ''}>
          <button class="copy-signal-card-flip" type="button" aria-label="Показать параметры позиции ${escapeHtml(meta.coin)}" aria-expanded="${flipped}" aria-controls="${panelId}" data-copy-card-flip="${escapeHtml(sourceId)}" data-copy-card-symbol-select="${escapeHtml(meta.symbol)}"></button>
          <div class="copy-signal-card-content">
            <div class="copy-signal-header">${coinAvatarMarkup(meta)}<div class="copy-signal-name"><strong>${escapeHtml(meta.coin)} / USDT</strong><span>Получен ${escapeHtml(formatDateTime(firstDefined(signal, ['received_at', 'valid_from', 'created_at']), true))}</span></div></div>
            <span class="copy-signal-side ${sideClass}">${escapeHtml(sideLabel === 'LONG' ? 'ЛОНГ' : sideLabel === 'SHORT' ? 'ШОРТ' : sideLabel)}</span>
            <div class="copy-signal-countdown-row">
              <div><span class="copy-signal-countdown-label">Сигнал активен ещё</span><time class="copy-signal-countdown is-${tone}" data-copy-countdown="${expiresAt === null ? '' : expiresAt}">${escapeHtml(signalCardMath.formatCountdown(remaining))}</time></div>
              <span class="copy-signal-received">4 часа<br>с момента получения</span>
            </div>
            <div class="copy-signal-timer-track" aria-hidden="true"><span data-copy-countdown-progress="${expiresAt === null ? '' : expiresAt}" style="width:${percent.toFixed(3)}%"></span></div>
            <div class="copy-signal-levels">
              <div class="copy-signal-level is-entry"><span>Цена входа</span><strong>${escapeHtml(formatNumber(entry))}</strong><small>USDT · лимитная заявка</small></div>
              <div class="copy-signal-level is-sl"><span>Stop Loss</span><strong>${escapeHtml(formatNumber(stopLoss))}</strong><small>${escapeHtml(copySignalDistance(entry, stopLoss, sideLabel))}</small></div>
              <div class="copy-signal-level is-tp"><span>Take Profit</span><strong>${escapeHtml(formatNumber(takeProfit))}</strong><small>${escapeHtml(copySignalDistance(entry, takeProfit, sideLabel))}</small></div>
            </div>
            <div class="copy-signal-hint"><span>${enabled ? (paused ? 'Монета выбрана · мастер выключен' : 'Следующий сигнал на контроле') : 'Копирование новых сигналов выключено'}</span><span>Параметры позиции →</span></div>
          </div>
        </section>
        <section class="copy-signal-card-face copy-signal-card-back" aria-hidden="${!flipped}"${!flipped ? ' inert' : ''}>
          <button class="copy-signal-card-flip" type="button" aria-label="Показать параметры сигнала ${escapeHtml(meta.coin)}" aria-expanded="${flipped}" aria-controls="${panelId}" data-copy-card-flip="${escapeHtml(sourceId)}" data-copy-card-symbol-select="${escapeHtml(meta.symbol)}"></button>
          <div class="copy-signal-card-content">
            <div class="copy-signal-header">${coinAvatarMarkup(meta)}<div class="copy-signal-name"><strong>${escapeHtml(meta.coin)} / USDT</strong><span>Исполнение сигнала</span></div></div>
            <div class="copy-signal-statuses">
              <div class="copy-signal-status-box"><span>CryptET</span><strong class="${providerClass}" title="${escapeHtml(providerLabel)}">${escapeHtml(providerLabel)}</strong></div>
              <div class="copy-signal-status-box"><span>Терминал</span><strong class="${terminalClass}" title="${escapeHtml(terminalLabel)}">${escapeHtml(terminalLabel)}</strong></div>
            </div>
            <dl class="copy-signal-position-grid">${rows.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd title="${escapeHtml(value)}">${escapeHtml(value)}</dd></div>`).join('')}</dl>
            <p class="copy-signal-close-meta">${escapeHtml(copyCardCloseMeta(exactRecord, signal))}</p>
            <button class="copy-signal-force-close" type="button" data-copy-force-close="${escapeHtml(sourceId)}" data-copy-symbol="${escapeHtml(meta.symbol)}"${canForceClose ? '' : ' disabled'}>${escapeHtml(forceLabel)}</button>
          </div>
        </section>
      </div>
    </article>`;
  }

  function renderCopySignalCards() {
    const grid = $('copySignalGrid');
    if (!grid) return;
    const stableDashboard = state.copySignalCards.map((item) => {
      if (!item || typeof item !== 'object') return item;
      const {
        remaining_seconds: _remainingSeconds,
        remainingSeconds: _remainingSecondsCamel,
        ...stable
      } = item;
      return stable;
    });
    const allSymbols = terminalSymbols();
    const pageCount = Math.max(1, Math.ceil(allSymbols.length / COPY_SIGNAL_PAGE_SIZE));
    state.copySignalPage = Math.min(Math.max(0, state.copySignalPage), pageCount - 1);
    const pageStart = state.copySignalPage * COPY_SIGNAL_PAGE_SIZE;
    const symbols = allSymbols.slice(pageStart, pageStart + COPY_SIGNAL_PAGE_SIZE);
    const pager = $('copySignalPager');
    if (pager) pager.hidden = pageCount <= 1;
    setText('copySignalPageLabel', `${state.copySignalPage + 1} / ${pageCount}`);
    if ($('copySignalPagePrevious')) $('copySignalPagePrevious').disabled = state.copySignalPage === 0;
    if ($('copySignalPageNext')) $('copySignalPageNext').disabled = state.copySignalPage >= pageCount - 1;
    const renderSignature = JSON.stringify({
      dashboard: stableDashboard,
      signals: state.signals,
      positions: state.positions,
      orders: state.orders,
      arms: [...state.copyArms.entries()],
      config: {
        mode: state.config?.mode,
        pairs: state.config?.pairs
      },
      active: state.activeCopySymbol,
      activeSource: state.activeCopySourceId,
      page: state.copySignalPage,
      flipped: [...state.flippedCopySignals].sort(),
      automation: state.status?.automation || null
    });
    if (state.copySignalRenderSignature === renderSignature) {
      updateCopyCountdowns();
      renderCopyBrowserTabs();
      renderCopyActivityPanel();
      return;
    }
    state.copySignalRenderSignature = renderSignature;
    const focused = document.activeElement?.closest?.(
      '[data-copy-card-flip], [data-copy-card-select], [data-copy-switch], [data-copy-force-close]'
    ) || null;
    const focusIdentity = focused
      ? {
          kind: focused.hasAttribute('data-copy-card-flip') ? 'copyCardFlip'
            : focused.hasAttribute('data-copy-card-select') ? 'copyCardSelect'
              : focused.hasAttribute('data-copy-switch') ? 'copySwitch' : 'copyForceClose',
          value: focused.dataset.copyCardFlip
            || focused.dataset.copyCardSelect
            || focused.dataset.copySwitch
            || focused.dataset.copyForceClose,
          symbol: focused.closest('[data-copy-card-symbol]')?.dataset.copyCardSymbol || ''
        }
      : null;
    const records = copyDashboardRecordsBySymbol();
    const latest = signalCardMath.latestSignalsBySymbol(state.signals);
    const signalCount = allSymbols.reduce((count, meta) => {
      const record = records.get(meta.symbol) || null;
      return count + (normalizedCopyCardSignal(record, latest.get(meta.symbol)) ? 1 : 0);
    }, 0);
    const armedCount = [...state.copyArms.values()].filter((arm) => arm?.enabled).length;
    setText('copySignalCount', `${signalCount} ${signalCount === 1 ? 'сигнал' : signalCount >= 2 && signalCount <= 4 ? 'сигнала' : 'сигналов'}`);
    setText('copyArmedSummary', `${armedCount} ${armedCount === 1 ? 'монета' : armedCount >= 2 && armedCount <= 4 ? 'монеты' : 'монет'} на контроле`);
    setText('armedCoinsCount', String(armedCount));
    grid.innerHTML = symbols.map((meta, index) => {
      const record = records.get(meta.symbol) || {};
      const signal = normalizedCopyCardSignal(record, latest.get(meta.symbol));
      return copySignalCardMarkup(meta, signal, record, index);
    }).join('');
    grid.setAttribute('aria-busy', 'false');
    if (focusIdentity) {
      const candidates = [...grid.querySelectorAll(`[data-${focusIdentity.kind.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`)}]`)];
      const replacement = candidates.find((node) => (
        node.dataset[focusIdentity.kind] === focusIdentity.value && !node.closest('[inert]')
      ));
      const kindSelector = {
        copyCardFlip: '[data-copy-card-flip]',
        copyCardSelect: '[data-copy-card-select]',
        copySwitch: '[data-copy-switch]',
        copyForceClose: '[data-copy-force-close]'
      }[focusIdentity.kind];
      const symbolCard = [...grid.querySelectorAll('[data-copy-card-symbol]')].find(
        (node) => node.dataset.copyCardSymbol === focusIdentity.symbol
      );
      const symbolReplacement = kindSelector
        ? [...(symbolCard?.querySelectorAll(kindSelector) || [])].find((node) => !node.closest('[inert]'))
        : null;
      (replacement || symbolReplacement)?.focus({ preventScroll: true });
    }
    updateCopyCountdowns();
    renderCopyBrowserTabs();
    renderCopyActivityPanel();
  }

  function renderCopyCoinSelector() {
    renderCopySignalCards();
  }

  function renderCopyBrowserTabs() {
    const hasSelection = Boolean(state.activeCopySymbol);
    $('copyEmptyState').hidden = hasSelection;
    $('copyDetail').hidden = !hasSelection;
    const heading = document.querySelector('.copy-browser-heading > span');
    if (heading) heading.textContent = hasSelection
      ? `${terminalSymbolMeta(state.activeCopySymbol).coin} / USDT`
      : 'Выберите карточку сигнала';
  }

  function updateCopyCountdowns() {
    const now = Date.now();
    document.querySelectorAll('[data-copy-countdown]').forEach((node) => {
      const expiry = Number(node.dataset.copyCountdown);
      const remaining = Number.isFinite(expiry) && expiry > 0 ? Math.max(0, expiry - now) : null;
      const tone = signalCardMath.countdownTone(remaining);
      node.textContent = signalCardMath.formatCountdown(remaining);
      node.classList.remove('is-normal', 'is-warning', 'is-danger', 'is-expired', 'is-unknown');
      node.classList.add(`is-${tone}`);
      const card = node.closest('.copy-signal-card');
      card?.classList.toggle('is-timer-warning', tone === 'warning');
      card?.classList.toggle('is-timer-danger', tone === 'danger' || tone === 'expired');
    });
    document.querySelectorAll('[data-copy-countdown-progress]').forEach((node) => {
      const expiry = Number(node.dataset.copyCountdownProgress);
      const remaining = Number.isFinite(expiry) && expiry > 0 ? Math.max(0, expiry - now) : null;
      const percent = remaining === null
        ? 0
        : Math.max(0, Math.min(100, remaining / signalCardMath.SIGNAL_LIFETIME_MS * 100));
      node.style.width = `${percent.toFixed(3)}%`;
    });
  }

  function startCopyCountdowns() {
    window.clearInterval(state.copyCountdownTimer);
    updateCopyCountdowns();
    state.copyCountdownTimer = window.setInterval(updateCopyCountdowns, 1_000);
  }

  function openCopyForceClose(button) {
    if (!button || button.disabled) return;
    const sourceId = String(button.dataset.copyForceClose || '');
    const symbol = normalizeSymbol(button.dataset.copySymbol || '');
    if (!sourceId || !symbol) return;
    state.pendingCopyForceClose = { source_id: sourceId, symbol };
    const meta = terminalSymbolMeta(symbol);
    setText('copyForceCloseTitle', `Закрыть сделку ${meta.coin} принудительно?`);
    setText('copyForceCloseText', 'Терминал отменит только связанную лимитную заявку или закроет только позицию этого сигнала. Копирование следующих сигналов останется включённым.');
    $('copyForceCloseConfirmation').value = '';
    $('copyForceCloseLivePanel').hidden = state.config.mode !== 'live';
    openDialog($('copyForceCloseDialog'));
  }

  async function submitCopyForceClose(event) {
    event.preventDefault();
    const pending = state.pendingCopyForceClose;
    if (!pending) {
      closeDialogById('copyForceCloseDialog');
      return;
    }
    if (state.config.mode === 'live' && !liveConfirmed('copyForceCloseConfirmation')) {
      showToast('error', 'Нужно подтверждение', 'Для Live-закрытия введите LIVE без пробелов.');
      $('copyForceCloseConfirmation').focus();
      return;
    }
    const body = {
      source_id: pending.source_id,
      ...(state.config.mode === 'live' ? { confirmation: 'LIVE' } : {})
    };
    try {
      await withBusy(
        $('confirmCopyForceCloseButton'),
        'Закрытие…',
        () => api('/copy/signals/force-close', { method: 'POST', body })
      );
      closeDialogById('copyForceCloseDialog');
      state.pendingCopyForceClose = null;
      showToast('success', 'Команда отправлена', `${terminalSymbolMeta(pending.symbol).coin}: связанная заявка или позиция обработана.`);
      await Promise.allSettled([
        loadCopySignalCards(), loadCopyActivity(), loadSignals(), loadPositions(), loadOrders(), loadBalances(), loadAccountSummary()
      ]);
    } catch (error) {
      showToast('error', 'Сделка не закрыта', redact(error.message));
    }
  }

  function signalSymbol(item) {
    return normalizeSymbol(firstDefined(item, ['symbol', 'pair', 'ticker'], ''));
  }

  function signalTimestamp(item) {
    return parseDate(firstDefined(item, ['received_at', 'valid_from', 'created_at', 'signal_time', 'timestamp', 'time']))?.getTime() || 0;
  }

  function syncCopyHistoryFromSignals() {
    if (!$('copyHistoryList')) return;
    for (const item of terminalSymbols()) {
      const history = state.signals.filter((signal) => signalSymbol(signal) === item.symbol).sort((a, b) => signalTimestamp(b) - signalTimestamp(a));
      if (history.length) state.copyHistory.set(item.symbol, history);
    }
    if (state.activeCopySymbol) {
      renderCopyHistory(state.activeCopySymbol);
      redrawCopyChart();
    }
  }

  function renderCopyHistory(symbol) {
    const history = state.copyHistory.get(symbol) || [];
    const meta = terminalSymbolMeta(symbol);
    setText('copyHistoryTitle', symbol);
    setText('copyHistoryCount', `${history.length} ${history.length === 1 ? 'сделка' : 'сделок'}`);
    const list = $('copyHistoryList');
    if (!history.length) {
      list.innerHTML = '<div class="history-empty">История по монете ещё не получена</div>';
      return;
    }
    list.innerHTML = history.slice(0, 40).map((item) => {
      const [sideLabel, sideClass] = signalSide(item);
      const entry = firstDefined(item, ['provider_entry_price', 'entry_price', 'entry', 'price']);
      const exit = firstDefined(item, ['provider_exit_price', 'exit_price', 'exitPrice', 'close_price']);
      const pnl = nullableNumber(firstDefined(item, ['pnl_percent', 'profit_percent', 'result_percent', 'pnl']));
      const points = nullableNumber(firstDefined(item, ['provider_result_points', 'result_points', 'points']));
      const status = firstDefined(item, ['provider_state', 'status', 'state'], 'new');
      return `<article class="history-card">
        <div class="history-card-head"><span class="side-pill ${sideClass}">${escapeHtml(sideLabel)}</span><time>${escapeHtml(formatDateTime(firstDefined(item, ['received_at', 'created_at', 'timestamp', 'time'])))}</time></div>
        <div class="history-levels"><span>Вход <b>${escapeHtml(formatOptionalNumber(entry))}</b></span><span>Выход <b>${escapeHtml(formatOptionalNumber(exit))}</b></span></div>
        <div class="history-result"><span>${escapeHtml(translatedStatus(status))} · ${escapeHtml(meta.coin)}</span><strong class="${(pnl ?? points) !== null && (pnl ?? points) < 0 ? 'is-negative' : ''}">${pnl !== null ? `${pnl > 0 ? '+' : ''}${pnl.toFixed(2)}%` : points !== null ? `${points > 0 ? '+' : ''}${formatNumber(points)} п.` : '—'}</strong></div>
      </article>`;
    }).join('');
  }

  async function loadCopyHistory(symbol) {
    try {
      const payload = await api(`/copy/history?symbol=${encodeURIComponent(symbol)}`, { timeout: 7_000 });
      const history = itemsFrom(payload);
      if (history.length) state.copyHistory.set(symbol, history.sort((a, b) => signalTimestamp(b) - signalTimestamp(a)));
    } catch (_) {
      /* The general signal feed is the safe read-only fallback. */
    }
    if (symbol === state.activeCopySymbol) {
      renderCopyHistory(symbol);
      redrawCopyChart();
    }
  }

  async function selectCopyTab(symbol, sourceId = undefined) {
    const normalized = normalizeSymbol(symbol);
    if (!normalized) return;
    const changed = state.activeCopySymbol !== normalized;
    closeMarketSubscription();
    if (changed) state.copyViewport = { visibleCount: 100, offsetFromLatest: 0, followLive: true };
    state.activeCopySymbol = normalized;
    if (sourceId !== undefined) state.activeCopySourceId = String(sourceId || '') || null;
    else if (changed) state.activeCopySourceId = null;
    const meta = terminalSymbolMeta(normalized);
    setText('copyActiveTitle', `${meta.coin} / USDT`);
    renderCoinAvatar('copyActiveAvatar', meta);
    setText('copyHistoryTitle', normalized);
    const arm = copyArm(normalized);
    const armedAt = arm?.armed_after ? `с ${formatDateTime(arm.armed_after, true)}` : 'с момента включения';
    setText('copyActiveMeta', arm?.enabled
      ? `CryptET · следующий сигнал ${armedAt}`
      : 'CryptET · просмотр сигнала · копирование выключено');
    renderActiveCopySizing();
    renderCopyAutomationState();
    renderCopySignalCards();
    renderCopyHistory(normalized);
    try {
      await loadCopyCandles();
    } finally {
      if (state.appScreen === 'copy' && state.activeCopySymbol === normalized) restartMarketSubscription();
    }
    loadCopyHistory(normalized).catch(() => {});
  }

  function renderCopyWorkspace() {
    if (!state.activeCopySymbol) {
      const records = copyDashboardRecordsBySymbol();
      const latest = signalCardMath.latestSignalsBySymbol(state.signals);
      state.activeCopySymbol = terminalSymbols().find((meta) => (
        normalizedCopyCardSignal(records.get(meta.symbol) || {}, latest.get(meta.symbol))
      ))?.symbol || null;
    }
    renderCopySignalCards();
    if (state.activeCopySymbol) selectCopyTab(state.activeCopySymbol);
    else renderCopyAutomationState();
  }

  async function setCopyCoin(symbol, enabled, options = {}) {
    const normalized = normalizeSymbol(symbol);
    try {
      const response = await api('/copy/arms', { method: 'POST', body: { symbol: normalized, enabled } });
      const armPayload = response?.arm || response;
      state.copyArms.set(normalized, {
        enabled: Boolean(firstDefined(armPayload, ['enabled', 'armed'], enabled)),
        armed_after: firstDefined(armPayload, ['armed_after', 'armedAt', 'created_at'], enabled ? new Date().toISOString() : null),
        preview: false
      });
    } catch (error) {
      if (![404, 405, 501].includes(error.status)) {
        if (!options.silent) showToast('error', 'Копирование не изменено', error.message);
        throw error;
      }
      state.copyArms.set(normalized, { enabled, armed_after: enabled ? new Date().toISOString() : null, preview: true });
      if (!options.silent) {
        showToast('warning', 'Только предпросмотр', 'Движок ещё не подтвердил постановку монеты на контроль. Реальная заявка не будет отправлена.');
      }
    }
    if (enabled && !state.activeCopySymbol) state.activeCopySymbol = normalized;
    if (!options.deferRender) renderCopyWorkspace();
  }

  async function toggleCopyCoin(symbol, button) {
    if (state.pendingCopyArmSymbols.has(symbol)) return;
    const enabled = !isCopyEnabled(symbol);
    state.pendingCopyArmSymbols.add(symbol);
    if (button) button.disabled = true;
    try {
      await setCopyCoin(symbol, enabled);
      if (enabled && !copyArm(symbol)?.preview) showToast('success', `${terminalSymbolMeta(symbol).coin} поставлен на контроль`, 'Текущая сделка пропущена. Будет обработан только следующий новый сигнал.');
    } finally {
      state.pendingCopyArmSymbols.delete(symbol);
      if (button?.isConnected) button.disabled = false;
      state.copySignalRenderSignature = null;
      renderCopySignalCards();
    }
  }

  async function setAllCopyCoins(enabled) {
    const button = enabled ? $('selectAllCopyCoins') : $('disableAllCopyCoins');
    await withBusy(button, enabled ? 'Включение…' : 'Отключение…', async () => {
      const previousActive = state.activeCopySymbol;
      const symbols = terminalSymbols();
      symbols.forEach((item) => state.pendingCopyArmSymbols.add(item.symbol));
      state.copySignalRenderSignature = null;
      renderCopySignalCards();
      closeMarketSubscription();
      const results = await Promise.allSettled(symbols.map((item) => setCopyCoin(item.symbol, enabled, {
        silent: true,
        deferRender: true
      })));
      symbols.forEach((item) => state.pendingCopyArmSymbols.delete(item.symbol));
      const failures = results.filter((result) => result.status === 'rejected');
      const enabledSymbols = symbols.filter((item) => isCopyEnabled(item.symbol));
      state.activeCopySymbol = enabled
        ? (enabledSymbols.some((item) => item.symbol === previousActive) ? previousActive : enabledSymbols[0]?.symbol || null)
        : previousActive;
      renderCopyWorkspace();
      if (failures.length) showToast('warning', 'Изменено частично', `Не удалось обновить ${failures.length} монет.`);
      else showToast(enabled ? 'success' : 'warning', enabled ? 'Монеты поставлены на контроль' : 'Копирование отключено', enabled ? 'Для каждой монеты ожидается следующий новый сигнал.' : 'Новые сигналы не будут скопированы.');
    });
  }

  async function loadCopyArms() {
    try {
      const payload = await api('/copy/arms', { timeout: 7_000 });
      const items = itemsFrom(payload);
      state.copyArms.clear();
      items.forEach((item) => {
        const symbol = normalizeSymbol(firstDefined(item, ['symbol', 'pair']));
        if (!symbol) return;
        state.copyArms.set(symbol, {
          enabled: Boolean(firstDefined(item, ['enabled', 'armed'], true)),
          armed_after: firstDefined(item, ['armed_after', 'armedAt', 'created_at']),
          preview: false
        });
      });
    } catch (_) {
      /* No implicit arming: an unavailable endpoint leaves every coin safely disabled. */
    }
    renderCopyWorkspace();
  }

  function setupInteractiveChart(kind) {
    const canvas = $(kind === 'manual' ? 'manualChart' : 'copyChart');
    const viewportNode = $(kind === 'manual' ? 'manualChartViewport' : 'copyChartViewport');
    if (!canvas || !viewportNode) return;
    const currentViewport = () => (kind === 'manual' ? state.manualViewport : state.copyViewport);
    const wheelGesture = { axis: null, remainder: 0, lastAt: 0 };

    canvas.addEventListener('wheel', (event) => {
      event.preventDefault();
      const deltaModeScale = event.deltaMode === 1
        ? 16
        : event.deltaMode === 2
          ? 240
          : 1;
      const deltaX = Number.isFinite(event.deltaX) ? event.deltaX * deltaModeScale : 0;
      const deltaY = Number.isFinite(event.deltaY) ? event.deltaY * deltaModeScale : 0;
      const horizontalStrength = Math.abs(deltaX);
      const verticalStrength = Math.abs(deltaY);
      const horizontalDominant = horizontalStrength > verticalStrength * 1.2;
      const verticalDominant = verticalStrength > horizontalStrength * 1.2;
      const eventTime = Number.isFinite(event.timeStamp) ? event.timeStamp : Date.now();
      const gestureExpired = eventTime < wheelGesture.lastAt
        || eventTime - wheelGesture.lastAt > 140;
      if (gestureExpired) {
        wheelGesture.axis = null;
        wheelGesture.remainder = 0;
      }
      wheelGesture.lastAt = eventTime;

      if (event.ctrlKey || event.metaKey) {
        wheelGesture.axis = 'zoom';
      } else if (!wheelGesture.axis) {
        if (horizontalDominant && horizontalStrength >= .05) wheelGesture.axis = 'pan';
        else if (verticalDominant && verticalStrength >= .05) wheelGesture.axis = 'zoom';
        else return;
      }

      const primaryDelta = wheelGesture.axis === 'pan'
        ? deltaX
        : verticalStrength >= .05
          ? deltaY
          : deltaX;
      if (Math.abs(primaryDelta) < .05) return;
      wheelGesture.remainder += primaryDelta;
      const threshold = wheelGesture.axis === 'pan' ? 18 : 8;
      const availableSteps = Math.trunc(Math.abs(wheelGesture.remainder) / threshold);
      if (availableSteps < 1) return;
      const steps = Math.min(3, availableSteps);
      const signedSteps = Math.sign(wheelGesture.remainder) * steps;
      wheelGesture.remainder -= signedSteps * threshold;

      if (wheelGesture.axis === 'zoom') {
        zoomChart(kind, signedSteps, Math.min(1, steps / 3));
        return;
      }
      panChart(kind, -signedSteps);
    }, { passive: false });

    canvas.addEventListener('pointerdown', (event) => {
      if (event.button !== 0) return;
      event.preventDefault();
      if (kind === 'manual') clearManualCandleInspector();
      canvas.setPointerCapture?.(event.pointerId);
      const viewport = currentViewport();
      state.chartDrag = {
        kind,
        pointerId: event.pointerId,
        startX: event.clientX,
        startOffset: viewport.offsetFromLatest
      };
      viewportNode.classList.add('is-dragging');
    });

    canvas.addEventListener('pointermove', (event) => {
      const drag = state.chartDrag;
      if (drag?.kind === kind && drag.pointerId === event.pointerId) {
        const viewport = currentViewport();
        const candles = kind === 'manual' ? state.manualCandles : state.copyCandles;
        const rect = canvas.getBoundingClientRect();
        const candleWidth = Math.max(3, (rect.width - 73) / Math.max(20, viewport.visibleCount));
        const maximumOffset = Math.max(0, candles.length - viewport.visibleCount);
        viewport.offsetFromLatest = Math.max(0, Math.min(
          maximumOffset,
          drag.startOffset + Math.round((event.clientX - drag.startX) / candleWidth)
        ));
        viewport.followLive = viewport.offsetFromLatest === 0;
        if (kind === 'manual') redrawManualChart();
        else redrawCopyChart();
        return;
      }
      if (kind !== 'manual') return;
      const rect = canvas.getBoundingClientRect();
      const left = Number(canvas.dataset.plotLeft || 10);
      const right = Number(canvas.dataset.plotRight || rect.width - 63);
      const top = Number(canvas.dataset.plotTop || 13);
      const bottom = Number(canvas.dataset.plotBottom || rect.height - 23);
      const count = Number(canvas.dataset.candleCount || 0);
      const sourceStart = Number(canvas.dataset.candleStart || 0);
      if (!count) return;
      const x = event.clientX - rect.left;
      const y = event.clientY - rect.top;
      if (x < left || x > right || y < top || y > bottom) {
        if (Number.isInteger(state.chartPointerIndex)) {
          scheduleManualCandleInspectorClose();
        }
        return;
      }
      const localIndex = Math.max(0, Math.min(
        count - 1,
        Math.floor(((x - left) / Math.max(1, right - left)) * count)
      ));
      const nextIndex = sourceStart + localIndex;
      scheduleManualCandleInspectorSelection(nextIndex);
    });

    const finishDrag = (event) => {
      const drag = state.chartDrag;
      if (
        drag?.kind !== kind
        || (
          Number.isInteger(event?.pointerId)
          && drag.pointerId !== event.pointerId
        )
      ) return;
      state.chartDrag = null;
      try { canvas.releasePointerCapture?.(event.pointerId); } catch (_) { /* already released */ }
      viewportNode.classList.remove('is-dragging');
    };
    canvas.addEventListener('pointerup', finishDrag);
    canvas.addEventListener('pointercancel', finishDrag);
    canvas.addEventListener('lostpointercapture', finishDrag);
    viewportNode.addEventListener('pointerleave', () => {
      if (state.chartDrag?.kind === kind || kind !== 'manual') return;
      scheduleManualCandleInspectorClose();
    });
    if (kind === 'manual') {
      const inspector = $('manualCandleInspector');
      inspector?.addEventListener('pointerenter', () => {
        state.manualCandleInspectorPointerInside = true;
        cancelManualCandleInspectorTimers();
      });
      inspector?.addEventListener('pointerleave', () => {
        state.manualCandleInspectorPointerInside = false;
        scheduleManualCandleInspectorClose();
      });
      inspector?.addEventListener('focusin', () => {
        cancelManualCandleInspectorTimers();
      });
      inspector?.addEventListener('focusout', (event) => {
        if (inspector.contains(event.relatedTarget)) return;
        scheduleManualCandleInspectorClose();
      });
    }
    viewportNode.addEventListener('keydown', (event) => {
      if (
        kind === 'manual'
        && event.key === 'Escape'
        && Number.isInteger(state.chartPointerIndex)
      ) {
        event.preventDefault();
        clearManualCandleInspector({ redraw: true });
        canvas.focus({ preventScroll: true });
      }
    });
    canvas.addEventListener('keydown', (event) => {
      const inspectWithKeyboard = (direction = 0, focusInfo = false) => {
        if (kind !== 'manual' || state.manualCandles.length < 2) return false;
        const windowed = chartWindow(
          state.manualCandles,
          state.manualViewport
        );
        const latestClassifiable = Math.min(
          windowed.end - 1,
          state.manualCandles.length - 2
        );
        if (latestClassifiable < windowed.start) return false;
        const selected = Number.isInteger(state.chartPointerIndex)
          && state.chartPointerIndex >= windowed.start
          && state.chartPointerIndex <= latestClassifiable
          ? state.chartPointerIndex
          : latestClassifiable;
        const nextIndex = Math.max(
          windowed.start,
          Math.min(latestClassifiable, selected + direction)
        );
        state.chartPointerIndex = nextIndex;
        renderManualCandleInspector(nextIndex);
        redrawManualChart();
        if (focusInfo) {
          window.requestAnimationFrame(
            () => $('manualCandlePatternInfo')?.focus()
          );
        }
        return true;
      };
      if (
        kind === 'manual'
        && event.shiftKey
        && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')
      ) {
        event.preventDefault();
        inspectWithKeyboard(event.key === 'ArrowLeft' ? -1 : 1);
      } else if (
        kind === 'manual'
        && !event.metaKey
        && !event.ctrlKey
        && event.key.toLowerCase() === 'i'
      ) {
        event.preventDefault();
        inspectWithKeyboard(0, true);
      } else if (
        kind === 'manual'
        && event.key === 'Escape'
        && Number.isInteger(state.chartPointerIndex)
      ) {
        event.preventDefault();
        clearManualCandleInspector({ redraw: true });
      } else if (event.key === 'ArrowLeft') {
        event.preventDefault();
        panChart(kind, 5);
      } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        panChart(kind, -5);
      } else if (event.key === 'Home') {
        event.preventDefault();
        followLatestCandle(kind);
      } else if (event.key === '+' || event.key === '=') {
        event.preventDefault();
        zoomChart(kind, -1);
      } else if (event.key === '-' || event.key === '_') {
        event.preventDefault();
        zoomChart(kind, 1);
      }
    });
  }

  function validatedDurableUiPreferences(saved) {
    if (!saved || typeof saved !== 'object' || Array.isArray(saved)) {
      throw new Error('Некорректный ответ хранилища интерфейса');
    }
    const expectedFields = [
      'manual_symbol',
      'manual_market',
      'manual_timeframe',
      'active_indicators',
      'sidebar_collapsed',
      'chart_refresh_ms',
      'saved_manual_leverage',
      'manual_layout'
    ].sort();
    const fields = Object.keys(saved).sort();
    if (
      fields.length !== expectedFields.length
      || fields.some((field, index) => field !== expectedFields[index])
    ) {
      throw new Error('Некорректный набор настроек интерфейса');
    }
    const symbol = normalizeSymbol(saved.manual_symbol);
    if (!/^[A-Z0-9]{5,20}$/.test(symbol) || !symbol.endsWith('USDT')) {
      throw new Error('Некорректная торговая пара в настройках интерфейса');
    }
    if (!['spot', 'futures'].includes(saved.manual_market)) {
      throw new Error('Некорректный рынок в настройках интерфейса');
    }
    if (!['1m', '5m', '15m', '1h', '4h', '1d'].includes(saved.manual_timeframe)) {
      throw new Error('Некорректный таймфрейм в настройках интерфейса');
    }
    const allowedIndicators = new Set(['MA', 'EMA', 'BOLL', 'SAR', 'AVL']);
    if (
      !Array.isArray(saved.active_indicators)
      || saved.active_indicators.some((item) => !allowedIndicators.has(item))
      || new Set(saved.active_indicators).size !== saved.active_indicators.length
    ) {
      throw new Error('Некорректный набор индикаторов в настройках интерфейса');
    }
    if (typeof saved.sidebar_collapsed !== 'boolean') {
      throw new Error('Некорректное состояние боковой панели');
    }
    if (![1000, 2000, 5000].includes(saved.chart_refresh_ms)) {
      throw new Error('Некорректный интервал графика в настройках интерфейса');
    }
    if (
      saved.saved_manual_leverage !== null
      && (
        !Number.isInteger(saved.saved_manual_leverage)
        || saved.saved_manual_leverage < 1
        || saved.saved_manual_leverage > 1_000
      )
    ) {
      throw new Error('Некорректное сохранённое плечо');
    }
    const layout = saved.manual_layout;
    const layoutFields = layout && typeof layout === 'object' && !Array.isArray(layout)
      ? Object.keys(layout).sort()
      : [];
    if (
      layoutFields.length !== 2
      || layoutFields[0] !== 'column_percent'
      || layoutFields[1] !== 'row_percent'
      || !Number.isInteger(layout.column_percent)
      || layout.column_percent < 35
      || layout.column_percent > 75
      || !Number.isInteger(layout.row_percent)
      || layout.row_percent < 50
      || layout.row_percent > 75
    ) {
      throw new Error('Некорректные размеры торгового пространства');
    }
    return {
      manualSymbol: symbol,
      manualMarket: saved.manual_market,
      manualTimeframe: saved.manual_timeframe,
      activeIndicators: new Set(saved.active_indicators),
      sidebarCollapsed: saved.sidebar_collapsed,
      chartRefreshMs: saved.chart_refresh_ms,
      savedManualLeverage: saved.saved_manual_leverage,
      manualLayout: normalizeManualLayout(saved.manual_layout)
    };
  }

  function applyDurableUiPreferences(saved) {
    const preferences = validatedDurableUiPreferences(saved);
    state.manualSymbol = preferences.manualSymbol;
    state.manualMarket = preferences.manualMarket;
    state.manualTimeframe = preferences.manualTimeframe;
    state.activeIndicators = preferences.activeIndicators;
    state.sidebarCollapsed = preferences.sidebarCollapsed;
    state.chartRefreshMs = preferences.chartRefreshMs;
    state.savedManualLeverage = preferences.savedManualLeverage;
    state.manualLayout = preferences.manualLayout;
  }

  async function loadDurableUiPreferences() {
    try {
      const saved = await api('/ui/preferences');
      applyDurableUiPreferences(saved);
      state.uiPreferencesLoaded = true;
      state.uiPreferencesErrorNotified = false;
      return saved;
    } catch (error) {
      state.uiPreferencesLoaded = false;
      state.uiPreferencesErrorNotified = true;
      showToast(
        'error',
        'Настройки интерфейса не загружены',
        `${redact(error?.message || 'Локальное хранилище недоступно.')} Изменения интерфейса не будут записаны, чтобы не затереть сохранённые значения.`
      );
      return null;
    }
  }

  function uiPreferencesPayload() {
    return {
      manual_symbol: state.manualSymbol,
      manual_market: state.manualMarket,
      manual_timeframe: state.manualTimeframe,
      active_indicators: [...state.activeIndicators],
      sidebar_collapsed: state.sidebarCollapsed,
      chart_refresh_ms: state.chartRefreshMs,
      saved_manual_leverage: state.savedManualLeverage,
      manual_layout: persistedManualLayout(state.manualLayout)
    };
  }

  function persistManualUiPreferences() {
    if (!state.uiPreferencesLoaded) {
      if (!state.uiPreferencesErrorNotified) {
        state.uiPreferencesErrorNotified = true;
        showToast(
          'error',
          'Настройки интерфейса не сохранены',
          'Сначала необходимо успешно загрузить сохранённые настройки. Перезапустите терминал после восстановления локального backend.'
        );
      }
      return Promise.resolve(null);
    }
    const payload = uiPreferencesPayload();
    state.uiPreferencesWrite = state.uiPreferencesWrite
      .catch(() => null)
      .then(() => api('/ui/preferences', { method: 'PUT', body: payload }))
      .then((saved) => {
        state.uiPreferencesErrorNotified = false;
        return saved;
      })
      .catch((error) => {
        if (!state.uiPreferencesErrorNotified) {
          state.uiPreferencesErrorNotified = true;
          showToast(
            'error',
            'Настройки интерфейса не сохранены',
            redact(error?.message || 'Не удалось записать настройки приложения.')
          );
        }
        return null;
      });
    return state.uiPreferencesWrite;
  }

  let manualLayoutPositionFrame = null;

  function manualLayoutGeometry() {
    const layout = $('manualLayout');
    if (!layout) return null;
    const rect = layout.getBoundingClientRect();
    const styles = window.getComputedStyle(layout);
    const numericStyle = (name) => finiteNumber(parseFloat(styles[name]), 0);
    return {
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height,
      paddingLeft: numericStyle('paddingLeft'),
      paddingRight: numericStyle('paddingRight'),
      paddingTop: numericStyle('paddingTop'),
      paddingBottom: numericStyle('paddingBottom'),
      columnGap: numericStyle('columnGap'),
      rowGap: numericStyle('rowGap'),
      leftMinimum: 460,
      rightMinimum: 400,
      topMinimum: 540,
      bottomMinimum: 320
    };
  }

  function updateManualLayoutAria() {
    const geometry = manualLayoutGeometry();
    if (!geometry) return;
    const limits = layoutLimits(geometry);
    const effective = effectiveManualLayout(
      state.manualLayout,
      geometry
    );
    const integerBounds = (minimumValue, maximumValue) => {
      let minimum = Math.ceil(minimumValue);
      let maximum = Math.floor(maximumValue);
      if (minimum > maximum) {
        minimum = Math.round((minimumValue + maximumValue) / 2);
        maximum = minimum;
      }
      return { minimum, maximum };
    };
    const column = $('manualColumnResizeHandle');
    const row = $('manualRowResizeHandle');
    if (column) {
      const { minimum, maximum } = integerBounds(
        limits.columnMinimum,
        limits.columnMaximum
      );
      const current = Math.max(
        minimum,
        Math.min(maximum, Math.round(effective.columnPercent))
      );
      column.setAttribute('aria-valuemin', String(minimum));
      column.setAttribute('aria-valuemax', String(maximum));
      column.setAttribute('aria-valuenow', String(current));
      column.setAttribute(
        'aria-valuetext',
        `График и стакан: ${current}%; заявка и позиции: ${100 - current}%`
      );
    }
    if (row) {
      const { minimum, maximum } = integerBounds(
        limits.rowMinimum,
        limits.rowMaximum
      );
      const current = Math.max(
        minimum,
        Math.min(maximum, Math.round(effective.rowPercent))
      );
      row.setAttribute('aria-valuemin', String(minimum));
      row.setAttribute('aria-valuemax', String(maximum));
      row.setAttribute('aria-valuenow', String(current));
      row.setAttribute(
        'aria-valuetext',
        `Верхний ряд: ${current}%; нижний ряд: ${100 - current}%`
      );
    }
  }

  function positionManualResizeHandles() {
    manualLayoutPositionFrame = null;
    const layout = $('manualLayout');
    if (!layout || layout.classList.contains('is-stacked')) return;
    const chart = $('manualChartPanel');
    const ticket = $('manualOrderTicket');
    const book = $('manualOrderBook');
    const positions = $('manualTradingDataPanel');
    const column = $('manualColumnResizeHandle');
    const row = $('manualRowResizeHandle');
    const center = $('manualCenterResizeHandle');
    if (!chart || !ticket || !book || !positions || !column || !row || !center) return;
    const layoutRect = layout.getBoundingClientRect();
    const chartRect = chart.getBoundingClientRect();
    const ticketRect = ticket.getBoundingClientRect();
    const bookRect = book.getBoundingClientRect();
    const positionsRect = positions.getBoundingClientRect();
    const columnX = ((chartRect.right + ticketRect.left) / 2) - layoutRect.left;
    const rowY = ((chartRect.bottom + bookRect.top) / 2) - layoutRect.top;
    const contentTop = Math.min(chartRect.top, ticketRect.top) - layoutRect.top;
    const contentBottom = Math.max(bookRect.bottom, positionsRect.bottom) - layoutRect.top;
    const contentLeft = Math.min(chartRect.left, bookRect.left) - layoutRect.left;
    const contentRight = Math.max(ticketRect.right, positionsRect.right) - layoutRect.left;

    column.style.left = `${columnX}px`;
    column.style.top = `${contentTop}px`;
    column.style.height = `${Math.max(0, contentBottom - contentTop)}px`;
    row.style.left = `${contentLeft}px`;
    row.style.top = `${rowY}px`;
    row.style.width = `${Math.max(0, contentRight - contentLeft)}px`;
    center.style.left = `${columnX}px`;
    center.style.top = `${rowY}px`;
    updateManualLayoutAria();
  }

  function scheduleManualLayoutPosition() {
    if (manualLayoutPositionFrame !== null) return;
    manualLayoutPositionFrame = window.requestAnimationFrame(
      positionManualResizeHandles
    );
  }

  function applyManualLayout(value = state.manualLayout) {
    const layout = $('manualLayout');
    state.manualLayout = normalizeManualLayout(value);
    if (!layout) return;
    const column = state.manualLayout.columnPercent;
    const row = state.manualLayout.rowPercent;
    layout.style.setProperty('--manual-left-track', `${column}fr`);
    layout.style.setProperty('--manual-right-track', `${100 - column}fr`);
    layout.style.setProperty('--manual-top-track', `${row}fr`);
    layout.style.setProperty('--manual-bottom-track', `${100 - row}fr`);
    updateManualLayoutAria();
    scheduleManualLayoutPosition();
  }

  function setupResizableManualWorkspace() {
    const layout = $('manualLayout');
    if (!layout) return;
    const handles = [
      $('manualColumnResizeHandle'),
      $('manualRowResizeHandle'),
      $('manualCenterResizeHandle')
    ].filter(Boolean);
    let resizeSession = null;
    let pendingPointer = null;
    let resizeFrame = null;
    let keyboardPersistTimer = null;
    let keyboardPersistPending = false;

    const isStacked = () => layout.classList.contains('is-stacked');
    const syncLayoutMode = () => {
      const stacked = layout.getBoundingClientRect().width < 900
        || window.matchMedia?.('(max-width: 1060px)')?.matches;
      layout.classList.toggle('is-stacked', Boolean(stacked));
      handles.forEach((handle) => {
        const pointerOnly = handle.dataset.resizeAxis === 'both';
        handle.tabIndex = stacked || pointerOnly ? -1 : 0;
        handle.setAttribute(
          'aria-hidden',
          String(Boolean(stacked || pointerOnly))
        );
      });
      scheduleManualLayoutPosition();
    };
    const clearResizeFrame = () => {
      if (resizeFrame !== null) {
        window.cancelAnimationFrame(resizeFrame);
        resizeFrame = null;
      }
    };
    const applyPendingPointer = () => {
      resizeFrame = null;
      if (!resizeSession || !pendingPointer) return;
      state.manualLayout = ratiosFromPointer(
        state.manualLayout,
        resizeSession.axis,
        pendingPointer,
        resizeSession.geometry
      );
      pendingPointer = null;
      applyManualLayout(state.manualLayout);
    };
    const queuePointer = (event) => {
      pendingPointer = { clientX: event.clientX, clientY: event.clientY };
      if (resizeFrame === null) {
        resizeFrame = window.requestAnimationFrame(applyPendingPointer);
      }
    };
    const bodyResizeClass = (axis) => `is-resizing-${axis}`;
    const finishResize = (event, { persist = true } = {}) => {
      const session = resizeSession;
      if (
        !session
        || (
          Number.isInteger(event?.pointerId)
          && event.pointerId !== session.pointerId
        )
      ) return;
      if (pendingPointer) {
        clearResizeFrame();
        applyPendingPointer();
      }
      resizeSession = null;
      pendingPointer = null;
      document.body.classList.remove(bodyResizeClass(session.axis));
      session.handle.classList.remove('is-active');
      try {
        session.handle.releasePointerCapture?.(session.pointerId);
      } catch (_) {
        /* Pointer capture may already be released by the browser. */
      }
      if (persist) persistManualUiPreferences();
    };
    const clearKeyboardPersistTimer = () => {
      window.clearTimeout(keyboardPersistTimer);
      keyboardPersistTimer = null;
    };
    const flushKeyboardPersist = () => {
      clearKeyboardPersistTimer();
      if (!keyboardPersistPending) return;
      keyboardPersistPending = false;
      persistManualUiPreferences();
    };
    const cancelKeyboardPersist = () => {
      clearKeyboardPersistTimer();
      keyboardPersistPending = false;
    };
    const scheduleKeyboardPersist = () => {
      clearKeyboardPersistTimer();
      keyboardPersistPending = true;
      keyboardPersistTimer = window.setTimeout(
        flushKeyboardPersist,
        180
      );
    };
    const resetAxis = (axis) => {
      cancelKeyboardPersist();
      const next = { ...state.manualLayout };
      if (axis === 'column' || axis === 'both') {
        next.columnPercent = DEFAULT_MANUAL_LAYOUT.columnPercent;
      }
      if (axis === 'row' || axis === 'both') {
        next.rowPercent = DEFAULT_MANUAL_LAYOUT.rowPercent;
      }
      applyManualLayout(next);
      persistManualUiPreferences();
    };
    const handleKeyboard = (event) => {
      if (isStacked()) return;
      const axis = event.currentTarget.dataset.resizeAxis;
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        resetAxis(axis);
        return;
      }
      const geometry = manualLayoutGeometry();
      if (!geometry) return;
      const limits = layoutLimits(geometry);
      const effective = effectiveManualLayout(
        state.manualLayout,
        geometry
      );
      const step = event.shiftKey ? 5 : 1;
      const next = { ...state.manualLayout };
      let handled = false;
      if (
        (axis === 'column' || axis === 'both')
        && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')
      ) {
        next.columnPercent = Math.max(
          limits.columnMinimum,
          Math.min(
            limits.columnMaximum,
            effective.columnPercent
              + (event.key === 'ArrowLeft' ? -step : step)
          )
        );
        handled = true;
      }
      if (
        (axis === 'row' || axis === 'both')
        && (event.key === 'ArrowUp' || event.key === 'ArrowDown')
      ) {
        next.rowPercent = Math.max(
          limits.rowMinimum,
          Math.min(
            limits.rowMaximum,
            effective.rowPercent
              + (event.key === 'ArrowUp' ? -step : step)
          )
        );
        handled = true;
      }
      if (event.key === 'Home') {
        if (axis === 'column') next.columnPercent = limits.columnMinimum;
        else if (axis === 'row') next.rowPercent = limits.rowMinimum;
        else return;
        handled = true;
      }
      if (event.key === 'End') {
        if (axis === 'column') next.columnPercent = limits.columnMaximum;
        else if (axis === 'row') next.rowPercent = limits.rowMaximum;
        else return;
        handled = true;
      }
      if (!handled) return;
      event.preventDefault();
      const nextEffective = effectiveManualLayout(next, geometry);
      const changesColumn = (
        axis === 'column' || axis === 'both'
      ) && Math.abs(
        nextEffective.columnPercent - effective.columnPercent
      ) > 1e-6;
      const changesRow = (
        axis === 'row' || axis === 'both'
      ) && Math.abs(
        nextEffective.rowPercent - effective.rowPercent
      ) > 1e-6;
      if (!changesColumn && !changesRow) return;
      applyManualLayout(next);
      scheduleKeyboardPersist();
    };

    handles.forEach((handle) => {
      handle.addEventListener('pointerdown', (event) => {
        if (isStacked() || event.button !== 0 || resizeSession) return;
        const geometry = manualLayoutGeometry();
        if (!geometry) return;
        flushKeyboardPersist();
        event.preventDefault();
        handle.focus({ preventScroll: true });
        resizeSession = {
          axis: handle.dataset.resizeAxis,
          geometry,
          handle,
          pointerId: event.pointerId
        };
        handle.classList.add('is-active');
        document.body.classList.add(bodyResizeClass(resizeSession.axis));
        handle.setPointerCapture?.(event.pointerId);
      });
      handle.addEventListener('pointermove', (event) => {
        if (!resizeSession || resizeSession.pointerId !== event.pointerId) return;
        queuePointer(event);
      });
      handle.addEventListener('pointerup', finishResize);
      handle.addEventListener('pointercancel', finishResize);
      handle.addEventListener('lostpointercapture', finishResize);
      handle.addEventListener('dblclick', (event) => {
        event.preventDefault();
        resetAxis(handle.dataset.resizeAxis);
      });
      handle.addEventListener('keydown', handleKeyboard);
      handle.addEventListener('keyup', (event) => {
        if (
          [
            'ArrowLeft',
            'ArrowRight',
            'ArrowUp',
            'ArrowDown',
            'Home',
            'End'
          ].includes(event.key)
        ) flushKeyboardPersist();
      });
    });
    window.addEventListener('blur', (event) => {
      finishResize(event);
      flushKeyboardPersist();
    });
    window.addEventListener('pagehide', flushKeyboardPersist);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        finishResize(null);
        flushKeyboardPersist();
      }
    });
    if ('ResizeObserver' in window) {
      const observer = new ResizeObserver(syncLayoutMode);
      observer.observe(layout);
    }
    syncLayoutMode();
    applyManualLayout(state.manualLayout);
  }

  function applyManualUiPreferences() {
    const isSpot = state.manualMarket === 'spot';
    document.querySelectorAll('[data-manual-market]').forEach((button) => {
      const active = button.dataset.manualMarket === state.manualMarket;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-selected', String(active));
    });
    if ($('manualOrderForm')) $('manualOrderForm').hidden = isSpot;
    if ($('spotOrderForm')) $('spotOrderForm').hidden = !isSpot;
    setText('manualMarketDescription', isSpot ? 'Спотовый рынок · без плеча' : 'USDT Perpetual · маржинальная торговля');
    setText('manualInstrumentMeta', isSpot ? 'Спот · BingX' : 'Бессрочный · BingX');
    const meta = terminalSymbolMeta(state.manualSymbol);
    setText('manualSymbolTitle', `${meta.coin} / USDT`);
    setText('ticketSymbol', state.manualSymbol);
    if ($('spotSymbol')) $('spotSymbol').value = state.manualSymbol;
    renderCoinAvatar('manualCoinAvatar', meta);
    document.querySelectorAll('#manualTimeframes [data-timeframe]').forEach((button) => {
      button.classList.toggle('is-active', button.dataset.timeframe === state.manualTimeframe);
    });
    document.querySelectorAll('#indicatorToggles [data-indicator]').forEach((button) => {
      button.setAttribute('aria-pressed', String(state.activeIndicators.has(button.dataset.indicator)));
    });
    syncManualUnitLabels();
  }

  function setupTerminal() {
    state.terminalInitialized = true;
    applyManualUiPreferences();
    renderManualPairList();
    renderCopyCoinSelector();
    renderCopyBrowserTabs();
    syncManualOrderControls();
    syncSpotOrderControls();
    updateManualNotional();

    document.querySelectorAll('[data-manual-market]').forEach((button) => {
      button.addEventListener('click', () => selectManualMarket(button.dataset.manualMarket));
    });
    $('pairSelectorButton')?.addEventListener('click', togglePairSelector);
    $('pairSearchInput')?.addEventListener('input', (event) => renderManualPairList(event.target.value));
    $('manualPairList')?.addEventListener('click', (event) => {
      const row = event.target.closest('[data-manual-symbol]');
      if (row) selectManualSymbol(row.dataset.manualSymbol);
    });
    $('manualTimeframes').addEventListener('click', async (event) => {
      const button = event.target.closest('[data-timeframe]');
      if (!button || button.dataset.timeframe === state.manualTimeframe) return;
      closeMarketSubscription();
      state.manualTimeframe = button.dataset.timeframe;
      const preferencesSaved = persistManualUiPreferences();
      state.manualViewport = { visibleCount: 100, offsetFromLatest: 0, followLive: true };
      clearManualCandleInspector();
      $('manualTimeframes').querySelectorAll('button').forEach((item) => item.classList.toggle('is-active', item === button));
      await loadManualCandles();
      if (state.manualTimeframe === button.dataset.timeframe) restartMarketSubscription();
      await preferencesSaved;
    });
    $('indicatorToggles').addEventListener('click', async (event) => {
      const button = event.target.closest('[data-indicator]');
      if (!button) return;
      const indicator = button.dataset.indicator;
      if (state.activeIndicators.has(indicator)) state.activeIndicators.delete(indicator);
      else state.activeIndicators.add(indicator);
      button.setAttribute('aria-pressed', String(state.activeIndicators.has(indicator)));
      redrawManualChart();
      await persistManualUiPreferences();
    });
    setupInteractiveChart('manual');
    setupInteractiveChart('copy');
    setupResizableManualWorkspace();
    $('manualFollowButton').addEventListener('click', () => followLatestCandle('manual'));
    $('manualResetChartButton').addEventListener('click', () => followLatestCandle('manual', true));
    $('copyFollowButton').addEventListener('click', () => followLatestCandle('copy'));
    $('copyResetChartButton').addEventListener('click', () => followLatestCandle('copy', true));

    document.querySelectorAll('input[name="manualOrderType"], input[name="manualSide"]').forEach((input) => input.addEventListener('change', syncManualOrderControls));
    document.querySelectorAll('input[name="side"]').forEach((input) => input.addEventListener('change', syncSpotOrderControls));
    ['manualMargin', 'manualLeverage', 'manualLimitPrice', 'manualStopLoss', 'manualTakeProfit'].forEach((id) => $(id)?.addEventListener('input', () => {
      if (id === 'manualLeverage') setManualLeverage($(id).value);
      else updateManualNotional();
    }));
    $('manualMarginMode')?.addEventListener('change', updateManualNotional);
    $('manualLeverageRange')?.addEventListener('input', (event) => setManualLeverage(event.target.value, { fromRange: true }));
    $('manualSaveLeverageAllButton')?.addEventListener('click', saveManualLeverageForAll);
    $('manualMarginDecrease')?.addEventListener('click', () => stepInput('manualMargin', -1, 1, { base: 0, minimum: 0 }));
    $('manualMarginIncrease')?.addEventListener('click', () => stepInput('manualMargin', 1, 1, { base: 0, minimum: 0 }));
    $('manualLeverageDecrease')?.addEventListener('click', () => stepInput('manualLeverage', -1, 1, {
      base: 1,
      minimum: 1,
      maximum: manualLeverageMaximum()
    }));
    $('manualLeverageIncrease')?.addEventListener('click', () => stepInput('manualLeverage', 1, 1, {
      base: 0,
      minimum: 1,
      maximum: manualLeverageMaximum()
    }));
    $('manualLimitPriceDecrease')?.addEventListener('click', () => stepPriceInput('manualLimitPrice', -1));
    $('manualLimitPriceIncrease')?.addEventListener('click', () => stepPriceInput('manualLimitPrice', 1));
    $('manualStopLossDecrease')?.addEventListener('click', () => stepPriceInput('manualStopLoss', -1));
    $('manualStopLossIncrease')?.addEventListener('click', () => stepPriceInput('manualStopLoss', 1));
    $('manualTakeProfitDecrease')?.addEventListener('click', () => stepPriceInput('manualTakeProfit', -1));
    $('manualTakeProfitIncrease')?.addEventListener('click', () => stepPriceInput('manualTakeProfit', 1));
    $('manualOrderForm').addEventListener('submit', prepareManualOrder);
    $('manualOrderConfirmForm').addEventListener('submit', submitManualOrder);
    $('protectionForm')?.addEventListener('submit', submitProtection);
    ['protectionStopLoss', 'protectionTakeProfit'].forEach((id) => {
      $(id)?.addEventListener('input', syncProtectionSummary);
    });
    $('protectionStopLossDecrease')?.addEventListener('click', () => stepProtectionInput('protectionStopLoss', -1));
    $('protectionStopLossIncrease')?.addEventListener('click', () => stepProtectionInput('protectionStopLoss', 1));
    $('protectionTakeProfitDecrease')?.addEventListener('click', () => stepProtectionInput('protectionTakeProfit', -1));
    $('protectionTakeProfitIncrease')?.addEventListener('click', () => stepProtectionInput('protectionTakeProfit', 1));
    $('manualPositionsBody')?.addEventListener('click', (event) => openTradeAction(event.target.closest('[data-trade-action]')));
    $('manualOrdersBody')?.addEventListener('click', (event) => openTradeAction(event.target.closest('[data-trade-action]')));
    document.querySelector('.bottom-tabs').addEventListener('click', (event) => {
      const button = event.target.closest('[data-bottom-tab]');
      if (!button) return;
      document.querySelectorAll('[data-bottom-tab]').forEach((item) => {
        const active = item === button;
        item.classList.toggle('is-active', active);
        item.setAttribute('aria-selected', String(active));
      });
      document.querySelectorAll('[data-bottom-panel]').forEach((panel) => {
        const active = panel.dataset.bottomPanel === button.dataset.bottomTab;
        panel.hidden = !active;
        panel.classList.toggle('is-active', active);
      });
    });

    $('copySignalGrid').addEventListener('click', (event) => {
      const copySwitch = event.target.closest('[data-copy-switch]');
      if (copySwitch) {
        event.stopPropagation();
        toggleCopyCoin(copySwitch.dataset.copySwitch, copySwitch);
        return;
      }
      const forceClose = event.target.closest('[data-copy-force-close]');
      if (forceClose) {
        event.stopPropagation();
        openCopyForceClose(forceClose);
        return;
      }
      const flipButton = event.target.closest('[data-copy-card-flip]');
      if (flipButton) {
        const sourceId = String(flipButton.dataset.copyCardFlip || '');
        const symbol = normalizeSymbol(flipButton.dataset.copyCardSymbolSelect || '');
        if (!sourceId || !symbol) return;
        if (state.flippedCopySignals.has(sourceId)) state.flippedCopySignals.delete(sourceId);
        else state.flippedCopySignals.add(sourceId);
        state.activeCopySourceId = sourceId;
        renderCopySignalCards();
        selectCopySignal(sourceId, symbol).catch(() => {});
        return;
      }
      const selectButton = event.target.closest('[data-copy-card-select]');
      if (selectButton) {
        const symbol = normalizeSymbol(selectButton.dataset.copyCardSelect || '');
        if (!symbol) return;
        state.activeCopySourceId = null;
        state.activeCopySymbol = symbol;
        renderCopySignalCards();
        selectCopyTab(symbol).catch(() => {});
      }
    });
    $('copyActivityPanel').addEventListener('click', (event) => {
      const tab = event.target.closest('[data-copy-activity-tab]');
      if (tab) {
        setCopyActivityTab(tab.dataset.copyActivityTab);
        return;
      }
      const forceClose = event.target.closest('[data-copy-force-close]');
      if (forceClose) {
        event.stopPropagation();
        openCopyForceClose(forceClose);
        return;
      }
      const row = event.target.closest('[data-copy-activity-source-id]');
      if (!row) return;
      const sourceId = String(row.dataset.copyActivitySourceId || '');
      const symbol = normalizeSymbol(row.dataset.copyActivitySymbol || '');
      if (!sourceId || !symbol) return;
      const disclosure = row.matches('[data-copy-history-toggle]');
      if (disclosure) {
        if (state.expandedCopyHistorySignals.has(sourceId)) state.expandedCopyHistorySignals.delete(sourceId);
        else state.expandedCopyHistorySignals.add(sourceId);
      }
      selectCopySignal(sourceId, symbol).catch(() => {});
    });
    $('copyActivityTabs').addEventListener('keydown', (event) => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      const tabs = [...$('copyActivityTabs').querySelectorAll('[data-copy-activity-tab]')];
      const current = Math.max(0, tabs.indexOf(event.target.closest('[data-copy-activity-tab]')));
      let next = current;
      if (event.key === 'ArrowLeft') next = (current - 1 + tabs.length) % tabs.length;
      if (event.key === 'ArrowRight') next = (current + 1) % tabs.length;
      if (event.key === 'Home') next = 0;
      if (event.key === 'End') next = tabs.length - 1;
      event.preventDefault();
      setCopyActivityTab(tabs[next].dataset.copyActivityTab, { focus: true });
    });
    $('copySignalPagePrevious').addEventListener('click', () => {
      if (state.copySignalPage <= 0) return;
      state.copySignalPage -= 1;
      renderCopySignalCards();
    });
    $('copySignalPageNext').addEventListener('click', () => {
      const pageCount = Math.max(1, Math.ceil(terminalSymbols().length / COPY_SIGNAL_PAGE_SIZE));
      if (state.copySignalPage >= pageCount - 1) return;
      state.copySignalPage += 1;
      renderCopySignalCards();
    });
    $('selectAllCopyCoins').addEventListener('click', () => setAllCopyCoins(true));
    $('disableAllCopyCoins').addEventListener('click', () => setAllCopyCoins(false));
    $('copyMasterButton').addEventListener('click', handleCopyMasterButton);
    $('copyStopButton').addEventListener('click', () => setAutomation(false));
    $('saveCopySizingButton').addEventListener('click', () => saveCopySizing(false));
    $('applyCopySizingAllButton').addEventListener('click', () => saveCopySizing(true));
    $('copyKillSwitchButton').addEventListener('click', openKillSwitchDialog);
    $('copyForceCloseForm').addEventListener('submit', submitCopyForceClose);

    if ('ResizeObserver' in window) {
      let chartResizeFrame = null;
      const resizeObserver = new ResizeObserver(() => {
        if (chartResizeFrame !== null) return;
        chartResizeFrame = window.requestAnimationFrame(() => {
          chartResizeFrame = null;
          if (state.appScreen === 'manual') redrawManualChart();
          if (state.appScreen === 'copy') redrawCopyChart();
          scheduleManualLayoutPosition();
        });
      });
      resizeObserver.observe($('manualChart').parentElement);
      resizeObserver.observe($('copyChart').parentElement);
    }
    updateViewportUi('manual');
    updateViewportUi('copy');
    restoreSavedManualLeverage();
    applyInstrumentSpecToTicket();
    syncSpotAmountMode();
  }

  function setupNavigation() {
    const shell = $('appShell');
    const sidebarButton = $('sidebarToggle');
    const mobileButton = $('mobileSidebarToggle');
    let collapsed = state.sidebarCollapsed;

    const applyCollapsed = (value, { persist = false } = {}) => {
      collapsed = Boolean(value);
      state.sidebarCollapsed = collapsed;
      shell.classList.toggle('is-sidebar-collapsed', collapsed);
      sidebarButton.setAttribute('aria-expanded', String(!collapsed));
      sidebarButton.setAttribute('aria-label', collapsed ? 'Развернуть боковую панель' : 'Свернуть боковую панель');
      sidebarButton.title = collapsed ? 'Развернуть меню' : 'Свернуть меню';
      const saved = persist ? persistManualUiPreferences() : Promise.resolve(null);
      window.requestAnimationFrame(() => {
        if (state.appScreen === 'manual') redrawManualChart();
        if (state.appScreen === 'copy') redrawCopyChart();
      });
      return saved;
    };
    applyCollapsed(collapsed);
    sidebarButton.addEventListener('click', async () => {
      await applyCollapsed(!collapsed, { persist: true });
    });
    mobileButton.addEventListener('click', () => {
      const open = !shell.classList.contains('is-mobile-sidebar-open');
      setMobileSidebarOpen(open);
    });
    document.querySelectorAll('[data-screen-target]').forEach((button) => {
      button.addEventListener('click', () => switchAppScreen(button.dataset.screenTarget, true));
    });
    document.addEventListener('pointerdown', (event) => {
      if (!event.target.closest('.instrument-selector')) closePairSelector();
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && $('pairSelectorButton')?.getAttribute('aria-expanded') === 'true') {
        closePairSelector();
        $('pairSelectorButton')?.focus();
        return;
      }
      if (event.key === 'Escape' && shell.classList.contains('is-mobile-sidebar-open')) {
        setMobileSidebarOpen(false);
        mobileButton.focus();
      }
    });
    const mobileQuery = window.matchMedia?.('(max-width: 900px)');
    mobileQuery?.addEventListener?.('change', () => setMobileSidebarOpen(false));
    setMobileSidebarOpen(false);
    switchAppScreen('manual');
  }

  function bindEvents() {
    $('refreshAllButton').addEventListener('click', () => refreshAll(true));
    $('refreshSignalsButton').addEventListener('click', (event) => runSectionRefresh(event.currentTarget, [pollSignalSource]));
    $('refreshTradingButton').addEventListener('click', (event) => runSectionRefresh(event.currentTarget, [loadPositions, loadOrders]));
    $('refreshEventsButton').addEventListener('click', (event) => runSectionRefresh(event.currentTarget, [loadEvents]));

    $('credentialsForm').addEventListener('submit', saveExchangeCredentials);
    $('profileIdentityForm')?.addEventListener('submit', saveProfile);
    $('profileAvatarInput')?.addEventListener('change', selectProfileAvatar);
    $('removeProfileAvatarButton')?.addEventListener('click', removeProfileAvatar);
    $('profileFirstName')?.addEventListener('input', () => {
      if (!$('profileAvatarImage') || $('profileAvatarImage').hidden) {
        $('profileAvatarFallback').textContent = profileInitials({
          first_name: $('profileFirstName').value,
          last_name: $('profileLastName').value
        });
      }
    });
    $('profileLastName')?.addEventListener('input', () => {
      if (!$('profileAvatarImage') || $('profileAvatarImage').hidden) {
        $('profileAvatarFallback').textContent = profileInitials({
          first_name: $('profileFirstName').value,
          last_name: $('profileLastName').value
        });
      }
    });
    $('profileAvatarImage')?.addEventListener('error', () => {
      $('profileAvatarImage').hidden = true;
      $('profileAvatarFallback').hidden = false;
    });
    $('validateCredentialsButton').addEventListener('click', validateExchangeCredentials);
    $('deleteCredentialsButton').addEventListener('click', () => openDeleteCredentialsDialog('exchange'));
    $('cryptetCredentialsForm').addEventListener('submit', saveCryptetCredentials);
    $('validateCryptetCredentialsButton').addEventListener('click', validateCryptetCredentials);
    $('deleteCryptetCredentialsButton').addEventListener('click', () => openDeleteCredentialsDialog('cryptet'));
    $('deleteCredentialsForm').addEventListener('submit', confirmDeleteCredentials);

    $('modeSelect').addEventListener('change', (event) => renderMode(event.target.value));
    $('runtimeModeSelect').addEventListener('change', (event) => {
      $('runtimeLivePanel').hidden = event.target.value !== 'live';
      if (event.target.value !== 'live') $('runtimeLiveConfirmation').value = '';
    });
    $('saveRuntimeModeButton').addEventListener('click', saveRuntimeMode);
    $('saveTechnicalButton').addEventListener('click', saveTechnicalSettings);
    $('riskMaxLeverage').addEventListener('input', syncLeverageMaximums);
    $('saveGlobalButton').addEventListener('click', saveGlobalConfig);
    $('savePairsButton').addEventListener('click', savePairsConfig);
    $('saveRiskButton').addEventListener('click', saveRiskConfig);
    $('addPairButton').addEventListener('click', () => {
      addPairRow('', { enabled: true });
      const rows = document.querySelectorAll('.pair-row');
      rows[rows.length - 1]?.querySelector('.pair-symbol')?.focus();
    });

    $('automationToggle')?.addEventListener('change', handleAutomationToggle);
    $('automationLiveForm').addEventListener('submit', confirmLiveAutomation);
    $('killSwitchButton')?.addEventListener('click', openKillSwitchDialog);
    $('killSwitchForm').addEventListener('submit', activateKillSwitch);

    $('spotOrderType').addEventListener('change', updateSpotPriceVisibility);
    document.querySelectorAll('input[name="spotAmountMode"]').forEach((input) => input.addEventListener('change', () => syncSpotAmountMode({ clear: true })));
    $('spotAmountDecrease')?.addEventListener('click', () => stepSpotAmount(-1));
    $('spotAmountIncrease')?.addEventListener('click', () => stepSpotAmount(1));
    $('spotPriceDecrease')?.addEventListener('click', () => stepPriceInput('spotPrice', -1));
    $('spotPriceIncrease')?.addEventListener('click', () => stepPriceInput('spotPrice', 1));
    $('spotSymbol').addEventListener('input', (event) => { event.target.value = normalizeSymbol(event.target.value); });
    $('spotOrderForm').addEventListener('submit', prepareSpotOrder);
    $('spotConfirmForm').addEventListener('submit', submitSpotOrder);
    $('tradeActionForm')?.addEventListener('submit', submitTradeAction);

    document.querySelectorAll('[data-close-dialog]').forEach((button) => {
      button.addEventListener('click', () => closeDialogById(button.dataset.closeDialog));
    });
    document.querySelectorAll('dialog').forEach((dialog) => {
      dialog.addEventListener('cancel', () => {
        if (dialog.id === 'automationLiveDialog' && $('automationToggle')) {
          $('automationToggle').checked = Boolean(state.status?.automation?.enabled);
        }
      });
    });

    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        clearManualCandleInspector();
        closeMarketSubscription();
        stopManualContextPolling();
      } else {
        refreshRealtime();
        updateCopyCountdowns();
        restartMarketSubscription();
        if (state.appScreen === 'manual') startManualContextPolling();
      }
    });
    window.addEventListener('beforeunload', () => {
      closeMarketSubscription();
      stopManualContextPolling();
      window.clearInterval(state.copyCountdownTimer);
    });
  }

  function startPolling() {
    window.clearInterval(state.realtimeTimer);
    window.clearInterval(state.eventsTimer);
    window.clearInterval(state.marketTimer);
    window.clearInterval(state.watchlistTimer);
    state.realtimeTimer = window.setInterval(refreshRealtime, REALTIME_POLL_MS);
    state.eventsTimer = window.setInterval(() => {
      if (!document.hidden) loadEvents().catch(() => {});
    }, EVENTS_POLL_MS);
    state.watchlistTimer = window.setInterval(() => {
      if (!document.hidden) loadWatchlistQuotes().catch(() => {});
    }, WATCHLIST_POLL_MS);
    state.marketSubscriptionsReady = true;
    startCopyCountdowns();
    restartMarketSubscription();
    if (state.appScreen === 'manual') startManualContextPolling();
  }

  async function initialize() {
    await loadDurableUiPreferences();
    renderConfig(DEFAULT_CONFIG);
    renderSignals([]);
    renderPositions([]);
    renderOrders([]);
    renderBalances([]);
    renderAccountSummary(null);
    renderProfile({});
    renderEvents([]);
    renderCredentialBadge(false);
    renderCryptetState();
    setupTerminal();
    bindEvents();
    setupNavigation();
    updateSpotPriceVisibility();
    if ($('chartRefreshInterval')) $('chartRefreshInterval').value = String(state.chartRefreshMs);
    await Promise.allSettled([
      refreshAll(false),
      loadProfile(),
      loadInstrumentSpecs('futures'),
      loadInstrumentSpecs('spot'),
      loadManualCandles(),
      loadCopyArms(),
      loadWatchlistQuotes()
    ]);
    startPolling();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initialize, { once: true });
  else initialize();
})();

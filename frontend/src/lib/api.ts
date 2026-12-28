/**
 * Use an explicitly configured backend for cross-origin local development. In a
 * deployed build, an empty value keeps API and WebSocket traffic same-origin.
 */
function getApiBase(): string {
  const configured = process.env.NEXT_PUBLIC_API_URL?.trim().replace(/\/$/, "");
  if (configured) return configured;

  // Keep the existing local two-process workflow usable without exposing any
  // credential or host-specific deployment setting in the browser bundle.
  if (typeof window !== "undefined" && ["localhost", "127.0.0.1", "::1", "[::1]"].includes(window.location.hostname)) {
    const hostname = window.location.hostname.includes(":")
      ? `[${window.location.hostname.replace(/^\[|\]$/g, "")}]`
      : window.location.hostname;
    return `${window.location.protocol}//${hostname}:8000`;
  }
  return "";
}

function getWebSocketBase(): string {
  const apiBase = getApiBase();
  const base = apiBase || (typeof window !== "undefined" ? window.location.origin : "http://localhost:3000");
  const url = new URL(base);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  return url.origin;
}

function notifyAuthRequired() {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event("trading-agent:auth-required"));
  }
}

function notifyWebSocketUnavailable() {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event("trading-agent:websocket-unavailable"));
  }
}

function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  const prefix = `${encodeURIComponent(name)}=`;
  const value = document.cookie.split("; ").find((entry) => entry.startsWith(prefix));
  return value ? decodeURIComponent(value.slice(prefix.length)) : null;
}

let csrfToken: string | null = null;

function rememberCsrfToken(value: unknown) {
  if (typeof value === "string" && value) csrfToken = value;
}

async function getCsrfToken(apiBase: string): Promise<string | null> {
  const cookieToken = readCookie("trading_agent_csrf");
  if (cookieToken) {
    csrfToken = cookieToken;
    return cookieToken;
  }
  if (csrfToken) return csrfToken;

  // The CSRF cookie belongs to the API origin and is intentionally not
  // readable by a split-origin frontend. The authenticated status response
  // returns the same random token so the browser can still use the secure
  // double-submit check without weakening the cookie boundary.
  try {
    const response = await fetch(`${apiBase}/api/auth/status`, { credentials: "include" });
    if (response.ok) {
      const data = await response.json() as { csrf_token?: unknown };
      rememberCsrfToken(data.csrf_token);
    }
  } catch {
    // The actual write request will surface the connection/auth error.
  }
  return csrfToken;
}

async function fetchAPI<T>(path: string, options?: RequestInit): Promise<T> {
  const apiBase = getApiBase();
  let res: Response;
  try {
    const headers = new Headers(options?.headers);
    if (options?.body !== undefined && options.body !== null) {
      headers.set("Content-Type", "application/json");
    }
    const method = (options?.method || "GET").toUpperCase();
    if (["POST", "PUT", "PATCH", "DELETE"].includes(method) && path !== "/api/auth/login") {
      const token = await getCsrfToken(apiBase);
      if (token) headers.set("X-CSRF-Token", token);
    }
    res = await fetch(`${apiBase}${path}`, {
      ...options,
      credentials: "include",
      headers,
    });
  } catch {
    throw new Error(`Cannot connect to backend at ${apiBase}. Is it running?`);
  }
  if (res.status === 401) {
    notifyAuthRequired();
    throw new Error("Authentication required. Please sign in to continue.");
  }
  if (!res.ok) {
    // Prefer the backend's own explanation (e.g. an invalid ticker or a
    // backtest limit) over a bare status line.
    let detail = "";
    try {
      const body = await res.json() as { detail?: unknown };
      if (typeof body?.detail === "string") detail = body.detail;
    } catch {
      // Non-JSON error body; fall back to the status line.
    }
    throw new Error(detail || `API error: ${res.status} ${res.statusText}`);
  }
  const data = await res.json() as T & { csrf_token?: unknown };
  rememberCsrfToken(data?.csrf_token);
  return data;
}

// Market Data
export const searchStocks = (query: string) => fetchAPI(`/api/market-data/search?q=${encodeURIComponent(query)}`);
export const getQuote = (ticker: string) => fetchAPI(`/api/market-data/quote/${ticker}`);
export const getChartData = (ticker: string, period = "3mo", interval = "1d") =>
  fetchAPI(`/api/market-data/chart/${ticker}?period=${period}&interval=${interval}`);
export const getIndicators = (ticker: string) => fetchAPI(`/api/market-data/indicators/${ticker}`);
export const getFundamentals = (ticker: string) => fetchAPI(`/api/market-data/fundamentals/${ticker}`);
export const getStockNews = (ticker: string) => fetchAPI(`/api/market-data/news/${ticker}`);
export const getMarketStatus = () => fetchAPI(`/api/market-data/market-status`);

// Analysis
export const runAnalysis = (data: {
  ticker: string;
  trade_date: string;
  analysts?: string[];
  max_debate_rounds?: number;
  max_risk_discuss_rounds?: number;
  output_language?: string;
}) => fetchAPI(`/api/analysis/run`, { method: "POST", body: JSON.stringify(data) });
export const getAnalysisResult = (taskId: string) => fetchAPI(`/api/analysis/${taskId}`);
export const getRecentAnalysisTasks = () => fetchAPI(`/api/analysis/tasks/recent`);
export const getAnalysisHistory = (limit = 50) => fetchAPI(`/api/analysis/history/list?limit=${limit}`);
// Omit exit_price to mark the trade as open (no exit yet).
export const updatePnL = (taskId: string, data: { entry_price: number; exit_price?: number; reflect?: boolean }) =>
  fetchAPI(`/api/analysis/${taskId}/pnl`, { method: "PUT", body: JSON.stringify(data) });
export const getMemoryStats = () => fetchAPI(`/api/analysis/memory/stats`);

// Watchlist
export const getMyViews = () => fetchAPI(`/api/my-views`);
export const saveMyView = (data: { symbol: string; direction: string; note: string }) =>
  fetchAPI(`/api/my-views`, { method: "PUT", body: JSON.stringify(data) });
export const deleteMyView = (symbol: string) =>
  fetchAPI(`/api/my-views/${encodeURIComponent(symbol)}`, { method: "DELETE" });

export const getWatchlist = () => fetchAPI(`/api/watchlist`);
export const addToWatchlist = (ticker: string) =>
  fetchAPI(`/api/watchlist`, { method: "POST", body: JSON.stringify({ ticker }) });
export const removeFromWatchlist = (ticker: string) =>
  fetchAPI(`/api/watchlist/${ticker}`, { method: "DELETE" });

// Config
export const getConfig = () => fetchAPI(`/api/config`);

// Application session. Credentials are supplied at runtime by the user and
// are never included in the client build or persisted by the frontend.
export type LoginCredentials = {
  username?: string;
  password?: string;
  secret?: string;
};
export type AuthStatus = { authenticated: boolean; csrf_token?: string | null };
export const login = (credentials: LoginCredentials | string) =>
  fetchAPI(`/api/auth/login`, {
    method: "POST",
    body: JSON.stringify(typeof credentials === "string" ? { secret: credentials } : credentials),
  });
export const logout = () => fetchAPI(`/api/auth/logout`, { method: "POST" });
export const getAuthStatus = () => fetchAPI<AuthStatus>(`/api/auth/status`);

// System pause switch + market calendar + market data layer
export const getPauseState = () => fetchAPI(`/api/system/pause`);
export const setPauseState = (paused: boolean, reason?: string) =>
  fetchAPI(`/api/system/pause`, { method: "POST", body: JSON.stringify({ paused, reason }) });
export const getMarketCalendarStatus = () => fetchAPI(`/api/market-calendar/status`);
export const getMarketDataStatus = () => fetchAPI(`/api/marketdata/status`);
export const getSchedulerStatus = () => fetchAPI(`/api/scheduler/status`);
export const getCashSwingScan = (signalDate?: string) =>
  fetchAPI(`/api/scans/cash-swing${signalDate ? `?signal_date=${encodeURIComponent(signalDate)}` : ""}`);
export const runCashSwingScan = () => fetchAPI(`/api/scans/cash-swing/run`, { method: "POST" });
export const getHourlyScan = (group: "nse" | "mcx") => fetchAPI(`/api/scans/hourly/${group}`);
export const runHourlyScan = (group: "nse" | "mcx") => fetchAPI(`/api/scans/hourly/${group}/run`, { method: "POST" });
export const getJournal = (params: {
  segment?: string; decision?: string; status?: string; limit?: number;
  book?: "live" | "shadow" | "all"; date_from?: string; date_to?: string;
} = {}) => {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") q.set(k, String(v));
  const qs = q.toString();
  return fetchAPI(`/api/journal${qs ? `?${qs}` : ""}`);
};
// "Why no trade" funnel per scan and live book for a date range (2 Dec 2026)
export const getJournalFunnel = (dateFrom: string, dateTo: string) =>
  fetchAPI(`/api/journal/funnel?date_from=${encodeURIComponent(dateFrom)}&date_to=${encodeURIComponent(dateTo)}`);
export const getLearningReport = (segment?: string) =>
  fetchAPI(`/api/journal/learning${segment ? `?segment=${encodeURIComponent(segment)}` : ""}`);
export const trackJournal = () => fetchAPI(`/api/journal/track`, { method: "POST" });
export const markJournalAction = (
  id: number,
  data: { action: "taken" | "skipped" | null; fill_price?: number | null; exit_price?: number | null; note?: string | null },
) => fetchAPI(`/api/journal/${id}/action`, { method: "PUT", body: JSON.stringify(data) });
// 24 Dec 2026: shares / lots you really bought; null = back to the rules' size
export const setJournalQuantity = (id: number, qty: number | null) =>
  fetchAPI(`/api/journal/${id}/quantity`, { method: "PUT", body: JSON.stringify({ qty }) });
export const runAiPanel = () => fetchAPI(`/api/journal/panel/run`, { method: "POST" });
export const listPostmortems = () => fetchAPI(`/api/journal/postmortem`);
export const getPostmortem = (weekStart: string) => fetchAPI(`/api/journal/postmortem/${weekStart}`);
// 23 Dec 2026: trade, option-spread and research journals in one Excel file
export const journalsFileUrl = () => `${getApiBase()}/api/journal/export/file`;
// 10 Dec 2026: the stored weekly post-mortem as an Excel file
export const postmortemFileUrl = (weekStart: string) => `${getApiBase()}/api/journal/postmortem/${weekStart}/file`;
export const runPostmortem = (data: { week_start?: string; with_ai?: boolean }) =>
  fetchAPI(`/api/journal/postmortem/run`, { method: "POST", body: JSON.stringify(data) });

// Rule backtester
export const getRuleSets = () => fetchAPI(`/api/rule-backtests/rule-sets`);
export const listRuleBacktests = (range: { from?: string; to?: string } = {}) => {
  const q = new URLSearchParams({ limit: "500" });
  if (range.from) q.set("date_from", range.from);
  if (range.to) q.set("date_to", range.to);
  return fetchAPI(`/api/rule-backtests?${q.toString()}`);
};
export const getRuleBacktest = (id: number) => fetchAPI(`/api/rule-backtests/${id}`);
export const startRuleBacktest = (data: {
  segment: string;
  rule_set: string;
  start_date: string;
  end_date: string;
  max_symbols?: number;
  daily_only?: boolean;
  split_date?: string;
}) => fetchAPI(`/api/rule-backtests`, { method: "POST", body: JSON.stringify(data) });
export const deleteRuleBacktest = (id: number) => fetchAPI(`/api/rule-backtests/${id}`, { method: "DELETE" });
export const deleteFinishedRuleBacktests = () => fetchAPI(`/api/rule-backtests`, { method: "DELETE" });
export const downloadBacktestHistory = (kind: "standard" | "older_daily" = "standard") =>
  fetchAPI(`/api/rule-backtests/history?kind=${kind}`, { method: "POST" });
export const getHistoryProgress = () => fetchAPI(`/api/rule-backtests/history`);
export const getBacktestBatches = () => fetchAPI(`/api/rule-backtests/batch`);
export const getBacktestBatch = (id: number) => fetchAPI(`/api/rule-backtests/batch/${id}`);
export const startBacktestBatch = (data: { start_date: string; end_date: string; split_date?: string | null; only?: string[] }) =>
  fetchAPI(`/api/rule-backtests/batch`, { method: "POST", body: JSON.stringify(data) });
export const backtestBatchFileUrl = (id: number) => `${getApiBase()}/api/rule-backtests/batch/${id}/file`;

// Option data (end-of-day NSE/BSE files, India VIX, IV/Greeks)
export const getOptionDataStatus = () => fetchAPI(`/api/options/status`);
export const startOptionBackfill = (data: { start_date: string; end_date: string; force?: boolean }) =>
  fetchAPI(`/api/options/backfill`, { method: "POST", body: JSON.stringify(data) });
export const runOptionUpdate = () => fetchAPI(`/api/options/update`, { method: "POST" });
export const uploadOptionFile = (exchange: "NSE" | "BSE", file: Blob) =>
  fetchAPI(`/api/options/upload?exchange=${exchange}`, { method: "POST", body: file });
// Cash universe: F&O + NIFTY 500, ASM/GSM list (26 Nov 2026)
export const getCashUniverse = () => fetchAPI(`/api/marketdata/cash-universe`);
export const refreshNifty500 = () => fetchAPI(`/api/marketdata/nifty500/refresh`, { method: "POST" });
export const uploadNifty500 = (file: Blob) => fetchAPI(`/api/marketdata/nifty500/upload`, { method: "POST", body: file });
export const uploadSurveillance = (file: Blob) =>
  fetchAPI(`/api/marketdata/surveillance/upload`, { method: "POST", body: file });
export const getOptionChain = (symbol: string, date?: string, expiry?: string) => {
  const params = new URLSearchParams({ symbol });
  if (date) params.set("date", date);
  if (expiry) params.set("expiry", expiry);
  return fetchAPI(`/api/options/chain?${params.toString()}`);
};

// Backups (weekly; essentials copy also sent to Telegram)
export const listBackups = () => fetchAPI(`/api/backups`);
export const runBackup = (data: { kind: "essentials" | "full"; to_telegram?: boolean }) =>
  fetchAPI(`/api/backups`, { method: "POST", body: JSON.stringify(data) });
export const backupDownloadUrl = (name: string) => `${getApiBase()}/api/backups/${encodeURIComponent(name)}/download`;

// RSI divergence alerts (information only)

// Chart patterns (trendline bounce / break, triangle breakout; information only)

// Ideas tracker

// Your own futures trades (system-calculated trailing stop)
export type MyTradeInput = {
  symbol: string;
  exchange: "NFO" | "BFO" | "MCX";
  contract?: string;
  direction: "long" | "short";
  lots: number;
  entry_price: number;
  entry_time?: string;
  initial_stop: number;
  target?: number | null;
  interval?: "10minute" | "60minute";
  trail_atr?: number;
  breakeven_at_r?: number;
  note?: string;
};
export const listMyTrades = () => fetchAPI(`/api/my-trades`);
export const getMyTradeContracts = (symbol: string, exchange: "NFO" | "BFO" | "MCX") =>
  fetchAPI(`/api/my-trades/contracts?symbol=${encodeURIComponent(symbol)}&exchange=${exchange}`);
export const addMyTrade = (data: MyTradeInput) => fetchAPI(`/api/my-trades`, { method: "POST", body: JSON.stringify(data) });
export const checkMyTrade = (data: MyTradeInput) => fetchAPI(`/api/my-trades/check`, { method: "POST", body: JSON.stringify(data) });
export const refreshMyTrades = () => fetchAPI(`/api/my-trades/refresh`, { method: "POST" });
export const closeMyTrade = (id: number, exit_price: number) =>
  fetchAPI(`/api/my-trades/${id}/close`, { method: "POST", body: JSON.stringify({ exit_price }) });
export const deleteMyTrade = (id: number) => fetchAPI(`/api/my-trades/${id}`, { method: "DELETE" });
// Cash books and first-half-hour momentum scans
export const getWinnerDipScan = () => fetchAPI(`/api/scans/winner-dip`);
export const runWinnerDipScan = () => fetchAPI(`/api/scans/winner-dip/run`, { method: "POST" });
export const getSectorLeadersScan = () => fetchAPI(`/api/scans/sector-leaders`);
export const runSectorLeadersScan = () => fetchAPI(`/api/scans/sector-leaders/run`, { method: "POST" });
// 24 Dec 2026: ascending / descending triangles in the NIFTY 500 (Today page)
export const getTriangles = () => fetchAPI(`/api/scans/triangles`);
export const runTriangles = () => fetchAPI(`/api/scans/triangles/run`, { method: "POST" });
export const getSectorsStatus = () => fetchAPI(`/api/sectors/status`);
export const refreshSizeLists = () => fetchAPI(`/api/sectors/size-lists/refresh`, { method: "POST" });
export const fetchSectorIndexData = () => fetchAPI(`/api/sectors/fetch-data`, { method: "POST" });
export const getLowvolMomScan = () => fetchAPI(`/api/scans/lowvol-mom`);
export const runLowvolMomScan = () => fetchAPI(`/api/scans/lowvol-mom/run`, { method: "POST" });
export const getFhmScan = (group: "nse" | "mcx") => fetchAPI(`/api/scans/fhm/${group}`);
export const runFhmScan = (group: "nse" | "mcx") => fetchAPI(`/api/scans/fhm/${group}/run`, { method: "POST" });
// Momentum book (weekly relative-strength ranking, stock futures, paper)
export const getMomentum = () => fetchAPI(`/api/momentum/`);
export const getTodayPnl = () => fetchAPI(`/api/pnl/today`);
export const getClosedTrades = (book: "live" | "shadow" | "mine") => fetchAPI(`/api/pnl/trades?book=${book}`);
export const getPerformance = (days?: number) => fetchAPI(`/api/pnl/performance${days ? `?days=${days}` : ""}`);
export const runMomentumRank = () => fetchAPI(`/api/momentum/rank`, { method: "POST" });
export const runMomentumScan = () => fetchAPI(`/api/momentum/scan`, { method: "POST" });
export const setMomentumSide = (side: "long" | "short", enabled: boolean | null) =>
  fetchAPI(`/api/momentum/sides/${side}`, { method: "PUT", body: JSON.stringify({ enabled }) });
export const getMomentumBacktests = () => fetchAPI(`/api/momentum/backtests`);
export const startMomentumBacktest = (data: {
  start_date: string;
  end_date: string;
  sides: ("long" | "short")[];
  daily_only: boolean;
  split_date?: string | null;
}) => fetchAPI(`/api/momentum/backtests`, { method: "POST", body: JSON.stringify(data) });
export const deleteMomentumBacktest = (id: number) => fetchAPI(`/api/momentum/backtests/${id}`, { method: "DELETE" });
// Index option credit spreads (EOD chains, AI-reviewed, paper)
export const getOptionSpreads = (book: "live" | "shadow" | "all" = "live") =>
  fetchAPI(`/api/options/spreads${book === "live" ? "" : `?book=${book}`}`);
// Shadow v2 spreads: 2H/1H regime → confirmation → entry, own book (agreed 4 Dec 2026)
export const getSpreadsV2 = () => fetchAPI(`/api/options/spreads/v2`);
export const runSpreadsV2 = () => fetchAPI(`/api/options/spreads/v2/run`, { method: "POST" });
export const startSpreadsV2Backtest = (data: {
  start_date: string;
  end_date: string;
  split_date?: string | null;
  variants?: string[];
  ablation?: boolean;
  min_credit_ratio_single?: number | null;
  repair_prices?: boolean;
}) => fetchAPI(`/api/options/spreads/v2/backtest`, { method: "POST", body: JSON.stringify(data) });
export const getSpreadsV2Backtest = () => fetchAPI(`/api/options/spreads/v2/backtest`);
export const runOptionSpreads = () => fetchAPI(`/api/options/spreads/run`, { method: "POST" });
export const getSpreadAlignment = () => fetchAPI(`/api/options/spreads/alignment`);
export const getSpreadScans = (day?: string) =>
  fetchAPI(`/api/options/spreads/scans${day ? `?day=${encodeURIComponent(day)}` : ""}`);
export const backtestOptionSpreads = (data: {
  start_date: string;
  end_date: string;
  symbols?: string[] | null;
  strategies?: string[] | null;
  condor_in_unstable?: boolean;
  min_credit_ratio_single?: number | null;
  debit_below_vix?: number | null;
  split_date?: string | null;
}) => fetchAPI(`/api/options/spreads/backtest`, { method: "POST", body: JSON.stringify(data) });

// Intraday spread trigger backtest: 1H pullback settings (asked 27 Nov 2026)
export const startSpreadTriggerBacktest = (data: {
  start_date: string;
  end_date: string;
  split_date?: string | null;
  variants?: { name: string; pullback_touch_atr: number; pullback_bars: number }[];
  preset?: "pullback" | "research" | "trade_count" | "h4_check" | "condor_entry" | "more_trades";
}) => fetchAPI(`/api/options/spreads/trigger-backtest`, { method: "POST", body: JSON.stringify(data) });
export const getSpreadTriggerBacktest = () => fetchAPI(`/api/options/spreads/trigger-backtest`);

// Minimum credit comparison for bull put / bear call spreads (asked 26 Nov 2026)
export const compareSpreadCredit = (data: {
  start_date: string;
  end_date: string;
  ratios?: number[];
  split_date?: string | null;
}) => fetchAPI(`/api/options/spreads/compare-credit`, { method: "POST", body: JSON.stringify(data) });

// Condor / spread wing width comparison (4 Dec 2026)
export const compareSpreadWidths = (data: {
  start_date: string;
  end_date: string;
  split_date?: string | null;
  widths?: Record<string, number[]>;
}) => fetchAPI(`/api/options/spreads/compare-widths`, { method: "POST", body: JSON.stringify(data) });

// Option-spread research: experiments A/B/C (asked 24 Nov 2026)
export const startSpreadResearch = (data: {
  start_date: string;
  end_date: string;
  split_date: string;
  symbols?: string[] | null;
  min_credit_ratio_single?: number | null;
  costs?: boolean;
}) => fetchAPI(`/api/options/spreads/research`, { method: "POST", body: JSON.stringify(data) });
export const getSpreadResearchRuns = () => fetchAPI(`/api/options/spreads/research`);
export const getSpreadResearch = (id: number) => fetchAPI(`/api/options/spreads/research/${id}`);
export const spreadResearchCsvUrl = (id: number, which: "baseline" | "all_strategies") =>
  `${getApiBase()}/api/options/spreads/research/${id}/trades.csv?which=${which}`;

// NIFTY option buying (5-minute, shadow)
export const getOptionPremiums = () => fetchAPI(`/api/options/premiums`);
export const getNiftyOptionsScan = () => fetchAPI(`/api/scans/nifty-options`);
export const runOptionPremiums = () => fetchAPI(`/api/options/premiums/run`, { method: "POST" });

// Kite + Equity Portfolio Analysis
export const getKiteStatus = () => fetchAPI(`/api/kite/status`);
export const saveKiteCredentials = (data: { api_key: string; api_secret: string }) =>
  fetchAPI(`/api/kite/credentials`, { method: "PUT", body: JSON.stringify(data) });
export const getKiteLoginUrl = () => fetchAPI(`/api/kite/login-url`);
export const logoutKite = () => fetchAPI(`/api/kite/logout`, { method: "POST" });
export const getEquityHoldings = () => fetchAPI(`/api/equity-portfolio/holdings`);
export const runEquityPortfolioReview = () =>
  fetchAPI(`/api/equity-portfolio/reviews`, { method: "POST" });
export const getLatestEquityPortfolioReview = () =>
  fetchAPI(`/api/equity-portfolio/reviews/latest`);
export const getEquityPortfolioReviewHistory = (limit = 30) =>
  fetchAPI(`/api/equity-portfolio/reviews?limit=${limit}`);
export const getEquityPortfolioReview = (reviewId: string) =>
  fetchAPI(`/api/equity-portfolio/reviews/${reviewId}`);
export const sendLatestEquityPortfolioReviewTelegram = () =>
  fetchAPI(`/api/equity-portfolio/reviews/latest/send-telegram`, { method: "POST" });
export const sendEquityPortfolioReviewTelegram = (reviewId: string) =>
  fetchAPI(`/api/equity-portfolio/reviews/${reviewId}/send-telegram`, { method: "POST" });
export const getTelegramStatus = () => fetchAPI(`/api/telegram/status`);
export const saveTelegramSettings = (data: { bot_token: string; chat_id: string; enabled?: boolean }) =>
  fetchAPI(`/api/telegram/settings`, { method: "PUT", body: JSON.stringify(data) });
export const deleteTelegramSettings = () => fetchAPI(`/api/telegram/settings`, { method: "DELETE" });
export const sendTelegramTest = (text?: string) =>
  fetchAPI(`/api/telegram/test`, { method: "POST", body: JSON.stringify({ text: text || null }) });

// Positions (local store, synced from Kite on demand)
export const getPositions = () => fetchAPI(`/api/positions`);
export const syncPositions = () => fetchAPI(`/api/positions/sync`, { method: "POST" });
// Live open positions (F&O / intraday / MCX) from Kite positions(); read-only, not stored
export const getKiteOpenPositions = () => fetchAPI(`/api/positions/kite-open`);
export const addPosition = (data: {
  tradingsymbol: string;
  exchange?: string;
  quantity: number;
  average_price: number;
  last_price?: number | null;
  notes?: string | null;
}) => fetchAPI(`/api/positions`, { method: "POST", body: JSON.stringify(data) });
export const updatePosition = (exchange: string, symbol: string, data: {
  quantity?: number;
  average_price?: number;
  last_price?: number | null;
  notes?: string | null;
}) => fetchAPI(`/api/positions/${exchange}/${symbol}`, { method: "PUT", body: JSON.stringify(data) });
export const deletePosition = (exchange: string, symbol: string) =>
  fetchAPI(`/api/positions/${exchange}/${symbol}`, { method: "DELETE" });

// Settings — API Keys & LLM Config
export const getApiKeys = () => fetchAPI(`/api/settings/api-keys`);
export const saveApiKey = (provider: string, key: string) =>
  fetchAPI(`/api/settings/api-keys`, {
    method: "PUT",
    body: JSON.stringify({ provider, key }),
  });
export const deleteApiKey = (provider: string) =>
  fetchAPI(`/api/settings/api-keys/${provider}`, { method: "DELETE" });
export const testApiKey = (provider: string, key?: string) =>
  fetchAPI(`/api/settings/api-keys/test`, {
    method: "POST",
    body: JSON.stringify({ provider, key: key || null }),
  });
export const getLLMSettings = () => fetchAPI(`/api/settings/llm`);
export const saveLLMSettings = (data: { llm_provider?: string; deep_think_llm?: string; quick_think_llm?: string }) =>
  fetchAPI(`/api/settings/llm`, {
    method: "PUT",
    body: JSON.stringify(data),
  });
export const getProviders = () => fetchAPI(`/api/settings/providers`);
export const getOllamaModels = () => fetchAPI(`/api/settings/ollama/models`);

// Learning Insights
export const getLearningInsights = () => fetchAPI(`/api/insights/`);


// Concentration (Sector Exposure Tracker)
export const getConcentrationSummary = () => fetchAPI(`/api/concentration/summary`);
export const getConcentrationAllocation = (totalCapital = 500000) =>
  fetchAPI(`/api/concentration/allocation?total_capital=${totalCapital}`);
export const checkTickerConcentration = (ticker: string, positionValue = 50000, totalCapital = 500000) =>
  fetchAPI(`/api/concentration/check/${ticker}?position_value=${positionValue}&total_capital=${totalCapital}`);
export const getOpenPositions = () => fetchAPI(`/api/concentration/positions`);

// Calendar (Earnings + Economic Events)
export const getCalendarToday = () => fetchAPI(`/api/calendar/today`);
export const getCalendarUpcoming = (days = 7) => fetchAPI(`/api/calendar/upcoming?days=${days}`);
export const getCalendarForTicker = (ticker: string, days = 2) =>
  fetchAPI(`/api/calendar/ticker/${ticker}?days=${days}`);
export const refreshEarningsCalendar = (universe = "nifty100") =>
  fetchAPI(`/api/calendar/refresh-earnings?universe=${universe}`, { method: "POST" });

// FII/DII
export const getFiiDiiToday = (forceRefresh = false) =>
  fetchAPI(`/api/fii-dii/today${forceRefresh ? "?force_refresh=true" : ""}`);
export const getFiiDiiHistory = (days = 10) => fetchAPI(`/api/fii-dii/history?days=${days}`);
export const getFiiDiiBias = () => fetchAPI(`/api/fii-dii/bias`);
export const submitFiiDiiManual = (data: {
  date: string;
  fii_net: number;
  dii_net: number;
  fii_buy?: number;
  fii_sell?: number;
  dii_buy?: number;
  dii_sell?: number;
}) => fetchAPI(`/api/fii-dii/manual`, { method: "POST", body: JSON.stringify(data) });

// News Feed
export const getNewsFeed = (maxPerSource = 10, marketOnly = true) =>
  fetchAPI(`/api/news/?max_per_source=${maxPerSource}&market_only=${marketOnly}`);
export const getTickerNews = (ticker: string, maxItems = 15) => fetchAPI(`/api/news/ticker/${ticker}?max_items=${maxItems}`);
export const getNewsSources = () => fetchAPI(`/api/news/sources`);
export const saveNewsSources = (data: { rss_feeds?: unknown; yf_queries?: string[] }) =>
  fetchAPI(`/api/news/sources`, { method: "PUT", body: JSON.stringify(data) });

// Strategies
export const getSupportResistance = (ticker: string, period = "3mo", nLevels = 3) =>
  fetchAPI(`/api/strategies/support-resistance/${ticker}?period=${period}&n_levels=${nLevels}`);
export const getPivotPoints = (ticker: string) =>
  fetchAPI(`/api/strategies/pivot-points/${ticker}`);
export const getMonthlySeasonality = (ticker: string, years = 5) =>
  fetchAPI(`/api/strategies/cyclical/monthly/${ticker}?years=${years}`);
export const getDayOfWeek = (ticker: string, months = 6) =>
  fetchAPI(`/api/strategies/cyclical/day-of-week/${ticker}?months=${months}`);
export const getSectorRotation = (months = 3) =>
  fetchAPI(`/api/strategies/cyclical/sector-rotation?months=${months}`);
export const backtestSeasonal = (ticker: string, buyMonths: string, sellMonths: string, years = 5) =>
  fetchAPI(`/api/strategies/cyclical/backtest-seasonal?ticker=${ticker}&buy_months=${buyMonths}&sell_months=${sellMonths}&years=${years}`, { method: "POST" });

// Simulation (Paper Trading + Historical Backtest)
export const openPaperTrade = (data: {
  ticker: string;
  source?: string;
  strategy?: string;
  signal?: string;
  score?: number;
  confidence?: string;
  success_probability?: number;
  triggered_signals?: object[];
  notes?: string;
}) => fetchAPI(`/api/simulation/paper-trade`, { method: "POST", body: JSON.stringify(data) });

export const listPaperTrades = (status?: string) =>
  fetchAPI(`/api/simulation/paper-trades${status ? `?status=${status}` : ""}`);

export const refreshPaperTrades = () =>
  fetchAPI(`/api/simulation/paper-trades/refresh`, { method: "POST" });

export const getPaperTradingStats = () => fetchAPI(`/api/simulation/paper-trades/stats`);

export const deletePaperTrade = (tradeId: number) =>
  fetchAPI(`/api/simulation/paper-trades/${tradeId}`, { method: "DELETE" });

export const closePaperTrade = (tradeId: number) =>
  fetchAPI(`/api/simulation/paper-trades/${tradeId}/close`, { method: "PUT" });

export const runRecommenderBacktest = (params: {
  universe?: string;
  start_date?: string;
  end_date?: string;
  interval_days?: number;
}) => {
  const q = new URLSearchParams();
  if (params.universe) q.set("universe", params.universe);
  if (params.start_date) q.set("start_date", params.start_date);
  if (params.end_date) q.set("end_date", params.end_date);
  if (params.interval_days) q.set("interval_days", String(params.interval_days));
  return fetchAPI(`/api/simulation/recommender-backtest?${q.toString()}`, { method: "POST" });
};

export const getRecommenderBacktestResult = (runId: string) =>
  fetchAPI(`/api/simulation/recommender-backtest/${runId}`);

export const listRecommenderBacktests = () =>
  fetchAPI(`/api/simulation/recommender-backtest-history`);

// Recommendations
export const getRecommendations = (universe = "nifty100", minSignals = 2) =>
  fetchAPI(`/api/recommend/?universe=${universe}&min_signals=${minSignals}`);
export const analyzeRecommendation = (ticker: string) =>
  fetchAPI(`/api/recommend/stock/${ticker}`);

// Signal Performance (per-signal win rate + auto-tune)
export const getSignalPerformance = (windowDays = 90) =>
  fetchAPI(`/api/signal-performance/?window_days=${windowDays}`);
export const getActiveSignalWeights = () =>
  fetchAPI(`/api/signal-performance/active-weights`);
export const applySignalWeights = (windowDays = 90, onlyKeys?: string[]) =>
  fetchAPI(`/api/signal-performance/apply`, {
    method: "POST",
    body: JSON.stringify({ window_days: windowDays, only_keys: onlyKeys ?? null }),
  });
export const resetSignalWeights = () =>
  fetchAPI(`/api/signal-performance/reset`, { method: "POST" });

// Tier 4.1: per-regime conditional weights
export const getRegimeWeightSuggestions = (windowDays = 180) =>
  fetchAPI(`/api/signal-performance/regime-suggestions?window_days=${windowDays}`);
export const getActiveRegimeWeights = () =>
  fetchAPI(`/api/signal-performance/regime-active`);
export const applyRegimeWeights = (windowDays = 180, onlyRegimes?: string[]) =>
  fetchAPI(`/api/signal-performance/regime-apply`, {
    method: "POST",
    body: JSON.stringify({ window_days: windowDays, only_regimes: onlyRegimes ?? null }),
  });
export const resetRegimeWeights = () =>
  fetchAPI(`/api/signal-performance/regime-reset`, { method: "POST" });

// Trade Journal header: AI reviews used today + trade limits (backend/journal/panel.py usage_today)
export const getJournalUsage = () => fetchAPI(`/api/journal/usage`);
export const getAiComparison = () => fetchAPI(`/api/journal/ai-comparison`);
export const getAiPicksToday = () => fetchAPI(`/api/journal/ai-today`);

// Market Regime (Bull/Bear/Sideways/High-Vol classifier)
export const getCurrentRegime = () => fetchAPI(`/api/regime/current`);
// Regime the trading engine uses (Kite NIFTY daily, EMA/ADX), backend/signals/regime.py
export const getEngineRegime = () => fetchAPI(`/api/regime/engine`);
export const backfillTradeRegimes = () =>
  fetchAPI(`/api/regime/backfill-trades`, { method: "POST" });
export const getSignalPerformanceByRegime = (windowDays = 180) =>
  fetchAPI(`/api/regime/signal-performance?window_days=${windowDays}`);

// Memory admin (Tier 4.2 — pruning & decay for BM25 agent memory)
export const listMemories = () => fetchAPI(`/api/memory/`);
export const getMemoryEntries = (name: string) => fetchAPI(`/api/memory/${name}/entries`);
export const pruneMemory = (
  name: string,
  args: { max_age_days?: number; min_hits?: number; min_decay?: number; dry_run?: boolean },
) => fetchAPI(`/api/memory/${name}/prune`, { method: "POST", body: JSON.stringify(args) });
export const pruneAllMemories = (
  args: { max_age_days?: number; min_hits?: number; min_decay?: number; dry_run?: boolean },
) => fetchAPI(`/api/memory/prune-all`, { method: "POST", body: JSON.stringify(args) });
export const deleteMemoryEntry = (name: string, index: number) =>
  fetchAPI(`/api/memory/${name}/entry/${index}`, { method: "DELETE" });

// Shadow Trades (counterfactual: every STRONG BUY auto-tracked, regardless of user action)
export const listShadowTrades = (windowDays = 90, onlyRipe = false) =>
  fetchAPI(`/api/shadow-trades/?window_days=${windowDays}&only_ripe=${onlyRipe}`);
export const getShadowComparison = (windowDays = 90) =>
  fetchAPI(`/api/shadow-trades/comparison?window_days=${windowDays}`);
export const refreshShadowTrades = () =>
  fetchAPI(`/api/shadow-trades/refresh`, { method: "POST" });

// Confidence Calibration (Brier score — is the recommender's stated probability honest?)
export const getConfidenceCalibration = (windowDays = 180) =>
  fetchAPI(`/api/confidence-calibration/?window_days=${windowDays}`);


// Performance
export const getPerformanceAll = (universe = "nifty50", lookbackDays = 60) =>
  fetchAPI(`/api/performance/all?universe=${universe}&lookback_days=${lookbackDays}`);
export const getPerformanceGap = (universe = "nifty50", lookbackDays = 60, threshold = 2.0) =>
  fetchAPI(`/api/performance/gap?universe=${universe}&lookback_days=${lookbackDays}&gap_threshold=${threshold}`);
export const getPerformanceVolume = (universe = "nifty50", lookbackDays = 60, multiplier = 2.0) =>
  fetchAPI(`/api/performance/volume?universe=${universe}&lookback_days=${lookbackDays}&volume_multiplier=${multiplier}`);
export const getPerformanceBreakout = (universe = "nifty50", lookbackDays = 60, window = 20) =>
  fetchAPI(`/api/performance/breakout?universe=${universe}&lookback_days=${lookbackDays}&breakout_window=${window}`);
export const getPerformanceSRBounce = (universe = "nifty50", lookbackDays = 90) =>
  fetchAPI(`/api/performance/sr-bounce?universe=${universe}&lookback_days=${lookbackDays}`);

// Scanner
export const startScan = (data: {
  universe?: string;
  strategies?: string[];
  gap_threshold?: number;
  volume_multiplier?: number;
  breakout_lookback?: number;
}) => fetchAPI(`/api/scanner/run`, { method: "POST", body: JSON.stringify(data) });

export const getScanResult = (scanId: string) => fetchAPI(`/api/scanner/${scanId}`);
export const getScannerUniverses = () => fetchAPI(`/api/scanner/universes/list`);

export function connectScannerWS<T = unknown>(scanId: string, onEvent: (event: T) => void): WebSocket {
  const wsBase = getWebSocketBase();
  const ws = new WebSocket(`${wsBase}/api/scanner/ws/${scanId}`);
  ws.onmessage = (event) => {
    try { onEvent(JSON.parse(event.data) as T); } catch {}
  };
  ws.onerror = () => notifyWebSocketUnavailable();
  ws.onclose = (event) => {
    if (event.code === 1008 || event.code === 4401) notifyAuthRequired();
  };
  return ws;
}

// Backtest
export const startBacktest = (data: {
  ticker: string;
  start_date: string;
  end_date: string;
  interval_days?: number;
  initial_capital?: number;
  position_size_pct?: number;
  enable_learning?: boolean;
}) => fetchAPI(`/api/backtest/run`, { method: "POST", body: JSON.stringify(data) });

export const getBacktestResult = (backtestId: string) => fetchAPI(`/api/backtest/${backtestId}`);
export const getBacktestHistory = (limit = 20) => fetchAPI(`/api/backtest/history/list?limit=${limit}`);

// WebSocket
export function connectAnalysisWS<T = unknown>(taskId: string, onEvent: (event: T) => void): WebSocket {
  const wsBase = getWebSocketBase();
  const ws = new WebSocket(`${wsBase}/api/analysis/ws/${taskId}`);
  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data) as T;
      onEvent(data);
    } catch {}
  };
  ws.onerror = () => notifyWebSocketUnavailable();
  ws.onclose = (event) => {
    if (event.code === 1008 || event.code === 4401) notifyAuthRequired();
  };
  return ws;
}

export function connectBacktestWS<T = unknown>(backtestId: string, onEvent: (event: T) => void): WebSocket {
  const wsBase = getWebSocketBase();
  const ws = new WebSocket(`${wsBase}/api/backtest/ws/${backtestId}`);
  ws.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data) as T;
      onEvent(data);
    } catch {}
  };
  ws.onerror = () => notifyWebSocketUnavailable();
  ws.onclose = (event) => {
    if (event.code === 1008 || event.code === 4401) notifyAuthRequired();
  };
  return ws;
}

// Research section (shadow strategies from the research papers, 27 Nov 2026)
export const getResearchOverview = () => fetchAPI(`/api/research/`);
export const getResearchJournal = (strategy?: string, status?: "open" | "closed") => {
  const q = new URLSearchParams({ active_only: "true" });
  if (strategy) q.set("strategy", strategy);
  if (status) q.set("status", status);
  return fetchAPI(`/api/research/journal${q.toString() ? `?${q}` : ""}`);
};
export const getResearchStrategy = (key: string) => fetchAPI(`/api/research/strategy/${key}`);
export const runResearchStrategy = (key: string) => fetchAPI(`/api/research/strategy/${key}/run`, { method: "POST" });
export const getResearchBacktests = (strategy?: string) =>
  fetchAPI(`/api/research/backtests${strategy ? `?strategy=${encodeURIComponent(strategy)}` : ""}`);
export const getResearchBacktest = (id: number, trades = false) =>
  fetchAPI(`/api/research/backtests/${id}${trades ? "?trades=true" : ""}`);
export const startResearchBacktest = (data: {
  strategy: string;
  start_date: string;
  end_date: string;
  split_date?: string | null;
  overrides?: Record<string, unknown>;
  grid?: Record<string, (number | string | boolean)[]>;
  preset?: "improvements" | null;
}) => fetchAPI(`/api/research/backtests`, { method: "POST", body: JSON.stringify(data) });
export const deleteResearchBacktest = (id: number) => fetchAPI(`/api/research/backtests/${id}`, { method: "DELETE" });
export const getResearchHistory = () => fetchAPI(`/api/research/history`);
export const downloadResearchHistory = () => fetchAPI(`/api/research/history`, { method: "POST" });
export const getResearchPostmortems = () => fetchAPI(`/api/research/postmortem`);
export const getResearchPostmortem = (week: string) => fetchAPI(`/api/research/postmortem/${week}`);
export const researchPostmortemFileUrl = (week: string) => `${getApiBase()}/api/research/postmortem/${week}/file`;
export const runResearchPostmortem = (data: { week_start?: string | null; with_ai: boolean }) =>
  fetchAPI(`/api/research/postmortem/run`, { method: "POST", body: JSON.stringify(data) });
export const getTrendDiagnostic = (includeStocks = true) =>
  fetchAPI(`/api/research/lab/trend-diagnostic?include_stocks=${includeStocks}`);
export const getRiskSwitch = (days = 120) => fetchAPI(`/api/research/risk-switch?days=${days}`);
export const runRiskSwitchStudy = (data: { start_date?: string | null; end_date?: string | null }) =>
  fetchAPI(`/api/research/risk-switch/study`, { method: "POST", body: JSON.stringify(data) });
export const getWinModelSources = () => fetchAPI(`/api/research/lab/win-model/sources`);
export const runWinModel = (data: { source: "journal" | "backtest"; run_id?: number | null; min_train?: number }) =>
  fetchAPI(`/api/research/lab/win-model`, { method: "POST", body: JSON.stringify(data) });

// Auto-Tune (17 Dec 2026): baseline → small changes → AI suggestions → checks → shadow → pull request
export const getAutoTune = (group: "live" | "books" = "live") => fetchAPI(`/api/autotune?group=${group}`);
export const startAutoTune = (data: { strategies?: string[]; use_ai: boolean; group?: "live" | "books" }) =>
  fetchAPI(`/api/autotune/run`, { method: "POST", body: JSON.stringify(data) });
export const cancelAutoTune = () => fetchAPI(`/api/autotune/cancel`, { method: "POST" });
export const getAutoTuneRun = (id: number) => fetchAPI(`/api/autotune/runs/${id}`);
export const approveAutoTuneShadow = (run_id: number, strategy: string) =>
  fetchAPI(`/api/autotune/shadow`, { method: "POST", body: JSON.stringify({ run_id, strategy }) });
export const updateAutoTuneShadow = () => fetchAPI(`/api/autotune/shadow/update`, { method: "POST" });
export const stopAutoTuneShadow = (id: number) => fetchAPI(`/api/autotune/challengers/${id}/stop`, { method: "POST" });
export const makeAutoTuneLive = (id: number) => fetchAPI(`/api/autotune/challengers/${id}/make-live`, { method: "POST" });
export const saveAutoTuneToken = (token: string) =>
  fetchAPI(`/api/autotune/github-token`, { method: "POST", body: JSON.stringify({ token }) });

// Strategy from Books (28 Dec 2026)
export const getBooks = () => fetchAPI(`/api/books`);
export const getBookTrades = (strategy?: string) =>
  fetchAPI(`/api/books/journal${strategy ? `?strategy=${encodeURIComponent(strategy)}` : ""}`);
export const getBooksToday = () => fetchAPI(`/api/books/today`);
export const runBooksNow = () => fetchAPI(`/api/books/run`, { method: "POST" });
export const getBookBacktests = () => fetchAPI(`/api/books/backtests`);
export const startBookBacktest = (data: { strategies: string[]; start_date?: string; end_date?: string; split_date?: string }) =>
  fetchAPI(`/api/books/backtests`, { method: "POST", body: JSON.stringify(data) });
export const deleteBookBacktest = (id: number) => fetchAPI(`/api/books/backtests/${id}`, { method: "DELETE" });
export const getBookReviews = () => fetchAPI(`/api/books/reviews`);
export const runBookReview = (week_start?: string) =>
  fetchAPI(`/api/books/reviews/run`, { method: "POST", body: JSON.stringify({ week_start: week_start ?? null }) });
export const downloadOlderPrices = () => fetchAPI(`/api/rule-backtests/history?kind=older_daily`, { method: "POST" });

// Chart learning (21 Dec 2026): screenshots with your trade marks → a rule → its lookalikes
export type ChartMarkFields = {
  symbol?: string | null; timeframe?: "1h" | "4h" | "day" | "week" | null; direction?: "long" | "short" | null;
  entry_date?: string | null; entry_time?: string | null; entry_price?: number | null; stop_price?: number | null;
  tag?: string | null;
};
export const getChartLearningStatus = () => fetchAPI(`/api/chart-learning/status`);
export const getChartMarks = (status?: string) =>
  fetchAPI(`/api/chart-learning/marks${status ? `?status=${status}` : ""}`);
export const uploadChartScreenshot = (file: Blob, tag?: string) =>
  fetchAPI(`/api/chart-learning/marks/upload${tag ? `?tag=${encodeURIComponent(tag)}` : ""}`, { method: "POST", body: file });
export const addChartMark = (fields: ChartMarkFields) =>
  fetchAPI(`/api/chart-learning/marks`, { method: "POST", body: JSON.stringify(fields) });
export const editChartMark = (id: number, fields: ChartMarkFields & { confirm?: boolean }) =>
  fetchAPI(`/api/chart-learning/marks/${id}`, { method: "PUT", body: JSON.stringify(fields) });
export const rereadChartMark = (id: number) => fetchAPI(`/api/chart-learning/marks/${id}/reread`, { method: "POST" });
export const deleteChartMark = (id: number) => fetchAPI(`/api/chart-learning/marks/${id}`, { method: "DELETE" });
export const getChartMarkImage = (id: number) => fetchAPI(`/api/chart-learning/marks/${id}/image`);
export const startChartStudy = (params: { direction: string; timeframe: string; market: string; tag?: string | null }) =>
  fetchAPI(`/api/chart-learning/studies`, { method: "POST", body: JSON.stringify(params) });
export const getChartStudies = () => fetchAPI(`/api/chart-learning/studies`);
export const getChartStudy = (id: number) => fetchAPI(`/api/chart-learning/studies/${id}`);

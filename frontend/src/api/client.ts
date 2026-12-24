import type {
  BarsResponse,
  GistSyncResult,
  HealthStatus,
  LongtermRotationResponse,
  LongtermUniverseCheckResponse,
  MarketPulse,
  OptionTableResponse,
  PortfolioSnapshot,
  StopMonitorConfigUpdatePayload,
  StopMonitorRulePayload,
  StopMonitorSnapshot,
  StrategySignal,
  SwingRadarResponse,
  SwingStrategyId,
  WatchlistResponse,
} from "../types/cockpit";

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

export const cockpitApi = {
  health: () => fetchJson<HealthStatus>("/api/health"),
  connectTws: (host: string, port: number) =>
    fetchJson<HealthStatus>("/api/tws/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ host, port }),
    }),
  disconnectTws: () =>
    fetchJson<HealthStatus>("/api/tws/disconnect", { method: "POST" }),
  watchlist: () => fetchJson<WatchlistResponse>("/api/watchlist"),
  updateWatchlist: (intraday: string[], swing: string[]) =>
    fetchJson<WatchlistResponse>("/api/watchlist", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ intraday, swing }),
    }),
  search: (q: string) =>
    fetchJson<Array<{ symbol: string; exchange: string }>>(
      `/api/search?q=${encodeURIComponent(q)}`,
    ),
  bars: (symbol: string, timeframe: string, swingStrategy: SwingStrategyId = "combo_a") =>
    fetchJson<BarsResponse>(
      `/api/bars?symbol=${encodeURIComponent(symbol)}&timeframe=${encodeURIComponent(timeframe)}&swing_strategy=${encodeURIComponent(swingStrategy)}`,
    ),
  quote: (symbol: string) =>
    fetchJson<{ symbol: string; price: number | null; source: string }>(
      `/api/quote?symbol=${encodeURIComponent(symbol)}`,
    ),
  marketPulse: () => fetchJson<MarketPulse>("/api/market/pulse"),
  optionTable: (symbol: string, expiry = "nearest", budget = 200) =>
    fetchJson<OptionTableResponse>(
      `/api/options/table?symbol=${encodeURIComponent(symbol)}&expiry=${encodeURIComponent(expiry)}&budget=${budget}`,
    ),
  portfolio: () => fetchJson<PortfolioSnapshot>("/api/portfolio"),
  intradayStrategy: (symbol: string, timeframe: string, expiry = "nearest", budget = 200) =>
    fetchJson<StrategySignal>(
      `/api/strategies/intraday?symbol=${encodeURIComponent(symbol)}&timeframe=${encodeURIComponent(timeframe)}&expiry=${encodeURIComponent(expiry)}&budget=${budget}`,
    ),
  swingRadar: (swingStrategy: SwingStrategyId = "combo_a") =>
    fetchJson<SwingRadarResponse>(
      `/api/strategies/swing?swing_strategy=${encodeURIComponent(swingStrategy)}`,
    ),
  longtermRotation: (capitalBase?: number) =>
    fetchJson<LongtermRotationResponse>(
      capitalBase != null && capitalBase >= 1000
        ? `/api/strategies/longterm?capital_base=${encodeURIComponent(capitalBase)}`
        : "/api/strategies/longterm",
    ),
  checkLongtermUniverse: () =>
    fetchJson<LongtermUniverseCheckResponse>("/api/strategies/longterm/check-universe"),
  updateLongtermUniverse: (universe: string[], excludedSymbols: string[]) =>
    fetchJson<LongtermRotationResponse>("/api/strategies/longterm/universe", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        universe,
        excluded_symbols: excludedSymbols,
      }),
    }),
  stopMonitor: () => fetchJson<StopMonitorSnapshot>("/api/stop-monitor"),
  checkStopMonitor: () =>
    fetchJson<StopMonitorSnapshot>("/api/stop-monitor/check", { method: "POST" }),
  updateStopMonitorConfig: (payload: StopMonitorConfigUpdatePayload) =>
    fetchJson<StopMonitorSnapshot>("/api/stop-monitor/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  addStopMonitorRule: (payload: StopMonitorRulePayload) =>
    fetchJson<StopMonitorSnapshot>("/api/stop-monitor/rules", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  deleteStopMonitorRule: (ruleId: string) =>
    fetchJson<StopMonitorSnapshot>(`/api/stop-monitor/rules/${encodeURIComponent(ruleId)}`, {
      method: "DELETE",
    }),
  ackStopMonitor: (ruleId?: string) =>
    fetchJson<StopMonitorSnapshot>(
      ruleId
        ? `/api/stop-monitor/ack?rule_id=${encodeURIComponent(ruleId)}`
        : "/api/stop-monitor/ack",
      { method: "POST" },
    ),
  testStopMonitor: () =>
    fetchJson<{ ok: boolean; channels_sent: string[]; errors: string[] }>(
      "/api/stop-monitor/test",
      { method: "POST" },
    ),
  pushStopMonitorGist: () =>
    fetchJson<GistSyncResult>("/api/stop-monitor/gist/push", { method: "POST" }),
};

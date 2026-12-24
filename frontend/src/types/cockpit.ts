export type DataSourceMode = "longbridge" | "ibkr" | "cache" | "demo";

export interface Bar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface IndicatorPoint {
  time: number;
  value: number;
  session?: string | null;
}

export interface KeyLevel {
  label: string;
  price: number;
  color: string;
  style: "solid" | "dashed" | "dotted";
}

export type RightTabId = "intraday" | "swing" | "portfolio" | "longterm";
export type SwingStrategyId = "pullback" | "combo_a" | "combo_b" | "legacy_pa";
export type SwingSetupTag = "BU" | "BOPB" | "PB20" | "PB50" | "FLAG" | "RSI2";

export interface StrategyMarker {
  time: number;
  label: string;
  color: string;
  position: "belowBar" | "aboveBar";
  shape?: "arrowUp" | "arrowDown" | "circle" | "square";
  trigger_price: number | null;
  stop_price: number | null;
}

export interface StrategyTradeSegment {
  side: "LONG" | "SHORT";
  setup: SwingSetupTag;
  status: "WIN" | "LOSS" | "BE" | "OPEN";
  entry_time: number;
  entry_price: number;
  exit_time: number;
  exit_price: number;
  initial_stop: number;
  r_multiple: number;
  stop_points: IndicatorPoint[];
}

export interface BarsResponse {
  symbol: string;
  timeframe: string;
  source: DataSourceMode;
  last_price: number | null;
  change_pct: number | null;
  bars: Bar[];
  vwap: IndicatorPoint[];
  ema9: IndicatorPoint[];
  ema20: IndicatorPoint[];
  ema21: IndicatorPoint[];
  sma50: IndicatorPoint[];
  sma200: IndicatorPoint[];
  key_levels: KeyLevel[];
  strategy_markers: StrategyMarker[];
  strategy_trades?: StrategyTradeSegment[];
}

export interface OptionWallSummary {
  expiry: string;
  dte: number;
  spot: number;
  call_wall: number | null;
  put_wall: number | null;
  max_pain: number | null;
  net_gex: number | null;
  gamma_regime: "POSITIVE" | "NEGATIVE" | "NEUTRAL";
  atm_iv: number | null;
  call_wall_dist_pct: number | null;
  put_wall_dist_pct: number | null;
}

export interface OptionContractRow {
  symbol: string;
  expiry: string;
  strike: number;
  right: "C" | "P";
  bid: number | null;
  ask: number | null;
  mid: number | null;
  last: number | null;
  spread_pct: number | null;
  volume: number;
  open_interest: number;
  iv: number | null;
  delta: number | null;
  gamma: number | null;
  theta: number | null;
  gex_contribution: number;
  suggested_qty: number;
  liquidity_grade: "A" | "B" | "C";
}

export interface OptionTableResponse {
  symbol: string;
  source: DataSourceMode;
  available_expiries: string[];
  selected_expiry: string;
  summary: OptionWallSummary;
  contracts: OptionContractRow[];
}

export type StopCoverageStatus = "FULL" | "PARTIAL" | "NONE" | "UNKNOWN";
export type QuoteQualityStatus = "LIVE" | "STALE" | "DELAYED" | "DUPLICATE" | "UNAVAILABLE";

export interface PositionItem {
  account: string;
  symbol: string;
  sec_type: string;
  con_id?: number | null;
  quantity: number;
  avg_cost: number;
  market_price: number | null;
  market_value: number | null;
  unrealized_pnl: number | null;
  unrealized_pnl_pct: number | null;
  stop_price: number | null;
  has_stop_order: boolean;
  stop_order_type?: string | null;
  stop_coverage_status?: StopCoverageStatus;
  stop_covered_qty?: number;
  extended_hours_protected?: boolean;
  stop_coverage_note?: string | null;
  risk_alert: string | null;
  expiry: string | null;
  strike: number | null;
  right: string | null;
}

export interface OpenOrderItem {
  order_id: number;
  account?: string;
  symbol: string;
  sec_type: string;
  con_id?: number | null;
  action: string;
  order_type: string;
  total_quantity: number;
  remaining_quantity?: number | null;
  lmt_price: number | null;
  aux_price: number | null;
  trail_stop_price?: number | null;
  trailing_percent?: number | null;
  outside_rth?: boolean;
  tif: string;
  status: string;
  expiry?: string | null;
  strike?: number | null;
  right?: string | null;
}

export interface PortfolioSnapshot {
  source: DataSourceMode;
  account_id: string | null;
  net_liquidation: number | null;
  total_cash: number | null;
  buying_power: number | null;
  unrealized_pnl: number | null;
  positions: PositionItem[];
  open_orders: OpenOrderItem[];
  missing_stop_count: number;
}

export interface PreBreakoutAlert {
  right: "C" | "P";
  trigger_name: string;
  trigger_price: number;
  status_tag: string;
  distance_atr: number;
  contract_hint: string;
  stop_price: number;
  near_wall: boolean;
}

export interface StrategySignal {
  strategy_id: string;
  strategy_name: string;
  bias: "BULLISH" | "BEARISH" | "NEUTRAL" | "CAUTION";
  grade: "A" | "B" | "C";
  headline: string;
  near_wall: boolean;
  stop_price: number | null;
  atr_5m: number | null;
  execution_tags: string[];
  pre_alerts: PreBreakoutAlert[];
  metrics: Record<string, string | number | null>;
  action_notes: string[];
  candidate_contracts: OptionContractRow[];
  chart_levels: KeyLevel[];
}

export interface MarketPulse {
  source: DataSourceMode;
  qqq_price: number;
  qqq_change_pct: number;
  regime_label: string;
  regime_score: number;
  vwap_dist_pct: number;
  vix: number | null;
  mag7_up: number;
  mag7_total: number;
  leader_symbol: string;
  leader_change_pct: number;
}

export type LongtermRegimeMode =
  | "BULL_RIGHT"
  | "WATCH_BREAK"
  | "WATCH_RECLAIM"
  | "DEFENSE_SGOV"
  | "GOLD_PIT";

export interface LongtermRankItem {
  rank: number;
  symbol: string;
  price: number;
  return_120d_pct: number;
  volatility_60d_pct: number;
  above_sma50: boolean;
  above_sma200: boolean;
  drawdown_52w_pct: number;
  selected: boolean;
  excluded: boolean;
  status_tag: string;
  is_pit_candidate: boolean;
  pit_weight_pct: number;
  pit_target_usd: number;
  pit_shares: number;
  target_weight_pct: number;
  preview_weight_pct: number;
  target_usd: number;
  current_usd: number;
  delta_usd: number;
  current_shares: number;
  target_shares: number;
  delta_shares: number;
  action_label: string;
}

export interface LongtermRotationResponse {
  source: DataSourceMode;
  qqq_price: number;
  qqq_sma200: number;
  qqq_above_sma200: boolean;
  qqq_dist_sma200_pct: number;
  qqq_drawdown_52w_pct: number;
  qqq_high_52w: number;
  retreat_price: number;
  reclaim_price: number;
  gold_pit_price: number;
  consecutive_below_retreat: number;
  consecutive_above_sma200: number;
  regime_mode: LongtermRegimeMode;
  regime_label: string;
  regime_advice: string;
  capital_base_usd: number;
  sgov_current_usd: number;
  sgov_target_usd: number;
  sgov_target_weight_pct: number;
  universe: string[];
  excluded_symbols: string[];
  universe_updated_at: string | null;
  next_rebalance_date: string;
  days_to_rebalance: number;
  rebalance_due: boolean;
  items: LongtermRankItem[];
}

export interface LongtermUniverseCheckResponse {
  source: string;
  fetched_at: string;
  current_universe: string[];
  suggested_universe: string[];
  added: string[];
  removed: string[];
  note: string;
}

export interface SwingRadarItem {
  symbol: string;
  price: number;
  stage2_ok: boolean;
  always_in: string;
  adr_pct: number;
  ema20: number | null;
  side: "LONG" | "SHORT" | null;
  setup: SwingSetupTag | null;
  action_hint: string;
  trigger_price: number | null;
  stop_price: number | null;
  breakeven_15r: number | null;
  stop_pct: number | null;
}

export interface SwingRadarResponse {
  source: DataSourceMode;
  strategy_id?: SwingStrategyId;
  strategy_name: string;
  spy_bear_ok?: boolean;
  items: SwingRadarItem[];
}

export interface WatchlistResponse {
  intraday: string[];
  swing: string[];
  longterm: string[];
  positions: string[];
}

export interface HealthStatus {
  ok: boolean;
  tws_connected: boolean;
  tws_host: string;
  tws_port: number;
  read_only_enforced: boolean;
  mode: "LIVE_TWS" | "DEMO_OFFLINE";
  message: string;
}

export interface ChartOverlays {
  vwap: boolean;
  ema20: boolean;
  ema: boolean;
  sma: boolean;
  keyLevels: boolean;
  strategyMarkers: boolean;
  positionLines: boolean;
  optionWallLines: boolean;
}

export type MarketSessionKind = "RTH" | "PRE" | "POST" | "OVERNIGHT" | "CLOSED";
export type StopRuleMode = "TRAILING_PCT" | "TRAILING_AMT" | "FIXED";

export interface StopMonitorRulePayload {
  symbol: string;
  side: "LONG" | "SHORT";
  mode: StopRuleMode;
  trail_value?: number | null;
  fixed_stop_price?: number | null;
  high_water_mark?: number | null;
  confirm_ticks?: number;
  cooldown_sec?: number;
  enabled?: boolean;
  note?: string;
}

export interface StopMonitorItem {
  id: string;
  source: "ib_auto" | "manual";
  symbol: string;
  side: "LONG" | "SHORT";
  mode: StopRuleMode;
  quantity: number | null;
  trail_value: number | null;
  current_price: number | null;
  session: MarketSessionKind;
  high_water_mark: number | null;
  stop_price: number | null;
  distance_pct: number | null;
  ib_order_type: string | null;
  ib_outside_rth: boolean;
  ib_protected_now: boolean;
  coverage_status?: StopCoverageStatus;
  covered_quantity?: number | null;
  quote_status?: QuoteQualityStatus;
  quote_source?: DataSourceMode | null;
  quote_ts?: number | null;
  breach_count: number;
  confirm_ticks: number;
  cooldown_sec: number;
  triggered: boolean;
  triggered_at: string | null;
  acknowledged: boolean;
  enabled: boolean;
  note: string;
}

export interface StopMonitorAlertEvent {
  event_id: string;
  rule_id: string;
  symbol: string;
  side: "LONG" | "SHORT";
  session: MarketSessionKind;
  price: number;
  stop_price: number;
  suggested_limit: number;
  message: string;
  triggered_at: string;
  ib_protected_now?: boolean;
  coverage_status?: StopCoverageStatus;
  channels_sent: string[];
  acknowledged: boolean;
}

export interface StopMonitorConfig {
  enabled: boolean;
  poll_interval_sec: number;
  alert_24h: boolean;
  default_confirm_ticks: number;
  default_cooldown_sec: number;
  bark_enabled: boolean;
  bark_url_configured: boolean;
  bark_url_masked: string;
  bark_sound: string;
  bark_level: "active" | "timeSensitive" | "critical";
  desktop_enabled: boolean;
  gist_configured: boolean;
  gist_id: string;
  gist_token_masked: string;
  gist_last_sync_at: string | null;
}

export interface StopMonitorConfigUpdatePayload {
  enabled?: boolean;
  poll_interval_sec?: number;
  alert_24h?: boolean;
  default_confirm_ticks?: number;
  default_cooldown_sec?: number;
  bark_enabled?: boolean;
  bark_url?: string;
  bark_sound?: string;
  bark_level?: "active" | "timeSensitive" | "critical";
  desktop_enabled?: boolean;
  gist_token?: string;
  gist_id?: string;
}

export interface GistSyncResult {
  ok: boolean;
  gist_id: string;
  synced_count: number;
  updated_at: string | null;
  message: string;
}

export interface StopMonitorSnapshot {
  running: boolean;
  session_now: MarketSessionKind;
  last_check_at: string | null;
  quote_source: DataSourceMode;
  config: StopMonitorConfig;
  active_alerts: StopMonitorAlertEvent[];
  items: StopMonitorItem[];
  recent_events: StopMonitorAlertEvent[];
}

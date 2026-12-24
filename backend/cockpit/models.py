"""前后端契约 Pydantic 数据模型。"""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


DataSourceMode = Literal["longbridge", "ibkr", "cache", "demo"]
StopCoverageStatus = Literal["FULL", "PARTIAL", "NONE", "UNKNOWN"]
QuoteQualityStatus = Literal["LIVE", "STALE", "DELAYED", "DUPLICATE", "UNAVAILABLE"]
SwingStrategyId = Literal["pullback", "combo_a", "combo_b", "legacy_pa"]
SwingSetupTag = Literal["BU", "BOPB", "PB20", "PB50", "FLAG", "RSI2"]


class Bar(BaseModel):
    time: int  # Unix epoch seconds
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class IndicatorPoint(BaseModel):
    time: int
    value: float
    session: str | None = None


class KeyLevel(BaseModel):
    label: str
    price: float
    color: str
    style: Literal["solid", "dashed", "dotted"] = "dashed"


class StrategyMarker(BaseModel):
    time: int
    label: str
    color: str
    position: Literal["belowBar", "aboveBar"] = "belowBar"
    shape: Literal["arrowUp", "arrowDown", "circle", "square"] = "arrowUp"
    trigger_price: float | None = None
    stop_price: float | None = None


class StrategyTradeSegment(BaseModel):
    side: Literal["LONG", "SHORT"]
    setup: SwingSetupTag
    status: Literal["WIN", "LOSS", "BE", "OPEN"]
    entry_time: int
    entry_price: float
    exit_time: int
    exit_price: float
    initial_stop: float
    r_multiple: float
    stop_points: list[IndicatorPoint] = Field(default_factory=list)


class BarsResponse(BaseModel):
    symbol: str
    timeframe: str
    source: DataSourceMode
    last_price: float | None = None
    change_pct: float | None = None
    bars: list[Bar] = Field(default_factory=list)
    vwap: list[IndicatorPoint] = Field(default_factory=list)
    ema9: list[IndicatorPoint] = Field(default_factory=list)
    ema20: list[IndicatorPoint] = Field(default_factory=list)
    ema21: list[IndicatorPoint] = Field(default_factory=list)
    sma50: list[IndicatorPoint] = Field(default_factory=list)
    sma200: list[IndicatorPoint] = Field(default_factory=list)
    key_levels: list[KeyLevel] = Field(default_factory=list)
    strategy_markers: list[StrategyMarker] = Field(default_factory=list)
    strategy_trades: list[StrategyTradeSegment] = Field(default_factory=list)


class OptionWallSummary(BaseModel):
    expiry: str
    dte: int
    spot: float
    call_wall: float | None = None
    put_wall: float | None = None
    max_pain: float | None = None
    net_gex: float | None = None
    gamma_regime: Literal["POSITIVE", "NEGATIVE", "NEUTRAL"] = "NEUTRAL"
    atm_iv: float | None = None
    call_wall_dist_pct: float | None = None
    put_wall_dist_pct: float | None = None


class OptionContractRow(BaseModel):
    symbol: str
    expiry: str
    strike: float
    right: Literal["C", "P"]
    bid: float | None = None
    ask: float | None = None
    mid: float | None = None
    last: float | None = None
    spread_pct: float | None = None
    volume: int = 0
    open_interest: int = 0
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    gex_contribution: float = 0.0
    suggested_qty: int = 0
    liquidity_grade: Literal["A", "B", "C"] = "C"


class OptionTableResponse(BaseModel):
    symbol: str
    source: DataSourceMode
    available_expiries: list[str] = Field(default_factory=list)
    selected_expiry: str
    summary: OptionWallSummary
    contracts: list[OptionContractRow] = Field(default_factory=list)


class PositionItem(BaseModel):
    account: str
    symbol: str
    sec_type: str
    con_id: int | None = None
    quantity: float
    avg_cost: float
    market_price: float | None = None
    market_value: float | None = None
    unrealized_pnl: float | None = None
    unrealized_pnl_pct: float | None = None
    stop_price: float | None = None
    has_stop_order: bool = False
    stop_order_type: str | None = None
    stop_coverage_status: StopCoverageStatus = "NONE"
    stop_covered_qty: float = 0.0
    extended_hours_protected: bool = False
    stop_coverage_note: str | None = None
    risk_alert: str | None = None
    expiry: str | None = None
    strike: float | None = None
    right: str | None = None


class OpenOrderItem(BaseModel):
    order_id: int
    account: str = ""
    symbol: str
    sec_type: str
    con_id: int | None = None
    action: str
    order_type: str
    total_quantity: float
    remaining_quantity: float | None = None
    lmt_price: float | None = None
    aux_price: float | None = None
    trail_stop_price: float | None = None
    trailing_percent: float | None = None
    outside_rth: bool = False
    tif: str = ""
    status: str = ""
    expiry: str | None = None
    strike: float | None = None
    right: str | None = None


class PortfolioSnapshot(BaseModel):
    source: DataSourceMode
    account_id: str | None = None
    net_liquidation: float | None = None
    total_cash: float | None = None
    buying_power: float | None = None
    unrealized_pnl: float | None = None
    positions: list[PositionItem] = Field(default_factory=list)
    open_orders: list[OpenOrderItem] = Field(default_factory=list)
    missing_stop_count: int = 0


class StrategySignal(BaseModel):
    strategy_id: str
    strategy_name: str
    bias: Literal["BULLISH", "BEARISH", "NEUTRAL", "CAUTION"]
    grade: Literal["A", "B", "C"] = "B"
    headline: str
    near_wall: bool = False
    stop_price: float | None = None
    atr_5m: float | None = None
    execution_tags: list[str] = Field(default_factory=list)
    pre_alerts: list["PreBreakoutAlert"] = Field(default_factory=list)
    metrics: dict[str, str | float | int | None] = Field(default_factory=dict)
    action_notes: list[str] = Field(default_factory=list)
    candidate_contracts: list[OptionContractRow] = Field(default_factory=list)
    chart_levels: list[KeyLevel] = Field(default_factory=list)


class PreBreakoutAlert(BaseModel):
    right: Literal["C", "P"]
    trigger_name: str
    trigger_price: float
    status_tag: str
    distance_atr: float
    contract_hint: str
    stop_price: float
    near_wall: bool = False


class MarketPulse(BaseModel):
    source: DataSourceMode
    qqq_price: float
    qqq_change_pct: float
    regime_label: str
    regime_score: int
    vwap_dist_pct: float
    vix: float | None = None
    mag7_up: int
    mag7_total: int = 7
    leader_symbol: str
    leader_change_pct: float


class LongtermRankItem(BaseModel):
    rank: int
    symbol: str
    price: float
    return_120d_pct: float
    volatility_60d_pct: float
    above_sma50: bool
    above_sma200: bool
    drawdown_52w_pct: float
    selected: bool
    excluded: bool = False
    status_tag: str = "观察"
    is_pit_candidate: bool = False
    pit_weight_pct: float = 0.0
    pit_target_usd: float = 0.0
    pit_shares: int = 0
    target_weight_pct: float
    preview_weight_pct: float = 0.0
    target_usd: float
    current_usd: float
    delta_usd: float
    current_shares: float = 0.0
    target_shares: int = 0
    delta_shares: int = 0
    action_label: str = "观望"


class LongtermRotationResponse(BaseModel):
    source: DataSourceMode
    qqq_price: float
    qqq_sma200: float
    qqq_above_sma200: bool
    qqq_dist_sma200_pct: float
    qqq_drawdown_52w_pct: float
    qqq_high_52w: float = 0.0
    retreat_price: float = 0.0
    reclaim_price: float = 0.0
    gold_pit_price: float = 0.0
    consecutive_below_retreat: int = 0
    consecutive_above_sma200: int = 0
    regime_mode: Literal[
        "BULL_RIGHT", "WATCH_BREAK", "WATCH_RECLAIM", "DEFENSE_SGOV", "GOLD_PIT"
    ] = "BULL_RIGHT"
    regime_label: str = "牛市右侧 (1B+2B)"
    regime_advice: str
    capital_base_usd: float
    sgov_current_usd: float = 0.0
    sgov_target_usd: float = 0.0
    sgov_target_weight_pct: float = 0.0
    universe: list[str] = Field(default_factory=list)
    excluded_symbols: list[str] = Field(default_factory=list)
    universe_updated_at: str | None = None
    next_rebalance_date: str = ""
    days_to_rebalance: int = 0
    rebalance_due: bool = False
    items: list[LongtermRankItem] = Field(default_factory=list)


class LongtermUniverseUpdatePayload(BaseModel):
    universe: list[str]
    excluded_symbols: list[str] = Field(default_factory=list)


class LongtermUniverseCheckResponse(BaseModel):
    source: str
    fetched_at: str
    current_universe: list[str] = Field(default_factory=list)
    suggested_universe: list[str] = Field(default_factory=list)
    added: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    note: str = ""


class SwingRadarItem(BaseModel):
    symbol: str
    price: float
    stage2_ok: bool
    always_in: str
    adr_pct: float
    ema20: float | None = None
    side: Literal["LONG", "SHORT"] | None = None
    setup: SwingSetupTag | None = None
    action_hint: str
    trigger_price: float | None = None
    stop_price: float | None = None
    breakeven_15r: float | None = None
    stop_pct: float | None = None


class SwingRadarResponse(BaseModel):
    source: DataSourceMode
    strategy_id: SwingStrategyId = "combo_a"
    strategy_name: str
    spy_bear_ok: bool = False
    items: list[SwingRadarItem] = Field(default_factory=list)


class WatchlistResponse(BaseModel):
    intraday: list[str]
    swing: list[str]
    longterm: list[str]
    positions: list[str]


class WatchlistUpdatePayload(BaseModel):
    intraday: list[str]
    swing: list[str]


class HealthStatus(BaseModel):
    ok: bool = True
    tws_connected: bool = False
    tws_host: str
    tws_port: int
    read_only_enforced: bool = True
    mode: Literal["LIVE_TWS", "DEMO_OFFLINE"]
    message: str = ""


MarketSessionKind = Literal["RTH", "PRE", "POST", "OVERNIGHT", "CLOSED"]
StopRuleMode = Literal["TRAILING_PCT", "TRAILING_AMT", "FIXED"]


class StopMonitorRulePayload(BaseModel):
    symbol: str
    side: Literal["LONG", "SHORT"] = "LONG"
    mode: StopRuleMode = "TRAILING_PCT"
    trail_value: float | None = None  # 百分比(如 5.0 表示 5%) 或 金额(如 3.5 表示 $3.5)
    fixed_stop_price: float | None = None
    high_water_mark: float | None = None  # 多单追踪最高价 / 空单追踪最低价
    confirm_ticks: int = 2
    cooldown_sec: int = 300
    enabled: bool = True
    note: str = ""


class StopMonitorItem(BaseModel):
    id: str
    source: Literal["ib_auto", "manual"]
    symbol: str
    side: Literal["LONG", "SHORT"] = "LONG"
    mode: StopRuleMode = "TRAILING_PCT"
    quantity: float | None = None
    trail_value: float | None = None
    current_price: float | None = None
    session: MarketSessionKind = "RTH"
    high_water_mark: float | None = None
    stop_price: float | None = None
    distance_pct: float | None = None
    ib_order_type: str | None = None
    ib_outside_rth: bool = False
    ib_protected_now: bool = False
    coverage_status: StopCoverageStatus = "NONE"
    covered_quantity: float | None = None
    quote_status: QuoteQualityStatus = "UNAVAILABLE"
    quote_source: DataSourceMode | None = None
    quote_ts: int | None = None
    breach_count: int = 0
    confirm_ticks: int = 2
    cooldown_sec: int = 300
    triggered: bool = False
    triggered_at: str | None = None
    acknowledged: bool = False
    enabled: bool = True
    note: str = ""


class StopMonitorAlertEvent(BaseModel):
    event_id: str
    rule_id: str
    symbol: str
    side: Literal["LONG", "SHORT"] = "LONG"
    session: MarketSessionKind = "OVERNIGHT"
    price: float
    stop_price: float
    suggested_limit: float
    message: str
    triggered_at: str
    ib_protected_now: bool = False
    coverage_status: StopCoverageStatus = "NONE"
    channels_sent: list[str] = Field(default_factory=list)
    acknowledged: bool = False


class StopMonitorConfig(BaseModel):
    enabled: bool = True
    poll_interval_sec: int = 5
    alert_24h: bool = True
    default_confirm_ticks: int = 2
    default_cooldown_sec: int = 300
    bark_enabled: bool = True
    bark_url_configured: bool = False
    bark_url_masked: str = ""
    bark_sound: str = "alarm"
    bark_level: Literal["active", "timeSensitive", "critical"] = "critical"
    desktop_enabled: bool = True
    gist_configured: bool = False
    gist_id: str = ""
    gist_token_masked: str = ""
    gist_last_sync_at: str | None = None


class StopMonitorConfigUpdatePayload(BaseModel):
    enabled: bool | None = None
    poll_interval_sec: int | None = None
    alert_24h: bool | None = None
    default_confirm_ticks: int | None = None
    default_cooldown_sec: int | None = None
    bark_enabled: bool | None = None
    bark_url: str | None = None
    bark_sound: str | None = None
    bark_level: Literal["active", "timeSensitive", "critical"] | None = None
    desktop_enabled: bool | None = None
    gist_token: str | None = None
    gist_id: str | None = None


class GistSyncResult(BaseModel):
    ok: bool = True
    gist_id: str = ""
    synced_count: int = 0
    updated_at: str | None = None
    message: str = ""


class StopMonitorSnapshot(BaseModel):
    running: bool = False
    session_now: MarketSessionKind = "RTH"
    last_check_at: str | None = None
    quote_source: DataSourceMode = "demo"
    config: StopMonitorConfig
    active_alerts: list[StopMonitorAlertEvent] = Field(default_factory=list)
    items: list[StopMonitorItem] = Field(default_factory=list)
    recent_events: list[StopMonitorAlertEvent] = Field(default_factory=list)

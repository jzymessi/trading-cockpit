import { useMemo, useState } from "react";
import { StopMonitorCard } from "./StopMonitorCard";
import type {
  GistSyncResult,
  LongtermRotationResponse,
  OptionTableResponse,
  PortfolioSnapshot,
  RightTabId,
  StopMonitorConfigUpdatePayload,
  StopMonitorRulePayload,
  StopMonitorSnapshot,
  StrategySignal,
  StrategyTradeSegment,
  SwingRadarItem,
  SwingRadarResponse,
  SwingSetupTag,
  SwingStrategyId,
} from "../types/cockpit";

const SWING_STRATEGY_OPTIONS: Array<{
  id: SwingStrategyId;
  label: string;
  desc: string;
}> = [
  {
    id: "pullback",
    label: "1. 回踩低吸",
    desc: "纯做多：50>200SMA，绝不追高，回踩 20EMA/50SMA 企稳买；+2R 卖半推保本，破 20EMA 全平（7年 +322%）",
  },
  {
    id: "combo_a",
    label: "2. 回踩+旗形",
    desc: "方案1 + Qullamaggie 强势股旗形突破（破10EMA全平），稳健双核（7年 +403%，回撤 -29.3%）",
  },
  {
    id: "combo_b",
    label: "3. 回踩+超跌",
    desc: "方案1 + Larry Connors RSI-2<10 恐慌抄底（站上5SMA全平），高胜率双核（7年 +503%，胜率 54%）",
  },
  {
    id: "legacy_pa",
    label: "旧版 BU/PB",
    desc: "旧版对照：Volman 4K 蓄力盒 (BU) + 破箱体首次回踩颈线 (BOPB) 多空系统",
  },
];

function formatSetupLabel(setup: SwingSetupTag): string {
  switch (setup) {
    case "PB20":
      return "回20";
    case "PB50":
      return "回50";
    case "FLAG":
      return "旗形";
    case "RSI2":
      return "超跌";
    case "BOPB":
      return "PB";
    default:
      return "BU";
  }
}

interface TacticalTablesProps {
  activeTab: RightTabId;
  onChangeTab: (tab: RightTabId) => void;
  symbol: string;
  spotPrice: number | null;
  optionTable: OptionTableResponse | null;
  intradaySignal: StrategySignal | null;
  portfolio: PortfolioSnapshot | null;
  stopMonitor: StopMonitorSnapshot | null;
  swingRadar: SwingRadarResponse | null;
  swingStrategy: SwingStrategyId;
  onChangeSwingStrategy: (strat: SwingStrategyId) => void;
  currentTrades: StrategyTradeSegment[];
  scanningSwing: boolean;
  swingScannedAt: string | null;
  longterm: LongtermRotationResponse | null;
  selectedExpiry: string;
  optionBudget: number;
  onChangeExpiry: (exp: string) => void;
  onChangeBudget: (budget: number) => void;
  onSelectSymbol: (sym: string, preferredTimeframe?: string) => void;
  onSelectLongtermSymbol: (sym: string) => void;
  onOpenLongtermModal: (autoCheck?: boolean) => void;
  onRefreshSwing: () => void;
  onRefreshLongterm: () => void;
  onCheckStopMonitor: () => Promise<void>;
  onUpdateStopConfig: (payload: StopMonitorConfigUpdatePayload) => Promise<void>;
  onAddStopRule: (payload: StopMonitorRulePayload) => Promise<void>;
  onDeleteStopRule: (ruleId: string) => Promise<void>;
  onAckStopAlert: (ruleId?: string) => Promise<void>;
  onTestStopPush: () => Promise<{ ok: boolean; channels_sent: string[]; errors: string[] }>;
  onSyncStopGist: () => Promise<GistSyncResult>;
}

const TRADE_DATE_FMT = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "America/New_York",
  year: "2-digit",
  month: "2-digit",
  day: "2-digit",
});

export function TacticalTables({
  activeTab,
  onChangeTab,
  symbol,
  spotPrice,
  optionTable,
  intradaySignal,
  portfolio,
  stopMonitor,
  swingRadar,
  swingStrategy,
  onChangeSwingStrategy,
  currentTrades,
  scanningSwing,
  swingScannedAt,
  longterm,
  selectedExpiry,
  optionBudget,
  onChangeExpiry,
  onChangeBudget,
  onSelectSymbol,
  onSelectLongtermSymbol,
  onOpenLongtermModal,
  onRefreshSwing,
  onRefreshLongterm,
  onCheckStopMonitor,
  onUpdateStopConfig,
  onAddStopRule,
  onDeleteStopRule,
  onAckStopAlert,
  onTestStopPush,
  onSyncStopGist,
}: TacticalTablesProps) {
  const [rightFilter, setRightFilter] = useState<"ALL" | "C" | "P">("ALL");

  // 波段 1R 快速算仓状态（自动支持多头 Buy Stop 与空头 Sell Stop）
  const [risk1R, setRisk1R] = useState("250");
  const [entryText, setEntryText] = useState("");
  const [stopText, setStopText] = useState("");

  const effectiveEntry = Number(entryText) || spotPrice || 0;
  const effectiveStop =
    Number(stopText) || (effectiveEntry > 0 ? Number((effectiveEntry * 0.945).toFixed(2)) : 0);

  const swingCalc = useMemo(() => {
    const rUsd = Math.max(10, Number(risk1R) || 250);
    const diff = Math.abs(effectiveEntry - effectiveStop);
    if (effectiveEntry <= 0 || effectiveStop <= 0 || diff < 1e-4) {
      return null;
    }
    const isShort = effectiveStop > effectiveEntry;
    const shares = Math.floor(rUsd / diff);
    const posUsd = shares * effectiveEntry;
    const stopPct = (diff / effectiveEntry) * 100;
    const targetBE = isShort ? effectiveEntry - diff * 1.2 : effectiveEntry + diff * 1.45;
    return { shares, posUsd, stopPct, targetBE, isShort };
  }, [risk1R, effectiveEntry, effectiveStop]);

  const activeSwingItem = useMemo(
    () => swingRadar?.items.find((it) => it.symbol === symbol) ?? swingRadar?.items[0] ?? null,
    [swingRadar, symbol],
  );

  const handlePickSwingItem = (item: SwingRadarItem) => {
    onSelectSymbol(item.symbol, "1D");
    if (item.trigger_price != null) setEntryText(item.trigger_price.toFixed(2));
    else setEntryText(item.price.toFixed(2));
    if (item.stop_price != null) setStopText(item.stop_price.toFixed(2));
    else setStopText("");
  };

  const filteredContracts = useMemo(() => {
    const rows = optionTable?.contracts ?? [];
    if (rightFilter === "ALL") return rows;
    return rows.filter((r) => r.right === rightFilter);
  }, [optionTable, rightFilter]);

  const summary = optionTable?.summary;

  return (
    <aside className="tactical-panel">
      <div className="tactical-tabs">
        <button
          type="button"
          className={`tactical-tab ${activeTab === "intraday" ? "active" : ""}`}
          onClick={() => onChangeTab("intraday")}
        >
          日内 0DTE
        </button>
        <button
          type="button"
          className={`tactical-tab ${activeTab === "swing" ? "active" : ""}`}
          onClick={() => {
            onChangeTab("swing");
            if (!swingRadar) onRefreshSwing();
          }}
        >
          波段 1D
        </button>
        <button
          type="button"
          className={`tactical-tab ${activeTab === "portfolio" ? "active" : ""}`}
          onClick={() => onChangeTab("portfolio")}
        >
          IB 持仓
          {((portfolio?.missing_stop_count ?? 0) > 0 ||
            (stopMonitor?.active_alerts.length ?? 0) > 0) && (
            <span className="tag alert" style={{ marginLeft: 4 }}>
              {(stopMonitor?.active_alerts.length ?? 0) > 0
                ? `!${stopMonitor!.active_alerts.length}`
                : portfolio?.missing_stop_count}
            </span>
          )}
        </button>
        <button
          type="button"
          className={`tactical-tab ${activeTab === "longterm" ? "active" : ""}`}
          onClick={() => {
            onChangeTab("longterm");
            if (!longterm) onRefreshLongterm();
          }}
        >
          长线 8+1
        </button>
      </div>

      <div className="tactical-content">
        {activeTab === "intraday" && (
          <>
            {/* 待破位预告（未收线·非正式信号） */}
            {(intradaySignal?.pre_alerts?.length ?? 0) > 0 && (
              <div className="pre-alert-box">
                <div className="card-title" style={{ marginBottom: 6 }}>
                  <span>待破位预告</span>
                  <span className="tag neutral">未收线 · 非正式信号</span>
                </div>
                <div className="pre-alert-list">
                  {intradaySignal!.pre_alerts.map((al, i) => (
                    <div key={`${al.trigger_name}-${i}`} className="pre-alert-item">
                      <div className="pre-alert-top">
                        <div>
                          <span className={`tag ${al.right === "C" ? "bull" : "bear"}`}>
                            {al.right === "C" ? "Call" : "Put"}
                          </span>{" "}
                          <strong>
                            {al.trigger_name} ${al.trigger_price.toFixed(2)}
                          </strong>
                        </div>
                        <span className="tag neutral">{al.status_tag}</span>
                      </div>
                      <div className="pre-alert-meta">
                        <span>距 {al.distance_atr.toFixed(2)} ATR</span>
                        <span>·</span>
                        <span>{al.contract_hint}</span>
                        <span>·</span>
                        <span>止损 ${al.stop_price.toFixed(2)}</span>
                        {al.near_wall && (
                          <>
                            <span>·</span>
                            <span className="warn-text">⚠ 贴墙</span>
                          </>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* 正式雷达信号卡片 */}
            <div className="card">
              <div className="card-title">
                <span>{intradaySignal?.strategy_name ?? "日内 / 0DTE 雷达信号"}</span>
                {intradaySignal && (
                  <div className="inline-controls">
                    <span className={`grade-badge grade-${intradaySignal.grade.toLowerCase()}`}>
                      {intradaySignal.grade} 级
                    </span>
                    <span
                      className={`tag ${
                        intradaySignal.bias === "BULLISH"
                          ? "bull"
                          : intradaySignal.bias === "BEARISH"
                            ? "bear"
                            : "neutral"
                      }`}
                    >
                      {intradaySignal.bias}
                    </span>
                  </div>
                )}
              </div>
              <div style={{ fontWeight: 600, fontSize: 12.5 }}>
                {intradaySignal?.headline ?? "加载策略评估中…"}
              </div>
              {(intradaySignal?.execution_tags?.length ?? 0) > 0 && (
                <div className="exec-tags-row">
                  {intradaySignal!.execution_tags.map((t, idx) => (
                    <span
                      key={idx}
                      className={`tag ${t.includes("贴墙") ? "alert" : "neutral"}`}
                    >
                      {t}
                    </span>
                  ))}
                  {intradaySignal?.stop_price != null && (
                    <span className="tag grade-c">
                      正股止损 ${intradaySignal.stop_price.toFixed(2)}
                    </span>
                  )}
                </div>
              )}
              {(intradaySignal?.action_notes?.length ?? 0) > 0 && (
                <ul className="notes-list">
                  {intradaySignal!.action_notes.map((n, i) => (
                    <li key={i}>{n}</li>
                  ))}
                </ul>
              )}
            </div>

            {/* 期权墙紧凑关键位表 */}
            <div className="card">
              <div className="card-title">
                <span>{symbol} 期权墙关键位（表格版）</span>
                <div className="inline-controls">
                  <select
                    value={selectedExpiry}
                    onChange={(e) => onChangeExpiry(e.target.value)}
                    aria-label="选择期权到期日"
                  >
                    {(optionTable?.available_expiries ?? ["nearest"]).map((exp) => (
                      <option key={exp} value={exp}>
                        {exp}
                      </option>
                    ))}
                  </select>
                  <span className="tag neutral">{summary ? `${summary.dte} DTE` : "—"}</span>
                </div>
              </div>
              <div className="kpi-grid-4">
                <div className="kpi-box">
                  <label>Call Wall</label>
                  <strong className="neg-text">
                    {summary?.call_wall != null ? summary.call_wall.toFixed(1) : "—"}
                  </strong>
                </div>
                <div className="kpi-box">
                  <label>Put Wall</label>
                  <strong className="pos-text">
                    {summary?.put_wall != null ? summary.put_wall.toFixed(1) : "—"}
                  </strong>
                </div>
                <div className="kpi-box">
                  <label>Max Pain</label>
                  <strong className="warn-text">
                    {summary?.max_pain != null ? summary.max_pain.toFixed(1) : "—"}
                  </strong>
                </div>
                <div className="kpi-box">
                  <label>Gamma / IV</label>
                  <strong>
                    {summary?.gamma_regime === "POSITIVE"
                      ? "+G"
                      : summary?.gamma_regime === "NEGATIVE"
                        ? "-G"
                        : "0G"}{" "}
                    / {summary?.atm_iv != null ? `${summary.atm_iv}%` : "—"}
                  </strong>
                </div>
              </div>
            </div>

            {/* ATM 核心期权合约实时表格 */}
            <div className="card">
              <div className="card-title">
                <span>ATM 合约实时表</span>
                <div className="inline-controls">
                  <select
                    value={rightFilter}
                    onChange={(e) => setRightFilter(e.target.value as "ALL" | "C" | "P")}
                  >
                    <option value="ALL">全部</option>
                    <option value="C">仅 Call</option>
                    <option value="P">仅 Put</option>
                  </select>
                  <input
                    type="number"
                    min={50}
                    step={50}
                    style={{ width: 64 }}
                    value={optionBudget}
                    onChange={(e) => onChangeBudget(Number(e.target.value) || 200)}
                    title="单笔期权预算 ($)"
                  />
                </div>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>合约</th>
                    <th>Bid/Ask</th>
                    <th>点差</th>
                    <th>Delta</th>
                    <th>OI</th>
                    <th>评级</th>
                    <th>张数</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredContracts.map((c) => (
                    <tr key={`${c.expiry}-${c.strike}-${c.right}`}>
                      <td>
                        <strong className={c.right === "C" ? "pos-text" : "neg-text"}>
                          {c.strike} {c.right}
                        </strong>
                      </td>
                      <td>
                        {c.bid?.toFixed(2) ?? "—"}/{c.ask?.toFixed(2) ?? "—"}
                      </td>
                      <td className={(c.spread_pct ?? 99) > 8 ? "neg-text" : ""}>
                        {c.spread_pct != null ? `${c.spread_pct.toFixed(1)}%` : "—"}
                      </td>
                      <td>{c.delta != null ? c.delta.toFixed(2) : "—"}</td>
                      <td>{c.open_interest.toLocaleString()}</td>
                      <td>
                        <span className={`tag grade-${c.liquidity_grade.toLowerCase()}`}>
                          {c.liquidity_grade}
                        </span>
                      </td>
                      <td>{c.suggested_qty}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        {activeTab === "portfolio" && (
          <>
            <div className="kpi-grid-3">
              <div className="kpi-box">
                <label>净值 (NLV)</label>
                <strong>
                  {portfolio?.net_liquidation != null
                    ? `$${portfolio.net_liquidation.toLocaleString()}`
                    : "—"}
                </strong>
              </div>
              <div className="kpi-box">
                <label>可用现金</label>
                <strong>
                  {portfolio?.total_cash != null ? `$${portfolio.total_cash.toLocaleString()}` : "—"}
                </strong>
              </div>
              <div className="kpi-box">
                <label>漏挂止损</label>
                <strong className={(portfolio?.missing_stop_count ?? 0) > 0 ? "neg-text" : "pos-text"}>
                  {portfolio?.missing_stop_count ?? 0} 笔
                </strong>
              </div>
            </div>

            <div className="card">
              <div className="card-title">
                <span>IB 持仓与止损核对（点击行切换主图）</span>
                <span>{portfolio?.account_id ?? "—"}</span>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>股数</th>
                    <th>成本</th>
                    <th>盈亏%</th>
                    <th>STP 止损</th>
                    <th>风控状态</th>
                  </tr>
                </thead>
                <tbody>
                  {(portfolio?.positions ?? []).map((p) => (
                    <tr
                      key={`${p.account}-${p.symbol}-${p.sec_type}-${p.strike ?? ""}`}
                      className="clickable-row"
                      onClick={() => onSelectSymbol(p.symbol)}
                    >
                      <td>
                        <strong>{p.symbol}</strong>
                      </td>
                      <td>{p.quantity}</td>
                      <td>{p.avg_cost.toFixed(2)}</td>
                      <td className={(p.unrealized_pnl_pct ?? 0) >= 0 ? "pos-text" : "neg-text"}>
                        {p.unrealized_pnl_pct != null
                          ? `${p.unrealized_pnl_pct >= 0 ? "+" : ""}${p.unrealized_pnl_pct.toFixed(1)}%`
                          : "—"}
                      </td>
                      <td>{p.stop_price != null ? p.stop_price.toFixed(2) : "—"}</td>
                      <td>
                        {p.risk_alert ? (
                          <span className={`tag ${p.has_stop_order ? "bull" : "alert"}`}>
                            {p.has_stop_order ? "+2R 锁利" : "缺止损"}
                          </span>
                        ) : (
                          <span className="tag grade-a">正常</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* 24h 全时段移动止损监护与 Bark 强通知 */}
            <StopMonitorCard
              currentSymbol={symbol}
              spotPrice={spotPrice}
              snapshot={stopMonitor}
              onSelectSymbol={onSelectSymbol}
              onCheckNow={onCheckStopMonitor}
              onUpdateConfig={onUpdateStopConfig}
              onAddRule={onAddStopRule}
              onDeleteRule={onDeleteStopRule}
              onAckAlert={onAckStopAlert}
              onTestPush={onTestStopPush}
              onSyncGist={onSyncStopGist}
            />

            {/* IB 未成交挂单归入独立 IB 持仓面板 */}
            <div className="card">
              <div className="card-title">
                <span>IB 未成交挂单 ({portfolio?.open_orders.length ?? 0})</span>
              </div>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>方向</th>
                    <th>类型</th>
                    <th>数量</th>
                    <th>触发/限价</th>
                    <th>盘外/TIF</th>
                  </tr>
                </thead>
                <tbody>
                  {(portfolio?.open_orders ?? []).map((o) => (
                    <tr key={o.order_id}>
                      <td>
                        <strong>{o.symbol}</strong>
                      </td>
                      <td className={o.action === "BUY" ? "pos-text" : "neg-text"}>{o.action}</td>
                      <td>{o.order_type}</td>
                      <td>{o.total_quantity}</td>
                      <td>
                        {(o.trail_stop_price ?? o.aux_price ?? o.lmt_price)?.toFixed(2) ?? "—"}
                        {o.trailing_percent ? ` (${o.trailing_percent}%)` : ""}
                      </td>
                      <td>
                        {o.tif}
                        {o.outside_rth ? " · RTH外" : ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}

        {activeTab === "swing" && (
          <>
            {/* 1D 波段策略方案切换栏 + 扫描雷达 */}
            <div className="card">
              <div className="card-title">
                <span>
                  1D 波段策略对比 & 雷达
                  {swingScannedAt && (
                    <small style={{ color: "var(--subtle)", marginLeft: 6, fontWeight: 400 }}>
                      {swingScannedAt}
                    </small>
                  )}
                </span>
                <div className="inline-controls">
                  {swingStrategy === "legacy_pa" && swingRadar && (
                    <span
                      className={`tag ${swingRadar.spy_bear_ok ? "bear" : "bull"}`}
                      title="日线空头信号仅在 SPY 日线收盘低于 50SMA 时放行"
                    >
                      {swingRadar.spy_bear_ok ? "SPY弱:多空" : "SPY牛:仅多"}
                    </span>
                  )}
                  <button
                    type="button"
                    className="action-btn"
                    disabled={scanningSwing}
                    onClick={onRefreshSwing}
                  >
                    {scanningSwing ? "扫描中…" : "扫描"}
                  </button>
                </div>
              </div>
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "repeat(4, minmax(0, 1fr))",
                  gap: 5,
                  marginBottom: 8,
                }}
              >
                {SWING_STRATEGY_OPTIONS.map((opt) => {
                  const active = swingStrategy === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      className={`pill-btn ${active ? "active" : ""}`}
                      style={{
                        padding: "5px 4px",
                        fontSize: 11,
                        fontWeight: active ? 600 : 400,
                        borderRadius: 5,
                        border: active
                          ? "1px solid var(--accent-border)"
                          : "1px solid var(--border)",
                        background: active ? "var(--accent-soft)" : "var(--input-bg)",
                        color: active ? "var(--accent-text)" : "var(--muted)",
                        cursor: "pointer",
                      }}
                      title={opt.desc}
                      onClick={() => onChangeSwingStrategy(opt.id)}
                    >
                      {opt.label}
                    </button>
                  );
                })}
              </div>
              {swingRadar ? (
                <>
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>标的</th>
                        <th>周期</th>
                        <th>ADR</th>
                        <th>双核信号</th>
                        <th>入场点位</th>
                        <th>止损 / 止盈线</th>
                      </tr>
                    </thead>
                    <tbody>
                      {swingRadar.items.map((it) => {
                        const isHolding = it.action_hint.startsWith("在途");
                        return (
                          <tr
                            key={it.symbol}
                            className="clickable-row"
                            title={it.action_hint}
                            onClick={() => handlePickSwingItem(it)}
                          >
                            <td>
                              <strong>{it.symbol}</strong>
                            </td>
                            <td>
                              {it.always_in === "BULL" ? (
                                <span className="tag bull">多头</span>
                              ) : it.always_in === "BEAR" ? (
                                <span className="tag bear">熊空</span>
                              ) : it.always_in === "WEAK" ? (
                                <span className="tag grade-c" title={it.action_hint}>
                                  禁逆空
                                </span>
                              ) : (
                                <span className="tag neutral">震荡</span>
                              )}
                            </td>
                            <td className={it.adr_pct >= 3.5 ? "pos-text" : ""}>
                              {it.adr_pct.toFixed(1)}%
                            </td>
                            <td>
                              {it.setup ? (
                                <span className={`tag ${it.side === "SHORT" ? "bear" : "bull"}`}>
                                  {isHolding
                                    ? `持${it.side === "SHORT" ? "空" : "多"}·${formatSetupLabel(it.setup)}`
                                    : `待${it.side === "SHORT" ? "空" : "买"}·${formatSetupLabel(it.setup)}`}
                                </span>
                              ) : (
                                <span style={{ color: "var(--subtle)" }}>—</span>
                              )}
                            </td>
                            <td>
                              {it.trigger_price != null ? `$${it.trigger_price.toFixed(2)}` : "—"}
                            </td>
                            <td>
                              {it.stop_price != null && it.breakeven_15r != null
                                ? `${it.stop_price.toFixed(1)} / ${it.breakeven_15r.toFixed(1)}`
                                : "—"}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                  {activeSwingItem && (
                    <div
                      style={{
                        marginTop: 6,
                        padding: "5px 8px",
                        borderRadius: 4,
                        background: "var(--input-bg)",
                        fontSize: 11,
                        color: "var(--text-secondary)",
                      }}
                    >
                      <strong>{activeSwingItem.symbol}</strong>：{activeSwingItem.action_hint}
                    </div>
                  )}
                </>
              ) : (
                <div style={{ color: "var(--subtle)", fontSize: 11.5 }}>正在扫描波段自选池日线…</div>
              )}
              <div style={{ color: "var(--subtle)", fontSize: 10.5, marginTop: 6 }}>
                {SWING_STRATEGY_OPTIONS.find((o) => o.id === swingStrategy)?.desc}
              </div>
            </div>

            {/* 波段 1R 快速算仓器 */}
            <div className="card">
              <div className="card-title">
                <span>波段 1R 以损定仓（当前 {symbol}）</span>
                {swingCalc && (
                  <span className={`tag ${swingCalc.isShort ? "bear" : "bull"}`}>
                    {swingCalc.isShort ? "空单 Sell Stop" : "多单 Buy Stop"}
                  </span>
                )}
              </div>
              <div className="calc-grid">
                <div className="calc-field">
                  <label>单笔 1R ($)</label>
                  <input value={risk1R} onChange={(e) => setRisk1R(e.target.value)} />
                </div>
                <div className="calc-field">
                  <label>Stop 触发入场</label>
                  <input
                    value={entryText}
                    placeholder={spotPrice?.toFixed(2) ?? ""}
                    onChange={(e) => setEntryText(e.target.value)}
                  />
                </div>
                <div className="calc-field">
                  <label>结构止损价</label>
                  <input
                    value={stopText}
                    placeholder={effectiveStop ? effectiveStop.toFixed(2) : ""}
                    onChange={(e) => setStopText(e.target.value)}
                  />
                </div>
              </div>
              {swingCalc ? (
                <div className="kpi-grid-3">
                  <div className="kpi-box">
                    <label>建议股数</label>
                    <strong className={swingCalc.isShort ? "neg-text" : "pos-text"}>
                      {swingCalc.shares} 股
                    </strong>
                  </div>
                  <div className="kpi-box">
                    <label>仓位 / 止损幅</label>
                    <strong>
                      ${swingCalc.posUsd.toFixed(0)} (-{swingCalc.stopPct.toFixed(1)}%)
                    </strong>
                  </div>
                  <div className="kpi-box">
                    <label>{swingCalc.isShort ? "+1.2R 减半保本" : "+1.45R 推保本"}</label>
                    <strong className="warn-text">${swingCalc.targetBE.toFixed(2)}</strong>
                  </div>
                </div>
              ) : (
                <div style={{ color: "var(--subtle)", fontSize: 11 }}>请输入有效的入场价与不同止损价</div>
              )}
            </div>

            {/* 当前主图标的信号买卖价格明细表 */}
            <div className="card">
              <div className="card-title">
                <span>{symbol} 策略信号进出场明细 ({currentTrades.length})</span>
                <small style={{ color: "var(--subtle)", fontWeight: 400 }}>主图绿/橙连线对应</small>
              </div>
              {currentTrades.length > 0 ? (
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>开仓日</th>
                      <th>信号</th>
                      <th>入场价</th>
                      <th>初始止损</th>
                      <th>出场/现价</th>
                      <th>结果</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...currentTrades].reverse().map((tr, idx) => (
                      <tr key={`${tr.entry_time}-${idx}`}>
                        <td>{TRADE_DATE_FMT.format(new Date(tr.entry_time * 1000))}</td>
                        <td>
                          <span className={`tag ${tr.side === "SHORT" ? "bear" : "bull"}`}>
                            {formatSetupLabel(tr.setup)} {tr.side === "SHORT" ? "空" : "多"}
                          </span>
                        </td>
                        <td>${tr.entry_price.toFixed(2)}</td>
                        <td style={{ color: "var(--muted)" }}>${tr.initial_stop.toFixed(2)}</td>
                        <td>
                          ${tr.exit_price.toFixed(2)}
                          {tr.status === "OPEN" ? " (持)" : ""}
                        </td>
                        <td className={tr.r_multiple > 0 ? "pos-text" : tr.r_multiple < 0 ? "neg-text" : ""}>
                          <strong>
                            {tr.r_multiple >= 0 ? "+" : ""}
                            {tr.r_multiple.toFixed(1)}R
                          </strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <div style={{ color: "var(--subtle)", fontSize: 11.5 }}>
                  当前周期窗口内暂无已触发的策略信号
                </div>
              )}
            </div>
          </>
        )}

        {activeTab === "longterm" && (
          <>
            <div className="card">
              <div className="card-title">
                <span>QQQ 200 SMA 牛熊总闸</span>
                <div className="inline-controls">
                  <button
                    type="button"
                    className="action-btn lt-btn-gold"
                    onClick={() => onOpenLongtermModal(false)}
                  >
                    全景视图
                  </button>
                  <button
                    type="button"
                    className="action-btn lt-btn-blue"
                    onClick={() => onOpenLongtermModal(true)}
                  >
                    核对前8
                  </button>
                  <button type="button" className="action-btn" onClick={onRefreshLongterm}>
                    重算
                  </button>
                </div>
              </div>
              {longterm ? (
                <>
                  <div
                    className={`lt-side-banner ${
                      longterm.regime_mode === "BULL_RIGHT"
                        ? "bull"
                        : longterm.regime_mode === "GOLD_PIT"
                          ? "pit"
                          : longterm.regime_mode === "DEFENSE_SGOV"
                            ? "bear"
                            : "warn"
                    }`}
                  >
                    <div className="lt-side-banner-top">
                      <strong>● {longterm.regime_label}</strong>
                      <span>
                        QQQ ${longterm.qqq_price.toFixed(2)} (
                        {longterm.qqq_dist_sma200_pct >= 0 ? "+" : ""}
                        {longterm.qqq_dist_sma200_pct.toFixed(1)}%)
                      </span>
                    </div>
                    <div className="lt-side-banner-sub">{longterm.regime_advice}</div>
                  </div>
                  <div className="kpi-grid-3" style={{ marginTop: 7 }}>
                    <div className="kpi-box">
                      <label>黄金坑 (-20%)</label>
                      <strong className="warn-text">${longterm.gold_pit_price.toFixed(1)}</strong>
                    </div>
                    <div className="kpi-box">
                      <label>撤退线 (-1.5%)</label>
                      <strong className="neg-text">${longterm.retreat_price.toFixed(1)}</strong>
                    </div>
                    <div className="kpi-box">
                      <label>返场 200MA</label>
                      <strong className="pos-text">${longterm.reclaim_price.toFixed(1)}</strong>
                    </div>
                  </div>
                </>
              ) : (
                <div style={{ color: "var(--subtle)" }}>正在扫描 8+1 白名单日线…</div>
              )}
            </div>

            {longterm && (
              <div className="card">
                <div className="card-title">
                  <span>可执行动作速览（大头池 ${longterm.capital_base_usd.toLocaleString()}）</span>
                  <span className={longterm.rebalance_due ? "warn-text" : ""} style={{ fontSize: 10.5 }}>
                    {longterm.rebalance_due
                      ? "季检窗口!"
                      : `季检剩 ${longterm.days_to_rebalance} 天`}
                  </span>
                </div>
                <div className="lt-side-actions">
                  <div className="lt-side-action-row">
                    <span>
                      <span className="tag neutral">SGOV</span> 防空洞配置
                    </span>
                    <strong>
                      目标 ${longterm.sgov_target_usd.toLocaleString()} (
                      {longterm.sgov_target_weight_pct.toFixed(0)}%)
                    </strong>
                  </div>
                  {longterm.items
                    .filter(
                      (it) =>
                        it.action_label.includes("买") ||
                        it.action_label.includes("加") ||
                        it.action_label.includes("清仓") ||
                        it.action_label.includes("返场预备"),
                    )
                    .slice(0, 4)
                    .map((it) => (
                      <div
                        key={it.symbol}
                        className="lt-side-action-row clickable-row"
                        onClick={() => onSelectLongtermSymbol(it.symbol)}
                      >
                        <span>
                          <strong>{it.symbol}</strong>{" "}
                          <span className="tag neutral">{it.status_tag}</span>
                        </span>
                        <span
                          className={
                            it.action_label.includes("清仓")
                              ? "neg-text"
                              : it.action_label.includes("买") || it.action_label.includes("加")
                                ? "pos-text"
                                : "warn-text"
                          }
                        >
                          {it.action_label}
                        </span>
                      </div>
                    ))}
                </div>
              </div>
            )}

            {longterm && (
              <div className="card">
                <div className="card-title">
                  <span>8+1 白名单（点行切 1D+SMA）</span>
                  <span style={{ fontSize: 10.5, color: "var(--subtle)" }}>
                    {longterm.universe_updated_at ? `更新 ${longterm.universe_updated_at}` : "QQQ前8+TSM"}
                  </span>
                </div>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>标的 / 50MA</th>
                      <th>120D%</th>
                      <th>波动</th>
                      <th>目标%</th>
                      <th>动作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {longterm.items.map((it) => (
                      <tr
                        key={it.symbol}
                        className={`clickable-row ${it.excluded ? "lt-row-excluded" : ""}`}
                        onClick={() => onSelectLongtermSymbol(it.symbol)}
                        title={`${it.symbol} · ${it.status_tag} · 距52W高 ${it.drawdown_52w_pct.toFixed(1)}%`}
                      >
                        <td>{it.rank}</td>
                        <td>
                          <strong>{it.symbol}</strong>{" "}
                          {it.excluded ? (
                            <span className="tag alert">雷</span>
                          ) : (
                            <span className={`tag ${it.above_sma50 ? "bull" : "neutral"}`}>
                              {it.above_sma50 ? "50↑" : "50↓"}
                            </span>
                          )}
                        </td>
                        <td className={it.return_120d_pct >= 0 ? "pos-text" : "neg-text"}>
                          {it.return_120d_pct >= 0 ? "+" : ""}
                          {it.return_120d_pct.toFixed(1)}%
                        </td>
                        <td>{it.volatility_60d_pct.toFixed(0)}%</td>
                        <td>
                          {it.target_weight_pct > 0
                            ? `${it.target_weight_pct.toFixed(0)}%`
                            : it.preview_weight_pct > 0
                              ? `预${it.preview_weight_pct.toFixed(0)}%`
                              : "—"}
                        </td>
                        <td
                          className={
                            it.action_label.includes("清仓") || it.action_label.includes("减")
                              ? "neg-text"
                              : it.action_label.includes("买") || it.action_label.includes("加")
                                ? "pos-text"
                                : ""
                          }
                        >
                          {it.action_label.replace("返场预备 ", "预")}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );
}

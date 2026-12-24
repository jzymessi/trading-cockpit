import { useEffect, useMemo, useState } from "react";
import { cockpitApi } from "../api/client";
import type {
  LongtermRankItem,
  LongtermRegimeMode,
  LongtermRotationResponse,
  LongtermUniverseCheckResponse,
} from "../types/cockpit";

interface LongtermDashboardModalProps {
  open: boolean;
  longterm: LongtermRotationResponse | null;
  autoCheckOnOpen?: boolean;
  onClose: () => void;
  onRefresh: (capitalBase?: number) => void;
  onApplyUniverse: (universe: string[], excluded: string[]) => Promise<void>;
  onSelectSymbol: (sym: string) => void;
}

function regimeTone(mode: LongtermRegimeMode): "bull" | "warn" | "bear" | "pit" {
  if (mode === "BULL_RIGHT") return "bull";
  if (mode === "GOLD_PIT") return "pit";
  if (mode === "DEFENSE_SGOV") return "bear";
  return "warn";
}

function volRating(vol: number): { label: string; cls: string } {
  if (vol < 30) return { label: "稳", cls: "pos-text" };
  if (vol < 45) return { label: "中", cls: "" };
  if (vol < 60) return { label: "妖", cls: "warn-text" };
  return { label: "极高", cls: "neg-text" };
}

export function LongtermDashboardModal({
  open,
  longterm,
  autoCheckOnOpen = false,
  onClose,
  onRefresh,
  onApplyUniverse,
  onSelectSymbol,
}: LongtermDashboardModalProps) {
  const [viewMode, setViewMode] = useState<"right" | "pit">("right");
  const [showUniverseEditor, setShowUniverseEditor] = useState(false);
  const [checkingUniverse, setCheckingUniverse] = useState(false);
  const [savingUniverse, setSavingUniverse] = useState(false);
  const [checkResult, setCheckResult] = useState<LongtermUniverseCheckResponse | null>(null);
  const [universeInput, setUniverseInput] = useState("");
  const [capitalInput, setCapitalInput] = useState("");

  useEffect(() => {
    if (!open) return;
    if (longterm) {
      setUniverseInput(longterm.universe.join(", "));
      setCapitalInput(String(Math.round(longterm.capital_base_usd)));
      if (longterm.regime_mode === "GOLD_PIT") {
        setViewMode("pit");
      }
    }
  }, [open, longterm]);

  useEffect(() => {
    if (open && autoCheckOnOpen) {
      void handleCheckUniverse();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, autoCheckOnOpen]);

  const handleCheckUniverse = async () => {
    setShowUniverseEditor(true);
    setCheckingUniverse(true);
    try {
      const res = await cockpitApi.checkLongtermUniverse();
      setCheckResult(res);
      setUniverseInput(res.suggested_universe.join(", "));
    } catch (err) {
      console.error("核对 QQQ 前 8 成分失败:", err);
    } finally {
      setCheckingUniverse(false);
    }
  };

  const handleSaveUniverse = async (customList?: string[]) => {
    if (!longterm) return;
    const parsed = (customList ?? universeInput.split(/[,，\s]+/))
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean);
    if (parsed.length === 0) return;
    setSavingUniverse(true);
    try {
      await onApplyUniverse(parsed, longterm.excluded_symbols);
      setShowUniverseEditor(false);
      setCheckResult(null);
    } finally {
      setSavingUniverse(false);
    }
  };

  const handleToggleExclude = async (sym: string) => {
    if (!longterm) return;
    const exists = longterm.excluded_symbols.includes(sym);
    const nextExcluded = exists
      ? longterm.excluded_symbols.filter((s) => s !== sym)
      : [...longterm.excluded_symbols, sym];
    setSavingUniverse(true);
    try {
      await onApplyUniverse(longterm.universe, nextExcluded);
    } finally {
      setSavingUniverse(false);
    }
  };

  const displayItems = useMemo<LongtermRankItem[]>(() => {
    if (!longterm) return [];
    const copy = [...longterm.items];
    if (viewMode === "pit") {
      copy.sort((a, b) => a.drawdown_52w_pct - b.drawdown_52w_pct);
    }
    return copy;
  }, [longterm, viewMode]);

  const maxAbs120d = useMemo(() => {
    if (!longterm || longterm.items.length === 0) return 30;
    return Math.max(20, ...longterm.items.map((it) => Math.abs(it.return_120d_pct)));
  }, [longterm]);

  // 计算三道红线刻度尺百分比坐标
  const ruler = useMemo(() => {
    if (!longterm) return null;
    const minP = Math.min(longterm.gold_pit_price, longterm.qqq_price) * 0.96;
    const maxP = Math.max(longterm.reclaim_price, longterm.qqq_price, longterm.qqq_high_52w * 0.98) * 1.03;
    const span = Math.max(maxP - minP, 1);
    const pct = (p: number) => Math.max(4, Math.min(96, ((p - minP) / span) * 100));
    return {
      pitPct: pct(longterm.gold_pit_price),
      retreatPct: pct(longterm.retreat_price),
      reclaimPct: pct(longterm.reclaim_price),
      spotPct: pct(longterm.qqq_price),
    };
  }, [longterm]);

  // 当前大头仓实际分布（SGOV + 8+1 持仓）
  const allocSegments = useMemo(() => {
    if (!longterm) return [];
    const segs: Array<{ label: string; usd: number; color: string }> = [];
    const palette = ["#38bdf8", "#22c55e", "#a78bfa", "#f472b6", "#64748b", "#fb7185"];
    if (longterm.sgov_current_usd > 0) {
      segs.push({ label: "SGOV", usd: longterm.sgov_current_usd, color: "#f59e0b" });
    }
    longterm.items
      .filter((it) => it.current_usd > 0)
      .sort((a, b) => b.current_usd - a.current_usd)
      .forEach((it, idx) => {
        segs.push({
          label: it.symbol,
          usd: it.current_usd,
          color: it.selected ? "#22c55e" : palette[idx % palette.length],
        });
      });
    const total = segs.reduce((acc, s) => acc + s.usd, 0);
    if (total <= 0) return [];
    return segs.map((s) => ({
      ...s,
      pct: Math.round((s.usd / total) * 100),
    }));
  }, [longterm]);

  if (!open) return null;

  const tone = longterm ? regimeTone(longterm.regime_mode) : "warn";
  const topPreview = longterm
    ? longterm.items.filter((it) => it.preview_weight_pct > 0 && !it.excluded)
    : [];

  return (
    <div className="lt-modal-backdrop" onClick={onClose}>
      <div className="lt-modal-panel" onClick={(e) => e.stopPropagation()}>
        {/* 顶部指挥栏 */}
        <div className="lt-modal-header">
          <div className="lt-modal-title-group">
            <h2>长线 “8+1” 量化轮动全景指挥舱</h2>
            <span className="tag bull">1B 动量 + 2B 风险平价 + 3D 牛熊总闸</span>
            {longterm && (
              <span className={`tag ${longterm.rebalance_due ? "alert" : "neutral"}`}>
                {longterm.rebalance_due
                  ? `季度换马窗口 (${longterm.next_rebalance_date})`
                  : `下次季检 ${longterm.next_rebalance_date} (剩 ${longterm.days_to_rebalance} 天)`}
              </span>
            )}
          </div>
          <div className="lt-modal-actions">
            <button
              type="button"
              className="action-btn lt-btn-blue"
              disabled={checkingUniverse}
              onClick={() => void handleCheckUniverse()}
            >
              {checkingUniverse ? "拉取中…" : "核对 QQQ 前 8 成分"}
            </button>
            <button
              type="button"
              className="action-btn"
              onClick={() => setShowUniverseEditor((v) => !v)}
            >
              {showUniverseEditor ? "收起白名单编辑" : "编辑白名单"}
            </button>
            <button
              type="button"
              className="action-btn"
              onClick={() => {
                const cap = Number(capitalInput);
                onRefresh(cap >= 1000 ? cap : undefined);
              }}
            >
              重算
            </button>
            <button type="button" className="action-btn" onClick={onClose}>
              关闭 ×
            </button>
          </div>
        </div>

        {/* 白名单核对与手动编辑抽屉 */}
        {showUniverseEditor && (
          <div className="lt-universe-drawer">
            <div className="lt-drawer-head">
              <strong>动态 “8+1” 白名单管理（QQQ 市值前 8 + TSM）</strong>
              {longterm?.universe_updated_at && (
                <span className="lt-muted">上次更新：{longterm.universe_updated_at}</span>
              )}
            </div>
            {checkResult && (
              <div className="lt-check-diff">
                <div>{checkResult.note}</div>
                <div className="lt-diff-tags">
                  <span className="tag neutral">来源: {checkResult.source}</span>
                  {checkResult.added.length > 0 && (
                    <span className="tag bull">新进: {checkResult.added.join(", ")}</span>
                  )}
                  {checkResult.removed.length > 0 && (
                    <span className="tag bear">踢出: {checkResult.removed.join(", ")}</span>
                  )}
                  {checkResult.added.length === 0 && checkResult.removed.length === 0 && (
                    <span className="tag grade-a">成分无变化</span>
                  )}
                </div>
              </div>
            )}
            <div className="lt-editor-row">
              <input
                type="text"
                className="lt-universe-input"
                value={universeInput}
                onChange={(e) => setUniverseInput(e.target.value)}
                placeholder="输入逗号分隔代码，如 AAPL, MSFT, NVDA, AMZN, GOOG, META, AVGO, TSLA, TSM"
              />
              {checkResult && (
                <button
                  type="button"
                  className="action-btn lt-btn-gold"
                  disabled={savingUniverse}
                  onClick={() => void handleSaveUniverse(checkResult.suggested_universe)}
                >
                  一键应用建议池
                </button>
              )}
              <button
                type="button"
                className="action-btn lt-btn-blue"
                disabled={savingUniverse}
                onClick={() => void handleSaveUniverse()}
              >
                {savingUniverse ? "保存中…" : "保存白名单"}
              </button>
            </div>
          </div>
        )}

        {!longterm ? (
          <div style={{ padding: 28, textAlign: "center", color: "var(--muted)" }}>
            正在加载 8+1 白名单日线数据…
          </div>
        ) : (
          <>
            {/* 中上双栏：牛熊三道红线刻度尺 + 资金结构分布条 */}
            <div className="lt-top-grid">
              <div className="card" style={{ marginBottom: 0 }}>
                <div className="card-title">
                  <span>QQQ 200SMA 牛熊总闸（3 日收盘确认状态机）</span>
                  <span className={`lt-regime-pill ${tone}`}>{longterm.regime_label}</span>
                </div>
                {ruler && (
                  <div className="lt-ruler-wrap">
                    <div className="lt-ruler-labels-top">
                      <span>黄金坑 -20%: <strong>${longterm.gold_pit_price.toFixed(1)}</strong></span>
                      <span>撤退线 -1.5%: <strong className="neg-text">${longterm.retreat_price.toFixed(1)}</strong></span>
                      <span>返场 200MA: <strong className="pos-text">${longterm.reclaim_price.toFixed(1)}</strong></span>
                    </div>
                    <div className="lt-ruler-bar">
                      <span className="lt-ruler-tick pit" style={{ left: `${ruler.pitPct}%` }} />
                      <span className="lt-ruler-tick retreat" style={{ left: `${ruler.retreatPct}%` }} />
                      <span className="lt-ruler-tick reclaim" style={{ left: `${ruler.reclaimPct}%` }} />
                      <span
                        className={`lt-ruler-dot ${tone}`}
                        style={{ left: `${ruler.spotPct}%` }}
                        title={`QQQ 现价 $${longterm.qqq_price.toFixed(2)}`}
                      />
                    </div>
                    <div className="lt-ruler-meta">
                      <span>
                        QQQ 现价 <strong>${longterm.qqq_price.toFixed(2)}</strong>（距 200MA{" "}
                        <strong className={longterm.qqq_above_sma200 ? "pos-text" : "neg-text"}>
                          {longterm.qqq_dist_sma200_pct >= 0 ? "+" : ""}
                          {longterm.qqq_dist_sma200_pct.toFixed(2)}%
                        </strong>
                        ，距 52W 高 <strong>{longterm.qqq_drawdown_52w_pct.toFixed(1)}%</strong>）
                      </span>
                      <span>
                        连续站上 200MA: <strong>{longterm.consecutive_above_sma200}</strong> 天 ｜ 低于撤退线:{" "}
                        <strong>{longterm.consecutive_below_retreat}</strong> 天
                      </span>
                    </div>
                  </div>
                )}
                <div className="lt-advice-box">{longterm.regime_advice}</div>
              </div>

              <div className="card" style={{ marginBottom: 0 }}>
                <div className="card-title">
                  <span>大头仓资金结构（65% 核心池）</span>
                  <div className="inline-controls">
                    <span className="lt-muted">基准 $</span>
                    <input
                      type="number"
                      min={1000}
                      step={500}
                      className="lt-cap-input"
                      value={capitalInput}
                      onChange={(e) => setCapitalInput(e.target.value)}
                      onBlur={() => {
                        const cap = Number(capitalInput);
                        if (cap >= 1000 && Math.abs(cap - longterm.capital_base_usd) > 1) {
                          onRefresh(cap);
                        }
                      }}
                    />
                  </div>
                </div>

                <div className="lt-alloc-caption">
                  <span>当前实盘持仓分布</span>
                  <span>
                    SGOV 目标：<strong>${longterm.sgov_target_usd.toLocaleString()}</strong> (
                    {longterm.sgov_target_weight_pct.toFixed(0)}%)
                  </span>
                </div>
                {allocSegments.length > 0 ? (
                  <div className="lt-alloc-bar">
                    {allocSegments.map((seg) => (
                      <div
                        key={seg.label}
                        className="lt-alloc-seg"
                        style={{ width: `${Math.max(seg.pct, 8)}%`, background: seg.color }}
                        title={`${seg.label}: $${seg.usd.toFixed(0)} (${seg.pct}%)`}
                      >
                        {seg.pct >= 12 ? `${seg.label} ${seg.pct}%` : seg.label}
                      </div>
                    ))}
                  </div>
                ) : (
                  <div className="lt-alloc-empty">未检测到当前 8+1 / SGOV 持仓（或处于演示账户）</div>
                )}

                <div className="lt-preview-row">
                  <span className="lt-muted">
                    {longterm.regime_mode === "GOLD_PIT" ? "当前坑底 1/3 抄底：" : "右侧 1B+2B Top4 配权："}
                  </span>
                  <div className="lt-preview-pills">
                    {topPreview.map((it) => (
                      <span key={it.symbol} className="tag bull">
                        {it.symbol} {it.preview_weight_pct.toFixed(0)}%
                      </span>
                    ))}
                  </div>
                </div>
                <div className="lt-muted" style={{ fontSize: 11, marginTop: 6 }}>
                  排雷禁用：{longterm.excluded_symbols.length > 0 ? longterm.excluded_symbols.join(", ") : "无"}（可在下方表格最右列一键切换）
                </div>
              </div>
            </div>

            {/* 完整 10 列白名单体检矩阵 */}
            <div className="card" style={{ marginBottom: 0 }}>
              <div className="card-title">
                <span>
                  8+1 白名单完整体检与下单执行矩阵（点击标的直接切主图 1D 日线 + SMA）
                </span>
                <div className="pill-group">
                  <button
                    type="button"
                    className={`pill-btn ${viewMode === "right" ? "active" : ""}`}
                    onClick={() => setViewMode("right")}
                  >
                    右侧 120D 动量榜 (1B+2B)
                  </button>
                  <button
                    type="button"
                    className={`pill-btn ${viewMode === "pit" ? "active" : ""}`}
                    onClick={() => setViewMode("pit")}
                  >
                    -20% 黄金坑超跌榜 (3D)
                  </button>
                </div>
              </div>

              <div className="lt-table-scroll">
                <table className="data-table lt-wide-table">
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>标的</th>
                      <th>现价</th>
                      <th>均线健康</th>
                      <th>120D 动量 (1B)</th>
                      <th>60D 波动 (2B)</th>
                      <th>距52W高 (3D)</th>
                      <th>入选 / 淘汰依据</th>
                      <th>{viewMode === "pit" ? "坑底权重" : "目标 / 预演%"}</th>
                      <th>当前持仓</th>
                      <th>建议执行动作</th>
                      <th>排雷</th>
                    </tr>
                  </thead>
                  <tbody>
                    {displayItems.map((it, idx) => {
                      const vr = volRating(it.volatility_60d_pct);
                      const barW = Math.min(100, Math.round((Math.abs(it.return_120d_pct) / maxAbs120d) * 100));
                      const highlight = viewMode === "pit" ? it.is_pit_candidate && !it.excluded : it.selected || it.preview_weight_pct > 0;
                      const weightText =
                        viewMode === "pit"
                          ? it.is_pit_candidate && !it.excluded
                            ? `${it.pit_weight_pct.toFixed(1)}% ($${it.pit_target_usd.toFixed(0)})`
                            : "—"
                          : it.target_weight_pct > 0
                            ? `${it.target_weight_pct.toFixed(1)}%`
                            : it.preview_weight_pct > 0
                              ? `预 ${it.preview_weight_pct.toFixed(1)}%`
                              : "—";

                      return (
                        <tr
                          key={it.symbol}
                          className={`clickable-row ${highlight ? "lt-row-hi" : ""} ${it.excluded ? "lt-row-excluded" : ""}`}
                          onClick={() => {
                            onSelectSymbol(it.symbol);
                            onClose();
                          }}
                        >
                          <td>{viewMode === "pit" ? idx + 1 : it.rank}</td>
                          <td>
                            <strong>{it.symbol}</strong>
                          </td>
                          <td>${it.price.toFixed(2)}</td>
                          <td>
                            <span className={`tag ${it.above_sma50 ? "bull" : "neutral"}`}>
                              {it.above_sma50 ? "50↑" : "50↓"}
                            </span>{" "}
                            <span className={`tag ${it.above_sma200 ? "bull" : "bear"}`}>
                              {it.above_sma200 ? "200↑" : "200↓"}
                            </span>
                          </td>
                          <td>
                            <div className="lt-mom-cell">
                              <div className="lt-mom-track">
                                <div
                                  className="lt-mom-fill"
                                  style={{
                                    width: `${barW}%`,
                                    background: it.return_120d_pct >= 0 ? "#22c55e" : "#ef4444",
                                  }}
                                />
                              </div>
                              <span className={it.return_120d_pct >= 0 ? "pos-text" : "neg-text"}>
                                {it.return_120d_pct >= 0 ? "+" : ""}
                                {it.return_120d_pct.toFixed(1)}%
                              </span>
                            </div>
                          </td>
                          <td className={vr.cls}>
                            {it.volatility_60d_pct.toFixed(0)}% {vr.label}
                          </td>
                          <td className={it.drawdown_52w_pct <= -20 ? "warn-text" : ""}>
                            {it.drawdown_52w_pct.toFixed(1)}%
                          </td>
                          <td>
                            <span
                              className={`tag ${
                                it.excluded
                                  ? "alert"
                                  : it.selected
                                    ? "bull"
                                    : it.status_tag.includes("坑底")
                                      ? "grade-b"
                                      : it.status_tag.includes("返场")
                                        ? "grade-a"
                                        : it.status_tag.includes("待换马")
                                          ? "bear"
                                          : "neutral"
                              }`}
                            >
                              {it.status_tag}
                            </span>
                          </td>
                          <td>{weightText}</td>
                          <td>
                            {it.current_shares > 0
                              ? `${it.current_shares}股 ($${it.current_usd.toFixed(0)})`
                              : "—"}
                          </td>
                          <td>
                            {viewMode === "pit" && it.is_pit_candidate && !it.excluded ? (
                              <span className="tag grade-b">坑底买 {it.pit_shares}股</span>
                            ) : (
                              <span
                                className={`tag ${
                                  it.action_label.includes("买") || it.action_label.includes("加")
                                    ? "bull"
                                    : it.action_label.includes("清仓") || it.action_label.includes("减")
                                      ? "bear"
                                      : it.action_label.includes("返场")
                                        ? "grade-a"
                                        : "neutral"
                                }`}
                              >
                                {it.action_label}
                              </span>
                            )}
                          </td>
                          <td onClick={(e) => e.stopPropagation()}>
                            <button
                              type="button"
                              className={`action-btn lt-excl-btn ${it.excluded ? "is-excluded" : ""}`}
                              disabled={savingUniverse}
                              onClick={() => void handleToggleExclude(it.symbol)}
                              title="一票否决排雷：营收萎缩或财务造假时暂停入选"
                            >
                              {it.excluded ? "恢复" : "排雷"}
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { cockpitApi } from "./api/client";
import { CleanKlineChart } from "./components/CleanKlineChart";
import { LongtermDashboardModal } from "./components/LongtermDashboardModal";
import { MarketPulseBar } from "./components/MarketPulseBar";
import { TacticalTables } from "./components/TacticalTables";
import { TopToolbar } from "./components/TopToolbar";
import { WatchlistSidebar, type WatchGroupKind } from "./components/WatchlistSidebar";
import type {
  BarsResponse,
  ChartOverlays,
  HealthStatus,
  LongtermRotationResponse,
  MarketPulse,
  OptionTableResponse,
  PortfolioSnapshot,
  RightTabId,
  StopMonitorConfigUpdatePayload,
  StopMonitorRulePayload,
  StopMonitorSnapshot,
  StrategySignal,
  SwingRadarResponse,
  SwingStrategyId,
  WatchlistResponse,
} from "./types/cockpit";

function playAlertBeep() {
  try {
    const AudioCtx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    [0, 0.22, 0.44].forEach((offset) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "triangle";
      osc.frequency.value = 880;
      gain.gain.setValueAtTime(0.18, ctx.currentTime + offset);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + offset + 0.18);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(ctx.currentTime + offset);
      osc.stop(ctx.currentTime + offset + 0.19);
    });
  } catch {
    // 浏览器未交互前可能禁止自动播放，静默忽略
  }
}

export default function App() {
  const [symbol, setSymbol] = useState("SPY");
  const [timeframe, setTimeframe] = useState("5m");
  const [rightTab, setRightTab] = useState<RightTabId>("intraday");
  const [swingStrategy, setSwingStrategy] = useState<SwingStrategyId>("combo_a");
  const [selectedExpiry, setSelectedExpiry] = useState("nearest");
  const [optionBudget, setOptionBudget] = useState(200);
  const [overlays, setOverlays] = useState<ChartOverlays>({
    vwap: true,
    ema20: true,
    ema: false,
    sma: false,
    keyLevels: true,
    strategyMarkers: true,
    positionLines: true,
    optionWallLines: false,
  });

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [connecting, setConnecting] = useState(false);
  const [watchlist, setWatchlist] = useState<WatchlistResponse | null>(null);
  const [portfolio, setPortfolio] = useState<PortfolioSnapshot | null>(null);
  const [stopMonitor, setStopMonitor] = useState<StopMonitorSnapshot | null>(null);
  const seenAlertIdsRef = useRef<Set<string>>(new Set());
  const [pulse, setPulse] = useState<MarketPulse | null>(null);
  const [bars, setBars] = useState<BarsResponse | null>(null);
  const [livePrice, setLivePrice] = useState<number | null>(null);
  const [optionTable, setOptionTable] = useState<OptionTableResponse | null>(null);
  const [intradaySignal, setIntradaySignal] = useState<StrategySignal | null>(null);
  const [swingRadar, setSwingRadar] = useState<SwingRadarResponse | null>(null);
  const [scanningSwing, setScanningSwing] = useState(false);
  const [swingScannedAt, setSwingScannedAt] = useState<string | null>(null);
  const [longterm, setLongterm] = useState<LongtermRotationResponse | null>(null);
  const [longtermModalOpen, setLongtermModalOpen] = useState(false);
  const [autoCheckUniverse, setAutoCheckUniverse] = useState(false);
  const [loadingChart, setLoadingChart] = useState(false);

  const loadGlobal = useCallback(async () => {
    try {
      const [h, wl, pf, mp, sm] = await Promise.all([
        cockpitApi.health(),
        cockpitApi.watchlist(),
        cockpitApi.portfolio(),
        cockpitApi.marketPulse(),
        cockpitApi.stopMonitor(),
      ]);
      setHealth(h);
      setWatchlist(wl);
      setPortfolio(pf);
      setPulse(mp);
      setStopMonitor(sm);
    } catch (err) {
      console.error("加载全局状态失败:", err);
    }
  }, []);

  // K 线独立极速加载（不被期权 2 秒采样阻塞）
  const loadBarsOnly = useCallback(
    async (sym: string, tf: string, strat: SwingStrategyId, silent = false) => {
      if (!silent) setLoadingChart(true);
      try {
        const b = await cockpitApi.bars(sym, tf, strat);
        setBars(b);
      } catch (err) {
        console.error("加载 K 线失败:", err);
      } finally {
        if (!silent) setLoadingChart(false);
      }
    },
    [],
  );

  const loadOptionsAndStrategy = useCallback(
    async (sym: string, tf: string, expiry: string, budget: number) => {
      try {
        const [opt, sig] = await Promise.all([
          cockpitApi.optionTable(sym, expiry, budget),
          cockpitApi.intradayStrategy(sym, tf, expiry, budget),
        ]);
        setOptionTable(opt);
        setIntradaySignal(sig);
        if (expiry === "nearest" && opt.selected_expiry) {
          setSelectedExpiry(opt.selected_expiry);
        }
      } catch (err) {
        console.error("加载期权与策略失败:", err);
      }
    },
    [],
  );

  const loadSwingRadar = useCallback(
    async (strat?: SwingStrategyId) => {
      const targetStrat = strat ?? swingStrategy;
      setScanningSwing(true);
      try {
        const res = await cockpitApi.swingRadar(targetStrat);
        setSwingRadar(res);
        setSwingScannedAt(
          new Date().toLocaleTimeString("zh-CN", { hour12: false }),
        );
      } catch (err) {
        console.error("加载波段雷达失败:", err);
      } finally {
        setScanningSwing(false);
      }
    },
    [swingStrategy],
  );

  const loadLongterm = useCallback(async (capitalBase?: number) => {
    try {
      const res = await cockpitApi.longtermRotation(capitalBase);
      setLongterm(res);
    } catch (err) {
      console.error("加载长线轮动表失败:", err);
    }
  }, []);

  const handleApplyLongtermUniverse = useCallback(
    async (universe: string[], excluded: string[]) => {
      const updated = await cockpitApi.updateLongtermUniverse(universe, excluded);
      setLongterm(updated);
      setWatchlist((prev) =>
        prev ? { ...prev, longterm: updated.universe } : prev,
      );
    },
    [],
  );

  useEffect(() => {
    void loadGlobal();
  }, [loadGlobal]);

  // 24h 移动止损监护状态 5 秒轮询：新警报到达时立即蜂鸣提示
  useEffect(() => {
    let cancelled = false;
    const poll = async () => {
      try {
        const sm = await cockpitApi.stopMonitor();
        if (cancelled) return;
        setStopMonitor(sm);
        let hasNew = false;
        for (const ev of sm.active_alerts) {
          if (!seenAlertIdsRef.current.has(ev.event_id)) {
            seenAlertIdsRef.current.add(ev.event_id);
            hasNew = true;
          }
        }
        if (hasNew) {
          playAlertBeep();
        }
      } catch {
        // 静默忽略偶发网络抖动
      }
    };
    const timer = window.setInterval(() => void poll(), 5000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, []);

  // 切换标的、周期或波段策略时：先秒出 K 线，并重置 livePrice
  useEffect(() => {
    setLivePrice(null);
    void loadBarsOnly(symbol, timeframe, swingStrategy);
  }, [symbol, timeframe, swingStrategy, loadBarsOnly]);

  // 独立加载期权表格与 0DTE 雷达信号
  useEffect(() => {
    void loadOptionsAndStrategy(symbol, timeframe, selectedExpiry, optionBudget);
  }, [symbol, timeframe, selectedExpiry, optionBudget, loadOptionsAndStrategy]);

  // 长桥或 TWS 已连接时：1 秒级实时价格跳动 + 15 秒 K 线柱同步 + 20 秒盘面脉搏刷新
  const liveFeedActive = Boolean(health?.tws_connected || bars?.source === "longbridge");
  useEffect(() => {
    if (!liveFeedActive) return;
    let cancelled = false;
    const tick = async () => {
      try {
        const q = await cockpitApi.quote(symbol);
        if (!cancelled && q.price != null) {
          setLivePrice(q.price);
        }
      } catch {
        // 忽略偶发超时
      }
    };
    void tick();
    const quoteTimer = window.setInterval(() => void tick(), 1000);
    const barTimer = window.setInterval(
      () => void loadBarsOnly(symbol, timeframe, swingStrategy, true),
      15000,
    );
    const pulseTimer = window.setInterval(() => {
      void cockpitApi.marketPulse().then((mp) => {
        if (!cancelled) setPulse(mp);
      }).catch(() => {});
    }, 20000);

    return () => {
      cancelled = true;
      window.clearInterval(quoteTimer);
      window.clearInterval(barTimer);
      window.clearInterval(pulseTimer);
    };
  }, [liveFeedActive, symbol, timeframe, swingStrategy, loadBarsOnly]);

  const activePosition = useMemo(() => {
    return (
      portfolio?.positions.find((p) => p.symbol === symbol && p.sec_type === "STK") ?? null
    );
  }, [portfolio, symbol]);

  const activeOptionPositions = useMemo(() => {
    return (
      portfolio?.positions.filter((p) => p.symbol === symbol && p.sec_type === "OPT") ?? []
    );
  }, [portfolio, symbol]);

  const applyTimeframeWithStrategy = useCallback(
    (tf: string, targetTab?: RightTabId) => {
      setTimeframe(tf);
      if (tf === "1D") {
        // 切到 1D 时默认自动开启波段双核策略信号 + 20EMA + 50/200SMA + 关键位标尺，并切到波段 1D 面板
        setOverlays((prev) => ({
          ...prev,
          strategyMarkers: true,
          ema20: true,
          sma: true,
          keyLevels: true,
        }));
        setRightTab(targetTab ?? "swing");
        if (!swingRadar) {
          void loadSwingRadar();
        }
      } else if (tf === "1m" || tf === "5m") {
        if (targetTab) setRightTab(targetTab);
        else setRightTab((cur) => (cur === "swing" ? "intraday" : cur));
      } else if (targetTab) {
        setRightTab(targetTab);
      }
    },
    [swingRadar, loadSwingRadar],
  );

  const handleSelectSymbol = (sym: string, preferredTimeframe?: string) => {
    setSymbol(sym);
    setSelectedExpiry("nearest");
    if (preferredTimeframe) {
      applyTimeframeWithStrategy(preferredTimeframe);
    }
  };

  const handleSelectWatchlistSymbol = (sym: string, group?: WatchGroupKind) => {
    setSymbol(sym);
    setSelectedExpiry("nearest");
    if (group === "swing") {
      applyTimeframeWithStrategy("1D", "swing");
    } else if (group === "intraday") {
      applyTimeframeWithStrategy(timeframe === "1D" ? "5m" : timeframe, "intraday");
    } else if (group === "positions") {
      setRightTab("portfolio");
    } else if (group === "longterm") {
      applyTimeframeWithStrategy("1D", "longterm");
      if (!longterm) void loadLongterm();
    }
  };

  const handleSelectLongtermSymbol = (sym: string) => {
    setSymbol(sym);
    setSelectedExpiry("nearest");
    applyTimeframeWithStrategy("1D", "longterm");
  };

  const handleOpenLongtermModal = (autoCheck = false) => {
    setAutoCheckUniverse(autoCheck);
    setLongtermModalOpen(true);
    if (!longterm) {
      void loadLongterm();
    }
  };

  const handleConnectTws = async (port: number) => {
    setConnecting(true);
    try {
      const h = await cockpitApi.connectTws("127.0.0.1", port);
      setHealth(h);
      await loadGlobal();
      await loadBarsOnly(symbol, timeframe, swingStrategy);
      await loadOptionsAndStrategy(symbol, timeframe, "nearest", optionBudget);
    } finally {
      setConnecting(false);
    }
  };

  const handleChangeSwingStrategy = useCallback(
    (strat: SwingStrategyId) => {
      setSwingStrategy(strat);
      if (timeframe !== "1D") {
        setTimeframe("1D");
        setOverlays((prev) => ({
          ...prev,
          strategyMarkers: true,
          ema20: true,
          sma: true,
          keyLevels: true,
        }));
      }
      void loadSwingRadar(strat);
    },
    [timeframe, loadSwingRadar],
  );

  const handleDisconnectTws = async () => {
    const h = await cockpitApi.disconnectTws();
    setHealth(h);
    await loadGlobal();
  };

  const handleUpdateWatchlist = async (intraday: string[], swing: string[]) => {
    // 乐观更新：0 毫秒即时响应界面，后台异步持久化
    setWatchlist((prev) => ({
      intraday,
      swing,
      longterm: prev?.longterm ?? [],
      positions: prev?.positions ?? [],
    }));
    const updated = await cockpitApi.updateWatchlist(intraday, swing);
    setWatchlist(updated);
  };

  const handleCheckStopMonitor = async () => {
    const sm = await cockpitApi.checkStopMonitor();
    setStopMonitor(sm);
  };

  const handleUpdateStopConfig = async (payload: StopMonitorConfigUpdatePayload) => {
    const sm = await cockpitApi.updateStopMonitorConfig(payload);
    setStopMonitor(sm);
  };

  const handleAddStopRule = async (payload: StopMonitorRulePayload) => {
    const sm = await cockpitApi.addStopMonitorRule(payload);
    setStopMonitor(sm);
  };

  const handleDeleteStopRule = async (ruleId: string) => {
    const sm = await cockpitApi.deleteStopMonitorRule(ruleId);
    setStopMonitor(sm);
  };

  const handleAckStopAlert = async (ruleId?: string) => {
    const sm = await cockpitApi.ackStopMonitor(ruleId);
    setStopMonitor(sm);
  };

  const handleTestStopPush = async () => {
    return cockpitApi.testStopMonitor();
  };

  const handleSyncStopGist = async () => {
    const res = await cockpitApi.pushStopMonitorGist();
    const sm = await cockpitApi.stopMonitor();
    setStopMonitor(sm);
    return res;
  };

  return (
    <div className="cockpit-root">
      <TopToolbar
        symbol={symbol}
        timeframe={timeframe}
        overlays={overlays}
        health={health}
        connecting={connecting}
        onSelectSymbol={handleSelectSymbol}
        onSelectTimeframe={(tf) => applyTimeframeWithStrategy(tf)}
        onToggleOverlay={(key) => setOverlays((prev) => ({ ...prev, [key]: !prev[key] }))}
        onConnectTws={handleConnectTws}
        onDisconnectTws={handleDisconnectTws}
        onRefresh={() => {
          void loadGlobal();
          void loadBarsOnly(symbol, timeframe, swingStrategy);
          void loadOptionsAndStrategy(symbol, timeframe, selectedExpiry, optionBudget);
        }}
      />
      {(stopMonitor?.active_alerts.length ?? 0) > 0 && (
        <div
          style={{
            background: "linear-gradient(90deg, #7f1d1d, #991b1b)",
            color: "#fef2f2",
            padding: "6px 14px",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 12,
            fontSize: 12,
            borderBottom: "1px solid #ef4444",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <strong>🚨 移动止损警报 ({stopMonitor!.active_alerts.length})</strong>
            {stopMonitor!.active_alerts.slice(0, 2).map((ev) => {
              const cmpOp = ev.side === "SHORT" ? "≥" : "≤";
              const actionHint =
                ev.ib_protected_now && ev.coverage_status === "FULL"
                  ? "IB 已有整仓保护，请先核对成交勿重复下单"
                  : ev.ib_protected_now && ev.coverage_status === "PARTIAL"
                    ? `IB 仅部分保护，核对后仅平裸露仓位（参考限价 $${ev.suggested_limit.toFixed(2)}）`
                    : `建议限价 $${ev.suggested_limit.toFixed(2)}`;
              return (
                <span key={ev.event_id}>
                  <strong>{ev.symbol}</strong> [{ev.session}] 现价 ${ev.price.toFixed(2)} {cmpOp} 止损 $
                  {ev.stop_price.toFixed(2)}（{actionHint}）
                </span>
              );
            })}
          </div>
          <div className="inline-controls">
            <button
              type="button"
              className="action-btn"
              onClick={() => {
                handleSelectSymbol(stopMonitor!.active_alerts[0].symbol);
                setRightTab("portfolio");
              }}
            >
              查看标的
            </button>
            <button
              type="button"
              className="action-btn"
              onClick={() => void handleAckStopAlert()}
            >
              已处理 / 静默
            </button>
          </div>
        </div>
      )}
      <div className="workspace-body">
        <WatchlistSidebar
          activeSymbol={symbol}
          watchlist={watchlist}
          portfolio={portfolio}
          onSelect={handleSelectWatchlistSymbol}
          onUpdateWatchlist={handleUpdateWatchlist}
        />
        <CleanKlineChart
          data={bars}
          livePrice={livePrice}
          overlays={overlays}
          position={activePosition}
          optionPositions={activeOptionPositions}
          optionSummary={optionTable?.summary ?? null}
          loading={loadingChart}
        />
        <TacticalTables
          activeTab={rightTab}
          onChangeTab={setRightTab}
          symbol={symbol}
          spotPrice={livePrice ?? bars?.last_price ?? null}
          optionTable={optionTable}
          intradaySignal={intradaySignal}
          portfolio={portfolio}
          stopMonitor={stopMonitor}
          swingRadar={swingRadar}
          swingStrategy={swingStrategy}
          onChangeSwingStrategy={handleChangeSwingStrategy}
          currentTrades={bars?.strategy_trades ?? []}
          scanningSwing={scanningSwing}
          swingScannedAt={swingScannedAt}
          longterm={longterm}
          selectedExpiry={selectedExpiry}
          optionBudget={optionBudget}
          onChangeExpiry={setSelectedExpiry}
          onChangeBudget={setOptionBudget}
          onSelectSymbol={handleSelectSymbol}
          onSelectLongtermSymbol={handleSelectLongtermSymbol}
          onOpenLongtermModal={handleOpenLongtermModal}
          onRefreshSwing={() => void loadSwingRadar()}
          onRefreshLongterm={() => void loadLongterm()}
          onCheckStopMonitor={handleCheckStopMonitor}
          onUpdateStopConfig={handleUpdateStopConfig}
          onAddStopRule={handleAddStopRule}
          onDeleteStopRule={handleDeleteStopRule}
          onAckStopAlert={handleAckStopAlert}
          onTestStopPush={handleTestStopPush}
          onSyncStopGist={handleSyncStopGist}
        />
      </div>
      <MarketPulseBar pulse={pulse} onSelectSymbol={handleSelectSymbol} />
      <LongtermDashboardModal
        open={longtermModalOpen}
        longterm={longterm}
        autoCheckOnOpen={autoCheckUniverse}
        onClose={() => {
          setLongtermModalOpen(false);
          setAutoCheckUniverse(false);
        }}
        onRefresh={(cap) => void loadLongterm(cap)}
        onApplyUniverse={handleApplyLongtermUniverse}
        onSelectSymbol={handleSelectLongtermSymbol}
      />
    </div>
  );
}

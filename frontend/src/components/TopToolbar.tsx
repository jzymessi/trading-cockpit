import { useState, type FormEvent } from "react";
import type { ChartOverlays, HealthStatus } from "../types/cockpit";

const TIMEFRAMES = ["1m", "5m", "15m", "1H", "1D"] as const;

interface TopToolbarProps {
  symbol: string;
  timeframe: string;
  overlays: ChartOverlays;
  health: HealthStatus | null;
  connecting: boolean;
  onSelectSymbol: (sym: string) => void;
  onSelectTimeframe: (tf: string) => void;
  onToggleOverlay: (key: keyof ChartOverlays) => void;
  onConnectTws: (port: number) => void;
  onDisconnectTws: () => void;
  onRefresh: () => void;
}

export function TopToolbar({
  symbol,
  timeframe,
  overlays,
  health,
  connecting,
  onSelectSymbol,
  onSelectTimeframe,
  onToggleOverlay,
  onConnectTws,
  onDisconnectTws,
  onRefresh,
}: TopToolbarProps) {
  const [query, setQuery] = useState("");
  const [portText, setPortText] = useState(String(health?.tws_port ?? 7496));

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const cleaned = query.trim().toUpperCase();
    if (cleaned) {
      onSelectSymbol(cleaned);
      setQuery("");
    }
  };

  return (
    <header className="topbar">
      <div className="topbar-left">
        <div className="brand">
          TRADING COCKPIT<span>READ-ONLY</span>
        </div>
        <form className="search-box" onSubmit={handleSubmit}>
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={`切换代码 (${symbol})`}
            aria-label="切换股票代码"
          />
        </form>
        <div className="pill-group" role="group" aria-label="K线周期">
          {TIMEFRAMES.map((tf) => (
            <button
              key={tf}
              type="button"
              className={`pill-btn ${timeframe === tf ? "active" : ""}`}
              onClick={() => onSelectTimeframe(tf)}
            >
              {tf}
            </button>
          ))}
        </div>
      </div>

      <div className="topbar-center">
        <button
          type="button"
          className={`toggle-btn ${overlays.vwap ? "on" : ""}`}
          onClick={() => onToggleOverlay("vwap")}
        >
          VWAP
        </button>
        <button
          type="button"
          className={`toggle-btn ${overlays.ema20 ? "on" : ""}`}
          onClick={() => onToggleOverlay("ema20")}
          title="Al Brooks 核心 20 EMA 均线"
        >
          20 EMA
        </button>
        <button
          type="button"
          className={`toggle-btn ${overlays.ema ? "on" : ""}`}
          onClick={() => onToggleOverlay("ema")}
        >
          9/21 EMA
        </button>
        <button
          type="button"
          className={`toggle-btn ${overlays.sma ? "on" : ""}`}
          onClick={() => onToggleOverlay("sma")}
        >
          50/200 SMA
        </button>
        <button
          type="button"
          className={`toggle-btn ${overlays.keyLevels ? "on" : ""}`}
          onClick={() => onToggleOverlay("keyLevels")}
          title="在右侧以干净虚线标尺显示 ORB高/低、盘前高、5mE9、15mE9、5mATR跟"
        >
          关键位标尺
        </button>
        <button
          type="button"
          className={`toggle-btn ${overlays.strategyMarkers ? "on" : ""}`}
          onClick={() => onToggleOverlay("strategyMarkers")}
          title="在 K 线上标注历史及当前 Volman 蓄力盒 (BU) 与突破回踩颈线 (BOPB) 多空信号"
        >
          策略信号
        </button>
        <button
          type="button"
          className={`toggle-btn ${overlays.positionLines ? "on" : ""}`}
          onClick={() => onToggleOverlay("positionLines")}
        >
          持仓/止损线
        </button>
        <button
          type="button"
          className={`toggle-btn ${overlays.optionWallLines ? "on" : ""}`}
          onClick={() => onToggleOverlay("optionWallLines")}
          title="默认关闭，按需在主图叠加期权 Call/Put Wall 参考虚线"
        >
          期权墙线
        </button>
        <button type="button" className="action-btn" onClick={onRefresh}>
          刷新
        </button>
      </div>

      <div className="topbar-right tws-control">
        <span className={`status-badge ${health?.tws_connected ? "live" : "demo"}`}>
          ● {health?.tws_connected ? `TWS LIVE :${health.tws_port}` : "离线演示"}
        </span>
        {!health?.tws_connected ? (
          <>
            <input
              className="tws-port-input"
              value={portText}
              onChange={(e) => setPortText(e.target.value)}
              title="TWS / IB Gateway 端口（模拟 7497 / 实盘 7496 / Gateway 4001）"
            />
            <button
              type="button"
              className="action-btn"
              disabled={connecting}
              onClick={() => onConnectTws(Number(portText) || 7496)}
            >
              {connecting ? "连接中…" : "连接 TWS"}
            </button>
          </>
        ) : (
          <button type="button" className="action-btn" onClick={onDisconnectTws}>
            断开
          </button>
        )}
      </div>
    </header>
  );
}

import type { MarketPulse } from "../types/cockpit";

interface MarketPulseBarProps {
  pulse: MarketPulse | null;
  onSelectSymbol: (sym: string) => void;
}

export function MarketPulseBar({ pulse, onSelectSymbol }: MarketPulseBarProps) {
  if (!pulse) {
    return (
      <footer className="pulse-bar">
        <span style={{ color: "var(--subtle)" }}>盘面脉搏加载中…</span>
      </footer>
    );
  }

  const regimeClass =
    pulse.regime_score >= 25
      ? "pulse-pill bull"
      : pulse.regime_score <= -25
        ? "pulse-pill bear"
        : "pulse-pill neutral";

  return (
    <footer className="pulse-bar">
      <div className="pulse-items">
        <button
          type="button"
          className="pulse-link"
          onClick={() => onSelectSymbol("QQQ")}
        >
          <strong>QQQ</strong> ${pulse.qqq_price.toFixed(2)}{" "}
          <span className={pulse.qqq_change_pct >= 0 ? "pos-text" : "neg-text"}>
            {pulse.qqq_change_pct >= 0 ? "+" : ""}
            {pulse.qqq_change_pct.toFixed(2)}%
          </span>
        </button>

        <span className="pulse-sep">|</span>

        <span className="pulse-label">⚡ 盘面脉搏</span>
        <span className={regimeClass}>
          {pulse.regime_label} ({pulse.regime_score >= 0 ? "+" : ""}
          {pulse.regime_score})
        </span>

        <span className="pulse-sep">|</span>

        <span>
          VWAP{" "}
          <strong className={pulse.vwap_dist_pct >= 0 ? "pos-text" : "neg-text"}>
            {pulse.vwap_dist_pct >= 0 ? "+" : ""}
            {pulse.vwap_dist_pct.toFixed(2)}%
          </strong>
        </span>

        <span className="pulse-sep">|</span>

        <span>
          VIX <strong style={{ color: "var(--accent)" }}>{pulse.vix?.toFixed(1) ?? "—"}</strong>
        </span>

        <span className="pulse-sep">|</span>

        <span>
          Mag7{" "}
          <strong className={pulse.mag7_up >= 4 ? "pos-text" : "neg-text"}>
            {pulse.mag7_up}/{pulse.mag7_total}↑
          </strong>
        </span>

        <span className="pulse-sep">|</span>

        <button
          type="button"
          className="pulse-link"
          onClick={() => onSelectSymbol(pulse.leader_symbol)}
        >
          领涨 <strong>{pulse.leader_symbol}</strong>{" "}
          <span className={pulse.leader_change_pct >= 0 ? "pos-text" : "neg-text"}>
            {pulse.leader_change_pct >= 0 ? "+" : ""}
            {pulse.leader_change_pct.toFixed(2)}%
          </span>
        </button>
      </div>
      <div className="pulse-source">
        {pulse.source === "ibkr" ? "IBKR LIVE" : "DEMO"}
      </div>
    </footer>
  );
}

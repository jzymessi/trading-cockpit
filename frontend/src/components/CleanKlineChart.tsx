import { useEffect, useRef, useState } from "react";
import {
  CandlestickSeries,
  ColorType,
  createChart,
  createSeriesMarkers,
  HistogramSeries,
  LineSeries,
  LineStyle,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import type {
  Bar,
  BarsResponse,
  ChartOverlays,
  OptionWallSummary,
  PositionItem,
  StrategyTradeSegment,
} from "../types/cockpit";

interface CleanKlineChartProps {
  data: BarsResponse | null;
  livePrice: number | null;
  overlays: ChartOverlays;
  position: PositionItem | null;
  optionPositions: PositionItem[];
  optionSummary: OptionWallSummary | null;
  loading: boolean;
}

const NY_TIME_FMT = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const NY_DATETIME_FMT = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const NY_DATE_FMT = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  month: "2-digit",
  day: "2-digit",
});

function formatExpiryShort(expiry: string | null): string {
  if (!expiry || expiry.length < 8) return "";
  return `${expiry.slice(4, 6)}/${expiry.slice(6, 8)}`;
}

export function CleanKlineChart({
  data,
  livePrice,
  overlays,
  position,
  optionPositions,
  optionSummary,
  loading,
}: CleanKlineChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const lastBarRef = useRef<Bar | null>(null);
  const lastViewKeyRef = useRef<string>("");
  const [hoveredTrade, setHoveredTrade] = useState<StrategyTradeSegment | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;

    const chart = createChart(el, {
      layout: {
        background: { type: ColorType.Solid, color: "#141417" },
        textColor: "#94909e",
        fontSize: 11,
      },
      grid: {
        vertLines: { color: "rgba(47, 45, 56, 0.5)" },
        horzLines: { color: "rgba(47, 45, 56, 0.5)" },
      },
      crosshair: { mode: 1 },
      rightPriceScale: { borderColor: "#2f2d38" },
      timeScale: {
        borderColor: "#2f2d38",
        timeVisible: true,
        secondsVisible: false,
      },
    });
    chartRef.current = chart;

    const ro = new ResizeObserver(() => {
      if (el.clientWidth > 0 && el.clientHeight > 0) {
        chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
      }
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      chart.remove();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const el = containerRef.current;
    if (!el || !data || data.bars.length === 0) return;

    const viewKey = `${data.symbol}:${data.timeframe}`;
    const isSameView = lastViewKeyRef.current === viewKey;
    const savedLogicalRange = isSameView
      ? chartRef.current?.timeScale().getVisibleLogicalRange() ?? null
      : null;

    // 每次切换数据/开关时重建干净系列，避免残留旧价格线
    if (chartRef.current) {
      chartRef.current.remove();
    }
    const chart = createChart(el, {
      width: el.clientWidth,
      height: el.clientHeight,
      layout: {
        background: { type: ColorType.Solid, color: "#141417" },
        textColor: "#94909e",
        fontSize: 11,
      },
      localization: {
        timeFormatter: (ts: number) => {
          const d = new Date(ts * 1000);
          return data.timeframe === "1D" ? NY_DATE_FMT.format(d) : `${NY_DATETIME_FMT.format(d)} ET`;
        },
      },
      grid: {
        vertLines: { color: "rgba(47, 45, 56, 0.5)" },
        horzLines: { color: "rgba(47, 45, 56, 0.5)" },
      },
      crosshair: { mode: 1 },
      rightPriceScale: { borderColor: "#2f2d38" },
      timeScale: {
        borderColor: "#2f2d38",
        timeVisible: data.timeframe !== "1D",
        secondsVisible: false,
        tickMarkFormatter: (ts: number) => {
          const d = new Date(ts * 1000);
          return data.timeframe === "1D" ? NY_DATE_FMT.format(d) : NY_TIME_FMT.format(d);
        },
      },
    });
    chartRef.current = chart;

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: "#22c55e",
      downColor: "#ef4444",
      borderUpColor: "#22c55e",
      borderDownColor: "#ef4444",
      wickUpColor: "#22c55e",
      wickDownColor: "#ef4444",
    });
    candleSeriesRef.current = candleSeries;
    lastBarRef.current = { ...data.bars[data.bars.length - 1] };
    candleSeries.setData(
      data.bars.map((b) => ({
        time: b.time as UTCTimestamp,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      })),
    );

    if (overlays.strategyMarkers && data.strategy_markers?.length > 0) {
      createSeriesMarkers(
        candleSeries,
        data.strategy_markers.map((m) => ({
          time: m.time as UTCTimestamp,
          position: m.position,
          color: m.color,
          shape:
            m.shape ??
            (m.position === "aboveBar" ? ("arrowDown" as const) : ("arrowUp" as const)),
          text: m.label,
        })),
      );
    }

    // 绘制 TradingView 风格 [真实入场价 -> 真实出场价] 轨迹连线 + 持仓期动态止损阶梯线
    const trades = data.strategy_trades ?? [];
    if (overlays.strategyMarkers && trades.length > 0) {
      for (const seg of trades) {
        if (seg.entry_time < seg.exit_time) {
          const isWin = seg.status === "WIN";
          const isOpen = seg.status === "OPEN";
          const pathColor = isOpen
            ? "#38bdf8"
            : isWin
              ? "#22c55e"
              : seg.status === "BE"
                ? "#94a3b8"
                : "#f97316";
          const pathSeries = chart.addSeries(LineSeries, {
            color: pathColor,
            lineWidth: 2,
            lineStyle: isWin ? LineStyle.Solid : LineStyle.Dashed,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: true,
          });
          pathSeries.setData([
            { time: seg.entry_time as UTCTimestamp, value: seg.entry_price },
            { time: seg.exit_time as UTCTimestamp, value: seg.exit_price },
          ]);
        }

        // 去重同时间戳后绘制持仓期间的红色阶梯止损防线
        const uniqStops: Array<{ time: UTCTimestamp; value: number }> = [];
        for (const pt of seg.stop_points) {
          const t = pt.time as UTCTimestamp;
          if (uniqStops.length > 0 && uniqStops[uniqStops.length - 1].time === t) {
            uniqStops[uniqStops.length - 1].value = pt.value;
          } else {
            uniqStops.push({ time: t, value: pt.value });
          }
        }
        if (uniqStops.length >= 2) {
          const stopSeries = chart.addSeries(LineSeries, {
            color: "rgba(248, 113, 113, 0.72)",
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
          });
          stopSeries.setData(uniqStops);
        }
      }
    }

    setHoveredTrade(null);
    chart.subscribeCrosshairMove((param) => {
      if (!overlays.strategyMarkers || trades.length === 0 || typeof param.time !== "number") {
        setHoveredTrade(null);
        return;
      }
      const ts = param.time;
      const hit =
        trades.find((tr) => ts >= tr.entry_time && ts <= tr.exit_time) ?? null;
      setHoveredTrade(hit);
    });

    const volSeries = chart.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "",
    });
    volSeries.priceScale().applyOptions({
      scaleMargins: { top: 0.84, bottom: 0 },
    });
    volSeries.setData(
      data.bars.map((b) => ({
        time: b.time as UTCTimestamp,
        value: b.volume,
        color: b.close >= b.open ? "rgba(34, 197, 94, 0.25)" : "rgba(239, 68, 68, 0.25)",
      })),
    );

    const addLine = (points: Array<{ time: number; value: number }>, color: string, width: 1 | 2 = 1) => {
      if (points.length === 0) return;
      const s = chart.addSeries(LineSeries, {
        color,
        lineWidth: width,
        priceLineVisible: false,
        lastValueVisible: false,
      });
      s.setData(points.map((p) => ({ time: p.time as UTCTimestamp, value: p.value })));
    };

    if (overlays.vwap && data.vwap.length > 0) {
      // 按美东交易日 session 分段渲染，彻底避免跨日重置时画出垂直跳变竖线
      const segments: Array<Array<{ time: number; value: number }>> = [];
      let currentSession: string | null | undefined = undefined;
      for (const pt of data.vwap) {
        const sess = pt.session ?? "default";
        if (sess !== currentSession) {
          currentSession = sess;
          segments.push([pt]);
        } else {
          segments[segments.length - 1].push(pt);
        }
      }
      for (const seg of segments) {
        if (seg.length > 0) {
          addLine(seg, "#facc15", 2);
        }
      }
    }
    if (overlays.ema20 && data.ema20?.length > 0) {
      addLine(data.ema20, "#2dd4bf", 2);
    }
    if (overlays.ema) {
      addLine(data.ema9, "#38bdf8", 1);
      addLine(data.ema21, "#a855f7", 2);
    }
    if (overlays.sma) {
      addLine(data.sma50, "#f97316", 1);
      addLine(data.sma200, "#e2e8f0", 2);
    }

    if (overlays.positionLines && position) {
      candleSeries.createPriceLine({
        price: position.avg_cost,
        color: "#38bdf8",
        lineWidth: 1,
        lineStyle: LineStyle.Dashed,
        axisLabelVisible: true,
        title: `持仓成本 (${position.quantity})`,
      });
      if (position.stop_price) {
        candleSeries.createPriceLine({
          price: position.stop_price,
          color: "#ef4444",
          lineWidth: 2,
          lineStyle: LineStyle.Solid,
          axisLabelVisible: true,
          title: "IB STP 止损",
        });
      }
    }

    if (overlays.keyLevels && data.key_levels.length > 0) {
      for (const lv of data.key_levels) {
        candleSeries.createPriceLine({
          price: lv.price,
          color: lv.color,
          lineWidth: 1,
          lineStyle: lv.style === "solid" ? LineStyle.Solid : lv.style === "dotted" ? LineStyle.Dotted : LineStyle.Dashed,
          axisLabelVisible: true,
          title: lv.label,
        });
      }
    }

    if (overlays.optionWallLines && optionSummary) {
      if (optionSummary.call_wall) {
        candleSeries.createPriceLine({
          price: optionSummary.call_wall,
          color: "rgba(239, 68, 68, 0.75)",
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: "Call墙",
        });
      }
      if (optionSummary.put_wall) {
        candleSeries.createPriceLine({
          price: optionSummary.put_wall,
          color: "rgba(34, 197, 94, 0.75)",
          lineWidth: 1,
          lineStyle: LineStyle.Dashed,
          axisLabelVisible: true,
          title: "Put墙",
        });
      }
    }

    if (savedLogicalRange) {
      chart.timeScale().setVisibleLogicalRange(savedLogicalRange);
    } else {
      chart.timeScale().fitContent();
    }
    lastViewKeyRef.current = viewKey;
  }, [data, overlays, position, optionPositions, optionSummary]);

  // 1 秒级无闪烁实时跳动更新最后一根 K 线
  useEffect(() => {
    if (livePrice == null || !candleSeriesRef.current || !lastBarRef.current) return;
    const prev = lastBarRef.current;
    const updated: Bar = {
      ...prev,
      close: livePrice,
      high: Math.max(prev.high, livePrice),
      low: Math.min(prev.low, livePrice),
    };
    lastBarRef.current = updated;
    candleSeriesRef.current.update({
      time: updated.time as UTCTimestamp,
      open: updated.open,
      high: updated.high,
      low: updated.low,
      close: updated.close,
    });
  }, [livePrice]);

  const displayPrice = livePrice ?? data?.last_price ?? null;
  let changePct = data?.change_pct ?? 0;
  if (displayPrice != null && data?.last_price && data.last_price > 0 && livePrice != null) {
    // 根据实时价微调当日涨跌幅
    const baseOpen = data.last_price / (1 + (data.change_pct ?? 0) / 100);
    if (baseOpen > 0) {
      changePct = ((displayPrice - baseOpen) / baseOpen) * 100;
    }
  }

  return (
    <section className="chart-stage">
      <div className="chart-header-strip">
        <div className="chart-symbol-meta">
          <strong>{data?.symbol ?? "—"}</strong>
          <span>{data?.timeframe ?? ""}</span>
          {displayPrice != null && (
            <span className={changePct >= 0 ? "pos-text" : "neg-text"}>
              ${displayPrice.toFixed(2)} ({changePct >= 0 ? "+" : ""}
              {changePct.toFixed(2)}%)
            </span>
          )}
          {livePrice != null && <span className="tag bull">实时跳动</span>}
          {loading && <span className="warn-text">加载中…</span>}
          {hoveredTrade && (
            <span
              className={`tag ${
                hoveredTrade.status === "WIN"
                  ? "bull"
                  : hoveredTrade.status === "LOSS"
                    ? "alert"
                    : "neutral"
              }`}
              style={{ marginLeft: 6, fontWeight: 600 }}
            >
              [{hoveredTrade.setup} {hoveredTrade.side === "LONG" ? "多" : "空"}]{" "}
              {hoveredTrade.side === "LONG" ? "买" : "空"} ${hoveredTrade.entry_price.toFixed(2)} →{" "}
              {hoveredTrade.status === "OPEN" ? "现价" : "平"} ${hoveredTrade.exit_price.toFixed(2)} (
              {hoveredTrade.r_multiple >= 0 ? "+" : ""}
              {hoveredTrade.r_multiple.toFixed(1)}R) · 初始止损 $
              {hoveredTrade.initial_stop.toFixed(2)}
            </span>
          )}
        </div>
        <div style={{ color: "var(--subtle)", fontSize: "11px" }}>
          源: {data?.source?.toUpperCase() ?? "—"} · 美东时间 (ET)
        </div>
      </div>
      <div ref={containerRef} className="chart-canvas-wrap">
        {overlays.positionLines && optionPositions.length > 0 && (
          <div className="option-pos-badges">
            {optionPositions.map((op, i) => {
              const pnl = op.unrealized_pnl_pct;
              const isPos = (pnl ?? 0) >= 0;
              return (
                <div
                  key={`${op.symbol}-${op.expiry}-${op.strike}-${op.right}-${i}`}
                  className={`option-pos-pill ${isPos ? "up" : "down"}`}
                >
                  <span className="pill-dot" />
                  实盘 {op.symbol} {formatExpiryShort(op.expiry)} {op.strike}
                  {op.right} ×{op.quantity}{" "}
                  {pnl != null && (
                    <strong>
                      {pnl >= 0 ? "+" : ""}
                      {pnl.toFixed(1)}%
                    </strong>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}

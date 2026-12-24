"""高弹性成长股池 5 年真实日线回测：
对比：
1. Al Brooks 冠军 4 (H1+H2 + SMA50>200 + +1.5R保本 + 纯20EMA骑牛)
2. Qullamaggie / Minervini VCP 波动收缩放量突破 (+1.5R保本 + 20EMA骑牛)
3. Stockbee / Qullamaggie EP 催化剂跳空枢轴 (Gap>=8% + RVOL>=2.5 + LOD止损 + 20EMA骑牛)
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from cockpit.strategies.al_brooks import _atr, _ema
from backtest_daily_comparison import DailyTrade, _sma, fetch_yahoo_daily
from backtest_swing_championship import backtest_ab_combo


def backtest_vcp_breakout(symbol: str, bars: list[Bar], slip_pct: float = 0.0008) -> list[DailyTrade]:
    """Qullamaggie / Minervini 风格：第二阶段多头 + 波动收缩(紧致旗形) + 放量突破前10日高点 + 极窄止损 + 20EMA骑牛。"""
    if len(bars) < 210:
        return []
    closes = [b.close for b in bars]
    vols = [b.volume for b in bars]
    ema10 = _ema(closes, 10)
    ema20 = _ema(closes, 20)
    sma50 = _sma(closes, 50)
    sma200 = _sma(closes, 200)
    vol20 = _sma(vols, 20)
    atr14 = _atr(bars, 14)

    trades: list[DailyTrade] = []
    in_trade = False
    entry_px = stop_px = risk_r = 0.0
    be_moved = False
    entry_idx = entry_year = 0

    for i in range(201, len(bars)):
        b = bars[i]
        e20 = ema20[i]
        if in_trade:
            if b.low <= stop_px:
                raw_ex = min(b.open, stop_px) if b.open < stop_px else stop_px
                ex = raw_ex * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(symbol, "VCP收缩突破", "VCP", entry_year, round(pnl_r, 3), i - entry_idx, "STOP" if not be_moved else "BE")
                )
                in_trade = False
                continue
            if not be_moved and b.high >= entry_px + 1.5 * risk_r:
                be_moved = True
                stop_px = entry_px
            if be_moved and e20 is not None and b.close < e20:
                ex = b.close * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(symbol, "VCP收缩突破", "VCP", entry_year, round(pnl_r, 3), i - entry_idx, "TRAIL_20EMA")
                )
                in_trade = False
            continue

        # 用昨日 (i-1) 收盘确认是否进入紧致收缩旗形，当日 (i) 突破前10日高点触发
        p = i - 1
        pb = bars[p]
        e10p, e20p, s50p, s200p, v20p, atrp = ema10[p], ema20[p], sma50[p], sma200[p], vol20[p], atr14[p]
        if None in (e10p, e20p, s50p, s200p, v20p, atrp) or atrp <= 0:
            continue
        assert e10p and e20p and s50p and s200p and v20p and atrp

        # Stage 2 趋势模板：50 > 200 且 200 向上，价格在 50 上方且近 52W 高点 25% 内
        s200_prev20 = sma200[p - 20]
        if s200_prev20 is None or not (pb.close > s50p and s50p > s200p and s200p >= s200_prev20):
            continue
        high_252 = max(x.high for x in bars[max(0, p - 250) : p + 1])
        if pb.close < high_252 * 0.75:
            continue

        # 波动率收缩：近 5 日最高-最低区间 <= 近 20 日区间的 55%，且贴近 10/20EMA
        win5 = bars[p - 4 : p + 1]
        win20 = bars[p - 19 : p + 1]
        rng5 = (max(x.high for x in win5) - min(x.low for x in win5)) / pb.close
        rng20 = (max(x.high for x in win20) - min(x.low for x in win20)) / pb.close
        if rng20 <= 0.04 or rng5 > rng20 * 0.58 or rng5 > 0.11:
            continue
        if abs(pb.close - e20p) / pb.close > 0.08:
            continue

        pivot = max(x.high for x in bars[p - 9 : p + 1])
        # 当日放量突破 pivot
        if b.high > pivot and b.close > pivot and b.volume >= v20p * 1.25:
            fill_px = max(b.open, pivot) * (1 + slip_pct)
            # Qullamaggie 极窄止损：当日最低点 LOD（上限 1.2*ATR）
            stop = max(b.low * 0.997, fill_px - 1.2 * atrp)
            r_dist = fill_px - stop
            if r_dist <= 0 or r_dist / fill_px < 0.015 or r_dist / fill_px > 0.09:
                continue
            yr = datetime.fromtimestamp(b.time, tz=timezone.utc).year
            in_trade = True
            entry_px = fill_px
            stop_px = stop
            risk_r = r_dist
            be_moved = False
            entry_idx = i
            entry_year = yr

    return trades


def backtest_ep_pivot(symbol: str, bars: list[Bar], slip_pct: float = 0.001) -> list[DailyTrade]:
    """Qullamaggie / Stockbee EP 催化剂跳空枢轴：跳空 >= 8% + 成交量 >= 2.5x 均量 + 收阳 + LOD 止损 + 20EMA骑牛。"""
    if len(bars) < 60:
        return []
    closes = [b.close for b in bars]
    vols = [b.volume for b in bars]
    ema20 = _ema(closes, 20)
    vol20 = _sma(vols, 20)
    atr14 = _atr(bars, 14)

    trades: list[DailyTrade] = []
    in_trade = False
    entry_px = stop_px = risk_r = 0.0
    be_moved = False
    entry_idx = entry_year = 0

    for i in range(25, len(bars)):
        b = bars[i]
        e20 = ema20[i]
        if in_trade:
            if b.low <= stop_px:
                raw_ex = min(b.open, stop_px) if b.open < stop_px else stop_px
                ex = raw_ex * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(symbol, "EP跳空枢轴", "EP", entry_year, round(pnl_r, 3), i - entry_idx, "STOP" if not be_moved else "BE")
                )
                in_trade = False
                continue
            if not be_moved and b.high >= entry_px + 1.5 * risk_r:
                be_moved = True
                stop_px = entry_px
            if be_moved and e20 is not None and b.close < e20:
                ex = b.close * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(symbol, "EP跳空枢轴", "EP", entry_year, round(pnl_r, 3), i - entry_idx, "TRAIL_20EMA")
                )
                in_trade = False
            continue

        prev_c = bars[i - 1].close
        v20 = vol20[i - 1]
        atr = atr14[i - 1]
        if v20 is None or atr is None or prev_c <= 0 or v20 <= 0:
            continue

        gap_pct = (b.open - prev_c) / prev_c
        # EP：跳空高开 8%~45%、爆量 >= 2.5x、日内收阳不回落破开盘
        if 0.08 <= gap_pct <= 0.45 and b.volume >= v20 * 2.5 and b.close > b.open:
            fill_px = b.close * (1 + slip_pct)
            stop = b.low * 0.995
            r_dist = fill_px - stop
            if r_dist <= 0 or r_dist / fill_px > 0.14:
                continue
            yr = datetime.fromtimestamp(b.time, tz=timezone.utc).year
            in_trade = True
            entry_px = fill_px
            stop_px = stop
            risk_r = r_dist
            be_moved = False
            entry_idx = i
            entry_year = yr

    return trades


def summarize(label: str, trades: list[DailyTrade]) -> None:
    n = len(trades)
    if not n:
        print(f"[{label}] 无成交")
        return
    wins = [t.r_multiple for t in trades if t.r_multiple > 0]
    losses = [t.r_multiple for t in trades if t.r_multiple <= 0]
    wr = len(wins) / n * 100.0
    pf = (sum(wins) / len(wins)) / abs(sum(losses) / len(losses)) if (wins and losses) else math.inf
    tot_r = sum(t.r_multiple for t in trades)

    def sim(r_pct: float) -> tuple[float, float]:
        eq, pk, mdd = 10000.0, 10000.0, 0.0
        for t in sorted(trades, key=lambda x: (x.entry_year, x.symbol)):
            eq *= 1.0 + t.r_multiple * r_pct
            pk = max(pk, eq)
            mdd = min(mdd, (eq - pk) / pk * 100.0)
        return eq, mdd

    e15, d15 = sim(0.015)
    e20, d20 = sim(0.02)
    print(
        f"[{label}] 笔数={n:3d} | 胜率={wr:4.1f}% | 盈亏比={pf:4.2f} | 期望={tot_r/n:+.3f}R | "
        f"累计={tot_r:+6.2f}R | 1.5%R->${e15:,.0f}(回撤{d15:.1f}%) | 2%R->${e20:,.0f}(回撤{d20:.1f}%)"
    )


def main() -> None:
    cache_file = Path(__file__).resolve().parents[2] / "data" / "growth_5y_cache.json"
    symbols = ("NVDA", "TSLA", "AVGO", "META", "PLTR", "CRWD", "COIN", "APP", "AMD", "MU")
    if cache_file.is_file():
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        data = {s: [Bar(**b) for b in raw[s]] for s in symbols}
    else:
        print(f"正在拉取 {len(symbols)} 只高弹性成长股近 5 年真实日线...")
        data = {s: fetch_yahoo_daily(s, "5y") for s in symbols}
        cache_file.write_text(
            json.dumps({s: [b.model_dump() for b in bs] for s, bs in data.items()}),
            encoding="utf-8",
        )

    ab4, vcp, ep = [], [], []
    for sym, bars in data.items():
        ab4.extend(backtest_ab_combo(sym, bars, label="AlBrooks冠军4", exit_mode="pure_ema20_trail"))
        vcp.extend(backtest_vcp_breakout(sym, bars))
        ep.extend(backtest_ep_pivot(sym, bars))

    print("\n================ 10只高弹性成长股 近5年 ($10,000起步) 波段对决 ================\n")
    summarize("1. Al Brooks 冠军4 (H1+H2 + 20EMA骑牛) ", ab4)
    summarize("2. Qullamaggie/Minervini VCP收缩突破   ", vcp)
    summarize("3. Qullamaggie EP 催化剂跳空枢轴       ", ep)
    summarize("4. 合体组合 (Al Brooks 冠军4 + EP跳空) ", ab4 + ep)


if __name__ == "__main__":
    main()

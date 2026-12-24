"""5 年美股真实日线 (1D) 波段巅峰对比回测：
1) 原版 Al Brooks (AIL + 避铁丝网 + H1/H2 + 次日 Buy Stop 触发 + 结构止损)
   - 方案 A: 固定 2R 全平
   - 方案 B: +2R 减半推保本 + 余仓破 20 EMA 跟踪
   - 方案 B (仅 H2 二次入场)
2) 你之前项目里的【剑客波段 v3.0】(04B_TradingView_剑客波段指标.pine)
   - 次日开盘成交(防未来函数) + 1.8xATR/5日低点自适应止损 + +2R卖半 + 21EMA跟踪
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from cockpit.strategies.al_brooks import (
    _atr,
    _detect_always_in,
    _ema,
    _is_bull_signal_bar,
)


@dataclass
class DailyTrade:
    symbol: str
    strategy: str
    setup: str
    entry_year: int
    r_multiple: float
    hold_days: int
    reason: str


def fetch_yahoo_daily(symbol: str, years: str = "5y") -> list[Bar]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={years}&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = json.loads(urllib.request.urlopen(req, timeout=12).read())
    res = raw["chart"]["result"][0]
    ts_list = res["timestamp"]
    q = res["indicators"]["quote"][0]
    bars: list[Bar] = []
    for i, ts in enumerate(ts_list):
        o, h, l, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]
        if None in (o, h, l, c):
            continue
        bars.append(
            Bar(
                time=int(ts),
                open=round(float(o), 4),
                high=round(float(h), 4),
                low=round(float(l), 4),
                close=round(float(c), 4),
                volume=float(v or 0.0),
            )
        )
    return bars


def _sma(vals: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(vals)
    if len(vals) < period:
        return out
    s = sum(vals[:period])
    out[period - 1] = s / period
    for i in range(period, len(vals)):
        s += vals[i] - vals[i - period]
        out[i] = s / period
    return out


def backtest_al_brooks_daily(
    symbol: str,
    bars: list[Bar],
    *,
    strategy_label: str,
    exit_mode: str = "split_2r_ema20",
    only_h2: bool = False,
    slip_pct: float = 0.0008,
) -> list[DailyTrade]:
    if len(bars) < 60:
        return []
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)

    # 先逐日扫描符合原版 Al Brooks AIL 的 H1/H2 信号 K 线（仅做多波段，允许日线止损宽度 <= 12%）
    pending_signals: dict[int, tuple[str, float, float, float]] = {}  # idx -> (setup, trigger, stop, sig_low)
    for i in range(25, len(bars) - 1):
        state = _detect_always_in(bars, ema20, atr14, i)
        if state != "AIL":
            continue
        e20 = ema20[i]
        atr = atr14[i]
        if e20 is None or atr is None or atr <= 0:
            continue
        b = bars[i]
        if not _is_bull_signal_bar(b):
            continue

        win_start = max(0, i - 15)
        swing_hi_idx = max(range(win_start, i), key=lambda k: bars[k].high)
        pb_len = i - swing_hi_idx
        if pb_len < 1 or pb_len > 12:
            continue

        pb_bars = bars[swing_hi_idx : i + 1]
        pb_low = min(x.low for x in pb_bars)
        if not any(pb_bars[k].low < pb_bars[k - 1].low for k in range(1, len(pb_bars))):
            continue

        attempts = 0
        in_down = False
        for k in range(1, len(pb_bars)):
            if pb_bars[k].low < pb_bars[k - 1].low:
                in_down = True
            if in_down and k < len(pb_bars) - 1 and pb_bars[k].high > pb_bars[k - 1].high:
                attempts += 1
                in_down = False
        if attempts >= 2:
            continue
        setup = "H1" if attempts == 0 else "H2"
        if only_h2 and setup != "H2":
            continue
        if pb_low > e20 + 1.2 * atr:
            continue

        trigger = round(b.high + 0.01, 4)
        stop = round(pb_low - 0.15 * atr, 4)
        risk = trigger - stop
        if risk <= 0 or risk < 0.4 * atr or risk / trigger > 0.12:
            continue
        pending_signals[i] = (setup, trigger, stop, b.low)

    trades: list[DailyTrade] = []
    in_trade = False
    setup_cur = ""
    entry_px = 0.0
    stop_px = 0.0
    risk_r = 0.0
    half_taken = False
    realized_r = 0.0
    entry_idx = 0
    entry_year = 0

    for i in range(26, len(bars)):
        b = bars[i]
        e20 = ema20[i]
        if in_trade:
            if b.low <= stop_px:
                rem = 0.5 if half_taken else 1.0
                # 若跳空低开破止损，按开盘价保守成交
                raw_ex = min(b.open, stop_px) if b.open < stop_px else stop_px
                ex = raw_ex * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(
                        symbol=symbol,
                        strategy=strategy_label,
                        setup=setup_cur,
                        entry_year=entry_year,
                        r_multiple=round(realized_r + rem * pnl_r, 3),
                        hold_days=i - entry_idx,
                        reason="STOP" if not half_taken else "BE_STOP",
                    )
                )
                in_trade = False
                continue

            if not half_taken and b.high >= entry_px + 2.0 * risk_r:
                if exit_mode == "fixed_2r":
                    ex = (entry_px + 2.0 * risk_r) * (1 - slip_pct)
                    trades.append(
                        DailyTrade(
                            symbol=symbol,
                            strategy=strategy_label,
                            setup=setup_cur,
                            entry_year=entry_year,
                            r_multiple=round((ex - entry_px) / risk_r, 3),
                            hold_days=i - entry_idx,
                            reason="TP_2R",
                        )
                    )
                    in_trade = False
                    continue
                else:
                    half_taken = True
                    realized_r += 0.5 * 2.0
                    stop_px = entry_px

            if half_taken and e20 is not None and b.close < e20:
                ex = b.close * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(
                        symbol=symbol,
                        strategy=strategy_label,
                        setup=setup_cur,
                        entry_year=entry_year,
                        r_multiple=round(realized_r + 0.5 * pnl_r, 3),
                        hold_days=i - entry_idx,
                        reason="TRAIL_EMA20",
                    )
                )
                in_trade = False
            continue

        sig = pending_signals.get(i - 1)
        if sig is None:
            continue
        setup, trigger, stop, _ = sig
        if b.high < trigger:
            continue  # 次日未突破 Buy Stop，挂单自动取消

        base_fill = max(b.open, trigger)
        fill_px = base_fill * (1 + slip_pct)
        r_dist = fill_px - stop
        if r_dist <= 0 or r_dist / fill_px > 0.14:
            continue

        yr = datetime.fromtimestamp(b.time, tz=timezone.utc).year
        if b.low <= stop:
            ex = stop * (1 - slip_pct)
            trades.append(
                DailyTrade(
                    symbol=symbol,
                    strategy=strategy_label,
                    setup=setup,
                    entry_year=yr,
                    r_multiple=round((ex - fill_px) / r_dist, 3),
                    hold_days=1,
                    reason="SAME_DAY_STOP",
                )
            )
            continue

        in_trade = True
        setup_cur = setup
        entry_px = fill_px
        stop_px = stop
        risk_r = r_dist
        half_taken = False
        realized_r = 0.0
        entry_idx = i
        entry_year = yr

    return trades


def backtest_jianke_v3_daily(symbol: str, bars: list[Bar], slip_pct: float = 0.0008) -> list[DailyTrade]:
    """严格还原你之前项目的 04B_TradingView_剑客波段指标.pine (v3.0)，采用次日开盘成交防未来函数。"""
    if len(bars) < 210:
        return []
    closes = [b.close for b in bars]
    vols = [b.volume for b in bars]
    ema10 = _ema(closes, 10)
    ema21 = _ema(closes, 21)
    sma50 = _sma(closes, 50)
    sma200 = _sma(closes, 200)
    vol20 = _sma(vols, 20)
    atr14 = _atr(bars, 14)

    trades: list[DailyTrade] = []
    in_trade = False
    setup_cur = ""
    entry_px = 0.0
    stop_px = 0.0
    risk_r = 0.0
    half_taken = False
    realized_r = 0.0
    entry_idx = 0
    entry_year = 0

    for i in range(201, len(bars)):
        b = bars[i]
        e21 = ema21[i]
        if in_trade:
            if b.low <= stop_px:
                rem = 0.5 if half_taken else 1.0
                raw_ex = min(b.open, stop_px) if b.open < stop_px else stop_px
                ex = raw_ex * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(
                        symbol=symbol,
                        strategy="剑客波段v3.0(旧项目)",
                        setup=setup_cur,
                        entry_year=entry_year,
                        r_multiple=round(realized_r + rem * pnl_r, 3),
                        hold_days=i - entry_idx,
                        reason="STOP" if not half_taken else "BE_STOP",
                    )
                )
                in_trade = False
                continue

            if not half_taken and b.high >= entry_px + 2.0 * risk_r:
                half_taken = True
                realized_r += 0.5 * 2.0
                stop_px = entry_px

            if half_taken and e21 is not None and b.close < e21:
                ex = b.close * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(
                        symbol=symbol,
                        strategy="剑客波段v3.0(旧项目)",
                        setup=setup_cur,
                        entry_year=entry_year,
                        r_multiple=round(realized_r + 0.5 * pnl_r, 3),
                        hold_days=i - entry_idx,
                        reason="TRAIL_EMA21",
                    )
                )
                in_trade = False
            continue

        # 判断前一日 (i-1) 收盘是否发出剑客 v3 信号，当日 (i) 开盘成交
        p = i - 1
        pb = bars[p]
        pe10, pe21, ps50, ps200, pvol, patr = (
            ema10[p], ema21[p], sma50[p], sma200[p], vol20[p], atr14[p]
        )
        if None in (pe10, pe21, ps50, ps200, pvol, patr) or patr <= 0:
            continue
        assert pe10 and pe21 and ps50 and ps200 and pvol and patr

        trend_up = pb.close > ps50 and ps50 > ps200
        if not trend_up:
            continue

        touch_sup = (pb.low <= pe21 * 1.02) and (pb.low >= pe21 * 0.97)
        bounce = pb.close > pb.open and pb.close > pe10 and pb.close > bars[p - 1].close
        raw_pullback = touch_sup and bounce

        high20_prev = max(x.high for x in bars[p - 20 : p])
        raw_breakout = (
            pb.close > high20_prev
            and bars[p - 1].close <= high20_prev
            and pb.volume > pvol * 1.3
            and (pb.close - pe21) / pe21 < 0.12
        )

        if not (raw_pullback or raw_breakout):
            continue

        low5 = min(x.low for x in bars[p - 4 : p + 1])
        fill_px = b.open * (1 + slip_pct)
        active_stop = min(low5 * 0.995, pb.close - 1.8 * patr)
        r_dist = max(fill_px - active_stop, fill_px * 0.03)
        if fill_px <= active_stop:
            continue

        yr = datetime.fromtimestamp(b.time, tz=timezone.utc).year
        in_trade = True
        setup_cur = "BREAKOUT" if raw_breakout else "PULLBACK"
        entry_px = fill_px
        stop_px = active_stop
        risk_r = r_dist
        half_taken = False
        realized_r = 0.0
        entry_idx = i
        entry_year = yr

    return trades


def print_summary(label: str, trades: list[DailyTrade]) -> None:
    n = len(trades)
    if n == 0:
        print(f"[{label}] 无成交")
        return
    wins = [t.r_multiple for t in trades if t.r_multiple > 0]
    losses = [t.r_multiple for t in trades if t.r_multiple <= 0]
    wr = len(wins) / n * 100.0
    aw = sum(wins) / len(wins) if wins else 0.0
    al = abs(sum(losses) / len(losses)) if losses else 0.0
    payoff = aw / al if al > 0 else math.inf
    tot = sum(t.r_multiple for t in trades)
    exp = tot / n
    avg_hold = sum(t.hold_days for t in trades) / n

    max_l = cur_l = 0
    for t in trades:
        if t.r_multiple <= 0:
            cur_l += 1
            max_l = max(max_l, cur_l)
        else:
            cur_l = 0

    print(
        f"[{label}] 笔数={n:3d} | 胜率={wr:5.1f}% | 盈亏比={payoff:4.2f} | "
        f"单笔期望={exp:+.3f}R | 累计={tot:+7.2f}R | 平均持仓={avg_hold:4.1f}天 | 最大连亏={max_l}"
    )


def main() -> None:
    symbols = ("QQQ", "SPY", "AAPL", "MSFT", "NVDA", "AMZN", "GOOG", "META", "AVGO", "TSLA")
    print(f"正在拉取 {len(symbols)} 只核心美股近 5 年真实日线 (1D)...")
    data: dict[str, list[Bar]] = {}
    for sym in symbols:
        data[sym] = fetch_yahoo_daily(sym, "5y")
    print(f"拉取完成，每只约 {len(data['QQQ'])} 根真实日 K 线。\n")

    ab_a: list[DailyTrade] = []
    ab_b: list[DailyTrade] = []
    ab_h2: list[DailyTrade] = []
    jk_v3: list[DailyTrade] = []

    for sym, bars in data.items():
        ab_a.extend(backtest_al_brooks_daily(sym, bars, strategy_label="AlBrooks_固定2R", exit_mode="fixed_2r"))
        ab_b.extend(backtest_al_brooks_daily(sym, bars, strategy_label="AlBrooks_2R减半+20EMA", exit_mode="split_2r_ema20"))
        ab_h2.extend(backtest_al_brooks_daily(sym, bars, strategy_label="AlBrooks_仅H2+20EMA", exit_mode="split_2r_ema20", only_h2=True))
        jk_v3.extend(backtest_jianke_v3_daily(sym, bars))

    print("================ 近 5 年 (2022-2026) 10只核心美股日线波段对比 ================")
    print_summary("1. 原版 Al Brooks (H1+H2, 固定2R全平)        ", ab_a)
    print_summary("2. 原版 Al Brooks (H1+H2, +2R减半+20EMA尾仓) ", ab_b)
    print_summary("3. 原版 Al Brooks (仅H2二次入场, +2R减半尾仓)", ab_h2)
    print_summary("4. 旧项目【剑客波段 v3.0】(+2R减半+21EMA尾仓)", jk_v3)

    print("\n--- 按年份对比：原版 Al Brooks (方案2) vs 旧项目【剑客波段 v3.0】 ---")
    for yr in (2022, 2023, 2024, 2025, 2026):
        s_ab = [t for t in ab_b if t.entry_year == yr]
        s_jk = [t for t in jk_v3 if t.entry_year == yr]
        r_ab = sum(t.r_multiple for t in s_ab)
        r_jk = sum(t.r_multiple for t in s_jk)
        print(f"  {yr}年 | Al Brooks: {len(s_ab):3d}笔 ({r_ab:+6.2f}R)  vs  剑客v3.0: {len(s_jk):3d}笔 ({r_jk:+6.2f}R)")


if __name__ == "__main__":
    main()

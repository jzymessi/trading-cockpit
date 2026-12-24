"""5 年 (2022-2026) 10 只核心美股波段“总收益最大化”终极淘汰赛：
对比：
1. Al Brooks (H1+H2) + SMA50>SMA200 滤网 + 固定 2R 全平
2. Al Brooks (H1+H2) + SMA50>SMA200 滤网 + +2R减半推保本 + 20EMA尾仓
3. Al Brooks (仅H2)   + SMA50>SMA200 滤网 + +2R减半推保本 + 20EMA尾仓
4. Al Brooks (H1+H2) + SMA50>SMA200 滤网 + 纯20EMA趋势跟踪(不提前+2R减半，吃满主升浪)
5. Al Brooks (H1+H2) + QQQ>200SMA 大盘总闸 + +2R减半 + 20EMA尾仓
6. 旧项目【剑客波段 v3.0】(+2R减半 + 21EMA尾仓)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from cockpit.strategies.al_brooks import _atr, _detect_always_in, _ema, _is_bull_signal_bar
from backtest_daily_comparison import DailyTrade, _sma, backtest_jianke_v3_daily, fetch_yahoo_daily


def backtest_ab_combo(
    symbol: str,
    bars: list[Bar],
    *,
    label: str,
    exit_mode: str = "split_2r_ema20",  # fixed_2r / split_2r_ema20 / pure_ema20_trail
    only_h2: bool = False,
    use_sma50_200_filter: bool = True,
    qqq_bull_by_ts: dict[int, bool] | None = None,
    slip_pct: float = 0.0008,
) -> list[DailyTrade]:
    if len(bars) < 210:
        return []
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    sma50 = _sma(closes, 50)
    sma200 = _sma(closes, 200)
    atr14 = _atr(bars, 14)

    pending: dict[int, tuple[str, float, float]] = {}
    for i in range(200, len(bars) - 1):
        e20, s50, s200, atr = ema20[i], sma50[i], sma200[i], atr14[i]
        if None in (e20, s50, s200, atr) or atr <= 0:
            continue
        assert e20 and s50 and s200 and atr
        b = bars[i]

        if use_sma50_200_filter and not (b.close > s50 and s50 > s200):
            continue
        if qqq_bull_by_ts is not None and not qqq_bull_by_ts.get(b.time, True):
            continue

        if _detect_always_in(bars, ema20, atr14, i) != "AIL":
            continue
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
        pending[i] = (setup, trigger, stop)

    trades: list[DailyTrade] = []
    in_trade = False
    setup_cur = ""
    entry_px = stop_px = risk_r = realized_r = 0.0
    half_taken = False
    be_moved = False
    entry_idx = entry_year = 0

    for i in range(201, len(bars)):
        b = bars[i]
        e20 = ema20[i]
        if in_trade:
            if b.low <= stop_px:
                rem = 0.5 if half_taken else 1.0
                raw_ex = min(b.open, stop_px) if b.open < stop_px else stop_px
                ex = raw_ex * (1 - slip_pct)
                pnl_r = (ex - entry_px) / risk_r
                trades.append(
                    DailyTrade(
                        symbol=symbol,
                        strategy=label,
                        setup=setup_cur,
                        entry_year=entry_year,
                        r_multiple=round(realized_r + rem * pnl_r, 3),
                        hold_days=i - entry_idx,
                        reason="STOP" if not (half_taken or be_moved) else "BE_STOP",
                    )
                )
                in_trade = False
                continue

            if exit_mode == "fixed_2r":
                if b.high >= entry_px + 2.0 * risk_r:
                    ex = (entry_px + 2.0 * risk_r) * (1 - slip_pct)
                    trades.append(
                        DailyTrade(
                            symbol=symbol,
                            strategy=label,
                            setup=setup_cur,
                            entry_year=entry_year,
                            r_multiple=round((ex - entry_px) / risk_r, 3),
                            hold_days=i - entry_idx,
                            reason="TP_2R",
                        )
                    )
                    in_trade = False
                continue

            if exit_mode == "split_2r_ema20":
                if not half_taken and b.high >= entry_px + 2.0 * risk_r:
                    half_taken = True
                    realized_r += 0.5 * 2.0
                    stop_px = entry_px
                if half_taken and e20 is not None and b.close < e20:
                    ex = b.close * (1 - slip_pct)
                    pnl_r = (ex - entry_px) / risk_r
                    trades.append(
                        DailyTrade(
                            symbol=symbol,
                            strategy=label,
                            setup=setup_cur,
                            entry_year=entry_year,
                            r_multiple=round(realized_r + 0.5 * pnl_r, 3),
                            hold_days=i - entry_idx,
                            reason="TRAIL_EMA20",
                        )
                    )
                    in_trade = False
                continue

            if exit_mode == "pure_ema20_trail":
                # 涨到 +1.5R 推保本，整仓拿住沿日线 20EMA 骑大牛
                if not be_moved and b.high >= entry_px + 1.5 * risk_r:
                    be_moved = True
                    stop_px = entry_px
                if be_moved and e20 is not None and b.close < e20:
                    ex = b.close * (1 - slip_pct)
                    pnl_r = (ex - entry_px) / risk_r
                    trades.append(
                        DailyTrade(
                            symbol=symbol,
                            strategy=label,
                            setup=setup_cur,
                            entry_year=entry_year,
                            r_multiple=round(pnl_r, 3),
                            hold_days=i - entry_idx,
                            reason="PURE_EMA20",
                        )
                    )
                    in_trade = False
                continue

        sig = pending.get(i - 1)
        if sig is None:
            continue
        setup, trigger, stop = sig
        if b.high < trigger:
            continue
        fill_px = max(b.open, trigger) * (1 + slip_pct)
        r_dist = fill_px - stop
        if r_dist <= 0 or r_dist / fill_px > 0.14:
            continue
        yr = datetime.fromtimestamp(b.time, tz=timezone.utc).year
        if b.low <= stop:
            ex = stop * (1 - slip_pct)
            trades.append(
                DailyTrade(
                    symbol=symbol,
                    strategy=label,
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
        be_moved = False
        realized_r = 0.0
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
    aw = sum(wins) / len(wins) if wins else 0.0
    al = abs(sum(losses) / len(losses)) if losses else 0.0
    pf = aw / al if al > 0 else math.inf
    tot_r = sum(t.r_multiple for t in trades)
    exp_r = tot_r / n

    # 假设每笔严格 1R = 账户 1.5% 复利估算总回报与最大回撤
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    max_l = cur_l = 0
    for t in sorted(trades, key=lambda x: (x.entry_year, x.symbol)):
        eq *= 1.0 + t.r_multiple * 0.015
        peak = max(peak, eq)
        max_dd = min(max_dd, (eq - peak) / peak * 100.0)
        if t.r_multiple <= 0:
            cur_l += 1
            max_l = max(max_l, cur_l)
        else:
            cur_l = 0

    print(
        f"[{label}] 笔数={n:3d} | 胜率={wr:4.1f}% | 盈亏比={pf:4.2f} | "
        f"单笔期望={exp_r:+.3f}R | 累计={tot_r:+6.2f}R | 1.5%R复利={(eq-1)*100:+6.1f}% | 最大回撤={max_dd:5.1f}% | 最大连亏={max_l}"
    )


def main() -> None:
    import json
    cache_file = Path(__file__).resolve().parents[2] / "data" / "daily_5y_cache.json"
    symbols = ("QQQ", "SPY", "AAPL", "MSFT", "NVDA", "AMZN", "GOOG", "META", "AVGO", "TSLA")
    if cache_file.is_file():
        raw_cache = json.loads(cache_file.read_text(encoding="utf-8"))
        data = {s: [Bar(**b) for b in raw_cache[s]] for s in symbols}
    else:
        data = {s: fetch_yahoo_daily(s, "5y") for s in symbols}
        cache_file.write_text(
            json.dumps({s: [b.model_dump() for b in bs] for s, bs in data.items()}),
            encoding="utf-8",
        )

    qqq_bars = data["QQQ"]
    qqq_sma200 = _sma([b.close for b in qqq_bars], 200)
    qqq_bull = {
        qqq_bars[i].time: (qqq_sma200[i] is not None and qqq_bars[i].close >= qqq_sma200[i])
        for i in range(len(qqq_bars))
    }

    runs: list[tuple[str, list[DailyTrade]]] = [
        ("1. AlBrooks(H1+H2) + SMA50>200 + 固定2R全平     ", []),
        ("2. AlBrooks(H1+H2) + SMA50>200 + +2R减半+20EMA  ", []),
        ("3. AlBrooks(仅H2)  + SMA50>200 + +2R减半+20EMA  ", []),
        ("4. AlBrooks(H1+H2) + SMA50>200 + 纯20EMA全仓骑牛", []),
        ("5. AlBrooks(H1+H2) + QQQ>200总闸 + +2R减半+20EMA", []),
        ("6. 旧项目【剑客波段 v3.0】(+2R减半+21EMA)       ", []),
    ]

    for sym, bars in data.items():
        runs[0][1].extend(backtest_ab_combo(sym, bars, label=runs[0][0], exit_mode="fixed_2r"))
        runs[1][1].extend(backtest_ab_combo(sym, bars, label=runs[1][0], exit_mode="split_2r_ema20"))
        runs[2][1].extend(backtest_ab_combo(sym, bars, label=runs[2][0], exit_mode="split_2r_ema20", only_h2=True))
        runs[3][1].extend(backtest_ab_combo(sym, bars, label=runs[3][0], exit_mode="pure_ema20_trail"))
        runs[4][1].extend(backtest_ab_combo(sym, bars, label=runs[4][0], exit_mode="split_2r_ema20", use_sma50_200_filter=False, qqq_bull_by_ts=qqq_bull))
        runs[5][1].extend(backtest_jianke_v3_daily(sym, bars))

    print("================ 5年 (2022-2026) 波段总收益最大化终极对决 ================\n")
    for label, ts in runs:
        summarize(label, ts)

    # 打印冠军方案逐年战绩
    best_label, best_trades = max(runs, key=lambda x: sum(t.r_multiple for t in x[1]))
    print(f"\n🏆 总收益冠军: {best_label.strip()}")
    for yr in (2022, 2023, 2024, 2025, 2026):
        sub = [t for t in best_trades if t.entry_year == yr]
        r_sum = sum(t.r_multiple for t in sub)
        w = sum(1 for t in sub if t.r_multiple > 0) / len(sub) * 100.0 if sub else 0.0
        print(f"   {yr}年: {len(sub):3d}笔 | 胜率={w:4.1f}% | 收益={r_sum:+6.2f}R")


if __name__ == "__main__":
    main()

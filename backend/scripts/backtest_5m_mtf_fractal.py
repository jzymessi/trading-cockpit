"""5m 纯分形价格行为 + T-1 日线大背景对齐 + 当日收盘前平仓（绝不跨隔夜）严格回测。

严格零未来函数（Zero Lookahead）：
- 每天盘中 5m 只能读取【截至前一交易日 T-1 已收盘】的 1D 日线 Close 与 1D EMA20 状态，绝不偷看当日日线收盘价。
- 当日美东 15:50 强制平掉所有未平仓头寸，100% 消除隔夜跳空风险。
- 1:1 对比刚才的【无日线背景+跨夜纯5m基线】vs【+日线方向对齐+当日平仓】vs【+14:45停止开新仓】。
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path
import sys
from typing import Literal
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longbridge.openapi import AdjustType, Period, TradeSessions
from cockpit.models import Bar
from cockpit.providers.longbridge_client import LongbridgeMarketClient
from cockpit.strategies.al_brooks import _atr, _ema, _is_barbwire
from backtest_pure_fractal_pa import FractalTrade, run_pure_fractal_pa

NY_TZ = ZoneInfo("America/New_York")


def build_daily_bias_lookup(daily_bars: list[Bar]) -> dict[str, Literal["LONG", "SHORT", "FLAT"]]:
    """返回 {美东日期 YYYY-MM-DD: 截至前一日收盘确定的允许方向}，严格无未来函数。"""
    closes = [b.close for b in daily_bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(daily_bars, 14)

    # 先算出每个日线交易日【收盘后】自身的状态
    day_end_bias: list[tuple[str, Literal["LONG", "SHORT", "FLAT"]]] = []
    for i, b in enumerate(daily_bars):
        d_str = datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ).strftime("%Y-%m-%d")
        e20 = ema20[i]
        e20_prev = ema20[i - 3] if i >= 3 else None
        atr = atr14[i]
        if e20 is None or e20_prev is None or atr is None:
            day_end_bias.append((d_str, "FLAT"))
            continue
        if b.close > e20 and e20 >= e20_prev:
            day_end_bias.append((d_str, "LONG"))
        elif b.close < e20 and e20 <= e20_prev:
            day_end_bias.append((d_str, "SHORT"))
        else:
            day_end_bias.append((d_str, "FLAT"))

    # 映射到下一个交易日使用（第 k 天盘中只准用第 k-1 天收盘后的结论）
    lookup: dict[str, Literal["LONG", "SHORT", "FLAT"]] = {}
    for k in range(1, len(day_end_bias)):
        today_str = day_end_bias[k][0]
        prev_bias = day_end_bias[k - 1][1]
        lookup[today_str] = prev_bias
    return lookup


def run_5m_with_daily_context_no_overnight(
    symbol: str,
    bars_5m: list[Bar],
    daily_bias_by_date: dict[str, Literal["LONG", "SHORT", "FLAT"]],
    *,
    last_entry_hm: int = 15 * 60 + 45,  # 默认全天可开，对比 14:45 停止开新仓
    allow_short: bool = True,
    slip_atr_frac: float = 0.03,
) -> list[FractalTrade]:
    n = len(bars_5m)
    if n < 40:
        return []

    closes = [b.close for b in bars_5m]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars_5m, 14)

    ny_dts = [datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ) for b in bars_5m]
    ny_dates = [dt.strftime("%Y-%m-%d") for dt in ny_dts]
    ny_hms = [dt.hour * 60 + dt.minute for dt in ny_dts]

    # 信号扫描完全沿用一字不差的纯分形公式，仅增加：方向必须与 T-1 日线一致
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float, float]] = {}

    for i in range(25, n - 1):
        day_bias = daily_bias_by_date.get(ny_dates[i], "FLAT")
        if day_bias == "FLAT":
            continue
        if day_bias == "SHORT" and not allow_short:
            continue

        e20 = ema20[i]
        e20_prev = ema20[i - 5]
        atr = atr14[i]
        if e20 is None or e20_prev is None or atr is None or atr <= 0:
            continue
        if _is_barbwire(bars_5m, i, e20, atr):
            continue

        b = bars_5m[i]
        rng = b.high - b.low
        if rng <= 1e-6:
            continue
        body_ratio = abs(b.close - b.open) / rng
        close_pos = (b.close - b.low) / rng
        tick_buf = 0.02 * atr

        if day_bias == "LONG" and e20 > e20_prev and b.close > b.open and body_ratio >= 0.42 and close_pos >= 0.65:
            b_idx = max(range(i - 12, i), key=lambda k: bars_5m[k].high)
            pb_len = i - b_idx
            if 2 <= pb_len <= 10:
                a_idx = min(range(max(0, b_idx - 15), b_idx + 1), key=lambda k: bars_5m[k].low)
                leg1 = bars_5m[b_idx].high - bars_5m[a_idx].low
                pb_bars = bars_5m[b_idx : i + 1]
                c_low = min(x.low for x in pb_bars)
                retrace = (bars_5m[b_idx].high - c_low) / max(leg1, 1e-6)
                above_cnt = sum(1 for k in range(i - 11, i + 1) if bars_5m[k].close >= (ema20[k] or e20))
                near_ema = (c_low <= e20 + 0.8 * atr) and (b.close >= e20 - 0.3 * atr)
                if leg1 >= 2.0 * atr and 0.25 <= retrace <= 0.70 and above_cnt >= 7 and near_ema:
                    trig = b.high + tick_buf
                    stp = c_low - 0.15 * atr
                    risk = trig - stp
                    mm_target = c_low + 0.90 * leg1
                    if 0.5 * atr <= risk <= 2.6 * atr and (mm_target - trig) >= 1.6 * risk:
                        pending[i] = ("LONG", trig, stp, mm_target)

        elif day_bias == "SHORT" and e20 < e20_prev and b.close < b.open and body_ratio >= 0.42 and close_pos <= 0.35:
            b_idx = min(range(i - 12, i), key=lambda k: bars_5m[k].low)
            pb_len = i - b_idx
            if 2 <= pb_len <= 10:
                a_idx = max(range(max(0, b_idx - 15), b_idx + 1), key=lambda k: bars_5m[k].high)
                leg1 = bars_5m[a_idx].high - bars_5m[b_idx].low
                pb_bars = bars_5m[b_idx : i + 1]
                c_high = max(x.high for x in pb_bars)
                retrace = (c_high - bars_5m[b_idx].low) / max(leg1, 1e-6)
                below_cnt = sum(1 for k in range(i - 11, i + 1) if bars_5m[k].close <= (ema20[k] or e20))
                near_ema = (c_high >= e20 - 0.8 * atr) and (b.close <= e20 + 0.3 * atr)
                if leg1 >= 2.0 * atr and 0.25 <= retrace <= 0.70 and below_cnt >= 7 and near_ema:
                    trig = b.low - tick_buf
                    stp = c_high + 0.15 * atr
                    risk = stp - trig
                    mm_target = c_high - 0.90 * leg1
                    if 0.5 * atr <= risk <= 2.6 * atr and (trig - mm_target) >= 1.6 * risk:
                        pending[i] = ("SHORT", trig, stp, mm_target)

    trades: list[FractalTrade] = []
    in_trade = False
    side: Literal["LONG", "SHORT"] = "LONG"
    entry_px = stop_px = risk_r = mm_px = realized_r = 0.0
    half_done = False
    entry_idx = 0
    entry_date = ""

    for i in range(26, n):
        b = bars_5m[i]
        atr = atr14[i] or (abs(b.high - b.low) or 0.01)
        slip = atr * slip_atr_frac
        e20 = ema20[i]
        cur_date = ny_dates[i]
        cur_hm = ny_hms[i]

        if in_trade:
            held = i - entry_idx
            # 防跨日兜底：若出现跨日首根（如前一日提前收盘未触发15:50），按前一根收盘平
            if cur_date != entry_date:
                prev_b = bars_5m[i - 1]
                rem = 0.5 if half_done else 1.0
                ex = prev_b.close - slip if side == "LONG" else prev_b.close + slip
                pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                trades.append(FractalTrade(symbol, "5m", side, round(realized_r + rem * pnl_r, 3), max(1, held - 1), "EOD"))
                in_trade = False
                # 继续往下检查当天是否有新单（但 i-1 是前日信号，下面会自动因跨日过滤）

        if in_trade:
            held = i - entry_idx
            hit_stop = (b.low <= stop_px) if side == "LONG" else (b.high >= stop_px)
            if hit_stop:
                rem = 0.5 if half_done else 1.0
                raw_ex = (min(b.open, stop_px) if b.open < stop_px else stop_px) if side == "LONG" else (max(b.open, stop_px) if b.open > stop_px else stop_px)
                ex = raw_ex - slip if side == "LONG" else raw_ex + slip
                pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                trades.append(FractalTrade(symbol, "5m", side, round(realized_r + rem * pnl_r, 3), held, "STOP"))
                in_trade = False
                continue

            t15 = entry_px + 1.5 * risk_r if side == "LONG" else entry_px - 1.5 * risk_r
            if not half_done and ((side == "LONG" and b.high >= t15) or (side == "SHORT" and b.low <= t15)):
                half_done = True
                realized_r += 0.5 * 1.5
                stop_px = entry_px

            hit_mm = half_done and ((side == "LONG" and b.high >= mm_px) or (side == "SHORT" and b.low <= mm_px))
            if hit_mm:
                ex = mm_px - slip if side == "LONG" else mm_px + slip
                pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                trades.append(FractalTrade(symbol, "5m", side, round(realized_r + 0.5 * pnl_r, 3), held, "MM_TARGET"))
                in_trade = False
                continue

            trail_hit = half_done and e20 is not None and ((side == "LONG" and b.close < e20) or (side == "SHORT" and b.close > e20))
            # 当天美东 15:50 强制收盘前平仓，绝不留隔夜！
            eod_flat = cur_hm >= 15 * 60 + 50
            if trail_hit or eod_flat:
                rem = 0.5 if half_done else 1.0
                ex = b.close - slip if side == "LONG" else b.close + slip
                pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                trades.append(FractalTrade(symbol, "5m", side, round(realized_r + rem * pnl_r, 3), held, "EOD" if eod_flat else "EMA20_TRAIL"))
                in_trade = False
            continue

        # 未持仓：检查前一根挂单（必须同一交易日、且在允许开新仓截止时间前）
        if ny_dates[i - 1] != cur_date:
            continue
        if cur_hm < 9 * 60 + 40 or cur_hm > last_entry_hm:
            continue
        sig = pending.get(i - 1)
        if sig is None:
            continue
        s_side, trig, stp, mm_t = sig
        if s_side == "LONG" and b.high < trig:
            continue
        if s_side == "SHORT" and b.low > trig:
            continue

        base_fill = max(b.open, trig) if s_side == "LONG" else min(b.open, trig)
        fill_px = base_fill + slip if s_side == "LONG" else base_fill - slip
        r_dist = (fill_px - stp) if s_side == "LONG" else (stp - fill_px)
        if r_dist <= 0:
            continue

        if (s_side == "LONG" and b.low <= stp) or (s_side == "SHORT" and b.high >= stp):
            ex = stp - slip if s_side == "LONG" else stp + slip
            pnl_r = ((ex - fill_px) if s_side == "LONG" else (fill_px - ex)) / r_dist
            trades.append(FractalTrade(symbol, "5m", s_side, round(pnl_r, 3), 1, "SAME_BAR_STOP"))
            continue

        in_trade = True
        side = s_side
        entry_px = fill_px
        stop_px = stp
        risk_r = r_dist
        mm_px = mm_t
        half_done = False
        realized_r = 0.0
        entry_idx = i
        entry_date = cur_date

    return trades


def report(label: str, trades: list[FractalTrade]) -> None:
    n = len(trades)
    if not n:
        print(f"  {label} | 无样本")
        return
    wins = [t.r_multiple for t in trades if t.r_multiple > 0]
    losses = [t.r_multiple for t in trades if t.r_multiple <= 0]
    wr = len(wins) / n * 100.0
    aw = sum(wins) / len(wins) if wins else 0.0
    al = abs(sum(losses) / len(losses)) if losses else 0.0
    pf = aw / al if al > 0 else math.inf
    tot = sum(t.r_multiple for t in trades)
    max_l = cur_l = 0
    for t in trades:
        if t.r_multiple <= 0:
            cur_l += 1
            max_l = max(max_l, cur_l)
        else:
            cur_l = 0
    print(
        f"  {label} | 笔数={n:3d} | 胜率={wr:4.1f}% | 盈亏比={pf:4.2f} | "
        f"单笔期望={tot/n:+.3f}R | 累计={tot:+6.2f}R | 最大连亏={max_l}"
    )


def main() -> None:
    lb = LongbridgeMarketClient()
    symbols = ("QQQ", "SPY", "NVDA", "TSLA", "AAPL", "MSFT", "META", "AMZN", "AVGO", "AMD")

    base_bi, mtf_bi_all, mtf_bi_1445 = [], [], []
    base_long, mtf_long_all, mtf_long_1445 = [], [], []

    for sym in symbols:
        cs_1d = lb._ctx.candlesticks(f"{sym}.US", Period.Day, 120, AdjustType.ForwardAdjust, TradeSessions.Intraday)
        b_1d = sorted(
            [Bar(time=int(c.timestamp.timestamp()), open=float(c.open), high=float(c.high), low=float(c.low), close=float(c.close), volume=float(c.volume or 0)) for c in cs_1d],
            key=lambda x: x.time,
        )
        bias_map = build_daily_bias_lookup(b_1d)

        cs_5m = lb._ctx.candlesticks(f"{sym}.US", Period.Min_5, 1000, AdjustType.ForwardAdjust, TradeSessions.Intraday)
        b_5m = sorted(
            [Bar(time=int(c.timestamp.timestamp()), open=float(c.open), high=float(c.high), low=float(c.low), close=float(c.close), volume=float(c.volume or 0)) for c in cs_5m],
            key=lambda x: x.time,
        )

        base_bi.extend(run_pure_fractal_pa(sym, "5m", b_5m, exit_style="split_15r_mm", allow_short=True))
        mtf_bi_all.extend(run_5m_with_daily_context_no_overnight(sym, b_5m, bias_map, last_entry_hm=15 * 60 + 40, allow_short=True))
        mtf_bi_1445.extend(run_5m_with_daily_context_no_overnight(sym, b_5m, bias_map, last_entry_hm=14 * 60 + 45, allow_short=True))

        base_long.extend(run_pure_fractal_pa(sym, "5m", b_5m, exit_style="split_15r_mm", allow_short=False))
        mtf_long_all.extend(run_5m_with_daily_context_no_overnight(sym, b_5m, bias_map, last_entry_hm=15 * 60 + 40, allow_short=False))
        mtf_long_1445.extend(run_5m_with_daily_context_no_overnight(sym, b_5m, bias_map, last_entry_hm=14 * 60 + 45, allow_short=False))

    print("\n================ 5m 纯分形：叠加【顺 T-1 日线方向 + 当日平仓不隔夜】前后对比 ================\n")
    print("【A. 多空双向 (Long + Short)】")
    report("1. 原版基线 (不看日线 + 跨隔夜)                ", base_bi)
    report("2. +顺T-1日线方向 + 15:50平仓不隔夜            ", mtf_bi_all)
    report("3. +顺T-1日线方向 + 14:45停开新仓 + 15:50平仓  ", mtf_bi_1445)

    print("\n【B. 仅做多 (Long Only)】")
    report("1. 原版基线 (不看日线 + 跨隔夜)                ", base_long)
    report("2. +顺T-1日线多头 + 15:50平仓不隔夜            ", mtf_long_all)
    report("3. +顺T-1日线多头 + 14:45停开新仓 + 15:50平仓  ", mtf_long_1445)

    print("\n--- 方案 A3 中多单 vs 空单 独立贡献拆解 ---")
    report("A3 中的顺日线多单 (1D 多头背景下做 5m 多)", [t for t in mtf_bi_1445 if t.side == "LONG"])
    report("A3 中的顺日线空单 (1D 空头背景下做 5m 空)", [t for t in mtf_bi_1445 if t.side == "SHORT"])


if __name__ == "__main__":
    main()

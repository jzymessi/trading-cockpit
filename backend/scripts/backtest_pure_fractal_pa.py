"""纯分形通用版 Al Brooks 价格行为回测（5m / 15m / 1H / 1D 四周期 100% 同一套无差别公式）。

核心原则（零周期魔法数字）：
- 仅使用 1 根 20 EMA + K 线自身高低点 + ATR(14) 自适应尺度（无 50/200 SMA，无固定百分比，无强制收盘砍仓）。
- 结构：清晰第一推 Leg 1 (A->B >= 2.0 ATR) -> 有序回调 (B->C 回撤 25%~70% 靠近 20EMA) -> 顺势信号 K -> 下一根 Stop Order 突破触发。
- 前置空间检查（Trader's Equation）：AB=CD 等幅投射目标 (Measured Move) 空间必须 >= 1.5R，否则放弃。
- 同时对比 3 种纯分形退出方案，以及【多空双向】vs【仅做多】在 5m / 15m / 1H / 1D 四个周期上的一致性。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import sys
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longbridge.openapi import AdjustType, Period, TradeSessions
from cockpit.models import Bar
from cockpit.providers.longbridge_client import LongbridgeMarketClient
from cockpit.strategies.al_brooks import _atr, _ema, _is_barbwire


@dataclass
class FractalTrade:
    symbol: str
    timeframe: str
    side: Literal["LONG", "SHORT"]
    r_multiple: float
    bars_held: int
    reason: str


def run_pure_fractal_pa(
    symbol: str,
    timeframe: str,
    bars: list[Bar],
    *,
    exit_style: Literal["mm_or_2r", "fixed_2r_premise", "split_15r_mm"] = "split_15r_mm",
    allow_short: bool = True,
    slip_atr_frac: float = 0.03,  # 按 ATR 比例计滑点，跨周期公平一致
) -> list[FractalTrade]:
    n = len(bars)
    if n < 40:
        return []

    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)

    # 第一遍：纯分形扫描候选信号（零未来函数）
    # pending[i] = (side, trigger, stop, mm_target, sig_low, sig_high)
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float, float, float, float]] = {}

    for i in range(25, n - 1):
        e20 = ema20[i]
        e20_prev = ema20[i - 5]
        atr = atr14[i]
        if e20 is None or e20_prev is None or atr is None or atr <= 0:
            continue
        if _is_barbwire(bars, i, e20, atr):
            continue

        b = bars[i]
        rng = b.high - b.low
        if rng <= 1e-6:
            continue
        body_ratio = abs(b.close - b.open) / rng
        close_pos = (b.close - b.low) / rng
        tick_buf = 0.02 * atr

        # --- 多头分形结构：Leg1 上推 (A->B) + 有序回调 (B->C) + 看涨信号 K ---
        if e20 > e20_prev and b.close > b.open and body_ratio >= 0.42 and close_pos >= 0.65:
            b_idx = max(range(i - 12, i), key=lambda k: bars[k].high)
            pb_len = i - b_idx
            if 2 <= pb_len <= 10:
                a_idx = min(range(max(0, b_idx - 15), b_idx + 1), key=lambda k: bars[k].low)
                leg1 = bars[b_idx].high - bars[a_idx].low
                pb_bars = bars[b_idx : i + 1]
                c_low = min(x.low for x in pb_bars)
                retrace = (bars[b_idx].high - c_low) / max(leg1, 1e-6)

                # Leg 1 足够强 (>= 2.0 ATR)，且期间主趋势在 EMA20 上方，回调比例 25%~70% 且靠近 EMA20
                above_cnt = sum(1 for k in range(i - 11, i + 1) if bars[k].close >= (ema20[k] or e20))
                near_ema = (c_low <= e20 + 0.8 * atr) and (b.close >= e20 - 0.3 * atr)
                if leg1 >= 2.0 * atr and 0.25 <= retrace <= 0.70 and above_cnt >= 7 and near_ema:
                    trig = b.high + tick_buf
                    stp = c_low - 0.15 * atr
                    risk = trig - stp
                    mm_target = c_low + 0.90 * leg1  # AB = CD 等幅投射（留 10% tick failure 余量）
                    # 交易者方程前置空间检查：到 MM 目的地至少有 1.6R，且风险尺度在 0.5~2.6 ATR 之间
                    if 0.5 * atr <= risk <= 2.6 * atr and (mm_target - trig) >= 1.6 * risk:
                        pending[i] = ("LONG", trig, stp, mm_target, b.low, b.high)
                        continue

        # --- 空头完全镜像分形结构：Leg1 下杀 (A->B) + 有序反弹 (B->C) + 看跌信号 K ---
        if allow_short and e20 < e20_prev and b.close < b.open and body_ratio >= 0.42 and close_pos <= 0.35:
            b_idx = min(range(i - 12, i), key=lambda k: bars[k].low)
            pb_len = i - b_idx
            if 2 <= pb_len <= 10:
                a_idx = max(range(max(0, b_idx - 15), b_idx + 1), key=lambda k: bars[k].high)
                leg1 = bars[a_idx].high - bars[b_idx].low
                pb_bars = bars[b_idx : i + 1]
                c_high = max(x.high for x in pb_bars)
                retrace = (c_high - bars[b_idx].low) / max(leg1, 1e-6)

                below_cnt = sum(1 for k in range(i - 11, i + 1) if bars[k].close <= (ema20[k] or e20))
                near_ema = (c_high >= e20 - 0.8 * atr) and (b.close <= e20 + 0.3 * atr)
                if leg1 >= 2.0 * atr and 0.25 <= retrace <= 0.70 and below_cnt >= 7 and near_ema:
                    trig = b.low - tick_buf
                    stp = c_high + 0.15 * atr
                    risk = stp - trig
                    mm_target = c_high - 0.90 * leg1
                    if 0.5 * atr <= risk <= 2.6 * atr and (trig - mm_target) >= 1.6 * risk:
                        pending[i] = ("SHORT", trig, stp, mm_target, b.low, b.high)

    # 第二遍：模拟挂单触发与纯分形持仓管理
    trades: list[FractalTrade] = []
    in_trade = False
    side: Literal["LONG", "SHORT"] = "LONG"
    entry_px = stop_px = risk_r = mm_px = sig_lo = sig_hi = realized_r = 0.0
    half_done = False
    entry_idx = 0

    for i in range(26, n):
        b = bars[i]
        atr = atr14[i] or (abs(b.high - b.low) or 0.01)
        slip = atr * slip_atr_frac
        e20 = ema20[i]

        if in_trade:
            held = i - entry_idx
            # 1) 保守优先检查止损（含跳空穿过止损按开盘价执行）
            hit_stop = (b.low <= stop_px) if side == "LONG" else (b.high >= stop_px)
            if hit_stop:
                rem = 0.5 if half_done else 1.0
                raw_ex = (min(b.open, stop_px) if b.open < stop_px else stop_px) if side == "LONG" else (max(b.open, stop_px) if b.open > stop_px else stop_px)
                ex = raw_ex - slip if side == "LONG" else raw_ex + slip
                pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                trades.append(FractalTrade(symbol, timeframe, side, round(realized_r + rem * pnl_r, 3), held, "STOP"))
                in_trade = False
                continue

            if exit_style == "mm_or_2r":
                tgt = min(mm_px, entry_px + 2.0 * risk_r) if side == "LONG" else max(mm_px, entry_px - 2.0 * risk_r)
                hit_t = (b.high >= tgt) if side == "LONG" else (b.low <= tgt)
                if hit_t:
                    ex = tgt - slip if side == "LONG" else tgt + slip
                    pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                    trades.append(FractalTrade(symbol, timeframe, side, round(pnl_r, 3), held, "MM_2R"))
                    in_trade = False
                continue

            if exit_style == "fixed_2r_premise":
                # Premise Check: 入场后前 2 根若收出强反向 K 跌破信号 K 极值，提前离场
                if held <= 2:
                    bad = (side == "LONG" and b.close < sig_lo and b.close < b.open) or (
                        side == "SHORT" and b.close > sig_hi and b.close > b.open
                    )
                    if bad:
                        ex = b.close - slip if side == "LONG" else b.close + slip
                        pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                        trades.append(FractalTrade(symbol, timeframe, side, round(pnl_r, 3), held, "PREMISE"))
                        in_trade = False
                        continue
                t2 = entry_px + 2.0 * risk_r if side == "LONG" else entry_px - 2.0 * risk_r
                if (side == "LONG" and b.high >= t2) or (side == "SHORT" and b.low <= t2):
                    ex = t2 - slip if side == "LONG" else t2 + slip
                    pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                    trades.append(FractalTrade(symbol, timeframe, side, round(pnl_r, 3), held, "TP_2R"))
                    in_trade = False
                continue

            if exit_style == "split_15r_mm":
                # +1.5R 先平一半并推保本；余仓到 AB=CD (MM) 目标主动收菜，或收盘破 20EMA 退出
                t15 = entry_px + 1.5 * risk_r if side == "LONG" else entry_px - 1.5 * risk_r
                if not half_done and ((side == "LONG" and b.high >= t15) or (side == "SHORT" and b.low <= t15)):
                    half_done = True
                    realized_r += 0.5 * 1.5
                    stop_px = entry_px

                hit_mm = half_done and ((side == "LONG" and b.high >= mm_px) or (side == "SHORT" and b.low <= mm_px))
                if hit_mm:
                    ex = mm_px - slip if side == "LONG" else mm_px + slip
                    pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                    trades.append(FractalTrade(symbol, timeframe, side, round(realized_r + 0.5 * pnl_r, 3), held, "MM_TARGET"))
                    in_trade = False
                    continue

                if half_done and e20 is not None and ((side == "LONG" and b.close < e20) or (side == "SHORT" and b.close > e20)):
                    ex = b.close - slip if side == "LONG" else b.close + slip
                    pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                    trades.append(FractalTrade(symbol, timeframe, side, round(realized_r + 0.5 * pnl_r, 3), held, "EMA20_TRAIL"))
                    in_trade = False
                continue

        # 未持仓：检查前一根 Stop Order 是否在本根触发（仅 1 根有效）
        sig = pending.get(i - 1)
        if sig is None:
            continue
        s_side, trig, stp, mm_t, s_lo, s_hi = sig
        if s_side == "LONG" and b.high < trig:
            continue
        if s_side == "SHORT" and b.low > trig:
            continue

        base_fill = max(b.open, trig) if s_side == "LONG" else min(b.open, trig)
        fill_px = base_fill + slip if s_side == "LONG" else base_fill - slip
        r_dist = (fill_px - stp) if s_side == "LONG" else (stp - fill_px)
        if r_dist <= 0:
            continue

        # 触发当根若同时触及止损，保守按止损计
        if (s_side == "LONG" and b.low <= stp) or (s_side == "SHORT" and b.high >= stp):
            ex = stp - slip if s_side == "LONG" else stp + slip
            pnl_r = ((ex - fill_px) if s_side == "LONG" else (fill_px - ex)) / r_dist
            trades.append(FractalTrade(symbol, timeframe, s_side, round(pnl_r, 3), 1, "SAME_BAR_STOP"))
            continue

        in_trade = True
        side = s_side
        entry_px = fill_px
        stop_px = stp
        risk_r = r_dist
        mm_px = mm_t
        sig_lo = s_lo
        sig_hi = s_hi
        half_done = False
        realized_r = 0.0
        entry_idx = i

    return trades


def summarize(label: str, trades: list[FractalTrade]) -> None:
    n = len(trades)
    if not n:
        print(f"  {label}: 无样本")
        return
    wins = [t.r_multiple for t in trades if t.r_multiple > 0]
    losses = [t.r_multiple for t in trades if t.r_multiple <= 0]
    wr = len(wins) / n * 100.0
    aw = sum(wins) / len(wins) if wins else 0.0
    al = abs(sum(losses) / len(losses)) if losses else 0.0
    pf = aw / al if al > 0 else math.inf
    tot = sum(t.r_multiple for t in trades)
    avg_hold = sum(t.bars_held for t in trades) / n
    print(
        f"  {label} | 笔数={n:3d} | 胜率={wr:4.1f}% | 盈亏比={pf:4.2f} | "
        f"单笔期望={tot/n:+.3f}R | 累计={tot:+6.2f}R | 均持={avg_hold:4.1f}根"
    )


def main() -> None:
    lb = LongbridgeMarketClient()
    symbols = ("QQQ", "SPY", "NVDA", "TSLA", "AAPL", "MSFT", "META", "AMZN", "AVGO", "AMD")
    tfs = (
        ("5m ", Period.Min_5),
        ("15m", Period.Min_15),
        ("1H ", Period.Min_60),
        ("1D ", Period.Day),
    )

    print("拉取 10 只核心标的 (QQQ/SPY + 8龙头) 在 5m / 15m / 1H / 1D 各 1000 根常规盘 K 线（共 40,000 根）...")
    dataset: dict[tuple[str, str], list[Bar]] = {}
    for tf_label, period in tfs:
        for sym in symbols:
            cs = lb._ctx.candlesticks(f"{sym}.US", period, 1000, AdjustType.ForwardAdjust, TradeSessions.Intraday)
            bs = [
                Bar(
                    time=int(c.timestamp.timestamp()),
                    open=float(c.open),
                    high=float(c.high),
                    low=float(c.low),
                    close=float(c.close),
                    volume=float(c.volume or 0.0),
                )
                for c in cs
            ]
            bs.sort(key=lambda b: b.time)
            dataset[(tf_label, sym)] = bs

    print("\n================ 纯分形通用版 Al Brooks 四周期一致性检验（一字不差同一套公式） ================\n")
    for tf_label, _ in tfs:
        print(f"【周期 {tf_label.strip()}】(10标的 × 1000根常规盘K线)")
        t_bi_split, t_bi_prem, t_long_split = [], [], []
        for sym in symbols:
            bs = dataset[(tf_label, sym)]
            t_bi_split.extend(run_pure_fractal_pa(sym, tf_label, bs, exit_style="split_15r_mm", allow_short=True))
            t_bi_prem.extend(run_pure_fractal_pa(sym, tf_label, bs, exit_style="fixed_2r_premise", allow_short=True))
            t_long_split.extend(run_pure_fractal_pa(sym, tf_label, bs, exit_style="split_15r_mm", allow_short=False))
        summarize("多空双向 (+1.5R减半 + AB=CD等幅止盈)  ", t_bi_split)
        summarize("多空双向 (固定2R + Premise失效提前退) ", t_bi_prem)
        summarize("仅顺势多 (+1.5R减半 + AB=CD等幅止盈)  ", t_long_split)
        print()


if __name__ == "__main__":
    main()

"""原版 Al Brooks 价格行为策略引擎：
Always In (AIL/AIS/TR) + 铁丝网(Barbwire)过滤 + 20 EMA + H1/H2(L1/L2) 回调计数
+ 信号 K 线 & Stop Order 触发分离 + 结构止损 + MM 等幅测算与 2R 管理。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from typing import Literal
from zoneinfo import ZoneInfo

from ..models import Bar

NY_TZ = ZoneInfo("America/New_York")

AlwaysInState = Literal["AIL", "AIS", "TR", "BARBWIRE"]
SetupKind = Literal["H1", "H2", "L1", "L2"]


@dataclass(frozen=True)
class AlBrooksSignal:
    index: int
    time: int
    always_in: AlwaysInState
    setup: SetupKind
    side: Literal["LONG", "SHORT"]
    trigger_price: float  # Buy Stop / Sell Stop 触发价（下一根有效）
    stop_price: float  # 结构止损（牛旗/熊旗极值外）
    target_2r: float  # 固定 2R 目标
    mm_target: float  # AB=CD / 等幅测算目标 (Measured Move)
    signal_bar_low: float
    signal_bar_high: float
    ema20: float
    atr14: float
    pullback_bars: int


@dataclass
class AlBrooksTrade:
    symbol: str
    setup: SetupKind
    side: Literal["LONG", "SHORT"]
    entry_time: int
    exit_time: int
    entry_price: float
    stop_price: float
    r_multiple: float
    exit_reason: str
    session_bucket: str


def _ema(closes: list[float], period: int = 20) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) < period:
        return out
    k = 2.0 / (period + 1)
    v = sum(closes[:period]) / period
    out[period - 1] = v
    for i in range(period, len(closes)):
        v = closes[i] * k + v * (1.0 - k)
        out[i] = v
    return out


def _atr(bars: list[Bar], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    if len(bars) < period + 1:
        return out
    trs = [0.0]
    for i in range(1, len(bars)):
        b = bars[i]
        pc = bars[i - 1].close
        trs.append(max(b.high - b.low, abs(b.high - pc), abs(b.low - pc)))
    cur = sum(trs[1 : period + 1]) / period
    out[period] = cur
    for i in range(period + 1, len(bars)):
        cur = (cur * (period - 1) + trs[i]) / period
        out[i] = cur
    return out


def _is_barbwire(bars: list[Bar], i: int, ema20_val: float, atr_val: float) -> bool:
    """原版 Al Brooks 铁丝网检测：连续多根高度重叠、夹杂十字星、紧贴 20 EMA 横走。"""
    if i < 4 or atr_val <= 0:
        return False
    win = bars[i - 3 : i + 1]
    touches_ema = sum(
        1 for b in win if (b.low - 0.20 * atr_val) <= ema20_val <= (b.high + 0.20 * atr_val)
    )
    if touches_ema < 2:
        return False

    doji_count = 0
    overlaps: list[float] = []
    for idx, b in enumerate(win):
        rng = max(b.high - b.low, 1e-6)
        if abs(b.close - b.open) / rng < 0.30:
            doji_count += 1
        if idx > 0:
            prev = win[idx - 1]
            ov = max(0.0, min(b.high, prev.high) - max(b.low, prev.low))
            base = max(b.high - b.low, prev.high - prev.low, 1e-6)
            overlaps.append(ov / base)

    avg_overlap = sum(overlaps) / len(overlaps) if overlaps else 0.0
    return (avg_overlap >= 0.65 and touches_ema >= 3) or (doji_count >= 2 and avg_overlap >= 0.55)


def _detect_always_in(
    bars: list[Bar],
    ema20: list[float | None],
    atr14: list[float | None],
    i: int,
) -> AlwaysInState:
    """判定截至第 i 根 K 线收盘的 Always In 状态（仅用历史数据，零未来函数）。"""
    e20 = ema20[i]
    e20_prev = ema20[i - 5] if i >= 5 else None
    atr = atr14[i]
    if e20 is None or e20_prev is None or atr is None or atr <= 0 or i < 20:
        return "TR"

    if _is_barbwire(bars, i, e20, atr):
        return "BARBWIRE"

    # 最近 12 根内是否存在明确的强突破/连续同向推进（确立 Always In）
    lookback = bars[i - 12 : i + 1]
    bull_bo = False
    bear_bo = False
    for k in range(1, len(lookback)):
        cur = lookback[k]
        prv = lookback[k - 1]
        rng_c = max(cur.high - cur.low, 1e-6)
        rng_p = max(prv.high - prv.low, 1e-6)
        body_c = (cur.close - cur.open) / rng_c
        body_p = (prv.close - prv.open) / rng_p
        # 强单根突破 K 或 连续两根实体饱满趋势 K
        if (cur.close - cur.open >= 0.90 * atr and body_c >= 0.55) or (
            body_c >= 0.50 and body_p >= 0.50 and cur.close > prv.close
        ):
            bull_bo = True
        if (cur.open - cur.close >= 0.90 * atr and -body_c >= 0.55) or (
            -body_c >= 0.50 and -body_p >= 0.50 and cur.close < prv.close
        ):
            bear_bo = True

    # 排除无尽回调（连续 2 根实体收在 20EMA 另一侧）
    below_ema_2 = bars[i].close < e20 and bars[i - 1].close < (ema20[i - 1] or e20)
    above_ema_2 = bars[i].close > e20 and bars[i - 1].close > (ema20[i - 1] or e20)

    # 近 12 根站稳 EMA 同侧的比例
    above_cnt = sum(1 for idx in range(i - 11, i + 1) if bars[idx].close >= (ema20[idx] or e20))
    below_cnt = 12 - above_cnt

    if bull_bo and not below_ema_2 and e20 >= e20_prev and above_cnt >= 8:
        return "AIL"
    if bear_bo and not above_ema_2 and e20 <= e20_prev and below_cnt >= 8:
        return "AIS"
    return "TR"


def _is_bull_signal_bar(b: Bar) -> bool:
    rng = b.high - b.low
    if rng <= 1e-6 or b.close <= b.open:
        return False
    body_ratio = (b.close - b.open) / rng
    close_pos = (b.close - b.low) / rng
    return body_ratio >= 0.45 and close_pos >= 0.65


def _is_bear_signal_bar(b: Bar) -> bool:
    rng = b.high - b.low
    if rng <= 1e-6 or b.close >= b.open:
        return False
    body_ratio = (b.open - b.close) / rng
    close_pos = (b.close - b.low) / rng
    return body_ratio >= 0.45 and close_pos <= 0.35


def scan_al_brooks_signals(bars: list[Bar], tick_size: float = 0.01) -> list[AlBrooksSignal]:
    """逐根扫描原版 Al Brooks AIL/AIS 下的 H1/H2 与 L1/L2 合格信号 K 线。"""
    if len(bars) < 30:
        return []
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)

    signals: list[AlBrooksSignal] = []

    for i in range(22, len(bars)):
        state = _detect_always_in(bars, ema20, atr14, i)
        if state not in ("AIL", "AIS"):
            continue
        e20 = ema20[i]
        atr = atr14[i]
        if e20 is None or atr is None or atr <= 0:
            continue

        b = bars[i]

        if state == "AIL" and _is_bull_signal_bar(b):
            # 找最近 15 根内的波段高点（推动浪顶）及回调波段
            win_start = max(0, i - 15)
            swing_hi_idx = max(range(win_start, i), key=lambda k: bars[k].high)
            pb_len = i - swing_hi_idx
            if pb_len < 1 or pb_len > 12:
                continue

            # 确认确实发生过回调（至少有一根低点低于前一根）
            pb_bars = bars[swing_hi_idx : i + 1]
            pb_low = min(x.low for x in pb_bars)
            had_pullback = any(pb_bars[k].low < pb_bars[k - 1].low for k in range(1, len(pb_bars)))
            if not had_pullback:
                continue

            # 统计回调中已经出现过的“向上尝试（高点越过前一根）”次数，区分 H1 与 H2
            attempts = 0
            in_down_leg = False
            for k in range(1, len(pb_bars)):
                if pb_bars[k].low < pb_bars[k - 1].low:
                    in_down_leg = True
                if in_down_leg and k < len(pb_bars) - 1 and pb_bars[k].high > pb_bars[k - 1].high:
                    attempts += 1
                    in_down_leg = False

            setup: SetupKind = "H1" if attempts == 0 else "H2"
            if attempts >= 2:
                continue  # 超过 2 次失败尝试不再强行顺势

            # 回调需靠近或轻踩 EMA20（不追离 EMA20 过远的高潮）
            if pb_low > e20 + 1.2 * atr:
                continue

            # 计算推动浪起点用于 MM 等幅测算 (AB=CD)
            leg_start_lo = min(x.low for x in bars[max(0, swing_hi_idx - 12) : swing_hi_idx + 1])
            leg_height = max(bars[swing_hi_idx].high - leg_start_lo, atr)

            trigger = round(b.high + tick_size, 2)
            stop = round(pb_low - 0.10 * atr, 2)
            risk = trigger - stop
            if risk <= 0 or risk < 0.35 * atr or risk / trigger > 0.018:
                continue

            signals.append(
                AlBrooksSignal(
                    index=i,
                    time=b.time,
                    always_in="AIL",
                    setup=setup,
                    side="LONG",
                    trigger_price=trigger,
                    stop_price=stop,
                    target_2r=round(trigger + 2.0 * risk, 2),
                    mm_target=round(pb_low + leg_height, 2),
                    signal_bar_low=b.low,
                    signal_bar_high=b.high,
                    ema20=round(e20, 2),
                    atr14=round(atr, 4),
                    pullback_bars=pb_len,
                )
            )

        elif state == "AIS" and _is_bear_signal_bar(b):
            win_start = max(0, i - 15)
            swing_lo_idx = min(range(win_start, i), key=lambda k: bars[k].low)
            pb_len = i - swing_lo_idx
            if pb_len < 1 or pb_len > 12:
                continue

            pb_bars = bars[swing_lo_idx : i + 1]
            pb_high = max(x.high for x in pb_bars)
            had_pullback = any(pb_bars[k].high > pb_bars[k - 1].high for k in range(1, len(pb_bars)))
            if not had_pullback:
                continue

            attempts = 0
            in_up_leg = False
            for k in range(1, len(pb_bars)):
                if pb_bars[k].high > pb_bars[k - 1].high:
                    in_up_leg = True
                if in_up_leg and k < len(pb_bars) - 1 and pb_bars[k].low < pb_bars[k - 1].low:
                    attempts += 1
                    in_up_leg = False

            setup = "L1" if attempts == 0 else "L2"
            if attempts >= 2:
                continue

            if pb_high < e20 - 1.2 * atr:
                continue

            leg_start_hi = max(x.high for x in bars[max(0, swing_lo_idx - 12) : swing_lo_idx + 1])
            leg_height = max(leg_start_hi - bars[swing_lo_idx].low, atr)

            trigger = round(b.low - tick_size, 2)
            stop = round(pb_high + 0.10 * atr, 2)
            risk = stop - trigger
            if risk <= 0 or risk < 0.35 * atr or risk / trigger > 0.018:
                continue

            signals.append(
                AlBrooksSignal(
                    index=i,
                    time=b.time,
                    always_in="AIS",
                    setup=setup,
                    side="SHORT",
                    trigger_price=trigger,
                    stop_price=stop,
                    target_2r=round(trigger - 2.0 * risk, 2),
                    mm_target=round(pb_high - leg_height, 2),
                    signal_bar_low=b.low,
                    signal_bar_high=b.high,
                    ema20=round(e20, 2),
                    atr14=round(atr, 4),
                    pullback_bars=pb_len,
                )
            )

    return signals


def backtest_al_brooks_intraday(
    symbol: str,
    bars: list[Bar],
    *,
    exit_mode: Literal["fixed_2r", "split_2r_ema20"] = "fixed_2r",
    use_premise_check: bool = False,
    slip_pct: float = 0.0003,
) -> list[AlBrooksTrade]:
    """严格按原版 Stop Order（仅下一根有效）+ 结构止损 + 2R/分批 + 可选 Premise Check 回测。"""
    signals = scan_al_brooks_signals(bars)
    sig_by_idx = {s.index: s for s in signals}
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)

    trades: list[AlBrooksTrade] = []
    in_trade = False
    active_sig: AlBrooksSignal | None = None
    entry_px = 0.0
    stop_px = 0.0
    risk_r = 0.0
    half_taken = False
    realized_r = 0.0
    entry_t = 0
    entry_day = ""
    entry_bucket = ""
    bars_held = 0

    for i in range(1, len(bars)):
        b = bars[i]
        dt = datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ)
        day_str = dt.strftime("%Y-%m-%d")
        hm = dt.hour * 60 + dt.minute

        if in_trade and active_sig is not None:
            bars_held += 1
            side = active_sig.side
            # 1) 优先保守判定止损
            hit_stop = (b.low <= stop_px) if side == "LONG" else (b.high >= stop_px)
            if hit_stop:
                rem = 0.5 if half_taken else 1.0
                ex = stop_px * (1 - slip_pct if side == "LONG" else 1 + slip_pct)
                pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                trades.append(
                    AlBrooksTrade(
                        symbol=symbol,
                        setup=active_sig.setup,
                        side=side,
                        entry_time=entry_t,
                        exit_time=b.time,
                        entry_price=entry_px,
                        stop_price=stop_px,
                        r_multiple=round(realized_r + rem * pnl_r, 3),
                        exit_reason="STOP" if not half_taken else "BE_STOP",
                        session_bucket=entry_bucket,
                    )
                )
                in_trade = False
                continue

            # 2) 检查 2R 目标
            t2 = entry_px + 2.0 * risk_r if side == "LONG" else entry_px - 2.0 * risk_r
            hit_2r = (b.high >= t2) if side == "LONG" else (b.low <= t2)
            if hit_2r and not half_taken:
                if exit_mode == "fixed_2r":
                    ex = t2 * (1 - slip_pct if side == "LONG" else 1 + slip_pct)
                    pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                    trades.append(
                        AlBrooksTrade(
                            symbol=symbol,
                            setup=active_sig.setup,
                            side=side,
                            entry_time=entry_t,
                            exit_time=b.time,
                            entry_price=entry_px,
                            stop_price=stop_px,
                            r_multiple=round(pnl_r, 3),
                            exit_reason="TP_2R",
                            session_bucket=entry_bucket,
                        )
                    )
                    in_trade = False
                    continue
                else:
                    half_taken = True
                    realized_r += 0.5 * 2.0
                    stop_px = entry_px  # 推至保本

            # 3) 可选 Premise Check：入场后 1~2 根内出现强势反向吞没跌破信号 K 底部，假设失效提前防守
            if use_premise_check and not half_taken and bars_held <= 2:
                failed = (
                    (side == "LONG" and b.close < active_sig.signal_bar_low and b.close < b.open)
                    or (side == "SHORT" and b.close > active_sig.signal_bar_high and b.close > b.open)
                )
                if failed:
                    ex = b.close * (1 - slip_pct if side == "LONG" else 1 + slip_pct)
                    pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                    trades.append(
                        AlBrooksTrade(
                            symbol=symbol,
                            setup=active_sig.setup,
                            side=side,
                            entry_time=entry_t,
                            exit_time=b.time,
                            entry_price=entry_px,
                            stop_price=stop_px,
                            r_multiple=round(pnl_r, 3),
                            exit_reason="PREMISE_EXIT",
                            session_bucket=entry_bucket,
                        )
                    )
                    in_trade = False
                    continue

            # 4) 分批模式余仓按 20EMA 收盘跌破/涨破跟踪，或 15:50/跨日强平
            e20 = ema20[i]
            trail_exit = (
                half_taken
                and e20 is not None
                and ((side == "LONG" and b.close < e20) or (side == "SHORT" and b.close > e20))
            )
            if trail_exit or hm >= 15 * 60 + 50 or day_str != entry_day:
                rem = 0.5 if half_taken else 1.0
                ex = b.close * (1 - slip_pct if side == "LONG" else 1 + slip_pct)
                pnl_r = ((ex - entry_px) if side == "LONG" else (entry_px - ex)) / risk_r
                trades.append(
                    AlBrooksTrade(
                        symbol=symbol,
                        setup=active_sig.setup,
                        side=side,
                        entry_time=entry_t,
                        exit_time=b.time,
                        entry_price=entry_px,
                        stop_price=stop_px,
                        r_multiple=round(realized_r + rem * pnl_r, 3),
                        exit_reason="TRAIL_EMA20" if trail_exit else "EOD",
                        session_bucket=entry_bucket,
                    )
                )
                in_trade = False
            continue

        # 未持仓：检查前一根 (i-1) 是否有挂出的 Stop Order 在本根 (i) 触发
        prev_sig = sig_by_idx.get(i - 1)
        if prev_sig is None:
            continue
        prev_dt = datetime.fromtimestamp(prev_sig.time, tz=timezone.utc).astimezone(NY_TZ)
        if prev_dt.strftime("%Y-%m-%d") != day_str:
            continue  # 跨日取消前日未触发挂单
        if hm < 9 * 60 + 45 or hm > 15 * 60 + 15:
            continue

        triggered = False
        base_fill = 0.0
        if prev_sig.side == "LONG" and b.high >= prev_sig.trigger_price:
            triggered = True
            base_fill = max(b.open, prev_sig.trigger_price)
        elif prev_sig.side == "SHORT" and b.low <= prev_sig.trigger_price:
            triggered = True
            base_fill = min(b.open, prev_sig.trigger_price)

        if not triggered:
            continue

        fill_px = base_fill * (1 + slip_pct if prev_sig.side == "LONG" else 1 - slip_pct)
        r_dist = (fill_px - prev_sig.stop_price) if prev_sig.side == "LONG" else (prev_sig.stop_price - fill_px)
        if r_dist <= 0:
            continue

        # 严格保守：如果触发同一根 K 线直接反杀打穿止损，立刻按止损结单
        same_bar_stop = (
            (prev_sig.side == "LONG" and b.low <= prev_sig.stop_price)
            or (prev_sig.side == "SHORT" and b.high >= prev_sig.stop_price)
        )
        bucket = (
            "早盘(09:45-10:30)"
            if hm < 10 * 60 + 30
            else ("午盘(10:30-13:30)" if hm < 13 * 60 + 30 else "尾盘(13:30-15:15)")
        )
        if same_bar_stop:
            ex = prev_sig.stop_price * (1 - slip_pct if prev_sig.side == "LONG" else 1 + slip_pct)
            pnl_r = ((ex - fill_px) if prev_sig.side == "LONG" else (fill_px - ex)) / r_dist
            trades.append(
                AlBrooksTrade(
                    symbol=symbol,
                    setup=prev_sig.setup,
                    side=prev_sig.side,
                    entry_time=b.time,
                    exit_time=b.time,
                    entry_price=fill_px,
                    stop_price=prev_sig.stop_price,
                    r_multiple=round(pnl_r, 3),
                    exit_reason="SAME_BAR_STOP",
                    session_bucket=bucket,
                )
            )
            continue

        in_trade = True
        active_sig = prev_sig
        entry_px = fill_px
        stop_px = prev_sig.stop_price
        risk_r = r_dist
        half_taken = False
        realized_r = 0.0
        entry_t = b.time
        entry_day = day_str
        entry_bucket = bucket
        bars_held = 0

    return trades

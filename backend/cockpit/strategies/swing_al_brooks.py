"""1D 波段正股主力轨道：Volman 紧贴蓄力起爆 (BU) + Al Brooks 突破回踩颈线确认 (BOPB) 双核双向系统。

可视化输出（TradingView 专业回测风格，告别长串文字重叠）：
- strategy_trades：每笔交易真实的 [入场价 -> 出场价] 斜向轨迹段 + 持仓期间逐日动态止损/保本阶梯线 (stop_points)
- strategy_markers：2~4 字符极简短角标（入场 BU / PB，出场 +4.9R / -1.0R / 0R）
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from ..models import (
    Bar,
    IndicatorPoint,
    KeyLevel,
    StrategyMarker,
    StrategyTradeSegment,
    SwingRadarItem,
    SwingRadarResponse,
    SwingSetupTag,
    SwingStrategyId,
)
from ..services.market_service import MarketService
from .al_brooks import _atr, _ema

NY_TZ = ZoneInfo("America/New_York")


@dataclass
class OpenSimTrade:
    side: Literal["LONG", "SHORT"]
    setup: SwingSetupTag
    entry_time: int
    entry_price: float
    initial_stop: float
    active_stop: float
    risk_r: float
    be_active: bool
    half_locked: bool
    trail_exit_ref: float | None
    floating_r: float


STRATEGY_NAMES: dict[SwingStrategyId, str] = {
    "pullback": "方案1：纯做多 · 均线回踩低吸 (20EMA/50SMA)",
    "combo_a": "方案2：回踩低吸 + Qullamaggie 旗形突破",
    "combo_b": "方案3：回踩低吸 + Connors RSI-2 超跌反弹",
    "legacy_pa": "旧版对照：Volman BU + 颈线回踩 BOPB",
}


def _calc_rsi(closes: list[float], period: int = 2) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n < period + 1:
        return out
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        diff = closes[i] - closes[i - 1]
        if diff > 0:
            gains[i] = diff
        else:
            losses[i] = -diff
    avg_g = sum(gains[1 : period + 1]) / period
    avg_l = sum(losses[1 : period + 1]) / period
    out[period] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    for i in range(period + 1, n):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        out[i] = 100.0 if avg_l == 0 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    return out


def _classic_entry_meta(setup: SwingSetupTag) -> tuple[str, str]:
    if setup == "PB20":
        return "回20", "#2dd4bf"
    if setup == "PB50":
        return "回50", "#22c55e"
    if setup == "FLAG":
        return "旗形", "#38bdf8"
    if setup == "RSI2":
        return "超跌", "#a78bfa"
    return ("BU" if setup == "BU" else "PB"), "#22c55e"


def simulate_classic_long_lifecycle(
    bars: list[Bar],
    strategy_id: SwingStrategyId,
) -> tuple[
    list[StrategyMarker],
    list[StrategyTradeSegment],
    OpenSimTrade | None,
]:
    """纯做多 1D 经典波段引擎：支持 pullback / combo_a / combo_b，带半仓止盈角标。"""
    n = len(bars)
    if n < 60:
        return [], [], None

    closes = [b.close for b in bars]
    vols = [b.volume for b in bars]
    sma5 = _rolling_sma(closes, 5)
    ema10 = _ema(closes, 10)
    ema20 = _ema(closes, 20)
    sma50 = _rolling_sma(closes, 50)
    sma200 = _rolling_sma(closes, 200)
    atr14 = _atr(bars, 14)
    vol20 = _rolling_sma(vols, 20)
    rsi2 = _calc_rsi(closes, 2)

    allow_flag = strategy_id == "combo_a"
    allow_rsi2 = strategy_id == "combo_b"

    markers: list[StrategyMarker] = []
    segments: list[StrategyTradeSegment] = []

    in_t = False
    setup_cur: SwingSetupTag = "PB20"
    ep = init_sp = sp = rr = rz = 0.0
    half_done = False
    entry_i = 0
    entry_ts = 0
    stop_track: list[IndicatorPoint] = []

    def _close_long(exit_bar: Bar, exit_px: float, pnl_r: float) -> None:
        nonlocal in_t
        stop_track.append(IndicatorPoint(time=exit_bar.time, value=round(sp, 2)))
        if abs(pnl_r) <= 0.08:
            status: Literal["WIN", "LOSS", "BE", "OPEN"] = "BE"
            lbl, clr, shp = "0R", "#94a3b8", "circle"
        elif pnl_r > 0:
            status = "WIN"
            lbl, clr, shp = f"{pnl_r:+.1f}R", "#facc15", "circle"
        else:
            status = "LOSS"
            lbl, clr, shp = f"{pnl_r:.1f}R", "#fb923c", "square"

        markers.append(
            StrategyMarker(
                time=exit_bar.time,
                label=lbl,
                color=clr,
                position="aboveBar",
                shape=shp,  # type: ignore[arg-type]
                trigger_price=round(exit_px, 2),
                stop_price=round(sp, 2),
            )
        )
        segments.append(
            StrategyTradeSegment(
                side="LONG",
                setup=setup_cur,
                status=status,
                entry_time=entry_ts,
                entry_price=round(ep, 2),
                exit_time=exit_bar.time,
                exit_price=round(exit_px, 2),
                initial_stop=round(init_sp, 2),
                r_multiple=round(pnl_r, 2),
                stop_points=list(stop_track),
            )
        )
        in_t = False

    start_idx = 205 if n >= 215 else 55

    for i in range(start_idx, n):
        b = bars[i]
        s5, e10, e20 = sma5[i], ema10[i], ema20[i]
        s50, s200 = sma50[i], sma200[i]
        atr, v20, r2 = atr14[i], vol20[i], rsi2[i]
        if e20 is None or s50 is None or atr is None or atr <= 0:
            continue

        if in_t:
            # 1) 止损 / 保本离场
            if b.low <= sp:
                rem = 0.5 if half_done else 1.0
                ex = min(b.open, sp) if b.open < sp else sp
                pnl_r = rz + rem * ((ex - ep) / rr)
                _close_long(b, ex, pnl_r)
                continue

            # 2) RSI-2 短线反弹：收盘站上 5SMA 直接全平止盈
            if setup_cur == "RSI2":
                if s5 is not None and b.close > s5:
                    pnl_r = (b.close - ep) / rr
                    _close_long(b, b.close, pnl_r)
                    continue
                stop_track.append(IndicatorPoint(time=b.time, value=round(sp, 2)))
                continue

            # 3) 趋势波段（回踩 / 旗形）：急涨先卖一半 + 剩半仓推保本
            if not half_done:
                hit_2r = b.high >= ep + 2.0 * rr
                hit_qulla_4d = (
                    setup_cur == "FLAG" and (i - entry_i) >= 4 and b.close > ep + 0.5 * rr
                )
                if hit_2r or hit_qulla_4d:
                    half_done = True
                    if hit_2r:
                        hp = max(b.open, ep + 2.0 * rr) if b.open > ep + 2.0 * rr else ep + 2.0 * rr
                        half_lbl = "半+2R"
                    else:
                        hp = b.close
                        half_lbl = "半仓"
                    rz += 0.5 * ((hp - ep) / rr)
                    sp = ep
                    markers.append(
                        StrategyMarker(
                            time=b.time,
                            label=half_lbl,
                            color="#fde047",
                            position="aboveBar",
                            shape="circle",
                            trigger_price=round(hp, 2),
                            stop_price=round(sp, 2),
                        )
                    )

            # 4) 剩半仓按均线跟踪离场（旗形跟 10EMA，回踩跟 20EMA）
            tma = e10 if (setup_cur == "FLAG" and e10 is not None) else e20
            if half_done and tma is not None and b.close < tma:
                pnl_r = rz + 0.5 * ((b.close - ep) / rr)
                _close_long(b, b.close, pnl_r)
                continue

            stop_track.append(IndicatorPoint(time=b.time, value=round(sp, 2)))
            continue

        # 未持仓：按优先级扫描纯做多信号
        found: tuple[SwingSetupTag, float, float] | None = None
        s50_prev = sma50[i - 10] if i >= 10 else None
        above_long_trend = (
            (s50 > s200 and b.close > s200) if s200 is not None else (b.close > s50)
        )

        # 核 A：均线回踩低吸（20EMA / 50SMA）
        if (
            s50_prev is not None
            and above_long_trend
            and s50 > s50_prev
            and b.close <= e20 + 1.3 * atr
        ):
            bar_rng = max(b.high - b.low, 1e-6)
            cp = (b.close - b.low) / bar_rng
            if b.close > b.open and cp >= 0.55 and b.close > bars[i - 1].close:
                recent4 = bars[i - 3 : i + 1]
                swing_low = min(x.low for x in recent4)
                hi15 = max(x.high for x in bars[max(0, i - 15) : i])
                if hi15 > b.close:
                    hit_e20 = (
                        swing_low <= e20 + 0.25 * atr
                        and b.close >= e20
                        and swing_low >= s50 - 0.3 * atr
                    )
                    hit_s50 = (
                        swing_low <= s50 + 0.35 * atr
                        and b.close >= s50
                        and swing_low >= s50 - 0.8 * atr
                    )
                    if hit_e20 or hit_s50:
                        stp = round(swing_low - 0.15 * atr, 2)
                        rd = b.close - stp
                        if 0.4 * atr <= rd <= 2.2 * atr and (rd / max(b.close, 1e-6)) <= 0.08:
                            found = ("PB20" if hit_e20 else "PB50", round(b.close, 2), stp)

        # 核 B：Qullamaggie 强势股旗形突破（仅 combo_a）
        if (
            found is None
            and allow_flag
            and i >= 60
            and e10 is not None
            and v20 is not None
            and v20 > 0
            and e10 > e20 > s50
            and (s200 is None or b.close > s200)
        ):
            lo60 = min(x.low for x in bars[i - 60 : i])
            hi60 = max(x.high for x in bars[i - 60 : i])
            if (hi60 - lo60) / max(lo60, 1e-6) >= 0.20:
                flag = bars[i - 5 : i]
                f_hi = max(x.high for x in flag)
                f_lo = min(x.low for x in flag)
                if (
                    f_lo <= e20 + 0.6 * atr
                    and f_lo >= e20 - 0.8 * atr
                    and (f_hi - f_lo) <= 2.0 * atr
                    and b.close > f_hi
                    and b.close > b.open
                    and b.volume >= v20 * 1.1
                ):
                    stp = round(min(b.low, f_lo) - 0.1 * atr, 2)
                    rd = b.close - stp
                    if 0.35 * atr <= rd <= 2.0 * atr and (rd / max(b.close, 1e-6)) <= 0.08:
                        found = ("FLAG", round(b.close, 2), stp)

        # 核 C：Larry Connors RSI-2 超跌反弹（仅 combo_b）
        if (
            found is None
            and allow_rsi2
            and r2 is not None
            and r2 < 10.0
            and (s200 is None or b.close > s200)
        ):
            rd = min(2.5 * atr, b.close * 0.07)
            if rd > 0:
                found = ("RSI2", round(b.close, 2), round(b.close - rd, 2))

        if found is None:
            continue

        st_tag, fp, stp = found
        rd = fp - stp
        if rd <= 0:
            continue

        lbl, clr = _classic_entry_meta(st_tag)
        markers.append(
            StrategyMarker(
                time=b.time,
                label=lbl,
                color=clr,
                position="belowBar",
                shape="arrowUp",
                trigger_price=fp,
                stop_price=stp,
            )
        )
        in_t = True
        setup_cur = st_tag
        ep = fp
        init_sp = sp = stp
        rr = rd
        rz = 0.0
        half_done = False
        entry_i = i
        entry_ts = b.time
        stop_track = [IndicatorPoint(time=b.time, value=round(stp, 2))]

    open_trade: OpenSimTrade | None = None
    if in_t:
        last_b = bars[-1]
        last_px = round(last_b.close, 2)
        rem = 0.5 if half_done else 1.0
        fl_r = round(rz + rem * ((last_px - ep) / rr), 2)
        if setup_cur == "RSI2":
            t_ref = sma5[-1]
        elif setup_cur == "FLAG":
            t_ref = ema10[-1]
        else:
            t_ref = ema20[-1]
        open_trade = OpenSimTrade(
            side="LONG",
            setup=setup_cur,
            entry_time=entry_ts,
            entry_price=round(ep, 2),
            initial_stop=round(init_sp, 2),
            active_stop=round(sp, 2),
            risk_r=rr,
            be_active=half_done,
            half_locked=half_done,
            trail_exit_ref=round(t_ref, 2) if t_ref is not None else None,
            floating_r=fl_r,
        )
        segments.append(
            StrategyTradeSegment(
                side="LONG",
                setup=setup_cur,
                status="OPEN",
                entry_time=entry_ts,
                entry_price=round(ep, 2),
                exit_time=last_b.time,
                exit_price=last_px,
                initial_stop=round(init_sp, 2),
                r_multiple=fl_r,
                stop_points=list(stop_track),
            )
        )

    markers.sort(key=lambda m: m.time)
    return markers, segments, open_trade


def _rolling_sma(vals: list[float], period: int) -> list[float | None]:
    n = len(vals)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    s = sum(vals[:period])
    out[period - 1] = s / period
    for i in range(period, n):
        s += vals[i] - vals[i - period]
        out[i] = s / period
    return out


def _ny_date_str(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(NY_TZ).strftime("%Y-%m-%d")


def _short_tag(setup: Literal["BU", "BOPB"]) -> str:
    return "BU" if setup == "BU" else "PB"


def compute_spy_bear_dates(spy_bars: list[Bar]) -> set[str]:
    """提取 SPY 日线收盘位于 50SMA 下方的弱势日期集合，供日线空头共振过滤使用。"""
    if len(spy_bars) < 55:
        return set()
    closes = [b.close for b in spy_bars]
    sma50 = _rolling_sma(closes, 50)
    bear_dates: set[str] = set()
    for i in range(50, len(spy_bars)):
        s50 = sma50[i]
        if s50 is not None and spy_bars[i].close < s50:
            bear_dates.add(_ny_date_str(spy_bars[i].time))
    return bear_dates


def _check_regime(
    bars: list[Bar],
    ema20: list[float | None],
    sma50: list[float | None],
    sma200: list[float | None],
    i: int,
    *,
    is_daily: bool,
    spy_bear_dates: set[str] | None,
) -> tuple[bool, bool, bool]:
    if i < 55:
        return False, False, False
    b = bars[i]
    e20, e20p = ema20[i], ema20[i - 5]
    s50, s50p = sma50[i], sma50[i - 5]
    s200 = sma200[i]
    if None in (e20, e20p, s50, s50p):
        return False, False, False
    assert e20 is not None and e20p is not None and s50 is not None and s50p is not None

    if s200 is not None:
        bull = e20 > e20p and b.close > s50 and (s50 > s200 or b.close > s200)
        raw_bear = e20 < e20p and b.close < s50 and s50 < s200 and s50 < s50p
    else:
        bull = e20 > e20p and b.close > s50 and s50 >= s50p
        raw_bear = e20 < e20p and b.close < s50 and s50 < s50p

    if not is_daily:
        return bull, raw_bear, raw_bear

    spy_ok = True if spy_bear_dates is None else (_ny_date_str(b.time) in spy_bear_dates)
    return bull, (raw_bear and spy_ok), raw_bear


def _scan_dual_core_signals(
    bars: list[Bar],
    *,
    is_daily: bool = True,
    spy_bear_dates: set[str] | None = None,
) -> tuple[
    dict[int, tuple[Literal["LONG", "SHORT"], Literal["BU", "BOPB"], float, float]],
    tuple[Literal["LONG", "SHORT"], float, int] | None,
]:
    n = len(bars)
    signals: dict[int, tuple[Literal["LONG", "SHORT"], Literal["BU", "BOPB"], float, float]] = {}
    if n < 60:
        return signals, None

    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    sma50 = _rolling_sma(closes, 50)
    sma200 = _rolling_sma(closes, 200)
    atr14 = _atr(bars, 14)

    start_idx = 205 if n >= 215 else 55
    last_bo: tuple[Literal["LONG", "SHORT"], float, int] | None = None

    for i in range(start_idx, n):
        e20 = ema20[i]
        atr = atr14[i]
        if e20 is None or atr is None or atr <= 0:
            continue
        b = bars[i]
        cp = (b.close - b.low) / max(b.high - b.low, 1e-6)
        bull, bear, _ = _check_regime(
            bars, ema20, sma50, sma200, i, is_daily=is_daily, spy_bear_dates=spy_bear_dates
        )

        box_hi = max(x.high for x in bars[i - 22 : i - 1])
        box_lo = min(x.low for x in bars[i - 22 : i - 1])
        if b.close > box_hi and (b.close - b.open) >= 0.75 * atr and bull:
            last_bo = ("LONG", box_hi, i)
        elif b.close < box_lo and (b.open - b.close) >= 0.75 * atr and bear:
            last_bo = ("SHORT", box_lo, i)

        # 核 1：Volman 紧贴蓄力盒突破 (BU)
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        bu = bars[i - 3 : i + 1]
        hi, lo = max(x.high for x in bu), min(x.low for x in bu)
        span = hi - lo
        if 1e-6 < span <= 1.35 * atr:
            bp = (b.close - lo) / span
            if bull and abs(hi - res) <= 0.35 * atr and lo >= e20 - 0.35 * atr and bp >= 0.45:
                trig = round(max(res, hi) + 0.02 * atr, 2)
                stp = round(lo - 0.12 * atr, 2)
                if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                    signals[i] = ("LONG", "BU", trig, stp)
                    continue
            elif bear and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and bp <= 0.55:
                trig = round(min(sup, lo) - 0.02 * atr, 2)
                stp = round(hi + 0.12 * atr, 2)
                if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                    signals[i] = ("SHORT", "BU", trig, stp)
                    continue

        # 核 2：Al Brooks 突破后 1~5 根首次回踩原箱体颈线确认 (BOPB)
        if last_bo is not None:
            bs, lvl, bi = last_bo
            if i - bi > 5:
                last_bo = None
            elif i > bi:
                if (
                    bs == "LONG"
                    and bull
                    and abs(b.low - lvl) <= 0.42 * atr
                    and b.close >= lvl
                    and b.close > b.open
                    and cp >= 0.60
                ):
                    trig = round(b.high + 0.02 * atr, 2)
                    stp = round(min(b.low, lvl) - 0.18 * atr, 2)
                    if 0.35 * atr <= (trig - stp) <= 2.0 * atr:
                        signals[i] = ("LONG", "BOPB", trig, stp)
                        last_bo = None
                elif (
                    bs == "SHORT"
                    and bear
                    and abs(b.high - lvl) <= 0.42 * atr
                    and b.close <= lvl
                    and b.close < b.open
                    and cp <= 0.40
                ):
                    trig = round(b.low - 0.02 * atr, 2)
                    stp = round(max(b.high, lvl) + 0.18 * atr, 2)
                    if 0.35 * atr <= (stp - trig) <= 2.0 * atr:
                        signals[i] = ("SHORT", "BOPB", trig, stp)
                        last_bo = None

    return signals, last_bo


def simulate_swing_lifecycle(
    bars: list[Bar],
    *,
    is_daily: bool = True,
    spy_bear_dates: set[str] | None = None,
) -> tuple[
    list[StrategyMarker],
    list[StrategyTradeSegment],
    OpenSimTrade | None,
    dict[int, tuple[Literal["LONG", "SHORT"], Literal["BU", "BOPB"], float, float]],
    tuple[Literal["LONG", "SHORT"], float, int] | None,
]:
    """生成极简角标 (markers) + 真实成交价格连线与止损阶梯线 (trade_segments) + 在途状态。"""
    signals, last_bo = _scan_dual_core_signals(
        bars, is_daily=is_daily, spy_bear_dates=spy_bear_dates
    )
    n = len(bars)
    if n < 60:
        return [], [], None, signals, last_bo

    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    ema9 = _ema(closes, 9)
    markers: list[StrategyMarker] = []
    segments: list[StrategyTradeSegment] = []

    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    setup_cur: Literal["BU", "BOPB"] = "BU"
    ep = init_sp = sp = rr = rz = 0.0
    be = hd = False
    entry_ts = 0
    stop_track: list[IndicatorPoint] = []
    short_cap_r = 2.0 if is_daily else 2.8
    short_sc_r = 1.2 if is_daily else 1.4

    def _close_trade(exit_bar: Bar, exit_px: float, pnl_r: float) -> None:
        nonlocal in_t
        stop_track.append(IndicatorPoint(time=exit_bar.time, value=round(sp, 2)))
        if abs(pnl_r) <= 0.08:
            status: Literal["WIN", "LOSS", "BE", "OPEN"] = "BE"
            lbl, clr, shp = "0R", "#94a3b8", "circle"
        elif pnl_r > 0:
            status = "WIN"
            lbl, clr, shp = f"{pnl_r:+.1f}R", "#facc15", "circle"
        else:
            status = "LOSS"
            lbl, clr, shp = f"{pnl_r:.1f}R", "#fb923c", "square"

        markers.append(
            StrategyMarker(
                time=exit_bar.time,
                label=lbl,
                color=clr,
                position="aboveBar" if side == "LONG" else "belowBar",
                shape=shp,  # type: ignore[arg-type]
                trigger_price=exit_px,
                stop_price=round(sp, 2),
            )
        )
        segments.append(
            StrategyTradeSegment(
                side=side,
                setup=setup_cur,
                status=status,
                entry_time=entry_ts,
                entry_price=ep,
                exit_time=exit_bar.time,
                exit_price=exit_px,
                initial_stop=init_sp,
                r_multiple=pnl_r,
                stop_points=list(stop_track),
            )
        )
        in_t = False

    start_idx = 206 if n >= 216 else 56

    for i in range(start_idx, n):
        b = bars[i]
        e20 = ema20[i]
        e9 = ema9[i]

        if in_t:
            # 1) 止损或保本离场
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                ex = round(
                    (min(b.open, sp) if b.open < sp else sp)
                    if side == "LONG"
                    else (max(b.open, sp) if b.open > sp else sp),
                    2,
                )
                pnl_r = round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 2)
                _close_trade(b, ex, pnl_r)
                continue

            # 2) 空单目标封顶止盈
            if side == "SHORT" and b.low <= ep - short_cap_r * rr:
                rem = 0.5 if hd else 1.0
                ex = round(ep - short_cap_r * rr, 2)
                pnl_r = round(rz + rem * short_cap_r, 2)
                _close_trade(b, ex, pnl_r)
                continue

            # 3) 空单半仓锁利推保本
            if side == "SHORT" and not hd and b.low <= ep - short_sc_r * rr:
                hd = be = True
                rz += 0.5 * short_sc_r
                sp = ep

            # 4) 推保本检查
            if not be:
                be_lvl = 1.45 if side == "LONG" else 1.15
                be_px = ep + be_lvl * rr if side == "LONG" else ep - be_lvl * rr
                if (side == "LONG" and b.high >= be_px) or (side == "SHORT" and b.low <= be_px):
                    be = True
                    sp = ep

            # 5) 均线趋势止盈离场
            trail_ma = e20 if side == "LONG" else e9
            if be and trail_ma is not None and (
                (side == "LONG" and b.close < trail_ma) or (side == "SHORT" and b.close > trail_ma)
            ):
                rem = 0.5 if hd else 1.0
                ex = round(b.close, 2)
                pnl_r = round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 2)
                _close_trade(b, ex, pnl_r)
                continue

            stop_track.append(IndicatorPoint(time=b.time, value=round(sp, 2)))
            continue

        # 未持仓：检查上一根信号是否在当根触发
        sig = signals.get(i - 1)
        if sig is None:
            continue
        ss, st_name, trig, stp = sig
        if (ss == "LONG" and b.high < trig) or (ss == "SHORT" and b.low > trig):
            continue

        fp = round(max(b.open, trig) if ss == "LONG" else min(b.open, trig), 2)
        rd = (fp - stp) if ss == "LONG" else (stp - fp)
        if rd <= 0:
            continue

        tag = _short_tag(st_name)
        markers.append(
            StrategyMarker(
                time=b.time,
                label=tag if ss == "LONG" else f"空{tag}",
                color=("#2dd4bf" if st_name == "BU" else "#22c55e")
                if ss == "LONG"
                else ("#fb7185" if st_name == "BU" else "#ef4444"),
                position="belowBar" if ss == "LONG" else "aboveBar",
                shape="arrowUp" if ss == "LONG" else "arrowDown",
                trigger_price=fp,
                stop_price=stp,
            )
        )

        in_t = True
        side = ss
        setup_cur = st_name
        ep = fp
        init_sp = stp
        sp = stp
        rr = rd
        rz = 0.0
        be = False
        hd = False
        entry_ts = b.time
        stop_track = [IndicatorPoint(time=b.time, value=round(stp, 2))]

        # 同根穿损保护
        if (ss == "LONG" and b.low <= stp) or (ss == "SHORT" and b.high >= stp):
            _close_trade(b, stp, -1.0)

    # 最新一根待触发预埋信号
    if not in_t and (n - 1) in signals:
        ss, st_name, trig, stp = signals[n - 1]
        last_b = bars[-1]
        tag = _short_tag(st_name)
        markers.append(
            StrategyMarker(
                time=last_b.time,
                label=f"待{tag}" if ss == "LONG" else f"待空{tag}",
                color="#38bdf8" if ss == "LONG" else "#f43f5e",
                position="belowBar" if ss == "LONG" else "aboveBar",
                shape="arrowUp" if ss == "LONG" else "arrowDown",
                trigger_price=trig,
                stop_price=stp,
            )
        )

    open_trade: OpenSimTrade | None = None
    if in_t:
        last_b = bars[-1]
        last_px = round(last_b.close, 2)
        rem = 0.5 if hd else 1.0
        fl_r = round(rz + rem * ((last_px - ep if side == "LONG" else ep - last_px) / rr), 2)
        t_ref = ema20[-1] if side == "LONG" else ema9[-1]
        open_trade = OpenSimTrade(
            side=side,
            setup=setup_cur,
            entry_time=entry_ts,
            entry_price=ep,
            initial_stop=init_sp,
            active_stop=sp,
            risk_r=rr,
            be_active=be,
            half_locked=hd,
            trail_exit_ref=round(t_ref, 2) if t_ref is not None else None,
            floating_r=fl_r,
        )
        segments.append(
            StrategyTradeSegment(
                side=side,
                setup=setup_cur,
                status="OPEN",
                entry_time=entry_ts,
                entry_price=ep,
                exit_time=last_b.time,
                exit_price=last_px,
                initial_stop=init_sp,
                r_multiple=fl_r,
                stop_points=list(stop_track),
            )
        )

    markers.sort(key=lambda m: m.time)
    return markers, segments, open_trade, signals, last_bo


def collect_swing_chart_overlays(
    bars: list[Bar],
    is_daily: bool = True,
    spy_bear_dates: set[str] | None = None,
    strategy_id: SwingStrategyId = "legacy_pa",
) -> tuple[list[StrategyMarker], list[StrategyTradeSegment]]:
    if is_daily and strategy_id != "legacy_pa":
        markers, segments, _ = simulate_classic_long_lifecycle(bars, strategy_id=strategy_id)
        return markers, segments
    markers, segments, _, _, _ = simulate_swing_lifecycle(
        bars, is_daily=is_daily, spy_bear_dates=spy_bear_dates
    )
    return markers, segments


def collect_swing_chart_markers(
    bars: list[Bar],
    is_daily: bool = True,
    spy_bear_dates: set[str] | None = None,
    strategy_id: SwingStrategyId = "legacy_pa",
) -> list[StrategyMarker]:
    markers, _ = collect_swing_chart_overlays(
        bars, is_daily=is_daily, spy_bear_dates=spy_bear_dates, strategy_id=strategy_id
    )
    return markers


def collect_swing_daily_levels(
    bars: list[Bar],
    spy_bear_dates: set[str] | None = None,
    strategy_id: SwingStrategyId = "legacy_pa",
) -> list[KeyLevel]:
    if strategy_id != "legacy_pa":
        _, _, open_trade = simulate_classic_long_lifecycle(bars, strategy_id=strategy_id)
        signals: dict[int, tuple[Literal["LONG", "SHORT"], Literal["BU", "BOPB"], float, float]] = {}
    else:
        _, _, open_trade, signals, _ = simulate_swing_lifecycle(
            bars, is_daily=True, spy_bear_dates=spy_bear_dates
        )
    levels: list[KeyLevel] = []
    if open_trade is not None:
        levels.append(
            KeyLevel(
                label=f"{'多入场' if open_trade.side == 'LONG' else '空入场'}({open_trade.setup})",
                price=round(open_trade.entry_price, 2),
                color="#22c55e" if open_trade.side == "LONG" else "#fb7185",
                style="dotted",
            )
        )
        levels.append(
            KeyLevel(
                label="保本防线" if open_trade.be_active else "初始止损卖点",
                price=round(open_trade.active_stop, 2),
                color="#facc15" if open_trade.be_active else "#ef4444",
                style="dashed",
            )
        )
        if strategy_id != "legacy_pa" and not open_trade.half_locked and open_trade.setup != "RSI2":
            half_px = round(open_trade.entry_price + 2.0 * open_trade.risk_r, 2)
            levels.append(
                KeyLevel(
                    label="半仓止盈(+2R)",
                    price=half_px,
                    color="#fde047",
                    style="dotted",
                )
            )
        if open_trade.trail_exit_ref is not None and (
            open_trade.be_active or open_trade.setup == "RSI2"
        ):
            if open_trade.setup == "RSI2":
                ma_tag = "5SMA止盈卖线"
            elif open_trade.setup == "FLAG":
                ma_tag = "10EMA止盈卖线"
            else:
                ma_tag = "20EMA止盈卖线" if open_trade.side == "LONG" else "9EMA止盈平线"
            levels.append(
                KeyLevel(
                    label=ma_tag,
                    price=open_trade.trail_exit_ref,
                    color="#f59e0b",
                    style="solid",
                )
            )
    elif bars and (len(bars) - 1) in signals:
        ss, st_name, trig, stp = signals[len(bars) - 1]
        levels.append(
            KeyLevel(
                label=f"待{'买' if ss == 'LONG' else '空'}{st_name}触发",
                price=trig,
                color="#38bdf8" if ss == "LONG" else "#f43f5e",
                style="dashed",
            )
        )
        levels.append(
            KeyLevel(
                label="预设止损位",
                price=stp,
                color="#ef4444",
                style="dotted",
            )
        )
    return levels


def _adr_pct(bars: list[Bar], window: int = 20) -> float:
    sample = bars[-window:]
    if not sample:
        return 0.0
    ratios = [(b.high - b.low) / max(b.close, 1e-6) * 100.0 for b in sample]
    return round(sum(ratios) / len(ratios), 2)


def evaluate_swing_symbol(
    symbol: str,
    bars: list[Bar],
    spy_bear_dates: set[str] | None = None,
    strategy_id: SwingStrategyId = "legacy_pa",
) -> SwingRadarItem:
    if len(bars) < 60:
        px = bars[-1].close if bars else 0.0
        return SwingRadarItem(
            symbol=symbol,
            price=round(px, 2),
            stage2_ok=False,
            always_in="NEUTRAL",
            adr_pct=0.0,
            action_hint="日线样本不足 (<60根)",
        )

    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    sma50 = _rolling_sma(closes, 50)
    sma200 = _rolling_sma(closes, 200)
    atr14 = _atr(bars, 14)

    i = len(bars) - 1
    b = bars[i]
    e20 = ema20[i]
    atr = atr14[i] or 0.0
    adr = _adr_pct(bars, 20)

    if strategy_id != "legacy_pa":
        s50, s200 = sma50[i], sma200[i]
        s50_prev = sma50[i - 10] if i >= 10 else None
        bull_ok = bool(
            s50 is not None
            and s50_prev is not None
            and s50 > s50_prev
            and (s200 is None or (s50 > s200 and b.close > s200))
        )
        regime_tag = "BULL" if bull_ok else "NEUTRAL"
        _, _, open_trade = simulate_classic_long_lifecycle(bars, strategy_id=strategy_id)
        if open_trade is not None:
            risk = open_trade.risk_r
            stop_pct = round((risk / max(open_trade.entry_price, 1e-6)) * 100.0, 2)
            half_target = round(open_trade.entry_price + 2.0 * risk, 2)
            if open_trade.setup == "RSI2":
                hint = (
                    f"超跌反弹持仓 ({open_trade.floating_r:+.1f}R，入场 ${open_trade.entry_price:.2f})："
                    f"收盘站上 5SMA (${open_trade.trail_exit_ref or 0:.2f}) 全平止盈，硬止损 ${open_trade.active_stop:.2f}"
                )
                be_px = open_trade.trail_exit_ref
            elif open_trade.half_locked:
                ma_name = "10EMA" if open_trade.setup == "FLAG" else "20EMA"
                hint = (
                    f"已半仓落袋 ({open_trade.floating_r:+.1f}R，入场 ${open_trade.entry_price:.2f})："
                    f"剩半仓保本 ${open_trade.active_stop:.2f}，破 {ma_name} (${open_trade.trail_exit_ref or 0:.2f}) 全平"
                )
                be_px = open_trade.trail_exit_ref
            else:
                hint = (
                    f"在途多单 [{open_trade.setup}] ({open_trade.floating_r:+.1f}R，入场 ${open_trade.entry_price:.2f})："
                    f"止损 ${open_trade.active_stop:.2f}，涨至 ${half_target:.2f} (+2R) 卖半推保本"
                )
                be_px = half_target
            return SwingRadarItem(
                symbol=symbol,
                price=round(b.close, 2),
                stage2_ok=bull_ok,
                always_in=regime_tag,
                adr_pct=adr,
                ema20=round(e20, 2) if e20 is not None else None,
                side="LONG",
                setup=open_trade.setup,
                action_hint=hint,
                trigger_price=open_trade.entry_price,
                stop_price=open_trade.initial_stop,
                breakeven_15r=be_px,
                stop_pct=stop_pct,
            )

        if bull_ok and e20 is not None and b.close > e20 + 1.3 * atr:
            hint = "多头偏离 20EMA 较远（不追高），耐心等待回踩均线"
        elif bull_ok:
            hint = "多头趋势中，盯防回踩 20EMA/50SMA 企稳收阳" + (
                " 或旗形突破" if strategy_id == "combo_a" else (" 或 RSI-2 超跌" if strategy_id == "combo_b" else "")
            )
        else:
            hint = "未满足 50>200SMA 多头排列，空仓观望"
        return SwingRadarItem(
            symbol=symbol,
            price=round(b.close, 2),
            stage2_ok=bull_ok,
            always_in=regime_tag,
            adr_pct=adr,
            ema20=round(e20, 2) if e20 is not None else None,
            action_hint=hint,
        )

    bull_ok, bear_ok, raw_bear = _check_regime(
        bars, ema20, sma50, sma200, i, is_daily=True, spy_bear_dates=spy_bear_dates
    )
    regime_tag = "BULL" if bull_ok else ("BEAR" if bear_ok else ("WEAK" if raw_bear else "NEUTRAL"))

    _, _, open_trade, signals, active_bo = simulate_swing_lifecycle(
        bars, is_daily=True, spy_bear_dates=spy_bear_dates
    )
    latest_sig = signals.get(i)

    side: Literal["LONG", "SHORT"] | None = None
    setup: Literal["BU", "BOPB"] | None = None
    trigger_price: float | None = None
    stop_price: float | None = None
    breakeven_px: float | None = None
    stop_pct: float | None = None

    if latest_sig is not None and open_trade is None:
        side, setup, trigger_price, stop_price = latest_sig
        risk = abs(trigger_price - stop_price)
        stop_pct = round((risk / max(trigger_price, 1e-6)) * 100.0, 2)
        if side == "LONG":
            breakeven_px = round(trigger_price + 1.45 * risk, 2)
            setup_cn = "4K紧贴蓄力盒起爆" if setup == "BU" else "突破首次回踩颈线确认"
            action_hint = f"{setup_cn}：次日挂 Buy Stop ${trigger_price:.2f}，止损 ${stop_price:.2f}，涨至 ${breakeven_px:.2f} 推保本"
        else:
            breakeven_px = round(trigger_price - 1.20 * risk, 2)
            setup_cn = "空头蓄力破底" if setup == "BU" else "破位反抽颈线受阻"
            action_hint = f"{setup_cn}：次日挂 Sell Stop ${trigger_price:.2f}，止损 ${stop_price:.2f}，跌至 ${breakeven_px:.2f} 减半保本"
    elif open_trade is not None:
        side = open_trade.side
        setup = open_trade.setup
        trigger_price = open_trade.entry_price
        stop_price = open_trade.initial_stop
        risk = open_trade.risk_r
        stop_pct = round((risk / max(trigger_price, 1e-6)) * 100.0, 2)
        if open_trade.side == "LONG":
            be_target = round(open_trade.entry_price + 1.45 * risk, 2)
            breakeven_px = open_trade.trail_exit_ref if open_trade.be_active else be_target
            if open_trade.be_active and open_trade.trail_exit_ref is not None:
                action_hint = (
                    f"在途多单 ({open_trade.floating_r:+.1f}R，入场 ${open_trade.entry_price:.2f})："
                    f"已推保本，日收盘跌破 20EMA (${open_trade.trail_exit_ref:.2f}) 卖出止盈"
                )
            else:
                action_hint = (
                    f"在途多单 ({open_trade.floating_r:+.1f}R，入场 ${open_trade.entry_price:.2f})："
                    f"防守止损卖点 ${open_trade.active_stop:.2f}，触及 ${be_target:.2f} (+1.45R) 推保本"
                )
        else:
            be_target = round(open_trade.entry_price - 1.20 * risk, 2)
            breakeven_px = open_trade.trail_exit_ref if open_trade.be_active else be_target
            if open_trade.be_active and open_trade.trail_exit_ref is not None:
                action_hint = (
                    f"在途空单 ({open_trade.floating_r:+.1f}R，入场 ${open_trade.entry_price:.2f})："
                    f"已保本，收盘站上 9EMA (${open_trade.trail_exit_ref:.2f}) 或达 ${open_trade.entry_price - 2*risk:.2f} 平仓"
                )
            else:
                action_hint = (
                    f"在途空单 ({open_trade.floating_r:+.1f}R，入场 ${open_trade.entry_price:.2f})："
                    f"止损买回点 ${open_trade.active_stop:.2f}，跌至 ${be_target:.2f} 减半保本"
                )
    else:
        res20 = max(x.high for x in bars[i - 20 : i - 3])
        bu4 = bars[i - 3 : i + 1]
        span4 = max(x.high for x in bu4) - min(x.low for x in bu4)

        if active_bo is not None and (i - active_bo[2]) <= 4:
            bo_side, lvl, _ = active_bo
            dir_cn = "上破" if bo_side == "LONG" else "下破"
            action_hint = f"刚{dir_cn}箱体，盯防 1~5 日内回踩颈线 ${lvl:.2f} 确认信号 (BOPB)"
        elif bull_ok and atr > 0 and abs(max(x.high for x in bu4) - res20) <= 0.65 * atr and span4 <= 1.65 * atr:
            action_hint = f"贴近 20 日阻力 ${res20:.2f} 窄幅收敛中，关注 BU 蓄力成型"
        elif bull_ok:
            action_hint = "多头趋势中，等待贴前高 4K 蓄力 (BU) 或突破回踩颈线 (BOPB)"
        elif bear_ok:
            action_hint = "大盘与个股空头共振，等待贴前低蓄力破位或反抽颈线做空"
        elif raw_bear:
            action_hint = "个股空头排列（当前大盘 SPY 在 50SMA 上方，自动屏蔽日线逆势做空）"
        else:
            action_hint = "均线交织震荡期，空仓观望"

    return SwingRadarItem(
        symbol=symbol,
        price=round(b.close, 2),
        stage2_ok=bull_ok,
        always_in=regime_tag,
        adr_pct=adr,
        ema20=round(e20, 2) if e20 is not None else None,
        side=side,
        setup=setup,
        action_hint=action_hint,
        trigger_price=trigger_price,
        stop_price=stop_price,
        breakeven_15r=breakeven_px,
        stop_pct=stop_pct,
    )


def scan_swing_radar(
    market: MarketService,
    symbols: list[str],
    strategy_id: SwingStrategyId = "combo_a",
) -> SwingRadarResponse:
    if strategy_id not in STRATEGY_NAMES:
        strategy_id = "combo_a"
    spy_bear_dates: set[str] | None = None
    spy_is_bear_now = False
    if strategy_id == "legacy_pa":
        spy_bear_dates, spy_is_bear_now = market.get_spy_1d_bear_context()
    items: list[SwingRadarItem] = []
    source = "demo"
    for sym in symbols:
        resp = market.get_bars(sym, "1D", swing_strategy=strategy_id)
        source = resp.source
        items.append(
            evaluate_swing_symbol(
                sym.upper(),
                resp.bars,
                spy_bear_dates=spy_bear_dates,
                strategy_id=strategy_id,
            )
        )

    setup_prio = {"PB20": 0, "PB50": 1, "FLAG": 2, "RSI2": 3, "BU": 0, "BOPB": 1, None: 9}
    regime_prio = {"BULL": 0, "BEAR": 1, "WEAK": 2, "NEUTRAL": 3}
    items.sort(
        key=lambda x: (
            setup_prio.get(x.setup, 9),
            regime_prio.get(x.always_in, 3),
            -x.adr_pct,
        )
    )
    return SwingRadarResponse(
        source=source,  # type: ignore[arg-type]
        strategy_id=strategy_id,
        strategy_name=STRATEGY_NAMES[strategy_id],
        spy_bear_ok=spy_is_bear_now,
        items=items,
    )

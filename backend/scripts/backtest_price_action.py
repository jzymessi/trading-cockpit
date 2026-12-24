"""价格行为双模型（模型① 顺势回踩强K反包 vs 模型② 关键位假突破收回）IBKR 真实历史数据回测脚本。

用法：
    /Users/leo/project/trading-cockpit/backend/.venv/bin/python \
        /Users/leo/project/trading-cockpit/backend/scripts/backtest_price_action.py
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.ib.client import IBReadOnlyClient
from cockpit.models import Bar

NY_TZ = ZoneInfo("America/New_York")


@dataclass
class TradeResult:
    symbol: str
    model: str
    side: str  # LONG / SHORT
    entry_time: int
    exit_time: int
    entry_price: float
    stop_price: float
    r_multiple: float
    reason: str
    session_bucket: str


def _ema_series(closes: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) < period:
        return out
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period
    out[period - 1] = ema
    for i in range(period, len(closes)):
        ema = closes[i] * k + ema * (1.0 - k)
        out[i] = ema
    return out


def _sma_series(closes: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    if len(closes) < period:
        return out
    s = sum(closes[:period])
    out[period - 1] = s / period
    for i in range(period, len(closes)):
        s += closes[i] - closes[i - period]
        out[i] = s / period
    return out


def _atr_series(bars: list[Bar], period: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    if len(bars) < period + 1:
        return out
    trs: list[float] = [0.0]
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


def _time_bucket(dt_ny: datetime) -> str:
    hm = dt_ny.hour * 60 + dt_ny.minute
    if hm < 10 * 60 + 30:
        return "早盘(09:45-10:30)"
    if hm < 13 * 60 + 30:
        return "午盘(10:30-13:30)"
    return "尾盘(13:30-15:15)"


def simulate_intraday_5m(symbol: str, bars: list[Bar], slip_pct: float = 0.0003) -> list[TradeResult]:
    """在 5m RTH 真实历史数据上同时测试模型①（顺势回踩反包）与模型②（关键流动性假突破收回）。"""
    if len(bars) < 50:
        return []

    closes = [b.close for b in bars]
    ema9 = _ema_series(closes, 9)
    ema21 = _ema_series(closes, 21)
    atr14 = _atr_series(bars, 14)

    # 按美东自然日分组
    by_day: dict[str, list[int]] = {}
    dts: list[datetime] = []
    for idx, b in enumerate(bars):
        dt = datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ)
        dts.append(dt)
        by_day.setdefault(dt.strftime("%Y-%m-%d"), []).append(idx)

    days = sorted(by_day.keys())
    prev_day_hi: dict[str, float] = {}
    prev_day_lo: dict[str, float] = {}
    for d_i in range(1, len(days)):
        p_idxs = by_day[days[d_i - 1]]
        prev_day_hi[days[d_i]] = max(bars[k].high for k in p_idxs)
        prev_day_lo[days[d_i]] = min(bars[k].low for k in p_idxs)

    results: list[TradeResult] = []

    for model_name in ("M1_顺势回踩强K反包", "M2_关键位假突破收回"):
        for day in days:
            idxs = by_day[day]
            if len(idxs) < 12:
                continue

            # 计算当日 VWAP 与前 30 分钟 (6 根 5m) ORB
            vwap_map: dict[int, float] = {}
            cum_pv = 0.0
            cum_v = 0.0
            for k in idxs:
                b = bars[k]
                tp = (b.high + b.low + b.close) / 3.0
                v = b.volume if b.volume > 0 else 1.0
                cum_pv += tp * v
                cum_v += v
                vwap_map[k] = cum_pv / cum_v

            orb_bars = [bars[k] for k in idxs[:6]]
            orb_hi = max(b.high for b in orb_bars)
            orb_lo = min(b.low for b in orb_bars)
            p_hi = prev_day_hi.get(day)
            p_lo = prev_day_lo.get(day)

            # 每天每个模型最多持仓 1 笔，平仓后可继续寻机（防过度重叠）
            in_trade = False
            side = ""
            entry_px = 0.0
            stop_px = 0.0
            risk_r = 0.0
            half_taken = False
            realized_r = 0.0
            entry_t = 0
            entry_bucket = ""

            for pos_in_day, k in enumerate(idxs):
                b = bars[k]
                dt = dts[k]
                hm = dt.hour * 60 + dt.minute

                if in_trade:
                    # 1) 先保守检查止损
                    stopped = (b.low <= stop_px) if side == "LONG" else (b.high >= stop_px)
                    if stopped:
                        rem_w = 0.5 if half_taken else 1.0
                        exit_px = stop_px * (1 - slip_pct if side == "LONG" else 1 + slip_pct)
                        pnl_r = ((exit_px - entry_px) if side == "LONG" else (entry_px - exit_px)) / risk_r
                        results.append(
                            TradeResult(
                                symbol=symbol,
                                model=model_name,
                                side=side,
                                entry_time=entry_t,
                                exit_time=b.time,
                                entry_price=entry_px,
                                stop_price=stop_px,
                                r_multiple=round(realized_r + rem_w * pnl_r, 3),
                                reason="STOP" if not half_taken else "BE_STOP",
                                session_bucket=entry_bucket,
                            )
                        )
                        in_trade = False
                        continue

                    # 2) 检查 +2R 减半推保本
                    t2_px = entry_px + 2.0 * risk_r if side == "LONG" else entry_px - 2.0 * risk_r
                    hit_2r = (b.high >= t2_px) if side == "LONG" else (b.low <= t2_px)
                    if not half_taken and hit_2r:
                        half_taken = True
                        realized_r += 0.5 * 2.0
                        stop_px = entry_px  # 推至保本位

                    # 3) 余仓按 5m EMA9 收盘跌破/涨破跟踪出场，或 15:50 强平
                    e9 = ema9[k]
                    trail_exit = False
                    if half_taken and e9 is not None:
                        trail_exit = (b.close < e9) if side == "LONG" else (b.close > e9)
                    if trail_exit or hm >= 15 * 60 + 50:
                        rem_w = 0.5 if half_taken else 1.0
                        exit_px = b.close * (1 - slip_pct if side == "LONG" else 1 + slip_pct)
                        pnl_r = ((exit_px - entry_px) if side == "LONG" else (entry_px - exit_px)) / risk_r
                        results.append(
                            TradeResult(
                                symbol=symbol,
                                model=model_name,
                                side=side,
                                entry_time=entry_t,
                                exit_time=b.time,
                                entry_price=entry_px,
                                stop_price=stop_px,
                                r_multiple=round(realized_r + rem_w * pnl_r, 3),
                                reason="TRAIL_E9" if trail_exit else "EOD",
                                session_bucket=entry_bucket,
                            )
                        )
                        in_trade = False
                    continue

                # 非入场时段不新开仓
                if pos_in_day < 3 or hm < 9 * 60 + 45 or hm > 15 * 60 + 15:
                    continue
                e9 = ema9[k]
                e21 = ema21[k]
                atr = atr14[k]
                if e9 is None or e21 is None or atr is None or atr <= 0:
                    continue
                prev_b = bars[k - 1]
                rng = b.high - b.low
                if rng <= 1e-6:
                    continue
                body = abs(b.close - b.open)
                body_ratio = body / rng
                vwap = vwap_map[k]

                sig_side: str | None = None
                raw_stop: float = 0.0

                if model_name == "M1_顺势回踩强K反包":
                    # 做多：站稳 VWAP + EMA9 > EMA21 + 回踩近 EMA9/VWAP + 强阳反包前高
                    if b.close > vwap and e9 > e21:
                        near_sup = (
                            min(b.low, prev_b.low) <= max(e9, vwap) + 0.30 * atr
                            and min(b.low, prev_b.low) >= vwap - 0.60 * atr
                        )
                        strong_bull = (
                            b.close > b.open
                            and b.close > prev_b.high
                            and body_ratio >= 0.55
                            and (b.high - b.close) / rng <= 0.25
                        )
                        if near_sup and strong_bull:
                            sig_side = "LONG"
                            raw_stop = min(b.low, prev_b.low) - 0.15 * atr
                    # 做空对称
                    elif b.close < vwap and e9 < e21:
                        near_res = (
                            max(b.high, prev_b.high) >= min(e9, vwap) - 0.30 * atr
                            and max(b.high, prev_b.high) <= vwap + 0.60 * atr
                        )
                        strong_bear = (
                            b.close < b.open
                            and b.close < prev_b.low
                            and body_ratio >= 0.55
                            and (b.close - b.low) / rng <= 0.25
                        )
                        if near_res and strong_bear:
                            sig_side = "SHORT"
                            raw_stop = max(b.high, prev_b.high) + 0.15 * atr

                else:  # M2_关键位假突破收回（需 10:00 后 ORB 形成）
                    if hm >= 10 * 60:
                        sup_levels = [lvl for lvl in (orb_lo, p_lo) if lvl is not None]
                        res_levels = [lvl for lvl in (orb_hi, p_hi) if lvl is not None]
                        lower_wick_ratio = (min(b.open, b.close) - b.low) / rng
                        upper_wick_ratio = (b.high - max(b.open, b.close)) / rng

                        # 向下刺破支撑后强势收回上方
                        for lvl in sup_levels:
                            if b.low < lvl and b.close > lvl and (b.close > b.open or lower_wick_ratio >= 0.35):
                                sig_side = "LONG"
                                raw_stop = b.low - 0.15 * atr
                                break
                        # 向上刺破阻力后强势回落下方
                        if sig_side is None:
                            for lvl in res_levels:
                                if b.high > lvl and b.close < lvl and (b.close < b.open or upper_wick_ratio >= 0.35):
                                    sig_side = "SHORT"
                                    raw_stop = b.high + 0.15 * atr
                                    break

                if sig_side is not None:
                    e_px = b.close * (1 + slip_pct if sig_side == "LONG" else 1 - slip_pct)
                    r_dist = (e_px - raw_stop) if sig_side == "LONG" else (raw_stop - e_px)
                    # 最小止损下限保护，防极窄噪点被秒扫
                    min_r = 0.45 * atr
                    if r_dist < min_r:
                        r_dist = min_r
                        raw_stop = e_px - r_dist if sig_side == "LONG" else e_px + r_dist
                    if r_dist > 0 and r_dist / e_px <= 0.015:
                        in_trade = True
                        side = sig_side
                        entry_px = e_px
                        stop_px = raw_stop
                        risk_r = r_dist
                        half_taken = False
                        realized_r = 0.0
                        entry_t = b.time
                        entry_bucket = _time_bucket(dt)

    return results


def simulate_swing_daily(symbol: str, bars: list[Bar], slip_pct: float = 0.0008) -> list[TradeResult]:
    """在日线 1D 真实历史数据上测试波段多头：模型①（顺势回踩21EMA强K反包）vs 模型②（20日低点假跌破收回）。"""
    if len(bars) < 210:
        return []

    closes = [b.close for b in bars]
    ema10 = _ema_series(closes, 10)
    ema21 = _ema_series(closes, 21)
    sma50 = _sma_series(closes, 50)
    sma200 = _sma_series(closes, 200)
    atr14 = _atr_series(bars, 14)

    results: list[TradeResult] = []
    for model_name in ("SWING_M1_顺势回踩21EMA反包", "SWING_M2_20日低点假跌破收回"):
        in_trade = False
        entry_px = 0.0
        stop_px = 0.0
        risk_r = 0.0
        half_taken = False
        realized_r = 0.0
        entry_t = 0

        for i in range(200, len(bars)):
            b = bars[i]
            e10 = ema10[i]
            e21 = ema21[i]
            s50 = sma50[i]
            s200 = sma200[i]
            atr = atr14[i]
            if e10 is None or e21 is None or s50 is None or s200 is None or atr is None or atr <= 0:
                continue

            if in_trade:
                if b.low <= stop_px:
                    rem_w = 0.5 if half_taken else 1.0
                    exit_px = stop_px * (1 - slip_pct)
                    pnl_r = (exit_px - entry_px) / risk_r
                    results.append(
                        TradeResult(
                            symbol=symbol,
                            model=model_name,
                            side="LONG",
                            entry_time=entry_t,
                            exit_time=b.time,
                            entry_price=entry_px,
                            stop_price=stop_px,
                            r_multiple=round(realized_r + rem_w * pnl_r, 3),
                            reason="STOP" if not half_taken else "BE_STOP",
                            session_bucket="1D",
                        )
                    )
                    in_trade = False
                    continue

                if not half_taken and b.high >= entry_px + 2.0 * risk_r:
                    half_taken = True
                    realized_r += 0.5 * 2.0
                    stop_px = entry_px

                if half_taken and b.close < e21:
                    exit_px = b.close * (1 - slip_pct)
                    pnl_r = (exit_px - entry_px) / risk_r
                    results.append(
                        TradeResult(
                            symbol=symbol,
                            model=model_name,
                            side="LONG",
                            entry_time=entry_t,
                            exit_time=b.time,
                            entry_price=entry_px,
                            stop_price=stop_px,
                            r_multiple=round(realized_r + 0.5 * pnl_r, 3),
                            reason="TRAIL_21EMA",
                            session_bucket="1D",
                        )
                    )
                    in_trade = False
                continue

            prev_b = bars[i - 1]
            rng = b.high - b.low
            if rng <= 1e-6:
                continue
            body_ratio = abs(b.close - b.open) / rng

            triggered = False
            raw_stop = 0.0

            if model_name == "SWING_M1_顺势回踩21EMA反包":
                if b.close > s50 and e21 > s50:
                    touched = min(b.low, prev_b.low) <= e21 * 1.015 and b.close >= e21 * 0.99
                    strong_bull = b.close > b.open and b.close > prev_b.high and body_ratio >= 0.50
                    if touched and strong_bull:
                        triggered = True
                        raw_stop = min(b.low, prev_b.low) - 0.20 * atr
            else:
                low_20 = min(x.low for x in bars[i - 20 : i])
                lower_wick = (min(b.open, b.close) - b.low) / rng
                if b.close > s200 * 0.96 and b.low < low_20 and b.close > low_20 and (b.close > b.open or lower_wick >= 0.35):
                    triggered = True
                    raw_stop = b.low - 0.20 * atr

            if triggered:
                e_px = b.close * (1 + slip_pct)
                r_dist = e_px - raw_stop
                if r_dist > 0 and 0.015 <= (r_dist / e_px) <= 0.085:
                    in_trade = True
                    entry_px = e_px
                    stop_px = raw_stop
                    risk_r = r_dist
                    half_taken = False
                    realized_r = 0.0
                    entry_t = b.time

    return results


def summarize(title: str, trades: list[TradeResult]) -> None:
    print(f"\n================ {title} ================")
    by_model: dict[str, list[TradeResult]] = {}
    for t in trades:
        by_model.setdefault(t.model, []).append(t)

    for model, rows in sorted(by_model.items()):
        n = len(rows)
        if n == 0:
            continue
        wins = [r.r_multiple for r in rows if r.r_multiple > 0]
        losses = [r.r_multiple for r in rows if r.r_multiple <= 0]
        win_rate = len(wins) / n * 100.0
        avg_win = sum(wins) / len(wins) if wins else 0.0
        avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
        payoff = avg_win / avg_loss if avg_loss > 0 else math.inf
        total_r = sum(r.r_multiple for r in rows)
        exp_r = total_r / n

        max_streak = 0
        cur_streak = 0
        for r in rows:
            if r.r_multiple <= 0:
                cur_streak += 1
                max_streak = max(max_streak, cur_streak)
            else:
                cur_streak = 0

        print(
            f"[{model}] 笔数={n} | 胜率={win_rate:.1f}% | 盈亏比={payoff:.2f} | "
            f"单笔期望={exp_r:+.3f}R | 累计={total_r:+.2f}R | 最大连亏={max_streak}"
        )

        # 如果是日内，按时段拆解
        buckets = sorted(set(r.session_bucket for r in rows))
        if len(buckets) > 1:
            for bk in buckets:
                sub = [r for r in rows if r.session_bucket == bk]
                sub_w = sum(1 for r in sub if r.r_multiple > 0) / len(sub) * 100.0
                sub_r = sum(r.r_multiple for r in sub)
                print(f"    - {bk}: 笔数={len(sub)}, 胜率={sub_w:.1f}%, 累计={sub_r:+.2f}R")


def _load_sqlite_rth_bars(db_path: Path, symbol: str, timeframe: str) -> list[Bar]:
    import sqlite3

    if not db_path.is_file():
        return []
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT ts, open, high, low, close, volume
            FROM bars_cache
            WHERE symbol = ? AND timeframe = ?
            ORDER BY ts ASC
            """,
            (symbol.upper(), timeframe),
        ).fetchall()
    out: list[Bar] = []
    for ts, o, h, l, c, v in rows:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(NY_TZ)
        hm = dt.hour * 60 + dt.minute
        # 严格过滤美东常规交易时段 (09:30 - 15:59 ET)
        if 9 * 60 + 30 <= hm < 16 * 60:
            out.append(Bar(time=ts, open=o, high=h, low=l, close=c, volume=v))
    return out


def main() -> None:
    db_path = Path(__file__).resolve().parents[2] / "data" / "bars_cache.sqlite3"
    symbols_8 = ("QQQ", "NVDA", "TSLA", "AAPL", "MSFT", "META", "AMZN", "GOOG")

    print("使用本地已缓存的 IBKR 真实实盘 K 线（严格过滤美东 09:30-16:00 常规盘）进行回测...")

    qqq_5m = _load_sqlite_rth_bars(db_path, "QQQ", "5m")
    print(f"1) QQQ 5m 常规盘真实 K 线: {len(qqq_5m)} 根")
    summarize("短线单标的：QQQ 5m (IBKR 真实缓存)", simulate_intraday_5m("QQQ", qqq_5m))

    all_5m_trades: list[TradeResult] = []
    for sym in symbols_8:
        b5 = _load_sqlite_rth_bars(db_path, sym, "5m")
        all_5m_trades.extend(simulate_intraday_5m(sym, b5))
    summarize("短线多标的汇总：8只纳指核心股 5m (IBKR 真实缓存)", all_5m_trades)

    all_15m_trades: list[TradeResult] = []
    for sym in symbols_8:
        b15 = _load_sqlite_rth_bars(db_path, sym, "15m")
        all_15m_trades.extend(simulate_intraday_5m(sym, b15))
    summarize("短波段汇总：8只纳指核心股 15m (IBKR 真实缓存)", all_15m_trades)


if __name__ == "__main__":
    main()

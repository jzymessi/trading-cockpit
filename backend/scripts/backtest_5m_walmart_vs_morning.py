"""5m 日内破局对决（10 只核心美股 × 1000 根常规盘 5m K 线，零未来函数）：
1. 基线：全天 Stop Order 突破信号 K 入场 (09:40-14:45) + 15:50 平仓
2. 抓手②：仅早盘黄金窗口 (09:35-10:45 ET) Stop Order 突破入场 + 15:50 平仓
3. 抓手①：Al Brooks 第07集【趋势回调 Limit Order 打折限价单 + 沃尔玛 OCO 2R】全天 (09:40-14:45) + 15:50 平仓
4. 合体：早盘黄金段 (09:35-11:30 ET) 趋势回调 Limit Order + 沃尔玛 OCO 2R + 15:50 平仓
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
from backtest_pure_fractal_pa import FractalTrade

NY_TZ = ZoneInfo("America/New_York")


def _intraday_vwap(bars: list[Bar], dates: list[str]) -> list[float]:
    out = [0.0] * len(bars)
    cur_d, pv, vv = "", 0.0, 0.0
    for i, b in enumerate(bars):
        if dates[i] != cur_d:
            cur_d, pv, vv = dates[i], 0.0, 0.0
        tp = (b.high + b.low + b.close) / 3.0
        v = b.volume if b.volume > 0 else 1.0
        pv += tp * v
        vv += v
        out[i] = pv / vv
    return out


def run_stop_order_window(
    sym: str,
    bars: list[Bar],
    *,
    start_hm: int,
    end_hm: int,
    allow_short: bool = True,
) -> list[FractalTrade]:
    n = len(bars)
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)
    dts = [datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ) for b in bars]
    dates = [d.strftime("%Y-%m-%d") for d in dts]
    hms = [d.hour * 60 + d.minute for d in dts]
    vwap = _intraday_vwap(bars, dates)

    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float, float]] = {}
    for i in range(25, n - 1):
        e20, e20p, atr = ema20[i], ema20[i - 5], atr14[i]
        if None in (e20, e20p, atr) or atr <= 0 or _is_barbwire(bars, i, e20, atr):
            continue
        assert e20 and e20p and atr
        b = bars[i]
        rng = b.high - b.low
        if rng <= 1e-6:
            continue
        br, cp, tb = abs(b.close - b.open) / rng, (b.close - b.low) / rng, 0.02 * atr

        if b.close > vwap[i] and e20 > e20p and b.close > b.open and br >= 0.42 and cp >= 0.65:
            bi = max(range(i - 12, i), key=lambda k: bars[k].high)
            if 2 <= i - bi <= 10:
                ai = min(range(max(0, bi - 15), bi + 1), key=lambda k: bars[k].low)
                leg1 = bars[bi].high - bars[ai].low
                cl = min(x.low for x in bars[bi : i + 1])
                ret = (bars[bi].high - cl) / max(leg1, 1e-6)
                ac = sum(1 for k in range(i - 11, i + 1) if bars[k].close >= (ema20[k] or e20))
                if leg1 >= 2.0 * atr and 0.25 <= ret <= 0.70 and ac >= 7 and cl <= e20 + 0.8 * atr and b.close >= e20 - 0.3 * atr:
                    trig, stp = b.high + tb, cl - 0.15 * atr
                    rk, mm = trig - stp, cl + 0.90 * leg1
                    if 0.5 * atr <= rk <= 2.6 * atr and (mm - trig) >= 1.6 * rk:
                        pending[i] = ("LONG", trig, stp, mm)
        elif allow_short and b.close < vwap[i] and e20 < e20p and b.close < b.open and br >= 0.42 and cp <= 0.35:
            bi = min(range(i - 12, i), key=lambda k: bars[k].low)
            if 2 <= i - bi <= 10:
                ai = max(range(max(0, bi - 15), bi + 1), key=lambda k: bars[k].high)
                leg1 = bars[ai].high - bars[bi].low
                ch = max(x.high for x in bars[bi : i + 1])
                ret = (ch - bars[bi].low) / max(leg1, 1e-6)
                bc = sum(1 for k in range(i - 11, i + 1) if bars[k].close <= (ema20[k] or e20))
                if leg1 >= 2.0 * atr and 0.25 <= ret <= 0.70 and bc >= 7 and ch >= e20 - 0.8 * atr and b.close <= e20 + 0.3 * atr:
                    trig, stp = b.low - tb, ch + 0.15 * atr
                    rk, mm = stp - trig, ch - 0.90 * leg1
                    if 0.5 * atr <= rk <= 2.6 * atr and (trig - mm) >= 1.6 * rk:
                        pending[i] = ("SHORT", trig, stp, mm)

    trades: list[FractalTrade] = []
    in_t, side, ep, sp, rr, mp, rz, hd, ei, ed = False, "LONG", 0.0, 0.0, 0.0, 0.0, 0.0, False, 0, ""
    for i in range(26, n):
        b = bars[i]
        atr = atr14[i] or 0.1
        sl = atr * 0.03
        e20 = ema20[i]
        if in_t and dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(FractalTrade(sym, "5m", side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "EOD"))
            in_t = False
        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(FractalTrade(sym, "5m", side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "STOP"))
                in_t = False
                continue
            t15 = ep + 1.5 * rr if side == "LONG" else ep - 1.5 * rr
            if not hd and ((side == "LONG" and b.high >= t15) or (side == "SHORT" and b.low <= t15)):
                hd = True
                rz += 0.75
                sp = ep
            if hd and ((side == "LONG" and b.high >= mp) or (side == "SHORT" and b.low <= mp)):
                ex = mp - sl if side == "LONG" else mp + sl
                trades.append(FractalTrade(sym, "5m", side, round(rz + 0.5 * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "MM"))
                in_t = False
                continue
            if (hd and e20 and ((side == "LONG" and b.close < e20) or (side == "SHORT" and b.close > e20))) or hms[i] >= 15 * 60 + 50:
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(FractalTrade(sym, "5m", side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "EOD"))
                in_t = False
            continue

        if dates[i - 1] != dates[i] or hms[i] < start_hm or hms[i] > end_hm:
            continue
        sig = pending.get(i - 1)
        if not sig:
            continue
        ss, trig, stp, mmt = sig
        if (ss == "LONG" and b.high < trig) or (ss == "SHORT" and b.low > trig):
            continue
        bf = max(b.open, trig) if ss == "LONG" else min(b.open, trig)
        fp = bf + sl if ss == "LONG" else bf - sl
        rd = (fp - stp) if ss == "LONG" else (stp - fp)
        if rd <= 0:
            continue
        if (ss == "LONG" and b.low <= stp) or (ss == "SHORT" and b.high >= stp):
            ex = stp - sl if ss == "LONG" else stp + sl
            trades.append(FractalTrade(sym, "5m", ss, round(((ex - fp if ss == "LONG" else fp - ex) / rd), 3), 1, "SAME"))
            continue
        in_t, side, ep, sp, rr, mp, rz, hd, ei, ed = True, ss, fp, stp, rd, mmt, 0.0, False, i, dates[i]
    return trades


def run_walmart_limit_order(
    sym: str,
    bars: list[Bar],
    *,
    start_hm: int,
    end_hm: int,
    allow_short: bool = True,
) -> list[FractalTrade]:
    """Al Brooks 第07集：强趋势确立后，在 50% 回撤与 20EMA 共振区挂 Limit 限价单打折入场 + 沃尔玛 OCO 固定 2R。"""
    n = len(bars)
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)
    dts = [datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ) for b in bars]
    dates = [d.strftime("%Y-%m-%d") for d in dts]
    hms = [d.hour * 60 + d.minute for d in dts]
    vwap = _intraday_vwap(bars, dates)

    # pending_limit[i] = (side, limit_price, stop_price)
    pending_limit: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}

    for i in range(25, n - 1):
        e20, e20p, atr = ema20[i], ema20[i - 5], atr14[i]
        if None in (e20, e20p, atr) or atr <= 0 or _is_barbwire(bars, i, e20, atr):
            continue
        assert e20 and e20p and atr
        b = bars[i]

        # 多头：刚走出干净强第一推 Leg1 (A->B >= 2.2 ATR)，从 B 刚开始回落 1~4 根、尚未破 50% 位，预先在 max(50%回撤, EMA20) 挂 Buy Limit
        if e20 > e20p and b.close > vwap[i]:
            bi = max(range(i - 6, i + 1), key=lambda k: bars[k].high)
            if 1 <= i - bi <= 4:
                ai = min(range(max(0, bi - 12), bi + 1), key=lambda k: bars[k].low)
                leg1 = bars[bi].high - bars[ai].low
                ac = sum(1 for k in range(i - 10, i + 1) if bars[k].close >= (ema20[k] or e20))
                if leg1 >= 2.2 * atr and ac >= 8:
                    fib50 = bars[bi].high - 0.50 * leg1
                    # 在 50% 回调位与 EMA20 共振区挂单（要求二者接近，相差 <= 0.6 ATR，证明双重支撑）
                    if abs(fib50 - e20) <= 0.6 * atr and b.low > fib50:
                        lmt = round((fib50 + e20) / 2.0, 4)
                        # 止损放在第一推起点 A 下方一点（结构彻底失效位）
                        stp = round(bars[ai].low - 0.10 * atr, 4)
                        rk = lmt - stp
                        if 0.5 * atr <= rk <= 2.2 * atr:
                            pending_limit[i] = ("LONG", lmt, stp)
                            continue

        # 空头镜像：强下杀第一推后反弹，在 50% 回撤与 EMA20 共振区挂 Sell Limit
        if allow_short and e20 < e20p and b.close < vwap[i]:
            bi = min(range(i - 6, i + 1), key=lambda k: bars[k].low)
            if 1 <= i - bi <= 4:
                ai = max(range(max(0, bi - 12), bi + 1), key=lambda k: bars[k].high)
                leg1 = bars[ai].high - bars[bi].low
                bc = sum(1 for k in range(i - 10, i + 1) if bars[k].close <= (ema20[k] or e20))
                if leg1 >= 2.2 * atr and bc >= 8:
                    fib50 = bars[bi].low + 0.50 * leg1
                    if abs(fib50 - e20) <= 0.6 * atr and b.high < fib50:
                        lmt = round((fib50 + e20) / 2.0, 4)
                        stp = round(bars[ai].high + 0.10 * atr, 4)
                        rk = stp - lmt
                        if 0.5 * atr <= rk <= 2.2 * atr:
                            pending_limit[i] = ("SHORT", lmt, stp)

    trades: list[FractalTrade] = []
    in_t, side, ep, sp, rr, ei, ed = False, "LONG", 0.0, 0.0, 0.0, 0, ""

    for i in range(26, n):
        b = bars[i]
        atr = atr14[i] or 0.1
        sl = atr * 0.02  # Limit 单无入场滑点，仅在止损/市价平仓计滑点
        if in_t and dates[i] != ed:
            pb = bars[i - 1]
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(FractalTrade(sym, "5m", side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "EOD"))
            in_t = False

        if in_t:
            # 沃尔玛 OCO：一笔 Sell Stop 止损，一笔 2R Sell Limit 止盈（同根若双触保守按先止损）
            hit_stop = (b.low <= sp) if side == "LONG" else (b.high >= sp)
            t2 = ep + 2.0 * rr if side == "LONG" else ep - 2.0 * rr
            hit_tp = (b.high >= t2) if side == "LONG" else (b.low <= t2)

            if hit_stop:
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(FractalTrade(sym, "5m", side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "OCO_STOP"))
                in_t = False
                continue
            if hit_tp:
                trades.append(FractalTrade(sym, "5m", side, 2.0, i - ei, "OCO_2R"))
                in_t = False
                continue
            if hms[i] >= 15 * 60 + 50:
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(FractalTrade(sym, "5m", side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "EOD"))
                in_t = False
            continue

        if dates[i - 1] != dates[i] or hms[i] < start_hm or hms[i] > end_hm:
            continue
        sig = pending_limit.get(i - 1)
        if not sig:
            continue
        ss, lmt, stp = sig
        # 严格 Limit 成交条件：价格必须穿透/触达限价位
        filled = (ss == "LONG" and b.low <= lmt) or (ss == "SHORT" and b.high >= lmt)
        if not filled:
            continue
        fp = min(b.open, lmt) if ss == "LONG" else max(b.open, lmt)
        rd = (fp - stp) if ss == "LONG" else (stp - fp)
        if rd <= 0:
            continue
        # 若接刀当根直接一泻千里打穿止损，保守立刻记止损
        if (ss == "LONG" and b.low <= stp) or (ss == "SHORT" and b.high >= stp):
            ex = stp - sl if ss == "LONG" else stp + sl
            trades.append(FractalTrade(sym, "5m", ss, round(((ex - fp if ss == "LONG" else fp - ex) / rd), 3), 1, "SAME_STOP"))
            continue

        in_t, side, ep, sp, rr, ei, ed = True, ss, fp, stp, rd, i, dates[i]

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
    data: dict[str, list[Bar]] = {}
    for s in symbols:
        cs = lb._ctx.candlesticks(f"{s}.US", Period.Min_5, 1000, AdjustType.ForwardAdjust, TradeSessions.Intraday)
        data[s] = sorted(
            [Bar(time=int(c.timestamp.timestamp()), open=float(c.open), high=float(c.high), low=float(c.low), close=float(c.close), volume=float(c.volume or 0)) for c in cs],
            key=lambda x: x.time,
        )

    s_all, s_morn, w_all, w_morn = [], [], [], []
    for s, bs in data.items():
        s_all.extend(run_stop_order_window(s, bs, start_hm=9 * 60 + 40, end_hm=14 * 60 + 45))
        s_morn.extend(run_stop_order_window(s, bs, start_hm=9 * 60 + 35, end_hm=10 * 60 + 45))
        w_all.extend(run_walmart_limit_order(s, bs, start_hm=9 * 60 + 40, end_hm=14 * 60 + 45))
        w_morn.extend(run_walmart_limit_order(s, bs, start_hm=9 * 60 + 35, end_hm=11 * 60 + 30))

    print("\n================ 5m 日内破局对决 (10标的 × 1000根常规盘K线，当日平仓) ================\n")
    report("1. 基线: 全天 Stop Order 追突破 (09:40-14:45)        ", s_all)
    report("2. 抓手②: 仅早盘黄金窗 Stop Order (09:35-10:45)      ", s_morn)
    report("3. 抓手①: 沃尔玛打折 Limit Order + OCO 2R (全天)     ", w_all)
    report("4. 合体 : 早中盘沃尔玛 Limit Order + OCO 2R (≤11:30) ", w_morn)

    print("\n--- 顺手看单做多 (Long Only) 表现 ---")
    report("抓手② (早盘 Stop Order 仅做多) ", [t for t in s_morn if t.side == "LONG"])
    report("抓手① (沃尔玛 Limit 仅做多)    ", [t for t in w_all if t.side == "LONG"])


if __name__ == "__main__":
    main()

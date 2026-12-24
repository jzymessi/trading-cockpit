"""华尔街三大“全周期通用”经典策略 40,000 根美股真实 K 线 (5m / 15m / 1H / 1D) 同台实测：
1. Linda Raschke 【Holy Grail 圣杯策略】(ADX14 > 30 强趋势回踩 20 EMA + Stop 触发 + 前高/追踪止盈)
2. John Carter   【TTM Squeeze 波动挤压爆发】(BB(20,2.0) 缩进 KC(20,1.5) 后释放第一枪 + Supertrend 追踪)
3. 现代海龟肯特纳 【Keltner + Donchian 20 放量突破 + Supertrend(10,3) 一线到底】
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
from cockpit.strategies.al_brooks import _atr, _ema


@dataclass
class ClassicTrade:
    strategy: str
    timeframe: str
    symbol: str
    side: Literal["LONG", "SHORT"]
    r_multiple: float


def _sma(vals: list[float], p: int) -> list[float | None]:
    out: list[float | None] = [None] * len(vals)
    if len(vals) < p:
        return out
    s = sum(vals[:p])
    out[p - 1] = s / p
    for i in range(p, len(vals)):
        s += vals[i] - vals[i - p]
        out[i] = s / p
    return out


def _std(vals: list[float], p: int) -> list[float | None]:
    out: list[float | None] = [None] * len(vals)
    if len(vals) < p:
        return out
    for i in range(p - 1, len(vals)):
        w = vals[i - p + 1 : i + 1]
        m = sum(w) / p
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / p)
    return out


def _adx14(bars: list[Bar], p: int = 14) -> tuple[list[float | None], list[float], list[float]]:
    n = len(bars)
    adx: list[float | None] = [None] * n
    pdi = [0.0] * n
    mdi = [0.0] * n
    if n < p * 2 + 2:
        return adx, pdi, mdi

    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(1, n):
        up = bars[i].high - bars[i - 1].high
        dn = bars[i - 1].low - bars[i].low
        pdm[i] = up if (up > dn and up > 0) else 0.0
        mdm[i] = dn if (dn > up and dn > 0) else 0.0
        tr[i] = max(
            bars[i].high - bars[i].low,
            abs(bars[i].high - bars[i - 1].close),
            abs(bars[i].low - bars[i - 1].close),
        )

    atr_s = sum(tr[1 : p + 1])
    p_s = sum(pdm[1 : p + 1])
    m_s = sum(mdm[1 : p + 1])
    dx_list: list[float] = [0.0] * n

    for i in range(p, n):
        if i > p:
            atr_s = atr_s - atr_s / p + tr[i]
            p_s = p_s - p_s / p + pdm[i]
            m_s = m_s - m_s / p + mdm[i]
        if atr_s > 0:
            pdi[i] = 100.0 * p_s / atr_s
            mdi[i] = 100.0 * m_s / atr_s
        denom = pdi[i] + mdi[i]
        dx_list[i] = 100.0 * abs(pdi[i] - mdi[i]) / denom if denom > 0 else 0.0

    cur_adx = sum(dx_list[p : p * 2]) / p
    adx[p * 2 - 1] = cur_adx
    for i in range(p * 2, n):
        cur_adx = (cur_adx * (p - 1) + dx_list[i]) / p
        adx[i] = cur_adx
    return adx, pdi, mdi


def _supertrend(bars: list[Bar], period: int = 10, mult: float = 3.0) -> tuple[list[int], list[float]]:
    """返回 (direction: +1/-1, line_price)"""
    n = len(bars)
    atr = _atr(bars, period)
    direction = [1] * n
    st = [bars[0].close] * n
    upper = [0.0] * n
    lower = [0.0] * n

    for i in range(1, n):
        a = atr[i] or (bars[i].high - bars[i].low)
        hl2 = (bars[i].high + bars[i].low) / 2.0
        basic_u = hl2 + mult * a
        basic_l = hl2 - mult * a
        upper[i] = basic_u if (basic_u < upper[i - 1] or bars[i - 1].close > upper[i - 1]) else upper[i - 1]
        lower[i] = basic_l if (basic_l > lower[i - 1] or bars[i - 1].close < lower[i - 1]) else lower[i - 1]

        if direction[i - 1] == 1:
            if bars[i].close < lower[i]:
                direction[i] = -1
                st[i] = upper[i]
            else:
                direction[i] = 1
                st[i] = lower[i]
        else:
            if bars[i].close > upper[i]:
                direction[i] = 1
                st[i] = lower[i]
            else:
                direction[i] = -1
                st[i] = upper[i]
    return direction, st


# ---------------- 策略 1: Linda Raschke Holy Grail ----------------
def backtest_holy_grail(sym: str, tf: str, bars: list[Bar], long_only: bool = False) -> list[ClassicTrade]:
    n = len(bars)
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)
    adx, pdi, mdi = _adx14(bars, 14)

    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float, float]] = {}
    for i in range(30, n - 1):
        e20, atr, ax = ema20[i], atr14[i], adx[i]
        if None in (e20, atr, ax) or atr <= 0 or ax < 30.0:
            continue
        assert e20 and atr and ax
        b = bars[i]
        tb = 0.02 * atr
        # 多头：ADX > 30, +DI > -DI, 回踩触及 20EMA 且收盘未深破
        if pdi[i] > mdi[i] and b.low <= e20 * 1.002 and b.close >= e20 - 0.5 * atr:
            sw_hi = max(x.high for x in bars[i - 15 : i + 1])
            sw_lo = min(b.low, bars[i - 1].low) - 0.3 * atr
            trig = b.high + tb
            rk = trig - sw_lo
            if rk >= 0.4 * atr and sw_hi - trig >= 1.2 * rk:
                pending[i] = ("LONG", trig, sw_lo, sw_hi)
        elif not long_only and mdi[i] > pdi[i] and b.high >= e20 * 0.998 and b.close <= e20 + 0.5 * atr:
            sw_lo = min(x.low for x in bars[i - 15 : i + 1])
            sw_hi = max(b.high, bars[i - 1].high) + 0.3 * atr
            trig = b.low - tb
            rk = sw_hi - trig
            if rk >= 0.4 * atr and trig - sw_lo >= 1.2 * rk:
                pending[i] = ("SHORT", trig, sw_hi, sw_lo)

    trades: list[ClassicTrade] = []
    in_t, side, ep, sp, rr, tp = False, "LONG", 0.0, 0.0, 0.0, 0.0
    for i in range(31, n):
        b = bars[i]
        sl = (atr14[i] or 0.1) * 0.03
        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(ClassicTrade("HolyGrail", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
                continue
            if (side == "LONG" and b.high >= tp) or (side == "SHORT" and b.low <= tp):
                ex = tp - sl if side == "LONG" else tp + sl
                trades.append(ClassicTrade("HolyGrail", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
            continue
        sig = pending.get(i - 1)
        if not sig:
            continue
        ss, trig, stp, tgt = sig
        if (ss == "LONG" and b.high < trig) or (ss == "SHORT" and b.low > trig):
            continue
        bf = max(b.open, trig) if ss == "LONG" else min(b.open, trig)
        fp = bf + sl if ss == "LONG" else bf - sl
        rd = (fp - stp) if ss == "LONG" else (stp - fp)
        if rd <= 0:
            continue
        if (ss == "LONG" and b.low <= stp) or (ss == "SHORT" and b.high >= stp):
            ex = stp - sl if ss == "LONG" else stp + sl
            trades.append(ClassicTrade("HolyGrail", tf, sym, ss, round(((ex - fp if ss == "LONG" else fp - ex) / rd), 3)))
            continue
        in_t, side, ep, sp, rr, tp = True, ss, fp, stp, rd, tgt
    return trades


# ---------------- 策略 2: John Carter TTM Squeeze + Supertrend ----------------
def backtest_ttm_squeeze(sym: str, tf: str, bars: list[Bar], long_only: bool = False) -> list[ClassicTrade]:
    n = len(bars)
    closes = [b.close for b in bars]
    sma20 = _sma(closes, 20)
    std20 = _std(closes, 20)
    ema20 = _ema(closes, 20)
    atr20 = _atr(bars, 20)
    st_dir, st_line = _supertrend(bars, 10, 2.5)

    sqz_on = [False] * n
    for i in range(20, n):
        if None in (sma20[i], std20[i], ema20[i], atr20[i]):
            continue
        bb_u = sma20[i] + 2.0 * std20[i]  # type: ignore[operator]
        bb_l = sma20[i] - 2.0 * std20[i]  # type: ignore[operator]
        kc_u = ema20[i] + 1.5 * atr20[i]  # type: ignore[operator]
        kc_l = ema20[i] - 1.5 * atr20[i]  # type: ignore[operator]
        sqz_on[i] = (bb_u < kc_u) and (bb_l > kc_l)

    trades: list[ClassicTrade] = []
    in_t, side, ep, sp, rr = False, "LONG", 0.0, 0.0, 0.0
    for i in range(25, n):
        b = bars[i]
        sl = (atr20[i] or 0.1) * 0.03
        if in_t:
            # 用 Supertrend 动态上移/下移止损一线到底
            if side == "LONG":
                sp = max(sp, st_line[i - 1])
                if b.low <= sp or st_dir[i] == -1:
                    ex = (min(b.open, sp) if b.low <= sp else b.close) - sl
                    trades.append(ClassicTrade("TTMSqueeze", tf, sym, side, round((ex - ep) / rr, 3)))
                    in_t = False
            else:
                sp = min(sp, st_line[i - 1])
                if b.high >= sp or st_dir[i] == 1:
                    ex = (max(b.open, sp) if b.high >= sp else b.close) + sl
                    trades.append(ClassicTrade("TTMSqueeze", tf, sym, side, round((ep - ex) / rr, 3)))
                    in_t = False
            continue

        # 前一窗口处于挤压 (>=3根)，在 i-1 刚刚释放 (Squeeze Fired!)，在 i 开盘入场
        p = i - 1
        fired = (not sqz_on[p]) and sqz_on[p - 1] and sqz_on[p - 2] and sqz_on[p - 3]
        if not fired:
            continue
        hi10 = max(x.high for x in bars[p - 10 : p])
        lo10 = min(x.low for x in bars[p - 10 : p])
        if st_dir[p] == 1 and bars[p].close > hi10:
            fp = b.open + sl
            stp = st_line[p]
            if fp - stp > 0:
                in_t, side, ep, sp, rr = True, "LONG", fp, stp, fp - stp
        elif not long_only and st_dir[p] == -1 and bars[p].close < lo10:
            fp = b.open - sl
            stp = st_line[p]
            if stp - fp > 0:
                in_t, side, ep, sp, rr = True, "SHORT", fp, stp, stp - fp
    return trades


# ---------------- 策略 3: Keltner + Donchian 20 放量突破 + Supertrend(10,3) ----------------
def backtest_keltner_donchian(sym: str, tf: str, bars: list[Bar], long_only: bool = False) -> list[ClassicTrade]:
    n = len(bars)
    closes = [b.close for b in bars]
    vols = [b.volume for b in bars]
    ema20 = _ema(closes, 20)
    atr20 = _atr(bars, 20)
    vol20 = _sma(vols, 20)
    st_dir, st_line = _supertrend(bars, 10, 3.0)

    trades: list[ClassicTrade] = []
    in_t, side, ep, sp, rr = False, "LONG", 0.0, 0.0, 0.0
    for i in range(25, n):
        b = bars[i]
        sl = (atr20[i] or 0.1) * 0.03
        if in_t:
            if side == "LONG":
                sp = max(sp, st_line[i - 1])
                if b.low <= sp or st_dir[i] == -1:
                    ex = (min(b.open, sp) if b.low <= sp else b.close) - sl
                    trades.append(ClassicTrade("KeltnerDonchian", tf, sym, side, round((ex - ep) / rr, 3)))
                    in_t = False
            else:
                sp = min(sp, st_line[i - 1])
                if b.high >= sp or st_dir[i] == 1:
                    ex = (max(b.open, sp) if b.high >= sp else b.close) + sl
                    trades.append(ClassicTrade("KeltnerDonchian", tf, sym, side, round((ep - ex) / rr, 3)))
                    in_t = False
            continue

        p = i - 1
        e20, a20, v20 = ema20[p], atr20[p], vol20[p]
        if None in (e20, a20, v20) or a20 <= 0 or v20 <= 0:
            continue
        assert e20 and a20 and v20
        hi20 = max(x.high for x in bars[p - 20 : p])
        lo20 = min(x.low for x in bars[p - 20 : p])
        vol_ok = bars[p].volume >= v20 * 1.2

        if st_dir[p] == 1 and vol_ok and bars[p].close > hi20 and bars[p].close > e20 + 1.8 * a20:
            fp = b.open + sl
            stp = st_line[p]
            if fp - stp > 0:
                in_t, side, ep, sp, rr = True, "LONG", fp, stp, fp - stp
        elif not long_only and st_dir[p] == -1 and vol_ok and bars[p].close < lo20 and bars[p].close < e20 - 1.8 * a20:
            fp = b.open - sl
            stp = st_line[p]
            if stp - fp > 0:
                in_t, side, ep, sp, rr = True, "SHORT", fp, stp, stp - fp
    return trades


def stat(label: str, ts: list[ClassicTrade]) -> None:
    n = len(ts)
    if not n:
        print(f"    {label} | 笔数=  0")
        return
    wins = [t.r_multiple for t in ts if t.r_multiple > 0]
    losses = [t.r_multiple for t in ts if t.r_multiple <= 0]
    wr = len(wins) / n * 100.0
    pf = (sum(wins) / len(wins)) / abs(sum(losses) / len(losses)) if (wins and losses) else math.inf
    tot = sum(t.r_multiple for t in ts)
    print(f"    {label} | 笔数={n:3d} | 胜率={wr:4.1f}% | 盈亏比={pf:4.2f} | 单笔期望={tot/n:+.3f}R | 累计={tot:+6.2f}R")


def main() -> None:
    lb = LongbridgeMarketClient()
    symbols = ("QQQ", "SPY", "NVDA", "TSLA", "AAPL", "MSFT", "META", "AMZN", "AVGO", "AMD")
    tfs = (("5m ", Period.Min_5), ("15m", Period.Min_15), ("1H ", Period.Min_60), ("1D ", Period.Day))

    dataset: dict[tuple[str, str], list[Bar]] = {}
    for tf_l, per in tfs:
        for s in symbols:
            cs = lb._ctx.candlesticks(f"{s}.US", per, 1000, AdjustType.ForwardAdjust, TradeSessions.Intraday)
            dataset[(tf_l, s)] = sorted(
                [Bar(time=int(c.timestamp.timestamp()), open=float(c.open), high=float(c.high), low=float(c.low), close=float(c.close), volume=float(c.volume or 0)) for c in cs],
                key=lambda x: x.time,
            )

    print("\n================ 华尔街三大跨周期通用经典策略 40,000 根美股真实 K 线大验尸 ================\n")
    for strat_name, fn in (
        ("1. Linda Raschke【Holy Grail 圣杯策略】(ADX>30 + 回踩20EMA)", backtest_holy_grail),
        ("2. John Carter  【TTM Squeeze 挤压爆发】(+ Supertrend追踪) ", backtest_ttm_squeeze),
        ("3. 现代海龟肯特纳【Keltner+Donchian20 放量突破 + Supertrend】", backtest_keltner_donchian),
    ):
        print(f"■ {strat_name}")
        for tf_l, _ in tfs:
            ts_bi, ts_lo = [], []
            for s in symbols:
                bs = dataset[(tf_l, s)]
                ts_bi.extend(fn(s, tf_l, bs, False))
                ts_lo.extend(fn(s, tf_l, bs, True))
            stat(f"{tf_l} 多空", ts_bi)
            stat(f"{tf_l} 仅多", ts_lo)
        print()


if __name__ == "__main__":
    main()

"""纯价格行为学（Price Action）三大国际公认进阶优化流派 40,000 根美股真实 K 线 (5m/15m/1H/1D) 实测：
1. 【缺口折价回踩】(Al Brooks Micro Gap / ICT FVG + 50% 折价区 Limit 回踩接力)
2. 【Volman 紧贴蓄力突破】(Bob Volman Buildup: 紧贴前高下方微振幅蓄力高压锅 + 窄止损突破)
3. 【PATs 严格双腿二次入场】(Mack PATs 2EL/2ES: 明确两段式回调破微趋势线 + 21EMA 二次拒绝)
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
class PATrade:
    model: str
    tf: str
    sym: str
    side: Literal["LONG", "SHORT"]
    r_multiple: float


# -------- 优化流派 1: Micro Gap / FVG 未回补缺口 + 折价区 Limit 回踩 + 2R OCO --------
def backtest_micro_gap_fvg(sym: str, tf: str, bars: list[Bar], long_only: bool = False) -> list[PATrade]:
    n = len(bars)
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)

    # 记录最新形成且尚未被回补的有效看涨/看跌三K线缺口 (Bullish Gap: bars[i-2].high < bars[i].low)
    active_gap: tuple[Literal["LONG", "SHORT"], float, float, int] | None = None  # (side, entry_limit, stop, born_idx)
    trades: list[PATrade] = []
    in_t, side, ep, sp, rr, held = False, "LONG", 0.0, 0.0, 0.0, 0

    for i in range(25, n):
        b = bars[i]
        atr = atr14[i] or 0.1
        e20 = ema20[i]
        e20p = ema20[i - 5]
        sl = atr * 0.02

        if in_t:
            held += 1
            hit_stop = (b.low <= sp) if side == "LONG" else (b.high >= sp)
            t2 = ep + 2.0 * rr if side == "LONG" else ep - 2.0 * rr
            hit_tp = (b.high >= t2) if side == "LONG" else (b.low <= t2)
            if hit_stop:
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(PATrade("MicroGap_FVG", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
            elif hit_tp:
                trades.append(PATrade("MicroGap_FVG", tf, sym, side, 2.0))
                in_t = False
            elif held >= 24:  # 超过 24 根未走出爆发则时间退出防僵尸单
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(PATrade("MicroGap_FVG", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
            continue

        # 检查已有未回补新鲜缺口 (最多等待 8 根内首次回踩，遵循 Freshness 首次测试原则)
        if active_gap is not None:
            g_side, lmt, stp, born = active_gap
            if i - born > 8:
                active_gap = None
            else:
                filled = (g_side == "LONG" and b.low <= lmt) or (g_side == "SHORT" and b.high >= lmt)
                if filled:
                    active_gap = None  # 无论成功失败，缺口只用一次（Freshness Rule）
                    fp = min(b.open, lmt) if g_side == "LONG" else max(b.open, lmt)
                    rd = (fp - stp) if g_side == "LONG" else (stp - fp)
                    if rd > 0:
                        if (g_side == "LONG" and b.low <= stp) or (g_side == "SHORT" and b.high >= stp):
                            ex = stp - sl if g_side == "LONG" else stp + sl
                            trades.append(PATrade("MicroGap_FVG", tf, sym, g_side, round(((ex - fp if g_side == "LONG" else fp - ex) / rd), 3)))
                        else:
                            in_t, side, ep, sp, rr, held = True, g_side, fp, stp, rd, 0
                            continue

        # 识别以 i-1 为第三根确认的真实价格行为缺口（不能用当前未收盘 i 偷看）
        p = i - 1
        if e20 is None or e20p is None or p < 5:
            continue
        b1, b2, b3 = bars[p - 2], bars[p - 1], bars[p]
        # 看涨缺口：b1.high < b3.low 且中间位移柱 b2 强势大阳 (> 0.9 ATR)，顺 20EMA 向上
        if e20 > e20p and b3.low > b1.high and (b2.close - b2.open) >= 0.9 * atr and b2.close > e20:
            gap_size = b3.low - b1.high
            if gap_size >= 0.12 * atr:
                # 在缺口中点 (50% Consequent Encroachment) 挂 Buy Limit，止损放位移起点下方
                lmt = round((b3.low + b1.high) / 2.0, 4)
                stp = round(min(b1.low, b2.low) - 0.15 * atr, 4)
                if 0.4 * atr <= (lmt - stp) <= 2.4 * atr:
                    active_gap = ("LONG", lmt, stp, p)
        elif not long_only and e20 < e20p and b3.high < b1.low and (b2.open - b2.close) >= 0.9 * atr and b2.close < e20:
            gap_size = b1.low - b3.high
            if gap_size >= 0.12 * atr:
                lmt = round((b1.low + b3.high) / 2.0, 4)
                stp = round(max(b1.high, b2.high) + 0.15 * atr, 4)
                if 0.4 * atr <= (stp - lmt) <= 2.4 * atr:
                    active_gap = ("SHORT", lmt, stp, p)

    return trades


# -------- 优化流派 2: Bob Volman Buildup (紧贴阻力下方微蓄力高压锅突破) --------
def backtest_volman_buildup(sym: str, tf: str, bars: list[Bar], long_only: bool = False) -> list[PATrade]:
    n = len(bars)
    closes = [b.close for b in bars]
    ema20 = _ema(closes, 20)
    atr14 = _atr(bars, 14)

    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(25, n - 1):
        e20, e20p, atr = ema20[i], ema20[i - 5], atr14[i]
        if None in (e20, e20p, atr) or atr <= 0:
            continue
        assert e20 and e20p and atr
        # 过去 20 根阻力位 (不含最近 4 根蓄力区)
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        buildup = bars[i - 3 : i + 1]  # 最近 4 根蓄力窗口
        bu_hi = max(x.high for x in buildup)
        bu_lo = min(x.low for x in buildup)
        bu_span = bu_hi - bu_lo

        # 多头 Buildup: 20EMA 向上托底，最近 4 根总振幅极窄 (<= 1.3 ATR)，且紧贴阻力位 res 下方不肯回落
        if e20 > e20p and bu_span <= 1.35 * atr and abs(bu_hi - res) <= 0.35 * atr and bu_lo >= e20 - 0.3 * atr:
            trig = max(res, bu_hi) + 0.02 * atr
            stp = bu_lo - 0.12 * atr
            if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                pending[i] = ("LONG", trig, stp)
        elif not long_only and e20 < e20p and bu_span <= 1.35 * atr and abs(bu_lo - sup) <= 0.35 * atr and bu_hi <= e20 + 0.3 * atr:
            trig = min(sup, bu_lo) - 0.02 * atr
            stp = bu_hi + 0.12 * atr
            if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                pending[i] = ("SHORT", trig, stp)

    trades: list[PATrade] = []
    in_t, side, ep, sp, rr, be = False, "LONG", 0.0, 0.0, 0.0, False
    for i in range(26, n):
        b = bars[i]
        sl = (atr14[i] or 0.1) * 0.03
        e20 = ema20[i]
        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(PATrade("VolmanBuildup", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
                continue
            # Volman +1.5R 推保本，沿 20EMA 吃突破延伸
            if not be and ((side == "LONG" and b.high >= ep + 1.5 * rr) or (side == "SHORT" and b.low <= ep - 1.5 * rr)):
                be = True
                sp = ep
            if be and e20 is not None and ((side == "LONG" and b.close < e20) or (side == "SHORT" and b.close > e20)):
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(PATrade("VolmanBuildup", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
            continue

        sig = pending.get(i - 1)
        if not sig:
            continue
        ss, trig, stp = sig
        if (ss == "LONG" and b.high < trig) or (ss == "SHORT" and b.low > trig):
            continue
        bf = max(b.open, trig) if ss == "LONG" else min(b.open, trig)
        fp = bf + sl if ss == "LONG" else bf - sl
        rd = (fp - stp) if ss == "LONG" else (stp - fp)
        if rd <= 0:
            continue
        if (ss == "LONG" and b.low <= stp) or (ss == "SHORT" and b.high >= stp):
            ex = stp - sl if ss == "LONG" else stp + sl
            trades.append(PATrade("VolmanBuildup", tf, sym, ss, round(((ex - fp if ss == "LONG" else fp - ex) / rd), 3)))
            continue
        in_t, side, ep, sp, rr, be = True, ss, fp, stp, rd, False
    return trades


# -------- 优化流派 3: Mack PATs 严格双腿回调 (2EL/2ES near 21 EMA) --------
def backtest_pats_second_entry(sym: str, tf: str, bars: list[Bar], long_only: bool = False) -> list[PATrade]:
    n = len(bars)
    closes = [b.close for b in bars]
    ema21 = _ema(closes, 21)
    atr14 = _atr(bars, 14)

    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(25, n - 1):
        e21, e21p, atr = ema21[i], ema21[i - 5], atr14[i]
        if None in (e21, e21p, atr) or atr <= 0:
            continue
        assert e21 and e21p and atr
        b = bars[i]
        rng = b.high - b.low
        if rng <= 1e-6:
            continue
        cp = (b.close - b.low) / rng

        # PATs 2EL: 21EMA 向上，从波段高点下来必须有清晰 Leg1 低点 -> 反弹 >= 0.5 ATR -> Leg2 二次测试 21EMA 附近并收阳
        if e21 > e21p and b.close > b.open and cp >= 0.65 and abs(b.low - e21) <= 0.45 * atr and b.close >= e21:
            hi_idx = max(range(i - 14, i - 2), key=lambda k: bars[k].high)
            pb = bars[hi_idx + 1 : i + 1]
            if len(pb) >= 4:
                mid = len(pb) // 2
                leg1_lo = min(x.low for x in pb[:mid])
                bounce_hi = max(x.high for x in pb[mid - 1 : -1])
                leg2_lo = min(b.low, bars[i - 1].low)
                if (bounce_hi - leg1_lo) >= 0.5 * atr and leg2_lo <= bounce_hi - 0.4 * atr:
                    trig = b.high + 0.02 * atr
                    stp = min(leg1_lo, leg2_lo) - 0.12 * atr
                    if 0.4 * atr <= (trig - stp) <= 2.2 * atr:
                        pending[i] = ("LONG", trig, stp)

        elif not long_only and e21 < e21p and b.close < b.open and cp <= 0.35 and abs(b.high - e21) <= 0.45 * atr and b.close <= e21:
            lo_idx = min(range(i - 14, i - 2), key=lambda k: bars[k].low)
            pb = bars[lo_idx + 1 : i + 1]
            if len(pb) >= 4:
                mid = len(pb) // 2
                leg1_hi = max(x.high for x in pb[:mid])
                drop_lo = min(x.low for x in pb[mid - 1 : -1])
                leg2_hi = max(b.high, bars[i - 1].high)
                if (leg1_hi - drop_lo) >= 0.5 * atr and leg2_hi >= drop_lo + 0.4 * atr:
                    trig = b.low - 0.02 * atr
                    stp = max(leg1_hi, leg2_hi) + 0.12 * atr
                    if 0.4 * atr <= (stp - trig) <= 2.2 * atr:
                        pending[i] = ("SHORT", trig, stp)

    trades: list[PATrade] = []
    in_t, side, ep, sp, rr = False, "LONG", 0.0, 0.0, 0.0
    for i in range(26, n):
        b = bars[i]
        sl = (atr14[i] or 0.1) * 0.03
        if in_t:
            t15 = ep + 1.5 * rr if side == "LONG" else ep - 1.5 * rr
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(PATrade("PATs_2ndEntry", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
            elif (side == "LONG" and b.high >= t15) or (side == "SHORT" and b.low <= t15):
                ex = t15 - sl if side == "LONG" else t15 + sl
                trades.append(PATrade("PATs_2ndEntry", tf, sym, side, round(((ex - ep if side == "LONG" else ep - ex) / rr), 3)))
                in_t = False
            continue
        sig = pending.get(i - 1)
        if not sig:
            continue
        ss, trig, stp = sig
        if (ss == "LONG" and b.high < trig) or (ss == "SHORT" and b.low > trig):
            continue
        bf = max(b.open, trig) if ss == "LONG" else min(b.open, trig)
        fp = bf + sl if ss == "LONG" else bf - sl
        rd = (fp - stp) if ss == "LONG" else (stp - fp)
        if rd <= 0:
            continue
        if (ss == "LONG" and b.low <= stp) or (ss == "SHORT" and b.high >= stp):
            ex = stp - sl if ss == "LONG" else stp + sl
            trades.append(PATrade("PATs_2ndEntry", tf, sym, ss, round(((ex - fp if ss == "LONG" else fp - ex) / rd), 3)))
            continue
        in_t, side, ep, sp, rr = True, ss, fp, stp, rd
    return trades


def stat(label: str, ts: list[PATrade]) -> None:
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

    print("\n================ 纯价格行为三大进阶流派 40,000 根美股真 K 线四周期实测 ================\n")
    for title, fn in (
        ("1. 【缺口回踩 Micro Gap / FVG】(三K真实缺口 50% 限价单 + 2R OCO)", backtest_micro_gap_fvg),
        ("2. 【Bob Volman 紧贴蓄力突破 Buildup】(阻力下4根微幅挤压 + 窄止损 + 20EMA骑牛)", backtest_volman_buildup),
        ("3. 【Mack PATs 严格双腿二次入场 2EL/2ES】(两段回调测试 21EMA + 1.5R)", backtest_pats_second_entry),
    ):
        print(f"■ {title}")
        for tf_l, _ in tfs:
            bi, lo = [], []
            for s in symbols:
                bs = dataset[(tf_l, s)]
                bi.extend(fn(s, tf_l, bs, False))
                lo.extend(fn(s, tf_l, bs, True))
            stat(f"{tf_l} 多空", bi)
            stat(f"{tf_l} 仅多", lo)
        print()


if __name__ == "__main__":
    main()

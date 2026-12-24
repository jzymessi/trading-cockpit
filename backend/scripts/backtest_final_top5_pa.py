"""终极定版交叉验证：精选 5 大纯价格行为学 (Price Action) 最优双向策略 (外加双核组合对照)
新增最后一项纯价格行为风控微调：
- 日线 (1D) 做空增加大盘弱势共振（仅当 SPY 日线 Close < SPY 50SMA 时才允许日线个股开空，且日线空单 +1.1R 保本 / +2.0R 快止盈，杜绝牛市大盘里的逆势摸空损耗）。
- 完整输出 24 只跨行业美股 × 4 周期 (96,000 根真实 K 线) 的多头、空头、周期、板块、盈利标的覆盖率与最大回撤。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import sys
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from cockpit.strategies.al_brooks import _is_barbwire
from backtest_pa_top5_refinement import (
    CACHE_PATH,
    BarCtx2,
    TradeRec,
    _active_window,
    _bull_regime,
    _eod_close,
    build_ctx2,
    max_dd_r,
)


def _bear_regime_final(ctx: BarCtx2, i: int, spy_1d_bear_dates: set[str]) -> bool:
    e20, e20p, s50, s50p, s200, atr = (
        ctx.ema20[i],
        ctx.ema20[i - 5],
        ctx.sma50[i],
        ctx.sma50[i - 5],
        ctx.sma200[i],
        ctx.atr14[i],
    )
    if None in (e20, e20p, s50, s50p, s200, atr):
        return False
    assert e20 and e20p and s50 and s50p and s200 and atr
    b = ctx.bars[i]
    if ctx.is_intraday:
        return e20 < e20p and e20 < s50 and s50 < s50p and b.close <= ctx.vwap[i] + 0.10 * atr
    # 日线做空：个股空头排列 + 大盘 SPY 同步处于 50SMA 下方弱势期
    return e20 < e20p and b.close < s50 and s50 < s200 and s50 < s50p and (ctx.dates[i] in spy_1d_bear_dates)


def run_stop_final(
    strategy: str,
    symbol: str,
    sector: str,
    ctx: BarCtx2,
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]],
    *,
    early_mid_only: bool = False,
    long_scale_r: float | None = 1.6,
    long_be_r: float = 1.4,
) -> list[TradeRec]:
    trades: list[TradeRec] = []
    bars = ctx.bars
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    be = hd = False
    ei = 0
    ed = ""
    short_cap_r = 2.0 if not ctx.is_intraday else 2.8
    short_sc_r = 1.2 if not ctx.is_intraday else 1.4

    for i in range(205, len(bars)):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.03
        e20, e9 = ctx.ema20[i], ctx.ema9[i]

        if in_t and ctx.is_intraday and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            pnl = (ex - ep if side == "LONG" else ep - ex) / rr
            trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, bars[ei].time, "EOD"))
            in_t = False

        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                pnl = (ex - ep if side == "LONG" else ep - ex) / rr
                trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, bars[ei].time, "STOP"))
                in_t = False
                continue

            if side == "SHORT" and b.low <= ep - short_cap_r * rr:
                rem = 0.5 if hd else 1.0
                ex = (ep - short_cap_r * rr) + sl
                pnl = (ep - ex) / rr
                trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, bars[ei].time, "CAP"))
                in_t = False
                continue

            sc_r = long_scale_r if side == "LONG" else short_sc_r
            if sc_r is not None and not hd:
                hp = ep + sc_r * rr if side == "LONG" else ep - sc_r * rr
                if (side == "LONG" and b.high >= hp) or (side == "SHORT" and b.low <= hp):
                    hd = be = True
                    rz += 0.5 * (sc_r - 0.03)
                    sp = ep

            if not be:
                br_lvl = long_be_r if side == "LONG" else 1.15
                bp_px = ep + br_lvl * rr if side == "LONG" else ep - br_lvl * rr
                if (side == "LONG" and b.high >= bp_px) or (side == "SHORT" and b.low <= bp_px):
                    be = True
                    sp = ep

            trail = e20 if side == "LONG" else e9
            ma_exit = be and trail is not None and ((side == "LONG" and b.close < trail) or (side == "SHORT" and b.close > trail))
            if ma_exit or _eod_close(ctx, i):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                pnl = (ex - ep if side == "LONG" else ep - ex) / rr
                trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, bars[ei].time, "TRAIL"))
                in_t = False
            continue

        if not _active_window(ctx, i, early_mid_only=early_mid_only):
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
            pnl = (ex - fp if ss == "LONG" else fp - ex) / rd
            trades.append(TradeRec(strategy, ctx.tf, symbol, sector, ss, round(pnl, 3), 1, bars[i].time, "SAME_STOP"))
            continue
        in_t, side, ep, sp, rr, rz, be, hd, ei, ed = True, ss, fp, stp, rd, 0.0, False, False, i, ctx.dates[i]

    return trades


# -------- TOP 1: 机构真空缺口折价接力 (Micro Gap / FVG Limit Pro) --------
def top1_micro_gap_fvg(sym: str, sec: str, ctx: BarCtx2, spy_bear: set[str]) -> list[TradeRec]:
    bars = ctx.bars
    trades: list[TradeRec] = []
    active_gap: tuple[Literal["LONG", "SHORT"], float, float, int] | None = None
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    hd = be = False
    ei = 0
    ed = ""
    short_cap = 2.0 if not ctx.is_intraday else 2.8

    for i in range(205, len(bars)):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.02
        e20, e9 = ctx.ema20[i], ctx.ema9[i]

        if in_t and ctx.is_intraday and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(TradeRec("TOP1_机构真空缺口限价接力 (Micro Gap / FVG)", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "EOD"))
            in_t = False

        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(TradeRec("TOP1_机构真空缺口限价接力 (Micro Gap / FVG)", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "STOP"))
                in_t = False
                continue
            if side == "SHORT" and b.low <= ep - short_cap * rr:
                rem = 0.5 if hd else 1.0
                ex = (ep - short_cap * rr) + sl
                trades.append(TradeRec("TOP1_机构真空缺口限价接力 (Micro Gap / FVG)", ctx.tf, sym, sec, side, round(rz + rem * ((ep - ex) / rr), 3), i - ei, bars[ei].time, "CAP"))
                in_t = False
                continue
            sc = 1.6 if side == "LONG" else (1.2 if not ctx.is_intraday else 1.4)
            t_px = ep + sc * rr if side == "LONG" else ep - sc * rr
            if not hd and ((side == "LONG" and b.high >= t_px) or (side == "SHORT" and b.low <= t_px)):
                hd = be = True
                rz += 0.5 * (sc - 0.02)
                sp = ep
            trail = e20 if side == "LONG" else e9
            if (be and trail and ((side == "LONG" and b.close < trail) or (side == "SHORT" and b.close > trail))) or _eod_close(ctx, i):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(TradeRec("TOP1_机构真空缺口限价接力 (Micro Gap / FVG)", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "TRAIL"))
                in_t = False
            continue

        if active_gap is not None:
            gs, lmt, stp, born = active_gap
            if i - born > 8:
                active_gap = None
            elif _active_window(ctx, i, early_mid_only=False):
                if (gs == "LONG" and b.low <= lmt) or (gs == "SHORT" and b.high >= lmt):
                    active_gap = None
                    fp = min(b.open, lmt) if gs == "LONG" else max(b.open, lmt)
                    rd = (fp - stp) if gs == "LONG" else (stp - fp)
                    if rd > 0:
                        if (gs == "LONG" and b.low <= stp) or (gs == "SHORT" and b.high >= stp):
                            trades.append(TradeRec("TOP1_机构真空缺口限价接力 (Micro Gap / FVG)", ctx.tf, sym, sec, gs, -1.02, 1, bars[i].time, "SAME"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, gs, fp, stp, rd, 0.0, False, False, i, ctx.dates[i]
                            continue

        p = i - 1
        ap, ep20 = ctx.atr14[p], ctx.ema20[p]
        if ap is None or ap <= 0 or ep20 is None:
            continue
        b1, b2, b3 = bars[p - 2], bars[p - 1], bars[p]
        if _bull_regime(ctx, p) and b3.low > b1.high and (b2.close - b2.open) >= 0.85 * ap and b2.close > ep20:
            if (b3.low - b1.high) >= 0.12 * ap:
                lmt, stp = (b3.low + b1.high) / 2.0, min(b1.low, b2.low) - 0.12 * ap
                if 0.4 * ap <= (lmt - stp) <= 2.2 * ap:
                    active_gap = ("LONG", lmt, stp, p)
        elif _bear_regime_final(ctx, p, spy_bear) and b3.high < b1.low and (b2.open - b2.close) >= 0.85 * ap and b2.close < ep20:
            if (b1.low - b3.high) >= 0.12 * ap:
                lmt, stp = (b1.low + b3.high) / 2.0, max(b1.high, b2.high) + 0.12 * ap
                if 0.4 * ap <= (stp - lmt) <= 2.2 * ap:
                    active_gap = ("SHORT", lmt, stp, p)

    return trades


# -------- TOP 2: 突破回踩颈线顶底转换 (Al Brooks BOPB Neckline Retest) --------
def top2_bopb_retest(sym: str, sec: str, ctx: BarCtx2, spy_bear: set[str]) -> list[TradeRec]:
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    last_bo: tuple[Literal["LONG", "SHORT"], float, int] | None = None

    for i in range(205, len(bars) - 1):
        atr = ctx.atr14[i]
        if atr is None or atr <= 0:
            continue
        b = bars[i]
        cp = (b.close - b.low) / max(b.high - b.low, 1e-6)
        box_hi = max(x.high for x in bars[i - 22 : i - 1])
        box_lo = min(x.low for x in bars[i - 22 : i - 1])

        if b.close > box_hi and (b.close - b.open) >= 0.75 * atr and _bull_regime(ctx, i):
            last_bo = ("LONG", box_hi, i)
        elif b.close < box_lo and (b.open - b.close) >= 0.75 * atr and _bear_regime_final(ctx, i, spy_bear):
            last_bo = ("SHORT", box_lo, i)

        if last_bo is not None:
            bs, lvl, bi = last_bo
            if i - bi > 5:
                last_bo = None
            elif i > bi:
                if bs == "LONG" and _bull_regime(ctx, i) and abs(b.low - lvl) <= 0.42 * atr and b.close >= lvl and b.close > b.open and cp >= 0.60:
                    trig, stp = b.high + 0.02 * atr, min(b.low, lvl) - 0.18 * atr
                    if 0.35 * atr <= (trig - stp) <= 2.0 * atr:
                        pending[i] = ("LONG", trig, stp)
                        last_bo = None
                elif bs == "SHORT" and _bear_regime_final(ctx, i, spy_bear) and abs(b.high - lvl) <= 0.42 * atr and b.close <= lvl and b.close < b.open and cp <= 0.40:
                    trig, stp = b.low - 0.02 * atr, max(b.high, lvl) + 0.18 * atr
                    if 0.35 * atr <= (stp - trig) <= 2.0 * atr:
                        pending[i] = ("SHORT", trig, stp)
                        last_bo = None

    return run_stop_final("TOP2_突破回踩颈线确认 (Al Brooks BOPB)", sym, sec, ctx, pending, early_mid_only=False, long_scale_r=None, long_be_r=1.4)


# -------- TOP 3: 破位蓄力+颈线回踩双核爆发系统 (Volman Buildup + BOPB Dual-Core) --------
def top3_volman_bopb_dual(sym: str, sec: str, ctx: BarCtx2, spy_bear: set[str]) -> list[TradeRec]:
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    last_bo: tuple[Literal["LONG", "SHORT"], float, int] | None = None

    for i in range(205, len(bars) - 1):
        e20, atr = ctx.ema20[i], ctx.atr14[i]
        if None in (e20, atr) or atr <= 0:
            continue
        assert e20 and atr
        b = bars[i]
        cp = (b.close - b.low) / max(b.high - b.low, 1e-6)
        bull = _bull_regime(ctx, i)
        bear = _bear_regime_final(ctx, i, spy_bear)

        box_hi = max(x.high for x in bars[i - 22 : i - 1])
        box_lo = min(x.low for x in bars[i - 22 : i - 1])
        if b.close > box_hi and (b.close - b.open) >= 0.75 * atr and bull:
            last_bo = ("LONG", box_hi, i)
        elif b.close < box_lo and (b.open - b.close) >= 0.75 * atr and bear:
            last_bo = ("SHORT", box_lo, i)

        # 核1: Volman 紧贴蓄力突破
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        bu = bars[i - 3 : i + 1]
        hi, lo = max(x.high for x in bu), min(x.low for x in bu)
        span = hi - lo
        if 1e-6 < span <= 1.35 * atr:
            bp = (b.close - lo) / span
            if bull and abs(hi - res) <= 0.35 * atr and lo >= e20 - 0.35 * atr and bp >= 0.45:
                trig, stp = max(res, hi) + 0.02 * atr, lo - 0.12 * atr
                if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                    pending[i] = ("LONG", trig, stp)
                    continue
            elif bear and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and bp <= 0.55:
                trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
                if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                    pending[i] = ("SHORT", trig, stp)
                    continue

        # 核2: 错过蓄力第一枪，在突破后 1~5 根首次回踩颈线抓第二枪
        if last_bo is not None:
            bs, lvl, bi = last_bo
            if i - bi > 5:
                last_bo = None
            elif i > bi:
                if bs == "LONG" and bull and abs(b.low - lvl) <= 0.42 * atr and b.close >= lvl and b.close > b.open and cp >= 0.60:
                    trig, stp = b.high + 0.02 * atr, min(b.low, lvl) - 0.18 * atr
                    if 0.35 * atr <= (trig - stp) <= 2.0 * atr:
                        pending[i] = ("LONG", trig, stp)
                        last_bo = None
                elif bs == "SHORT" and bear and abs(b.high - lvl) <= 0.42 * atr and b.close <= lvl and b.close < b.open and cp <= 0.40:
                    trig, stp = b.low - 0.02 * atr, max(b.high, lvl) + 0.18 * atr
                    if 0.35 * atr <= (stp - trig) <= 2.0 * atr:
                        pending[i] = ("SHORT", trig, stp)
                        last_bo = None

    return run_stop_final("TOP3_蓄力起爆+颈线回踩双核 (Volman + BOPB)", sym, sec, ctx, pending, early_mid_only=True, long_scale_r=None, long_be_r=1.45)


# -------- TOP 4: Bob Volman 纯粹紧贴蓄力盒突破 (Pure Pressure Buildup) --------
def top4_pure_volman(sym: str, sec: str, ctx: BarCtx2, spy_bear: set[str]) -> list[TradeRec]:
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(205, len(bars) - 1):
        e20, atr = ctx.ema20[i], ctx.atr14[i]
        if None in (e20, atr) or atr <= 0:
            continue
        assert e20 and atr
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        bu = bars[i - 3 : i + 1]
        hi, lo = max(x.high for x in bu), min(x.low for x in bu)
        span = hi - lo
        if not (1e-6 < span <= 1.35 * atr):
            continue
        bp = (bars[i].close - lo) / span
        if _bull_regime(ctx, i) and abs(hi - res) <= 0.35 * atr and lo >= e20 - 0.35 * atr and bp >= 0.45:
            trig, stp = max(res, hi) + 0.02 * atr, lo - 0.12 * atr
            if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                pending[i] = ("LONG", trig, stp)
        elif _bear_regime_final(ctx, i, spy_bear) and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and bp <= 0.55:
            trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
            if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                pending[i] = ("SHORT", trig, stp)

    return run_stop_final("TOP4_紧贴蓄力盒突破 (Bob Volman Buildup)", sym, sec, ctx, pending, early_mid_only=True, long_scale_r=None, long_be_r=1.5)


# -------- TOP 5: 沃尔玛 50% 强脉冲折价限价接力 (Al Brooks Ep.07 Walmart Limit) --------
def top5_walmart_limit(sym: str, sec: str, ctx: BarCtx2, spy_bear: set[str]) -> list[TradeRec]:
    bars = ctx.bars
    trades: list[TradeRec] = []
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    hd = be = False
    ei = 0
    ed = ""
    short_cap = 2.0 if not ctx.is_intraday else 2.6

    for i in range(205, len(bars)):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.02
        e20, e9 = ctx.ema20[i], ctx.ema9[i]

        if in_t and ctx.is_intraday and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(TradeRec("TOP5_沃尔玛50%强脉冲限价单 (Walmart Limit)", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "EOD"))
            in_t = False

        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(TradeRec("TOP5_沃尔玛50%强脉冲限价单 (Walmart Limit)", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "STOP"))
                in_t = False
                continue
            if side == "SHORT" and b.low <= ep - short_cap * rr:
                rem = 0.5 if hd else 1.0
                ex = (ep - short_cap * rr) + sl
                trades.append(TradeRec("TOP5_沃尔玛50%强脉冲限价单 (Walmart Limit)", ctx.tf, sym, sec, side, round(rz + rem * ((ep - ex) / rr), 3), i - ei, bars[ei].time, "CAP"))
                in_t = False
                continue
            sc = 1.8 if side == "LONG" else (1.25 if not ctx.is_intraday else 1.5)
            t_px = ep + sc * rr if side == "LONG" else ep - sc * rr
            if not hd and ((side == "LONG" and b.high >= t_px) or (side == "SHORT" and b.low <= t_px)):
                hd = be = True
                rz += 0.5 * (sc - 0.02)
                sp = ep
            trail = e20 if side == "LONG" else e9
            if (be and trail and ((side == "LONG" and b.close < trail) or (side == "SHORT" and b.close > trail))) or _eod_close(ctx, i):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(TradeRec("TOP5_沃尔玛50%强脉冲限价单 (Walmart Limit)", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "TRAIL"))
                in_t = False
            continue

        if not _active_window(ctx, i, early_mid_only=True):
            continue
        p = i - 1
        ep20, ap = ctx.ema20[p], ctx.atr14[p]
        if None in (ep20, ap) or ap <= 0:
            continue
        assert ep20 and ap

        if _bull_regime(ctx, p):
            hi_i = max(range(p - 8, p + 1), key=lambda k: bars[k].high)
            lo_i = min(range(max(0, hi_i - 12), hi_i + 1), key=lambda k: bars[k].low)
            leg1 = bars[hi_i].high - bars[lo_i].low
            above_cnt = sum(1 for k in range(p - 9, p + 1) if bars[k].close >= (ctx.ema20[k] or ep20))
            if leg1 >= 2.4 * ap and above_cnt >= 8 and (p - hi_i) <= 4:
                lmt = max(bars[hi_i].high - 0.50 * leg1, ep20 - 0.08 * ap)
                stp = max(bars[lo_i].low, lmt - 1.5 * ap)
                if bars[p].close > lmt and 0.45 * ap <= (lmt - stp) <= 1.6 * ap and b.low <= lmt:
                    fp = min(b.open, lmt)
                    if fp - stp > 0:
                        if b.low <= stp:
                            trades.append(TradeRec("TOP5_沃尔玛50%强脉冲限价单 (Walmart Limit)", ctx.tf, sym, sec, "LONG", -1.02, 1, bars[i].time, "SAME"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, "LONG", fp, stp, fp - stp, 0.0, False, False, i, ctx.dates[i]
                            continue

        if _bear_regime_final(ctx, p, spy_bear):
            lo_i = min(range(p - 8, p + 1), key=lambda k: bars[k].low)
            hi_i = max(range(max(0, lo_i - 12), lo_i + 1), key=lambda k: bars[k].high)
            leg1 = bars[hi_i].high - bars[lo_i].low
            below_cnt = sum(1 for k in range(p - 9, p + 1) if bars[k].close <= (ctx.ema20[k] or ep20))
            if leg1 >= 2.4 * ap and below_cnt >= 8 and (p - lo_i) <= 4:
                lmt = min(bars[lo_i].low + 0.50 * leg1, ep20 + 0.08 * ap)
                stp = min(bars[hi_i].high, lmt + 1.5 * ap)
                if bars[p].close < lmt and 0.45 * ap <= (stp - lmt) <= 1.6 * ap and b.high >= lmt:
                    fp = max(b.open, lmt)
                    if stp - fp > 0:
                        if b.high >= stp:
                            trades.append(TradeRec("TOP5_沃尔玛50%强脉冲限价单 (Walmart Limit)", ctx.tf, sym, sec, "SHORT", -1.02, 1, bars[i].time, "SAME"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, "SHORT", fp, stp, stp - fp, 0.0, False, False, i, ctx.dates[i]
                            continue
    return trades


# -------- 对照候选 6: Al Brooks 顺势双腿回调 H2 / L2 Channel --------
def top6_h2_l2_channel(sym: str, sec: str, ctx: BarCtx2, spy_bear: set[str]) -> list[TradeRec]:
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(205, len(bars) - 1):
        e20, atr = ctx.ema20[i], ctx.atr14[i]
        if None in (e20, atr) or atr <= 0 or _is_barbwire(bars, i, e20, atr):
            continue
        assert e20 and atr
        b = bars[i]
        rng = b.high - b.low
        if rng <= 1e-6:
            continue
        br, cp = abs(b.close - b.open) / rng, (b.close - b.low) / rng
        if _bull_regime(ctx, i) and b.close > b.open and br >= 0.42 and cp >= 0.65:
            hi_idx = max(range(i - 14, i - 2), key=lambda k: bars[k].high)
            pb = bars[hi_idx + 1 : i + 1]
            if 3 <= len(pb) <= 11:
                mid = max(1, len(pb) // 2)
                if (max(x.high for x in pb[mid - 1 : -1]) - min(x.low for x in pb[:mid])) >= 0.4 * atr:
                    pb_lo = min(x.low for x in pb)
                    if pb_lo <= e20 + 0.45 * atr and b.close >= e20:
                        trig, stp = b.high + 0.02 * atr, pb_lo - 0.15 * atr
                        if 0.4 * atr <= (trig - stp) <= 2.2 * atr:
                            pending[i] = ("LONG", trig, stp)
        elif _bear_regime_final(ctx, i, spy_bear) and b.close < b.open and br >= 0.42 and cp <= 0.35:
            lo_idx = min(range(i - 14, i - 2), key=lambda k: bars[k].low)
            pb = bars[lo_idx + 1 : i + 1]
            if 3 <= len(pb) <= 11:
                mid = max(1, len(pb) // 2)
                if (max(x.high for x in pb[:mid]) - min(x.low for x in pb[mid - 1 : -1])) >= 0.4 * atr:
                    pb_hi = max(x.high for x in pb)
                    if pb_hi >= e20 - 0.45 * atr and b.close <= e20:
                        trig, stp = b.low - 0.02 * atr, pb_hi + 0.15 * atr
                        if 0.4 * atr <= (stp - trig) <= 2.2 * atr:
                            pending[i] = ("SHORT", trig, stp)

    return run_stop_final("TOP6_顺势双腿回调通道 (Al Brooks H2/L2)", sym, sec, ctx, pending, early_mid_only=True, long_scale_r=1.5, long_be_r=1.3)


def fmt_line(ts: list[TradeRec]) -> str:
    n = len(ts)
    if not n:
        return "笔=   0"
    wins = [t.r_mult for t in ts if t.r_mult > 0]
    losses = [t.r_mult for t in ts if t.r_mult <= 0]
    wr = len(wins) / n * 100.0
    payoff = ((sum(wins) / len(wins)) / abs(sum(losses) / len(losses))) if (wins and losses) else math.inf
    pf = (sum(wins) / abs(sum(losses))) if (losses and sum(losses) != 0) else math.inf
    tot = sum(t.r_mult for t in ts)
    mdd = max_dd_r(ts)
    longs = [t.r_mult for t in ts if t.side == "LONG"]
    shorts = [t.r_mult for t in ts if t.side == "SHORT"]
    return (
        f"笔={n:3d} | 胜={wr:4.1f}% | 赔={payoff:4.2f} | PF={pf:4.2f} | 期望={tot/n:+.3f}R | "
        f"总={tot:+7.2f}R (MDD -{mdd:4.1f}R) | "
        f"[多:{len(longs):3d}笔/{sum(longs):+6.1f}R | 空:{len(shorts):3d}笔/{sum(shorts):+6.1f}R]"
    )


def main() -> None:
    raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    universe: dict[str, list[str]] = raw["universe"]
    bars_map: dict[str, dict[str, list[list[float]]]] = raw["bars"]
    sec_of = {sym: sec for sec, syms in universe.items() for sym in syms}

    ctxs: dict[tuple[str, str], BarCtx2] = {}
    for tf in ("5m", "15m", "1H", "1D"):
        for sym, rows in bars_map[tf].items():
            bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
            ctxs[(tf, sym)] = build_ctx2(tf, bs)

    # 提取 SPY 日线处于 50SMA 下方的弱势日期集合（零偷看：用当日收盘确认次日信号）
    spy_1d = ctxs[("1D", "SPY")]
    spy_bear_dates = {
        spy_1d.dates[i]
        for i in range(60, len(spy_1d.bars))
        if spy_1d.sma50[i] is not None and spy_1d.bars[i].close < spy_1d.sma50[i]
    }

    print("=" * 128)
    print("   终极定版交叉验证：24 只跨行业美股 × 4 周期 (96,000 根真实 K 线) — 最终精选纯价格行为策略报告")
    print("=" * 128)

    for fn in (top1_micro_gap_fvg, top2_bopb_retest, top3_volman_bopb_dual, top4_pure_volman, top5_walmart_limit, top6_h2_l2_channel):
        all_t: list[TradeRec] = []
        by_tf: dict[str, list[TradeRec]] = {tf: [] for tf in ("5m", "15m", "1H", "1D")}
        by_sec: dict[str, float] = {sec: 0.0 for sec in universe}
        by_sym: dict[str, float] = {sym: 0.0 for sym in sec_of}
        for tf in ("5m", "15m", "1H", "1D"):
            for sym in sec_of:
                res = fn(sym, sec_of[sym], ctxs[(tf, sym)], spy_bear_dates)
                by_tf[tf].extend(res)
                all_t.extend(res)
                for r in res:
                    by_sec[r.sector] += r.r_mult
                    by_sym[r.symbol] += r.r_mult

        name = all_t[0].strategy if all_t else fn.__name__
        pos_syms = sum(1 for v in by_sym.values() if v > 0)
        act_syms = sum(1 for v in by_sym.values() if v != 0)
        top_winners = sorted(by_sym.items(), key=lambda kv: kv[1], reverse=True)[:5]
        win_str = ", ".join(f"{s}({v:+.1f}R)" for s, v in top_winners)
        sec_str = " | ".join(f"{k}:{v:+.1f}R" for k, v in by_sec.items())

        print(f"\n🏆 {name}  [盈利个股: {pos_syms}/{act_syms}]")
        for tf in ("5m", "15m", "1H", "1D"):
            print(f"  [{tf:3s}] {fmt_line(by_tf[tf])}")
        print(f"  [全周期总计] {fmt_line(all_t)}")
        print(f"  [6大板块分布] {sec_str}")
        print(f"  [最佳代表标的] {win_str}")


if __name__ == "__main__":
    main()

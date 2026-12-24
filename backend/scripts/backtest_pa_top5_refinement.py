"""第二阶段：对胜出的纯价格行为学原型进行多空非对称环境门控、日内VWAP/活跃时段与退出机制精细微调。
在 24 只跨行业美股 × 4 周期 (96,000 根真实 K 线) 上严格交叉验证 7 个精调候选策略，
要求检验：
1. 多单独立总收益 & 空单独立总收益（验证多空双向皆正期望，拒绝空单拖后腿）
2. 4 个周期 (5m / 15m / 1H / 1D) 跨周期表现
3. 6 大行业板块独立盈利面与 24 只个股盈利覆盖率
4. 最大回撤 (MaxDD in R) 与收益回撤比 (Return / MaxDD)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
from typing import Callable, Literal
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from cockpit.strategies.al_brooks import _atr, _ema, _is_barbwire

NY_TZ = ZoneInfo("America/New_York")
CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / "pa_universe_24_cache.json"


@dataclass
class TradeRec:
    strategy: str
    tf: str
    symbol: str
    sector: str
    side: Literal["LONG", "SHORT"]
    r_mult: float
    bars_held: int
    entry_ts: int
    reason: str


def _sma(vals: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(vals)
    s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= period:
            s -= vals[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def _intraday_vwap(bars: list[Bar], dates: list[str], is_intraday: bool) -> list[float]:
    out = [0.0] * len(bars)
    if not is_intraday:
        return [b.close for b in bars]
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


@dataclass
class BarCtx2:
    tf: str
    bars: list[Bar]
    closes: list[float]
    ema9: list[float | None]
    ema20: list[float | None]
    sma50: list[float | None]
    sma200: list[float | None]
    atr14: list[float | None]
    vwap: list[float]
    dates: list[str]
    hms: list[int]
    is_intraday: bool


def build_ctx2(tf: str, bars: list[Bar]) -> BarCtx2:
    closes = [b.close for b in bars]
    dts = [datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ) for b in bars]
    dates = [d.strftime("%Y-%m-%d") for d in dts]
    is_intra = tf in ("5m", "15m", "30m", "1H")
    return BarCtx2(
        tf=tf,
        bars=bars,
        closes=closes,
        ema9=_ema(closes, 9),
        ema20=_ema(closes, 20),
        sma50=_sma(closes, 50),
        sma200=_sma(closes, 200),
        atr14=_atr(bars, 14),
        vwap=_intraday_vwap(bars, dates, is_intra),
        dates=dates,
        hms=[d.hour * 60 + d.minute for d in dts],
        is_intraday=is_intra,
    )


def _active_window(ctx: BarCtx2, i: int, *, early_mid_only: bool = False) -> bool:
    """日内抛开开盘前10分钟巨震噪音；early_mid_only=True 时聚焦 09:40-14:15 ET 机构主流动性窗口。"""
    if not ctx.is_intraday:
        return True
    if ctx.dates[i] != ctx.dates[i - 1]:
        return False
    hm = ctx.hms[i]
    end_5m = (14 * 60 + 15) if early_mid_only else (15 * 60 + 0)
    if ctx.tf == "5m":
        return (9 * 60 + 40) <= hm <= end_5m
    if ctx.tf == "15m":
        return (9 * 60 + 45) <= hm <= ((14 * 60 + 30) if early_mid_only else (15 * 60 + 0))
    if ctx.tf == "30m":
        return (10 * 60 + 0) <= hm <= ((14 * 60 + 30) if early_mid_only else (15 * 60 + 0))
    return (9 * 60 + 45) <= hm <= (14 * 60 + 30)


def _eod_close(ctx: BarCtx2, i: int) -> bool:
    if not ctx.is_intraday:
        return False
    if ctx.tf == "5m":
        return ctx.hms[i] >= 15 * 60 + 50
    if ctx.tf == "15m":
        return ctx.hms[i] >= 15 * 60 + 45
    if ctx.tf == "30m":
        return ctx.hms[i] >= 15 * 60 + 30
    return ctx.hms[i] >= 15 * 60 + 0


def _bull_regime(ctx: BarCtx2, i: int) -> bool:
    """纯价格行为多头周期门控：均线顺排 + 日内站上或贴近 VWAP"""
    e20, e20p, s50, s200, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.sma50[i], ctx.sma200[i], ctx.atr14[i]
    if None in (e20, e20p, s50, s200, atr):
        return False
    assert e20 and e20p and s50 and s200 and atr
    b = ctx.bars[i]
    if ctx.is_intraday:
        return e20 > e20p and e20 >= s50 * 0.998 and b.close >= ctx.vwap[i] - 0.15 * atr
    # 日线：上升大周期 (50SMA > 200SMA 或 Close 站稳 50&200SMA 且 20EMA 向上)
    return e20 > e20p and b.close > s50 and (s50 > s200 or b.close > s200)


def _bear_regime(ctx: BarCtx2, i: int) -> bool:
    """非对称严格空头周期门控：拒绝在牛市回调做空！必须处于明确空头排列 + 日内受制于 VWAP"""
    e20, e20p, s50, s50p, s200, s200p, atr = (
        ctx.ema20[i],
        ctx.ema20[i - 5],
        ctx.sma50[i],
        ctx.sma50[i - 5],
        ctx.sma200[i],
        ctx.sma200[i - 5],
        ctx.atr14[i],
    )
    if None in (e20, e20p, s50, s50p, s200, s200p, atr):
        return False
    assert e20 and e20p and s50 and s50p and s200 and s200p and atr
    b = ctx.bars[i]
    if ctx.is_intraday:
        return e20 < e20p and e20 < s50 and s50 < s50p and b.close <= ctx.vwap[i] + 0.10 * atr
    # 日线做空铁律：50SMA < 200SMA 真熊市结构（如 BA / UNH 破位段 / 2022 熊市），绝不在牛市洗盘摸空
    return e20 < e20p and b.close < s50 and s50 < s200 and s50 < s50p


def exec_stop_engine(
    strategy: str,
    symbol: str,
    sector: str,
    ctx: BarCtx2,
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]],
    *,
    early_mid_only: bool = False,
    long_scale_r: float | None = 1.6,
    long_be_r: float = 1.4,
    short_scale_r: float | None = 1.4,
    short_cap_r: float | None = 2.8,  # 空头急跌快收，防止暴力逼空吞掉全部浮盈
) -> list[TradeRec]:
    trades: list[TradeRec] = []
    bars = ctx.bars
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    be = hd = False
    ei = 0
    ed = ""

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

            # 空头最大目标止盈保护
            if side == "SHORT" and short_cap_r is not None:
                cap_px = ep - short_cap_r * rr
                if b.low <= cap_px:
                    rem = 0.5 if hd else 1.0
                    ex = cap_px + sl
                    pnl = (ep - ex) / rr
                    trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, bars[ei].time, "SHORT_CAP"))
                    in_t = False
                    continue

            sc_r = long_scale_r if side == "LONG" else short_scale_r
            if sc_r is not None and not hd:
                hp = ep + sc_r * rr if side == "LONG" else ep - sc_r * rr
                if (side == "LONG" and b.high >= hp) or (side == "SHORT" and b.low <= hp):
                    hd = be = True
                    rz += 0.5 * (sc_r - 0.03)
                    sp = ep

            if not be:
                br_lvl = long_be_r if side == "LONG" else 1.25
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


# ==================== 7 大精调纯价格行为候选策略 ====================

def s1_micro_gap_fvg_elite(sym: str, sec: str, ctx: BarCtx2) -> list[TradeRec]:
    """S1: 【机构真空缺口折价接力 Elite】(Al Brooks Micro Gap / FVG 50% Limit + 多空非对称周期 + 分批骑牛)"""
    bars = ctx.bars
    trades: list[TradeRec] = []
    active_gap: tuple[Literal["LONG", "SHORT"], float, float, int] | None = None
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    hd = be = False
    ei = 0
    ed = ""

    for i in range(205, len(bars)):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.02
        e20, e9 = ctx.ema20[i], ctx.ema9[i]

        if in_t and ctx.is_intraday and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(TradeRec("S1_机构缺口回踩_MicroGap", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "EOD"))
            in_t = False

        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(TradeRec("S1_机构缺口回踩_MicroGap", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "STOP"))
                in_t = False
                continue
            if side == "SHORT" and b.low <= ep - 2.8 * rr:
                rem = 0.5 if hd else 1.0
                ex = (ep - 2.8 * rr) + sl
                trades.append(TradeRec("S1_机构缺口回踩_MicroGap", ctx.tf, sym, sec, side, round(rz + rem * ((ep - ex) / rr), 3), i - ei, bars[ei].time, "CAP"))
                in_t = False
                continue
            sc = 1.6 if side == "LONG" else 1.4
            t_px = ep + sc * rr if side == "LONG" else ep - sc * rr
            if not hd and ((side == "LONG" and b.high >= t_px) or (side == "SHORT" and b.low <= t_px)):
                hd = be = True
                rz += 0.5 * (sc - 0.02)
                sp = ep
            trail = e20 if side == "LONG" else e9
            if (be and trail and ((side == "LONG" and b.close < trail) or (side == "SHORT" and b.close > trail))) or _eod_close(ctx, i):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(TradeRec("S1_机构缺口回踩_MicroGap", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "TRAIL"))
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
                            trades.append(TradeRec("S1_机构缺口回踩_MicroGap", ctx.tf, sym, sec, gs, -1.02, 1, bars[i].time, "SAME"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, gs, fp, stp, rd, 0.0, False, False, i, ctx.dates[i]
                            continue

        p = i - 1
        ap = ctx.atr14[p]
        ep20 = ctx.ema20[p]
        if ap is None or ap <= 0 or ep20 is None:
            continue
        b1, b2, b3 = bars[p - 2], bars[p - 1], bars[p]
        if _bull_regime(ctx, p) and b3.low > b1.high and (b2.close - b2.open) >= 0.85 * ap and b2.close > ep20:
            if (b3.low - b1.high) >= 0.12 * ap:
                lmt, stp = (b3.low + b1.high) / 2.0, min(b1.low, b2.low) - 0.12 * ap
                if 0.4 * ap <= (lmt - stp) <= 2.2 * ap:
                    active_gap = ("LONG", lmt, stp, p)
        elif _bear_regime(ctx, p) and b3.high < b1.low and (b2.open - b2.close) >= 0.85 * ap and b2.close < ep20:
            if (b1.low - b3.high) >= 0.12 * ap:
                lmt, stp = (b1.low + b3.high) / 2.0, max(b1.high, b2.high) + 0.12 * ap
                if 0.4 * ap <= (stp - lmt) <= 2.2 * ap:
                    active_gap = ("SHORT", lmt, stp, p)

    return trades


def s2_volman_pressure_buildup(sym: str, sec: str, ctx: BarCtx2) -> list[TradeRec]:
    """S2: 【Volman 紧贴蓄力高压锅突破 Elite】(4根微幅挤压 + 压力收盘 + 黄金时段 + 多头纯20EMA高赔率延伸/空头快收)"""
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
        elif _bear_regime(ctx, i) and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and bp <= 0.55:
            trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
            if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                pending[i] = ("SHORT", trig, stp)

    # 多头保留纯 20EMA 延伸不提前减半以释放 3x+ 赔率，空头 1.4R 半仓锁利防反抽
    return exec_stop_engine(
        "S2_Volman紧贴蓄力突破",
        sym,
        sec,
        ctx,
        pending,
        early_mid_only=True,
        long_scale_r=None,
        long_be_r=1.5,
        short_scale_r=1.4,
        short_cap_r=3.0,
    )


def s3_walmart_limit_elite(sym: str, sec: str, ctx: BarCtx2) -> list[TradeRec]:
    """S3: 【Al Brooks 沃尔玛 50% 脉冲折价限价单 Elite】(强脉冲腿 50% & 20EMA 共振挂 Limit + 严格周期门控)"""
    bars = ctx.bars
    trades: list[TradeRec] = []
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    hd = be = False
    ei = 0
    ed = ""

    for i in range(205, len(bars)):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.02
        e20, e9 = ctx.ema20[i], ctx.ema9[i]

        if in_t and ctx.is_intraday and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(TradeRec("S3_沃尔玛50%限价接力", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "EOD"))
            in_t = False

        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(TradeRec("S3_沃尔玛50%限价接力", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "STOP"))
                in_t = False
                continue
            if side == "SHORT" and b.low <= ep - 2.6 * rr:
                rem = 0.5 if hd else 1.0
                ex = (ep - 2.6 * rr) + sl
                trades.append(TradeRec("S3_沃尔玛50%限价接力", ctx.tf, sym, sec, side, round(rz + rem * ((ep - ex) / rr), 3), i - ei, bars[ei].time, "CAP"))
                in_t = False
                continue
            sc = 1.8 if side == "LONG" else 1.5
            t_px = ep + sc * rr if side == "LONG" else ep - sc * rr
            if not hd and ((side == "LONG" and b.high >= t_px) or (side == "SHORT" and b.low <= t_px)):
                hd = be = True
                rz += 0.5 * (sc - 0.02)
                sp = ep
            trail = e20 if side == "LONG" else e9
            if (be and trail and ((side == "LONG" and b.close < trail) or (side == "SHORT" and b.close > trail))) or _eod_close(ctx, i):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(TradeRec("S3_沃尔玛50%限价接力", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, bars[ei].time, "TRAIL"))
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
                            trades.append(TradeRec("S3_沃尔玛50%限价接力", ctx.tf, sym, sec, "LONG", -1.02, 1, bars[i].time, "SAME"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, "LONG", fp, stp, fp - stp, 0.0, False, False, i, ctx.dates[i]
                            continue

        if _bear_regime(ctx, p):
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
                            trades.append(TradeRec("S3_沃尔玛50%限价接力", ctx.tf, sym, sec, "SHORT", -1.02, 1, bars[i].time, "SAME"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, "SHORT", fp, stp, stp - fp, 0.0, False, False, i, ctx.dates[i]
                            continue
    return trades


def s4_brooks_bopb_neck_retest(sym: str, sec: str, ctx: BarCtx2) -> list[TradeRec]:
    """S4: 【Al Brooks 突破回踩颈线确认 Elite (Breakout Pullback / Break & Retest)】"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    last_bo: tuple[Literal["LONG", "SHORT"], float, int] | None = None

    for i in range(205, len(bars) - 1):
        atr = ctx.atr14[i]
        if atr is None or atr <= 0:
            continue
        b = bars[i]
        rng = max(b.high - b.low, 1e-6)
        cp = (b.close - b.low) / rng
        box_hi = max(x.high for x in bars[i - 22 : i - 1])
        box_lo = min(x.low for x in bars[i - 22 : i - 1])

        if b.close > box_hi and (b.close - b.open) >= 0.75 * atr and _bull_regime(ctx, i):
            last_bo = ("LONG", box_hi, i)
        elif b.close < box_lo and (b.open - b.close) >= 0.75 * atr and _bear_regime(ctx, i):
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
                elif bs == "SHORT" and _bear_regime(ctx, i) and abs(b.high - lvl) <= 0.42 * atr and b.close <= lvl and b.close < b.open and cp <= 0.40:
                    trig, stp = b.low - 0.02 * atr, max(b.high, lvl) + 0.18 * atr
                    if 0.35 * atr <= (stp - trig) <= 2.0 * atr:
                        pending[i] = ("SHORT", trig, stp)
                        last_bo = None

    return exec_stop_engine("S4_突破回踩颈线_BOPB", sym, sec, ctx, pending, early_mid_only=False, long_scale_r=None, long_be_r=1.4, short_scale_r=1.4)


def s5_brooks_h2_l2_channel(sym: str, sec: str, ctx: BarCtx2) -> list[TradeRec]:
    """S5: 【Al Brooks 顺势双腿回调 H2 / L2 Elite】(严格多空通道 + 20EMA二次拒绝确认柱)"""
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
        elif _bear_regime(ctx, i) and b.close < b.open and br >= 0.42 and cp <= 0.35:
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

    return exec_stop_engine("S5_Brooks双腿回调_H2L2", sym, sec, ctx, pending, early_mid_only=True, long_scale_r=1.5, long_be_r=1.3, short_scale_r=1.4)


def s6_climax_failed_bo_trap(sym: str, sec: str, ctx: BarCtx2) -> list[TradeRec]:
    """S6: 【假突破流动性猎杀 Elite (Spring & Climax Upthrust)】
    解决原版 Spring 接飞刀问题：
    - 做多 Spring: 大周期必须多头托底 (Close > 200SMA 且 50SMA >= 200SMA)，回调洗盘刺破 15 根前低后当根强势大阳/长下影收回前低！
    - 做空 Upthrust: 弱势大周期 (Close < 200SMA) 假突破前高，或超买高潮衰竭 (High 偏离 20EMA >= 1.8 ATR) 刺破 20 根前高后当根阴包阳/长上影砸回前高下方！
    """
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(205, len(bars) - 1):
        e20, s50, s200, atr = ctx.ema20[i], ctx.sma50[i], ctx.sma200[i], ctx.atr14[i]
        if None in (e20, s50, s200, atr) or atr <= 0:
            continue
        assert e20 and s50 and s200 and atr
        b = bars[i]
        rng = b.high - b.low
        if rng < 0.65 * atr:
            continue
        cp = (b.close - b.low) / rng
        prev_lo = min(x.low for x in bars[i - 15 : i])
        prev_hi = max(x.high for x in bars[i - 20 : i])

        # 多头牛市洗盘破底翻 Spring
        if s50 > s200 and b.close > s200 and b.low < prev_lo - 0.04 * atr and b.close > prev_lo and b.close > b.open and cp >= 0.68:
            trig, stp = b.high + 0.02 * atr, b.low - 0.10 * atr
            if 0.4 * atr <= (trig - stp) <= 2.0 * atr:
                pending[i] = ("LONG", trig, stp)
                continue

        # 空头诱多假突破 Upthrust (弱势周期反弹假破位 或 极端远离20EMA高潮衰竭反转)
        climax_exhaust = (b.high - e20) >= 2.0 * atr
        bear_bg = (b.close < s200 and s50 < s200)
        if (bear_bg or climax_exhaust) and b.high > prev_hi + 0.05 * atr and b.close < prev_hi and b.close < b.open and cp <= 0.30:
            trig, stp = b.low - 0.02 * atr, b.high + 0.10 * atr
            if 0.4 * atr <= (stp - trig) <= 2.0 * atr:
                pending[i] = ("SHORT", trig, stp)

    return exec_stop_engine("S6_假突破陷阱_SpringUT", sym, sec, ctx, pending, early_mid_only=True, long_scale_r=1.5, long_be_r=1.3, short_scale_r=1.3, short_cap_r=2.2)


def s7_pa_trinity_master(sym: str, sec: str, ctx: BarCtx2) -> list[TradeRec]:
    """S7: 【纯价格行为全天候三核旗舰 (PA Trinity: Volman蓄力突破 + BOPB突破回踩 + H2/L2双腿回调)】
    只用 Stop 确认单，覆盖趋势全生命周期：蓄力起爆 -> 突破回踩颈线 -> 通道双腿回调，多空非对称风控。
    """
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    last_bo: tuple[Literal["LONG", "SHORT"], float, int] | None = None

    for i in range(205, len(bars) - 1):
        e20, atr = ctx.ema20[i], ctx.atr14[i]
        if None in (e20, atr) or atr <= 0:
            continue
        assert e20 and atr
        b = bars[i]
        rng = max(b.high - b.low, 1e-6)
        br, cp = abs(b.close - b.open) / rng, (b.close - b.low) / rng
        bull = _bull_regime(ctx, i)
        bear = _bear_regime(ctx, i)

        # 跟踪箱体强突破用于 BOPB
        box_hi = max(x.high for x in bars[i - 22 : i - 1])
        box_lo = min(x.low for x in bars[i - 22 : i - 1])
        if b.close > box_hi and (b.close - b.open) >= 0.75 * atr and bull:
            last_bo = ("LONG", box_hi, i)
        elif b.close < box_lo and (b.open - b.close) >= 0.75 * atr and bear:
            last_bo = ("SHORT", box_lo, i)

        # 核1: Volman 紧贴蓄力盒突破
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        bu = bars[i - 3 : i + 1]
        hi, lo = max(x.high for x in bu), min(x.low for x in bu)
        span = hi - lo
        if 1e-6 < span <= 1.35 * atr:
            bp = (b.close - lo) / span
            if bull and abs(hi - res) <= 0.35 * atr and lo >= e20 - 0.35 * atr and bp >= 0.48:
                trig, stp = max(res, hi) + 0.02 * atr, lo - 0.12 * atr
                if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                    pending[i] = ("LONG", trig, stp)
                    continue
            elif bear and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and bp <= 0.52:
                trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
                if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                    pending[i] = ("SHORT", trig, stp)
                    continue

        # 核2: BOPB 突破首次回踩颈线
        if last_bo is not None:
            bs, lvl, bi = last_bo
            if i - bi > 5:
                last_bo = None
            elif i > bi:
                if bs == "LONG" and bull and abs(b.low - lvl) <= 0.40 * atr and b.close >= lvl and b.close > b.open and cp >= 0.60:
                    trig, stp = b.high + 0.02 * atr, min(b.low, lvl) - 0.18 * atr
                    if 0.35 * atr <= (trig - stp) <= 2.0 * atr:
                        pending[i] = ("LONG", trig, stp)
                        last_bo = None
                        continue
                elif bs == "SHORT" and bear and abs(b.high - lvl) <= 0.40 * atr and b.close <= lvl and b.close < b.open and cp <= 0.40:
                    trig, stp = b.low - 0.02 * atr, max(b.high, lvl) + 0.18 * atr
                    if 0.35 * atr <= (stp - trig) <= 2.0 * atr:
                        pending[i] = ("SHORT", trig, stp)
                        last_bo = None
                        continue

        # 核3: H2 / L2 双腿回调
        if _is_barbwire(bars, i, e20, atr):
            continue
        if bull and b.close > b.open and br >= 0.42 and cp >= 0.65:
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
        elif bear and b.close < b.open and br >= 0.42 and cp <= 0.35:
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

    return exec_stop_engine("S7_PA三核全生命周期旗舰", sym, sec, ctx, pending, early_mid_only=True, long_scale_r=None, long_be_r=1.4, short_scale_r=1.4, short_cap_r=3.0)


CANDIDATES: tuple[Callable[[str, str, BarCtx2], list[TradeRec]], ...] = (
    s1_micro_gap_fvg_elite,
    s2_volman_pressure_buildup,
    s3_walmart_limit_elite,
    s4_brooks_bopb_neck_retest,
    s5_brooks_h2_l2_channel,
    s6_climax_failed_bo_trap,
    s7_pa_trinity_master,
)


def max_dd_r(ts: list[TradeRec]) -> float:
    if not ts:
        return 0.0
    ordered = sorted(ts, key=lambda x: x.entry_ts)
    eq = peak = mdd = 0.0
    for t in ordered:
        eq += t.r_mult
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > mdd:
            mdd = dd
    return round(mdd, 2)


def summarize(ts: list[TradeRec]) -> str:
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
        f"笔={n:4d} | 胜={wr:4.1f}% | 赔={payoff:4.2f} | PF={pf:4.2f} | 期望={tot/n:+.3f}R | "
        f"总={tot:+7.2f}R (MDD -{mdd:5.1f}R) | "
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

    print("=" * 125)
    print("   第二阶段精调验证：24 只跨行业美股 × 4 周期 (96,000 根真实 K 线) — 7 大进阶纯价格行为双向模型全面体检")
    print("=" * 125)

    for fn in CANDIDATES:
        all_t: list[TradeRec] = []
        by_tf: dict[str, list[TradeRec]] = {tf: [] for tf in ("5m", "15m", "1H", "1D")}
        by_sec: dict[str, float] = {sec: 0.0 for sec in universe}
        by_sym: dict[str, float] = {sym: 0.0 for sym in sec_of}

        for tf in ("5m", "15m", "1H", "1D"):
            for sym in sec_of:
                res = fn(sym, sec_of[sym], ctxs[(tf, sym)])
                by_tf[tf].extend(res)
                all_t.extend(res)
                for r in res:
                    by_sec[r.sector] += r.r_mult
                    by_sym[r.symbol] += r.r_mult

        name = all_t[0].strategy if all_t else fn.__name__
        pos_syms = sum(1 for v in by_sym.values() if v > 0)
        active_syms = sum(1 for v in by_sym.values() if v != 0)
        sec_str = " | ".join(f"{k}:{v:+.1f}R" for k, v in by_sec.items())

        print(f"\n★ {name}  (盈利个股覆盖: {pos_syms}/{active_syms} 只)")
        for tf in ("5m", "15m", "1H", "1D"):
            print(f"  [{tf:3s}] {summarize(by_tf[tf])}")
        print(f"  [全周期合计] {summarize(all_t)}")
        print(f"  [6大板块拆解] {sec_str}")


if __name__ == "__main__":
    main()

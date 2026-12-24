"""纯价格行为学 (Price Action) 10 大双向候选流派海选淘汰赛
数据集：24 只跨行业代表性美股 (宽基ETF/Mag7/高弹成长/金融工业含弱势股BA/医药消费含震荡股UNH/能源传媒)
       × 4 周期 (5m / 15m / 1H / 1D) = 96,000 根真实前复权常规盘 K 线。
严格零未来函数、全部计入真实滑点与跳空穿仓损耗，多空双向独立统计与综合评分。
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


@dataclass
class BarContext:
    tf: str
    bars: list[Bar]
    closes: list[float]
    ema9: list[float | None]
    ema20: list[float | None]
    sma50: list[float | None]
    sma200: list[float | None]
    atr14: list[float | None]
    dates: list[str]
    hms: list[int]
    is_intraday: bool


def build_ctx(tf: str, bars: list[Bar]) -> BarContext:
    closes = [b.close for b in bars]
    dts = [datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ) for b in bars]
    return BarContext(
        tf=tf,
        bars=bars,
        closes=closes,
        ema9=_ema(closes, 9),
        ema20=_ema(closes, 20),
        sma50=_sma(closes, 50),
        sma200=_sma(closes, 200),
        atr14=_atr(bars, 14),
        dates=[d.strftime("%Y-%m-%d") for d in dts],
        hms=[d.hour * 60 + d.minute for d in dts],
        is_intraday=(tf in ("5m", "15m", "1H")),
    )


def _valid_entry_window(ctx: BarContext, i: int) -> bool:
    """日内抛开前10分钟巨震噪音，尾盘 15:25 后不再开新仓，防止被迫秒平。"""
    if not ctx.is_intraday:
        return True
    if ctx.dates[i] != ctx.dates[i - 1]:
        return False
    hm = ctx.hms[i]
    if ctx.tf == "5m":
        return (9 * 60 + 40) <= hm <= (15 * 60 + 15)
    if ctx.tf == "15m":
        return (9 * 60 + 45) <= hm <= (15 * 60 + 0)
    # 1H: 允许盘中 10:00 - 14:30 触发，日内收盘平或波段模式测试
    return (9 * 60 + 45) <= hm <= (14 * 60 + 35)


def _eod_must_close(ctx: BarContext, i: int, eod_flat: bool) -> bool:
    if not (ctx.is_intraday and eod_flat):
        return False
    if ctx.tf == "5m":
        return ctx.hms[i] >= 15 * 60 + 50
    if ctx.tf == "15m":
        return ctx.hms[i] >= 15 * 60 + 45
    return ctx.hms[i] >= 15 * 60 + 0


def simulate_stop_orders(
    strategy: str,
    symbol: str,
    sector: str,
    ctx: BarContext,
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]],
    *,
    eod_flat: bool = True,
    be_at_r: float = 1.4,
    scale_half_r: float | None = None,  # 若设置，则在该 R 倍数平半仓并推保本
    fixed_tp_r: float | None = None,
    short_fast_ema9: bool = True,  # 空头逼空快，达标后用 9EMA 保护利润，多头用 20EMA 骑牛
) -> list[TradeRec]:
    trades: list[TradeRec] = []
    bars = ctx.bars
    n = len(bars)
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    be = hd = False
    ei = 0
    ed = ""

    for i in range(55, n):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.03
        e20 = ctx.ema20[i]
        e9 = ctx.ema9[i]

        # 跨日强制保护（当开启 eod_flat 时防漏平）
        if in_t and ctx.is_intraday and eod_flat and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            pnl = (ex - ep if side == "LONG" else ep - ex) / rr
            trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, "EOD"))
            in_t = False

        if in_t:
            # 1. 止损检查（最保守优先判定）
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                pnl = (ex - ep if side == "LONG" else ep - ex) / rr
                trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, "STOP"))
                in_t = False
                continue

            # 2. 固定全平止盈
            if fixed_tp_r is not None:
                tp_px = ep + fixed_tp_r * rr if side == "LONG" else ep - fixed_tp_r * rr
                if (side == "LONG" and b.high >= tp_px) or (side == "SHORT" and b.low <= tp_px):
                    ex = tp_px - sl if side == "LONG" else tp_px + sl
                    pnl = (ex - ep if side == "LONG" else ep - ex) / rr
                    trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(pnl, 3), i - ei, "TP"))
                    in_t = False
                    continue

            # 3. 半仓落袋 + 推保本
            if scale_half_r is not None and not hd:
                h_px = ep + scale_half_r * rr if side == "LONG" else ep - scale_half_r * rr
                if (side == "LONG" and b.high >= h_px) or (side == "SHORT" and b.low <= h_px):
                    hd = True
                    be = True
                    rz += 0.5 * (scale_half_r - 0.03)
                    sp = ep

            # 4. 纯推保本
            if not be:
                be_px = ep + be_at_r * rr if side == "LONG" else ep - be_at_r * rr
                if (side == "LONG" and b.high >= be_px) or (side == "SHORT" and b.low <= be_px):
                    be = True
                    sp = ep

            # 5. 均线跟踪离场或日内收盘离场
            trail_ma = (e9 if (side == "SHORT" and short_fast_ema9) else e20)
            ma_break = be and trail_ma is not None and (
                (side == "LONG" and b.close < trail_ma) or (side == "SHORT" and b.close > trail_ma)
            )
            if ma_break or _eod_must_close(ctx, i, eod_flat):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                pnl = (ex - ep if side == "LONG" else ep - ex) / rr
                trades.append(TradeRec(strategy, ctx.tf, symbol, sector, side, round(rz + rem * pnl, 3), i - ei, "TRAIL"))
                in_t = False
            continue

        # 未持仓：检查上一根信号单触发
        if not _valid_entry_window(ctx, i):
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
            trades.append(TradeRec(strategy, ctx.tf, symbol, sector, ss, round(pnl, 3), 1, "SAME_STOP"))
            continue
        in_t, side, ep, sp, rr, rz, be, hd, ei, ed = True, ss, fp, stp, rd, 0.0, False, False, i, ctx.dates[i]

    return trades


# ==================== 10 大纯价格行为双向候选策略 ====================

def strat_01_volman_sym(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """基准：原版对称 Volman Buildup (无 50SMA 环境区分，含隔夜)"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(55, len(bars) - 1):
        e20, e20p, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.atr14[i]
        if None in (e20, e20p, atr) or atr <= 0:
            continue
        assert e20 and e20p and atr
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        bu = bars[i - 3 : i + 1]
        hi, lo = max(x.high for x in bu), min(x.low for x in bu)
        span = hi - lo
        if e20 > e20p and span <= 1.35 * atr and abs(hi - res) <= 0.35 * atr and lo >= e20 - 0.3 * atr:
            trig, stp = max(res, hi) + 0.02 * atr, lo - 0.12 * atr
            if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                pending[i] = ("LONG", trig, stp)
        elif e20 < e20p and span <= 1.35 * atr and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.3 * atr:
            trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
            if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                pending[i] = ("SHORT", trig, stp)
    return simulate_stop_orders("M01_Volman对称原版", sym, sec, ctx, pending, eod_flat=False, be_at_r=1.5, short_fast_ema9=False)


def strat_02_volman_asym_pro(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """微调版：Volman Buildup Pro (多空周期对齐 + 蓄力末端压力收盘 + 空头9EMA快锁利 + 日内不跨夜)"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(55, len(bars) - 1):
        e20, e20p, s50, s50p, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.sma50[i], ctx.sma50[i - 5], ctx.atr14[i]
        if None in (e20, e20p, s50, s50p, atr) or atr <= 0:
            continue
        assert e20 and e20p and s50 and s50p and atr
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        bu = bars[i - 3 : i + 1]
        hi, lo = max(x.high for x in bu), min(x.low for x in bu)
        span = hi - lo
        if span <= 1e-6 or span > 1.35 * atr:
            continue
        b = bars[i]
        box_pos = (b.close - lo) / span  # 末端收盘在蓄力盒的位置（Pressure）

        # 多头：20EMA > 50SMA 顺大势 + 贴近前高 + 最后一根收盘在盒子中上半区 (>=0.48)
        if e20 > e20p and e20 >= s50 * 0.997 and abs(hi - res) <= 0.35 * atr and lo >= e20 - 0.35 * atr and box_pos >= 0.48:
            trig, stp = max(res, hi) + 0.02 * atr, lo - 0.12 * atr
            if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                pending[i] = ("LONG", trig, stp)
        # 空头：严格要求真熊市/弱势通道 (e20 < s50 且 s50 向下) + 贴近前低 + 盒子下半区重压收盘 (<=0.52)
        elif e20 < e20p and e20 < s50 and s50 < s50p and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and box_pos <= 0.52:
            trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
            if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                pending[i] = ("SHORT", trig, stp)
    return simulate_stop_orders("M02_Volman蓄力Pro", sym, sec, ctx, pending, eod_flat=True, be_at_r=1.4, short_fast_ema9=True)


def strat_03_albrooks_h2_l2_pro(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """Al Brooks 顺势双腿回调 H2 / L2 (严格 Always-In 多空通道 + 避铁丝网 + 半仓1.5R锁胜率&尾仓骑牛)"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(55, len(bars) - 1):
        e20, e20p, s50, s50p, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.sma50[i], ctx.sma50[i - 5], ctx.atr14[i]
        if None in (e20, e20p, s50, s50p, atr) or atr <= 0 or _is_barbwire(bars, i, e20, atr):
            continue
        assert e20 and e20p and s50 and s50p and atr
        b = bars[i]
        rng = b.high - b.low
        if rng <= 1e-6:
            continue
        br, cp = abs(b.close - b.open) / rng, (b.close - b.low) / rng

        # H2 多头：强多通道 (Close > 50SMA, 20EMA > 50SMA 向上)，清晰两段回调触碰 20EMA 收强势阳线
        if e20 > e20p and e20 > s50 and s50 >= s50p and b.close > b.open and br >= 0.40 and cp >= 0.65:
            hi_idx = max(range(i - 14, i - 2), key=lambda k: bars[k].high)
            pb = bars[hi_idx + 1 : i + 1]
            if 3 <= len(pb) <= 11:
                mid = max(1, len(pb) // 2)
                leg1_lo = min(x.low for x in pb[:mid])
                bounce_hi = max(x.high for x in pb[mid - 1 : -1])
                pb_lo = min(x.low for x in pb)
                if (bounce_hi - leg1_lo) >= 0.4 * atr and pb_lo <= e20 + 0.45 * atr and b.close >= e20:
                    trig, stp = b.high + 0.02 * atr, pb_lo - 0.15 * atr
                    if 0.4 * atr <= (trig - stp) <= 2.2 * atr:
                        pending[i] = ("LONG", trig, stp)

        # L2 空头：强空通道 (20EMA < 50SMA 且两条均线齐跌)，清晰两段反弹受阻于 20EMA 收强势阴线
        elif e20 < e20p and e20 < s50 and s50 < s50p and b.close < b.open and br >= 0.40 and cp <= 0.35:
            lo_idx = min(range(i - 14, i - 2), key=lambda k: bars[k].low)
            pb = bars[lo_idx + 1 : i + 1]
            if 3 <= len(pb) <= 11:
                mid = max(1, len(pb) // 2)
                leg1_hi = max(x.high for x in pb[:mid])
                drop_lo = min(x.low for x in pb[mid - 1 : -1])
                pb_hi = max(x.high for x in pb)
                if (leg1_hi - drop_lo) >= 0.4 * atr and pb_hi >= e20 - 0.45 * atr and b.close <= e20:
                    trig, stp = b.low - 0.02 * atr, pb_hi + 0.15 * atr
                    if 0.4 * atr <= (stp - trig) <= 2.2 * atr:
                        pending[i] = ("SHORT", trig, stp)

    return simulate_stop_orders("M03_Brooks双腿H2/L2", sym, sec, ctx, pending, eod_flat=True, scale_half_r=1.5, short_fast_ema9=True)


def strat_04_walmart_limit_pro(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """Al Brooks 第07集：沃尔玛打折限价单 (强势趋势腿 50% 回撤 & 20EMA 共振挂 Limit 单 + 半仓1.8R+尾仓骑牛)"""
    bars = ctx.bars
    n = len(bars)
    trades: list[TradeRec] = []
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    hd = be = False
    ei = 0
    ed = ""

    for i in range(55, n):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.02
        e20, e9 = ctx.ema20[i], ctx.ema9[i]

        if in_t and ctx.is_intraday and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(TradeRec("M04_沃尔玛Limit接力", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "EOD"))
            in_t = False

        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(TradeRec("M04_沃尔玛Limit接力", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "STOP"))
                in_t = False
                continue
            t18 = ep + 1.8 * rr if side == "LONG" else ep - 1.8 * rr
            if not hd and ((side == "LONG" and b.high >= t18) or (side == "SHORT" and b.low <= t18)):
                hd = be = True
                rz += 0.5 * 1.78
                sp = ep
            trail = e9 if side == "SHORT" else e20
            if (be and trail and ((side == "LONG" and b.close < trail) or (side == "SHORT" and b.close > trail))) or _eod_must_close(ctx, i, True):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(TradeRec("M04_沃尔玛Limit接力", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "TRAIL"))
                in_t = False
            continue

        if not _valid_entry_window(ctx, i):
            continue
        p = i - 1
        ep20, ep20_5, sp50, sp50_5, ap = ctx.ema20[p], ctx.ema20[p - 5], ctx.sma50[p], ctx.sma50[p - 5], ctx.atr14[p]
        if None in (ep20, ep20_5, sp50, sp50_5, ap) or ap <= 0:
            continue
        assert ep20 and ep20_5 and sp50 and sp50_5 and ap

        # 多头强势腿折价挂单
        if ep20 > ep20_5 and ep20 > sp50 and sp50 >= sp50_5:
            hi_i = max(range(p - 8, p + 1), key=lambda k: bars[k].high)
            lo_i = min(range(max(0, hi_i - 12), hi_i + 1), key=lambda k: bars[k].low)
            leg1 = bars[hi_i].high - bars[lo_i].low
            above_cnt = sum(1 for k in range(p - 9, p + 1) if bars[k].close >= (ctx.ema20[k] or ep20))
            if leg1 >= 2.4 * ap and above_cnt >= 8 and (p - hi_i) <= 4:
                lmt = max(bars[hi_i].high - 0.50 * leg1, ep20 - 0.10 * ap)
                stp = max(bars[lo_i].low, lmt - 1.5 * ap)
                rd = lmt - stp
                if bars[p].close > lmt and 0.45 * ap <= rd <= 1.6 * ap and b.low <= lmt:
                    fp = min(b.open, lmt)
                    rd2 = fp - stp
                    if rd2 > 0:
                        if b.low <= stp:
                            trades.append(TradeRec("M04_沃尔玛Limit接力", ctx.tf, sym, sec, "LONG", -1.03, 1, "SAME_STOP"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, "LONG", fp, stp, rd2, 0.0, False, False, i, ctx.dates[i]
                            continue

        # 空头瀑布腿 50% 反抽折价挂 Sell Limit
        if ep20 < ep20_5 and ep20 < sp50 and sp50 < sp50_5:
            lo_i = min(range(p - 8, p + 1), key=lambda k: bars[k].low)
            hi_i = max(range(max(0, lo_i - 12), lo_i + 1), key=lambda k: bars[k].high)
            leg1 = bars[hi_i].high - bars[lo_i].low
            below_cnt = sum(1 for k in range(p - 9, p + 1) if bars[k].close <= (ctx.ema20[k] or ep20))
            if leg1 >= 2.4 * ap and below_cnt >= 8 and (p - lo_i) <= 4:
                lmt = min(bars[lo_i].low + 0.50 * leg1, ep20 + 0.10 * ap)
                stp = min(bars[hi_i].high, lmt + 1.5 * ap)
                rd = stp - lmt
                if bars[p].close < lmt and 0.45 * ap <= rd <= 1.6 * ap and b.high >= lmt:
                    fp = max(b.open, lmt)
                    rd2 = stp - fp
                    if rd2 > 0:
                        if b.high >= stp:
                            trades.append(TradeRec("M04_沃尔玛Limit接力", ctx.tf, sym, sec, "SHORT", -1.03, 1, "SAME_STOP"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, "SHORT", fp, stp, rd2, 0.0, False, False, i, ctx.dates[i]
                            continue
    return trades


def strat_05_failed_breakout_trap(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """全新未测！Al Brooks 80% 区间假突破陷阱 / Wyckoff Spring & Upthrust (专抓诱多做空 & 诱空做多)"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(55, len(bars) - 1):
        e20, s50, s50p, atr = ctx.ema20[i], ctx.sma50[i], ctx.sma50[i - 5], ctx.atr14[i]
        if None in (e20, s50, s50p, atr) or atr <= 0:
            continue
        assert e20 and s50 and s50p and atr
        b = bars[i]
        rng = b.high - b.low
        if rng < 0.6 * atr:
            continue
        cp = (b.close - b.low) / rng
        prev_hi = max(x.high for x in bars[i - 20 : i])
        prev_lo = min(x.low for x in bars[i - 20 : i])

        # Spring 诱空陷阱做多：刺破过去 20 根前低，但当根强力收回前低上方且收盘在顶 35%（排除极端瀑布崩盘）
        if b.low < prev_lo - 0.03 * atr and b.close > prev_lo and cp >= 0.65 and s50 >= s50p * 0.992:
            trig, stp = b.high + 0.02 * atr, b.low - 0.10 * atr
            if 0.4 * atr <= (trig - stp) <= 2.2 * atr:
                pending[i] = ("LONG", trig, stp)

        # Upthrust 诱多陷阱做空：刺破过去 20 根前高，当根冲高回落跌回前高下方且收阴在底部 35%（避开超级逼空主升浪）
        elif b.high > prev_hi + 0.03 * atr and b.close < prev_hi and b.close < b.open and cp <= 0.35 and (b.close <= s50 * 1.03 or s50 <= s50p):
            trig, stp = b.low - 0.02 * atr, b.high + 0.10 * atr
            if 0.4 * atr <= (stp - trig) <= 2.2 * atr:
                pending[i] = ("SHORT", trig, stp)

    return simulate_stop_orders("M05_假突破陷阱Spring/UT", sym, sec, ctx, pending, eod_flat=True, scale_half_r=1.5, short_fast_ema9=True)


def strat_06_inside_bar_trend(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """全新未测！Al Brooks 顺势回踩 20EMA 内包孕线 (Inside Bar / ii) 极窄止损爆发"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(55, len(bars) - 1):
        e20, e20p, s50, s50p, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.sma50[i], ctx.sma50[i - 5], ctx.atr14[i]
        if None in (e20, e20p, s50, s50p, atr) or atr <= 0:
            continue
        assert e20 and e20p and s50 and s50p and atr
        b, m = bars[i], bars[i - 1]
        # 严格内包线且振幅显著收敛 (<= 0.85 ATR)
        if not (b.high < m.high and b.low > m.low and (b.high - b.low) <= 0.85 * atr):
            continue

        # 顺多头回踩 20EMA 附近的内包收敛
        if e20 > e20p and e20 > s50 and s50 >= s50p and abs(b.low - e20) <= 0.65 * atr and b.close >= e20 - 0.15 * atr:
            trig, stp = b.high + 0.02 * atr, min(b.low, m.low) - 0.08 * atr
            if 0.30 * atr <= (trig - stp) <= 1.5 * atr:
                pending[i] = ("LONG", trig, stp)
        # 顺空头反弹 20EMA 附近的内包收敛
        elif e20 < e20p and e20 < s50 and s50 < s50p and abs(b.high - e20) <= 0.65 * atr and b.close <= e20 + 0.15 * atr:
            trig, stp = b.low - 0.02 * atr, max(b.high, m.high) + 0.08 * atr
            if 0.30 * atr <= (stp - trig) <= 1.5 * atr:
                pending[i] = ("SHORT", trig, stp)

    return simulate_stop_orders("M06_顺势内包线InsideBar", sym, sec, ctx, pending, eod_flat=True, be_at_r=1.4, short_fast_ema9=True)


def strat_07_micro_gap_fvg_pro(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """微调版：Micro Gap / FVG Pro (三K缺口 50% Limit + 50SMA 周期对齐 + 半仓1.6R+尾仓骑牛，解放日线大波段)"""
    bars = ctx.bars
    n = len(bars)
    trades: list[TradeRec] = []
    active_gap: tuple[Literal["LONG", "SHORT"], float, float, int] | None = None
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = rz = 0.0
    hd = be = False
    ei = 0
    ed = ""

    for i in range(55, n):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.02
        e20, e9 = ctx.ema20[i], ctx.ema9[i]

        if in_t and ctx.is_intraday and ctx.dates[i] != ed:
            pb = bars[i - 1]
            rem = 0.5 if hd else 1.0
            ex = pb.close - sl if side == "LONG" else pb.close + sl
            trades.append(TradeRec("M07_MicroGap缺口Pro", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "EOD"))
            in_t = False

        if in_t:
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rem = 0.5 if hd else 1.0
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                trades.append(TradeRec("M07_MicroGap缺口Pro", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "STOP"))
                in_t = False
                continue
            t16 = ep + 1.6 * rr if side == "LONG" else ep - 1.6 * rr
            if not hd and ((side == "LONG" and b.high >= t16) or (side == "SHORT" and b.low <= t16)):
                hd = be = True
                rz += 0.5 * 1.58
                sp = ep
            trail = e9 if side == "SHORT" else e20
            if (be and trail and ((side == "LONG" and b.close < trail) or (side == "SHORT" and b.close > trail))) or _eod_must_close(ctx, i, True):
                rem = 0.5 if hd else 1.0
                ex = b.close - sl if side == "LONG" else b.close + sl
                trades.append(TradeRec("M07_MicroGap缺口Pro", ctx.tf, sym, sec, side, round(rz + rem * ((ex - ep if side == "LONG" else ep - ex) / rr), 3), i - ei, "TRAIL"))
                in_t = False
            continue

        if active_gap is not None:
            gs, lmt, stp, born = active_gap
            if i - born > 8:
                active_gap = None
            elif _valid_entry_window(ctx, i):
                filled = (gs == "LONG" and b.low <= lmt) or (gs == "SHORT" and b.high >= lmt)
                if filled:
                    active_gap = None
                    fp = min(b.open, lmt) if gs == "LONG" else max(b.open, lmt)
                    rd = (fp - stp) if gs == "LONG" else (stp - fp)
                    if rd > 0:
                        if (gs == "LONG" and b.low <= stp) or (gs == "SHORT" and b.high >= stp):
                            trades.append(TradeRec("M07_MicroGap缺口Pro", ctx.tf, sym, sec, gs, -1.03, 1, "SAME_STOP"))
                        else:
                            in_t, side, ep, sp, rr, rz, hd, be, ei, ed = True, gs, fp, stp, rd, 0.0, False, False, i, ctx.dates[i]
                            continue

        p = i - 1
        ep20, ep20_5, sp50, sp50_5, ap = ctx.ema20[p], ctx.ema20[p - 5], ctx.sma50[p], ctx.sma50[p - 5], ctx.atr14[p]
        if None in (ep20, ep20_5, sp50, sp50_5, ap) or ap <= 0:
            continue
        assert ep20 and ep20_5 and sp50 and sp50_5 and ap
        b1, b2, b3 = bars[p - 2], bars[p - 1], bars[p]
        if ep20 > ep20_5 and ep20 > sp50 and b3.low > b1.high and (b2.close - b2.open) >= 0.85 * ap and b2.close > ep20:
            if (b3.low - b1.high) >= 0.12 * ap:
                lmt, stp = (b3.low + b1.high) / 2.0, min(b1.low, b2.low) - 0.12 * ap
                if 0.4 * ap <= (lmt - stp) <= 2.2 * ap:
                    active_gap = ("LONG", lmt, stp, p)
        elif ep20 < ep20_5 and ep20 < sp50 and sp50 < sp50_5 and b3.high < b1.low and (b2.open - b2.close) >= 0.85 * ap and b2.close < ep20:
            if (b1.low - b3.high) >= 0.12 * ap:
                lmt, stp = (b1.low + b3.high) / 2.0, max(b1.high, b2.high) + 0.12 * ap
                if 0.4 * ap <= (stp - lmt) <= 2.2 * ap:
                    active_gap = ("SHORT", lmt, stp, p)

    return trades


def strat_08_breakout_pullback_bopb(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """全新未测！Al Brooks Breakout Pullback (箱体强突破后 1-5 根首次回踩颈线顶底转换确认)"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    last_bo: tuple[Literal["LONG", "SHORT"], float, int] | None = None  # (side, level, bo_idx)

    for i in range(55, len(bars) - 1):
        e20, e20p, s50, s50p, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.sma50[i], ctx.sma50[i - 5], ctx.atr14[i]
        if None in (e20, e20p, s50, s50p, atr) or atr <= 0:
            continue
        assert e20 and e20p and s50 and s50p and atr
        b = bars[i]
        rng = b.high - b.low
        cp = (b.close - b.low) / max(rng, 1e-6)

        # 检测新的箱体强势突破柱
        box_hi = max(x.high for x in bars[i - 22 : i - 1])
        box_lo = min(x.low for x in bars[i - 22 : i - 1])
        if b.close > box_hi and (b.close - b.open) >= 0.80 * atr and e20 >= s50:
            last_bo = ("LONG", box_hi, i)
        elif b.close < box_lo and (b.open - b.close) >= 0.80 * atr and e20 < s50 and s50 < s50p:
            last_bo = ("SHORT", box_lo, i)

        # 检查突破后 1~5 根内的首次颈线回踩确认
        if last_bo is not None:
            bs, lvl, bi = last_bo
            if i - bi > 5:
                last_bo = None
            elif i > bi:
                if bs == "LONG" and abs(b.low - lvl) <= 0.40 * atr and b.close >= lvl and b.close > b.open and cp >= 0.60:
                    trig, stp = b.high + 0.02 * atr, min(b.low, lvl) - 0.20 * atr
                    if 0.35 * atr <= (trig - stp) <= 2.0 * atr:
                        pending[i] = ("LONG", trig, stp)
                        last_bo = None
                elif bs == "SHORT" and abs(b.high - lvl) <= 0.40 * atr and b.close <= lvl and b.close < b.open and cp <= 0.40:
                    trig, stp = b.low - 0.02 * atr, max(b.high, lvl) + 0.20 * atr
                    if 0.35 * atr <= (stp - trig) <= 2.0 * atr:
                        pending[i] = ("SHORT", trig, stp)
                        last_bo = None

    return simulate_stop_orders("M08_突破回踩颈线BOPB", sym, sec, ctx, pending, eod_flat=True, be_at_r=1.4, short_fast_ema9=True)


def strat_09_mtr_reversal(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """全新未测！Al Brooks Major Trend Reversal (破20EMA趋势线 + 二次测试双顶LH做空 / 双底HL做多)"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(55, len(bars) - 1):
        e20, atr = ctx.ema20[i], ctx.atr14[i]
        if None in (e20, atr) or atr <= 0:
            continue
        assert e20 and atr
        b = bars[i]
        rng = b.high - b.low
        if rng < 0.45 * atr:
            continue
        cp = (b.close - b.low) / rng

        # 顶反转 MTR 做空：过去 10~28 根内有极值高点，中间曾跌破 20EMA (破趋势线)，现在二次反抽至前高 [-0.6ATR, +0.2ATR] 形成双顶/次高点并收阴
        ext_hi_i = max(range(i - 26, i - 6), key=lambda k: bars[k].high)
        ext_hi = bars[ext_hi_i].high
        mid_bars = bars[ext_hi_i + 1 : i]
        broke_tl_dn = any(bars[k].close < (ctx.ema20[k] or e20) - 0.25 * atr for k in range(ext_hi_i + 2, i - 1))
        if broke_tl_dn and b.close < b.open and cp <= 0.35 and (ext_hi - 0.6 * atr) <= b.high <= (ext_hi + 0.25 * atr) and all(x.high <= ext_hi + 0.25 * atr for x in mid_bars):
            trig, stp = b.low - 0.02 * atr, max(b.high, ext_hi) + 0.12 * atr
            if 0.4 * atr <= (stp - trig) <= 2.2 * atr:
                pending[i] = ("SHORT", trig, stp)
                continue

        # 底反转 MTR 做多：过去 10~28 根内有极值低点，中间曾站上 20EMA，现在二次回测前低 [-0.25ATR, +0.6ATR] 形成双底/更高低点收阳
        ext_lo_i = min(range(i - 26, i - 6), key=lambda k: bars[k].low)
        ext_lo = bars[ext_lo_i].low
        mid_bars2 = bars[ext_lo_i + 1 : i]
        broke_tl_up = any(bars[k].close > (ctx.ema20[k] or e20) + 0.25 * atr for k in range(ext_lo_i + 2, i - 1))
        if broke_tl_up and b.close > b.open and cp >= 0.65 and (ext_lo - 0.25 * atr) <= b.low <= (ext_lo + 0.6 * atr) and all(x.low >= ext_lo - 0.25 * atr for x in mid_bars2):
            trig, stp = b.high + 0.02 * atr, min(b.low, ext_lo) - 0.12 * atr
            if 0.4 * atr <= (trig - stp) <= 2.2 * atr:
                pending[i] = ("LONG", trig, stp)

    return simulate_stop_orders("M09_大趋势反转MTR", sym, sec, ctx, pending, eod_flat=True, scale_half_r=1.5, short_fast_ema9=True)


def strat_10_dual_engine_hybrid(sym: str, sec: str, ctx: BarContext) -> list[TradeRec]:
    """全新合体！纯价格行为双引擎：顺势回踩 H2/L2 + 关键位蓄力突破 Volman Buildup Pro"""
    bars = ctx.bars
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    for i in range(55, len(bars) - 1):
        e20, e20p, s50, s50p, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.sma50[i], ctx.sma50[i - 5], ctx.atr14[i]
        if None in (e20, e20p, s50, s50p, atr) or atr <= 0:
            continue
        assert e20 and e20p and s50 and s50p and atr
        b = bars[i]
        rng = b.high - b.low

        # 引擎 A：Volman 紧贴蓄力盒突破
        res = max(x.high for x in bars[i - 20 : i - 3])
        sup = min(x.low for x in bars[i - 20 : i - 3])
        bu = bars[i - 3 : i + 1]
        hi, lo = max(x.high for x in bu), min(x.low for x in bu)
        span = hi - lo
        if 1e-6 < span <= 1.35 * atr:
            bp = (b.close - lo) / span
            if e20 > e20p and e20 >= s50 * 0.997 and abs(hi - res) <= 0.35 * atr and lo >= e20 - 0.35 * atr and bp >= 0.48:
                trig, stp = max(res, hi) + 0.02 * atr, lo - 0.12 * atr
                if 0.35 * atr <= (trig - stp) <= 1.8 * atr:
                    pending[i] = ("LONG", trig, stp)
                    continue
            elif e20 < e20p and e20 < s50 and s50 < s50p and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and bp <= 0.52:
                trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
                if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                    pending[i] = ("SHORT", trig, stp)
                    continue

        # 引擎 B：顺势双腿回调 H2 / L2
        if rng <= 1e-6 or _is_barbwire(bars, i, e20, atr):
            continue
        br, cp = abs(b.close - b.open) / rng, (b.close - b.low) / rng
        if e20 > e20p and e20 > s50 and s50 >= s50p and b.close > b.open and br >= 0.42 and cp >= 0.65:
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
        elif e20 < e20p and e20 < s50 and s50 < s50p and b.close < b.open and br >= 0.42 and cp <= 0.35:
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

    return simulate_stop_orders("M10_PA双引擎合体", sym, sec, ctx, pending, eod_flat=True, be_at_r=1.4, short_fast_ema9=True)


STRATEGIES: tuple[Callable[[str, str, BarContext], list[TradeRec]], ...] = (
    strat_01_volman_sym,
    strat_02_volman_asym_pro,
    strat_03_albrooks_h2_l2_pro,
    strat_04_walmart_limit_pro,
    strat_05_failed_breakout_trap,
    strat_06_inside_bar_trend,
    strat_07_micro_gap_fvg_pro,
    strat_08_breakout_pullback_bopb,
    strat_09_mtr_reversal,
    strat_10_dual_engine_hybrid,
)


def fmt_stats(ts: list[TradeRec]) -> str:
    n = len(ts)
    if not n:
        return "笔数=   0"
    wins = [t.r_mult for t in ts if t.r_mult > 0]
    losses = [t.r_mult for t in ts if t.r_mult <= 0]
    wr = len(wins) / n * 100.0
    avg_w = sum(wins) / len(wins) if wins else 0.0
    avg_l = abs(sum(losses) / len(losses)) if losses else 0.0
    payoff = (avg_w / avg_l) if avg_l > 0 else math.inf
    pf = (sum(wins) / abs(sum(losses))) if losses and sum(losses) != 0 else math.inf
    tot = sum(t.r_mult for t in ts)
    longs = [t.r_mult for t in ts if t.side == "LONG"]
    shorts = [t.r_mult for t in ts if t.side == "SHORT"]
    return (
        f"笔={n:4d} | 胜={wr:4.1f}% | 赔={payoff:4.2f} | PF={pf:4.2f} | "
        f"期望={tot/n:+.3f}R | 总={tot:+7.2f}R "
        f"[多:{len(longs):3d}笔/{sum(longs):+6.1f}R | 空:{len(shorts):3d}笔/{sum(shorts):+6.1f}R]"
    )


def main() -> None:
    raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    universe: dict[str, list[str]] = raw["universe"]
    bars_map: dict[str, dict[str, list[list[float]]]] = raw["bars"]
    sec_of = {sym: sec for sec, syms in universe.items() for sym in syms}

    # 预构建全部上下文
    ctxs: dict[tuple[str, str], BarContext] = {}
    for tf in ("5m", "15m", "1H", "1D"):
        for sym, rows in bars_map[tf].items():
            bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
            ctxs[(tf, sym)] = build_ctx(tf, bs)

    print("=" * 115)
    print("   24 只跨行业美股 × 4 周期 (96,000 根真实 K 线) — 10 大纯价格行为双向候选策略海选成绩单")
    print("=" * 115)

    for fn in STRATEGIES:
        all_t: list[TradeRec] = []
        by_tf: dict[str, list[TradeRec]] = {tf: [] for tf in ("5m", "15m", "1H", "1D")}
        for tf in ("5m", "15m", "1H", "1D"):
            for sym in sec_of:
                res = fn(sym, sec_of[sym], ctxs[(tf, sym)])
                by_tf[tf].extend(res)
                all_t.extend(res)
        name = all_t[0].strategy if all_t else fn.__name__
        print(f"\n■ {name}")
        for tf in ("5m", "15m", "1H", "1D"):
            print(f"  [{tf:3s}] {fmt_stats(by_tf[tf])}")
        print(f"  [4周期总计] {fmt_stats(all_t)}")


if __name__ == "__main__":
    main()

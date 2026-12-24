"""0DTE 末日期权日内策略 A/B 回测（聚焦 SPY & QQQ 2026 春夏秋冬 4 个盲测段，共 44 交易日）
严格扣除 0DTE ATM 期权真实 Theta 时间价值衰减 (-0.035R / 5分钟) 与 Bid/Ask 点差损耗 (-0.06R)，
还原并对比截图系统的 4 大核心模块 vs 原 PA 基线：
- D0_原PA基线         : Volman 蓄力盒 + MicroGap 缺口 (早盘 09:40-12:30, 无环境减频)
- D1_均线VWAP粘合甩开 : 5mE9 + 15mE13(5m EMA39) + VWAP 粘合后收盘甩开缠绕区
- D2_早盘顺势+OFI共振 : 早盘顺 VWAP/5mE9 + 5m 量价 OFI 强劲同向共振
- D3_缩量探底+OFI翻多 : 15m 缩量至开盘 <=45% + 守前低 + 5m OFI 翻多/翻空反转
- D4_融合旗舰版       : 买方环境总闸(VWAP缠绕/缩波自动0.5x减频) + 粘合甩开/Volman蓄力 + OFI过滤 + OFI反向提前锁盈
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import sys
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from cockpit.strategies.al_brooks import _ema
from backtest_pa_top5_refinement import BarCtx2, _bear_regime, _bull_regime, build_ctx2
from backtest_pa_multiregime_walkforward import MULTI_CACHE


def _calc_ofi_5m(bars: list[Bar], window: int = 5) -> list[float]:
    """用 5m OHLCV 近似计算 5 根窗口主动买卖失衡 OFI ∈ [-1, +1]。"""
    n = len(bars)
    bar_delta = [0.0] * n
    for i, b in enumerate(bars):
        rng = b.high - b.low
        if rng > 1e-6:
            # 实体收盘位置映射买压/卖压比例 [-1, +1]
            pressure = ((b.close - b.low) - (b.high - b.close)) / rng
        else:
            pressure = 1.0 if b.close >= b.open else -1.0
        bar_delta[i] = pressure * max(b.volume, 1.0)

    ofi = [0.0] * n
    for i in range(window, n):
        tot_v = sum(max(bars[k].volume, 1.0) for k in range(i - window + 1, i + 1))
        net_d = sum(bar_delta[k] for k in range(i - window + 1, i + 1))
        ofi[i] = net_d / max(tot_v, 1.0)
    return ofi


def _map_0dte_option_r(stock_r: float, bars_held: int) -> float:
    """将正股 5m R 倍数折算为真实 0DTE ATM 期权买方净 R（含 Theta 流逝 + 点差 + Gamma 凸性）。"""
    spread_cost = 0.06
    theta_cost = 0.035 * bars_held
    gamma_boost = 1.12 if stock_r > 1.0 else 1.0
    return max(-1.15, round(stock_r * gamma_boost - theta_cost - spread_cost, 3))


def _is_chop_regime(ctx: BarCtx2, ema9: list[float | None], ema39: list[float | None], i: int) -> bool:
    """复刻对方【买方环境总闸：震荡减频】：
    1) 当日过去 12 根 K 线反复穿越 VWAP >= 3 次（VWAP 缠绕）
    2) 或近 6 根平均振幅 < 14期 ATR 的 72%（明显缩波）
    命中任一项即判定为震荡消耗环境 -> 仓位砍半 0.5x，并屏蔽普通中腰信号。
    """
    if i < 20 or ctx.dates[i] != ctx.dates[i - 12]:
        return False
    crosses = 0
    for k in range(i - 11, i + 1):
        prev_above = ctx.bars[k - 1].close >= ctx.vwap[k - 1]
        cur_above = ctx.bars[k].close >= ctx.vwap[k]
        if prev_above != cur_above:
            crosses += 1
    atr = ctx.atr14[i] or 0.1
    avg_rng6 = sum(ctx.bars[k].high - ctx.bars[k].low for k in range(i - 5, i + 1)) / 6.0
    shrunk = avg_rng6 < 0.72 * atr
    # 缠绕次数 >= 3 且均线贴近 VWAP，或者同时满足缩波 + 缠绕 >= 2
    e9, e39 = ema9[i], ema39[i]
    ribbon_tight = (
        e9 is not None and e39 is not None and (max(e9, e39, ctx.vwap[i]) - min(e9, e39, ctx.vwap[i])) <= 0.55 * atr
    )
    return (crosses >= 3 and ribbon_tight) or (crosses >= 2 and shrunk)


def run_0dte_strategy(
    sym: str,
    ctx: BarCtx2,
    mode: str,
) -> list[tuple[str, int, int, str, float, float, float]]:
    """返回 [(sym, entry_ts, exit_ts, side, stock_r, opt_r, size_mult)]"""
    bars = ctx.bars
    n = len(bars)
    ema9 = _ema(ctx.closes, 9)
    ema39 = _ema(ctx.closes, 39)  # 5m 下的 39 EMA ≈ 15m EMA13
    ofi5 = _calc_ofi_5m(bars, 5)

    # 预计算每日早盘前 15m (前3根 5m) 成交量基准，供“缩量至开盘 X%”判断
    day_open_vol3: dict[str, float] = {}
    day_bars_seen: dict[str, int] = {}
    day_lo_so_far: list[float] = [0.0] * n
    day_hi_so_far: list[float] = [0.0] * n
    cur_d = ""
    d_lo, d_hi = 1e9, 0.0
    for i, b in enumerate(bars):
        d = ctx.dates[i]
        if d != cur_d:
            cur_d = d
            d_lo, d_hi = b.low, b.high
        else:
            d_lo = min(d_lo, b.low)
            d_hi = max(d_hi, b.high)
        day_lo_so_far[i] = d_lo
        day_hi_so_far[i] = d_hi
        cnt = day_bars_seen.get(d, 0) + 1
        day_bars_seen[d] = cnt
        if cnt <= 3:
            day_open_vol3[d] = day_open_vol3.get(d, 0.0) + max(b.volume, 1.0)

    trades: list[tuple[str, int, int, str, float, float, float]] = []
    in_t = False
    side: Literal["LONG", "SHORT"] = "LONG"
    ep = sp = rr = 0.0
    size_mult = 1.0
    ei = 0
    ed = ""
    active_gap = None

    for i in range(205, n):
        b = bars[i]
        atr = ctx.atr14[i] or 0.1
        sl = atr * 0.025

        if in_t and ctx.dates[i] != ed:
            in_t = False

        if in_t:
            held = i - ei
            # 1) 止损/保本
            if (side == "LONG" and b.low <= sp) or (side == "SHORT" and b.high >= sp):
                rx = (min(b.open, sp) if b.open < sp else sp) if side == "LONG" else (max(b.open, sp) if b.open > sp else sp)
                ex = rx - sl if side == "LONG" else rx + sl
                sr = (ex - ep if side == "LONG" else ep - ex) / rr
                trades.append((sym, bars[ei].time, b.time, side, round(sr, 3), _map_0dte_option_r(sr, held), size_mult))
                in_t = False
                continue

            # 2) +1.8R 脉冲止盈
            tp = ep + 1.8 * rr if side == "LONG" else ep - 1.8 * rr
            if (side == "LONG" and b.high >= tp) or (side == "SHORT" and b.low <= tp):
                trades.append((sym, bars[ei].time, b.time, side, 1.78, _map_0dte_option_r(1.8, held), size_mult))
                in_t = False
                continue

            # 3) 融合版专属：已有浮盈 >= +0.8R 时若遇到 OFI 暴力反向翻盘（防V反锁盈警报），提前落袋锁盈！
            if mode == "D4_融合旗舰版" and held >= 2:
                cur_r = (b.close - ep if side == "LONG" else ep - b.close) / rr
                ofi_flip = (side == "LONG" and ofi5[i] <= -0.35) or (side == "SHORT" and ofi5[i] >= 0.35)
                if cur_r >= 0.85 and ofi_flip:
                    ex = b.close - sl if side == "LONG" else b.close + sl
                    sr = (ex - ep if side == "LONG" else ep - ex) / rr
                    trades.append((sym, bars[ei].time, b.time, side, round(sr, 3), _map_0dte_option_r(sr, held), size_mult))
                    in_t = False
                    continue

            # 4) +1.1R 推保本 + 最多 10 根 (50分钟) 时间止损防 Theta 磨损
            if (side == "LONG" and b.high >= ep + 1.1 * rr) or (side == "SHORT" and b.low <= ep - 1.1 * rr):
                sp = ep
            if held >= 10 or ctx.hms[i] >= 15 * 60 + 30:
                ex = b.close - sl if side == "LONG" else b.close + sl
                sr = (ex - ep if side == "LONG" else ep - ex) / rr
                trades.append((sym, bars[ei].time, b.time, side, round(sr, 3), _map_0dte_option_r(sr, held), size_mult))
                in_t = False
            continue

        # 入场时间窗：早中盘黄金段 (D1 粘合与 D3 缩量底允许延至 14:00 ET，早盘脉冲 09:40-12:30 ET)
        end_hm = (14 * 60 + 0) if mode in ("D1_均线VWAP粘合甩开", "D3_缩量探底+OFI翻多") else (12 * 60 + 30)
        in_win = (ctx.dates[i] == ctx.dates[i - 1]) and ((9 * 60 + 40) <= ctx.hms[i] <= end_hm)
        p = i - 1
        ap = ctx.atr14[p]
        e9p, e20p, e39p = ema9[p], ctx.ema20[p], ema39[p]
        if not ap or ap <= 0 or None in (e9p, e20p, e39p):
            continue
        assert e9p and e20p and e39p
        bp_bar = bars[p]
        vw_p = ctx.vwap[p]
        is_chop = _is_chop_regime(ctx, ema9, ema39, p)

        def _open_stop(ss: Literal["LONG", "SHORT"], trig: float, stp: float, sm: float = 1.0) -> bool:
            nonlocal in_t, side, ep, sp, rr, ei, ed, size_mult
            if (ss == "LONG" and b.high < trig) or (ss == "SHORT" and b.low > trig):
                return False
            fp = (max(b.open, trig) + sl) if ss == "LONG" else (min(b.open, trig) - sl)
            rd = (fp - stp) if ss == "LONG" else (stp - fp)
            if rd <= 0:
                return False
            if (ss == "LONG" and b.low <= stp) or (ss == "SHORT" and b.high >= stp):
                trades.append((sym, b.time, b.time, ss, -1.03, -1.12, sm))
                return True
            in_t, side, ep, sp, rr, ei, ed, size_mult = True, ss, fp, stp, rd, i, ctx.dates[i], sm
            return True

        # ---- D0: 原 PA 基线 (Volman 蓄力 + MicroGap) ----
        if mode == "D0_原PA基线(蓄力+缺口)":
            if in_win:
                res = max(x.high for x in bars[p - 20 : p - 3])
                sup = min(x.low for x in bars[p - 20 : p - 3])
                bu = bars[p - 3 : p + 1]
                hi, lo = max(x.high for x in bu), min(x.low for x in bu)
                span = hi - lo
                if 1e-6 < span <= 1.30 * ap:
                    bpos = (bp_bar.close - lo) / span
                    if _bull_regime(ctx, p) and abs(hi - res) <= 0.35 * ap and lo >= e20p - 0.35 * ap and bpos >= 0.50:
                        trig, stp = max(res, hi) + 0.02 * ap, lo - 0.12 * ap
                        if 0.35 * ap <= (trig - stp) <= 1.6 * ap and _open_stop("LONG", trig, stp, 1.0):
                            continue
                    elif _bear_regime(ctx, p) and abs(lo - sup) <= 0.35 * ap and hi <= e20p + 0.35 * ap and bpos <= 0.50:
                        trig, stp = min(sup, lo) - 0.02 * ap, hi + 0.12 * ap
                        if 0.35 * ap <= (stp - trig) <= 1.6 * ap and _open_stop("SHORT", trig, stp, 1.0):
                            continue
            if active_gap is not None:
                gs, lmt, stp, born = active_gap
                if i - born > 6:
                    active_gap = None
                elif in_win and ((gs == "LONG" and b.low <= lmt) or (gs == "SHORT" and b.high >= lmt)):
                    active_gap = None
                    fp = min(b.open, lmt) if gs == "LONG" else max(b.open, lmt)
                    rd = (fp - stp) if gs == "LONG" else (stp - fp)
                    if rd > 0 and not ((gs == "LONG" and b.low <= stp) or (gs == "SHORT" and b.high >= stp)):
                        in_t, side, ep, sp, rr, ei, ed, size_mult = True, gs, fp, stp, rd, i, ctx.dates[i], 1.0
                        continue
            b1, b2, b3 = bars[p - 2], bars[p - 1], bars[p]
            if _bull_regime(ctx, p) and b3.low > b1.high and (b2.close - b2.open) >= 0.85 * ap and b2.close > e20p and (b3.low - b1.high) >= 0.12 * ap:
                lmt, stp = (b3.low + b1.high) / 2.0, min(b1.low, b2.low) - 0.12 * ap
                if 0.4 * ap <= (lmt - stp) <= 2.0 * ap:
                    active_gap = ("LONG", lmt, stp, p)
            elif _bear_regime(ctx, p) and b3.high < b1.low and (b2.open - b2.close) >= 0.85 * ap and b2.close < e20p and (b1.low - b3.high) >= 0.12 * ap:
                lmt, stp = (b1.low + b3.high) / 2.0, max(b1.high, b2.high) + 0.12 * ap
                if 0.4 * ap <= (stp - lmt) <= 2.0 * ap:
                    active_gap = ("SHORT", lmt, stp, p)

        # ---- D1: 均线 (5mE9 + 15mE13) 与 VWAP 粘合后向上/向下甩开 ----
        elif mode == "D1_均线VWAP粘合甩开":
            if not in_win:
                continue
            # 过去 4 根三线高度粘合 (最大带宽 <= 0.70 ATR)
            tight_prev = all(
                ema9[k] is not None and ema39[k] is not None
                and (max(ema9[k], ema39[k], ctx.vwap[k]) - min(ema9[k], ema39[k], ctx.vwap[k])) <= 0.70 * ap
                for k in range(p - 3, p + 1)
            )
            top_line = max(e9p, e39p, vw_p)
            bot_line = min(e9p, e39p, vw_p)
            rng_p = max(bp_bar.high - bp_bar.low, 1e-6)
            cp_p = (bp_bar.close - bp_bar.low) / rng_p
            if tight_prev:
                if bp_bar.close > top_line and (bp_bar.close - bp_bar.open) >= 0.45 * ap and cp_p >= 0.68 and ofi5[p] >= 0.08:
                    trig, stp = bp_bar.high + 0.02 * ap, min(bp_bar.low, bot_line) - 0.12 * ap
                    if 0.35 * ap <= (trig - stp) <= 1.7 * ap:
                        _open_stop("LONG", trig, stp, 1.0)
                elif bp_bar.close < bot_line and (bp_bar.open - bp_bar.close) >= 0.45 * ap and cp_p <= 0.32 and ofi5[p] <= -0.08:
                    trig, stp = bp_bar.low - 0.02 * ap, max(bp_bar.high, top_line) + 0.12 * ap
                    if 0.35 * ap <= (stp - trig) <= 1.7 * ap:
                        _open_stop("SHORT", trig, stp, 1.0)

        # ---- D2: 早盘顺势破位 + 5m OFI 强劲共振 ----
        elif mode == "D2_早盘顺势+OFI共振":
            if not in_win:
                continue
            rng_p = max(bp_bar.high - bp_bar.low, 1e-6)
            cp_p = (bp_bar.close - bp_bar.low) / rng_p
            if bp_bar.close > vw_p and bp_bar.close > e9p and e9p > e39p and bp_bar.low <= e9p + 0.25 * ap and bp_bar.close > bp_bar.open and cp_p >= 0.65 and ofi5[p] >= 0.22:
                trig, stp = bp_bar.high + 0.02 * ap, min(bp_bar.low, vw_p) - 0.12 * ap
                if 0.35 * ap <= (trig - stp) <= 1.6 * ap:
                    _open_stop("LONG", trig, stp, 1.0)
            elif bp_bar.close < vw_p and bp_bar.close < e9p and e9p < e39p and bp_bar.high >= e9p - 0.25 * ap and bp_bar.close < bp_bar.open and cp_p <= 0.35 and ofi5[p] <= -0.22:
                trig, stp = bp_bar.low - 0.02 * ap, max(bp_bar.high, vw_p) + 0.12 * ap
                if 0.35 * ap <= (stp - trig) <= 1.6 * ap:
                    _open_stop("SHORT", trig, stp, 1.0)

        # ---- D3: 缩量二次探底/探顶守位 + OFI 翻多/翻空 ----
        elif mode == "D3_缩量探底+OFI翻多":
            if not in_win or ctx.hms[i] < 10 * 60 + 15:
                continue
            ov3 = day_open_vol3.get(ctx.dates[p], 1e9)
            cur_v3 = sum(max(bars[k].volume, 1.0) for k in range(p - 2, p + 1))
            shrunk_vol = cur_v3 <= 0.55 * ov3
            rng_p = max(bp_bar.high - bp_bar.low, 1e-6)
            cp_p = (bp_bar.close - bp_bar.low) / rng_p
            if shrunk_vol:
                # 二次探底守住日内前低不破 (离日内低点 <= 0.45 ATR) + OFI 由弱翻多
                if bp_bar.low >= day_lo_so_far[p - 3] - 0.08 * ap and (bp_bar.low - day_lo_so_far[p - 3]) <= 0.45 * ap and bp_bar.close > bp_bar.open and cp_p >= 0.62 and ofi5[p] >= 0.12 and ofi5[p] > ofi5[p - 2]:
                    trig, stp = bp_bar.high + 0.02 * ap, min(bp_bar.low, day_lo_so_far[p - 3]) - 0.12 * ap
                    if 0.35 * ap <= (trig - stp) <= 1.6 * ap:
                        _open_stop("LONG", trig, stp, 1.0)
                elif bp_bar.high <= day_hi_so_far[p - 3] + 0.08 * ap and (day_hi_so_far[p - 3] - bp_bar.high) <= 0.45 * ap and bp_bar.close < bp_bar.open and cp_p <= 0.38 and ofi5[p] <= -0.12 and ofi5[p] < ofi5[p - 2]:
                    trig, stp = bp_bar.low - 0.02 * ap, max(bp_bar.high, day_hi_so_far[p - 3]) + 0.12 * ap
                    if 0.35 * ap <= (stp - trig) <= 1.6 * ap:
                        _open_stop("SHORT", trig, stp, 1.0)

        # ---- D4: 融合旗舰版 (买方环境总闸震荡0.5x减频 + 粘合甩开/Volman蓄力 + MicroGap + OFI同向确认 + OFI反向提前锁盈) ----
        elif mode == "D4_融合旗舰版":
            sm = 0.5 if is_chop else 1.0
            if in_win:
                # 1) 均线+VWAP 粘合甩开 (震荡期唯一允许的突破破局信号之一)
                tight_prev = all(
                    ema9[k] is not None and ema39[k] is not None
                    and (max(ema9[k], ema39[k], ctx.vwap[k]) - min(ema9[k], ema39[k], ctx.vwap[k])) <= 0.65 * ap
                    for k in range(p - 3, p + 1)
                )
                top_line, bot_line = max(e9p, e39p, vw_p), min(e9p, e39p, vw_p)
                rng_p = max(bp_bar.high - bp_bar.low, 1e-6)
                cp_p = (bp_bar.close - bp_bar.low) / rng_p
                if tight_prev:
                    if bp_bar.close > top_line and (bp_bar.close - bp_bar.open) >= 0.45 * ap and cp_p >= 0.68 and ofi5[p] >= 0.10:
                        trig, stp = bp_bar.high + 0.02 * ap, min(bp_bar.low, bot_line) - 0.12 * ap
                        if 0.35 * ap <= (trig - stp) <= 1.7 * ap and _open_stop("LONG", trig, stp, sm):
                            continue
                    elif bp_bar.close < bot_line and (bp_bar.open - bp_bar.close) >= 0.45 * ap and cp_p <= 0.32 and ofi5[p] <= -0.10:
                        trig, stp = bp_bar.low - 0.02 * ap, max(bp_bar.high, top_line) + 0.12 * ap
                        if 0.35 * ap <= (stp - trig) <= 1.7 * ap and _open_stop("SHORT", trig, stp, sm):
                            continue

                # 2) Volman 紧贴蓄力盒 + OFI 同向确认
                res = max(x.high for x in bars[p - 20 : p - 3])
                sup = min(x.low for x in bars[p - 20 : p - 3])
                bu = bars[p - 3 : p + 1]
                hi, lo = max(x.high for x in bu), min(x.low for x in bu)
                span = hi - lo
                if 1e-6 < span <= 1.30 * ap:
                    bpos = (bp_bar.close - lo) / span
                    if _bull_regime(ctx, p) and abs(hi - res) <= 0.35 * ap and lo >= e20p - 0.35 * ap and bpos >= 0.50 and ofi5[p] >= 0.0:
                        trig, stp = max(res, hi) + 0.02 * ap, lo - 0.12 * ap
                        if 0.35 * ap <= (trig - stp) <= 1.6 * ap and _open_stop("LONG", trig, stp, sm):
                            continue
                    elif _bear_regime(ctx, p) and abs(lo - sup) <= 0.35 * ap and hi <= e20p + 0.35 * ap and bpos <= 0.50 and ofi5[p] <= 0.0:
                        trig, stp = min(sup, lo) - 0.02 * ap, hi + 0.12 * ap
                        if 0.35 * ap <= (stp - trig) <= 1.6 * ap and _open_stop("SHORT", trig, stp, sm):
                            continue

            # 3) MicroGap 缺口浅回踩（震荡减频期屏蔽普通缺口，只在非震荡趋势环境全仓出击！）
            if active_gap is not None:
                gs, lmt, stp, born = active_gap
                if i - born > 6:
                    active_gap = None
                elif in_win and not is_chop and ((gs == "LONG" and b.low <= lmt) or (gs == "SHORT" and b.high >= lmt)):
                    active_gap = None
                    fp = min(b.open, lmt) if gs == "LONG" else max(b.open, lmt)
                    rd = (fp - stp) if gs == "LONG" else (stp - fp)
                    if rd > 0 and not ((gs == "LONG" and b.low <= stp) or (gs == "SHORT" and b.high >= stp)):
                        in_t, side, ep, sp, rr, ei, ed, size_mult = True, gs, fp, stp, rd, i, ctx.dates[i], 1.0
                        continue
            b1, b2, b3 = bars[p - 2], bars[p - 1], bars[p]
            if _bull_regime(ctx, p) and b3.low > b1.high and (b2.close - b2.open) >= 0.85 * ap and b2.close > e20p and (b3.low - b1.high) >= 0.12 * ap and ofi5[p] >= 0.12:
                lmt, stp = (b3.low + b1.high) / 2.0, min(b1.low, b2.low) - 0.12 * ap
                if 0.4 * ap <= (lmt - stp) <= 2.0 * ap:
                    active_gap = ("LONG", lmt, stp, p)
            elif _bear_regime(ctx, p) and b3.high < b1.low and (b2.open - b2.close) >= 0.85 * ap and b2.close < e20p and (b1.low - b3.high) >= 0.12 * ap and ofi5[p] <= -0.12:
                lmt, stp = (b1.low + b3.high) / 2.0, max(b1.high, b2.high) + 0.12 * ap
                if 0.4 * ap <= (stp - lmt) <= 2.0 * ap:
                    active_gap = ("SHORT", lmt, stp, p)

    return trades


def main() -> None:
    cache = json.loads(MULTI_CACHE.read_text(encoding="utf-8"))
    segs = cache["segments"]
    keys = ("5m_S1_初夏", "5m_S2_盛夏", "5m_S3_深秋", "5m_S4_年末")
    modes = (
        "D0_原PA基线(蓄力+缺口)",
        "D1_均线VWAP粘合甩开",
        "D2_早盘顺势+OFI共振",
        "D3_缩量探底+OFI翻多",
        "D4_融合旗舰版",
    )

    for pool_label, syms in (("SPY + QQQ (双核心 0DTE 池)", ("SPY", "QQQ")), ("SPY + QQQ + IWM (三大指数 0DTE 池)", ("SPY", "QQQ", "IWM"))):
        print("=" * 124)
        print(f"📊 【{pool_label}】 2026 四季盲测 (44交易日) — 严苛扣 0DTE Theta衰减 + 点差滑点 ($10,000 账户, 单笔风险 1.5%)")
        print("=" * 124)
        for m in modes:
            all_tr = []
            seg_opt_rs = []
            for k in keys:
                sr_sum = 0.0
                for s in syms:
                    rows = segs[k][s]
                    bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
                    ctx = build_ctx2("5m", bs)
                    trs = run_0dte_strategy(s, ctx, m)
                    for t in trs:
                        sr_sum += t[5] * t[6]
                        all_tr.append(t)
                seg_opt_rs.append(round(sr_sum, 1))

            # 去重并按时间模拟 $10,000 账户
            uniq = {(t[0], t[1]): t for t in all_tr}
            ordered = sorted(uniq.values(), key=lambda x: x[1])
            eq = peak = 10000.0
            mdd = 0.0
            wins = 0
            for _, et, xt, sd, st_r, op_r, sm in ordered:
                pnl = (eq * 0.015 * sm) * op_r
                eq += pnl
                if pnl > 0:
                    wins += 1
                if eq > peak:
                    peak = eq
                mdd = max(mdd, (peak - eq) / peak * 100.0)
            n_t = len(ordered)
            wr = wins / n_t * 100.0 if n_t else 0.0
            tot_opt_r = sum(t[5] * t[6] for t in ordered)
            print(
                f"  {m:<24s} | 期末=${eq:7,.0f} ({(eq/10000-1)*100:+5.1f}%) | 回撤=-{mdd:4.1f}% | "
                f"笔={n_t:3d} | 期权胜率={wr:4.1f}% | 净R={tot_opt_r:+5.1f}R | 四季分段={seg_opt_rs}"
            )
        print()


if __name__ == "__main__":
    main()

"""1D 波段主力策略 (Volman BU + BOPB) 踏空补强 A/B 对比回测
目标：解决“假突破洗盘止损后深V起飞踏空”与“强单边逼空不给回踩踏空”问题，
在 24 只跨行业美股 × 近 7 年 (2020-2026) 三大牛熊阶段 (含 2022 超级大熊市) 上做严格 $10,000 真实账户 A/B 盲测。

测试 6 组方案：
- V0_现役基线         : BU + BOPB
- V1_基线+洗盘重入场  : BU + BOPB + 止损后 3~25 日内放量强势重夺前高 (Re-entry)
- V2_基线+强趋势H1旗  : BU + BOPB + 强单边逼空途中首踩 20EMA 收强势阳线 (Strong H1 Bull Flag)
- V3_基线+放量强突破  : BU + BOPB + 20日箱体放量实体大阳直接破顶 (Strong Thrust BO)
- V4_基线+重入场+H1旗 : V1 + V2 合体
- V5_基线+三补强全开  : V1 + V2 + V3 合体
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from backtest_pa_top5_refinement import BarCtx2, _bull_regime, build_ctx2
from backtest_final_top5_pa import _bear_regime_final, run_stop_final
from backtest_pa_multiregime_walkforward import MULTI_CACHE
from simulate_10k_equity_report import TimedTrade, buy_hold_benchmark, simulate_portfolio_10k


def _vol20(bars: list[Bar]) -> list[float | None]:
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < 20:
        return out
    s = sum(b.volume for b in bars[:20])
    out[19] = s / 20.0
    for i in range(20, n):
        s += bars[i].volume - bars[i - 20].volume
        out[i] = s / 20.0
    return out


def run_variant_1d(
    sym: str,
    sec: str,
    ctx: BarCtx2,
    spy_bear: set[str],
    *,
    label: str,
    add_reentry: bool = False,
    add_strong_h1: bool = False,
    add_thrust_bo: bool = False,
) -> list[TimedTrade]:
    bars = ctx.bars
    n = len(bars)
    v20 = _vol20(bars)
    pending: dict[int, tuple[Literal["LONG", "SHORT"], float, float]] = {}
    last_bo: tuple[Literal["LONG", "SHORT"], float, int] | None = None
    # 记录近期多头 BU/BOPB 信号，供洗盘失败后的二次反包重入场监测 (trig_px, born_idx)
    recent_failed_long: tuple[float, int] | None = None

    for i in range(205, n - 1):
        e20, e20p, s50, s200, atr = ctx.ema20[i], ctx.ema20[i - 5], ctx.sma50[i], ctx.sma200[i], ctx.atr14[i]
        if None in (e20, e20p, s50, s200, atr) or atr <= 0:
            continue
        assert e20 and e20p and s50 and s200 and atr
        b = bars[i]
        rng = max(b.high - b.low, 1e-6)
        br = abs(b.close - b.open) / rng
        cp = (b.close - b.low) / rng
        bull = _bull_regime(ctx, i)
        bear = _bear_regime_final(ctx, i, spy_bear)

        box_hi = max(x.high for x in bars[i - 22 : i - 1])
        box_lo = min(x.low for x in bars[i - 22 : i - 1])
        if b.close > box_hi and (b.close - b.open) >= 0.75 * atr and bull:
            last_bo = ("LONG", box_hi, i)
        elif b.close < box_lo and (b.open - b.close) >= 0.75 * atr and bear:
            last_bo = ("SHORT", box_lo, i)

        # ---- 核 1: Volman 紧贴蓄力盒突破 (BU) ----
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
                    recent_failed_long = (trig, i)
                    continue
            elif bear and abs(lo - sup) <= 0.35 * atr and hi <= e20 + 0.35 * atr and bp <= 0.55:
                trig, stp = min(sup, lo) - 0.02 * atr, hi + 0.12 * atr
                if 0.35 * atr <= (stp - trig) <= 1.8 * atr:
                    pending[i] = ("SHORT", trig, stp)
                    continue

        # ---- 核 2: Al Brooks 突破回踩颈线确认 (BOPB) ----
        if last_bo is not None:
            bs, lvl, bi = last_bo
            if i - bi > 5:
                last_bo = None
            elif i > bi:
                if bs == "LONG" and bull and abs(b.low - lvl) <= 0.42 * atr and b.close >= lvl and b.close > b.open and cp >= 0.60:
                    trig, stp = b.high + 0.02 * atr, min(b.low, lvl) - 0.18 * atr
                    if 0.35 * atr <= (trig - stp) <= 2.0 * atr:
                        pending[i] = ("LONG", trig, stp)
                        recent_failed_long = (trig, i)
                        last_bo = None
                        continue
                elif bs == "SHORT" and bear and abs(b.high - lvl) <= 0.42 * atr and b.close <= lvl and b.close < b.open and cp <= 0.40:
                    trig, stp = b.low - 0.02 * atr, max(b.high, lvl) + 0.18 * atr
                    if 0.35 * atr <= (stp - trig) <= 2.0 * atr:
                        pending[i] = ("SHORT", trig, stp)
                        last_bo = None
                        continue

        # ---- 补强 A: 洗盘打止损后 3~25 日内强势反包重夺上次失败触发高点 (Re-entry) ----
        if add_reentry and recent_failed_long is not None:
            f_trig, f_idx = recent_failed_long
            if i - f_idx > 25:
                recent_failed_long = None
            elif i - f_idx >= 3:
                # 期间确实回撤跌破过 20EMA（经历洗盘挖坑），现在强阳重新收盘站回 f_trig 上方！
                washed = any(bars[k].low < (ctx.ema20[k] or e20) for k in range(f_idx + 1, i))
                if washed and bull and b.close > f_trig and bars[i - 1].close <= f_trig and b.close > b.open and br >= 0.45 and cp >= 0.65:
                    trig = b.high + 0.02 * atr
                    stp = min(b.low, bars[i - 1].low, e20) - 0.15 * atr
                    if 0.4 * atr <= (trig - stp) <= 2.2 * atr:
                        pending[i] = ("LONG", trig, stp)
                        recent_failed_long = None
                        continue

        # ---- 补强 B: 强单边逼空微通道首踩 20EMA 牛旗接力 (Strong H1 Bull Flag) ----
        if add_strong_h1 and bull and s50 > s200 and b.close > b.open and br >= 0.45 and cp >= 0.68:
            # 要求强趋势背景：过去 12 根至少 9 根收盘在 20EMA 上方，且最近 1~4 根有小幅回调靠近 20EMA
            above_cnt = sum(1 for k in range(i - 12, i) if bars[k].close > (ctx.ema20[k] or e20))
            hi_idx = max(range(i - 8, i), key=lambda k: bars[k].high)
            pb_len = i - hi_idx
            if above_cnt >= 9 and 1 <= pb_len <= 4:
                pb_lo = min(x.low for x in bars[hi_idx + 1 : i + 1])
                had_dn = any(bars[k].low < bars[k - 1].low for k in range(hi_idx + 1, i + 1))
                if had_dn and pb_lo <= e20 + 0.45 * atr and b.close > e20:
                    trig = b.high + 0.02 * atr
                    stp = pb_lo - 0.15 * atr
                    if 0.4 * atr <= (trig - stp) <= 2.0 * atr:
                        pending[i] = ("LONG", trig, stp)
                        continue

        # ---- 补强 C: 放量强实体直接冲破 20 日箱体新高 (Direct Thrust BO，不等回踩) ----
        if add_thrust_bo and bull and s50 > s200 and v20[i - 1] and v20[i - 1] > 0:
            if b.close > box_hi and bars[i - 1].close <= box_hi and (b.close - b.open) >= 1.0 * atr and cp >= 0.72 and b.volume >= v20[i - 1] * 1.35:
                trig = b.high + 0.02 * atr
                stp = max(b.low, box_hi - 0.5 * atr) - 0.15 * atr
                if 0.5 * atr <= (trig - stp) <= 2.2 * atr:
                    pending[i] = ("LONG", trig, stp)
                    continue

    recs = run_stop_final(label, sym, sec, ctx, pending, early_mid_only=False, long_scale_r=None, long_be_r=1.45)
    im = {b.time: idx for idx, b in enumerate(bars)}
    out: list[TimedTrade] = []
    for r in recs:
        ei = im[r.entry_ts]
        xi = min(n - 1, ei + max(1, r.bars_held))
        p = max(0, ei - 1)
        s50 = ctx.sma50[p] or bars[p].close
        atr = ctx.atr14[p] or 1.0
        out.append(TimedTrade(label, "1D", sym, r.side, r.r_mult, r.entry_ts, bars[xi].time, abs(bars[p].close - s50) / atr))
    return out


def main() -> None:
    cache = json.loads(MULTI_CACHE.read_text(encoding="utf-8"))
    sec_of = {sym: sec for sec, syms in cache["universe"].items() for sym in syms}
    sym_rows = cache["segments"]["1D_FULL"]

    ctxs: dict[str, BarCtx2] = {}
    for sym, rows in sym_rows.items():
        if len(rows) < 250:
            continue
        bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
        ctxs[sym] = build_ctx2("1D", bs)

    spy_1d = ctxs["SPY"]
    spy_bear = {
        spy_1d.dates[i]
        for i in range(60, len(spy_1d.bars))
        if spy_1d.sma50[i] is not None and spy_1d.bars[i].close < spy_1d.sma50[i]
    }
    ts_to_date = {b.time: d for b, d in zip(spy_1d.bars, spy_1d.dates)}

    variants = (
        ("V0_现役基线 (BU+BOPB)", dict(add_reentry=False, add_strong_h1=False, add_thrust_bo=False)),
        ("V1_基线 + 洗盘二次反包重入场", dict(add_reentry=True, add_strong_h1=False, add_thrust_bo=False)),
        ("V2_基线 + 强单边H1牛旗微回调", dict(add_reentry=False, add_strong_h1=True, add_thrust_bo=False)),
        ("V3_基线 + 放量强实体直接突破", dict(add_reentry=False, add_strong_h1=False, add_thrust_bo=True)),
        ("V4_基线 + 洗盘重入场 + 强H1牛旗", dict(add_reentry=True, add_strong_h1=True, add_thrust_bo=False)),
        ("V5_基线 + 三补强全开", dict(add_reentry=True, add_strong_h1=True, add_thrust_bo=True)),
    )

    all_by_var: dict[str, list[tuple[str, TimedTrade]]] = {}
    for v_name, kw in variants:
        tr_list: list[tuple[str, TimedTrade]] = []
        for sym, ctx in ctxs.items():
            for tr in run_variant_1d(sym, sec_of[sym], ctx, spy_bear, label=v_name, **kw):
                d_str = ts_to_date.get(tr.entry_ts)
                if d_str is None:
                    # 匹配最近日期
                    idx_d = next((d for b, d in zip(ctx.bars, ctx.dates) if b.time == tr.entry_ts), "")
                    d_str = idx_d
                tr_list.append((d_str, tr))
        all_by_var[v_name] = tr_list

    windows = (
        ("D1_2020-2021_放水牛市", "2020-03-01", "2021-12-31"),
        ("D2_2022-2023_超级熊市 [抗跌试金石]", "2022-01-01", "2023-10-18"),
        ("D3_2023.10-2026.12_AI结构牛", "2023-10-19", "2026-12-31"),
        ("D_ALL_2020-2026_7年完整总账", "2020-03-01", "2026-12-31"),
    )

    print("=" * 124)
    print("   1D 波段主力策略踏空补强 A/B 对比盲测 (24 只跨行业美股 × 近 7 年, 初始 $10,000, 单笔风险 1.5%, 最多 5 仓)")
    print("=" * 124)

    for w_title, d0, d1 in windows:
        spy_sub = [b for b, d in zip(spy_1d.bars, spy_1d.dates) if d0 <= d <= d1]
        qqq_sub = [b for b, d in zip(ctxs["QQQ"].bars, ctxs["QQQ"].dates) if d0 <= d <= d1]
        s_eq, s_ret, s_dd = buy_hold_benchmark(spy_sub, 0)
        q_eq, q_ret, q_dd = buy_hold_benchmark(qqq_sub, 0)
        print(f"\n▶ {w_title} | SPY:${s_eq:,.0f}({s_ret:+.1f}%/DD-{s_dd:.1f}%) | QQQ:${q_eq:,.0f}({q_ret:+.1f}%/DD-{q_dd:.1f}%)")
        for v_name, _ in variants:
            sub = [tr for d, tr in all_by_var[v_name] if d0 <= d <= d1]
            res = simulate_portfolio_10k(sub)
            print(
                f"   {v_name:<30s} | 期末=${res['final_eq']:8,.0f} ({res['ret_pct']:+6.1f}%) | "
                f"最大回撤=-{res['max_dd_pct']:4.1f}% | 笔={res['taken']:3d} | 胜={res['wr']:4.1f}% | "
                f"均赢+${res['avg_win']:,.0f}/均亏${res['avg_loss']:,.0f}"
            )


if __name__ == "__main__":
    main()

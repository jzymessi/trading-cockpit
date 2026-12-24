"""多阶段样本外盲测 (Multi-Regime Out-of-Sample Stress Test)：
为彻底消除“单一市场阶段引起的幸存者误差”，保持 5 大纯价格行为策略参数 100% 冻结零修改，
在 24 只跨行业美股上拉取并测试 11 个截然不同的历史阶段（累计超 260,000 根真实 K 线）：
1. 【1D 日线波段 · 横跨 7 年三大牛熊周期】:
   - D1_2020_2021_放水疯牛段 (2020-03 ~ 2021-12)
   - D2_2022_2023_加息大熊市与筑底段 (2022-01 ~ 2023-10, 100% 全新盲测！检验真熊市做空与防崩盘)
   - D3_2023_2026_AI结构牛与分化段 (2023-10 ~ 2026-12)
   - D_ALL_7年完整连跑 (2020-03 ~ 2026-12)
2. 【15m 短线 · 2026 春夏秋冬 4 个不重叠独立盲测段】:
   - M15_1_春季段 (2026-03 ~ 2026-05)
   - M15_2_盛夏段 (2026-07 ~ 2026-09)
   - M15_3_金秋段 (2026-09 ~ 2026-10)
   - M15_4_年末段 (2026-11 ~ 2026-12)
3. 【5m 日内超短 · 2026 全年 4 个不重叠独立盲测段】:
   - M5_1_初夏段 (2026-05 ~ 2026-06)
   - M5_2_盛夏段 (2026-08 ~ 2026-09)
   - M5_3_深秋段 (2026-10月中下旬)
   - M5_4_年末段 (2026-12月上中旬)
每个阶段独立从 $10,000 起步，单笔风险 1.5%，最多同时持 5 仓，对比同期 SPY 与 QQQ。
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longbridge.openapi import AdjustType, Period, TradeSessions
from cockpit.models import Bar
from cockpit.providers.longbridge_client import LongbridgeMarketClient
from backtest_pa_top5_refinement import CACHE_PATH as BASE_CACHE, build_ctx2
from backtest_final_top5_pa import (
    top1_micro_gap_fvg,
    top3_volman_bopb_dual,
    top4_pure_volman,
    top5_walmart_limit,
    top6_h2_l2_channel,
)
from simulate_10k_equity_report import TimedTrade, buy_hold_benchmark, simulate_portfolio_10k

MULTI_CACHE = Path(__file__).resolve().parents[2] / "data" / "pa_multiregime_cache.json"

STRAT_LIST = (
    ("① 机构缺口限价 (MicroGap)", top1_micro_gap_fvg),
    ("② 蓄力+颈线双核 (Volman+BOPB)", top3_volman_bopb_dual),
    ("③ 沃尔玛50%限价 (Walmart)", top5_walmart_limit),
    ("④ 双腿回调通道 (Brooks H2/L2)", top6_h2_l2_channel),
    ("⑤ 纯粹紧贴蓄力盒 (Pure Volman)", top4_pure_volman),
)


def _fetch_offset_with_retry(lb_holder: list[LongbridgeMarketClient], sym: str, per: Period, end_dt: dt.datetime) -> list[list[float | int]]:
    for attempt in range(4):
        try:
            ctx = lb_holder[0]._ctx
            assert ctx is not None
            cs = ctx.history_candlesticks_by_offset(
                f"{sym}.US",
                per,
                AdjustType.ForwardAdjust,
                False,
                1000,
                end_dt,
                TradeSessions.Intraday,
            )
            return sorted(
                [
                    [
                        int(c.timestamp.timestamp()),
                        float(c.open),
                        float(c.high),
                        float(c.low),
                        float(c.close),
                        float(c.volume or 0),
                    ]
                    for c in cs
                ],
                key=lambda r: r[0],
            )
        except Exception as exc:
            if attempt == 3:
                print(f"  [WARN] {sym} {per} {end_dt} 拉取失败: {exc}")
                return []
            time.sleep(1.0 + attempt)
            lb_holder[0] = LongbridgeMarketClient()
    return []


def ensure_multiregime_cache() -> dict:
    base = json.loads(BASE_CACHE.read_text(encoding="utf-8"))
    universe: dict[str, list[str]] = base["universe"]
    all_syms = [s for grp in universe.values() for s in grp]

    if MULTI_CACHE.exists():
        cached = json.loads(MULTI_CACHE.read_text(encoding="utf-8"))
        if cached.get("done"):
            return cached

    lb_holder = [LongbridgeMarketClient()]
    segments: dict[str, dict[str, list[list[float | int]]]] = {}

    # 1) 构建 2019-2026 完整合并 1D 日线
    print("正在拉取 1D 2019-2022 历史段以拼接 7 年完整牛熊日线...")
    segments["1D_FULL"] = {}
    for s in all_syms:
        old_rows = _fetch_offset_with_retry(lb_holder, s, Period.Day, dt.datetime(2023, 1, 5, 16, 0))
        new_rows = base["bars"]["1D"][s]
        merged_map = {int(r[0]): r for r in (old_rows + new_rows)}
        segments["1D_FULL"][s] = [merged_map[k] for k in sorted(merged_map)]
        time.sleep(0.03)

    # 2) 拉取 15m 额外 3 个历史段
    for seg_key, end_dt in (
        ("15m_S1_春", dt.datetime(2026, 5, 2, 16, 0)),
        ("15m_S2_夏", dt.datetime(2026, 9, 2, 16, 0)),
        ("15m_S3_秋", dt.datetime(2026, 10, 26, 16, 0)),
    ):
        print(f"正在拉取 {seg_key} (24 只标的)...")
        segments[seg_key] = {}
        for s in all_syms:
            segments[seg_key][s] = _fetch_offset_with_retry(lb_holder, s, Period.Min_15, end_dt)
            time.sleep(0.03)
    segments["15m_S4_冬"] = base["bars"]["15m"]

    # 3) 拉取 5m 额外 3 个历史段
    for seg_key, end_dt in (
        ("5m_S1_初夏", dt.datetime(2026, 6, 2, 16, 0)),
        ("5m_S2_盛夏", dt.datetime(2026, 9, 2, 16, 0)),
        ("5m_S3_深秋", dt.datetime(2026, 10, 31, 16, 0)),
    ):
        print(f"正在拉取 {seg_key} (24 只标的)...")
        segments[seg_key] = {}
        for s in all_syms:
            segments[seg_key][s] = _fetch_offset_with_retry(lb_holder, s, Period.Min_5, end_dt)
            time.sleep(0.03)
    segments["5m_S4_年末"] = base["bars"]["5m"]

    out = {"done": True, "universe": universe, "segments": segments}
    MULTI_CACHE.write_text(json.dumps(out), encoding="utf-8")
    print(f"多阶段样本外数据集缓存完毕 -> {MULTI_CACHE}")
    return out


def eval_intraday_segment(seg_title: str, tf: str, sym_rows: dict[str, list[list[float]]], sec_of: dict[str, str]) -> dict[str, dict]:
    ctxs = {}
    idx_maps = {}
    for sym, rows in sym_rows.items():
        if len(rows) < 220:
            continue
        bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
        ctxs[sym] = build_ctx2(tf, bs)
        idx_maps[sym] = {b.time: i for i, b in enumerate(bs)}

    spy_bars = ctxs["SPY"].bars
    d0, d1 = ctxs["SPY"].dates[205], ctxs["SPY"].dates[-1]
    n_days = len(set(ctxs["SPY"].dates[205:]))
    spy_eq, spy_ret, spy_dd = buy_hold_benchmark(spy_bars, 205)
    qqq_eq, qqq_ret, qqq_dd = buy_hold_benchmark(ctxs["QQQ"].bars, 205)

    print(f"\n▶ {seg_title} | 实际开单区间: {d0} ~ {d1} ({n_days}个交易日) | 基准 SPY:${spy_eq:,.0f}({spy_ret:+.1f}%/DD-{spy_dd:.1f}%) QQQ:${qqq_eq:,.0f}({qqq_ret:+.1f}%/DD-{qqq_dd:.1f}%)")
    results = {}
    for label, fn in STRAT_LIST:
        timed: list[TimedTrade] = []
        for sym, ctx in ctxs.items():
            im = idx_maps[sym]
            for r in fn(sym, sec_of[sym], ctx, set()):
                ei = im[r.entry_ts]
                xi = min(len(ctx.bars) - 1, ei + max(1, r.bars_held))
                p = max(0, ei - 1)
                s50 = ctx.sma50[p] or ctx.bars[p].close
                atr = ctx.atr14[p] or 1.0
                timed.append(TimedTrade(label, tf, sym, r.side, r.r_mult, r.entry_ts, ctx.bars[xi].time, abs(ctx.bars[p].close - s50) / atr))
        res = simulate_portfolio_10k(timed)
        results[label] = res
        print(
            f"   {label:<30s} | 期末=${res['final_eq']:8,.0f} ({res['ret_pct']:+6.1f}%) | "
            f"回撤=-{res['max_dd_pct']:4.1f}% | 笔={res['taken']:3d} | 胜={res['wr']:4.1f}% | "
            f"多:${res['long_pnl']:+6,.0f} 空:${res['short_pnl']:+6,.0f}"
        )
    return results


def eval_daily_regimes(sym_rows: dict[str, list[list[float]]], sec_of: dict[str, str]) -> None:
    ctxs = {}
    idx_maps = {}
    for sym, rows in sym_rows.items():
        if len(rows) < 250:
            continue
        bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
        ctxs[sym] = build_ctx2("1D", bs)
        idx_maps[sym] = {b.time: i for i, b in enumerate(bs)}

    spy_1d = ctxs["SPY"]
    spy_bear_dates = {
        spy_1d.dates[i]
        for i in range(60, len(spy_1d.bars))
        if spy_1d.sma50[i] is not None and spy_1d.bars[i].close < spy_1d.sma50[i]
    }

    # 先一次性在 2019-2026 全量序列上生成所有信号（保证 200SMA 连续准确无断层），再按开仓日期切入 3 个独立牛熊窗口各自从 $10,000 模拟！
    all_timed_by_strat: dict[str, list[tuple[str, TimedTrade]]] = {lb: [] for lb, _ in STRAT_LIST}
    for label, fn in STRAT_LIST:
        for sym, ctx in ctxs.items():
            im = idx_maps[sym]
            for r in fn(sym, sec_of[sym], ctx, spy_bear_dates):
                ei = im[r.entry_ts]
                xi = min(len(ctx.bars) - 1, ei + max(1, r.bars_held))
                p = max(0, ei - 1)
                s50 = ctx.sma50[p] or ctx.bars[p].close
                atr = ctx.atr14[p] or 1.0
                d_str = ctx.dates[ei]
                all_timed_by_strat[label].append(
                    (d_str, TimedTrade(label, "1D", sym, r.side, r.r_mult, r.entry_ts, ctx.bars[xi].time, abs(ctx.bars[p].close - s50) / atr))
                )

    windows = (
        ("D1_2020-2021_放水大牛市段", "2020-03-01", "2021-12-31"),
        ("D2_2022-2023_加息超级大熊市与筑底段 [全新盲测!]", "2022-01-01", "2023-10-18"),
        ("D3_2023.10-2026.12_AI结构牛与分化段", "2023-10-19", "2026-12-31"),
        ("D_ALL_2020-2026_近7年完整跨牛熊总账", "2020-03-01", "2026-12-31"),
    )

    for w_title, d_start, d_end in windows:
        spy_sub_idx = [i for i, d in enumerate(spy_1d.dates) if d_start <= d <= d_end]
        spy_sub = [spy_1d.bars[i] for i in spy_sub_idx]
        qqq_sub = [b for b, d in zip(ctxs["QQQ"].bars, ctxs["QQQ"].dates) if d_start <= d <= d_end]
        spy_eq, spy_ret, spy_dd = buy_hold_benchmark(spy_sub, 0)
        qqq_eq, qqq_ret, qqq_dd = buy_hold_benchmark(qqq_sub, 0)

        print(f"\n▶ {w_title} ({d_start} ~ {d_end}, {len(spy_sub)}交易日) | 基准 SPY:${spy_eq:,.0f}({spy_ret:+.1f}%/DD-{spy_dd:.1f}%) QQQ:${qqq_eq:,.0f}({qqq_ret:+.1f}%/DD-{qqq_dd:.1f}%)")
        for label, _ in STRAT_LIST:
            sub_tr = [tr for d_str, tr in all_timed_by_strat[label] if d_start <= d_str <= d_end]
            res = simulate_portfolio_10k(sub_tr)
            print(
                f"   {label:<30s} | 期末=${res['final_eq']:8,.0f} ({res['ret_pct']:+6.1f}%) | "
                f"回撤=-{res['max_dd_pct']:4.1f}% | 笔={res['taken']:3d} | 胜={res['wr']:4.1f}% | "
                f"多:${res['long_pnl']:+6,.0f} 空:${res['short_pnl']:+6,.0f}"
            )


def main() -> None:
    cache = ensure_multiregime_cache()
    sec_of = {sym: sec for sec, syms in cache["universe"].items() for sym in syms}
    segs = cache["segments"]

    print("\n" + "=" * 120)
    print("   第一部分：【1D 日线波段】横跨近 7 年 (2020-2026) 三大牛熊独立阶段 × $10,000 真实账户盲测")
    print("=" * 120)
    eval_daily_regimes(segs["1D_FULL"], sec_of)

    print("\n" + "=" * 120)
    print("   第二部分：【15m 短线】2026 春 / 夏 / 秋 / 冬 4 个不重叠独立阶段 × $10,000 真实账户盲测")
    print("=" * 120)
    for k in ("15m_S1_春", "15m_S2_夏", "15m_S3_秋", "15m_S4_冬"):
        eval_intraday_segment(k, "15m", segs[k], sec_of)

    print("\n" + "=" * 120)
    print("   第三部分：【5m 日内超短】2026 初夏 / 盛夏 / 深秋 / 年末 4 个不重叠独立阶段 × $10,000 真实账户盲测")
    print("=" * 120)
    for k in ("5m_S1_初夏", "5m_S2_盛夏", "5m_S3_深秋", "5m_S4_年末"):
        eval_intraday_segment(k, "5m", segs[k], sec_of)


if __name__ == "__main__":
    main()

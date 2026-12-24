"""补充 1H (1小时线) 横跨 2024.08 ~ 2026.12 (约 2.4 年) 的 4 个不重叠独立历史阶段 × $10,000 真实账户盲测！
同时回答一个核心实战问题：
- 模式 A：【1H 日内强平版】(当天收盘平仓不隔夜 —— 原有设置，一天仅7根K线容易截断趋势)
- 模式 B：【1H 跨日小波段版】(允许持仓跨夜吃几天的波段趋势 —— 1H 在华尔街原本的标准小波段用法)
24 只跨行业美股 × 4 大历史阶段 = 96,000 根 1H 真实 K 线，零参数调优盲测。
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
from backtest_pa_top5_refinement import CACHE_PATH as BASE_CACHE, BarCtx2, build_ctx2
from backtest_pa_multiregime_walkforward import STRAT_LIST, _fetch_offset_with_retry
from simulate_10k_equity_report import TimedTrade, buy_hold_benchmark, simulate_portfolio_10k

H1_CACHE = Path(__file__).resolve().parents[2] / "data" / "pa_1h_multiregime_cache.json"


def ensure_1h_cache() -> dict:
    base = json.loads(BASE_CACHE.read_text(encoding="utf-8"))
    universe: dict[str, list[str]] = base["universe"]
    all_syms = [s for grp in universe.values() for s in grp]

    if H1_CACHE.exists():
        c = json.loads(H1_CACHE.read_text(encoding="utf-8"))
        if c.get("done"):
            return c

    lb_holder = [LongbridgeMarketClient()]
    segs: dict[str, dict[str, list[list[float | int]]]] = {}

    # 现有 1H 是 2026-05-27 ~ 2026-12-18
    # 往前连续拉 3 个不重叠的 1000 根阶段 (每段约 7 个月):
    for key, end_dt in (
        ("1H_P1_2024秋冬_2025初", dt.datetime(2025, 4, 15, 16, 0)),
        ("1H_P2_2025春夏秋", dt.datetime(2025, 11, 5, 16, 0)),
        ("1H_P3_2025冬_2026春", dt.datetime(2026, 5, 27, 16, 0)),
    ):
        print(f"正在拉取 {key} (24 只标的)...")
        segs[key] = {}
        for s in all_syms:
            segs[key][s] = _fetch_offset_with_retry(lb_holder, s, Period.Min_60, end_dt)
            time.sleep(0.03)
    segs["1H_P4_2026夏秋冬"] = base["bars"]["1H"]

    out = {"done": True, "universe": universe, "segments": segs}
    H1_CACHE.write_text(json.dumps(out), encoding="utf-8")
    print(f"1H 4阶段数据集缓存完成 -> {H1_CACHE}")
    return out


def eval_1h_mode(segs: dict[str, dict[str, list[list[float]]]], sec_of: dict[str, str], *, swing_overnight: bool) -> None:
    mode_name = "【模式 B：1H 跨夜小波段模式 (允许持仓过夜吃完整波段)】" if swing_overnight else "【模式 A：1H 日内不过夜模式 (每日收盘强平)】"
    print("\n" + "=" * 122)
    print(f"   {mode_name}")
    print("=" * 122)

    seg_keys = ("1H_P1_2024秋冬_2025初", "1H_P2_2025春夏秋", "1H_P3_2025冬_2026春", "1H_P4_2026夏秋冬")
    combined_trades: dict[str, list[TimedTrade]] = {lb: [] for lb, _ in STRAT_LIST}

    for k in seg_keys:
        ctxs: dict[str, BarCtx2] = {}
        idx_maps: dict[str, dict[int, int]] = {}
        for sym, rows in segs[k].items():
            if len(rows) < 220:
                continue
            bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
            c = build_ctx2("1H", bs)
            if swing_overnight:
                # 切换为波段生命周期（不按日内强平，使用与 1D 一致的跨日波段风控 + SPY 1H 50SMA 空头共振）
                c.is_intraday = False
            ctxs[sym] = c
            idx_maps[sym] = {b.time: i for i, b in enumerate(bs)}

        spy_c = ctxs["SPY"]
        spy_bear_dates = {
            spy_c.dates[i]
            for i in range(60, len(spy_c.bars))
            if spy_c.sma50[i] is not None and spy_c.bars[i].close < spy_c.sma50[i]
        }
        d0, d1 = spy_c.dates[205], spy_c.dates[-1]
        n_days = len(set(spy_c.dates[205:]))
        spy_eq, spy_ret, spy_dd = buy_hold_benchmark(spy_c.bars, 205)
        qqq_eq, qqq_ret, qqq_dd = buy_hold_benchmark(ctxs["QQQ"].bars, 205)

        print(f"\n▶ {k} | 开单区间: {d0} ~ {d1} ({n_days}交易日) | 基准 SPY:${spy_eq:,.0f}({spy_ret:+.1f}%/DD-{spy_dd:.1f}%) QQQ:${qqq_eq:,.0f}({qqq_ret:+.1f}%/DD-{qqq_dd:.1f}%)")
        for label, fn in STRAT_LIST:
            timed: list[TimedTrade] = []
            for sym, ctx in ctxs.items():
                im = idx_maps[sym]
                for r in fn(sym, sec_of[sym], ctx, spy_bear_dates):
                    ei = im[r.entry_ts]
                    xi = min(len(ctx.bars) - 1, ei + max(1, r.bars_held))
                    p = max(0, ei - 1)
                    s50 = ctx.sma50[p] or ctx.bars[p].close
                    atr = ctx.atr14[p] or 1.0
                    tr = TimedTrade(label, "1H", sym, r.side, r.r_mult, r.entry_ts, ctx.bars[xi].time, abs(ctx.bars[p].close - s50) / atr)
                    timed.append(tr)
                    combined_trades[label].append(tr)
            res = simulate_portfolio_10k(timed)
            print(
                f"   {label:<30s} | 期末=${res['final_eq']:8,.0f} ({res['ret_pct']:+6.1f}%) | "
                f"回撤=-{res['max_dd_pct']:4.1f}% | 笔={res['taken']:3d} | 胜={res['wr']:4.1f}% | "
                f"多:${res['long_pnl']:+6,.0f} 空:${res['short_pnl']:+6,.0f}"
            )

    print(f"\n★ {mode_name} —— 4 大阶段合并总账 (约 2 年跨度):")
    for label, _ in STRAT_LIST:
        uniq = {(t.symbol, t.entry_ts): t for t in combined_trades[label]}
        res = simulate_portfolio_10k(list(uniq.values()))
        res_half = simulate_portfolio_10k(list(uniq.values()), risk_pct=0.0075)
        print(
            f"   {label:<30s} | [1.5%风险] 期末=${res['final_eq']:8,.0f} ({res['ret_pct']:+6.1f}% / DD-{res['max_dd_pct']:4.1f}%) | "
            f"[0.75%稳健] 期末=${res_half['final_eq']:8,.0f} ({res_half['ret_pct']:+6.1f}% / DD-{res_half['max_dd_pct']:4.1f}%) | "
            f"笔={res['taken']:3d} | 胜={res['wr']:4.1f}%"
        )


def main() -> None:
    cache = ensure_1h_cache()
    sec_of = {sym: sec for sec, syms in cache["universe"].items() for sym in syms}
    segs = cache["segments"]
    eval_1h_mode(segs, sec_of, swing_overnight=False)
    eval_1h_mode(segs, sec_of, swing_overnight=True)


if __name__ == "__main__":
    main()

"""30m (30分钟线) 横跨 2025.08 ~ 2026.12 (约 1.3 年) 4 个不重叠独立历史阶段 × $10,000 真实账户盲测！
对比：
- 模式 A：【30m 日内不过夜模式】(每日 15:30 最后一根 K 线收盘平仓，免疫隔夜跳空)
- 模式 B：【30m 跨夜小波段模式】(允许持仓过夜)
数据集：24 只跨行业美股 × 4 大历史阶段 = 96,000 根真实 30m K 线，策略参数 100% 冻结零调参。
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longbridge.openapi import Period
from cockpit.models import Bar
from cockpit.providers.longbridge_client import LongbridgeMarketClient
from backtest_pa_top5_refinement import CACHE_PATH as BASE_CACHE, BarCtx2, build_ctx2
from backtest_pa_multiregime_walkforward import STRAT_LIST, _fetch_offset_with_retry
from simulate_10k_equity_report import TimedTrade, buy_hold_benchmark, simulate_portfolio_10k

M30_CACHE = Path(__file__).resolve().parents[2] / "data" / "pa_30m_multiregime_cache.json"


def ensure_30m_cache() -> dict:
    base = json.loads(BASE_CACHE.read_text(encoding="utf-8"))
    universe: dict[str, list[str]] = base["universe"]
    all_syms = [s for grp in universe.values() for s in grp]

    if M30_CACHE.exists():
        c = json.loads(M30_CACHE.read_text(encoding="utf-8"))
        if c.get("done"):
            return c

    lb_holder = [LongbridgeMarketClient()]
    segs: dict[str, dict[str, list[list[float | int]]]] = {}

    # 每 1000 根 30m K 线 ≈ 77 个交易日 (约 3.7 个月)，4 段覆盖约 15 个月
    for key, end_dt in (
        ("30m_P1_2025秋冬", dt.datetime(2026, 1, 15, 16, 0)),
        ("30m_P2_2026冬春", dt.datetime(2026, 5, 8, 16, 0)),
        ("30m_P3_2026春夏", dt.datetime(2026, 8, 28, 16, 0)),
        ("30m_P4_2026秋冬", dt.datetime(2026, 12, 20, 16, 0)),
    ):
        print(f"正在拉取 {key} (24 只标的)...")
        segs[key] = {}
        for s in all_syms:
            segs[key][s] = _fetch_offset_with_retry(lb_holder, s, Period.Min_30, end_dt)
            time.sleep(0.03)

    out = {"done": True, "universe": universe, "segments": segs}
    M30_CACHE.write_text(json.dumps(out), encoding="utf-8")
    print(f"30m 4阶段数据集缓存完成 -> {M30_CACHE}")
    return out


def eval_30m_mode(segs: dict[str, dict[str, list[list[float]]]], sec_of: dict[str, str], *, swing_overnight: bool) -> None:
    mode_name = "【模式 B：30m 跨夜小波段模式 (允许过夜)】" if swing_overnight else "【模式 A：30m 日内不过夜模式 (每日 15:30 收盘平仓)】"
    print("\n" + "=" * 122)
    print(f"   {mode_name}")
    print("=" * 122)

    seg_keys = ("30m_P1_2025秋冬", "30m_P2_2026冬春", "30m_P3_2026春夏", "30m_P4_2026秋冬")
    combined_trades: dict[str, list[TimedTrade]] = {lb: [] for lb, _ in STRAT_LIST}

    for k in seg_keys:
        ctxs: dict[str, BarCtx2] = {}
        idx_maps: dict[str, dict[int, int]] = {}
        for sym, rows in segs[k].items():
            if len(rows) < 220:
                continue
            bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
            c = build_ctx2("30m", bs)
            if swing_overnight:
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
                    tr = TimedTrade(label, "30m", sym, r.side, r.r_mult, r.entry_ts, ctx.bars[xi].time, abs(ctx.bars[p].close - s50) / atr)
                    timed.append(tr)
                    combined_trades[label].append(tr)
            res = simulate_portfolio_10k(timed)
            print(
                f"   {label:<30s} | 期末=${res['final_eq']:8,.0f} ({res['ret_pct']:+6.1f}%) | "
                f"回撤=-{res['max_dd_pct']:4.1f}% | 笔={res['taken']:3d} | 胜={res['wr']:4.1f}% | "
                f"多:${res['long_pnl']:+6,.0f} 空:${res['short_pnl']:+6,.0f}"
            )

    print(f"\n★ {mode_name} —— 4 大阶段合并总账 (约 1.1 年实际交易期):")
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
    cache = ensure_30m_cache()
    sec_of = {sym: sec for sec, syms in cache["universe"].items() for sym in syms}
    segs = cache["segments"]
    eval_30m_mode(segs, sec_of, swing_overnight=False)
    eval_30m_mode(segs, sec_of, swing_overnight=True)


if __name__ == "__main__":
    main()

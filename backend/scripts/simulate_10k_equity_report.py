"""将 5 大最优纯价格行为策略的回测结果转化为直观易懂的 $10,000 真实账户资金报告：
- 严格按真实时间轴 (entry_ts -> exit_ts) 模拟 $10,000 账户撮合
- 仓位风控规则：
  1) 每次开仓拿当前账户净值的 1.5% 作为最大止损预算 (1R = 1.5% 净值，起步 $10,000 时单笔止损亏 $150)
  2) 严格限制同一时刻最多同时持有 max_concurrent=5 笔仓位（超出时自动放弃后续扎堆信号，杜绝脱离现实的无限并发加杠杆！）
- 输出：最终账户金额 ($)、净利润 ($)、总收益率 (%)、年化收益率 (%)、最大资金回撤 (% 及 $)、成交笔数（及因满仓放弃笔数）、多单盈亏 ($)、空单盈亏 ($)、胜率、平均每笔赚/亏金额 ($)，并对比同期死拿 $10,000 SPY 与 QQQ。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from backtest_pa_top5_refinement import CACHE_PATH, BarCtx2, build_ctx2
from backtest_final_top5_pa import (
    top1_micro_gap_fvg,
    top2_bopb_retest,
    top3_volman_bopb_dual,
    top4_pure_volman,
    top5_walmart_limit,
    top6_h2_l2_channel,
)


@dataclass
class TimedTrade:
    strategy: str
    tf: str
    symbol: str
    side: str
    r_mult: float
    entry_ts: int
    exit_ts: int
    prior_strength: float = 0.0


def simulate_portfolio_10k(
    trades: list[TimedTrade],
    *,
    init_capital: float = 10_000.0,
    risk_pct: float = 0.015,  # 每笔止损最多亏账户的 1.5% ($150 起步)
    max_concurrent: int = 5,  # 同一时刻最多同时拿 5 只票
) -> dict[str, float | int]:
    # 同时间戳出现多个信号时，按开仓前一根已知趋势强度优先（消除按字母A-Z买股票的偏差，零未来函数）
    ordered = sorted(trades, key=lambda x: (x.entry_ts, -x.prior_strength, x.symbol))
    equity = init_capital
    peak = init_capital
    max_dd_pct = 0.0
    max_dd_usd = 0.0

    # 活跃持仓列表: [(exit_ts, pnl_usd_when_closed, side, r_mult)]
    active: list[tuple[int, float, str, float]] = []
    taken = 0
    skipped = 0
    wins_usd: list[float] = []
    losses_usd: list[float] = []
    long_pnl = 0.0
    short_pnl = 0.0
    long_cnt = 0
    short_cnt = 0

    def settle_until(ts: int) -> None:
        nonlocal equity, peak, max_dd_pct, max_dd_usd, active, long_pnl, short_pnl
        active.sort(key=lambda x: x[0])
        still_open = []
        for ex_ts, pnl_u, sd, rm in active:
            if ex_ts <= ts:
                equity += pnl_u
                if sd == "LONG":
                    long_pnl += pnl_u
                else:
                    short_pnl += pnl_u
                if pnl_u > 0:
                    wins_usd.append(pnl_u)
                else:
                    losses_usd.append(pnl_u)
                if equity > peak:
                    peak = equity
                dd_u = peak - equity
                dd_p = (dd_u / peak) * 100.0 if peak > 0 else 0.0
                if dd_p > max_dd_pct:
                    max_dd_pct = dd_p
                if dd_u > max_dd_usd:
                    max_dd_usd = dd_u
            else:
                still_open.append((ex_ts, pnl_u, sd, rm))
        active = still_open

    for tr in ordered:
        settle_until(tr.entry_ts)
        if len(active) >= max_concurrent:
            skipped += 1
            continue
        # 以开仓时刻已结算净值计算 1R 美元风险额（保守防透支：用当前 equity * risk_pct）
        risk_usd = equity * risk_pct
        pnl_usd = risk_usd * tr.r_mult
        active.append((tr.exit_ts, pnl_usd, tr.side, tr.r_mult))
        taken += 1
        if tr.side == "LONG":
            long_cnt += 1
        else:
            short_cnt += 1

    settle_until(10**18)

    wr = (len(wins_usd) / taken * 100.0) if taken else 0.0
    avg_win = (sum(wins_usd) / len(wins_usd)) if wins_usd else 0.0
    avg_loss = (sum(losses_usd) / len(losses_usd)) if losses_usd else 0.0
    return {
        "final_eq": round(equity, 2),
        "net_profit": round(equity - init_capital, 2),
        "ret_pct": round((equity / init_capital - 1.0) * 100.0, 1),
        "max_dd_pct": round(max_dd_pct, 1),
        "max_dd_usd": round(max_dd_usd, 0),
        "taken": taken,
        "skipped": skipped,
        "wr": round(wr, 1),
        "avg_win": round(avg_win, 0),
        "avg_loss": round(avg_loss, 0),
        "long_cnt": long_cnt,
        "long_pnl": round(long_pnl, 0),
        "short_cnt": short_cnt,
        "short_pnl": round(short_pnl, 0),
    }


def buy_hold_benchmark(bars: list[Bar], start_idx: int = 205, init_capital: float = 10_000.0) -> tuple[float, float, float]:
    sub = bars[start_idx:]
    p0 = sub[0].close
    peak = init_capital
    mdd_pct = 0.0
    for b in sub:
        eq = init_capital * (b.close / p0)
        if eq > peak:
            peak = eq
        low_eq = init_capital * (b.low / p0)
        dd = (peak - low_eq) / peak * 100.0
        if dd > mdd_pct:
            mdd_pct = dd
    final_eq = init_capital * (sub[-1].close / p0)
    return round(final_eq, 0), round((final_eq / init_capital - 1) * 100, 1), round(mdd_pct, 1)


def main() -> None:
    raw = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    universe: dict[str, list[str]] = raw["universe"]
    bars_map: dict[str, dict[str, list[list[float]]]] = raw["bars"]
    sec_of = {sym: sec for sec, syms in universe.items() for sym in syms}

    ctxs: dict[tuple[str, str], BarCtx2] = {}
    ts_to_idx: dict[tuple[str, str], dict[int, int]] = {}
    for tf in ("5m", "15m", "1H", "1D"):
        for sym, rows in bars_map[tf].items():
            bs = [Bar(time=int(r[0]), open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows]
            ctxs[(tf, sym)] = build_ctx2(tf, bs)
            ts_to_idx[(tf, sym)] = {b.time: idx for idx, b in enumerate(bs)}

    spy_1d = ctxs[("1D", "SPY")]
    spy_bear_dates = {
        spy_1d.dates[i]
        for i in range(60, len(spy_1d.bars))
        if spy_1d.sma50[i] is not None and spy_1d.bars[i].close < spy_1d.sma50[i]
    }

    # 基准对比
    for tf, span_desc in (
        ("1D", "3.2年日线波段 (2023-10-19 ~ 2026-12-18, 共795个交易日)"),
        ("15m", "1.5个月15分短线 (2026-11-04 ~ 2026-12-18, 共32个交易日)"),
        ("5m", "半个月5分超短 (2026-12-04 ~ 2026-12-18, 共11个交易日)"),
    ):
        spy_eq, spy_ret, spy_dd = buy_hold_benchmark(ctxs[(tf, "SPY")].bars)
        qqq_eq, qqq_ret, qqq_dd = buy_hold_benchmark(ctxs[(tf, "QQQ")].bars)
        print("=" * 125)
        print(f"📊 【{tf} 独立 $10,000 真实账户模拟】 时间跨度: {span_desc}")
        print(f"   同期死拿 $10,000 基准 -> SPY: ${spy_eq:,.0f} ({spy_ret:+.1f}%, 最大回撤 -{spy_dd:.1f}%) | QQQ: ${qqq_eq:,.0f} ({qqq_ret:+.1f}%, 最大回撤 -{qqq_dd:.1f}%)")
        print("   (规则: 初始 $10,000，每单止损风险 = 1.5% 净值，最多同时持仓 5 只，不借高倍杠杆，已扣滑点)")
        print("-" * 125)

        for label, fn in (
            ("① 机构缺口限价接力 (MicroGap)", top1_micro_gap_fvg),
            ("② 蓄力起爆+颈线回踩双核 (Volman+BOPB)", top3_volman_bopb_dual),
            ("③ 沃尔玛50%脉冲限价单 (Walmart)", top5_walmart_limit),
            ("④ 正统双腿回调通道术 (Brooks H2/L2)", top6_h2_l2_channel),
            ("⑤ 纯粹紧贴蓄力盒突破 (Pure Volman)", top4_pure_volman),
        ):
            timed: list[TimedTrade] = []
            for sym in sec_of:
                ctx = ctxs[(tf, sym)]
                idx_map = ts_to_idx[(tf, sym)]
                recs = fn(sym, sec_of[sym], ctx, spy_bear_dates)
                for r in recs:
                    ei = idx_map[r.entry_ts]
                    xi = min(len(ctx.bars) - 1, ei + max(1, r.bars_held))
                    p = max(0, ei - 1)
                    s50 = ctx.sma50[p] or ctx.bars[p].close
                    atr = ctx.atr14[p] or 1.0
                    strength = abs(ctx.bars[p].close - s50) / atr
                    timed.append(TimedTrade(label, tf, sym, r.side, r.r_mult, r.entry_ts, ctx.bars[xi].time, strength))

            res = simulate_portfolio_10k(timed, init_capital=10_000.0, risk_pct=0.015, max_concurrent=5)
            print(
                f"  {label:<35s} | 期末=${res['final_eq']:9,.0f} ({res['ret_pct']:+6.1f}%) | "
                f"最大回撤=-{res['max_dd_pct']:4.1f}% (-${res['max_dd_usd']:,.0f}) | "
                f"成交={res['taken']:3d}笔(满仓略过{res['skipped']:2d}) | 胜率={res['wr']:4.1f}% | "
                f"均赢=+${res['avg_win']:,.0f}/均亏=${res['avg_loss']:,.0f} | "
                f"多:{res['long_cnt']}笔(${res['long_pnl']:+,.0f}) 空:{res['short_cnt']}笔(${res['short_pnl']:+,.0f})"
            )
        print()


if __name__ == "__main__":
    main()

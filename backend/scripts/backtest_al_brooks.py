"""原版 Al Brooks (Always In + 避铁丝网 + H1/H2 Stop Order) 真实 IBKR 缓存回测对比脚本。"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cockpit.models import Bar
from cockpit.strategies.al_brooks import AlBrooksTrade, backtest_al_brooks_intraday

NY_TZ = ZoneInfo("America/New_York")


def load_rth(db_path: Path, symbol: str, timeframe: str) -> list[Bar]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT ts, open, high, low, close, volume FROM bars_cache WHERE symbol=? AND timeframe=? ORDER BY ts ASC",
            (symbol.upper(), timeframe),
        ).fetchall()
    out: list[Bar] = []
    for ts, o, h, l, c, v in rows:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(NY_TZ)
        hm = dt.hour * 60 + dt.minute
        if 9 * 60 + 30 <= hm < 16 * 60:
            out.append(Bar(time=ts, open=o, high=h, low=l, close=c, volume=v))
    return out


def report(label: str, trades: list[AlBrooksTrade]) -> None:
    n = len(trades)
    if n == 0:
        print(f"[{label}] 无成交样本")
        return
    wins = [t.r_multiple for t in trades if t.r_multiple > 0]
    losses = [t.r_multiple for t in trades if t.r_multiple <= 0]
    wr = len(wins) / n * 100.0
    aw = sum(wins) / len(wins) if wins else 0.0
    al = abs(sum(losses) / len(losses)) if losses else 0.0
    pf = aw / al if al > 0 else math.inf
    tot = sum(t.r_multiple for t in trades)
    exp = tot / n

    max_l = cur_l = 0
    for t in trades:
        if t.r_multiple <= 0:
            cur_l += 1
            max_l = max(max_l, cur_l)
        else:
            cur_l = 0

    print(
        f"[{label}] 笔数={n:3d} | 胜率={wr:5.1f}% | 盈亏比={pf:4.2f} | "
        f"单笔期望={exp:+.3f}R | 累计={tot:+6.2f}R | 最大连亏={max_l}"
    )


def main() -> None:
    db = Path(__file__).resolve().parents[2] / "data" / "bars_cache.sqlite3"
    symbols = ("QQQ", "SPY", "NVDA", "TSLA", "AAPL", "MSFT", "META", "AMZN", "GOOG", "TSM")

    print("=== 原版 Al Brooks (AIL/AIS + 避铁丝网 + H1/H2 Stop Order) 5m 真实 IBKR 缓存回测 ===\n")

    for mode_label, exit_mode, premise in (
        ("方案A: 固定 2R 全平", "fixed_2r", False),
        ("方案A+: 固定 2R + PremiseCheck失效提前防", "fixed_2r", True),
        ("方案B: +2R减半推保本 + 余仓20EMA跟踪", "split_2r_ema20", False),
        ("方案B+: +2R减半 + 20EMA跟踪 + PremiseCheck", "split_2r_ema20", True),
    ):
        all_t: list[AlBrooksTrade] = []
        qqq_t: list[AlBrooksTrade] = []
        for sym in symbols:
            bars = load_rth(db, sym, "5m")
            ts = backtest_al_brooks_intraday(sym, bars, exit_mode=exit_mode, use_premise_check=premise)
            all_t.extend(ts)
            if sym == "QQQ":
                qqq_t = ts
        report(f"10股汇总 | {mode_label}", all_t)
        if mode_label == "方案B+: +2R减半 + 20EMA跟踪 + PremiseCheck":
            print("\n  --- 按形态拆解 (10股 5m, 方案B+) ---")
            report("  仅首次回调 (H1/L1)", [t for t in all_t if t.setup in ("H1", "L1")])
            report("  仅二次入场 (H2/L2)", [t for t in all_t if t.setup in ("H2", "L2")])
            print("\n  --- 按时段拆解 (10股 5m, 方案B+) ---")
            for bk in ("早盘(09:45-10:30)", "午盘(10:30-13:30)", "尾盘(13:30-15:15)"):
                report(f"  {bk}", [t for t in all_t if t.session_bucket == bk])
            print("\n  --- 单标的 QQQ (5m, 方案B+) ---")
            report("  QQQ 5m", qqq_t)


if __name__ == "__main__":
    main()

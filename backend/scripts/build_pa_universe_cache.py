"""拉取并缓存 24 只跨行业代表性美股 × 4 周期 (5m / 15m / 1H / 1D) × 1000 根常规盘真实 K 线 (共 96,000 根)。
标的覆盖 6 大板块（宽基指数、Mag7、高弹性成长/加密、金融工业含弱势股 BA、医药消费含震荡股 UNH、能源传媒），
既检验牛股做多，也检验熊股/震荡股做空与风控。
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from longbridge.openapi import AdjustType, Period, TradeSessions
from cockpit.providers.longbridge_client import LongbridgeMarketClient

UNIVERSE_24: dict[str, tuple[str, ...]] = {
    "ETF_宽基": ("SPY", "QQQ", "IWM", "DIA"),
    "Mag7_科技": ("AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA"),
    "高弹成长": ("AMD", "AVGO", "MU", "PLTR", "COIN"),
    "金融工业": ("JPM", "CAT", "BA"),
    "医药消费": ("LLY", "UNH", "COST"),
    "能源传媒": ("XOM", "NFLX"),
}

ALL_SYMBOLS: tuple[str, ...] = tuple(s for grp in UNIVERSE_24.values() for s in grp)

TFS = (
    ("5m", Period.Min_5),
    ("15m", Period.Min_15),
    ("1H", Period.Min_60),
    ("1D", Period.Day),
)

CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / "pa_universe_24_cache.json"


def main() -> None:
    lb = LongbridgeMarketClient()
    if lb._ctx is None:
        raise RuntimeError(f"Longbridge 未就绪: {getattr(lb, 'last_error', 'no ctx')}")

    data: dict[str, dict[str, list[list[float | int]]]] = {tf: {} for tf, _ in TFS}
    total_bars = 0
    t0 = time.time()

    for tf_name, period in TFS:
        for sym in ALL_SYMBOLS:
            cs = lb._ctx.candlesticks(
                f"{sym}.US",
                period,
                1000,
                AdjustType.ForwardAdjust,
                TradeSessions.Intraday,
            )
            rows = sorted(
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
            data[tf_name][sym] = rows
            total_bars += len(rows)
            time.sleep(0.03)
        print(f"[{tf_name}] 已完成 {len(ALL_SYMBOLS)} 只标的拉取")

    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps({"universe": UNIVERSE_24, "bars": data}), encoding="utf-8")
    elapsed = time.time() - t0
    print(f"全部完成！共 {len(ALL_SYMBOLS)} 只标的, {total_bars:,} 根 K 线 -> {CACHE_PATH} ({elapsed:.1f}s)")


if __name__ == "__main__":
    main()

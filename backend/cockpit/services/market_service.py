"""K 线数据服务、本地 SQLite 缓存与基础均线/VWAP 计算。"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

from ..ib.client import IBReadOnlyClient
from ..models import Bar, BarsResponse, IndicatorPoint, KeyLevel
from ..providers.longbridge_client import LongbridgeMarketClient

NY_TZ = ZoneInfo("America/New_York")


TIMEFRAME_SPEC: dict[str, tuple[str, str, int]] = {
    # timeframe -> (duration, bar_size, seconds_per_bar)
    "1m": ("2 D", "1 min", 60),
    "5m": ("5 D", "5 mins", 300),
    "15m": ("10 D", "15 mins", 900),
    "1H": ("3 M", "1 hour", 3600),
    "1D": ("1 Y", "1 day", 86400),
}

DEMO_BASE_PRICES: dict[str, float] = {
    "QQQ": 524.5,
    "SPY": 606.2,
    "NVDA": 142.8,
    "TSLA": 418.4,
    "AAPL": 248.6,
    "MSFT": 446.2,
    "META": 622.0,
    "AMZN": 229.5,
    "GOOG": 196.4,
    "AVGO": 236.8,
    "TSM": 204.3,
    "AMD": 134.5,
    "MRNA": 44.8,
    "SQQQ": 29.4,
}


def compute_ema(bars: list[Bar], period: int) -> list[IndicatorPoint]:
    if len(bars) < period:
        return []
    k = 2.0 / (period + 1)
    ema = sum(b.close for b in bars[:period]) / period
    out = [IndicatorPoint(time=bars[period - 1].time, value=round(ema, 4))]
    for b in bars[period:]:
        ema = b.close * k + ema * (1.0 - k)
        out.append(IndicatorPoint(time=b.time, value=round(ema, 4)))
    return out


def compute_sma(bars: list[Bar], period: int) -> list[IndicatorPoint]:
    if len(bars) < period:
        return []
    out: list[IndicatorPoint] = []
    window_sum = sum(b.close for b in bars[:period])
    out.append(IndicatorPoint(time=bars[period - 1].time, value=round(window_sum / period, 4)))
    for i in range(period, len(bars)):
        window_sum += bars[i].close - bars[i - period].close
        out.append(IndicatorPoint(time=bars[i].time, value=round(window_sum / period, 4)))
    return out


def compute_atr(bars: list[Bar], period: int = 14) -> float | None:
    if len(bars) < 2:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        b = bars[i]
        prev_c = bars[i - 1].close
        tr = max(b.high - b.low, abs(b.high - prev_c), abs(b.low - prev_c))
        trs.append(tr)
    window = trs[-period:]
    return round(sum(window) / len(window), 4) if window else None


def compute_intraday_vwap(bars: list[Bar]) -> list[IndicatorPoint]:
    """按美东时间 (America/New_York) 交易日重置的日内 VWAP，并标记 session 供前端断线渲染。"""
    if not bars:
        return []
    out: list[IndicatorPoint] = []
    cur_session = ""
    cum_pv = 0.0
    cum_v = 0.0
    for b in bars:
        dt_ny = datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ)
        session = dt_ny.strftime("%Y-%m-%d")
        if session != cur_session:
            cur_session = session
            cum_pv = 0.0
            cum_v = 0.0
        tp = (b.high + b.low + b.close) / 3.0
        vol = b.volume if b.volume > 0 else 1.0
        cum_pv += tp * vol
        cum_v += vol
        out.append(IndicatorPoint(time=b.time, value=round(cum_pv / cum_v, 4), session=session))
    return out


class MarketService:
    def __init__(
        self,
        ib: IBReadOnlyClient,
        data_dir: Path,
        longbridge: LongbridgeMarketClient | None = None,
    ) -> None:
        self._ib = ib
        self._longbridge = longbridge
        self._db_path = data_dir / "bars_cache.sqlite3"
        self._spy_bear_cache: tuple[float, set[str], bool] | None = None
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bars_cache (
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    ts INTEGER NOT NULL,
                    open REAL NOT NULL,
                    high REAL NOT NULL,
                    low REAL NOT NULL,
                    close REAL NOT NULL,
                    volume REAL NOT NULL,
                    PRIMARY KEY (symbol, timeframe, ts)
                )
                """
            )
            conn.commit()

    def _save_bars(self, symbol: str, timeframe: str, bars: list[Bar]) -> None:
        if not bars:
            return
        with sqlite3.connect(self._db_path) as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO bars_cache
                (symbol, timeframe, ts, open, high, low, close, volume)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (symbol.upper(), timeframe, b.time, b.open, b.high, b.low, b.close, b.volume)
                    for b in bars
                ],
            )
            conn.commit()

    def _load_cached_bars(self, symbol: str, timeframe: str, limit: int = 350) -> list[Bar]:
        with sqlite3.connect(self._db_path) as conn:
            rows = conn.execute(
                """
                SELECT ts, open, high, low, close, volume
                FROM bars_cache
                WHERE symbol = ? AND timeframe = ?
                ORDER BY ts DESC
                LIMIT ?
                """,
                (symbol.upper(), timeframe, limit),
            ).fetchall()
        rows.reverse()
        return [
            Bar(time=r[0], open=r[1], high=r[2], low=r[3], close=r[4], volume=r[5]) for r in rows
        ]

    def _fetch_raw_bars(self, sym: str, tf: str) -> tuple[list[Bar], str]:
        duration, bar_size, _ = TIMEFRAME_SPEC[tf]
        source = "demo"
        bars: list[Bar] = []

        # 优先级路由：
        # - 1D 日线优先长桥（全市场、速度快、周末可用）
        # - 分钟线在 TWS 已连接时优先 IBKR（避免长桥免费账户 15 分钟延迟）
        prefer_ib = self._ib.is_connected and tf in ("1m", "5m", "15m")

        if prefer_ib:
            try:
                bars = self._ib.get_historical_bars(sym, duration=duration, bar_size=bar_size, use_rth=0)
                if bars:
                    self._save_bars(sym, tf, bars)
                    source = "ibkr"
            except Exception:
                bars = []

        if not bars and self._longbridge is not None and self._longbridge.is_ready:
            try:
                bars = self._longbridge.get_historical_bars(sym, tf)
                if bars:
                    self._save_bars(sym, tf, bars)
                    source = "longbridge"
            except Exception:
                bars = []

        if not bars and self._ib.is_connected:
            try:
                use_rth = 1 if tf == "1D" else 0
                bars = self._ib.get_historical_bars(sym, duration=duration, bar_size=bar_size, use_rth=use_rth)
                if bars:
                    self._save_bars(sym, tf, bars)
                    source = "ibkr"
            except Exception:
                bars = self._load_cached_bars(sym, tf)
                if bars:
                    source = "cache"
        elif not bars:
            bars = self._load_cached_bars(sym, tf)
            if bars:
                source = "cache"

        if not bars:
            bars = self._generate_demo_bars(sym, tf)
            source = "demo"
        return bars, source

    def get_bars(
        self,
        symbol: str,
        timeframe: str = "5m",
        swing_strategy: str = "combo_a",
    ) -> BarsResponse:
        sym = symbol.upper().strip()
        tf = timeframe if timeframe in TIMEFRAME_SPEC else "5m"
        bars, source = self._fetch_raw_bars(sym, tf)

        last_price = bars[-1].close if bars else None
        vwap = compute_intraday_vwap(bars) if tf in ("1m", "5m", "15m") else []
        ema9 = compute_ema(bars, 9)
        ema20 = compute_ema(bars, 20)
        ema21 = compute_ema(bars, 21)
        sma50 = compute_sma(bars, 50)
        sma200 = compute_sma(bars, 200)

        # 统一计算当日涨跌幅（日内周期对比当日美东首根开盘价；日线周期对比昨日收盘价）
        if last_price is not None and len(bars) >= 2:
            if tf in ("1m", "5m", "15m") and vwap:
                last_sess = vwap[-1].session
                ref_price = next(
                    (bars[i].open for i, v in enumerate(vwap) if v.session == last_sess),
                    bars[0].open,
                )
            else:
                ref_price = bars[-2].close
            change_pct = round(((last_price - ref_price) / max(ref_price, 1e-6)) * 100.0, 2)
        else:
            change_pct = 0.0

        key_levels: list[KeyLevel] = []
        if tf in ("1m", "5m", "15m") and len(bars) >= 6:
            # 按美东时间拆分当日 K 线
            ny_dates = [
                datetime.fromtimestamp(b.time, tz=timezone.utc).astimezone(NY_TZ) for b in bars
            ]
            last_date = ny_dates[-1].date()
            day_pairs = [(b, dt) for b, dt in zip(bars, ny_dates) if dt.date() == last_date]
            prev_day_bars = [b for b, dt in zip(bars, ny_dates) if dt.date() < last_date]

            # 盘前高低（09:30 ET 之前）；若无盘前数据则取前日高点作为“盘前/前日高”参考
            premarket_bars = [b for b, dt in day_pairs if (dt.hour, dt.minute) < (9, 30)]
            rth_bars = [b for b, dt in day_pairs if (dt.hour, dt.minute) >= (9, 30)]
            orb_base = rth_bars if len(rth_bars) >= 2 else [b for b, _ in day_pairs]

            orb_count = 6 if tf == "5m" else (30 if tf == "1m" else 2)
            orb_slice = orb_base[:orb_count] if orb_base else bars[-6:]
            orb_high = max(b.high for b in orb_slice)
            orb_low = min(b.low for b in orb_slice)
            key_levels.append(KeyLevel(label="ORB高", price=round(orb_high, 2), color="#94a3b8", style="dashed"))
            key_levels.append(KeyLevel(label="ORB低", price=round(orb_low, 2), color="#94a3b8", style="dashed"))

            if premarket_bars:
                pm_high = max(b.high for b in premarket_bars)
                key_levels.append(KeyLevel(label="盘前高", price=round(pm_high, 2), color="#f59e0b", style="dotted"))
            elif prev_day_bars:
                prev_high = max(b.high for b in prev_day_bars[-60:])
                key_levels.append(KeyLevel(label="前日高", price=round(prev_high, 2), color="#f59e0b", style="dotted"))

            # 跨周期 5mE9 / 15mE9 与 5mATR 追踪位
            bars_5m = bars if tf == "5m" else self._fetch_raw_bars(sym, "5m")[0]
            bars_15m = bars if tf == "15m" else self._fetch_raw_bars(sym, "15m")[0]
            e9_5m = compute_ema(bars_5m, 9)
            e9_15m = compute_ema(bars_15m, 9)
            atr_5m = compute_atr(bars_5m, 14)

            if e9_5m:
                key_levels.append(KeyLevel(label="5mE9", price=round(e9_5m[-1].value, 2), color="#fb923c", style="dotted"))
            if e9_15m:
                key_levels.append(KeyLevel(label="15mE9", price=round(e9_15m[-1].value, 2), color="#38bdf8", style="dotted"))
            if atr_5m and last_price is not None:
                vwap_last = vwap[-1].value if vwap else last_price
                trail = last_price - atr_5m * 1.6 if last_price >= vwap_last else last_price + atr_5m * 1.6
                key_levels.append(KeyLevel(label="5mATR跟", price=round(trail, 2), color="#f97316", style="dashed"))

        from ..strategies.swing_al_brooks import (
            collect_swing_chart_overlays,
            collect_swing_daily_levels,
        )

        spy_bear_dates: set[str] | None = None
        if tf == "1D":
            if swing_strategy == "legacy_pa":
                spy_bear_dates, _ = self.get_spy_1d_bear_context(
                    preloaded_spy_bars=bars if sym == "SPY" else None
                )
            key_levels.extend(
                collect_swing_daily_levels(
                    bars,
                    spy_bear_dates=spy_bear_dates,
                    strategy_id=swing_strategy,  # type: ignore[arg-type]
                )
            )

        if tf in ("1D", "15m"):
            strategy_markers, strategy_trades = collect_swing_chart_overlays(
                bars,
                is_daily=(tf == "1D"),
                spy_bear_dates=spy_bear_dates,
                strategy_id=swing_strategy if tf == "1D" else "legacy_pa",  # type: ignore[arg-type]
            )
        else:
            strategy_markers, strategy_trades = [], []

        return BarsResponse(
            symbol=sym,
            timeframe=tf,
            source=source,  # type: ignore[arg-type]
            last_price=round(last_price, 2) if last_price is not None else None,
            change_pct=change_pct,
            bars=bars,
            vwap=vwap,
            ema9=ema9,
            ema20=ema20,
            ema21=ema21,
            sma50=sma50,
            sma200=sma200,
            key_levels=key_levels,
            strategy_markers=strategy_markers,
            strategy_trades=strategy_trades,
        )

    def get_spy_1d_bear_context(
        self, preloaded_spy_bars: list[Bar] | None = None
    ) -> tuple[set[str], bool]:
        """获取 SPY 日线收盘 < 50SMA 的弱势日期集合与最新一日是否弱势（带 60 秒内存缓存，无递归）。"""
        now = time.time()
        if preloaded_spy_bars is None and self._spy_bear_cache is not None:
            ts_cached, dates_cached, bear_now = self._spy_bear_cache
            if now - ts_cached < 60.0:
                return dates_cached, bear_now

        from ..strategies.swing_al_brooks import _ny_date_str, compute_spy_bear_dates

        spy_bars = preloaded_spy_bars if preloaded_spy_bars is not None else self._fetch_raw_bars("SPY", "1D")[0]
        bear_dates = compute_spy_bear_dates(spy_bars)
        is_bear_now = bool(spy_bars and (_ny_date_str(spy_bars[-1].time) in bear_dates))
        self._spy_bear_cache = (now, bear_dates, is_bear_now)
        return bear_dates, is_bear_now

    def get_spot_price(self, symbol: str) -> tuple[float, str]:
        resp = self.get_bars(symbol, "5m")
        if resp.last_price is not None:
            return resp.last_price, resp.source
        return DEMO_BASE_PRICES.get(symbol.upper(), 150.0), "demo"

    def _generate_demo_bars(self, symbol: str, timeframe: str) -> list[Bar]:
        _, _, step = TIMEFRAME_SPEC[timeframe]
        count = 260 if timeframe == "1D" else 180
        seed = int(hashlib.md5(f"{symbol}:{timeframe}".encode()).hexdigest()[:8], 16)
        base = DEMO_BASE_PRICES.get(symbol.upper(), 120.0 + (seed % 260))

        now = int(time.time())
        end_ts = now - (now % step)
        start_ts = end_ts - step * count

        # 确定性伪随机游走，保证每次刷新曲线稳定自然
        price = base * (0.86 if timeframe == "1D" else 0.985)
        vol_scale = 0.016 if timeframe == "1D" else 0.0022
        if symbol.upper() in ("TSLA", "NVDA", "MRNA", "SQQQ", "AMD"):
            vol_scale *= 1.5

        bars: list[Bar] = []
        state = seed
        for i in range(count):
            state = (1103515245 * state + 12345) & 0x7FFFFFFF
            r1 = ((state % 10000) / 10000.0) - 0.485  # 略带正漂移
            state = (1103515245 * state + 12345) & 0x7FFFFFFF
            r2 = (state % 10000) / 10000.0
            wave = math.sin(i / 14.0 + (seed % 7)) * vol_scale * 0.45

            o = price
            c = max(1.0, o * (1.0 + r1 * vol_scale * 2.0 + wave))
            hi = max(o, c) * (1.0 + r2 * vol_scale * 0.8)
            lo = min(o, c) * (1.0 - (1.0 - r2) * vol_scale * 0.8)
            vol = round(120_000 * (0.6 + r2 * 1.4) * (10 if timeframe == "1D" else 1), 0)
            bars.append(
                Bar(
                    time=start_ts + i * step,
                    open=round(o, 2),
                    high=round(hi, 2),
                    low=round(lo, 2),
                    close=round(c, 2),
                    volume=vol,
                )
            )
            price = c
        return bars

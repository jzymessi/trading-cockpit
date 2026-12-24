"""长桥 OpenAPI (longbridge) 实时行情与 K 线客户端（仅行情只读，零下单调用）。"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import threading
from typing import Any

from dotenv import load_dotenv

from ..models import Bar

logger = logging.getLogger(__name__)


def _to_us_symbol(symbol: str) -> str:
    s = symbol.upper().strip()
    return s if "." in s else f"{s}.US"


def _to_epoch_seconds(ts: Any) -> int:
    if isinstance(ts, (int, float)):
        return int(ts)
    if isinstance(ts, datetime):
        # longbridge 返回的 naive datetime 为本机本地时区，直接调用 .timestamp() 即可精准转为 UTC Epoch
        return int(ts.timestamp())
    return int(datetime.now(timezone.utc).timestamp())


class LongbridgeMarketClient:
    """长桥云端实时正股行情源：免客户端、不顶 IB 号、全美股 LV1 实时推送。"""

    def __init__(self, env_file: Path | None = None) -> None:
        self._env_file = env_file or (Path(__file__).resolve().parents[2] / ".env")
        self._ctx: Any = None
        self._ready = False
        self._error = ""
        self._lock = threading.Lock()
        self._live_prices: dict[str, float] = {}
        self._subscribed: set[str] = set()
        self.reload_from_env()

    @property
    def is_ready(self) -> bool:
        return self._ready and self._ctx is not None

    @property
    def last_error(self) -> str:
        return self._error

    def reload_from_env(self) -> bool:
        if self._env_file.is_file():
            load_dotenv(self._env_file, override=True)

        app_key = (os.getenv("LONGBRIDGE_APP_KEY") or os.getenv("LONGPORT_APP_KEY") or "").strip()
        app_secret = (os.getenv("LONGBRIDGE_APP_SECRET") or os.getenv("LONGPORT_APP_SECRET") or "").strip()
        access_token = (os.getenv("LONGBRIDGE_ACCESS_TOKEN") or os.getenv("LONGPORT_ACCESS_TOKEN") or "").strip()

        if not (app_key and app_secret and access_token):
            self._ready = False
            self._ctx = None
            self._error = "未配置长桥密钥"
            return False

        try:
            from longbridge.openapi import Config, QuoteContext

            cfg = Config.from_apikey(app_key, app_secret, access_token, enable_overnight=True)
            ctx = QuoteContext(cfg)
            ctx.set_on_quote(self._on_quote)
            self._ctx = ctx
            self._ready = True
            self._error = ""
            logger.info("Longbridge OpenAPI 行情通道已就绪")
            return True
        except Exception as exc:
            self._ready = False
            self._ctx = None
            self._error = f"长桥初始化失败: {exc}"
            logger.warning(self._error)
            return False

    def _on_quote(self, symbol: str, event: Any) -> None:
        try:
            px = float(event.last_done)
            if px > 0:
                with self._lock:
                    self._live_prices[symbol.upper()] = px
        except Exception:
            pass

    def get_historical_bars(self, symbol: str, timeframe: str = "5m") -> list[Bar]:
        if not self.is_ready:
            raise RuntimeError("长桥行情未就绪")

        from longbridge.openapi import AdjustType, Period, TradeSessions

        period_map = {
            "1m": (Period.Min_1, 300, TradeSessions.All),
            "5m": (Period.Min_5, 240, TradeSessions.All),
            "15m": (Period.Min_15, 240, TradeSessions.All),
            "1H": (Period.Min_60, 260, TradeSessions.Intraday),
            "1D": (Period.Day, 800, TradeSessions.Intraday),
        }
        period, count, sessions = period_map.get(timeframe, (Period.Min_5, 240, TradeSessions.All))
        lb_sym = _to_us_symbol(symbol)
        candles = self._ctx.candlesticks(lb_sym, period, count, AdjustType.ForwardAdjust, sessions)
        bars: list[Bar] = []
        for c in candles:
            bars.append(
                Bar(
                    time=_to_epoch_seconds(c.timestamp),
                    open=round(float(c.open), 4),
                    high=round(float(c.high), 4),
                    low=round(float(c.low), 4),
                    close=round(float(c.close), 4),
                    volume=float(c.volume or 0.0),
                )
            )
        bars.sort(key=lambda b: b.time)
        return bars

    def get_realtime_price(self, symbol: str) -> float | None:
        if not self.is_ready:
            return None
        lb_sym = _to_us_symbol(symbol)
        with self._lock:
            cached = self._live_prices.get(lb_sym)
            need_sub = lb_sym not in self._subscribed

        if need_sub:
            try:
                from longbridge.openapi import SubType

                self._ctx.subscribe([lb_sym], [SubType.Quote])
                with self._lock:
                    self._subscribed.add(lb_sym)
                # 首帧立即拉一次报价，无需等待下一次成交推送
                quotes = self._ctx.quote([lb_sym])
                if quotes:
                    px = float(quotes[0].last_done)
                    if px > 0:
                        with self._lock:
                            self._live_prices[lb_sym] = px
                        return px
            except Exception as exc:
                logger.warning("长桥订阅 %s 失败: %s", lb_sym, exc)
        return cached

    def get_extended_quote_details(self, symbols: list[str]) -> dict[str, tuple[float, str, int]]:
        """批量拉取美股全时段最新价（自动比对常规盘/盘前/盘后/夜盘时间戳，返回 (price, session, quote_ts)）。"""
        if not self.is_ready or not symbols:
            return {}
        clean = list(dict.fromkeys(s.upper().strip() for s in symbols if s.strip()))
        lb_syms = [_to_us_symbol(s) for s in clean]
        result: dict[str, tuple[float, str, int]] = {}
        try:
            quotes = self._ctx.quote(lb_syms)
        except Exception as exc:
            logger.warning("长桥批量拉取全时段报价失败: %s", exc)
            return result

        for q in quotes:
            sym = str(getattr(q, "symbol", "")).upper().split(".")[0]
            if not sym:
                continue
            candidates: list[tuple[int, float, str]] = []

            def _add(obj: Any, session_name: str) -> None:
                if obj is None:
                    return
                try:
                    px = float(getattr(obj, "last_done", 0) or 0)
                except (TypeError, ValueError):
                    return
                if px <= 0:
                    return
                ts = _to_epoch_seconds(getattr(obj, "timestamp", 0))
                candidates.append((ts, px, session_name))

            _add(q, "RTH")
            _add(getattr(q, "pre_market_quote", None), "PRE")
            _add(getattr(q, "post_market_quote", None), "POST")
            _add(getattr(q, "overnight_quote", None), "OVERNIGHT")

            if candidates:
                candidates.sort(key=lambda item: item[0], reverse=True)
                best_ts, best_px, best_session = candidates[0]
                result[sym] = (round(best_px, 4), best_session, best_ts)
                with self._lock:
                    self._live_prices[_to_us_symbol(sym)] = best_px

        return result

    def get_extended_quotes(self, symbols: list[str]) -> dict[str, tuple[float, str]]:
        """向后兼容接口：仅返回 (price, session)。"""
        details = self.get_extended_quote_details(symbols)
        return {sym: (px, sess) for sym, (px, sess, _) in details.items()}

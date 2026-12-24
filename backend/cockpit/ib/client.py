"""只读 TWS 客户端：行情 K 线、0DTE/近月期权链、账户持仓与未成交挂单。"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
import queue
import threading
import time
from typing import Any

from ibapi.contract import Contract

from ..models import Bar, OpenOrderItem, OptionContractRow, PositionItem
from .wrapper import CallbackEvent, ReadOnlyTWSApp

logger = logging.getLogger(__name__)

_UNSET_DOUBLE = 1e100


def _valid_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or abs(f) >= _UNSET_DOUBLE:
        return None
    return f


def _parse_bar_time(raw: str) -> int:
    text = str(raw).strip()
    if text.isdigit() and len(text) >= 9:
        return int(text)
    if len(text) == 8 and text.isdigit():
        dt = datetime.strptime(text, "%Y%m%d").replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    for fmt in ("%Y%m%d %H:%M:%S", "%Y%m%d  %H:%M:%S"):
        try:
            dt = datetime.strptime(text[:17], fmt).replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            continue
    return int(time.time())


def make_stock_contract(symbol: str, exchange: str = "SMART", currency: str = "USD") -> Contract:
    c = Contract()
    c.symbol = symbol.upper().strip()
    c.secType = "STK"
    c.exchange = exchange
    c.currency = currency
    return c


def make_option_contract(
    symbol: str,
    expiry: str,
    strike: float,
    right: str,
    exchange: str = "SMART",
    currency: str = "USD",
) -> Contract:
    c = Contract()
    c.symbol = symbol.upper().strip()
    c.secType = "OPT"
    c.lastTradeDateOrContractMonth = expiry
    c.strike = float(strike)
    c.right = right.upper()
    c.multiplier = "100"
    c.exchange = exchange
    c.currency = currency
    return c


class IBReadOnlyClient:
    """线程安全的单队列消费只读 TWS 客户端（物理禁止任何下单接口）。"""

    def __init__(self, host: str = "127.0.0.1", port: int = 7496, client_id: int = 88) -> None:
        self.host = host
        self.port = port
        self.client_id = client_id
        self._queue: queue.Queue[CallbackEvent] = queue.Queue()
        self._app: ReadOnlyTWSApp | None = None
        self._msg_thread: threading.Thread | None = None
        self._consumer_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._connected = False
        self._last_error: str = ""
        self._req_lock = threading.Lock()
        self._pacing_lock = threading.Lock()
        self._last_req_ts: float = 0.0
        self._next_req_id = 1000

        # 有限请求的同步收集器
        self._pending_lock = threading.Lock()
        self._pending_events: dict[int, threading.Event] = {}
        self._pending_data: dict[int, list[Any]] = {}
        self._pending_errors: dict[int, str] = {}

        # 全局无 reqId 回调（positions / openOrders）
        self._pos_event = threading.Event()
        self._pos_buffer: list[PositionItem] = []
        self._order_event = threading.Event()
        self._order_buffer: list[OpenOrderItem] = []

        # 临时期权报价收集缓冲 {req_id: dict}
        self._opt_quotes: dict[int, dict[str, Any]] = {}

        # 单标的常驻正股实时报价订阅（仅占 1 条配额，用于 1 秒级实时跳动 K 线）
        self._live_stock_req_id: int | None = None
        self._live_stock_symbol: str | None = None
        self._live_stock_price: float | None = None
        self._live_stock_ts: float = 0.0
        self._live_stock_tick_type: int | None = None
        self._live_stock_delayed: bool = True

    @property
    def is_connected(self) -> bool:
        return self._connected and self._app is not None and self._app.isConnected()

    @property
    def last_error(self) -> str:
        return self._last_error

    def _alloc_req_id(self) -> int:
        with self._req_lock:
            self._next_req_id += 1
            return self._next_req_id

    def _pace(self, min_interval: float = 0.06) -> None:
        with self._pacing_lock:
            now = time.monotonic()
            wait = min_interval - (now - self._last_req_ts)
            if wait > 0:
                time.sleep(wait)
            self._last_req_ts = time.monotonic()

    def connect(self, host: str | None = None, port: int | None = None, timeout: float = 5.0) -> bool:
        if host:
            self.host = host
        if port:
            self.port = port
        self.disconnect()

        self._stop_event.clear()
        self._ready_event.clear()
        self._last_error = ""
        self._queue = queue.Queue()
        self._app = ReadOnlyTWSApp(self._queue)

        try:
            self._app.connect(self.host, self.port, self.client_id)
        except Exception as exc:
            self._last_error = f"无法连接 TWS ({self.host}:{self.port}): {exc}"
            self._connected = False
            return False

        self._consumer_thread = threading.Thread(
            target=self._consume_loop, name="cockpit-ib-consumer", daemon=True
        )
        self._consumer_thread.start()

        self._msg_thread = threading.Thread(
            target=self._app.run, name="cockpit-ib-reader", daemon=True
        )
        self._msg_thread.start()

        if self._ready_event.wait(timeout=timeout):
            self._connected = True
            # 优先实时数据 (1)，无订阅标的时客户端仍可按需回退
            try:
                self._app.reqMarketDataType(1)
            except Exception:
                pass
            logger.info("IBKR READ-ONLY CONNECTED (%s:%s)", self.host, self.port)
            return True

        self._last_error = self._last_error or f"连接 TWS 超时 ({self.host}:{self.port})"
        self.disconnect()
        return False

    def disconnect(self) -> None:
        self._stop_event.set()
        self._connected = False
        self._live_stock_req_id = None
        self._live_stock_symbol = None
        self._live_stock_price = None
        if self._app is not None:
            try:
                self._app.disconnect()
            except Exception:
                pass
            self._app = None

    def _consume_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                event = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                self._handle_event(event)
            except Exception as exc:
                logger.warning("处理 IB 回调异常 (%s): %s", event.kind, exc)

    def _handle_event(self, event: CallbackEvent) -> None:
        k = event.kind
        p = event.payload

        if k == "nextValidId":
            self._ready_event.set()
            return
        if k == "connectionClosed":
            self._connected = False
            return
        if k == "error":
            req_id = p.get("req_id", -1)
            code = p.get("error_code", 0)
            msg = str(p.get("error_string", ""))
            # 2104/2106/2158 是 IB 正常连接信息提示
            if code in (2104, 2106, 2158, 2107, 2108):
                return
            self._last_error = f"[{code}] {msg}"
            with self._pending_lock:
                if req_id in self._pending_events:
                    self._pending_errors[req_id] = self._last_error
                    self._pending_events[req_id].set()
            return

        if k == "symbolSamples":
            req_id = p["req_id"]
            with self._pending_lock:
                if req_id in self._pending_data:
                    self._pending_data[req_id].extend(p["descriptions"])
                if req_id in self._pending_events:
                    self._pending_events[req_id].set()
            return

        if k == "contractDetails":
            req_id = p["req_id"]
            with self._pending_lock:
                if req_id in self._pending_data:
                    self._pending_data[req_id].append(p["details"])
            return
        if k == "contractDetailsEnd":
            self._complete_req(p["req_id"])
            return

        if k == "historicalData":
            req_id = p["req_id"]
            bar = p["bar"]
            item = Bar(
                time=_parse_bar_time(bar.date),
                open=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=max(0.0, float(bar.volume)) if _valid_float(bar.volume) is not None else 0.0,
            )
            with self._pending_lock:
                if req_id in self._pending_data:
                    self._pending_data[req_id].append(item)
            return
        if k == "historicalDataEnd":
            self._complete_req(p["req_id"])
            return

        if k == "secDefOptParams":
            req_id = p["req_id"]
            with self._pending_lock:
                if req_id in self._pending_data:
                    self._pending_data[req_id].append(p)
            return
        if k == "secDefOptParamsEnd":
            self._complete_req(p["req_id"])
            return

        if k in ("tickPrice", "tickSize", "tickOptionComputation"):
            req_id = p["req_id"]
            if k == "tickPrice" and req_id == self._live_stock_req_id:
                price = _valid_float(p["price"])
                tt = int(p["tick_type"])
                if price is not None and price > 0 and tt in (4, 68, 9, 1, 2):
                    # 优先采用真实实时成交价 LAST (4)；延迟成交 DELAYED_LAST (68) 或盘口/收盘价仅作非实时兜底
                    if tt == 4:
                        self._live_stock_price = price
                        self._live_stock_ts = time.time()
                        self._live_stock_tick_type = tt
                        self._live_stock_delayed = False
                    elif tt == 68 and (self._live_stock_price is None or self._live_stock_delayed):
                        self._live_stock_price = price
                        self._live_stock_ts = time.time()
                        self._live_stock_tick_type = tt
                        self._live_stock_delayed = True
                    elif self._live_stock_price is None:
                        self._live_stock_price = price
                        self._live_stock_ts = time.time()
                        self._live_stock_tick_type = tt
                        self._live_stock_delayed = True
                return
            with self._pending_lock:
                bucket = self._opt_quotes.get(req_id)
                if bucket is None:
                    return
                if k == "tickPrice":
                    price = _valid_float(p["price"])
                    if price is not None and price > 0:
                        tt = p["tick_type"]
                        if tt == 1:
                            bucket["bid"] = price
                        elif tt == 2:
                            bucket["ask"] = price
                        elif tt == 4:
                            bucket["last"] = price
                        elif tt == 9 and bucket.get("last") is None:
                            bucket["last"] = price
                elif k == "tickSize":
                    sz = _valid_float(p["size"])
                    if sz is not None and sz >= 0:
                        tt = p["tick_type"]
                        if tt in (8, 29, 30):
                            bucket["volume"] = max(bucket.get("volume", 0), int(sz))
                        elif tt in (27, 28):
                            bucket["open_interest"] = max(bucket.get("open_interest", 0), int(sz))
                elif k == "tickOptionComputation":
                    # 优先采用 MODEL_OPTION (13)，否则作为兜底填充
                    tt = p["tick_type"]
                    is_model = tt == 13
                    for src_key, dst_key in (
                        ("iv", "iv"),
                        ("delta", "delta"),
                        ("gamma", "gamma"),
                        ("theta", "theta"),
                        ("und_price", "und_price"),
                    ):
                        val = _valid_float(p.get(src_key))
                        if val is None:
                            continue
                        if dst_key in ("iv", "und_price") and val <= 0:
                            continue
                        if is_model or bucket.get(dst_key) is None:
                            bucket[dst_key] = val
            return

        if k == "position":
            c = p["contract"]
            qty = float(p["position"])
            if abs(qty) > 1e-9:
                strike = _valid_float(getattr(c, "strike", None))
                con_id_raw = getattr(c, "conId", None)
                con_id = int(con_id_raw) if con_id_raw and int(con_id_raw) > 0 else None
                self._pos_buffer.append(
                    PositionItem(
                        account=str(p["account"]),
                        symbol=str(c.symbol).upper(),
                        sec_type=str(c.secType).upper(),
                        con_id=con_id,
                        quantity=qty,
                        avg_cost=float(p["avg_cost"]),
                        expiry=getattr(c, "lastTradeDateOrContractMonth", None) or None,
                        strike=strike if (strike and strike > 0) else None,
                        right=getattr(c, "right", None) or None,
                    )
                )
            return
        if k == "positionEnd":
            self._pos_event.set()
            return

        if k == "openOrder":
            c = p["contract"]
            o = p["order"]
            lmt = _valid_float(getattr(o, "lmtPrice", None))
            aux = _valid_float(getattr(o, "auxPrice", None))
            trail_stop = _valid_float(getattr(o, "trailStopPrice", None))
            trail_pct = _valid_float(getattr(o, "trailingPercent", None))
            outside_rth = bool(getattr(o, "outsideRth", False))
            con_id_raw = getattr(c, "conId", None)
            con_id = int(con_id_raw) if con_id_raw and int(con_id_raw) > 0 else None
            strike = _valid_float(getattr(c, "strike", None))
            total_qty = float(getattr(o, "totalQuantity", 0) or 0)
            filled_qty = _valid_float(getattr(o, "filledQuantity", None))
            rem_qty = max(0.0, total_qty - filled_qty) if (filled_qty is not None and filled_qty >= 0) else total_qty
            self._order_buffer.append(
                OpenOrderItem(
                    order_id=int(p["order_id"]),
                    account=str(getattr(o, "account", "") or ""),
                    symbol=str(c.symbol).upper(),
                    sec_type=str(c.secType).upper(),
                    con_id=con_id,
                    action=str(getattr(o, "action", "")).upper(),
                    order_type=str(getattr(o, "orderType", "")).upper(),
                    total_quantity=total_qty,
                    remaining_quantity=rem_qty,
                    lmt_price=lmt if (lmt and lmt > 0) else None,
                    aux_price=aux if (aux and aux > 0) else None,
                    trail_stop_price=trail_stop if (trail_stop and trail_stop > 0) else None,
                    trailing_percent=trail_pct if (trail_pct and trail_pct > 0) else None,
                    outside_rth=outside_rth,
                    tif=str(getattr(o, "tif", "")),
                    status=str(p.get("status", "")),
                    expiry=getattr(c, "lastTradeDateOrContractMonth", None) or None,
                    strike=strike if (strike and strike > 0) else None,
                    right=getattr(c, "right", None) or None,
                )
            )
            return
        if k == "openOrderEnd":
            self._order_event.set()
            return

        if k == "accountSummary":
            req_id = p["req_id"]
            with self._pending_lock:
                if req_id in self._pending_data:
                    self._pending_data[req_id].append(p)
            return
        if k == "accountSummaryEnd":
            self._complete_req(p["req_id"])
            return

    def _register_req(self) -> tuple[int, threading.Event]:
        req_id = self._alloc_req_id()
        ev = threading.Event()
        with self._pending_lock:
            self._pending_events[req_id] = ev
            self._pending_data[req_id] = []
            self._pending_errors.pop(req_id, None)
        return req_id, ev

    def _complete_req(self, req_id: int) -> None:
        with self._pending_lock:
            ev = self._pending_events.get(req_id)
            if ev:
                ev.set()

    def _pop_req(self, req_id: int) -> tuple[list[Any], str | None]:
        with self._pending_lock:
            data = self._pending_data.pop(req_id, [])
            err = self._pending_errors.pop(req_id, None)
            self._pending_events.pop(req_id, None)
        return data, err

    # --- 公共只读业务方法 ---

    def search_symbols(self, query: str, timeout: float = 4.0) -> list[dict[str, str]]:
        if not self.is_connected or self._app is None:
            return []
        self._pace()
        req_id, ev = self._register_req()
        self._app.reqMatchingSymbols(req_id, query.strip())
        ev.wait(timeout=timeout)
        rows, _ = self._pop_req(req_id)
        results: list[dict[str, str]] = []
        for desc in rows:
            c = desc.contract
            if getattr(c, "secType", "") == "STK" and getattr(c, "currency", "") == "USD":
                results.append(
                    {
                        "symbol": str(c.symbol).upper(),
                        "exchange": str(getattr(c, "primaryExchange", "") or "SMART"),
                        "currency": "USD",
                    }
                )
        return results[:12]

    def resolve_stock_con_id(self, symbol: str, timeout: float = 5.0) -> int | None:
        if not self.is_connected or self._app is None:
            return None
        self._pace()
        req_id, ev = self._register_req()
        self._app.reqContractDetails(req_id, make_stock_contract(symbol))
        ev.wait(timeout=timeout)
        rows, _ = self._pop_req(req_id)
        if not rows:
            return None
        return int(rows[0].contract.conId)

    def get_historical_bars(
        self,
        symbol: str,
        duration: str,
        bar_size: str,
        use_rth: int = 0,
        timeout: float = 12.0,
    ) -> list[Bar]:
        if not self.is_connected or self._app is None:
            raise RuntimeError("TWS 未连接")
        self._pace(0.1)
        req_id, ev = self._register_req()
        contract = make_stock_contract(symbol)
        self._app.reqHistoricalData(
            reqId=req_id,
            contract=contract,
            endDateTime="",
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow="TRADES",
            useRTH=use_rth,
            formatDate=2,
            keepUpToDate=False,
            chartOptions=[],
        )
        completed = ev.wait(timeout=timeout)
        rows, err = self._pop_req(req_id)
        if not completed and not rows:
            raise TimeoutError(f"请求 {symbol} K线超时")
        if err and not rows:
            raise RuntimeError(err)
        rows.sort(key=lambda b: b.time)
        return rows

    def get_option_chain_table(
        self,
        symbol: str,
        spot: float,
        requested_expiry: str = "nearest",
        strikes_each_side: int = 8,
        sample_wait_seconds: float = 2.2,
    ) -> tuple[list[str], str, list[OptionContractRow]]:
        if not self.is_connected or self._app is None:
            raise RuntimeError("TWS 未连接")

        con_id = self.resolve_stock_con_id(symbol)
        if con_id is None:
            raise RuntimeError(f"无法解析 {symbol} 合约")

        self._pace()
        req_id, ev = self._register_req()
        self._app.reqSecDefOptParams(req_id, symbol.upper(), "", "STK", con_id)
        ev.wait(timeout=6.0)
        params, err = self._pop_req(req_id)
        if err and not params:
            raise RuntimeError(err)

        # 合并 SMART / 标准乘数 100 的到期日和行权价
        all_expiries: set[str] = set()
        all_strikes: set[float] = set()
        for item in params:
            if str(item.get("multiplier", "100")) != "100":
                continue
            all_expiries.update(item.get("expirations", set()))
            all_strikes.update(float(s) for s in item.get("strikes", set()))

        today_str = datetime.now(timezone.utc).strftime("%Y%m%d")
        sorted_expiries = sorted(e for e in all_expiries if e >= today_str)[:8]
        if not sorted_expiries:
            raise RuntimeError(f"{symbol} 无可用期权到期日")

        selected_expiry = (
            requested_expiry if requested_expiry in sorted_expiries else sorted_expiries[0]
        )

        # 取现价上下各 strikes_each_side 档行权价（确保请求数控制在安全配额内）
        sorted_strikes = sorted(all_strikes)
        nearest_idx = min(range(len(sorted_strikes)), key=lambda i: abs(sorted_strikes[i] - spot))
        lo = max(0, nearest_idx - strikes_each_side)
        hi = min(len(sorted_strikes), nearest_idx + strikes_each_side + 1)
        target_strikes = sorted_strikes[lo:hi]

        active_reqs: list[tuple[int, float, str]] = []
        try:
            for strike in target_strikes:
                for right in ("C", "P"):
                    self._pace(0.03)
                    oid = self._alloc_req_id()
                    with self._pending_lock:
                        self._opt_quotes[oid] = {
                            "strike": strike,
                            "right": right,
                            "volume": 0,
                            "open_interest": 0,
                        }
                    c = make_option_contract(symbol, selected_expiry, strike, right)
                    # genericTickList "100,101,106": Option Volume, Open Interest, Implied Volatility
                    self._app.reqMktData(oid, c, "100,101,106", False, False, [])
                    active_reqs.append((oid, strike, right))

            time.sleep(sample_wait_seconds)
        finally:
            for oid, _, _ in active_reqs:
                try:
                    self._app.cancelMktData(oid)
                except Exception:
                    pass

        contracts: list[OptionContractRow] = []
        with self._pending_lock:
            for oid, strike, right in active_reqs:
                q = self._opt_quotes.pop(oid, {})
                bid = q.get("bid")
                ask = q.get("ask")
                last = q.get("last")
                mid = round((bid + ask) / 2, 4) if (bid and ask) else last
                spread_pct = (
                    round(((ask - bid) / mid) * 100, 2)
                    if (bid and ask and mid and mid > 0)
                    else None
                )
                contracts.append(
                    OptionContractRow(
                        symbol=symbol.upper(),
                        expiry=selected_expiry,
                        strike=strike,
                        right="C" if right == "C" else "P",
                        bid=bid,
                        ask=ask,
                        mid=mid,
                        last=last,
                        spread_pct=spread_pct,
                        volume=int(q.get("volume", 0)),
                        open_interest=int(q.get("open_interest", 0)),
                        iv=q.get("iv"),
                        delta=q.get("delta"),
                        gamma=q.get("gamma"),
                        theta=q.get("theta"),
                    )
                )

        return sorted_expiries, selected_expiry, contracts

    def get_realtime_stock_quote(self, symbol: str) -> dict[str, Any] | None:
        """确保订阅当前标的实时报价（仅占 1 条配额），返回含价格、采样时间与延迟标记的元数据。"""
        if not self.is_connected or self._app is None:
            return None
        sym = symbol.upper().strip()
        if self._live_stock_symbol != sym:
            if self._live_stock_req_id is not None:
                try:
                    self._app.cancelMktData(self._live_stock_req_id)
                except Exception:
                    pass
            req_id = self._alloc_req_id()
            self._live_stock_req_id = req_id
            self._live_stock_symbol = sym
            self._live_stock_price = None
            self._live_stock_ts = 0.0
            self._live_stock_tick_type = None
            self._live_stock_delayed = True
            self._pace(0.03)
            self._app.reqMktData(req_id, make_stock_contract(sym), "", False, False, [])
        if self._live_stock_price is None:
            return None
        return {
            "price": self._live_stock_price,
            "ts": self._live_stock_ts,
            "tick_type": self._live_stock_tick_type,
            "is_delayed": self._live_stock_delayed,
        }

    def get_realtime_stock_price(self, symbol: str) -> float | None:
        """确保订阅当前标的实时报价（仅占 1 条配额），并直接返回内存最新价。"""
        q = self.get_realtime_stock_quote(symbol)
        return float(q["price"]) if q is not None else None

    def get_positions(self, timeout: float = 5.0) -> list[PositionItem]:
        if not self.is_connected or self._app is None:
            return []
        self._pos_event.clear()
        self._pos_buffer = []
        self._app.reqPositions()
        self._pos_event.wait(timeout=timeout)
        try:
            self._app.cancelPositions()
        except Exception:
            pass
        return list(self._pos_buffer)

    def get_open_orders(self, timeout: float = 5.0) -> list[OpenOrderItem]:
        if not self.is_connected or self._app is None:
            return []
        self._order_event.clear()
        self._order_buffer = []
        self._app.reqAllOpenOrders()
        self._order_event.wait(timeout=timeout)
        return list(self._order_buffer)

    def get_account_summary(self, timeout: float = 5.0) -> dict[str, Any]:
        if not self.is_connected or self._app is None:
            return {}
        self._pace()
        req_id, ev = self._register_req()
        tags = "NetLiquidation,TotalCashValue,BuyingPower,UnrealizedPnL"
        self._app.reqAccountSummary(req_id, "All", tags)
        ev.wait(timeout=timeout)
        try:
            self._app.cancelAccountSummary(req_id)
        except Exception:
            pass
        rows, _ = self._pop_req(req_id)
        summary: dict[str, Any] = {}
        for row in rows:
            summary["account_id"] = row.get("account")
            val = _valid_float(row.get("value"))
            if val is not None:
                summary[row["tag"]] = val
        return summary

"""只读 TWS 底层封装（严禁包含任何下单、改单或撤单接口）。"""

from __future__ import annotations

import logging
import queue
from dataclasses import dataclass
from typing import Any

from ibapi.client import EClient
from ibapi.wrapper import EWrapper

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CallbackEvent:
    kind: str
    payload: dict[str, Any]


class ReadOnlyTWSApp(EWrapper, EClient):
    """官方 ibapi 只读适配器，所有回调仅入队转发，不阻塞消息线程。"""

    def __init__(self, event_queue: queue.Queue[CallbackEvent]) -> None:
        EWrapper.__init__(self)
        EClient.__init__(self, wrapper=self)
        self._queue = event_queue

    def _emit(self, kind: str, **payload: Any) -> None:
        self._queue.put(CallbackEvent(kind=kind, payload=payload))

    # --- 生命周期与错误 ---
    def nextValidId(self, orderId: int) -> None:
        self._emit("nextValidId", order_id=orderId)

    def connectionClosed(self) -> None:
        self._emit("connectionClosed")

    def error(
        self,
        reqId: int,
        errorTime: int,
        errorCode: int,
        errorString: str,
        advancedOrderRejectJson: str = "",
    ) -> None:
        self._emit(
            "error",
            req_id=reqId,
            error_code=errorCode,
            error_string=errorString,
        )

    # --- 合约与标的搜索 ---
    def symbolSamples(self, reqId: int, contractDescriptions: list[Any]) -> None:
        self._emit("symbolSamples", req_id=reqId, descriptions=contractDescriptions)

    def contractDetails(self, reqId: int, contractDetails: Any) -> None:
        self._emit("contractDetails", req_id=reqId, details=contractDetails)

    def contractDetailsEnd(self, reqId: int) -> None:
        self._emit("contractDetailsEnd", req_id=reqId)

    # --- K 线历史数据 ---
    def historicalData(self, reqId: int, bar: Any) -> None:
        self._emit("historicalData", req_id=reqId, bar=bar)

    def historicalDataEnd(self, reqId: int, start: str, end: str) -> None:
        self._emit("historicalDataEnd", req_id=reqId, start=start, end=end)

    # --- 期权链与实时行情 ---
    def securityDefinitionOptionParameter(
        self,
        reqId: int,
        exchange: str,
        underlyingConId: int,
        tradingClass: str,
        multiplier: str,
        expirations: set[str],
        strikes: set[float],
    ) -> None:
        self._emit(
            "secDefOptParams",
            req_id=reqId,
            exchange=exchange,
            underlying_con_id=underlyingConId,
            trading_class=tradingClass,
            multiplier=multiplier,
            expirations=set(expirations),
            strikes=set(strikes),
        )

    def securityDefinitionOptionParameterEnd(self, reqId: int) -> None:
        self._emit("secDefOptParamsEnd", req_id=reqId)

    def tickPrice(self, reqId: int, tickType: int, price: float, attrib: Any) -> None:
        self._emit("tickPrice", req_id=reqId, tick_type=tickType, price=price)

    def tickSize(self, reqId: int, tickType: int, size: Any) -> None:
        self._emit("tickSize", req_id=reqId, tick_type=tickType, size=size)

    def tickOptionComputation(
        self,
        reqId: int,
        tickType: int,
        tickAttrib: int,
        impliedVol: float,
        delta: float,
        optPrice: float,
        pvDividend: float,
        gamma: float,
        vega: float,
        theta: float,
        undPrice: float,
    ) -> None:
        self._emit(
            "tickOptionComputation",
            req_id=reqId,
            tick_type=tickType,
            iv=impliedVol,
            delta=delta,
            opt_price=optPrice,
            gamma=gamma,
            vega=vega,
            theta=theta,
            und_price=undPrice,
        )

    # --- 只读持仓、挂单与账户摘要 ---
    def position(self, account: str, contract: Any, position: Any, avgCost: float) -> None:
        self._emit(
            "position",
            account=account,
            contract=contract,
            position=float(position),
            avg_cost=float(avgCost),
        )

    def positionEnd(self) -> None:
        self._emit("positionEnd")

    def openOrder(self, orderId: int, contract: Any, order: Any, orderState: Any) -> None:
        self._emit(
            "openOrder",
            order_id=orderId,
            contract=contract,
            order=order,
            status=getattr(orderState, "status", ""),
        )

    def openOrderEnd(self) -> None:
        self._emit("openOrderEnd")

    def accountSummary(self, reqId: int, account: str, tag: str, value: str, currency: str) -> None:
        self._emit(
            "accountSummary",
            req_id=reqId,
            account=account,
            tag=tag,
            value=value,
            currency=currency,
        )

    def accountSummaryEnd(self, reqId: int) -> None:
        self._emit("accountSummaryEnd", req_id=reqId)

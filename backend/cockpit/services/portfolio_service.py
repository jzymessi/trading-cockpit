"""只读持仓与未成交挂单服务（自动检测漏挂 STP 止损单与 +2R 锁利提醒）。"""

from __future__ import annotations

from ..ib.client import IBReadOnlyClient
from ..models import OpenOrderItem, PortfolioSnapshot, PositionItem, StopCoverageStatus
from .market_service import MarketService

_STOP_ORDER_TYPES = {"STP", "STP LMT", "TRAIL", "TRAIL LIMIT"}
_INACTIVE_ORDER_STATUSES = {
    "CANCELLED",
    "APICANCELLED",
    "FILLED",
    "INACTIVE",
    "PENDINGCANCEL",
}


def _order_remaining_qty(order: OpenOrderItem) -> float:
    rem = order.remaining_quantity if order.remaining_quantity is not None else order.total_quantity
    return max(0.0, float(rem or 0.0))


def _is_order_active_stop(order: OpenOrderItem) -> bool:
    if order.order_type.upper() not in _STOP_ORDER_TYPES:
        return False
    status_norm = (order.status or "").strip().upper()
    if status_norm in _INACTIVE_ORDER_STATUSES:
        return False
    return _order_remaining_qty(order) > 1e-6


def _order_matches_position(pos: PositionItem, order: OpenOrderItem) -> bool:
    """严格校验订单与持仓的账户、合约、证券类型和平仓方向是否一致。"""
    if abs(pos.quantity) <= 1e-9:
        return False

    # 1. 平仓方向必须与持仓相反：多单只认 SELL，空单只认 BUY
    expected_action = "SELL" if pos.quantity > 0 else "BUY"
    if order.action.upper() != expected_action:
        return False

    # 2. 账户匹配（双方均有账户号时必须严格一致）
    pos_acct = (pos.account or "").strip()
    ord_acct = (order.account or "").strip()
    if pos_acct and ord_acct and pos_acct != ord_acct:
        return False

    # 3. 合约匹配：优先使用 IB conId；否则比对 symbol + sec_type + 期权要素
    if pos.con_id and order.con_id:
        return pos.con_id == order.con_id

    if pos.symbol.upper() != order.symbol.upper():
        return False
    if pos.sec_type.upper() != order.sec_type.upper():
        return False

    if pos.sec_type.upper() == "OPT":
        if (pos.expiry or "") != (order.expiry or ""):
            return False
        if (pos.right or "").upper() != (order.right or "").upper():
            return False
        if pos.strike is not None and order.strike is not None:
            if abs(pos.strike - order.strike) > 1e-6:
                return False
        elif (pos.strike is None) != (order.strike is None):
            return False

    return True


def _extract_order_stop_price(
    order: OpenOrderItem,
    *,
    is_long: bool,
    mkt_price: float | None = None,
) -> float | None:
    ot = order.order_type.upper()
    if ot in ("TRAIL", "TRAIL LIMIT"):
        cand = order.trail_stop_price or order.lmt_price
        if cand is None and mkt_price is not None:
            sign = -1.0 if is_long else 1.0
            if order.trailing_percent:
                cand = round(mkt_price * (1.0 + sign * order.trailing_percent / 100.0), 4)
            elif order.aux_price:
                cand = round(mkt_price + sign * order.aux_price, 4)
        return round(cand, 4) if cand is not None else None
    cand = order.aux_price if order.aux_price is not None else order.lmt_price
    return round(cand, 4) if cand is not None else None


def match_stop_orders_for_position(
    pos: PositionItem,
    orders: list[OpenOrderItem],
    mkt_price: float | None = None,
) -> dict[str, object]:
    """为单笔持仓匹配所有有效平仓止损单，返回覆盖状态、覆盖股数与主保护单信息。"""
    is_long = pos.quantity > 0
    pos_qty = abs(pos.quantity)
    matched: list[tuple[OpenOrderItem, float, float | None]] = []

    for o in orders:
        if not _is_order_active_stop(o):
            continue
        if not _order_matches_position(pos, o):
            continue
        rem = _order_remaining_qty(o)
        spx = _extract_order_stop_price(o, is_long=is_long, mkt_price=mkt_price)
        matched.append((o, rem, spx))

    if not matched:
        return {
            "primary_order": None,
            "stop_price": None,
            "stop_order_type": None,
            "extended_hours_protected": False,
            "coverage_status": "NONE",
            "covered_qty": 0.0,
            "coverage_note": None,
        }

    # 按剩余股数降序、优先有有效止损价的挂单作为主保护单
    matched.sort(key=lambda item: (item[2] is not None, item[1]), reverse=True)
    primary_order, _, primary_stop_price = matched[0]
    covered_qty = round(sum(rem for _, rem, _ in matched), 6)

    coverage_status: StopCoverageStatus
    if covered_qty + 1e-6 >= pos_qty:
        coverage_status = "FULL"
    else:
        coverage_status = "PARTIAL"

    # 仅当所有覆盖该仓位的有效止损单都支持盘外限价止损时，才认为盘前/盘后有效
    ext_covered_qty = sum(
        rem
        for o, rem, _ in matched
        if o.order_type.upper() in ("STP LMT", "TRAIL LIMIT") and o.outside_rth
    )
    extended_protected = ext_covered_qty + 1e-6 >= pos_qty

    if coverage_status == "FULL":
        if extended_protected:
            coverage_note = "整仓保护 · 盘前/盘后有效 · 夜盘无效(需监护)"
        else:
            coverage_note = f"整仓保护 · {primary_order.order_type} 仅常规盘有效 · 盘前/盘后/夜盘不触发"
    else:
        uncovered = max(0.0, round(pos_qty - covered_qty, 4))
        coverage_note = (
            f"部分保护 ({covered_qty:g}/{pos_qty:g} 股，裸露 {uncovered:g} 股) · "
            f"{primary_order.order_type}"
        )

    return {
        "primary_order": primary_order,
        "stop_price": primary_stop_price,
        "stop_order_type": primary_order.order_type,
        "extended_hours_protected": extended_protected,
        "coverage_status": coverage_status,
        "covered_qty": covered_qty,
        "coverage_note": coverage_note,
    }


def enrich_positions_with_orders(
    positions: list[PositionItem],
    orders: list[OpenOrderItem],
    price_lookup: dict[str, float],
    risk_1r_pct: float = 6.5,
) -> tuple[list[PositionItem], int]:
    """将每笔持仓与未成交止损挂单严格匹配，标记风险预警与覆盖度。"""
    enriched: list[PositionItem] = []
    missing_stop_count = 0

    for pos in positions:
        mkt_price = price_lookup.get(pos.symbol, pos.market_price)
        mult = 100.0 if pos.sec_type == "OPT" else 1.0
        cost_basis = pos.avg_cost if pos.sec_type == "STK" else (pos.avg_cost / 100.0)
        mkt_val = round(mkt_price * pos.quantity * mult, 2) if mkt_price is not None else None

        pnl: float | None = None
        pnl_pct: float | None = None
        if mkt_price is not None and cost_basis > 0:
            pnl = round((mkt_price - cost_basis) * pos.quantity * mult, 2)
            direction = 1.0 if pos.quantity > 0 else -1.0
            pnl_pct = round(direction * ((mkt_price - cost_basis) / cost_basis) * 100.0, 2)

        match = match_stop_orders_for_position(pos, orders, mkt_price=mkt_price)
        stop_price = match["stop_price"]
        stop_order_type = match["stop_order_type"]
        extended_protected = bool(match["extended_hours_protected"])
        coverage_status: StopCoverageStatus = match["coverage_status"]  # type: ignore[assignment]
        covered_qty = float(match["covered_qty"])  # type: ignore[arg-type]
        coverage_note = match["coverage_note"]

        has_stop = coverage_status in ("FULL", "PARTIAL") and stop_price is not None
        alert: str | None = None
        if pos.sec_type == "STK" and pos.symbol != "SGOV":
            if coverage_status == "NONE" or not has_stop:
                missing_stop_count += 1
                alert = "未检测到 STP 有效平仓止损挂单"
            elif coverage_status == "PARTIAL":
                missing_stop_count += 1
                uncovered = max(0.0, round(abs(pos.quantity) - covered_qty, 4))
                alert = f"止损仅覆盖 {covered_qty:g}/{abs(pos.quantity):g} 股（尚有 {uncovered:g} 股裸露）"
            elif pnl_pct is not None and pnl_pct >= risk_1r_pct * 2.0:
                alert = f"已达 +2R (+{pnl_pct:.1f}%)，可考虑减半推保本"
        elif pnl_pct is not None and pnl_pct >= risk_1r_pct * 2.0:
            alert = f"已达 +2R (+{pnl_pct:.1f}%)，可考虑减半推保本"

        enriched.append(
            pos.model_copy(
                update={
                    "avg_cost": round(cost_basis, 4),
                    "market_price": round(mkt_price, 2) if mkt_price is not None else None,
                    "market_value": mkt_val,
                    "unrealized_pnl": pnl,
                    "unrealized_pnl_pct": pnl_pct,
                    "stop_price": stop_price,
                    "has_stop_order": has_stop,
                    "stop_order_type": stop_order_type,
                    "stop_coverage_status": coverage_status,
                    "stop_covered_qty": covered_qty,
                    "extended_hours_protected": extended_protected,
                    "stop_coverage_note": coverage_note,
                    "risk_alert": alert,
                }
            )
        )

    return enriched, missing_stop_count


class PortfolioService:
    def __init__(self, ib: IBReadOnlyClient, market: MarketService) -> None:
        self._ib = ib
        self._market = market

    def get_snapshot(self) -> PortfolioSnapshot:
        if self._ib.is_connected:
            raw_positions = self._ib.get_positions()
            orders = self._ib.get_open_orders()
            summary = self._ib.get_account_summary()

            price_lookup: dict[str, float] = {}
            for p in raw_positions:
                if p.sec_type == "STK" and p.symbol not in price_lookup:
                    px, _ = self._market.get_spot_price(p.symbol)
                    price_lookup[p.symbol] = px

            positions, missing_stops = enrich_positions_with_orders(raw_positions, orders, price_lookup)
            return PortfolioSnapshot(
                source="ibkr",
                account_id=summary.get("account_id"),
                net_liquidation=summary.get("NetLiquidation"),
                total_cash=summary.get("TotalCashValue"),
                buying_power=summary.get("BuyingPower"),
                unrealized_pnl=summary.get("UnrealizedPnL"),
                positions=positions,
                open_orders=orders,
                missing_stop_count=missing_stops,
            )

        return self._demo_snapshot()

    def _demo_snapshot(self) -> PortfolioSnapshot:
        """TWS 未连接时展示离线示例持仓（含正股与 1 笔 QQQ 0DTE 示例期权持仓）。"""
        qqq_spot, _ = self._market.get_spot_price("QQQ")
        atm_strike = round(qqq_spot / 5.0) * 5.0
        raw_positions = [
            PositionItem(
                account="DEMO",
                symbol="QQQ",
                sec_type="OPT",
                quantity=2,
                avg_cost=185.0,  # IB 期权 avgCost 含乘数 100，即单价 $1.85
                market_price=2.26,
                expiry="20261218",
                strike=atm_strike,
                right="C",
            ),
            PositionItem(account="DEMO", symbol="TSLA", sec_type="STK", quantity=3, avg_cost=340.30),
            PositionItem(account="DEMO", symbol="MSFT", sec_type="STK", quantity=8, avg_cost=431.22),
            PositionItem(account="DEMO", symbol="MRNA", sec_type="STK", quantity=10, avg_cost=43.20),
            PositionItem(account="DEMO", symbol="GOOG", sec_type="STK", quantity=12, avg_cost=205.50),
        ]
        orders = [
            OpenOrderItem(
                order_id=9001,
                symbol="TSLA",
                sec_type="STK",
                action="SELL",
                order_type="STP",
                total_quantity=3,
                aux_price=385.0,
                tif="GTC",
                status="Submitted",
            ),
            OpenOrderItem(
                order_id=9002,
                symbol="MRNA",
                sec_type="STK",
                action="SELL",
                order_type="STP",
                total_quantity=10,
                aux_price=40.5,
                tif="GTC",
                status="Submitted",
            ),
        ]
        price_lookup = {
            p.symbol: self._market.get_spot_price(p.symbol)[0]
            for p in raw_positions
            if p.sec_type == "STK"
        }
        positions, missing_stops = enrich_positions_with_orders(raw_positions, orders, price_lookup)
        total_pnl = round(sum(p.unrealized_pnl or 0.0 for p in positions), 2)

        return PortfolioSnapshot(
            source="demo",
            account_id="DEMO-OFFLINE",
            net_liquidation=24850.0,
            total_cash=12600.0,
            buying_power=24850.0,
            unrealized_pnl=total_pnl,
            positions=positions,
            open_orders=orders,
            missing_stop_count=missing_stops,
        )

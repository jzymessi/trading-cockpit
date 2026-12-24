"""期权墙关键点位与 0DTE/近月核心合约表格纯计算模块。"""

from __future__ import annotations

from datetime import datetime, timezone
import math

from ..models import OptionContractRow, OptionTableResponse, OptionWallSummary


def compute_dte(expiry: str, today: datetime | None = None) -> int:
    now = today or datetime.now(timezone.utc)
    try:
        exp_dt = datetime.strptime(expiry[:8], "%Y%m%d").replace(tzinfo=timezone.utc)
        return max(0, (exp_dt.date() - now.date()).days)
    except ValueError:
        return 0


def build_option_table_response(
    *,
    symbol: str,
    source: str,
    spot: float,
    available_expiries: list[str],
    selected_expiry: str,
    raw_contracts: list[OptionContractRow],
    option_budget_usd: float = 200.0,
) -> OptionTableResponse:
    """基于期权链计算 Call/Put Wall、Max Pain、Net GEX 与每张合约流动性评级。"""

    call_oi_by_strike: dict[float, int] = {}
    put_oi_by_strike: dict[float, int] = {}
    strikes: set[float] = set()
    net_gex = 0.0
    atm_ivs: list[float] = []

    enriched: list[OptionContractRow] = []
    for row in raw_contracts:
        strikes.add(row.strike)
        gamma = row.gamma or 0.0
        # 标准 Dealer GEX 近似：Call 为正，Put 为负（单位：美元/1%波动）
        sign = 1.0 if row.right == "C" else -1.0
        gex = sign * gamma * row.open_interest * 100.0 * spot * (spot * 0.01)
        net_gex += gex

        if row.right == "C":
            call_oi_by_strike[row.strike] = call_oi_by_strike.get(row.strike, 0) + row.open_interest
        else:
            put_oi_by_strike[row.strike] = put_oi_by_strike.get(row.strike, 0) + row.open_interest

        if row.iv is not None and abs(row.strike - spot) / max(spot, 1e-6) <= 0.025:
            atm_ivs.append(row.iv)

        mid = row.mid
        if mid is None and row.bid and row.ask:
            mid = round((row.bid + row.ask) / 2.0, 4)
        spread_pct = row.spread_pct
        if spread_pct is None and row.bid and row.ask and mid and mid > 0:
            spread_pct = round(((row.ask - row.bid) / mid) * 100.0, 2)

        # 按预算算可买张数（每张乘数 100）
        suggested_qty = int(option_budget_usd // (mid * 100.0)) if (mid and mid > 0) else 0

        # 流动性评级：点差 + 成交量/OI
        if (spread_pct is not None and spread_pct <= 4.0) and (
            row.volume >= 200 or row.open_interest >= 1000
        ):
            grade = "A"
        elif (spread_pct is not None and spread_pct <= 10.0) and (
            row.volume >= 30 or row.open_interest >= 200
        ):
            grade = "B"
        else:
            grade = "C"

        enriched.append(
            row.model_copy(
                update={
                    "mid": mid,
                    "spread_pct": spread_pct,
                    "gex_contribution": round(gex, 2),
                    "suggested_qty": suggested_qty,
                    "liquidity_grade": grade,
                }
            )
        )

    call_wall = (
        max(call_oi_by_strike.items(), key=lambda kv: kv[1])[0]
        if any(v > 0 for v in call_oi_by_strike.values())
        else None
    )
    put_wall = (
        max(put_oi_by_strike.items(), key=lambda kv: kv[1])[0]
        if any(v > 0 for v in put_oi_by_strike.values())
        else None
    )

    # Max Pain：使到期日所有期权买方总内在价值最小的行权价
    max_pain: float | None = None
    if strikes:
        best_pain = math.inf
        for candidate in sorted(strikes):
            pain = 0.0
            for k, oi in call_oi_by_strike.items():
                if candidate > k:
                    pain += (candidate - k) * oi
            for k, oi in put_oi_by_strike.items():
                if candidate < k:
                    pain += (k - candidate) * oi
            if pain < best_pain:
                best_pain = pain
                max_pain = candidate

    gamma_regime = "POSITIVE" if net_gex > 50_000 else ("NEGATIVE" if net_gex < -50_000 else "NEUTRAL")
    atm_iv = round((sum(atm_ivs) / len(atm_ivs)) * 100.0, 2) if atm_ivs else None

    call_dist = round(((call_wall - spot) / spot) * 100.0, 2) if (call_wall and spot > 0) else None
    put_dist = round(((put_wall - spot) / spot) * 100.0, 2) if (put_wall and spot > 0) else None

    summary = OptionWallSummary(
        expiry=selected_expiry,
        dte=compute_dte(selected_expiry),
        spot=round(spot, 2),
        call_wall=call_wall,
        put_wall=put_wall,
        max_pain=max_pain,
        net_gex=round(net_gex, 2),
        gamma_regime=gamma_regime,
        atm_iv=atm_iv,
        call_wall_dist_pct=call_dist,
        put_wall_dist_pct=put_dist,
    )

    # 表格排序：优先按行权价从低到高、再按 Call/Put
    enriched.sort(key=lambda r: (r.strike, 0 if r.right == "C" else 1))

    return OptionTableResponse(
        symbol=symbol.upper(),
        source=source,  # type: ignore[arg-type]
        available_expiries=available_expiries,
        selected_expiry=selected_expiry,
        summary=summary,
        contracts=enriched,
    )


def generate_demo_option_table(
    symbol: str,
    spot: float,
    requested_expiry: str = "nearest",
    option_budget_usd: float = 200.0,
) -> OptionTableResponse:
    """TWS 未连接时生成确定性演示期权表格（明确标记 source=demo）。"""

    now = datetime.now(timezone.utc)
    e0 = now.strftime("%Y%m%d")
    e1 = datetime.fromtimestamp(now.timestamp() + 86400 * 3, tz=timezone.utc).strftime("%Y%m%d")
    e2 = datetime.fromtimestamp(now.timestamp() + 86400 * 7, tz=timezone.utc).strftime("%Y%m%d")
    expiries = [e0, e1, e2]
    selected = requested_expiry if requested_expiry in expiries else e0

    step = 1.0 if spot < 100 else (2.5 if spot < 300 else 5.0)
    base_strike = round(spot / step) * step
    strikes = [round(base_strike + i * step, 2) for i in range(-6, 7)]

    dte = max(0, compute_dte(selected, now))
    t_factor = max(0.06, math.sqrt((dte + 0.35) / 252.0))
    base_iv = 0.24 if symbol.upper() in ("QQQ", "SPY", "AAPL", "MSFT") else 0.46

    rows: list[OptionContractRow] = []
    for idx, k in enumerate(strikes):
        moneyness = (k - spot) / max(spot, 1.0)
        iv = round(base_iv + abs(moneyness) * 0.4, 4)

        for right in ("C", "P"):
            intrinsic = max(0.0, spot - k) if right == "C" else max(0.0, k - spot)
            time_val = spot * iv * t_factor * 0.38 * math.exp(-((moneyness / 0.04) ** 2))
            mid = round(max(0.08, intrinsic + time_val), 2)
            spread = round(max(0.02, mid * 0.025), 2)
            bid = round(max(0.01, mid - spread / 2), 2)
            ask = round(mid + spread / 2, 2)

            # 模拟正股上方 +2~3 档 Call Wall、下方 -2 档 Put Wall
            dist_slots = idx - 6
            if right == "C":
                oi = 18500 if dist_slots == 2 else max(800, 7500 - abs(dist_slots - 1) * 1100)
                delta = round(1.0 / (1.0 + math.exp(moneyness * 35.0)), 3)
            else:
                oi = 16200 if dist_slots == -2 else max(700, 6800 - abs(dist_slots + 1) * 1000)
                delta = round(-1.0 / (1.0 + math.exp(-moneyness * 35.0)), 3)

            gamma = round(max(0.004, 0.055 * math.exp(-((moneyness / 0.022) ** 2))), 4)
            theta = round(-max(0.05, time_val * 0.45), 3)
            vol = int(oi * 0.32)

            rows.append(
                OptionContractRow(
                    symbol=symbol.upper(),
                    expiry=selected,
                    strike=k,
                    right=right,
                    bid=bid,
                    ask=ask,
                    mid=mid,
                    last=mid,
                    volume=vol,
                    open_interest=oi,
                    iv=iv,
                    delta=delta,
                    gamma=gamma,
                    theta=theta,
                )
            )

    return build_option_table_response(
        symbol=symbol,
        source="demo",
        spot=spot,
        available_expiries=expiries,
        selected_expiry=selected,
        raw_contracts=rows,
        option_budget_usd=option_budget_usd,
    )

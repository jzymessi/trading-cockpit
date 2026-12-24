"""日内 / 0DTE 末日期权策略引擎：待破位预告（ATR 测距）+ 正式信号评级 + 贴墙警告。"""

from __future__ import annotations

from ..models import KeyLevel, OptionContractRow, PreBreakoutAlert, StrategySignal
from ..services.market_service import compute_atr
from .base import StrategyContext


class Intraday0DTEStrategy:
    """日内 / 0DTE 末日期权策略：
    1) 扫描接近或触及 ORB高/低、盘前高 的点位，生成“待破位预告（未收线）”；
    2) 结合 VWAP、5mE9、期权墙空间与 Gamma 环境给出 A/B/C 信号评级、贴墙提醒与合约筛选。
    """

    strategy_id = "intraday_0dte_v1"
    strategy_name = "日内 / 0DTE 雷达信号"

    def evaluate(self, ctx: StrategyContext) -> StrategySignal:
        bars = ctx.bars.bars
        if not bars:
            return StrategySignal(
                strategy_id=self.strategy_id,
                strategy_name=self.strategy_name,
                bias="NEUTRAL",
                grade="C",
                headline="暂无 K 线数据，等待行情加载",
            )

        spot = bars[-1].close
        atr = compute_atr(bars, 14) or max(spot * 0.0025, 0.25)
        vwap_val = ctx.bars.vwap[-1].value if ctx.bars.vwap else None

        level_map = {lv.label: lv.price for lv in ctx.bars.key_levels}
        orb_high = level_map.get("ORB高")
        orb_low = level_map.get("ORB低")
        pm_high = level_map.get("盘前高") or level_map.get("前日高")
        atr_trail = level_map.get("5mATR跟")

        summary = ctx.options.summary if ctx.options else None
        gamma_regime = summary.gamma_regime if summary else "NEUTRAL"
        call_wall = summary.call_wall if summary else None
        put_wall = summary.put_wall if summary else None
        dte_hint = f"{summary.dte}D ATM" if summary else "0D ATM"

        def _is_near_wall(right: str, ref_price: float) -> bool:
            if right == "C" and call_wall:
                return ((call_wall - ref_price) / max(ref_price, 1e-6)) * 100.0 <= 0.45
            if right == "P" and put_wall:
                return ((ref_price - put_wall) / max(ref_price, 1e-6)) * 100.0 <= 0.45
            return False

        # 1) 生成待破位预告列表（未收线预警）
        pre_alerts: list[PreBreakoutAlert] = []
        up_triggers = [
            ("ORB上沿", orb_high),
            ("盘前高", pm_high),
        ]
        for name, trig in up_triggers:
            if trig is None:
                continue
            dist_atr = round(abs(trig - spot) / max(atr, 1e-6), 2)
            if dist_atr <= 2.2:
                touched = spot >= trig
                pre_alerts.append(
                    PreBreakoutAlert(
                        right="C",
                        trigger_name=name,
                        trigger_price=round(trig, 2),
                        status_tag="盘中触价·未收线" if touched else "逼近破位·观察",
                        distance_atr=dist_atr,
                        contract_hint=dte_hint,
                        stop_price=round(trig - atr * 1.5, 2),
                        near_wall=_is_near_wall("C", trig),
                    )
                )

        if orb_low is not None:
            dist_atr = round(abs(spot - orb_low) / max(atr, 1e-6), 2)
            if dist_atr <= 2.2:
                touched = spot <= orb_low
                pre_alerts.append(
                    PreBreakoutAlert(
                        right="P",
                        trigger_name="ORB下沿",
                        trigger_price=round(orb_low, 2),
                        status_tag="盘中破位·未收线" if touched else "逼近下沿·观察",
                        distance_atr=dist_atr,
                        contract_hint=dte_hint,
                        stop_price=round(orb_low + atr * 1.5, 2),
                        near_wall=_is_near_wall("P", orb_low),
                    )
                )
        pre_alerts.sort(key=lambda a: a.distance_atr)
        pre_alerts = pre_alerts[:2]

        # 2) 正式信号定性与评级
        above_vwap = vwap_val is not None and spot > vwap_val
        below_vwap = vwap_val is not None and spot < vwap_val
        break_orb_up = orb_high is not None and spot > orb_high
        break_orb_down = orb_low is not None and spot < orb_low

        bias = "NEUTRAL"
        grade = "C"
        headline = "区间震荡，等待 ORB 破位或回踩 VWAP 接力"
        target_right: str | None = None
        notes: list[str] = []
        stop_price = atr_trail

        if above_vwap and break_orb_up:
            bias = "BULLISH"
            grade = "A"
            target_right = "C"
            headline = "Call 顺势突破 ORB 上沿（站稳 VWAP）"
            stop_price = round(min(orb_high - atr * 0.8, atr_trail or (spot - atr * 1.5)), 2)
        elif below_vwap and break_orb_down:
            bias = "BEARISH"
            grade = "A"
            target_right = "P"
            headline = "Put 顺势跌破 ORB 下沿（压制于 VWAP 下）"
            stop_price = round(max(orb_low + atr * 0.8, atr_trail or (spot + atr * 1.5)), 2)
        elif above_vwap:
            bias = "BULLISH"
            grade = "B"
            target_right = "C"
            headline = "Call 顺势波段回踩接力（VWAP 上方）"
            stop_price = round(min(vwap_val - atr * 0.5, spot - atr * 1.4), 2) if vwap_val else atr_trail
        elif below_vwap:
            bias = "BEARISH"
            grade = "B"
            target_right = "P"
            headline = "Put 反抽受阻回落观察（VWAP 下方）"
            stop_price = round(max(vwap_val + atr * 0.5, spot + atr * 1.4), 2) if vwap_val else atr_trail

        near_wall = _is_near_wall(target_right, spot) if target_right else False
        if near_wall and grade == "A":
            grade = "B"

        execution_tags: list[str] = [dte_hint, "留尾50%"]
        if near_wall:
            execution_tags.append("⚠ 贴墙")
        if gamma_regime == "POSITIVE":
            execution_tags.append("+G 震荡偏高抛")
            notes.append("正 Gamma 环境：做市商高抛低吸倾向强，快进快出锁利、切忌追高。")
        elif gamma_regime == "NEGATIVE":
            execution_tags.append("-G 顺势放大")
            notes.append("负 Gamma 环境：波动易延续加速，顺势拿尾仓、严守正股止损。")

        if call_wall and target_right == "C":
            dist = ((call_wall - spot) / spot) * 100.0
            if near_wall:
                bias = "CAUTION"
                notes.append(f"贴近上方 Call Wall ({call_wall:.2f}，仅剩 +{dist:.2f}%)，谨防压制。")
            else:
                notes.append(f"上方 Call Wall {call_wall:.2f}（剩余空间 +{dist:.2f}%）。")
        if put_wall and target_right == "P":
            dist = ((spot - put_wall) / spot) * 100.0
            if near_wall:
                bias = "CAUTION"
                notes.append(f"贴近下方 Put Wall ({put_wall:.2f}，仅剩 -{dist:.2f}%)，谨防反抽。")
            else:
                notes.append(f"下方 Put Wall {put_wall:.2f}（剩余空间 -{dist:.2f}%）。")

        # 3) 筛选流动性最好、Delta 在 0.30~0.55 之间的候选末日/近月合约
        candidates: list[OptionContractRow] = []
        if ctx.options:
            pool = [
                c
                for c in ctx.options.contracts
                if (target_right is None or c.right == target_right)
                and c.mid is not None
                and c.mid > 0.05
                and (c.delta is None or 0.25 <= abs(c.delta) <= 0.60)
            ]
            pool.sort(
                key=lambda c: (
                    0 if c.liquidity_grade == "A" else (1 if c.liquidity_grade == "B" else 2),
                    c.spread_pct if c.spread_pct is not None else 999.0,
                    abs(abs(c.delta or 0.42) - 0.42),
                )
            )
            candidates = pool[:3]

        chart_levels: list[KeyLevel] = []
        if call_wall:
            chart_levels.append(KeyLevel(label="Call墙", price=call_wall, color="#ef4444", style="dashed"))
        if put_wall:
            chart_levels.append(KeyLevel(label="Put墙", price=put_wall, color="#22c55e", style="dashed"))
        if stop_price:
            chart_levels.append(KeyLevel(label="止损", price=stop_price, color="#10b981", style="dashed"))

        return StrategySignal(
            strategy_id=self.strategy_id,
            strategy_name=self.strategy_name,
            bias=bias,  # type: ignore[arg-type]
            grade=grade,  # type: ignore[arg-type]
            headline=headline,
            near_wall=near_wall,
            stop_price=stop_price,
            atr_5m=round(atr, 2),
            execution_tags=execution_tags,
            pre_alerts=pre_alerts,
            metrics={
                "spot": round(spot, 2),
                "vwap": round(vwap_val, 2) if vwap_val else None,
                "orb_high": orb_high,
                "orb_low": orb_low,
                "gamma_regime": gamma_regime,
                "atm_iv_pct": summary.atm_iv if summary else None,
            },
            action_notes=notes,
            candidate_contracts=candidates,
            chart_levels=chart_levels,
        )

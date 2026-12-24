"""盘面脉搏服务：聚合 QQQ 相对 VWAP 偏离、Mag7 科技七巨头广度与单边/震荡评分。"""

from __future__ import annotations

from ..models import MarketPulse
from .market_service import MarketService

MAG7_SYMBOLS = ("AAPL", "MSFT", "NVDA", "AMZN", "GOOG", "META", "TSLA")


def compute_market_pulse(market: MarketService) -> MarketPulse:
    qqq = market.get_bars("QQQ", "5m")
    qqq_price = qqq.last_price or 520.0
    qqq_bars = qqq.bars

    # 计算 QQQ 当日涨跌幅（对比当前交易日首根开盘或前收盘）
    if len(qqq_bars) >= 2:
        last_sess = qqq.vwap[-1].session if qqq.vwap else None
        day_open = next(
            (qqq_bars[i].open for i, v in enumerate(qqq.vwap) if v.session == last_sess),
            qqq_bars[0].open,
        )
        qqq_chg = round(((qqq_price - day_open) / max(day_open, 1e-6)) * 100.0, 2)
    else:
        qqq_chg = qqq.change_pct or 0.0

    vwap_val = qqq.vwap[-1].value if qqq.vwap else qqq_price
    vwap_dist_pct = round(((qqq_price - vwap_val) / max(vwap_val, 1e-6)) * 100.0, 2)

    mag7_up = 0
    leader_sym = "NVDA"
    leader_chg = -999.0

    for sym in MAG7_SYMBOLS:
        resp = market.get_bars(sym, "5m")
        bars = resp.bars
        if len(bars) >= 2 and resp.vwap:
            sess = resp.vwap[-1].session
            open_px = next(
                (bars[i].open for i, v in enumerate(resp.vwap) if v.session == sess),
                bars[0].open,
            )
            chg = round(((bars[-1].close - open_px) / max(open_px, 1e-6)) * 100.0, 2)
        else:
            chg = resp.change_pct or 0.0
        if chg > 0:
            mag7_up += 1
        if chg > leader_chg:
            leader_chg = chg
            leader_sym = sym

    # 综合脉搏打分 (-100 ~ +100)：VWAP 偏离 + Mag7 广度 + QQQ 日内涨幅
    breadth_score = ((mag7_up - 3.5) / 3.5) * 45.0
    vwap_score = max(-35.0, min(35.0, vwap_dist_pct * 45.0))
    trend_score = max(-20.0, min(20.0, qqq_chg * 15.0))
    score = int(round(breadth_score + vwap_score + trend_score))

    if score >= 35:
        regime = "单边多头"
    elif score <= -35:
        regime = "单边空头"
    elif score >= 12:
        regime = "震荡偏多"
    elif score <= -12:
        regime = "震荡偏空"
    else:
        regime = "窄幅震荡"

    # 离线模式估算 VIX 参考值；实盘接入 VIX 指数后可直接替换
    est_vix = round(max(12.5, min(32.0, 18.5 - qqq_chg * 1.4)), 1)

    return MarketPulse(
        source=qqq.source,
        qqq_price=round(qqq_price, 2),
        qqq_change_pct=qqq_chg,
        regime_label=regime,
        regime_score=score,
        vwap_dist_pct=vwap_dist_pct,
        vix=est_vix,
        mag7_up=mag7_up,
        mag7_total=len(MAG7_SYMBOLS),
        leader_symbol=leader_sym,
        leader_change_pct=round(leader_chg, 2),
    )

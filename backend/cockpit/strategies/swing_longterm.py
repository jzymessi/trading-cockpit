"""长线 8+1 白名单 120D 动量 + 波动率倒数配权 + 200SMA 3日确认状态机与 QQQ 前8核对服务。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import math
import re
from typing import Literal
import urllib.request

from ..models import (
    LongtermRankItem,
    LongtermRotationResponse,
    LongtermUniverseCheckResponse,
    PortfolioSnapshot,
)
from ..services.market_service import MarketService


DEFAULT_QQQ_TOP8_PLUS_TSM = (
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOG",
    "META",
    "AVGO",
    "TSLA",
    "TSM",
)

# 同公司双重股本归一（避免 GOOGL + GOOG 占两个名额）
DUAL_CLASS_CANONICAL = {
    "GOOGL": "GOOG",
    "BRK.B": "BRK-B",
}


def _annualized_vol_pct(closes: list[float], window: int = 60) -> float:
    if len(closes) < 5:
        return 30.0
    sample = closes[-(window + 1) :]
    rets: list[float] = []
    for i in range(1, len(sample)):
        if sample[i - 1] > 0:
            rets.append(math.log(sample[i] / sample[i - 1]))
    if len(rets) < 2:
        return 30.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return round(math.sqrt(var) * math.sqrt(252.0) * 100.0, 2)


def _next_quarterly_rebalance(today: date | None = None) -> tuple[str, int, bool]:
    """计算下一个季度换马日（1/4/7/10 月第一个周六）与倒计时天数。"""
    ref = today or date.today()
    candidates: list[date] = []
    for yr in (ref.year, ref.year + 1):
        for month in (1, 4, 7, 10):
            first_day = date(yr, month, 1)
            # weekday(): Monday=0 ... Saturday=5, Sunday=6
            offset = (5 - first_day.weekday()) % 7
            first_sat = first_day + timedelta(days=offset)
            candidates.append(first_sat)

    # 若刚过换马周末 3 天内，仍视为换马窗口期
    for cand in candidates:
        diff = (cand - ref).days
        if diff >= -2:
            due = -2 <= diff <= 7
            return cand.isoformat(), max(0, diff), due
    nxt = candidates[-1]
    return nxt.isoformat(), (nxt - ref).days, False


def _evaluate_qqq_regime(
    closes: list[float],
    sma200_by_time: dict[int, float],
    bar_times: list[int],
    qqq_dd_52w: float,
) -> tuple[
    Literal["BULL_RIGHT", "WATCH_BREAK", "WATCH_RECLAIM", "DEFENSE_SGOV", "GOLD_PIT"],
    str,
    str,
    int,
    int,
]:
    """按 v4.0 规则回溯 QQQ 200SMA 3 日收盘确认状态机。"""
    paired: list[tuple[float, float]] = []
    for t, c in zip(bar_times, closes):
        ma = sma200_by_time.get(t)
        if ma is not None and ma > 0:
            paired.append((c, ma))

    if not paired:
        return (
            "BULL_RIGHT",
            "牛市右侧 (1B+2B)",
            "牛市右侧运行（数据不足 200 日，默认按 120D 前 4 强 + 波动率倒数配权）。",
            0,
            0,
        )

    # 从最早有效 200MA 顺推状态：连续 3 日 < 200SMA * 0.985 退防空洞，连续 3 日 >= 200SMA 返场
    in_defense = paired[0][0] < paired[0][1] * 0.985
    below_streak = 0
    above_streak = 0
    for c, ma in paired:
        if c < ma * 0.985:
            below_streak += 1
        else:
            below_streak = 0

        if c >= ma:
            above_streak += 1
        else:
            above_streak = 0

        if not in_defense and below_streak >= 3:
            in_defense = True
        elif in_defense and above_streak >= 3:
            in_defense = False

    if in_defense:
        if qqq_dd_52w <= -20.0:
            return (
                "GOLD_PIT",
                "-20% 黄金坑抄底 (3D)",
                "深坑超跌触发（QQQ 距 52 周高点 ≤ -20%）：掏出 1/3 大头仓均分抄底超跌最深的 4 只无雷巨头，余 2/3 留守 SGOV。",
                below_streak,
                above_streak,
            )
        if 0 < above_streak < 3:
            return (
                "WATCH_RECLAIM",
                f"返场观察 ({above_streak}/3 天)",
                f"QQQ 已连续 {above_streak}/3 个交易日收盘站上 200SMA：继续持有 SGOV 观察，满 3 日确认后全额切回右侧 4 强。",
                below_streak,
                above_streak,
            )
        return (
            "DEFENSE_SGOV",
            "防空洞模式 (躺 SGOV)",
            "已确认跌破 200SMA 防守线：65% 大头仓全额防守 SGOV 吃美债利息，静待连续 3 日站稳 200SMA 返场或 -20% 黄金坑。",
            below_streak,
            above_streak,
        )

    if 0 < below_streak < 3:
        return (
            "WATCH_BREAK",
            f"破线预警 ({below_streak}/3 天)",
            f"QQQ 已连续 {below_streak}/3 日低于 200SMA 达 -1.5% 以上：暂保持右侧持仓，若满 3 日未收回将触发全仓退 SGOV。",
            below_streak,
            above_streak,
        )
    return (
        "BULL_RIGHT",
        "牛市右侧 (1B+2B)",
        "牛市右侧健康运行（QQQ 稳居 200SMA 上方）：按 120D 前 4 强 + 波动率倒数配权持有，每季度初 5 分钟优胜劣汰换马。",
        below_streak,
        above_streak,
    )


def fetch_qqq_top8_universe(
    current_universe: list[str],
    top_n: int = 8,
    fixed_tail: str = "TSM",
) -> LongtermUniverseCheckResponse:
    """从公开成分数据源核对 QQQ 权重前 8 大公司 + TSM，返回新旧名单 Diff。"""
    fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    clean_cur = [s.upper().strip() for s in current_universe if s.strip()]
    source = "slickcharts"
    note = "已拉取最新纳指100 (QQQ) 权重排名并自动合并双重股本（如 GOOGL/GOOG），末尾固定附带 TSM。"
    suggested: list[str] = []

    try:
        req = urllib.request.Request(
            "https://www.slickcharts.com/nasdaq100",
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        # 匹配 slickcharts 成分表中的 /symbol/XXXX 链接
        raw_syms = re.findall(r'href="/symbol/([A-Z0-9.\-]+)"', html)
        seen: set[str] = set()
        for raw in raw_syms:
            canon = DUAL_CLASS_CANONICAL.get(raw.upper(), raw.upper())
            if canon == fixed_tail or canon in seen:
                continue
            seen.add(canon)
            suggested.append(canon)
            if len(suggested) >= top_n:
                break
        if len(suggested) < top_n:
            raise ValueError("解析到的 QQQ 头部成分数量不足")
        suggested.append(fixed_tail)
    except Exception:
        source = "fallback"
        suggested = list(DEFAULT_QQQ_TOP8_PLUS_TSM)
        note = "当前网络无法直连外部成分源，已返回内置标准 QQQ 前 8 + TSM 参考池，你也可直接手动微调。"

    cur_set = set(clean_cur)
    sug_set = set(suggested)
    added = [s for s in suggested if s not in cur_set]
    removed = [s for s in clean_cur if s not in sug_set]
    if not added and not removed and source != "fallback":
        note = "核对完成：当前 8+1 白名单与最新 QQQ 市值前 8 + TSM 完全一致，无需改动。"

    return LongtermUniverseCheckResponse(
        source=source,
        fetched_at=fetched_at,
        current_universe=clean_cur,
        suggested_universe=suggested,
        added=added,
        removed=removed,
        note=note,
    )


def compute_longterm_rotation(
    *,
    market: MarketService,
    universe: tuple[str, ...] | list[str],
    portfolio: PortfolioSnapshot,
    excluded_symbols: tuple[str, ...] | list[str] = (),
    universe_updated_at: str | None = None,
    capital_base_override: float | None = None,
    large_bucket_ratio: float = 0.65,
    top_n: int = 4,
) -> LongtermRotationResponse:
    """计算 QQQ 200SMA 3日确认总闸 + 白名单 120D 动量排名、波动率倒数配权与黄金坑超跌榜。"""

    qqq_resp = market.get_bars("QQQ", "1D")
    qqq_closes = [b.close for b in qqq_resp.bars]
    qqq_times = [b.time for b in qqq_resp.bars]
    qqq_price = qqq_closes[-1] if qqq_closes else 500.0
    qqq_sma200 = (
        qqq_resp.sma200[-1].value
        if qqq_resp.sma200
        else (sum(qqq_closes) / len(qqq_closes) if qqq_closes else qqq_price)
    )
    qqq_high_52w = max(b.high for b in qqq_resp.bars[-252:]) if qqq_resp.bars else qqq_price
    qqq_above = qqq_price >= qqq_sma200
    qqq_dist = round(((qqq_price - qqq_sma200) / max(qqq_sma200, 1e-6)) * 100.0, 2)
    qqq_dd = round(((qqq_price - qqq_high_52w) / max(qqq_high_52w, 1e-6)) * 100.0, 2)

    retreat_price = round(qqq_sma200 * 0.985, 2)
    reclaim_price = round(qqq_sma200, 2)
    gold_pit_price = round(qqq_high_52w * 0.80, 2)

    sma200_map = {pt.time: pt.value for pt in qqq_resp.sma200}
    (
        regime_mode,
        regime_label,
        regime_advice,
        below_streak,
        above_streak,
    ) = _evaluate_qqq_regime(qqq_closes, sma200_map, qqq_times, qqq_dd)

    capital_base = (
        round(capital_base_override, 2)
        if capital_base_override is not None and capital_base_override > 0
        else round((portfolio.net_liquidation or 24000.0) * large_bucket_ratio, 2)
    )

    current_val_by_symbol: dict[str, float] = {}
    current_qty_by_symbol: dict[str, float] = {}
    for p in portfolio.positions:
        if p.sec_type == "STK":
            sym_u = p.symbol.upper()
            current_val_by_symbol[sym_u] = current_val_by_symbol.get(sym_u, 0.0) + (
                p.market_value or 0.0
            )
            current_qty_by_symbol[sym_u] = current_qty_by_symbol.get(sym_u, 0.0) + p.quantity

    sgov_current_usd = round(current_val_by_symbol.get("SGOV", 0.0), 2)
    excluded_set = {s.upper().strip() for s in excluded_symbols if s.strip()}
    clean_universe = list(dict.fromkeys(s.upper().strip() for s in universe if s.strip()))

    raw_rows: list[dict[str, object]] = []
    source = qqq_resp.source
    for sym in clean_universe:
        resp = market.get_bars(sym, "1D")
        closes = [b.close for b in resp.bars]
        if not closes:
            continue
        price = closes[-1]
        base_120 = closes[-121] if len(closes) > 120 else closes[0]
        ret_120 = round(((price - base_120) / max(base_120, 1e-6)) * 100.0, 2)
        vol_60 = _annualized_vol_pct(closes, 60)
        sma50 = resp.sma50[-1].value if resp.sma50 else price
        sma200 = resp.sma200[-1].value if resp.sma200 else price
        high_52w = max(b.high for b in resp.bars[-252:])
        dd_52w = round(((price - high_52w) / max(high_52w, 1e-6)) * 100.0, 2)
        raw_rows.append(
            {
                "symbol": sym,
                "price": round(price, 2),
                "ret_120": ret_120,
                "vol_60": vol_60,
                "above_sma50": price >= sma50,
                "above_sma200": price >= sma200,
                "dd_52w": dd_52w,
                "excluded": sym in excluded_set,
            }
        )

    # 1B：按 120D 涨幅排序；非排雷股中优先选站上 50SMA 的前 4 强，不足则顺延补齐
    raw_rows.sort(key=lambda r: float(r["ret_120"]), reverse=True)
    eligible_rows = [r for r in raw_rows if not bool(r["excluded"])]
    above_50_syms = [str(r["symbol"]) for r in eligible_rows if bool(r["above_sma50"])]
    right_top_syms = above_50_syms[:top_n]
    if len(right_top_syms) < top_n:
        for r in eligible_rows:
            s = str(r["symbol"])
            if s not in right_top_syms:
                right_top_syms.append(s)
            if len(right_top_syms) >= top_n:
                break

    # 3D 黄金坑超跌前 4 强：非排雷股中距 52W 高点跌幅最深的前 4 只
    pit_sorted = sorted(eligible_rows, key=lambda r: float(r["dd_52w"]))
    pit_top_syms = [str(r["symbol"]) for r in pit_sorted[:top_n]]

    # 2B：波动率倒数配权
    inv_vol_sum = sum(
        1.0 / max(float(r["vol_60"]), 5.0)
        for r in eligible_rows
        if str(r["symbol"]) in right_top_syms
    )

    is_bull_active = regime_mode in ("BULL_RIGHT", "WATCH_BREAK")
    is_gold_pit = regime_mode == "GOLD_PIT"
    is_defense = regime_mode in ("DEFENSE_SGOV", "WATCH_RECLAIM")

    if is_bull_active:
        sgov_target_weight_pct = 0.0
    elif is_gold_pit:
        sgov_target_weight_pct = 66.67
    else:
        sgov_target_weight_pct = 100.0
    sgov_target_usd = round(capital_base * (sgov_target_weight_pct / 100.0), 2)

    pit_each_weight = round(100.0 / 3.0 / max(len(pit_top_syms), 1), 2)
    pit_each_usd = round(capital_base / 3.0 / max(len(pit_top_syms), 1), 2)

    items: list[LongtermRankItem] = []
    for idx, r in enumerate(raw_rows, start=1):
        sym = str(r["symbol"])
        price = float(r["price"])
        is_excl = bool(r["excluded"])
        in_right_top = sym in right_top_syms
        in_pit_top = sym in pit_top_syms

        preview_w = (
            round(((1.0 / max(float(r["vol_60"]), 5.0)) / inv_vol_sum) * 100.0, 2)
            if (in_right_top and inv_vol_sum > 0)
            else 0.0
        )

        pit_w = pit_each_weight if in_pit_top else 0.0
        pit_usd = pit_each_usd if in_pit_top else 0.0
        pit_sh = int(round(pit_usd / price)) if (in_pit_top and price > 0) else 0

        if is_excl:
            sel = False
            weight = 0.0
            status_tag = "排雷禁用"
        elif is_bull_active:
            sel = in_right_top
            weight = preview_w if sel else 0.0
            if sel:
                pos_idx = right_top_syms.index(sym) + 1
                status_tag = f"入选 #{pos_idx}"
            elif not bool(r["above_sma50"]) and idx <= top_n:
                status_tag = "破50MA顺延"
            elif current_qty_by_symbol.get(sym, 0.0) > 0:
                status_tag = "弱势待换马"
            else:
                status_tag = "观察"
        elif is_gold_pit:
            sel = in_pit_top
            weight = pit_w if sel else 0.0
            if sel:
                pit_idx = pit_top_syms.index(sym) + 1
                status_tag = f"坑底1/3 #{pit_idx}"
            else:
                status_tag = "防守观望"
        else:
            # 防空洞 / 返场观察：目标全 SGOV，但标出返场预备 Top4 与坑底超跌备选
            sel = False
            weight = 0.0
            if in_right_top:
                pos_idx = right_top_syms.index(sym) + 1
                status_tag = f"返场预备 #{pos_idx}"
            elif in_pit_top and float(r["dd_52w"]) <= -20.0:
                pit_idx = pit_top_syms.index(sym) + 1
                status_tag = f"坑底备选 #{pit_idx}"
            elif not bool(r["above_sma50"]) and idx <= top_n:
                status_tag = "破50MA顺延"
            elif current_qty_by_symbol.get(sym, 0.0) > 0:
                status_tag = "待换马/退SGOV"
            else:
                status_tag = "观察"

        target_usd = round(capital_base * (weight / 100.0), 2)
        cur_usd = round(current_val_by_symbol.get(sym, 0.0), 2)
        cur_sh = round(current_qty_by_symbol.get(sym, 0.0), 2)
        delta_usd = round(target_usd - cur_usd, 2)
        target_sh = int(round(target_usd / price)) if (target_usd > 0 and price > 0) else 0
        delta_sh = int(round(target_sh - cur_sh))

        # 生成直观可执行动作标签
        if is_excl:
            action_label = f"清仓 -{int(round(cur_sh))}股" if cur_sh > 0 else "已排雷禁用"
        elif is_defense:
            if in_right_top and price > 0:
                preview_sh = int(round((capital_base * (preview_w / 100.0)) / price))
                action_label = f"返场预备 {preview_sh}股"
            elif cur_sh > 0:
                action_label = f"防守减/退 -{int(round(cur_sh))}股"
            else:
                action_label = "躺SGOV观望"
        else:
            if target_sh == 0 and cur_sh > 0:
                action_label = f"清仓 -{int(round(cur_sh))}股"
            elif target_sh == 0 and cur_sh == 0:
                action_label = "观望"
            elif abs(delta_usd) < max(250.0, capital_base * 0.025) or delta_sh == 0:
                action_label = f"持有不动 ({int(round(cur_sh))}股)"
            elif delta_sh > 0:
                prefix = "坑底买" if is_gold_pit else ("加仓" if cur_sh > 0 else "买入")
                action_label = f"{prefix} +{delta_sh}股"
            else:
                action_label = f"减仓 {delta_sh}股"

        items.append(
            LongtermRankItem(
                rank=idx,
                symbol=sym,
                price=price,
                return_120d_pct=float(r["ret_120"]),
                volatility_60d_pct=float(r["vol_60"]),
                above_sma50=bool(r["above_sma50"]),
                above_sma200=bool(r["above_sma200"]),
                drawdown_52w_pct=float(r["dd_52w"]),
                selected=sel,
                excluded=is_excl,
                status_tag=status_tag,
                is_pit_candidate=in_pit_top,
                pit_weight_pct=pit_w,
                pit_target_usd=pit_usd,
                pit_shares=pit_sh,
                target_weight_pct=weight,
                preview_weight_pct=preview_w,
                target_usd=target_usd,
                current_usd=cur_usd,
                delta_usd=delta_usd,
                current_shares=cur_sh,
                target_shares=target_sh,
                delta_shares=delta_sh,
                action_label=action_label,
            )
        )

    next_rebal_date, days_to_rebal, rebal_due = _next_quarterly_rebalance()

    return LongtermRotationResponse(
        source=source,
        qqq_price=round(qqq_price, 2),
        qqq_sma200=round(qqq_sma200, 2),
        qqq_above_sma200=qqq_above,
        qqq_dist_sma200_pct=qqq_dist,
        qqq_drawdown_52w_pct=qqq_dd,
        qqq_high_52w=round(qqq_high_52w, 2),
        retreat_price=retreat_price,
        reclaim_price=reclaim_price,
        gold_pit_price=gold_pit_price,
        consecutive_below_retreat=below_streak,
        consecutive_above_sma200=above_streak,
        regime_mode=regime_mode,
        regime_label=regime_label,
        regime_advice=regime_advice,
        capital_base_usd=capital_base,
        sgov_current_usd=sgov_current_usd,
        sgov_target_usd=sgov_target_usd,
        sgov_target_weight_pct=sgov_target_weight_pct,
        universe=clean_universe,
        excluded_symbols=sorted(excluded_set),
        universe_updated_at=universe_updated_at,
        next_rebalance_date=next_rebal_date,
        days_to_rebalance=days_to_rebal,
        rebalance_due=rebal_due,
        items=items,
    )

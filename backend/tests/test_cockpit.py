"""Trading Cockpit 只读安全守卫、期权表格、持仓匹配与 API 集成测试。"""

from __future__ import annotations

import ast
from pathlib import Path

from fastapi.testclient import TestClient

from cockpit.api.app import create_app
from cockpit.config import CockpitConfig
from cockpit.models import OpenOrderItem, OptionContractRow, PositionItem
from cockpit.services.option_table import build_option_table_response
from cockpit.services.portfolio_service import enrich_positions_with_orders


FORBIDDEN_ORDER_APIS = {
    "placeOrder",
    "cancelOrder",
    "reqGlobalCancel",
    "exerciseOptions",
}


def test_read_only_security_guard() -> None:
    """物理级安全守卫：禁止任何下单、撤单、行权接口调用。"""
    pkg_root = Path(__file__).resolve().parents[1] / "cockpit"
    for py_file in sorted(pkg_root.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ORDER_APIS:
                raise AssertionError(f"禁止调用写操作接口 {node.attr} ({py_file})")
            if isinstance(node, ast.Name) and node.id in FORBIDDEN_ORDER_APIS:
                raise AssertionError(f"禁止引用写操作接口 {node.id} ({py_file})")


def test_option_wall_and_contract_table() -> None:
    raw = [
        OptionContractRow(
            symbol="QQQ",
            expiry="20261218",
            strike=520.0,
            right="P",
            bid=1.10,
            ask=1.14,
            volume=500,
            open_interest=12000,
            iv=0.22,
            delta=-0.35,
            gamma=0.04,
        ),
        OptionContractRow(
            symbol="QQQ",
            expiry="20261218",
            strike=530.0,
            right="C",
            bid=0.95,
            ask=0.99,
            volume=600,
            open_interest=18000,
            iv=0.20,
            delta=0.38,
            gamma=0.05,
        ),
    ]
    resp = build_option_table_response(
        symbol="QQQ",
        source="demo",
        spot=525.0,
        available_expiries=["20261218"],
        selected_expiry="20261218",
        raw_contracts=raw,
        option_budget_usd=250.0,
    )
    assert resp.summary.call_wall == 530.0
    assert resp.summary.put_wall == 520.0
    assert resp.summary.gamma_regime == "POSITIVE"
    assert resp.contracts[0].liquidity_grade == "A"
    assert resp.contracts[1].suggested_qty == 2  # $250 // ($0.97 * 100) == 2


def test_portfolio_stop_order_matching_and_alerts() -> None:
    positions = [
        PositionItem(account="U1", symbol="TSLA", sec_type="STK", quantity=5, avg_cost=300.0),
        PositionItem(account="U1", symbol="NVDA", sec_type="STK", quantity=10, avg_cost=140.0),
    ]
    orders = [
        OpenOrderItem(
            order_id=101,
            symbol="TSLA",
            sec_type="STK",
            action="SELL",
            order_type="STP",
            total_quantity=5,
            aux_price=320.0,
            tif="GTC",
            status="Submitted",
        )
    ]
    enriched, missing = enrich_positions_with_orders(
        positions, orders, price_lookup={"TSLA": 360.0, "NVDA": 142.0}
    )
    assert missing == 1
    by_sym = {p.symbol: p for p in enriched}
    assert by_sym["TSLA"].has_stop_order is True
    assert by_sym["TSLA"].stop_price == 320.0
    assert "+2R" in (by_sym["TSLA"].risk_alert or "")
    assert by_sym["NVDA"].has_stop_order is False
    assert "未检测到 STP" in (by_sym["NVDA"].risk_alert or "")


def test_api_endpoints_offline_demo_mode(tmp_path: Path) -> None:
    cfg = CockpitConfig(data_dir=tmp_path)
    app = create_app(config=cfg)
    client = TestClient(app)

    h = client.get("/api/health")
    assert h.status_code == 200
    assert h.json()["read_only_enforced"] is True

    wl = client.get("/api/watchlist")
    assert wl.status_code == 200
    assert "QQQ" in wl.json()["intraday"]

    wl_put = client.put("/api/watchlist", json={"intraday": ["SPY", "NVDA"], "swing": ["PLTR"]})
    assert wl_put.status_code == 200
    assert wl_put.json()["intraday"] == ["SPY", "NVDA"]
    assert wl_put.json()["swing"] == ["PLTR"]
    assert client.get("/api/watchlist").json()["swing"] == ["PLTR"]

    bars = client.get("/api/bars?symbol=QQQ&timeframe=5m")
    assert bars.status_code == 200
    assert len(bars.json()["bars"]) > 50
    assert bars.json()["vwap"][0]["session"] is not None

    opt = client.get("/api/options/table?symbol=QQQ&expiry=nearest")
    assert opt.status_code == 200
    assert opt.json()["summary"]["call_wall"] is not None
    assert len(opt.json()["contracts"]) > 0

    pf = client.get("/api/portfolio")
    assert pf.status_code == 200
    assert len(pf.json()["positions"]) > 0

    sig = client.get("/api/strategies/intraday?symbol=QQQ&timeframe=5m")
    assert sig.status_code == 200
    assert sig.json()["strategy_id"] == "intraday_0dte_v1"
    assert sig.json()["grade"] in ("A", "B", "C")
    assert "pre_alerts" in sig.json()

    pulse = client.get("/api/market/pulse")
    assert pulse.status_code == 200
    assert pulse.json()["mag7_total"] == 7

    swing = client.get("/api/strategies/swing")
    assert swing.status_code == 200
    assert len(swing.json()["items"]) == 1
    assert swing.json()["items"][0]["symbol"] == "PLTR"

    lt = client.get("/api/strategies/longterm")
    assert lt.status_code == 200
    lt_data = lt.json()
    assert len(lt_data["items"]) == 9
    assert lt_data["regime_mode"] in (
        "BULL_RIGHT",
        "WATCH_BREAK",
        "WATCH_RECLAIM",
        "DEFENSE_SGOV",
        "GOLD_PIT",
    )
    assert lt_data["retreat_price"] > 0
    assert lt_data["gold_pit_price"] > 0
    assert lt_data["next_rebalance_date"]

    # 测试更新白名单与一票否决排雷持久化
    lt_put = client.put(
        "/api/strategies/longterm/universe",
        json={
            "universe": ["AAPL", "MSFT", "NVDA", "AMZN", "GOOG", "META", "AVGO", "TSLA", "TSM"],
            "excluded_symbols": ["NVDA"],
        },
    )
    assert lt_put.status_code == 200
    put_data = lt_put.json()
    assert put_data["excluded_symbols"] == ["NVDA"]
    nvda_row = next(it for it in put_data["items"] if it["symbol"] == "NVDA")
    assert nvda_row["excluded"] is True
    assert nvda_row["selected"] is False
    assert nvda_row["status_tag"] == "排雷禁用"


def test_swing_volman_bu_and_bopb_dual_core_and_spy_filter() -> None:
    """验证 1D 波段双核 (BU 紧贴蓄力盒 + 熊市 SPY 空头门控过滤) 信号生成与零越权安全。"""
    from cockpit.models import Bar
    from cockpit.strategies.swing_al_brooks import (
        collect_swing_chart_overlays,
        evaluate_swing_symbol,
    )

    base_ts = 1_700_000_000
    # 构造一段稳定上升通道 + 末端 4 根紧贴 20 日阻力下方的微振幅蓄力盒 (Volman BU)
    bull_bars: list[Bar] = []
    px = 100.0
    for idx in range(215):
        px += 0.35
        bull_bars.append(
            Bar(time=base_ts + idx * 86400, open=px - 0.6, high=px + 0.8, low=px - 0.9, close=px, volume=1e6)
        )
    res_hi = bull_bars[-1].high
    for offset in range(4):
        t = base_ts + (215 + offset) * 86400
        bull_bars.append(
            Bar(
                time=t,
                open=res_hi - 0.5,
                high=res_hi - 0.05,
                low=res_hi - 0.75,
                close=res_hi - 0.12,
                volume=8e5,
            )
        )

    item_bull = evaluate_swing_symbol("NVDA", bull_bars, spy_bear_dates=set())
    assert item_bull.stage2_ok is True
    assert item_bull.always_in == "BULL"
    assert item_bull.setup == "BU"
    assert item_bull.side == "LONG"
    assert item_bull.trigger_price is not None and item_bull.stop_price is not None
    assert item_bull.trigger_price > item_bull.stop_price

    markers, pre_trades = collect_swing_chart_overlays(bull_bars, is_daily=True, spy_bear_dates=set())
    assert any(m.label == "待BU" and m.position == "belowBar" for m in markers)
    assert len(pre_trades) == 0

    # 继续追加突破起飞 (15根推升使 20EMA 显著上移至入场价上方) + 随后收盘跌破 20EMA 触发止盈卖出
    trig_px = item_bull.trigger_price
    for step_i in range(1, 16):
        p_up = trig_px + step_i * 2.0
        bull_bars.append(
            Bar(
                time=bull_bars[-1].time + 86400,
                open=p_up - 0.8,
                high=p_up + 0.8,
                low=p_up - 1.0,
                close=p_up,
                volume=1.5e6,
            )
        )
    # 追加一根收盘跌破 20EMA 但远高于保本价的回调柱，触发趋势止盈卖出标注
    drop_px = trig_px + 8.0
    bull_bars.append(
        Bar(
            time=bull_bars[-1].time + 86400,
            open=drop_px + 5.0,
            high=drop_px + 5.2,
            low=drop_px - 0.3,
            close=drop_px,
            volume=1.2e6,
        )
    )
    closed_markers, closed_trades = collect_swing_chart_overlays(bull_bars, is_daily=True, spy_bear_dates=set())
    assert any(m.label == "BU" for m in closed_markers)
    assert any(m.label.startswith("+") and m.label.endswith("R") for m in closed_markers)
    assert len(closed_trades) >= 1
    assert closed_trades[0].status == "WIN"
    assert closed_trades[0].exit_price > closed_trades[0].entry_price
    assert len(closed_trades[0].stop_points) >= 2

    # 构造下跌趋势 + 4 根紧贴前低蓄力盒：当 SPY 走牛 (spy_bear_dates 为空) 时必须屏蔽空单；当 SPY 走熊时放行 SHORT BU
    bear_bars: list[Bar] = []
    px = 200.0
    for idx in range(215):
        px -= 0.35
        bear_bars.append(
            Bar(time=base_ts + idx * 86400, open=px + 0.6, high=px + 0.9, low=px - 0.8, close=px, volume=1e6)
        )
    sup_lo = bear_bars[-1].low
    for offset in range(4):
        t = base_ts + (215 + offset) * 86400
        bear_bars.append(
            Bar(
                time=t,
                open=sup_lo + 0.5,
                high=sup_lo + 0.75,
                low=sup_lo + 0.05,
                close=sup_lo + 0.12,
                volume=8e5,
            )
        )

    blocked_short = evaluate_swing_symbol("BA", bear_bars, spy_bear_dates=set())
    assert blocked_short.setup is None
    assert blocked_short.always_in == "WEAK"

    from cockpit.strategies.swing_al_brooks import _ny_date_str

    last_date = _ny_date_str(bear_bars[-1].time)
    allowed_short = evaluate_swing_symbol("BA", bear_bars, spy_bear_dates={last_date})
    assert allowed_short.setup == "BU"
    assert allowed_short.side == "SHORT"
    assert allowed_short.trigger_price is not None and allowed_short.stop_price is not None
    assert allowed_short.stop_price > allowed_short.trigger_price


def test_stop_monitor_trailing_overnight_and_bark_dispatch(tmp_path: Path) -> None:
    """验证 24h 移动止损追踪新高、防插针确认、Bark URL 规范化及 API 集成。"""
    from datetime import datetime, timezone
    from cockpit.models import StopMonitorRulePayload
    from cockpit.services.notifier import AlertNotifier, mask_bark_url, normalize_bark_push_endpoint
    from cockpit.services.stop_monitor import StopMonitorService, is_ib_order_protected_in_session

    # 1. Bark URL 规范化与脱敏
    ep, key = normalize_bark_push_endpoint("https://api.day.app/AbCdEf123456/")
    assert ep == "https://api.day.app/push"
    assert key == "AbCdEf123456"
    assert "AbC****456" in mask_bark_url("https://api.day.app/AbCdEf123456")

    # 2. IB 各时段保护判定
    assert is_ib_order_protected_in_session("TRAIL", False, "RTH") is True
    assert is_ib_order_protected_in_session("TRAIL", True, "PRE") is False
    assert is_ib_order_protected_in_session("TRAIL LIMIT", True, "PRE") is True
    assert is_ib_order_protected_in_session("TRAIL LIMIT", True, "OVERNIGHT") is False

    # 3. 移动止损新高上移 + 连续 2 次跌破防插针触发
    dispatched: list[tuple[str, str]] = []

    class _FakeNotifier(AlertNotifier):
        def dispatch(self, *, title: str, body: str, **kwargs):  # type: ignore[override]
            dispatched.append((title, body))
            return ["bark"], []

    svc = StopMonitorService(data_dir=tmp_path, notifier=_FakeNotifier())
    svc.upsert_manual_rule(
        StopMonitorRulePayload(
            symbol="TSLA",
            side="LONG",
            mode="TRAILING_PCT",
            trail_value=5.0,
            high_water_mark=400.0,
            confirm_ticks=2,
            cooldown_sec=300,
        )
    )

    t0 = datetime(2026, 12, 22, 3, 0, 0, tzinfo=timezone.utc)
    # 涨到 420 -> 最高价更新为 420，动态止损线上移到 399.0
    s1 = svc.run_once(now_utc=t0, override_quotes={"TSLA": (420.0, "OVERNIGHT")})
    assert s1.items[0].high_water_mark == 420.0
    assert s1.items[0].stop_price == 399.0
    assert len(dispatched) == 0

    # 第 1 次跌破到 398（未满 confirm_ticks=2，不报警）
    s2 = svc.run_once(now_utc=t0, override_quotes={"TSLA": (398.0, "OVERNIGHT")})
    assert s2.items[0].breach_count == 1
    assert s2.items[0].triggered is False
    assert len(dispatched) == 0

    # 第 2 次继续跌破到 397 -> 触发报警并发送 Bark
    s3 = svc.run_once(now_utc=t0, override_quotes={"TSLA": (397.0, "OVERNIGHT")})
    assert s3.items[0].triggered is True
    assert len(dispatched) == 1
    assert "TSLA" in dispatched[0][0]
    assert len(s3.active_alerts) == 1

    # 确认静默
    s4 = svc.acknowledge_alert()
    assert len(s4.active_alerts) == 0

    # 4. API 端点冒烟测试
    cfg = CockpitConfig(data_dir=tmp_path)
    app = create_app(config=cfg)
    client = TestClient(app)
    r_get = client.get("/api/stop-monitor")
    assert r_get.status_code == 200
    assert "config" in r_get.json()


def test_gist_sync_desensitized_push_and_pull(tmp_path: Path) -> None:
    """验证私有 Gist 推送严格脱敏（不含密钥/Bark）且远端拉取可热更新并保留更高 HWM。"""
    from cockpit.models import StopMonitorConfigUpdatePayload, StopMonitorRulePayload
    from cockpit.services.gist_sync import GistSyncClient, sanitize_rules_for_sync
    from cockpit.services.stop_monitor import StopMonitorService

    stored_payload: dict[str, object] = {}

    class _FakeGistClient(GistSyncClient):
        def push_rules(self, *, token: str, gist_id: str, rules, alert_24h: bool = True):  # type: ignore[override]
            clean = sanitize_rules_for_sync(rules)
            # 确认推送数据绝不包含敏感字段
            raw_text = str(clean)
            assert "secret-bark-key" not in raw_text
            assert "ghp_secret_token" not in raw_text
            stored_payload["rules"] = clean
            stored_payload["alert_24h"] = alert_24h
            stored_payload["updated_at"] = "2026-12-22T07:00:00Z"
            return "gist_private_123456", "2026-12-22T07:00:00Z"

        def pull_rules(self, *, token: str, gist_id: str):  # type: ignore[override]
            return dict(stored_payload)

    local_dir = tmp_path / "local"
    remote_dir = tmp_path / "remote"
    fake_gist = _FakeGistClient()

    local_svc = StopMonitorService(data_dir=local_dir, gist_client=fake_gist)
    local_svc.update_config(
        StopMonitorConfigUpdatePayload(
            bark_url="https://api.day.app/secret-bark-key",
            gist_token="ghp_secret_token_999999",
        )
    )
    local_svc.upsert_manual_rule(
        StopMonitorRulePayload(
            symbol="NVDA",
            side="LONG",
            mode="TRAILING_PCT",
            trail_value=4.0,
            high_water_mark=150.0,
        )
    )
    push_res = local_svc.push_to_gist()
    assert push_res.ok is True
    assert push_res.gist_id == "gist_private_123456"
    assert push_res.synced_count == 1

    # 远端 Mac 无需 TWS，仅凭 Gist 拉取即可热更新并接管盯盘
    remote_svc = StopMonitorService(data_dir=remote_dir, gist_client=fake_gist, remote_pull_mode=True)
    remote_svc.update_config(
        StopMonitorConfigUpdatePayload(
            gist_token="ghp_secret_token_999999",
            gist_id="gist_private_123456",
        )
    )
    pull_res = remote_svc.pull_from_gist(run_check=False)
    assert pull_res.ok is True
    assert pull_res.synced_count == 1
    snap = remote_svc.run_once(override_quotes={"NVDA": (148.0, "OVERNIGHT")})
    assert len(snap.items) == 1
    assert snap.items[0].symbol == "NVDA"
    assert snap.items[0].high_water_mark == 150.0
    assert snap.items[0].stop_price == 144.0


def test_classic_long_swing_strategies_pullback_combo_a_combo_b() -> None:
    """验证 3 套纯做多经典 1D 波段引擎（pullback / combo_a / combo_b）信号、半仓止盈与 API 透传。"""
    from cockpit.models import Bar
    from cockpit.strategies.swing_al_brooks import (
        collect_swing_chart_overlays,
        evaluate_swing_symbol,
    )

    base_ts = 1_700_000_000
    bars: list[Bar] = []
    px = 100.0
    # 210 根稳定上升趋势（确保 50SMA > 200SMA 且向上）
    for idx in range(210):
        px += 0.4
        bars.append(
            Bar(
                time=base_ts + idx * 86400,
                open=px - 0.6,
                high=px + 0.9,
                low=px - 0.8,
                close=px,
                volume=1_000_000,
            )
        )
    # 连续 3 根回踩贴近 20EMA 后收出强阳线企稳（触发 PB20）
    peak = px
    for step in (1.8, 3.2, 4.0):
        c = peak - step
        bars.append(
            Bar(
                time=bars[-1].time + 86400,
                open=c + 0.6,
                high=c + 0.9,
                low=c - 0.6,
                close=c,
                volume=900_000,
            )
        )
    # 企稳转强阳线站回 20EMA 上方
    rebound_c = peak - 1.2
    bars.append(
        Bar(
            time=bars[-1].time + 86400,
            open=peak - 3.6,
            high=rebound_c + 0.2,
            low=peak - 3.8,
            close=rebound_c,
            volume=1_200_000,
        )
    )
    # 随后强势拉升触发 +2R 半仓止盈，再跌破 20EMA 全平
    for k in range(1, 14):
        up = rebound_c + k * 2.2
        bars.append(
            Bar(
                time=bars[-1].time + 86400,
                open=up - 0.7,
                high=up + 0.9,
                low=up - 0.9,
                close=up,
                volume=1_300_000,
            )
        )
    # 回调收盘跌破 20EMA
    bars.append(
        Bar(
            time=bars[-1].time + 86400,
            open=rebound_c + 12.0,
            high=rebound_c + 12.5,
            low=rebound_c + 4.0,
            close=rebound_c + 4.5,
            volume=1_400_000,
        )
    )

    for strat in ("pullback", "combo_a", "combo_b"):
        markers, trades = collect_swing_chart_overlays(
            bars, is_daily=True, strategy_id=strat  # type: ignore[arg-type]
        )
        assert len(trades) >= 1
        assert any(m.label in ("回20", "回50", "旗形", "超跌") for m in markers)
        if strat in ("pullback", "combo_a"):
            assert any(m.label == "半+2R" for m in markers)
        else:
            assert any(m.label == "超跌" for m in markers)
        item = evaluate_swing_symbol("NVDA", bars, strategy_id=strat)  # type: ignore[arg-type]
        assert item.symbol == "NVDA"


def test_stop_monitor_rejects_demo_stale_delayed_and_duplicate_quotes(tmp_path: Path) -> None:
    """验证 P0#1：演示/缓存/延迟/过期/同时间戳重复报价不得污染 HWM 或累加破线计数。"""
    from datetime import datetime, timezone
    from cockpit.models import StopMonitorRulePayload
    from cockpit.services.notifier import AlertNotifier
    from cockpit.services.stop_monitor import QuoteSample, StopMonitorService

    dispatched: list[tuple[str, str]] = []

    class _FakeNotifier(AlertNotifier):
        def dispatch(self, *, title: str, body: str, **kwargs):  # type: ignore[override]
            dispatched.append((title, body))
            return ["bark"], []

    svc = StopMonitorService(data_dir=tmp_path, notifier=_FakeNotifier(), max_quote_age_sec=180)
    svc.upsert_manual_rule(
        StopMonitorRulePayload(
            symbol="TSLA",
            side="LONG",
            mode="TRAILING_PCT",
            trail_value=5.0,
            high_water_mark=400.0,  # 止损线 = 380.0
            confirm_ticks=2,
            cooldown_sec=60,
        )
    )

    t0 = datetime(2026, 12, 23, 2, 0, 0, tzinfo=timezone.utc)
    ts_now = int(t0.timestamp())

    # 1. demo / cache 报价直接拒绝（不更新 HWM，不破线）
    s_demo = svc.run_once(
        now_utc=t0,
        override_quotes={"TSLA": QuoteSample(price=999.0, session="OVERNIGHT", source="demo", quote_ts=ts_now)},
    )
    assert s_demo.items[0].quote_status == "UNAVAILABLE"
    assert s_demo.items[0].high_water_mark == 400.0
    assert s_demo.items[0].breach_count == 0

    # 2. 延迟报价拒绝
    s_delayed = svc.run_once(
        now_utc=t0,
        override_quotes={
            "TSLA": QuoteSample(price=370.0, session="OVERNIGHT", source="ibkr", quote_ts=ts_now, is_delayed=True)
        },
    )
    assert s_delayed.items[0].quote_status == "DELAYED"
    assert s_delayed.items[0].breach_count == 0

    # 3. 超过 180 秒的陈旧报价拒绝
    s_stale = svc.run_once(
        now_utc=t0,
        override_quotes={
            "TSLA": QuoteSample(price=370.0, session="OVERNIGHT", source="longbridge", quote_ts=ts_now - 300)
        },
    )
    assert s_stale.items[0].quote_status == "STALE"
    assert s_stale.items[0].breach_count == 0

    # 4. 第 1 笔合格实时破线报价 -> breach_count = 1
    s_live1 = svc.run_once(
        now_utc=t0,
        override_quotes={
            "TSLA": QuoteSample(price=375.0, session="OVERNIGHT", source="longbridge", quote_ts=ts_now - 10)
        },
    )
    assert s_live1.items[0].quote_status == "LIVE"
    assert s_live1.items[0].breach_count == 1
    assert s_live1.items[0].triggered is False

    # 5. 重复轮询同一时间戳旧成交 -> DUPLICATE，不得累加到 2 也不得触发告警
    s_dup = svc.run_once(
        now_utc=t0,
        override_quotes={
            "TSLA": QuoteSample(price=375.0, session="OVERNIGHT", source="longbridge", quote_ts=ts_now - 10)
        },
    )
    assert s_dup.items[0].quote_status == "DUPLICATE"
    assert s_dup.items[0].breach_count == 1
    assert s_dup.items[0].triggered is False
    assert len(dispatched) == 0

    # 6. 新一笔合格实时破线报价 -> breach_count = 2，触发告警
    s_live2 = svc.run_once(
        now_utc=t0,
        override_quotes={
            "TSLA": QuoteSample(price=374.0, session="OVERNIGHT", source="longbridge", quote_ts=ts_now - 2)
        },
    )
    assert s_live2.items[0].quote_status == "LIVE"
    assert s_live2.items[0].breach_count == 2
    assert s_live2.items[0].triggered is True
    assert len(dispatched) == 1


def test_portfolio_stop_order_strict_matching_and_partial_coverage() -> None:
    """验证 P0#2：严格按账户/合约/平仓方向/有效状态/剩余数量匹配止损单并区分部分保护。"""
    positions = [
        PositionItem(account="U1", symbol="AAPL", sec_type="STK", con_id=265598, quantity=100, avg_cost=200.0),
        PositionItem(account="U1", symbol="MSFT", sec_type="STK", con_id=272093, quantity=100, avg_cost=400.0),
        PositionItem(account="U1", symbol="NVDA", sec_type="STK", con_id=4815747, quantity=50, avg_cost=120.0),
    ]
    orders = [
        # 错误 1：方向反了（多单配 BUY）
        OpenOrderItem(
            order_id=1, account="U1", symbol="AAPL", sec_type="STK", con_id=265598,
            action="BUY", order_type="STP", total_quantity=100, aux_price=210.0, status="Submitted",
        ),
        # 错误 2：另一个账户
        OpenOrderItem(
            order_id=2, account="U2", symbol="AAPL", sec_type="STK", con_id=265598,
            action="SELL", order_type="STP", total_quantity=100, aux_price=190.0, status="Submitted",
        ),
        # 错误 3：证券类型不同（OPT）
        OpenOrderItem(
            order_id=3, account="U1", symbol="AAPL", sec_type="OPT", con_id=999999,
            action="SELL", order_type="STP", total_quantity=100, aux_price=5.0, status="Submitted",
        ),
        # 错误 4：已撤单
        OpenOrderItem(
            order_id=4, account="U1", symbol="AAPL", sec_type="STK", con_id=265598,
            action="SELL", order_type="STP", total_quantity=100, aux_price=190.0, status="Cancelled",
        ),
        # MSFT：仅覆盖 40/100 股 -> PARTIAL
        OpenOrderItem(
            order_id=5, account="U1", symbol="MSFT", sec_type="STK", con_id=272093,
            action="SELL", order_type="STP", total_quantity=40, remaining_quantity=40, aux_price=385.0, status="Submitted",
        ),
        # NVDA：两笔有效单合计 50 股 -> FULL
        OpenOrderItem(
            order_id=6, account="U1", symbol="NVDA", sec_type="STK", con_id=4815747,
            action="SELL", order_type="STP", total_quantity=20, remaining_quantity=20, aux_price=112.0, status="Submitted",
        ),
        OpenOrderItem(
            order_id=7, account="U1", symbol="NVDA", sec_type="STK", con_id=4815747,
            action="SELL", order_type="STP", total_quantity=30, remaining_quantity=30, aux_price=114.0, status="PreSubmitted",
        ),
    ]
    enriched, missing = enrich_positions_with_orders(
        positions, orders, price_lookup={"AAPL": 205.0, "MSFT": 405.0, "NVDA": 125.0}
    )
    by_sym = {p.symbol: p for p in enriched}

    # AAPL 4 张错误单全部被排除 -> NONE
    assert by_sym["AAPL"].stop_coverage_status == "NONE"
    assert by_sym["AAPL"].has_stop_order is False
    # MSFT 仅 40/100 -> PARTIAL 且计入 missing_stop_count
    assert by_sym["MSFT"].stop_coverage_status == "PARTIAL"
    assert by_sym["MSFT"].stop_covered_qty == 40.0
    assert "60" in (by_sym["MSFT"].risk_alert or "")
    # NVDA 两单合计 50/50 -> FULL
    assert by_sym["NVDA"].stop_coverage_status == "FULL"
    assert by_sym["NVDA"].stop_covered_qty == 50.0
    assert missing == 2


def test_stop_monitor_alert_distinguishes_ib_protection_and_short_side(tmp_path: Path) -> None:
    """验证 P0#3：常规盘已有 IB 整仓/部分保护与无保护时的告警文案严格区分，且空头显示正确符号。"""
    from datetime import datetime, timezone
    from cockpit.services.notifier import AlertNotifier
    from cockpit.services.stop_monitor import QuoteSample, StopMonitorService

    dispatched: list[tuple[str, str]] = []

    class _FakeNotifier(AlertNotifier):
        def dispatch(self, *, title: str, body: str, **kwargs):  # type: ignore[override]
            dispatched.append((title, body))
            return ["bark"], []

    class _FakeIB:
        is_connected = True

        def __init__(self, positions: list[PositionItem], orders: list[OpenOrderItem]) -> None:
            self._positions = positions
            self._orders = orders

        def get_positions(self) -> list[PositionItem]:
            return self._positions

        def get_open_orders(self) -> list[OpenOrderItem]:
            return self._orders

    # 1. 常规盘整仓保护：提示先核对成交，切勿重复平仓
    ib_full = _FakeIB(
        positions=[PositionItem(account="U1", symbol="AAPL", sec_type="STK", con_id=1, quantity=100, avg_cost=200.0)],
        orders=[
            OpenOrderItem(
                order_id=11, account="U1", symbol="AAPL", sec_type="STK", con_id=1,
                action="SELL", order_type="STP", total_quantity=100, aux_price=195.0, status="Submitted",
            )
        ],
    )
    svc_full = StopMonitorService(data_dir=tmp_path / "full", ib=ib_full, notifier=_FakeNotifier())  # type: ignore[arg-type]
    svc_full.update_config({"default_confirm_ticks": 1}) if False else None
    t_rth = datetime(2026, 12, 23, 15, 30, 0, tzinfo=timezone.utc)  # 10:30 ET (RTH)
    ts_rth = int(t_rth.timestamp())

    svc_full.run_once(
        now_utc=t_rth,
        override_quotes={"AAPL": QuoteSample(price=194.0, session="RTH", source="longbridge", quote_ts=ts_rth - 5)},
    )
    snap_full = svc_full.run_once(
        now_utc=t_rth,
        override_quotes={"AAPL": QuoteSample(price=193.5, session="RTH", source="longbridge", quote_ts=ts_rth - 1)},
    )
    assert len(snap_full.active_alerts) == 1
    ev_full = snap_full.active_alerts[0]
    assert ev_full.ib_protected_now is True
    assert ev_full.coverage_status == "FULL"
    assert "切勿直接重复手动平仓" in ev_full.message
    assert "不自动触发" not in ev_full.message

    # 2. 常规盘部分保护（空头仓位）：提示裸露股数、≥ 符号与买回平空
    ib_part = _FakeIB(
        positions=[PositionItem(account="U1", symbol="TSLA", sec_type="STK", con_id=2, quantity=-50, avg_cost=300.0)],
        orders=[
            OpenOrderItem(
                order_id=12, account="U1", symbol="TSLA", sec_type="STK", con_id=2,
                action="BUY", order_type="STP", total_quantity=20, remaining_quantity=20, aux_price=310.0, status="Submitted",
            )
        ],
    )
    svc_part = StopMonitorService(data_dir=tmp_path / "part", ib=ib_part, notifier=_FakeNotifier())  # type: ignore[arg-type]
    svc_part.run_once(
        now_utc=t_rth,
        override_quotes={"TSLA": QuoteSample(price=311.0, session="RTH", source="longbridge", quote_ts=ts_rth - 5)},
    )
    snap_part = svc_part.run_once(
        now_utc=t_rth,
        override_quotes={"TSLA": QuoteSample(price=312.0, session="RTH", source="longbridge", quote_ts=ts_rth - 1)},
    )
    assert len(snap_part.active_alerts) == 1
    ev_part = snap_part.active_alerts[0]
    assert ev_part.ib_protected_now is True
    assert ev_part.coverage_status == "PARTIAL"
    assert "≥" in ev_part.message
    assert "买回平空" in ev_part.message
    assert "30" in ev_part.message





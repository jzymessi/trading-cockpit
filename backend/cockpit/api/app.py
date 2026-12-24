"""Trading Cockpit 本地只读 FastAPI 服务。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import json
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from ..config import CockpitConfig, load_config
from ..ib.client import IBReadOnlyClient
from ..providers.longbridge_client import LongbridgeMarketClient
from ..models import (
    BarsResponse,
    GistSyncResult,
    HealthStatus,
    LongtermRotationResponse,
    LongtermUniverseCheckResponse,
    LongtermUniverseUpdatePayload,
    MarketPulse,
    OptionTableResponse,
    PortfolioSnapshot,
    StopMonitorConfigUpdatePayload,
    StopMonitorRulePayload,
    StopMonitorSnapshot,
    StrategySignal,
    SwingRadarResponse,
    WatchlistResponse,
    WatchlistUpdatePayload,
)
from ..services.market_pulse import compute_market_pulse
from ..services.market_service import DEMO_BASE_PRICES, MarketService
from ..services.option_table import build_option_table_response, generate_demo_option_table
from ..services.portfolio_service import PortfolioService
from ..services.stop_monitor import StopMonitorService
from ..strategies.base import StrategyContext
from ..strategies.intraday_0dte import Intraday0DTEStrategy
from ..strategies.swing_al_brooks import scan_swing_radar
from ..strategies.swing_longterm import (
    compute_longterm_rotation,
    fetch_qqq_top8_universe,
)


class TWSConnectPayload(BaseModel):
    host: str = "127.0.0.1"
    port: int = 7496


def create_app(config: CockpitConfig | None = None, ib_client: IBReadOnlyClient | None = None) -> FastAPI:
    cfg = config or load_config()
    ib = ib_client or IBReadOnlyClient(host=cfg.tws_host, port=cfg.tws_port, client_id=cfg.tws_client_id)
    lb = LongbridgeMarketClient()
    market = MarketService(ib=ib, data_dir=cfg.data_dir, longbridge=lb)
    portfolio_svc = PortfolioService(ib=ib, market=market)
    stop_monitor = StopMonitorService(
        data_dir=cfg.data_dir,
        ib=ib,
        longbridge=lb,
        market=market,
    )
    intraday_strategy = Intraday0DTEStrategy()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        stop_monitor.start()
        try:
            yield
        finally:
            stop_monitor.stop()
            ib.disconnect()

    app = FastAPI(
        title="Trading Cockpit Local API",
        version="0.1.0",
        description="本地只读 IBKR 交易驾驶舱 API（K线、0DTE期权表格、持仓风控与可插拔策略引擎）。",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Content-Type"],
    )

    watchlist_file = cfg.data_dir / "watchlist.json"
    cached_pos_symbols: list[str] = []

    def _load_custom_watchlist() -> dict[str, object]:
        base: dict[str, object] = {
            "intraday": list(cfg.intraday_symbols),
            "swing": list(cfg.swing_symbols),
            "longterm": list(cfg.longterm_universe),
            "longterm_excluded": [],
            "longterm_updated_at": None,
        }
        if watchlist_file.is_file():
            try:
                raw = json.loads(watchlist_file.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if isinstance(raw.get("intraday"), list):
                        base["intraday"] = [
                            str(s).upper().strip() for s in raw["intraday"] if str(s).strip()
                        ]
                    if isinstance(raw.get("swing"), list):
                        base["swing"] = [
                            str(s).upper().strip() for s in raw["swing"] if str(s).strip()
                        ]
                    if isinstance(raw.get("longterm"), list) and raw["longterm"]:
                        base["longterm"] = list(
                            dict.fromkeys(
                                str(s).upper().strip() for s in raw["longterm"] if str(s).strip()
                            )
                        )
                    if isinstance(raw.get("longterm_excluded"), list):
                        base["longterm_excluded"] = list(
                            dict.fromkeys(
                                str(s).upper().strip()
                                for s in raw["longterm_excluded"]
                                if str(s).strip()
                            )
                        )
                    if isinstance(raw.get("longterm_updated_at"), str):
                        base["longterm_updated_at"] = raw["longterm_updated_at"]
            except Exception:
                pass
        return base

    def _save_watchlist_state(data: dict[str, object]) -> dict[str, object]:
        watchlist_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data

    def _save_custom_watchlist(intraday: list[str], swing: list[str]) -> dict[str, object]:
        cur = _load_custom_watchlist()
        cur["intraday"] = list(dict.fromkeys(s.upper().strip() for s in intraday if s.strip()))
        cur["swing"] = list(dict.fromkeys(s.upper().strip() for s in swing if s.strip()))
        return _save_watchlist_state(cur)

    @app.get("/api/health", response_model=HealthStatus)
    def health() -> HealthStatus:
        connected = ib.is_connected
        lb_ready = lb.is_ready
        if connected and lb_ready:
            msg = "长桥实时正股 + TWS 实盘期权/持仓 双通道就绪（只读安全）"
        elif lb_ready:
            msg = "长桥实时正股已就绪（TWS 未连接）"
        elif connected:
            msg = "已连接 TWS（只读安全模式）"
        else:
            msg = ib.last_error or "未连接 TWS / 长桥，当前展示离线演示数据"
        return HealthStatus(
            ok=True,
            tws_connected=connected,
            tws_host=ib.host,
            tws_port=ib.port,
            read_only_enforced=True,
            mode="LIVE_TWS" if (connected or lb_ready) else "DEMO_OFFLINE",
            message=msg,
        )

    @app.post("/api/tws/connect", response_model=HealthStatus)
    def connect_tws(payload: TWSConnectPayload) -> HealthStatus:
        ib.connect(host=payload.host, port=payload.port, timeout=4.0)
        return health()

    @app.post("/api/tws/disconnect", response_model=HealthStatus)
    def disconnect_tws() -> HealthStatus:
        ib.disconnect()
        return health()

    @app.get("/api/watchlist", response_model=WatchlistResponse)
    def get_watchlist() -> WatchlistResponse:
        nonlocal cached_pos_symbols
        snap = portfolio_svc.get_snapshot()
        cached_pos_symbols = list(dict.fromkeys(p.symbol for p in snap.positions if p.sec_type == "STK"))
        custom = _load_custom_watchlist()
        return WatchlistResponse(
            intraday=list(custom["intraday"]),  # type: ignore[arg-type]
            swing=list(custom["swing"]),  # type: ignore[arg-type]
            longterm=list(custom["longterm"]),  # type: ignore[arg-type]
            positions=cached_pos_symbols,
        )

    @app.put("/api/watchlist", response_model=WatchlistResponse)
    def update_watchlist(payload: WatchlistUpdatePayload) -> WatchlistResponse:
        saved = _save_custom_watchlist(payload.intraday, payload.swing)
        return WatchlistResponse(
            intraday=list(saved["intraday"]),  # type: ignore[arg-type]
            swing=list(saved["swing"]),  # type: ignore[arg-type]
            longterm=list(saved["longterm"]),  # type: ignore[arg-type]
            positions=cached_pos_symbols,
        )

    @app.get("/api/search")
    def search_symbols(q: str = Query(min_length=1, max_length=20)) -> list[dict[str, str]]:
        query = q.strip().upper()
        if ib.is_connected:
            hits = ib.search_symbols(query)
            if hits:
                return hits
        known = sorted(set(DEMO_BASE_PRICES.keys()) | set(cfg.longterm_universe))
        matches = [{"symbol": s, "exchange": "SMART", "currency": "USD"} for s in known if query in s]
        if not matches and query.isalpha():
            matches.append({"symbol": query, "exchange": "SMART", "currency": "USD"})
        return matches[:10]

    @app.get("/api/quote")
    def get_realtime_quote(
        symbol: str = Query(default="QQQ", min_length=1, max_length=16),
    ) -> dict[str, object]:
        sym = symbol.upper().strip()
        # TWS 已连接时优先走 IB 实时（0延迟）；未连 TWS 时自动走长桥
        if ib.is_connected:
            live_px = ib.get_realtime_stock_price(sym)
            if live_px is not None:
                return {"symbol": sym, "price": round(live_px, 2), "source": "ibkr"}
        if lb.is_ready:
            lb_px = lb.get_realtime_price(sym)
            if lb_px is not None:
                return {"symbol": sym, "price": round(lb_px, 2), "source": "longbridge"}
        return {"symbol": sym, "price": None, "source": "demo"}

    @app.get("/api/market/pulse", response_model=MarketPulse)
    def get_market_pulse() -> MarketPulse:
        return compute_market_pulse(market)

    @app.get("/api/bars", response_model=BarsResponse)
    def get_bars(
        symbol: str = Query(default="QQQ", min_length=1, max_length=16),
        timeframe: str = Query(default="5m"),
        swing_strategy: str = Query(default="combo_a"),
    ) -> BarsResponse:
        return market.get_bars(symbol=symbol, timeframe=timeframe, swing_strategy=swing_strategy)

    @app.get("/api/options/table", response_model=OptionTableResponse)
    def get_option_table(
        symbol: str = Query(default="QQQ", min_length=1, max_length=16),
        expiry: str = Query(default="nearest"),
        budget: float = Query(default=200.0, ge=20.0, le=50000.0),
    ) -> OptionTableResponse:
        sym = symbol.upper().strip()
        spot, _ = market.get_spot_price(sym)
        if ib.is_connected:
            try:
                expiries, selected, raw = ib.get_option_chain_table(
                    symbol=sym, spot=spot, requested_expiry=expiry
                )
                return build_option_table_response(
                    symbol=sym,
                    source="ibkr",
                    spot=spot,
                    available_expiries=expiries,
                    selected_expiry=selected,
                    raw_contracts=raw,
                    option_budget_usd=budget,
                )
            except Exception:
                pass
        return generate_demo_option_table(
            symbol=sym, spot=spot, requested_expiry=expiry, option_budget_usd=budget
        )

    @app.get("/api/portfolio", response_model=PortfolioSnapshot)
    def get_portfolio() -> PortfolioSnapshot:
        return portfolio_svc.get_snapshot()

    @app.get("/api/stop-monitor", response_model=StopMonitorSnapshot)
    def get_stop_monitor() -> StopMonitorSnapshot:
        return stop_monitor.get_snapshot()

    @app.post("/api/stop-monitor/check", response_model=StopMonitorSnapshot)
    def trigger_stop_monitor_check() -> StopMonitorSnapshot:
        return stop_monitor.run_once()

    @app.put("/api/stop-monitor/config", response_model=StopMonitorSnapshot)
    def update_stop_monitor_config(
        payload: StopMonitorConfigUpdatePayload,
    ) -> StopMonitorSnapshot:
        return stop_monitor.update_config(payload)

    @app.post("/api/stop-monitor/rules", response_model=StopMonitorSnapshot)
    def add_stop_monitor_rule(payload: StopMonitorRulePayload) -> StopMonitorSnapshot:
        return stop_monitor.upsert_manual_rule(payload)

    @app.delete("/api/stop-monitor/rules/{rule_id:path}", response_model=StopMonitorSnapshot)
    def remove_stop_monitor_rule(rule_id: str) -> StopMonitorSnapshot:
        return stop_monitor.delete_manual_rule(rule_id)

    @app.post("/api/stop-monitor/ack", response_model=StopMonitorSnapshot)
    def ack_stop_monitor_alert(rule_id: str | None = Query(default=None)) -> StopMonitorSnapshot:
        return stop_monitor.acknowledge_alert(rule_id=rule_id)

    @app.post("/api/stop-monitor/test")
    def test_stop_monitor_notification() -> dict[str, object]:
        return stop_monitor.send_test_notification()

    @app.post("/api/stop-monitor/gist/push", response_model=GistSyncResult)
    def push_stop_monitor_to_gist() -> GistSyncResult:
        return stop_monitor.push_to_gist()

    @app.post("/api/stop-monitor/gist/pull", response_model=GistSyncResult)
    def pull_stop_monitor_from_gist() -> GistSyncResult:
        return stop_monitor.pull_from_gist()

    @app.get("/api/strategies/intraday", response_model=StrategySignal)
    def evaluate_intraday(
        symbol: str = Query(default="QQQ", min_length=1, max_length=16),
        timeframe: str = Query(default="5m"),
        expiry: str = Query(default="nearest"),
        budget: float = Query(default=200.0, ge=20.0, le=50000.0),
    ) -> StrategySignal:
        bars_resp = market.get_bars(symbol=symbol, timeframe=timeframe)
        opt_resp = get_option_table(symbol=symbol, expiry=expiry, budget=budget)
        ctx = StrategyContext(
            symbol=symbol.upper().strip(),
            bars=bars_resp,
            options=opt_resp,
            option_budget_usd=budget,
        )
        return intraday_strategy.evaluate(ctx)

    @app.get("/api/strategies/swing", response_model=SwingRadarResponse)
    def evaluate_swing(
        swing_strategy: str = Query(default="combo_a"),
    ) -> SwingRadarResponse:
        custom = _load_custom_watchlist()
        return scan_swing_radar(
            market=market,
            symbols=custom["swing"],
            strategy_id=swing_strategy,  # type: ignore[arg-type]
        )

    @app.get("/api/strategies/longterm", response_model=LongtermRotationResponse)
    def evaluate_longterm(
        capital_base: float | None = Query(default=None, ge=1000.0, le=10000000.0),
    ) -> LongtermRotationResponse:
        snap = portfolio_svc.get_snapshot()
        custom = _load_custom_watchlist()
        return compute_longterm_rotation(
            market=market,
            universe=list(custom["longterm"]),  # type: ignore[arg-type]
            portfolio=snap,
            excluded_symbols=list(custom["longterm_excluded"]),  # type: ignore[arg-type]
            universe_updated_at=custom.get("longterm_updated_at"),  # type: ignore[arg-type]
            capital_base_override=capital_base,
        )

    @app.get(
        "/api/strategies/longterm/check-universe",
        response_model=LongtermUniverseCheckResponse,
    )
    def check_longterm_universe() -> LongtermUniverseCheckResponse:
        custom = _load_custom_watchlist()
        return fetch_qqq_top8_universe(list(custom["longterm"]))  # type: ignore[arg-type]

    @app.put(
        "/api/strategies/longterm/universe",
        response_model=LongtermRotationResponse,
    )
    def update_longterm_universe(
        payload: LongtermUniverseUpdatePayload,
    ) -> LongtermRotationResponse:
        cur = _load_custom_watchlist()
        clean_u = list(dict.fromkeys(s.upper().strip() for s in payload.universe if s.strip()))
        if clean_u:
            cur["longterm"] = clean_u
        cur["longterm_excluded"] = list(
            dict.fromkeys(s.upper().strip() for s in payload.excluded_symbols if s.strip())
        )
        cur["longterm_updated_at"] = datetime.now().strftime("%Y-%m-%d")
        _save_watchlist_state(cur)
        snap = portfolio_svc.get_snapshot()
        return compute_longterm_rotation(
            market=market,
            universe=list(cur["longterm"]),  # type: ignore[arg-type]
            portfolio=snap,
            excluded_symbols=list(cur["longterm_excluded"]),  # type: ignore[arg-type]
            universe_updated_at=cur.get("longterm_updated_at"),  # type: ignore[arg-type]
        )

    # 若存在已构建的前端静态产物，直接同端口托管，彻底免去双进程与 Vite 退出问题
    dist_dir = Path(__file__).resolve().parents[3] / "frontend" / "dist"
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="frontend-static")

    return app


app = create_app()


def main() -> None:
    import uvicorn

    cfg = load_config()
    uvicorn.run(app, host=cfg.api_host, port=cfg.api_port, reload=False, workers=1)


if __name__ == "__main__":
    main()

"""24小时全时段（盘前/常规/盘后/夜盘）移动止损监护与 Bark 强通知引擎。

特点：
1. 100% 只读安全，绝不触发任何下单接口。
2. 既可嵌入 FastAPI 驾驶舱后台运行，也可通过 `python -m cockpit.services.stop_monitor` 独立无头运行
   （方便部署到轻量云主机 / 家里常开 Mac，解决上下班合盖无法监控的问题）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import threading
import time
import uuid
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from ..models import (
    DataSourceMode,
    GistSyncResult,
    MarketSessionKind,
    OpenOrderItem,
    PositionItem,
    QuoteQualityStatus,
    StopCoverageStatus,
    StopMonitorAlertEvent,
    StopMonitorConfig,
    StopMonitorConfigUpdatePayload,
    StopMonitorItem,
    StopMonitorRulePayload,
    StopMonitorSnapshot,
)
from ..providers.longbridge_client import LongbridgeMarketClient
from .gist_sync import GistSyncClient, mask_secret
from .notifier import AlertNotifier, mask_bark_url
from .portfolio_service import match_stop_orders_for_position

if TYPE_CHECKING:
    from ..ib.client import IBReadOnlyClient
    from .market_service import MarketService

logger = logging.getLogger(__name__)

_ET = ZoneInfo("America/New_York")
_DEFAULT_MAX_QUOTE_AGE_SEC = 180


@dataclass(frozen=True)
class QuoteSample:
    price: float
    session: MarketSessionKind
    source: DataSourceMode
    quote_ts: int | None = None
    is_delayed: bool = False
    is_override: bool = False

_SESSION_LABELS: dict[MarketSessionKind, str] = {
    "RTH": "常规盘",
    "PRE": "盘前",
    "POST": "盘后",
    "OVERNIGHT": "夜盘",
    "CLOSED": "休市",
}


def detect_us_market_session(now_utc: datetime | None = None) -> MarketSessionKind:
    """按美东时间判断当前处于盘前 / 常规盘 / 盘后 / 夜盘 / 休市。"""
    dt = (now_utc or datetime.now(timezone.utc)).astimezone(_ET)
    wd = dt.weekday()  # 0=Mon ... 6=Sun
    hhmm = dt.hour * 60 + dt.minute

    # 周六全天休市
    if wd == 5:
        return "CLOSED"
    # 周日 20:00 ET 起开夜盘
    if wd == 6:
        return "OVERNIGHT" if hhmm >= 20 * 60 else "CLOSED"
    # 周五 20:00 ET 后休市
    if wd == 4 and hhmm >= 20 * 60:
        return "CLOSED"

    if 9 * 60 + 30 <= hhmm < 16 * 60:
        return "RTH"
    if 4 * 60 <= hhmm < 9 * 60 + 30:
        return "PRE"
    if 16 * 60 <= hhmm < 20 * 60:
        return "POST"
    return "OVERNIGHT"


def is_ib_order_protected_in_session(
    order_type: str | None,
    outside_rth: bool,
    session: MarketSessionKind,
) -> bool:
    """判断一张 IB 止损单在当前时段是否会被 IB 自动触发。"""
    if not order_type:
        return False
    ot = order_type.upper()
    if session == "RTH":
        return ot in ("STP", "STP LMT", "TRAIL", "TRAIL LIMIT")
    if session in ("PRE", "POST"):
        return ot in ("STP LMT", "TRAIL LIMIT") and outside_rth
    # 夜盘 / 休市：IB 不支持任何止损类订单自动触发
    return False


class StopMonitorService:
    """全天候移动止损监护与多通道通知服务。"""

    def __init__(
        self,
        *,
        data_dir: Path,
        ib: IBReadOnlyClient | None = None,
        longbridge: LongbridgeMarketClient | None = None,
        market: MarketService | None = None,
        notifier: AlertNotifier | None = None,
        gist_client: GistSyncClient | None = None,
        remote_pull_mode: bool = False,
        remote_pull_interval_sec: int = 30,
        max_quote_age_sec: int = _DEFAULT_MAX_QUOTE_AGE_SEC,
    ) -> None:
        self._data_dir = data_dir
        self._state_file = data_dir / "stop_monitors.json"
        self._ib = ib
        self._lb = longbridge
        self._market = market
        self._notifier = notifier or AlertNotifier()
        self._gist = gist_client or GistSyncClient()
        self._remote_pull_mode = remote_pull_mode
        self._remote_pull_interval_sec = max(10, remote_pull_interval_sec)
        self._max_quote_age_sec = max(15, int(max_quote_age_sec))
        self._last_gist_pull_ts = 0.0
        self._last_gist_updated_at: str | None = None

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False

        # 持久化状态
        self._config_raw: dict[str, Any] = {
            "enabled": True,
            "poll_interval_sec": 5,
            "alert_24h": True,
            "default_confirm_ticks": 2,
            "default_cooldown_sec": 300,
            "bark_enabled": True,
            "bark_url": "",
            "bark_sound": "alarm",
            "bark_level": "critical",
            "desktop_enabled": True,
            "gist_token": "",
            "gist_id": "",
            "gist_last_sync_at": None,
        }
        self._manual_rules: dict[str, dict[str, Any]] = {}
        self._hwm_state: dict[str, float] = {}  # rule_id -> 最高价(多) / 最低价(空)
        self._recent_events: list[StopMonitorAlertEvent] = []

        # 运行时状态（不强制落盘）
        self._breach_counts: dict[str, int] = {}
        self._last_alert_ts: dict[str, float] = {}
        self._last_quote_ts: dict[str, int] = {}
        self._triggered_at: dict[str, str] = {}
        self._acked_rules: set[str] = set()
        self._latest_items: list[StopMonitorItem] = []
        self._last_check_at: str | None = None
        self._last_quote_source: DataSourceMode = "demo"

        self._load_state()

    def _effective_bark_url(self) -> str:
        saved = str(self._config_raw.get("bark_url") or "").strip()
        if saved:
            return saved
        return (os.getenv("COCKPIT_BARK_URL") or os.getenv("BARK_URL") or "").strip()

    def _effective_gist_creds(self) -> tuple[str, str]:
        token = (
            str(self._config_raw.get("gist_token") or "").strip()
            or (os.getenv("COCKPIT_GIST_TOKEN") or "").strip()
        )
        gist_id = (
            str(self._config_raw.get("gist_id") or "").strip()
            or (os.getenv("COCKPIT_GIST_ID") or "").strip()
        )
        return token, gist_id

    def _build_public_config(self) -> StopMonitorConfig:
        bark_url = self._effective_bark_url()
        gist_token, gist_id = self._effective_gist_creds()
        level = str(self._config_raw.get("bark_level") or "critical")
        if level not in ("active", "timeSensitive", "critical"):
            level = "critical"
        return StopMonitorConfig(
            enabled=bool(self._config_raw.get("enabled", True)),
            poll_interval_sec=max(2, min(60, int(self._config_raw.get("poll_interval_sec", 5)))),
            alert_24h=bool(self._config_raw.get("alert_24h", True)),
            default_confirm_ticks=max(1, min(10, int(self._config_raw.get("default_confirm_ticks", 2)))),
            default_cooldown_sec=max(10, min(3600, int(self._config_raw.get("default_cooldown_sec", 300)))),
            bark_enabled=bool(self._config_raw.get("bark_enabled", True)),
            bark_url_configured=bool(bark_url),
            bark_url_masked=mask_bark_url(bark_url),
            bark_sound=str(self._config_raw.get("bark_sound") or "alarm"),
            bark_level=level,  # type: ignore[arg-type]
            desktop_enabled=bool(self._config_raw.get("desktop_enabled", True)),
            gist_configured=bool(gist_token),
            gist_id=gist_id,
            gist_token_masked=mask_secret(gist_token),
            gist_last_sync_at=self._config_raw.get("gist_last_sync_at"),
        )

    def _load_state(self) -> None:
        if not self._state_file.is_file():
            return
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return
            if isinstance(raw.get("config"), dict):
                self._config_raw.update(raw["config"])
            if isinstance(raw.get("manual_rules"), dict):
                self._manual_rules = raw["manual_rules"]
            if isinstance(raw.get("hwm_state"), dict):
                self._hwm_state = {
                    str(k): float(v)
                    for k, v in raw["hwm_state"].items()
                    if isinstance(v, (int, float)) and float(v) > 0
                }
            if isinstance(raw.get("recent_events"), list):
                parsed: list[StopMonitorAlertEvent] = []
                for ev in raw["recent_events"][:50]:
                    try:
                        parsed.append(StopMonitorAlertEvent.model_validate(ev))
                    except Exception:
                        continue
                self._recent_events = parsed
        except Exception as exc:
            logger.warning("加载止损监护配置失败: %s", exc)

    def _save_state(self) -> None:
        self._data_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "config": self._config_raw,
            "manual_rules": self._manual_rules,
            "hwm_state": self._hwm_state,
            "recent_events": [ev.model_dump() for ev in self._recent_events[:50]],
        }
        try:
            self._state_file.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("保存止损监护配置失败: %s", exc)

    # --- 后台生命周期 ---
    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._loop,
                name="cockpit-stop-monitor",
                daemon=True,
            )
            self._thread.start()
            logger.info("24h 盘外移动止损监护线程已启动")

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            interval = 5
            try:
                if self._remote_pull_mode:
                    now_m = time.monotonic()
                    if now_m - self._last_gist_pull_ts >= self._remote_pull_interval_sec:
                        self._last_gist_pull_ts = now_m
                        try:
                            res = self.pull_from_gist(run_check=False)
                            if res.ok and res.message:
                                logger.info("远端 Gist 同步: %s", res.message)
                        except Exception as exc:
                            logger.warning("远端拉取 Gist 规则失败: %s", exc)
                with self._lock:
                    enabled = bool(self._config_raw.get("enabled", True))
                    interval = max(2, min(60, int(self._config_raw.get("poll_interval_sec", 5))))
                if enabled:
                    self.run_once()
            except Exception as exc:
                logger.warning("止损监护巡检异常: %s", exc)
            self._stop_event.wait(timeout=interval)

    # --- 配置与手动规则 CRUD ---
    def update_config(self, payload: StopMonitorConfigUpdatePayload) -> StopMonitorSnapshot:
        with self._lock:
            updates = payload.model_dump(exclude_none=True)
            for k, v in updates.items():
                if k in ("bark_url", "gist_token", "gist_id"):
                    self._config_raw[k] = str(v).strip()
                else:
                    self._config_raw[k] = v
            self._save_state()
        return self.get_snapshot()

    def push_to_gist(self) -> GistSyncResult:
        """将当前所有监护规则（含已连 TWS 的 IB 托管止损 + 手动规则）脱敏推送到 GitHub 私有 Gist。"""
        with self._lock:
            token, gist_id = self._effective_gist_creds()
            alert_24h = bool(self._config_raw.get("alert_24h", True))
            manual_list = [dict(r) for r in self._manual_rules.values()]
            hwm_copy = dict(self._hwm_state)

        if not token:
            return GistSyncResult(ok=False, message="请先在设置中填写 GitHub Token（仅需勾选 gist 权限）")

        ib_specs = self._collect_ib_auto_specs()
        export_rules: list[dict[str, Any]] = []
        for sp in ib_specs + manual_list:
            rid = str(sp.get("id") or "")
            item = dict(sp)
            if rid in hwm_copy:
                item["high_water_mark"] = hwm_copy[rid]
            export_rules.append(item)

        try:
            new_gid, updated_at = self._gist.push_rules(
                token=token,
                gist_id=gist_id,
                rules=export_rules,
                alert_24h=alert_24h,
            )
        except Exception as exc:
            return GistSyncResult(ok=False, gist_id=gist_id, message=f"同步失败: {exc}")

        with self._lock:
            self._config_raw["gist_id"] = new_gid
            self._config_raw["gist_last_sync_at"] = datetime.now().strftime("%H:%M:%S")
            self._save_state()

        return GistSyncResult(
            ok=True,
            gist_id=new_gid,
            synced_count=len(export_rules),
            updated_at=updated_at,
            message=f"已同步 {len(export_rules)} 条脱敏止损规则至私有 Gist ({new_gid[:8]}…)",
        )

    def pull_from_gist(self, *, run_check: bool = True) -> GistSyncResult:
        """从 GitHub 私有 Gist 拉取最新止损规则（供远端 24h Mac 守护进程自动热更新）。"""
        with self._lock:
            token, gist_id = self._effective_gist_creds()
        if not token or not gist_id:
            return GistSyncResult(ok=False, message="未配置 COCKPIT_GIST_TOKEN 或 COCKPIT_GIST_ID")

        try:
            data = self._gist.pull_rules(token=token, gist_id=gist_id)
        except Exception as exc:
            return GistSyncResult(ok=False, gist_id=gist_id, message=f"拉取失败: {exc}")

        updated_at = data.get("updated_at")
        raw_rules = data.get("rules") or []

        with self._lock:
            if updated_at and updated_at == self._last_gist_updated_at:
                return GistSyncResult(
                    ok=True,
                    gist_id=gist_id,
                    synced_count=len(raw_rules),
                    updated_at=str(updated_at),
                    message="",
                )
            self._last_gist_updated_at = str(updated_at) if updated_at else None
            self._config_raw["alert_24h"] = bool(data.get("alert_24h", True))
            self._config_raw["gist_last_sync_at"] = datetime.now().strftime("%H:%M:%S")

            new_manual: dict[str, dict[str, Any]] = {}
            for idx, r in enumerate(raw_rules):
                sym = str(r.get("symbol") or "").upper().strip()
                if not sym:
                    continue
                rid = str(r.get("id") or f"synced:{sym}:{idx}")
                side = "SHORT" if str(r.get("side") or "LONG").upper() == "SHORT" else "LONG"
                new_manual[rid] = {
                    "id": rid,
                    "symbol": sym,
                    "side": side,
                    "mode": str(r.get("mode") or "TRAILING_PCT"),
                    "trail_value": r.get("trail_value"),
                    "fixed_stop_price": r.get("fixed_stop_price"),
                    "confirm_ticks": max(1, min(10, int(r.get("confirm_ticks") or 2))),
                    "cooldown_sec": max(10, min(3600, int(r.get("cooldown_sec") or 300))),
                    "enabled": bool(r.get("enabled", True)),
                    "note": str(r.get("note") or "云端 Gist 同步"),
                }
                remote_hwm = r.get("high_water_mark")
                if isinstance(remote_hwm, (int, float)) and float(remote_hwm) > 0:
                    cur_hwm = self._hwm_state.get(rid)
                    rh = round(float(remote_hwm), 4)
                    if cur_hwm is None:
                        self._hwm_state[rid] = rh
                    elif side == "LONG":
                        self._hwm_state[rid] = max(cur_hwm, rh)
                    else:
                        self._hwm_state[rid] = min(cur_hwm, rh)

            self._manual_rules = new_manual
            self._save_state()

        if run_check:
            self.run_once()

        return GistSyncResult(
            ok=True,
            gist_id=gist_id,
            synced_count=len(new_manual),
            updated_at=str(updated_at) if updated_at else None,
            message=f"已从 Gist 热更新 {len(new_manual)} 条监护规则",
        )

    def upsert_manual_rule(
        self,
        payload: StopMonitorRulePayload,
        rule_id: str | None = None,
    ) -> StopMonitorSnapshot:
        sym = payload.symbol.upper().strip()
        if not sym:
            raise ValueError("标的不能为空")
        rid = rule_id or f"manual:{sym}:{uuid.uuid4().hex[:6]}"
        with self._lock:
            rule_dict = {
                "id": rid,
                "symbol": sym,
                "side": payload.side,
                "mode": payload.mode,
                "trail_value": payload.trail_value,
                "fixed_stop_price": payload.fixed_stop_price,
                "confirm_ticks": max(1, min(10, int(payload.confirm_ticks))),
                "cooldown_sec": max(10, min(3600, int(payload.cooldown_sec))),
                "enabled": bool(payload.enabled),
                "note": payload.note.strip(),
            }
            self._manual_rules[rid] = rule_dict
            if payload.high_water_mark and payload.high_water_mark > 0:
                self._hwm_state[rid] = round(float(payload.high_water_mark), 4)
            # 重置该规则的触发态
            self._breach_counts.pop(rid, None)
            self._acked_rules.discard(rid)
            self._save_state()
        self.run_once()
        return self.get_snapshot()

    def delete_manual_rule(self, rule_id: str) -> StopMonitorSnapshot:
        with self._lock:
            self._manual_rules.pop(rule_id, None)
            self._hwm_state.pop(rule_id, None)
            self._breach_counts.pop(rule_id, None)
            self._last_alert_ts.pop(rule_id, None)
            self._triggered_at.pop(rule_id, None)
            self._acked_rules.discard(rule_id)
            self._save_state()
        self.run_once()
        return self.get_snapshot()

    def acknowledge_alert(self, rule_id: str | None = None) -> StopMonitorSnapshot:
        with self._lock:
            if rule_id:
                self._acked_rules.add(rule_id)
                for ev in self._recent_events:
                    if ev.rule_id == rule_id:
                        ev.acknowledged = True
            else:
                for it in self._latest_items:
                    if it.triggered:
                        self._acked_rules.add(it.id)
                for ev in self._recent_events:
                    ev.acknowledged = True
            self._save_state()
        return self.get_snapshot()

    def send_test_notification(self) -> dict[str, object]:
        cfg = self._build_public_config()
        bark_url = self._effective_bark_url()
        now_str = datetime.now().strftime("%H:%M:%S")
        sent, errors = self._notifier.dispatch(
            title="Trading Cockpit 止损监护测试",
            body=f"[{now_str}] Bark / 桌面强提醒通道正常，24h 盘外移动止损监护已就绪。",
            bark_enabled=cfg.bark_enabled,
            bark_url=bark_url,
            bark_sound=cfg.bark_sound,
            bark_level=cfg.bark_level,
            desktop_enabled=cfg.desktop_enabled,
        )
        return {
            "ok": len(sent) > 0,
            "channels_sent": sent,
            "errors": errors,
        }

    # --- 核心巡检逻辑 ---
    def _fetch_quotes(
        self,
        symbols: list[str],
        default_session: MarketSessionKind,
    ) -> tuple[dict[str, QuoteSample], DataSourceMode]:
        """仅采集实时报价（长桥 / IBKR 实时 LAST），严禁回退到 cache 或 demo 假价格。"""
        quotes: dict[str, QuoteSample] = {}
        source: DataSourceMode = "demo"

        if not symbols:
            return quotes, source

        if self._lb is not None and self._lb.is_ready:
            lb_details: dict[str, tuple[float, str, int]] = {}
            if hasattr(self._lb, "get_extended_quote_details"):
                lb_details = self._lb.get_extended_quote_details(symbols)
            else:
                lb_simple = self._lb.get_extended_quotes(symbols)
                lb_details = {s: (px, sess, 0) for s, (px, sess) in lb_simple.items()}

            for sym, (px, sess, q_ts) in lb_details.items():
                valid_sess: MarketSessionKind = (
                    sess if sess in ("RTH", "PRE", "POST", "OVERNIGHT", "CLOSED") else default_session  # type: ignore[assignment]
                )
                quotes[sym] = QuoteSample(
                    price=round(float(px), 4),
                    session=valid_sess,
                    source="longbridge",
                    quote_ts=int(q_ts) if q_ts and int(q_ts) > 0 else None,
                    is_delayed=False,
                )
            if quotes:
                source = "longbridge"

        missing = [s for s in symbols if s not in quotes]
        if missing and self._ib is not None and self._ib.is_connected:
            for sym in missing:
                if hasattr(self._ib, "get_realtime_stock_quote"):
                    q = self._ib.get_realtime_stock_quote(sym)
                    if q is not None and float(q.get("price") or 0) > 0:
                        ts_val = float(q.get("ts") or 0.0)
                        quotes[sym] = QuoteSample(
                            price=round(float(q["price"]), 4),
                            session=default_session,
                            source="ibkr",
                            quote_ts=int(ts_val) if ts_val > 0 else None,
                            is_delayed=bool(q.get("is_delayed", False)),
                        )
                        if source == "demo":
                            source = "ibkr"
                else:
                    px = self._ib.get_realtime_stock_price(sym)
                    if px is not None and px > 0:
                        quotes[sym] = QuoteSample(
                            price=round(px, 4),
                            session=default_session,
                            source="ibkr",
                            quote_ts=None,
                            is_delayed=False,
                        )
                        if source == "demo":
                            source = "ibkr"

        return quotes, source

    def _collect_ib_auto_specs(self) -> list[dict[str, Any]]:
        if self._ib is None or not self._ib.is_connected:
            return []
        try:
            positions: list[PositionItem] = self._ib.get_positions()
            orders: list[OpenOrderItem] = self._ib.get_open_orders()
        except Exception as exc:
            logger.warning("拉取 IB 持仓/挂单用于止损监护失败: %s", exc)
            return []

        specs: list[dict[str, Any]] = []
        cfg = self._build_public_config()
        for pos in positions:
            if pos.sec_type != "STK" or pos.symbol.upper() == "SGOV" or abs(pos.quantity) < 1e-6:
                continue
            sym = pos.symbol.upper()
            match = match_stop_orders_for_position(pos, orders, mkt_price=pos.market_price)
            so = match["primary_order"]
            if not isinstance(so, OpenOrderItem):
                continue

            coverage_status: StopCoverageStatus = match["coverage_status"]  # type: ignore[assignment]
            covered_qty = float(match["covered_qty"])  # type: ignore[arg-type]
            ext_protected = bool(match["extended_hours_protected"])
            side = "LONG" if pos.quantity > 0 else "SHORT"
            if so.order_type in ("TRAIL", "TRAIL LIMIT"):
                if so.trailing_percent and so.trailing_percent > 0:
                    mode = "TRAILING_PCT"
                    trail_val = so.trailing_percent
                elif so.aux_price and so.aux_price > 0:
                    mode = "TRAILING_AMT"
                    trail_val = so.aux_price
                else:
                    mode = "FIXED"
                    trail_val = None
                fixed_stop = so.trail_stop_price or so.lmt_price
            else:
                mode = "FIXED"
                trail_val = None
                fixed_stop = so.aux_price or so.lmt_price

            pos_qty = abs(pos.quantity)
            note = (
                f"IB {so.order_type} 挂单自动托管"
                if coverage_status == "FULL"
                else f"IB {so.order_type} 仅覆盖 {covered_qty:g}/{pos_qty:g} 股"
            )
            specs.append(
                {
                    "id": f"ib_auto:{sym}",
                    "source": "ib_auto",
                    "symbol": sym,
                    "side": side,
                    "quantity": pos_qty,
                    "covered_quantity": covered_qty,
                    "coverage_status": coverage_status,
                    "mode": mode,
                    "trail_value": trail_val,
                    "fixed_stop_price": fixed_stop,
                    "ib_order_type": so.order_type,
                    "ib_outside_rth": ext_protected,
                    "confirm_ticks": cfg.default_confirm_ticks,
                    "cooldown_sec": cfg.default_cooldown_sec,
                    "enabled": True,
                    "note": note,
                }
            )
        return specs

    def _normalize_override_quotes(
        self,
        override_quotes: dict[str, Any],
    ) -> dict[str, QuoteSample]:
        normalized: dict[str, QuoteSample] = {}
        for sym, raw in override_quotes.items():
            key = str(sym).upper().strip()
            if isinstance(raw, QuoteSample):
                normalized[key] = raw
            elif isinstance(raw, tuple):
                if len(raw) == 2:
                    px, sess = raw
                    normalized[key] = QuoteSample(
                        price=round(float(px), 4),
                        session=sess,
                        source="longbridge",
                        quote_ts=None,
                        is_delayed=False,
                        is_override=True,
                    )
                elif len(raw) >= 3:
                    px, sess, q_ts = raw[0], raw[1], raw[2]
                    src: DataSourceMode = raw[3] if len(raw) >= 4 else "longbridge"
                    delayed = bool(raw[4]) if len(raw) >= 5 else False
                    normalized[key] = QuoteSample(
                        price=round(float(px), 4),
                        session=sess,
                        source=src,
                        quote_ts=int(q_ts) if q_ts is not None else None,
                        is_delayed=delayed,
                        is_override=False,
                    )
        return normalized

    def _evaluate_quote_quality(
        self,
        rid: str,
        sample: QuoteSample | None,
        now_ts: float,
    ) -> QuoteQualityStatus:
        """评估报价是否合格：拒绝 demo/cache/延迟/过期/同时间戳重复报价。"""
        if sample is None or sample.price <= 0:
            return "UNAVAILABLE"
        if sample.source in ("demo", "cache"):
            return "UNAVAILABLE"
        if sample.is_delayed:
            return "DELAYED"
        if not sample.is_override:
            if sample.quote_ts is None or sample.quote_ts <= 0:
                return "STALE"
            if now_ts - float(sample.quote_ts) > self._max_quote_age_sec:
                return "STALE"
            prev_ts = self._last_quote_ts.get(rid)
            if prev_ts is not None and sample.quote_ts <= prev_ts:
                return "DUPLICATE"
        return "LIVE"

    def run_once(
        self,
        *,
        now_utc: datetime | None = None,
        override_quotes: dict[str, Any] | None = None,
    ) -> StopMonitorSnapshot:
        """执行一次完整巡检：更新最高价/止损线、检测跌破并发送通知。"""
        now_dt = now_utc or datetime.now(timezone.utc)
        now_ts = now_dt.timestamp()
        session_now = detect_us_market_session(now_dt)

        with self._lock:
            cfg = self._build_public_config()
            bark_url = self._effective_bark_url()
            manual_specs = [
                {
                    **rule,
                    "source": "manual",
                    "ib_order_type": None,
                    "ib_outside_rth": False,
                    "quantity": None,
                    "covered_quantity": None,
                    "coverage_status": "NONE",
                }
                for rule in self._manual_rules.values()
            ]

        ib_specs = self._collect_ib_auto_specs()
        all_specs = ib_specs + manual_specs
        symbols = list(dict.fromkeys(sp["symbol"] for sp in all_specs if sp.get("enabled", True)))

        if override_quotes is not None:
            quotes = self._normalize_override_quotes(override_quotes)
            quote_source: DataSourceMode = next(
                (q.source for q in quotes.values() if q.source not in ("demo", "cache")),
                "demo",
            )
        else:
            quotes, quote_source = self._fetch_quotes(symbols, session_now)

        items: list[StopMonitorItem] = []
        pending_notifications: list[tuple[str, str, StopMonitorAlertEvent]] = []
        hwm_dirty = False

        with self._lock:
            for sp in all_specs:
                rid = str(sp["id"])
                sym = str(sp["symbol"]).upper()
                side = str(sp.get("side") or "LONG")
                mode = str(sp.get("mode") or "TRAILING_PCT")
                enabled = bool(sp.get("enabled", True))
                confirm_ticks = max(1, int(sp.get("confirm_ticks") or cfg.default_confirm_ticks))
                cooldown_sec = max(10, int(sp.get("cooldown_sec") or cfg.default_cooldown_sec))
                coverage_status: StopCoverageStatus = sp.get("coverage_status") or "NONE"
                covered_qty = sp.get("covered_quantity")
                pos_qty = sp.get("quantity")

                q = quotes.get(sym)
                quote_quality = self._evaluate_quote_quality(rid, q, now_ts)
                quote_usable = quote_quality == "LIVE"
                cur_px = q.price if (q is not None and quote_quality != "UNAVAILABLE") else None
                item_session: MarketSessionKind = q.session if q is not None else session_now

                hwm = self._hwm_state.get(rid)
                if quote_usable and q is not None:
                    if q.quote_ts is not None and q.quote_ts > 0:
                        self._last_quote_ts[rid] = q.quote_ts
                    if hwm is None:
                        hwm = q.price
                        self._hwm_state[rid] = hwm
                        hwm_dirty = True
                    elif side == "LONG" and q.price > hwm:
                        hwm = q.price
                        self._hwm_state[rid] = hwm
                        hwm_dirty = True
                    elif side == "SHORT" and q.price < hwm:
                        hwm = q.price
                        self._hwm_state[rid] = hwm
                        hwm_dirty = True

                # 计算当前有效止损线
                stop_px: float | None = None
                trail_val = sp.get("trail_value")
                fixed_px = sp.get("fixed_stop_price")

                if mode == "TRAILING_PCT" and trail_val and hwm:
                    pct = float(trail_val) / 100.0
                    calc = hwm * (1.0 - pct) if side == "LONG" else hwm * (1.0 + pct)
                    stop_px = round(calc, 4)
                    if fixed_px is not None:
                        stop_px = round(max(stop_px, float(fixed_px)) if side == "LONG" else min(stop_px, float(fixed_px)), 4)
                elif mode == "TRAILING_AMT" and trail_val and hwm:
                    amt = float(trail_val)
                    calc = hwm - amt if side == "LONG" else hwm + amt
                    stop_px = round(calc, 4)
                    if fixed_px is not None:
                        stop_px = round(max(stop_px, float(fixed_px)) if side == "LONG" else min(stop_px, float(fixed_px)), 4)
                elif fixed_px is not None:
                    stop_px = round(float(fixed_px), 4)

                dist_pct: float | None = None
                if cur_px is not None and stop_px is not None and cur_px > 0:
                    if side == "LONG":
                        dist_pct = round(((cur_px - stop_px) / cur_px) * 100.0, 2)
                    else:
                        dist_pct = round(((stop_px - cur_px) / cur_px) * 100.0, 2)

                ib_protected = (
                    coverage_status in ("FULL", "PARTIAL")
                    and is_ib_order_protected_in_session(
                        sp.get("ib_order_type"),
                        bool(sp.get("ib_outside_rth", False)),
                        item_session,
                    )
                )

                # 判断是否满足告警时段条件（仅合格实时新报价才允许更新确认计数）
                session_eligible = cfg.alert_24h or (item_session in ("PRE", "POST", "OVERNIGHT"))
                if quote_usable and q is not None:
                    breached = False
                    if enabled and session_eligible and stop_px is not None:
                        breached = (q.price <= stop_px) if side == "LONG" else (q.price >= stop_px)
                    if breached:
                        cnt = self._breach_counts.get(rid, 0) + 1
                        self._breach_counts[rid] = cnt
                    else:
                        cnt = 0
                        self._breach_counts[rid] = 0
                        if rid in self._triggered_at:
                            self._triggered_at.pop(rid, None)
                            self._acked_rules.discard(rid)
                else:
                    # 报价不可用/延迟/陈旧/重复：保留上一可信计数，绝不递增也不误触发
                    cnt = self._breach_counts.get(rid, 0)

                triggered = quote_usable and cnt >= confirm_ticks
                if triggered and q is not None and stop_px is not None:
                    last_ts = self._last_alert_ts.get(rid, 0.0)
                    if now_ts - last_ts >= cooldown_sec:
                        self._last_alert_ts[rid] = now_ts
                        self._acked_rules.discard(rid)
                        ts_iso = now_dt.astimezone().strftime("%H:%M:%S")
                        self._triggered_at[rid] = ts_iso
                        sugg_limit = round(
                            q.price * (0.995 if side == "LONG" else 1.005),
                            2,
                        )
                        sess_cn = _SESSION_LABELS.get(item_session, item_session)
                        action_cn = "卖出平多" if side == "LONG" else "买回平空"
                        cmp_op = "≤" if side == "LONG" else "≥"

                        if ib_protected and coverage_status == "FULL":
                            title = f"⚠️ {sym} {sess_cn}触及止损线（IB 已有整仓保护）"
                            body = (
                                f"{sym} [{sess_cn}] 现价 ${q.price:.2f} {cmp_op} 止损线 ${stop_px:.2f}。"
                                f"当前时段 IB 已有整仓保护单（{sp.get('ib_order_type')}），"
                                f"请先核对挂单/成交状态，切勿直接重复手动平仓以免超卖或反向开仓。"
                            )
                        elif ib_protected and coverage_status == "PARTIAL":
                            uncovered = (
                                max(0.0, round(float(pos_qty) - float(covered_qty or 0.0), 4))
                                if pos_qty is not None
                                else None
                            )
                            uncovered_str = f"约 {uncovered:g} 股裸露" if uncovered is not None else "存在裸露仓位"
                            title = f"🚨 {sym} {sess_cn}触及止损线（IB 仅部分保护）"
                            body = (
                                f"{sym} [{sess_cn}] 现价 ${q.price:.2f} {cmp_op} 止损线 ${stop_px:.2f}。"
                                f"IB 保护单仅覆盖部分仓位（{uncovered_str}），"
                                f"请先核对 IB 成交后再决定是否仅对剩余裸露仓位手动{action_cn}（参考限价 ${sugg_limit:.2f}）。"
                            )
                        else:
                            title = f"🚨 {sym} {sess_cn}触及移动止损"
                            body = (
                                f"{sym} [{sess_cn}] 现价 ${q.price:.2f} {cmp_op} 止损线 ${stop_px:.2f}。"
                                f"IB 在该时段不自动触发，请立即手动挂限价单{action_cn}（参考限价 ${sugg_limit:.2f}）。"
                            )

                        ev = StopMonitorAlertEvent(
                            event_id=uuid.uuid4().hex[:10],
                            rule_id=rid,
                            symbol=sym,
                            side=side,  # type: ignore[arg-type]
                            session=item_session,
                            price=round(q.price, 4),
                            stop_price=round(stop_px, 4),
                            suggested_limit=sugg_limit,
                            message=body,
                            triggered_at=ts_iso,
                            ib_protected_now=ib_protected,
                            coverage_status=coverage_status,
                            channels_sent=[],
                            acknowledged=False,
                        )
                        pending_notifications.append((title, body, ev))

                items.append(
                    StopMonitorItem(
                        id=rid,
                        source=sp["source"],
                        symbol=sym,
                        side=side,  # type: ignore[arg-type]
                        mode=mode,  # type: ignore[arg-type]
                        quantity=pos_qty,
                        trail_value=float(trail_val) if trail_val is not None else None,
                        current_price=round(cur_px, 2) if cur_px is not None else None,
                        session=item_session,
                        high_water_mark=round(hwm, 2) if hwm is not None else None,
                        stop_price=round(stop_px, 2) if stop_px is not None else None,
                        distance_pct=dist_pct,
                        ib_order_type=sp.get("ib_order_type"),
                        ib_outside_rth=bool(sp.get("ib_outside_rth", False)),
                        ib_protected_now=ib_protected,
                        coverage_status=coverage_status,
                        covered_quantity=covered_qty,
                        quote_status=quote_quality,
                        quote_source=q.source if q is not None else None,
                        quote_ts=q.quote_ts if q is not None else None,
                        breach_count=cnt,
                        confirm_ticks=confirm_ticks,
                        cooldown_sec=cooldown_sec,
                        triggered=triggered,
                        triggered_at=self._triggered_at.get(rid),
                        acknowledged=rid in self._acked_rules,
                        enabled=enabled,
                        note=str(sp.get("note") or ""),
                    )
                )

            self._latest_items = items
            self._last_check_at = now_dt.astimezone().strftime("%H:%M:%S")
            self._last_quote_source = quote_source

        # 在锁外发送网络通知，避免阻塞 API 读取
        if pending_notifications:
            for title, body, ev in pending_notifications:
                sent, _ = self._notifier.dispatch(
                    title=title,
                    body=body,
                    bark_enabled=cfg.bark_enabled,
                    bark_url=bark_url,
                    bark_sound=cfg.bark_sound,
                    bark_level=cfg.bark_level,
                    desktop_enabled=cfg.desktop_enabled,
                )
                ev.channels_sent = sent
                with self._lock:
                    self._recent_events.insert(0, ev)
                    self._recent_events = self._recent_events[:50]
            with self._lock:
                self._save_state()
        elif hwm_dirty:
            with self._lock:
                self._save_state()

        return self.get_snapshot()

    def get_snapshot(self) -> StopMonitorSnapshot:
        with self._lock:
            active_alerts = [ev for ev in self._recent_events if not ev.acknowledged][:10]
            return StopMonitorSnapshot(
                running=self._running,
                session_now=detect_us_market_session(),
                last_check_at=self._last_check_at,
                quote_source=self._last_quote_source,
                config=self._build_public_config(),
                active_alerts=active_alerts,
                items=list(self._latest_items),
                recent_events=list(self._recent_events[:20]),
            )


def _run_standalone_daemon() -> None:
    """独立无头守护模式：不依赖前端和 TWS，可直接部署在朋友的 Mac / 轻量云服务器 24h 盯盘发 Bark。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    from dotenv import load_dotenv
    from ..config import load_config

    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.is_file():
        load_dotenv(env_file, override=False)

    cfg = load_config()
    lb = LongbridgeMarketClient()
    has_gist_env = bool(
        (os.getenv("COCKPIT_GIST_TOKEN") or "").strip()
        and (os.getenv("COCKPIT_GIST_ID") or "").strip()
    )
    monitor = StopMonitorService(
        data_dir=cfg.data_dir,
        longbridge=lb,
        remote_pull_mode=True,
        remote_pull_interval_sec=30,
    )
    token, gid = monitor._effective_gist_creds()
    if not (token and gid):
        monitor._remote_pull_mode = False

    logger.info(
        "启动 24h 独立止损监护进程 | data_dir=%s | longbridge_ready=%s | gist_auto_pull=%s",
        cfg.data_dir,
        lb.is_ready,
        monitor._remote_pull_mode or has_gist_env,
    )
    monitor.start()
    try:
        while True:
            time.sleep(60)
    except KeyboardInterrupt:
        logger.info("收到退出信号，停止止损监护进程")
        monitor.stop()


if __name__ == "__main__":
    _run_standalone_daemon()

"""全局配置、预设股票池与默认风控参数。"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path


@dataclass(frozen=True)
class CockpitConfig:
    tws_host: str = field(default_factory=lambda: os.getenv("COCKPIT_TWS_HOST", "127.0.0.1"))
    tws_port: int = field(default_factory=lambda: int(os.getenv("COCKPIT_TWS_PORT", "7496")))
    tws_client_id: int = field(default_factory=lambda: int(os.getenv("COCKPIT_TWS_CLIENT_ID", "88")))
    api_host: str = field(default_factory=lambda: os.getenv("COCKPIT_API_HOST", "127.0.0.1"))
    api_port: int = field(default_factory=lambda: int(os.getenv("COCKPIT_API_PORT", "8788")))
    data_dir: Path = field(
        default_factory=lambda: Path(
            os.getenv("COCKPIT_DATA_DIR", str(Path(__file__).resolve().parents[2] / "data"))
        )
    )
    default_risk_1r_usd: float = 250.0
    default_option_budget_usd: float = 200.0
    intraday_symbols: tuple[str, ...] = ("SPY", "QQQ")
    swing_symbols: tuple[str, ...] = ("TSLA", "MRNA", "MSFT", "META", "AMZN", "AVGO", "SQQQ")
    longterm_universe: tuple[str, ...] = (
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


def load_config() -> CockpitConfig:
    cfg = CockpitConfig()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    return cfg

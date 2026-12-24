"""统一策略插件协议：后续研究新策略（如 0DTE 末日期权）只需实现此接口。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..models import BarsResponse, OptionTableResponse, StrategySignal


@dataclass(frozen=True)
class StrategyContext:
    symbol: str
    bars: BarsResponse
    options: OptionTableResponse | None
    option_budget_usd: float


class StrategyPlugin(Protocol):
    strategy_id: str
    strategy_name: str

    def evaluate(self, ctx: StrategyContext) -> StrategySignal: ...

# src/strategy/__init__.py
"""
Канонический слой стратегий (заменяет src/strategies, src/domain/strategy,
src/backtest/registry — они будут удалены после миграции).
"""
from __future__ import annotations

from . import library  # noqa: F401  регистрирует стратегии
from .registry import StrategySpec, backtest, get, names, register, signals

__all__ = ["StrategySpec", "backtest", "get", "names", "register", "signals"]

# src/strategy/registry.py
"""
Единый реестр стратегий.

Стратегия — чистая функция f(df, **params) -> pd.Series целевой позиции {0, 1}
с тем же индексом, что и df. Значение на баре i использует данные только до
close бара i; исполнение (следующий open, комиссии, стоп) — забота движка.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Dict, List, Mapping, Optional

import pandas as pd

from src.backtest.engine import BacktestResult, EngineConfig, run_backtest

SignalFn = Callable[..., pd.Series]


@dataclass(frozen=True)
class StrategySpec:
    name: str
    fn: SignalFn
    defaults: Mapping[str, Any]
    grid: Mapping[str, List[Any]] = field(default_factory=dict)
    # если задано — стратегия использует ATR-стоп движка; ключи параметров (len, mult)
    stop_params: Optional[tuple[str, str]] = None
    description: str = ""

    def params(self, overrides: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        p = dict(self.defaults)
        for k, v in (overrides or {}).items():
            if k not in p:
                raise KeyError(f"{self.name}: unknown parameter '{k}'. Known: {sorted(p)}")
            p[k] = v
        return p


_REGISTRY: Dict[str, StrategySpec] = {}


def register(spec: StrategySpec) -> StrategySpec:
    key = spec.name.lower()
    if key in _REGISTRY:
        raise ValueError(f"strategy '{key}' already registered")
    _REGISTRY[key] = spec
    return spec


def get(name: str) -> StrategySpec:
    key = (name or "").lower()
    if key not in _REGISTRY:
        raise KeyError(f"Unknown strategy '{name}'. Available: {', '.join(names())}")
    return _REGISTRY[key]


def names() -> List[str]:
    return sorted(_REGISTRY)


def signals(name: str, df: pd.DataFrame, params: Optional[Mapping[str, Any]] = None) -> pd.Series:
    spec = get(name)
    p = spec.params(params)
    signal_params = {k: v for k, v in p.items() if not spec.stop_params or k not in spec.stop_params}
    out = spec.fn(df, **signal_params)
    if not isinstance(out, pd.Series) or not out.index.equals(df.index):
        raise TypeError(f"{name}: strategy must return a Series aligned to df.index")
    return out.fillna(0).astype(int)


def engine_config_for(
    name: str, params: Optional[Mapping[str, Any]] = None, cfg: EngineConfig = EngineConfig()
) -> EngineConfig:
    """Подставляет в конфиг движка стоп-параметры стратегии (если она их использует)."""
    spec = get(name)
    p = spec.params(params)
    if spec.stop_params:
        ln, mult = spec.stop_params
        cfg = replace(cfg, stop_atr_len=int(p[ln]), stop_atr_mult=float(p[mult]))
    return cfg


def grid_combos(name: str, grid: Optional[Mapping[str, List[Any]]] = None) -> List[Dict[str, Any]]:
    """Все комбинации сетки (по умолчанию — spec.grid) поверх параметров по умолчанию."""
    from itertools import product

    spec = get(name)
    g = dict(spec.grid if grid is None else grid)
    keys = list(g)
    return [spec.params(dict(zip(keys, vals))) for vals in product(*(g[k] for k in keys))] or [spec.params()]


def backtest(
    name: str,
    df: pd.DataFrame,
    params: Optional[Mapping[str, Any]] = None,
    cfg: EngineConfig = EngineConfig(),
) -> BacktestResult:
    p = get(name).params(params)
    return run_backtest(df, signals(name, df, p), engine_config_for(name, p, cfg))

# src/backtest/walk_forward.py
"""
Walk-forward: подбор параметров только на прошлом, проверка на следующем отрезке.

Схема (скользящее окно):
    [ train ............ ][ test ]
              [ train ............ ][ test ]
                        [ train ............ ][ test ]
- на train перебирается сетка, выбирается лучший результат по `objective`
  среди комбинаций с ≥ min_trades закрытыми сделками;
- если ни одна комбинация не прошла — на test остаёмся в кэше (честный «не торговать»);
- на test торгуем выбранными параметрами; индикаторы и ATR прогреваются на train-части,
  но позиции до начала test запрещены, а доходность считается только за test;
- итог — склейка всех test-отрезков (out-of-sample), против buy & hold на тех же отрезках и против кэша.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import pandas as pd

from src import strategy
from src.backtest.engine import EngineConfig, run_backtest
from src.backtest.performance import max_drawdown


@dataclass(frozen=True)
class WFConfig:
    train: pd.Timedelta
    test: pd.Timedelta
    objective: str = "total_return"
    min_trades: int = 3
    engine: EngineConfig = field(default_factory=EngineConfig)

    def __post_init__(self) -> None:
        if self.train <= pd.Timedelta(0) or self.test <= pd.Timedelta(0):
            raise ValueError("train/test must be positive durations")


@dataclass
class WFResult:
    folds: pd.DataFrame
    equity: pd.Series  # склеенная OOS-кривая
    metrics: Dict[str, Any]


def make_folds(index: pd.DatetimeIndex, train: pd.Timedelta, test: pd.Timedelta) -> List[tuple]:
    """[(train_start, test_start, test_end)], test-отрезки идут встык и не пересекаются."""
    folds = []
    start = index[0]
    while True:
        t0 = start + train
        t1 = t0 + test
        if t1 > index[-1] + (index[-1] - index[-2]):
            break
        folds.append((start, t0, t1))
        start = start + test
    return folds


def _select(name: str, train_df: pd.DataFrame, combos: List[Dict[str, Any]], cfg: WFConfig):
    best, best_score = None, -np.inf
    for p in combos:
        try:
            m = strategy.backtest(name, train_df, p, cfg.engine).metrics
        except ValueError:
            continue  # невалидная комбинация (например fast >= slow)
        if m["n_trades"] < cfg.min_trades or m.get(cfg.objective) is None:
            continue
        if m[cfg.objective] > best_score:
            best, best_score = p, float(m[cfg.objective])
    return best, (best_score if best is not None else None)


def walk_forward(
    df: pd.DataFrame, name: str, cfg: WFConfig, grid: Optional[Mapping[str, List[Any]]] = None
) -> WFResult:
    combos = strategy.registry.grid_combos(name, grid)
    folds = make_folds(df.index, cfg.train, cfg.test)
    if not folds:
        raise ValueError("not enough data for a single train+test fold")

    rows, pieces = [], []
    level = cfg.engine.initial_cash
    fee, slip = cfg.engine.fee_bps / 1e4, cfg.engine.slippage_bps / 1e4
    for t_start, t0, t1 in folds:
        train_df = df[(df.index >= t_start) & (df.index < t0)]
        window = df[(df.index >= t_start) & (df.index < t1)]
        test_mask = window.index >= t0
        test_df = window[test_mask]

        params, score = _select(name, train_df, combos, cfg)
        if params is None:
            target = pd.Series(0, index=window.index)
            ecfg = cfg.engine
        else:
            target = strategy.signals(name, window, params).where(test_mask, 0)
            ecfg = strategy.registry.engine_config_for(name, params, cfg.engine)
        r = run_backtest(window, target, ecfg)
        eq_test = r.equity[test_mask] / cfg.engine.initial_cash
        ret = float(eq_test.iloc[-1] - 1.0)

        o, c = test_df["open"].to_numpy(), test_df["close"].to_numpy()
        hold = float((1 - fee) * c[-1] / (o[1] * (1 + slip)) - 1.0) if len(test_df) > 1 else 0.0
        trades = r.trades[r.trades["entry_time"] >= t0] if len(r.trades) else r.trades
        closed = trades[trades["reason"] != "open"] if len(trades) else trades

        pieces.append(eq_test * level)
        level *= 1.0 + ret
        rows.append(
            {
                "train_start": t_start,
                "test_start": t0,
                "test_end": test_df.index[-1],
                "params": None if params is None else {k: params[k] for k in sorted(params)},
                "train_score": score,
                "test_return": ret,
                "test_hold": hold,
                "test_trades": int(len(closed)),
            }
        )

    folds_df = pd.DataFrame(rows)
    equity = pd.concat(pieces)
    oos = float(np.prod(1 + folds_df["test_return"]) - 1)
    hold = float(np.prod(1 + folds_df["test_hold"]) - 1)
    metrics = {
        "oos_return": oos,
        "oos_hold_return": hold,
        "oos_excess_vs_hold": oos - hold,
        "oos_max_drawdown": max_drawdown(equity),
        "folds": len(folds_df),
        "folds_positive": int((folds_df["test_return"] > 0).sum()),
        "folds_beating_hold": int((folds_df["test_return"] > folds_df["test_hold"]).sum()),
        "folds_in_cash": int(folds_df["params"].isna().sum()),
        "oos_trades": int(folds_df["test_trades"].sum()),
        "oos_start": folds_df["test_start"].iloc[0],
        "oos_end": folds_df["test_end"].iloc[-1],
    }
    return WFResult(folds=folds_df, equity=equity, metrics=metrics)

# src/backtest/performance.py
"""Метрики результата бэктеста. Главная — excess_return: бот против «купил и держи»."""
from __future__ import annotations

from typing import Any, Dict

import numpy as np
import pandas as pd


def max_drawdown(equity: pd.Series) -> float:
    """Максимальная просадка как отрицательная доля (−0.25 = −25%)."""
    peak = equity.cummax()
    return float((equity / peak - 1.0).min())


def _periods_per_year(index: pd.Index) -> float | None:
    if not isinstance(index, pd.DatetimeIndex) or len(index) < 3:
        return None
    step = pd.Series(index).diff().median()
    if pd.isna(step) or step.total_seconds() <= 0:
        return None
    return 365.25 * 24 * 3600 / step.total_seconds()  # крипта торгуется 24/7


def compute_metrics(
    equity: pd.Series, benchmark: pd.Series, trades: pd.DataFrame, *, fees_paid: float, initial_cash: float
) -> Dict[str, Any]:
    total = float(equity.iloc[-1] / initial_cash - 1.0)
    bh = float(benchmark.iloc[-1] / initial_cash - 1.0)
    closed = trades[trades["reason"] != "open"] if len(trades) else trades
    rets = closed["return"] if len(closed) else pd.Series(dtype=float)
    wins, losses = rets[rets > 0], rets[rets <= 0]

    ppy = _periods_per_year(equity.index)
    bar_ret = equity.pct_change().dropna()
    sharpe = None
    if ppy and len(bar_ret) > 1 and bar_ret.std() > 0:
        sharpe = float(bar_ret.mean() / bar_ret.std() * np.sqrt(ppy))

    in_pos = 0
    if len(trades):
        idx = equity.index
        for _, t in trades.iterrows():
            a = idx.get_loc(t["entry_time"])
            b = idx.get_loc(t["exit_time"])
            in_pos += b - a
    return {
        "total_return": total,
        "buy_and_hold_return": bh,
        "excess_return": total - bh,
        "max_drawdown": max_drawdown(equity),
        "buy_and_hold_max_drawdown": max_drawdown(benchmark),
        "sharpe": sharpe,
        "n_trades": int(len(closed)),
        "win_rate": float(len(wins) / len(rets)) if len(rets) else None,
        "avg_trade_return": float(rets.mean()) if len(rets) else None,
        "profit_factor": (float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else None),
        "exposure": float(in_pos / max(1, len(equity) - 1)),
        "fees_paid": float(fees_paid),
        "final_equity": float(equity.iloc[-1]),
        "bars": int(len(equity)),
    }

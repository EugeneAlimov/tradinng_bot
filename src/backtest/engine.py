# src/backtest/engine.py
"""
Единый движок бэктеста. Спот, только long, весь капитал в сделке.

Модель исполнения (консервативная, без заглядывания в будущее):
- стратегия выдаёт целевую позицию target[i] ∈ {0, 1}, посчитанную по данным
  до закрытия бара i включительно;
- исполнение — по OPEN бара i+1 с проскальзыванием против нас;
- комиссия fee_bps с каждой стороны, от объёма сделки;
- опциональный ATR-трейлинг-стоп (chandelier): уровень считается по закрытым
  барам (max(high с момента входа) − mult·ATR), срабатывает на следующем баре,
  если low ≤ стоп; цена выхода = min(open, стоп) (гэп вниз исполняется по open);
  после выхода по стопу повторный вход только после того, как target сбросится в 0;
- открытая на конец позиция оценивается по close последнего бара (без комиссии
  выхода) — так же, как и бенчмарк.

Бенчмарк: buy & hold — покупка по open бара 1 с той же комиссией и проскальзыванием.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from src.indicators import atr as _atr


@dataclass(frozen=True)
class EngineConfig:
    initial_cash: float = 1000.0
    fee_bps: float = 25.0  # Bitvavo, taker, нижний тариф
    slippage_bps: float = 5.0
    stop_atr_len: Optional[int] = None  # None → стоп выключен
    stop_atr_mult: Optional[float] = None

    def __post_init__(self) -> None:
        if self.initial_cash <= 0:
            raise ValueError("initial_cash must be > 0")
        if self.fee_bps < 0 or self.slippage_bps < 0:
            raise ValueError("fee_bps/slippage_bps must be >= 0")
        if (self.stop_atr_len is None) != (self.stop_atr_mult is None):
            raise ValueError("stop_atr_len and stop_atr_mult must be set together")


@dataclass
class BacktestResult:
    trades: pd.DataFrame
    equity: pd.Series
    benchmark: pd.Series
    metrics: Dict[str, Any] = field(default_factory=dict)


REQUIRED = ("open", "high", "low", "close")


def validate_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"OHLC columns missing: {missing}")
    if len(df) < 3:
        raise ValueError("need at least 3 bars")
    if not df.index.is_monotonic_increasing or df.index.has_duplicates:
        raise ValueError("index must be strictly increasing (sorted, no duplicates)")
    out = df[list(REQUIRED)].astype(float)
    if out.isna().any().any():
        raise ValueError("OHLC contains NaN")
    if (out <= 0).any().any():
        raise ValueError("OHLC prices must be > 0")
    body_hi = out[["open", "close"]].max(axis=1)
    body_lo = out[["open", "close"]].min(axis=1)
    bad = (out["high"] < body_hi) | (out["low"] > body_lo)
    if bad.any():
        first = out.index[bad.to_numpy().argmax()]
        raise ValueError(
            f"inconsistent OHLC in {int(bad.sum())} bars (high < max(open,close) "
            f"or low > min(open,close)); first at {first}"
        )
    return out


def run_backtest(df: pd.DataFrame, target: pd.Series, cfg: EngineConfig = EngineConfig()) -> BacktestResult:
    px = validate_ohlc(df)
    if not target.index.equals(px.index):
        raise ValueError("target index must equal df index")
    tgt = target.fillna(0).astype(int).to_numpy()
    if not np.isin(tgt, (0, 1)).all():
        raise ValueError("target must contain only 0/1 (spot, long-only)")

    o, h, l, c = (px[k].to_numpy() for k in REQUIRED)
    n = len(px)
    fee = cfg.fee_bps / 1e4
    slip = cfg.slippage_bps / 1e4
    use_stop = cfg.stop_atr_len is not None
    atr_v = _atr(px, cfg.stop_atr_len).to_numpy() if use_stop else None

    cash, units = cfg.initial_cash, 0.0
    fees_paid = 0.0
    equity = np.empty(n)
    trades = []
    entry: Dict[str, Any] = {}
    stop_level = np.nan
    highest = np.nan
    blocked = False  # после стопа ждём сброса target в 0

    equity[0] = cash
    for i in range(1, n):
        prev_target = tgt[i - 1]
        if prev_target == 0:
            blocked = False

        # Порядок внутри бара i соответствует времени:
        # сначала open (выход/вход по сигналу бара i-1), затем внутри бара — стоп.
        if units > 0 and prev_target == 0:
            fill = o[i] * (1 - slip)
            gross = units * fill
            fees_paid += gross * fee
            cash = gross * (1 - fee)
            trades.append(
                {
                    **entry,
                    "exit_time": px.index[i],
                    "exit_price": fill,
                    "reason": "signal",
                    "exit_value": cash,
                }
            )
            units, entry, stop_level, highest = 0.0, {}, np.nan, np.nan
        elif units > 0 and use_stop and not np.isnan(stop_level) and l[i] <= stop_level:
            fill = min(o[i], stop_level) * (1 - slip)  # гэп ниже стопа → по open
            gross = units * fill
            fees_paid += gross * fee
            cash = gross * (1 - fee)
            trades.append(
                {**entry, "exit_time": px.index[i], "exit_price": fill, "reason": "stop", "exit_value": cash}
            )
            units, entry, stop_level, highest = 0.0, {}, np.nan, np.nan
            blocked = True
        elif units == 0 and prev_target == 1 and not blocked:
            fill = o[i] * (1 + slip)
            fees_paid += cash * fee
            units = cash * (1 - fee) / fill
            entry = {"entry_time": px.index[i], "entry_price": fill, "entry_value": cash}
            cash = 0.0
            highest = h[i]

        # 3) обновить трейлинг-стоп по закрытому бару i (сработает не раньше i+1)
        if units > 0 and use_stop:
            highest = max(highest, h[i])
            if not np.isnan(atr_v[i]):
                lvl = highest - cfg.stop_atr_mult * atr_v[i]
                stop_level = lvl if np.isnan(stop_level) else max(stop_level, lvl)

        equity[i] = cash + units * c[i]

    if units > 0:
        trades.append(
            {
                **entry,
                "exit_time": px.index[-1],
                "exit_price": c[-1],
                "reason": "open",
                "exit_value": units * c[-1],
            }
        )

    tr = pd.DataFrame(
        trades,
        columns=[
            "entry_time",
            "entry_price",
            "entry_value",
            "exit_time",
            "exit_price",
            "exit_value",
            "reason",
        ],
    )
    tr["return"] = tr["exit_value"] / tr["entry_value"] - 1.0 if len(tr) else pd.Series(dtype=float)

    eq = pd.Series(equity, index=px.index, name="equity")
    bm = _buy_and_hold(o, c, px.index, cfg, fee, slip)
    from src.backtest.performance import compute_metrics  # локально: избегаем цикла импорта

    metrics = compute_metrics(eq, bm, tr, fees_paid=fees_paid, initial_cash=cfg.initial_cash)
    return BacktestResult(trades=tr, equity=eq, benchmark=bm, metrics=metrics)


def _buy_and_hold(o, c, index, cfg: EngineConfig, fee: float, slip: float) -> pd.Series:
    out = np.empty(len(c))
    out[0] = cfg.initial_cash
    units = cfg.initial_cash * (1 - fee) / (o[1] * (1 + slip))
    out[1:] = units * c[1:]
    return pd.Series(out, index=index, name="buy_and_hold")

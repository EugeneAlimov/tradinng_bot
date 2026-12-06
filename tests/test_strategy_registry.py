"""Единый реестр стратегий: контракт, отсутствие заглядывания, сквозной прогон."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src import strategy
from src.backtest.engine import EngineConfig


def market(n=1500, seed=1):
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.004, n)) + 0.15 * np.sin(t / 120))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 0.003, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 0.003, n))
    idx = pd.date_range("2025-01-01", periods=n, freq="5min", tz="UTC")
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=idx)


DF = market()
ALL = strategy.names()


def test_expected_strategies_registered():
    assert {"ema_cross", "ema_adx", "ema_adx_atr", "macd_cross", "donchian", "rsi2"} <= set(ALL)


@pytest.mark.parametrize("name", ALL)
def test_contract_binary_aligned(name):
    sig = strategy.signals(name, DF)
    assert sig.index.equals(DF.index)
    assert set(sig.unique()) <= {0, 1}
    assert sig.iloc[0] == 0  # первый бар всегда в прогреве


@pytest.mark.parametrize("name", ALL)
def test_no_lookahead_truncation_invariance(name):
    """Сигнал на баре i не должен меняться, если будущих баров нет."""
    full = strategy.signals(name, DF)
    for cut in (300, 777, 1200):
        part = strategy.signals(name, DF.iloc[:cut])
        pd.testing.assert_series_equal(part, full.iloc[:cut], check_names=False)


@pytest.mark.parametrize("name", ALL)
def test_backtest_runs_and_reports(name):
    r = strategy.backtest(name, DF)
    for k in (
        "total_return",
        "buy_and_hold_return",
        "excess_return",
        "max_drawdown",
        "n_trades",
        "fees_paid",
    ):
        assert k in r.metrics
    assert r.metrics["max_drawdown"] <= 0


def test_ema_cross_follows_trend():
    idx = pd.date_range("2025-01-01", periods=120, freq="h", tz="UTC")
    c = np.r_[np.linspace(100, 150, 60), np.linspace(150, 90, 60)]
    df = pd.DataFrame({"open": c, "high": c, "low": c, "close": c}, index=idx)
    sig = strategy.signals("ema_cross", df, {"fast": 3, "slow": 8})
    assert sig.iloc[30] == 1 and sig.iloc[-1] == 0


def test_unknown_param_rejected():
    with pytest.raises(KeyError, match="unknown parameter"):
        strategy.signals("ema_cross", DF, {"fsat": 5})


def test_invalid_params_rejected():
    with pytest.raises(ValueError):
        strategy.signals("ema_cross", DF, {"fast": 30, "slow": 10})
    with pytest.raises(ValueError):
        strategy.signals("ema_adx", DF, {"adx_on": 15.0, "adx_off": 20.0})


def test_ema_adx_atr_actually_uses_atr_stop():
    loose = strategy.backtest("ema_adx_atr", DF, {"atr_mult": 50.0, "adx_on": 10.0, "adx_off": 5.0})
    tight = strategy.backtest("ema_adx_atr", DF, {"atr_mult": 0.5, "adx_on": 10.0, "adx_off": 5.0})
    assert (tight.trades["reason"] == "stop").any()
    assert not (loose.trades["reason"] == "stop").any()
    # без стопа ema_adx_atr == ema_adx
    base = strategy.backtest("ema_adx", DF, {"adx_on": 10.0, "adx_off": 5.0})
    assert loose.metrics["final_equity"] == pytest.approx(base.metrics["final_equity"])


def test_fees_reduce_result():
    free = strategy.backtest("ema_cross", DF, cfg=EngineConfig(fee_bps=0, slippage_bps=0))
    paid = strategy.backtest("ema_cross", DF)
    assert paid.metrics["final_equity"] < free.metrics["final_equity"]

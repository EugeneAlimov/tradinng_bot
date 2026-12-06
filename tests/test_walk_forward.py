"""Walk-forward: разбиение, отсутствие утечки будущего в подбор, склейка OOS, уход в кэш."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src import strategy
from src.backtest.engine import EngineConfig
from src.backtest.walk_forward import WFConfig, make_folds, walk_forward
from src.strategy.registry import StrategySpec, register

SEEN_DURING_SELECTION: list = []


def _spy(df: pd.DataFrame, side: int) -> pd.Series:
    """side=1 — всегда в рынке, side=0 — всегда в кэше. Запоминает последний видимый бар."""
    SEEN_DURING_SELECTION.append(df.index[-1])
    return pd.Series(side, index=df.index)


if "wf_spy" not in strategy.names():
    register(StrategySpec("wf_spy", _spy, {"side": 0}, grid={"side": [0, 1]}))


def daily(prices):
    idx = pd.date_range("2024-01-01", periods=len(prices), freq="D", tz="UTC")
    p = np.asarray(prices, dtype=float)
    return pd.DataFrame({"open": p, "high": p, "low": p, "close": p}, index=idx)


FREE = EngineConfig(fee_bps=0, slippage_bps=0)


def test_folds_are_contiguous_and_non_overlapping():
    idx = pd.date_range("2024-01-01", periods=100, freq="D", tz="UTC")
    folds = make_folds(idx, pd.Timedelta(days=30), pd.Timedelta(days=20))
    assert len(folds) == 3  # 30+20, +20, +20 ≤ 100 дней
    for (s, t0, t1), nxt in zip(folds, folds[1:] + [None]):
        assert t0 - s == pd.Timedelta(days=30) and t1 - t0 == pd.Timedelta(days=20)
        if nxt:
            assert nxt[1] == t1  # следующий test начинается там, где кончился предыдущий


def test_selection_never_sees_test_data():
    df = daily(np.linspace(100, 200, 120))  # рост → на train выигрывает side=1
    cfg = WFConfig(train=pd.Timedelta(days=40), test=pd.Timedelta(days=20), min_trades=0, engine=FREE)
    SEEN_DURING_SELECTION.clear()
    # перехватываем только вызовы на этапе подбора
    import src.backtest.walk_forward as wf

    orig = wf._select
    windows = []

    def spy_select(name, train_df, combos, c):
        SEEN_DURING_SELECTION.clear()
        out = orig(name, train_df, combos, c)
        windows.append((train_df.index[-1], max(SEEN_DURING_SELECTION)))
        return out

    wf._select = spy_select
    try:
        r = walk_forward(df, "wf_spy", cfg)
    finally:
        wf._select = orig
    for train_last, seen_last in windows:
        assert seen_last <= train_last
    assert all(p == {"side": 1} for p in r.folds["params"])


def test_oos_return_is_product_of_fold_returns():
    # 60 дней рост ×2, затем 60 дней падение ×0.5; always-in (side=1)
    df = daily(np.r_[np.linspace(100, 200, 60), np.linspace(200, 100, 60)])
    cfg = WFConfig(train=pd.Timedelta(days=30), test=pd.Timedelta(days=30), min_trades=0, engine=FREE)
    r = walk_forward(df, "wf_spy", cfg, grid={"side": [1]})
    expect = np.prod(1 + r.folds["test_return"]) - 1
    assert r.metrics["oos_return"] == pytest.approx(expect)
    assert r.equity.iloc[-1] / FREE.initial_cash - 1 == pytest.approx(expect)
    # always-in без издержек ≈ buy & hold на каждом отрезке
    assert r.folds["test_return"].to_numpy() == pytest.approx(r.folds["test_hold"].to_numpy(), rel=1e-9)


def test_no_valid_combo_means_cash():
    df = daily(np.linspace(100, 50, 90))
    cfg = WFConfig(train=pd.Timedelta(days=30), test=pd.Timedelta(days=30), min_trades=99, engine=FREE)
    r = walk_forward(df, "wf_spy", cfg)
    assert r.metrics["folds_in_cash"] == r.metrics["folds"]
    assert r.metrics["oos_return"] == 0.0
    assert r.metrics["oos_hold_return"] < 0


def test_real_strategy_runs_end_to_end():
    rng = np.random.default_rng(5)
    n = 900
    c = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, n)))
    o = np.r_[c[0], c[:-1]]
    idx = pd.date_range("2022-01-01", periods=n, freq="D", tz="UTC")
    df = pd.DataFrame(
        {"open": o, "high": np.maximum(o, c) * 1.01, "low": np.minimum(o, c) * 0.99, "close": c}, index=idx
    )
    cfg = WFConfig(train=pd.Timedelta(days=365), test=pd.Timedelta(days=90))
    r = walk_forward(df, "ema_adx_atr", cfg, grid={"fast": [8, 12], "slow": [26], "atr_mult": [2.0, 3.0]})
    assert r.metrics["folds"] == 5
    assert set(r.folds.columns) >= {"params", "test_return", "test_hold", "test_trades"}

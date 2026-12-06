"""Движок бэктеста: каждое число посчитано вручную."""

from __future__ import annotations

import pandas as pd
import pytest

from src.backtest.engine import EngineConfig, run_backtest


def bars(rows):
    idx = pd.date_range("2025-01-01", periods=len(rows), freq="5min", tz="UTC")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx, dtype=float)


def tgt(df, vals):
    return pd.Series(vals, index=df.index)


DF = bars(
    [
        (10, 10, 10, 10),
        (10, 11, 10, 11),
        (12, 12, 12, 12),
        (15, 15, 15, 15),
        (14, 14, 14, 14),
    ]
)


def test_round_trip_with_fee_hand_computed():
    cfg = EngineConfig(initial_cash=1000, fee_bps=10, slippage_bps=0)
    r = run_backtest(DF, tgt(DF, [1, 1, 0, 0, 0]), cfg)
    # вход: open бара 1 = 10, units = 1000*(1-0.001)/10 = 99.9
    # выход: сигнал 0 на баре 2 → open бара 3 = 15; 99.9*15 = 1498.5, минус 0.1% → 1497.0015
    assert r.equity.tolist() == pytest.approx([1000, 1098.9, 1198.8, 1497.0015, 1497.0015])
    assert len(r.trades) == 1
    t = r.trades.iloc[0]
    assert (t.entry_price, t.exit_price, t.reason) == (10.0, 15.0, "signal")
    assert t["return"] == pytest.approx(0.4970015)
    assert r.metrics["fees_paid"] == pytest.approx(1.0 + 1.4985)
    # buy & hold: 99.9 единиц, close последнего бара 14 → 1398.6
    assert r.benchmark.iloc[-1] == pytest.approx(1398.6)
    assert r.metrics["excess_return"] == pytest.approx(0.4970015 - 0.3986)


def test_slippage_is_adverse_on_both_sides():
    cfg = EngineConfig(initial_cash=1000, fee_bps=0, slippage_bps=100)
    r = run_backtest(DF, tgt(DF, [1, 1, 0, 0, 0]), cfg)
    t = r.trades.iloc[0]
    assert t.entry_price == pytest.approx(10.1)
    assert t.exit_price == pytest.approx(14.85)
    assert r.equity.iloc[-1] == pytest.approx(1000 * 14.85 / 10.1)


def test_no_lookahead_signal_on_last_bar_never_fills():
    r = run_backtest(DF, tgt(DF, [0, 0, 0, 0, 1]), EngineConfig(fee_bps=0, slippage_bps=0))
    assert len(r.trades) == 0
    assert r.metrics["total_return"] == 0.0


def test_open_position_marked_to_close():
    r = run_backtest(DF, tgt(DF, [0, 0, 1, 1, 1]), EngineConfig(initial_cash=1000, fee_bps=0, slippage_bps=0))
    # вход по open бара 3 = 15, оценка по close бара 4 = 14
    assert r.trades.iloc[0].reason == "open"
    assert r.equity.iloc[-1] == pytest.approx(1000 * 14 / 15)
    assert r.metrics["n_trades"] == 0  # открытая сделка не считается закрытой


STOP_DF = bars(
    [
        (10, 10, 10, 10),
        (10, 12, 10, 11),  # вход по open 10; TR=2 → ATR(1)=2; highest=12 → стоп 12-1*2 = 10
        (11, 11, 9, 9.5),  # low 9 ≤ 10 → выход по 10
        (9.5, 9.5, 9.5, 9.5),
        (9.5, 9.5, 9.5, 9.5),
    ]
)
STOP_CFG = EngineConfig(initial_cash=1000, fee_bps=0, slippage_bps=0, stop_atr_len=1, stop_atr_mult=1.0)


def test_atr_stop_hits_at_level_and_blocks_reentry():
    r = run_backtest(STOP_DF, tgt(STOP_DF, [1, 1, 1, 1, 1]), STOP_CFG)
    assert len(r.trades) == 1
    t = r.trades.iloc[0]
    assert (t.reason, t.exit_price) == ("stop", 10.0)
    assert t.exit_time == STOP_DF.index[2]
    assert r.equity.iloc[-1] == pytest.approx(1000.0)  # нет повторного входа, пока target не сбросится


def test_atr_stop_gap_down_fills_at_open():
    df = STOP_DF.copy()
    df.iloc[2] = (8, 8.5, 7.5, 8)  # открылись ниже стопа 10
    r = run_backtest(df, tgt(df, [1, 1, 1, 1, 1]), STOP_CFG)
    assert r.trades.iloc[0].exit_price == 8.0


def test_reentry_allowed_after_target_resets():
    # стоп на баре 2; target держится 1 → повторного входа нет
    r = run_backtest(STOP_DF, tgt(STOP_DF, [1, 1, 1, 1, 1]), STOP_CFG)
    assert len(r.trades) == 1
    r2 = run_backtest(STOP_DF, tgt(STOP_DF, [1, 1, 0, 1, 1]), STOP_CFG)
    # target[2]=0 → на баре 3 блок снимается, target[3]=1 → вход на баре 4
    assert len(r2.trades) == 2
    assert r2.trades.iloc[1].entry_time == STOP_DF.index[4]


def test_signal_exit_at_open_takes_priority_over_stop():
    r = run_backtest(STOP_DF, tgt(STOP_DF, [1, 0, 0, 0, 0]), STOP_CFG)
    t = r.trades.iloc[0]
    assert (t.reason, t.exit_price) == ("signal", 11.0)


@pytest.mark.parametrize(
    "bad",
    [
        lambda d: d.iloc[::-1],
        lambda d: d.assign(close=[10, None, 12, 15, 14]),
        lambda d: d.assign(low=[0, 10, 12, 15, 14]),
        lambda d: d.drop(columns=["open"]),
        lambda d: d.assign(high=[10, 10.5, 12, 15, 14]),  # high < close на баре 1
    ],
)
def test_rejects_bad_ohlc(bad):
    d = bad(DF)
    with pytest.raises(ValueError):
        run_backtest(d, pd.Series(0, index=d.index), EngineConfig())


def test_rejects_short_target():
    with pytest.raises(ValueError, match="long-only"):
        run_backtest(DF, tgt(DF, [0, -1, 0, 0, 0]), EngineConfig())


def test_stop_config_must_be_complete():
    with pytest.raises(ValueError):
        EngineConfig(stop_atr_len=14)

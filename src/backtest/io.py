# src/backtest/io.py
"""Загрузка OHLCV из CSV в формат движка: UTC DatetimeIndex, колонки open/high/low/close[/volume]."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

_TIME_COLS = ("timestamp", "time", "datetime", "date", "ts")


def load_ohlcv_csv(path: str | Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    df.columns = [str(c).strip().lower() for c in df.columns]
    tcol = next((c for c in _TIME_COLS if c in df.columns), None)
    if tcol is None:
        raise ValueError(f"{path}: no time column (expected one of {_TIME_COLS})")
    t = df[tcol]
    if pd.api.types.is_numeric_dtype(t):
        unit = "ms" if t.dropna().median() > 1e11 else "s"
        idx = pd.to_datetime(t, unit=unit, utc=True)
    else:
        idx = pd.to_datetime(t, utc=True)
    df = df.drop(columns=[tcol]).set_index(pd.DatetimeIndex(idx, name="time")).sort_index()
    if df.index.has_duplicates:
        raise ValueError(f"{path}: duplicate timestamps")
    return df

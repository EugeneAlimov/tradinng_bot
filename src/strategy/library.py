# src/strategy/library.py
"""Стратегии проекта. Только long (спот). Пока индикаторы не прогрелись — позиция 0."""
from __future__ import annotations

import numpy as np
import pandas as pd

from src.indicators import adx, donchian, ema, macd, rsi, sma

from .registry import StrategySpec, register


def _check_fast_slow(fast: int, slow: int) -> None:
    if not 1 <= fast < slow:
        raise ValueError(f"need 1 <= fast < slow, got fast={fast}, slow={slow}")


def _hysteresis(enter: np.ndarray, exit_: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Позиция 1 после enter, держится до exit. Невалидный бар → 0 и сброс состояния."""
    out = np.zeros(len(enter), dtype=int)
    pos = 0
    for i in range(len(enter)):
        if not valid[i]:
            pos = 0
        elif pos == 0 and enter[i]:
            pos = 1
        elif pos == 1 and exit_[i]:
            pos = 0
        out[i] = pos
    return out


# ---------------------------------------------------------------- trend


def ema_cross(df: pd.DataFrame, fast: int, slow: int) -> pd.Series:
    _check_fast_slow(fast, slow)
    f, s = ema(df["close"], fast), ema(df["close"], slow)
    return ((f > s) & f.notna() & s.notna()).astype(int)


def ema_adx(
    df: pd.DataFrame, fast: int, slow: int, adx_len: int, adx_on: float, adx_off: float, require_di: bool
) -> pd.Series:
    """Вход: EMA fast > slow и ADX ≥ on (и +DI > −DI). Выход: EMA fast < slow или ADX < off."""
    _check_fast_slow(fast, slow)
    if adx_off > adx_on:
        raise ValueError("adx_off must be <= adx_on (hysteresis)")
    f, s = ema(df["close"], fast), ema(df["close"], slow)
    a = adx(df, adx_len)
    enter = (f > s) & (a["adx"] >= adx_on)
    if require_di:
        enter &= a["pdi"] > a["mdi"]
    exit_ = (f < s) | (a["adx"] < adx_off)
    valid = f.notna() & s.notna() & a["adx"].notna()
    return pd.Series(_hysteresis(enter.to_numpy(), exit_.to_numpy(), valid.to_numpy()), index=df.index)


def macd_cross(df: pd.DataFrame, fast: int, slow: int, signal: int) -> pd.Series:
    _check_fast_slow(fast, slow)
    m = macd(df["close"], fast, slow, signal)
    return ((m["macd"] > m["signal"]) & m["signal"].notna()).astype(int)


# ---------------------------------------------------------------- breakout


def donchian_breakout(df: pd.DataFrame, entry_len: int, exit_len: int) -> pd.Series:
    """Вход: close выше максимума предыдущих entry_len баров. Выход: close ниже минимума exit_len."""
    up = donchian(df, entry_len)["upper"]
    lo = donchian(df, exit_len)["lower"]
    c = df["close"]
    valid = up.notna() & lo.notna()
    return pd.Series(_hysteresis((c > up).to_numpy(), (c < lo).to_numpy(), valid.to_numpy()), index=df.index)


# ---------------------------------------------------------------- mean reversion


def rsi2_meanrev(
    df: pd.DataFrame, rsi_len: int, rsi_entry: float, trend_len: int, exit_len: int
) -> pd.Series:
    """Connors RSI(2): вход при RSI < entry выше SMA(trend); выход при close > SMA(exit)."""
    c = df["close"]
    r, trend, ex = rsi(c, rsi_len), sma(c, trend_len), sma(c, exit_len)
    enter = (r < rsi_entry) & (c > trend)
    exit_ = c > ex
    valid = r.notna() & trend.notna() & ex.notna()
    return pd.Series(_hysteresis(enter.to_numpy(), exit_.to_numpy(), valid.to_numpy()), index=df.index)


_EMA_ADX_DEFAULTS = {
    "fast": 12,
    "slow": 26,
    "adx_len": 14,
    "adx_on": 22.0,
    "adx_off": 18.0,
    "require_di": True,
}
_EMA_ADX_GRID = {"fast": [8, 12, 16], "slow": [21, 26, 34], "adx_on": [20.0, 25.0], "adx_off": [15.0, 18.0]}

register(
    StrategySpec(
        "ema_cross",
        ema_cross,
        {"fast": 12, "slow": 26},
        grid={"fast": [5, 8, 12, 16], "slow": [21, 26, 34, 50]},
        description="Long, пока EMA(fast) > EMA(slow).",
    )
)
register(
    StrategySpec(
        "ema_adx",
        ema_adx,
        _EMA_ADX_DEFAULTS,
        grid=_EMA_ADX_GRID,
        description="EMA-кросс с ADX-фильтром и гистерезисом on/off.",
    )
)
register(
    StrategySpec(
        "ema_adx_atr",
        ema_adx,
        {**_EMA_ADX_DEFAULTS, "atr_len": 14, "atr_mult": 3.0},
        grid={**_EMA_ADX_GRID, "atr_mult": [2.0, 3.0, 4.0]},
        stop_params=("atr_len", "atr_mult"),
        description="ema_adx + ATR-трейлинг-стоп (chandelier) в движке.",
    )
)
register(
    StrategySpec(
        "macd_cross",
        macd_cross,
        {"fast": 12, "slow": 26, "signal": 9},
        grid={"fast": [8, 12], "slow": [21, 26], "signal": [7, 9]},
        description="Long, пока MACD выше сигнальной линии.",
    )
)
register(
    StrategySpec(
        "donchian",
        donchian_breakout,
        {"entry_len": 20, "exit_len": 10},
        grid={"entry_len": [20, 40, 55], "exit_len": [10, 20]},
        description="Пробой канала Дончиана (черепахи).",
    )
)
register(
    StrategySpec(
        "rsi2",
        rsi2_meanrev,
        {"rsi_len": 2, "rsi_entry": 10.0, "trend_len": 200, "exit_len": 5},
        grid={"rsi_entry": [5.0, 10.0, 15.0], "trend_len": [100, 200]},
        description="Connors RSI(2) mean reversion по тренду.",
    )
)

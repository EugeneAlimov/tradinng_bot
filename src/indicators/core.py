# src/indicators/core.py
"""
Единая реализация индикаторов проекта.

Соглашения:
- вход — pandas Series/DataFrame, выход — Series с тем же индексом;
- до окончания прогрева (warm-up) значения NaN — стратегия на них не торгует;
- EMA/RMA засеваются SMA первых `n` значений (как в TA-Lib), а не первым значением;
- RMA — сглаживание Уайлдера: rma[i] = (rma[i-1] * (n-1) + x[i]) / n.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def _check_len(n: int) -> int:
    n = int(n)
    if n < 1:
        raise ValueError(f"period must be >= 1, got {n}")
    return n


def _seeded_recursive(values: np.ndarray, n: int, alpha: float) -> np.ndarray:
    """out[first+n-1] = mean(первых n валидных), далее out[i] = out[i-1] + alpha*(x[i]-out[i-1])."""
    out = np.full(len(values), np.nan)
    valid = np.flatnonzero(~np.isnan(values))
    if len(valid) < n:
        return out
    start = valid[0]
    seed_end = start + n - 1
    window = values[start : seed_end + 1]
    if np.isnan(window).any():
        raise ValueError("NaN inside warm-up window")
    prev = float(window.mean())
    out[seed_end] = prev
    for i in range(seed_end + 1, len(values)):
        x = values[i]
        if np.isnan(x):
            out[i] = prev
            continue
        prev = prev + alpha * (x - prev)
        out[i] = prev
    return out


def sma(s: pd.Series, n: int) -> pd.Series:
    n = _check_len(n)
    return s.astype(float).rolling(n, min_periods=n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    n = _check_len(n)
    v = s.astype(float).to_numpy()
    return pd.Series(_seeded_recursive(v, n, 2.0 / (n + 1)), index=s.index)


def rma(s: pd.Series, n: int) -> pd.Series:
    """Сглаживание Уайлдера (alpha = 1/n), засев SMA."""
    n = _check_len(n)
    v = s.astype(float).to_numpy()
    return pd.Series(_seeded_recursive(v, n, 1.0 / n), index=s.index)


def true_range(df: pd.DataFrame) -> pd.Series:
    """TR[0] = high-low; далее max(h-l, |h-prev_c|, |l-prev_c|)."""
    h, l, c = (df[k].astype(float) for k in ("high", "low", "close"))
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1, skipna=True)
    return tr


def atr(df: pd.DataFrame, n: int) -> pd.Series:
    return rma(true_range(df), n)


def adx(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """
    ADX по Уайлдеру. Возвращает DataFrame с колонками adx, pdi, mdi.
    +DM/-DM/TR считаются с бара 1 (на баре 0 нет предыдущего), затем RMA(n);
    ADX = RMA(n) от DX → первые валидные значения появляются на баре 2n-1.
    """
    n = _check_len(n)
    h, l = df["high"].astype(float), df["low"].astype(float)
    up = h.diff()
    down = -l.diff()
    pdm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    tr = true_range(df)
    # бар 0 исключаем: у него нет DM
    pdm.iloc[0] = np.nan
    mdm.iloc[0] = np.nan
    tr = tr.copy()
    tr.iloc[0] = np.nan

    atr_ = rma(tr, n)
    pdi = 100.0 * rma(pdm, n) / atr_
    mdi = 100.0 * rma(mdm, n) / atr_
    denom = (pdi + mdi).replace(0.0, np.nan)
    dx = 100.0 * (pdi - mdi).abs() / denom
    dx = dx.where(~(pdi.notna() & mdi.notna() & denom.isna()), 0.0)  # pdi=mdi=0 → DX=0
    return pd.DataFrame({"adx": rma(dx, n), "pdi": pdi, "mdi": mdi}, index=df.index)


def macd(s: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    if fast >= slow:
        raise ValueError("macd: fast must be < slow")
    line = ema(s, fast) - ema(s, slow)
    sig = ema(line, signal)
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig}, index=s.index)


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    """RSI Уайлдера. Только рост → 100, только падение → 0."""
    n = _check_len(n)
    d = s.astype(float).diff()
    gain = rma(d.clip(lower=0.0), n)
    loss = rma((-d).clip(lower=0.0), n)
    rs = gain / loss
    out = 100.0 - 100.0 / (1.0 + rs)
    out = out.where(loss != 0.0, 100.0)
    out = out.where(~((gain == 0.0) & (loss == 0.0)), 50.0)
    return out.where(gain.notna() & loss.notna())


def donchian(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """Канал по ПРЕДЫДУЩИМ n барам (текущий бар не включается — без заглядывания)."""
    n = _check_len(n)
    upper = df["high"].astype(float).rolling(n, min_periods=n).max().shift(1)
    lower = df["low"].astype(float).rolling(n, min_periods=n).min().shift(1)
    return pd.DataFrame({"upper": upper, "lower": lower}, index=df.index)

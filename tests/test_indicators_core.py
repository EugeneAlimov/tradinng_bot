"""
Индикаторы сверяются с вручную посчитанными значениями
и с независимой «наивной» реализацией на чистом Python.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from src.indicators import adx, atr, donchian, ema, macd, rma, rsi, sma, true_range


def s(vals):
    return pd.Series(vals, dtype=float)


def ohlc(h, l, c):
    return pd.DataFrame({"high": h, "low": l, "close": c}, dtype=float)


# ---------- EMA / RMA / SMA: ручной расчёт ----------


def test_ema_hand_computed():
    # n=3, alpha=0.5; засев = mean(1,2,3)=2; затем 0.5*4+0.5*2=3; 0.5*5+0.5*3=4
    out = ema(s([1, 2, 3, 4, 5]), 3)
    assert out.iloc[:2].isna().all()
    assert out.iloc[2:].tolist() == pytest.approx([2.0, 3.0, 4.0])


def test_rma_hand_computed():
    # n=2, alpha=0.5; засев mean(2,4)=3; (3*1+6)/2=4.5; (4.5+0)/2=2.25
    out = rma(s([2, 4, 6, 0]), 2)
    assert math.isnan(out.iloc[0])
    assert out.iloc[1:].tolist() == pytest.approx([3.0, 4.5, 2.25])


def test_sma_warmup_is_nan():
    out = sma(s([1, 2, 3, 4]), 3)
    assert out.iloc[:2].isna().all()
    assert out.iloc[2:].tolist() == pytest.approx([2.0, 3.0])


def test_ema_skips_leading_nan():
    out = ema(s([np.nan, 1, 2, 3, 4]), 3)
    assert out.iloc[:3].isna().all()
    assert out.iloc[3] == pytest.approx(2.0)


def test_bad_period_raises():
    with pytest.raises(ValueError):
        ema(s([1, 2, 3]), 0)


# ---------- TR / ATR ----------


def test_true_range_hand_computed():
    df = ohlc(h=[10, 12, 11], l=[8, 9, 7], c=[9, 11, 8])
    # бар0: 10-8=2; бар1: max(3, |12-9|=3, |9-9|=0)=3; бар2: max(4, |11-11|=0, |7-11|=4)=4
    assert true_range(df).tolist() == pytest.approx([2.0, 3.0, 4.0])


def test_atr_is_rma_of_tr():
    df = ohlc(h=[10, 12, 11, 13], l=[8, 9, 7, 10], c=[9, 11, 8, 12])
    # TR = [2,3,4, max(3,|13-8|=5,|10-8|=2)=5]; n=2: засев 2.5, (2.5+4)/2=3.25, (3.25+5)/2=4.125
    assert atr(df, 2).iloc[1:].tolist() == pytest.approx([2.5, 3.25, 4.125])


# ---------- ADX: сверка с независимой наивной реализацией ----------


def _naive_adx(h, l, c, n):
    def wilder(xs):
        out = [None] * len(xs)
        idx = [i for i, x in enumerate(xs) if x is not None]
        if len(idx) < n:
            return out
        st = idx[0]
        prev = sum(xs[st : st + n]) / n
        out[st + n - 1] = prev
        for i in range(st + n, len(xs)):
            prev = (prev * (n - 1) + xs[i]) / n
            out[i] = prev
        return out

    N = len(c)
    pdm, mdm, tr = [None], [None], [None]
    for i in range(1, N):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm.append(up if (up > dn and up > 0) else 0.0)
        mdm.append(dn if (dn > up and dn > 0) else 0.0)
        tr.append(max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])))
    a, p, m = wilder(tr), wilder(pdm), wilder(mdm)
    pdi = [None if a[i] is None else 100 * p[i] / a[i] for i in range(N)]
    mdi = [None if a[i] is None else 100 * m[i] / a[i] for i in range(N)]
    dx = [
        (
            None
            if pdi[i] is None
            else (0.0 if pdi[i] + mdi[i] == 0 else 100 * abs(pdi[i] - mdi[i]) / (pdi[i] + mdi[i]))
        )
        for i in range(N)
    ]
    return wilder(dx), pdi, mdi


def test_adx_matches_naive_reference():
    rng = np.random.default_rng(7)
    c = 100 + np.cumsum(rng.normal(0, 1, 80))
    h = c + rng.uniform(0.1, 1.5, 80)
    l = c - rng.uniform(0.1, 1.5, 80)
    n = 5
    got = adx(ohlc(h, l, c), n)
    ref_adx, ref_pdi, ref_mdi = _naive_adx(list(h), list(l), list(c), n)

    for col, ref in (("adx", ref_adx), ("pdi", ref_pdi), ("mdi", ref_mdi)):
        for i, r in enumerate(ref):
            if r is None:
                assert math.isnan(got[col].iloc[i]), (col, i)
            else:
                assert got[col].iloc[i] == pytest.approx(r, rel=1e-12), (col, i)
    # первые валидные: DI на баре n, ADX на баре 2n-1
    assert got["pdi"].first_valid_index() == n
    assert got["adx"].first_valid_index() == 2 * n - 1


def test_adx_strong_uptrend():
    c = np.arange(1.0, 61.0)
    got = adx(ohlc(c + 0.5, c - 0.5, c), 14).iloc[-1]
    assert got["pdi"] > got["mdi"]
    assert got["adx"] > 50


# ---------- MACD / RSI / Donchian ----------


def test_macd_is_difference_of_emas():
    x = s(np.linspace(1, 50, 60) + np.sin(np.arange(60)))
    m = macd(x, 3, 6, 4)
    pd.testing.assert_series_equal(m["macd"], ema(x, 3) - ema(x, 6), check_names=False)
    pd.testing.assert_series_equal(m["signal"], ema(m["macd"], 4), check_names=False)


def test_rsi_extremes_and_hand_value():
    assert rsi(s([1, 2, 3, 4, 5]), 2).iloc[-1] == pytest.approx(100.0)
    assert rsi(s([5, 4, 3, 2, 1]), 2).iloc[-1] == pytest.approx(0.0)
    # diffs: +2, -1, +1 ; n=2: gain seed mean(2,0)=1, loss seed mean(0,1)=0.5 -> RSI=66.67
    # далее gain=(1+1)/2=1, loss=(0.5+0)/2=0.25 -> RS=4 -> RSI=80
    out = rsi(s([10, 12, 11, 12]), 2)
    assert out.iloc[2] == pytest.approx(100 - 100 / 3)
    assert out.iloc[3] == pytest.approx(80.0)


def test_donchian_excludes_current_bar():
    df = pd.DataFrame({"high": [1, 5, 2, 3, 9], "low": [0, 1, 1, 2, 2]}, dtype=float)
    d = donchian(df, 2)
    # на баре 4 канал = max(high[2:4])=3, а не 9 (текущий бар не участвует)
    assert d["upper"].iloc[4] == 3.0
    assert d["lower"].iloc[4] == 1.0
    assert d["upper"].iloc[:2].isna().all()

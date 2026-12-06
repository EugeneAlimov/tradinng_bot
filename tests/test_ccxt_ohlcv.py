"""Загрузчик свечей: пагинация, дыры, незакрытая свеча, кеш — на фейковой бирже без сети."""

from __future__ import annotations

import pandas as pd
import pytest

from src.backtest.io import load_ohlcv_csv
from src.data.ccxt_ohlcv import (
    HistoryNotSupported,
    cache_path,
    fetch_ohlcv_range,
    update_cache,
)

MIN = 60_000
T0 = 1_700_000_000_000 - (1_700_000_000_000 % (5 * MIN))  # выровнено на 5m


class FakeExchange:
    """Ведёт себя как Bitvavo в ccxt: отдаёт до `limit` свечей начиная с `since`."""

    id = "fake"
    timeframes = {"1m": "1m", "5m": "5m"}

    def __init__(self, candles, ignore_since=False):
        self.candles = sorted(candles)
        self.ignore_since = ignore_since
        self.calls = 0

    @staticmethod
    def parse_timeframe(tf):
        return {"1m": 60, "5m": 300}[tf]

    def fetch_ohlcv(self, symbol, timeframe, since=None, limit=None):
        self.calls += 1
        if self.ignore_since:  # как OHLC Kraken: всегда последние `limit`
            return [list(c) for c in self.candles[-limit:]]
        tf = self.parse_timeframe(timeframe) * 1000
        end = since + limit * tf
        return [list(c) for c in self.candles if since <= c[0] < end]


def candle(i, price=1.0, step=5 * MIN):
    return (T0 + i * step, price, price * 1.01, price * 0.99, price, 10.0)


def test_paginates_across_many_windows():
    ex = FakeExchange([candle(i, 1 + i / 1000) for i in range(250)])
    df = fetch_ohlcv_range(
        ex, "X/EUR", "5m", T0, until_ms=T0 + 250 * 5 * MIN, limit=40, now_ms=lambda: T0 + 10**9
    )
    assert len(df) == 250
    assert df.index.is_monotonic_increasing and not df.index.has_duplicates
    assert str(df.index.tz) == "UTC"
    assert ex.calls == 7  # ceil(250/40)


def test_skips_empty_windows_and_keeps_real_gaps():
    # свечи 0..9 и 200..209; между ними пусто (нет сделок / биржа лежала)
    ex = FakeExchange([candle(i) for i in list(range(10)) + list(range(200, 210))])
    df = fetch_ohlcv_range(
        ex, "X/EUR", "5m", T0, until_ms=T0 + 300 * 5 * MIN, limit=50, now_ms=lambda: T0 + 10**9
    )
    assert len(df) == 20
    assert df.index[10] - df.index[9] == pd.Timedelta(minutes=5 * 191)


def test_drops_unclosed_last_candle():
    ex = FakeExchange([candle(i) for i in range(10)])
    now = T0 + 9 * 5 * MIN + 2 * MIN  # свеча 9 ещё идёт
    df = fetch_ohlcv_range(ex, "X/EUR", "5m", T0, limit=100, now_ms=lambda: now)
    assert len(df) == 9


def test_exchange_ignoring_since_is_an_error_not_silent_gap():
    ex = FakeExchange([candle(i) for i in range(5000)], ignore_since=True)
    with pytest.raises(HistoryNotSupported):
        fetch_ohlcv_range(ex, "X/EUR", "5m", T0, limit=720, now_ms=lambda: T0 + 10**10)


def test_rejects_unsupported_timeframe():
    with pytest.raises(ValueError, match="not supported"):
        fetch_ohlcv_range(FakeExchange([]), "X/EUR", "1d", T0, now_ms=lambda: T0 + 10**9)


def test_cache_is_incremental_and_loadable_by_engine(tmp_path):
    ex = FakeExchange([candle(i, 1 + i / 100) for i in range(100)])
    since = pd.Timestamp(T0, unit="ms", tz="UTC")

    r1 = update_cache(ex, "X/EUR", "5m", since, root=tmp_path, limit=30, now_ms=lambda: T0 + 60 * 5 * MIN)
    assert (r1.rows, r1.new_rows, r1.missing_bars) == (60, 60, 0)

    calls_before = ex.calls
    r2 = update_cache(ex, "X/EUR", "5m", since, root=tmp_path, limit=30, now_ms=lambda: T0 + 100 * 5 * MIN)
    assert (r2.rows, r2.new_rows) == (100, 40)
    assert ex.calls - calls_before == 2  # докачан только хвост

    path = cache_path("fake", "X/EUR", "5m", tmp_path)
    assert path == r2.path and path.name == "X-EUR_5m.csv"
    df = load_ohlcv_csv(path)  # формат совместим с движком
    assert len(df) == 100 and df["close"].iloc[-1] == pytest.approx(1.99)


def test_cache_reports_missing_bars(tmp_path):
    ex = FakeExchange([candle(i) for i in range(20) if i not in (5, 6, 7)])
    r = update_cache(
        ex, "X/EUR", "5m", pd.Timestamp(T0, unit="ms", tz="UTC"), root=tmp_path, now_ms=lambda: T0 + 10**9
    )
    assert r.missing_bars == 3

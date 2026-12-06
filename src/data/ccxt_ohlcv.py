# src/data/ccxt_ohlcv.py
"""
Загрузка исторических свечей с любой биржи через ccxt + локальный CSV-кеш.

- пагинация по окнам `limit` свечей; пустые окна (нет сделок / до листинга) пропускаются;
- незакрытая последняя свеча отбрасывается — в истории только закрытые бары;
- если биржа игнорирует `since` и отдаёт только свежие данные (так делает, например,
  OHLC-эндпоинт Kraken — последние 720 свечей), это ошибка, а не «тихие» дыры в данных;
- кеш дописывается инкрементально: data/ohlcv/<exchange>/<BASE-QUOTE>_<tf>.csv.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, List, Optional

import pandas as pd

COLUMNS = ["open", "high", "low", "close", "volume"]
DEFAULT_CACHE = Path("data/ohlcv")


class HistoryNotSupported(RuntimeError):
    pass


def make_exchange(name: str, **config: Any):
    import ccxt  # локальный импорт: ccxt тяжёлый, нужен только здесь

    if name not in ccxt.exchanges:
        raise ValueError(f"unknown exchange '{name}'")
    return getattr(ccxt, name)({"enableRateLimit": True, **config})


def timeframe_ms(exchange, timeframe: str) -> int:
    tfs = getattr(exchange, "timeframes", None) or {}
    if tfs and timeframe not in tfs:
        raise ValueError(f"timeframe '{timeframe}' not supported; available: {list(tfs)}")
    return int(exchange.parse_timeframe(timeframe) * 1000)


def fetch_ohlcv_range(
    exchange,
    symbol: str,
    timeframe: str,
    since_ms: int,
    until_ms: Optional[int] = None,
    limit: int = 1000,
    now_ms: Optional[Callable[[], int]] = None,
) -> pd.DataFrame:
    """Закрытые свечи в [since_ms, until_ms). Возвращает DataFrame с UTC DatetimeIndex."""
    now = (now_ms or (lambda: int(time.time() * 1000)))()
    tf = timeframe_ms(exchange, timeframe)
    until = min(until_ms if until_ms is not None else now, now)
    rows: List[list] = []
    cursor = since_ms
    while cursor < until:
        batch = exchange.fetch_ohlcv(symbol, timeframe, since=cursor, limit=limit) or []
        window_end = cursor + limit * tf
        batch = [r for r in batch if cursor <= r[0] < until]
        if batch and batch[0][0] >= window_end:
            raise HistoryNotSupported(
                f"{exchange.id}: asked for candles from {pd.Timestamp(cursor, unit='ms', tz='UTC')}, "
                f"got data starting {pd.Timestamp(batch[0][0], unit='ms', tz='UTC')} — "
                "exchange does not paginate history via `since`"
            )
        if batch:
            rows.extend(batch)
            nxt = batch[-1][0] + tf
        else:
            nxt = window_end  # пустое окно: нет сделок или пара ещё не листилась
        if nxt <= cursor:
            raise RuntimeError("pagination did not advance")
        cursor = nxt

    df = _to_frame(rows)
    closed = df.index.asi8 // 10**6 + tf <= now
    return df[closed]


def _to_frame(rows: List[list]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], tz="UTC", name="time"), dtype=float)
    df = pd.DataFrame(rows, columns=["ts", *COLUMNS])
    df = df.drop_duplicates("ts", keep="last").sort_values("ts")
    idx = pd.DatetimeIndex(pd.to_datetime(df.pop("ts"), unit="ms", utc=True), name="time")
    return df.set_index(idx).astype(float)


@dataclass
class FetchReport:
    path: Path
    rows: int
    new_rows: int
    first: Optional[pd.Timestamp]
    last: Optional[pd.Timestamp]
    missing_bars: int


def cache_path(exchange_id: str, symbol: str, timeframe: str, root: Path = DEFAULT_CACHE) -> Path:
    return root / exchange_id / f"{symbol.replace('/', '-')}_{timeframe}.csv"


def read_cache(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    idx = pd.DatetimeIndex(pd.to_datetime(df.pop("time"), utc=True), name="time")
    return df.set_index(idx)[COLUMNS].astype(float)


def update_cache(
    exchange,
    symbol: str,
    timeframe: str,
    since: pd.Timestamp,
    root: Path = DEFAULT_CACHE,
    limit: int = 1000,
    now_ms: Optional[Callable[[], int]] = None,
) -> FetchReport:
    """Докачивает недостающие закрытые свечи в CSV-кеш и возвращает отчёт."""
    path = cache_path(exchange.id, symbol, timeframe, root)
    tf = timeframe_ms(exchange, timeframe)
    ts = pd.Timestamp(since)
    ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
    since_ms = int(ts.value // 10**6)
    old = read_cache(path) if path.exists() else _to_frame([])

    if len(old) and since_ms >= old.index[0].value // 10**6:
        start = old.index[-1].value // 10**6 + tf  # только хвост
    else:
        start = since_ms  # кеша нет или запрошено раньше начала кеша → качаем заново
        old = _to_frame([])
    new = fetch_ohlcv_range(exchange, symbol, timeframe, start, limit=limit, now_ms=now_ms)

    df = pd.concat([old, new])
    df = df[~df.index.duplicated(keep="last")].sort_index()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    df.reset_index().assign(time=lambda d: d["time"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")).to_csv(
        tmp, index=False
    )
    tmp.replace(path)

    missing = 0
    if len(df) > 1:
        expected = (df.index[-1] - df.index[0]) // pd.Timedelta(milliseconds=tf) + 1
        missing = int(expected - len(df))
    return FetchReport(
        path=path,
        rows=len(df),
        new_rows=len(new),
        first=df.index[0] if len(df) else None,
        last=df.index[-1] if len(df) else None,
        missing_bars=missing,
    )

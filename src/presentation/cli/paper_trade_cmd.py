# -*- coding: utf-8 -*-
"""
paper_trade_cmd.py
Единый CLI:
  • Режим А: прямой paper-trade по одному набору параметров (возвращает net_pnl и trades).
  • Режим B: авто-пайплайн — запускает sweep_cli с гридом и (опционально) rank_cli.

Совместимо с Python 3.13. Без внешних зависимостей кроме pandas/numpy.
Форматы вывода:
  --emit-format json|kv|two (по умолчанию json)
  --emit-plain (эквивалент two)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from typing import List, Tuple, Optional

import numpy as np
import pandas as pd


# ---------- утилиты ----------

def _setup_logging(quiet: bool) -> None:
    level = logging.WARNING if quiet else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [paper-cmd] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _resample_ohlcv(df: pd.DataFrame, rule: str, time_col: str = "timestamp") -> pd.DataFrame:
    # 'T' → deprecated: используем 'min'
    rule = rule.replace("T", "min")
    ohlc = df.resample(rule, on=time_col).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    )
    ohlc = ohlc.dropna(how="any")
    ohlc.reset_index(inplace=True)
    ohlc.rename(columns={time_col: "time"}, inplace=True)
    return ohlc


def _ensure_time(df: pd.DataFrame) -> Tuple[pd.DataFrame, str]:
    for cand in ("timestamp", "time", "datetime", "date"):
        if cand in df.columns:
            if cand != "timestamp":
                df = df.rename(columns={cand: "timestamp"})
            return df, "timestamp"
    if df.index.name is not None and np.issubdtype(df.index.dtype, np.datetime64):
        df = df.reset_index().rename(columns={df.index.name: "timestamp"})
        return df, "timestamp"
    raise ValueError("Не найдена колонка времени (ищу: timestamp|time|datetime|date).")


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def _adx(df: pd.DataFrame, period: int = 14):
    high, low, close = df["high"], df["low"], df["close"]
    up_move = high.diff()
    down_move = -low.diff()

    plus_dm = ((up_move > down_move) & (up_move > 0)) * up_move
    minus_dm = ((down_move > up_move) & (down_move > 0)) * down_move

    prev_close = close.shift(1)
    tr_raw = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    tr = tr_raw.ewm(alpha=1.0 / period, adjust=False).mean()

    plus_di = 100 * (plus_dm.ewm(alpha=1.0 / period, adjust=False).mean() / tr).replace([np.inf, -np.inf], np.nan)
    minus_di = 100 * (minus_dm.ewm(alpha=1.0 / period, adjust=False).mean() / tr).replace([np.inf, -np.inf], np.nan)

    dx = (100 * (plus_di - minus_di).abs() / (plus_di + minus_di)).replace([np.inf, -np.inf], np.nan)
    adx = dx.ewm(alpha=1.0 / period, adjust=False).mean()
    return adx.fillna(0.0), plus_di.fillna(0.0), minus_di.fillna(0.0)


@dataclass
class Params:
    ema_fast: int
    ema_slow: int
    adx_len: int
    adx_on: float
    adx_off: float
    require_di: bool
    htf_tf: Optional[str]
    htf_ema_fast: Optional[int]
    htf_ema_slow: Optional[int]
    atr_len: int
    stop_atr: float
    take_atr: Optional[float]
    trail_atr: Optional[float]
    breakeven_rr: Optional[float]
    trail_activate_rr: Optional[float]
    entry_lag: int
    cooldown_bars: int
    min_hold_bars: int
    fee_bps: float
    slip_bps: float
    qty: float


def simulate_strategy(df: pd.DataFrame, p: Params) -> Tuple[float, int]:
    df = df.copy()
    df["ema_f"] = _ema(df["close"], p.ema_fast)
    df["ema_s"] = _ema(df["close"], p.ema_slow)
    adx, di_plus, di_minus = _adx(df, p.adx_len)
    df["adx"] = adx
    df["di_plus"] = di_plus
    df["di_minus"] = di_minus
    df["atr"] = _atr(df, p.atr_len)

    in_pos = False
    entry_price = 0.0
    best_price = 0.0
    cooldown = 0
    bars_in_trade = 0

    net = 0.0
    trades = 0

    fee_mul = p.fee_bps / 10000.0
    slip_mul = p.slip_bps / 10000.0

    start = max(p.ema_slow, p.adx_len, p.atr_len) + 2
    for i in range(start, len(df)):
        row = df.iloc[i]

        # cooldown
        if cooldown > 0:
            cooldown -= 1

        # управление позицией
        if in_pos:
            bars_in_trade += 1
            best_price = max(best_price, row["high"])

            # базовый стоп от ATR
            stop_base = entry_price - p.stop_atr * row["atr"]

            # безубыток
            if p.breakeven_rr is not None and p.stop_atr > 0:
                rr = (best_price - entry_price) / (p.stop_atr * row["atr"])
                if rr >= p.breakeven_rr:
                    stop_base = max(stop_base, entry_price)

            # трейл после активации
            if p.trail_atr and p.trail_activate_rr is not None and p.stop_atr > 0:
                rr = (best_price - entry_price) / (p.stop_atr * row["atr"])
                if rr >= p.trail_activate_rr:
                    stop_base = max(stop_base, best_price - p.trail_atr * row["atr"])

            exit_by_stop = (row["low"] <= stop_base) and (bars_in_trade >= p.min_hold_bars)

            exit_by_take = False
            if p.take_atr:
                take_price = entry_price + p.take_atr * row["atr"]
                exit_by_take = (row["high"] >= take_price) and (bars_in_trade >= p.min_hold_bars)

            exit_by_adx_off = (row["adx"] < p.adx_off) and (bars_in_trade >= p.min_hold_bars)

            if exit_by_stop or exit_by_take or exit_by_adx_off:
                # простая модель выхода: берём close текущего бара и проскальзывание/комиссию
                exit_px = row["close"] * (1 - slip_mul)
                round_fee = (entry_price + exit_px) * fee_mul
                pnl = (exit_px - entry_price) * p.qty - round_fee
                net += pnl
                trades += 1

                in_pos = False
                cooldown = p.cooldown_bars
                bars_in_trade = 0
                continue

        # вход
        if (not in_pos) and cooldown == 0:
            cond_ema = row["ema_f"] > row["ema_s"]
            cond_adx = row["adx"] >= p.adx_on
            if p.require_di:
                cond_adx = cond_adx and (row["di_plus"] > row["di_minus"])
            if cond_ema and cond_adx:
                entry_px = row["open"] * (1 + slip_mul)
                in_pos = True
                entry_price = entry_px
                best_price = entry_px
                bars_in_trade = 0

    return float(net), int(trades)


# ---------- аргументы ----------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="paper-trade", add_help=True)

    # Режим B: авто-пайплайн
    p.add_argument("--sweep-args", type=str, help="Строка аргументов для sweep_cli (грид).")
    p.add_argument("--rank-args", type=str, help="Строка аргументов для rank_cli (ранжирование).")

    # Совместимость с внешним раннером (no-op здесь)
    p.add_argument("--wf-splits", type=int, default=None, help="Совместимость с раннером; игнорируется в этом CLI.")
    p.add_argument("--wf-min-trades", type=int, default=None, help="Совместимость с раннером; игнорируется.")
    p.add_argument("--cache-all", action="store_true", help="Совместимость с раннером; игнорируется.")

    # I/O и формат
    p.add_argument("--ohlcv", required=False, help="CSV с колонками: time/timestamp, open, high, low, close, volume.")
    p.add_argument("--time-col", default=None, help="Имя колонки времени (если None — авто).")
    p.add_argument("--resample", required=False, help="Напр. '5min', '1h'.")
    p.add_argument("--emit-format", choices=["json", "kv", "two"], default="json")
    p.add_argument("--emit-plain", action="store_true", help="Синоним emit-format=two.")
    p.add_argument("--quiet", action="store_true")

    # Параметры стратегии
    p.add_argument("--ema-fast", type=int, required=False)
    p.add_argument("--ema-slow", type=int, required=False)
    p.add_argument("--adx-len", type=int, required=False)
    p.add_argument("--adx-on", type=float, required=False)
    p.add_argument("--adx-off", type=float, required=False)
    p.add_argument("--require-di", type=str, default="true")
    p.add_argument("--htf-tf", type=str, default=None)
    p.add_argument("--htf-ema-fast", type=int, default=None)
    p.add_argument("--htf-ema-slow", type=int, default=None)
    p.add_argument("--atr-len", type=int, default=14)
    p.add_argument("--stop-atr", type=float, required=False)
    p.add_argument("--take-atr", type=float, default=None)
    p.add_argument("--trail-atr", type=float, default=None)
    p.add_argument("--breakeven-rr", type=float, default=None)
    p.add_argument("--trail-activate-rr", type=float, default=None)
    p.add_argument("--entry-lag", type=int, default=0)
    p.add_argument("--cooldown-bars", type=int, required=False)
    p.add_argument("--min-hold-bars", type=int, default=0)
    p.add_argument("--fill-mode", type=str, default="default")  # заглушка
    p.add_argument("--fee-bps", type=float, required=False)
    p.add_argument("--slip-bps", type=float, required=False)
    p.add_argument("--qty", type=float, required=False)

    return p


# ---------- режимы ----------

def run_auto(ns: argparse.Namespace) -> int:
    if any(v is not None for v in (ns.wf_splits, ns.wf_min_trades)) or ns.cache_all:
        logging.info(
            "wf-аргументы приняты (splits=%s, min_trades=%s, cache_all=%s) — no-op в этом CLI.",
            ns.wf_splits, ns.wf_min_trades, ns.cache_all
        )

    sweep_cmd: List[str] = [sys.executable, "-m", "src.presentation.cli.sweep_cli"]
    if ns.sweep_args:
        sweep_cmd += shlex.split(ns.sweep_args)

    # paper-cli для парсабельного вывода
    paper_cli = f"{sys.executable} -m src.presentation.cli.paper_trade_cmd --emit-format kv --quiet"
    sweep_cmd += ["--paper-cli", paper_cli]

    logging.info("exec: %s", " ".join(sweep_cmd))
    rc = subprocess.run(sweep_cmd).returncode
    if rc != 0:
        logging.error("sweep step failed with rc=%s", rc)
        return rc

    if ns.rank_args:
        rank_cmd: List[str] = [sys.executable, "-m", "src.presentation.cli.rank_cli"]
        rank_cmd += shlex.split(ns.rank_args)
        logging.info("exec: %s", " ".join(rank_cmd))
        rc = subprocess.run(rank_cmd).returncode
        return rc
    return 0


def _emit(net: float, trades: int, fmt: str) -> int:
    if fmt == "json":
        print(json.dumps({"net": net, "net_pnl": net, "trades": trades}))
    elif fmt == "kv":
        print(f"net={net} trades={trades}")
    else:  # two
        print(f"{net} {trades}")
    return 0


def run_single(ns: argparse.Namespace) -> int:
    df = pd.read_csv(ns.ohlcv)
    df, _ = _ensure_time(df)
    if not np.issubdtype(df["timestamp"].dtype, np.datetime64):
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=False, errors="coerce")
    df = df.dropna(subset=["timestamp", "open", "high", "low", "close"])
    df = _resample_ohlcv(df, ns.resample, time_col="timestamp")

    params = Params(
        ema_fast=ns.ema_fast,
        ema_slow=ns.ema_slow,
        adx_len=ns.adx_len,
        adx_on=ns.adx_on,
        adx_off=ns.adx_off,
        require_di=str(ns.require_di).lower() in ("1", "true", "yes", "y"),
        htf_tf=ns.htf_tf,
        htf_ema_fast=ns.htf_ema_fast,
        htf_ema_slow=ns.htf_ema_slow,
        atr_len=ns.atr_len,
        stop_atr=ns.stop_atr,
        take_atr=ns.take_atr,
        trail_atr=ns.trail_atr,
        breakeven_rr=ns.breakeven_rr,
        trail_activate_rr=ns.trail_activate_rr,
        entry_lag=ns.entry_lag,
        cooldown_bars=ns.cooldown_bars,
        min_hold_bars=ns.min_hold_bars,
        fee_bps=ns.fee_bps,
        slip_bps=ns.slip_bps,
        qty=ns.qty,
    )

    net, trades = simulate_strategy(df, params)
    return _emit(net, trades, "two" if ns.emit_plain else ns.emit_format)


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    # ВАЖНО: терпимо относимся к незнакомым флагам (совместимость с внешними раннерами)
    ns, unknown = parser.parse_known_args(argv)
    _setup_logging(ns.quiet)
    if unknown:
        logging.info("игнорирую неизвестные аргументы: %s", " ".join(unknown))

    # Режим B: авто-пайплайн
    if ns.sweep_args:
        return run_auto(ns)

    # Режим А: одиночный прогон
    required = [
        ns.ohlcv, ns.resample, ns.ema_fast, ns.ema_slow, ns.adx_len,
        ns.adx_on, ns.adx_off, ns.require_di, ns.stop_atr,
        ns.cooldown_bars, ns.fee_bps, ns.slip_bps, ns.qty
    ]
    if any(v is None for v in required):
        parser.print_help(sys.stderr)
        return 2

    return run_single(ns)


if __name__ == "__main__":
    sys.exit(main())

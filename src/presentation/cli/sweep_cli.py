# src/presentation/cli/sweep_cli.py


# -*- coding: utf-8 -*-
"""
Sweep CLI
---------
Composes a parameter grid, calls the paper-trade CLI for each combo, and
saves a CSV with results.

Designed to be drop-in for the current tradinng_bot layout.
• Robust to paper_cli output formats: supports "kv" (net=.. trades=..), JSON, or "two".
• Shows progress every N combos.
• Works with Python 3.13, uses only stdlib + pandas/numpy.

Example (what paper_trade_cmd.run_auto builds):
  python -m src.presentation.cli.sweep_cli \
    --ohlcv data/demo_ohlcv_1m.csv --resample 5min \
    --ema-fast 12 --ema-slow 21 \
    --adx-len 14 --adx-on 28,32 --adx-off 18,20,22 \
    --require-di true --htf-tf 15min,1h \
    --stop-atr 2.0,2.5,3.0 --take-atr 1.0,1.5,2.0 --trail-atr 1.0,2.0 \
    --cooldown-bars 0,12,24 --min-hold-bars 0,6 \
    --breakeven-rr 0.5,1.0 --trail-activate-rr 1.5,3.0 \
    --fee-bps 10 --slip-bps 2 --qty 1 \
    --out reports/sweep_full.csv \
    --paper-cli "python -m src.presentation.cli.paper_trade_cmd --emit-format kv --quiet"
"""
from __future__ import annotations

import argparse
import itertools
import json
import logging
import math
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from typing import Iterable, List, Tuple, Dict, Any, Optional

import numpy as np
import pandas as pd


# ----------------------------- utils -----------------------------

def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [sweep] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _csv_list(val: Optional[str], cast=float) -> Optional[List[Any]]:
    if val is None:
        return None
    s = str(val).strip()
    if s == "":
        return None
    if "," in s:
        parts = [p.strip() for p in s.split(",") if p.strip() != ""]
    else:
        parts = [s]
    out: List[Any] = []
    for p in parts:
        if cast is bool:
            out.append(p.lower() in ("1", "true", "t", "y", "yes"))
        elif cast is int:
            out.append(int(p))
        elif cast is float:
            out.append(float(p))
        else:
            out.append(p)
    return out


def _ensure_list(x: Optional[List[Any]], default: Any = None) -> List[Any]:
    return x if x is not None else [default]


@dataclass(frozen=True)
class Combo:
    # core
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

    def as_cli(self) -> List[str]:
        args: List[str] = [
            "--ema-fast", str(self.ema_fast),
            "--ema-slow", str(self.ema_slow),
            "--adx-len", str(self.adx_len),
            "--adx-on", str(self.adx_on),
            "--adx-off", str(self.adx_off),
            "--require-di", "true" if self.require_di else "false",
            "--atr-len", str(self.atr_len),
            "--stop-atr", str(self.stop_atr),
            "--cooldown-bars", str(self.cooldown_bars),
            "--min-hold-bars", str(self.min_hold_bars),
            "--fee-bps", str(self.fee_bps),
            "--slip-bps", str(self.slip_bps),
            "--qty", str(self.qty),
        ]
        if self.take_atr is not None:
            args += ["--take-atr", str(self.take_atr)]
        if self.trail_atr is not None:
            args += ["--trail-atr", str(self.trail_atr)]
        if self.breakeven_rr is not None:
            args += ["--breakeven-rr", str(self.breakeven_rr)]
        if self.trail_activate_rr is not None:
            args += ["--trail-activate-rr", str(self.trail_activate_rr)]
        if self.entry_lag:
            args += ["--entry-lag", str(self.entry_lag)]
        if self.htf_tf:
            args += ["--htf-tf", str(self.htf_tf)]
        if self.htf_ema_fast is not None:
            args += ["--htf-ema-fast", str(self.htf_ema_fast)]
        if self.htf_ema_slow is not None:
            args += ["--htf-ema-slow", str(self.htf_ema_slow)]
        return args


_KV_RE = re.compile(r"net\s*=\s*([-+eE0-9\.]+)\s+trades\s*=\s*([0-9]+)")


def _parse_paper_output(text: str) -> Tuple[float, int]:
    text = (text or "").strip()
    # try kv
    m = _KV_RE.search(text)
    if m:
        net = float(m.group(1))
        trades = int(m.group(2))
        return net, trades
    # try json
    try:
        obj = json.loads(text)
        if isinstance(obj, dict) and "net" in obj and "trades" in obj:
            return float(obj["net"]), int(obj["trades"])
    except Exception:
        pass
    # try "two" format: "<net> <trades>"
    parts = text.replace(",", " ").split()
    if len(parts) >= 2:
        try:
            return float(parts[0]), int(float(parts[1]))
        except Exception:
            pass
    # fallback
    return float("nan"), 0


# ----------------------------- main logic -----------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sweep", add_help=True)

    # I/O
    p.add_argument("--ohlcv", required=True)
    p.add_argument("--resample", required=True)
    p.add_argument("--out", default="reports/sweep_full.csv")

    # paper cli
    p.add_argument("--paper-cli",
                   default=f"{shlex.quote(sys.executable)} -m src.presentation.cli.paper_trade_cmd --emit-format kv --quiet")

    # grid parameters (accept comma-separated lists)
    p.add_argument("--ema-fast")
    p.add_argument("--ema-slow")
    p.add_argument("--adx-len")
    p.add_argument("--adx-on")
    p.add_argument("--adx-off")
    p.add_argument("--require-di", default="true")
    p.add_argument("--htf-tf", default=None)
    p.add_argument("--htf-ema-fast", default=None)
    p.add_argument("--htf-ema-slow", default=None)
    p.add_argument("--atr-len", default="14")
    p.add_argument("--stop-atr")
    p.add_argument("--take-atr", default=None)
    p.add_argument("--trail-atr", default=None)
    p.add_argument("--breakeven-rr", default=None)
    p.add_argument("--trail-activate-rr", default=None)
    p.add_argument("--entry-lag", default="0")
    p.add_argument("--cooldown-bars")
    p.add_argument("--min-hold-bars", default="0")
    p.add_argument("--fee-bps")
    p.add_argument("--slip-bps")
    p.add_argument("--qty")

    p.add_argument("--progress-step", type=int, default=50)
    return p


def _build_grid(ns: argparse.Namespace) -> List[Combo]:
    ema_fast = _csv_list(ns.ema_fast, int)
    ema_slow = _csv_list(ns.ema_slow, int)
    adx_len = _csv_list(ns.adx_len, int)
    adx_on = _csv_list(ns.adx_on, float)
    adx_off = _csv_list(ns.adx_off, float)
    require_di = _csv_list(ns.require_di, bool)
    htf_tf = _csv_list(ns.htf_tf, str)
    htf_ema_fast = _csv_list(ns.htf_ema_fast, int)
    htf_ema_slow = _csv_list(ns.htf_ema_slow, int)
    atr_len = _csv_list(ns.atr_len, int)
    stop_atr = _csv_list(ns.stop_atr, float)
    take_atr = _csv_list(ns.take_atr, float)
    trail_atr = _csv_list(ns.trail_atr, float)
    breakeven_rr = _csv_list(ns.breakeven_rr, float)
    trail_activate_rr = _csv_list(ns.trail_activate_rr, float)
    entry_lag = _csv_list(ns.entry_lag, int)
    cooldown_bars = _csv_list(ns.cooldown_bars, int)
    min_hold_bars = _csv_list(ns.min_hold_bars, int)
    fee_bps = _csv_list(ns.fee_bps, float)
    slip_bps = _csv_list(ns.slip_bps, float)
    qty = _csv_list(ns.qty, float)

    parts = [
        ema_fast, ema_slow, adx_len, adx_on, adx_off, require_di,
        htf_tf, htf_ema_fast, htf_ema_slow, atr_len, stop_atr, take_atr,
        trail_atr, breakeven_rr, trail_activate_rr, entry_lag, cooldown_bars,
        min_hold_bars, fee_bps, slip_bps, qty,
    ]
    if any(v is None for v in parts[:5] + [stop_atr, cooldown_bars, fee_bps, slip_bps, qty]):
        raise SystemExit(
            "Missing required grid args (ema-fast/slow, adx-*, stop-atr, cooldown-bars, fee-bps, slip-bps, qty)")

    grid: List[Combo] = []
    for (f, s, alen, aon, aoff, rdi,
         htf_tf_v, htf_f, htf_s, atr, stop, take, trail,
         br, tr_act, lag, cd, mhold, fee, slip, q) in itertools.product(
        ema_fast, ema_slow, adx_len, adx_on, adx_off, require_di,
        _ensure_list(htf_tf), _ensure_list(htf_ema_fast), _ensure_list(htf_ema_slow),
        _ensure_list(atr_len), stop_atr, _ensure_list(take_atr), _ensure_list(trail_atr),
        _ensure_list(breakeven_rr), _ensure_list(trail_activate_rr), _ensure_list(entry_lag),
        cooldown_bars, _ensure_list(min_hold_bars), fee_bps, slip_bps, qty,
    ):
        grid.append(Combo(
            ema_fast=f, ema_slow=s, adx_len=alen, adx_on=aon, adx_off=aoff, require_di=rdi,
            htf_tf=htf_tf_v, htf_ema_fast=htf_f, htf_ema_slow=htf_s, atr_len=atr,
            stop_atr=stop, take_atr=take, trail_atr=trail,
            breakeven_rr=br, trail_activate_rr=tr_act, entry_lag=lag,
            cooldown_bars=cd, min_hold_bars=mhold, fee_bps=fee, slip_bps=slip, qty=q,
        ))
    return grid


def _run_paper(paper_cli: str, ohlcv: str, resample: str, combo: Combo) -> Tuple[float, int, str]:
    base = shlex.split(paper_cli)
    cmd = base + [
        "--ohlcv", ohlcv,
        "--resample", resample,
    ] + combo.as_cli()
    proc = subprocess.run(cmd, capture_output=True, text=True)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    net, trades = _parse_paper_output(proc.stdout or proc.stderr or "")
    return net, trades, out.strip()


def main(argv: Optional[List[str]] = None) -> int:
    _setup_logging()
    ns = build_arg_parser().parse_args(argv)

    # detect time col & basic info — we stream read only for diagnostics
    try:
        df_head = pd.read_csv(ns.ohlcv, nrows=5)
        time_col = None
        for c in ("timestamp", "time", "datetime", "date"):
            if c in df_head.columns:
                time_col = c
                break
        if time_col is None and df_head.index.name and np.issubdtype(df_head.index.dtype, np.datetime64):
            time_col = df_head.index.name
        logging.info("Detected time column: %r -> normalized as 'time'. Rows: (source читается в подпроцессе)",
                     time_col)
    except Exception:
        logging.info("Rows: (source читается в подпроцессе)")

    grid = _build_grid(ns)
    total = len(grid)
    rows: List[Dict[str, Any]] = []

    for i, combo in enumerate(grid, 1):
        net, trades, raw = _run_paper(ns.paper_cli, ns.ohlcv, ns.resample, combo)
        rows.append({
            **combo.__dict__,
            "net": net,
            "net_pnl": net,
            "trades": trades,
        })
        if i % ns.progress_step == 0:
            logging.info("Progress: %d combos, last net=%s (trades=%s)", i, net, trades)
            print("💓", flush=True)

    # save
    os.makedirs(os.path.dirname(ns.out) or ".", exist_ok=True)
    df = pd.DataFrame(rows)
    df.to_csv(ns.out, index=False)
    logging.info("Saved: %s (%d rows)", ns.out, len(df))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""
Rank CLI
--------
Reads a sweep CSV, filters by min trades (optionally auto), ranks by objective
(net_pnl for now), emits top list, a "robust" subset, and champion artifacts.

This intentionally keeps logic simple and transparent.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Optional, List

import numpy as np
import pandas as pd


def _setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [rank] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rank", add_help=True)
    p.add_argument("--inp", default="reports/sweep_full.csv", help="Input sweep CSV")
    p.add_argument("--objective", default="net_pnl", choices=["net_pnl"])
    p.add_argument("--top-k", type=int, default=50)
    p.add_argument("--auto-min-trades", action="store_true")
    p.add_argument("--min-trades", type=int, default=0)
    p.add_argument("--neighbor-radius", type=int, default=1, help="(kept for CLI compat; unused)")
    p.add_argument("--robust-pos-share", type=float, default=0.55, help="(compat; used as robustness bar)")
    p.add_argument("--out-top", default="reports/top_ranked.csv")
    p.add_argument("--out-robust", default="reports/top_robust.csv")
    p.add_argument("--emit-champion-json", default=None)
    p.add_argument("--emit-champion-cli", default=None)
    return p


def _auto_min_trades(df: pd.DataFrame) -> int:
    if df.empty:
        return 0
    med = int(np.nanmedian(df["trades"].fillna(0)))
    # pick a conservative threshold: at least 3, or ~half the median
    thr = max(3, med // 2)
    return thr


def main(argv: Optional[List[str]] = None) -> int:
    _setup_logging()
    ns = build_arg_parser().parse_args(argv)

    if not os.path.exists(ns.inp):
        logging.error("input not found: %s", ns.inp)
        return 2

    df = pd.read_csv(ns.inp)
    if df.empty:
        logging.warning("empty sweep input: %s", ns.inp)
        # still emit empty outputs
        pd.DataFrame().to_csv(ns.out_top, index=False)
        pd.DataFrame().to_csv(ns.out_robust, index=False)
        logging.error("no champion candidate rows")
        return 1

    df = df.copy()
    df["net_pnl"] = pd.to_numeric(df.get("net_pnl", df.get("net", 0)), errors="coerce")
    df["trades"] = pd.to_numeric(df.get("trades", 0), errors="coerce").fillna(0).astype(int)

    min_tr = ns.min_trades
    if ns.auto_min_trades:
        min_tr = max(min_tr, _auto_min_trades(df))
    logging.info("min_trades=%s", min_tr)

    df_f = df[df["trades"] >= min_tr].copy()
    if df_f.empty:
        pd.DataFrame().to_csv(ns.out_top, index=False)
        pd.DataFrame().to_csv(ns.out_robust, index=False)
        logging.error("no champion candidate rows")
        return 1

    # rank by objective desc
    df_f.sort_values([ns.objective, "trades"], ascending=[False, False], inplace=True)
    top = df_f.head(ns.top_k).copy()
    os.makedirs(os.path.dirname(ns.out_top) or ".", exist_ok=True)
    top.to_csv(ns.out_top, index=False)
    logging.info("saved: %s (%d rows)", ns.out_top, len(top))

    # simple robustness: within 90% of best net & trades >= 75% percentile
    if not top.empty:
        best = float(top.iloc[0][ns.objective])
        t75 = int(np.percentile(top["trades"], 75)) if len(top) >= 4 else int(top["trades"].max())
        robust = top[(top[ns.objective] >= 0.90 * best) & (top["trades"] >= t75)].copy()
    else:
        robust = top.copy()
    robust.to_csv(ns.out_robust, index=False)
    logging.info("saved: %s (%d rows)", ns.out_robust, len(robust))

    # champion artifacts
    if not top.empty and (ns.emit_champion_json or ns.emit_champion_cli):
        champ = top.iloc[0].to_dict()
        # build CLI that reproduces the champion
        cli_parts: List[str] = [
            f"{os.path.basename(sys.executable)} -m src.presentation.cli.paper_trade_cmd",
            "--ohlcv", "data/demo_ohlcv_1m.csv",  # you can edit ohlcv later
            "--resample", "5min",  # edit as needed
            "--ema-fast", str(int(champ.get("ema_fast"))),
            "--ema-slow", str(int(champ.get("ema_slow"))),
            "--adx-len", str(int(champ.get("adx_len"))),
            "--adx-on", str(float(champ.get("adx_on"))),
            "--adx-off", str(float(champ.get("adx_off"))),
            "--require-di", "true" if bool(champ.get("require_di")) else "false",
            "--atr-len", str(int(champ.get("atr_len", 14))),
            "--stop-atr", str(float(champ.get("stop_atr"))),
            "--cooldown-bars", str(int(champ.get("cooldown_bars"))),
            "--min-hold-bars", str(int(champ.get("min_hold_bars", 0))),
            "--fee-bps", str(float(champ.get("fee_bps"))),
            "--slip-bps", str(float(champ.get("slip_bps"))),
            "--qty", str(float(champ.get("qty"))),
        ]
        if not pd.isna(champ.get("take_atr")):
            cli_parts += ["--take-atr", str(float(champ.get("take_atr")))]
        if not pd.isna(champ.get("trail_atr")):
            cli_parts += ["--trail-atr", str(float(champ.get("trail_atr")))]
        if not pd.isna(champ.get("breakeven_rr")):
            cli_parts += ["--breakeven-rr", str(float(champ.get("breakeven_rr")))]
        if not pd.isna(champ.get("trail_activate_rr")):
            cli_parts += ["--trail-activate-rr", str(float(champ.get("trail_activate_rr")))]
        # optional HTF
        if isinstance(champ.get("htf_tf"), str) and champ.get("htf_tf"):
            cli_parts += ["--htf-tf", str(champ.get("htf_tf"))]
        if not pd.isna(champ.get("htf_ema_fast")):
            cli_parts += ["--htf-ema-fast", str(int(champ.get("htf_ema_fast")))]
        if not pd.isna(champ.get("htf_ema_slow")):
            cli_parts += ["--htf-ema-slow", str(int(champ.get("htf_ema_slow")))]

        cli_str = " ".join(cli_parts)

        if ns.emit_champion_json:
            os.makedirs(os.path.dirname(ns.emit_champion_json) or ".", exist_ok=True)
            with open(ns.emit_champion_json, "w", encoding="utf-8") as f:
                json.dump({
                    "objective": ns.objective,
                    "metrics": {"net_pnl": float(champ.get("net_pnl", 0.0)), "trades": int(champ.get("trades", 0))},
                    "params": {k: (None if pd.isna(v) else v) for k, v in champ.items() if k not in ("net", "net_pnl", "trades")},
                    "cmd": cli_str,
                }, f, indent=2, ensure_ascii=False)
            logging.info("saved champion json: %s", ns.emit_champion_json)

        if ns.emit_champion_cli:
            os.makedirs(os.path.dirname(ns.emit_champion_cli) or ".", exist_ok=True)
            with open(ns.emit_champion_cli, "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env bash\n" + cli_str + "\n")
            try:
                os.chmod(ns.emit_champion_cli, 0o755)
            except Exception:
                pass
            logging.info("saved champion cli: %s", ns.emit_champion_cli)
    else:
        logging.error("no champion candidate rows")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# src/presentation/cli/app.py
from __future__ import annotations

import argparse
import json
import logging
from typing import Any, Dict, List, Optional


def _parse_value(raw: str) -> Any:
    low = raw.lower()
    if low in ("true", "false"):
        return low == "true"
    for cast in (int, float):
        try:
            return cast(raw)
        except ValueError:
            pass
    return raw


def _parse_params(items: List[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for it in items or []:
        if "=" not in it:
            raise SystemExit(f"--param expects key=value, got '{it}'")
        k, v = it.split("=", 1)
        out[k.strip()] = _parse_value(v.strip())
    return out


def build_root_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tb", description="Trading Bot CLI")
    sub = p.add_subparsers(dest="command", required=True)

    paper = sub.add_parser("paper-trade", help="Intrabar paper trading (legacy EMA+ADX runner).")
    paper.add_argument("args", nargs=argparse.REMAINDER, help="Args forwarded to paper_trade_cmd.")

    sub.add_parser("strategies", help="List registered strategies and default parameters.")

    bt = sub.add_parser("backtest", help="Backtest a strategy on an OHLCV CSV (new engine).")
    bt.add_argument("--csv", required=True, help="CSV with time + open/high/low/close columns")
    bt.add_argument("--strategy", required=True)
    bt.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Override a strategy parameter (repeatable)",
    )
    bt.add_argument("--fee-bps", type=float, default=25.0, help="Per-side fee, bps (default 25 = 0.25%%)")
    bt.add_argument("--slippage-bps", type=float, default=5.0)
    bt.add_argument("--cash", type=float, default=1000.0)
    bt.add_argument("--json", action="store_true", help="Print metrics as JSON")
    return p


def _cmd_strategies() -> int:
    from src import strategy

    for name in strategy.names():
        spec = strategy.get(name)
        print(f"{name:12s} {dict(spec.defaults)}\n{'':12s} {spec.description}")
    return 0


def _fmt_pct(x: Optional[float]) -> str:
    return "n/a" if x is None else f"{x * 100:+.2f}%"


def _cmd_backtest(ns: argparse.Namespace) -> int:
    from src import strategy
    from src.backtest.engine import EngineConfig
    from src.backtest.io import load_ohlcv_csv

    df = load_ohlcv_csv(ns.csv)
    cfg = EngineConfig(initial_cash=ns.cash, fee_bps=ns.fee_bps, slippage_bps=ns.slippage_bps)
    r = strategy.backtest(ns.strategy, df, _parse_params(ns.param), cfg)
    m = r.metrics
    if ns.json:
        print(json.dumps(m, indent=2, default=str))
        return 0
    print(f"{ns.strategy} on {ns.csv}: {m['bars']} bars {df.index[0]} → {df.index[-1]}")
    print(f"  bot           {_fmt_pct(m['total_return'])}   max DD {_fmt_pct(m['max_drawdown'])}")
    print(
        f"  buy & hold    {_fmt_pct(m['buy_and_hold_return'])}   max DD {_fmt_pct(m['buy_and_hold_max_drawdown'])}"
    )
    verdict = "beats" if m["excess_return"] > 0 else "LOSES to"
    print(f"  excess        {_fmt_pct(m['excess_return'])}   → bot {verdict} buy & hold")
    wr = m["win_rate"]
    print(
        f"  trades {m['n_trades']}, win rate {'n/a' if wr is None else f'{wr:.0%}'}, "
        f"exposure {m['exposure']:.0%}, fees paid {m['fees_paid']:.2f}"
    )
    if m["n_trades"] < 50:
        print(f"  ⚠ only {m['n_trades']} closed trades — not enough to conclude anything")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [cli] %(message)s")
    parser = build_root_parser()
    ns = parser.parse_args(argv)

    if ns.command == "paper-trade":
        from src.presentation.cli.paper_trade_cmd import main as paper_trade_main

        fwd = ns.args or []
        if len(fwd) and fwd[0] == "--":
            fwd = fwd[1:]
        return paper_trade_main(fwd)
    if ns.command == "strategies":
        return _cmd_strategies()
    if ns.command == "backtest":
        return _cmd_backtest(ns)

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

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

    cmp_ = sub.add_parser("compare", help="Run every strategy (defaults) on a CSV and rank vs buy & hold.")
    cmp_.add_argument("--csv", required=True)
    cmp_.add_argument("--fee-bps", type=float, default=25.0)
    cmp_.add_argument("--slippage-bps", type=float, default=5.0)

    wf = sub.add_parser("walkforward", help="Walk-forward: optimise on train, evaluate out-of-sample.")
    wf.add_argument("--csv", required=True)
    wf.add_argument("--strategy", required=True)
    wf.add_argument("--train-days", type=int, default=730)
    wf.add_argument("--test-days", type=int, default=182)
    wf.add_argument("--objective", default="total_return", help="Metric maximised on train")
    wf.add_argument("--min-trades", type=int, default=4, help="Min closed trades on train to accept params")
    wf.add_argument("--fee-bps", type=float, default=25.0)
    wf.add_argument("--slippage-bps", type=float, default=5.0)

    pp = sub.add_parser("paper", help="Daily paper trading run (replays from config start with the engine).")
    pp.add_argument("--config", default="config/paper.toml")
    pp.add_argument("--state-dir", default="paper_state", help="Where runs.csv / trades.csv / latest.md go")
    pp.add_argument("--telegram", action="store_true", help="Send report if TELEGRAM_TOKEN/CHAT_ID are set")
    pp.add_argument(
        "--summary-file", default=None, help="Append markdown report here (e.g. $GITHUB_STEP_SUMMARY)"
    )

    fx = sub.add_parser("fetch", help="Download closed candles via ccxt into data/ohlcv/ (incremental).")
    fx.add_argument("--exchange", default="bitvavo")
    fx.add_argument("--symbol", action="append", required=True, help="e.g. DOGE/EUR (repeatable)")
    fx.add_argument("--timeframe", default="5m")
    fx.add_argument("--days", type=int, default=365, help="History depth from today")
    fx.add_argument("--root", default="data/ohlcv")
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


def _cmd_compare(ns: argparse.Namespace) -> int:
    from src import strategy
    from src.backtest.engine import EngineConfig
    from src.backtest.io import load_ohlcv_csv

    df = load_ohlcv_csv(ns.csv)
    cfg = EngineConfig(fee_bps=ns.fee_bps, slippage_bps=ns.slippage_bps)
    rows = []
    for name in strategy.names():
        m = strategy.backtest(name, df, cfg=cfg).metrics
        rows.append((name, m))
    rows.sort(key=lambda r: r[1]["excess_return"], reverse=True)
    bh = rows[0][1]
    print(f"{ns.csv}: {len(df)} bars {df.index[0]} → {df.index[-1]}, fee {ns.fee_bps:g} bps")
    print(
        f"buy & hold: {_fmt_pct(bh['buy_and_hold_return'])}  max DD {_fmt_pct(bh['buy_and_hold_max_drawdown'])}\n"
    )
    print(
        f"{'strategy':12s} {'bot':>9s} {'vs hold':>9s} {'max DD':>9s} {'trades':>7s} {'win':>5s} {'fees':>8s}"
    )
    for name, m in rows:
        wr = "n/a" if m["win_rate"] is None else f"{m['win_rate']:.0%}"
        flag = "" if m["n_trades"] >= 50 else "  (<50 trades)"
        print(
            f"{name:12s} {_fmt_pct(m['total_return']):>9s} {_fmt_pct(m['excess_return']):>9s} "
            f"{_fmt_pct(m['max_drawdown']):>9s} {m['n_trades']:>7d} {wr:>5s} {m['fees_paid']:>8.2f}{flag}"
        )
    return 0


def _cmd_walkforward(ns: argparse.Namespace) -> int:
    import pandas as pd

    from src.backtest.engine import EngineConfig
    from src.backtest.io import load_ohlcv_csv
    from src.backtest.walk_forward import WFConfig, walk_forward

    df = load_ohlcv_csv(ns.csv)
    cfg = WFConfig(
        train=pd.Timedelta(days=ns.train_days),
        test=pd.Timedelta(days=ns.test_days),
        objective=ns.objective,
        min_trades=ns.min_trades,
        engine=EngineConfig(fee_bps=ns.fee_bps, slippage_bps=ns.slippage_bps),
    )
    r = walk_forward(df, ns.strategy, cfg)
    print(f"{ns.strategy} walk-forward on {ns.csv}: train {ns.train_days}d → test {ns.test_days}d")
    print(f"{'test period':25s} {'bot':>8s} {'hold':>8s} {'trades':>6s}  params")
    for _, f in r.folds.iterrows():
        period = f"{f.test_start.date()} → {f.test_end.date()}"
        params = "CASH (no params passed train filter)" if f.params is None else f.params
        print(
            f"{period:25s} {_fmt_pct(f.test_return):>8s} {_fmt_pct(f.test_hold):>8s} "
            f"{f.test_trades:>6d}  {params}"
        )
    m = r.metrics
    print(
        f"\nOUT-OF-SAMPLE {m['oos_start'].date()} → {m['oos_end'].date()}: bot {_fmt_pct(m['oos_return'])}, "
        f"hold {_fmt_pct(m['oos_hold_return'])}, cash +0.00%, max DD {_fmt_pct(m['oos_max_drawdown'])}"
    )
    print(
        f"folds positive {m['folds_positive']}/{m['folds']}, beating hold {m['folds_beating_hold']}/{m['folds']}, "
        f"in cash {m['folds_in_cash']}, OOS trades {m['oos_trades']}"
    )
    return 0


def _cmd_paper(ns: argparse.Namespace) -> int:
    from src.data.ccxt_ohlcv import make_exchange
    from src.live.paper import PaperConfig, render_text, run_paper, write_state

    cfg = PaperConfig.load(ns.config)
    rep = run_paper(cfg, make_exchange(cfg.exchange))
    text = render_text(rep)
    print(text)
    write_state(rep, ns.state_dir)
    if ns.summary_file:
        with open(ns.summary_file, "a", encoding="utf-8") as f:
            f.write("```\n" + text + "\n```\n")
    if ns.telegram:
        _send_telegram(text)
    return 0


def _send_telegram(text: str) -> None:
    from src.presentation.utils.telegram_notify import client_from_env, get_chat_id_from_env

    client, chat = client_from_env(), get_chat_id_from_env()
    if not client or not chat:
        print("[telegram] TELEGRAM_TOKEN / TELEGRAM_CHAT_ID not set — skipped")
        return
    res = client.send_message(chat, text)
    if not res.get("ok"):
        # отчёт уже сохранён; падение Telegram не должно ронять запуск, но должно быть видно
        print(f"[telegram] send failed: {res}")


def _cmd_fetch(ns: argparse.Namespace) -> int:
    from pathlib import Path

    import pandas as pd

    from src.data.ccxt_ohlcv import make_exchange, update_cache

    ex = make_exchange(ns.exchange)
    since = pd.Timestamp.now(tz="UTC").floor("D") - pd.Timedelta(days=ns.days)
    rc = 0
    for sym in ns.symbol:
        try:
            r = update_cache(ex, sym, ns.timeframe, since, root=Path(ns.root))
        except Exception as e:  # одна пара не должна валить остальные, но ошибка видна
            print(f"[fetch] {sym}: FAILED — {type(e).__name__}: {e}")
            rc = 1
            continue
        print(
            f"[fetch] {sym} {ns.timeframe}: {r.rows} bars ({r.new_rows} new) {r.first} → {r.last}, "
            f"missing {r.missing_bars} → {r.path}"
        )
    return rc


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
    if ns.command == "compare":
        return _cmd_compare(ns)
    if ns.command == "walkforward":
        return _cmd_walkforward(ns)
    if ns.command == "paper":
        return _cmd_paper(ns)
    if ns.command == "fetch":
        return _cmd_fetch(ns)

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

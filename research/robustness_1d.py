"""
Проверка устойчивости дневных трендовых стратегий (donchian, ema_cross).
Запуск:  python -m research.robustness_1d data/ohlcv/bitvavo
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

from src import strategy
from src.backtest.engine import EngineConfig, run_backtest
from src.backtest.io import load_ohlcv_csv
from src.backtest.performance import max_drawdown
from src.backtest.walk_forward import WFConfig, walk_forward

PAIRS = ["BTC-EUR", "ETH-EUR", "DOGE-EUR"]
GRIDS = {
    "donchian": {"entry_len": [10, 15, 20, 30, 40, 55, 70, 90], "exit_len": [5, 10, 15, 20, 30, 40]},
    "ema_cross": {"fast": [5, 8, 10, 12, 15, 20, 30], "slow": [20, 26, 34, 50, 75, 100, 150]},
}
DEFAULTS = {"donchian": {"entry_len": 20, "exit_len": 10}, "ema_cross": {"fast": 12, "slow": 26}}


def pct(x):
    return f"{x * 100:+.0f}%"


def section(t):
    print(f"\n{'=' * 100}\n{t}\n{'=' * 100}")


def plateau(data):
    section("1. Плато параметров: вся история, комиссия 0.25%. Доля сетки, обогнавшая hold; медиана; разброс")
    for name, grid in GRIDS.items():
        combos = strategy.registry.grid_combos(name, grid)
        for pair, d in data.items():
            rows = []
            for p in combos:
                try:
                    m = strategy.backtest(name, d, p).metrics
                except ValueError:
                    continue
                rows.append((m["total_return"], m["buy_and_hold_return"], m["max_drawdown"]))
            r = np.array(rows)
            beat = (r[:, 0] > r[:, 1]).mean()
            pos = (r[:, 0] > 0).mean()
            q = np.percentile(r[:, 0], [10, 50, 90])
            print(
                f"{name:10s} {pair:9s} combos {len(r):3d} | beat hold {beat:4.0%} | >0 {pos:4.0%} | "
                f"return p10/p50/p90 {pct(q[0])}/{pct(q[1])}/{pct(q[2])} | hold {pct(r[0, 1])} | "
                f"median DD {pct(np.median(r[:, 2]))} vs hold {pct(max_drawdown(d['close']))}"
            )


def wf_variants(data):
    section("2. Walk-forward при разных длинах train/test (OOS бот / hold, фолды обогнали hold)")
    variants = [(365, 91), (365, 182), (730, 91), (730, 182), (1095, 182), (1095, 365)]
    for name in GRIDS:
        for pair, d in data.items():
            cells = []
            for tr, te in variants:
                try:
                    m = walk_forward(
                        d, name, WFConfig(pd.Timedelta(days=tr), pd.Timedelta(days=te), min_trades=3)
                    ).metrics
                    cells.append(
                        f"{tr}/{te}: {pct(m['oos_return'])}/{pct(m['oos_hold_return'])} "
                        f"{m['folds_beating_hold']}/{m['folds']}"
                    )
                except ValueError:
                    cells.append(f"{tr}/{te}: n/a")
            print(f"{name:10s} {pair:9s} " + " | ".join(cells))


def fees(data):
    section("3. Чувствительность к комиссии: параметры по умолчанию, вся история")
    for name in GRIDS:
        for pair, d in data.items():
            cells = []
            for fee in (0, 25, 40, 60, 100):
                m = strategy.backtest(name, d, DEFAULTS[name], EngineConfig(fee_bps=fee)).metrics
                cells.append(f"{fee}bps {pct(m['total_return'])}")
            hold = strategy.backtest(name, d, DEFAULTS[name]).metrics["buy_and_hold_return"]
            print(f"{name:10s} {pair:9s} hold {pct(hold):>7s} | " + " | ".join(cells))


def yearly(data):
    section("4. По годам: бот (параметры по умолчанию) vs hold")
    for name in GRIDS:
        for pair, d in data.items():
            r = strategy.backtest(name, d, DEFAULTS[name])
            bot = r.equity.resample("YE").last().pct_change()
            bot.iloc[0] = r.equity.resample("YE").last().iloc[0] / r.equity.iloc[0] - 1
            hold = r.benchmark.resample("YE").last().pct_change()
            hold.iloc[0] = r.benchmark.resample("YE").last().iloc[0] / r.benchmark.iloc[0] - 1
            cells = [f"{y.year}: {pct(b)}/{pct(h)}" for y, b, h in zip(bot.index, bot, hold)]
            print(f"{name:10s} {pair:9s} " + " | ".join(cells))


def portfolio(data):
    section("5. Портфель BTC+ETH 50/50 (две независимые половины, без ребалансировки), вся общая история")
    start = max(data["BTC-EUR"].index[0], data["ETH-EUR"].index[0])
    for name in GRIDS:
        eq, bh = 0, 0
        for pair in ("BTC-EUR", "ETH-EUR"):
            d = data[pair][data[pair].index >= start]
            r = strategy.backtest(name, d, DEFAULTS[name], EngineConfig(initial_cash=500))
            eq = eq + r.equity
            bh = bh + r.benchmark
        print(
            f"{name:10s} bot {pct(eq.iloc[-1] / 1000 - 1)} maxDD {pct(max_drawdown(eq))} | "
            f"hold {pct(bh.iloc[-1] / 1000 - 1)} maxDD {pct(max_drawdown(bh))}"
        )


def random_entries(data, n_sims=300, seed=0):
    section("6. Случайные входы с той же экспозицией: где реальная стратегия в распределении случайных")
    rng = np.random.default_rng(seed)
    for name in GRIDS:
        for pair, d in data.items():
            real = strategy.backtest(name, d, DEFAULTS[name])
            tr = real.trades
            idx = d.index
            durs = [idx.get_loc(t.exit_time) - idx.get_loc(t.entry_time) for t in tr.itertuples()]
            n = len(d)
            sims = []
            for _ in range(n_sims):
                tgt = np.zeros(n, dtype=int)
                for L in durs:
                    s = rng.integers(1, max(2, n - L - 1))
                    tgt[s - 1 : s - 1 + L] = 1
                m = run_backtest(d, pd.Series(tgt, index=idx), EngineConfig()).metrics
                sims.append(m["total_return"])
            sims = np.array(sims)
            pctile = (sims < real.metrics["total_return"]).mean()
            print(
                f"{name:10s} {pair:9s} real {pct(real.metrics['total_return']):>7s} | random median "
                f"{pct(np.median(sims)):>6s} p95 {pct(np.percentile(sims, 95)):>7s} | real beats {pctile:.0%} of random"
            )


def main(root: str) -> None:
    data = {p: load_ohlcv_csv(Path(root) / f"{p}_1d.csv") for p in PAIRS}
    for p, d in data.items():
        print(f"{p}: {d.index[0].date()} → {d.index[-1].date()} ({len(d)} days)")
    plateau(data)
    wf_variants(data)
    fees(data)
    yearly(data)
    portfolio(data)
    random_entries(data)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/ohlcv/bitvavo")

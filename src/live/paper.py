# src/live/paper.py
"""
Paper trading на дневках.

Каждый запуск пересчитывает портфель с даты старта тем же движком, что и бэктест
(src/backtest/engine.py), поэтому paper не может «разъехаться» с бэктестом, а
пропущенный запуск ничего не ломает — следующий всё догонит.

Данные: закрытые дневные свечи + текущая (формирующаяся) свеча. Её open — это
цена исполнения сигнала вчерашнего закрытия, т. е. «сделка сегодня по open».
Сигнал на самой свежей свече движок никогда не исполняет (нет следующего open),
поэтому незакрытая свеча на решения не влияет.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pandas as pd

from src import strategy
from src.backtest.engine import EngineConfig, run_backtest
from src.backtest.performance import max_drawdown
from src.data.ccxt_ohlcv import _to_frame, fetch_ohlcv_range


@dataclass(frozen=True)
class PaperConfig:
    start: pd.Timestamp  # первый бар, чей сигнал исполняется
    pairs: List[str]
    exchange: str = "bitvavo"
    timeframe: str = "1d"
    strategy: str = "ema_cross"
    params: Dict[str, Any] = field(default_factory=dict)
    initial_cash: float = 20.0  # на весь портфель, делится поровну между парами
    fee_bps: float = 25.0
    slippage_bps: float = 5.0
    warmup_days: int = 365

    @classmethod
    def load(cls, path: str | Path) -> "PaperConfig":
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        raw["start"] = pd.Timestamp(raw["start"], tz="UTC")
        cfg = cls(**raw)
        strategy.get(cfg.strategy).params(cfg.params)  # ранняя проверка имени и параметров
        if not cfg.pairs:
            raise ValueError("pairs must not be empty")
        return cfg


@dataclass
class PairReport:
    pair: str
    last_closed: pd.Timestamp
    last_close: float
    position: int  # после сегодняшнего open
    action: str  # BUY / SELL / HOLD / CASH
    action_price: Optional[float]
    equity: float
    hold_equity: float
    trades: pd.DataFrame
    signal_now: int  # сигнал на последней закрытой свече → исполнится на следующем open


@dataclass
class PaperReport:
    run_at: pd.Timestamp
    cfg: PaperConfig
    pairs: List[PairReport]

    @property
    def equity(self) -> float:
        return sum(p.equity for p in self.pairs)

    @property
    def hold_equity(self) -> float:
        return sum(p.hold_equity for p in self.pairs)


def load_bars(exchange, pair: str, timeframe: str, since: pd.Timestamp, now_ms: int) -> pd.DataFrame:
    """Закрытые свечи с `since` + текущая формирующаяся (если биржа её отдаёт)."""
    closed = fetch_ohlcv_range(exchange, pair, timeframe, int(since.value // 10**6), now_ms=lambda: now_ms)
    live = exchange.fetch_ohlcv(pair, timeframe, limit=2) or []
    live = [r for r in live if len(closed) == 0 or r[0] > closed.index[-1].value // 10**6]
    if live:
        cur = _to_frame([live[-1]])
        # OHLC формирующейся свечи может быть неконсистентным на долю секунды — чиним край
        cur["high"] = cur[["open", "high", "close"]].max(axis=1)
        cur["low"] = cur[["open", "low", "close"]].min(axis=1)
        closed = pd.concat([closed, cur])
    return closed


def run_pair(bars: pd.DataFrame, pair: str, cfg: PaperConfig, cash: float, has_live_bar: bool) -> PairReport:
    sig = strategy.signals(cfg.strategy, bars, cfg.params)
    target = sig.where(bars.index >= cfg.start, 0)
    ecfg = strategy.registry.engine_config_for(
        cfg.strategy,
        cfg.params,
        EngineConfig(initial_cash=cash, fee_bps=cfg.fee_bps, slippage_bps=cfg.slippage_bps),
    )
    r = run_backtest(bars, target, ecfg)

    last_closed_i = len(bars) - 2 if has_live_bar else len(bars) - 1
    today = bars.index[-1]
    trades = r.trades[r.trades["entry_time"] >= cfg.start] if len(r.trades) else r.trades
    position = int(len(trades) > 0 and (trades["reason"] == "open").any())

    action, price = ("HOLD" if position else "CASH"), None
    if has_live_bar and len(trades):
        entered = trades[trades["entry_time"] == today]
        exited = trades[(trades["exit_time"] == today) & (trades["reason"] != "open")]
        if len(entered):
            action, price = "BUY", float(entered["entry_price"].iloc[0])
        elif len(exited):
            action, price = "SELL", float(exited["exit_price"].iloc[0])

    # buy & hold с даты старта: покупка по open первого бара после start
    after = bars[bars.index > cfg.start]
    hold = cash
    if len(after):
        fee, slip = cfg.fee_bps / 1e4, cfg.slippage_bps / 1e4
        units = cash * (1 - fee) / (after["open"].iloc[0] * (1 + slip))
        hold = units * bars["close"].iloc[-1]

    return PairReport(
        pair=pair,
        last_closed=bars.index[last_closed_i],
        last_close=float(bars["close"].iloc[last_closed_i]),
        position=position,
        action=action,
        action_price=price,
        equity=float(r.equity.iloc[-1]),
        hold_equity=float(hold),
        trades=trades,
        signal_now=int(sig.iloc[last_closed_i]),
    )


def run_paper(cfg: PaperConfig, exchange, now: Optional[Callable[[], pd.Timestamp]] = None) -> PaperReport:
    now_ts = (now or (lambda: pd.Timestamp.now(tz="UTC")))()
    now_ms = int(now_ts.value // 10**6)
    since = cfg.start - pd.Timedelta(days=cfg.warmup_days)
    cash = cfg.initial_cash / len(cfg.pairs)
    reports = []
    for pair in cfg.pairs:
        bars = load_bars(exchange, pair, cfg.timeframe, since, now_ms)
        if len(bars) < 3:
            raise RuntimeError(f"{pair}: not enough data ({len(bars)} bars)")
        tf_ms = int(exchange.parse_timeframe(cfg.timeframe) * 1000)
        has_live = bars.index[-1].value // 10**6 + tf_ms > now_ms
        reports.append(run_pair(bars, pair, cfg, cash, has_live))
    return PaperReport(run_at=now_ts, cfg=cfg, pairs=reports)


# ---------------------------------------------------------------- отчёты


def _pct(x: float) -> str:
    return f"{x * 100:+.2f}%"


ACTION_RU = {"BUY": "🟢 КУПИТЬ", "SELL": "🔴 ПРОДАТЬ", "HOLD": "⏸ держим", "CASH": "💶 в кэше"}


def render_text(rep: PaperReport) -> str:
    c = rep.cfg
    lines = [
        f"📊 Paper {c.strategy} {c.params or ''} · {rep.run_at:%Y-%m-%d %H:%M} UTC",
        f"Старт {c.start.date()}, капитал {c.initial_cash:.2f} €",
        "",
    ]
    for p in rep.pairs:
        price = f" по {p.action_price:,.2f}" if p.action_price else ""
        nxt = "в рынке" if p.signal_now else "вне рынка"
        lines.append(f"{p.pair}: {ACTION_RU[p.action]}{price}")
        lines.append(
            f"   close {p.last_closed:%Y-%m-%d} = {p.last_close:,.2f}; сигнал на завтра: {nxt}; "
            f"бот {p.equity:.2f} € / hold {p.hold_equity:.2f} €"
        )
    eq, bh, c0 = rep.equity, rep.hold_equity, c.initial_cash
    lines += [
        "",
        f"Портфель: бот {eq:.2f} € ({_pct(eq / c0 - 1)}) · hold {bh:.2f} € ({_pct(bh / c0 - 1)}) · кэш {c0:.2f} €",
    ]
    return "\n".join(lines)


def runs_log_row(rep: PaperReport) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "run_at": rep.run_at.isoformat(),
        "equity": round(rep.equity, 6),
        "hold_equity": round(rep.hold_equity, 6),
    }
    for p in rep.pairs:
        k = p.pair.replace("/", "_")
        row[f"{k}_action"] = p.action
        row[f"{k}_position"] = p.position
        row[f"{k}_last_closed"] = p.last_closed.date().isoformat()
    return row


def write_state(rep: PaperReport, state_dir: str | Path) -> Path:
    """Пишет журнал запусков (append), сделки и последний отчёт в state_dir."""
    d = Path(state_dir)
    d.mkdir(parents=True, exist_ok=True)
    runs = d / "runs.csv"
    row = pd.DataFrame([runs_log_row(rep)])
    if runs.exists():
        row = pd.concat([pd.read_csv(runs), row], ignore_index=True)
    row.to_csv(runs, index=False)

    trades = []
    for p in rep.pairs:
        if len(p.trades):
            trades.append(p.trades.assign(pair=p.pair))
    tdf = pd.concat(trades) if trades else pd.DataFrame(columns=["pair"])
    tdf.to_csv(d / "trades.csv", index=False)
    (d / "latest.md").write_text(render_text(rep) + "\n", encoding="utf-8")
    return d


def max_dd_from_runs(state_dir: str | Path) -> Optional[float]:
    runs = Path(state_dir) / "runs.csv"
    if not runs.exists():
        return None
    eq = pd.read_csv(runs)["equity"]
    return max_drawdown(eq) if len(eq) > 1 else 0.0


def already_reported(state_dir: str | Path, rep: PaperReport) -> bool:
    """Был ли уже запуск по тем же закрытым свечам (для повторных попыток расписания)."""
    runs = Path(state_dir) / "runs.csv"
    if not runs.exists():
        return False
    df = pd.read_csv(runs, dtype=str)
    mask = pd.Series(True, index=df.index)
    for p in rep.pairs:
        col = f"{p.pair.replace('/', '_')}_last_closed"
        if col not in df.columns:
            return False
        mask &= df[col] == p.last_closed.date().isoformat()
    return bool(mask.any())

"""Paper trading: исполнение «сегодня по open», маска старта, идемпотентность, отчёты — без сети."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.live.paper import PaperConfig, render_text, run_paper, write_state

DAY = 86_400_000
T0 = 1_735_689_600_000  # 2025-01-01T00:00Z


class FakeDaily:
    id = "fake"
    timeframes = {"1d": "1d"}

    def __init__(self, closes, forming_open=None):
        self.rows = []
        prev = closes[0]
        for i, c in enumerate(closes):
            o = prev
            self.rows.append([T0 + i * DAY, o, max(o, c) * 1.001, min(o, c) * 0.999, c, 1.0])
            prev = c
        if forming_open is not None:  # текущая свеча: открылась, но не закрылась
            ts = T0 + len(closes) * DAY
            self.rows.append([ts, forming_open, forming_open, forming_open, forming_open, 0.1])

    @staticmethod
    def parse_timeframe(tf):
        return 86_400

    def fetch_ohlcv(self, symbol, timeframe, since=None, limit=None):
        if since is None:
            return [list(r) for r in self.rows[-limit:]]
        end = since + (limit or 1000) * DAY
        return [list(r) for r in self.rows if since <= r[0] < end]

    def now(self, hours_into_day=1):
        last = self.rows[-1][0]
        return pd.Timestamp(last + hours_into_day * 3_600_000, unit="ms", tz="UTC")


def cfg(**kw):
    base = dict(
        start=pd.Timestamp("2025-03-01", tz="UTC"),
        pairs=["X/EUR"],
        strategy="ema_cross",
        params={"fast": 3, "slow": 8},
        initial_cash=20.0,
        fee_bps=0.0,
        slippage_bps=0.0,
        warmup_days=60,
    )
    base.update(kw)
    return PaperConfig(**base)


def days_since_t0(ts):
    return int((pd.Timestamp(ts, tz="UTC") - pd.Timestamp(T0, unit="ms", tz="UTC")) / pd.Timedelta(days=1))


def test_buy_today_at_open_when_cross_on_last_close():
    # долго падаем, затем на последней закрытой свече резкий рост → кросс вверх
    n_start = days_since_t0("2025-03-01")
    closes = list(np.linspace(200, 100, n_start + 20)) + [190]
    ex = FakeDaily(closes, forming_open=191.0)
    rep = run_paper(cfg(), ex, now=lambda: ex.now())
    p = rep.pairs[0]
    assert p.signal_now == 1
    assert (p.action, p.action_price, p.position) == ("BUY", 191.0, 1)


def test_without_forming_candle_signal_is_pending_not_executed():
    n_start = days_since_t0("2025-03-01")
    closes = list(np.linspace(200, 100, n_start + 20)) + [190]
    ex = FakeDaily(closes)
    rep = run_paper(cfg(), ex, now=lambda: ex.now(hours_into_day=25))
    p = rep.pairs[0]
    assert p.signal_now == 1 and p.position == 0 and p.action == "CASH"


def test_signals_before_start_are_ignored_but_trend_at_start_is_entered():
    # рост всё время: стратегия в рынке задолго до старта
    n = days_since_t0("2025-03-01") + 10
    ex = FakeDaily(list(np.linspace(100, 300, n)), forming_open=301.0)
    rep = run_paper(cfg(), ex, now=lambda: ex.now())
    t = rep.pairs[0].trades
    assert len(t) == 1
    assert t["entry_time"].iloc[0] == pd.Timestamp("2025-03-02", tz="UTC")  # open после бара старта


def test_capital_split_and_hold_benchmark():
    n = days_since_t0("2025-03-01") + 10
    ex = FakeDaily(list(np.linspace(100, 300, n)), forming_open=301.0)
    rep = run_paper(cfg(pairs=["A/EUR", "B/EUR"]), ex, now=lambda: ex.now())
    assert len(rep.pairs) == 2
    for p in rep.pairs:
        assert p.equity == pytest.approx(p.hold_equity)  # always-in без издержек = hold
    assert rep.equity == pytest.approx(rep.hold_equity)
    assert rep.pairs[0].hold_equity > 10.0


def test_idempotent_runs_and_state_files(tmp_path):
    n_start = days_since_t0("2025-03-01")
    closes = list(np.linspace(200, 100, n_start + 20)) + [190]
    ex = FakeDaily(closes, forming_open=191.0)
    r1 = run_paper(cfg(), ex, now=lambda: ex.now())
    r2 = run_paper(cfg(), ex, now=lambda: ex.now())
    assert r1.equity == r2.equity
    write_state(r1, tmp_path)
    write_state(r2, tmp_path)
    runs = pd.read_csv(tmp_path / "runs.csv")
    assert len(runs) == 2 and (runs["X_EUR_action"] == "BUY").all()
    assert len(pd.read_csv(tmp_path / "trades.csv")) == 1
    assert "КУПИТЬ" in (tmp_path / "latest.md").read_text(encoding="utf-8")


def test_render_text_mentions_portfolio_and_pairs():
    n = days_since_t0("2025-03-01") + 10
    ex = FakeDaily(list(np.linspace(300, 100, n)), forming_open=99.0)
    txt = render_text(run_paper(cfg(), ex, now=lambda: ex.now()))
    assert "X/EUR" in txt and "Портфель" in txt and "в кэше" in txt


def test_config_load_and_validation(tmp_path):
    p = tmp_path / "paper.toml"
    p.write_text(
        'start = "2026-12-06"\npairs = ["BTC/EUR"]\nstrategy = "ema_cross"\n[params]\nfast = 12\nslow = 26\n',
        encoding="utf-8",
    )
    c = PaperConfig.load(p)
    assert c.start == pd.Timestamp("2026-12-06", tz="UTC") and c.params == {"fast": 12, "slow": 26}
    p.write_text('start = "2026-12-06"\npairs = ["BTC/EUR"]\n[params]\nfsat = 1\n', encoding="utf-8")
    with pytest.raises(KeyError):
        PaperConfig.load(p)


def test_repo_config_is_valid():
    c = PaperConfig.load("config/paper.toml")
    assert c.pairs == ["BTC/EUR", "ETH/EUR"] and c.strategy == "ema_cross"


def test_already_reported_detects_same_closed_candles(tmp_path):
    from src.live.paper import already_reported

    n_start = days_since_t0("2025-03-01")
    ex = FakeDaily(list(np.linspace(200, 100, n_start + 20)) + [190], forming_open=191.0)
    rep = run_paper(cfg(), ex, now=lambda: ex.now())
    assert not already_reported(tmp_path, rep)
    write_state(rep, tmp_path)
    assert already_reported(tmp_path, rep)

    # следующий день: новая закрытая свеча → уже не «сделано»
    ex2 = FakeDaily(list(np.linspace(200, 100, n_start + 20)) + [190, 191], forming_open=192.0)
    rep2 = run_paper(cfg(), ex2, now=lambda: ex2.now())
    assert not already_reported(tmp_path, rep2)

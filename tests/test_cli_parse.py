"""
Smoke-тест CLI: парсер строится и разбирает текущие команды.
Не делает сетевых вызовов и не запускает торговлю.
"""

from __future__ import annotations

import pytest

from src.presentation.cli import app


def test_cli_parser_builds_and_parses():
    parser = app.build_root_parser()
    ns = parser.parse_args(["backtest", "--csv", "x.csv", "--strategy", "ema_cross", "--param", "fast=8"])
    assert (ns.command, ns.strategy, ns.param) == ("backtest", "ema_cross", ["fast=8"])
    assert parser.parse_args(["paper"]).command == "paper"


def test_cli_requires_command():
    with pytest.raises(SystemExit) as e:
        app.build_root_parser().parse_args([])
    assert e.value.code == 2


def test_cli_compare_on_cached_csv(tmp_path, capsys):
    import numpy as np
    import pandas as pd

    n = 600
    rng = np.random.default_rng(3)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.005, n)))
    o = np.r_[c[0], c[:-1]]
    df = pd.DataFrame(
        {
            "time": pd.date_range("2025-01-01", periods=n, freq="5min", tz="UTC").strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            ),
            "open": o,
            "high": np.maximum(o, c) * 1.001,
            "low": np.minimum(o, c) * 0.999,
            "close": c,
            "volume": 1.0,
        }
    )
    path = tmp_path / "X-EUR_5m.csv"
    df.to_csv(path, index=False)
    assert app.main(["compare", "--csv", str(path)]) == 0
    out = capsys.readouterr().out
    assert "buy & hold" in out and "ema_adx_atr" in out


def test_cli_walkforward_runs(tmp_path, capsys):
    import numpy as np
    import pandas as pd

    n = 700
    rng = np.random.default_rng(11)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    o = np.r_[c[0], c[:-1]]
    pd.DataFrame(
        {
            "time": pd.date_range("2023-01-01", periods=n, freq="D", tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
            "open": o,
            "high": np.maximum(o, c) * 1.01,
            "low": np.minimum(o, c) * 0.99,
            "close": c,
        }
    ).to_csv(tmp_path / "d.csv", index=False)
    rc = app.main(
        ["walkforward", "--csv", str(tmp_path / "d.csv"), "--strategy", "ema_cross", "--train-days", "365"]
    )
    assert rc == 0
    assert "OUT-OF-SAMPLE" in capsys.readouterr().out


def test_cli_paper_parses_defaults():
    ns = app.build_root_parser().parse_args(["paper", "--telegram"])
    assert (ns.config, ns.state_dir, ns.telegram) == ("config/paper.toml", "paper_state", True)


def test_send_telegram_skips_without_credentials(monkeypatch, capsys):
    for k in (
        "TELEGRAM_TOKEN",
        "TELEGRAM_BOT_TOKEN",
        "TB_TELEGRAM_TOKEN",
        "TELEGRAM_CHAT_ID",
        "TB_TELEGRAM_CHAT_ID",
    ):
        monkeypatch.delenv(k, raising=False)
    app._send_telegram("hello")
    assert "skipped" in capsys.readouterr().out

"""
Smoke-тест CLI: парсер строится и разбирает текущие команды.
Не делает сетевых вызовов и не запускает торговлю.
"""
from __future__ import annotations

import pytest

from src.presentation.cli import app


def test_cli_parser_builds_and_parses():
    parser = app.build_root_parser()
    ns = parser.parse_args(["paper-trade", "--", "--pair", "DOGE_EUR"])
    assert ns.command == "paper-trade"
    assert ns.args[-2:] == ["--pair", "DOGE_EUR"]


def test_cli_requires_command():
    with pytest.raises(SystemExit) as e:
        app.build_root_parser().parse_args([])
    assert e.value.code == 2

from src.presentation.cli import app


def test_cli_importable():
    assert callable(app.main)

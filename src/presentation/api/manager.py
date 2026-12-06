from __future__ import annotations

import json
import logging
import math
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple


LOG = logging.getLogger(__name__)


class ChampionManager:
    """Utilities for reading champion artifacts and running the champion CLI.

    This module is intentionally self-contained, so `app.py` can just:

        from .manager import manager
        ...
        @app.get("/api/champion")
        def api_champion():
            return JSONResponse(manager.latest_champion())

        @app.post("/api/run")
        def api_run():
            rc = manager.run_champion()
            return JSONResponse({"rc": rc})
    """

    # Filenames we expect under the project tree
    REL_CHAMPION_JSON = Path("reports/champion.json")
    REL_CHAMPION_CLI = Path("reports/champion_cli.sh")
    REL_CHAMPION_CLI_SAN = Path("reports/champion_cli.sanitized.sh")
    REL_OHLCV_DEMO = Path("data/demo_ohlcv_1m.csv")

    def __init__(self) -> None:
        # Make logs pretty if the app didn't configure logging
        if not logging.getLogger().handlers:
            logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    # ------------------------------
    # Paths
    # ------------------------------
    def _find_upwards(self, rel: Path) -> Optional[Path]:
        """Search upwards from this file for a given *relative* path (file or dir)."""
        here = Path(__file__).resolve()
        for parent in [here.parent, *here.parents]:
            cand = parent / rel
            if cand.exists():
                return cand
        return None

    @property
    def champion_json_path(self) -> Optional[Path]:
        return self._find_upwards(self.REL_CHAMPION_JSON)

    @property
    def champion_cli_path(self) -> Optional[Path]:
        return self._find_upwards(self.REL_CHAMPION_CLI)

    @property
    def champion_cli_sanitized_path(self) -> Optional[Path]:
        # Same folder as original CLI
        cli = self.champion_cli_path
        if not cli:
            return None
        return cli.parent / self.REL_CHAMPION_CLI_SAN.name

    @property
    def default_ohlcv_path(self) -> Optional[Path]:
        return self._find_upwards(self.REL_OHLCV_DEMO)

    # ------------------------------
    # JSON helpers
    # ------------------------------
    def _json_safe(self, obj):
        """Recursively convert NaN/Inf to None for JSON compliance."""
        if isinstance(obj, dict):
            return {k: self._json_safe(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._json_safe(v) for v in obj]
        if isinstance(obj, float):
            if not math.isfinite(obj):
                return None
        return obj

    # ------------------------------
    # Champion.json
    # ------------------------------
    def latest_champion(self) -> Dict:
        path = self.champion_json_path
        if not path or not path.exists():
            return {"error": "champion.json not found", "path": str(self.REL_CHAMPION_JSON)}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            return {"error": f"failed to load champion.json: {e}", "path": str(path)}
        return self._json_safe(data)

    # ------------------------------
    # champion_cli.sh → extract runnable paper_trade_cmd
    # ------------------------------
    def _sanitize_script(self) -> Optional[Path]:
        src = self.champion_cli_path
        if not src or not src.exists():
            LOG.info("[sanitize] champion script NOT FOUND: %s", self.REL_CHAMPION_CLI)
            return None
        txt = src.read_text(encoding="utf-8")
        # Keep only the first line containing paper_trade_cmd invocation; strip pipes/redirects/appendages
        # Remove comments and control operators after the command (|, &&, ;, >, <)
        # Also drop any bogus "--error ..." tail that some generators append.
        lines = [ln for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        core = "\n".join(lines)
        # Cut everything after first pipe/ampersand/semicolon/redirection
        core = re.sub(r"[|;&><].*$", "", core, flags=re.MULTILINE)
        # Drop a trailing " --error ..." segment if present
        core = re.sub(r"\s--error\b.*$", "", core, flags=re.MULTILINE)
        dst = self.champion_cli_sanitized_path
        assert dst is not None
        dst.write_text(core.strip() + "\n", encoding="utf-8")
        LOG.info("[sanitize] champion script sanitized -> %s", dst.name)
        return dst

    def _extract_paper_cli(self, script_text: str) -> Optional[Tuple[str, List[str]]]:
        """Return (python_exec, argv) where argv begins with ['-m','src.presentation.cli.paper_trade_cmd', ...]."""
        try:
            tokens = shlex.split(script_text, posix=True)
        except ValueError:
            return None

        # Find the segment "-m src.presentation.cli.paper_trade_cmd"
        i = 0
        py_exec = None
        start = None
        while i < len(tokens):
            tok = tokens[i]
            if tok.endswith("python") or tok.endswith("python3") or tok.endswith("python3.13"):
                py_exec = tok
            if tok == "-m" and i + 1 < len(tokens) and tokens[i + 1] == "src.presentation.cli.paper_trade_cmd":
                start = i
                break
            i += 1
        if start is None:
            return None
        if py_exec is None:
            # Last resort: current interpreter
            py_exec = Path(os.sys.executable).as_posix()

        argv = tokens[start:]
        return py_exec, argv

    def _clean_argv(self, argv: List[str]) -> List[str]:
        """Remove emit flags, unknown tails, and any options with NaN/None values."""
        # Known paired options which we must drop if value is nan/none
        paired_opts = {
            "--ohlcv",
            "--time-col",
            "--resample",
            "--ema-fast",
            "--ema-slow",
            "--adx-len",
            "--adx-on",
            "--adx-off",
            "--require-di",
            "--htf-tf",
            "--htf-ema-fast",
            "--htf-ema-slow",
            "--atr-len",
            "--stop-atr",
            "--take-atr",
            "--trail-atr",
            "--breakeven-rr",
            "--trail-activate-rr",
            "--entry-lag",
            "--cooldown-bars",
            "--min-hold-bars",
            "--fill-mode",
            "--fee-bps",
            "--slip-bps",
            "--qty",
        }
        skip_pair_value = False
        cleaned: List[str] = []
        i = 0
        while i < len(argv):
            tok = argv[i]
            if tok in ("--emit-format", "--emit-plain", "--quiet", "--sweep-args", "--rank-args"):
                # Skip flag and its value (if any)
                i += 1
                if i < len(argv) and not argv[i].startswith("--"):
                    i += 1
                i += 0
                i += 0
                i += 0
                i += 0
                i += 0
                continue
            if tok == "--error":
                # Drop everything after --error
                break
            if tok in paired_opts:
                # paired option; copy only if the following value is not nan/none
                if i + 1 < len(argv):
                    val = argv[i + 1]
                    if val.lower() in {"nan", "none", "null", ""}:
                        i += 2
                        continue
                    # keep
                    cleaned.extend([tok, val])
                    i += 2
                    continue
                else:
                    # dangling flag without value; skip
                    i += 1
                    continue
            # Keep other tokens as-is (-m, module name, etc.)
            cleaned.append(tok)
            i += 1
        return cleaned

    def _ensure_defaults(self, argv: List[str]) -> List[str]:
        # Ensure --ohlcv
        if "--ohlcv" not in argv:
            ohlcv = self.default_ohlcv_path
            if ohlcv and ohlcv.exists():
                argv += ["--ohlcv", ohlcv.as_posix()]
        # Ensure --time-col
        if "--time-col" not in argv:
            argv += ["--time-col", "timestamp"]
        LOG.info("[run] ensured defaults: %s", " ".join(argv[-4:]))
        return argv

    # ------------------------------
    # Runner
    # ------------------------------
    def run_champion(self) -> int:
        """Sanitize champion shell, extract paper_trade_cmd, ensure defaults, and run it.

        Returns the subprocess return code.
        """
        san = self._sanitize_script()
        if not san or not san.exists():
            LOG.info("[run] champion_cli.sh not found — nothing to run")
            return 2
        text = san.read_text(encoding="utf-8")
        extracted = self._extract_paper_cli(text)
        if not extracted:
            LOG.info("[run] could not find paper_trade_cmd in champion script")
            return 2
        py_exec, argv = extracted
        argv = self._clean_argv(argv)
        argv = self._ensure_defaults(argv)

        # For logs, show a pretty one-liner
        pretty_cmd = " ".join([py_exec, *argv])
        LOG.info("[run] extracted CLI: %s", pretty_cmd)

        LOG.info("[run] starting: %s", pretty_cmd)
        proc = subprocess.run([py_exec, *argv], capture_output=True, text=True)

        # Stream outputs into our logs to make /api/logs useful
        if proc.stdout:
            for line in proc.stdout.strip().splitlines():
                LOG.info("%s", line)
        if proc.stderr:
            for line in proc.stderr.strip().splitlines():
                LOG.warning("%s", line)

        LOG.info("[run] finished with rc=%s", proc.returncode)
        return proc.returncode


# Module-level singleton, so app.py can just import `manager`.
manager = ChampionManager()

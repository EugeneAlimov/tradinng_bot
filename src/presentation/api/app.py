# src/presentation/api/app.py
from __future__ import annotations

import asyncio
import json
import os
import shlex
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import BackgroundTasks, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse

APP_TITLE = "tradinng-bot API"
BASE_DIR = Path(__file__).resolve().parents[3]  # <repo root>
REPORTS_DIR = BASE_DIR / "reports"
DATA_DIR = BASE_DIR / "data"

REPORTS_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

# ===== Логи: кольцевой буфер + файл + SSE-подписчики =====
_LOGS: deque[str] = deque(maxlen=int(os.getenv("TB_LOG_RING", "5000")))
_SUBSCRIBERS: set[asyncio.Queue[str]] = set()
_API_LOGFILE = os.getenv("TB_API_LOGFILE", str(REPORTS_DIR / "api_server.log"))

def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")

def _write_file_line(path: str | Path, line: str) -> None:
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass  # не падаем из-за файловых ошибок

def log_line(msg: str) -> None:
    msg = msg.rstrip("\n")
    if not msg:
        return
    line = f"{_now()} [INFO] {msg}"
    _LOGS.append(line)
    _write_file_line(_API_LOGFILE, line)
    # push всем слушателям SSE
    for q in list(_SUBSCRIBERS):
        try:
            q.put_nowait(line)
        except Exception:
            pass
    # дублируем в stdout uvicorn
    print(line, flush=True)

# ===== FastAPI =====
app = FastAPI(title=APP_TITLE, version="1.0.1")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def _startup() -> None:
    log_line("Application startup complete.")

# ===== Утилиты =====

def _safe_json(obj: Any) -> Any:
    """NaN/Inf -> None (валидный JSON)."""
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _safe_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_safe_json(x) for x in obj]
    return obj

def _python_exe() -> str:
    return sys.executable

def _paper_trade_cmd_module() -> List[str]:
    return [_python_exe(), "-m", "src.presentation.cli.paper_trade_cmd"]

def _default_ohlcv_args() -> List[str]:
    csv = str(DATA_DIR / "demo_ohlcv_1m.csv")
    return ["--ohlcv", csv, "--time-col", "timestamp"]

def _compose_from_champion(ch: Dict[str, Any]) -> List[str]:
    def add(name: str, key: str, cast=int):
        v = ch.get(key)
        if v is None:
            return
        if isinstance(v, float) and int(v) == v:
            v = int(v)
        return args.extend([name, str(cast(v))])

    args: List[str] = []
    if ch.get("resample"):
        args += ["--resample", str(ch["resample"])]
    add("--ema-fast", "ema_fast")
    add("--ema-slow", "ema_slow")
    add("--adx-len", "adx_len")
    add("--adx-on", "adx_on", cast=float)
    add("--adx-off", "adx_off", cast=float)

    if ch.get("require_di") is not None:
        args += ["--require-di", str(ch["require_di"]).lower()]
    if ch.get("htf_tf"):
        args += ["--htf-tf", str(ch["htf_tf"])]

    add("--atr-len", "atr_len")
    add("--stop-atr", "stop_atr", cast=float)
    add("--take-atr", "take_atr", cast=float)
    add("--trail-atr", "trail_atr", cast=float)
    add("--breakeven-rr", "breakeven_rr", cast=float)
    add("--trail-activate-rr", "trail_activate_rr", cast=float)
    add("--entry-lag", "entry_lag", cast=int)
    add("--cooldown-bars", "cooldown_bars", cast=int)
    add("--min-hold-bars", "min_hold_bars", cast=int)
    add("--fee-bps", "fee_bps", cast=float)
    add("--slip-bps", "slip_bps", cast=float)
    add("--qty", "qty", cast=float)
    return args

async def _spawn_and_stream(cmd: List[str]) -> int:
    quoted = " ".join(shlex.quote(c) for c in cmd)
    log_line(f"[run] starting: {quoted}")
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(BASE_DIR),
    )

    async def pump(stream: asyncio.StreamReader):
        while True:
            line = await stream.readline()
            if not line:
                break
            log_line(line.decode("utf-8", "replace").rstrip())

    await asyncio.wait({asyncio.create_task(pump(proc.stdout)), asyncio.create_task(pump(proc.stderr))})
    rc = await proc.wait()
    log_line(f"[run] finished with rc={rc}")
    return rc

# ===== /api/logs (JSON/PLAIN) =====

@app.get("/api/logs")
def api_logs(
    since: Optional[int] = Query(None, ge=0),
    limit: Optional[int] = Query(None, ge=1),
    reset: bool = Query(False),
    format: Optional[str] = Query(None, pattern="^(plain|json)$"),
    legacy: bool = Query(False),
):
    if reset:
        _LOGS.clear()
        if format == "plain":
            return PlainTextResponse("", headers={"Cache-Control": "no-store"})
        if legacy:
            return JSONResponse({"tail": "", "cursor": 0}, headers={"Cache-Control": "no-store"})
        return JSONResponse({"lines": [], "text": "", "count": 0, "cursor": 0}, headers={"Cache-Control": "no-store"})

    all_lines = list(_LOGS)
    total = len(all_lines)
    start = 0 if since is None else max(0, min(since, total))
    lines = all_lines[start:]
    if limit:
        lines = lines[-limit:]
    text = "\n".join(lines)
    cursor = total

    if format == "plain":
        return PlainTextResponse(text, headers={"Cache-Control": "no-store"})
    if legacy:
        return JSONResponse({"tail": text, "cursor": cursor}, headers={"Cache-Control": "no-store"})
    return JSONResponse({"lines": lines, "text": text, "count": total, "cursor": cursor}, headers={"Cache-Control": "no-store"})

@app.get("/api/logs/plain")
def api_logs_plain(since: Optional[int] = Query(None, ge=0), reset: bool = Query(False)):
    return api_logs(since=since, reset=reset, limit=None, format="plain", legacy=False)

# ===== /api/logs/stream (SSE) =====

@app.get("/api/logs/stream")
async def api_logs_stream(request: Request):
    """SSE-поток. Логируем коннект/дисконнект, чтобы видеть, что фронт действительно подключается."""
    client = f"{request.client.host}:{request.client.port}" if request.client else "unknown"
    log_line(f"[sse] subscriber connect {client}")

    async def events():
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=1000)
        _SUBSCRIBERS.add(q)
        try:
            # ист. хвост при подключении
            for line in list(_LOGS)[-200:]:
                yield f"data: {line}\n\n"
                await asyncio.sleep(0)
            # лайв
            while True:
                line = await q.get()
                yield f"data: {line}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            _SUBSCRIBERS.discard(q)
            log_line(f"[sse] subscriber disconnect {client}")

    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(events(), media_type="text/event-stream", headers=headers)

# ===== /api/champion =====

def _champion_path() -> Path:
    return REPORTS_DIR / "champion.json"

@app.get("/api/champion")
def api_champion():
    default = {
        "resample": "5min",
        "ema_fast": 12,
        "ema_slow": 21,
        "adx_len": 14,
        "adx_on": 28,
        "adx_off": 18,
        "require_di": True,
        "htf_tf": "15min",
        "htf_ema_fast": None,
        "htf_ema_slow": None,
        "fill_mode": None,
        "entry_lag": None,
        "fee_bps": 10,
        "slip_bps": 2,
        "qty": 1,
        "stop_atr": 2,
        "take_atr": 1,
        "trail_atr": 1,
        "atr_len": None,
        "priority": None,
        "cooldown_bars": 0,
        "min_hold_bars": 0,
        "breakeven_rr": 0.5,
        "trail_activate_rr": 1.5,
        "trades": None,
        "win_rate": None,
        "net_pnl": None,
        "avg_pnl": None,
        "error": None,
    }
    p = _champion_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return JSONResponse(_safe_json(data))
        except Exception as e:
            default["error"] = f"read champion error: {e!r}"
    return JSONResponse(_safe_json(default))

# ===== /api/run =====

@app.post("/api/run")
async def api_run(body: Optional[Dict[str, Any]] = None, background: BackgroundTasks = None):
    body = body or {}
    sweep_args: Optional[str] = body.get("sweep_args")
    rank_args: Optional[str] = body.get("rank_args")
    wf_splits: Optional[int] = body.get("wf_splits")
    wf_min_trades: Optional[int] = body.get("wf_min_trades")

    # Режим 1 — runner (sweep + rank)
    if sweep_args:
        cmd = _paper_trade_cmd_module() + ["--sweep-args", sweep_args]
        if rank_args:
            cmd += ["--rank-args", rank_args]
        if wf_splits is not None:
            cmd += ["--wf-splits", str(wf_splits)]
        if wf_min_trades is not None:
            cmd += ["--wf-min-trades", str(wf_min_trades)]

        pretty = f"/api/run -> runner-mode: {_python_exe()} -m src.presentation.cli.paper_trade_cmd --sweep-args {shlex.quote(sweep_args)}"
        if rank_args:
            pretty += f" --rank-args {shlex.quote(rank_args)}"
        if wf_splits is not None:
            pretty += f" --wf-splits {wf_splits}"
        if wf_min_trades is not None:
            pretty += f" --wf-min-trades {wf_min_trades}"
        log_line(pretty)

        asyncio.create_task(_spawn_and_stream(cmd))
        return JSONResponse({"status": "started", "mode": "runner"})

    # Режим 2 — одиночный paper-trade из champion.json
    try:
        data = json.loads(_champion_path().read_text(encoding="utf-8"))
    except Exception:
        # если файла нет — возьмём дефолт
        data = JSONResponse(_safe_json({})).body
        if isinstance(data, (bytes, bytearray)):
            data = json.loads(data.decode("utf-8"))
    data = _safe_json(data)

    args = _compose_from_champion(data)
    if "--ohlcv" not in args:
        args += _default_ohlcv_args()

    cmd = _paper_trade_cmd_module() + args
    log_line("[sanitize] champion script sanitized -> champion_cli.sanitized.sh")
    log_line("[run] extracted CLI: " + " ".join(shlex.quote(c) for c in cmd))
    asyncio.create_task(_spawn_and_stream(cmd))
    return JSONResponse({"status": "started", "mode": "single"})

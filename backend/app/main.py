"""Car or Air app entry point. Only wires routers together.

Do not add routes here: engine routes go in api/cases.py (owner A), AI routes in
api/ai.py (owner B). That keeps the two of you out of each other's files.
"""
from __future__ import annotations

import asyncio
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import ai, cases
from .core import forecaster, history


def _warm_up() -> None:
    """Load the forecaster and the weather archive once, so the first request is not slow."""
    try:
        forecaster.model_name()
        history.archive()
    except Exception:
        pass  # the app still works; each part loads on first use and has its own fallback


@asynccontextmanager
async def lifespan(_: FastAPI):
    if os.environ.get("K_SERVICE"):
        # On Cloud Run the CPU is only fully available during start-up and while a request
        # is being served, so a background thread could still be loading when the first
        # click arrives. Load before the container reports ready instead (about 10 s).
        await asyncio.to_thread(_warm_up)
    else:
        threading.Thread(target=_warm_up, daemon=True).start()
    yield


app = FastAPI(title="Car or Air", version="0.2.0", lifespan=lifespan)
app.include_router(cases.router)
app.include_router(ai.router)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Says what was wrong with a request without echoing the input back. The default
    handler repeats the input, and input that is not valid Unicode (half of a surrogate
    pair) cannot be written into a response, which turned a bad request into a 500."""
    detail = [{"loc": [str(part) for part in e.get("loc", ())], "msg": str(e.get("msg", "")),
               "type": str(e.get("type", ""))} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})


@app.get("/api/health")
def health():
    return {"ok": True, "disclaimer": cases.DISCLAIMER, "forecaster": forecaster.model_name()}


STATIC = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if STATIC.exists():
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="frontend")

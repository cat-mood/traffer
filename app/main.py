import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import settings
from .spline_speed import apply_spline_speeds

_BINDINGS_DIR = str(Path(__file__).resolve().parent.parent / "build" / "valhalla" / "src" / "bindings" / "python")

_actor = None


def _get_actor():
    if _BINDINGS_DIR not in sys.path:
        sys.path.insert(0, _BINDINGS_DIR)
    from valhalla import Actor

    return Actor(settings.valhalla_config)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _actor
    _actor = _get_actor()
    yield
    _actor = None


app = FastAPI(title="Traffer", lifespan=lifespan)


@app.post("/trace_attributes")
async def trace_attributes(request: Request) -> Any:
    body = await request.json()
    try:
        result = _actor.trace_attributes(body)
        return apply_spline_speeds(body, result)
    except RuntimeError as exc:
        msg = str(exc)
        status = 400 if any(
            hint in msg for hint in ("No suitable edges", "No shape", "Insufficiently")
        ) else 500
        return JSONResponse(status_code=status, content={"error": msg})

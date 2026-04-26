import os
import sys
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import settings
from .spline_speed import apply_spline_speeds
from .storage import TrackEdgeStorage

_BINDINGS_DIR = os.environ.get(
    "VALHALLA_BINDINGS_DIR",
    str(Path(__file__).resolve().parent.parent / "build" / "valhalla" / "src" / "bindings" / "python"),
)

_actor = None
_storage: TrackEdgeStorage | None = None
_startup_error: str | None = None
_LOG = logging.getLogger(__name__)


def _get_actor():
    if _BINDINGS_DIR not in sys.path:
        sys.path.insert(0, _BINDINGS_DIR)
    from valhalla import Actor

    return Actor(settings.valhalla_config)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _actor, _storage, _startup_error
    try:
        _actor = _get_actor()
        _startup_error = None
    except Exception as exc:
        _actor = None
        _startup_error = f"Valhalla actor init failed: {exc}"
        _LOG.exception(_startup_error)
    _storage = TrackEdgeStorage.from_settings(settings)
    yield
    _actor = None
    _storage = None
    _startup_error = None


app = FastAPI(title="Traffer", lifespan=lifespan)


def _to_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


@app.post("/trace_attributes")
async def trace_attributes(request: Request) -> Any:
    body = await request.json()
    try:
        if _actor is None:
            return JSONResponse(
                status_code=503,
                content={"error": _startup_error or "Valhalla actor is unavailable"},
            )
        result = _actor.trace_attributes(body)
        return apply_spline_speeds(body, result)
    except RuntimeError as exc:
        msg = str(exc)
        status = 400 if any(
            hint in msg for hint in ("No suitable edges", "No shape", "Insufficiently")
        ) else 500
        return JSONResponse(status_code=status, content={"error": msg})


@app.post("/upload_track")
async def upload_track(request: Request) -> Any:
    body = await request.json()
    try:
        if _actor is None:
            return JSONResponse(
                status_code=503,
                content={"error": _startup_error or "Valhalla actor is unavailable"},
            )
        if _storage is None:
            raise RuntimeError("Storage is not initialized")
        result = _actor.trace_attributes(body)
        enriched = apply_spline_speeds(body, result)
        inserted_rows, skipped_rows = _storage.upsert_trace_attributes(enriched)
        return {
            "status": "ok",
            "inserted_rows": inserted_rows,
            "skipped_rows": skipped_rows,
        }
    except RuntimeError as exc:
        msg = str(exc)
        status = 400 if any(
            hint in msg for hint in ("No suitable edges", "No shape", "Insufficiently")
        ) else 500
        return JSONResponse(status_code=status, content={"error": msg})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@app.post("/average_speed")
async def average_speed(request: Request) -> Any:
    try:
        if _storage is None:
            raise RuntimeError("Storage is not initialized")

        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "Request body must be a JSON object"})

        lat = _to_float(body.get("lat"))
        lon = _to_float(body.get("lon"))
        radius_m = _to_float(body.get("radius"))
        if lat is None or lon is None or radius_m is None:
            return JSONResponse(
                status_code=400,
                content={"error": "lat, lon and radius must be numeric"},
            )
        if not (-90 <= lat <= 90):
            return JSONResponse(status_code=400, content={"error": "lat must be in [-90, 90]"})
        if not (-180 <= lon <= 180):
            return JSONResponse(status_code=400, content={"error": "lon must be in [-180, 180]"})
        if radius_m <= 0:
            return JSONResponse(status_code=400, content={"error": "radius must be > 0"})

        stats = _storage.get_area_speed_stats(lat=lat, lon=lon, radius_m=radius_m)
        debug_enabled = request.query_params.get("debug", "").lower() == "true"
        if not debug_enabled:
            return {"traffic_score_10": stats.get("traffic_score_10")}
        return {
            "center": {"lat": lat, "lon": lon},
            "radius_m": radius_m,
            **stats,
        }
    except RuntimeError as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import settings
from .kafka import create_track_producer
from .spline_speed import apply_spline_speeds
from .storage import TrackEdgeStorage
from .track_processing import create_valhalla_actor

_actor = None
_storage: TrackEdgeStorage | None = None
_producer = None
_actor_startup_error: str | None = None
_producer_startup_error: str | None = None
_LOG = logging.getLogger(__name__)


def _get_or_create_actor():
    global _actor, _actor_startup_error
    if _actor is not None:
        return _actor

    try:
        _actor = create_valhalla_actor(settings.valhalla_config, settings.valhalla_bindings_dir)
        _actor_startup_error = None
    except Exception as exc:
        _actor = None
        _actor_startup_error = f"Valhalla actor init failed: {exc}"
        _LOG.exception(_actor_startup_error)
    return _actor


async def _start_producer():
    last_error: Exception | None = None
    for attempt in range(1, settings.kafka_connect_retries + 1):
        producer = create_track_producer(settings)
        try:
            await producer.start()
            return producer, None
        except Exception as exc:
            last_error = exc
            _LOG.warning(
                "Kafka producer start failed (%s/%s): %s",
                attempt,
                settings.kafka_connect_retries,
                exc,
            )
            try:
                await producer.stop()
            except Exception:
                _LOG.debug("Kafka producer cleanup after failed start also failed", exc_info=True)
            await asyncio.sleep(settings.kafka_connect_retry_delay_seconds)
    return None, f"Kafka producer init failed: {last_error}"


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _actor, _storage, _producer, _actor_startup_error, _producer_startup_error
    _storage = TrackEdgeStorage.from_settings(settings)
    _producer, _producer_startup_error = await _start_producer()
    yield
    if _producer is not None:
        await _producer.stop()
    _actor = None
    _storage = None
    _producer = None
    _actor_startup_error = None
    _producer_startup_error = None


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
        actor = _get_or_create_actor()
        if actor is None:
            return JSONResponse(
                status_code=503,
                content={"error": _actor_startup_error or "Valhalla actor is unavailable"},
            )
        result = actor.trace_attributes(body)
        return apply_spline_speeds(body, result)
    except RuntimeError as exc:
        msg = str(exc)
        status = 400 if any(
            hint in msg for hint in ("No suitable edges", "No shape", "Insufficiently")
        ) else 500
        return JSONResponse(status_code=status, content={"error": msg})


@app.post("/upload_track")
async def upload_track(request: Request) -> Any:
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "Request body must be a JSON object"})
        if _producer is None:
            return JSONResponse(
                status_code=503,
                content={"error": _producer_startup_error or "Kafka producer is unavailable"},
            )
        await _producer.send_and_wait(settings.kafka_tracks_topic, body)
        return {
            "status": "queued",
            "topic": settings.kafka_tracks_topic,
        }
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "Request body must be valid JSON"})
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

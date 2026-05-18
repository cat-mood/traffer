import sys
from typing import Any

from .spline_speed import apply_spline_speeds
from .storage import TrackEdgeStorage


def create_valhalla_actor(valhalla_config: str, bindings_dir: str) -> Any:
    if bindings_dir not in sys.path:
        sys.path.insert(0, bindings_dir)
    from valhalla import Actor

    return Actor(valhalla_config)


def process_track(actor: Any, storage: TrackEdgeStorage, request_body: Any) -> dict[str, int | str]:
    result = actor.trace_attributes(request_body)
    enriched = apply_spline_speeds(request_body, result)
    inserted_rows, skipped_rows = storage.upsert_trace_attributes(enriched)
    return {
        "status": "ok",
        "inserted_rows": inserted_rows,
        "skipped_rows": skipped_rows,
    }

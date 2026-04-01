import logging
import math
import statistics
from typing import Any

from scipy.interpolate import CubicSpline

_KMH_PER_MPS = 3.6
_LOG = logging.getLogger(__name__)


def _drop_speed_fields(edges: list[dict[str, Any]]) -> None:
    for edge in edges:
        if isinstance(edge, dict):
            edge.pop("speed", None)


def _extract_shape_points(request_body: Any) -> tuple[list[float], list[float], list[float]] | tuple[None, None, None]:
    shape = request_body.get("shape") if isinstance(request_body, dict) else None
    if not isinstance(shape, list):
        return None, None, None

    lats: list[float] = []
    lons: list[float] = []
    times: list[float] = []
    for point in shape:
        if not isinstance(point, dict):
            return None, None, None
        lat = point.get("lat")
        lon = point.get("lon")
        ts = point.get("time")
        if lat is None or lon is None or ts is None:
            return None, None, None
        lats.append(float(lat))
        lons.append(float(lon))
        times.append(float(ts))

    return lats, lons, times


def _is_strictly_increasing(values: list[float]) -> bool:
    return all(curr > prev for prev, curr in zip(values, values[1:]))


def _project_to_local_meters(lats: list[float], lons: list[float]) -> tuple[list[float], list[float]]:
    lat0_rad = math.radians(lats[0])
    lon0 = lons[0]
    lat0 = lats[0]
    meters_per_deg_lat = 111_320.0
    meters_per_deg_lon = 111_320.0 * math.cos(lat0_rad)

    xs = [(lon - lon0) * meters_per_deg_lon for lon in lons]
    ys = [(lat - lat0) * meters_per_deg_lat for lat in lats]
    return xs, ys


def _fill_edge_speeds(known_speeds: dict[int, float], edge_count: int) -> list[float]:
    if edge_count <= 0:
        return []

    if not known_speeds:
        return []

    filled: list[float | None] = [None] * edge_count
    known_items = sorted((idx, value) for idx, value in known_speeds.items() if 0 <= idx < edge_count)
    if not known_items:
        return []

    for idx, value in known_items:
        filled[idx] = value

    if len(known_items) == 1:
        only_speed = known_items[0][1]
        return [only_speed] * edge_count

    # Fill prefix and suffix with nearest known spline speed.
    first_idx, first_speed = known_items[0]
    for i in range(0, first_idx):
        filled[i] = first_speed

    last_idx, last_speed = known_items[-1]
    for i in range(last_idx + 1, edge_count):
        filled[i] = last_speed

    # Fill gaps between known indices with linear interpolation.
    for (left_idx, left_speed), (right_idx, right_speed) in zip(known_items, known_items[1:]):
        if right_idx - left_idx <= 1:
            continue
        span = right_idx - left_idx
        for i in range(left_idx + 1, right_idx):
            ratio = (i - left_idx) / span
            filled[i] = left_speed + (right_speed - left_speed) * ratio

    # mypy-friendly cast: all values are guaranteed to be set here.
    return [float(value if value is not None else 0.0) for value in filled]


def apply_spline_speeds(request_body: Any, response_body: Any) -> Any:
    if not isinstance(response_body, dict):
        return response_body

    edges = response_body.get("edges")
    matched_points = response_body.get("matched_points")
    if not isinstance(edges, list):
        return response_body

    lats, lons, times = _extract_shape_points(request_body)
    if lats is None or lons is None or times is None:
        _LOG.warning("Skipping spline speed calculation: shape timestamps are missing or invalid")
        _drop_speed_fields(edges)
        return response_body

    if len(times) < 2:
        _LOG.warning("Skipping spline speed calculation: too few points for spline")
        _drop_speed_fields(edges)
        return response_body

    if not _is_strictly_increasing(times):
        _LOG.warning("Skipping spline speed calculation: timestamps are not strictly increasing")
        _drop_speed_fields(edges)
        return response_body

    if not isinstance(matched_points, list):
        _LOG.warning("Skipping spline speed calculation: matched_points are missing in response")
        _drop_speed_fields(edges)
        return response_body

    xs, ys = _project_to_local_meters(lats, lons)
    try:
        spline_x = CubicSpline(times, xs)
        spline_y = CubicSpline(times, ys)
    except Exception as exc:
        _LOG.warning("Skipping spline speed calculation: cannot build spline (%s)", exc)
        _drop_speed_fields(edges)
        return response_body

    speeds_by_edge: dict[int, list[float]] = {}
    for idx, match in enumerate(matched_points):
        if idx >= len(times) or not isinstance(match, dict):
            continue
        edge_index = match.get("edge_index")
        if edge_index is None:
            continue
        try:
            edge_idx = int(edge_index)
        except (TypeError, ValueError):
            continue

        t = times[idx]
        dx_dt = float(spline_x(t, 1))
        dy_dt = float(spline_y(t, 1))
        speed_kmh = max(0.0, math.hypot(dx_dt, dy_dt) * _KMH_PER_MPS)
        speeds_by_edge.setdefault(edge_idx, []).append(speed_kmh)

    _drop_speed_fields(edges)
    if not speeds_by_edge:
        _LOG.warning("Skipping spline speed calculation: no matched points with edge indices")
        return response_body

    known_edge_speeds = {
        edge_idx: float(statistics.median(speed_values))
        for edge_idx, speed_values in speeds_by_edge.items()
        if speed_values
    }
    edge_speeds = _fill_edge_speeds(known_edge_speeds, len(edges))
    if not edge_speeds:
        _LOG.warning("Skipping spline speed calculation: cannot map spline speeds to edges")
        return response_body

    for edge_idx, speed in enumerate(edge_speeds):
        edge = edges[edge_idx]
        if isinstance(edge, dict):
            edge["speed"] = round(speed, 2)

    return response_body

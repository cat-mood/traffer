#!/usr/bin/env python3
import argparse
import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Any

_ROOT_DIR = Path(__file__).resolve().parent.parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from app.config import settings

_BINDINGS_DIR = str(_ROOT_DIR / "build" / "valhalla" / "src" / "bindings" / "python")
_EARTH_RADIUS_M = 6_371_000.0


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simulate non-uniform car movement on roads within a city GeoJSON boundary."
    )
    parser.add_argument("--geojson", required=True, help="Path to city boundary GeoJSON file")
    parser.add_argument("--output", help="Path for output JSON. If omitted, prints to stdout")
    parser.add_argument("--seed", type=int, help="Random seed for reproducible simulation")
    parser.add_argument(
        "--step-meters",
        type=float,
        default=30.0,
        help="Max distance between generated points along the route in meters (default: 30)",
    )
    parser.add_argument(
        "--target-duration-seconds",
        type=float,
        help="Optional total duration. If set, timeline is scaled to this value.",
    )
    parser.add_argument(
        "--start-time",
        type=float,
        default=float(time.time()),
        help="Start timestamp (unix seconds, default: now)",
    )
    return parser.parse_args()


def _get_actor() -> Any:
    if _BINDINGS_DIR not in sys.path:
        sys.path.insert(0, _BINDINGS_DIR)
    from valhalla import Actor

    return Actor(settings.valhalla_config)


def _load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _extract_polygons(geojson_obj: Any) -> list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]]:
    polygons: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]] = []

    def parse_polygon(coords: Any) -> None:
        if not isinstance(coords, list) or not coords:
            return
        rings: list[list[tuple[float, float]]] = []
        for ring in coords:
            if not isinstance(ring, list) or len(ring) < 4:
                continue
            parsed_ring: list[tuple[float, float]] = []
            for pt in ring:
                if not isinstance(pt, list) or len(pt) < 2:
                    parsed_ring = []
                    break
                lon = float(pt[0])
                lat = float(pt[1])
                parsed_ring.append((lat, lon))
            if parsed_ring:
                rings.append(parsed_ring)
        if rings:
            polygons.append((rings[0], rings[1:]))

    def parse_geometry(geom: Any) -> None:
        if not isinstance(geom, dict):
            return
        geom_type = geom.get("type")
        coords = geom.get("coordinates")
        if geom_type == "Polygon":
            parse_polygon(coords)
        elif geom_type == "MultiPolygon" and isinstance(coords, list):
            for poly in coords:
                parse_polygon(poly)

    obj_type = geojson_obj.get("type") if isinstance(geojson_obj, dict) else None
    if obj_type == "FeatureCollection":
        features = geojson_obj.get("features")
        if isinstance(features, list):
            for feature in features:
                if isinstance(feature, dict):
                    parse_geometry(feature.get("geometry"))
    elif obj_type == "Feature":
        if isinstance(geojson_obj, dict):
            parse_geometry(geojson_obj.get("geometry"))
    else:
        parse_geometry(geojson_obj)

    return polygons


def _point_in_ring(lat: float, lon: float, ring: list[tuple[float, float]]) -> bool:
    inside = False
    for i in range(len(ring)):
        lat1, lon1 = ring[i]
        lat2, lon2 = ring[(i + 1) % len(ring)]
        intersects = ((lon1 > lon) != (lon2 > lon)) and (
            lat < (lat2 - lat1) * (lon - lon1) / ((lon2 - lon1) or 1e-12) + lat1
        )
        if intersects:
            inside = not inside
    return inside


def _point_in_polygon(
    lat: float,
    lon: float,
    polygon: tuple[list[tuple[float, float]], list[list[tuple[float, float]]]],
) -> bool:
    outer, holes = polygon
    if not _point_in_ring(lat, lon, outer):
        return False
    return not any(_point_in_ring(lat, lon, hole) for hole in holes)


def _point_in_any_polygon(
    lat: float,
    lon: float,
    polygons: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]],
) -> bool:
    return any(_point_in_polygon(lat, lon, polygon) for polygon in polygons)


def _polygon_bbox(
    polygon: tuple[list[tuple[float, float]], list[list[tuple[float, float]]]],
) -> tuple[float, float, float, float]:
    outer, _holes = polygon
    lats = [pt[0] for pt in outer]
    lons = [pt[1] for pt in outer]
    return min(lats), max(lats), min(lons), max(lons)


def _sample_point_in_polygon(
    polygon: tuple[list[tuple[float, float]], list[list[tuple[float, float]]]],
    rng: random.Random,
    max_attempts: int = 4000,
) -> tuple[float, float]:
    lat_min, lat_max, lon_min, lon_max = _polygon_bbox(polygon)
    for _ in range(max_attempts):
        lat = rng.uniform(lat_min, lat_max)
        lon = rng.uniform(lon_min, lon_max)
        if _point_in_polygon(lat, lon, polygon):
            return lat, lon
    raise RuntimeError("Cannot sample a point inside boundary polygon")


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    return 2.0 * _EARTH_RADIUS_M * math.asin(math.sqrt(a))


def _decode_polyline6(encoded: str) -> list[tuple[float, float]]:
    coords: list[tuple[float, float]] = []
    index = 0
    lat = 0
    lon = 0
    precision = 1e6
    length = len(encoded)

    while index < length:
        shift = 0
        result = 0
        while True:
            b = ord(encoded[index]) - 63
            index += 1
            result |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        d_lat = ~(result >> 1) if (result & 1) else (result >> 1)
        lat += d_lat

        shift = 0
        result = 0
        while True:
            b = ord(encoded[index]) - 63
            index += 1
            result |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        d_lon = ~(result >> 1) if (result & 1) else (result >> 1)
        lon += d_lon
        coords.append((lat / precision, lon / precision))

    return coords


def _parse_actor_response(raw_result: Any) -> dict[str, Any]:
    if isinstance(raw_result, dict):
        return raw_result
    if isinstance(raw_result, str):
        return json.loads(raw_result)
    raise RuntimeError(f"Unsupported Valhalla response type: {type(raw_result).__name__}")


def _build_route(actor: Any, start: tuple[float, float], end: tuple[float, float]) -> list[tuple[float, float]]:
    payload = {
        "costing": "auto",
        "locations": [
            {"lat": start[0], "lon": start[1], "type": "break"},
            {"lat": end[0], "lon": end[1], "type": "break"},
        ],
        "directions_options": {"units": "kilometers"},
    }
    try:
        raw = actor.route(payload)
    except TypeError:
        raw = actor.route(json.dumps(payload))
    route = _parse_actor_response(raw)
    trip = route.get("trip")
    if not isinstance(trip, dict):
        raise RuntimeError("Valhalla route response missing trip")
    legs = trip.get("legs")
    if not isinstance(legs, list) or not legs:
        raise RuntimeError("Valhalla route response missing legs")

    points: list[tuple[float, float]] = []
    for leg in legs:
        if not isinstance(leg, dict):
            continue
        shape = leg.get("shape")
        if not isinstance(shape, str) or not shape:
            continue
        decoded = _decode_polyline6(shape)
        if points and decoded:
            points.extend(decoded[1:])
        else:
            points.extend(decoded)

    if len(points) < 2:
        raise RuntimeError("Route geometry is empty")
    return points


def _densify_route(points: list[tuple[float, float]], max_step_m: float) -> list[tuple[float, float]]:
    if len(points) < 2:
        return points
    if max_step_m <= 0:
        raise ValueError("--step-meters must be greater than 0")

    dense: list[tuple[float, float]] = [points[0]]
    for i in range(1, len(points)):
        lat1, lon1 = points[i - 1]
        lat2, lon2 = points[i]
        segment_m = _haversine_m(lat1, lon1, lat2, lon2)
        if segment_m <= 0:
            continue
        parts = max(1, int(math.ceil(segment_m / max_step_m)))
        for part in range(1, parts + 1):
            ratio = part / parts
            lat = lat1 + (lat2 - lat1) * ratio
            lon = lon1 + (lon2 - lon1) * ratio
            dense.append((lat, lon))
    return dense


def _build_cumulative_distances(points: list[tuple[float, float]]) -> list[float]:
    if not points:
        return []
    distances = [0.0]
    total = 0.0
    for i in range(1, len(points)):
        total += _haversine_m(points[i - 1][0], points[i - 1][1], points[i][0], points[i][1])
        distances.append(total)
    return distances


def _interpolate_point_at_distance(
    points: list[tuple[float, float]],
    cumulative: list[float],
    distance_m: float,
) -> tuple[float, float]:
    if not points:
        raise ValueError("points must not be empty")
    if len(points) == 1:
        return points[0]
    if distance_m <= 0:
        return points[0]
    if distance_m >= cumulative[-1]:
        return points[-1]

    left = 0
    right = len(cumulative) - 1
    while left < right:
        mid = (left + right) // 2
        if cumulative[mid] < distance_m:
            left = mid + 1
        else:
            right = mid

    idx = max(1, left)
    d0 = cumulative[idx - 1]
    d1 = cumulative[idx]
    if d1 <= d0:
        return points[idx]
    ratio = (distance_m - d0) / (d1 - d0)
    lat = points[idx - 1][0] + (points[idx][0] - points[idx - 1][0]) * ratio
    lon = points[idx - 1][1] + (points[idx][1] - points[idx - 1][1]) * ratio
    return lat, lon


def _next_modeled_speed(
    step_idx: int,
    previous_speed: float,
    slowdown_left: int,
    rng: random.Random,
    base_speed: float,
    freq1: float,
    freq2: float,
    phase1: float,
    phase2: float,
) -> tuple[float, int]:
    t = step_idx
    wave = 8.0 * math.sin(2 * math.pi * freq1 * t / 180.0 + phase1)
    wave += 4.0 * math.sin(2 * math.pi * freq2 * t / 180.0 + phase2)
    noise = rng.gauss(0.0, 1.4)
    target = base_speed + wave + noise

    if slowdown_left == 0 and rng.random() < 0.04:
        slowdown_left = rng.randint(3, 9)
    if slowdown_left > 0:
        target *= rng.uniform(0.35, 0.65)
        slowdown_left -= 1

    # Keep realistic acceleration per second.
    delta = max(-4.0, min(4.0, target - previous_speed))
    speed = max(5.0, min(63.0, previous_speed + delta))
    return speed, slowdown_left


def _build_timeline(
    points: list[tuple[float, float]],
    start_time: float,
    target_duration_seconds: float | None,
    rng: random.Random,
) -> list[dict[str, Any]]:
    if len(points) < 2:
        raise ValueError("Route points must contain at least 2 items")

    cumulative = _build_cumulative_distances(points)
    total_distance_m = cumulative[-1]
    if total_distance_m <= 0:
        raise ValueError("Route total distance must be positive")

    base_speed = rng.uniform(28.0, 48.0)
    freq1 = rng.uniform(0.7, 1.5)
    freq2 = rng.uniform(1.8, 3.5)
    phase1 = rng.uniform(0.0, 2.0 * math.pi)
    phase2 = rng.uniform(0.0, 2.0 * math.pi)

    speeds: list[float] = []
    previous_speed = max(5.0, base_speed * rng.uniform(0.55, 0.8))
    slowdown_left = 0

    if target_duration_seconds is not None:
        step_count = max(1, int(round(target_duration_seconds)))
        for i in range(step_count):
            speed, slowdown_left = _next_modeled_speed(
                i,
                previous_speed,
                slowdown_left,
                rng,
                base_speed,
                freq1,
                freq2,
                phase1,
                phase2,
            )
            speeds.append(speed)
            previous_speed = speed
    else:
        traveled = 0.0
        step_idx = 0
        while traveled < total_distance_m:
            speed, slowdown_left = _next_modeled_speed(
                step_idx,
                previous_speed,
                slowdown_left,
                rng,
                base_speed,
                freq1,
                freq2,
                phase1,
                phase2,
            )
            speeds.append(speed)
            traveled += speed / 3.6
            previous_speed = speed
            step_idx += 1

    total_modeled_m = sum(speed / 3.6 for speed in speeds)
    scale = (total_distance_m / total_modeled_m) if total_modeled_m > 0 else 1.0
    scaled_speeds = [max(5.0, min(63.0, speed * scale)) for speed in speeds]

    timeline: list[dict[str, Any]] = []
    current_distance = 0.0
    start_ts = int(round(start_time))

    for idx in range(len(scaled_speeds) + 1):
        lat, lon = _interpolate_point_at_distance(points, cumulative, current_distance)
        speed_value = scaled_speeds[idx] if idx < len(scaled_speeds) else scaled_speeds[-1]
        timeline.append(
            {
                "lat": round(lat, 7),
                "lon": round(lon, 7),
                "time": start_ts + idx,
                "speed": round(speed_value, 2),
            }
        )
        if idx < len(scaled_speeds):
            current_distance = min(total_distance_m, current_distance + scaled_speeds[idx] / 3.6)

    timeline[-1]["lat"] = round(points[-1][0], 7)
    timeline[-1]["lon"] = round(points[-1][1], 7)
    return timeline


def _annotate_valhalla_edges(actor: Any, timeline: list[dict[str, Any]]) -> None:
    if not timeline:
        return

    shape = [
        {
            "lat": point["lat"],
            "lon": point["lon"],
            "time": int(point["time"]),
        }
        for point in timeline
    ]
    request = {
        "shape": shape,
        "costing": "auto",
        "shape_match": "map_snap",
        "filters": {
            "attributes": [
                "edge.id",
                "matched.edge_index",
            ],
            "action": "include",
        },
    }
    response = actor.trace_attributes(request)
    if not isinstance(response, dict):
        return

    edges = response.get("edges")
    matched_points = response.get("matched_points")
    if not isinstance(edges, list) or not isinstance(matched_points, list):
        return

    edge_ids_by_index: dict[int, int] = {}
    for idx, edge in enumerate(edges):
        if isinstance(edge, dict):
            edge_id = edge.get("id")
            if isinstance(edge_id, int):
                edge_ids_by_index[idx] = edge_id

    for i, point in enumerate(timeline):
        point["edge_index"] = None
        point["edge_id"] = None
        if i >= len(matched_points):
            continue
        match = matched_points[i]
        if not isinstance(match, dict):
            continue
        edge_index = match.get("edge_index")
        if not isinstance(edge_index, int):
            continue
        point["edge_index"] = edge_index
        point["edge_id"] = edge_ids_by_index.get(edge_index)


def _simulate_track(
    actor: Any,
    polygons: list[tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]],
    rng: random.Random,
    step_meters: float,
    start_time: float,
    target_duration_seconds: float | None,
) -> list[dict[str, Any]]:
    if not polygons:
        raise RuntimeError("No polygons found in GeoJSON")

    for _ in range(30):
        polygon = rng.choice(polygons)
        start = _sample_point_in_polygon(polygon, rng)
        end = _sample_point_in_polygon(polygon, rng)
        if _haversine_m(start[0], start[1], end[0], end[1]) < 1200.0:
            continue

        try:
            route_points = _build_route(actor, start, end)
        except Exception:
            continue

        inside_ratio = sum(1 for lat, lon in route_points if _point_in_any_polygon(lat, lon, polygons)) / len(route_points)
        if inside_ratio < 0.8:
            continue

        sampled_points = _densify_route(route_points, step_meters)
        if len(sampled_points) < 2:
            continue
        timeline = _build_timeline(sampled_points, start_time, target_duration_seconds, rng)
        _annotate_valhalla_edges(actor, timeline)
        return timeline

    raise RuntimeError("Cannot build a valid road route inside provided boundary")


def _write_output(track: list[dict[str, Any]], output_path: str | None) -> None:
    serialized = json.dumps(track, ensure_ascii=False, indent=2)
    if output_path:
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(serialized + "\n")
    else:
        print(serialized)


def main() -> int:
    args = _parse_args()
    rng = random.Random(args.seed)

    geojson = _load_json(args.geojson)
    polygons = _extract_polygons(geojson)
    if not polygons:
        raise RuntimeError("Input GeoJSON does not contain Polygon or MultiPolygon boundaries")

    actor = _get_actor()
    track = _simulate_track(
        actor=actor,
        polygons=polygons,
        rng=rng,
        step_meters=args.step_meters,
        start_time=float(args.start_time),
        target_duration_seconds=args.target_duration_seconds,
    )
    _write_output(track, args.output)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)

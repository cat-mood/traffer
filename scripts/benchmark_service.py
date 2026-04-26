#!/usr/bin/env python3
import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_ROOT_DIR = Path(__file__).resolve().parent.parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from scripts import simulate_drive


@dataclass(frozen=True)
class BenchConfig:
    base_url: str
    moscow_geojson: Path
    tracks_count: int
    seed: int
    step_meters: float
    target_duration_seconds: float | None
    start_time: float
    radius_m: float
    timeout_seconds: float
    output_dir: Path


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="E2E benchmark for /upload_track and /average_speed endpoints.",
    )
    parser.add_argument("--base-url", default="http://localhost:8002", help="Service base URL")
    parser.add_argument("--moscow-geojson", required=True, help="Path to Moscow boundary GeoJSON")
    parser.add_argument("--tracks-count", type=int, default=20, help="How many tracks to generate and upload")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed")
    parser.add_argument(
        "--step-meters",
        type=float,
        default=30.0,
        help="Max distance between route points while generating tracks",
    )
    parser.add_argument(
        "--target-duration-seconds",
        type=float,
        help="Optional target route duration used by the generator",
    )
    parser.add_argument(
        "--start-time",
        type=float,
        default=1_700_000_000.0,
        help="Unix timestamp to start generated tracks from",
    )
    parser.add_argument(
        "--radius-m",
        type=float,
        default=300.0,
        help="Radius in meters for /average_speed requests",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=60.0,
        help="HTTP timeout per request",
    )
    parser.add_argument(
        "--output-dir",
        default=str(_ROOT_DIR / "benchmark_results"),
        help="Directory where generated payloads and report will be saved",
    )
    return parser.parse_args()


def _validate_args(args: argparse.Namespace) -> BenchConfig:
    geojson_path = Path(args.moscow_geojson).expanduser().resolve()
    output_dir = Path(args.output_dir).expanduser().resolve()
    base_url = args.base_url.rstrip("/")
    if args.tracks_count <= 0:
        raise ValueError("--tracks-count must be > 0")
    if args.step_meters <= 0:
        raise ValueError("--step-meters must be > 0")
    if args.radius_m <= 0:
        raise ValueError("--radius-m must be > 0")
    if args.timeout_seconds <= 0:
        raise ValueError("--timeout-seconds must be > 0")
    if not geojson_path.exists():
        raise ValueError(f"--moscow-geojson not found: {geojson_path}")
    return BenchConfig(
        base_url=base_url,
        moscow_geojson=geojson_path,
        tracks_count=args.tracks_count,
        seed=args.seed,
        step_meters=args.step_meters,
        target_duration_seconds=args.target_duration_seconds,
        start_time=float(args.start_time),
        radius_m=float(args.radius_m),
        timeout_seconds=float(args.timeout_seconds),
        output_dir=output_dir,
    )


def _request_payload_from_track(track: list[dict[str, Any]]) -> dict[str, Any]:
    shape = []
    for point in track:
        shape.append(
            {
                "lat": point["lat"],
                "lon": point["lon"],
                "time": int(point["time"]),
            }
        )
    return {
        "shape": shape,
        "costing": "auto",
        "shape_match": "map_snap",
    }


def _http_post_json(base_url: str, path: str, payload: dict[str, Any], timeout_seconds: float) -> tuple[int, Any]:
    endpoint = f"{base_url}{path}"
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            raw = response.read()
            parsed = json.loads(raw.decode("utf-8")) if raw else None
            return response.status, parsed
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        parsed = None
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                parsed = raw.decode("utf-8", errors="replace")
        return exc.code, parsed


def _percentile(sorted_values: list[float], q: float) -> float | None:
    if not sorted_values:
        return None
    if q <= 0:
        return sorted_values[0]
    if q >= 100:
        return sorted_values[-1]
    rank = (q / 100.0) * (len(sorted_values) - 1)
    lower = int(rank)
    upper = min(lower + 1, len(sorted_values) - 1)
    if lower == upper:
        return sorted_values[lower]
    fraction = rank - lower
    return sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction


def _aggregate_latencies(latencies_ms: list[float], total_count: int, failed_count: int) -> dict[str, Any]:
    sorted_values = sorted(latencies_ms)
    avg_ms = (sum(latencies_ms) / len(latencies_ms)) if latencies_ms else None
    return {
        "requests_total": total_count,
        "requests_success": total_count - failed_count,
        "requests_failed": failed_count,
        "error_rate": (failed_count / total_count) if total_count else None,
        "latency_ms": {
            "min": sorted_values[0] if sorted_values else None,
            "p50": _percentile(sorted_values, 50),
            "p95": _percentile(sorted_values, 95),
            "max": sorted_values[-1] if sorted_values else None,
            "avg": avg_ms,
        },
    }


def _generate_track_payloads(config: BenchConfig) -> list[dict[str, Any]]:
    geojson_obj = simulate_drive._load_json(str(config.moscow_geojson))
    polygons = simulate_drive._extract_polygons(geojson_obj)
    if not polygons:
        raise RuntimeError("Input GeoJSON does not contain Polygon or MultiPolygon boundaries")

    actor = simulate_drive._get_actor()
    rng = random.Random(config.seed)
    payloads: list[dict[str, Any]] = []

    for index in range(config.tracks_count):
        # Keep starts unique while preserving deterministic generation.
        track_start_time = config.start_time + index * 10_000
        track = simulate_drive._simulate_track(
            actor=actor,
            polygons=polygons,
            rng=rng,
            step_meters=config.step_meters,
            start_time=track_start_time,
            target_duration_seconds=config.target_duration_seconds,
        )
        payloads.append(_request_payload_from_track(track))
    return payloads


def _build_average_speed_payload(upload_payload: dict[str, Any], radius_m: float) -> dict[str, float]:
    shape = upload_payload.get("shape")
    if not isinstance(shape, list) or not shape:
        raise RuntimeError("Generated upload payload shape is empty")
    center_point = shape[len(shape) // 2]
    lat = float(center_point["lat"])
    lon = float(center_point["lon"])
    return {"lat": lat, "lon": lon, "radius": radius_m}


def _run_upload_benchmark(config: BenchConfig, payloads: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    latencies_ms: list[float] = []
    raw_results: list[dict[str, Any]] = []
    failed = 0

    for idx, payload in enumerate(payloads):
        started = time.perf_counter()
        status_code, response = _http_post_json(
            base_url=config.base_url,
            path="/upload_track",
            payload=payload,
            timeout_seconds=config.timeout_seconds,
        )
        duration_ms = (time.perf_counter() - started) * 1000.0
        latencies_ms.append(duration_ms)
        ok = 200 <= status_code < 300
        if not ok:
            failed += 1
        raw_results.append(
            {
                "index": idx,
                "status_code": status_code,
                "ok": ok,
                "latency_ms": duration_ms,
                "shape_points": len(payload.get("shape", [])),
                "response": response,
            }
        )

    aggregate = _aggregate_latencies(latencies_ms, total_count=len(payloads), failed_count=failed)
    aggregate["shape_points"] = {
        "min": min((len(p.get("shape", [])) for p in payloads), default=None),
        "max": max((len(p.get("shape", [])) for p in payloads), default=None),
        "avg": (sum(len(p.get("shape", [])) for p in payloads) / len(payloads)) if payloads else None,
    }
    return aggregate, raw_results


def _run_average_speed_benchmark(
    config: BenchConfig,
    payloads: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    latencies_ms: list[float] = []
    raw_results: list[dict[str, Any]] = []
    failed = 0

    for idx, payload in enumerate(payloads):
        avg_payload = _build_average_speed_payload(payload, config.radius_m)
        started = time.perf_counter()
        status_code, response = _http_post_json(
            base_url=config.base_url,
            path="/average_speed",
            payload=avg_payload,
            timeout_seconds=config.timeout_seconds,
        )
        duration_ms = (time.perf_counter() - started) * 1000.0
        latencies_ms.append(duration_ms)
        ok = 200 <= status_code < 300
        if not ok:
            failed += 1
        raw_results.append(
            {
                "index": idx,
                "status_code": status_code,
                "ok": ok,
                "latency_ms": duration_ms,
                "request": avg_payload,
                "response": response,
            }
        )

    aggregate = _aggregate_latencies(latencies_ms, total_count=len(payloads), failed_count=failed)
    return aggregate, raw_results


def _save_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2)
        file.write("\n")


def _print_brief_report(report: dict[str, Any]) -> None:
    upload = report["upload_track"]["aggregate"]
    average_speed = report["average_speed"]["aggregate"]
    print("Benchmark complete")
    print(f"- report: {report['report_path']}")
    print(
        "- upload_track latency(ms): "
        f"p50={upload['latency_ms']['p50']:.2f}, p95={upload['latency_ms']['p95']:.2f}, "
        f"errors={upload['requests_failed']}/{upload['requests_total']}"
    )
    print(
        "- average_speed latency(ms): "
        f"p50={average_speed['latency_ms']['p50']:.2f}, p95={average_speed['latency_ms']['p95']:.2f}, "
        f"errors={average_speed['requests_failed']}/{average_speed['requests_total']}"
    )


def run(config: BenchConfig) -> dict[str, Any]:
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = config.output_dir / run_id
    payloads_path = run_dir / "upload_payloads.json"
    report_path = run_dir / "benchmark_report.json"

    payloads = _generate_track_payloads(config)
    _save_json(payloads_path, payloads)

    upload_aggregate, upload_raw = _run_upload_benchmark(config, payloads)
    average_aggregate, average_raw = _run_average_speed_benchmark(config, payloads)

    report = {
        "run_id": run_id,
        "created_at_utc": datetime.now(UTC).isoformat(),
        "config": {
            "base_url": config.base_url,
            "moscow_geojson": str(config.moscow_geojson),
            "tracks_count": config.tracks_count,
            "seed": config.seed,
            "step_meters": config.step_meters,
            "target_duration_seconds": config.target_duration_seconds,
            "start_time": config.start_time,
            "radius_m": config.radius_m,
            "timeout_seconds": config.timeout_seconds,
        },
        "upload_track": {
            "aggregate": upload_aggregate,
            "raw_results": upload_raw,
        },
        "average_speed": {
            "aggregate": average_aggregate,
            "raw_results": average_raw,
        },
        "payloads_path": str(payloads_path),
        "report_path": str(report_path),
    }
    _save_json(report_path, report)
    return report


def main() -> int:
    args = _parse_args()
    config = _validate_args(args)
    report = run(config)
    _print_brief_report(report)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)

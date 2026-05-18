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
    payloads_file: Path | None
    db_variant: str


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="E2E benchmark for /upload_track and /average_speed endpoints.",
    )
    parser.add_argument("--base-url", default="http://localhost:8002", help="Service base URL")
    parser.add_argument("--moscow-geojson", help="Path to Moscow boundary GeoJSON")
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
    parser.add_argument(
        "--payloads-file",
        help="Path to existing upload_payloads.json to reuse instead of generating new tracks",
    )
    parser.add_argument(
        "--db-variant",
        default="indexed",
        help="Label persisted in benchmark_report.json (for example: indexed or no-index)",
    )
    parser.add_argument(
        "--compare-report-a",
        help="Path to first benchmark_report.json to compare",
    )
    parser.add_argument(
        "--compare-report-b",
        help="Path to second benchmark_report.json to compare",
    )
    parser.add_argument(
        "--compare-label-a",
        default="report_a",
        help="Display label for --compare-report-a",
    )
    parser.add_argument(
        "--compare-label-b",
        default="report_b",
        help="Display label for --compare-report-b",
    )
    return parser.parse_args()


def _validate_args(args: argparse.Namespace) -> BenchConfig:
    if not args.moscow_geojson:
        raise ValueError("--moscow-geojson is required for benchmark mode")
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
    payloads_file: Path | None = None
    if args.payloads_file:
        payloads_file = Path(args.payloads_file).expanduser().resolve()
        if not payloads_file.exists():
            raise ValueError(f"--payloads-file not found: {payloads_file}")
    db_variant = args.db_variant.strip()
    if not db_variant:
        raise ValueError("--db-variant must not be empty")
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
        payloads_file=payloads_file,
        db_variant=db_variant,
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


def _load_track_payloads(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as file:
        payloads = json.load(file)
    if not isinstance(payloads, list):
        raise ValueError(f"Payloads file must contain a JSON array: {path}")
    normalized: list[dict[str, Any]] = []
    for item in payloads:
        if not isinstance(item, dict):
            raise ValueError(f"Each payload must be a JSON object: {path}")
        normalized.append(item)
    if not normalized:
        raise ValueError(f"Payloads file is empty: {path}")
    return normalized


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


def _load_report(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as file:
        report = json.load(file)
    if not isinstance(report, dict):
        raise ValueError(f"Report must contain a JSON object: {path}")
    return report


def _read_latency_metric(report: dict[str, Any], section: str, metric: str) -> float | None:
    section_payload = report.get(section)
    if not isinstance(section_payload, dict):
        return None
    aggregate = section_payload.get("aggregate")
    if not isinstance(aggregate, dict):
        return None
    latency = aggregate.get("latency_ms")
    if not isinstance(latency, dict):
        return None
    value = latency.get(metric)
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _build_comparison(
    report_a: dict[str, Any],
    report_b: dict[str, Any],
    label_a: str,
    label_b: str,
) -> dict[str, Any]:
    sections_diff: dict[str, Any] = {}
    for section in ("upload_track", "average_speed"):
        metrics_diff: dict[str, Any] = {}
        for metric in ("min", "p50", "p95", "max", "avg"):
            value_a = _read_latency_metric(report_a, section, metric)
            value_b = _read_latency_metric(report_b, section, metric)
            delta_ms: float | None = None
            delta_pct: float | None = None
            if value_a is not None and value_b is not None:
                delta_ms = value_b - value_a
                if value_a != 0:
                    delta_pct = (delta_ms / value_a) * 100.0
            metrics_diff[metric] = {
                label_a: value_a,
                label_b: value_b,
                "delta_ms": delta_ms,
                "delta_pct": delta_pct,
            }
        sections_diff[section] = {"latency_ms": metrics_diff}

    return {
        "created_at_utc": datetime.now(UTC).isoformat(),
        "labels": {"report_a": label_a, "report_b": label_b},
        "report_paths": {
            "report_a": report_a.get("report_path"),
            "report_b": report_b.get("report_path"),
        },
        "sections": sections_diff,
    }


def _fmt(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}"


def _comparison_markdown(diff_payload: dict[str, Any]) -> str:
    label_a = diff_payload["labels"]["report_a"]
    label_b = diff_payload["labels"]["report_b"]
    lines = [
        "# Benchmark time diff",
        "",
        f"- {label_a}: {diff_payload['report_paths']['report_a']}",
        f"- {label_b}: {diff_payload['report_paths']['report_b']}",
        "",
    ]
    for section in ("upload_track", "average_speed"):
        lines.append(f"## {section}")
        lines.append("")
        lines.append("| metric | report_a_ms | report_b_ms | delta_ms | delta_pct |")
        lines.append("| --- | ---: | ---: | ---: | ---: |")
        latency_ms = diff_payload["sections"][section]["latency_ms"]
        for metric in ("min", "p50", "p95", "max", "avg"):
            details = latency_ms[metric]
            delta_pct = details["delta_pct"]
            delta_pct_text = "n/a" if delta_pct is None else f"{delta_pct:.2f}%"
            lines.append(
                f"| {metric} | {_fmt(details[label_a])} | {_fmt(details[label_b])} "
                f"| {_fmt(details['delta_ms'])} | {delta_pct_text} |"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def compare_reports(
    *,
    report_path_a: Path,
    report_path_b: Path,
    output_dir: Path,
    label_a: str,
    label_b: str,
) -> dict[str, Any]:
    report_a = _load_report(report_path_a)
    report_b = _load_report(report_path_b)
    comparison = _build_comparison(report_a, report_b, label_a, label_b)
    run_id = datetime.now(UTC).strftime("diff_%Y%m%dT%H%M%SZ")
    run_dir = output_dir / run_id
    diff_json_path = run_dir / "benchmark_diff.json"
    diff_md_path = run_dir / "benchmark_diff.md"
    _save_json(diff_json_path, comparison)
    diff_md_path.parent.mkdir(parents=True, exist_ok=True)
    diff_md_path.write_text(_comparison_markdown(comparison), encoding="utf-8")
    comparison["diff_json_path"] = str(diff_json_path)
    comparison["diff_markdown_path"] = str(diff_md_path)
    return comparison


def run(config: BenchConfig) -> dict[str, Any]:
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = config.output_dir / run_id
    payloads_path = run_dir / "upload_payloads.json"
    report_path = run_dir / "benchmark_report.json"

    if config.payloads_file is not None:
        payloads = _load_track_payloads(config.payloads_file)
    else:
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
            "db_variant": config.db_variant,
            "payloads_file": str(config.payloads_file) if config.payloads_file is not None else None,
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
    if args.compare_report_a or args.compare_report_b:
        if not args.compare_report_a or not args.compare_report_b:
            raise ValueError("Both --compare-report-a and --compare-report-b must be provided")
        output_dir = Path(args.output_dir).expanduser().resolve()
        comparison = compare_reports(
            report_path_a=Path(args.compare_report_a).expanduser().resolve(),
            report_path_b=Path(args.compare_report_b).expanduser().resolve(),
            output_dir=output_dir,
            label_a=args.compare_label_a,
            label_b=args.compare_label_b,
        )
        print("Benchmark diff complete")
        print(f"- diff json: {comparison['diff_json_path']}")
        print(f"- diff markdown: {comparison['diff_markdown_path']}")
        return 0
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

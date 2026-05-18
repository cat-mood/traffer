from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_DEFAULT_SPEED_LIMIT_KMH = 60.0

@dataclass(frozen=True)
class EdgeRow:
    edge_id: int
    linestring_wkt: str
    speed_kmh: float
    speed_limit_kmh: float


def _decode_polyline6(encoded: str) -> list[tuple[float, float]]:
    if not encoded:
        return []

    idx = 0
    lat = 0
    lon = 0
    coordinates: list[tuple[float, float]] = []

    while idx < len(encoded):
        result = 0
        shift = 0
        while True:
            b = ord(encoded[idx]) - 63
            idx += 1
            result |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        dlat = ~(result >> 1) if (result & 1) else (result >> 1)
        lat += dlat

        result = 0
        shift = 0
        while True:
            b = ord(encoded[idx]) - 63
            idx += 1
            result |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        dlon = ~(result >> 1) if (result & 1) else (result >> 1)
        lon += dlon

        coordinates.append((lat / 1e6, lon / 1e6))

    return coordinates


def _to_linestring_wkt(points: list[tuple[float, float]]) -> str | None:
    if len(points) < 2:
        return None
    pairs = ", ".join(f"{lon} {lat}" for lat, lon in points)
    return f"LINESTRING({pairs})"


def _extract_rows(trace_response: Any) -> tuple[list[EdgeRow], int]:
    if not isinstance(trace_response, dict):
        return [], 0

    shape = trace_response.get("shape")
    edges = trace_response.get("edges")
    if not isinstance(shape, str) or not isinstance(edges, list):
        return [], 0

    points = _decode_polyline6(shape)
    if len(points) < 2:
        return [], len(edges)

    rows: list[EdgeRow] = []
    skipped = 0

    for edge in edges:
        if not isinstance(edge, dict):
            skipped += 1
            continue
        edge_id = edge.get("id")
        speed = edge.get("speed")
        speed_limit = edge.get("speed_limit")
        begin_idx = edge.get("begin_shape_index")
        end_idx = edge.get("end_shape_index")

        if not isinstance(edge_id, int) or not isinstance(begin_idx, int) or not isinstance(end_idx, int):
            skipped += 1
            continue
        if begin_idx < 0 or end_idx >= len(points) or end_idx <= begin_idx:
            skipped += 1
            continue
        if not isinstance(speed, (int, float)):
            skipped += 1
            continue

        speed_limit_kmh = _DEFAULT_SPEED_LIMIT_KMH
        if isinstance(speed_limit, (int, float)) and float(speed_limit) > 0:
            speed_limit_kmh = float(speed_limit)

        edge_points = points[begin_idx : end_idx + 1]
        wkt = _to_linestring_wkt(edge_points)
        if wkt is None:
            skipped += 1
            continue

        rows.append(
            EdgeRow(
                edge_id=edge_id,
                linestring_wkt=wkt,
                speed_kmh=float(speed),
                speed_limit_kmh=speed_limit_kmh,
            )
        )

    return rows, skipped


class TrackEdgeStorage:
    def __init__(self, dsn: str, upsert_table: str, stats_table: str):
        self._dsn = dsn
        self._upsert_table = upsert_table
        self._stats_table = stats_table

    @classmethod
    def from_settings(cls, settings: Any) -> "TrackEdgeStorage":
        return cls(
            settings.postgres_dsn,
            settings.postgres_upsert_table,
            settings.postgres_stats_table,
        )

    def upsert_trace_attributes(self, trace_response: Any) -> tuple[int, int]:
        import psycopg

        rows, skipped = _extract_rows(trace_response)
        if not rows:
            return 0, skipped

        query = f"""
            INSERT INTO {self._upsert_table} (edge_id, geom, speed_kmh, speed_limit_kmh)
            VALUES (%s, ST_GeomFromText(%s, 4326), %s, %s)
            ON CONFLICT (edge_id)
            DO UPDATE SET
              geom = EXCLUDED.geom,
              speed_kmh = EXCLUDED.speed_kmh,
              speed_limit_kmh = EXCLUDED.speed_limit_kmh,
              created_at = NOW()
        """
        values = [
            (row.edge_id, row.linestring_wkt, row.speed_kmh, row.speed_limit_kmh)
            for row in rows
        ]

        with psycopg.connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.executemany(query, values)
            conn.commit()

        return len(rows), skipped

    def get_area_speed_stats(self, lat: float, lon: float, radius_m: float) -> dict[str, float | int | None]:
        import psycopg

        query = f"""
            WITH center AS (
                SELECT
                    ST_SetSRID(ST_MakePoint(%s, %s), 4326)::geography AS center_geog,
                    ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 3857) AS center_geom_3857
            ),
            edge_overlaps AS (
                SELECT
                    te.speed_kmh,
                    LEAST(GREATEST(1 - (te.speed_kmh / NULLIF(te.speed_limit_kmh, 0)), 0), 1) AS congestion_ratio,
                    ST_Length(
                        ST_Intersection(
                            ST_Transform(te.geom, 3857),
                            ST_Buffer(c.center_geom_3857, %s)
                        )
                    ) AS overlap_m
                FROM {self._stats_table} AS te
                CROSS JOIN center AS c
                WHERE ST_DWithin(te.geog, c.center_geog, %s)
            )
            SELECT
                CASE
                    WHEN SUM(overlap_m) > 0
                    THEN SUM(speed_kmh * overlap_m) / SUM(overlap_m)
                    ELSE NULL
                END AS weighted_avg_speed_kmh,
                COUNT(*) FILTER (WHERE overlap_m > 0) AS edges_count,
                MIN(speed_kmh) FILTER (WHERE overlap_m > 0) AS min_speed_kmh,
                MAX(speed_kmh) FILTER (WHERE overlap_m > 0) AS max_speed_kmh,
                CASE
                    WHEN SUM(overlap_m) > 0
                    THEN ROUND((1 + 9 * (SUM(congestion_ratio * overlap_m) / SUM(overlap_m)))::numeric, 2)::double precision
                    ELSE NULL
                END AS traffic_score_10
            FROM edge_overlaps
        """

        with psycopg.connect(self._dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(query, (lon, lat, lon, lat, radius_m, radius_m))
                row = cur.fetchone()

        weighted_avg_speed_kmh: float | None = None
        edges_count = 0
        min_speed_kmh: float | None = None
        max_speed_kmh: float | None = None
        traffic_score_10: float | None = None
        if row is not None:
            weighted_avg_speed_kmh = float(row[0]) if row[0] is not None else None
            edges_count = int(row[1]) if row[1] is not None else 0
            min_speed_kmh = float(row[2]) if row[2] is not None else None
            max_speed_kmh = float(row[3]) if row[3] is not None else None
            traffic_score_10 = float(row[4]) if row[4] is not None else None

        return {
            "weighted_avg_speed_kmh": weighted_avg_speed_kmh,
            "edges_count": edges_count,
            "min_speed_kmh": min_speed_kmh,
            "max_speed_kmh": max_speed_kmh,
            "traffic_score_10": traffic_score_10,
        }

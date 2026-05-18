CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS track_edges (
    edge_id BIGINT PRIMARY KEY,
    geom geometry(LineString, 4326) NOT NULL,
    geog geography(LineString, 4326) GENERATED ALWAYS AS (geom::geography) STORED,
    speed_kmh DOUBLE PRECISION NOT NULL,
    speed_limit_kmh DOUBLE PRECISION NOT NULL DEFAULT 60,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE track_edges
ADD COLUMN IF NOT EXISTS speed_limit_kmh DOUBLE PRECISION NOT NULL DEFAULT 60;

CREATE INDEX IF NOT EXISTS track_edges_geom_gist_idx ON track_edges USING GIST (geom);
CREATE INDEX IF NOT EXISTS track_edges_geog_gist_idx ON track_edges USING GIST (geog);

CREATE TABLE IF NOT EXISTS track_edges_no_gist (
    edge_id BIGINT PRIMARY KEY,
    geom geometry(LineString, 4326) NOT NULL,
    geog geography(LineString, 4326) GENERATED ALWAYS AS (geom::geography) STORED,
    speed_kmh DOUBLE PRECISION NOT NULL,
    speed_limit_kmh DOUBLE PRECISION NOT NULL DEFAULT 60,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE track_edges_no_gist
ADD COLUMN IF NOT EXISTS speed_limit_kmh DOUBLE PRECISION NOT NULL DEFAULT 60;

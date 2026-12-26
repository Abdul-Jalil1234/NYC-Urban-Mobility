-- NYC Urban Mobility Analytics - Normalized Relational Schema (3NF) for PostgreSQL.
-- Idempotent: safe to run repeatedly (every statement uses IF NOT EXISTS).
-- Column types are deliberately compact so the full ~1.45M-row dataset fits a 1 GB free-tier database.

-- 1. Vendors dimension table
CREATE TABLE IF NOT EXISTS vendors (
    vendor_id   SMALLINT PRIMARY KEY,
    vendor_name TEXT NOT NULL UNIQUE,
    description TEXT
);

-- 2. Spatial zones dimension table (NYC boroughs & key hubs)
CREATE TABLE IF NOT EXISTS zones (
    zone_id     SMALLINT PRIMARY KEY,
    zone_name   TEXT NOT NULL UNIQUE,
    borough     TEXT NOT NULL,
    center_lat  DOUBLE PRECISION NOT NULL,
    center_lon  DOUBLE PRECISION NOT NULL
);

-- 3. Temporal slots dimension table (hour x day-of-week = 168 canonical slots)
CREATE TABLE IF NOT EXISTS time_slots (
    time_slot_id SMALLINT PRIMARY KEY,
    hour_of_day  SMALLINT NOT NULL CHECK (hour_of_day BETWEEN 0 AND 23),
    day_of_week  SMALLINT NOT NULL CHECK (day_of_week BETWEEN 0 AND 6), -- 0=Monday .. 6=Sunday
    is_weekend   SMALLINT NOT NULL CHECK (is_weekend IN (0, 1)),
    period_label TEXT NOT NULL CHECK (
        period_label IN ('Late Night', 'Morning Rush', 'Midday', 'Evening Rush', 'Night')
    ),
    UNIQUE (hour_of_day, day_of_week)
);

-- 4. Fact table: cleaned & enriched taxi trips
CREATE TABLE IF NOT EXISTS trips (
    trip_id            TEXT PRIMARY KEY,
    vendor_id          SMALLINT NOT NULL REFERENCES vendors(vendor_id),
    pickup_zone_id     SMALLINT NOT NULL REFERENCES zones(zone_id),
    dropoff_zone_id    SMALLINT NOT NULL REFERENCES zones(zone_id),
    time_slot_id       SMALLINT NOT NULL REFERENCES time_slots(time_slot_id),
    pickup_datetime    TIMESTAMP NOT NULL,
    dropoff_datetime   TIMESTAMP NOT NULL,
    passenger_count    SMALLINT NOT NULL CHECK (passenger_count BETWEEN 1 AND 6),
    pickup_lat         DOUBLE PRECISION NOT NULL,
    pickup_lon         DOUBLE PRECISION NOT NULL,
    dropoff_lat        DOUBLE PRECISION NOT NULL,
    dropoff_lon        DOUBLE PRECISION NOT NULL,
    store_and_fwd_flag CHAR(1) NOT NULL CHECK (store_and_fwd_flag IN ('Y', 'N')),
    trip_duration_sec  INTEGER NOT NULL CHECK (trip_duration_sec > 0),
    -- Derived analytical features
    distance_km        DOUBLE PRECISION NOT NULL CHECK (distance_km > 0),
    avg_speed_kmh      DOUBLE PRECISION NOT NULL CHECK (avg_speed_kmh > 0),
    sec_per_km         DOUBLE PRECISION NOT NULL CHECK (sec_per_km > 0),
    estimated_fare_usd DOUBLE PRECISION NOT NULL CHECK (estimated_fare_usd >= 2.50)
);

-- 5. ETL audit & data-quality transparency table
CREATE TABLE IF NOT EXISTS etl_runs (
    run_id        BIGSERIAL PRIMARY KEY,
    started_at    TIMESTAMPTZ NOT NULL,
    completed_at  TIMESTAMPTZ NOT NULL,
    source_file   TEXT NOT NULL,
    total_rows    BIGINT NOT NULL,
    valid_rows    BIGINT NOT NULL,
    excluded_rows BIGINT NOT NULL,
    summary_json  JSONB NOT NULL
);

-- Indexes.
-- Kept deliberately lean: analytical queries aggregate large slices and scan sequentially anyway,
-- so extra indexes would mostly burn the free-tier storage budget. These serve the
-- latency-sensitive paths: newest-first trip browsing and route/corridor lookups.
CREATE INDEX IF NOT EXISTS idx_trips_pickup_datetime ON trips (pickup_datetime);
CREATE INDEX IF NOT EXISTS idx_trips_corridor        ON trips (pickup_zone_id, dropoff_zone_id);
CREATE INDEX IF NOT EXISTS idx_trips_time_slot       ON trips (time_slot_id);

# NYC Urban Mobility Intelligence

An interactive analytics dashboard for the NYC Taxi Trip Duration dataset (~1.46M trips, Jan to Jun 2016). Visitors open a link, filter the trips, and read congestion, demand and corridor analytics. Nothing needs to be installed.

The app is a Flask API on **Vercel** serving a static dashboard, backed by a hosted **PostgreSQL** database that holds the cleaned and enriched trips.

> **Deploying it?** Follow [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## Architecture

```
                 ┌───────────────────────── Vercel ──────────────────────────┐
  Browser ─────► │  CDN: public/ (HTML, CSS, JS, images) + cached /api/*      │
                 │                         │ cache miss                       │
                 │                         ▼                                  │
                 │  Python function: Flask app (backend/app.py)               │
                 └─────────────────────────┬──────────────────────────────────┘
                                           │ read-only SQL (psycopg)
                                           ▼
                                  PostgreSQL (Neon)
                                           ▲
                                           │ COPY (one transaction)
              your computer: scripts/load_data.py ── ETL: clean → enrich → load
                                  ▲
                       train.csv / train.zip (Kaggle)
```

| Layer | Choice | Why |
|---|---|---|
| Frontend | Vanilla JS, Chart.js, Leaflet in `public/` | No build step, served straight from the CDN. |
| API | Flask on Vercel's Python runtime | Zero-config deploys, the same code runs locally. |
| Database | PostgreSQL (Neon) | Serverless functions have no persistent disk, so SQLite cannot hold the data. Postgres gives real concurrency and fast aggregates. |
| Loading | One-off CLI using `COPY` | About 1 minute locally for 1.4M rows, all-or-nothing, and keeps the public site read-only. |

## Data model

A star schema (see [`database/schema.sql`](database/schema.sql)):

- `trips`: the fact table, one cleaned row per trip with derived distance, speed, seconds per km and an estimated fare.
- `zones` (14 hubs in 5 boroughs), `time_slots` (168 hour-by-weekday slots), `vendors`: dimensions.
- `etl_runs`: an audit trail of every load, including how many rows were excluded and why. It feeds the dashboard's Data Quality Report.

Compact column types and three targeted indexes keep the full dataset near 300 MB.

## Data pipeline

`scripts/load_data.py` streams the raw file row by row through `backend/etl/cleaner.py`. A row is dropped if it has a duplicate id, a bad vendor, timestamps that disagree with `trip_duration`, a passenger count outside 1 to 6, coordinates outside New York City, or an implausible distance or speed. Kept rows are enriched with Haversine distance, speed, congestion friction (seconds per km), the nearest of 14 hubs for pickup and dropoff, a time slot and an estimated fare.

## Custom algorithms

Implemented from scratch in [`backend/algorithms/custom_analytics.py`](backend/algorithms/custom_analytics.py), without `heapq` or built-in sorting:

- **MinHeap Top-K** (O(N log K)) ranks the busiest, slowest, longest or priciest corridors.
- **Merge sort** (O(N log N)) ranks zones by demand.
- **Tukey IQR anomaly detection** flags unusually slow or fast trips in a repeatable 5,000-trip sample.

## API

All endpoints are `GET` and accept the same filters: `borough`, `pickup_zone_id`, `dropoff_zone_id`, `vendor_id`, `period_label`, `day_type`, `passenger_count`, and `min_/max_` `distance`, `duration`, `speed`, `fare`.

| Endpoint | Returns |
|---|---|
| `/api/health` | Status and trip count |
| `/api/metadata` | Zones, boroughs, vendors, periods |
| `/api/summary` | KPI totals and averages, peak hour |
| `/api/analytics/hourly`, `/zones`, `/heatmap`, `/comparisons`, `/distributions` | Chart data |
| `/api/analytics/top-routes` | Top-K corridors (`k`, `rank_by`) |
| `/api/analytics/anomalies` | IQR outliers (`metric`) |
| `/api/analytics/estimate-route` | Duration, speed and fare estimate for a corridor |
| `/api/trips`, `/api/trips/<id>`, `/api/trips/export` | Paginated explorer, trip detail, CSV (up to 5,000 rows) |
| `/api/etl-report` | Latest cleaning report |

## Production design notes

- **Read-only by construction.** Every request opens a read-only transaction with a statement timeout. A least-privilege database role is provided in [`database/readonly_role.sql`](database/readonly_role.sql).
- **Safe queries.** Every filter value is a bound parameter. Sort columns come from an allow-list.
- **Fast repeat queries.** The data only changes on a load, so successful API responses carry CDN cache headers (`API_CACHE_SECONDS`). Identical filter combinations are computed once.
- **Serverless-friendly connections.** Short-lived connections through the pooled endpoint, no prepared statements, and TCP keepalives for long loads.
- **Clear failures.** The API answers `503` or `504` with a JSON error and the dashboard retries while a sleeping database wakes up.

## Project layout

```
app.py                  Vercel entrypoint
vercel.json             Function and header configuration
backend/                Flask app, DB access, ETL, custom algorithms
database/               schema.sql, readonly_role.sql
public/                 Static dashboard (HTML, CSS, JS, images)
scripts/                load_data.py, generate_sample_data.py, build_bg_manifest.py
tests/                  Unit tests and PostgreSQL integration tests
docs/DEPLOYMENT.md      Step-by-step deployment guide
```

## Running the tests

```bash
docker compose up -d
export TEST_DATABASE_URL=postgresql://nyc:nyc@localhost:5432/nyc   # a throwaway database
python3 -m unittest discover -s tests -v
```

The algorithm and cleaning tests run without a database. The API tests need `TEST_DATABASE_URL`.

## Known limitations

- Zones are the nearest of 14 hub centres, not official taxi zones or borough boundaries, so points near a border can land in the neighbouring borough.
- Fares are estimated from a TLC-style formula. The Kaggle data has no fare column.
- Speed and congestion figures are per-trip averages (every trip counts equally), not distance-weighted.
- Reloading the data briefly blocks reads on the live site.

"""Flask REST API for NYC Urban Mobility Analytics (PostgreSQL backend, Vercel-ready).

The static dashboard lives in `public/` and is served by the Vercel CDN in production;
this module also serves it directly when running locally so `python backend/app.py` just works.
"""

import csv
from datetime import datetime
from decimal import Decimal
import io
import logging
import os
from pathlib import Path
import sys
from typing import Optional

from flask import Flask, Response, jsonify, redirect, request, send_from_directory
from flask.json.provider import DefaultJSONProvider
import psycopg

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.algorithms.custom_analytics import (  # noqa: E402
    detect_iqr_anomalies,
    merge_sort,
    top_k_by_key,
)
from backend.config import API_CACHE_SECONDS, PUBLIC_DIR  # noqa: E402
from backend.db import DatabaseNotConfigured, get_connection  # noqa: E402
from backend.queries import BASE_TRIP_JOINS, build_trip_filters, rnd  # noqa: E402

logger = logging.getLogger("nyc_mobility")

# Endpoints whose responses are safe to cache on the CDN (read-only, static dataset).
_NO_CACHE_PATHS = {"/api/health", "/api/trips/export"}


def _json_default(obj):
    """JSON encoding for Postgres types.

    Decimal -> float keeps numbers numeric for the frontend (Flask's default turns Decimal into
    a string, which would break comparisons and charts). Datetimes keep the original
    'YYYY-MM-DD HH:MM:SS' format the dashboard displays.
    """
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, datetime):
        if obj.tzinfo is None:
            return obj.strftime("%Y-%m-%d %H:%M:%S")
        return obj.isoformat()
    return DefaultJSONProvider.default(obj)


class AppJSONProvider(DefaultJSONProvider):
    default = staticmethod(_json_default)
    sort_keys = False


def classify_connection_error(message: str):
    """Map a low-level connection failure to a short, safe (error_code, detail) pair."""
    m = message.lower()
    if "authentication failed" in m or ('role "' in m and "does not exist" in m):
        return (
            "database_auth_failed",
            "The database rejected the username or password in the connection string.",
        )
    if 'database "' in m and "does not exist" in m:
        return (
            "database_bad_name",
            "The database name in the connection string does not exist.",
        )
    if any(k in m for k in (
        "translate host name", "failed to resolve", "name or service not known",
        "nodename nor servname", "name resolution",
    )):
        return (
            "database_bad_host",
            "The database host in the connection string could not be found. Check for typos.",
        )
    if "ssl" in m or "tls" in m or "insecure" in m:
        return (
            "database_ssl",
            "The connection needs SSL. Make sure the string ends with ?sslmode=require.",
        )
    return (
        "database_unavailable",
        "The database is waking up or unreachable. Please retry in a few seconds.",
    )


def create_app(database_url: Optional[str] = None) -> Flask:
    """Application factory so tests and production can configure the database cleanly."""
    app = Flask(__name__, static_folder=str(PUBLIC_DIR), static_url_path="")
    app.json = AppJSONProvider(app)
    app.config["DATABASE_URL"] = database_url  # None -> resolved from the environment per request

    def _db():
        return get_connection(app.config["DATABASE_URL"])

    # ------------------------------------------------------------------ cross-cutting concerns
    @app.after_request
    def add_cache_headers(response):
        """Let the Vercel CDN cache successful, read-only API responses.

        The dataset only changes when the loader runs, and a redeploy invalidates the cache,
        so identical filter combinations are computed once and then served instantly.
        """
        if (
            API_CACHE_SECONDS > 0
            and request.method == "GET"
            and request.path.startswith("/api/")
            and request.path not in _NO_CACHE_PATHS
            and response.status_code == 200
        ):
            response.headers["Cache-Control"] = (
                f"public, max-age=60, s-maxage={API_CACHE_SECONDS}, "
                f"stale-while-revalidate={API_CACHE_SECONDS * 24}"
            )
        elif request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.errorhandler(DatabaseNotConfigured)
    def handle_not_configured(exc):
        return jsonify({"error": "database_not_configured", "detail": str(exc)}), 503

    @app.errorhandler(psycopg.errors.QueryCanceled)
    def handle_timeout(exc):
        return jsonify({
            "error": "query_timeout",
            "detail": "The query took too long. Try narrowing the filters.",
        }), 504

    @app.errorhandler(psycopg.errors.UndefinedTable)
    def handle_empty_database(exc):
        logger.error("Database has no tables: %s", exc)
        return jsonify({
            "error": "database_empty",
            "detail": "No data loaded yet. Run scripts/load_data.py (docs/DEPLOYMENT.md, step 3).",
        }), 503

    @app.errorhandler(psycopg.errors.InsufficientPrivilege)
    def handle_permissions(exc):
        logger.error("Database permission problem: %s", exc)
        return jsonify({
            "error": "database_permissions",
            "detail": "The database user cannot read the tables. Check the read-only role setup.",
        }), 503

    @app.errorhandler(psycopg.OperationalError)
    def handle_db_unavailable(exc):
        # The full driver message goes to the server log only; visitors get a short, safe
        # classification so the cause can be found without exposing connection details.
        logger.error("Database unavailable: %s", exc)
        error, detail = classify_connection_error(str(exc))
        return jsonify({"error": error, "detail": detail}), 503

    @app.errorhandler(Exception)
    def handle_unexpected(exc):
        # Let Flask handle HTTP errors (404, 405, ...) normally.
        from werkzeug.exceptions import HTTPException

        if isinstance(exc, HTTPException):
            return exc
        logger.exception("Unhandled error on %s", request.path)
        return jsonify({"error": "internal_error"}), 500

    # ------------------------------------------------------------------ pages
    @app.route("/")
    def index():
        # On Vercel the CDN serves public/index.html before this route is reached.
        # Locally (and as a fallback) serve or redirect to it.
        if (PUBLIC_DIR / "index.html").exists():
            return send_from_directory(str(PUBLIC_DIR), "index.html")
        return redirect("/index.html")

    # ------------------------------------------------------------------ reference data
    @app.route("/api/health")
    def health():
        with _db() as conn:
            run = conn.execute(
                "SELECT valid_rows FROM etl_runs ORDER BY run_id DESC LIMIT 1"
            ).fetchone()
            if run:
                trip_count = run["valid_rows"]
            else:
                trip_count = conn.execute("SELECT COUNT(*) AS n FROM trips").fetchone()["n"]
            zone_count = conn.execute("SELECT COUNT(*) AS n FROM zones").fetchone()["n"]
        return jsonify({
            "status": "ok",
            "trip_count": trip_count,
            "zone_count": zone_count,
            "database": "PostgreSQL",
        })

    @app.route("/api/metadata")
    def metadata():
        """Return reference dimensions (zones, boroughs, vendors, periods) for filter dropdowns."""
        with _db() as conn:
            zones = conn.execute(
                "SELECT zone_id, zone_name, borough, center_lat, center_lon "
                "FROM zones ORDER BY zone_id"
            ).fetchall()
            vendors = conn.execute(
                "SELECT vendor_id, vendor_name, description FROM vendors ORDER BY vendor_id"
            ).fetchall()
        boroughs = sorted({z["borough"] for z in zones})
        periods = ["Late Night", "Morning Rush", "Midday", "Evening Rush", "Night"]
        return jsonify({
            "zones": zones,
            "boroughs": boroughs,
            "vendors": vendors,
            "periods": periods,
        })

    # ------------------------------------------------------------------ analytics
    @app.route("/api/summary")
    def summary():
        """Return filtered KPI metrics and peak-hour summary."""
        where_sql, params = build_trip_filters(request.args)
        with _db() as conn:
            row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_trips,
                    {rnd('AVG(t.trip_duration_sec)', 1)} AS avg_duration_sec,
                    {rnd('AVG(t.distance_km)', 2)} AS avg_distance_km,
                    {rnd('AVG(t.avg_speed_kmh)', 2)} AS avg_speed_kmh,
                    {rnd('AVG(t.sec_per_km)', 1)} AS avg_sec_per_km,
                    {rnd('AVG(t.estimated_fare_usd)', 2)} AS avg_fare_usd,
                    {rnd('SUM(t.distance_km)', 1)} AS total_distance_km
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                """,
                params,
            ).fetchone()

            peak_row = conn.execute(
                f"""
                SELECT ts.hour_of_day, COUNT(*) AS cnt
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                GROUP BY ts.hour_of_day
                ORDER BY cnt DESC, ts.hour_of_day ASC
                LIMIT 1
                """,
                params,
            ).fetchone()

        data = dict(row) if row else {}
        data["peak_hour"] = peak_row["hour_of_day"] if peak_row else None
        data["peak_hour_trips"] = peak_row["cnt"] if peak_row else 0
        return jsonify(data)

    @app.route("/api/analytics/hourly")
    def analytics_hourly():
        """Return 24-hour mobility rhythm (volume, avg speed, avg duration, congestion)."""
        where_sql, params = build_trip_filters(request.args)
        with _db() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    ts.hour_of_day AS hour,
                    ts.period_label AS period,
                    COUNT(*) AS trip_count,
                    {rnd('AVG(t.avg_speed_kmh)', 2)} AS avg_speed_kmh,
                    {rnd('AVG(t.trip_duration_sec) / 60.0', 2)} AS avg_duration_min,
                    {rnd('AVG(t.distance_km)', 2)} AS avg_distance_km,
                    {rnd('AVG(t.sec_per_km)', 1)} AS avg_sec_per_km,
                    {rnd('AVG(t.estimated_fare_usd)', 2)} AS avg_fare_usd
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                GROUP BY ts.hour_of_day, ts.period_label
                ORDER BY ts.hour_of_day ASC
                """,
                params,
            ).fetchall()
        return jsonify({"hourly": rows})

    @app.route("/api/analytics/zones")
    def analytics_zones():
        """Return pickup demand, average speed, and congestion per NYC zone."""
        where_sql, params = build_trip_filters(request.args)
        with _db() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    pz.zone_id,
                    pz.zone_name,
                    pz.borough,
                    pz.center_lat,
                    pz.center_lon,
                    agg.pickup_count,
                    agg.avg_speed_kmh,
                    agg.avg_distance_km,
                    agg.avg_duration_min,
                    agg.avg_sec_per_km,
                    agg.avg_fare_usd
                FROM (
                    SELECT
                        t.pickup_zone_id,
                        COUNT(*) AS pickup_count,
                        {rnd('AVG(t.avg_speed_kmh)', 2)} AS avg_speed_kmh,
                        {rnd('AVG(t.distance_km)', 2)} AS avg_distance_km,
                        {rnd('AVG(t.trip_duration_sec) / 60.0', 2)} AS avg_duration_min,
                        {rnd('AVG(t.sec_per_km)', 1)} AS avg_sec_per_km,
                        {rnd('AVG(t.estimated_fare_usd)', 2)} AS avg_fare_usd
                    {BASE_TRIP_JOINS}
                    WHERE {where_sql}
                    GROUP BY t.pickup_zone_id
                ) agg
                JOIN zones pz ON agg.pickup_zone_id = pz.zone_id
                """,
                params,
            ).fetchall()
        # Ranked using our custom Merge Sort implementation
        ranked_zones = merge_sort(rows, key_fn=lambda z: z["pickup_count"], reverse=True)
        return jsonify({"zones": ranked_zones})

    @app.route("/api/analytics/top-routes")
    def analytics_top_routes():
        """Return Top-K Origin-Destination corridors using the custom MinHeap Top-K algorithm."""
        where_sql, params = build_trip_filters(request.args)
        k = min(max(request.args.get("k", default=8, type=int), 1), 25)
        rank_by = (request.args.get("rank_by") or "trip_count").strip()
        valid_metrics = {"trip_count", "avg_sec_per_km", "avg_distance_km", "avg_fare_usd"}
        if rank_by not in valid_metrics:
            rank_by = "trip_count"

        with _db() as conn:
            # Aggregate on the small integer zone ids first, then attach zone names/centroids to the
            # (at most 196) result rows. Grouping on the joined text columns instead makes Postgres
            # sort all ~1.4M joined rows, which is roughly 10x slower.
            corridors = conn.execute(
                f"""
                SELECT
                    pz.zone_id AS pickup_zone_id,
                    pz.zone_name AS pickup_zone,
                    pz.center_lat AS pickup_lat,
                    pz.center_lon AS pickup_lon,
                    dz.zone_id AS dropoff_zone_id,
                    dz.zone_name AS dropoff_zone,
                    dz.center_lat AS dropoff_lat,
                    dz.center_lon AS dropoff_lon,
                    agg.trip_count,
                    agg.avg_speed_kmh,
                    agg.avg_distance_km,
                    agg.avg_duration_min,
                    agg.avg_sec_per_km,
                    agg.avg_fare_usd
                FROM (
                    SELECT
                        t.pickup_zone_id,
                        t.dropoff_zone_id,
                        COUNT(*) AS trip_count,
                        {rnd('AVG(t.avg_speed_kmh)', 2)} AS avg_speed_kmh,
                        {rnd('AVG(t.distance_km)', 2)} AS avg_distance_km,
                        {rnd('AVG(t.trip_duration_sec) / 60.0', 2)} AS avg_duration_min,
                        {rnd('AVG(t.sec_per_km)', 1)} AS avg_sec_per_km,
                        {rnd('AVG(t.estimated_fare_usd)', 2)} AS avg_fare_usd
                    {BASE_TRIP_JOINS}
                    WHERE {where_sql}
                    GROUP BY t.pickup_zone_id, t.dropoff_zone_id
                    HAVING COUNT(*) >= 5
                ) agg
                JOIN zones pz ON agg.pickup_zone_id = pz.zone_id
                JOIN zones dz ON agg.dropoff_zone_id = dz.zone_id
                """,
                params,
            ).fetchall()

        # Custom O(N log K) MinHeap Top-K extraction (no built-in heapq/sort)
        top_routes = top_k_by_key(
            corridors,
            k=k,
            key_fn=lambda item: float(item[rank_by]),
        )
        return jsonify({
            "algorithm": "Custom Binary MinHeap Top-K (O(N log K))",
            "rank_by": rank_by,
            "k": k,
            "total_corridors_evaluated": len(corridors),
            "routes": top_routes,
        })

    @app.route("/api/analytics/anomalies")
    def analytics_anomalies():
        """Detect extreme congestion or speed anomalies using custom MergeSort + IQR."""
        where_sql, params = build_trip_filters(request.args)
        metric = (request.args.get("metric") or "sec_per_km").strip()
        if metric not in {"sec_per_km", "avg_speed_kmh", "trip_duration_sec"}:
            metric = "sec_per_km"
        sample_limit = min(max(request.args.get("sample_limit", default=5000, type=int), 100), 15000)
        top_n = min(max(request.args.get("top_n", default=15, type=int), 5), 50)

        with _db() as conn:
            # ORDER BY trip_id gives a stable, repeatable sample. Trip ids are effectively random
            # with respect to time, zone and speed, so this is representative, and Postgres can
            # walk the primary-key index and stop after `sample_limit` rows instead of sorting.
            trips = conn.execute(
                f"""
                SELECT
                    t.trip_id,
                    t.pickup_datetime,
                    pz.zone_name AS pickup_zone,
                    dz.zone_name AS dropoff_zone,
                    t.trip_duration_sec,
                    t.distance_km,
                    t.avg_speed_kmh,
                    t.sec_per_km,
                    t.estimated_fare_usd,
                    ts.period_label
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                ORDER BY t.trip_id
                LIMIT %s
                """,
                params + [sample_limit],
            ).fetchall()

        report = detect_iqr_anomalies(
            trips,
            metric_key=metric,
            multiplier=1.5,
            top_n=top_n,
        )
        report["algorithm"] = "Custom Merge Sort (O(N log N)) + Tukey IQR + MinHeap Top-K"
        return jsonify(report)

    @app.route("/api/analytics/distributions")
    def analytics_distributions():
        """Return speed histogram and period-of-day breakdown for charts."""
        where_sql, params = build_trip_filters(request.args)
        with _db() as conn:
            period_rows = conn.execute(
                f"""
                SELECT
                    ts.period_label,
                    COUNT(*) AS trip_count,
                    {rnd('AVG(t.avg_speed_kmh)', 2)} AS avg_speed_kmh,
                    {rnd('AVG(t.sec_per_km)', 1)} AS avg_sec_per_km,
                    {rnd('AVG(t.estimated_fare_usd)', 2)} AS avg_fare_usd
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                GROUP BY ts.period_label
                """,
                params,
            ).fetchall()

            speed_rows = conn.execute(
                f"""
                SELECT
                    CASE
                        WHEN t.avg_speed_kmh < 8 THEN '0-8 km/h (Gridlock)'
                        WHEN t.avg_speed_kmh < 15 THEN '8-15 km/h (Slow)'
                        WHEN t.avg_speed_kmh < 25 THEN '15-25 km/h (Moderate)'
                        WHEN t.avg_speed_kmh < 40 THEN '25-40 km/h (Fast)'
                        ELSE '40+ km/h (Express)'
                    END AS speed_bucket,
                    COUNT(*) AS trip_count
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                GROUP BY speed_bucket
                """,
                params,
            ).fetchall()

        return jsonify({"by_period": period_rows, "speed_buckets": speed_rows})

    @app.route("/api/analytics/heatmap")
    def analytics_heatmap():
        """Return the 7-day x 24-hour mobility matrix for the congestion/demand heatmap."""
        where_sql, params = build_trip_filters(request.args)
        with _db() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    ts.day_of_week,
                    ts.hour_of_day,
                    COUNT(*) AS trip_count,
                    {rnd('AVG(t.avg_speed_kmh)', 2)} AS avg_speed_kmh,
                    {rnd('AVG(t.sec_per_km)', 1)} AS avg_sec_per_km,
                    {rnd('AVG(t.estimated_fare_usd)', 2)} AS avg_fare_usd
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                GROUP BY ts.day_of_week, ts.hour_of_day
                ORDER BY ts.day_of_week ASC, ts.hour_of_day ASC
                """,
                params,
            ).fetchall()
        return jsonify({"cells": rows})

    @app.route("/api/analytics/comparisons")
    def analytics_comparisons():
        """Return weekday vs weekend hourly curves and the passenger-count breakdown."""
        where_sql, params = build_trip_filters(request.args)
        with _db() as conn:
            daytype_rows = conn.execute(
                f"""
                SELECT
                    ts.is_weekend,
                    ts.hour_of_day AS hour,
                    COUNT(*) AS trip_count,
                    {rnd('AVG(t.avg_speed_kmh)', 2)} AS avg_speed_kmh
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                GROUP BY ts.is_weekend, ts.hour_of_day
                ORDER BY ts.hour_of_day ASC, ts.is_weekend ASC
                """,
                params,
            ).fetchall()

            pax_rows = conn.execute(
                f"""
                SELECT
                    t.passenger_count,
                    COUNT(*) AS trip_count,
                    {rnd('AVG(t.estimated_fare_usd)', 2)} AS avg_fare_usd
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                GROUP BY t.passenger_count
                ORDER BY t.passenger_count ASC
                """,
                params,
            ).fetchall()

        return jsonify({"weekday_vs_weekend": daytype_rows, "passengers": pax_rows})

    @app.route("/api/analytics/estimate-route")
    def analytics_estimate_route():
        """Historical corridor trip duration, speed, and fare estimator."""
        p_zone = request.args.get("pickup_zone_id", type=int)
        d_zone = request.args.get("dropoff_zone_id", type=int)
        hour = request.args.get("hour", default=18, type=int)
        day_type = (request.args.get("day_type") or "weekday").strip().lower()
        is_weekend = 1 if day_type == "weekend" else 0

        if not p_zone or not d_zone:
            return jsonify({"error": "pickup_zone_id and dropoff_zone_id are required"}), 400

        estimate_columns = f"""
            COUNT(*) AS sample_trips,
            {rnd('AVG(t.trip_duration_sec) / 60.0', 1)} AS est_duration_min,
            {rnd('AVG(t.distance_km)', 2)} AS avg_distance_km,
            {rnd('AVG(t.avg_speed_kmh)', 1)} AS est_speed_kmh,
            {rnd('AVG(t.sec_per_km)', 1)} AS est_sec_per_km,
            {rnd('AVG(t.estimated_fare_usd)', 2)} AS est_fare_usd
        """

        with _db() as conn:
            # Specific hour window (+/- 1 hour for a robust sample size)
            h_low = max(0, hour - 1)
            h_high = min(23, hour + 1)
            row = conn.execute(
                f"""
                SELECT {estimate_columns}
                FROM trips t
                JOIN time_slots ts ON t.time_slot_id = ts.time_slot_id
                WHERE t.pickup_zone_id = %s
                  AND t.dropoff_zone_id = %s
                  AND ts.is_weekend = %s
                  AND ts.hour_of_day BETWEEN %s AND %s
                """,
                (p_zone, d_zone, is_weekend, h_low, h_high),
            ).fetchone()

            # Fall back to the all-day corridor average if the hour window has < 5 trips
            fallback_used = False
            if not row or row["sample_trips"] < 5:
                fallback_used = True
                row = conn.execute(
                    f"""
                    SELECT {estimate_columns}
                    FROM trips t
                    WHERE t.pickup_zone_id = %s AND t.dropoff_zone_id = %s
                    """,
                    (p_zone, d_zone),
                ).fetchone()

            best_hour_row = conn.execute(
                f"""
                SELECT ts.hour_of_day AS best_hour,
                       {rnd('AVG(t.avg_speed_kmh)', 1)} AS best_speed_kmh
                FROM trips t
                JOIN time_slots ts ON t.time_slot_id = ts.time_slot_id
                WHERE t.pickup_zone_id = %s AND t.dropoff_zone_id = %s
                GROUP BY ts.hour_of_day
                HAVING COUNT(*) >= 10
                ORDER BY best_speed_kmh DESC, ts.hour_of_day ASC
                LIMIT 1
                """,
                (p_zone, d_zone),
            ).fetchone()

        data = dict(row) if row else {}
        speed = data.get("est_speed_kmh") or 0
        if speed == 0:
            risk = "No Data"
        elif speed < 12:
            risk = "Severe Congestion"
        elif speed < 18:
            risk = "Moderate Traffic"
        else:
            risk = "Free Flowing"

        data["congestion_risk"] = risk
        data["fallback_all_day"] = fallback_used
        data["best_hour"] = best_hour_row["best_hour"] if best_hour_row else None
        data["best_speed_kmh"] = best_hour_row["best_speed_kmh"] if best_hour_row else None
        return jsonify(data)

    # ------------------------------------------------------------------ trip explorer
    @app.route("/api/trips/export")
    def export_trips_csv():
        """Download up to 5,000 filtered trips as a CSV file."""
        where_sql, params = build_trip_filters(request.args)
        with _db() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    t.trip_id,
                    t.pickup_datetime,
                    t.dropoff_datetime,
                    v.vendor_name,
                    pz.zone_name AS pickup_zone,
                    pz.borough AS pickup_borough,
                    dz.zone_name AS dropoff_zone,
                    dz.borough AS dropoff_borough,
                    t.passenger_count,
                    t.trip_duration_sec,
                    t.distance_km,
                    t.avg_speed_kmh,
                    t.sec_per_km,
                    t.estimated_fare_usd,
                    ts.period_label
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                ORDER BY t.pickup_datetime DESC, t.trip_id
                LIMIT 5000
                """,
                params,
            ).fetchall()

        output = io.StringIO()
        writer = csv.writer(output)
        headers = [
            "trip_id", "pickup_datetime", "dropoff_datetime", "vendor_name",
            "pickup_zone", "pickup_borough", "dropoff_zone", "dropoff_borough",
            "passenger_count", "trip_duration_sec", "distance_km",
            "avg_speed_kmh", "sec_per_km", "estimated_fare_usd", "period_label",
        ]
        writer.writerow(headers)
        for r in rows:
            writer.writerow([r[h] for h in headers])

        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=nyc_taxi_filtered_trips.csv"},
        )

    @app.route("/api/trips")
    def list_trips():
        """Paginated, filterable, sortable trip explorer endpoint."""
        where_sql, params = build_trip_filters(request.args)
        page = max(request.args.get("page", default=1, type=int), 1)
        page_size = min(max(request.args.get("page_size", default=20, type=int), 5), 100)
        sort_by = (request.args.get("sort_by") or "pickup_datetime").strip()
        sort_dir = (request.args.get("sort_dir") or "desc").strip().lower()

        allowed_sorts = {
            "pickup_datetime": "t.pickup_datetime",
            "trip_duration_sec": "t.trip_duration_sec",
            "distance_km": "t.distance_km",
            "avg_speed_kmh": "t.avg_speed_kmh",
            "sec_per_km": "t.sec_per_km",
            "estimated_fare_usd": "t.estimated_fare_usd",
            "passenger_count": "t.passenger_count",
        }
        order_col = allowed_sorts.get(sort_by, "t.pickup_datetime")
        order_dir = "ASC" if sort_dir == "asc" else "DESC"
        offset = (page - 1) * page_size

        with _db() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) AS n {BASE_TRIP_JOINS} WHERE {where_sql}",
                params,
            ).fetchone()["n"]

            # trip_id tiebreaker keeps pagination stable when many rows share the sort value.
            rows = conn.execute(
                f"""
                SELECT
                    t.trip_id,
                    t.pickup_datetime,
                    t.dropoff_datetime,
                    v.vendor_name,
                    pz.zone_name AS pickup_zone,
                    pz.borough AS pickup_borough,
                    dz.zone_name AS dropoff_zone,
                    dz.borough AS dropoff_borough,
                    t.passenger_count,
                    t.trip_duration_sec,
                    t.distance_km,
                    t.avg_speed_kmh,
                    t.sec_per_km,
                    t.estimated_fare_usd,
                    ts.period_label,
                    ts.is_weekend
                {BASE_TRIP_JOINS}
                WHERE {where_sql}
                ORDER BY {order_col} {order_dir}, t.trip_id
                LIMIT %s OFFSET %s
                """,
                params + [page_size, offset],
            ).fetchall()

        return jsonify({
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
            "trips": rows,
        })

    @app.route("/api/trips/<trip_id>")
    def trip_detail(trip_id: str):
        """Return full detail for a single trip record."""
        with _db() as conn:
            row = conn.execute(
                f"""
                SELECT
                    t.*,
                    v.vendor_name,
                    pz.zone_name AS pickup_zone,
                    pz.borough AS pickup_borough,
                    dz.zone_name AS dropoff_zone,
                    dz.borough AS dropoff_borough,
                    ts.hour_of_day,
                    ts.day_of_week,
                    ts.is_weekend,
                    ts.period_label
                {BASE_TRIP_JOINS}
                WHERE t.trip_id = %s
                """,
                (trip_id,),
            ).fetchone()
        if not row:
            return jsonify({"error": "Trip not found"}), 404
        return jsonify(row)

    @app.route("/api/etl-report")
    def etl_report():
        """Return the latest ETL cleaning & exclusion transparency report."""
        with _db() as conn:
            row = conn.execute(
                "SELECT run_id, started_at, completed_at, source_file, "
                "total_rows, valid_rows, excluded_rows, summary_json "
                "FROM etl_runs ORDER BY run_id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return jsonify({"status": "no_runs"})
        payload = dict(row)
        payload["details"] = payload.pop("summary_json")  # JSONB arrives already decoded
        return jsonify(payload)

    return app


if __name__ == "__main__":
    app = create_app()
    port = int(os.environ.get("PORT", "5000"))
    print(f"NYC Urban Mobility Dashboard running at http://127.0.0.1:{port}")
    app.run(host="127.0.0.1", port=port, debug=False)

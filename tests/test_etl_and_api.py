"""Tests for ETL cleaning, PostgreSQL loading, and the Flask API.

Database tests need a disposable PostgreSQL database. Point TEST_DATABASE_URL at an EMPTY
throwaway database (for example the docker-compose one). They are skipped when it is unset.
The tests replace the contents of its `trips` table, so never aim them at real data.
"""

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.app import create_app  # noqa: E402
from backend.db import DatabaseNotConfigured, get_connection  # noqa: E402
from backend.etl.cleaner import clean_record  # noqa: E402
from backend.etl.pipeline import run_etl  # noqa: E402
from scripts.generate_sample_data import generate_sample_csv  # noqa: E402

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()

VALID_ROW = {
    "id": "id0001",
    "vendor_id": "2",
    "pickup_datetime": "2016-03-14 08:15:00",
    "dropoff_datetime": "2016-03-14 08:30:00",
    "passenger_count": "2",
    "pickup_longitude": "-73.9857",
    "pickup_latitude": "40.7484",
    "dropoff_longitude": "-73.9566",
    "dropoff_latitude": "40.7736",
    "store_and_fwd_flag": "N",
    "trip_duration": "900",
}


class TestCleaning(unittest.TestCase):
    """Pure unit tests: no database required."""

    def test_clean_record_valid_and_exclusions(self):
        seen = set()
        cleaned, reason = clean_record(VALID_ROW, seen)
        self.assertIsNone(reason)
        self.assertIsNotNone(cleaned)
        self.assertEqual(cleaned[0], "id0001")

        _, dup_reason = clean_record(VALID_ROW, seen)
        self.assertEqual(dup_reason, "duplicate_trip_id")

        bad_coords = dict(VALID_ROW, id="id0002", pickup_latitude="0.0", pickup_longitude="0.0")
        self.assertEqual(clean_record(bad_coords, seen)[1], "coordinates_outside_nyc")

        bad_pax = dict(VALID_ROW, id="id0003", passenger_count="0")
        self.assertEqual(clean_record(bad_pax, seen)[1], "passenger_count_out_of_range")


class TestConnectionStringPriority(unittest.TestCase):
    def test_app_database_url_overrides_integration_managed_variables(self):
        from backend.db import resolve_database_url

        env = {"APP_DATABASE_URL": "postgresql://reader@h/db", "DATABASE_URL": "postgresql://owner@h/db"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(resolve_database_url(), "postgresql://reader@h/db")
        with mock.patch.dict(os.environ, {"DATABASE_URL": "postgresql://owner@h/db"}, clear=True):
            self.assertEqual(resolve_database_url(), "postgresql://owner@h/db")


class TestDatabaseErrorMapping(unittest.TestCase):
    """Each database failure must produce a distinct, actionable JSON error (no database needed)."""

    def _get(self, exc):
        import psycopg  # noqa: F401  (imported here so the class has no hard dependency at import)

        client = create_app(database_url="postgresql://x@localhost/none").test_client()
        with mock.patch("backend.app.get_connection", side_effect=exc):
            return client.get("/api/health")

    def test_empty_database(self):
        import psycopg

        resp = self._get(psycopg.errors.UndefinedTable('relation "etl_runs" does not exist'))
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.get_json()["error"], "database_empty")

    def test_missing_permissions(self):
        import psycopg

        resp = self._get(psycopg.errors.InsufficientPrivilege("permission denied for table trips"))
        self.assertEqual(resp.get_json()["error"], "database_permissions")

    def test_bad_password(self):
        import psycopg

        resp = self._get(psycopg.OperationalError('FATAL: password authentication failed for user "x"'))
        self.assertEqual(resp.get_json()["error"], "database_auth_failed")
        # The raw driver message (which can name the user) must never be echoed to visitors.
        self.assertNotIn('user "x"', resp.get_data(as_text=True))

    def test_unknown_user(self):
        import psycopg

        resp = self._get(psycopg.OperationalError('FATAL: role "nobody" does not exist'))
        self.assertEqual(resp.get_json()["error"], "database_auth_failed")

    def test_bad_host_name(self):
        import psycopg

        resp = self._get(psycopg.OperationalError('could not translate host name "ep-typo" to address'))
        self.assertEqual(resp.get_json()["error"], "database_bad_host")

    def test_bad_database_name(self):
        import psycopg

        resp = self._get(psycopg.OperationalError('FATAL: database "nope" does not exist'))
        self.assertEqual(resp.get_json()["error"], "database_bad_name")

    def test_ssl_required(self):
        import psycopg

        resp = self._get(psycopg.OperationalError("connection is insecure (try using sslmode=require)"))
        self.assertEqual(resp.get_json()["error"], "database_ssl")

    def test_unreachable_database(self):
        import psycopg

        resp = self._get(psycopg.OperationalError("connection timeout expired"))
        self.assertEqual(resp.get_json()["error"], "database_unavailable")


class TestConfigurationErrors(unittest.TestCase):
    def test_missing_database_returns_503_json(self):
        hidden = ("APP_DATABASE_URL", "DATABASE_URL", "POSTGRES_URL")
        env = {k: v for k, v in os.environ.items() if k not in hidden}
        with mock.patch.dict(os.environ, env, clear=True):
            client = create_app().test_client()
            resp = client.get("/api/health")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.get_json()["error"], "database_not_configured")


@unittest.skipUnless(TEST_DATABASE_URL, "set TEST_DATABASE_URL to run PostgreSQL tests")
class TestPostgresPipelineAndApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        csv_path = Path(cls.tmp.name) / "mini_train.csv"
        generate_sample_csv(csv_path, num_rows=600, seed=7)
        cls.summary = run_etl(csv_path, database_url=TEST_DATABASE_URL, reset_trips=True)
        cls.client = create_app(database_url=TEST_DATABASE_URL).test_client()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_pipeline_summary(self):
        self.assertEqual(self.summary["total_rows"], 600)
        self.assertGreater(self.summary["valid_rows"], 500)
        self.assertGreater(self.summary["excluded_rows"], 0)

    def test_reload_replaces_instead_of_duplicating(self):
        csv_path = Path(self.tmp.name) / "again.csv"
        generate_sample_csv(csv_path, num_rows=600, seed=7)
        again = run_etl(csv_path, database_url=TEST_DATABASE_URL, reset_trips=True)
        self.assertEqual(again["valid_rows"], self.summary["valid_rows"])
        health = self.client.get("/api/health").get_json()
        self.assertEqual(health["trip_count"], again["valid_rows"])

    def test_every_endpoint_responds(self):
        for endpoint in [
            "/api/health",
            "/api/metadata",
            "/api/summary",
            "/api/analytics/hourly",
            "/api/analytics/zones",
            "/api/analytics/top-routes?k=5&rank_by=trip_count",
            "/api/analytics/top-routes?k=5&rank_by=avg_sec_per_km",
            "/api/analytics/anomalies?metric=sec_per_km",
            "/api/analytics/anomalies?metric=avg_speed_kmh",
            "/api/analytics/distributions",
            "/api/analytics/heatmap",
            "/api/analytics/comparisons",
            "/api/analytics/estimate-route?pickup_zone_id=1&dropoff_zone_id=12&hour=18&day_type=weekday",
            "/api/trips?page=1&page_size=10&sort_by=avg_speed_kmh&sort_dir=desc",
            "/api/trips/export",
            "/api/etl-report",
        ]:
            resp = self.client.get(endpoint)
            self.assertEqual(resp.status_code, 200, f"{endpoint}: {resp.get_data(as_text=True)[:200]}")

    def test_numbers_stay_numeric_and_datetimes_keep_their_format(self):
        """Postgres returns Decimal/datetime objects; the frontend needs plain numbers and strings."""
        summary = self.client.get("/api/summary").get_json()
        for key in ("total_trips", "avg_speed_kmh", "avg_distance_km", "avg_sec_per_km", "avg_fare_usd"):
            self.assertIsInstance(summary[key], (int, float), key)

        hourly = self.client.get("/api/analytics/hourly").get_json()["hourly"]
        self.assertTrue(hourly)
        self.assertIsInstance(hourly[0]["avg_speed_kmh"], (int, float))

        comparisons = self.client.get("/api/analytics/comparisons").get_json()
        # dashboard.js compares is_weekend with `=== 0`, so it must stay an integer.
        self.assertIn(comparisons["weekday_vs_weekend"][0]["is_weekend"], (0, 1))

        trip = self.client.get("/api/trips?page=1&page_size=5").get_json()["trips"][0]
        self.assertRegex(trip["pickup_datetime"], r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertIsInstance(trip["distance_km"], float)

    def test_trip_detail_and_missing_trip(self):
        first_id = self.client.get("/api/trips?page=1&page_size=5").get_json()["trips"][0]["trip_id"]
        self.assertEqual(self.client.get(f"/api/trips/{first_id}").status_code, 200)
        self.assertEqual(self.client.get("/api/trips/does-not-exist").status_code, 404)

    def test_filters_narrow_results(self):
        total = self.client.get("/api/summary").get_json()["total_trips"]
        queens = self.client.get("/api/summary?borough=Queens").get_json()["total_trips"]
        weekend = self.client.get("/api/summary?day_type=weekend").get_json()["total_trips"]
        self.assertLess(queens, total)
        self.assertLess(weekend, total)
        self.assertEqual(self.client.get("/api/summary?min_distance=100000").get_json()["total_trips"], 0)

    def test_filter_values_are_parameterized(self):
        evil = "Queens'; DROP TABLE trips; --"
        resp = self.client.get("/api/summary", query_string={"borough": evil})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["total_trips"], 0)
        self.assertGreater(self.client.get("/api/summary").get_json()["total_trips"], 0)

    def test_bad_numeric_filters_are_ignored(self):
        total = self.client.get("/api/summary").get_json()["total_trips"]
        for bad in ("nan", "inf", "abc"):
            got = self.client.get("/api/summary", query_string={"min_distance": bad}).get_json()
            self.assertEqual(got["total_trips"], total, bad)

    def test_estimator_requires_zones(self):
        self.assertEqual(self.client.get("/api/analytics/estimate-route").status_code, 400)

    def test_api_connections_are_read_only(self):
        import psycopg

        with get_connection(TEST_DATABASE_URL) as conn:
            with self.assertRaises(psycopg.errors.ReadOnlySqlTransaction):
                conn.execute("DELETE FROM trips")

    def test_pagination_is_stable_with_ties(self):
        """Sorting on a low-cardinality column must not repeat or skip rows across pages."""
        seen = []
        for page in (1, 2, 3):
            data = self.client.get(
                f"/api/trips?page={page}&page_size=20&sort_by=passenger_count&sort_dir=desc"
            ).get_json()
            seen.extend(t["trip_id"] for t in data["trips"])
        self.assertEqual(len(seen), len(set(seen)))


if __name__ == "__main__":
    unittest.main()

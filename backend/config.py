"""Central configuration for the NYC Urban Mobility application."""

from pathlib import Path
import os

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATABASE_DIR = PROJECT_ROOT / "database"
DATA_DIR = PROJECT_ROOT / "data"
LOGS_DIR = PROJECT_ROOT / "logs"
PUBLIC_DIR = PROJECT_ROOT / "public"

SCHEMA_PATH = DATABASE_DIR / "schema.sql"
EXCLUDED_LOG_PATH = LOGS_DIR / "excluded_records.jsonl"
CLEANING_REPORT_PATH = LOGS_DIR / "cleaning_report.json"

# Environment variables that may hold the Postgres connection string, in priority order.
# `APP_DATABASE_URL` is an optional override for the website (for example the read-only role's
# URL), useful because Vercel's Neon integration manages `DATABASE_URL` itself.
# `DATABASE_URL` is what the integration injects (pooled connection).
# The *_UNPOOLED variant is a direct connection, preferred for bulk loading.
APP_DB_ENV_VARS = ("APP_DATABASE_URL", "DATABASE_URL", "POSTGRES_URL")
LOADER_DB_ENV_VARS = ("DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING", "DATABASE_URL", "POSTGRES_URL")

# Per-request safety limits for the public API.
STATEMENT_TIMEOUT_MS = int(os.environ.get("STATEMENT_TIMEOUT_MS", "25000"))
CONNECT_TIMEOUT_S = int(os.environ.get("DB_CONNECT_TIMEOUT_S", "10"))

# The dataset is static between loads, so analytics responses can be cached on the CDN.
# Set API_CACHE_SECONDS=0 to disable (local development default).
API_CACHE_SECONDS = int(os.environ.get("API_CACHE_SECONDS", "0"))

# Geographic bounding box for New York City (+ airports)
NYC_LAT_MIN = 40.4774
NYC_LAT_MAX = 40.9176
NYC_LON_MIN = -74.2591
NYC_LON_MAX = -73.7004

# Cleaning thresholds (justified in documentation)
MIN_DURATION_SEC = 30          # Trips < 30s are typically immediate cancellations
MAX_DURATION_SEC = 14400       # Trips > 4 hours are meter-left-on anomalies
MIN_DISTANCE_KM = 0.1          # Sub-100m trips are stationary GPS jitter
MAX_DISTANCE_KM = 120.0        # Beyond metro-area range
MIN_SPEED_KMH = 1.0            # Effectively parked
MAX_SPEED_KMH = 120.0          # Unrealistic average speed for NYC streets/highways
MIN_PASSENGERS = 1
MAX_PASSENGERS = 6

# Canonical NYC Mobility Zones (centroid-based nearest-hub mapping)
NYC_ZONES = [
    (1,  "Midtown Manhattan",  "Manhattan",     40.7549, -73.9840),
    (2,  "Lower Manhattan",    "Manhattan",     40.7128, -74.0060),
    (3,  "Upper East Side",    "Manhattan",     40.7736, -73.9566),
    (4,  "Upper West Side",    "Manhattan",     40.7870, -73.9754),
    (5,  "Harlem & Upper Man", "Manhattan",     40.8116, -73.9465),
    (6,  "Downtown Brooklyn",  "Brooklyn",      40.6928, -73.9903),
    (7,  "Williamsburg",       "Brooklyn",      40.7081, -73.9571),
    (8,  "South Brooklyn",     "Brooklyn",      40.6300, -73.9500),
    (9,  "Long Island City",   "Queens",        40.7447, -73.9485),
    (10, "Astoria & Queens",   "Queens",        40.7644, -73.9235),
    (11, "LaGuardia Airport",  "Queens",        40.7769, -73.8740),
    (12, "JFK Airport",        "Queens",        40.6413, -73.7781),
    (13, "The Bronx",          "Bronx",         40.8448, -73.8648),
    (14, "Staten Island",      "Staten Island", 40.5795, -74.1502),
]

VENDORS = [
    (1, "Creative Mobile Technologies", "CMT TPEP Provider"),
    (2, "VeriFone Inc.",                "VTS TPEP Provider"),
]

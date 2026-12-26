"""PostgreSQL connection management, schema initialization, and dimension seeding.

Design notes for serverless (Vercel):
  * Connections are opened per request and closed immediately. Serverless instances freeze
    between requests, so a long-lived pool would hold connections the server has already
    dropped. Point DATABASE_URL at a *pooled* endpoint (e.g. Neon's `-pooler` host) so this
    stays cheap.
  * Web requests run in READ ONLY transactions with a statement timeout, so a bad query can
    neither modify data nor run away with the database.
  * Prepared statements are disabled (`prepare_threshold=None`) because transaction-mode
    poolers do not support them reliably.
"""

from contextlib import contextmanager
import os
from typing import Iterator, Optional, Sequence

import psycopg
from psycopg.rows import dict_row

from backend.config import (
    APP_DB_ENV_VARS,
    CONNECT_TIMEOUT_S,
    NYC_ZONES,
    SCHEMA_PATH,
    STATEMENT_TIMEOUT_MS,
    VENDORS,
)


class DatabaseNotConfigured(RuntimeError):
    """Raised when no Postgres connection string is available in the environment."""


def get_period_label(hour: int) -> str:
    """Map hour of day (0-23) to a semantic urban mobility time period."""
    if 0 <= hour <= 5:
        return "Late Night"
    if 6 <= hour <= 9:
        return "Morning Rush"
    if 10 <= hour <= 15:
        return "Midday"
    if 16 <= hour <= 19:
        return "Evening Rush"
    return "Night"


def resolve_database_url(
    explicit: Optional[str] = None,
    env_vars: Sequence[str] = APP_DB_ENV_VARS,
) -> str:
    """Return the connection string: an explicit value first, then the first env var that is set."""
    if explicit:
        return explicit
    for name in env_vars:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    raise DatabaseNotConfigured(
        "No database configured. Set one of: " + ", ".join(env_vars)
    )


@contextmanager
def get_connection(
    database_url: Optional[str] = None,
    *,
    read_only: bool = True,
    statement_timeout_ms: Optional[int] = STATEMENT_TIMEOUT_MS,
) -> Iterator[psycopg.Connection]:
    """Open a short-lived connection that returns rows as dicts.

    Read-only by default. The connection is always closed on exit; an open transaction is
    rolled back, which for a read-only request is exactly what we want.
    """
    url = resolve_database_url(database_url)
    conn = psycopg.connect(
        url,
        row_factory=dict_row,
        connect_timeout=CONNECT_TIMEOUT_S,
        prepare_threshold=None,
        # TCP keepalives stop long bulk loads from being dropped by idle-connection reapers.
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
    )
    try:
        if read_only:
            conn.read_only = True
        if statement_timeout_ms:
            # SET LOCAL lives only for the current transaction, so it also works through
            # transaction-mode poolers (which reject connection-level startup options).
            conn.execute(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
        yield conn
    finally:
        conn.close()


def init_database(database_url: Optional[str] = None) -> None:
    """Create tables/indexes (idempotent) and seed the dimension tables."""
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")

    time_slot_rows = []
    for day_of_week in range(7):
        is_weekend = 1 if day_of_week >= 5 else 0
        for hour in range(24):
            slot_id = day_of_week * 24 + hour + 1
            time_slot_rows.append(
                (slot_id, hour, day_of_week, is_weekend, get_period_label(hour))
            )

    with get_connection(database_url, read_only=False, statement_timeout_ms=None) as conn:
        conn.execute(schema_sql)
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO vendors (vendor_id, vendor_name, description) "
                "VALUES (%s, %s, %s) ON CONFLICT (vendor_id) DO NOTHING",
                VENDORS,
            )
            cur.executemany(
                "INSERT INTO zones (zone_id, zone_name, borough, center_lat, center_lon) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (zone_id) DO NOTHING",
                NYC_ZONES,
            )
            cur.executemany(
                "INSERT INTO time_slots "
                "(time_slot_id, hour_of_day, day_of_week, is_weekend, period_label) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (time_slot_id) DO NOTHING",
                time_slot_rows,
            )
        conn.commit()

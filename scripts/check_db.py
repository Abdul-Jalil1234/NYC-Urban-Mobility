#!/usr/bin/env python3
"""Check a database connection string from your own computer and print the exact result.

Use it to debug "database unavailable" on the deployed site: test the SAME connection string
you put in Vercel and read the real error message.

    python scripts/check_db.py                      # uses APP_DATABASE_URL, then DATABASE_URL (or .env)
    python scripts/check_db.py --db-url "postgresql://..."

It never prints the password.
"""

import argparse
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import psycopg  # noqa: E402

from backend.config import APP_DB_ENV_VARS  # noqa: E402
from backend.db import DatabaseNotConfigured, resolve_database_url  # noqa: E402


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main() -> int:
    _load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Test a PostgreSQL connection string.")
    parser.add_argument("--db-url", default=None)
    args = parser.parse_args()

    try:
        url = resolve_database_url(args.db_url, APP_DB_ENV_VARS)
    except DatabaseNotConfigured as exc:
        print(f"[FAIL] {exc}")
        return 1

    parts = urlsplit(url)
    print(f"Host:      {parts.hostname}")
    print(f"Port:      {parts.port or 5432}")
    print(f"Database:  {parts.path.lstrip('/') or '(none)'}")
    print(f"User:      {parts.username}")
    print(f"SSL mode:  {'sslmode=require' if 'sslmode=require' in url else 'NOT set (Neon needs ?sslmode=require)'}")
    print(f"Pooled:    {'yes' if parts.hostname and '-pooler' in parts.hostname else 'no (direct connection)'}")
    print()

    try:
        with psycopg.connect(url, connect_timeout=15) as conn:
            who = conn.execute("SELECT current_user, version()").fetchone()
            print(f"[OK] Connected as {who[0]}")
            print(f"     {who[1].split(',')[0]}")

            tables = [r[0] for r in conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' ORDER BY 1"
            ).fetchall()]
            print(f"     Tables: {', '.join(tables) if tables else '(none yet: run scripts/load_data.py)'}")

            for table in ("trips", "etl_runs"):
                if table in tables:
                    try:
                        count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        print(f"     {table}: {count:,} rows readable")
                    except psycopg.errors.InsufficientPrivilege:
                        print(f"[FAIL] {table}: permission denied. Re-run the GRANT lines in database/readonly_role.sql")
                        conn.rollback()

            can_write = conn.execute(
                "SELECT has_table_privilege(current_user, 'public.trips', 'DELETE')"
            ).fetchone()[0] if "trips" in tables else None
            if can_write is not None:
                print(f"     Can delete trips: {'YES (owner/admin credentials)' if can_write else 'no (read-only, as the website should be)'}")
    except psycopg.Error as exc:
        print(f"[FAIL] {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

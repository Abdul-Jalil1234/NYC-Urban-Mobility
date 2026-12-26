#!/usr/bin/env python3
"""CLI tool to clean and load the raw NYC Taxi train.zip / train.csv dataset into PostgreSQL.

Run this ONCE from your own machine against your hosted database (for example Neon), then
deploy the website. The deployed site only reads from the database.

Connection string precedence:
  1. --db-url
  2. DATABASE_URL_UNPOOLED   (direct connection, best for bulk loads)
  3. DATABASE_URL
"""

import argparse
import json
from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from backend.config import LOADER_DB_ENV_VARS  # noqa: E402
from backend.db import DatabaseNotConfigured, resolve_database_url  # noqa: E402
from backend.etl.pipeline import run_etl  # noqa: E402


def _load_dotenv(path: Path) -> None:
    """Minimal .env reader so a local `.env` file works without extra dependencies."""
    import os

    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main() -> None:
    _load_dotenv(PROJECT_ROOT / ".env")

    parser = argparse.ArgumentParser(
        description="Clean and load the raw NYC Taxi Trip dataset (train.zip or train.csv) into PostgreSQL."
    )
    parser.add_argument("--input", "-i", type=Path, required=True,
                        help="Path to raw train.zip or train.csv")
    parser.add_argument("--db-url", default=None,
                        help="PostgreSQL connection string (default: from environment / .env)")
    parser.add_argument("--limit", "-n", type=int, default=None,
                        help="Optional max number of raw rows to process (omit for the full dataset)")
    args = parser.parse_args()

    try:
        url = resolve_database_url(args.db_url, LOADER_DB_ENV_VARS)
    except DatabaseNotConfigured as exc:
        sys.exit(f"[ETL] {exc}\n      Pass --db-url or set it in your environment / .env file.")

    host = url.split("@")[-1].split("/")[0] if "@" in url else "(unknown host)"
    print(f"[ETL] Loading {args.input} -> {host}")
    print("[ETL] This replaces any existing trips and runs as a single all-or-nothing transaction.")

    def show_progress(total: int, valid: int) -> None:
        print(f"[ETL]   read {total:>9,} rows | kept {valid:>9,}", flush=True)

    t0 = time.perf_counter()
    summary = run_etl(
        source_path=args.input,
        database_url=url,
        limit=args.limit,
        reset_trips=True,
        progress=show_progress,
    )
    elapsed = time.perf_counter() - t0
    print(f"[ETL] Completed in {elapsed:.1f}s")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

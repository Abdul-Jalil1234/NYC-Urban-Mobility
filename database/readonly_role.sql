-- Optional but recommended: a least-privilege role for the public website.
--
-- The deployed API only ever READS data. Giving it a SELECT-only role means a bug (or an
-- injection attempt) can never modify or delete the dataset. Keep the owner credentials for
-- the loader script only, and put the read-only role's connection string in Vercel.
--
-- Run once, as the database owner, AFTER the first data load (so the tables exist).
-- Replace CHANGE_ME_STRONG_PASSWORD before running, but do it in the database console's SQL editor,
-- NOT in this file. This repository is public: a password saved here is visible to everyone and
-- stays in the git history even after it is removed.

CREATE ROLE nyc_app_reader LOGIN PASSWORD 'CHANGE_ME_STRONG_PASSWORD';

GRANT USAGE ON SCHEMA public TO nyc_app_reader;
GRANT SELECT ON vendors, zones, time_slots, trips, etl_runs TO nyc_app_reader;

-- Keep the role read-only even if tables are recreated later by the loader.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO nyc_app_reader;

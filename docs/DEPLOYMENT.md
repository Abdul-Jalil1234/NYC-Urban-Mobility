# Deploying to Vercel with a hosted PostgreSQL database

This guide takes you from this repository to a public link where anyone can filter trips and read the analytics. Total time: about 20 minutes, most of it the one-off data load.

**How it fits together**

```
Browser ──► Vercel CDN ──► public/  (dashboard HTML, CSS, JS, images)
                │
                └─► /api/*  ──► Vercel Python function (Flask) ──► PostgreSQL (Neon)
                                   │  read-only queries
                                   └─ responses cached on the CDN
```

The website only **reads** from the database. The data is loaded once from your own computer with `scripts/load_data.py`.

---

## Step 1. Import the repository into Vercel

1. In Vercel, choose **Add New → Project** and import `Abdul-Jalil1234/NYC-Urban-Mobility`.
2. Leave the settings as detected. The framework preset should read **Flask**. There is no build command and no output directory to set.
3. Click **Deploy**. The first deploy succeeds, but the API reports "database not configured" until step 2 is done. That is expected.

## Step 2. Create the database

1. Open your Vercel project, go to **Storage**, choose **Create Database**, and pick **Neon (Postgres)**. The free plan is enough: the full dataset takes roughly 300 MB.
2. Connect it to the project for **Production** (and Preview if you want). Vercel adds the connection variables to your project automatically, including:
   - `DATABASE_URL`: the pooled connection the website uses
   - `DATABASE_URL_UNPOOLED`: the direct connection the loader prefers
3. Any other PostgreSQL provider works too (Supabase, Railway, and so on). Just set `DATABASE_URL` yourself in **Settings → Environment Variables**.

## Step 3. Load the data (once, from your computer)

You need Python 3.10+ and the Kaggle `train.csv` (or `train.zip`) from the NYC Taxi Trip Duration competition.

```bash
git clone https://github.com/Abdul-Jalil1234/NYC-Urban-Mobility.git
cd NYC-Urban-Mobility
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
```

**Windows differences** (use `python` instead of `python3` everywhere in this guide):

| Shell | Create and activate the environment | Copy the env file |
|---|---|---|
| Git Bash | `python -m venv .venv` then `source .venv/Scripts/activate` | `cp .env.example .env` |
| PowerShell | `python -m venv .venv` then `.venv\Scripts\Activate.ps1` | `copy .env.example .env` |
| cmd | `python -m venv .venv` then `.venv\Scripts\activate.bat` | `copy .env.example .env` |

Windows virtual environments use a `Scripts` folder, not `bin`. If `python` opens the Microsoft Store, install Python 3.10+ from python.org and tick "Add to PATH". When you pass the dataset path, forward slashes in quotes work everywhere, for example `--input "C:/Users/you/Downloads/train.csv"`.

Open `.env` and paste your connection strings (copy them from Vercel: **Storage → your database → .env.local** tab, or from the Neon console). Then run:

```bash
python3 scripts/load_data.py --input path/to/train.csv
```

What to expect:

- It prints progress every 100,000 rows and finishes in a few minutes. The cleaning rules and exclusion counts are saved in the database and shown in the dashboard's **Data Quality Report**.
- It runs as **one all-or-nothing transaction**. If your connection drops halfway, nothing is changed. Just run it again.
- Running it again later **replaces** the data. While a reload is running, the live site can briefly be slow. Do reloads at a quiet time.
- To try a small load first, add `--limit 100000`.

Check the result in the database console:

```sql
SELECT COUNT(*) FROM trips;
SELECT pg_size_pretty(pg_database_size(current_database()));
```

## Step 4. Production settings

In Vercel, open **Settings → Environment Variables** and add:

| Variable | Value | Why |
|---|---|---|
| `API_CACHE_SECONDS` | `3600` | The data never changes between loads, so the CDN can serve repeated queries instantly and the database rarely wakes up. |

Then **redeploy** (Deployments → the latest one → Redeploy). A redeploy also clears the CDN cache, so do it after every data reload.

## Step 5. Verify

Open `https://<your-project>.vercel.app/api/health`. You should see something like:

```json
{"status": "ok", "trip_count": 1384476, "zone_count": 14, "database": "PostgreSQL"}
```

Then open the site root and check that the charts, heatmap and trip table fill in. The first request after a quiet period can take a few extra seconds while the free database wakes up. The dashboard retries automatically.

## Recommended hardening (5 minutes)

The website never writes data, so give it a database user that cannot. Do this **after** the first load, because the tables must exist first.

1. **Create the user.** Copy the contents of `database/readonly_role.sql` into the Neon **SQL Editor**. There, replace `CHANGE_ME_STRONG_PASSWORD` with a long random password (letters and digits only, so you never have to URL-encode it) and run it. **Do not save the real password into the file or commit it.** This repository is public, and anything committed stays in the git history.
2. **Build its connection string.** Take your *pooled* URL (the host contains `-pooler`) and change only the user and password:

   ```
   postgresql://nyc_app_reader:YOUR_NEW_PASSWORD@ep-xxxx-pooler.region.aws.neon.tech/neondb?sslmode=require
   ```

   The host and the database name (often `neondb`) stay exactly as they were.
3. **Give it to the website.** In Vercel, **Settings → Environment Variables**, add a new variable named `APP_DATABASE_URL` with that string, for Production. The app uses `APP_DATABASE_URL` first when it exists, so you don't have to touch the `DATABASE_URL` that the Neon integration manages. Redeploy.
4. **Check it.** `/api/health` should still return `ok`. To prove the user is read-only, run `psql "<that connection string>" -c "DELETE FROM trips"` (or use any SQL client). It must fail with "permission denied".

Keep the owner credentials (`DATABASE_URL_UNPOOLED`) only on your computer for the loader. The API also opens every connection in a read-only transaction, so this is a second layer of protection.

Never commit `.env`. It is already in `.gitignore`. If a connection string ever leaks, rotate the password in the Neon console.

## Troubleshooting

**First, test the connection string from your computer.** This prints the exact error, which the website hides from visitors:

```bash
python scripts/check_db.py --db-url "<the exact string you put in Vercel>"
```

It shows the host, database, user and SSL setting it parsed (never the password), whether it can connect, which tables exist, and whether that user can delete data. The website's own log line is in Vercel under **Logs** (filter for `/api/health`).

| Symptom | Likely cause and fix |
|---|---|
| `/api/health` returns `database_not_configured` | `DATABASE_URL` is not set for the environment you are viewing. Check **Settings → Environment Variables** and redeploy. |
| `/api/health` returns `database_unavailable` | The free database is waking up (retry in a few seconds), or the host is unreachable. Run `scripts/check_db.py` with the same string. |
| `database_bad_host` | Typo in the host name of the connection string. Copy it again from the Neon console. |
| `database_bad_name` | The database name at the end of the string does not exist (Neon's default is usually `neondb`). |
| `database_ssl` | The string must end with `?sslmode=require`. |
| `database_empty` | No tables yet. Run the loader (step 3). |
| `database_auth_failed` | Wrong user or password. Re-check, and URL-encode special characters in the password. |
| `database_permissions` | The user cannot read the tables. Re-run the GRANT lines in `database/readonly_role.sql` after loading data. |
| Dashboard shows "0 trips" or empty charts | The loader has not run against this database, or it ran against a different one. Run the SQL check in step 3. |
| `query_timeout` (HTTP 504) | A filter combination is slower than 25 s. Tighten the filters or raise `STATEMENT_TIMEOUT_MS`. |
| Loader: `connection ... closed` | Use the **unpooled** URL for the loader. Poolers are meant for the website, not for a long bulk load. |
| Map is grey with no streets | The OpenStreetMap tile server was blocked or rate limited. The rest of the dashboard is unaffected. |
| Old numbers after a reload | Redeploy to clear the CDN cache (step 4). |

## Local development

```bash
docker compose up -d                                   # local PostgreSQL
export DATABASE_URL=postgresql://nyc:nyc@localhost:5432/nyc
python3 scripts/generate_sample_data.py --rows 50000 --output data/sample.csv
python3 scripts/load_data.py --input data/sample.csv
python3 backend/app.py                                 # http://127.0.0.1:5000
```

Run the tests against a throwaway database (they replace its `trips` table):

```bash
export TEST_DATABASE_URL=postgresql://nyc:nyc@localhost:5432/nyc
python3 -m unittest discover -s tests -v
```

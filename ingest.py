"""Pull the last 30 days of PJM hourly demand from EIA and load it into Postgres."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import requests
from dotenv import load_dotenv

load_dotenv()
URL = "https://api.eia.gov/v2/electricity/rto/region-data/data/"


def extract():
    start = datetime.now(timezone.utc) - timedelta(days=30)
    params = {
        "api_key": os.environ["EIA_API_KEY"],
        "frequency": "hourly",
        "data[0]": "value",
        "facets[respondent][]": "PJM",
        "facets[type][]": "D",
        "start": start.strftime("%Y-%m-%dT%H"),
        "sort[0][column]": "period",
        "sort[0][direction]": "asc",
        "length": 5000,
    }
    response = requests.get(URL, params=params, timeout=60)
    # Not using raise_for_status(): its message would print the URL with your key
    if not response.ok:
        raise SystemExit(f"EIA request failed with status {response.status_code}")
    rows = response.json()["response"]["data"]

    # Keep an untouched copy of what the API returned
    Path("raw").mkdir(exist_ok=True)
    name = datetime.now(timezone.utc).strftime("raw/pjm_%Y%m%dT%H%M%S.json")
    Path(name).write_text(json.dumps(rows))
    return rows


def load(rows):
    # EIA hourly periods are in UTC
    records = [
        (datetime.strptime(r["period"], "%Y-%m-%dT%H").replace(tzinfo=timezone.utc), r["value"])
        for r in rows
    ]
    with psycopg.connect(dbname="energy", user="postgres", host="localhost",
                         password=os.environ["DB_PASSWORD"]) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS demand (
                hour_utc TIMESTAMPTZ PRIMARY KEY,
                demand_mwh NUMERIC
            )""")
        # Upsert: rerunning updates rows instead of duplicating them
        with conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO demand (hour_utc, demand_mwh) VALUES (%s, %s)
                ON CONFLICT (hour_utc) DO UPDATE SET demand_mwh = EXCLUDED.demand_mwh
            """, records)
        check(conn)


def check(conn):
    total, empty, bad, missing = conn.execute("""
        SELECT COUNT(*),
               COUNT(*) FILTER (WHERE demand_mwh IS NULL),
               COUNT(*) FILTER (WHERE demand_mwh <= 0),
               (EXTRACT(EPOCH FROM MAX(hour_utc) - MIN(hour_utc)) / 3600 + 1)::int - COUNT(*)
        FROM demand""").fetchone()
    print(f"rows={total} empty={empty} impossible={bad} missing_hours={missing}")


if __name__ == "__main__":
    data = extract()
    if not data:
        raise SystemExit("EIA returned no rows")
    load(data)

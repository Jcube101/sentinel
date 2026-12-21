"""
Archive old Supabase data to a local SQLite database.

Usage:
    python archive.py

Reads events older than 30 days and aqi_readings older than 7 days from
Supabase, and writes them to sentinel_archive.db in the project root.
Safe to run multiple times — uses INSERT OR REPLACE.

FIRMS hotspots no longer go to Supabase (29 Oct 2026): pipeline.py hands each
run's fetch to store_hotspots(), which writes them to the same events table
here, for the NRT vs SP fire-count calibration (docs/severity-pipeline.md).
night_hotspots() reads them back, for the run record's night-pass counts.
"""

import json
import logging
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from supabase import Client, create_client

from config import SUPABASE_SERVICE_KEY, SUPABASE_URL

logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sentinel_archive.db")
PAGE_SIZE = 1000

_CREATE_EVENTS = """
CREATE TABLE IF NOT EXISTS events (
    id             TEXT PRIMARY KEY,
    external_id    TEXT,
    source         TEXT,
    category       TEXT,
    title          TEXT,
    description    TEXT,
    severity       TEXT,
    severity_value REAL,
    severity_unit  TEXT,
    status         TEXT,
    started_at     TEXT,
    closed_at      TEXT,
    latitude       REAL,
    longitude      REAL,
    place_name     TEXT,
    geometry       TEXT,
    source_url     TEXT,
    raw            TEXT,
    created_at     TEXT,
    updated_at     TEXT
)
"""

_CREATE_AQI = """
CREATE TABLE IF NOT EXISTS aqi_readings (
    id            INTEGER PRIMARY KEY,
    location_id   TEXT,
    location_name TEXT,
    city          TEXT,
    latitude      REAL,
    longitude     REAL,
    parameter     TEXT,
    value         REAL,
    unit          TEXT,
    recorded_at   TEXT,
    created_at    TEXT
)
"""

_EVENTS_JSON_COLS = {"geometry", "raw"}


def _fetch_all(supabase: Client, table: str, filter_col: str, cutoff: str) -> list[dict]:
    rows = []
    offset = 0
    while True:
        resp = (
            supabase.table(table)
            .select("*")
            .lt(filter_col, cutoff)
            .range(offset, offset + PAGE_SIZE - 1)
            .execute()
        )
        batch = resp.data
        rows.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        offset += PAGE_SIZE
    return rows


def _serialize_row(row: dict, json_cols: set) -> dict:
    result = {}
    for k, v in row.items():
        result[k] = json.dumps(v) if k in json_cols and v is not None else v
    return result


def _upsert_sqlite(conn: sqlite3.Connection, table: str, rows: list[dict], json_cols: set) -> int:
    if not rows:
        return 0
    serialized = [_serialize_row(r, json_cols) for r in rows]
    cols = list(serialized[0].keys())
    placeholders = ", ".join("?" * len(cols))
    sql = f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
    conn.executemany(sql, [[r[c] for c in cols] for r in serialized])
    conn.commit()
    return len(rows)


def store_hotspots(rows: list[dict]) -> int:
    """A run's FIRMS hotspots, straight from the fetch, into the local events
    table. INSERT OR REPLACE by id, so a later run's copy of a hotspot (FIRMS
    re-sends the last two days) replaces the earlier one."""
    if not rows:
        return 0
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(_CREATE_EVENTS)
        conn.commit()
        return _upsert_sqlite(conn, "events", rows, _EVENTS_JSON_COLS)
    finally:
        conn.close()


def night_hotspots(day: date, from_hour_utc: int) -> int | None:
    """FIRMS hotspots stored for a UTC day and acquired at or after from_hour_utc. None when
    the archive holds no hotspot of that day at all: unknown, not zero. Read-only."""
    if not os.path.exists(DB_PATH):
        return None
    start, end = day.isoformat(), (day + timedelta(days=1)).isoformat()
    conn = sqlite3.connect(f"{Path(DB_PATH).as_uri()}?mode=ro", uri=True)
    try:
        total, night = conn.execute(
            "SELECT COUNT(*), SUM(started_at >= ?) FROM events "
            "WHERE source = 'FIRMS' AND started_at >= ? AND started_at < ?",
            (f"{start}T{from_hour_utc:02d}", start, end)).fetchone()
    finally:
        conn.close()
    return night if total else None


def run() -> int:
    now = datetime.now(tz=timezone.utc)
    events_cutoff = (now - timedelta(days=30)).isoformat()
    aqi_cutoff = (now - timedelta(days=7)).isoformat()

    supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

    logger.info("Fetching events older than 30 days (cutoff: %s)", events_cutoff[:10])
    events = _fetch_all(supabase, "events", "started_at", events_cutoff)
    logger.info("Fetched %d events", len(events))

    logger.info("Fetching aqi_readings older than 7 days (cutoff: %s)", aqi_cutoff[:10])
    aqi = _fetch_all(supabase, "aqi_readings", "recorded_at", aqi_cutoff)
    logger.info("Fetched %d aqi_readings", len(aqi))

    conn = sqlite3.connect(DB_PATH)
    try:
        conn.execute(_CREATE_EVENTS)
        conn.execute(_CREATE_AQI)
        conn.commit()

        events_archived = _upsert_sqlite(conn, "events", events, _EVENTS_JSON_COLS)
        aqi_archived = _upsert_sqlite(conn, "aqi_readings", aqi, set())
    finally:
        conn.close()

    db_size_mb = os.path.getsize(DB_PATH) / (1024 * 1024)

    print("")
    print("=== Sentinel Archive Run ===")
    print(f"  Events archived:       {events_archived}")
    print(f"  AQI readings archived: {aqi_archived}")
    print(f"  SQLite DB size:        {db_size_mb:.2f} MB")
    print("============================")

    return 0


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    sys.exit(run())

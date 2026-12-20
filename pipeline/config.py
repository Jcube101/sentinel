import os
from dotenv import load_dotenv

load_dotenv()

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
FIRMS_MAP_KEY = os.getenv("FIRMS_MAP_KEY")
OPENAQ_API_KEY = os.getenv("OPENAQ_API_KEY")
# data.gov.in key for CPCB's real-time AQI feed (datagov.py), the primary
# source for the air:IN desk item; without it the item uses OpenAQ.
DATA_GOV_IN_API_KEY = (os.getenv("DATA_GOV_IN_API_KEY") or "").strip() or None

# Days an event stays in Supabase, by started_at, before pipeline._cleanup()
# deletes it (the local SQLite archive keeps it). Fetchers that can return
# older rows skip them, so they aren't written only to be deleted again.
SHORT_RETENTION_DAYS = 60   # FIRMS, GDACS
LONG_RETENTION_DAYS = 365   # USGS (EONET's rows, read until 17 Nov 2026, are kept)

# Read timeout (s) per GDACS request; other fetchers keep fetchers.http's 30 s.
# GDACS's search is slow to answer a query it hasn't cached. A page usually
# took 8-15 s, but in 11 of 14 runs (23-27 Oct 2026) a request ran past 30 s,
# often the run's first, while the retry came back in seconds. 90 s lets a slow first
# request finish. Since 21 Dec 2026 GDACS has no retry layer under this one (no
# timeout retries in fetchers.http): a query is one request per page, so a failed
# one costs at most one read timeout, and the late retry (below) is its second try.
GDACS_READ_TIMEOUT_S = 90

# A GDACS query that failed on its first try is tried once more late in the run
# (pipeline._retry_failed_gdacs), after the other fetchers and at least this many
# seconds after the failed try (a wait only if they were faster). GDACS's 400s are its
# own database pool timing out, and a retry 10 or 60 s later often met the same 400.
GDACS_LATE_RETRY_MIN_GAP_S = 180

# GDACS has been stale (a query failed, even after the late retry) this long, counted
# from its last good fetch, before a run alerts: once per outage (pipeline._gdacs_staleness).
GDACS_STALE_ALERT_AFTER_H = 24

# India bounding box
INDIA_BBOX = {
    "west": 68.7,
    "south": 8.4,
    "east": 97.4,
    "north": 37.1
}

# FIRMS format: west,south,east,north
INDIA_BBOX_FIRMS = "68.7,8.4,97.4,37.1"

# USGS format: minlat, maxlat, minlon, maxlon
INDIA_BBOX_USGS = {
    "minlatitude": 8.4,
    "maxlatitude": 37.1,
    "minlongitude": 68.7,
    "maxlongitude": 97.4
}
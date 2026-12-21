import argparse
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler

import requests
from dateutil import parser as dateutil_parser
from supabase import Client, create_client

import alert_log
import archive
import notify
import notify_failure
import runs
import severity_config
from config import (
    GDACS_LATE_RETRY_MIN_GAP_S, GDACS_STALE_ALERT_AFTER_H, LONG_RETENTION_DAYS, SHORT_RETENTION_DAYS,
    SUPABASE_SERVICE_KEY, SUPABASE_URL,
)
from fetchers import PartialFetch, firms, gdacs, openaq, usgs

# journald on this host evicts entries after a few hours (unrelated services
# flood it), so a once- or thrice-daily job's logs are gone before anyone can
# read them. A rotating file next to the pipeline is the durable log.
LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
LOG_FILE = os.path.join(LOG_DIR, "pipeline.log")

logger = logging.getLogger(__name__)


def _setup_logging() -> None:
    # Called from __main__ only, so importing this module (the tests do)
    # never writes to the live log file.
    os.makedirs(LOG_DIR, exist_ok=True)
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    file_handler = RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=7)
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    # force=True: wins over any basicConfig a module we import (e.g. archive.py)
    # already ran at import time, regardless of import order.
    logging.basicConfig(level=logging.INFO, handlers=[stream_handler, file_handler], force=True)


EVENTS_TABLE = "events"
AQI_TABLE = "aqi_readings"
BATCH_SIZE = 500

# FIRMS and USGS produce new rows on a schedule tight enough that "no new
# rows in N days" is itself a real failure signal. Thresholds are set from
# observed history, not guessed: FIRMS is active on ~every UTC day; the
# widest gap seen between active USGS days in the last 50 rows was 7 days,
# so 7 gives one day of margin over the worst quiet week actually observed
# in this bbox/magnitude filter, well short of the old 30-day threshold
# that would have let most of a month pass unnoticed.
DENSE_STALENESS_THRESHOLDS = {
    "FIRMS": timedelta(days=2),
    "USGS": timedelta(days=7),
}
AQI_STALENESS_THRESHOLD = timedelta(hours=48)

# GDACS is genuinely event-driven: a real quiet stretch and a broken fetcher
# produce an identical "no new rows" signal, so row age is not a reliable
# tripwire for it (nor was it for EONET, read until 17 Nov 2026, whose history
# had a 28-day gap between active days with nothing wrong, see AUDIT.md). For
# GDACS the reliable signal is whether the fetch itself succeeded, which makes it
# stale for the run and alerts once it has stayed stale for 24 h; row age is still
# logged for visibility but never triggers a WARNING or a staleness
# notification. No rows at all is the same signal: since 28 Nov 2026 GDACS writes
# only floods and cyclones in the India box (no earthquakes), and the 60-day
# cleanup can empty them in a quiet stretch.
SPARSE_SOURCES = {"GDACS"}


def _chunks(lst: list, size: int):
    for i in range(0, len(lst), size):
        yield lst[i : i + size]


def _dedup(rows: list) -> list:
    seen: dict = {}
    for row in rows:
        seen[row["id"]] = row
    return list(seen.values())


# Sources whose timeout fails the run only when the previous run's fetch of
# the same source timed out too (its sources row's last_status, written by
# that run). One FIRMS timeout (edition 19) left every other stage working,
# with the fire desk's items kept last-known. A longer outage also trips
# the 2-day FIRMS staleness alert. HTTP/parse errors still fail at once.
FAIL_ON_SECOND_TIMEOUT = {"FIRMS"}

# GDACS (runs.STALE_ON_FAILURE) never fails an edition: when a query fails (an HTTP error or a
# timeout) even after the late retry (_retry_failed_gdacs), GDACS is "stale" for the run, its
# flood and cyclone items stay last-known, and the run alerts only once GDACS has been stale for
# GDACS_STALE_ALERT_AFTER_H hours (_gdacs_staleness). GDACS's 400s are its own database pool
# timing out (every 400 body captured since 18 Dec 2026), so they are an outage of the source, not
# of the desk, and nothing we send causes them. GDACS failed editions 114, 119, 176, 182, 183 and 184
# under the old rule (a failed edition, alerting from the second in a row).

# EONET (NASA's natural-event tracker) was read until edition 85 (17 Nov 2026): it fed
# no desk item and carried the same storms and fires as GDACS. Its rows stay in `events`
# (_cleanup never deletes them) and its sources row keeps its last fetch.
FETCHERS = (
    ("FIRMS", firms),
    ("GDACS", gdacs),
    ("USGS", usgs),
    ("OpenAQ", openaq),
)
# Sources whose rows go to `events`. FIRMS hotspots don't (since 29 Oct 2026): the fire
# stages read them from the fetch result and store fire_events and fire_day_points,
# which is all the site's map uses. FIRMS's freshness comes from its sources row.
EVENT_SOURCES = ("GDACS", "USGS")

# What fails an edition (pipeline_runs.status, since 17 Nov 2026): only what the desk
# depends on. A failed fetch of one of these sources (GDACS isn't one since 21 Dec 2026: it
# goes stale, see above), OpenAQ's when the air item fell back to it from data.gov.in, a severity stage,
# or the edition's own record (run row, severity_config, sources). Anything else (the
# events / aqi_readings writes, the local archive, OpenAQ while data.gov.in set the air
# item) leaves the edition ok: it exits 0 and the run sends its alert itself (notify_failure.alert_ok_edition).
DESK_SOURCES = ("FIRMS", "USGS")


def _run_fetcher(name: str, module, **kwargs) -> runs.FetchResult:
    """Call module.fetch() and classify the outcome. Never raises.

    result.ok is False when the source should fail the run; result.status
    (ok | empty | timeout | error) feeds the per-source freshness record.
    A PartialFetch is classified on its cause, and keeps the rows and extras it
    carries (GDACS: what the other query answered, and both queries' parts).
    kwargs go to fetch_detailed() (GDACS: resume, the late retry).
    """
    t0 = time.monotonic()
    rows, extras, error = [], {}, None
    try:
        # fetch_detailed() = (rows, side data for later stages), when a fetcher has it
        fetch_detailed = getattr(module, "fetch_detailed", None)
        rows, extras = fetch_detailed(**kwargs) if fetch_detailed else (module.fetch(), {})
        logger.info("%s: fetched %d rows", name, len(rows))
    except PartialFetch as exc:
        rows, extras, error = exc.rows, exc.extras, exc.cause
    except Exception as exc:
        error = exc
    timed_out = isinstance(error, requests.exceptions.Timeout)
    if error is not None and name in runs.STALE_ON_FAILURE:
        logger.warning("%s: failed, its items stay last-known (stale) — %s", name, error)
    elif timed_out and name in FAIL_ON_SECOND_TIMEOUT:
        logger.warning("%s: timed out — %s", name, error)  # _tolerate_first_timeouts() decides
    elif error is not None:
        logger.error("%s: fetcher raised an exception — %s", name, error)
    ok, status = runs.classify(name, rows, error, timed_out, name in runs.STALE_ON_FAILURE)
    return runs.FetchResult(
        name=name, rows=rows, ok=ok, status=status,
        error=str(error) if error is not None else None,
        duration_s=time.monotonic() - t0,
        extras=extras,
        ended_at=time.monotonic(),
    )


def _tolerate_first_timeouts(supabase, results: dict[str, runs.FetchResult]) -> None:
    """A FAIL_ON_SECOND_TIMEOUT source's timeout fails the run only if its
    fetch in the previous run timed out too. If the previous status can't be
    read, the timeout fails the run, as before."""
    for name in sorted(FAIL_ON_SECOND_TIMEOUT):
        result = results.get(name)
        if result is None or result.status != "timeout":
            continue
        sid = runs.SOURCE_IDS[name]
        try:
            rows = (supabase.table(runs.SOURCES_TABLE).select("id,last_status")
                    .eq("id", sid).execute().data)
        except Exception as exc:
            logger.error("%s: timed out, and the previous run's status could not be read (%s): "
                         "failing the run", name, exc)
            continue
        if not rows:
            logger.error("%s: timed out, and there is no sources row to compare with: failing the run", name)
            continue
        previous = rows[0].get("last_status")
        if previous == "timeout":
            logger.error("%s: timed out in the previous run too: failing the run", name)
        else:
            result.ok = True
            logger.warning("%s: timed out, but not in the previous run (%s): not failing the run; "
                           "a timeout next run will", name, previous or "no status yet")


def _failed_queries(result: runs.FetchResult | None) -> list[str]:
    """The GDACS queries that failed in this result, named as the log names them ("floods/cyclones",
    "wildfires"); ["fetch"] when it failed without saying which (no parts)."""
    if result is None or result.status not in ("timeout", "error"):
        return []
    parts = (result.extras or {}).get("parts") or {}
    failed = [name.replace("_", "/") for name, part in parts.items() if part.get("status") in ("timeout", "error")]
    return failed or ["fetch"]


def _retry_failed_gdacs(results: dict[str, runs.FetchResult]) -> None:
    """Try a failed GDACS query once more, now that the other fetchers are done and before anything
    reads GDACS, so an answer reaches this edition's desk. It waits until
    GDACS_LATE_RETRY_MIN_GAP_S seconds after the failed try (they take ~2 min). The first try and this
    one are GDACS's only two: its requests have no retries of their own (fetchers/gdacs.py). Only
    the queries that failed run again (extras["resume"]); the result replaces the first, with the
    first try kept in parts.<query>.first_try."""
    first = results.get("GDACS")
    state = (first.extras or {}).get("resume") if first is not None else None
    failed = _failed_queries(first)
    if state is None or not failed:
        return
    waited = time.monotonic() - first.ended_at if first.ended_at is not None else GDACS_LATE_RETRY_MIN_GAP_S
    if waited < GDACS_LATE_RETRY_MIN_GAP_S:
        logger.info("GDACS: %s failed on the first try; the retry waits %.0f s more (it comes %d s after it)",
                    ", ".join(failed), GDACS_LATE_RETRY_MIN_GAP_S - waited, GDACS_LATE_RETRY_MIN_GAP_S)
        time.sleep(GDACS_LATE_RETRY_MIN_GAP_S - waited)
    second = _run_fetcher("GDACS", dict(FETCHERS)["GDACS"], resume=state)
    second.duration_s += first.duration_s
    results["GDACS"] = second
    still = _failed_queries(second)
    logger.info("GDACS: late retry of %s: %s", ", ".join(failed),
                f"still failing: {', '.join(still)}" if still else "answered")


def _gdacs_staleness(supabase, result: runs.FetchResult | None, now: datetime) -> dict | None:
    """Whether GDACS is stale in this run (a query failed, even after the late retry) and whether
    that alerts. None when GDACS answered or isn't in the run.

    A stale GDACS alerts once, when it has gone GDACS_STALE_ALERT_AFTER_H hours from its last good
    fetch (its sources row's last_success_at, which a stale run doesn't move): the first stale run at
    or past that age, if the previous run was not stale already past it. It alerts again only
    after GDACS has answered and then failed for that long once more. Read before this run records
    its own status. If the row can't be read, GDACS alerts: a silent outage is the worse mistake.

    Returns {"alert": bool, "note": str, "queries": [...]}; note says it in the alert line and the
    alert log's suppressed line.
    """
    queries = _failed_queries(result)
    if not queries:
        return None
    named = ", ".join(queries)
    threshold = timedelta(hours=GDACS_STALE_ALERT_AFTER_H)
    try:
        rows = (supabase.table(runs.SOURCES_TABLE).select("id,last_status,last_attempt_at,last_success_at")
                .eq("id", runs.SOURCE_IDS["GDACS"]).execute().data)
        row = rows[0] if rows else None
    except Exception as exc:
        logger.error("GDACS: stale (%s), and its previous status could not be read (%s): alerting", named, exc)
        return {"alert": True, "queries": queries, "note": f"GDACS stale ({named}); its previous status could not be read"}
    if row is None:
        logger.error("GDACS: stale (%s), and there is no sources row to compare with: alerting", named)
        return {"alert": True, "queries": queries, "note": f"GDACS stale ({named}); no sources row"}
    last_ok = runs._to_datetime(row.get("last_success_at"))
    last_try = runs._to_datetime(row.get("last_attempt_at"))
    age = now - last_ok if last_ok else None                       # None: never answered
    over = age is None or age >= threshold
    # Was the previous run already past the threshold? (A never-answered GDACS that was already stale was.)
    was_over = row.get("last_status") == "stale" and (
        last_ok is None or last_try is None or last_try - last_ok >= threshold)
    hours = f"{age.total_seconds() / 3600:.0f} h" if age is not None else "an unknown time"
    if over and not was_over:
        note = f"GDACS stale for {hours} ({named})"
        logger.error("%s: alerting, the first run at or past %d h", note, GDACS_STALE_ALERT_AFTER_H)
        return {"alert": True, "queries": queries, "note": note}
    if over:
        note = f"GDACS still stale, {hours} ({named}); alerted when it passed {GDACS_STALE_ALERT_AFTER_H} h"
    else:
        note = f"GDACS stale for {hours} ({named}); alerts at {GDACS_STALE_ALERT_AFTER_H} h"
    logger.warning("%s", note)
    return {"alert": False, "queries": queries, "note": note}


def _upsert(supabase, table: str, rows: list, conflict_key: str) -> int:
    if not rows:
        return 0
    upserted = 0
    for batch in _chunks(rows, BATCH_SIZE):
        resp = supabase.table(table).upsert(batch, on_conflict=conflict_key).execute()
        upserted += len(resp.data)
    return upserted


def _cleanup(supabase) -> None:
    now = datetime.now(tz=timezone.utc)
    cutoff_60 = (now - timedelta(days=SHORT_RETENTION_DAYS)).isoformat()
    cutoff_365 = (now - timedelta(days=LONG_RETENTION_DAYS)).isoformat()
    cutoff_7 = (now - timedelta(days=7)).isoformat()

    try:
        resp = supabase.table(EVENTS_TABLE).delete().in_("source", ["FIRMS", "GDACS"]).lt("started_at", cutoff_60).execute()
        logger.info("cleanup: deleted %d high-volume events (FIRMS/GDACS >60 days)", len(resp.data))
    except Exception as exc:
        logger.error("cleanup: events (FIRMS/GDACS) delete failed — %s", exc)

    # USGS only: EONET's rows (read until 17 Nov 2026) are kept in events for good.
    try:
        resp = supabase.table(EVENTS_TABLE).delete().eq("source", "USGS").lt("started_at", cutoff_365).execute()
        logger.info("cleanup: deleted %d low-volume events (USGS >365 days)", len(resp.data))
    except Exception as exc:
        logger.error("cleanup: events (USGS) delete failed — %s", exc)

    try:
        resp = supabase.table(AQI_TABLE).delete().lt("recorded_at", cutoff_7).execute()
        logger.info("cleanup: deleted %d aqi_readings (>7 days)", len(resp.data))
    except Exception as exc:
        logger.error("cleanup: aqi_readings delete failed — %s", exc)


def _newest_age(supabase, table: str, date_col: str, **eq_filters) -> timedelta | None:
    query = supabase.table(table).select(date_col)
    for col, val in eq_filters.items():
        query = query.eq(col, val)
    resp = query.order(date_col, desc=True).limit(1).execute()
    if not resp.data:
        return None
    newest = dateutil_parser.parse(resp.data[0][date_col])
    return datetime.now(tz=timezone.utc) - newest


def _newest_observation_age(supabase, source_id: str) -> timedelta | None:
    """Age of a source's newest observation as its sources row records it
    (runs.record_sources, earlier in the run), for sources not stored in events."""
    resp = supabase.table(runs.SOURCES_TABLE).select("newest_observation_at").eq("id", source_id).execute()
    newest = (resp.data or [{}])[0].get("newest_observation_at")
    if not newest:
        return None
    return datetime.now(tz=timezone.utc) - dateutil_parser.parse(newest)


def _check_staleness(supabase, fetch_results: dict) -> None:
    """Log the newest-row age per source; notify Job when a dense source has
    gone stale or has zero rows on record (an event-driven source's empty
    table is only logged). FIRMS isn't in events: its age is that of its
    newest observation in `sources`.

    This is the tripwire that would have caught FIRMS silently ingesting
    nothing for 35 days — every prior run reported "success" with no signal
    that the data itself had stopped moving. A WARNING alone doesn't reach
    anyone, so a breach here also calls notify.send_alert(), not just the log.
    """
    all_sources = {*DENSE_STALENESS_THRESHOLDS, *SPARSE_SOURCES}
    for source in all_sources:
        fetch_ok = fetch_results.get(source)
        try:
            if source in EVENT_SOURCES:
                age = _newest_age(supabase, EVENTS_TABLE, "started_at", source=source)
            else:
                age = _newest_observation_age(supabase, runs.SOURCE_IDS[source])
        except Exception as exc:
            logger.error("staleness: check failed for %s: %s", source, exc)
            continue

        if age is None:
            where = "events table has zero rows" if source in EVENT_SOURCES else "sources has no newest observation"
            if source in SPARSE_SOURCES:
                logger.info("staleness: %s: %s (event-driven source, not alerted)", source, where)
                continue
            logger.warning("staleness: %s: %s", source, where)
            notify.send_alert(
                f"Sentinel: {source} has never ingested any rows",
                f"{where} for source={source}. Last fetch for this "
                f"run: {'ok' if fetch_ok else 'FAILED'}.",
            )
            continue

        if source in SPARSE_SOURCES:
            # Row age is expected to swing widely for event-driven sources;
            # only a fetch failure (which already fails the run) is a real
            # signal here, so this is INFO-only regardless of age.
            logger.info(
                "staleness: %s newest row is %s old (event-driven source, not alerted on age)",
                source, age,
            )
            continue

        threshold = DENSE_STALENESS_THRESHOLDS[source]
        if age > threshold:
            logger.warning(
                "staleness: %s newest row is %s old (threshold %s)", source, age, threshold
            )
            notify.send_alert(
                f"Sentinel: {source} data is stale",
                f"{source} newest row is {age} old, threshold is {threshold}. "
                f"Last fetch for this run: {'ok' if fetch_ok else 'FAILED'}.",
            )
        else:
            logger.info("staleness: %s newest row is %s old (ok)", source, age)

    try:
        age = _newest_age(supabase, AQI_TABLE, "recorded_at")
    except Exception as exc:
        logger.error("staleness: check failed for aqi_readings: %s", exc)
        return
    if age is None:
        logger.warning("staleness: aqi_readings has no rows")
        notify.send_alert(
            "Sentinel: aqi_readings has never ingested any rows",
            f"aqi_readings table has zero rows. Last OpenAQ fetch for this run: "
            f"{'ok' if fetch_results.get('OpenAQ') else 'FAILED'}.",
        )
    elif age > AQI_STALENESS_THRESHOLD:
        logger.warning(
            "staleness: aqi_readings newest row is %s old (threshold %s)",
            age, AQI_STALENESS_THRESHOLD,
        )
        notify.send_alert(
            "Sentinel: aqi_readings data is stale",
            f"aqi_readings newest row is {age} old, threshold is {AQI_STALENESS_THRESHOLD}. "
            f"Last OpenAQ fetch for this run: {'ok' if fetch_results.get('OpenAQ') else 'FAILED'}.",
        )
    else:
        logger.info("staleness: aqi_readings newest row is %s old (ok)", age)


def _log_dry_run_freshness(supabase, results: dict) -> None:
    """Dry run: log what the freshness record would say, write nothing."""
    try:
        previous = runs.read_previous(supabase)
    except Exception as exc:
        logger.warning("dry-run: could not read source freshness (is migration 001 applied?) — %s", exc)
        previous = {}
    written = {name: True for name in results}
    _, summary = runs.source_updates(results, written, previous, None, datetime.now(tz=timezone.utc))
    for sid, s in summary.items():
        logger.info(
            "dry-run: %s freshness would be status=%s rows=%d new_data=%s newest=%s",
            sid, s["status"], s["rows"], s["new_data"], s["newest_observation_at"],
        )


def _alert_missed_slots(supabase, run_id: int, started_at: datetime) -> None:
    """The first run after a gap names the scheduled slots that never got an
    edition. Best effort: never stops the run, and the alert is sent once (the
    next run looks only at the slots after this run's start)."""
    try:
        previous = runs.previous_run_start(supabase, run_id)
        slots = runs.missed_slots(previous, started_at) if previous else []
        if not slots:
            return
        logger.warning("runs: no edition for %d scheduled slot(s): %s", len(slots),
                       ", ".join(s.strftime("%d %b %H:%M UTC") for s in slots))
        subject, body = runs.missed_slots_alert(slots, run_id)
        notify.send_alert(subject, body)
    except Exception as exc:
        logger.error("runs: could not check for missed slots — %s", exc)


def _record_night_pass(night: dict, sources_summary: dict | None, prefix: str) -> None:
    """Observation only, never a reason to fail or alert: the assessed day's night-pass
    hotspot count, with the count 16 days earlier (the same NOAA-20 tracks) from the local
    archive, into pipeline_runs.sources.FIRMS.night_pass."""
    try:
        night["same_track_hotspots"] = archive.night_hotspots(
            date.fromisoformat(night["same_track_day"]), night["from_hour_utc"])
    except Exception as exc:
        logger.warning("%sfire desk: could not read %s from the local archive — %s",
                       prefix, night["same_track_day"], exc)
    if sources_summary and "FIRMS" in sources_summary:
        sources_summary["FIRMS"]["night_pass"] = night
    logger.info("%sfire desk: night pass on %s: %d hotspots; same NOAA-20 tracks on %s: %s",
                prefix, night["day"], night["hotspots"], night["same_track_day"],
                "not known" if night["same_track_hotspots"] is None else night["same_track_hotspots"])


def run(dry_run: bool = False):
    start = time.monotonic()
    started_at = datetime.now(tz=timezone.utc)
    supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

    # Run record + source freshness (runs.py) and the severity stages. A failure here
    # fails the edition, so it alerts, but never stops the events / aqi_readings writes.
    runs_ok = True
    # Failures the desk doesn't depend on: they alert, the edition stays ok and exits 0.
    alert_only: list[str] = []

    # The thresholds this edition runs with: stored on its run record and
    # handed to every severity stage, so the record is exactly what they used.
    # If severity.toml doesn't load, each stage fails on it as before.
    try:
        edition_cfg = severity_config.load()
    except Exception as exc:
        logger.error("severity.toml did not load, the severity stages will fail — %s", exc)
        edition_cfg = None

    # --- Run record: id is the edition number ---
    run_id = None
    if dry_run:
        logger.info("dry-run: skipping run record")
    else:
        try:
            run_id = runs.start_run(supabase, started_at)
            logger.info("runs: started edition %d", run_id)
            alert_log.current_edition = run_id   # this run's own alerts (stale data, missed slots) name it
            _alert_missed_slots(supabase, run_id, started_at)
        except Exception as exc:
            logger.error("runs: could not create run record — %s", exc)
            runs_ok = False
    if run_id is not None and edition_cfg is not None:
        try:
            runs.store_severity_config(supabase, run_id, edition_cfg)
        except Exception as exc:
            logger.error("runs: could not store severity.toml on edition %d — %s", run_id, exc)
            runs_ok = False

    # --- Run fetchers ---
    results = {name: _run_fetcher(name, module) for name, module in FETCHERS}
    _tolerate_first_timeouts(supabase, results)
    # A GDACS query that failed gets one more try now, before anything reads GDACS; if it still
    # failed, GDACS is stale for this run (its status is decided before this run records its own).
    _retry_failed_gdacs(results)
    gdacs_stale = _gdacs_staleness(supabase, results.get("GDACS"), datetime.now(tz=timezone.utc))
    failed_sources = [name for name, result in results.items() if not result.ok]
    # For the staleness alerts' "last fetch" line: whether data came back, even when a
    # timeout didn't fail the run.
    fetch_results = {name: result.status in ("ok", "empty") for name, result in results.items()}

    # --- Write events ---
    all_events = _dedup([row for name in EVENT_SOURCES for row in results[name].rows])
    events_written = False
    if dry_run:
        logger.info("dry-run: skipping events upsert (%d rows would be written)", len(all_events))
        events_upserted = 0
    else:
        try:
            events_upserted = _upsert(supabase, EVENTS_TABLE, all_events, "id")
            events_written = True
            logger.info("events: upserted %d rows", events_upserted)
        except Exception as exc:
            logger.error("events: upsert failed — %s", exc)
            events_upserted = 0
            alert_only.append("events upsert")

    # --- Write AQI readings ---
    openaq_rows = results["OpenAQ"].rows
    aqi_written = False
    if dry_run:
        logger.info("dry-run: skipping aqi_readings upsert (%d rows would be written)", len(openaq_rows))
        aqi_upserted = 0
    else:
        try:
            aqi_upserted = _upsert(supabase, AQI_TABLE, openaq_rows, "location_id,parameter,recorded_at")
            aqi_written = True
            logger.info("aqi_readings: upserted %d rows", aqi_upserted)
        except Exception as exc:
            logger.error("aqi_readings: upsert failed — %s", exc)
            aqi_upserted = 0
            alert_only.append("aqi_readings upsert")

    # --- Source freshness (last good fetch, newest observation, new data) ---
    sources_summary = None
    if dry_run:
        _log_dry_run_freshness(supabase, results)
    else:
        # Whether each source's rows reached Supabase. FIRMS's go through the fire stage
        # (fire_events), whose own failure fails the run, so the events write isn't its.
        written = {name: aqi_written if name == "OpenAQ" else events_written if name in EVENT_SOURCES else True
                   for name in results}
        try:
            sources_summary = runs.record_sources(
                supabase, run_id, results, written, datetime.now(tz=timezone.utc)
            )
            logger.info(
                "runs: recorded freshness (new data from: %s)",
                ", ".join(sid for sid, s in sources_summary.items() if s["new_data"]) or "none",
            )
        except Exception as exc:
            logger.error("runs: could not record source freshness — %s", exc)
            runs_ok = False

    # --- Fire events: hotspots clustered and placed in districts (fire.py) ---
    fire_rows = None
    if dry_run or run_id is not None:
        try:
            import fire  # needs shapely; a broken import fails only this stage

            summary = fire.run_fire(supabase, run_id, results, datetime.now(tz=timezone.utc), write=not dry_run,
                                   cfg=edition_cfg)
            fire_rows = summary.get("rows")
            if "skipped" in summary:
                logger.warning("fire: skipped — %s", summary["skipped"])
            else:
                logger.info(
                    "%sfire: %d hotspots (%d masked as static) -> %d fire events in %d districts, %d states "
                    "for %s; %d superseded rows removed; top: %s",
                    "dry-run: " if dry_run else "", summary["hotspots"], summary["masked"],
                    summary["fire_events"], summary["districts"], summary["states"],
                    ", ".join(summary["dates"]), summary["superseded"], "; ".join(summary["top_districts"]),
                )
        except Exception as exc:
            logger.error("fire: failed — %s", exc)
            runs_ok = False
    else:
        logger.error("fire: skipped, no run record")

    # Severity stage summaries for the quiet-day stage; None = the stage failed.
    stages = {"fire_desk": None, "desk": None, "air": None}

    # --- Fire desk items: one per state, level from ratio to norm (fire_desk.py) ---
    if dry_run or run_id is not None:
        try:
            import fire_desk

            summary = fire_desk.run_fire_desk(
                supabase, run_id, results, datetime.now(tz=timezone.utc), rows=fire_rows, write=not dry_run,
                cfg=edition_cfg)
            stages["fire_desk"] = summary
            prefix = "dry-run: " if dry_run else ""
            if summary.get("restored"):
                logger.warning("%sfire desk: levelled on an incomplete day, restored to the last complete day: %s",
                               prefix, ", ".join(summary["restored"]))
            if summary["source_good"]:
                logger.info(
                    "%sfire desk: %s assessed, %d states; open: %s; changes: %s; top ratios: %s%s",
                    prefix, summary["day"], summary["assessed"], ", ".join(summary["open"]) or "none",
                    summary["changes"] or "none", "; ".join(summary["top_ratios"]) or "none",
                    f"; {summary['unmatched_alerts']} GDACS wildfire alert(s) outside India's districts"
                    if summary["unmatched_alerts"] else "",
                )
            else:
                logger.warning("%sfire desk: no new levels (%s); open items kept as last-known: %s",
                               prefix, summary["note"], ", ".join(summary["open"]) or "none")
        except Exception as exc:
            logger.error("fire desk: failed — %s", exc)
            runs_ok = False

    night = (stages["fire_desk"] or {}).get("night_pass")
    if night:
        _record_night_pass(night, sources_summary, "dry-run: " if dry_run else "")

    # --- Severity desk: levels, open/close rules, per-run snapshots (desk.py) ---
    if dry_run or run_id is not None:
        try:
            # Imported here: desk needs shapely, and a broken import must only
            # fail this stage, never the events / aqi_readings writes above.
            import desk

            summary = desk.run_desk(supabase, run_id, results, datetime.now(tz=timezone.utc), write=not dry_run,
                                   cfg=edition_cfg)
            stages["desk"] = summary
            logger.info(
                "%sdesk: %d open (max level %s, %d last-known), changes: %s",
                "dry-run: " if dry_run else "", summary["open"], summary["max_level"],
                summary["last_known"], summary["changes"] or "none",
            )
        except Exception as exc:
            logger.error("desk: failed — %s", exc)
            runs_ok = False
    else:
        logger.error("desk: skipped, no run record to attach snapshots to")

    # --- National air-quality item (air.py): data.gov.in feed, OpenAQ fallback, own stage ---
    if dry_run or run_id is not None:
        try:
            import air

            summary = air.run_air(supabase, run_id, results, datetime.now(tz=timezone.utc), write=not dry_run,
                                 cfg=edition_cfg)
            stages["air"] = summary
            if summary.get("datagov") and sources_summary is not None:
                sources_summary["DATAGOV"] = summary["datagov"]  # into pipeline_runs.sources
            prefix = "dry-run: " if dry_run else ""
            if summary["fallback_reason"]:
                logger.warning("%sair: data.gov.in not used (%s), trying OpenAQ", prefix, summary["fallback_reason"])
            if summary["source_good"]:
                logger.info(
                    "%sair: level %s (%s), source %s, change: %s, %d requests, %d stations, %d cities",
                    prefix, summary["level"], summary["reason"] or "nothing Poor or worse", summary["source"],
                    summary["change"] or "none", summary["requests"], summary["stations"], summary["fresh_cities"],
                )
            else:
                logger.warning(
                    "%sair: no new level (%s); any open item kept as last-known, %d requests",
                    prefix, summary["note"], summary["requests"],
                )
        except Exception as exc:
            logger.error("air: failed — %s", exc)
            runs_ok = False

    # --- Quiet-day desk: watching list + per-category status (watch.py) ---
    if dry_run or run_id is not None:
        try:
            import watch

            summary = watch.run_quiet(supabase, run_id, results, datetime.now(tz=timezone.utc), stages,
                                      write=not dry_run, cfg=edition_cfg)
            logger.info(
                "%squiet: status %s; watching %d of %d: %s",
                "dry-run: " if dry_run else "",
                ", ".join(f"{c} {s}" for c, s in summary["status"].items()),
                len(summary["watching"]), summary["subjects"], "; ".join(summary["watching"]) or "none",
            )
        except Exception as exc:
            logger.error("quiet: failed — %s", exc)
            runs_ok = False

    duration = time.monotonic() - start

    print("")
    print("=== Sentinel Pipeline Run ===" + (" (DRY RUN)" if dry_run else ""))
    print(f"  FIRMS:   {len(results['FIRMS'].rows)} hotspots (to fire_events, not events)")
    print(f"  GDACS:   {len(results['GDACS'].rows)} events")
    print(f"  USGS:    {len(results['USGS'].rows)} earthquakes")
    print(f"  OpenAQ:  {len(openaq_rows)} readings")
    print(f"  Total events upserted:       {events_upserted}")
    print(f"  Total AQI readings upserted: {aqi_upserted}")
    print(f"  Duration: {duration:.1f}s")
    print("============================")

    # --- Archive before cleanup, so cleanup can never delete un-archived data ---
    # archive.run() only reads from Supabase and writes locally (INSERT OR
    # REPLACE — idempotent), so it's safe to actually run under --dry-run too;
    # only the destructive _cleanup() step below is gated on dry_run.
    try:
        archive_exit = archive.run()
        archive_ok = archive_exit == 0
        if not archive_ok:
            logger.error("archive: run exited %d — skipping cleanup this run", archive_exit)
    except Exception as exc:
        logger.error("archive: run raised an exception: %s, skipping cleanup this run", exc)
        archive_ok = False

    if not archive_ok:
        alert_only.append("local archive")

    # FIRMS hotspots skip Supabase's events table; the local archive keeps them for
    # the NRT vs SP calibration. Local and idempotent like archive.run(), so dry runs too.
    try:
        stored = archive.store_hotspots(results["FIRMS"].rows)
        logger.info("archive: %d FIRMS hotspots stored locally", stored)
    except Exception as exc:
        logger.error("archive: FIRMS hotspots not stored locally — %s", exc)
        alert_only.append("FIRMS hotspots to the local archive")

    if dry_run:
        logger.info("dry-run: skipping cleanup")
    elif not archive_ok:
        logger.warning("cleanup: skipped, archive did not complete successfully")
    else:
        _cleanup(supabase)

    _check_staleness(supabase, fetch_results)

    # --- Whether the edition failed: only what the desk depends on (DESK_SOURCES) ---
    air_summary = stages["air"]
    openaq_needed = air_summary is None or air_summary.get("source_id") == "OPENAQ"
    desk_failed = [n for n in failed_sources if n in DESK_SOURCES or (n == "OpenAQ" and openaq_needed)]
    alert_only[:0] = [f"{n} fetch" for n in failed_sources if n not in desk_failed]
    edition_failed = bool(desk_failed) or not runs_ok

    # --- Close the run record ---
    if run_id is not None:
        try:
            runs.finish_run(
                supabase, run_id,
                status="failed" if edition_failed else "ok",
                finished_at=datetime.now(tz=timezone.utc),
                duration_s=time.monotonic() - start,
                events_upserted=events_upserted,
                aqi_upserted=aqi_upserted,
                sources=sources_summary,
            )
        except Exception as exc:
            logger.error("runs: could not close run record %d — %s", run_id, exc)
            runs_ok = False

    # The exit code is the edition's: 1 only when it failed (the desk's own failure, a stage, its record),
    # and then systemd runs notify_failure.py (OnFailure=), the one alert, which names alert_only in the run's
    # last line. An edition that is ok exits 0 even with something to report (alert_only): it sends that
    # alert itself, once, below. A stale GDACS is in alert_only only once it has been stale for
    # GDACS_STALE_ALERT_AFTER_H hours (_gdacs_staleness); before that, and for the rest of one outage, it
    # is only logged.
    if gdacs_stale and gdacs_stale["alert"]:
        alert_only.append(gdacs_stale["note"])
    failed = edition_failed or not runs_ok

    # The last log line, so the failure alert's log tail says what failed.
    edition = f"edition {run_id}" if run_id is not None else "dry run" if dry_run else "run (no edition record)"
    also = f"; also {', '.join(alert_only)}" if alert_only else ""
    if failed:
        what = (f"desk sources failed: {', '.join(desk_failed)}" if desk_failed
                else "a severity stage or the run record failed, see above")
        logger.error("run: %s failed (%s)%s", edition, what, also)
    elif alert_only or gdacs_stale:
        what = (f"GDACS stale ({', '.join(gdacs_stale['queries'])} failed), its items last-known" if gdacs_stale
                else "the desk is complete")
        if alert_only:
            logger.error("run: %s ok (%s); alerting for: %s", edition, what, ", ".join(alert_only))
        else:
            logger.warning("run: %s ok (%s); no alert: %s", edition, what, gdacs_stale["note"])
    # A decision not to alert is in the alert log too.
    if gdacs_stale and not gdacs_stale["alert"] and not dry_run:
        alert_log.record(outcome="suppressed", reason=f"{edition} ok; {gdacs_stale['note']}", edition=run_id)

    if failed:
        return 1
    if alert_only and not dry_run:              # a dry run says "alerting for" in its last line and sends nothing
        try:                                    # after the last log line above, so the alert's log tail has it
            notify_failure.alert_ok_edition(run_id, alert_only)
        except Exception as exc:                # an alert must never change what the edition is
            logger.error("alert: could not send the alert for edition %s — %s", run_id, exc)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sentinel disaster data pipeline")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run fetchers and report counts only; skip Supabase writes and cleanup",
    )
    args = parser.parse_args()
    _setup_logging()
    sys.exit(run(dry_run=args.dry_run))

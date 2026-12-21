# Sentinel Pipeline

Python data pipeline for the Sentinel natural disaster tracker. Four fetchers (FIRMS,
GDACS, USGS, OpenAQ; EONET was retired on 17 Nov 2026, see *Data Sources*); all but FIRMS write `events` and `aqi_readings` (FIRMS
hotspots go to the fire stages and the local archive only, since 29 Oct 2026). The
severity stages build the severity desk from the fetch results, plus CPCB's real-time AQI from
data.gov.in for the air item. It runs on the Raspberry Pi (jobpi) from a systemd timer at
09:00, 15:00 and 21:00 UTC (14:30, 20:30 and 02:30 IST). Each run is an edition: a
`pipeline_runs` row whose id is the edition number.

## Status (30 Oct 2026; GDACS rules 21 Dec 2026)
Since 21 Dec 2026 a GDACS failure no longer fails an edition: GDACS goes stale, its items stay
last-known, and it alerts once it has been stale for 24 h (*Alerts*, *Data Sources*). An
edition that is ok exits 0, always; exit 1 (and the OnFailure alert) is for a failed edition.
Severity pipeline complete (build steps 0-7, 21 Oct) and migrations 001-010 applied. Since
then: the fixes after the editions 11-24 health review (28 Oct), complete fire days and the
GDACS split (29 Oct), P1-P7 for the Situation Report (29 Oct), Part C (FIRMS out of
`events`, the older tables private; 29-30 Oct), and the cyclone close rule with latest
winds (30 Oct, live in edition 32). Spec, decisions, what has been verified live and the
open follow-ups: `docs/severity-pipeline.md` (*Where things stand*, *Follow-ups*).
Edition 32 (30 Oct, 14:30 IST), for scale: ok in 200 s; FIRMS 1,541 hotspots (fire stages
and the local archive only), EONET 2, GDACS 11 events (50 s), USGS 128 quakes, OpenAQ 434
readings (123 s), and 3,794 records from the data.gov.in feed (read by the air stage, not
stored). Edition 25, before the GDACS split, took 662 s, 499 s of it GDACS.

## Run order
`pipeline.run()`, in order. Stages 4-8 are each isolated: one that fails marks the run
failed (so it alerts) while the others still run.
1. `runs.start_run()`: the `pipeline_runs` row (edition); skipped by `--dry-run`
2. Fetchers: FIRMS, GDACS, USGS, OpenAQ (`FETCHERS`), then the FIRMS timeout rule
   (`_tolerate_first_timeouts`), the late retry of a failed GDACS query (`_retry_failed_gdacs`,
   before anything reads GDACS) and the GDACS stale rule (`_gdacs_staleness`), see *Key Rules*
3. Upserts to `events` (GDACS, USGS) and `aqi_readings`; `runs.record_sources()`
   writes freshness on `sources` (FIRMS included)
4. `fire.py`: fire events
5. `fire_desk.py`: fire desk items, one per state
6. `desk.py`: quake, flood and cyclone items
7. `air.py`: the national air item (data.gov.in, OpenAQ fallback)
8. `watch.py`: watching list and `category_status`
9. `archive.run()` and `archive.store_hotspots()` (the run's FIRMS hotspots, local only),
   then `_cleanup()` only if `archive.run()` succeeded
10. `_check_staleness()`, then `runs.finish_run()` closes the edition as ok or failed (see
    *Alerts*: failed only when something the desk depends on failed)

## Alerts
- **Failed edition** (`pipeline_runs.status`, since 17 Nov 2026): only when something the
  desk depends on failed: a fetch of FIRMS or USGS (`DESK_SOURCES`; GDACS left it on
  21 Dec 2026), OpenAQ's when the air item fell back to it from data.gov.in, a severity
  stage, or the edition's own record (run row, `severity_config`, sources). Anything else
  (the `events` / `aqi_readings` writes, the local archive, OpenAQ while data.gov.in set the
  air item) leaves the edition ok and still alerts. The run's last log line says which:
  `run: edition N failed (...)` or `run: edition N ok (the desk is complete); alerting for: ...`.
  **The exit code is the edition's** (since 21 Dec 2026): an edition that is ok exits 0, always,
  and one that failed exits 1 (*Failed run*, below). Until then every alert left through exit 1,
  so an ok edition showed the unit as failed and the email said FAILED.
- **GDACS is stale, not failed** (since 21 Dec 2026): when either GDACS query (floods and
  cyclones, wildfires) still fails after its late retry, GDACS is stale for the run. The
  edition stays ok: flood and cyclone items stay last-known (nothing closes, no level drops,
  a cyclone's 24 h advisory clock isn't read), fire items keep their last known wildfire
  alerts (so a Level 3 lift holds), and `sources.last_status` says `stale` (migration 010)
  while the run record keeps the outcome (`error` or `timeout`), which the site words as
  "didn't answer". It alerts once GDACS has been stale for 24 h
  (`config.GDACS_STALE_ALERT_AFTER_H`), counted from its last good fetch (`last_success_at`):
  the first stale run at or past 24 h, if the previous run wasn't already past it, then not
  again until GDACS has answered and failed for another 24 h (`_gdacs_staleness`). The run
  sends that alert itself (`notify_failure.alert_ok_edition`, *Ok edition's alert* below) and
  exits 0; its last line ends `alerting for: GDACS stale for 26 h (floods/cyclones)`. Every
  other stale edition writes a `suppressed` line to the alert
  log (`GDACS stale for 6 h (floods/cyclones); alerts at 24 h`, later `GDACS still stale, 32 h
  ...; alerted when it passed 24 h`). If the previous status can't be read, or there is no
  sources row, the run alerts. Until 21 Dec 2026 a GDACS failure failed the edition and
  alerted from its second in a row (`ALERT_ON_SECOND_FAILURE`).
- **Failed run:** `pipeline.py` exits 1 only when the edition failed (a desk source, a
  severity stage, the edition's own record, or the run record couldn't be created); systemd
  then runs `sentinel-pipeline-alert.service` (`notify_failure.py`, `OnFailure=` on the
  service), which sends the one alert, "Sentinel pipeline FAILED". Anything else that alerts
  rides in the run's last line (`; also ...`), not in a second message. That alert is a POST to
  `NOTIFY_WEBHOOK_URL`, so it cannot be delivered while the Pi's own network or DNS is down:
  on 6 Nov 2026 two editions (14:30 and 20:30 IST) were lost that way with no message.
- **Ok edition's alert** (since 21 Dec 2026): an edition that is ok exits 0, and systemd never
  runs `notify_failure.py` for it. If it has something to report (a stale GDACS past 24 h, a
  failed `events` / `aqi_readings` write, the local archive, a non-desk fetch), `pipeline.py`
  calls `notify_failure.alert_ok_edition()` after its last log line: one message with every
  reason, subject `Sentinel pipeline alert: edition N ok, <reasons>`, the end of pipeline.log
  in the body, and one `alerts.log` line (`sent` or `failed`). It never changes the exit code (an
  error in sending is logged), and a dry run sends nothing and logs nothing. A failed edition
  sends none of this: its one alert is the OnFailure one.
- **Alert log** (since 18 Dec 2026, `alert_log.py`): every alert is one line in
  `pipeline/logs/alerts.log`, beside pipeline.log and kept out of the journal (which evicts
  within hours): UTC time, `edition=`, `outcome=` (`sent`: the webhook answered 2xx; `failed`: tried
  or not configured, not delivered; `suppressed`: the run chose not to alert), `delivery=` (the HTTP
  status or the error's class, never the webhook URL, which is a secret) and `reason=`. Capped at
  256 KB, three backups (`alerts.log.1-3`). `notify.send_alert` writes the sent / failed line for every
  alert, so the OnFailure alert (`notify_failure.py`, which takes the edition and reason from the
  failed run's own lines in pipeline.log, only those since the unit's start time) and the
  stale-data, missed-slot and ok-edition alerts inside a run are all there; `pipeline.py` writes
  the suppressed line (a stale GDACS below 24 h, or after its alert; no alert is made for those).
  Dry runs write no suppressed line. Tests redirect the file (tests/conftest.py).
- **Missed editions:** the first run after a gap checks the scheduled slots (09:00, 15:00,
  21:00 UTC, `runs.SCHEDULE_UTC_HOURS`, the same as `sentinel-pipeline.timer`) between the
  previous run record and its own, and sends one alert naming the slots with no
  `pipeline_runs` row (`pipeline._alert_missed_slots`, `runs.missed_slots`). It looks only
  at slots after the previous run's start, so each gap alerts once; if the webhook is down
  at that moment the alert is lost (the log line `runs: no edition for N scheduled slot(s)`
  stays). Dry runs skip it.
- **Stale data:** `_check_staleness`, as before.

## How to Run

Full pipeline (from pipeline/ directory). A real run creates an edition and writes to
Supabase; `--dry-run` fetches and logs what would happen without writing (no
`pipeline_runs` row, no cleanup):
```bash
PYTHONPATH=. .venv/bin/python pipeline.py --dry-run
PYTHONPATH=. .venv/bin/python pipeline.py
```

Individual fetchers:
```bash
PYTHONPATH=. python -m fetchers.firms
PYTHONPATH=. python -m fetchers.gdacs
PYTHONPATH=. python -m fetchers.usgs
PYTHONPATH=. python -m fetchers.openaq
```

Note: use `python -m fetchers.firms` (module syntax), not `python fetchers/firms.py`,
due to the relative import of `config`.

## Known Issues
- OpenAQ rate limiting: some sensor requests return 429 (3 in edition 25). Mitigated with
  `time.sleep(0.5)` between requests and a cap of `MAX_LOCATIONS` (120) stations, the most
  recently reporting first.
- GDACS is slow, answers 400s that are its own database pool timing out, and sometimes hangs
  for hours: it goes stale instead of failing the edition (*Alerts*); see *Data Sources* and
  *Decisions (29 Oct 2026): GDACS* and *Decisions (21 Dec 2026): GDACS stale, not failed* in
  docs/severity-pipeline.md.
- aqi_readings upserts need a unique constraint on (location_id, parameter, recorded_at).
  It is in place (every run's upsert on that conflict key succeeds); for a fresh database:
  `ALTER TABLE aqi_readings ADD CONSTRAINT aqi_readings_location_param_time_key UNIQUE (location_id, parameter, recorded_at);`

### Supabase Data API grants (from October 30, 2026)
New tables created in the `public` schema after October 30, 2026 require
explicit grants before supabase-js or the REST API can access them.
The older tables (events, aqi_readings, sources, categories) are covered below.

The rule (Job): only the service role (the pipeline) writes; anon and
authenticated are read-only. Every migration that adds a table uses this
pattern (as in migrations 002-005):

  alter table public.your_table enable row level security;
  drop policy if exists "your_table readable by everyone" on public.your_table;
  create policy "your_table readable by everyone"
    on public.your_table for select to anon, authenticated using (true);
  revoke all on public.your_table from anon, authenticated;
  grant select on public.your_table to anon;
  grant select, insert, update, delete on public.your_table to service_role;

A view gets the same `revoke all`, then `grant select` to anon and to
service_role. Without the grants, the API returns "permission denied". The
older tables (events, aqi_readings, sources, categories) predate this pattern:
anon could still UPDATE them (RLS stopped it, the grant didn't). Migration 007
put them on it, keeping anon's SELECT while the old site read events and
aqi_readings. Migration 009 (30 Oct) made them private once the Situation Report
stopped reading them: RLS on, no read policy, and no grant to anon or authenticated
(an anon-key read gets 401 "permission denied"). Only the service role reads and
writes them.

## Tests

Offline tests (no network, no credentials), from pipeline/:
```bash
.venv/bin/pip install -r requirements-dev.txt   # once; pytest is dev-only
.venv/bin/python -m pytest
```
Supabase is a fake (`tests/fakes.py`) and the fetchers are stubbed, so tests never write
real rows or create `pipeline_runs` rows; `tests/conftest.py` also blocks data.gov.in
outright. If you pipe the output (into `tail`, say), use `set -o pipefail` so a failing
run still fails.

## Working on the pipeline
The timer runs `pipeline/.venv/bin/python pipeline.py` straight from the main checkout:
whatever is there at the next firing runs, uncommitted edits and packages installed into
its `.venv` included. So:
- Keep the main checkout on `main`. Never switch branches or install packages in it.
- Build each work item in its own git worktree (`git worktree add -b fix/x
  ../sentinel-x main`) with its own `pipeline/.venv`. Symlink its `pipeline/.env` and
  `pipeline/sentinel_archive.db` to the main checkout's: a non-dry run archives and then
  deletes from Supabase, so a separate archive file would strand the deleted rows.
- One work item at a time: test (`.venv/bin/python -m pytest`, then
  `PYTHONPATH=. .venv/bin/python pipeline.py --dry-run`), commit, then in the main
  checkout `git merge --ff-only <branch>`. Code that needs a migration merges only after
  Job has applied it.
- Check the next live edition. Revert only if the changed stage itself fails; an outage at
  an unrelated source (GDACS, FIRMS, OpenAQ, data.gov.in) is not a reason to revert. Keep
  the merge and report the outage.
- One session on `main` at a time: when a frontend session works in parallel, only one
  merges into or pushes `main` at a time. Check `main` = `origin/main` before merging. A
  commit on local `main` that isn't pushed goes out with the next push of `main`, so tell
  the other session before pushing.
- Pipeline merges before frontend: a change the site will read (new figures, a table, a
  column) merges and is verified on a live edition first. Then give the field names to the
  frontend in docs/situation-report-plan.md (*Delivered by the pipeline session*), with the
  first edition that writes them.
- Tests and dry runs never create `pipeline_runs` rows (a row is an edition); only the
  timer's runs do.
- Removing a worktree after merging and pushing: check it is clean and merged, delete its
  two symlinks first (so nothing can reach their targets), then `git worktree remove
  <path>` (no `--force`) and `git branch -d <branch>`.
- Before pushing: no secrets (`.env`, keys), no local paths, and no raw FIRMS archive or
  `sentinel_archive.db` in the repo.

## Severity thresholds

All severity thresholds live in `severity.toml` (drafts, tune freely); never
hard-code them. `severity_config.load()` reads and checks it. Design and
build plan: `docs/severity-pipeline.md` at the repo root.

## Backfill

Run historical load (from pipeline/ directory):
```bash
PYTHONPATH=. python backfill.py --source all --days 90
PYTHONPATH=. python backfill.py --source usgs --days 365
```

FIRMS isn't backfilled into `events` (its hotspots don't go there since 29 Oct 2026);
older fire data comes from the SP archive (`tools/pull_firms_archive.py`).

## Archive

Run archive.py to copy old Supabase data to local SQLite (sentinel_archive.db):
```bash
PYTHONPATH=. python archive.py
```

- Archives events older than 30 days
- Archives aqi_readings older than 7 days
- FIRMS hotspots: `pipeline.py` passes each run's fetch to `archive.store_hotspots()`,
  which writes them to the same local `events` table straight away (Supabase no longer
  holds them). They are the NRT side of the NRT vs SP fire-count calibration
  (docs/severity-pipeline.md, *Live vs archive fire counts*). Tests use a temporary
  file instead (tests/conftest.py)
- Uses INSERT OR REPLACE, safe to run multiple times
- Does NOT delete from Supabase (cleanup is handled by pipeline.py)

`pipeline.py` calls `archive.run()` directly, immediately before cleanup, on
every invocation, so this does not need separate scheduling. The command
above is for running it standalone. Windows Task Scheduler archival is
fully retired: `setup_task_scheduler.ps1` has been removed from the repo
and the Windows scheduled task has been disabled.

## Cleanup (auto, runs inside pipeline.py)

`_cleanup()` runs at the end of every `pipeline.run()`:
- FIRMS / GDACS events: keep 60 days (no FIRMS rows are written any more; the rule
  clears any stray ones)
- USGS events: keep 365 days
- EONET events: kept for good (not read since 17 Nov 2026; no rule deletes them)
- AQI readings: keep 7 days

The severity stages keep their own windows: `fire_events` 14 days
(`fire.events_retention_days`, fire.py) and `desk_watch` subjects not updated for 14 days
(`watching.keep_days`, watch.py). Nothing deletes `pipeline_runs`, `desk_items`,
`desk_item_snapshots`, `desk_watch_snapshots`, `category_status`, `fire_day_points` or
`fire_baseline`: past editions are read from them. Never delete those rows by hand either
(deleting a run or an item cascades to its snapshots).

## Stack
- Python 3.13 on the Pi (3.11 or later: `severity_config.py` uses `tomllib`)
- supabase-py
- requests
- python-dotenv
- python-dateutil
- shapely (+ numpy): India outline / district geometry for the severity desk

## Environment Variables
- SUPABASE_URL
- SUPABASE_SERVICE_KEY
- FIRMS_MAP_KEY
- OPENAQ_API_KEY
- DATA_GOV_IN_API_KEY (data.gov.in key for CPCB's real-time AQI feed; without it
  the air item uses OpenAQ)
- NOTIFY_WEBHOOK_URL (optional; failure and staleness alerts, see notify.py)

## Data Sources
- FIRMS: fire hotspots (India bbox: 68.7,8.4,97.4,37.1); read by the fire stages from
  the fetch, stored as `fire_events` / `fire_day_points` and in the local archive, not
  in `events`
- EONET (NASA's natural-event tracker): retired on 17 Nov 2026, after edition 85. It fed
  no desk item and carried the same storms and wildfires as GDACS (same ids). Its 201
  rows in `events` (24 Nov 2025 to 6 Nov 2026) and its `sources` row stay, and nothing
  deletes them; editions 1-85 keep it in `pipeline_runs.sources`, editions from 86 don't
  have it
- GDACS: two queries a run on the search API (`fetchers/gdacs.py`), filtered with
  `eventlist` (the API ignores `eventtypes`): floods and cyclones first (~11 features, one
  page; what the desk levels), then wildfires (~2 pages, Indonesia's match `country=IND`; the
  fire desk's forest-fire trigger). Each query is all or nothing, and the two are independent:
  the wildfire query runs even when floods and cyclones failed. A failure of either leaves
  GDACS stale for the run, not failed (*Alerts*): `fetch_detailed()` raises
  `fetchers.PartialFetch` with what did answer (rows, alerts, `floods_cyclones_ok`,
  `wildfires_ok`, both queries' `parts`) and `pipeline._run_fetcher` keeps it. The desk reads
  `floods_cyclones_ok`, the fire desk `wildfires_ok`, so a stale wildfire query doesn't freeze
  floods and cyclones, nor the other way round. `fetch()` alone (backfill) raises only the
  floods and cyclones error. **One retry layer** (from 21 Dec 2026): every request is a single
  try, with no retry from the shared HTTP layer (`timeout_retries=0`) and none after an HTTP
  error (the 10 s and then 60 s retry of 27 Nov to 20 Dec are gone: stacked, they ran up to
  ~10 min on a GDACS that was down). A query that failed is tried once more by the pipeline
  late in the run (`_retry_failed_gdacs`): after the other three fetchers, at least
  `config.GDACS_LATE_RETRY_MIN_GAP_S` (180 s) after the failed try and before anything reads
  GDACS, so an answer reaches the same edition. Only the failed query runs again
  (`fetch_detailed(resume=extras["resume"])`); the result is built again from both. Every
  captured 400 is GDACS's own `Timeout expired. ... obtaining a connection from the pool`
  (its database pool), so nothing we send causes it. Read timeout `config.GDACS_READ_TIMEOUT_S`,
  90 s (the others keep 30 s); each page's time is logged. Until 28 Nov 2026 a third query
  fetched earthquakes for `events` only (best effort); USGS levels the desk's quakes and
  nothing read GDACS's. Its rows stay in `events` until the 60-day cleanup, archived
  first like every GDACS row. Each query's status, count, time, `attempt` and error go into
  `pipeline_runs.sources.GDACS.parts`, failed queries included. `attempt` is the try that gave
  the record (1, or 2 for the late retry); after a late retry the part also has `first_try`
  (`status`, `error`, `duration_s` of the first try) and the `http_errors` of both tries.
  Every 4xx/5xx answer GDACS gives (also one the late retry got past), and a 200 that isn't
  JSON, is in `parts.<query>.http_errors` (`page`, `attempt`, `status`, `url`, `body` = the
  first 500 characters, `took_s`; credentials stripped by `runs.redact_part`), and a failed
  query has `parts.<query>.url`, the last request it made. (`parts.<query>.retried`, the 60 s
  retry, was recorded from 27 Nov to 20 Dec 2026.) GDACS's `events` rows are now only
  floods and cyclones in the India box, so a quiet stretch can leave none: the staleness
  check logs that and doesn't alert (`SPARSE_SOURCES`)
- USGS: earthquakes (India bbox, min magnitude 4.0), the 90 days up to the run: since
  27 Nov 2026 `endtime` is the run's own time to the second (UTC). USGS reads a date alone
  as 00:00 UTC, so the old date-only `endtime` cut off each day's quakes until the next day
- OpenAQ: AQI readings for Indian cities (PM2.5, PM10, NO2) into `aqi_readings` (no
  longer read by the site); the air item's fallback
- data.gov.in (CPCB real-time AQI, `datagov.py`): the air desk item's primary source,
  read by the air stage only (not a fetcher, writes no rows of its own)

## Supabase Tables
- events: disaster events from GDACS and USGS (EONET until 17 Nov 2026, FIRMS hotspots
  until 29 Oct 2026);
  service role only since migration 009
- aqi_readings: air quality readings; service role only since migration 009
- pipeline_runs: one row per non-dry run; id is the edition number (runs.py);
  severity_config = severity.toml as that edition ran it, the same dict every
  severity stage got (migration 008). Editions 1-28 are backfilled from git history
  (`tools/backfill_severity_config.py`: the main checkout's reflog gives each run's
  commit), marked `_backfill: {commit, certain, note}`; manual runs (1, 9, 10) are
  not certain, only assumed to be from the main checkout
- sources: one row per source, plus freshness columns written every run
  (last_success_at = last good fetch, newest_observation_at, last_new_data_at)
- fire_events: FIRMS hotspots clustered per UTC day, with district/state (fire.py);
  views fire_district_daily, fire_state_daily
- fire_day_points: the same fire events per UTC day as compact map points, kept for
  good (fire.py, migration 008); see *Fire events*
- fire_baseline: seasonal norm, mean daily fire events per state per week (baseline.py)
- desk_items: severity desk, one row per item with a 1-4 level (desk.py)
- desk_item_snapshots: one row per desk item per run, with its title, place_name,
  latitude and longitude as of that run (migration 008; null before it); views
  desk_daily_max (most severe open item per IST day) and desk_last_level3
- desk_watch: watching list, distance to the next level and trend per subject (watch.py)
- desk_watch_snapshots: desk_watch as of each run, every subject (watching or not),
  without the trend (watch.py, migration 008)
- category_status: one row per category per run; view category_status_latest

## Fire events
`fire.py` runs first of the severity stages: nominal/high-confidence FIRMS
hotspots, minus the static heat-source mask (data/static_heat_cells.json,
built in step 5), are clustered per UTC day (1.5 km single linkage) and
placed in a district (data/india_districts.geojson). Each run rebuilds
today and yesterday in fire_events and keeps 14 days. It also rewrites those
days in fire_day_points (one row per day, kept for good; a day is final once it
leaves the FIRMS window): `points` = one array per fire event, earliest first,
[latitude, longitude, hotspots, frp_max, first_seen, state], first_seen in
minutes after 00:00 UTC that day (a past edition shows only the events seen by
its `figures.data_to`), state an index into `states`. ~8 KB a day in late
October. Fire items' `figures.large_fires_near_people[]` carry each fire's
latitude/longitude.

## Fire baseline (one-off)
The static mask and the seasonal norm come from the FIRMS VIIRS NOAA-20 SP
archive: the mask from `fire.static_mask.years` (2020-2025) and the seasonal norm
from `fire.baseline.years` (2023-2025, the recent regime; 15 Nov 2026). ~293 five-day
requests per four years, ~2,600 FIRMS transactions for 2020-2023, paced on the key's
transaction count; raw CSV kept outside the repo, in `<firms-archive-dir>`:
```bash
PYTHONPATH=. .venv/bin/python tools/pull_firms_archive.py --start 2020-01-01 \
    --end 2025-12-31 --cache-dir <firms-archive-dir>
PYTHONPATH=. .venv/bin/python tools/build_fire_baseline.py \
    --cache-dir <firms-archive-dir> --upload
```
Outputs data/static_heat_cells.json, data/fire_baseline.csv and the
fire_baseline table (migration 004). Rerun only to change years or parameters.
The mask has two parts: cells SP labelled static (type 1/2/3, `min_detections`), and
**persistent** cells: at least `persistent_days` (10) distinct detection days, any type, in
each of at least `persistent_years` (2) separate years. Persistent cells that a person has
checked on satellite imagery and found to be fields or forest are listed in
`data/static_mask_exclusions.toml` (name, lat, lon, radius_km; edit it and rebuild); the
rule never masks a cell within radius_km of one. The build logs how many cells each part
contributed and whether each excluded site ended up unmasked.

## Severity desk
`desk.py` runs after the events / aqi_readings writes: quakes (USGS, within
100 km of India or M6+ in the box), floods and cyclones (GDACS India alerts
from `gdacs.fetch_detailed()`) become desk items with a level, a reason and
open / escalate / close rules; a failed source leaves its items "last-known".
A cyclone's position is the storm's: GDACS's point for a cyclone is the latest observed
track point, at the episode's `todate` (checked on six storms, 29 Oct 2026), so the
item moves with each episode; `figures.position` = {latitude, longitude, at}.
Cyclone winds and track (from 30 Oct 2026): the search API gives only a storm's peak
wind (`severitydata`, kept as `figures.severity`), so for each current India cyclone
the fetcher reads the event's record and then its advisory timeline (2 requests,
~2-4 s; best effort, recorded in `pipeline_runs.sources.GDACS.parts.tracks`, never
fails the run). Observed advisories only, wind m/s -> km/h. Figures: `wind_kmh`,
`wind_at` (the latest advisory's), `peak_wind_kmh`, `peak_wind_at`, `track` (oldest
first: `at`, `latitude`, `longitude`, `wind_kmh`, `storm_status`, `state`, `district`;
state/district from the fire stage's district boundaries, null at sea), `landfall`
(the first point over land after one at sea, same fields, or null) and
`advisories_stopped`. Reason: "GDACS Orange alert, 102 km/h winds (peaked at 222
km/h)"; without a track, "222 km/h peak winds". A run without a track keeps the
stored one while the episode is the same. Close rule: a cyclone whose latest advisory
(`todate`) is older than `gdacs.lifecycle.cyclone_finished_after_hours` (24) is
finished even while GDACS lists it as current (`advisories_stopped`; reconcile's
`ended`): the open item closes with that run's data, and it reopens only on a new
advisory. While GDACS's floods and cyclones query is stale (a failed run, not a quiet one) this
rule isn't read: no cyclone closes and no flood or cyclone level drops until GDACS answers.
India's outline is `data/india_outline.geojson` (see data/README.md).
`air.py` adds one national air-quality item (`air:IN`). Primary source: CPCB's
real-time AQI on data.gov.in (`datagov.py`, 4 requests): CPCB's own sub-indices,
station AQI = highest sub-index (3+ pollutants incl. PM2.5 or PM10), city AQI =
mean of its stations; reason "CPCB AQI, real-time (unvalidated)", item source
DATAGOV. The API hangs requests with Python's default user agent, so datagov.py
sends its own. Fallback when the feed fails, its snapshot is older than
`air.datagov.max_snapshot_age_hours`, it has fewer than `air.min_fresh_cities`
cities, or it looks incomplete (stations or cities below `air.datagov.min_complete_fraction`,
0.7, of the median of the last `typical_runs` accepted snapshots, read from
`pipeline_runs.sources.DATAGOV`; until 3 of them carry station and city counts the record count
stands in). An incomplete snapshot is read once more after 90 s
(`incomplete_retries`, `incomplete_retry_wait_s`) before falling back, because the feed is
rewritten for a minute or so after each hourly update; stale and failed reads aren't repeated: 24 h means at CPCB / AirNow monitors on OpenAQ (~36 listing requests plus
up to `air.max_history_requests` history requests, ~3 min), reason "approx. CPCB
band", item source OPENAQ. OpenAQ readings older than the data behind the item's
current level don't count (`air.level_data_from`), so the fallback never replaces a
level with older data; and if no station near Poor yields a 24 h mean, the item stays
last-known rather than closing. Either way a city counts as Severe only after
`air.severe_confirm_runs` assessments in a row. With neither source usable the
item stays last-known and the reason says why. Each city in `figures.cities` (Poor or
worse, either source) has `latitude`/`longitude` for the map: the mean of the stations
counted for it, skipping coordinates outside India's bounding box; null if none has
any. Each feed attempt updates the
DATAGOV sources row (migration 006) and pipeline_runs.sources; a snapshot that is rejected
is recorded as `stale` or `incomplete` (not `ok`; migration 010 allows the two values), with
the reason as its error, and `stations` / `cities` counts are stored for the next check. Tests never reach
data.gov.in (tests/conftest.py drops the key and blocks requests).

## Fire desk
`fire_desk.py` runs right after the fire stage and turns its fire_events rows
into one item per state (`fire:<state slug>`, e.g. `fire:madhya-pradesh`).
The level comes from yesterday (UTC) once FIRMS holds all of it
(`[fire.complete_day]`): its night-pass hotspots (from 14:00 UTC) must span 60+
min, i.e. two of the night pass's 2-3 orbits (18:20-22:20 UTC). Until then no
levels are set and open items keep the last complete day's levels as
last-known ("27 Oct incomplete in FIRMS (...)"). Items levelled on an
incomplete day before the rule (editions 26-27) are restored to their last
complete-day snapshot (`restore_complete_levels`), and their fire trend points
in `desk_watch` are dropped. The level: the day's fire events over the state's norm for
that week (`data/fire_baseline.csv`), counted from `fire.min_fire_events`
events; a large fire near a city (`data/india_places.csv`) is Level 4. These
FIRMS-derived levels are capped at `fire.ratio_level_cap` (3) / `fire.near_people_cap` (4: no cap in
effect); live (NRT) and archive (SP) counts agree, checked for Aug-Sep 2026. A current Orange or Red GDACS wildfire alert
in the state (never Green) lifts the item to Level 3 regardless. Today's events so far are in
`figures.today` (marked partial) and never set the level. `figures.state_rank` is the
state's national rank by fire events that day among every state with fires
(`states_with_fires`; equal counts share a rank, `rank_shared`). Items close after
`fire.lifecycle.close_after_hours` (120: five days) of complete days below Level 2,
counting only days a run assessed (`figures.quiet_days`, from `figures.quiet_since`): a day
FIRMS was empty, failed or incomplete neither counts nor restarts the count. Each assessed
day's night-pass hotspot count, and the count 16 days earlier (the same NOAA-20 tracks) from
the local archive, go into `pipeline_runs.sources.FIRMS.night_pass`; no rule reads them, and
a failed read never fails the run. If FIRMS fails, has no rows for yesterday, or
yesterday is incomplete, open items stay last-known; if GDACS's wildfire query fails,
they keep their last known alerts (`wildfires_ok`; since 29 Nov 2026 the wildfire alerts
count even when GDACS failed on its floods and cyclones query).
To test threshold changes against the archive before editing
severity.toml: `tools/replay_fire_levels.py --set fire.<key>=<value>` (usage in
docs/severity-pipeline.md, *Tuning fire thresholds*).

## Quiet-day desk
`watch.py` runs last. Each severity stage hands over watch subjects (a value
against the threshold of its next level: quake magnitude, GDACS episode score,
the air city the next level hinges on, each state's fire events) and its
items. It keeps their trend in `desk_watch` (a point per new source update,
not per run), marks them watching within `[watching] margin` of the threshold
or after `rising_updates` updates in a row toward it, and writes a
`category_status` row per category (level or none open, one-line summary,
source). Needs migration 005; a missing table fails the run.

## Migrations
Schema changes are numbered SQL files in `migrations/`. There is no DB URL or
psql on the Pi: Job pastes each file into the Supabase SQL editor. Write them
idempotent, with the Data API grants above, and merge code that needs a
migration only after it has been applied.

All ten are applied:
- 001 `pipeline_runs` and source freshness
- 002 `desk_items` and snapshots
- 003 `fire_events`
- 004 `fire_baseline`
- 005 the quiet-day desk
- 006 the DATAGOV sources row
- 007 read-only grants on the pre-001 tables (applied 29 Oct; an anon-key write gets
  "permission denied" on every table)
- 008 the per-edition archive (applied 29 Oct: snapshot title/place/position,
  `desk_watch_snapshots`, `pipeline_runs.severity_config`, `fire_day_points`, `last_known`
  in `desk_last_level3`)
- 009 the four pre-001 tables private (applied 30 Oct: `events`, `aqi_readings`, `sources`
  and `categories` answer anon with 401; every desk, fire and run table and view still
  reads)
- 010 `sources.last_status` also allows `stale` and `incomplete` (applied 15 Nov: the DATAGOV row
  says why a data.gov.in snapshot wasn't used; Job's run returned "Success")

001-006 were checked on 28 Oct 2026 (every table and view answers), 007-009 with Job's
check queries when applied.

## Schema — events table
id: text (primary key, deterministic)
external_id: text
source: text (GDACS | USGS; EONET until 17 Nov 2026, FIRMS until 29 Oct 2026)
category: text (fire | flood | cyclone | earthquake)
title: text
description: text
severity: text (low | medium | high | extreme)
severity_value: numeric
severity_unit: text
status: text (open | closed)
started_at: timestamptz
closed_at: timestamptz
latitude: numeric
longitude: numeric
place_name: text
geometry: jsonb
source_url: text
raw: jsonb
created_at: timestamptz
updated_at: timestamptz

## Schema — aqi_readings table
id: bigint (auto)
location_id: text
location_name: text
city: text
latitude: numeric
longitude: numeric
parameter: text (pm25 | pm10 | no2 | so2 | o3)
value: numeric
unit: text
recorded_at: timestamptz
created_at: timestamptz

## Key Rules
- Every fetcher returns List[dict] matching Supabase schema exactly
- IDs must be deterministic, built from source data, never random UUIDs
- Always upsert, never plain insert (conflict key: id column)
- A fetcher must never crash the whole pipeline, but it must not swallow
  top-level failures either: per-row/per-feature errors are caught and
  skipped inside the fetcher, but a request or response-parse failure
  propagates out of `fetch()` so `_run_fetcher()` can catch it and mark that
  source failed for the run, without halting the others
- Log clearly: source name, rows fetched, rows upserted, any errors
- Never hardcode credentials, always read from environment variables
- Failures (after the retries): GDACS never fails the run, whether it times out or answers
  an error: it goes stale (`runs.STALE_ON_FAILURE`, *Alerts*), after the pipeline's one late
  retry of the query that failed. FIRMS fails it only if FIRMS also timed out in the previous
  run (`FAIL_ON_SECOND_TIMEOUT` in pipeline.py, read from its `sources.last_status`); other
  sources fail at once. Any other fetch error fails the run at once.
- A run that fails (exit 1; see *Alerts* for what marks the edition failed, for GDACS's 24 h
  rule and for the alert of an ok edition, which exits 0), or where
  FIRMS/USGS/OpenAQ go stale, sends an alert via
  notify.py if NOTIFY_WEBHOOK_URL is set (FIRMS's age: its newest observation on its
  `sources` row; USGS's: its newest row in `events`; OpenAQ's: `aqi_readings`); GDACS is event-driven and
  is never alerted on row age, only on the fetch itself staying stale for 24 h

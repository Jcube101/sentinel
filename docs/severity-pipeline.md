# Sentinel — Severity & Fire-Event Pipeline (brief for Claude Code)

Status: **complete.** Build steps 0-7 were done on 21 Oct 2026; this file was last
updated on 30 Oct 2026. They are merged and run on the Pi three times a day, and
migrations 001-010 are applied (checked 30 Oct: every table and view the site reads
answers through the Data API, and the four older tables refuse anon). *Where things
stand* lists the changes since and how far each has been verified. The site that reads
these tables, the Situation Report, has been live since 29 Oct 2026
(docs/situation-report-plan.md). What is left is under *Follow-ups*, *Open*.
Written 20 Oct 2026 after the Sentinel redesign session.
Design reference: "Sentinel — Design Directions" canvas, artboards **A2 · Desk ranked by severity** and **A2 · Quiet-day desk**.

## Where things stand (30 Oct 2026)

Every run is an edition (`pipeline_runs.id`). Edition 1 ran on 20 Oct; the latest checked,
edition 32 (30 Oct, 14:30 IST), was ok: 200 s, every source ok. Of editions 1-32, two
failed: 10 (a GDACS HTTP error, which still fails a run) and 19 (a single FIRMS timeout,
which no longer does).

| Change | Merged | Verified |
|---|---|---|
| Steps 0-7: runs, desk, air item, fire events, baseline, fire desk, quiet-day desk | 20-21 Oct | Steps 0-2 since edition 1 (20 Oct), all eight since 21 Oct |
| data.gov.in as the primary air source (`datagov.py`, migration 006) | 23 Oct | Live since edition 9. The feed returned HTTP 500 in editions 21-22 and recovered by itself; it set the air level in editions 23-25 |
| Air fallback never replaces a level with older data, plus the no-mean guard (decision 6 under *air source*) | 28 Oct | Offline tests and dry runs. Not yet exercised live: the feed has answered in every run since |
| GDACS: 90 s read timeout, each page's time logged | 28 Oct | Live since edition 25; 90 s kept (*Decisions (29 Oct 2026): GDACS*) |
| GDACS: floods/cyclones query first, wildfires and earthquakes after it and unable to fail the run (*Decisions (29 Oct 2026): GDACS*) | 29 Oct | Live since edition 29: floods/cyclones 13 features in 7.8 s, wildfires 180, earthquakes 338, all ok (`pipeline_runs.sources.GDACS.parts`) |
| FIRMS fails the run only after 2 timeouts in a row | 28 Oct | Offline tests. Not yet exercised live: FIRMS hasn't timed out since edition 19 |
| Fire levels only from complete days (night pass in), repair of editions 26-27 (*Decisions (29 Oct 2026)*) | 29 Oct | Live: edition 28 kept the five items at their 26 Oct levels as last-known (27 Oct never completed) and closed nothing; edition 29 levelled 28 Oct, complete (Arunachal Pradesh opened, five de-escalated) |
| Wind speed in the cyclone reason; the air all-clear names the source that assessed it (Part B) | 29 Oct | Offline tests and a dry run |
| P6: each fire state's national rank (`figures.state_rank`, `rank_shared`, `states_with_fires`) | 29 Oct | Offline tests and a dry run |
| P5: each air city's position (`figures.cities[].latitude/longitude`) | 29 Oct | Offline tests, and the air stage run read-only on live data (29 Oct): OpenAQ 12 cities and data.gov.in 19 cities, all placed |
| P7: a cyclone's position is the storm's, with its time (`figures.position`); no new request, see *Severity desk* in pipeline/CLAUDE.md | 29 Oct | Offline tests; six storms checked against GDACS's tracks |
| Migration 008: the per-edition archive (P1-P4) and `last_known` in `desk_last_level3` | applied 29 Oct | Job's check query; through the API the new columns and tables answer, and an anon write is refused |
| P1: each snapshot keeps the item's `title`, `place_name`, `latitude`, `longitude` | 29 Oct | Live since edition 29: 8 snapshots, all titled and placed (no position for air and for fire states with no fires) |
| P2: `desk_watch_snapshots`, every watch subject per run | 29 Oct | Live since edition 29: 41 rows, 2 watching |
| P3: `pipeline_runs.severity_config` per edition; editions 1-28 backfilled from git history (`tools/backfill_severity_config.py`) | 29 Oct | Live since edition 29. Backfill run 29 Oct: editions 1-28 stored, 1, 9 and 10 marked not certain (manual runs) |
| P4: `fire_day_points`, fire map points per day kept for good; fire positions in `large_fires_near_people` | 29 Oct | Live since edition 29 (28 Oct: 265 events). 19-27 Oct copied from `fire_events` on 29 Oct, every count and point checked; nothing earlier was stored |
| Part C: FIRMS hotspots no longer go to `events`; they go to the fire stages and the local archive (`archive.store_hotspots()`); FIRMS's staleness reads its `sources` row | 29 Oct | Live since edition 31: `events` got 141 rows (EONET 2, GDACS 11, USGS 128), 2,242 hotspots stored locally, FIRMS staleness ok from `sources` (12.5 h) |
| Part C: migration 009, `events`, `aqi_readings`, `sources` and `categories` private | applied 30 Oct | Job's check query; an anon-key read gets 401 on the four, 200 on every desk, fire and run table and view; no anon write anywhere |
| Cyclones: closed once the latest advisory is over 24 h old, reopened by a new one; the latest wind next to the peak, the track and the landfall from GDACS's advisory timeline (*Decisions (30 Oct 2026): cyclones*) | 30 Oct | Live in edition 32: ARNAB-26 closed (last advisory 28 Oct 06:00 UTC), "GDACS Orange alert, 102 km/h winds (peaked at 222 km/h)", peak 27 Oct 12:00 UTC, landfall 27 Oct 18:00 UTC in West Godavari, Andhra Pradesh; the track requests took 8.9 s (`pipeline_runs.sources.GDACS.parts.tracks`). Reopening: offline tests only |
| Missed-edition alert: the first run after a gap names the scheduled slots with no `pipeline_runs` row (`runs.missed_slots`) | 15 Nov | Offline tests; checked against all 78 editions: it flags only the 6 Nov outage (14:30 and 20:30 IST). Live check: editions 80-82 ran with no false alert; a real gap hasn't happened since |
| data.gov.in completeness guard (`air.datagov.min_complete_fraction`, `typical_runs`) and `stale` / `incomplete` DATAGOV statuses (migration 010) | 15 Nov (migration 010 applied the same day) | Offline tests. Evidence: 8 of 42 data.gov.in editions (30 Oct - 15 Nov) had 47-442 stations against ~540; edition 37 (117 stations) closed the air item on a false all-clear, edition 60 (80) read "2 cities". Includes one re-read after 90 s (15 Nov, 15:35: 737 records, a minute later 3,228). Live check: edition 83 (17 Nov, 02:30 IST) |
| Fire baseline 2023-2025 (mask from 2020-2025, persistence rule, exclusion file), 40 events / 6× Level 3, `level_4_min_hotspots` 2, `ratio_level_cap` 3, `near_people_cap` 4 (*Decisions (15 Nov 2026)*) | 17 Nov (`fire_baseline` uploaded: 1,924 rows, norm years 2023-2025) | Offline tests; replays (above); dry run on the merged code (Maharashtra L2 at 2.36×, Gujarat L1, no Level 3/4, no cap in play). Live check: edition 83 (02:30 IST) is the first under it |
| Fire items close after 5 complete days below Level 2 (`fire.lifecycle.close_after_hours` 120, was 48); close-line hysteresis tested and rejected (*Follow-ups*) | 17 Nov | Replays 2020-2025 and live NRT: reopens within 3 days 40% -> 15% of closes, open items a day 1.8 -> 3.1. Dry run. Live check: items stay open through five quiet days; first closes from 22 Nov |
| EONET retired: not fetched, its 201 `events` rows kept for good (*Decisions (17 Nov 2026)*) | 17 Nov | Offline tests; dry run (no EONET request, every stage as in edition 85). Live check: edition 86 (18 Nov, 02:30 IST) |
| An edition fails only when something the desk depends on failed (`DESK_SOURCES`, OpenAQ when the air item fell back to it, a severity stage, the edition's record); other failures still alert (*Decisions (17 Nov 2026)*) | 17 Nov | Offline tests; dry run (exit 0, no closing failure line). Live check: edition 86 |
| GDACS floods/cyclones query: one retry of a 4xx/5xx answer, a single request after 10 s with no timeout retries of its own (`gdacs.HTTP_ERROR_RETRY_WAIT_S`; 60 s from 29 Nov, `config.GDACS_HTTP_RETRY_WAIT_S`); if it times out, GDACS fails on the HTTP error; `pipeline_runs.sources.GDACS.parts.floods_cyclones.retried` | 27 Nov | Offline tests; dry run. Cause: edition 114 (27 Nov, 14:30 IST) failed on GDACS after two read timeouts and a 400; edition 115 was fine. Live: `retried` 0 in edition 116 (28 Nov, 02:30 IST; its wildfire and earthquake queries got a 400). GDACS's 400 body is its own database pool timing out (`Timeout expired. ... max pool size was reached`), so the error is transient. Live: edition 119 (29 Nov, 02:30 IST), a 400 after 60 s, the retry 10 s later a 400 after 55 s, so GDACS failed the edition; edition 118 had read the same dates fine and edition 120 did too. A failed query's `retried` isn't in `pipeline_runs` (the fetch raises and its `parts` are lost), only in the log (`retrying once in 10 s`, `the retry answered HTTP 400`); recorded from 29 Nov (below) |
| USGS window ends at the run's own time: `endtime` to the second, UTC (was today's date, which USGS reads as 00:00 UTC); `starttime` stays a date, 00:00 UTC only widens the 90 days; backfill's own dates unchanged | 27 Nov | Offline test (a quake from earlier today, UTC, is fetched; it fails on the old window); dry run. Cause: every quake item reached the desk a UTC day late, 10-31.5 h after the quake (us6000ud3i: 24 Nov 01:32 UTC, first in edition 108); the `events` rows lagged the same way. GDACS's date-only `toDate` covers the whole day (TC AKVAN-26 began 16 Nov 18:00 UTC and opened in edition 83, run 21:04 UTC that day): no change there. Live check: edition 117's log shows `endtime=2026-11-28T09:...` |
| GDACS earthquakes no longer fetched: two queries a run (floods/cyclones, wildfires); the quake query fed `events` only (USGS levels quakes) and was a third request on an API whose 400s are its own pool running out. Its rows stay until the 60-day cleanup, archived first (4 in `events`, 5-29 Oct). An event-driven source's empty `events` no longer alerts "never ingested" (`SPARSE_SOURCES`): GDACS's rows are now floods and cyclones only, the newest TC AKVAN-26 (16 Nov), so a quiet stretch could empty them from mid-January | 28 Nov | Offline tests; dry run. Live check: edition 117 has no `parts.earthquakes` |
| GDACS wildfire query: the same one retry of a 4xx/5xx answer as floods/cyclones (one per query, a single request after 10 s, none on timeouts); if the retry fails too, fire items keep their last known alerts as before; `pipeline_runs.sources.GDACS.parts.wildfires.retried`, 1 also when the query still failed (the retry is recorded before its request) | 28 Nov | Offline tests; dry run. Cause: edition 116's wildfire query got a 400 (GDACS's own database pool timing out), so fire items went without that run's alerts. Live check: `parts.wildfires.retried` 0 in edition 117; the retry itself on the next wildfire HTTP error |
| A GDACS failure fails the edition but alerts only from the second in a row: GDACS's `sources.last_status` from the previous run must be `error` too (`ALERT_ON_SECOND_FAILURE`, *Decisions (29 Nov 2026)*) | 29 Nov | Offline tests: a first failure exits 0 with the edition failed and an open cyclone last-known; a second in a row, or a first one alongside any other failure, exits 1. A dry run with GDACS forced to fail read GDACS's `ok` from edition 120 and exited 0. Live check: the next GDACS failure |
| GDACS queries independent: the wildfire query runs even when floods/cyclones failed, and its alerts are kept (`fetchers.PartialFetch`; the fire desk reads `wildfires_ok`, not GDACS's status); `parts` for every query, failed ones included (status, error, retried); the HTTP-error retry waits 60 s (`config.GDACS_HTTP_RETRY_WAIT_S`, was 10 s). Edition status rules unchanged | 29 Nov | Offline tests, failing on the old code (the wildfire query never asked, no parts in the record, the fire desk dropping the alerts, a 10 s wait); dry run. A dry run with the floods/cyclones request forced to answer 400 waited 60 s, retried, ran wildfires (164 features, 14 India alerts kept) and would have recorded both queries' parts, the edition failed without an alert. Live check: the next floods/cyclones failure's `parts` |
| GDACS goes stale, not failed (`runs.STALE_ON_FAILURE`): the edition stays ok, items stay last-known, nothing closes or drops (`desk.gdacs_floods_cyclones_ok`, `wildfires_ok`); one retry layer (the shared layer's off, the 60 s retry gone) and one late retry after the other fetchers, 180 s floor (`_retry_failed_gdacs`); alert once GDACS has been stale for 24 h (`_gdacs_staleness`, `config.GDACS_STALE_ALERT_AFTER_H`); `parts.<query>.attempt` and `first_try` replace `retried`. Replaces the 29 Nov rule above (*Decisions (21 Dec 2026)*) | 21 Dec | Offline tests (43 fail on the old code: the stale edition, nothing closing over four stale editions, no stacked retries, the late retry, the 24 h alert and no repeat alerts). Three dry runs on real data on 21 Dec, an open cyclone seeded in memory: *normal* (both queries answered in 8 s; nothing stale; the seeded cyclone, absent from GDACS's list, closed as before; exit 0, 406 s), *both queries forced to answer GDACS's own pool-timeout 400* (edition would be ok, `GDACS stale (floods/cyclones, wildfires failed), its items last-known`; retry at +183 s, failed again; the seeded cyclone stayed open at Level 3, last-known, `changes: none`; fire items kept; exit 1 and an alert, since GDACS's last good fetch, 19 Dec 15:03 UTC, is 30 h old; 472 s) and *first try forced to fail* (the retry at +182 s read the real GDACS, 13 and 124 features, `late retry ...: answered`; exit 0; 442 s). The runs are dominated by the air stage's OpenAQ fallback this evening (data.gov.in had 3 cities; about 5 min); a forced failure costs about a minute more than a normal run (the 180 s floor; the failures were instant), a real pool-timeout 400 arrives 40-74 s into the request (not instantly as forced here), so a real failure costs about 1.5-2.5 min per try, the retry's wait overlapping the USGS and OpenAQ fetches, and a GDACS that hangs costs at most 4 requests of 90 s (6 min), where the stacked retries ran up to ~9-12 min (estimates from the timeouts, not measured). Live check: the first edition after the merge (the 14:30 IST one) |
| An edition that is ok exits 0, always; an ok edition's alert is sent by the run (`notify_failure.alert_ok_edition`, one message, same channel and `alerts.log`), exit 1 and the OnFailure alert only for a failed edition (*Decisions (21 Dec 2026)*, point 7) | 21 Dec | Offline tests (20 fail on the old code: an ok edition from a GDACS outage past 24 h, a failed `events` / `aqi_readings` write, the archive, a dry run, the one-alert-per-outage count, a refused webhook; 3 guard that a failed edition still exits 1 and sends no second message). Dry run on real data on 21 Dec with both GDACS queries forced to GDACS's own 400 and an open cyclone seeded in memory: `run: dry run ok (GDACS stale (floods/cyclones, wildfires failed), its items last-known); alerting for: GDACS stale for 30 h`, **exit 0** (it was 1 before), nothing sent, nothing in `alerts.log`; 470 s. The alert's text and the send are tested offline with a fake webhook, not sent for real. Live check: the 14:30 IST edition |
| Fire quiet clock counts only assessed days (`figures.quiet_days`); each assessed day's night-pass count and the one 16 days earlier recorded in `pipeline_runs.sources.FIRMS.night_pass`, read by no rule (*Decisions (22 Dec 2026)*) | 22 Dec | Offline tests (the gap test fails on the old code); close times of the three open items unchanged. Live check: edition 188 (22 Dec, 02:30 IST): ok, `quiet_days` seeded as expected, no item changed, night pass 258 against 449 |
| Only Orange and Red GDACS wildfire alerts lift a fire state to Level 3 (`fire.gdacs_wildfire_alert_levels`); Green alerts are dropped | 15 Nov | Dry run: Madhya Pradesh (Level 3 since edition 59 on Green alerts, 0.88× norm) de-escalates to Level 1. Live check: pending |

## The problem

FIRMS returns **hotspots** — individual 375 m satellite pixels that read hot — not fires.
Every other source returns **events** (one quake, one cyclone, one flood). A typical run
has ~2,000 FIRMS rows vs ~6 quakes, 1 flood, 1 cyclone, so fires swamp every count,
stat strip and ranking. Raw counts are not comparable across sources.

The fix is in the pipeline (Pi, Python → Supabase), not the UI.

## Goal

Every desk item carries a **severity level 1–4** on one shared scale, and the frontend
ranks by level (then novelty), never by raw count. Fires reach the UI as **fire events
aggregated by district**, with hotspots kept only as supporting evidence.

## Work items

### 1. Cluster FIRMS hotspots into fire events
- Group hotspots within ~1–2 km of each other in the same 24h window into one fire event
  (e.g. DBSCAN on lat/lon with haversine, or a simple grid-cell merge — pick whatever
  runs comfortably on the Pi 3x daily).
- Per event store: centroid, hotspot count, max/sum FRP (fire radiative power — FIRMS
  provides it per pixel), first/last seen, confidence mix.
- Filter to nominal + high confidence.
- Then roll events up by **district** (needs an India district boundaries file — check
  licensing; a GeoJSON from a public source is fine) → "fire activity in N districts".

### 2. Seasonal baseline for fires
- Pull FIRMS archive for the same calendar week in prior years (e.g. 2023–25) for India.
- Store a baseline per week (and ideally per state) → compute `ratio_to_norm`.
- October Punjab/Haryana stubble burning should read as "seasonal", not an emergency.

### 3. Severity mapping (one level per item)
Draft thresholds, to be tuned (the values in use are in `pipeline/severity.toml`; fire's
changed in *Decisions (21 Oct 2026)*, and air reads CPCB's AQI from data.gov.in first):

| Source | 1 Minor | 2 Elevated | 3 High | 4 Severe |
|---|---|---|---|---|
| GDACS flood/cyclone | green | green + rising | orange | red |
| USGS quake | < M5 | M5–5.9 | M6–6.9 | M7+ |
| OpenAQ air (CPCB AQI bands) | poor | very poor | severe, 1 city | severe, 3+ cities |
| FIRMS fire | at norm | 2–4× norm (draft: 1.25–2×) | 4×+ norm (draft: 2×+) or forest fire | high-FRP fire near population |

- Store `severity_level` + `severity_reason` (human string, e.g. "GDACS orange",
  "1.45× seasonal norm") on each item — the UI shows the reason.
- Check whether **GDACS wildfire alerts** cover India well; if so they may give fire
  severity for free and could replace or cross-check the FIRMS-derived level.

### 4. Per-run snapshots (needed by the redesign)
- Keep a snapshot of every desk item per run (run id, level, key figures) in Supabase,
  not only the latest state. Powers: "since yesterday" diff, item history, trend charts,
  the Edition strip and "← No. 292" navigation.
- Define open / escalate / close rules per category (e.g. fire item opens when ≥ level 2,
  escalates on level increase, closes after 48h at level 1 or no detections).

### 5. Freshness stays first-class
- Keep per-source last-good-fetch timestamps; an item whose source failed is marked
  "last-known" rather than dropped (see OpenAQ empty-pull case in the mockups).

### 6. Quiet-day support (from the quiet-day desk mockup)
- **"Watching" list:** for each category, compute distance to the next level threshold
  and surface anything within a margin (e.g. within 5% of the threshold, or rising for
  3+ runs toward it). Store `next_threshold`, `distance_to_threshold`, recent trend.
- **Per-category status** even when nothing is open: current level (or "none open"),
  one-line summary, source — so the desk shows an "all clear" table instead of an
  empty list.
- **Daily max level** (most severe item per day) for the 14-day strip, and
  **days since last Level 3+** with the item that set it.

## Open questions for Job (answered)
- District rollup vs state rollup for fires — district is more precise, state is simpler. - District is good
  (refined in decision 2: districts are the rollup unit in the data, the desk item is per state)
- How many years of baseline are worth the archive pull - 2 Years (2024–2025)
- Thresholds above are a first guess; review before building. → all drafts live in
  `pipeline/severity.toml`, tunable without code changes.
- "Watching" margin — how close to a threshold counts as worth watching. → spec draft
  (within 5%, or rising for 3 updates) goes into `severity.toml`.

## Decisions (20 Oct 2026)
1. **Schedule:** the timer is correct — 09:00 / 15:00 / 21:00 UTC = **14:30 / 20:30 / 02:30 IST**.
2. **Fire desk unit:** one fire item **per state**, levelled on the state's ratio to its
   seasonal norm, listing its districts ("fire activity in 9 Punjab districts").
   District-level data stays in `fire_events`.
3. **Quake scope:** quakes **within 100 km of India**, plus **M6+ anywhere** in the current
   USGS search box. Hindu Kush / Myanmar M4–5.9 quakes do not become desk items.
4. **Air quality:** one **national** air-quality item. The CPCB band is computed from a
   24 h mean of OpenAQ readings, not official CPCB AQI, so it is marked **approximate**
   in the data (a flag plus the reason string) for the UI to label. (Since 23 Oct this
   describes only the OpenAQ fallback; see *Decisions (21 Oct 2026): air source*.)
5. **GDACS wildfire alerts:** kept **out of `events`** (EONET carried the same alerts
   until it was retired on 17 Nov 2026; nothing reads them from `events`). Used only as the **forest-fire trigger for Level 3**. GDACS has never issued an
   Orange/Red wildfire alert for India (2023–2026, all Green), so it cannot replace the
   FIRMS-derived level. **Since 15 Nov 2026 only Orange and Red alerts lift**
   (`fire.gdacs_wildfire_alert_levels`): a Green alert held Madhya Pradesh at Level 3 from
   8 Nov while it ran at 0.6-0.9× its norm, and left "days since Level 3" at zero. Green
   alerts are not on the item at all.
6. **Migrations:** SQL files in `pipeline/migrations/`, pasted into the Supabase SQL editor
   by Job. Each includes the Data API grants (see `pipeline/CLAUDE.md`).

## Decisions (21 Oct 2026)
1. **Fire level from the last complete UTC day** (yesterday) vs its norm. Today's partial
   count is shown in figures only, marked partial; it never sets the level. "Complete" now
   means FIRMS holds the night pass (*Decisions (29 Oct 2026)*).
2. **Calibration cap:** until the live-vs-archive comparison (follow-ups) is done,
   FIRMS-derived fire levels are capped at 2 (`fire.calibration_cap` in `severity.toml`).
   A current Orange or Red GDACS wildfire alert in the state can still lift an item to Level 3. The reason
   says when the cap lowers a level. (Superseded: the caps were lifted on 15 Nov 2026, *Decisions (15 Nov
   2026)*, and the comparison was answered on 18 Dec 2026, *Follow-ups*, *Done*.)
3. **Fire thresholds:** at least **25 fire events** before any ratio counts, **Level 2 at 2×**
   the norm, **Level 3 at 4×** (replacing the draft 10 events and 1.25× / 2×). A replay of the
   step-6 rules over the 2024-2025 archive (norms from the same data, so in-sample) showed the
   drafts would keep ~6 fire items open on an average day (p90 13) and open ~590 a year: a
   single day's count is bursty (cloud, satellite swath). The new values keep ~1.8 open
   (median 1, p90 5) and open ~240 a year. Level 4 (100 MW within 10 km of 100,000+ people)
   fired on 7 state-days in 2 years. Tune with the replay tool (*Tuning fire thresholds*).

## Decisions (21 Oct 2026): air source
Follow-up "Fresher air source", evaluated and built the same day (`datagov.py`, `air.py`,
migration 006).
1. **data.gov.in is the primary source for `air:IN`, OpenAQ the fallback.** The feed
   ("Real time Air Quality Index from various locations", CPCB) is hourly and ~0.5-1.5 h old;
   OpenAQ's CPCB data had stopped at 18 Oct 14:00 IST. Fall back when the feed fails, has too
   few cities, or its snapshot is older than `air.datagov.max_snapshot_age_hours` (6).
2. **Full CPCB method:** the feed's values are CPCB's AQI sub-indices (not concentrations).
   Station AQI = highest sub-index, only with 3+ pollutants including PM2.5 or PM10; city AQI
   = mean of its stations. On 21 Oct this matched CPCB's 4 PM bulletin for 229 of 239 cities
   (mean difference 4 AQI points).
3. **Reason names the source:** "CPCB AQI, real-time (unvalidated)" from the feed, "approx.
   CPCB band" only from the OpenAQ fallback; `desk_items.source` is DATAGOV or OPENAQ.
4. **Severe guard for unvalidated data:** a city counts as Severe toward Level 3/4 only after
   `air.severe_confirm_runs` (2) consecutive assessments; until then it counts as Very poor.
   Very poor and below count at once.
5. The map's `aqi_readings` stay on OpenAQ. The API hangs requests that carry Python's default
   user agent, so the client sends its own.
6. **The fallback never replaces a level with older data (28 Oct 2026).** In edition 21 the
   feed failed (HTTP 500), and the fallback raised air from Level 1 to 2 using 24 h means that
   ended 23 Oct 21:00 IST. The feed's Level 1 was from 26 Oct 14:00 IST, three days newer.
   Edition 23 dropped it back. Now an OpenAQ reading counts only if it is no older than the
   data behind the item's current level: the feed's snapshot, or the oldest 24 h window of an
   OpenAQ level. Otherwise the item stays last-known with the reason "OpenAQ data runs to …,
   older than the current level (…)". The check runs before the history requests.
   Also kept last-known: a run where stations near Poor were asked for 24 h history and none
   had the 16 hourly values a mean needs. On 27 Oct, OpenAQ's data had just come back after
   3.5 days with under 16 h of it, and the fallback read that as no city Poor and would have
   closed the item.

## Decisions (28 Oct 2026): source timeouts
From a health review of editions 11-24.
1. **FIRMS fails the run only after 2 timeouts in a row.** Edition 19 failed on one FIRMS
   timeout while every other stage worked and the fire desk kept its items last-known. Now a
   FIRMS timeout (after its 3 tries) fails the run only if FIRMS's `sources.last_status` from
   the previous run is also `timeout` (`FAIL_ON_SECOND_TIMEOUT` in `pipeline.py`). If that
   status can't be read, the timeout fails the run as before. HTTP and parse errors still
   fail at once, and a longer outage still trips the 2-day FIRMS staleness alert.
2. **GDACS: no droughts, 90 s read timeout.** GDACS timeouts already never failed the run (it
   is event-driven and has had multi-hour outages where it hangs). The desk doesn't use
   droughts, so they are no longer requested. GDACS alone gets a 90 s read timeout
   (`config.GDACS_READ_TIMEOUT_S`; the connect timeout and every other source keep 30 s), and
   each page's time is logged. 90 s stays until the decision under *Follow-ups*.

## Decisions (29 Oct 2026): complete fire days
Edition 26 (28 Oct, 14:30 IST) levelled 27 Oct on FIRMS data that ended at 09:07 UTC, the
day pass only, and de-escalated Telangana, Chhattisgarh, Maharashtra and Uttar Pradesh to
Level 1 (Telangana on 1 fire event, Chhattisgarh on 0). Edition 27 repeated it. Their quiet
clocks started on 27 Oct, so a quiet 28 Oct would have closed all four. No other fire item
was opened, escalated, de-escalated or closed on an incomplete day: every other judged day
(20-26 Oct) had its full night pass, the last orbit included.
1. **A UTC day is complete once FIRMS holds its night pass** (`[fire.complete_day]`). FIRMS
   rows, 29 Aug-27 Oct 2026: the day pass falls at 05:44-09:37 UTC, the night pass at
   18:21-22:18 UTC in 2-3 orbits ~100 min apart, nothing in between; the first orbit can hold
   a single hotspot. Rule: the day's hotspots from 14:00 UTC on span at least 60 min (two
   orbits). Next-day data is no proof: on 28 Oct FIRMS delivered 27 Oct's last orbit
   (62 hotspots, 21:2x UTC) and 28 Oct's day pass, but not 27 Oct's main orbit (~300).
   In the complete 2024-2025 archive, 719 of 730 nights pass; the other 11 (one orbit with
   no fires, mostly Jul-Sep) are skipped. A night/day count ratio can't tell partial from
   complete (complete days go as low as 0.06).
2. **Until yesterday is complete, open items keep the last complete day's levels**,
   last-known, reason "… · last known: 27 Oct incomplete in FIRMS (night pass partly in,
   data to 21:33 UTC)". Today is never judged: at the 21:00 UTC run at most its first orbit
   is in.
3. **Repair:** an open item whose stored level was set on an incomplete day (data time
   before 14:00 UTC; only editions 26-27) goes back to its last snapshot from a complete
   day (level, reason, figures and quiet clock, title, data time) before the run judges
   anything. Fire trend points from such days are dropped from `desk_watch`. The snapshots
   of editions 26-27 stay as they were: they record what those editions said.
4. Known gap: a three-orbit night whose middle (main) orbit is missing while the first is
   present still passes. Not seen so far.

## Decisions (29 Oct 2026): GDACS
GDACS is the only source for floods and cyclones (cyclone ARNAB-26 was live). In editions
11–24, at a 30 s read timeout, it returned no data in 5 of 14 runs.
1. **Keep the 90 s read timeout.** Editions 25–27 all got GDACS data; 4 of their 18 page
   requests answered between 30 and 90 s (33.8, 48.8, 60.2, 78.0 s), and the 4 that hit
   90 s worked on retry.
2. **The desk's alerts come first, from their own small query** (Job). A second failure mode
   besides timeouts: GDACS answered HTTP 400 on page 6 (edition 10, and a dry run on 28 Oct),
   which failed the whole fetch, so the run too, and cost the desk everything. And the
   fetcher's `eventtypes` filter had never worked: the API ignores it, so every run fetched
   all types (droughts and volcanoes included, ~536 features, 6 pages); the API's filter
   is `eventlist`. Now three queries, same 90-day window (`fetchers/gdacs.py`):
   - floods and cyclones (`TC;FL`, ~11 features, one page): what `desk.py` levels. Only this
     query can fail GDACS for the run (a timeout stays soft, an HTTP error fails the run, as
     before); when it fails, the other two are not tried.
   - wildfires (`WF`, ~2 pages: Indonesia's wildfires match `country=IND`): the fire desk's
     forest-fire trigger. All or nothing; when it fails, fire items keep their last known
     alerts (`gdacs_checked` false) and the run goes on.
   - earthquakes (`EQ`): rows for `events` only (USGS levels quakes). Best effort: a failure
     keeps the pages it got and never fails the run. Dropped on 28 Nov 2026 (Job): nothing
     read them, and it was a third request on a busy API; its rows stay until the 60-day
     cleanup, archived first.
   Each query keeps only its own event types, in case the filter is ignored again. Each
   query's status, feature count, time and error go into `pipeline_runs.sources.GDACS.parts`.

## Decisions (30 Oct 2026): cyclones

ARNAB-26 crossed the Andhra Pradesh coast (West Godavari) at about 27 Oct 18:00 UTC.
JTWC's last advisory, at 28 Oct 06:00 UTC, had it over land at 102 km/h, down from 222
km/h at 27 Oct 12:00. Two days later GDACS still listed it as current, so the desk kept
it open at Level 3, and the reason gave GDACS's `severitydata` (the storm's peak) as its
wind. Job, 30 Oct:
1. **Close rule.** A cyclone is finished once its latest advisory is more than 24 h old
   (`gdacs.lifecycle.cyclone_finished_after_hours`), cyclones only; a new advisory reopens
   it. GDACS marked the last eight storms finished 21 h to 45 days after their last
   advisory, and the India storm before ARNAB (ONE-26, Sep) after 6.4 days.
2. **Wind.** One more request pair per current cyclone (the event record, then its
   advisory timeline) gives each advisory's wind. The figures keep the latest wind and its
   time next to the peak, plus the observed track, each point placed in a state or at sea,
   and the landfall point. Reason: "GDACS Orange alert, 102 km/h winds (peaked at 222
   km/h)".
3. The design session gets the field names. A closed cyclone's "Since yesterday" line
   should read as news ("Cyclone Arnab weakens after crossing the Andhra coast"), but only
   when the stored track and winds support it. Done 30 Oct: edition 32 reads "Cyclone
   Arnab weakens after crossing the Andhra Pradesh coast" (docs/style-guide.md).

## Build plan
Rules: one work item at a time, each tested and committed separately; the existing
`events` / `aqi_readings` output keeps working until the new output is verified (new
stages run after the existing writes, each isolated so a failure alerts but cannot
affect current output); all thresholds in **one** config file, `pipeline/severity.toml`.

0. **Prep.** GDACS paging fix (the API caps pages at 100 rows and `country=IND` also
   matches Indonesia, so each run saw ~4 of 13 India events); GDACS WF kept out of
   `events`; pytest dev setup; `severity.toml` with the draft thresholds.
1. **Runs + freshness.** `pipeline_runs` (run id = edition number) and per-source
   last-attempt / last-good-fetch / last-error / row-count on `sources`.
2. **Desk items + snapshots** for quakes, floods and cyclones: `desk_items`,
   `desk_item_snapshots`, levels, open/escalate/close rules, "last-known" when a source fails.
3. **Air-quality item** (national, `air:IN`): reference monitors only (CPCB, AirNow), city
   taken from CPCB's own station names ("R K Puram, Delhi - DPCC"), 24 h means from OpenAQ
   hourly data for cities near "Poor" (request budget in `severity.toml`), CPCB breakpoints,
   marked approximate (`figures.approximate` + "approx. CPCB band" in the reason).
4. **Fire clustering + district rollup** into `fire_events` (nominal + high confidence,
   ~1.5 km single-linkage clusters, district/state by point-in-polygon; adds `shapely`).
   The **static heat-source mask** (below) is applied **before clustering**.
5. **Fire baseline.** One-off pull of the 2024–2025 VIIRS NOAA-20 SP archive (~147 five-day
   requests, ~1,300 FIRMS transactions, paced; raw CSV kept on the Pi, only aggregates go to
   Supabase) → `fire_baseline` (mean daily fires per state per calendar week).
   The same pull builds the **static heat-source mask** from archive points with
   `type` = 2 (static land source) or 3 (offshore) — steel plants, refineries, gas flares,
   coal-seam fires — because the live NRT feed has no `type` column.
6. **Fire severity** per state (`fire_desk.py`, item `fire:<state slug>`): `ratio_to_norm`
   on the last complete UTC day, with a **minimum fire count** (in `severity.toml`) before
   the ratio counts, so a 0.3-fires/day state doesn't read 10× on a 3-fire day; GDACS WF
   alert in the state → Level 3 "forest fire"; high-FRP cluster near a populated place
   (GeoNames, `data/india_places.csv`) → Level 4; FIRMS-derived levels capped at
   `fire.calibration_cap` (decision 21 Oct). Closes after `close_after_hours` of complete,
   assessed days below Level 2 (*Decisions (22 Dec 2026)*). No migration (uses `desk_items` / `desk_item_snapshots`).
7. **Quiet-day support** (`watch.py`, migration 005): watching list, `category_status`, daily
   max level (IST day) for the 14-day strip, days since last Level 3+.
   - **Watching** (`desk_watch`, one row per subject): each stage measures its subjects against
     the threshold of their next level. Quakes: magnitude vs the next band. Floods and
     cyclones: GDACS episode scores are fixed per colour (Green flood 0.5, Green cyclone 1.0),
     so there is no distance; only a score rising over `rising_updates` episodes counts. Air:
     the city the next level hinges on (the worst for Poor / Very poor, the Nth-worst for
     Severe in N cities) vs that band's start. Fire: every state's fire events on the complete
     day vs the count its next level needs, max(minimum, ratio × norm); levels above
     `calibration_cap` are not measured (only GDACS can lift a capped state). Watching = within
     `margin` (5%) of the threshold, or `rising_updates` (3) source updates in a row toward it
     once at least `rising_min_progress` (half) of the way there.
   - **Category status** (`category_status`, one row per category per run; view
     `category_status_latest`): highest open level or none open, a one-line summary (the top
     item's title, or an all-clear line such as "No current GDACS flood alerts for India"),
     source and fetch status, last-known flag, watching count. The air all-clear names the
     source that assessed it, as the item's reason does: "No city Poor or worse (CPCB AQI,
     real-time, unvalidated)" or "(approx. CPCB band)", and neither when last-known.
   - **14-day strip** (view `desk_daily_max`): most severe open item per IST day; 0 = runs but
     nothing open, null = no runs. **Days since last Level 3+** (view `desk_last_level3`).
     Both read `desk_item_snapshots`, so they need no pipeline code.

Notes that apply across steps:
- **"Rising for 3 updates" counts new source data, not runs.** FIRMS publishes twice a day
  in practice (the 02:30 IST run always repeats the 20:30 run's FIRMS data), so trend
  counters advance only when a source's data actually changes.
- Desk item ids are deterministic (`earthquake:USGS-…`, `flood:GDACS-FL-…`, `cyclone:GDACS-TC-…`, `fire:<state>`, `air:IN`).
- Existing `events.severity` labels (low/medium/high/extreme) are left unchanged.
- **About page credits (done, Situation Report step 4):** geoBoundaries (India outline
  and district boundaries, ODbL 1.0, source LGD via Pathways Data), DataMeet / Election
  Commission of India (state boundaries, CC BY 2.5 IN), GeoNames (populated places,
  CC BY 4.0) and CPCB via data.gov.in (real-time AQI, Government Open Data License -
  India); the FIRMS acknowledgement covers the baseline and mask. See
  pipeline/data/README.md.

## Tuning fire thresholds
`pipeline/tools/replay_fire_levels.py` runs the live fire desk code over every day of the
archive years (one run per day, nothing written) and reports how many fire items the
desk would hold, how often each state reaches each level, and the Level 4 cases. From
`pipeline/` (~1 min on the Pi; `<firms-archive-dir>` is the raw SP archive pulled by
`tools/pull_firms_archive.py`, kept outside the repo):

```bash
PYTHONPATH=. .venv/bin/python tools/replay_fire_levels.py \
    --cache-dir <firms-archive-dir> \
    --set fire.min_fire_events=30 --set fire.level_2_min_ratio=2.5
```

Out-of-sample modes (15 Nov 2026): `--leave-one-out` replays each year with norms from the
other years, `--trailing N` with norms from the N years before it (what the live desk can
actually do), and `--nrt-archive <sentinel_archive.db>` replays the live NRT hotspots kept
locally (add `--nrt-norm-years 2023 2024 2025` to build their norms from chosen years). They
print open items per day, items opened a year, uncapped Level 3+ and Level 4 state-days and
how many reopenings follow a close within 3 days.

`--set` changes one `severity.toml` value for that replay only (repeatable; any key, e.g.
`fire.lifecycle.close_after_hours=72`); without it the current file is replayed. When a
result looks right, put the values in `severity.toml`. The replay is in-sample (the norms
come from the same days), so live levels will be a little noisier; GDACS wildfire alerts
are not replayed; mask, clustering or confidence changes need a baseline rebuild first.

## Decisions (15 Nov 2026): baseline, mask, thresholds and caps
Job's decisions of 15 Nov 2026, built on branch `feat/baseline-2020-2025` (merged after the 14:30 IST
run of 16 Nov checks out); numbers from `tools/replay_fire_levels.py`.
1. **Two year lists.** SP 2020-2023 pulled beside 2024-2025 (293 requests, ~2,600 FIRMS
   transactions). The **mask** uses all six years (`fire.static_mask.years`: a static source recurs
   whatever the trend); the **seasonal norm** only 2023-2025 (`fire.baseline.years`, consecutive).
   Reason: Punjab's events in 21 Oct - 14 Nov fell from 31,328 (2020) to 2,685 (2025) and the
   national total by 70%, so a six-year average would call today's Punjab permanently far below
   normal (its autumn norm would be 4.7× the two-year one, Haryana's 3.2×). Edition copy says
   "three-year high" for such a norm: the years come from the edition's own figures/config.
2. **Persistence mask.** A ~450 m cell is static if SP labelled it type 1/2/3 at least twice, or
   it has `persistent_days` (10) detection days in each of `persistent_years` (2) separate years
   (any type; the live feed has no type and SP's labels drift). Six years of SP labels mask 4,800
   cells (the two-year mask had 3,249); the persistence rule adds 119, and
   `data/static_mask_exclusions.toml` keeps 7 more out (five sites Job checked on satellite imagery
   on 15 Nov 2026: Balaghat, Yavatmal, Birbhum, Barmer, Dibrugarh are fields or forest). Raichur
   (a thermal power plant) and four landfills (Delhi North, Faridabad, Ernakulam, Gautam Buddha
   Nagar) are masked. The mask takes 1.9% of vegetation hotspots.
3. **Thresholds and caps.** `min_fire_events` 25 → 40, `level_3_min_ratio` 4 → 6,
   `level_4_min_hotspots` = 2 (5 of the 22 Level 4 state-days in 2020-2025 were a single
   hotspot, three of them at power plants or in a coal belt), `ratio_level_cap` 2 → 3,
   `near_people_cap` 2 → 4. The old `calibration_cap` is gone; figures keep `calibration_cap`
   (= the ratio cap) for readers of earlier editions.
4. **Replay results with the final configuration** (Level 3+ is the FIRMS level before any cap):

   | norms from | open items/day | Level 3+/day | opens/yr | Level 4 state-days | reopened within 3 d |
   |---|---|---|---|---|---|
   | each year's 3 years before (2023-2025) | 2.27 | 0.17 | 225 | 7 | 51% |
   | all other years, leave-one-out (2020-2025) | 1.81 | 0.15 | 185 | 17 | 47% |
   | live NRT, 24 Jul - 14 Nov 2026, norm 2023-2025 | 0.46 | 0.04 | - | 1 | 9 of 14 |

   With the earlier thresholds (25 events, 4×) the same tests gave Level 3+ of 0.54 (trailing)
   and 0.41 (leave-one-out) a day: over the 0.2 Job asked for. Reopening within 3 days is
   unchanged by thresholds: that is the next job (hysteresis, planned).

## Decisions (17 Nov 2026): EONET retired; what fails an edition

Edition 85 (17 Nov, 20:30 IST) failed on one EONET request (HTTP 500 from
eonet.gsfc.nasa.gov; it answered again ten minutes later), with every desk item written
fresh. EONET fed no desk item: its storms and wildfires are GDACS's (same ids), and since
migration 009 nothing on the site reads `events`.

1. **Not fetched** from edition 86. `fetchers/eonet.py` and the backfill source are gone;
   GDACS is the only event-driven source in the staleness check.
2. **Its history stays.** The 201 EONET rows in `events` (24 Nov 2025 to 6 Nov 2026) are
   kept for good: `_cleanup()`'s 365-day rule is now USGS only (it would have started
   deleting EONET rows on 24 Nov 2026). Its `sources` row keeps its last fetch.
3. **Past editions as they ran.** Editions 1-85 keep EONET in `pipeline_runs.sources`;
   the Sources page lists it only for editions that read it.
4. **What fails an edition** (`pipeline_runs.status`): only what the desk depends on. A
   failed fetch of FIRMS or USGS (`DESK_SOURCES`; GDACS too until 21 Dec 2026, see
   *Decisions (21 Dec 2026)*);
   OpenAQ's when the air item fell back to it (the air stage's `source_id` is `OPENAQ`);
   a severity stage; or the edition's own record (run row, `severity_config`, sources).
   Everything else (the `events` and `aqi_readings` writes, the local archive and FIRMS
   hotspots in it, OpenAQ while data.gov.in set the air item) leaves the edition ok.
5. **The alert is unchanged** (until 21 Dec 2026: an ok edition's alert no longer leaves
   through exit 1, see *Decisions (21 Dec 2026)*, point 7). Any failure, whether it fails the
   edition or not, still alerts; the run's last log line (in the alert's log tail) says which: `run: edition N failed (desk sources failed: GDACS)` or `run: edition N ok
   (the desk is complete); alerting for: events upsert`. (GDACS alerts only once it has
   been stale for 24 h, from 21 Dec 2026: *Decisions (21 Dec 2026)*; from 29 Nov to 20 Dec
   only from its second failure in a row.)
6. **The site** no longer prints the run's status in the masthead; readers get the late
   notice, the last-known markers and the Sources page (docs/situation-report-plan.md).

## Decisions (29 Nov 2026): GDACS alerts from its second failure in a row

*Replaced on 21 Dec 2026 (next section): a GDACS failure no longer fails the edition, there
is no 60 s retry, and the alert waits for 24 h of staleness. Points 1-4 and 6 below describe
what ran from edition 119 to 184; point 5 (independent queries) still holds.*

Edition 119 (29 Nov, 02:30 IST) failed on GDACS's floods and cyclones query: HTTP 400 (GDACS's
own database pool timing out) after 60 s, and again on the retry 10 s later. Edition 118 had
read the same dates fine, and edition 120 read it again. Of editions 100-120, two failed on
GDACS, 114 and 119, and neither was followed by another (115 and 120 were ok). Edition 116's
wildfire and earthquake queries also got a 400, which didn't fail it.

1. **Still a failed edition.** A failed GDACS fetch still marks the edition failed, and
   flood and cyclone items stay last-known (fire items keep their last known alerts
   only if the wildfire query failed too: point 5).
2. **The alert waits for a second.** The run exits 1, so systemd sends the OnFailure
   alert, only if GDACS's `sources.last_status` from the previous run is `error` too. It
   is read right after the fetchers, before this run records its own, the same way FIRMS's
   timeouts are checked (`ALERT_ON_SECOND_FAILURE`, `_first_failures` in `pipeline.py`).
   If it can't be read, or there is no row, the failure alerts. A first failure alongside
   anything else that alerts (another desk source, a stage, a write, the archive, the run
   record) alerts as before.
3. **Only `error` counts as the previous failure.** A GDACS timeout never fails an
   edition, so a failure after one is a first failure. A failed `events` write after a
   good fetch also records `error`, so a GDACS failure the run after one alerts at once.
4. **The last log line** names it: `run: edition N failed (desk sources failed: GDACS);
   no alert: GDACS did not fail in the previous run`. Such an edition shows only in the
   log and in `pipeline_runs.status`.
5. **The two queries are independent** (later the same day). The wildfire query runs even
   when floods and cyclones failed. `gdacs.fetch_detailed()` then raises
   `fetchers.PartialFetch` with the wildfire alerts and both queries' parts, and
   `pipeline._run_fetcher` classifies GDACS on the floods and cyclones error (a timeout
   stays soft) while keeping the rest. The fire desk takes the wildfire alerts whenever
   that query answered (`wildfires_ok`), whatever GDACS's status. Each query is still all
   or nothing. The run record has every query's parts, failed ones included (status,
   error, retried); until then a failed floods and cyclones query left none, so edition
   119's retry is only in the log. The cost: with GDACS hanging, the wildfire query's own
   timeouts now follow (up to ~5 min more: 3 tries of 90 s).
6. **The HTTP-error retry waits 60 s** (`config.GDACS_HTTP_RETRY_WAIT_S`; 10 s in
   `gdacs.py` until then). In edition 119 the retry, 10 s after a 400, got the same 400.

## Decisions (21 Dec 2026): GDACS stale, not failed

This replaces the 25 Dec decision the 17 Dec follow-up asked for. Every 400 captured since
edition 176 is GDACS's own `Timeout expired. The timeout period elapsed prior to obtaining a
connection from the pool` (its database pool), so nothing we send causes it, and the 60 s
retry met the same 400 about as often as it rescued one. Edition 184 (20 Dec, 20:30 IST)
failed on it, with no flood or cyclone item open to lose. A source that is down for a few
hours must not fail the edition, mark the desk's flood and cyclone items closed, or send
alerts. The desk is still complete without it: quakes, fires and air don't read GDACS, and an
open flood or cyclone is only as old as its last good fetch.

1. **GDACS is stale, not failed.** If either query (floods and cyclones, wildfires) still
   fails after its late retry (point 4), the edition stays ok unless another desk source or a
   stage failed. `sources.last_status` is `stale` (migration 010 already allows it); the run
   record keeps `error` or `timeout` for GDACS, because the site words a recorded `stale` as
   "sent old data" and a grey cell, which is wrong for a source that didn't answer (the late
   notice and the source line's time already say "didn't answer", with no frontend change).
   `runs.STALE_ON_FAILURE = {"GDACS"}` is the one place that says so. The Sources page still
   shows the failure with its `parts` and `http_errors`.
2. **Nothing closes, nothing drops while it is stale.** The desk reads
   `floods_cyclones_ok` (`desk.gdacs_floods_cyclones_ok`): with it False, open flood and
   cyclone items stay last-known (the existing late notice, and the source line's time
   from their last good fetch), a cyclone's 24 h advisory clock isn't read and no
   level drops, because a missing answer is not "advisories stopped" nor "the flood ended".
   A wildfire query that is stale keeps fire items' last known wildfire alerts
   (`wildfires_ok`), so a Level 3 lift holds. The two queries pause independently: a
   wildfire-only failure doesn't freeze fresh floods and cyclones (a cyclone whose
   advisories really stopped still closes on that fresh data), and the reverse. All
   of this uses the gates that were already there for a failed source (`source_good`,
   `wildfires_ok`); what is new is that the desk reads each query's own flag and that the
   edition no longer fails with it.
3. **One retry layer.** The shared HTTP layer's retry is off for every GDACS request
   (`timeout_retries=0`, track requests included), and the 60 s retry after an HTTP error
   is gone. Stacked, they ran up to ~10 min on a GDACS that was down (the recent 10-12 min
   editions). The 90 s read timeout stays.
4. **A late retry, once.** A query that failed on its first try is tried once more late in
   the run: after the other fetchers (FIRMS, USGS, OpenAQ), at least
   `config.GDACS_LATE_RETRY_MIN_GAP_S` (180 s) after the failed try, and before anything
   reads GDACS (the `events` write, `record_sources`, the stages), so an answer reaches the
   same edition's desk. The request said "after the other sources and stages, about 10
   minutes later"; a retry after the stages could help only the `events` write, and 10 min
   would add 10 min to every failed run, so it runs where it can still be used, with a
   floor instead of a fixed wait (the other fetchers already take about 2.5 min). Only the
   failed query runs again (`fetch_detailed(resume=...)`, with the tracks it had read kept).
   `parts.<query>.attempt` says which try gave the record (1 or 2), and a retried part keeps
   `first_try` (`status`, `error`, `duration_s`) and both tries' `http_errors`.
5. **Alert: once GDACS has been stale for 24 h.** `_gdacs_staleness` reads GDACS's
   `sources` row before this run records its own: the age is now minus `last_success_at`.
   It alerts when that is 24 h or more (or GDACS never answered), and the previous run
   wasn't already past it (`last_status` `stale` and `last_attempt_at - last_success_at`
   >= 24 h); then no more alerts until GDACS has answered and failed for another 24 h.
   The run sends that alert itself and exits 0 (point 7; its last line says
   `alerting for: GDACS stale for 26 h (floods/cyclones)`). Every other stale edition logs
   the decision as a `suppressed` line in `logs/alerts.log` (`GDACS stale for 6 h
   (floods/cyclones); alerts at 24 h`, then `GDACS still stale, 32 h ...; alerted when it
   passed 24 h`), and a dry run writes none. A row that can't be read, or no row, alerts.
   The request said "6 editions in a row"; at three editions a day that is 48 h, so the
   rule counts 24 h of staleness (about three editions). Other sources keep their rules.
6. **Expected on the first edition after the merge.** GDACS's last good fetch was
   19 Dec 15:03 UTC and the previous status is `error`, not `stale`, so if GDACS is
   still failing then, that edition alerts once, then the rule above.
7. **An ok edition exits 0, always** (the same day, decided by Job after the first dry run
   exited 1 for an ok edition). Until then every alert left through exit 1: an edition that
   was ok still showed `sentinel-pipeline.service` as failed, and the one email said "Sentinel
   pipeline FAILED". Now exit 1 is only for an edition that failed (a desk source, a stage, its
   record), and systemd's OnFailure hook sends that one alert, as before. An ok edition with
   something to report (a stale GDACS past 24 h, a failed `events` / `aqi_readings` write, the
   archive, a non-desk fetch) calls `notify_failure.alert_ok_edition()` after its last log
   line: one message with every reason (`Sentinel pipeline alert: edition N ok, ...`), the same
   channel and the same `alerts.log` line (`sent` or `failed`), no `systemctl`, and never a
   change to the exit code. `notify_failure.py` itself can't run for a clean exit (systemd
   starts it only when the unit fails), so the run calls its code. A failed edition sends no
   second message: what else alerts rides in its last line (`; also ...`). The rules for when
   to alert are unchanged for every source; only how the message leaves changed. Dry runs
   send and log nothing (their last line still says `alerting for`). If the webhook is down,
   the alert is lost, `failed` in `alerts.log`, as the OnFailure one was.

## Decisions (22 Dec 2026): the quiet clock counts assessed days

**What happened.** Edition 186 (21 Dec, 14:30 IST) got no FIRMS hotspots at all. NOAA-20 had
sent nothing for 20 Dec until between 09:00 and 15:00 UTC on 21 Dec. The empty run was
handled as missing data, not as zero fires: the fire stage was skipped (no `fire_events` or
`fire_day_points` row written or deleted), no day was assessed, and Bihar, Andhra Pradesh and
Gujarat stayed last-known with their levels and quiet clocks unchanged. Edition 187 got 20
and 21 Dec together and assessed 20 Dec.

Checking that exposed a gap in the clock. `quiet_hours` counted calendar days from
`figures.quiet_since`, so a day that no run ever assessed would still have counted towards
`close_after_hours`. It never happened: every day from 17 to 20 Dec was assessed.

1. **Only assessed days count.** `figures.quiet_days` lists each complete day a run assessed
   the item below the open level (several runs assess one day; it is listed once).
   `quiet_hours` is 24 h for each. A day FIRMS was empty, failed or incomplete is not
   listed: it neither counts nor restarts the count. Back at the open level clears the list.
   `quiet_since` is still the first of them.
2. **Items already on the clock** (no `quiet_days`) start from every day between
   `quiet_since` and the last assessed day (`figures.day`). For the three open on 22 Dec that
   matched their snapshots day for day, and their close times did not move: Gujarat assessing
   21 Dec, Andhra Pradesh 22 Dec, Bihar 24 Dec, if those days are complete and the state
   stays below Level 2.
3. **Night-pass counts, recorded only.** `pipeline_runs.sources.FIRMS.night_pass` = `{day,
   from_hour_utc, hotspots, same_track_day, same_track_hotspots}` on every run that assessed
   a day: the day's raw hotspots from `night_pass_from_hour_utc` (all confidences, before the
   mask, as the completeness rule sees them), and the same count 16 days earlier from the
   local archive (null when it holds nothing for that day). No rule reads it. The rule checks
   that the night pass spans 60 minutes, not how much is in it; these counts are to judge
   later whether a count check is worth adding.
4. **NOAA-20 has low days by its orbit.** Its tracks repeat every 16 days, and 20 Dec's
   track reads low: fire events (day before in brackets) 315 (701) on 20 Dec, 408 (694) on
   4 Dec, 811 (1,102) on 18 Nov, 278 (285) on 2 Nov; Bihar 36 (171), 65 (140), 15 (51). The
   likely cause is viewing angle (inferred from the pass times, not from orbit data). So a
   night-pass count has to be compared with the same track, not with the day before. 20 Dec's
   night pass was low even so: 258 raw hotspots against 449 on 4 Dec.

## Follow-ups (not scheduled)
First listed 21 Oct 2026, when the spec was completed; reviewed 30 Oct 2026.

### Open
- **Rebuild the static mask once SP covers Oct-Dec 2026** (from the live vs archive count
  comparison, answered below). On 17 Dec FIRMS's `data_availability` for `VIIRS_NOAA20_SP` ended at
  30 Sep 2026, 79 days behind; at that lag October should arrive around mid-to-late January 2027
  and December around mid-to-late March (an estimate: ask the call, which is free, rather than
  trusting the date). Then pull 2026 with `tools/pull_firms_archive.py`, add 2026 to
  `fire.static_mask.years` and rebuild (`tools/build_fire_baseline.py`; the norm years stay
  2023-2025). Recheck these cells, which got past the mask in the live feed (the 11 that burned
  on 10 or more days from 1 Oct to 16 Dec 2026, found on 17 Dec):
  - the Jharkhand coal belt: three cells near Hazaribagh (about 23.694-23.698 N, 85.366-85.370 E),
    two near Ramgarh (23.781 N, 85.572 and 85.576 E) and two near Dhanbad (23.719-23.720 N,
    86.419-86.421 E);
  - Bilaspur, Chhattisgarh (21.987, 82.013) and Bellary, Karnataka (15.112, 76.806);
  - Dibrugarh, Assam (27.221, 95.345): inside an exclusion, but SP still labels its detections
    static (type 2/3); look for oil and gas flaring near Duliajan;
  - Balaghat, Madhya Pradesh (21.793, 80.015): also inside an exclusion and still labelled static;
    look for the Malanjkhand mine.
  Look at each on satellite imagery before masking it or listing it in
  `data/static_mask_exclusions.toml`, as on 15 Nov. The same pull lets the NRT vs SP comparison
  be repeated for Oct-Dec.
- **Fire hysteresis (decided 17 Nov 2026): tested, rejected; the fix is a longer close clock.**
  Do not rebuild the close line ("held" items, "dip" / "ease" copy). Replayed with
  `tools/replay_fire_levels.py --hysteresis` (2020-2025 leave-one-out, norms 2023-2025
  thresholds, and the live NRT data 24 Jul - 15 Nov; tables in `sentinel-data/review/`):

  | rule | open/day | opens/yr | days open | reopened within 3 d (of closes) | Level 2 drops that return within 3 d |
  |---|---|---|---|---|---|
  | 48 h (before) | 1.81 | 185 | 3.6 | 40% (live 10 of 22) | 35% (451 over 2020-2025; live 2 of 22) |
  | 48 h + close line 1.5x | 2.04 | 167 | 4.5 | 38% | 38% |
  | 96 h + close line 1.5x | 3.05 | 119 | 9.2 | 24% (live 5 of 16) | **46%** (592; live 6 of 22) |
  | **120 h, no close line (chosen)** | 3.14 | 110 | 10.2 | **15%** (live 0 of 12) | 35% (same as before) |

  The close line holds a state at Level 2 while it sits between 1.5x and 2x. That delays the
  drop but not the return, so it makes the reader-visible flicker *worse* (a Level 2 story that
  drops to Level 1 and is back within 3 days: 35% of drops before, 46% with 96 h + 1.5x). The quiet
  clock never changes the level a reader sees. So: `fire.lifecycle.close_after_hours` 48 -> 120
  (five complete days below Level 2), nothing else; no `held` marker, no new copy. What stays
  open: the flicker itself (live: 2 in 115 days). Untested idea, revisit after a month of fire
  season with the replay tool: keep the Level 2 story until two days in a row are under 2x.
- **Fire threshold tuning (superseded by the above):** min 25 / 2× / 4× came from an in-sample replay; recheck with
  `tools/replay_fire_levels.py` against a few weeks of live items.
- **Static mask gaps (done 15 Nov 2026: persistence rule and exclusion file; the Dhanbad
  point of 2 May 2024 is a single 125 MW hotspot that no persistence rule catches):** a replayed Level 4 case near Dhanbad (Jharia coal field) is probably
  a coal-seam fire the mask missed; check live Level 4 candidates near mining areas.
- **data.gov.in reliability:** one afternoon of evidence when it went in. Watch the DATAGOV
  row in `sources` (`last_status`, `newest_observation_at`) and how often the air reason says
  "approx. CPCB band" (the fallback). Seen so far: the feed returned HTTP 500 in editions
  21–22 (26–27 Oct), recovered by itself, and answered in every edition since (checked
  through edition 32). OpenAQ's
  CPCB data stopped at 18 Oct 14:00 IST, and again from 23 Oct 21:00 to 27 Oct 09:00 IST
  (the gap wasn't backfilled). Since then it has run about 1–2 h behind real time, not the
  2–3 days `air.fresh_within_hours` (72) was set for.
- **GDACS's two queries:** watch how often each fails, and how often the late retry helps
  (`pipeline_runs.sources.GDACS.parts.<query>`: `attempt` 2, `first_try`; `retried` was
  recorded from 28 Nov to 20 Dec 2026); neither can fail the edition. The earthquake query
  was dropped on 28 Nov 2026.
- **Cyclone reopening:** a closed cyclone reopens on a new advisory. Tested offline only;
  no storm has reopened yet.
- **Not yet exercised live** (tested offline and in dry runs): the air fallback's guard
  against older data and the no-mean guard (decision 6 under *air source*), FIRMS
  failing a run only on a second timeout in a row, and GDACS going stale (the edition ok,
  items last-known, the late retry answering, the 24 h alert) on a live failure. See
  *Where things stand*.
- **A three-orbit night with its main orbit missing** still counts as complete (*Decisions
  (29 Oct 2026): complete fire days*, 4). Not seen so far.
- **A night-pass count check?** The counts are recorded from 22 Dec 2026 (*Decisions (22 Dec
  2026)*, 3). Decide once there are enough of them, comparing each day with its own track.
- **The replay tool's close-line comparison** (`tools/replay_fire_levels.py`, `simulate`) still
  counts calendar days. Over an archive with every day it gives the same result.

### Done
- **GDACS's HTTP 400s and the 60 s retry: decided on 21 Dec 2026 (it was due about 25 Dec).**
  The cause is settled: every captured 400 body is GDACS's own `Timeout expired ... obtaining a
  connection from the pool`, so nothing we send causes it. GDACS goes stale instead of failing
  the edition, with one late retry and an alert after 24 h: *Decisions (21 Dec 2026)*. What
  was looked at on 17 Dec: the request has one shape (`fromDate` = 90 days back, `toDate` =
  today as `YYYY-MM-DD`, `alertlevel=Green;Orange;Red`, `country=IND`, `eventlist=TC;FL` or
  `WF`, `pageSize=100`) and in 5 of the 12 first-attempt 400s since 28 Nov the same request
  answered 200 a minute later; the floods and cyclones 400s arrived 40-74 s into the request
  (a good answer takes 15 s at the median, 62 s at p90); a request GDACS really rejects looks
  different (a probe with `fromDate=2026-13-45`: a validation body within a few seconds); the
  60 s retry rescued 5 of 11 first-attempt errors (3 of 6 floods and cyclones, 2 of 5 wildfire).
- **Live vs archive fire counts (NRT vs SP), answered for Aug-Sep 2026 (18 Dec 2026).** SP ends at
  30 Sep 2026 and the local NRT archive holds whole days from 6 Aug, so 56 days (6 Aug-30 Sep)
  were compared, both clustered and masked as the live desk does. Every NRT detection has an SP
  detection at the same position (11,772 and 11,776 detections; the minute stamps differ by 1-2
  minutes). Fire events: NRT 2,066; SP with the mask alone 2,067; SP the way the baseline counts
  it (`type` 0 only) 2,033. The levels agree on all 506 state-days. So the two products agree and
  the norms need no scaling. The only drift comes from the mask: the live feed has no `type`, so a
  static source the mask doesn't know yet counts as fire events. 69 SP type 2/3 detections in 43
  cells got past it (the ones that keep burning are in the open follow-up; none of their events
  passed 4 MW, and Jharkhand had at most 3 a day). That puts the live count 1.6% above the
  baseline's method nationally and 19% above it in Jharkhand (99 events against 83), where on the
  2024-2025 archive the mask was built from the type filter changes the counts by 0.04%. The caps
  were lifted on 15 Nov. The rebuild is the open follow-up above.
- **A failed floods and cyclones query kept no `parts`** (listed 29 Nov 2026): recorded
  since 29 Nov 2026, with the wildfire query run anyway (*Decisions (29 Nov 2026)*, 5).
- **Frontend:** the Situation Report reads the desk tables and has been live since 29 Oct
  2026 (docs/situation-report-plan.md), with the About-page credits. The two pipeline
  changes that went in with it: the wind speed in the cyclone reason (29 Oct, Part B) and
  `last_known` in `desk_last_level3` (migration 008, 29 Oct). The requests P1-P8 are all
  delivered (plan, section 7).
- **Fresher air source:** done 21 Oct 2026, see *Decisions (21 Oct 2026): air source*.
- **GDACS reliability:** decided 29 Oct 2026, see *Decisions (29 Oct 2026): GDACS*.
- **Grants on the older tables:** on 23 Oct an anon-key update of the DATAGOV row on
  `sources` returned HTTP 200 and changed nothing: RLS blocked the write, but anon still held
  write grants on the four tables that predate the grant pattern. Migration 007 (applied 29
  Oct) put them on the pattern; the probe now gets "permission denied" on all eleven tables.
  Migration 009 (applied 30 Oct) then made the four private.
- **After the frontend switch (Part C, Job, 29 Oct 2026):** done 30 Oct.
  1. Anon SELECT removed on `events`, `aqi_readings`, `sources` and `categories`, which the
     site no longer reads (`/event/:id` looks up `desk_items.source_ref`; the Sources page
     reads `pipeline_runs.sources`). Migration 009 drops their read policies and every anon
     and authenticated grant.
  2. FIRMS hotspots no longer go to `events` (29 Oct): the site never read them; the
     staleness check and the local archive did. FIRMS's staleness now reads its `sources`
     row, and `archive.store_hotspots()` writes each run's hotspots to the local archive
     directly. The 38,531 FIRMS rows in `events` (30 Aug-29 Oct) were copied to the local
     archive, checked id by id, then deleted on 29 Oct, leaving 645 rows (EONET 199, GDACS
     11, USGS 435). The archive holds 43,506 FIRMS hotspots, 14 Jun-29 Oct (30 Oct).
  3. Space reclaimed: on 29 Oct `events` took 118 MB of the database's 134 MB (mostly
     bloat). On 30 Oct Job ran `vacuum (full, analyze, verbose) public.events;` in the SQL
     editor: `events` is now 920 kB and the database 18 MB.
- **Cyclones that stayed open after their advisories stopped**, with the peak wind shown
  as the wind now: done 30 Oct, see *Decisions (30 Oct 2026): cyclones*.

## Non-goals
- No frontend changes in this task — UI redesign is separate (Situation Report direction A;
  built as Phase 7, docs/situation-report-plan.md).
- Not changing the schedule (09:00 / 15:00 / 21:00 UTC = 14:30 / 20:30 / 02:30 IST).

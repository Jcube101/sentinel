# Learnings

Real lessons from building Sentinel. Recorded so the next project starts smarter.

Most are from building the data pipeline (`pipeline/`); the last section is from the
Situation Report (Phase 7, Oct 2026), the site that prints the severity desk.

---

## Why We Moved from n8n to Python

The original plan was to build the pipeline in n8n using Code nodes. This
failed for a fundamental reason: **n8n's Code node sandbox blocks all
external network access**. `$http`, `fetch`, `axios`, and `require` for
external modules are all unavailable inside a Code node. n8n is designed
for orchestrating pre-built nodes, not for writing custom HTTP clients.

**n8n is good for:** connecting existing integrations (Slack, Google
Sheets, webhooks), simple conditional logic, no-code orchestration.

**n8n is not suitable for:** bulk data fetching, custom API clients,
CSV parsing, or any pipeline that needs external libraries.

Python with `requests` took 30 minutes to do what n8n couldn't do at all.

---

## FIRMS Only Has a CSV Endpoint for Area Queries

The NASA FIRMS API for area queries (`/api/area/`) only returns CSV — there
is no JSON endpoint for this call. You have to use `csv.DictReader` on the
response text. The `/api/area/json/` path does not exist for this query type.

---

## OpenAQ v3 Sensor Endpoint Has Aggressive Rate Limiting

The `/v3/locations/{id}/sensors` endpoint rate-limits at roughly 2 requests
per second. With 100 locations, ~20% of requests returned 429 errors without
any throttling. Fix: `time.sleep(0.5)` between each sensor request, and cap
locations at 50 per run. This keeps the OpenAQ portion of the pipeline under
30 seconds and keeps error rate near zero. (Later raised to 120 locations, most
recently reporting first, for the air item's fallback; OpenAQ now takes about two
minutes of a run and still gets a few 429s.)

---

## OpenAQ v3 Uses Numeric Country IDs, Not ISO Codes

The locations endpoint parameter is `countries_id` (plural, numeric), not
`country_id` (singular, ISO string). Passing `country_id=IN` silently returns
global results — in testing it returned Ghana stations. India's numeric ID is
`9`, discovered via the `/v3/countries` endpoint. Always verify filter
parameters against the actual response coordinates.

---

## Supabase Newer Projects Use Short Keys, Not JWTs

Older Supabase projects use long JWT service keys (~220 chars starting with
`eyJ`). Newer projects may use shorter keys (~46 chars). The supabase-py
library v2.15.0 validates keys against a JWT regex and raises `Invalid API key`
if the format doesn't match — even if the key is otherwise correct. Strip
whitespace from credentials in `config.py` with `.strip()` as the first line
of defence against copy-paste issues.

---

## GDACS Country Filter Is Not Strict

The GDACS API `country=IND` filter is advisory — it returns events in the
general region, not exclusively within India's borders. Events from Indonesia,
the Mid-Indian Ridge, and surrounding ocean areas are included. Always apply
a post-fetch bounding box filter (`INDIA_BBOX`) after fetching from GDACS.

---

## Deterministic IDs Are Critical for Upsert Correctness

Using `uuid4()` for event IDs would create a new row on every pipeline run
instead of updating the existing one. IDs must be built from source data
fields that uniquely identify each event (e.g. `FIRMS-{lat}-{lon}-{date}-{time}`).
This is the single most important design decision for an upsert-based pipeline.

---

## Use `python -m fetchers.firms`, Not `python fetchers/firms.py`

Running a fetcher directly as a script (`python fetchers/firms.py`) causes
an `ImportError` because `from config import ...` is a relative import from
the project root. Use module syntax with `PYTHONPATH` set instead:

```bash
cd pipeline
PYTHONPATH=. python -m fetchers.firms
```

This applies to any project where modules import from a sibling directory.

---

## FIRMS API Has a Maximum of 5 Days Per Chunk

The FIRMS `/api/area/csv/{key}/{product}/{bbox}/{day_range}/{date}` endpoint
caps `day_range` at 5 days for both NRT and SP products. Requests with
`day_range > 5` return a 400 error. Always chunk backfill windows to 5 days
maximum.

---

## FIRMS Has Two Products: NRT and SP

The FIRMS VIIRS NOAA-20 data is available in two products:
- **NRT (Near Real-Time):** covers whatever SP hasn't replaced yet, not a fixed ~10 days.
  On 17 Dec 2026 it ran from 1 Oct, 78 days back.
- **SP (Standard Processing):** covers history up to about 2.5 months ago. On 17 Dec 2026
  it ended at 30 Sep, 79 days behind.

The two meet without a gap (a one-day request for 1 Oct answered 465 rows from NRT and none from
SP; 30 Sep the other way round). An earlier version of this note said NRT keeps ~10 days and that
chunks in the last 2 months return 0 rows from both products; that was wrong when checked on 17 Dec.
Don't hard-code either window: FIRMS says what it holds,
`https://firms.modaps.eosdis.nasa.gov/api/data_availability/csv/<MAP_KEY>/VIIRS_NOAA20_SP`
(and `..._NRT`), one cheap request giving `min_date` and `max_date`. Backfill each chunk from
the product whose range holds it: SP up to its `max_date`, NRT after.

---

## Postgres Rejects Duplicate IDs Within a Single Upsert Payload

If you pass two rows with the same `id` value in a single `INSERT ... ON CONFLICT`
statement, Postgres raises:

```
ON CONFLICT DO UPDATE command cannot affect row a second time
```

This means deduplication must happen **before** sending rows to Supabase, not
only on conflict with existing data. The fix is a `_dedup()` helper that keeps
the last occurrence of any duplicate `id` within the batch. Apply it in both
`pipeline.py` (on the combined events list) and inside `backfill.py`'s `_upsert()`.

---

## Supabase URL Env Vars Must Be Trimmed

`VITE_SUPABASE_URL` set on Render had a trailing space, causing `%20` to
appear in all API request URLs, resulting in `ERR_NAME_NOT_RESOLVED`.

Fix: always trim Supabase URL and key values when setting them in any
environment — Render, `.env`, or any other config. A space is invisible but
breaks everything silently.

Same issue occurred earlier in `pipeline/.env` (space in `SUPABASE_URL`
caught during pipeline setup).

---

## Migrating a Cron Job to the Pi Means a systemd Timer, Not a Daemon

When moving the pipeline off Render cron onto the Raspberry Pi, the instinct
is to write a long-running script with a `sleep` loop or a `Type=simple`
service. For a job that runs once and exits, the right pattern is a **timer
+ `Type=oneshot` service pair**: the `.timer` owns the schedule
(`OnCalendar`), the `.service` owns the command.

Two things that aren't obvious until you hit them:
- `Type=oneshot` makes `systemctl start sentinel-pipeline.service` **block
  until the run finishes** (~60s at the time; several minutes since the
  severity stages and GDACS's slow pages) instead of returning immediately.
  That's correct behaviour for a batch job, not a hang.
- Point `ExecStart` straight at the venv's interpreter
  (`/path/to/sentinel/pipeline/.venv/bin/python pipeline.py`)
  with `WorkingDirectory` set. There's no need to "activate" the venv —
  the absolute path to its Python binary is all systemd needs.

Add `Persistent=true` to the timer so a run missed while the Pi was powered
off fires on the next boot, instead of being silently skipped.

---

## A UTC `OnCalendar` Shows Up in Local Time in `systemctl list-timers`

*(Historical — the timer was later rescheduled to three times daily at
09:00, 15:00, 21:00 UTC; see the FIRMS overpass note below for why. The
UTC-vs-IST display reasoning below still applies to the current schedule.)*

The timer was originally pinned with `OnCalendar=*-*-* 01:00:00 UTC` to
match the old Render cron. But `systemctl status` and `systemctl
list-timers` print the next trigger in the **system's local timezone** —
IST on the Pi — so the schedule read `06:30:00 IST` even though the unit
file said `01:00:00 UTC`.

This looked wrong at a glance but was correct: 01:00 UTC *is* 06:30 IST.
Don't "fix" the unit file to show local time — pin the schedule in UTC and
let systemd handle the display conversion. If in doubt, check `date -u`
against the listed trigger time.

---

## A Fetcher That Swallows Every Exception Can Never Fail

Every fetcher caught `requests.RequestException` (and JSON/CSV parse
failures) at the top level and returned `[]` on error, matching an earlier
version of the "handle all exceptions internally" rule in CONTRIBUTING.md.
`pipeline.py`'s `_run_fetcher()` already had a `try/except` around
`module.fetch()` specifically to catch this and mark the source failed,
but since fetchers never raised, that code path was dead. A revoked API
key, a moved endpoint, or a 500 all produced `(rows=[], success=True)`, and
the pipeline exited `0` every time. FIRMS ran this way silently for 35 days
before anyone noticed the map had stopped showing new fires.

The fix: fetchers now only catch **per-row/per-feature** errors internally
(one malformed CSV row or GeoJSON feature shouldn't sink the whole batch).
Top-level request and parse failures propagate out of `fetch()` and hit
`_run_fetcher()`'s existing catch, which was always the intended failure
path. The distinction that matters: a healthy API legitimately returning
zero rows today must still report success; a broken one must not.

---

## FIRMS's `day_range` Must Cover the Overpass Window, Not Just "Today"

The FIRMS area-CSV endpoint's trailing path segment (`.../{bbox}/{day_range}`)
counts back from the **current UTC calendar day**, not a rolling 24 hours.
With `day_range=1`, a pipeline run at 01:00 UTC queries "today", but VIIRS
NOAA-20 doesn't overpass India until roughly 06:00-08:00 UTC, so "today" is
still empty at query time. Every run returned rows from whatever sliver of
the current UTC day happened to already have data, which was usually
nothing.

This didn't surface under the old Render cron (`*/30 * * * *`) because
running every 30 minutes meant *some* invocation each day landed after the
overpass. Collapsing to a single daily run at a fixed early hour removed
that safety margin entirely. Fixed by widening to `day_range=2` (today and
yesterday) so the window is robust to exactly when in the day the pipeline
runs; upserts dedupe by deterministic `id`, so the overlap costs nothing.
The real fix is scheduling the run after 08:00 UTC in the first place; the
wider window is a hedge, not a substitute for that.

---

## journald Is Not a Durable Log on a Shared Host

`journalctl -u sentinel-pipeline.service` returned zero entries during an
audit of a job that had been running daily for weeks. `Storage=persistent`
was set correctly; the problem was eviction, not configuration. Two
unrelated services on the same Pi (an app stuck in an OOM-driven restart
loop) were generating enough journal volume that the ring buffer rotated
every ~11 minutes, giving the whole host roughly 6.5 hours of retained
history. A job that runs a few times a day has its logs gone long before
anyone goes looking.

journald's retention is host-wide, not per-unit: a noisy neighbor can
silently zero out another service's observability with no error or warning
on either side. Don't rely on it alone for anything that doesn't run at
least as often as the noisiest thing sharing the box. Fixed by adding a
rotating file handler (`pipeline/logs/pipeline.log`) inside the project
itself, so Sentinel's logs survive regardless of what else is running on
the Pi.

---

## Archival Must Be Wired Into the Run That Deletes, Not Scheduled Separately

`archive.py` existed, was documented, and worked correctly in isolation,
but nothing on the Pi ever called it. It had been a Windows Task Scheduler
job in an earlier deployment, and that automation didn't carry over when
the pipeline moved. Meanwhile `_cleanup()` inside `pipeline.py` kept
deleting rows past their retention window on every run, so old data was
being permanently destroyed with zero archive of it, silently, for as long
as the pipeline had been running on the Pi.

Two separately-scheduled jobs (one to archive, one to delete) can drift out
of order or one can simply stop firing without the other noticing, exactly
what happened here. The more robust pattern is to call the archive step
directly from inside the job that deletes, immediately before it, and gate
the delete on the archive having actually succeeded. Since `archive.py`
only reads from Supabase and writes locally via `INSERT OR REPLACE`, it's
idempotent and safe to call on every invocation, including multiple times a
day.

---

## Detection Without Notification Is Still a Silent Failure

Fixing the fetchers to fail loudly (see above) made a broken run turn the
systemd unit red and log a `WARNING` for a stale source. Nothing about that
reaches a person. A red unit nobody looks at and a green one that lies are
the same outcome from the outside: the problem sits there until someone
happens to go looking. The FIRMS outage this project was built around
existed for 35 days specifically because detection and notification were
never the same thing.

The fix isn't just "add alerting", it's routing every failure signal that
already exists through it: fetch failures (already fail the run) get an
`OnFailure=` systemd hook so even a crash the process can't self-report
still reaches someone, and staleness (already logged) gets the same
`notify.send_alert()` call the moment it's detected, not left as a log line
for the next audit to find. A monitoring signal that only a human actively
reading logs will ever see isn't monitoring, it's an audit trail.

The corollary: a flat "no new rows in N days" tripwire is wrong for a
source whose true event rate is irregular. EONET and GDACS are event-driven
and can go quiet for weeks legitimately, so treating their row age the same
way as FIRMS's would either miss real breakage (threshold too loose to ever
fire) or alert constantly on healthy quiet periods (too tight). A live
probe distinguishing "the fetch returned 200 and parsed cleanly, it just
found nothing new" from "the fetch failed" was the only way to tell the two
apart, and only the second one is a real tripwire for a sparse source.

---

## A Deployed Frontend's Anon Key Is Public by Design, Use It to Test RLS

Diagnosing why AQI data collected into Supabase never appeared in the
frontend needed a real anon-role request against both tables, but there was
no `frontend/.env.local` on the Pi (the frontend runs on Render, not here),
no direct Postgres connection, and no Supabase CLI to introspect RLS
policies. The service-role key bypasses RLS entirely, so it couldn't be
used to test what the anon role actually sees.

The anon key isn't a secret: it's meant to be embedded in client-side code
and is protected only by RLS policies on the tables it can reach, so it's
already sitting in the deployed frontend's JS bundle. `curl`ing the live
site's HTML, extracting the built JS asset path, and grepping that file for
a JWT-shaped string (`eyJ...`) recovered the real production anon key
directly, no credentials needed beyond the site already being public. That
key then made real REST calls against `events` and `aqi_readings` exactly
as the browser would, which is what proved RLS wasn't the problem (both
returned 200 with real rows) rather than assuming it based on the schema
alone.

---

## Route Alerts Through a Webhook, Not a Mail Library

Once the fetchers were fixed to fail loudly and staleness was calibrated
correctly (see the entries above), the remaining gap was that a `WARNING`
log line and a red systemd unit still only reach someone actively reading
logs, which is detection, not notification. The two look identical from
outside the process until a human happens to go looking, and the whole
point of the FIRMS outage this project was built around is that nobody was
looking for 35 days.

The choice that mattered wasn't "add alerting", it was how: `notify.py`
POSTs a generic `{source, subject, body}` JSON payload to
`NOTIFY_WEBHOOK_URL` rather than calling an SMTP library or a Gmail API
client directly from the pipeline. Delivery, the mail credential, and any
future routing logic (multiple recipients, a different channel on
weekends, whatever) live entirely in an n8n workflow on the other end of
that webhook, not in Sentinel. The pipeline never holds a mail credential,
never depends on n8n's specific auth flow, and could be repointed at
Slack, a different inbox, or a pager service by changing one env var and
zero code. The cost is one more hop and one more thing (n8n, the workflow
itself) that has to stay up for alerts to land, which is a reasonable
trade for keeping credentials and delivery logic out of a data pipeline
that has no other reason to know about either.

---

## A Timer That Runs the Checkout Makes the Checkout Production

The Pi's service runs `pipeline/.venv/bin/python pipeline.py` straight from
the git checkout, with no deploy step. Whatever is on disk at the next firing
runs, uncommitted edits included. During the severity build a half-finished
step nearly went live this way (it would have shown GDACS events wrongly as
open).

The fix is a working rule, not code: the main checkout stays on `main`, each
piece of work is built and tested in its own `git worktree`, and only tested
steps are fast-forward merged. A worktree that does real runs must symlink
the main checkout's `.env` and `sentinel_archive.db`: a run archives and then
deletes from Supabase, so a second archive file would strand the deleted rows.

---

## Some APIs Hang on Python's Default User Agent

The data.gov.in API doesn't reject requests that carry `python-requests`'
default `User-Agent`; it just never answers them, so they look like a slow
server until the timeout. Sending our own user agent (`datagov.USER_AGENT`)
fixed it: the feed's four requests now take seconds. If an API hangs from
Python but works elsewhere, try the user agent before raising the timeout.

---

## A Fallback Must Not Replace Newer Data With Older Data

In edition 21 the air item's primary source (CPCB's real-time feed) returned
HTTP 500, and the OpenAQ fallback raised air from Level 1 to Level 2. Its 24 h
means ended three days before the feed's reading that it replaced, and
edition 23 dropped the level back. A fallback is only safe when its data is
at least as new as what it replaces: now an OpenAQ reading counts only if it
is no older than the data behind the current level; otherwise the item stays
"last-known" with a reason saying why.

The same goes for "no data" read as "all clear". When OpenAQ came back after
a 3.5-day gap with too few hourly values for any 24 h mean, the fallback
would have closed the item. Now a missing mean keeps it last-known.

---

# From the Situation Report (Oct 2026)

---

## A Satellite Day Isn't Complete Until Its Night Pass Is In

Edition 26 judged 27 Oct's fires on FIRMS data that stopped at 09:07 UTC: the day pass
only. Four states fell to Level 1 (Telangana on one fire event, Chhattisgarh on none), and
a quiet next day would have closed them. A partial day doesn't look partial; it looks like
fires easing.

VIIRS passes over India twice: a day pass around 06:00-09:30 UTC and a night pass in two or
three orbits from about 18:20 to 22:20 UTC. A day now counts as complete only when its
night-pass hotspots span at least an hour (two orbits). Until then the desk keeps the last
complete day's levels, marked last-known. Data for the next day is no proof: on 28 Oct FIRMS
had 27 Oct's last orbit and 28 Oct's day pass, but not 27 Oct's main orbit. The site says
so in the source line ("27 Oct incomplete: no data after 14:37 IST") and never claims
easing on an incomplete day.

---

## Copy That Hedges Everything Says Nothing

The first version of the site's copy carried every caveat inside the story: "on these
counts", "estimates", "not yet confirmed", "held at Level 2", "would be Level 3". A reader
had to get past three qualifiers to find out what happened. Titles also contradicted their
own standfirsts: "well above normal" over "normal for the season".

The fix was a style guide (`docs/style-guide.md`) and one rule above the others: facts in
the story, caveats in notes. Each story states one fact per sentence; how far to trust it
goes in a source line like a photo credit ("CPCB live data (unvalidated)"), a short kicker
("As of Saturday") or the page's Notes, said once. Intensity words follow the verdict
against past years, and any claim of our own ("spreading", "weakens") needs a stored figure
behind it. Tests hold real editions' copy to the letter, so a template change that alters
what a past edition said fails.

---

## Group Repeated Items the Way an Editor Would

Edition 25 had five fire states at Level 2: five near-identical stories that pushed
everything else down the page, and Since yesterday listed each state again. No newspaper
runs five fire stories. All fire states are now one roundup story, led by its strongest
true angle, with a state table under it as evidence. A state gets its own story only at
Level 3 or above, or when it is the only one. Level 1 quakes share one row, and changes of
the same kind share one line ("Fires fall back toward normal in four states: …"). Ranking
is by level first, so grouping never hides something more severe.

---

## Check What a Field Means Before You Print It

GDACS kept cyclone ARNAB-26 on its current list two days after the storm's last advisory,
so the desk kept it open at Level 3. Its wind came from GDACS's `severitydata`, which is the
storm's peak, not its wind now. The site said "winds of up to 222 km/h" two days after the
storm had crossed the Andhra Pradesh coast at 102 km/h.

Now a cyclone closes 24 hours after its last advisory. Each storm's advisory timeline gives
its latest wind, its track and its landfall, and the copy uses them: "with winds of up to
102 km/h … Its winds peaked at 222 km/h", or "peak winds of 222 km/h" when only the peak is
known. The closing line says "weakens after crossing the Andhra Pradesh coast" only when
the stored figures show both. The same check worked the other way for the storm's position:
GDACS's point was assumed to be the centre of the area it maps, but on six storms it was the
latest track point, so no extra request was needed.

---

## An Archive Needs What Each Edition Said, Not the Current State

The site prints every past edition as it was published, but `desk_items` holds only an
item's latest title and position. Past editions showed today's titles, and markers moved to
where the item is now. The level rules were a single copy in the frontend, and storing them
per edition showed that copy was wrong for editions 1-8. The pipeline now snapshots what
each edition needs (title, place, position, the watching list, the thresholds it ran with,
the fire map's points), and every reader keeps a fallback for the editions before a field
existed.

---

## Two Sessions, One `main`

A pipeline session and a frontend session worked in parallel, and the Pi's timer runs
whatever is on `main`. The risks are quiet ones: a commit one session hasn't pushed sits on
local `main`, and the other session's next push publishes it. A docs commit lands on `main`
mid-review, and the other branch no longer fast-forwards. Field names change between the
plan and the code.

The rules that worked: one session merges into or pushes `main` at a time, and says when
it is done. Check `main` = `origin/main` before merging, and ask before pushing a commit
that isn't yours. The pipeline change merges first and is checked on a live edition. Then
its field names go in the plan, and the frontend rebases, reruns its tests and merges.

---

## An API Filter It Ignores Looks Exactly Like One That Works

The GDACS fetcher asked for event types with `eventtypes`, which the API silently ignores.
Every run fetched every type, droughts and volcanoes included: about 536 features over six
pages. When page 6 answered HTTP 400, the whole fetch failed and the desk lost its cyclone
and flood alerts with it. The filter that works is `eventlist`, and the desk's alerts now
come first, from their own one-page query, so wildfire and earthquake pages can't sink
them. As with OpenAQ's country filter, check a filter by what comes back, not by the
absence of an error.

---

## Stop Exposing What You No Longer Read

Once the new site stopped reading `events` and `aqi_readings`, the public anon key could
still read them. The 38,531 FIRMS hotspot rows in `events` had never been read by any site,
only by the staleness check and the local archive, and they took 118 MB of a 134 MB
database, mostly bloat. Hotspots now go straight to the local
archive, the four older tables are private (migration 009), and `events` was vacuumed to
under 1 MB. When a reader goes away, take its access and its data with it.


---

## A Cache Fallback Is Invisible Unless the Service Worker Says So

Making the site installable (17 Nov 2026) meant showing the last saved edition offline
without ever passing it off as current. Four things were not what the PWA reference or
the libraries suggested.

**The page can't see a fallback.** Workbox's `NetworkFirst` hands the page a normal 200
from its cache, and supabase-js can't tell. The service worker now rebuilds a cached
response with an `X-Sentinel-Cache` header saying why the network lost, and the Supabase
client's `fetch` reads it. `navigator.onLine` only helps in one direction: false is
certain, true proves nothing. So "You're offline" needs both a failed fetch and
`onLine === false`; a timeout is "slow" and anything else "didn't answer".

**`NetworkFirst` passes a 5xx on.** Any response counts as the network answering, a 503
included. A plugin that throws in `fetchDidSucceed` for 500 and above turns it into a
failure, so the saved copy is used. A 4xx is left alone.

**Two libraries retry underneath you.** React Query pauses every query while the browser
reports offline (`networkMode: 'online'`), so the page sat on "Loading…" and never
reached the cache; it is now `always`. And supabase-js retries a failed read three times
(1 s, 2 s, 4 s) by itself, which, with React Query's own two retries, kept a page with no saved copy on "Loading…"
for more than 15 s in the offline test.
It doesn't retry an abort, so the client's `fetch` throws one when the browser is surely
offline.

**Chained reads multiply the timeout.** The Desk reads the latest edition, then the
edition, then the comparison in two steps. On a slow connection each waits its own 4 s
before falling back, so the saved page took about 16 s to appear in full, not 4.
Accepted for now; a shared "the network is slow, stop waiting" signal would fix it.

Also: `autoUpdate` shows a deploy on the first open only if the registration reloads the
page (`virtual:pwa-register` does; a plain registration script needs a second open). And
the first visit's reads happen before the service worker controls the page, so they are
read again once it takes control, or the first offline open would have nothing saved.

---

## The Render Service Doesn't Read `render.yaml`

Render served `manifest.webmanifest` as `binary/octet-stream`. A `headers` rule added to
`frontend/render.yaml` and deployed changed nothing; the same rule added in Render's
dashboard set `Content-Type: application/manifest+json` at once. The live service takes
its settings from the dashboard, so a change to that file is not a change to the site.
Headers live in the dashboard, and the file notes the one rule that exists. Check a
hosting setting by the response that comes back, not by the config file in the repo.

---

## A New Origin Is a New Install

The site moved to its own domain, sentinel.job-joseph.com (17 Nov 2026), in front of the
same Render site. Two things follow from how browsers and Render work.

**An installed app belongs to its origin.** The service worker, its caches and the
home-screen install are all tied to the address they came from. The app installed from
the Render address keeps working there, with its own saved editions, and knows nothing of
the new domain; the new domain has to be installed again, and the old install removed by
hand. Nothing carries over, so settle the address before asking anyone to install.
Because the manifest's `start_url`, `scope` and icons are relative, the same build
works on both.

**Render's certificate needs the Cloudflare record grey-cloud.** The CNAME to the Render
site is DNS only. Render issues and renews the certificate itself and has to see the
requests to do it; with Cloudflare's proxy on (orange cloud), it can't. This is the
opposite of the Vercel setup behind Cloudflare Access, where the record must be proxied.

---

## When the Other Side's Error Is Its Own, Retrying Harder Is the Wrong Fix

GDACS answered HTTP 400 on some requests, and each one failed an edition. The first
reading was that something in the request was wrong, so the fetcher got a retry after 10 s,
then 60 s, on top of the shared HTTP layer's own retries. The retries stacked (a run could
spend ~10 min on a GDACS that was down) and about half still met the same 400. What
settled it was keeping the answer: the response body, the url and the time of every 4xx/5xx
(from edition 176). Every captured body was GDACS's own `Timeout expired. The timeout period
elapsed prior to obtaining a connection from the pool`, its database pool running out. The
request has one shape, the failures and successes differ only in the date, and 5 of the 12
first-attempt 400s answered 200 a minute later. A request GDACS really rejects looks
different: a validation body naming the field, within a few seconds. Nothing we send causes
it, so nothing we send can fix it.

Three things follow. **A transient fault outside your control shouldn't fail what doesn't
depend on it:** a flood or cyclone item is only as old as its last good fetch, so it stays
open and says so, and the edition stays ok; only a failed source the desk can't be written
without fails it. **A missing answer is not an answer:** "no advisory for 24 h" and "GDACS
didn't answer for 24 h" look the same in the data and mean opposite things, so the close
and level-drop rules wait while the source is stale. **One layer retries, and later:** a
second try a few minutes on, after the other work, meets a recovered pool more often than a
second try seconds later; stacked layers just make a bad run long. Alert on how long the
source has been stale (24 h), not on how often it failed in a row, which counts runs and
says nothing about whether anything was lost.

Keep the evidence in the record before deciding: the `http_errors` field was a few lines of
code and turned a guess into a decision.

---

## An Exit Code Says What Happened, Not Who Should Be Told

Every alert in the pipeline left through exit 1: systemd saw the unit fail and ran the
OnFailure hook, which sent the email. That was simple, and it worked while "alert" and
"failed" meant the same thing. Then editions that were ok began to alert (a failed archive,
a failed `events` write, and from 21 Dec a GDACS outage past 24 h), and each one showed the
unit as failed and sent an email titled FAILED for an edition that had published its desk.
The first dry run of the GDACS change exited 1 for an ok edition, which is how it showed.

The exit code is the run's own status: monitoring, `systemctl is-active` and the next person
to read the journal take it at its word. A message to a person is a separate decision, so an
ok edition now sends its own alert (the same channel and the same `alerts.log`) and exits 0,
and only a failed edition exits 1. The cost is that the alert path now runs inside the
pipeline, so it must never raise into it: a failed send is logged and the edition stays ok.
When a status and a notification are one signal, the first time they need to differ is the
time to split them.

---

## Missing Days Are Not Quiet Days

On 21 Dec FIRMS answered one run with no hotspots at all (edition 186): NOAA-20 had sent
nothing for the day before. The desk handled it as missing data. It assessed no day, wrote
and deleted nothing in `fire_events`, and kept the three open fire items last-known with
their levels and quiet clocks as they were.

The clock itself was less careful. It stored the first quiet day and counted the calendar
from there, so a day that never arrived would have counted as quiet and could have closed an
item. Its docstring already said "complete days". It now stores the list of days a run
assessed and counts those. When a rule waits for N days of evidence, count the days you
have evidence for, not the dates that have gone by.

The list has to hold dates, not a counter: three editions a day assess the same day.

---

## NOAA-20 Has Low Days Built In

20 Dec looked like a partial day: 315 fire events in India against 701 the day before, and
Bihar at 36 against 171, just after a feed outage. It mostly wasn't. NOAA-20 flies the same
ground tracks every 16 days, and on 4 Dec, the same tracks, there were 408 events against
694 the day before (Bihar 65 against 140), with no outage. The likely cause is viewing
angle. A drop on such a day can lower a state's level with nothing changed on the ground.

So compare a suspicious day with the same track 16 days earlier, not with yesterday. 20 Dec's
night pass stayed low even by that measure (258 raw hotspots against 449), and whether part
of it never arrived is still unknown. Each assessed day's night-pass count and its 16-day
counterpart are now kept in the run record, to judge later whether the completeness rule
should check them.

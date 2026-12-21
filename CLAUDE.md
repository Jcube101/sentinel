# Sentinel Monorepo

Sentinel tracks natural hazards in India. A Python pipeline on a Raspberry Pi reads five
public sources three times a day and writes to Supabase: raw `events` and `aqi_readings`,
and a **severity desk**, where every item (quake, flood, cyclone, fire activity per state,
national air quality) has a level from 1 to 4 and a reason. Each run is an **edition**,
numbered in `pipeline_runs`. The site, the **Situation Report**, prints each edition as a
newspaper front page from the desk tables; it no longer reads `events` or `aqi_readings`.

## Status (20 Nov 2026)
Both phases are complete. The severity pipeline (Phase 6) has run since 20 Oct, and
migrations 001-010 are applied. The Situation Report (Phase 7) has been live since 29 Oct
2026, about 22:30 IST. Part C followed on 29-30 Oct: FIRMS hotspots no longer go to `events`,
and the four older tables are private. Since then: fire levels on a new baseline (2023-2025
norms, a persistence mask, new Level 3 and 4 thresholds and caps; live from edition 83, 17
Nov) and a completeness guard on data.gov.in (migration 010); on 17 Nov the installable app
(PWA) and the move to sentinel.job-joseph.com; from edition 86 (18 Nov, 02:30 IST) EONET is
retired and an edition fails only when something the desk depends on failed (every failure
still alerts). The latest edition checked is 92 (20 Nov, 02:30 IST): ok, every source ok.
Open follow-ups: docs/severity-pipeline.md (*Follow-ups*), docs/situation-report-plan.md
(*Open follow-ups*) and ROADMAP.md.

## Structure
- pipeline/: Python pipeline, runs on the Raspberry Pi (jobpi) via a systemd timer at
  09:00, 15:00 and 21:00 UTC (14:30, 20:30 and 02:30 IST). Details: pipeline/CLAUDE.md
- frontend/: the Situation Report, Vite + React, a Render static site that deploys from
  `main` (live at sentinel.job-joseph.com, a custom domain on the Render site
  sentinel-frontend-8hem.onrender.com). Details: frontend/README.md
- docs/severity-pipeline.md: the severity desk's spec, decisions, current status and open
  follow-ups
- docs/situation-report-plan.md: the frontend's plan, decisions and the requests to the
  pipeline (P1–P8); docs/style-guide.md: how the site writes (every generated line follows it)
- docs/design/: design mock-ups for the site (DeskSeverity, DeskQuiet, DeskPhone, ItemFire,
  MapView, MapSymbols), read as visual and copy spec, not code
- ROADMAP.md (and pipeline/, frontend/ ROADMAP.md): phases and what's next; LEARNINGS.md:
  lessons from building it

## Rules
- Never mix pipeline and frontend dependencies
- Pipeline: Python/pip, entry point is pipeline/pipeline.py
- Frontend: Node/npm, entry point is frontend/
- Each subdirectory has its own dependency files

## Pipeline run order
One run of `pipeline/pipeline.py`, in this order. Each severity stage (4-8) is isolated:
if one fails, the run is marked failed and alerts, but the other stages still run and
earlier writes stand.
1. Run record: a `pipeline_runs` row; its id is the edition number, and it keeps the
   thresholds (severity.toml) the edition runs with
2. Fetchers: FIRMS, GDACS, USGS, OpenAQ (EONET was retired on 17 Nov 2026; its rows stay
   in `events`). A GDACS query that failed is tried once more after the other three
   (`_retry_failed_gdacs`); if it still fails, GDACS is stale for the run, never a failed
   edition
3. Writes: `events` (GDACS, USGS; FIRMS hotspots go only to the fire stages and
   the local archive), `aqi_readings`, then each source's freshness on `sources`
4. Fire events (`fire.py`): FIRMS hotspots clustered into `fire_events` by district
5. Fire desk (`fire_desk.py`): one item per state, levelled on its ratio to the seasonal norm
6. Desk (`desk.py`): quakes, floods and cyclones
7. Air (`air.py`): the national air item; CPCB's real-time feed on data.gov.in first,
   OpenAQ as the fallback
8. Quiet-day desk (`watch.py`): watching list and per-category status
9. Archive old rows and the run's FIRMS hotspots to local SQLite, then cleanup (only if
   the archive succeeded)
10. Staleness check, then the run record is closed as ok or failed. Failed only when
    something the desk depends on failed (a desk source, a severity stage, the edition's own
    record); any other failure (the `events` / `aqi_readings` writes, the local archive)
    leaves it ok but still alerts. GDACS is not a desk source: a stale GDACS (a query failed
    after its late retry) keeps its items last-known, leaves the edition ok and alerts once it
    has been stale for 24 h (pipeline/CLAUDE.md, *Alerts*). The exit code is the edition's:
    1 only for a failed edition (systemd then runs notify_failure.py, the one alert); an ok
    edition exits 0, and if it has something to report it sends that one alert itself

## Working rules
- **Worktrees:** the timer runs whatever is checked out in the main checkout, so it stays
  on `main`. Build each work item in its own git worktree, test it, and fast-forward merge
  only tested steps into `main`. One work item at a time, each tested and committed
  separately. Pipeline: pytest and `pipeline.py --dry-run` (steps, symlinks and clean-up in
  pipeline/CLAUDE.md, *Working on the pipeline*). Frontend: `npm test`, lint, both builds
  and a preview, then a check of the live site after Render deploys (frontend/README.md,
  *Working on the frontend*).
- **One session on `main` at a time.** When two sessions work in parallel (pipeline and
  frontend), only one merges into or pushes `main` at a time, and says when it is done.
  Before merging, check that `main` = `origin/main`. Another session's unpushed commit on
  local `main` is published by any push of `main`, so don't push until its owner says so.
- **Pipeline merges before frontend.** A frontend change that reads new pipeline fields
  merges after the pipeline change is on `main` and verified on a live edition. The
  frontend branch then rebases onto `main`, reruns its tests and merges. The field names go
  in docs/situation-report-plan.md (*Delivered by the pipeline session*).
- **Revert rule:** after a merge is verified on a live run, revert only if the changed
  stage itself fails. A run that fails because an unrelated outside source failed (GDACS,
  FIRMS, OpenAQ, data.gov.in) is not a reason to revert: keep the merge and report it.
- **Thresholds** live in `pipeline/severity.toml`, never in code.
- **Migrations** are numbered SQL files in `pipeline/migrations/` (001-010 applied; list in
  pipeline/CLAUDE.md, *Migrations*). Job pastes each one into the Supabase SQL
  editor (there is no DB URL on the Pi). Code that needs a migration is merged
  only after Job has applied it.
- **Grants:** only the service role (the pipeline) writes; anon and authenticated are
  read-only. Every migration that adds a table or view follows the pattern in
  pipeline/CLAUDE.md (*Supabase Data API grants*). The four older tables (`events`,
  `aqi_readings`, `sources`, `categories`) are private since migration 009: no anon access.
- **Tests and dry runs** never create `pipeline_runs` rows: a row is an edition.
- **Before pushing:** check that no secrets (`.env`, `.env.local`, keys), no local paths
  and no raw FIRMS archive (or `sentinel_archive.db`) are in the repo or the diff.

## Frontend

The Situation Report: one responsive site (the phone is the same site at narrow width),
read-only through the anon key. Plan and decisions: docs/situation-report-plan.md.

### Stack
- Vite 8 + React 19 + TypeScript, Tailwind CSS 3
- Leaflet (react-leaflet v5), raster tiles, no WebGL
- React Query (@tanstack/react-query) + @supabase/supabase-js, React Router 7
- Vitest for the desk logic (`npm test`)
- vite-plugin-pwa 2 (`injectManifest`) + Workbox: the installable app, service worker in
  `src/sw.ts`

### Dev
```bash
cd frontend
npm install
cp .env.example .env.local
npm run dev            # includes /dev/symbols
npm test
npm run build:preview  # the preview on the Pi: a build with /dev/symbols in it
```
Render runs the plain `npm run build`, which leaves the dev pages out.

### Environment Variables
- VITE_SUPABASE_URL
- VITE_SUPABASE_ANON_KEY
- VITE_DEV_PAGES=1 (optional): include `/dev/symbols` in a build

### Routes
`/` the latest edition's Desk, `/edition/:n` any edition as published, `/date/YYYY-MM-DD`
a day's edition (the first from 20:30 IST), `/item/:category/:ref` an item (`?edition=n`
for a past edition), `/map`, `/archive` (`?month=YYYY-MM`), `/sources`, `/about`.
Old addresses: `/insights` → `/archive`, `/dashboard` → `/map`, `/event/:id` → the desk
item whose `source_ref` is that event (else a short note). `/dev/symbols` draws every map
symbol (not linked, noindex).

### Key Patterns
- **Reads only the desk tables:** `pipeline_runs` (with `severity_config`),
  `desk_item_snapshots` (with `desk_items` embedded), `desk_items`, `category_status`,
  `desk_watch_snapshots`, `desk_watch`, `fire_day_points`, `fire_events`,
  `fire_state_daily`. Hooks in `src/hooks/useEdition.ts`.
- **Each edition as published (plan P1-P4):** from edition 29 a snapshot carries its own
  title, place and position, and each edition keeps its watching list; editions 1-28 fall
  back to `desk_items` and (latest edition only) `desk_watch`. Every edition's level rules
  come from `pipeline_runs.severity_config` (`scale.ts`, `scaleFrom`); its fire map from
  `fire_day_points`, cut at the fire items' `data_to`.
- **Fields from later editions (plan P5-P7, cyclone winds):** air city positions and each
  fire state's national rank from edition 30; a cyclone's position from 30, and its latest
  wind, peak, track and landfall from 32 (`wind.ts`); the days a quiet fire state has
  counted from 188. Older editions lack them, so every
  reader of these fields keeps a fallback (field names: docs/situation-report-plan.md,
  *Delivered by the pipeline session*).
- **Every line rebuilds for past editions:** templates in `src/lib/desk/` (copy, notes,
  words) read only the edition's own snapshots, its run time and the comparison with the
  edition about a day earlier (`changes.ts`), so `/edition/:n` prints the same words it
  did when published. `copy.test.ts`, `notes.test.ts` and `quiet.test.ts` hold real
  editions' copy to the letter, `editions.test.ts` the later fields and their fallbacks;
  fixtures in `src/lib/desk/__fixtures__/`.
- **Copy follows docs/style-guide.md:** news for ordinary readers, facts said plainly;
  caveats in each item's source line, the "As of" kicker and the page's Notes.
- **Ranking** (`entries.ts`): level, then cyclone, flood, earthquake, air, fire, then
  strength. Level 1 quakes are one row; fire states are one roundup unless Level 3+ or
  alone.
- **The level scale** for an edition is read from its `severity_config`; `SCALE` in
  `src/lib/desk/scale.ts` is the current rules, for fixtures and as the fallback.
- **Map** (`components/paper/PaperMap.tsx`, `mapSymbols.ts`): Esri World Light Gray tiles
  (keyless), warmed by a `.paper-map` filter in `index.css`; hazard symbols per
  docs/design/MapSymbols.dc.html; air squares per city from the air figures (P5, edition 30
  on); India's outline from `src/lib/desk/geo/india-coast.json`. Leaflet loads lazily,
  after the page's text.
- **Installable app (PWA; plan section 9):** the shell is precached and every navigation
  gets `index.html`, except the link-preview image `/og-image.png` (not precached; drawn by
  `scripts/gen-og-image.mjs`). Supabase reads are network first (4 s timeout, a 5xx falls back too),
  never stale-while-revalidate. The service worker marks a response from its cache
  (`X-Sentinel-Cache`); `lib/supabase.ts` reports it, `lib/offline.ts` holds the state and
  `OfflineBanner` says which edition is showing. Saved data is never shown as current; a
  page with no saved copy shows an error line. Any new read must stay a `GET` to be
  saved. `autoUpdate`: a deploy shows on the first open. No service worker in `npm run dev`.
- **Design tokens:** the paper palette in `src/index.css` `:root` (`--paper`, `--ink`,
  `--ink-muted`, `--rule`, `--fill`, `--fill-strong`, `--panel`, `--note`, `--accent`),
  aliased in `tailwind.config.js`.
- **Bundles:** the Desk is in the main chunk; other pages load on first visit; React,
  Supabase, React Query and Leaflet are chunks of their own (`vite.config.ts`).

"""Fire desk items: one per state, levelled on its ratio to the seasonal norm.

Step 6 of docs/severity-pipeline.md. Each run:

  1. Take the fire events (fire.py) of yesterday (UTC), once that day is
     complete in FIRMS. NOAA-20 crosses India about 06-10 UTC (day pass) and
     18-22 UTC (night pass, 2-3 orbits). A day is complete when this run's
     FIRMS rows hold its night pass ([fire.complete_day]); until then no
     levels are set and open items keep the last complete day's levels as
     last-known. FIRMS usually delivers the night pass by the next day's
     09:00 UTC run, but never sent it for 12 Oct 2026, nor 27 Oct's main
     orbit. Today's events so far go into figures as a partial count and
     never set the level.
  2. Per state, the FIRMS-derived level:
       fire events / the state's norm for that calendar week
       (data/fire_baseline.csv, step 5), counted only at min_fire_events
       or more: >= level_2_min_ratio -> 2, >= level_3_min_ratio -> 3;
       a fire event with max FRP >= level_4_min_frp_mw within
       level_4_near_km of a place of level_4_min_population people -> 4.
     The ratio-derived level is capped at ratio_level_cap and the "large fire
     near people" level at near_people_cap, until live counts are calibrated
     against the archive; the reason says when a cap lowers a level.
  3. A current GDACS wildfire alert located in the state, at an alert colour
     in gdacs_wildfire_alert_levels (Orange, Red; never Green), lifts the item
     to gdacs_wildfire_level ("forest fire"), whatever the cap. Other alerts
     are dropped: they are not on the item.
  4. Reconcile with the stored fire:<state> items: open at
     lifecycle.open_min_level, escalate or de-escalate, close only after
     close_after_hours of complete days below the open level (no fire
     events counts as below). Only days a run assessed are counted
     (figures.quiet_days): a day FIRMS was empty, failed or incomplete
     neither counts nor restarts the count. If FIRMS failed, or yesterday
     isn't complete, open items stay last-known. An open item whose stored
     level was set on an incomplete day (editions 26-27, before the rule)
     goes back to its last snapshot from a complete day first.

Each assessed day's night-pass hotspot count goes into the run record
(night_pass_record), to judge later whether completeness should check it.

Thresholds: severity.toml [fire]. Places: data/india_places.csv (GeoNames).
"""
import csv
import logging
import math
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache

import baseline
import desk
import fire

logger = logging.getLogger(__name__)

CATEGORY = "fire"
SOURCE = "FIRMS"
PRODUCT = "VIIRS NOAA-20 NRT"
PLACES_PATH = fire.DATA_DIR / "india_places.csv"
NOAA20_REPEAT_DAYS = 16   # NOAA-20 flies the same ground tracks every 16 days


def item_id(state: str) -> str:
    """fire:<state slug>, e.g. fire:madhya-pradesh."""
    return f"{CATEGORY}:" + re.sub(r"[^a-z0-9]+", "-", state.lower()).strip("-")


def complete_day(now: datetime) -> date:
    """The day fire levels come from: yesterday (UTC), and only once
    night_pass_missing() finds it complete. Today is never complete: at
    the 21:00 UTC run its night pass has at most its first orbit in."""
    return (now.astimezone(timezone.utc) - timedelta(days=1)).date()


def _day_text(d: date) -> str:
    return f"{d.day} {d:%b}"


# --- complete days ---------------------------------------------------------------------

def _acquired(rows: list[dict], day: date, cfg: dict) -> tuple[list[datetime], list[datetime]]:
    """(the times of every hotspot acquired on day, those of its night pass), from the raw
    rows: every confidence, before the static mask."""
    start = datetime.combine(day, time(0), tzinfo=timezone.utc)
    night_from = start + timedelta(hours=cfg["fire"]["complete_day"]["night_pass_from_hour_utc"])
    on_day = [t for r in rows if (t := desk._dt(r.get("started_at"))) and start <= t < start + timedelta(days=1)]
    return on_day, [t for t in on_day if t >= night_from]


def night_pass_record(rows: list[dict], day: date, cfg: dict) -> dict:
    """An assessed day's night-pass count, for pipeline_runs.sources.FIRMS.night_pass.
    Observation only: no rule reads it. same_track_hotspots, the count for the day NOAA-20
    last flew the same tracks, is filled in by pipeline.py from the local archive."""
    return {
        "day": day.isoformat(),
        "from_hour_utc": cfg["fire"]["complete_day"]["night_pass_from_hour_utc"],
        "hotspots": len(_acquired(rows, day, cfg)[1]),
        "same_track_day": (day - timedelta(days=NOAA20_REPEAT_DAYS)).isoformat(),
        "same_track_hotspots": None,
    }


def night_pass_missing(rows: list[dict], day: date, cfg: dict) -> str | None:
    """Why this run's FIRMS rows don't hold all of day yet, or None if they do.

    Complete: hotspots acquired on day at or after night_pass_from_hour_utc
    that span min_night_span_minutes, i.e. two of the night pass's orbits.
    Data from the next day proves nothing: on 28 Oct 2026 FIRMS delivered
    27 Oct's last orbit and 28 Oct's day pass, but not 27 Oct's main orbit.
    """
    c = cfg["fire"]["complete_day"]
    on_day, night = _acquired(rows, day, cfg)
    data_to = f"data to {max(on_day).astimezone(timezone.utc):%H:%M} UTC" if on_day else "no data"
    if not night:
        return f"{_day_text(day)} incomplete in FIRMS ({data_to}, no night pass yet)"
    if max(night) - min(night) >= timedelta(minutes=c["min_night_span_minutes"]):
        return None
    return f"{_day_text(day)} incomplete in FIRMS (night pass partly in, {data_to})"


def _before_night_pass(value, cfg: dict) -> bool:
    """A fire item's data time (figures.data_to, a trend point's at) earlier
    in its day than the night pass: levelled on an incomplete day."""
    at = desk._dt(value)
    return at is not None and at.astimezone(timezone.utc).hour < cfg["fire"]["complete_day"]["night_pass_from_hour_utc"]


def restore_complete_levels(supabase, existing: dict[str, dict], cfg: dict, now: datetime) -> list[str]:
    """Open fire items levelled on an incomplete day go back to their last
    snapshot from a complete day: level, reason, figures (quiet clock
    included), title and data time. Changes the items in existing in
    place; returns their ids.

    Only items from before the [fire.complete_day] rule qualify (editions
    26-27 levelled 27 Oct on day-pass data); the rule sets no new ones.
    """
    stale = [i for i in existing.values() if i["category"] == CATEGORY and i["status"] == "open"
             and _before_night_pass((i.get("figures") or {}).get("data_to"), cfg)]
    if not stale:
        return []
    since = now - timedelta(days=cfg["fire"]["events_retention_days"])
    snaps = (supabase.table(desk.SNAPSHOTS_TABLE)
             .select("run_id,item_id,status,severity_level,severity_reason,figures")
             .in_("item_id", [i["id"] for i in stale]).gte("taken_at", since.isoformat()).execute().data)
    restored = []
    for item in stale:
        good = [s for s in snaps if s["item_id"] == item["id"]
                and (s.get("figures") or {}).get("data_to")
                and not _before_night_pass(s["figures"]["data_to"], cfg)]
        last = max(good, key=lambda s: s["run_id"], default=None)
        if last is None or last["status"] != "open":
            logger.warning("fire desk: %s was levelled on an incomplete day and has no open snapshot from a "
                           "complete day to restore; left as it is", item["id"])
            continue
        f = last["figures"]
        item.update(severity_level=last["severity_level"],
                    severity_reason=last["severity_reason"].split(desk.LAST_KNOWN_SEP)[0],
                    figures=f, title=_title(f.get("state") or item["place_name"], f.get("district_count") or 0,
                                            f.get("gdacs_wildfire")),
                    observed_at=f["data_to"], source_updated_at=f["data_to"])
        restored.append(item["id"])
    return restored


def _count(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


# --- inputs ----------------------------------------------------------------------------

@lru_cache(maxsize=1)
def load_places() -> tuple[tuple[str, float, float, int], ...]:
    """(name, lat, lon, population) for India's places of 15,000+ people."""
    with open(PLACES_PATH, newline="", encoding="utf-8") as f:
        return tuple((r["name"], float(r["latitude"]), float(r["longitude"]), int(r["population"]))
                     for r in csv.DictReader(f))


def large_fires_near_people(events: list[dict], places, cfg: dict) -> list[dict]:
    """Fire events at or above level_4_min_frp_mw (and with at least level_4_min_hotspots
    hotspots) within level_4_near_km of a place of level_4_min_population people,
    biggest fire first."""
    f = cfg["fire"]
    towns = [p for p in places if p[3] >= f["level_4_min_population"]]
    out = []
    for e in events:
        if e["frp_max"] < f["level_4_min_frp_mw"] or e.get("hotspot_count", 1) < f["level_4_min_hotspots"]:
            continue
        near = [(fire.haversine_km(e["latitude"], e["longitude"], lat, lon), name, pop)
                for name, lat, lon, pop in towns]
        near = [t for t in near if t[0] <= f["level_4_near_km"]]
        if near:
            km, name, pop = min(near)
            out.append({"fire_event": e["id"], "district": e["district"], "frp_max": e["frp_max"],
                        "place": name, "population": pop, "km": round(km, 1),
                        "latitude": e["latitude"], "longitude": e["longitude"]})
    out.sort(key=lambda x: (-x["frp_max"], x["fire_event"]))
    return out


def lifting_alerts(alerts: list[dict], cfg: dict) -> list[dict]:
    """The alerts whose colour lifts a state (fire.gdacs_wildfire_alert_levels)."""
    colours = set(cfg["fire"]["gdacs_wildfire_alert_levels"])
    return [a for a in alerts if a.get("alert_level") in colours]


def wildfire_alerts_by_state(alerts: list[dict], districts, cfg: dict) -> tuple[dict[str, list[dict]], int]:
    """Current GDACS wildfire alerts by the state their point falls in.

    Returns ({state: [alert summary]}, alerts outside India's districts).
    """
    current = [a for a in alerts if a["eventtype"] == "WF" and a["iscurrent"]
               and a["latitude"] is not None and a["longitude"] is not None]
    excluded = set(cfg["fire"]["excluded_district_ids"])
    by_state, unmatched = defaultdict(list), 0
    for a, place in zip(current, districts.locate([(a["latitude"], a["longitude"]) for a in current])):
        if place is None or place["id"] in excluded:
            unmatched += 1
            continue
        by_state[place["state"]].append({
            "id": a["id"], "name": a["name"],
            "alert_level": a["episodealertlevel"] or a["alertlevel"],
            "from": a["fromdate"], "to": a["todate"], "url": a["url"],
        })
    return {state: kept for state, found in by_state.items() if (kept := lifting_alerts(found, cfg))}, unmatched


# --- one state -------------------------------------------------------------------------

def ratio_level(events: int, norm: float | None, cfg: dict) -> tuple[int, float | None, bool]:
    """(level, ratio, counted) for a day's fire events against the norm.

    counted: there is a norm and at least min_fire_events, so the ratio
    sets the level. A norm of 0 (no fires that week in the archive) gives
    ratio None and, once counted, the top ratio level.
    """
    f = cfg["fire"]
    if norm is None or events < f["min_fire_events"]:
        return 1, (events / norm if norm else None), False
    if norm == 0:
        return 3, None, True
    ratio = events / norm
    if ratio >= f["level_3_min_ratio"]:
        return 3, ratio, True
    if ratio >= f["level_2_min_ratio"]:
        return 2, ratio, True
    return 1, ratio, True


def _ratio_text(r: float) -> str:
    return f"{r:.2f}" if r < 10 else f"{r:.0f}"


def _norm_text(n: float) -> str:
    return f"{n:.0f}" if n >= 10 else f"{n:.1f}"


def _title(state: str, districts: int, alerts) -> str:
    if districts:
        return f"Fire activity in {districts} {state} district" + ("" if districts == 1 else "s")
    if alerts:
        return f"Forest fire in {state}"
    return f"No fire activity in {state}"


def state_candidate(state: str, events: list[dict], today_events: list[dict], norm: dict | None,
                    alerts: list[dict], *, cfg: dict, day: date, today: date, places,
                    gdacs_checked: bool, data_to: datetime | None) -> desk.Candidate:
    """The fire item for one state from its complete day's fire events."""
    f = cfg["fire"]
    alerts = lifting_alerts(alerts, cfg)   # also drops Green alerts an older item carried
    n = len(events)
    mean = norm["mean_daily_events"] if norm else None
    r_level, ratio, counted = ratio_level(n, mean, cfg)
    near = large_fires_near_people(events, places, cfg)
    near_level = 4 if near else 1
    firms_level = max(r_level, near_level)
    ratio_cap, near_cap = f["ratio_level_cap"], f["near_people_cap"]
    held_at = max(min(r_level, ratio_cap), min(near_level, near_cap))   # each kind of level under its own cap
    gdacs_level = f["gdacs_wildfire_level"] if alerts else None
    level = max(held_at, gdacs_level or 1)
    capped = firms_level > level

    when = _day_text(day)
    if n == 0:
        firms_text = f"no fire events on {when}"
    elif mean is None:
        firms_text = f"{_count(n, 'fire event')} on {when}; no seasonal norm for {state}"
    elif not counted:
        firms_text = (f"{_count(n, 'fire event')} on {when}, too few to compare with the norm "
                      f"(minimum {f['min_fire_events']})")
    elif ratio is None:
        firms_text = f"{n} fire events on {when}; none in this week in {norm['years'].replace('-', '–')}"
    else:
        firms_text = f"{n} fire events on {when}, {_ratio_text(ratio)}× the seasonal norm ({_norm_text(mean)}/day)"
    if near:
        big = near[0]
        firms_text += f"; large fire ({big['frp_max']:.0f} MW) {big['km']:g} km from {big['place']}"
    parts = [firms_text]
    if alerts:
        a = alerts[0]
        parts.insert(0, f"forest fire: GDACS {a['alert_level']} wildfire alert ({a['name']})")
    reason = "; ".join(parts)
    reason = reason[0].upper() + reason[1:]
    if capped:
        reason += f" · capped at Level {held_at} pending calibration (would be Level {firms_level})"

    districts = defaultdict(lambda: {"fire_events": 0, "hotspots": 0, "frp_max": 0.0})
    for e in events:
        d = districts[(e["district_id"], e["district"])]
        d["fire_events"] += 1
        d["hotspots"] += e["hotspot_count"]
        d["frp_max"] = max(d["frp_max"], e["frp_max"])
    district_list = sorted(({"district": name, "district_id": did, **v} for (did, name), v in districts.items()),
                           key=lambda d: (-d["fire_events"], d["district"]))

    k = len(district_list)
    title = _title(state, k, alerts)

    if events:
        lat = round(sum(e["latitude"] for e in events) / n, 4)
        lon = round(sum(e["longitude"] for e in events) / n, 4)
    else:
        lat = lon = None

    return desk.Candidate(
        id=item_id(state), category=CATEGORY, source=SOURCE, source_ref=None,
        title=title, place_name=state, latitude=lat, longitude=lon,
        level=level, reason=reason, observed_at=data_to, source_updated_at=data_to,
        figures={
            "state": state,
            "day": day.isoformat(),
            "week": baseline.week_of(day),
            "fire_events": n,
            "hotspots": sum(e["hotspot_count"] for e in events),
            "district_count": k,
            "districts": district_list,
            "norm_daily_events": mean,
            "norm_max_daily_events": norm["max_daily_events"] if norm else None,
            "norm_years": norm["years"] if norm else None,
            "ratio_to_norm": round(ratio, 3) if ratio is not None else None,
            "min_fire_events": f["min_fire_events"],
            "ratio_counted": counted,
            "ratio_level": r_level,
            "large_fires_near_people": near[:5],
            "firms_level": firms_level,
            "ratio_level_cap": ratio_cap,
            "near_people_cap": near_cap,
            "calibration_cap": ratio_cap,   # the old single key, for readers of earlier editions
            "capped": capped,
            "gdacs_wildfire": alerts,
            "gdacs_level": gdacs_level,
            "gdacs_checked": gdacs_checked,
            "quiet_since": None,
            "quiet_days": None,
            "data_to": data_to.isoformat() if data_to else None,
            "product": PRODUCT,
            "today": {
                "date": today.isoformat(),
                "partial": True,
                "fire_events": len(today_events),
                "hotspots": sum(e["hotspot_count"] for e in today_events),
                "district_count": len({e["district_id"] for e in today_events}),
            },
        },
    )


# --- lifecycle --------------------------------------------------------------------------

def start_quiet_clock(candidates: list[desk.Candidate], existing: dict[str, dict], day: date, cfg: dict) -> None:
    """For an open item below the open level: figures.quiet_days, every complete day a run
    has assessed it there, this one included (several runs assess one day: it is listed
    once), and figures.quiet_since, the first of them. A day no run assessed is not listed."""
    open_min = cfg["fire"]["lifecycle"]["open_min_level"]
    for c in candidates:
        old = existing.get(c.id)
        if c.level >= open_min or old is None or old["status"] != "open":
            continue
        days = sorted({*_quiet_days(old.get("figures") or {}), day.isoformat()})
        c.figures["quiet_since"], c.figures["quiet_days"] = days[0], days


def _quiet_days(figures: dict) -> list[str]:
    """The quiet days a stored item has counted. An item stored before figures.quiet_days
    (22 Dec 2026) has only quiet_since and the last day it was assessed (figures.day):
    every day from one to the other counts, as it did then."""
    if figures.get("quiet_days"):
        return figures["quiet_days"]
    if not figures.get("quiet_since"):
        return []
    first = date.fromisoformat(figures["quiet_since"])
    last = date.fromisoformat(figures.get("day") or figures["quiet_since"])
    return [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]


def quiet_hours(candidate: desk.Candidate, day: date) -> int:
    """Hours of complete, assessed days the item has been below the open level, up to and
    including day: 24 for each day in figures.quiet_days."""
    return 24 * sum(d <= day.isoformat() for d in candidate.figures.get("quiet_days") or [])


def build_candidates(day_rows: list[dict], today_rows: list[dict], alerts: dict[str, list[dict]],
                     existing: dict[str, dict], *, cfg: dict, day: date, today: date, norms: dict, places,
                     gdacs_checked: bool, data_to: datetime | None) -> list[desk.Candidate]:
    """One candidate per state with fire events on day, a wildfire alert, or an open item.

    day_rows / today_rows: fire_events rows of the complete day and of today.
    alerts: {state: [alert summary]}; when GDACS was not checked this run,
    open items keep their last known alerts.
    """
    by_state, by_state_today = defaultdict(list), defaultdict(list)
    for r in day_rows:
        by_state[r["state"]].append(r)
    for r in today_rows:
        by_state_today[r["state"]].append(r)
    open_states = {(i.get("figures") or {}).get("state") or i["place_name"]: i
                   for i in existing.values() if i["status"] == "open" and i["category"] == CATEGORY}
    alerts = dict(alerts)
    if not gdacs_checked:
        for state, item in open_states.items():
            if (item.get("figures") or {}).get("gdacs_wildfire"):
                alerts[state] = item["figures"]["gdacs_wildfire"]
    week = baseline.week_of(day)
    candidates = [
        state_candidate(state, by_state.get(state, []), by_state_today.get(state, []), norms.get((state, week)),
                        alerts.get(state, []), cfg=cfg, day=day, today=today, places=places,
                        gdacs_checked=gdacs_checked, data_to=data_to)
        for state in sorted(set(by_state) | set(alerts) | set(open_states))
    ]
    ranks = state_ranks({state: len(rows) for state, rows in by_state.items()})
    for c in candidates:
        rank, shared = ranks.get(c.place_name, (None, False))
        c.figures.update(state_rank=rank, rank_shared=shared, states_with_fires=len(ranks))
    start_quiet_clock(candidates, existing, day, cfg)
    return candidates


def state_ranks(fire_events: dict[str, int]) -> dict[str, tuple[int, bool]]:
    """{state: (rank, shared)} by fire events on the day, most first, over every
    state with any (not only those on the desk), so copy can say "the most fires
    of any state". Equal counts share a rank (1, 2, 2, 4)."""
    counts = sorted((n for n in fire_events.values() if n > 0), reverse=True)
    return {state: (counts.index(n) + 1, counts.count(n) > 1) for state, n in fire_events.items() if n > 0}


def reconcile_items(existing: dict[str, dict], candidates: list[desk.Candidate], *, cfg: dict, day: date,
                    now: datetime, run_id: int | None, note: str | None = None) -> tuple[list[dict], list[dict]]:
    """desk.reconcile with the fire lifecycle. note: why there are no new
    levels this run (FIRMS failed); open items then stay last-known."""
    lifecycle = cfg["fire"]["lifecycle"]
    return desk.reconcile(
        existing, candidates, categories={CATEGORY}, source_good=note is None,
        open_min_level=lifecycle["open_min_level"], expired=lambda item: False, now=now,
        run_id=run_id, last_known_note=note,
        closes=lambda c, old: quiet_hours(c, day) >= lifecycle["close_after_hours"])


# --- watching (step 7) -----------------------------------------------------------------

def watch_subjects(candidates: list[desk.Candidate], items: list[dict], norms: dict, *, cfg: dict, day: date,
                   data_to: datetime | None) -> list[desk.WatchSubject]:
    """Every state with a norm for the week, measured as fire events on the
    complete day against the count its next level needs:
    max(min_fire_events, that level's ratio x the norm). Only ratio levels
    are measured (Level 4 has no distance), up to ratio_level_cap. Trend
    points from an incomplete day (stored by editions 26-27) are dropped."""
    f = cfg["fire"]
    week = baseline.week_of(day)
    by_state = {c.place_name: c for c in candidates}
    open_ids = {i["id"] for i in items if i["status"] == "open"}
    reachable = min(f["ratio_level_cap"], 3)
    keep_point = lambda point: not _before_night_pass(point.get("at"), cfg)  # noqa: E731
    out = []
    for (state, w), norm in sorted(norms.items()):
        if w != week or state == baseline.NATIONAL:
            continue
        c = by_state.get(state)
        level = c.level if c else 1
        next_level = level + 1 if level < reachable else None
        threshold = metric = None
        if next_level:
            ratio, mean = f[f"level_{next_level}_min_ratio"], norm["mean_daily_events"]
            threshold = max(f["min_fire_events"], math.ceil(ratio * mean - 1e-9))
            metric = (f"fire events on {_day_text(day)}; Level {next_level} needs {ratio:g}× the norm "
                      f"({_norm_text(mean)}/day) and at least {f['min_fire_events']}")
        sid = item_id(state)
        out.append(desk.WatchSubject(
            id=sid, category=CATEGORY, title=state, item_id=sid if sid in open_ids else None, level=level,
            next_level=next_level, metric=metric, value=c.figures["fire_events"] if c else 0,
            threshold=threshold, source_updated_at=data_to, keep_point=keep_point))
    return out


# --- stage ------------------------------------------------------------------------------

def run_fire_desk(supabase, run_id: int | None, results: dict, now: datetime, *, rows: list[dict] | None = None,
                  write: bool = True, cfg: dict | None = None, norms: dict | None = None,
                  districts=None, places=None) -> dict:
    """Build, reconcile and (if write) store the per-state fire items.

    rows: this run's fire_events rows from the fire stage; rebuilt from the
    FIRMS fetch when None (the fire stage failed after fetching).
    """
    cfg = cfg or desk.severity_config.load()
    day = complete_day(now)
    today = now.astimezone(timezone.utc).date()
    firms, gdacs = results["FIRMS"], results.get("GDACS")
    # GDACS's wildfire query answered (fetchers/gdacs.py). Since 29 Nov 2026 it runs even
    # when the floods/cyclones query fails, which fails GDACS for the run, so GDACS's own
    # status doesn't decide it. Without the flag (GDACS's fetch failed outright, no
    # extras) it falls back to that status.
    gdacs_good = gdacs is not None and gdacs.extras.get("wildfires_ok", gdacs.status == "ok")

    note, day_spots = None, []
    if firms.status == "empty":
        note = "FIRMS returned no hotspots this run"
    elif firms.status != "ok":
        note = "FIRMS fetch failed this run"
    else:
        day_spots = [r for r in firms.rows if (r.get("raw") or {}).get("acq_date") == day.isoformat()]
        if not day_spots:
            note = f"no FIRMS data for {_day_text(day)} in this run"
        else:
            note = night_pass_missing(firms.rows, day, cfg)

    day_rows, today_rows, alerts, unmatched = [], [], {}, 0
    if note is None:
        districts = districts or fire.Districts.india()
        if rows is None:
            rows = fire.run_fire(supabase, run_id, results, now, write=False, cfg=cfg, districts=districts)["rows"]
        day_rows = [r for r in rows if r["acq_date"] == day.isoformat()]
        today_rows = [r for r in rows if r["acq_date"] == today.isoformat()]
        if gdacs_good:
            alerts, unmatched = wildfire_alerts_by_state(gdacs.extras.get("alerts", []), districts, cfg)

    try:
        ids = {item_id(r["state"]) for r in day_rows} | {item_id(s) for s in alerts}
        existing = desk.load_items(supabase, {CATEGORY}, sorted(ids))
        restored = restore_complete_levels(supabase, existing, cfg, now)
    except Exception as exc:
        if write:
            raise
        logger.warning("dry-run: could not read desk items — %s", exc)
        existing, restored = {}, []

    candidates, watch = [], []
    if note is None:
        norms = norms if norms is not None else baseline.load()
        times = [t for r in day_spots if (t := desk._dt(r.get("started_at")))]
        data_to = max(times) if times else None
        candidates = build_candidates(
            day_rows, today_rows, alerts, existing, cfg=cfg, day=day, today=today, norms=norms,
            places=places if places is not None else load_places(), gdacs_checked=gdacs_good, data_to=data_to)

    items, snapshots = reconcile_items(existing, candidates, cfg=cfg, day=day, now=now, run_id=run_id, note=note)
    if write:
        desk.store(supabase, items, snapshots)
    if note is None:
        watch = watch_subjects(candidates, items, norms, cfg=cfg, day=day, data_to=data_to)

    open_items = sorted((i for i in items if i["status"] == "open"), key=lambda i: (-i["severity_level"], i["id"]))
    ranked = sorted((c for c in candidates if c.figures["ratio_counted"] and c.figures["ratio_to_norm"] is not None),
                    key=lambda c: -c.figures["ratio_to_norm"])
    return {
        "items": items,
        "watch": watch,
        "day": day.isoformat() if note is None else None,   # the day this run's levels come from
        "source_good": note is None,
        "note": note,
        "night_pass": night_pass_record(firms.rows, day, cfg) if note is None else None,
        "restored": restored,
        "assessed": len(candidates),
        "open": [f"{i['place_name']} L{i['severity_level']}" + (" capped" if (i.get("figures") or {}).get("capped") else "")
                 + (" last-known" if i["last_known"] else "") for i in open_items],
        "max_level": max((i["severity_level"] for i in open_items), default=None),
        "changes": {s["item_id"]: s["change"] for s in snapshots if s["change"]},
        "top_ratios": [f"{c.place_name} {c.figures['fire_events']}/{c.figures['norm_daily_events']:.1f} "
                       f"= {c.figures['ratio_to_norm']:.2f}x" for c in ranked[:5]],
        "unmatched_alerts": unmatched,
    }

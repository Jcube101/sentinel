"""fire_desk.py: per-state fire items from the last complete UTC day vs the seasonal norm."""
import copy
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import baseline
import fire
import fire_desk
from runs import FetchResult
from severity_config import load
from tests.fakes import FakeSupabase
from tests.test_fire import DISTRICTS, _row as _hotspot_row

# Thresholds pinned here, so retuning severity.toml doesn't break these
# mechanics tests (test_severity_config checks the repo's values).
CFG = load()
CFG["fire"].update(min_fire_events=10, level_2_min_ratio=1.25, level_3_min_ratio=2.0, ratio_level_cap=2, near_people_cap=2,
                   level_4_min_frp_mw=100, level_4_min_hotspots=1, level_4_near_km=10, level_4_min_population=100_000)
CFG["fire"]["lifecycle"].update(open_min_level=2, close_after_hours=120)
NOW = datetime(2026, 10, 21, 9, 0, tzinfo=timezone.utc)   # first run of 21 Oct: complete day = 20 Oct
DAY, TODAY = date(2026, 10, 20), date(2026, 10, 21)
NORMS = {(state, week): {"mean_daily_events": mean, "max_daily_events": 40, "years": "2024-2025"}
         for week in range(40, 46) for state, mean in (("Punjab", 10.0), ("Haryana", 0.0))}
PLACES = (("Amritsar", 31.63, 74.87, 1_100_000), ("Tarn Taran", 31.45, 74.93, 50_000))


def _cfg(**fire_overrides):
    cfg = copy.deepcopy(CFG)
    cfg["fire"].update(fire_overrides)
    return cfg


def _event(i, *, state="Punjab", district="Amritsar", did="D1", day=DAY, lat=31.5, lon=74.5, frp=5.0, hotspots=1):
    return {"id": f"FIRE-{state}-{day}-{district}-{i}", "acq_date": day.isoformat(), "state": state,
            "district": district, "district_id": did, "latitude": lat, "longitude": lon,
            "frp_max": frp, "hotspot_count": hotspots}


def _events(n, **kw):
    return [_event(i, **kw) for i in range(n)]


def _candidate(events, *, state="Punjab", today_events=(), alerts=(), cfg=CFG, norm=NORMS[("Punjab", 42)]):
    return fire_desk.state_candidate(
        state, list(events), list(today_events), norm, list(alerts), cfg=cfg, day=DAY, today=TODAY,
        places=PLACES, gdacs_checked=True, data_to=datetime(2026, 10, 20, 20, 41, tzinfo=timezone.utc))


def _wildfire(eid=1, lat=31.5, lon=74.5, current=True, kind="WF", colour="Orange"):
    return {"id": f"GDACS-{kind}-{eid}", "eventtype": kind, "eventid": eid, "name": f"Forest fire {eid}",
            "alertlevel": colour, "episodealertlevel": colour, "iscurrent": current,
            "fromdate": "2026-10-19T00:00:00+00:00", "todate": "2026-10-21T00:00:00+00:00",
            "latitude": lat, "longitude": lon, "url": "https://www.gdacs.org/report"}


# --- the day, ids, places ----------------------------------------------------------------

@pytest.mark.parametrize("now, day", [
    (datetime(2026, 10, 21, 9, 0, tzinfo=timezone.utc), DAY),     # 14:30 IST run
    (datetime(2026, 10, 21, 15, 0, tzinfo=timezone.utc), DAY),    # 20:30 IST
    (datetime(2026, 10, 21, 21, 0, tzinfo=timezone.utc), DAY),    # 02:30 IST on 22 Oct: still UTC 21 Oct
    (datetime(2026, 10, 22, 2, 30, tzinfo=ZoneInfo("Asia/Kolkata")), DAY),
    (datetime(2026, 10, 22, 0, 30, tzinfo=timezone.utc), TODAY),
])
def test_complete_day_is_yesterday_utc(now, day):
    assert fire_desk.complete_day(now) == day


def test_item_ids():
    assert fire_desk.item_id("Madhya Pradesh") == "fire:madhya-pradesh"
    assert fire_desk.item_id("Dadra and Nagar Haveli and Daman and Diu") == "fire:dadra-and-nagar-haveli-and-daman-and-diu"


def test_places_file():
    places = {p[0]: p for p in fire_desk.load_places()}
    assert places["Ludhiana"][3] > 1_000_000 and places["Bathinda"][3] > 100_000
    assert sum(1 for p in places.values() if p[3] >= 100_000) > 500


def test_build_places_keeps_indian_populated_places_only():
    from tools import build_places

    def line(gid, name, code="PPL", country="IN", pop="150000"):
        f = [str(gid), name, name, "", "30.2", "74.9", "P", code, country] + [""] * 5 + [pop] + [""] * 4
        return "\t".join(f) + "\n"

    places = build_places.india_places([line(1, "Bathinda"), line(2, "Model Town", code="PPLX"),
                                        line(3, "Lahore", country="PK"), line(4, "Kasur", pop="20000")])
    assert [(p["name"], p["population"]) for p in places] == [("Bathinda", 150000), ("Kasur", 20000)]


# --- levels ---------------------------------------------------------------------------------

@pytest.mark.parametrize("events, norm, level, counted", [
    (9, 1.0, 1, False),       # 9x norm, but under the 10-event minimum
    (12, 10.0, 1, True),      # 1.2x
    (25, 20.0, 2, True),      # 1.25x
    (39, 20.0, 2, True),      # 1.95x
    (40, 20.0, 3, True),      # 2.0x
    (10, 0.0, 3, True),       # fires where the archive has none that week
    (50, None, 1, False),     # no norm for the state
])
def test_ratio_levels(events, norm, level, counted):
    got_level, _, got_counted = fire_desk.ratio_level(events, norm, CFG)
    assert (got_level, got_counted) == (level, counted)


def test_level_2_from_the_ratio():
    c = _candidate(_events(15))
    assert c.level == 2 and c.id == "fire:punjab" and c.source == "FIRMS" and c.category == "fire"
    assert c.reason == "15 fire events on 20 Oct, 1.50× the seasonal norm (10/day)"
    assert c.title == "Fire activity in 1 Punjab district"
    assert c.figures["ratio_to_norm"] == 1.5 and c.figures["capped"] is False and c.figures["week"] == 42


def test_cap_holds_firms_levels_at_2_and_says_so():
    c = _candidate(_events(30))
    assert c.level == 2
    assert c.reason == ("30 fire events on 20 Oct, 3.00× the seasonal norm (10/day)"
                        " · capped at Level 2 pending calibration (would be Level 3)")
    assert (c.figures["ratio_level"], c.figures["firms_level"], c.figures["capped"]) == (3, 3, True)

    uncapped = _candidate(_events(30), cfg=_cfg(ratio_level_cap=4, near_people_cap=4))
    assert uncapped.level == 3 and "capped" not in uncapped.reason and uncapped.figures["capped"] is False


def test_minimum_fire_count_before_the_ratio_counts():
    c = _candidate(_events(8), norm={"mean_daily_events": 0.5, "max_daily_events": 3, "years": "2024-2025"})
    assert c.level == 1 and c.figures["ratio_counted"] is False and c.figures["ratio_to_norm"] == 16.0
    assert c.reason == "8 fire events on 20 Oct, too few to compare with the norm (minimum 10)"


def test_zero_norm():
    c = _candidate(_events(10, state="Haryana", district="Karnal", did="D2"), state="Haryana",
                   norm=NORMS[("Haryana", 42)])
    assert c.level == 2 and c.figures["ratio_to_norm"] is None and c.figures["firms_level"] == 3
    assert c.reason.startswith("10 fire events on 20 Oct; none in this week in 2024–2025 · capped at Level 2")


def test_large_fire_near_a_city_is_level_4_but_capped():
    big = _event(99, lat=31.60, lon=74.85, frp=150.0)   # ~4 km from Amritsar (1.1 million)
    c = _candidate(_events(3) + [big])
    assert c.level == 2 and c.figures["firms_level"] == 4
    assert "large fire (150 MW) 3.8 km from Amritsar" in c.reason and c.reason.endswith("(would be Level 4)")
    (fire,) = c.figures["large_fires_near_people"]
    assert (fire["place"], fire["latitude"], fire["longitude"]) == ("Amritsar", 31.60, 74.85)   # for the map
    assert _candidate([big], cfg=_cfg(ratio_level_cap=4, near_people_cap=4)).level == 4


def test_the_two_caps_are_independent():
    """15 Nov 2026: the ratio level and the large-fire-near-people level each have their own cap."""
    big = _event(99, lat=31.60, lon=74.85, frp=150.0)
    # Level 4 lifted, ratio levels still capped at 2: a large fire shows as Level 4, a 3x day stays 2.
    near_only = _cfg(ratio_level_cap=2, near_people_cap=4)
    assert _candidate([big], cfg=near_only).level == 4
    heavy = _candidate(_events(30), cfg=near_only)
    assert heavy.level == 2 and heavy.figures["capped"] is True and heavy.figures["ratio_level_cap"] == 2
    assert heavy.reason.endswith("capped at Level 2 pending calibration (would be Level 3)")
    # Ratio levels lifted, Level 4 still capped: the 3x day is Level 3, the large fire is held at 2 (and says so).
    ratio_only = _cfg(ratio_level_cap=4, near_people_cap=2)
    assert _candidate(_events(30), cfg=ratio_only).level == 3
    held = _candidate([big], cfg=ratio_only)
    assert held.level == 2 and held.reason.endswith("capped at Level 2 pending calibration (would be Level 4)")
    # A large fire on a 3x day under ratio cap 3 / near cap 2: the day's Level 3 stands, Level 4 is not shown.
    both = _candidate(_events(30) + [big], cfg=_cfg(ratio_level_cap=3, near_people_cap=2))
    assert both.level == 3 and both.figures["firms_level"] == 4 and both.figures["capped"] is True


@pytest.mark.parametrize("event", [
    _event(1, lat=31.46, lon=74.93, frp=150.0),   # next to Tarn Taran, only 50,000 people
    _event(2, lat=31.60, lon=74.85, frp=90.0),    # near Amritsar, but under 100 MW
    _event(3, lat=31.40, lon=74.20, frp=300.0),   # big, but 60+ km from Amritsar
])
def test_no_level_4(event):
    assert _candidate([event], cfg=_cfg(ratio_level_cap=4, near_people_cap=4)).figures["firms_level"] == 1


def test_gdacs_wildfire_lifts_past_the_cap():
    alert = {"id": "GDACS-WF-1", "name": "Forest fire 1", "alert_level": "Orange", "url": "u", "from": None, "to": None}
    c = _candidate(_events(3), alerts=[alert])
    assert c.level == 3 and c.figures["gdacs_level"] == 3 and not c.figures["capped"]
    assert c.reason == ("Forest fire: GDACS Orange wildfire alert (Forest fire 1); "
                        "3 fire events on 20 Oct, too few to compare with the norm (minimum 10)")
    no_events = _candidate([], alerts=[alert])
    assert no_events.level == 3 and no_events.title == "Forest fire in Punjab" and no_events.latitude is None


def test_green_wildfire_alert_does_not_lift():
    green = {"id": "GDACS-WF-1", "name": "Forest fire 1", "alert_level": "Green", "url": "u", "from": None, "to": None}
    c = _candidate(_events(3), alerts=[green])
    assert c.level == 1 and c.figures["gdacs_level"] is None and c.figures["gdacs_wildfire"] == []
    assert "GDACS" not in c.reason and c.title != "Forest fire in Punjab"
    assert _candidate([], alerts=[green]).level == 1
    # an Orange one next to it still lifts, and is the only one kept
    orange = dict(green, id="GDACS-WF-2", alert_level="Orange")
    both = _candidate(_events(3), alerts=[green, orange])
    assert both.level == 3 and [a["id"] for a in both.figures["gdacs_wildfire"]] == ["GDACS-WF-2"]


def test_wildfire_alerts_located_in_states():
    alerts = [_wildfire(1), _wildfire(2, lat=29.5, lon=76.5), _wildfire(3, current=False),
              _wildfire(4, lat=25.0, lon=70.0), _wildfire(5, kind="FL")]
    by_state, unmatched = fire_desk.wildfire_alerts_by_state(alerts, DISTRICTS, CFG)
    assert {s: [a["id"] for a in v] for s, v in by_state.items()} == {"Punjab": ["GDACS-WF-1"], "Haryana": ["GDACS-WF-2"]}
    green_only, _ = fire_desk.wildfire_alerts_by_state([_wildfire(6, colour="Green")], DISTRICTS, CFG)
    assert green_only == {}
    assert unmatched == 1


def test_partial_today_is_in_figures_only():
    c = _candidate(_events(2), today_events=_events(100, day=TODAY))
    assert c.level == 1
    assert c.figures["today"] == {"date": "2026-10-21", "partial": True, "fire_events": 100, "hotspots": 100,
                                  "district_count": 1}
    assert c.figures["fire_events"] == 2 and c.figures["day"] == "2026-10-20"


def test_districts_listed_busiest_first():
    events = _events(2, district="Tarn Taran", did="D9") + _events(5) + [_event(9, district="Moga", did="D7", frp=12.5)]
    c = _candidate(events)
    assert c.title == "Fire activity in 3 Punjab districts"
    assert [(d["district"], d["fire_events"]) for d in c.figures["districts"]] == [
        ("Amritsar", 5), ("Tarn Taran", 2), ("Moga", 1)]
    assert c.figures["districts"][2]["frp_max"] == 12.5


def test_state_ranks_share_ties():
    ranks = fire_desk.state_ranks({"Punjab": 53, "Haryana": 20, "Madhya Pradesh": 145, "Bihar": 20, "Kerala": 0})
    assert ranks == {"Madhya Pradesh": (1, False), "Punjab": (2, False), "Haryana": (3, True), "Bihar": (3, True)}


def test_candidates_carry_their_national_rank():
    # No. 25: Punjab had 53 fires but no item; the rank counts every state with fires.
    rows = (_events(60, state="Madhya Pradesh", district="Guna", did="D3") + _events(53)
            + _events(20, state="Haryana", district="Karnal", did="D2"))
    cands = {c.place_name: c for c in fire_desk.build_candidates(
        rows, [], {}, {}, cfg=CFG, day=DAY, today=TODAY, norms=NORMS, places=PLACES, gdacs_checked=True,
        data_to=NOW)}
    mp, pb = cands["Madhya Pradesh"].figures, cands["Punjab"].figures
    assert (mp["state_rank"], mp["rank_shared"], mp["states_with_fires"]) == (1, False, 3)
    assert (pb["state_rank"], cands["Haryana"].figures["state_rank"]) == (2, 3)


# --- the stage: lifecycle against a fake Supabase ---------------------------------------------------

def _firms_rows(day, times):
    """FIRMS event rows acquired on day at these UTC times ("HH:MM")."""
    return [{"id": f"FIRMS-{day}-{t}", "started_at": f"{day}T{t}:00+00:00", "raw": {"acq_date": day.isoformat()}}
            for t in times]


# A complete day: the day pass and two orbits of the night pass.
COMPLETE = ("08:05", "18:45", "20:41")


def _results(day=DAY, firms_status="ok", alerts=(), gdacs_status="ok", day_data=True, times=COMPLETE,
             wildfires_ok=None):
    # wildfires_ok None: no such key, as when GDACS's fetch failed outright (extras empty)
    acq = day if day_data else day + timedelta(days=1)
    firms_rows = _firms_rows(acq, times)
    extras = {"alerts": list(alerts)}
    if wildfires_ok is not None:
        extras["wildfires_ok"] = wildfires_ok
    return {"FIRMS": FetchResult("FIRMS", firms_rows, True, firms_status, None, 0.1),
            "GDACS": FetchResult("GDACS", [], True, gdacs_status, None, 0.1, extras)}


def _run(db, rows, *, now=NOW, run_id=5, write=True, cfg=CFG, **results_kw):
    day = fire_desk.complete_day(now)
    return fire_desk.run_fire_desk(db, run_id, _results(day=day, **results_kw), now, rows=rows, write=write,
                                   cfg=cfg, norms=NORMS, districts=DISTRICTS, places=PLACES)


def _item(db, item_id="fire:punjab"):
    (row,) = [r for r in db.rows("desk_items") if r["id"] == item_id]
    return row


def _snap(db, run_id, item_id="fire:punjab"):
    (row,) = [r for r in db.rows("desk_item_snapshots") if (r["run_id"], r["item_id"]) == (run_id, item_id)]
    return row


def _day(n):
    """Run time n days after NOW (same hour), and that run's complete day."""
    now = NOW + timedelta(days=n)
    return now, fire_desk.complete_day(now)


def test_opens_at_level_2_and_level_1_states_stay_off_the_desk():
    db = FakeSupabase()
    rows = _events(15) + _events(3, state="Haryana", district="Karnal", did="D2")   # Haryana: under the minimum
    summary = _run(db, rows, run_id=5)
    assert [r["id"] for r in db.rows("desk_items")] == ["fire:punjab"]
    item = _item(db)
    assert (item["status"], item["severity_level"], item["source"], item["place_name"]) == ("open", 2, "FIRMS", "Punjab")
    assert item["observed_at"] == "2026-10-20T20:41:00+00:00"
    assert _snap(db, 5)["change"] == "opened"
    assert summary["open"] == ["Punjab L2"] and summary["day"] == "2026-10-20" and summary["assessed"] == 2
    assert summary["top_ratios"] == ["Punjab 15/10.0 = 1.50x"]


def test_later_runs_on_the_same_day_are_not_new_data():
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)
    _run(db, _events(15) + _events(40, day=TODAY), run_id=6, now=NOW + timedelta(hours=6))
    snap = _snap(db, 6)
    assert snap["change"] is None and snap["new_data"] is False
    assert snap["figures"]["today"]["fire_events"] == 40 and snap["severity_level"] == 2


def test_closes_after_five_complete_days_below_level_2():
    # close_after_hours 120 (17 Nov 2026; was 48): five days in a row below Level 2.
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)                                        # 20 Oct: 1.5x, opens

    now, day = _day(1)
    _run(db, _events(5, day=day), now=now, run_id=6)                       # 21 Oct: under the minimum
    item = _item(db)
    assert (item["status"], item["severity_level"]) == ("open", 1)
    assert item["figures"]["quiet_since"] == "2026-10-21" and _snap(db, 6)["change"] == "deescalated"

    for n in (2, 3, 4):                                                    # 22-24 Oct: quiet days 2-4, still open
        now, day = _day(n)
        _run(db, [], now=now, run_id=5 + n)
        assert _item(db)["status"] == "open" and _snap(db, 5 + n)["change"] is None

    now, day = _day(5)
    _run(db, [], now=now, run_id=11)                                       # 25 Oct: the fifth quiet day
    item = _item(db)
    assert item["status"] == "closed" and _snap(db, 11)["change"] == "closed"
    assert item["severity_reason"] == "No fire events on 25 Oct" and item["title"] == "No fire activity in Punjab"


def test_back_above_level_2_resets_the_quiet_clock():
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)
    now, day = _day(1)
    _run(db, _events(5, day=day), now=now, run_id=6)
    now, day = _day(2)
    _run(db, _events(16, day=day), now=now, run_id=7)
    assert _item(db)["figures"]["quiet_since"] is None and _snap(db, 7)["change"] == "escalated"
    assert _item(db)["figures"]["quiet_days"] is None
    now, day = _day(3)
    _run(db, _events(4, day=day), now=now, run_id=8)
    item = _item(db)
    assert item["status"] == "open" and item["figures"]["quiet_since"] == "2026-10-23"


def _quiet_run(db, n, *, hours=0, **results_kw):
    """A run n days after NOW with no fire events on its complete day."""
    now, _ = _day(n)
    return _run(db, [], now=now + timedelta(hours=hours), run_id=100 * n + hours, **results_kw)


@pytest.mark.parametrize("unassessed", [
    {"firms_status": "empty"},          # FIRMS answered with no hotspots at all (edition 186)
    {"firms_status": "error"},          # the fetch failed
    {"day_data": False},                # nothing for that day
    {"times": ("08:05",)},              # no night pass: incomplete
])
def test_a_day_no_run_assessed_does_not_count_towards_closing(unassessed):
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)                  # 20 Oct: opens
    _quiet_run(db, 1)                                # 21 Oct: quiet day 1
    _quiet_run(db, 2)                                # 22 Oct: 2
    _quiet_run(db, 3, **unassessed)                  # 23 Oct: never assessed
    assert _item(db)["last_known"] is True
    _quiet_run(db, 4)                                # 24 Oct: 3
    _quiet_run(db, 5)                                # 25 Oct: 4 assessed, though 120 h after 21 Oct began
    item = _item(db)
    assert item["status"] == "open"
    assert item["figures"]["quiet_since"] == "2026-10-21"
    assert item["figures"]["quiet_days"] == ["2026-10-21", "2026-10-22", "2026-10-24", "2026-10-25"]
    _quiet_run(db, 6)                                # 26 Oct: the fifth assessed quiet day
    assert _item(db)["status"] == "closed"


def test_a_day_assessed_by_several_runs_counts_once():
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)
    for n in (1, 2, 3, 4):
        for hours in (0, 6, 12):                     # 09:00, 15:00 and 21:00 UTC
            _quiet_run(db, n, hours=hours)
    item = _item(db)
    assert item["status"] == "open"
    assert item["figures"]["quiet_days"] == ["2026-10-21", "2026-10-22", "2026-10-23", "2026-10-24"]


def test_an_item_stored_before_quiet_days_closes_when_it_did():
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)
    for n in (1, 2, 3):
        _quiet_run(db, n)
    del _item(db)["figures"]["quiet_days"]           # as stored by editions up to 22 Dec 2026
    _quiet_run(db, 4)
    assert _item(db)["status"] == "open"
    assert _item(db)["figures"]["quiet_days"] == ["2026-10-21", "2026-10-22", "2026-10-23", "2026-10-24"]
    _quiet_run(db, 5)
    assert _item(db)["status"] == "closed"


def test_an_assessed_day_reports_its_night_pass_count():
    summary = _run(FakeSupabase(), _events(15), times=("08:05", "13:59", "14:00", "18:45", "20:41"))
    assert summary["night_pass"] == {"day": "2026-10-20", "from_hour_utc": 14, "hotspots": 3,
                                     "same_track_day": "2026-10-04", "same_track_hotspots": None}
    assert _run(FakeSupabase(), _events(15), times=("08:05",))["night_pass"] is None


def test_closed_item_reopens():
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)
    for n in range(1, 6):
        now, day = _day(n)
        _run(db, [], now=now, run_id=5 + n)
    assert _item(db)["status"] == "closed"
    now, day = _day(6)
    _run(db, _events(20, day=day), now=now, run_id=11)
    assert _item(db)["status"] == "open" and _snap(db, 11)["change"] == "reopened"


@pytest.mark.parametrize("kw, note", [
    ({"firms_status": "timeout"}, "FIRMS fetch failed this run"),
    ({"firms_status": "empty"}, "FIRMS returned no hotspots this run"),
    ({"day_data": False}, "no FIRMS data for 21 Oct in this run"),
])
def test_no_new_level_when_firms_data_is_missing(kw, note):
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)
    now, _ = _day(1)
    summary = _run(db, [], now=now, run_id=6, **kw)
    item = _item(db)
    assert item["status"] == "open" and item["last_known"] is True and item["severity_level"] == 2
    assert item["severity_reason"].endswith(f" · last known: {note}")
    assert summary["source_good"] is False and summary["note"] == note and summary["open"] == ["Punjab L2 last-known"]


def test_gdacs_alert_opens_an_item_and_survives_a_gdacs_outage():
    db = FakeSupabase()
    _run(db, _events(3), run_id=5, alerts=[_wildfire(1)])
    item = _item(db)
    assert item["severity_level"] == 3 and item["figures"]["gdacs_wildfire"][0]["id"] == "GDACS-WF-1"

    _run(db, _events(3), run_id=6, now=NOW + timedelta(hours=6), gdacs_status="error")
    item = _item(db)
    assert item["severity_level"] == 3 and item["figures"]["gdacs_checked"] is False
    assert _snap(db, 6)["change"] is None

    _run(db, _events(3), run_id=7, now=NOW + timedelta(hours=12))          # GDACS back, alert gone
    item = _item(db)
    assert item["severity_level"] == 1 and item["status"] == "open" and item["figures"]["gdacs_wildfire"] == []


# --- complete days: the night pass ([fire.complete_day]) -------------------------------------

D27 = date(2026, 10, 27)
# The rule before 29 Oct 2026: any data for yesterday made it complete.
LEGACY = copy.deepcopy(CFG)
LEGACY["fire"]["complete_day"] = {"night_pass_from_hour_utc": 0, "min_night_span_minutes": 0}


@pytest.mark.parametrize("times, next_day, why", [
    # Edition 26: 27 Oct's data ended with the day pass.
    (("05:44", "09:07"), (), "27 Oct incomplete in FIRMS (data to 09:07 UTC, no night pass yet)"),
    # Only the night pass's first orbit, which can be a single hotspot.
    (("06:01", "18:28"), (), "27 Oct incomplete in FIRMS (night pass partly in, data to 18:28 UTC)"),
    (("06:01", "18:28", "20:08"), (), None),                     # two orbits, 100 min apart
    # 28 Oct: FIRMS sent 27 Oct's last orbit and 28 Oct's day pass, not 27 Oct's main orbit.
    (("05:44", "09:07", "21:27", "21:33"), ("07:01",),
     "27 Oct incomplete in FIRMS (night pass partly in, data to 21:33 UTC)"),
    # 12 Oct: the night pass never came, though the next day did.
    (("05:44", "09:07"), ("05:50",), "27 Oct incomplete in FIRMS (data to 09:07 UTC, no night pass yet)"),
])
def test_a_day_is_complete_once_firms_holds_its_night_pass(times, next_day, why):
    rows = _firms_rows(D27, times) + _firms_rows(D27 + timedelta(days=1), next_day)
    assert fire_desk.night_pass_missing(rows, D27, CFG) == why


def test_repo_config_has_the_night_pass_rule():
    assert load()["fire"]["complete_day"] == {"night_pass_from_hour_utc": 14, "min_night_span_minutes": 60}


def test_incomplete_day_keeps_the_last_complete_levels_as_last_known():
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)                                        # 20 Oct, complete: opens at L2
    now, day = _day(1)
    s = _run(db, _events(2, day=day), now=now, run_id=6, times=("05:44", "09:07"))   # 21 Oct: day pass only
    item = _item(db)
    assert (item["status"], item["severity_level"], item["last_known"]) == ("open", 2, True)
    assert item["figures"]["day"] == "2026-10-20" and item["figures"]["quiet_since"] is None
    assert item["severity_reason"] == ("15 fire events on 20 Oct, 1.50× the seasonal norm (10/day) · last known: "
                                       "21 Oct incomplete in FIRMS (data to 09:07 UTC, no night pass yet)")
    assert _snap(db, 6)["change"] is None
    assert (s["source_good"], s["day"], s["watch"], s["restored"]) == (False, None, [], [])

    _run(db, _events(2, day=day), now=now + timedelta(hours=6), run_id=7)  # night pass in: 21 Oct counts
    item = _item(db)
    assert (item["severity_level"], item["last_known"], item["figures"]["day"]) == (1, False, "2026-10-21")
    assert item["figures"]["quiet_since"] == "2026-10-21" and _snap(db, 7)["change"] == "deescalated"


def test_items_levelled_on_an_incomplete_day_go_back_to_the_last_complete_day():
    """Editions 26-27 levelled 27 Oct on its day pass. Restoring the last
    complete day's level and quiet clock keeps that day from counting
    toward closing the item."""
    db = FakeSupabase()
    _run(db, _events(15), run_id=5)                                        # 20 Oct, complete: L2
    now, day = _day(1)
    _run(db, _events(2, day=day), now=now, run_id=6, cfg=LEGACY, times=("05:44", "09:07"))   # as edition 26 did
    assert (_item(db)["severity_level"], _item(db)["figures"]["quiet_since"]) == (1, "2026-10-21")

    s = _run(db, _events(2, day=day), now=now + timedelta(hours=6), run_id=7, times=("05:44", "09:07"))
    item = _item(db)
    assert s["restored"] == ["fire:punjab"]
    assert (item["severity_level"], item["last_known"], item["title"]) == (2, True, "Fire activity in 1 Punjab district")
    assert item["figures"]["day"] == "2026-10-20" and item["figures"]["quiet_since"] is None
    assert item["observed_at"] == item["source_updated_at"] == "2026-10-20T20:41:00+00:00"
    assert item["severity_reason"].startswith("15 fire events on 20 Oct, 1.50× the seasonal norm (10/day) · last known: ")
    assert (_snap(db, 7)["severity_level"], _snap(db, 7)["change"]) == (2, None)

    now, day = _day(2)
    _run(db, _events(2, day=day), now=now, run_id=8)                       # 22 Oct, complete and quiet
    item = _item(db)
    assert (item["status"], item["severity_level"], item["figures"]["quiet_since"]) == ("open", 1, "2026-10-22")
    assert _snap(db, 8)["change"] == "deescalated"
    for n in (3, 4, 5):                                                    # 23-25 Oct: quiet days 2-4, still open
        now, day = _day(n)
        _run(db, [], now=now, run_id=6 + n)
        assert _item(db)["status"] == "open"
    now, day = _day(6)
    _run(db, [], now=now, run_id=12)                                       # 26 Oct: the fifth complete quiet day
    assert _item(db)["status"] == "closed"


def test_no_complete_snapshot_to_restore_leaves_the_item():
    db = FakeSupabase()
    _run(db, _events(15), run_id=5, cfg=LEGACY, times=("05:44", "09:07"))  # opened on an incomplete day
    now, _ = _day(1)
    s = _run(db, [], now=now, run_id=6, times=("05:44", "09:07"))
    assert s["restored"] == [] and (_item(db)["severity_level"], _item(db)["last_known"]) == (2, True)


def test_watch_drops_trend_points_from_incomplete_days():
    import watch
    (subject,) = [w for w in fire_desk.watch_subjects([_candidate(_events(12))], [], NORMS, cfg=CFG, day=DAY,
                                                      data_to=datetime(2026, 10, 20, 20, 41, tzinfo=timezone.utc))
                  if w.title == "Punjab"]
    trend = [{"at": "2026-10-18T21:53:00+00:00", "value": 6, "threshold": 13, "next_level": 2},
             {"at": "2026-10-19T09:07:00+00:00", "value": 1, "threshold": 13, "next_level": 2}]   # day pass only
    stored = {"id": "fire:punjab", "trend": trend, "source_updated_at": "2026-10-19T09:07:00+00:00"}
    row = watch.update_row(subject, stored, CFG, NOW, 5)
    assert [p["at"] for p in row["trend"]] == ["2026-10-18T21:53:00+00:00", "2026-10-20T20:41:00+00:00"]


def test_failed_wildfire_query_keeps_the_last_known_alerts():
    # GDACS answered (floods and cyclones are fine) but its wildfire query failed:
    # the fire item keeps its alert rather than losing it.
    db = FakeSupabase()
    _run(db, _events(3), run_id=5, alerts=[_wildfire(1)])
    _run(db, _events(3), run_id=6, now=NOW + timedelta(hours=6), wildfires_ok=False)
    item = _item(db)
    assert item["severity_level"] == 3 and item["figures"]["gdacs_checked"] is False
    assert item["figures"]["gdacs_wildfire"][0]["id"] == "GDACS-WF-1"


@pytest.mark.parametrize("gdacs_status", ["error", "timeout"])
def test_a_stale_wildfire_query_holds_a_level_3_lift_for_as_long_as_it_stays_stale(gdacs_status):
    # Since 21 Dec 2026 a failed wildfire query makes GDACS stale (status error or timeout) without failing the
    # edition. Four editions on, a day, the Orange alert's lift is still there; only an answer without it ends it.
    db = FakeSupabase()
    _run(db, _events(3), run_id=5, alerts=[_wildfire(1)])
    for n in range(1, 5):
        _run(db, _events(3), run_id=5 + n, now=NOW + timedelta(hours=6 * n), gdacs_status=gdacs_status,
             wildfires_ok=False)
        item = _item(db)
        assert (item["status"], item["severity_level"], item["figures"]["gdacs_checked"]) == ("open", 3, False)
        assert item["figures"]["gdacs_wildfire"][0]["id"] == "GDACS-WF-1"
    _run(db, _events(3), run_id=10, now=NOW + timedelta(hours=30), wildfires_ok=True)
    item = _item(db)
    assert item["severity_level"] == 1 and item["figures"]["gdacs_wildfire"] == []


@pytest.mark.parametrize("gdacs_status", ["error", "timeout"])
def test_wildfire_alerts_count_when_only_the_floods_cyclones_query_failed(gdacs_status):
    # Since 29 Nov 2026 the wildfire query runs even when floods/cyclones fails
    # (gdacs.fetch_detailed): its alerts are used, so a new alert lifts the state and a
    # cleared one is dropped, while GDACS itself failed (or timed out) for the run.
    db = FakeSupabase()
    _run(db, _events(3), run_id=5, alerts=[_wildfire(1)])
    _run(db, _events(3), run_id=6, now=NOW + timedelta(hours=6), gdacs_status=gdacs_status,
         wildfires_ok=True, alerts=[_wildfire(2)])
    item = _item(db)
    assert item["severity_level"] == 3 and item["figures"]["gdacs_checked"] is True
    assert [a["id"] for a in item["figures"]["gdacs_wildfire"]] == ["GDACS-WF-2"]

    _run(db, _events(3), run_id=7, now=NOW + timedelta(hours=12), gdacs_status=gdacs_status, wildfires_ok=True)
    item = _item(db)
    assert item["severity_level"] == 1 and item["figures"]["gdacs_wildfire"] == []


def test_dry_run_writes_nothing_and_tolerates_a_missing_table():
    db = FakeSupabase(missing={"desk_items"})
    summary = _run(db, _events(15), write=False)
    assert summary["open"] == ["Punjab L2"]
    assert [c for c in db.calls if c[1] != "select"] == []


def test_rows_rebuilt_from_firms_when_the_fire_stage_failed():
    # 15 separate fires (2 km apart) in the test Amritsar square on 20 Oct,
    # across the day pass and two orbits of the night pass.
    hotspots = [_hotspot_row(31.1 + i * 0.02, 74.5, acq_date="2026-10-20", acq_time=("0812", "1845", "2041")[i % 3])
                for i in range(15)]
    results = {"FIRMS": FetchResult("FIRMS", hotspots, True, "ok", None, 0.1),
               "GDACS": FetchResult("GDACS", [], True, "ok", None, 0.1, {"alerts": []})}
    db = FakeSupabase()
    fire_desk.run_fire_desk(db, 5, results, NOW, rows=None, cfg=CFG, norms=NORMS, districts=DISTRICTS, places=PLACES)
    assert _item(db)["figures"]["fire_events"] == 15
    assert not [c for c in db.calls if c[0] == "fire_events" and c[1] != "select"]   # rebuilt, not rewritten


def test_real_baseline_has_a_norm_for_every_state_and_week():
    norms = baseline.load()
    states = {p["state"] for p in fire.Districts.india().props}
    assert all((s, w) in norms for s in states for w in range(1, 53))


def test_repo_thresholds_min_40_and_2x_6x_with_the_caps_lifted():
    repo = load()
    norm = {"mean_daily_events": 10.0, "max_daily_events": 40, "years": "2023-2025"}
    level = lambda n, mean=10.0: _candidate(_events(n), cfg=repo, norm={**norm, "mean_daily_events": mean})
    assert level(39).level == 1                                      # 3.9x, but under 40 events
    assert level(60, mean=40.0).level == 1                           # 1.5x
    assert level(40).level == 2 and level(59).level == 2             # 4x, 5.9x
    assert level(60).level == 3 and level(60).figures["capped"] is False   # 6x: Level 3, ratio_level_cap is 3
    assert (repo["fire"]["ratio_level_cap"], repo["fire"]["near_people_cap"]) == (3, 4)


def test_level_4_needs_two_hotspots_in_the_repo_config():
    """15 Nov 2026: 5 of the 22 Level 4 state-days in 2020-2025 were a single hotspot (power plants, a coal belt)."""
    repo = load()
    single = _event(99, lat=31.60, lon=74.85, frp=150.0, hotspots=1)
    double = _event(98, lat=31.60, lon=74.85, frp=150.0, hotspots=2)
    assert _candidate([single], cfg=repo).figures["firms_level"] == 1
    c = _candidate([double], cfg=repo)
    assert c.figures["firms_level"] == 4 and c.level == 4          # near_people_cap is 4: nothing holds it back
    assert _candidate([single], cfg=_cfg(level_4_min_hotspots=1)).figures["firms_level"] == 4


# --- watching (step 7) ------------------------------------------------------------------------

def test_watch_subjects_cover_every_state_with_a_norm():
    norm = lambda mean: {"mean_daily_events": mean, "max_daily_events": 90, "years": "2024-2025"}
    norms = {("Punjab", 42): norm(20.0), ("Haryana", 42): norm(8.0), ("Kerala", 42): norm(1.0),
             ("India", 42): norm(29.0), ("Punjab", 43): norm(50.0)}
    punjab = _candidate(_events(22), norm=norms[("Punjab", 42)])                   # 1.1x: Level 1
    haryana = _candidate(_events(12, state="Haryana", district="Karnal", did="D2"), state="Haryana",
                         norm=norms[("Haryana", 42)])                              # 1.5x: Level 2
    items = [{"id": "fire:haryana", "status": "open"}]
    subjects = {s.title: s for s in fire_desk.watch_subjects([punjab, haryana], items, norms, cfg=CFG, day=DAY,
                                                            data_to=NOW)}
    assert sorted(subjects) == ["Haryana", "Kerala", "Punjab"]                     # not the national row
    p = subjects["Punjab"]
    assert (p.id, p.level, p.next_level, p.value, p.threshold, p.item_id) == ("fire:punjab", 1, 2, 22, 25, None)
    assert p.metric == "fire events on 20 Oct; Level 2 needs 1.25× the norm (20/day) and at least 10"
    h = subjects["Haryana"]
    assert (h.level, h.next_level, h.threshold, h.item_id) == (2, None, None, "fire:haryana")  # cap 2: no FIRMS route up
    k = subjects["Kerala"]
    assert (k.value, k.threshold) == (0, 10)                                       # the minimum count binds
    uncapped = {s.title: s for s in fire_desk.watch_subjects([haryana], [], norms, cfg=_cfg(ratio_level_cap=4, near_people_cap=4),
                                                            day=DAY, data_to=NOW)}
    assert (uncapped["Haryana"].next_level, uncapped["Haryana"].threshold) == (3, 16)   # 2x the norm of 8


def test_run_fire_desk_hands_over_items_and_watch_subjects():
    db = FakeSupabase()
    s = _run(db, _events(15), run_id=5)
    assert [i["id"] for i in s["items"]] == ["fire:punjab"]
    assert {w.title for w in s["watch"]} == {"Punjab", "Haryana"}
    now, _ = _day(1)
    assert _run(db, [], now=now, run_id=6, firms_status="timeout")["watch"] == []

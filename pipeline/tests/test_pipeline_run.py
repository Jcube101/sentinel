"""pipeline.run() end to end against a fake Supabase and fake fetchers.

The point: the run record and freshness stage must never stop the existing
events / aqi_readings writes, and its failures must still fail the run.
"""
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

import pipeline
from tests.fakes import FakeSupabase

NOW_ISO = datetime.now(timezone.utc).isoformat()
# EONET's row stays in the live sources table (not read since 17 Nov 2026).
SOURCES = [{"id": sid, "name": sid, "newest_observation_at": None}
           for sid in ("FIRMS", "EONET", "GDACS", "USGS", "OPENAQ")]


def _fetcher(rows=None, exc=None):
    def fetch():
        if exc:
            raise exc
        return rows
    return SimpleNamespace(fetch=fetch)


def _default_fetchers():
    return {
        "FIRMS": _fetcher([{"id": "FIRMS-1", "started_at": NOW_ISO}]),
        "GDACS": _fetcher([{"id": "GDACS-FL-1", "started_at": NOW_ISO, "raw": {}}]),
        "USGS": _fetcher([{"id": "USGS-1", "started_at": NOW_ISO}]),
        "OpenAQ": _fetcher([{"location_id": "1", "parameter": "pm25", "recorded_at": NOW_ISO}]),
    }


@pytest.fixture
def harness(monkeypatch):
    state = SimpleNamespace(db=FakeSupabase({"sources": SOURCES}), fetchers=_default_fetchers())

    monkeypatch.setattr(pipeline, "create_client", lambda *a: state.db)
    monkeypatch.setattr(pipeline.archive, "run", lambda: 0)
    monkeypatch.setattr(pipeline, "_cleanup", lambda supabase: None)
    monkeypatch.setattr(pipeline, "_check_staleness", lambda supabase, results: None)
    monkeypatch.setattr(pipeline, "GDACS_LATE_RETRY_MIN_GAP_S", 0, raising=False)   # the tests do not wait for the late retry

    def run(dry_run=False):
        monkeypatch.setattr(pipeline, "FETCHERS", tuple(state.fetchers.items()))
        return pipeline.run(dry_run=dry_run)

    state.run = run
    return state


def _ops(db, table, op):
    return [payload for t, o, payload in db.calls if (t, o) == (table, op)]


def _run_line(caplog):
    """The run's closing line. An ok edition's alert logs after it (the webhook is unset in tests)."""
    return next(m for m in reversed(caplog.messages) if m.startswith("run: "))


def test_happy_path_writes_data_run_record_and_freshness(harness):
    assert harness.run() == 0
    db = harness.db
    (events,) = _ops(db, "events", "upsert")
    assert {e["id"] for e in events} == {"GDACS-FL-1", "USGS-1"}   # FIRMS hotspots go to fire_events only
    assert len(_ops(db, "aqi_readings", "upsert")) == 1

    (run,) = db.rows("pipeline_runs")
    assert run["id"] == 1 and run["status"] == "ok"
    assert run["events_upserted"] == 2 and run["aqi_upserted"] == 1
    assert set(run["sources"]) == {"FIRMS", "GDACS", "USGS", "OPENAQ", "DATAGOV"}  # DATAGOV: the air feed
    assert run["sources"]["FIRMS"]["new_data"] is True

    by_id = {r["id"]: r for r in db.rows("sources")}
    assert "last_run_id" not in by_id.pop("EONET")   # retired: its row keeps its last fetch
    assert all(r["last_run_id"] == 1 and r["last_status"] == "ok" for r in by_id.values())
    assert by_id["OPENAQ"]["last_success_at"] is not None


def test_eonet_is_no_longer_read():
    assert "EONET" not in dict(pipeline.FETCHERS)
    assert "EONET" not in pipeline.EVENT_SOURCES and "EONET" not in pipeline.SPARSE_SOURCES


def test_cleanup_keeps_eonet_rows_for_good():
    now = datetime.now(timezone.utc)
    ago = lambda days: (now - timedelta(days=days)).isoformat()
    db = FakeSupabase({"events": [
        {"id": "EONET-old", "source": "EONET", "started_at": ago(400)},
        {"id": "USGS-old", "source": "USGS", "started_at": ago(400)},
        {"id": "USGS-new", "source": "USGS", "started_at": ago(10)},
        {"id": "GDACS-old", "source": "GDACS", "started_at": ago(70)},
    ], "aqi_readings": []})
    pipeline._cleanup(db)
    assert {r["id"] for r in db.rows("events")} == {"EONET-old", "USGS-new"}


def test_second_run_with_same_data_is_not_new_data(harness):
    harness.run()
    harness.run()
    second = harness.db.rows("pipeline_runs")[1]
    assert second["id"] == 2
    assert not any(s["new_data"] for s in second["sources"].values())


def test_each_edition_stores_the_thresholds_its_stages_ran_with(harness, monkeypatch):
    import watch

    seen, real = [], watch.run_quiet

    def spy(*args, cfg=None, **kwargs):
        seen.append(cfg)
        return real(*args, cfg=cfg, **kwargs)

    monkeypatch.setattr(watch, "run_quiet", spy)
    assert harness.run() == 0
    (run,) = harness.db.rows("pipeline_runs")
    assert run["severity_config"] == pipeline.severity_config.load()
    assert seen == [run["severity_config"]]          # what the stages were handed


def test_failing_to_store_the_thresholds_fails_the_run_but_not_the_edition(harness, monkeypatch):
    def rejected(*a, **k):
        raise RuntimeError("Could not find the 'severity_config' column of 'pipeline_runs'")   # 008 not applied

    monkeypatch.setattr(pipeline.runs, "store_severity_config", rejected)
    assert harness.run() == 1
    (run,) = harness.db.rows("pipeline_runs")
    assert run["status"] == "failed" and "severity_config" not in run
    assert harness.db.rows("category_status")                # the severity stages still ran


def test_unloadable_thresholds_still_open_the_run_record_and_fail_the_run(harness, monkeypatch):
    def broken(*a, **k):
        raise pipeline.severity_config.ConfigError("severity.toml: missing fire.level_2_min_ratio")

    monkeypatch.setattr(pipeline.severity_config, "load", broken)
    assert harness.run() == 1
    (run,) = harness.db.rows("pipeline_runs")
    assert run["status"] == "failed" and "severity_config" not in run
    assert len(_ops(harness.db, "events", "upsert")) == 1      # the raw writes still happen


def test_dry_run_stores_no_thresholds(harness):
    harness.run(dry_run=True)
    assert harness.db.rows("pipeline_runs") == []


def test_missing_tables_still_write_events_and_aqi_but_fail_the_run(harness):
    # Migration 001 not applied: pipeline_runs missing, sources lacks the columns.
    harness.db.missing = {"pipeline_runs", "sources"}
    assert harness.run() == 1
    assert len(_ops(harness.db, "events", "upsert")) == 1
    assert len(_ops(harness.db, "aqi_readings", "upsert")) == 1


def _firms_timeout():
    return _fetcher(exc=requests.exceptions.ReadTimeout("read timed out"))


def test_one_firms_timeout_does_not_fail_the_run(harness):
    harness.fetchers["FIRMS"] = _firms_timeout()
    assert harness.run() == 0
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok" and run["sources"]["FIRMS"]["status"] == "timeout"
    firms = next(r for r in harness.db.rows("sources") if r["id"] == "FIRMS")
    assert firms["last_status"] == "timeout" and "last_success_at" not in firms


def test_second_firms_timeout_in_a_row_fails_the_run(harness):
    harness.fetchers["FIRMS"] = _firms_timeout()
    assert [harness.run(), harness.run()] == [0, 1]
    assert [r["status"] for r in harness.db.rows("pipeline_runs")] == ["ok", "failed"]


def test_a_good_firms_fetch_in_between_starts_the_count_again(harness):
    good, codes = harness.fetchers["FIRMS"], []
    for fetcher in (_firms_timeout(), good, _firms_timeout()):
        harness.fetchers["FIRMS"] = fetcher
        codes.append(harness.run())
    assert codes == [0, 0, 0]


def test_firms_errors_other_than_timeouts_still_fail_at_once(harness):
    harness.fetchers["FIRMS"] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 1


def test_firms_timeout_fails_the_run_when_the_previous_status_cannot_be_read():
    class Unreachable:
        def table(self, name):
            raise RuntimeError("supabase unreachable")

    result = pipeline.runs.FetchResult("FIRMS", [], False, "timeout", "read timed out", 113.4)
    pipeline._tolerate_first_timeouts(Unreachable(), {"FIRMS": result})
    assert result.ok is False


def test_fetcher_error_marks_run_failed_and_redacts(harness, monkeypatch):
    monkeypatch.setattr(pipeline.runs.config, "FIRMS_MAP_KEY", "firms-secret-key")
    harness.fetchers["FIRMS"] = _fetcher(exc=RuntimeError("400 for url: /csv/firms-secret-key/VIIRS"))
    assert harness.run() == 1
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "failed"
    assert run["sources"]["FIRMS"]["status"] == "error"
    assert "firms-secret-key" not in run["sources"]["FIRMS"]["error"]
    firms = next(r for r in harness.db.rows("sources") if r["id"] == "FIRMS")
    assert "firms-secret-key" not in firms["last_error"]


def test_events_write_failure_is_recorded_per_source(harness, caplog):
    harness.db.missing = {"events"}
    assert harness.run() == 0                          # it alerts (the run sends it), and the edition is ok
    by_id = {r["id"]: r for r in harness.db.rows("sources")}
    assert by_id["USGS"]["last_status"] == "error"
    assert by_id["FIRMS"]["last_status"] == "ok"   # not stored in events
    assert by_id["OPENAQ"]["last_status"] == "ok"  # aqi_readings write still worked
    # The site doesn't read events: the edition is complete, so it isn't marked failed.
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"
    assert _run_line(caplog) == "run: edition 1 ok (the desk is complete); alerting for: events upsert"


def test_aqi_readings_write_failure_alerts_but_the_edition_is_ok(harness):
    harness.db.missing = {"aqi_readings"}
    assert harness.run() == 0
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"


def test_local_archive_failure_alerts_but_the_edition_is_ok(harness, monkeypatch):
    monkeypatch.setattr(pipeline.archive, "run", lambda: 1)
    assert harness.run() == 0
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"


@pytest.mark.parametrize("source", ["USGS", "FIRMS"])
def test_a_desk_source_error_fails_the_edition(harness, caplog, source):
    harness.fetchers[source] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"
    assert _run_line(caplog) == f"run: edition 1 failed (desk sources failed: {source})"


# --- GDACS: a failed query makes it stale for the run, never fails the edition (since 21 Dec 2026) ---------
# Its floods and cyclones query answering HTTP 400 (GDACS's own database pool timing out), as in
# editions 114, 119, 176 and 182-184.
def _gdacs_error():
    return _fetcher(exc=requests.exceptions.HTTPError("400 Client Error: Bad Request"))


def _gdacs_timeout():
    return _fetcher(exc=requests.exceptions.ReadTimeout("read timed out"))


def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _gdacs_row(harness):
    return next(r for r in harness.db.rows("sources") if r["id"] == "GDACS")


def _gdacs_state(harness, *, status="ok", answered_h_ago=6, tried_h_ago=6):
    """The GDACS sources row as the previous run left it."""
    _gdacs_row(harness).update(last_status=status, last_success_at=_ago(answered_h_ago),
                               last_attempt_at=_ago(tried_h_ago))


def _hours_pass(harness, hours):
    """The next run is `hours` later: the row's times, written by earlier runs, are that much older."""
    row = _gdacs_row(harness)
    for column in ("last_success_at", "last_attempt_at"):
        row[column] = (datetime.fromisoformat(row[column]) - timedelta(hours=hours)).isoformat()


def _tc_alert(**changes):
    alert = {"id": "GDACS-TC-9", "eventtype": "TC", "eventid": 9, "name": "Tropical Cyclone NINE",
             "alertlevel": "Red", "alertscore": 3.0, "episodeid": 4, "episodealertlevel": "Red",
             "episodealertscore": 3.0, "severity": 180.0, "severity_text": "Very severe", "severity_unit": "km/h",
             "iscurrent": True, "fromdate": NOW_ISO, "todate": NOW_ISO, "datemodified": NOW_ISO,
             "latitude": 18.0, "longitude": 88.0, "countries": ["IND"], "country_names": ["India"], "url": "u"}
    return {**alert, **changes}


def _open_cyclone(harness, **changes):
    """A cyclone item that opened some editions ago (the desk wrote it in an earlier run)."""
    row = {"id": "cyclone:GDACS-TC-9", "category": "cyclone", "source": "GDACS", "source_ref": "GDACS-TC-9",
           "title": "Tropical Cyclone NINE", "place_name": "India", "latitude": 18.0, "longitude": 88.0,
           "severity_level": 4, "severity_reason": "GDACS Red alert, 180 km/h peak winds", "peak_level": 4,
           "status": "open", "opened_at": _ago(60), "escalated_at": None, "closed_at": None, "last_known": False,
           "observed_at": _ago(60), "source_updated_at": _ago(50), "figures": {"episode_id": 4},
           "first_run_id": 0, "last_run_id": 0, "updated_at": _ago(50)}
    harness.db.rows("desk_items").append({**row, **changes})


def _cyclone(harness):
    (item,) = harness.db.rows("desk_items")
    return item


@pytest.mark.parametrize("exc, outcome", [(requests.exceptions.HTTPError("400 Client Error: Bad Request"), "error"),
                                          (requests.exceptions.ReadTimeout("read timed out"), "timeout")])
def test_a_failed_gdacs_fetch_leaves_the_edition_ok_and_gdacs_stale(harness, caplog, exc, outcome):
    _gdacs_state(harness, answered_h_ago=6, tried_h_ago=6)
    answered = _gdacs_row(harness)["last_success_at"]
    harness.fetchers["GDACS"] = _fetcher(exc=exc)
    assert harness.run() == 0                                  # no alert, and the edition is ok
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok"
    assert run["sources"]["GDACS"]["status"] == outcome and run["sources"]["GDACS"]["error"]   # what the site words "didn't answer"
    gdacs = _gdacs_row(harness)
    assert gdacs["last_status"] == "stale" and gdacs["last_success_at"] == answered   # migration 010's value
    assert _run_line(caplog).startswith("run: edition 1 ok (GDACS stale (fetch failed), its items last-known); no alert: "
                                          "GDACS stale for 6 h (fetch); alerts at 24 h")


def test_a_gdacs_failure_after_a_good_fetch_is_stale_not_failed_in_the_run_record(harness):
    harness.run()
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    assert [r["status"] for r in harness.db.rows("pipeline_runs")] == ["ok", "ok"]


def test_a_stale_gdacs_carries_its_items_last_known_and_closes_nothing_for_four_editions(harness):
    # A cyclone whose last advisory is two days old: the 24 h advisory clock would close it the moment GDACS
    # answers, but GDACS isn't answering, and missing data is not "advisories stopped". Nothing closes
    # until it answers, and then on the rules as written.
    stopped = _alert = _tc_alert(todate=_ago(48))
    _open_cyclone(harness)
    _gdacs_state(harness, answered_h_ago=6, tried_h_ago=6)
    codes = []
    for i in range(4):
        harness.fetchers["GDACS"] = _gdacs_error()
        codes.append(harness.run())
        item = _cyclone(harness)
        assert (item["status"], item["severity_level"], item["last_known"]) == ("open", 4, True)
        _hours_pass(harness, 6)
    assert codes == [0, 0, 0, 0]                  # the 4th (24 h without an answer) alerts, and exits 0 like the rest
    assert [r["status"] for r in harness.db.rows("pipeline_runs")] == ["ok"] * 4
    assert {(s["item_id"], s["last_known"], s["change"]) for s in harness.db.rows("desk_item_snapshots")} == {
        ("cyclone:GDACS-TC-9", True, None)}

    harness.fetchers["GDACS"] = SimpleNamespace(fetch_detailed=lambda: ([], {"alerts": [stopped]}))
    assert harness.run() == 0                     # GDACS answers: the rules apply as written
    assert (_cyclone(harness)["status"], _cyclone(harness)["last_known"]) == ("closed", False)
    assert _gdacs_row(harness)["last_status"] == "ok"


def test_a_stale_gdacs_keeps_a_flood_at_its_level_until_it_answers(harness):
    _open_cyclone(harness, id="flood:GDACS-FL-3", category="flood", source_ref="GDACS-FL-3", severity_level=3,
                  title="Floods in India", peak_level=3)
    _gdacs_state(harness)
    harness.fetchers["GDACS"] = _gdacs_timeout()
    harness.run()
    harness.run()
    flood = _cyclone(harness)
    assert (flood["status"], flood["severity_level"], flood["last_known"]) == ("open", 3, True)
    harness.fetchers["GDACS"] = SimpleNamespace(fetch_detailed=lambda: ([], {"alerts": []}))   # answers, flood gone
    harness.run()
    assert _cyclone(harness)["status"] == "closed"


def test_a_first_gdacs_failure_keeps_flood_and_cyclone_items_last_known(harness):
    harness.fetchers["GDACS"] = SimpleNamespace(fetch_detailed=lambda: ([], {"alerts": [_tc_alert()]}))
    assert harness.run() == 0
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    (item,) = harness.db.rows("desk_items")
    assert (item["id"], item["status"], item["severity_level"], item["last_known"]) == (
        "cyclone:GDACS-TC-9", "open", 4, True)
    second = [s for s in harness.db.rows("desk_item_snapshots") if s["run_id"] == 2]
    assert [(s["item_id"], s["last_known"]) for s in second] == [("cyclone:GDACS-TC-9", True)]


def test_a_stale_gdacs_does_not_hide_another_desk_failure(harness):
    _gdacs_state(harness)
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.fetchers["USGS"] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 1
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "failed"                           # USGS, not GDACS, failed it


def test_a_stale_gdacs_still_alerts_with_an_alert_only_failure(harness, caplog):
    _gdacs_state(harness)
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.db.missing = {"aqi_readings"}
    assert harness.run() == 0
    assert _run_line(caplog) == "run: edition 1 ok (GDACS stale (fetch failed), its items last-known); alerting for: aqi_readings upsert"


# --- the alert: once GDACS has been stale for 24 h, once per outage -----------------------------------------

def test_gdacs_alerts_once_when_it_passes_24_hours_and_not_again_until_it_has_answered_and_failed_again(harness, caplog):
    _gdacs_state(harness, answered_h_ago=18, tried_h_ago=18)
    harness.fetchers["GDACS"] = _gdacs_error()
    codes = [harness.run()]                                    # stale for 18 h
    _hours_pass(harness, 8)
    codes.append(harness.run())                                # 26 h: the first run past 24 h
    assert _run_line(caplog) == ("run: edition 2 ok (GDACS stale (fetch failed), its items last-known); "
                                   "alerting for: GDACS stale for 26 h (fetch)")
    for _ in range(3):                                         # the rest of the outage
        _hours_pass(harness, 6)
        codes.append(harness.run())
    assert codes == [0, 0, 0, 0, 0]                            # an ok edition exits 0, the alerting one too
    assert len(_alerts_made()) == 1                            # one alert for the outage, made by run 2
    assert _run_line(caplog).endswith("no alert: GDACS still stale, 44 h (fetch); alerted when it passed 24 h")

    harness.fetchers["GDACS"] = _fetcher([{"id": "GDACS-FL-1", "started_at": NOW_ISO, "raw": {}}])
    codes = [harness.run()]                                    # it answers: the outage is over
    harness.fetchers["GDACS"] = _gdacs_error()
    codes.append(harness.run())                                # fails again, stale for no time yet
    _hours_pass(harness, 25)
    codes.append(harness.run())                                # and 24 h on, a new outage alerts again
    assert codes == [0, 0, 0]
    assert len(_alerts_made()) == 2


def test_every_stale_edition_that_does_not_alert_is_in_the_alert_log(harness):
    _gdacs_state(harness, answered_h_ago=18, tried_h_ago=18)
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.run()
    _hours_pass(harness, 8)
    harness.run()                                              # alerts: send_alert logs that one (no webhook in tests: failed)
    _hours_pass(harness, 6)
    harness.run()
    assert _alert_lines() == [
        'edition=1 outcome=suppressed delivery="-" reason="edition 1 ok; GDACS stale for 18 h (fetch); alerts at 24 h"',
        'edition=2 outcome=failed delivery="not configured" reason="edition 2 ok; GDACS stale for 26 h (fetch)"',
        'edition=3 outcome=suppressed delivery="-" reason="edition 3 ok; GDACS still stale, 32 h (fetch); '
        'alerted when it passed 24 h"']


def test_a_gdacs_stale_for_exactly_24_hours_alerts():
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    db = _sources_row(status="ok", answered=now - timedelta(hours=24), tried=now - timedelta(hours=24))
    assert pipeline._gdacs_staleness(db, _failed_gdacs(), now)["alert"] is True


def test_a_gdacs_stale_for_less_than_24_hours_does_not():
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    answered = now - timedelta(hours=23, minutes=59)
    stale = pipeline._gdacs_staleness(_sources_row(status="ok", answered=answered, tried=answered), _failed_gdacs(), now)
    assert stale["alert"] is False and stale["queries"] == ["floods/cyclones"]


def test_the_run_that_follows_the_alerting_one_does_not_alert():
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    answered = now - timedelta(hours=30)
    db = _sources_row(status="stale", answered=answered, tried=now - timedelta(hours=6))   # the previous run: 24 h
    assert pipeline._gdacs_staleness(db, _failed_gdacs(), now)["alert"] is False
    db = _sources_row(status="stale", answered=answered, tried=now - timedelta(hours=12))   # the previous run: 18 h
    assert pipeline._gdacs_staleness(db, _failed_gdacs(), now)["alert"] is True


def test_a_gdacs_that_never_answered_alerts_once():
    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    assert pipeline._gdacs_staleness(_sources_row(status=None, answered=None, tried=None), _failed_gdacs(), now)["alert"]
    assert not pipeline._gdacs_staleness(_sources_row(status="stale", answered=None, tried=now), _failed_gdacs(), now)["alert"]


def test_a_gdacs_that_answered_is_not_stale():
    result = pipeline.runs.FetchResult("GDACS", [], True, "ok", None, 5.0)
    assert pipeline._gdacs_staleness(FakeSupabase({"sources": []}), result, datetime.now(timezone.utc)) is None


def test_a_stale_gdacs_alerts_when_the_previous_status_cannot_be_read():
    class Unreachable:
        def table(self, name):
            raise RuntimeError("supabase unreachable")

    assert pipeline._gdacs_staleness(Unreachable(), _failed_gdacs(), datetime.now(timezone.utc))["alert"] is True


def test_a_stale_gdacs_alerts_when_there_is_no_sources_row():
    assert pipeline._gdacs_staleness(FakeSupabase({"sources": []}), _failed_gdacs(), datetime.now(timezone.utc))["alert"] is True


def _sources_row(*, status, answered, tried):
    iso = lambda t: t.isoformat() if t else None
    return FakeSupabase({"sources": [{"id": "GDACS", "last_status": status, "last_success_at": iso(answered),
                                      "last_attempt_at": iso(tried)}]})


def _failed_gdacs(failed=("floods_cyclones",)):
    parts = {name: {"status": "error" if name in failed else "ok"} for name in ("floods_cyclones", "wildfires")}
    return pipeline.runs.FetchResult("GDACS", [], True, "error", "400", 5.0, {"parts": parts})


# --- one more try, late in the run ------------------------------------------------------------------------------

def _gdacs_that_recovers(*, first_try="400 Client Error", late=None, calls=None):
    """fetch_detailed() as gdacs.py gives it: the first call raises PartialFetch carrying a resume state; the
    second, handed that state, answers (late: None) or fails again (late: an exception)."""
    import fetchers

    calls = calls if calls is not None else []
    state = object()

    def part(status, attempt, **more):
        return {"status": status, "features": 0, "duration_s": 3.0, "attempt": attempt, **more}

    def fetch_detailed(resume=None):
        calls.append(("GDACS", "late retry" if resume is not None else "first try"))
        if resume is None:
            parts = {"floods_cyclones": part("error", 1, error=first_try), "wildfires": part("ok", 1)}
            raise fetchers.PartialFetch(requests.exceptions.HTTPError(first_try), rows=[],
                                        extras={"alerts": [], "floods_cyclones_ok": False, "wildfires_ok": True,
                                                "parts": parts, "resume": state})
        assert resume is state
        if late is not None:
            parts = {"floods_cyclones": part("error", 2, error=str(late),
                                             first_try={"status": "error", "error": first_try, "duration_s": 3.0}),
                     "wildfires": part("ok", 1)}
            raise fetchers.PartialFetch(late, rows=[], extras={"alerts": [], "floods_cyclones_ok": False,
                                                               "wildfires_ok": True, "parts": parts, "resume": state})
        parts = {"floods_cyclones": part("ok", 2, features=1, first_try={"status": "error", "error": first_try,
                                                                        "duration_s": 3.0}),
                 "wildfires": part("ok", 1)}
        return ([{"id": "GDACS-FL-1", "started_at": NOW_ISO, "raw": {}}],
                {"alerts": [_tc_alert()], "floods_cyclones_ok": True, "wildfires_ok": True, "parts": parts,
                 "resume": state})
    return SimpleNamespace(fetch_detailed=fetch_detailed)


def _recording(name, calls, rows):
    def fetch():
        calls.append((name, "fetch"))
        return rows
    return SimpleNamespace(fetch=fetch)


def test_a_failed_gdacs_query_is_tried_again_after_the_other_fetchers_and_the_answer_is_used(harness):
    calls = []
    harness.fetchers["FIRMS"] = _recording("FIRMS", calls, [{"id": "FIRMS-1", "started_at": NOW_ISO}])
    harness.fetchers["GDACS"] = _gdacs_that_recovers(calls=calls)
    harness.fetchers["USGS"] = _recording("USGS", calls, [{"id": "USGS-1", "started_at": NOW_ISO}])
    harness.fetchers["OpenAQ"] = _recording("OpenAQ", calls, [])
    assert harness.run() == 0
    assert calls == [("FIRMS", "fetch"), ("GDACS", "first try"), ("USGS", "fetch"), ("OpenAQ", "fetch"),
                     ("GDACS", "late retry")]
    run = harness.db.rows("pipeline_runs")[0]
    gdacs = run["sources"]["GDACS"]
    assert run["status"] == "ok" and gdacs["status"] == "ok"
    assert (gdacs["parts"]["floods_cyclones"]["attempt"], gdacs["parts"]["wildfires"]["attempt"]) == (2, 1)
    assert gdacs["parts"]["floods_cyclones"]["first_try"]["error"] == "400 Client Error"
    assert _gdacs_row(harness)["last_status"] == "ok" and _gdacs_row(harness)["last_success_at"]
    (events,) = _ops(harness.db, "events", "upsert")
    assert "GDACS-FL-1" in {e["id"] for e in events}                 # the late answer reached the events write
    (item,) = harness.db.rows("desk_items")
    assert (item["id"], item["last_known"]) == ("cyclone:GDACS-TC-9", False)   # and the desk, in this edition


def test_the_late_retry_comes_at_least_the_configured_gap_after_the_failed_try(harness, monkeypatch):
    slept = []
    monkeypatch.setattr(pipeline, "GDACS_LATE_RETRY_MIN_GAP_S", 180)
    monkeypatch.setattr(pipeline.time, "sleep", slept.append)
    harness.fetchers["GDACS"] = _gdacs_that_recovers()
    harness.run()
    assert len(slept) == 1 and 170 < slept[0] <= 180            # the rest of the 3 minutes, the other fetchers having taken ~0 s


def test_a_gdacs_that_answers_the_first_time_is_not_asked_again(harness):
    calls = []
    good = SimpleNamespace(fetch_detailed=lambda resume=None: (calls.append(resume) or [], {"alerts": [], "resume": object()}))
    harness.fetchers["GDACS"] = good
    assert harness.run() == 0
    assert calls == [None]


def test_a_late_retry_that_fails_too_leaves_gdacs_stale_and_the_edition_ok(harness, caplog):
    _gdacs_state(harness)
    calls = []
    harness.fetchers["GDACS"] = _gdacs_that_recovers(late=requests.exceptions.HTTPError("503 Service Unavailable"), calls=calls)
    with caplog.at_level("INFO"):
        assert harness.run() == 0
    assert [c[1] for c in calls] == ["first try", "late retry"]
    run = harness.db.rows("pipeline_runs")[0]
    gdacs = run["sources"]["GDACS"]
    assert run["status"] == "ok" and gdacs["status"] == "error" and gdacs["error"] == "503 Service Unavailable"
    fc = gdacs["parts"]["floods_cyclones"]
    assert (fc["attempt"], fc["first_try"]["error"]) == (2, "400 Client Error")
    assert _gdacs_row(harness)["last_status"] == "stale"
    assert "GDACS: late retry of floods/cyclones: still failing: floods/cyclones" in caplog.messages


def _partial_gdacs(cause, wildfire_alerts=(), *, floods_cyclones_ok=False, rows=(), alerts=()):
    """gdacs.fetch_detailed() when a query failed: the other one ran anyway, and the exception carries
    its result and both queries' parts."""
    import fetchers

    status = "timeout" if isinstance(cause, requests.exceptions.Timeout) else "error"
    failed = {"status": status, "features": 0, "duration_s": 90.0, "attempt": 1, "error": str(cause)}
    answered = {"status": "ok", "features": 1, "duration_s": 9.0, "attempt": 1}
    parts = ({"floods_cyclones": answered, "wildfires": failed} if floods_cyclones_ok
             else {"floods_cyclones": failed, "wildfires": {**answered, "features": len(wildfire_alerts)}})
    extras = {"alerts": [*alerts, *wildfire_alerts], "floods_cyclones_ok": floods_cyclones_ok,
              "wildfires_ok": not floods_cyclones_ok, "parts": parts}

    def fetch_detailed():
        raise fetchers.PartialFetch(cause, rows=list(rows), extras=extras)
    return SimpleNamespace(fetch_detailed=fetch_detailed)


def test_a_failed_gdacs_query_is_in_the_run_record_with_the_one_that_answered(harness, caplog):
    _gdacs_state(harness)
    harness.fetchers["GDACS"] = _partial_gdacs(requests.exceptions.HTTPError("400 Client Error: Bad Request"))
    assert harness.run() == 0
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok"
    gdacs = run["sources"]["GDACS"]
    assert (gdacs["status"], gdacs["error"]) == ("error", "400 Client Error: Bad Request")
    assert {n: (p["status"], p["attempt"], p.get("error")) for n, p in gdacs["parts"].items()} == {
        "floods_cyclones": ("error", 1, "400 Client Error: Bad Request"), "wildfires": ("ok", 1, None)}
    assert "GDACS: failed, its items stay last-known (stale) — 400 Client Error: Bad Request" in caplog.messages


def test_a_gdacs_timeout_with_wildfires_kept_is_stale_too(harness):
    _gdacs_state(harness)
    harness.fetchers["GDACS"] = _partial_gdacs(requests.exceptions.ReadTimeout("read timed out"))
    assert harness.run() == 0
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok" and run["sources"]["GDACS"]["status"] == "timeout"
    assert run["sources"]["GDACS"]["parts"]["floods_cyclones"]["status"] == "timeout"
    assert _gdacs_row(harness)["last_status"] == "stale"


def test_a_partial_gdacs_failure_keeps_flood_and_cyclone_items_last_known(harness):
    # Only the wildfire query answered: its alerts never stand in for floods and cyclones.
    wildfire = _tc_alert(id="GDACS-WF-3", eventtype="WF", eventid=3, name="Forest fire 3", alertlevel="Orange",
                         episodealertlevel="Orange", severity=None, severity_text=None, severity_unit=None)
    harness.fetchers["GDACS"] = SimpleNamespace(fetch_detailed=lambda: ([], {"alerts": [_tc_alert()]}))
    assert harness.run() == 0
    harness.fetchers["GDACS"] = _partial_gdacs(requests.exceptions.HTTPError("400 Client Error"), [wildfire])
    assert harness.run() == 0
    (item,) = harness.db.rows("desk_items")
    assert (item["id"], item["status"], item["severity_level"], item["last_known"]) == (
        "cyclone:GDACS-TC-9", "open", 4, True)


def test_a_wildfire_failure_alone_is_stale_but_does_not_freeze_floods_and_cyclones(harness):
    # The floods/cyclones query answered: those items are fresh (and a stopped cyclone closes on that
    # data), while the stale wildfire query is recorded and counts toward the 24 h alert.
    _open_cyclone(harness)
    _gdacs_state(harness)
    answered = _tc_alert(todate=_ago(48))                      # advisories stopped two days ago
    harness.fetchers["GDACS"] = _partial_gdacs(
        requests.exceptions.HTTPError("400 Client Error"), floods_cyclones_ok=True, alerts=[answered],
        rows=[{"id": "GDACS-TC-9", "started_at": NOW_ISO, "raw": {}}])
    assert harness.run() == 0
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok" and run["sources"]["GDACS"]["parts"]["wildfires"]["status"] == "error"
    assert _gdacs_row(harness)["last_status"] == "stale"
    assert (_cyclone(harness)["status"], _cyclone(harness)["last_known"]) == ("closed", False)
    (events,) = _ops(harness.db, "events", "upsert")
    assert "GDACS-TC-9" in {e["id"] for e in events}           # its rows are still stored


def _air_summary(source_id):
    return {"items": [], "watch": [], "level": None, "reason": None, "source_good": True, "note": None,
            "source": "data.gov.in" if source_id == "DATAGOV" else "OpenAQ", "source_id": source_id,
            "source_status": "ok", "fallback_reason": None if source_id == "DATAGOV" else "feed failed",
            "datagov": None, "change": None, "requests": 0, "counts": None, "stations": 0,
            "fresh_cities": 0, "severe_unconfirmed": []}


def test_openaq_error_fails_the_edition_when_the_air_item_fell_back_to_it(harness):
    # tests block data.gov.in, so the air stage falls back to OpenAQ
    harness.fetchers["OpenAQ"] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_openaq_error_alerts_but_the_edition_is_ok_when_data_gov_in_set_the_air_item(harness, monkeypatch, caplog):
    import air
    monkeypatch.setattr(air, "run_air", lambda *a, **k: _air_summary("DATAGOV"))
    harness.fetchers["OpenAQ"] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 0
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok" and run["sources"]["OPENAQ"]["status"] == "error"
    assert _run_line(caplog) == "run: edition 1 ok (the desk is complete); alerting for: OpenAQ fetch"


def test_a_clean_run_logs_no_closing_failure_line(harness, caplog):
    assert harness.run() == 0
    assert not any(m.startswith("run: ") for m in caplog.messages)


def test_dry_run_writes_nothing(harness):
    assert harness.run(dry_run=True) == 0
    writes = [c for c in harness.db.calls if c[1] != "select"]
    assert writes == []


def _archived_ids():
    conn = sqlite3.connect(pipeline.archive.DB_PATH)   # a temporary file in tests (conftest.py)
    try:
        return [r[0] for r in conn.execute("select id from events order by id")]
    finally:
        conn.close()


def test_firms_hotspots_go_to_the_local_archive_not_to_events(harness):
    assert harness.run() == 0
    (events,) = _ops(harness.db, "events", "upsert")
    assert not any(e["id"].startswith("FIRMS-") for e in events)
    assert _archived_ids() == ["FIRMS-1"]


def test_failing_to_archive_hotspots_alerts_but_the_edition_is_ok(harness, monkeypatch):
    def broken(rows):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(pipeline.archive, "store_hotspots", broken)
    assert harness.run() == 0
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"


def _quake_row(qid="us1", mag=5.1):
    return {"id": f"USGS-{qid}", "started_at": NOW_ISO, "latitude": 28.6, "longitude": 77.2,
            "severity_value": mag, "place_name": "Delhi, India",
            "geometry": {"coordinates": [77.2, 28.6, 10]}, "raw": {"mag": mag, "place": "Delhi, India"}}


def test_desk_items_written_with_run_id(harness):
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    assert harness.run() == 0
    (item,) = harness.db.rows("desk_items")
    assert item["id"] == "earthquake:USGS-us1" and item["severity_level"] == 2 and item["first_run_id"] == 1
    (snap,) = harness.db.rows("desk_item_snapshots")
    assert (snap["run_id"], snap["change"]) == (1, "opened")


def test_desk_failure_fails_run_but_keeps_data_writes(harness):
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    harness.db.missing = {"desk_items"}
    assert harness.run() == 1
    assert len(_ops(harness.db, "events", "upsert")) == 1
    assert len(_ops(harness.db, "aqi_readings", "upsert")) == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_dry_run_before_migration_002_is_ok(harness):
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    harness.db.missing = {"desk_items", "desk_item_snapshots"}
    assert harness.run(dry_run=True) == 0


def test_gdacs_extras_reach_the_desk(harness):
    alert = {"id": "GDACS-TC-9", "eventtype": "TC", "eventid": 9, "name": "Tropical Cyclone NINE",
             "alertlevel": "Red", "alertscore": 3.0, "episodeid": 4, "episodealertlevel": "Red",
             "episodealertscore": 3.0, "severity": 180.0, "severity_text": "Very severe", "severity_unit": "km/h",
             "iscurrent": True, "fromdate": NOW_ISO, "todate": NOW_ISO, "datemodified": NOW_ISO,
             "latitude": 18.0, "longitude": 88.0, "countries": ["IND"], "country_names": ["India"], "url": "u"}
    harness.fetchers["GDACS"] = SimpleNamespace(fetch_detailed=lambda: ([], {"alerts": [alert]}))
    assert harness.run() == 0
    (item,) = harness.db.rows("desk_items")
    assert (item["id"], item["severity_level"], item["severity_reason"]) == (
        "cyclone:GDACS-TC-9", 4, "GDACS Red alert, 180 km/h peak winds")   # no track: the peak


def test_desk_import_failure_only_fails_that_stage(harness, monkeypatch):
    # e.g. shapely missing from the live venv
    monkeypatch.setitem(sys.modules, "desk", None)
    assert harness.run() == 1
    assert len(_ops(harness.db, "events", "upsert")) == 1
    assert len(_ops(harness.db, "aqi_readings", "upsert")) == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_air_failure_only_fails_that_stage(harness, monkeypatch):
    import air
    monkeypatch.setattr(air, "run_air", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    assert harness.run() == 1
    assert len(_ops(harness.db, "events", "upsert")) == 1
    assert len(harness.db.rows("desk_items")) == 1  # the quake desk stage still ran
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_openaq_extras_reach_the_air_stage(harness, monkeypatch):
    import air
    seen = {}

    def fake_run_air(supabase, run_id, results, now, write=True, cfg=None):
        seen["locations"] = results["OpenAQ"].extras["locations"]
        return {"items": [], "watch": [], "level": None, "reason": None, "source_good": True, "note": None,
                "source": "OpenAQ", "source_id": "OPENAQ", "source_status": "ok", "fallback_reason": None,
                "datagov": None, "change": None, "requests": 0, "counts": None, "stations": 0,
                "fresh_cities": 0, "severe_unconfirmed": []}

    monkeypatch.setattr(air, "run_air", fake_run_air)
    harness.fetchers["OpenAQ"] = SimpleNamespace(fetch_detailed=lambda: ([], {"locations": [{"id": 7}]}))
    assert harness.run() == 0
    assert seen["locations"] == [{"id": 7}]


def test_fire_failure_only_fails_that_stage(harness, monkeypatch):
    import fire
    monkeypatch.setattr(fire, "run_fire", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    assert harness.run() == 1
    assert len(_ops(harness.db, "events", "upsert")) == 1
    assert len(_ops(harness.db, "aqi_readings", "upsert")) == 1
    assert len(harness.db.rows("desk_items")) == 1  # later stages still ran
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_fire_desk_failure_only_fails_that_stage(harness, monkeypatch):
    import fire_desk
    monkeypatch.setattr(fire_desk, "run_fire_desk", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    assert harness.run() == 1
    assert len(_ops(harness.db, "events", "upsert")) == 1
    assert len(harness.db.rows("desk_items")) == 1  # the quake desk stage still ran
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_fire_stage_rows_reach_the_fire_desk(harness, monkeypatch):
    import fire
    import fire_desk
    seen = {}
    monkeypatch.setattr(fire, "run_fire", lambda *a, **k: {
        "rows": ["fire event"], "dates": [], "hotspots": 0, "masked": 0, "mask_cells": 0, "fire_events": 0,
        "districts": 0, "states": 0, "superseded": 0, "top_districts": []})

    def fake_run_fire_desk(supabase, run_id, results, now, rows=None, write=True, cfg=None):
        seen["rows"], seen["run_id"] = rows, run_id
        return {"day": "2026-10-20", "source_good": True, "note": None, "assessed": 0, "open": [],
                "max_level": None, "changes": {}, "top_ratios": [], "unmatched_alerts": 0}

    monkeypatch.setattr(fire_desk, "run_fire_desk", fake_run_fire_desk)
    assert harness.run() == 0
    assert seen == {"rows": ["fire event"], "run_id": 1}


def _assessed_fire_desk(monkeypatch, day="2026-10-20", same_track_day="2026-10-04"):
    """The fire desk stubbed as having assessed day, as run_fire_desk reports it."""
    import fire_desk
    monkeypatch.setattr(fire_desk, "run_fire_desk", lambda *a, **k: {
        "day": day, "source_good": True, "note": None, "assessed": 0, "open": [], "max_level": None,
        "changes": {}, "top_ratios": [], "unmatched_alerts": 0,
        "night_pass": {"day": day, "from_hour_utc": 14, "hotspots": 7,
                       "same_track_day": same_track_day, "same_track_hotspots": None}})


def _night_pass(harness):
    return harness.db.rows("pipeline_runs")[0]["sources"]["FIRMS"]["night_pass"]


def test_night_pass_counts_reach_the_run_record(harness, monkeypatch, caplog):
    caplog.set_level("INFO")
    _assessed_fire_desk(monkeypatch)
    at = lambda i, when: {"id": f"old-{i}", "source": "FIRMS", "started_at": f"{when}:00+00:00"}
    pipeline.archive.store_hotspots([
        at(1, "2026-10-04T08:00"), at(2, "2026-10-04T14:00"), at(3, "2026-10-04T20:30"),
        at(4, "2026-10-03T20:00"), at(5, "2026-10-05T19:00"),            # the days either side
        {"id": "x", "source": "USGS", "started_at": "2026-10-04T20:00:00+00:00"}])
    assert harness.run() == 0
    assert _night_pass(harness) == {"day": "2026-10-20", "from_hour_utc": 14, "hotspots": 7,
                                    "same_track_day": "2026-10-04", "same_track_hotspots": 2}
    assert "fire desk: night pass on 2026-10-20: 7 hotspots; same NOAA-20 tracks on 2026-10-04: 2" in caplog.messages


@pytest.mark.parametrize("stored", [[], [{"id": "old", "source": "FIRMS", "started_at": "2026-10-03T20:00:00+00:00"}]])
def test_a_day_the_archive_does_not_hold_is_unknown_not_zero(harness, monkeypatch, stored):
    _assessed_fire_desk(monkeypatch)
    pipeline.archive.store_hotspots(stored)
    assert harness.run() == 0
    assert _night_pass(harness)["same_track_hotspots"] is None


def test_a_day_pass_only_archive_day_counts_no_night_hotspots(harness, monkeypatch):
    _assessed_fire_desk(monkeypatch)
    pipeline.archive.store_hotspots([{"id": "old", "source": "FIRMS", "started_at": "2026-10-04T08:00:00+00:00"}])
    assert harness.run() == 0
    assert _night_pass(harness)["same_track_hotspots"] == 0


def test_an_unreadable_archive_never_fails_the_run(harness, monkeypatch, caplog):
    _assessed_fire_desk(monkeypatch)
    monkeypatch.setattr(pipeline.archive, "night_hotspots",
                        lambda *a: (_ for _ in ()).throw(sqlite3.DatabaseError("disk image is malformed")))
    assert harness.run() == 0
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"
    assert _night_pass(harness)["same_track_hotspots"] is None
    assert any("could not read 2026-10-04 from the local archive" in m for m in caplog.messages)


def test_quiet_stage_writes_status_and_watch_rows(harness):
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    assert harness.run() == 0
    statuses = {r["category"]: r for r in harness.db.rows("category_status")}
    assert sorted(statuses) == ["air", "cyclone", "earthquake", "fire", "flood"]
    assert statuses["earthquake"]["level"] == 2 and statuses["earthquake"]["run_id"] == 1
    assert [r["id"] for r in harness.db.rows("desk_watch")] == ["earthquake:USGS-us1"]


def test_quiet_stage_failure_only_fails_that_stage(harness):
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    harness.db.missing = {"desk_watch"}          # migration 005 not applied
    assert harness.run() == 1
    assert len(harness.db.rows("desk_items")) == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_dry_run_before_migration_005_is_ok(harness):
    harness.fetchers["USGS"] = _fetcher([_quake_row()])
    harness.db.missing = {"desk_watch", "category_status"}
    assert harness.run(dry_run=True) == 0


def test_data_gov_in_attempt_lands_in_the_run_record(harness):
    # conftest drops the key, so the feed attempt fails fast and is recorded as an error
    harness.db.tables["sources"].append({"id": "DATAGOV", "name": "DATAGOV", "newest_observation_at": None})
    assert harness.run() == 0
    run = harness.db.rows("pipeline_runs")[0]
    assert run["sources"]["DATAGOV"]["status"] == "error"
    assert "no DATA_GOV_IN_API_KEY" in run["sources"]["DATAGOV"]["error"]
    row = next(r for r in harness.db.rows("sources") if r["id"] == "DATAGOV")
    assert row["last_status"] == "error" and row["last_run_id"] == 1


# --- an edition that is ok exits 0, always (since 21 Dec 2026) ---------------------------------------------
# Exit 1 is for an edition that failed: systemd then runs notify_failure.py (OnFailure=), which sends the one
# "FAILED" alert. An ok edition with something to report (GDACS stale for 24 h, a failed events write, the
# archive) sends its one alert itself, through the same notify_failure.py, and exits 0.

@pytest.fixture
def webhook(monkeypatch, tmp_path):
    """A webhook that answers 200 and keeps what it was sent; no systemctl, no real pipeline.log."""
    import notify
    import notify_failure
    posts = []

    def post(url, json=None, timeout=None):
        posts.append(json)
        return SimpleNamespace(status_code=200, raise_for_status=lambda: None)

    def no_systemctl(*a, **k):
        raise AssertionError("an ok edition's alert must not ask systemd for a unit that has not failed")

    monkeypatch.setattr(notify, "NOTIFY_WEBHOOK_URL", "https://hooks.example.org/secret")
    monkeypatch.setattr(notify.requests, "post", post)
    monkeypatch.setattr(notify_failure, "LOG_FILE", str(tmp_path / "pipeline.log"))
    monkeypatch.setattr(notify_failure.subprocess, "run", no_systemctl)
    return posts


def test_the_24_hour_gdacs_alert_is_sent_by_the_run_and_the_edition_exits_0(harness, webhook):
    _gdacs_state(harness, answered_h_ago=26, tried_h_ago=26)
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"
    (post,) = webhook
    assert "GDACS stale for 26 h (fetch)" in post["subject"] and "edition 1" in post["subject"]
    assert "FAILED" not in post["subject"] and "FAILED" not in post["body"]
    assert "secret" not in post["body"]
    (line,) = _alert_lines()
    assert line.startswith('edition=1 outcome=sent delivery="HTTP 200" reason="edition 1 ok; ')
    assert "GDACS stale for 26 h" in line


def test_one_gdacs_outage_is_one_alert_and_every_edition_in_it_exits_0(harness, webhook):
    _gdacs_state(harness, answered_h_ago=18, tried_h_ago=18)
    harness.fetchers["GDACS"] = _gdacs_error()
    codes = [harness.run()]                                    # 18 h
    for _ in range(5):                                         # 26 h: the alert; then the rest of the outage
        _hours_pass(harness, 8 if len(codes) == 1 else 6)
        codes.append(harness.run())
    assert codes == [0] * 6
    assert [r["status"] for r in harness.db.rows("pipeline_runs")] == ["ok"] * 6
    assert len(webhook) == 1 and "GDACS stale for 26 h" in webhook[0]["subject"]
    assert [l.split()[1] for l in _alert_lines()].count("outcome=sent") == 1

    harness.fetchers["GDACS"] = _fetcher([{"id": "GDACS-FL-1", "started_at": NOW_ISO, "raw": {}}])
    assert harness.run() == 0                                  # it answers: the outage is over
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    _hours_pass(harness, 25)
    assert harness.run() == 0                                  # a new outage, 24 h on: one more
    assert len(webhook) == 2


@pytest.mark.parametrize("what, reason", [
    ({"missing": {"events"}}, "events upsert"),
    ({"missing": {"aqi_readings"}}, "aqi_readings upsert"),
])
def test_a_failed_write_that_leaves_the_edition_ok_sends_its_alert_and_exits_0(harness, webhook, what, reason):
    harness.db.missing = what["missing"]
    assert harness.run() == 0
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"
    (post,) = webhook
    assert reason in post["subject"] and "edition 1" in post["subject"] and "FAILED" not in post["subject"]


def test_a_local_archive_failure_sends_its_alert_and_exits_0(harness, webhook, monkeypatch):
    monkeypatch.setattr(pipeline.archive, "run", lambda: 1)
    assert harness.run() == 0
    (post,) = webhook
    assert "local archive" in post["subject"]


def test_everything_an_ok_edition_alerts_for_is_one_message(harness, webhook):
    _gdacs_state(harness, answered_h_ago=30, tried_h_ago=30)
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.db.missing = {"aqi_readings"}
    assert harness.run() == 0
    (post,) = webhook
    assert "aqi_readings upsert" in post["subject"] and "GDACS stale for 30 h" in post["subject"]


def test_a_failed_edition_exits_1_and_leaves_its_one_alert_to_the_onfailure_hook(harness, webhook, caplog):
    # notify_failure.py sends that one when systemd sees the exit; the run sending its own would be two emails.
    _gdacs_state(harness, answered_h_ago=30, tried_h_ago=30)
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.fetchers["USGS"] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"
    assert webhook == []
    assert _run_line(caplog) == "run: edition 1 failed (desk sources failed: USGS); also GDACS stale for 30 h (fetch)"


def test_a_failed_run_record_exits_1_and_sends_nothing_itself(harness, webhook, monkeypatch):
    monkeypatch.setattr(pipeline.runs, "finish_run", lambda *a, **k: 1 / 0)
    assert harness.run() == 1
    assert webhook == []


def test_a_clean_stale_edition_before_24_hours_sends_nothing_and_exits_0(harness, webhook):
    _gdacs_state(harness, answered_h_ago=6, tried_h_ago=6)
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    assert webhook == []


def test_a_dry_run_exits_0_and_sends_and_logs_nothing(harness, webhook, caplog):
    _gdacs_state(harness, answered_h_ago=30, tried_h_ago=30)
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run(dry_run=True) == 0
    assert webhook == [] and _alert_lines() == []
    assert _run_line(caplog).startswith("run: dry run ok (GDACS stale")


def test_an_alert_the_webhook_refuses_is_logged_as_failed_and_the_edition_still_exits_0(harness, monkeypatch):
    import notify
    monkeypatch.setattr(notify, "NOTIFY_WEBHOOK_URL", "https://hooks.example.org/secret")

    def refused(*a, **k):
        raise requests.exceptions.ConnectionError("https://hooks.example.org/secret unreachable")

    monkeypatch.setattr(notify.requests, "post", refused)
    _gdacs_state(harness, answered_h_ago=30, tried_h_ago=30)
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    (line,) = _alert_lines()
    assert 'outcome=failed delivery="ConnectionError"' in line and "secret" not in line


def test_an_alert_that_raises_never_changes_the_exit_code(harness, monkeypatch):
    import notify_failure
    monkeypatch.setattr(notify_failure, "alert_ok_edition", lambda *a, **k: 1 / 0)
    harness.db.missing = {"aqi_readings"}
    assert harness.run() == 0


# --- missed-edition alert ----------------------------------------------------------------

def _alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(pipeline.notify, "send_alert", lambda subject, body: sent.append((subject, body)) or True)
    return sent


def test_first_run_after_a_gap_alerts_once_with_the_missed_slots(harness, monkeypatch):
    sent = _alerts(monkeypatch)
    now = datetime.now(timezone.utc)
    two_days_ago = now.replace(hour=9, minute=0, second=7, microsecond=0) - timedelta(days=2)
    harness.db.tables["pipeline_runs"] = [{"id": 7, "started_at": two_days_ago.isoformat(), "status": "ok"}]
    harness.db._next_id["pipeline_runs"] = 8
    harness.run()
    assert len(sent) == 1 and "missed" in sent[0][0] and "Edition 8 is the first run since" in sent[0][1]
    harness.run()                       # the next run starts from this one, so it stays quiet
    assert len(sent) == 1


def test_no_alert_on_the_first_edition_or_when_nothing_was_missed(harness, monkeypatch):
    sent = _alerts(monkeypatch)
    harness.run()                       # no previous run record
    assert sent == []


def test_a_failing_missed_slot_check_never_stops_the_run(harness, monkeypatch):
    monkeypatch.setattr(pipeline.runs, "previous_run_start", lambda *a: 1 / 0)
    assert harness.run() == 0


# --- the alert audit trail (alert_log.py, since 18 Dec 2026) -------------------------------

def _alerts_made():
    """The alerts.log lines of alerts that were made (sent or failed), not the decisions not to alert."""
    return [line for line in _alert_lines() if " outcome=suppressed " not in line]


def _alert_lines():
    import alert_log
    from pathlib import Path
    path = Path(alert_log.PATH)
    return [line.split(" ", 1)[1] for line in path.read_text().splitlines()] if path.exists() else []


def test_a_dry_run_writes_no_audit_line(harness):
    _gdacs_state(harness)
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.run(dry_run=True)
    assert _alert_lines() == []


def test_a_clean_run_writes_no_audit_line(harness):
    assert harness.run() == 0
    assert _alert_lines() == []


def test_an_alert_inside_a_run_names_the_edition_and_how_it_went(harness, monkeypatch):
    # The missed-slot alert goes through notify.send_alert like every other: sent, with the run's edition.
    import notify
    monkeypatch.setattr(notify, "NOTIFY_WEBHOOK_URL", "https://hooks.example.org/secret")
    monkeypatch.setattr(notify.requests, "post", lambda *a, **k: SimpleNamespace(status_code=200, raise_for_status=lambda: None))
    now = datetime.now(timezone.utc)
    two_days_ago = now.replace(hour=9, minute=0, second=7, microsecond=0) - timedelta(days=2)
    harness.db.tables["pipeline_runs"] = [{"id": 7, "started_at": two_days_ago.isoformat(), "status": "ok"}]
    harness.db._next_id["pipeline_runs"] = 8
    harness.run()
    (line,) = _alert_lines()
    assert line.startswith("edition=8 outcome=sent delivery=\"HTTP 200\" reason=\"Sentinel: ") and "missed" in line
    assert "secret" not in line

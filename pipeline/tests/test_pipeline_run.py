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

    def run(dry_run=False):
        monkeypatch.setattr(pipeline, "FETCHERS", tuple(state.fetchers.items()))
        return pipeline.run(dry_run=dry_run)

    state.run = run
    return state


def _ops(db, table, op):
    return [payload for t, o, payload in db.calls if (t, o) == (table, op)]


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


def test_soft_gdacs_timeout_keeps_run_ok_but_not_last_success(harness):
    harness.fetchers["GDACS"] = _fetcher(exc=requests.exceptions.ReadTimeout("read timed out"))
    assert harness.run() == 0
    gdacs = next(r for r in harness.db.rows("sources") if r["id"] == "GDACS")
    assert gdacs["last_status"] == "timeout" and "last_success_at" not in gdacs
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"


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
    assert harness.run() == 1                          # it alerts
    by_id = {r["id"]: r for r in harness.db.rows("sources")}
    assert by_id["USGS"]["last_status"] == "error"
    assert by_id["FIRMS"]["last_status"] == "ok"   # not stored in events
    assert by_id["OPENAQ"]["last_status"] == "ok"  # aqi_readings write still worked
    # The site doesn't read events: the edition is complete, so it isn't marked failed.
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"
    assert caplog.messages[-1] == "run: edition 1 ok (the desk is complete); alerting for: events upsert"


def test_aqi_readings_write_failure_alerts_but_the_edition_is_ok(harness):
    harness.db.missing = {"aqi_readings"}
    assert harness.run() == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"


def test_local_archive_failure_alerts_but_the_edition_is_ok(harness, monkeypatch):
    monkeypatch.setattr(pipeline.archive, "run", lambda: 1)
    assert harness.run() == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "ok"


@pytest.mark.parametrize("source", ["USGS", "FIRMS"])
def test_a_desk_source_error_fails_the_edition(harness, caplog, source):
    harness.fetchers[source] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"
    assert caplog.messages[-1] == f"run: edition 1 failed (desk sources failed: {source})"


# GDACS's floods and cyclones query (the one that can fail GDACS) answering HTTP 400 after
# its one retry, as in editions 114 and 119.
def _gdacs_error():
    return _fetcher(exc=requests.exceptions.HTTPError("400 Client Error: Bad Request"))


def test_a_first_gdacs_failure_fails_the_edition_without_an_alert(harness, caplog):
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0                                  # no OnFailure alert
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "failed" and run["sources"]["GDACS"]["status"] == "error"
    gdacs = next(r for r in harness.db.rows("sources") if r["id"] == "GDACS")
    assert gdacs["last_status"] == "error"                     # what the next run compares with
    assert caplog.messages[-1] == ("run: edition 1 failed (desk sources failed: GDACS); "
                                   "no alert: GDACS did not fail in the previous run")


def test_a_second_gdacs_failure_in_a_row_alerts(harness, caplog):
    harness.fetchers["GDACS"] = _gdacs_error()
    assert [harness.run(), harness.run()] == [0, 1]
    assert [r["status"] for r in harness.db.rows("pipeline_runs")] == ["failed", "failed"]
    assert caplog.messages[-1] == "run: edition 2 failed (desk sources failed: GDACS)"


def test_a_good_gdacs_fetch_in_between_starts_the_count_again(harness):
    good, codes = harness.fetchers["GDACS"], []
    for fetcher in (_gdacs_error(), good, _gdacs_error()):
        harness.fetchers["GDACS"] = fetcher
        codes.append(harness.run())
    assert codes == [0, 0, 0]
    assert [r["status"] for r in harness.db.rows("pipeline_runs")] == ["failed", "ok", "failed"]


def test_a_gdacs_failure_after_a_soft_timeout_is_a_first_failure(harness):
    # A GDACS timeout never fails an edition, so it isn't a failure to count.
    codes = []
    for fetcher in (_fetcher(exc=requests.exceptions.ReadTimeout("read timed out")), _gdacs_error()):
        harness.fetchers["GDACS"] = fetcher
        codes.append(harness.run())
    assert codes == [0, 0]
    assert [r["status"] for r in harness.db.rows("pipeline_runs")] == ["ok", "failed"]


def test_a_first_gdacs_failure_still_alerts_with_another_desk_failure(harness):
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.fetchers["USGS"] = _fetcher(exc=RuntimeError("500 Server Error"))
    assert harness.run() == 1
    assert harness.db.rows("pipeline_runs")[0]["status"] == "failed"


def test_a_first_gdacs_failure_still_alerts_with_an_alert_only_failure(harness, caplog):
    harness.fetchers["GDACS"] = _gdacs_error()
    harness.db.missing = {"aqi_readings"}
    assert harness.run() == 1
    assert caplog.messages[-1] == "run: edition 1 failed (desk sources failed: GDACS); also aqi_readings upsert"


def test_a_gdacs_failure_alerts_when_the_previous_status_cannot_be_read():
    class Unreachable:
        def table(self, name):
            raise RuntimeError("supabase unreachable")

    result = pipeline.runs.FetchResult("GDACS", [], False, "error", "400 Client Error", 125.0)
    assert pipeline._first_failures(Unreachable(), {"GDACS": result}) == set()


def test_a_gdacs_failure_alerts_when_there_is_no_sources_row():
    result = pipeline.runs.FetchResult("GDACS", [], False, "error", "400 Client Error", 125.0)
    assert pipeline._first_failures(FakeSupabase({"sources": []}), {"GDACS": result}) == set()


def test_a_first_gdacs_failure_keeps_flood_and_cyclone_items_last_known(harness):
    alert = {"id": "GDACS-TC-9", "eventtype": "TC", "eventid": 9, "name": "Tropical Cyclone NINE",
             "alertlevel": "Red", "alertscore": 3.0, "episodeid": 4, "episodealertlevel": "Red",
             "episodealertscore": 3.0, "severity": 180.0, "severity_text": "Very severe", "severity_unit": "km/h",
             "iscurrent": True, "fromdate": NOW_ISO, "todate": NOW_ISO, "datemodified": NOW_ISO,
             "latitude": 18.0, "longitude": 88.0, "countries": ["IND"], "country_names": ["India"], "url": "u"}
    harness.fetchers["GDACS"] = SimpleNamespace(fetch_detailed=lambda: ([], {"alerts": [alert]}))
    assert harness.run() == 0
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    (item,) = harness.db.rows("desk_items")
    assert (item["id"], item["status"], item["severity_level"], item["last_known"]) == (
        "cyclone:GDACS-TC-9", "open", 4, True)
    second = [s for s in harness.db.rows("desk_item_snapshots") if s["run_id"] == 2]
    assert [(s["item_id"], s["last_known"]) for s in second] == [("cyclone:GDACS-TC-9", True)]


def _partial_gdacs(cause, wildfire_alerts=()):
    """gdacs.fetch_detailed() when its floods/cyclones query failed (since 29 Nov 2026): the
    wildfire query still ran, and the exception carries its result and both queries' parts."""
    import fetchers

    status = "timeout" if isinstance(cause, requests.exceptions.Timeout) else "error"
    parts = {"floods_cyclones": {"status": status, "features": 0, "duration_s": 125.0, "retried": 1,
                                 "error": str(cause)},
             "wildfires": {"status": "ok", "features": len(wildfire_alerts), "duration_s": 9.0, "retried": 0}}
    extras = {"alerts": list(wildfire_alerts), "wildfires_ok": True, "parts": parts}

    def fetch_detailed():
        raise fetchers.PartialFetch(cause, rows=[], extras=extras)
    return SimpleNamespace(fetch_detailed=fetch_detailed)


def test_a_failed_gdacs_query_is_in_the_run_record_with_the_one_that_answered(harness, caplog):
    harness.fetchers["GDACS"] = _partial_gdacs(requests.exceptions.HTTPError("400 Client Error: Bad Request"))
    assert harness.run() == 0                                  # a first failure: no alert
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "failed"                           # edition rules unchanged
    gdacs = run["sources"]["GDACS"]
    assert (gdacs["status"], gdacs["error"]) == ("error", "400 Client Error: Bad Request")
    assert {n: (p["status"], p["retried"], p.get("error")) for n, p in gdacs["parts"].items()} == {
        "floods_cyclones": ("error", 1, "400 Client Error: Bad Request"), "wildfires": ("ok", 0, None)}
    assert "GDACS: fetcher raised an exception — 400 Client Error: Bad Request" in caplog.messages


def test_a_gdacs_timeout_with_wildfires_kept_stays_soft(harness):
    harness.fetchers["GDACS"] = _partial_gdacs(requests.exceptions.ReadTimeout("read timed out"))
    assert harness.run() == 0
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok" and run["sources"]["GDACS"]["status"] == "timeout"
    assert run["sources"]["GDACS"]["parts"]["floods_cyclones"]["status"] == "timeout"


def test_a_partial_gdacs_failure_keeps_flood_and_cyclone_items_last_known(harness):
    # Only the wildfire query answered: its alerts never stand in for floods and cyclones.
    alert = {"id": "GDACS-TC-9", "eventtype": "TC", "eventid": 9, "name": "Tropical Cyclone NINE",
             "alertlevel": "Red", "alertscore": 3.0, "episodeid": 4, "episodealertlevel": "Red",
             "episodealertscore": 3.0, "severity": 180.0, "severity_text": "Very severe", "severity_unit": "km/h",
             "iscurrent": True, "fromdate": NOW_ISO, "todate": NOW_ISO, "datemodified": NOW_ISO,
             "latitude": 18.0, "longitude": 88.0, "countries": ["IND"], "country_names": ["India"], "url": "u"}
    wildfire = dict(alert, id="GDACS-WF-3", eventtype="WF", eventid=3, name="Forest fire 3", alertlevel="Orange",
                    episodealertlevel="Orange", severity=None, severity_text=None, severity_unit=None)
    harness.fetchers["GDACS"] = SimpleNamespace(fetch_detailed=lambda: ([], {"alerts": [alert]}))
    assert harness.run() == 0
    harness.fetchers["GDACS"] = _partial_gdacs(requests.exceptions.HTTPError("400 Client Error"), [wildfire])
    assert harness.run() == 0
    (item,) = harness.db.rows("desk_items")
    assert (item["id"], item["status"], item["severity_level"], item["last_known"]) == (
        "cyclone:GDACS-TC-9", "open", 4, True)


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
    assert harness.run() == 1
    run = harness.db.rows("pipeline_runs")[0]
    assert run["status"] == "ok" and run["sources"]["OPENAQ"]["status"] == "error"
    assert caplog.messages[-1] == "run: edition 1 ok (the desk is complete); alerting for: OpenAQ fetch"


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
    assert harness.run() == 1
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

def _alert_lines():
    import alert_log
    from pathlib import Path
    path = Path(alert_log.PATH)
    return [line.split(" ", 1)[1] for line in path.read_text().splitlines()] if path.exists() else []


def test_an_alert_the_run_decides_not_to_send_is_logged_as_suppressed(harness):
    # The OnFailure unit (notify_failure.py) never runs for it, so the run says so itself.
    harness.fetchers["GDACS"] = _gdacs_error()
    assert harness.run() == 0
    assert _alert_lines() == [
        'edition=1 outcome=suppressed delivery="-" reason="edition 1 failed (desk sources failed: GDACS); '
        'no alert: GDACS did not fail in the previous run"']
    assert harness.run() == 1                   # the second in a row alerts: notify_failure.py logs that one, not the run
    assert len(_alert_lines()) == 1


def test_a_dry_run_writes_no_audit_line(harness):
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

"""GDACS fetcher: the two queries, paging, de-duplication and category filtering.

The HTTP layer is replaced with a fake, so these tests make no network calls.
"""
from datetime import datetime, timedelta, timezone

import pytest
import requests

import config
import fetchers
from fetchers import gdacs

IN_INDIA = [78.0, 22.0]       # lon, lat
IN_INDONESIA = [110.0, -7.0]


def _gdacs_time(days_ago):
    # GDACS sends naive UTC timestamps
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def _feature(eventid, eventtype="FL", coords=IN_INDIA, alertlevel="Green",
             started_days_ago=5, iscurrent="true"):
    props = {
        "eventtype": eventtype,
        "eventid": eventid,
        "alertlevel": alertlevel,
        "eventname": f"{eventtype} {eventid}",
        "fromdate": _gdacs_time(started_days_ago),
        "todate": _gdacs_time(started_days_ago - 1),
        "country": "India",
        "url": {"report": "https://www.gdacs.org/report"},
    }
    if iscurrent is not None:
        props["iscurrent"] = iscurrent
    return {"geometry": {"type": "Point", "coordinates": coords}, "properties": props}


class FakeResponse:
    def __init__(self, status_code=200, features=None, text=""):
        self.status_code = status_code
        self._features = features
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        if self.status_code == 204:
            raise ValueError("204 has no body")
        return {"features": self._features}


class JsonResponse:
    def __init__(self, body, status_code=200):
        self.status_code, self._body = status_code, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._body


FC, WF = "TC;FL", "WF"   # the two queries' eventlist values
EQ = "EQ"                # the third query's, until 28 Nov 2026
TIMELINE_URL = "https://www.gdacs.org/gdacsapi/api/export/gettimeline?id=816527"


@pytest.fixture
def fake_api(monkeypatch):
    """Serve pages by query and pageNumber; record (eventlist, page) requests.

    pages: a list served to every query (each query keeps only its own
    types, as with an API that ignores the filter), or {eventlist: [pages]}.
    A page past the end is a 204; an exception in the list is raised. A page
    given as a list answers its requests in turn (the last one repeats).
    sleeps: the waits asked of time.sleep (none are slept).
    """
    state = {"pages": [], "requested": [], "calls": [], "storms": [], "event_data": None, "timeline": None,
             "sleeps": []}
    monkeypatch.setattr(gdacs.time, "sleep", state["sleeps"].append)

    def fake_get(source, url, params=None, **kwargs):
        if url != gdacs.ENDPOINT:   # a cyclone's record, then its timeline
            state["storms"].append((url, params))
            body = state["event_data"] if url == gdacs.EVENT_DATA_URL else state["timeline"]
            if isinstance(body, Exception):
                raise body
            return JsonResponse(body if body is not None else {})
        page, query = params["pageNumber"], params["eventlist"]
        state["requested"].append((query, page))
        state["calls"].append({"params": params, **kwargs})
        assert params["pageSize"] == gdacs.PAGE_SIZE
        pages = state["pages"].get(query, []) if isinstance(state["pages"], dict) else state["pages"]
        if page > len(pages):
            return FakeResponse(204)
        entry = pages[page - 1]
        if isinstance(entry, list):
            entry = entry.pop(0) if len(entry) > 1 else entry[0]
        if isinstance(entry, Exception):
            raise entry
        return entry

    monkeypatch.setattr(gdacs, "get_with_retry", fake_get)
    return state


def _full_page(start_id, coords=IN_INDONESIA, eventtype="FL"):
    return FakeResponse(200, [_feature(i, eventtype, coords=coords) for i in range(start_id, start_id + gdacs.PAGE_SIZE)])


def _pages(fake_api, query):
    return [p for q, p in fake_api["requested"] if q == query]


def test_follows_pages_until_short_page(fake_api):
    # Two full pages of Indonesian floods, then the India events on page 3.
    fake_api["pages"] = {FC: [
        _full_page(1),
        _full_page(101),
        FakeResponse(200, [_feature(900, "FL"), _feature(901, "TC")]),
    ]}
    events = gdacs.fetch()
    assert _pages(fake_api, FC) == [1, 2, 3]
    assert sorted(e["id"] for e in events) == ["GDACS-FL-900", "GDACS-TC-901"]


def test_stops_on_204_after_exactly_full_pages(fake_api):
    fake_api["pages"] = {FC: [_full_page(1, coords=IN_INDIA)]}
    events = gdacs.fetch()
    assert _pages(fake_api, FC) == [1, 2]
    assert len(events) == gdacs.PAGE_SIZE


def test_no_events_at_all_returns_empty(fake_api):
    fake_api["pages"] = []  # every first page is a 204
    rows, extras = gdacs.fetch_detailed()
    assert rows == [] and extras["alerts"] == [] and extras["wildfires_ok"] is True


def test_two_queries_in_order_with_eventlist(fake_api):
    gdacs.fetch()
    assert [q for q, _ in fake_api["requested"]] == [FC, WF]
    params = fake_api["calls"][0]["params"]
    assert "eventtypes" not in params                       # the API ignores it
    assert (params["country"], params["alertlevel"]) == ("IND", "Green;Orange;Red")


def test_every_page_uses_the_longer_gdacs_read_timeout(fake_api):
    fake_api["pages"] = {FC: [_full_page(1)]}
    gdacs.fetch()
    assert config.GDACS_READ_TIMEOUT_S == 90
    assert [c["timeout"] for c in fake_api["calls"]] == [(30, 90)] * 3    # FC pages 1-2, WF


def test_each_page_time_is_logged(fake_api, caplog):
    page = _full_page(1)
    page.elapsed = timedelta(seconds=7.25)
    fake_api["pages"] = {FC: [page]}
    with caplog.at_level("INFO", logger="fetchers.gdacs"):
        gdacs.fetch()
    lines = [r.getMessage() for r in caplog.records if " page " in r.getMessage()]
    assert lines[0].startswith("GDACS: floods/cyclones page 1: 100 features, ")
    assert lines[0].endswith(", last request 7.2 s")
    assert lines[1].startswith("GDACS: floods/cyclones page 2: no content, ")
    assert lines[2].startswith("GDACS: wildfires page 1: no content, ")


def test_wildfire_drought_and_quake_kept_out_of_events(fake_api):
    fake_api["pages"] = [FakeResponse(200, [
        _feature(1, "WF"), _feature(2, "DR"), _feature(3, "EQ"), _feature(4, "FL"),
    ])]
    assert [e["id"] for e in gdacs.fetch()] == ["GDACS-FL-4"]


def test_each_query_keeps_only_its_own_types(fake_api):
    # The API ignored the old `eventtypes` filter; if it ignores eventlist too,
    # quakes must not reach the alerts or events, and wildfires must not reach events.
    fake_api["pages"] = [FakeResponse(200, [_india(1, "TC"), _india(2, "WF"), _india(3, "EQ"), _india(4, "DR")])]
    rows, extras = gdacs.fetch_detailed()
    assert sorted(a["id"] for a in extras["alerts"]) == ["GDACS-TC-1", "GDACS-WF-2"]
    assert [r["id"] for r in rows] == ["GDACS-TC-1"]
    assert {n: p["features"] for n, p in extras["parts"].items() if n != "tracks"} == {
        "floods_cyclones": 1, "wildfires": 1}


def test_earthquakes_are_not_fetched(fake_api):
    # Since 28 Nov 2026: USGS levels the desk's quakes, and nothing read GDACS's (events only).
    fake_api["pages"] = {FC: [FakeResponse(200, [_india(1, "FL")])], EQ: [FakeResponse(200, [_feature(3, "EQ")])]}
    rows, extras = gdacs.fetch_detailed()
    assert EQ not in {q for q, _ in fake_api["requested"]}
    assert [r["id"] for r in rows] == ["GDACS-FL-1"]
    assert set(extras["parts"]) == {"floods_cyclones", "wildfires"}


def test_duplicate_event_across_pages_returned_once(fake_api):
    # Results shifted between page requests: the last row of page 1 reappears
    # on page 2. The later copy wins.
    page1 = _full_page(1, coords=IN_INDIA)
    page2 = FakeResponse(200, [_feature(gdacs.PAGE_SIZE, alertlevel="Orange")])
    fake_api["pages"] = {FC: [page1, page2]}
    events = gdacs.fetch()
    ids = [e["id"] for e in events]
    assert len(ids) == len(set(ids)) == gdacs.PAGE_SIZE
    dup = next(e for e in events if e["id"] == f"GDACS-FL-{gdacs.PAGE_SIZE}")
    assert dup["severity"] == "high"


def test_floods_cyclones_failure_still_runs_wildfires_and_keeps_them(fake_api):
    # Edition 119 (29 Nov 2026): floods/cyclones answered 400 twice, the fetch raised, the
    # wildfire query never ran and the run record kept no parts at all.
    fake_api["pages"] = {FC: [[FakeResponse(400), FakeResponse(400)]], WF: [FakeResponse(200, [_india(2, "WF")])]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    assert fake_api["requested"] == [(FC, 1), (FC, 1), (WF, 1)]
    failed = raised.value
    assert str(failed.cause) == "HTTP 400" and str(failed) == "HTTP 400"   # GDACS failed for the run
    assert failed.rows == []                                               # events rows are floods/cyclones only
    assert [a["id"] for a in failed.extras["alerts"]] == ["GDACS-WF-2"] and failed.extras["wildfires_ok"] is True
    fc, wf = failed.extras["parts"]["floods_cyclones"], failed.extras["parts"]["wildfires"]
    assert (fc["status"], fc["features"], fc["retried"], fc["error"]) == ("error", 0, 1, "HTTP 400")
    assert (wf["status"], wf["features"], wf["retried"]) == ("ok", 1, 0) and "error" not in wf


def test_a_failed_floods_cyclones_query_keeps_none_of_its_pages(fake_api):
    # All or nothing: page 1 answered, page 2 failed after its retry.
    fake_api["pages"] = {FC: [_full_page(1, coords=IN_INDIA), FakeResponse(500)]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    assert fake_api["requested"] == [(FC, 1), (FC, 2), (FC, 2), (WF, 1)]
    assert raised.value.rows == [] and raised.value.extras["alerts"] == []
    assert raised.value.extras["parts"]["floods_cyclones"]["features"] == 0


def test_both_queries_failing_records_both(fake_api):
    fake_api["pages"] = {FC: [[FakeResponse(503), FakeResponse(400)]], WF: [[FakeResponse(500), FakeResponse(502)]]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    extras = raised.value.extras
    assert extras["alerts"] == [] and extras["wildfires_ok"] is False
    assert {n: (p["status"], p["retried"], p["error"]) for n, p in extras["parts"].items()} == {
        "floods_cyclones": ("error", 1, "HTTP 400"), "wildfires": ("error", 1, "HTTP 502")}


def test_floods_cyclones_timeout_stays_a_timeout_and_wildfires_still_run(fake_api):
    # pipeline._run_fetcher treats a GDACS timeout as soft (not a run failure).
    fake_api["pages"] = {FC: [requests.exceptions.ReadTimeout("read timed out")],
                         WF: [FakeResponse(200, [_india(2, "WF")])]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    assert isinstance(raised.value.cause, requests.exceptions.Timeout)
    # No retry of its own: get_with_retry already gave the timeout its three tries of up to 90 s.
    assert _pages(fake_api, FC) == [1] and fake_api["sleeps"] == []
    assert _pages(fake_api, WF) == [1] and [a["id"] for a in raised.value.extras["alerts"]] == ["GDACS-WF-2"]
    fc = raised.value.extras["parts"]["floods_cyclones"]
    assert (fc["status"], fc["retried"], fc["error"]) == ("timeout", 0, "read timed out")


def test_fetch_alone_raises_the_queries_own_error(fake_api):
    # fetch() (events rows only, used by backfill.py) has no use for the partial result.
    fake_api["pages"] = {FC: [[FakeResponse(400), FakeResponse(400)]]}
    with pytest.raises(RuntimeError, match="HTTP 400"):
        gdacs.fetch()


def test_an_http_error_retry_waits_a_minute(fake_api):
    # 10 s until 29 Nov 2026: the retry in edition 119 met the same 400 (GDACS's pool still full).
    fake_api["pages"] = {FC: [[FakeResponse(400), FakeResponse(200, [_india(1, "FL")])]]}
    gdacs.fetch_detailed()
    assert fake_api["sleeps"] == [60]
    assert config.GDACS_HTTP_RETRY_WAIT_S == 60


def test_floods_cyclones_retries_an_http_error_once(fake_api, caplog):
    # Edition 114 (27 Nov 2026): two read timeouts, then a 400, and the run lost GDACS;
    # the next run's query was fine.
    fake_api["pages"] = {FC: [[FakeResponse(400), FakeResponse(200, [_india(1, "TC")])]]}
    with caplog.at_level("INFO", logger="fetchers.gdacs"):
        rows, extras = gdacs.fetch_detailed()
    assert [a["id"] for a in extras["alerts"]] == ["GDACS-TC-1"]
    assert _pages(fake_api, FC) == [1, 1]
    first, retry = fake_api["calls"][0], fake_api["calls"][1]
    assert retry["params"] == first["params"] and retry["timeout"] == first["timeout"]
    assert retry["timeout_retries"] == 0 and "timeout_retries" not in first   # the retry is one request
    assert fake_api["sleeps"] == [config.GDACS_HTTP_RETRY_WAIT_S]
    fc = extras["parts"]["floods_cyclones"]
    assert (fc["status"], fc["features"], fc["retried"]) == ("ok", 1, 1)
    assert f"floods/cyclones page 1: HTTP 400, retrying once in {config.GDACS_HTTP_RETRY_WAIT_S} s" in caplog.text
    assert "floods/cyclones page 1: the retry answered HTTP 200" in caplog.text


def test_floods_cyclones_fails_when_the_retry_fails_too(fake_api):
    fake_api["pages"] = {FC: [[FakeResponse(503), FakeResponse(400)]]}
    with pytest.raises(fetchers.PartialFetch, match="HTTP 400"):
        gdacs.fetch_detailed()
    assert fake_api["requested"] == [(FC, 1), (FC, 1), (WF, 1)]   # one retry; wildfires still asked


def test_floods_cyclones_retry_that_times_out_fails_on_the_http_error(fake_api, caplog):
    # A GDACS timeout is soft (pipeline.SOFT_TIMEOUT_SOURCES, the edition stays ok); an HTTP error
    # fails the edition. The retry can only help: if it times out, GDACS fails on the 500 as before.
    fake_api["pages"] = {FC: [[FakeResponse(500), requests.exceptions.ReadTimeout("read timed out")]]}
    with pytest.raises(fetchers.PartialFetch, match="HTTP 500") as raised:
        gdacs.fetch_detailed()
    assert not isinstance(raised.value.cause, requests.exceptions.Timeout)   # an error, not a soft timeout
    assert _pages(fake_api, FC) == [1, 1]                  # no tries after the retry
    assert "floods/cyclones page 1: the retry failed too — read timed out" in caplog.text


def test_wildfires_retry_an_http_error_once(fake_api, caplog):
    # Edition 116 (28 Nov 2026, 02:30 IST): the wildfire query got a 400 (GDACS's own
    # database pool timing out), so fire items kept their last known alerts.
    fake_api["pages"] = {FC: [FakeResponse(200, [_india(1, "TC")])],
                         WF: [[FakeResponse(400), FakeResponse(200, [_india(2, "WF")])]]}
    with caplog.at_level("INFO", logger="fetchers.gdacs"):
        rows, extras = gdacs.fetch_detailed()
    assert extras["wildfires_ok"] is True
    assert sorted(a["id"] for a in extras["alerts"]) == ["GDACS-TC-1", "GDACS-WF-2"]
    assert _pages(fake_api, WF) == [1, 1]
    first, retry = [c for c in fake_api["calls"] if c["params"]["eventlist"] == WF]
    assert retry["params"] == first["params"] and retry["timeout"] == first["timeout"]
    assert retry["timeout_retries"] == 0 and "timeout_retries" not in first   # the retry is one request
    assert fake_api["sleeps"] == [config.GDACS_HTTP_RETRY_WAIT_S]
    wf, fc = extras["parts"]["wildfires"], extras["parts"]["floods_cyclones"]
    assert (wf["status"], wf["features"], wf["retried"]) == ("ok", 1, 1)
    assert fc["retried"] == 0
    assert f"wildfires page 1: HTTP 400, retrying once in {config.GDACS_HTTP_RETRY_WAIT_S} s" in caplog.text
    assert "wildfires page 1: the retry answered HTTP 200" in caplog.text


def test_wildfires_fail_softly_when_the_retry_fails_too(fake_api):
    fake_api["pages"] = {FC: [FakeResponse(200, [_india(1, "TC")])], WF: [[FakeResponse(503), FakeResponse(400)]]}
    rows, extras = gdacs.fetch_detailed()                 # no raise: GDACS stays ok for the run
    assert [a["id"] for a in extras["alerts"]] == ["GDACS-TC-1"] and extras["wildfires_ok"] is False
    assert _pages(fake_api, WF) == [1, 1]
    wf = extras["parts"]["wildfires"]
    assert (wf["status"], wf["error"], wf["retried"]) == ("error", "HTTP 400", 1)


def test_wildfire_retry_that_times_out_fails_on_the_http_error(fake_api, caplog):
    fake_api["pages"] = {WF: [[FakeResponse(500), requests.exceptions.ReadTimeout("read timed out")]]}
    rows, extras = gdacs.fetch_detailed()
    assert _pages(fake_api, WF) == [1, 1]                  # no tries after the retry
    wf = extras["parts"]["wildfires"]
    assert (wf["status"], wf["error"], wf["retried"]) == ("error", "HTTP 500", 1)
    assert "wildfires page 1: the retry failed too — read timed out" in caplog.text


def test_wildfire_timeout_gets_no_retry_of_its_own(fake_api):
    fake_api["pages"] = {WF: [requests.exceptions.ReadTimeout("read timed out")]}
    rows, extras = gdacs.fetch_detailed()
    assert _pages(fake_api, WF) == [1] and fake_api["sleeps"] == []
    wf = extras["parts"]["wildfires"]
    assert (wf["status"], wf["retried"]) == ("timeout", 0)


def test_each_query_retries_once_on_its_own(fake_api):
    # One retry per query, not per run: floods/cyclones' retry doesn't use up the wildfires'.
    fake_api["pages"] = {FC: [[FakeResponse(400), FakeResponse(200, [_india(1, "FL")])]],
                         WF: [[FakeResponse(400), FakeResponse(200, [_india(2, "WF")])]]}
    rows, extras = gdacs.fetch_detailed()
    assert (_pages(fake_api, FC), _pages(fake_api, WF)) == ([1, 1], [1, 1])
    assert fake_api["sleeps"] == [config.GDACS_HTTP_RETRY_WAIT_S] * 2
    assert {n: p["retried"] for n, p in extras["parts"].items()} == {"floods_cyclones": 1, "wildfires": 1}


def _india(i, kind):
    f = _feature(i, kind)
    f["properties"]["affectedcountries"] = [{"iso3": "IND", "countryname": "India"}]
    return f


def test_wildfire_failure_keeps_flood_and_cyclone_alerts(fake_api):
    # Page 6 of the old single query answered 400 (No. 10, the 28 Oct dry run). Page 2
    # here answers 400 to its request and to the retry; page 1's fires aren't used.
    fake_api["pages"] = {FC: [FakeResponse(200, [_india(1, "TC")])],
                         WF: [_full_page(1, eventtype="WF"), FakeResponse(400)]}
    rows, extras = gdacs.fetch_detailed()
    assert [a["id"] for a in extras["alerts"]] == ["GDACS-TC-1"] and extras["wildfires_ok"] is False
    assert [r["id"] for r in rows] == ["GDACS-TC-1"]
    assert _pages(fake_api, WF) == [1, 2, 2]
    wf = extras["parts"]["wildfires"]
    assert (wf["status"], wf["error"], wf["retried"]) == ("error", "HTTP 400", 1)


def test_page_guard_stops_runaway_paging(fake_api, monkeypatch):
    monkeypatch.setattr(gdacs, "MAX_PAGES", 3)
    fake_api["pages"] = {FC: [_full_page(i * 100 + 1) for i in range(10)]}
    gdacs.fetch()
    assert _pages(fake_api, FC) == [1, 2, 3]


def _only_event(fake_api, **feature_kwargs):
    fake_api["pages"] = [FakeResponse(200, [_feature(1, **feature_kwargs)])]
    (event,) = gdacs.fetch()
    return event


def test_iscurrent_false_closes_event(fake_api):
    event = _only_event(fake_api, iscurrent="false")
    assert event["status"] == "closed"
    assert event["closed_at"] == gdacs._parse_dt(event["raw"]["todate"])


def test_iscurrent_true_keeps_event_open(fake_api):
    event = _only_event(fake_api, iscurrent="true")
    assert (event["status"], event["closed_at"]) == ("open", None)


def test_iscurrent_accepts_json_booleans(fake_api):
    assert _only_event(fake_api, iscurrent=False)["status"] == "closed"


def test_without_iscurrent_falls_back_to_isfinal_and_todate(fake_api):
    feature = _feature(1, iscurrent=None)
    feature["properties"]["isfinal"] = True  # todate is in the past
    fake_api["pages"] = [FakeResponse(200, [feature])]
    assert gdacs.fetch()[0]["status"] == "closed"

    fake_api["pages"] = [FakeResponse(200, [_feature(1, iscurrent=None)])]
    assert gdacs.fetch()[0]["status"] == "open"


def test_skips_events_that_started_before_retention_window(fake_api):
    fake_api["pages"] = [FakeResponse(200, [
        _feature(1, started_days_ago=gdacs.SHORT_RETENTION_DAYS + 1),
        _feature(2, started_days_ago=gdacs.SHORT_RETENTION_DAYS - 1),
    ])]
    assert [e["id"] for e in gdacs.fetch()] == ["GDACS-FL-2"]


def test_unparseable_start_date_is_not_skipped(fake_api):
    feature = _feature(1)
    feature["properties"]["fromdate"] = "not a date"
    fake_api["pages"] = [FakeResponse(200, [feature])]
    assert [e["id"] for e in gdacs.fetch()] == ["GDACS-FL-1"]


# --- a cyclone's track (the event record's timeline) ---------------------------------

def _timeline_item(advisory, when, lat, lon, wind_ms, status, actual=True):
    return {"advisory_number": str(advisory), "advisory_datetime": when, "actual": str(actual),
            "latitude": str(lat), "longitude": str(lon), "wind_speed": str(wind_ms),
            "storm_status": [status, status]}


def _serve_track(fake_api):
    fake_api["event_data"] = {"properties": {"impacts": [{"source": "JTWC", "resource": {
        "timeline": TIMELINE_URL, "buffer39": "https://www.gdacs.org/gdacsapi/api/export/getimpact?id=1"}}]}}
    fake_api["timeline"] = {"channel": {"item": [   # ARNAB-26's last advisories, out of order
        _timeline_item(10, "28 Oct 2026 06:00", 16.4, 81.8, 28.292, "Tropical Storm"),
        _timeline_item(7, "27 Oct 2026 12:00", 16.3, 82.7, 61.728, "Hurricane/Typhoon > 74 mph"),
        _timeline_item(10, "28 Oct 2026 18:00", 17.8, 81.9, 23.148, "Tropical Storm", actual=False),
    ]}}


def test_current_cyclone_gets_its_observed_track_from_the_timeline(fake_api):
    _serve_track(fake_api)
    fake_api["pages"] = {FC: [FakeResponse(200, [_india(1, "TC")])]}
    _, extras = gdacs.fetch_detailed()
    (alert,) = extras["alerts"]
    assert alert["track"] == [   # oldest first, forecast points left out, m/s -> km/h
        {"at": "2026-10-27T12:00:00+00:00", "latitude": 16.3, "longitude": 82.7, "wind_kmh": 222,
         "storm_status": "Hurricane/Typhoon > 74 mph"},
        {"at": "2026-10-28T06:00:00+00:00", "latitude": 16.4, "longitude": 81.8, "wind_kmh": 102,
         "storm_status": "Tropical Storm"},
    ]
    assert fake_api["storms"] == [(gdacs.EVENT_DATA_URL, {"eventtype": "TC", "eventid": 1}), (TIMELINE_URL, None)]
    assert {k: extras["parts"]["tracks"][k] for k in ("status", "features")} == {"status": "ok", "features": 1}


def test_track_failure_keeps_the_alert_and_never_fails_the_fetch(fake_api):
    fake_api["event_data"] = requests.exceptions.Timeout("slow")
    fake_api["pages"] = {FC: [FakeResponse(200, [_india(1, "TC")])]}
    rows, extras = gdacs.fetch_detailed()
    (alert,) = extras["alerts"]
    assert "track" not in alert and [r["id"] for r in rows] == ["GDACS-TC-1"]
    assert extras["parts"]["tracks"]["status"] == "error" and "slow" in extras["parts"]["tracks"]["error"]
    fake_api["event_data"] = {"properties": {"impacts": []}}   # a record without a timeline
    assert gdacs.fetch_detailed()[1]["parts"]["tracks"]["status"] == "error"


def test_no_track_request_for_floods_or_finished_cyclones(fake_api):
    _serve_track(fake_api)
    finished = _india(2, "TC")
    finished["properties"]["iscurrent"] = "false"
    fake_api["pages"] = {FC: [FakeResponse(200, [_india(1, "FL"), finished])]}
    _, extras = gdacs.fetch_detailed()
    assert fake_api["storms"] == [] and "tracks" not in extras["parts"]


# --- what GDACS answered (parts.<query>.http_errors, since 18 Dec 2026) -------------------------------------

POOL_BODY = '{"message": "The database pool timed out waiting for a connection"}'


def _request_url_for(eventlist, page=1):
    # The request as the log showed it for edition 175 (17 Dec 2026), whatever the dates.
    params = gdacs._build_params()
    return (f"https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH?fromDate={params['fromDate']}"
            f"&toDate={params['toDate']}&alertlevel=Green%3BOrange%3BRed&country=IND"
            f"&eventlist={eventlist.replace(';', '%3B')}&pageSize=100&pageNumber={page}")


def test_a_failed_query_records_the_url_status_and_start_of_the_body(fake_api):
    fake_api["pages"] = {FC: [[FakeResponse(400, text=POOL_BODY), FakeResponse(400, text=POOL_BODY)]], WF: [FakeResponse(200, [])]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    fc = raised.value.extras["parts"]["floods_cyclones"]
    assert fc["url"] == _request_url_for(FC)
    assert [(e["page"], e["attempt"], e["status"], e["url"], e["body"]) for e in fc["http_errors"]] == [
        (1, 1, 400, _request_url_for(FC), POOL_BODY), (1, 2, 400, _request_url_for(FC), POOL_BODY)]
    assert all(isinstance(e["took_s"], float) for e in fc["http_errors"])
    assert "http_errors" not in raised.value.extras["parts"]["wildfires"]


def test_an_error_the_retry_got_past_is_recorded_too(fake_api):
    # 13 Dec 2026 (edition 162): 400, then 200 for the same request a minute later. The query is ok,
    # and this is the record that says what the 400 was.
    fake_api["pages"] = {FC: [[FakeResponse(400, text=POOL_BODY), FakeResponse(200, [_india(1, "FL")])]]}
    _, extras = gdacs.fetch_detailed()
    fc = extras["parts"]["floods_cyclones"]
    assert (fc["status"], fc["retried"]) == ("ok", 1) and "error" not in fc and "url" not in fc
    assert [(e["attempt"], e["status"], e["body"]) for e in fc["http_errors"]] == [(1, 400, POOL_BODY)]


def test_a_clean_query_has_no_error_record(fake_api):
    fake_api["pages"] = [FakeResponse(200, [_india(1, "FL")])]
    _, extras = gdacs.fetch_detailed()
    for part in (extras["parts"]["floods_cyclones"], extras["parts"]["wildfires"]):
        assert "http_errors" not in part and "url" not in part


def test_only_the_first_500_characters_of_the_body_are_kept(fake_api):
    fake_api["pages"] = {FC: [[FakeResponse(500, text="x" * 900), FakeResponse(500, text="y" * 900)]]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    bodies = [e["body"] for e in raised.value.extras["parts"]["floods_cyclones"]["http_errors"]]
    assert bodies == ["x" * 500, "y" * 500]


def test_the_page_of_a_later_failure_is_recorded(fake_api):
    fake_api["pages"] = {FC: [_full_page(1, coords=IN_INDIA), [FakeResponse(503), FakeResponse(503, text="busy")]]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    errors = raised.value.extras["parts"]["floods_cyclones"]["http_errors"]
    assert [(e["page"], e["attempt"], e["status"]) for e in errors] == [(2, 1, 503), (2, 2, 503)]
    assert errors[0]["url"].endswith("pageNumber=2") and raised.value.extras["parts"]["floods_cyclones"]["url"].endswith("pageNumber=2")


def test_a_timeout_records_the_request_it_was_waiting_on(fake_api):
    fake_api["pages"] = {FC: [requests.exceptions.ReadTimeout("read timed out")]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    fc = raised.value.extras["parts"]["floods_cyclones"]
    assert fc["status"] == "timeout" and fc["url"] == _request_url_for(FC) and "http_errors" not in fc


def test_a_200_that_is_not_json_keeps_the_start_of_what_it_said(fake_api):
    class NotJson(FakeResponse):
        def json(self):
            raise requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0)
    fake_api["pages"] = {FC: [NotJson(200, text="<html>maintenance</html>")]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    errors = raised.value.extras["parts"]["floods_cyclones"]["http_errors"]
    assert [(e["status"], e["body"]) for e in errors] == [(200, "<html>maintenance</html>")]


def test_a_real_requests_response_gives_its_url_and_body(fake_api, monkeypatch):
    # The fakes above stand in for requests.Response; check the attributes the record reads on a real one.
    def real(status, body):
        r = requests.Response()
        r.status_code, r._content, r.url = status, body.encode(), _request_url_for(FC)
        return r
    fake_api["pages"] = {FC: [[real(400, POOL_BODY), real(400, POOL_BODY)]]}
    with pytest.raises(fetchers.PartialFetch) as raised:
        gdacs.fetch_detailed()
    first = raised.value.extras["parts"]["floods_cyclones"]["http_errors"][0]
    assert (first["status"], first["url"], first["body"]) == (400, _request_url_for(FC), POOL_BODY)


def test_the_error_body_is_logged_too(fake_api, caplog):
    fake_api["pages"] = {FC: [[FakeResponse(400, text=POOL_BODY), FakeResponse(200, [])]]}
    gdacs.fetch_detailed()
    assert "floods/cyclones page 1: HTTP 400 after" in caplog.text and "database pool timed out" in caplog.text

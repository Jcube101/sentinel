"""_check_staleness: FIRMS isn't stored in events (since 29 Oct 2026), so its age is
that of its newest observation on its sources row; the others still read events."""
from datetime import datetime, timedelta, timezone

import pipeline
from tests.fakes import FakeSupabase

NOW = datetime.now(timezone.utc)
FETCHED = {"FIRMS": True, "GDACS": True, "USGS": True, "OpenAQ": True}


def _ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


def _db(firms_newest, usgs_started=None):
    events = [{"id": "EONET-1", "source": "EONET", "started_at": _ago(days=40)},
              {"id": "GDACS-1", "source": "GDACS", "started_at": _ago(days=3)},
              {"id": "USGS-1", "source": "USGS", "started_at": usgs_started or _ago(days=1)}]
    return FakeSupabase({"sources": [{"id": "FIRMS", "newest_observation_at": firms_newest}],
                         "events": events, "aqi_readings": [{"id": 1, "recorded_at": _ago(hours=2)}]})


def _alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(pipeline.notify, "send_alert", lambda subject, body: sent.append(subject))
    return sent


def test_eonet_is_not_checked_any_more(monkeypatch):
    # Not read since 17 Nov 2026: no EONET rows at all must not alert "never ingested".
    db = _db(_ago(hours=6))
    db.tables["events"] = [r for r in db.rows("events") if r["source"] != "EONET"]
    sent = _alerts(monkeypatch)
    pipeline._check_staleness(db, FETCHED)
    assert sent == []


def test_fresh_firms_from_its_sources_row_with_no_firms_rows_in_events(monkeypatch):
    sent = _alerts(monkeypatch)
    pipeline._check_staleness(_db(_ago(hours=6)), FETCHED)
    assert sent == []


def test_stale_firms_alerts(monkeypatch):
    sent = _alerts(monkeypatch)
    pipeline._check_staleness(_db(_ago(days=3)), FETCHED)
    assert sent == ["Sentinel: FIRMS data is stale"]


def test_firms_without_an_observation_alerts(monkeypatch):
    sent = _alerts(monkeypatch)
    pipeline._check_staleness(_db(None), FETCHED)
    assert sent == ["Sentinel: FIRMS has never ingested any rows"]


def test_usgs_still_reads_events(monkeypatch):
    sent = _alerts(monkeypatch)
    pipeline._check_staleness(_db(_ago(hours=6), usgs_started=_ago(days=8)), FETCHED)
    assert sent == ["Sentinel: USGS data is stale"]


def _without(db, source):
    db.tables["events"] = [r for r in db.rows("events") if r["source"] != source]
    return db


def test_gdacs_with_no_rows_left_is_not_alerted(monkeypatch, caplog):
    # Since 28 Nov 2026 GDACS writes only floods and cyclones in the India box (no
    # quakes), so the 60-day cleanup can empty its rows in a quiet stretch.
    sent = _alerts(monkeypatch)
    with caplog.at_level("INFO", logger="pipeline"):
        pipeline._check_staleness(_without(_db(_ago(hours=6)), "GDACS"), FETCHED)
    assert sent == []
    assert "staleness: GDACS: events table has zero rows (event-driven source, not alerted)" in caplog.text


def test_usgs_with_no_rows_still_alerts(monkeypatch):
    sent = _alerts(monkeypatch)
    pipeline._check_staleness(_without(_db(_ago(hours=6)), "USGS"), FETCHED)
    assert sent == ["Sentinel: USGS has never ingested any rows"]

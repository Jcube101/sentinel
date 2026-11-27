"""fetchers.usgs: the query window.

The request goes to a fake USGS that filters by time as the FDSN service does (a time
without a zone is UTC, a date alone is 00:00), so these tests make no network calls.
"""
from datetime import datetime, timedelta, timezone

import pytest

from fetchers import usgs

# Edition 116's run time (Sat 28 Nov, 02:30 IST); its endtime=2026-11-27 dropped 27 Nov.
NOW = datetime(2026, 11, 27, 21, 0, 2, tzinfo=timezone.utc)


def _quake(qid: str, at: datetime) -> dict:
    return {
        "id": qid,
        "properties": {"mag": 4.6, "magType": "mb", "time": int(at.timestamp() * 1000),
                       "place": "Test place", "status": "automatic"},
        "geometry": {"type": "Point", "coordinates": [88.2, 27.7, 10.0]},
    }


QUAKES = [
    _quake("today", datetime(2026, 11, 27, 12, 48, tzinfo=timezone.utc)),      # earlier today, UTC
    _quake("just_now", NOW - timedelta(minutes=20)),
    _quake("yesterday", datetime(2026, 11, 26, 19, 33, tzinfo=timezone.utc)),
    _quake("too_old", NOW - timedelta(days=95)),
]


def _fdsn_time(value: str) -> datetime:
    t = datetime.fromisoformat(value)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


@pytest.fixture
def fake_usgs(monkeypatch):
    """Freezes the clock at NOW and answers with QUAKES inside the requested window."""
    seen = {}

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW if tz else NOW.replace(tzinfo=None)

    class Resp:
        def __init__(self, features):
            self._features = features

        def raise_for_status(self):
            pass

        def json(self):
            return {"features": self._features}

    def fake_get(source, url, *, params, **kwargs):
        seen["params"] = params
        start, end = _fdsn_time(params["starttime"]), _fdsn_time(params["endtime"])
        return Resp([q for q in QUAKES
                     if start <= datetime.fromtimestamp(q["properties"]["time"] / 1000, timezone.utc) <= end])

    monkeypatch.setattr(usgs, "datetime", Frozen)
    monkeypatch.setattr(usgs, "get_with_retry", fake_get)
    return seen


def test_a_quake_from_earlier_today_utc_is_fetched(fake_usgs, caplog):
    caplog.set_level("INFO", logger="fetchers.usgs")
    ids = {e["external_id"] for e in usgs.fetch()}
    assert ids == {"today", "just_now", "yesterday"}
    assert fake_usgs["params"]["endtime"] == "2026-11-27T21:00:02"
    assert "starttime=2026-08-29 endtime=2026-11-27T21:00:02" in caplog.text


def test_starttime_stays_a_date_90_days_back(fake_usgs):
    usgs.fetch()
    assert fake_usgs["params"]["starttime"] == "2026-08-29"


def test_explicit_dates_pass_through_for_backfill():
    params = usgs._build_params("2026-01-01", "2026-04-01")
    assert (params["starttime"], params["endtime"]) == ("2026-01-01", "2026-04-01")

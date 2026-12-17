"""Test-wide guards."""
import pytest

import alert_log
import archive
import config
import datagov
import notify


@pytest.fixture(autouse=True)
def no_real_archive(monkeypatch, tmp_path):
    """No test writes the Pi's sentinel_archive.db: archive.py gets a temporary file."""
    monkeypatch.setattr(archive, "DB_PATH", str(tmp_path / "archive.db"))


@pytest.fixture(autouse=True)
def no_real_data_gov_in(monkeypatch):
    """No test reaches data.gov.in: the configured key is dropped (so the air
    stage takes the OpenAQ fallback unless a test passes its own feed), and
    an accidental real request fails at once instead of waiting on the API."""
    monkeypatch.setattr(config, "DATA_GOV_IN_API_KEY", None)

    def blocked(*args, **kwargs):
        raise AssertionError("tests must not call data.gov.in; pass get= or feed=")

    monkeypatch.setattr(datagov.requests, "get", blocked, raising=False)


@pytest.fixture(autouse=True)
def no_real_alerts(monkeypatch, tmp_path):
    """No test sends a real alert or writes the Pi's logs/alerts.log: the webhook is unset (a test
    that wants one sets it and fakes requests.post) and the alert log is a temporary file."""
    monkeypatch.setattr(notify, "NOTIFY_WEBHOOK_URL", "")
    monkeypatch.setattr(alert_log, "PATH", str(tmp_path / "alerts.log"))
    monkeypatch.setattr(alert_log, "current_edition", None)

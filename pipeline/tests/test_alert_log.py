"""The alert audit trail: logs/alerts.log gets one line per alert, sent or not (alert_log.py)."""
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import alert_log
import notify
import notify_failure

SECRET_URL = "https://n8n.example.org/webhook/3f9a-very-secret-path"
NOW = datetime(2026, 12, 17, 20, 33, 4, tzinfo=timezone.utc)


def _lines():
    path = Path(alert_log.PATH)
    return path.read_text().splitlines() if path.exists() else []


def _after_time(line):
    """The line without its time stamp (the time is the test's moment, not a fixed one)."""
    stamp, rest = line.split(" ", 1)
    assert stamp.endswith("Z") and datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    return rest


def test_a_line_has_utc_time_edition_outcome_delivery_and_reason():
    alert_log.record(outcome="sent", delivery="HTTP 200", reason="edition 175 failed (desk sources failed: GDACS)",
                     edition=175, now=NOW)
    assert _lines() == ['2026-12-17T20:33:04Z edition=175 outcome=sent delivery="HTTP 200" '
                        'reason="edition 175 failed (desk sources failed: GDACS)"']


def test_a_line_is_one_line_whatever_the_reason_says():
    alert_log.record(outcome="failed", reason='two\nlines "quoted"', now=NOW)
    alert_log.record(outcome="failed", reason="x" * 2000, now=NOW)
    lines = _lines()
    assert len(lines) == 2 and 'reason="two lines \\"quoted\\""' in lines[0]
    assert len(lines[1]) < 400 and "edition=-" in lines[1] and 'delivery="-"' in lines[1]


def test_the_edition_defaults_to_the_running_pipelines(monkeypatch):
    monkeypatch.setattr(alert_log, "current_edition", 176)
    alert_log.record(outcome="suppressed", reason="r", now=NOW)
    alert_log.record(outcome="suppressed", reason="r", edition=3, now=NOW)
    assert [l.split()[1] for l in _lines()] == ["edition=176", "edition=3"]


def test_the_file_is_capped_by_rotation(monkeypatch):
    monkeypatch.setattr(alert_log, "MAX_BYTES", 600)
    for i in range(60):
        alert_log.record(outcome="sent", delivery="HTTP 200", reason=f"alert number {i}", edition=i, now=NOW)
    names = sorted(os.listdir(os.path.dirname(alert_log.PATH)))
    assert names == ["alerts.log", "alerts.log.1", "alerts.log.2", "alerts.log.3"]   # BACKUPS = 3, no .4
    assert all(os.path.getsize(os.path.join(os.path.dirname(alert_log.PATH), n)) <= 600 for n in names)
    assert "alert number 59" in _lines()[-1]                                          # the newest is in the live file


def test_a_log_that_cannot_be_written_never_stops_the_alert(monkeypatch, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    monkeypatch.setattr(alert_log, "PATH", str(blocker / "logs" / "alerts.log"))   # a "directory" that is a file
    alert_log.record(outcome="sent", reason="r")                                      # does not raise


# --- send_alert: the delivery result ------------------------------------------------------

def _post(monkeypatch, result):
    monkeypatch.setattr(notify, "NOTIFY_WEBHOOK_URL", SECRET_URL)

    def post(url, json=None, timeout=None):
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(notify.requests, "post", post)


class Answer:
    def __init__(self, status):
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            err = requests.exceptions.HTTPError(f"{self.status_code} for url: {SECRET_URL}")
            err.response = self
            raise err


def test_a_delivered_alert_is_logged_as_sent(monkeypatch):
    _post(monkeypatch, Answer(200))
    assert notify.send_alert("Sentinel: USGS data is stale", "body", edition=9) is True
    assert [_after_time(l) for l in _lines()] == [
        'edition=9 outcome=sent delivery="HTTP 200" reason="Sentinel: USGS data is stale"']


def test_a_webhook_that_answers_an_error_is_logged_as_failed_with_its_status(monkeypatch):
    _post(monkeypatch, Answer(502))
    assert notify.send_alert("s", "b", reason="why") is False
    assert _after_time(_lines()[0]) == 'edition=- outcome=failed delivery="HTTP 502" reason="why"'


def test_a_webhook_that_cannot_be_reached_is_logged_as_failed_without_its_url(monkeypatch):
    _post(monkeypatch, requests.exceptions.ConnectionError(f"Max retries exceeded with url: {SECRET_URL}"))
    assert notify.send_alert("s", "b") is False
    assert 'outcome=failed delivery="ConnectionError"' in _lines()[0]
    assert "secret" not in "\n".join(_lines())                                        # the URL is a secret


def test_no_webhook_configured_is_logged_as_failed():
    assert notify.send_alert("s", "b") is False                                        # conftest unsets the URL
    assert 'outcome=failed delivery="not configured"' in _lines()[0]


# --- notify_failure.py: which run, and why ------------------------------------------------

START = "ExecMainStartTimestamp=Thu 2026-12-17 20:30:01 IST\nResult=exit-code\nExecMainStatus=1"


def _log(*rows):
    return [f"{ts} {level} __main__: {msg}\n" for ts, level, msg in rows]


def test_the_failed_runs_final_line_gives_edition_and_reason():
    lines = _log(("2026-12-17T20:30:05", "INFO", "runs: started edition 176"),
                 ("2026-12-17T20:33:04", "ERROR", "run: edition 176 failed (desk sources failed: GDACS); also OpenAQ fetch"))
    assert notify_failure.describe_failure(lines, START) == (
        176, "edition 176 failed (desk sources failed: GDACS); also OpenAQ fetch")


def test_an_edition_that_stayed_ok_but_alerts_is_named_too():
    lines = _log(("2026-12-17T20:34:00", "ERROR", "run: edition 176 ok (the desk is complete); alerting for: events upsert"))
    assert notify_failure.describe_failure(lines, START)[0] == 176


def test_an_earlier_runs_lines_are_not_taken_for_this_ones():
    # The service died before it logged anything: the last "run:" line in the file is the previous run's.
    lines = _log(("2026-12-17T14:33:00", "ERROR", "run: edition 175 failed (desk sources failed: USGS)"),
                 ("2026-12-17T20:30:09", "ERROR", "FIRMS: fetcher raised an exception — boom"))
    edition, reason = notify_failure.describe_failure(lines, START)
    assert edition is None and "175" not in reason and reason == "no final run line; last error: FIRMS: fetcher raised an exception — boom"


def test_a_run_that_logged_nothing_gets_what_systemd_says():
    assert notify_failure.describe_failure([], START) == (None, "no final run line in the log (Result=exit-code ExecMainStatus=1)")
    assert notify_failure.describe_failure([], "") == (None, "no final run line in the log (status unknown)")


def test_a_crash_after_the_run_record_still_names_the_edition():
    lines = _log(("2026-12-17T20:30:05", "INFO", "runs: started edition 176"),
                 ("2026-12-17T20:31:00", "ERROR", "boom"))
    assert notify_failure.describe_failure(lines, START) == (176, "no final run line; last error: boom")


def test_notify_failure_logs_the_alert_it_sends(monkeypatch, tmp_path):
    log = tmp_path / "pipeline.log"
    log.write_text("".join(_log(("2026-12-17T20:30:05", "INFO", "runs: started edition 176"),
                                ("2026-12-17T20:33:04", "ERROR", "run: edition 176 failed (desk sources failed: USGS)"))))
    monkeypatch.setattr(notify_failure, "LOG_FILE", str(log))
    monkeypatch.setattr(notify_failure, "_unit_status", lambda: START)
    _post(monkeypatch, Answer(200))
    assert notify_failure.main() == 0
    assert len(_lines()) == 1
    assert _after_time(_lines()[0]) == ('edition=176 outcome=sent delivery="HTTP 200" '
                                        'reason="edition 176 failed (desk sources failed: USGS)"')


def test_an_ok_editions_alert_names_the_edition_and_every_reason_and_logs_one_line(monkeypatch, tmp_path):
    log = tmp_path / "pipeline.log"
    log.write_text("2026-12-21T14:41:02 ERROR __main__: run: edition 186 ok (GDACS stale), alerting for: GDACS stale for 26 h\n")
    monkeypatch.setattr(notify_failure, "LOG_FILE", str(log))

    def no_systemctl(*a, **k):
        raise AssertionError("the unit has not failed: no systemctl")

    monkeypatch.setattr(notify_failure.subprocess, "run", no_systemctl)
    sent = []
    _post(monkeypatch, Answer(200))
    monkeypatch.setattr(notify.requests, "post",
                        lambda url, json=None, timeout=None: sent.append({"json": json}) or Answer(200))
    assert notify_failure.alert_ok_edition(186, ["GDACS stale for 26 h (floods/cyclones)", "local archive"]) is True
    (payload,) = [call["json"] for call in sent]
    assert payload["subject"] == ("Sentinel pipeline alert: edition 186 ok, "
                                  "GDACS stale for 26 h (floods/cyclones); local archive")
    assert "FAILED" not in payload["subject"] + payload["body"]
    assert "- GDACS stale for 26 h (floods/cyclones)\n- local archive\n" in payload["body"]
    assert "alerting for: GDACS stale for 26 h" in payload["body"]          # the run's last line, from pipeline.log
    assert SECRET_URL not in payload["body"]
    (line,) = _lines()
    assert _after_time(line) == ('edition=186 outcome=sent delivery="HTTP 200" '
                                 'reason="edition 186 ok; GDACS stale for 26 h (floods/cyclones); local archive"')


def test_an_ok_editions_alert_the_webhook_refuses_is_logged_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(notify_failure, "LOG_FILE", str(tmp_path / "missing.log"))
    _post(monkeypatch, Answer(500))
    assert notify_failure.alert_ok_edition(7, ["events upsert"]) is False
    assert 'outcome=failed delivery="HTTP 500"' in _lines()[0]

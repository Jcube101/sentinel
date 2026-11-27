"""fetchers.http.get_with_retry: retries on timeouts and connection errors only.

requests.get is replaced with a fake, so these tests make no network calls.
"""
import pytest
import requests

from fetchers import http


@pytest.fixture
def timing_out(monkeypatch):
    """Every request times out; records each request's kwargs and each wait."""
    state = {"calls": [], "sleeps": []}

    def fake_get(url, **kwargs):
        state["calls"].append(kwargs)
        raise requests.exceptions.ReadTimeout("read timed out")

    monkeypatch.setattr(http.requests, "get", fake_get)
    monkeypatch.setattr(http.time, "sleep", state["sleeps"].append)
    return state


def test_a_timeout_gets_three_tries(timing_out):
    with pytest.raises(requests.exceptions.Timeout):
        http.get_with_retry("X", "https://example.invalid")
    assert len(timing_out["calls"]) == 3 and timing_out["sleeps"] == list(http.RETRY_BACKOFF_SECONDS)
    assert timing_out["calls"][0]["timeout"] == http.DEFAULT_TIMEOUT_S


def test_timeout_retries_zero_is_a_single_request(timing_out):
    with pytest.raises(requests.exceptions.Timeout):
        http.get_with_retry("X", "https://example.invalid", timeout=(30, 90), timeout_retries=0)
    assert len(timing_out["calls"]) == 1 and timing_out["sleeps"] == []
    assert timing_out["calls"][0] == {"timeout": (30, 90)}   # not passed on to requests.get


def test_an_http_error_is_returned_not_retried(monkeypatch):
    calls = []

    class Resp:
        status_code = 400

    monkeypatch.setattr(http.requests, "get", lambda url, **kw: calls.append(kw) or Resp())
    assert http.get_with_retry("X", "https://example.invalid").status_code == 400
    assert len(calls) == 1

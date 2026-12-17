"""
Best-effort outbound alerting for the pipeline.

Sends a JSON payload to a webhook URL (an n8n workflow webhook, a Slack
incoming webhook, or anything else that accepts a POST). No channel is
required to exist for the pipeline to run: if NOTIFY_WEBHOOK_URL isn't set,
send_alert() logs and returns False instead of raising, so a missing or
broken alert channel can never itself break the run it's trying to report
on, or mask the underlying failure.
"""

import logging
import os

import requests
from dotenv import load_dotenv

import alert_log

load_dotenv()

logger = logging.getLogger(__name__)

NOTIFY_WEBHOOK_URL = os.getenv("NOTIFY_WEBHOOK_URL", "").strip()


def send_alert(subject: str, body: str, *, edition: int | None = None, reason: str | None = None) -> bool:
    """POST the alert to the webhook and put a line about it in the alert log (alert_log.py).

    edition: the run it is about (default: the running pipeline's own edition); reason: why,
    when that says more than the subject. Returns whether the webhook accepted it."""
    sent, delivery = _deliver(subject, body)
    alert_log.record(outcome="sent" if sent else "failed", delivery=delivery, reason=reason or subject,
                     edition=edition)
    return sent


def _deliver(subject: str, body: str) -> tuple[bool, str]:
    """(accepted, what came back). The text never has the webhook URL: it is a secret, and
    requests' own error messages carry it."""
    if not NOTIFY_WEBHOOK_URL:
        logger.warning("notify: NOTIFY_WEBHOOK_URL not configured, alert not sent: %s", subject)
        return False, "not configured"
    try:
        resp = requests.post(
            NOTIFY_WEBHOOK_URL,
            json={"source": "sentinel-pipeline", "subject": subject, "body": body},
            timeout=10,
        )
        resp.raise_for_status()
        logger.info("notify: alert sent: %s", subject)
        return True, f"HTTP {resp.status_code}"
    except Exception as exc:
        logger.error("notify: failed to send alert: %s", exc)
        status = getattr(getattr(exc, "response", None), "status_code", None)
        return False, f"HTTP {status}" if status else type(exc).__name__

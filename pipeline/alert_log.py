"""A durable audit trail of the pipeline's alerts: one line per alert, sent or not.

The alert path ends in a webhook the pipeline can't see into, and its only other
record is the systemd journal, which keeps hours to a few days. This file (logs/alerts.log,
next to pipeline.log, outside the repo) keeps one line per alert:

    2026-12-17T20:33:04Z edition=175 outcome=sent delivery="HTTP 200" reason="edition 175 failed (...)"

  outcome   sent        the webhook accepted it (2xx)
            failed      it was tried (or the webhook isn't configured) and not delivered
            suppressed  the run decided not to alert (GDACS's first failure in a row)
  delivery  what came back: "HTTP 200", "HTTP 502", "ConnectionError", "not configured";
            "-" for a suppressed alert. Never the webhook URL: it is a secret.
  edition   the run the alert is about; "-" when that isn't known (a crash before the run record)

Capped: at MAX_BYTES the file moves to alerts.log.1 (.1 to .2, ...), BACKUPS files kept,
so about 4 x 256 KB at most. Writing the line never raises: an alert must go out, and a
full disk must not stop a run.
"""
import json
import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "alerts.log")
MAX_BYTES = 256 * 1024
BACKUPS = 3
REASON_CHARS = 300

# The edition the running pipeline is on (set by pipeline.run once it has the run record), so
# its own alerts (stale data, missed slots) name it without every caller passing it.
current_edition: int | None = None


def _rotate(path: str) -> None:
    for i in range(BACKUPS - 1, 0, -1):
        if os.path.exists(f"{path}.{i}"):
            os.replace(f"{path}.{i}", f"{path}.{i + 1}")
    os.replace(path, f"{path}.1")


def _text(value: str) -> str:
    """One line, quoted: newlines and quotes escaped."""
    return json.dumps(" ".join(str(value).split())[:REASON_CHARS])


def record(*, outcome: str, reason: str, delivery: str = "-", edition: int | str | None = None,
           now: datetime | None = None) -> None:
    """Append one line to the alert log. Never raises."""
    edition = current_edition if edition is None else edition
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = f"{stamp} edition={'-' if edition is None else edition} outcome={outcome} " \
           f"delivery={_text(delivery)} reason={_text(reason)}\n"
    try:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        if os.path.exists(PATH) and os.path.getsize(PATH) + len(line) > MAX_BYTES:
            _rotate(PATH)
        with open(PATH, "a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
    except OSError as exc:
        logger.error("alert_log: could not write %s — %s", PATH, exc)

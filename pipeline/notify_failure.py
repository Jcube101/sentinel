"""
Entry point for sentinel-pipeline.service's OnFailure= hook.

Runs as a separate unit outside the pipeline process, so it still fires if
pipeline.py fails in a way it can't report on itself: an interpreter crash,
an import error, an OOM kill, or anything else that ends the process before
its own code gets a chance to run. Gathers unit status via `systemctl show`
(no sudo needed for read access) and the tail of the durable logfile, then
sends one alert with no secrets in it.

An edition that is ok exits 0, so systemd never runs this file for it. When such an edition
still has something to report (GDACS stale for 24 h, a failed events write, the archive),
pipeline.py calls alert_ok_edition() below: the same alert channel, the same alerts.log line,
one message, and no "FAILED" for a run that did not fail. A failed edition exits 1 and gets
main()'s alert only, so nobody is told twice.
"""

import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

from notify import send_alert

UNIT = "sentinel-pipeline.service"
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "pipeline.log")
LOG_TAIL_LINES = 20
RECENT_LINES = 600   # how far back to look for the failed run's own lines (a run logs ~100)

# pipeline.log lines are "2026-12-17T20:33:04 ERROR __main__: <message>", in the Pi's local time.
_LINE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d) (\w+) [\w.]+: (.*)$")
_RUN_LINE = re.compile(r"^run: ((?:edition \d+|dry run|run \(no edition record\)) (?:failed|ok).*)$")
_STARTED = re.compile(r"^runs: started edition (\d+)$")
_START_STAMP = re.compile(r"ExecMainStartTimestamp=\S+ (\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d)")


def _unit_status() -> str:
    try:
        result = subprocess.run(
            [
                "systemctl", "show", UNIT,
                "-p", "ActiveState,Result,ExecMainStatus,ExecMainStartTimestamp,ExecMainExitTimestamp",
            ],
            capture_output=True, text=True, timeout=10,
        )
        return result.stdout.strip() or "(no status returned)"
    except Exception as exc:
        return f"(systemctl show failed: {exc})"


def _log_tail(n: int = LOG_TAIL_LINES) -> str:
    try:
        with open(LOG_FILE) as f:
            lines = f.readlines()
        return "".join(lines[-n:]) or "(logfile empty)"
    except Exception as exc:
        return f"(could not read {LOG_FILE}: {exc})"


def _recent_lines(n: int = RECENT_LINES) -> list[str]:
    try:
        with open(LOG_FILE) as f:
            return f.readlines()[-n:]
    except Exception:
        return []


def describe_failure(lines: list[str], status: str) -> tuple[int | None, str]:
    """(edition, reason) of the run that just failed, for the alert log.

    From the failed run's own lines in pipeline.log: its last "run: edition N failed (...)" line,
    else its "runs: started edition N" line and last ERROR; only lines from the unit's start
    (systemctl's ExecMainStartTimestamp, local time like the log), so an earlier run's edition is never
    named. A process that died before logging anything has neither: edition None, and the
    reason is what systemd says.
    """
    since = None
    if m := _START_STAMP.search(status):
        since = datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}") - timedelta(seconds=2)
    mine = []
    for line in lines:
        m = _LINE.match(line.rstrip("\n"))
        if m and (since is None or datetime.fromisoformat(m.group(1)) >= since):
            mine.append((m.group(2), m.group(3)))
    for _, message in reversed(mine):
        if m := _RUN_LINE.match(message):
            n = re.match(r"edition (\d+)", m.group(1))
            return (int(n.group(1)) if n else None), m.group(1)
    edition = next((int(m.group(1)) for _, msg in reversed(mine) if (m := _STARTED.match(msg))), None)
    last_error = next((msg for level, msg in reversed(mine) if level == "ERROR"), None)
    facts = " ".join(f"{k}={v}" for k, v in re.findall(r"^(Result|ExecMainStatus)=(\S+)$", status, re.M))
    if last_error:
        return edition, f"no final run line; last error: {last_error}"
    return edition, f"no final run line in the log ({facts or 'status unknown'})"


def alert_ok_edition(edition: int, reasons: list[str]) -> bool:
    """One alert for an edition that is ok but has something to report (the run exits 0).

    The subject names the edition and every reason; the body adds the end of pipeline.log, which
    holds the run's last line (`run: edition N ok (...); alerting for: ...`). No systemctl: the
    unit has not failed. Returns whether the webhook accepted it; the alerts.log line is made by
    send_alert, with the edition."""
    what = "; ".join(reasons)
    body = (
        f"Edition {edition} is ok (the run exited 0; the desk is published). It still has something to report:\n"
        + "".join(f"- {r}\n" for r in reasons)
        + f"\n--- last {LOG_TAIL_LINES} log lines ---\n{_log_tail()}"
    )
    return send_alert(f"Sentinel pipeline alert: edition {edition} ok, {what}", body,
                      edition=edition, reason=f"edition {edition} ok; {what}")


def main() -> int:
    now = datetime.now(timezone.utc).isoformat()
    status = _unit_status()
    edition, reason = describe_failure(_recent_lines(), status)
    body = (
        f"{UNIT} failed at {now}\n\n"
        f"--- systemctl show ---\n{status}\n\n"
        f"--- last {LOG_TAIL_LINES} log lines ---\n{_log_tail()}"
    )
    # Every alert, sent or not, gets a line in logs/alerts.log (alert_log.py), made by send_alert.
    send_alert(f"Sentinel pipeline FAILED: {UNIT}", body, edition=edition, reason=reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())

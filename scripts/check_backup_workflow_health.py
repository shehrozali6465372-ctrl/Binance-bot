"""Alert when scheduled encrypted-backup workflows stop running or fail."""
from __future__ import annotations

import json
import os
import smtplib
import ssl
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any


WORKFLOWS = {
    "daily-database-backup.yml": 30,
    "monitor-database-backup-freshness.yml": 8,
    "backup-workflow-health-alert.yml": 8,
}
FRESHNESS_SLOTS_UTC = ((6, 7), (12, 7), (18, 7), (23, 7))
FRESHNESS_SLOT_GRACE_HOURS = 2
SCHEDULES = {
    "daily-database-backup.yml": {
        "slots": ((3, 30),),
        "grace_hours": 2,
        "enforcement_start_utc": datetime(2026, 12, 7, 3, 30, tzinfo=timezone.utc),
    },
    "monitor-database-backup-freshness.yml": {
        "slots": FRESHNESS_SLOTS_UTC,
        "grace_hours": FRESHNESS_SLOT_GRACE_HOURS,
        "enforcement_start_utc": datetime(2026, 12, 7, 6, 7, tzinfo=timezone.utc),
    },
    "backup-workflow-health-alert.yml": {
        "slots": ((3, 11), (9, 11), (15, 11), (21, 11)),
        "grace_hours": 2,
        "enforcement_start_utc": datetime(2026, 12, 7, 3, 11, tzinfo=timezone.utc),
    },
}


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("workflow run timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def evaluate_latest_run(
    runs: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    max_age_hours: int = 30,
) -> dict[str, Any]:
    """Evaluate the latest scheduled workflow run; missing/stale/failure is unhealthy."""
    if max_age_hours <= 0:
        raise ValueError("maximum run age must be positive")
    if not runs:
        return {"healthy": False, "reason": "no scheduled run was found", "url": ""}
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    latest = max(runs, key=lambda item: _timestamp(item["created_at"]))
    created = _timestamp(latest["created_at"])
    age_seconds = max(0, int((current - created).total_seconds()))
    url = str(latest.get("html_url") or "")
    if age_seconds > max_age_hours * 3600:
        return {
            "healthy": False,
            "reason": f"latest scheduled run is older than {max_age_hours} hours",
            "url": url,
            "age_seconds": age_seconds,
        }
    status = latest.get("status")
    if status not in {"completed", "queued", "in_progress", "requested", "waiting", "pending"}:
        return {
            "healthy": False,
            "reason": f"latest scheduled run has unknown workflow run status {status!r}",
            "url": url,
            "age_seconds": age_seconds,
        }
    if status == "completed" and latest.get("conclusion") != "success":
        return {
            "healthy": False,
            "reason": f"latest scheduled run concluded {latest.get('conclusion') or 'without a conclusion'}",
            "url": url,
            "age_seconds": age_seconds,
        }
    return {
        "healthy": True,
        "reason": "recent scheduled run is successful or in a documented in-flight state",
        "url": url,
        "age_seconds": age_seconds,
    }



def evaluate_expected_slots(
    runs: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    slots: tuple[tuple[int, int], ...] = FRESHNESS_SLOTS_UTC,
    grace_hours: int = FRESHNESS_SLOT_GRACE_HOURS,
    enforcement_start_utc: datetime = datetime(2026, 12, 7, 6, 7, tzinfo=timezone.utc),
) -> dict[str, Any]:
    """Ensure every configured scheduled slot due in the last 24h has a successful run."""
    if not 0 < grace_hours < 24:
        raise ValueError("slot grace period must be between 0 and 24 hours")
    if enforcement_start_utc.tzinfo is None:
        raise ValueError("schedule enforcement start must include timezone")
    enforcement_start = enforcement_start_utc.astimezone(timezone.utc)
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    missing = []
    checked = 0
    for day_offset in (1, 0):
        day = (current - timedelta(days=day_offset)).date()
        for hour, minute in slots:
            expected = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
            if expected < current - timedelta(hours=24):
                continue
            if expected < enforcement_start:
                continue
            if current < expected + timedelta(hours=grace_hours):
                continue
            checked += 1
            matching = [
                item for item in runs
                if expected <= _timestamp(item["created_at"]) <= expected + timedelta(hours=grace_hours)
            ]
            if not matching:
                missing.append(expected.strftime("%Y-%m-%d %H:%M UTC"))
                continue
            latest = max(matching, key=lambda item: _timestamp(item["created_at"]))
            slot_label = expected.strftime("%Y-%m-%d %H:%M UTC")
            if latest.get("status") != "completed":
                missing.append(
                    f"{slot_label} did not complete successfully "
                    f"(status={latest.get('status') or 'unknown'})"
                )
            elif latest.get("conclusion") != "success":
                missing.append(
                    f"{slot_label} concluded "
                    f"{latest.get('conclusion') or 'without a conclusion'}"
                )
    if missing:
        return {"healthy": False, "reason": "missing/failed scheduled slot(s): " + ", ".join(missing), "url": "", "checked_slots": checked}
    if checked == 0:
        return {
            "healthy": True,
            "reason": "no freshness-monitor slots have reached their grace deadline yet",
            "url": "",
            "checked_slots": 0,
        }
    return {"healthy": True, "reason": "all due freshness-monitor slots have successful runs", "url": "", "checked_slots": checked}


def _github_get(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("GitHub API returned an unexpected response")
    return payload


def collect_health(
    repository: str,
    token: str,
    api_url: str,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Check recent scheduled executions, tolerating scheduler dispatch delays.

    GitHub Actions cron dispatch is best-effort rather than an exact-time SLA.
    Evaluate successful completion and maximum run age instead of requiring a
    run to fall inside an arbitrary two-hour wall-clock slot.
    """
    root = api_url.rstrip("/")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    workflows = _github_get(
        f"{root}/repos/{repository}/actions/workflows?per_page=100", token
    ).get("workflows", [])
    by_name = {item.get("path", "").rsplit("/", 1)[-1]: item for item in workflows}
    results = []
    for filename, max_age in WORKFLOWS.items():
        workflow = by_name.get(filename)
        if not workflow:
            health = evaluate_latest_run([], now=current, max_age_hours=max_age)
        elif workflow.get("state") != "active":
            health = {
                "healthy": False,
                "reason": f"workflow is not active (state={workflow.get('state') or 'unknown'})",
                "url": "",
            }
        else:
            encoded = urllib.parse.quote(str(workflow["id"]), safe="")
            runs = _github_get(
                f"{root}/repos/{repository}/actions/workflows/{encoded}/runs"
                f"?event=schedule&per_page=100",
                token,
            ).get("workflow_runs", [])
            health = evaluate_latest_run(runs, now=current, max_age_hours=max_age)
        results.append({"workflow": filename, **health})
    return results


def send_alert(results: list[dict[str, Any]]) -> None:
    username = os.environ["ALERT_SMTP_USERNAME"]
    password = os.environ["ALERT_SMTP_PASSWORD"].replace(" ", "")
    recipient = os.environ["ALERT_EMAIL_TO"]
    message = EmailMessage()
    message["Subject"] = "[Binance W2E] Backup workflow alert"
    message["From"] = username
    message["To"] = recipient
    lines = [
        "One or more scheduled encrypted-backup workflows need attention.",
        "",
    ]
    for item in results:
        lines.extend(
            [
                f"Workflow: {item['workflow']}",
                f"Status: {'HEALTHY' if item['healthy'] else 'ALERT'}",
                f"Reason: {item['reason']}",
                f"Run: {item.get('url') or 'No scheduled run found'}",
                "",
            ]
        )
    lines.append("This alert does not authorize production publishing or database changes.")
    message.set_content("\n".join(lines))
    context = ssl.create_default_context()
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as server:
        server.ehlo()
        server.starttls(context=context)
        server.ehlo()
        server.login(username, password)
        server.send_message(message)


def main() -> int:
    repository = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GITHUB_TOKEN"]
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    results = collect_health(repository, token, api_url)
    for item in results:
        print(
            f"{'BACKUP_WORKFLOW=PASS' if item['healthy'] else 'BACKUP_WORKFLOW=ALERT'} "
            f"workflow={item['workflow']} reason={item['reason']} url={item.get('url', '')}"
        )
    unhealthy = [item for item in results if not item["healthy"]]
    if unhealthy:
        # A detected-and-delivered alert is a handled monitoring outcome.
        # Keep this run successful so later checks do not misclassify it as a
        # failed watchdog schedule slot. Delivery/evaluation exceptions still fail.
        send_alert(unhealthy)
        print(f"BACKUP_ALERT_EMAIL_SENT count={len(unhealthy)}")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

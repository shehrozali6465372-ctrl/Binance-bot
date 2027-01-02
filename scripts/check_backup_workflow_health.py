"""Alert when scheduled encrypted-backup workflows stop running or fail."""
from __future__ import annotations

import http.client
import json
import os
import smtplib
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any


WORKFLOWS = {
    "daily-database-backup.yml": 30,
    "hourly-database-backup.yml": 1,
    "monitor-database-backup-freshness.yml": 1,
    "backup-workflow-health-alert.yml": 8,
}
FRESHNESS_SLOTS_UTC = ((6, 7), (12, 7), (18, 7), (23, 7))
FRESHNESS_SLOT_GRACE_HOURS = 2
MAX_RENDER_EVENT_PAGES = 10
# A 24-hour Render Cron window currently contains more than 3,000 app log
# records. Scale the page budget with the requested window, while keeping a
# hard ceiling for the supported seven-day maximum.
MAX_RENDER_LOG_PAGES = 256


_SAFE_RENDER_VALUE_ERRORS = frozenset({
    "Render API returned an unexpected response",
    "Render API events response is invalid",
    "Render Cron event is invalid",
    "Render Cron event details are invalid",
    "Render Cron event pagination cursor is missing or repeated",
    "Render Cron event pagination exceeded the safe page limit",
    "Render application log entry is invalid",
    "Render service ID, API token, and workspace owner ID are required",
    "Render monitoring window must be between 1 and 168 hours",
    "Render log pagination cursor is missing",
    "Render log pagination cursor is repeated or does not advance backwards",
    "Render log pagination exceeded the safe page limit",
})


class RenderRequestError(Exception):
    """Sanitized failure context for one known read-only Render API endpoint."""

    def __init__(self, endpoint: str, error_type: str, status_code: int | None = None):
        if endpoint not in {"events", "logs"} or not error_type.isidentifier():
            raise ValueError("invalid Render request diagnostic")
        if status_code is not None and (not isinstance(status_code, int) or not 100 <= status_code <= 599):
            raise ValueError("invalid Render HTTP status diagnostic")
        self.endpoint = endpoint
        self.error_type = error_type
        self.status_code = status_code
        status_detail = f", status_code={status_code}" if status_code is not None else ""
        super().__init__(f"Render {endpoint} request failed ({error_type}{status_detail})")


def _safe_render_error_detail(exc: Exception) -> str | None:
    """Expose only known static Render errors; never echo provider payload text."""
    if isinstance(exc, RenderRequestError):
        return str(exc)
    if not isinstance(exc, ValueError):
        return None
    if isinstance(exc, json.JSONDecodeError):
        return "Render API returned invalid JSON"
    detail = str(exc)
    if detail in _SAFE_RENDER_VALUE_ERRORS:
        return detail
    return "Render API returned invalid response data"


SCHEDULES = {
    "hourly-database-backup.yml": {
        # The backup workflow runs at minute 07 and 37 each hour. A 20-minute
        # grace accommodates normal Actions queue delay without overlapping
        # adjacent 30-minute slot windows.
        "slots": tuple((hour, minute) for hour in range(24) for minute in (7, 37)),
        "grace_hours": 1 / 3,
        # GitHub may create a scheduled run a few seconds before the nominal
        # cron minute. Allow a small bounded lead without changing cron cadence.
        "early_tolerance_minutes": 5,
        "enforcement_start_utc": datetime(2026, 12, 17, 1, 30, tzinfo=timezone.utc),
    },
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
        # The watchdog workflow itself is scheduled at minutes 17 and 47
        # every hour. Keep this registry aligned with the actual cron and use
        # a 20-minute grace so adjacent half-hour slots cannot overlap.
        "slots": tuple((hour, minute) for hour in range(24) for minute in (17, 47)),
        "grace_hours": 1 / 3,
        "enforcement_start_utc": datetime(2026, 12, 7, 3, 17, tzinfo=timezone.utc),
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
    """Evaluate the latest workflow run; missing/stale/failure is unhealthy."""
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
    allow_late_success_until_next_slot: bool = False,
    early_tolerance_minutes: int = 0,
) -> dict[str, Any]:
    """Ensure every configured scheduled slot due in the last 24h has a successful run."""
    if not 0 < grace_hours < 24:
        raise ValueError("slot grace period must be between 0 and 24 hours")
    if not isinstance(early_tolerance_minutes, int) or early_tolerance_minutes < 0:
        raise ValueError("early slot tolerance must be a non-negative integer")
    early_tolerance = timedelta(minutes=early_tolerance_minutes)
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
                if expected - early_tolerance <= _timestamp(item["created_at"]) <= expected + timedelta(hours=grace_hours)
            ]
            if allow_late_success_until_next_slot:
                next_slots = []
                for day_offset in (0, 1):
                    candidate_day = expected.date() + timedelta(days=day_offset)
                    for next_hour, next_minute in slots:
                        candidate = datetime(
                            candidate_day.year, candidate_day.month, candidate_day.day,
                            next_hour, next_minute, tzinfo=timezone.utc,
                        )
                        if candidate > expected:
                            next_slots.append(candidate)
                next_slot = min(next_slots) if next_slots else expected + timedelta(days=1)
                late_successes = [
                    item for item in runs
                    if expected + timedelta(hours=grace_hours) < _timestamp(item["created_at"]) < next_slot
                    and item.get("status") == "completed"
                    and item.get("conclusion") == "success"
                ]
                if late_successes:
                    continue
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



def _normalize_github_token(token: str) -> str:
    """Accept either a raw GitHub token or a value prefixed with Bearer.

    Render secrets are commonly stored as the raw token. Some operators paste
    the complete Authorization value instead; blindly adding another Bearer
    prefix makes a valid token fail authentication with HTTP 401.
    """
    normalized = token.strip()
    if normalized[:7].lower() == "bearer ":
        normalized = normalized[7:].strip()
    if len(normalized) >= 2 and normalized[0] == normalized[-1] and normalized[0] in {"\'", '"'}:
        normalized = normalized[1:-1].strip()
    if not normalized or any(character.isspace() for character in normalized):
        raise ValueError("GitHub token is empty or contains internal whitespace")
    return normalized


def _github_get(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {_normalize_github_token(token)}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    # GET requests are safe to retry after transient transport failures. Do not
    # retry HTTP responses (especially 401/403/429), which need explicit handling.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError:
            raise
        except (http.client.HTTPException, OSError, TimeoutError, urllib.error.URLError):
            if attempt == 2:
                raise
            time.sleep(0.25 * (2 ** attempt))
    if not isinstance(payload, dict):
        raise ValueError("GitHub API returned an unexpected response")
    return payload


def _github_post(url: str, token: str, payload: dict[str, Any]) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {_normalize_github_token(token)}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status != 204:
            raise ValueError("GitHub workflow dispatch returned an unexpected status")


def recover_missed_freshness_slot(
    repository: str,
    token: str,
    api_url: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Keep the read-only B2 freshness monitor current, not just one old slot.

    The workflow itself runs every 15 minutes. A recovery from an earlier
    daily slot must not be treated as proof that the latest monitor execution
    is still fresh. The most recent scheduled or dispatched run is the source
    of truth; a successful run is accepted only within the workflow's one-hour
    health window.
    """
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    schedule = SCHEDULES["monitor-database-backup-freshness.yml"]
    grace = timedelta(hours=schedule["grace_hours"])
    enforcement_start = schedule["enforcement_start_utc"].astimezone(timezone.utc)
    due_slots = []
    for day_offset in (1, 0):
        day = (current - timedelta(days=day_offset)).date()
        for hour, minute in schedule["slots"]:
            slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
            if slot < enforcement_start or slot < current - timedelta(hours=24):
                continue
            if slot + grace <= current:
                due_slots.append(slot)
    if not due_slots:
        return {"state": "not_due", "reason": "no freshness slot has passed its grace deadline"}
    slot = max(due_slots)
    slot_text = slot.isoformat().replace("+00:00", "Z")
    root = api_url.rstrip("/")
    workflow_payload = _github_get(
        f"{root}/repos/{repository}/actions/workflows?per_page=100", token
    )
    workflows = workflow_payload.get("workflows", [])
    workflow = next(
        (
            item for item in workflows
            if item.get("path", "").rsplit("/", 1)[-1]
            == "monitor-database-backup-freshness.yml"
        ),
        None,
    )
    if not workflow:
        return {"state": "dispatch_failed", "slot": slot_text, "reason": "freshness workflow was not found"}
    if workflow.get("state") != "active":
        return {"state": "dispatch_failed", "slot": slot_text, "reason": f"freshness workflow is not active ({workflow.get('state') or 'unknown'})"}
    workflow_id_value = workflow.get("id")
    if not isinstance(workflow_id_value, int) or workflow_id_value <= 0:
        return {"state": "dispatch_failed", "slot": slot_text, "reason": "freshness workflow ID is invalid"}

    workflow_id = urllib.parse.quote(str(workflow_id_value), safe="")
    base = f"{root}/repos/{repository}/actions/workflows/{workflow_id}/runs"

    def runs_for_event(event: str) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {
                "event": event,
                "branch": "main",
                "created": f"{slot.date().isoformat()}..{current.date().isoformat()}",
                "per_page": "100",
            }
        )
        payload = _github_get(base + "?" + query, token)
        runs = payload.get("workflow_runs")
        if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
            raise ValueError("GitHub workflow run history response is invalid")
        return runs

    scheduled_runs = runs_for_event("schedule")
    recovery_runs = runs_for_event("workflow_dispatch")
    all_runs = scheduled_runs + recovery_runs
    valid_runs = [item for item in all_runs if isinstance(item.get("created_at"), str)]
    max_age = timedelta(hours=WORKFLOWS["monitor-database-backup-freshness.yml"])
    in_flight_states = {"queued", "in_progress", "requested", "waiting", "pending"}
    recovery_title = f"Backup freshness recovery [{slot_text}]"

    latest = max(valid_runs, key=lambda item: _timestamp(item["created_at"])) if valid_runs else None
    if latest is not None:
        latest_age = max(timedelta(0), current - _timestamp(latest["created_at"]))
        latest_status = latest.get("status")
        if latest_status in in_flight_states and latest_age <= max_age:
            result = {
                "state": "pending",
                "slot": slot_text,
                "reason": "the latest freshness monitor run is already in flight",
                "url": str(latest.get("html_url") or ""),
            }
            if latest.get("event") == "workflow_dispatch" and latest.get("display_title") == recovery_title:
                result.update(
                    workflow_id=workflow_id_value,
                    dispatched_at=str(latest["created_at"]),
                )
            return result
        if (
            latest_status == "completed"
            and latest.get("conclusion") == "success"
            and latest_age <= max_age
        ):
            state = "recovered" if latest in recovery_runs or latest.get("event") == "workflow_dispatch" else "scheduled_run_verified"
            return {
                "state": state,
                "slot": slot_text,
                "reason": "the latest freshness monitor run completed successfully within the one-hour health window",
                "url": str(latest.get("html_url") or ""),
            }
        if latest_status not in in_flight_states | {"completed"}:
            return {
                "state": "failed",
                "slot": slot_text,
                "reason": f"latest freshness monitor run has unknown status {latest_status!r}",
                "url": str(latest.get("html_url") or ""),
            }

    # An old successful recovery must not mask a stale latest monitor run.
    # Keep exact-slot identity for deduplication, but accept an existing run
    # only while it is inside the one-hour health window.
    eligible_recoveries = [
        item for item in recovery_runs
        if isinstance(item.get("created_at"), str)
        and slot <= _timestamp(item["created_at"]) <= current
    ]
    existing = next(
        (
            item for item in eligible_recoveries
            if item.get("display_title") == recovery_title
            and current - _timestamp(item["created_at"]) <= max_age
        ),
        None,
    )
    if existing is None:
        future_slots = []
        for day_offset in (0, 1):
            day = (slot + timedelta(days=day_offset)).date()
            for hour, minute in schedule["slots"]:
                candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
                if candidate > slot:
                    future_slots.append(candidate)
        next_slot = min(future_slots)
        legacy_recoveries = [
            item for item in eligible_recoveries
            if slot + grace <= _timestamp(item["created_at"]) < next_slot
            and current - _timestamp(item["created_at"]) <= max_age
        ]
        if legacy_recoveries:
            existing = max(legacy_recoveries, key=lambda item: _timestamp(item["created_at"]))
    if existing:
        status = existing.get("status")
        if status == "completed" and existing.get("conclusion") == "success":
            state = "recovered"
        elif status in in_flight_states:
            state = "pending"
        else:
            state = "failed"
        result = {
            "state": state,
            "slot": slot_text,
            "reason": f"recovery run {status}/{existing.get('conclusion') or 'in-flight'}",
            "url": str(existing.get("html_url") or ""),
        }
        if state == "pending" and existing.get("event") == "workflow_dispatch" and existing.get("display_title") == recovery_title:
            result.update(
                workflow_id=workflow_id_value,
                dispatched_at=str(existing["created_at"]),
            )
        return result

    dispatch_url = f"{root}/repos/{repository}/actions/workflows/{workflow_id}/dispatches"
    payload = {"ref": "main", "inputs": {"expected_slot_utc": slot_text, "read_only_check": True}}
    try:
        _github_post(dispatch_url, token, payload)
    except Exception as exc:
        return {"state": "dispatch_failed", "slot": slot_text, "reason": f"workflow dispatch failed ({type(exc).__name__})"}
    return {
        "state": "dispatched",
        "slot": slot_text,
        "workflow_id": workflow_id_value,
        "dispatched_at": current.isoformat(),
        "reason": "latest freshness monitor run is stale or failed; read-only freshness check dispatched",
    }



def _hourly_backup_job_succeeded(run: dict[str, Any], token: str) -> bool:
    """Require the actual encrypted-backup job to succeed, not just its workflow."""
    jobs_url = run.get("jobs_url")
    if not isinstance(jobs_url, str) or not jobs_url.startswith("https://api.github.com/"):
        return False
    payload = _github_get(jobs_url, token)
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        return False
    backup_jobs = [
        job for job in jobs
        if isinstance(job, dict)
        and job.get("name") == "Read-only encrypted off-site backup"
    ]
    return len(backup_jobs) == 1 and backup_jobs[0].get("conclusion") == "success"


def recover_missed_hourly_backup(
    repository: str,
    token: str,
    api_url: str,
    *,
    enabled: bool = False,
    max_age_hours: float = 1,
    recovery_cooldown_minutes: int = 15,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Recover only the latest hourly slot whose grace expired and remains uncovered.

    Recovery is slot-aware: a successful backup for the current slot suppresses
    dispatch even when it is more than 15 minutes old, and a missed older slot is
    never recovered after the next slot has begun.
    """
    if max_age_hours <= 0 or recovery_cooldown_minutes <= 0:
        raise ValueError("hourly recovery age and cooldown must be positive")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    schedule = SCHEDULES["hourly-database-backup.yml"]
    grace = timedelta(hours=schedule["grace_hours"])
    enforcement_start = schedule["enforcement_start_utc"].astimezone(timezone.utc)
    window_start = current - timedelta(hours=24)
    due_slots = []
    for day_offset in (1, 0):
        day = (current - timedelta(days=day_offset)).date()
        for hour, minute in schedule["slots"]:
            candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
            if candidate < enforcement_start or candidate < window_start:
                continue
            if candidate + grace <= current:
                due_slots.append(candidate)
    if not due_slots:
        return {"state": "not_due", "reason": "no hourly backup slot has passed its grace deadline"}

    slot = max(due_slots)
    next_slots = []
    for day_offset in (0, 1):
        day = (slot + timedelta(days=day_offset)).date()
        for hour, minute in schedule["slots"]:
            candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
            if candidate > slot:
                next_slots.append(candidate)
    if not next_slots:
        return {"state": "dispatch_failed", "slot": slot.isoformat(), "reason": "next hourly backup slot could not be determined"}
    next_slot = min(next_slots)

    root = api_url.rstrip("/")
    workflows_payload = _github_get(
        f"{root}/repos/{repository}/actions/workflows?per_page=100", token
    )
    workflow = next((
        item for item in workflows_payload.get("workflows", [])
        if item.get("path", "").rsplit("/", 1)[-1] == "hourly-database-backup.yml"
    ), None)
    if not workflow:
        return {"state": "dispatch_failed", "slot": slot.isoformat(), "reason": "hourly backup workflow was not found"}
    if workflow.get("state") != "active":
        return {"state": "dispatch_failed", "slot": slot.isoformat(), "reason": f"hourly backup workflow is not active ({workflow.get('state') or 'unknown'})"}
    workflow_id_value = workflow.get("id")
    if not isinstance(workflow_id_value, int) or workflow_id_value <= 0:
        return {"state": "dispatch_failed", "slot": slot.isoformat(), "reason": "hourly backup workflow ID is invalid"}
    workflow_id = urllib.parse.quote(str(workflow_id_value), safe="")
    runs_url = f"{root}/repos/{repository}/actions/workflows/{workflow_id}/runs"
    all_runs = _github_get(runs_url + "?branch=main&per_page=100", token).get("workflow_runs", [])
    if not isinstance(all_runs, list) or any(not isinstance(item, dict) for item in all_runs):
        raise ValueError("GitHub hourly backup run history response is invalid")

    slot_runs = []
    for item in all_runs:
        if item.get("event") not in {"schedule", "workflow_dispatch"}:
            continue
        created_at = item.get("created_at")
        if not isinstance(created_at, str):
            continue
        created = _timestamp(created_at)
        if slot <= created < next_slot:
            slot_runs.append(item)

    in_flight_states = {"queued", "in_progress", "requested", "waiting", "pending"}
    # A dispatched recovery can legitimately outlive one or more hourly slots.
    # Track it across the full run-history window and never start a duplicate
    # recovery merely because its age exceeds the ordinary freshness threshold.
    active_dispatched = [
        item for item in all_runs
        if item.get("event") == "workflow_dispatch"
        and item.get("status") in in_flight_states
        and isinstance(item.get("created_at"), str)
        and _timestamp(item["created_at"]) <= current
    ]
    in_flight = [item for item in slot_runs if item.get("status") in in_flight_states]
    if active_dispatched or in_flight:
        latest_in_flight = max(
            active_dispatched or in_flight,
            key=lambda item: _timestamp(item["created_at"]),
        )
        result = {
            "state": "pending",
            "slot": slot.isoformat(),
            "next_slot": next_slot.isoformat(),
            "reason": "hourly backup run is still active; monitoring continues until GitHub reports a terminal result",
            "url": str(latest_in_flight.get("html_url") or ""),
        }
        if latest_in_flight.get("event") == "workflow_dispatch":
            result.update(
                workflow_id=workflow_id_value,
                dispatched_at=str(latest_in_flight["created_at"]),
            )
        return result

    successful_runs = []
    failed_recent_recoveries = []
    cooldown_start = current - timedelta(minutes=recovery_cooldown_minutes)
    for item in slot_runs:
        if item.get("status") != "completed":
            continue
        is_recovery = item.get("event") == "workflow_dispatch"
        created = _timestamp(item["created_at"])
        if item.get("conclusion") == "success":
            job_succeeded = _hourly_backup_job_succeeded(item, token)
            if job_succeeded:
                successful_runs.append(item)
            elif is_recovery and created >= cooldown_start:
                failed_recent_recoveries.append(item)
        elif is_recovery and created >= cooldown_start:
            failed_recent_recoveries.append(item)

    if successful_runs:
        latest_success = max(successful_runs, key=lambda item: _timestamp(item["created_at"]))
        state = "recovered" if latest_success.get("event") == "workflow_dispatch" else "not_due"
        return {
            "state": state,
            "slot": slot.isoformat(),
            "next_slot": next_slot.isoformat(),
            "reason": "successful encrypted backup job covers the latest due hourly slot",
            "latest_slot_covered": True,
            "url": str(latest_success.get("html_url") or ""),
        }

    if failed_recent_recoveries:
        latest_failed = max(failed_recent_recoveries, key=lambda item: _timestamp(item["created_at"]))
        return {
            "state": "failed",
            "slot": slot.isoformat(),
            "next_slot": next_slot.isoformat(),
            "reason": "recent hourly recovery run did not complete the encrypted backup job successfully",
            "url": str(latest_failed.get("html_url") or ""),
        }

    if current >= next_slot:
        next_slot_grace_deadline = next_slot + grace
        if current < next_slot_grace_deadline:
            return {
                "state": "pending",
                "slot": slot.isoformat(),
                "next_slot": next_slot.isoformat(),
                "retry_after": next_slot_grace_deadline.isoformat(),
                "reason": "previous hourly slot is closed; waiting for the current slot grace deadline before deciding recovery",
            }
        return {
            "state": "failed",
            "slot": slot.isoformat(),
            "next_slot": next_slot.isoformat(),
            "reason": "latest missed hourly slot is no longer recoverable; alerting without a late duplicate dispatch",
        }

    if not enabled:
        return {
            "state": "approval_required",
            "slot": slot.isoformat(),
            "next_slot": next_slot.isoformat(),
            "reason": "automatic hourly backup recovery is disabled pending explicit owner authorization",
        }

    dispatch_url = f"{root}/repos/{repository}/actions/workflows/{workflow_id}/dispatches"
    try:
        _github_post(dispatch_url, token, {"ref": "main"})
    except Exception as exc:
        return {"state": "dispatch_failed", "slot": slot.isoformat(), "reason": f"hourly encrypted backup dispatch failed ({type(exc).__name__})"}
    return {
        "state": "dispatched",
        "slot": slot.isoformat(),
        "next_slot": next_slot.isoformat(),
        "workflow_id": workflow_id_value,
        "dispatched_at": current.isoformat(),
        "reason": "latest due hourly backup slot is uncovered; encrypted recovery dispatched",
    }



def recover_missed_daily_backup(
    repository: str,
    token: str,
    api_url: str,
    *,
    now: datetime | None = None,
    enabled: bool = False,
) -> dict[str, Any]:
    """Dispatch one encrypted backup after the daily cron slot grace expires."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    schedule = SCHEDULES["daily-database-backup.yml"]
    grace = timedelta(hours=schedule["grace_hours"])
    enforcement_start = schedule["enforcement_start_utc"].astimezone(timezone.utc)
    due_slots = []
    hour, minute = schedule["slots"][0]
    for day_offset in (1, 0):
        day = (current - timedelta(days=day_offset)).date()
        candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=timezone.utc)
        if candidate < enforcement_start or candidate < current - timedelta(hours=24):
            continue
        if candidate + grace <= current:
            due_slots.append(candidate)
    if not due_slots:
        return {"state": "not_due", "reason": "daily backup slot has not passed its grace deadline"}
    slot = max(due_slots)

    slot_text = slot.isoformat().replace("+00:00", "Z")
    root = api_url.rstrip("/")
    workflows_payload = _github_get(
        f"{root}/repos/{repository}/actions/workflows?per_page=100", token
    )
    workflow = next((
        item for item in workflows_payload.get("workflows", [])
        if item.get("path", "").rsplit("/", 1)[-1] == "daily-database-backup.yml"
    ), None)
    if not workflow:
        return {"state": "dispatch_failed", "slot": slot_text, "reason": "daily backup workflow was not found"}
    if workflow.get("state") != "active":
        return {"state": "dispatch_failed", "slot": slot_text, "reason": f"daily backup workflow is not active ({workflow.get('state') or 'unknown'})"}
    workflow_id_value = workflow.get("id")
    if not isinstance(workflow_id_value, int) or workflow_id_value <= 0:
        return {"state": "dispatch_failed", "slot": slot_text, "reason": "daily backup workflow ID is invalid"}
    workflow_id = urllib.parse.quote(str(workflow_id_value), safe="")
    runs_url = f"{root}/repos/{repository}/actions/workflows/{workflow_id}/runs"
    created_range = f"{slot.date().isoformat()}..{current.date().isoformat()}"

    def runs_for_event(event: str) -> list[dict[str, Any]]:
        query = urllib.parse.urlencode({"event": event, "branch": "main", "created": created_range, "per_page": "100"})
        payload = _github_get(runs_url + "?" + query, token)
        runs = payload.get("workflow_runs")
        if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
            raise ValueError("GitHub daily backup run history response is invalid")
        return runs

    scheduled_runs = runs_for_event("schedule")
    matching_scheduled = [
        item for item in scheduled_runs
        if isinstance(item.get("created_at"), str)
        and slot <= _timestamp(item["created_at"]) <= current
    ]
    if matching_scheduled:
        latest_scheduled = max(matching_scheduled, key=lambda item: _timestamp(item["created_at"]))
        status = latest_scheduled.get("status")
        conclusion = latest_scheduled.get("conclusion")
        if status != "completed":
            return {"state": "scheduled_run_observed", "slot": slot_text, "reason": f"a scheduled encrypted backup run is still active ({status}/{conclusion or 'in-flight'})", "url": str(latest_scheduled.get("html_url") or "")}
        if conclusion == "success" and _hourly_backup_job_succeeded(latest_scheduled, token):
            return {"state": "scheduled_run_verified", "slot": slot_text, "reason": "the scheduled encrypted backup job completed successfully", "url": str(latest_scheduled.get("html_url") or "")}

    recovery_runs = runs_for_event("workflow_dispatch")
    recovery_title = f"Encrypted PostgreSQL backup recovery [{slot_text}]"
    existing = next((
        item for item in recovery_runs
        if item.get("display_title") == recovery_title
        and isinstance(item.get("created_at"), str)
        and slot + grace <= _timestamp(item["created_at"]) <= current
    ), None)
    if existing:
        status = existing.get("status")
        conclusion = existing.get("conclusion")
        if status == "completed" and conclusion == "success":
            job_succeeded = _hourly_backup_job_succeeded(existing, token)
            state = "recovered" if job_succeeded else "failed"
            reason = "encrypted backup recovery job completed successfully" if job_succeeded else "workflow succeeded but the encrypted backup job did not succeed"
        elif status in {"queued", "in_progress", "requested", "waiting", "pending"}:
            state = "pending"
            reason = f"encrypted backup recovery run {status}/{conclusion or 'in-flight'}"
        else:
            state = "failed"
            reason = f"encrypted backup recovery run {status}/{conclusion or 'in-flight'}"
        return {"state": state, "slot": slot_text, "reason": reason, "url": str(existing.get("html_url") or "")}

    if not enabled:
        return {"state": "approval_required", "slot": slot_text, "reason": "automatic production backup recovery is disabled pending explicit owner authorization"}

    dispatch_url = f"{root}/repos/{repository}/actions/workflows/{workflow_id}/dispatches"
    payload = {"ref": "main", "inputs": {"recovery_run": True, "recovery_slot_utc": slot_text}}
    try:
        _github_post(dispatch_url, token, payload)
    except Exception as exc:
        return {"state": "dispatch_failed", "slot": slot_text, "reason": f"encrypted backup workflow dispatch failed ({type(exc).__name__})"}
    return {"state": "dispatched", "slot": slot_text, "reason": "encrypted production backup recovery dispatched; awaiting completion"}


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
                f"?branch=main&per_page=100",
                token,
            ).get("workflow_runs", [])
            health = evaluate_latest_run(runs, now=current, max_age_hours=max_age)
            if filename == "daily-database-backup.yml" and health.get("healthy"):
                latest = max(runs, key=lambda run: _timestamp(run["created_at"])) if runs else None
                if (
                    latest is not None
                    and latest.get("status") == "completed"
                    and latest.get("conclusion") == "success"
                    and not _hourly_backup_job_succeeded(latest, token)
                ):
                    health = {
                        "healthy": False,
                        "reason": "workflow completed successfully but the encrypted backup job did not succeed",
                        "url": str((latest or {}).get("html_url") or ""),
                    }
        results.append({"workflow": filename, **health})
    return results



def _render_get(url: str, token: str) -> dict[str, Any]:
    """Read-only GET against Render's public API."""
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if isinstance(payload, list):
        return {"items": payload}
    if not isinstance(payload, dict):
        raise ValueError("Render API returned an unexpected response")
    return payload


def _unwrap_render_items(payload: dict[str, Any], key: str) -> list[dict[str, Any]]:
    items = payload.get(key, payload.get("items", []))
    if not isinstance(items, list):
        raise ValueError(f"Render API {key} response is invalid")
    unwrapped = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError(f"Render API {key} item is invalid")
        value = item.get("event", item.get("log", item))
        if not isinstance(value, dict):
            raise ValueError(f"Render API {key} item payload is invalid")
        unwrapped.append(value)
    return unwrapped


def summarize_render_cron_events(
    events: list[dict[str, Any]], *, now: datetime | None = None
) -> dict[str, Any]:
    """Summarize observed Render Cron runs without guessing a missed-run grace period."""
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    completed: list[tuple[datetime, str | None]] = []
    started = 0
    failed = canceled = successful = unknown = 0
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("Render Cron event is invalid")
        event_type = event.get("type")
        if event_type == "cron_job_run_started":
            started += 1
            continue
        if event_type != "cron_job_run_ended":
            continue
        timestamp = _timestamp(str(event.get("timestamp", "")))
        details = event.get("details") or {}
        if not isinstance(details, dict):
            raise ValueError("Render Cron event details are invalid")
        status = details.get("status")
        completed.append((timestamp, status if isinstance(status, str) else None))
        if status in {"successful", "succeeded"}:
            successful += 1
        elif status in {"failed", "unsuccessful"}:
            failed += 1
        elif status == "canceled":
            canceled += 1
        else:
            unknown += 1
    latest_at = max((item[0] for item in completed), default=None)
    latest_statuses = {
        status for timestamp, status in completed if timestamp == latest_at
    } if latest_at else set()
    latest_status = (
        next(iter(latest_statuses))
        if len(latest_statuses) == 1
        else "ambiguous" if latest_statuses
        else None
    )
    return {
        # Historical failures remain visible in the counters, but health is
        # determined by the newest completed run. A newer successful run
        # resolves an older failure; an empty or ambiguous latest state fails
        # closed. Missed-run timing remains unevaluated until an approved
        # freshness grace policy exists.
        "healthy": bool(latest_at) and latest_status in {"successful", "succeeded"},
        "completed_count": len(completed),
        "successful_count": successful,
        "failed_count": failed,
        "canceled_count": canceled,
        "started_count": started,
        "unknown_status_count": unknown,
        "latest_completed_at": latest_at.isoformat() if latest_at else None,
        "latest_completed_age_seconds": max(0, int((current - latest_at).total_seconds())) if latest_at else None,
        "latest_completed_status": latest_status,
        "missed_run_status": "NOT_EVALUATED_NO_APPROVED_GRACE",
    }


def summarize_render_media_logs(logs: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate legacy recovery counters and current read-only backlog snapshots."""
    import re

    poll_error_run_count = poll_error_total = 0
    terminal_failure_run_count = 0
    disabled_guard_log_count = monitoring_skipped_count = malformed_metric_log_count = 0
    metric_run_count = expired_lease_total = unacknowledged_upload_total = 0
    pending_total = 0

    for entry in logs:
        if not isinstance(entry, dict):
            raise ValueError("Render application log entry is invalid")
        message = str(entry.get("message") or entry.get("text") or "")
        if "media recovery disabled:" in message:
            disabled_guard_log_count += 1
        if "media recovery monitoring skipped:" in message:
            monitoring_skipped_count += 1

        # Legacy recovery worker counters are retained for deployments still
        # emitting this format.
        if "media recovery:" in message:
            poll_match = re.search(r"\bpoll_errors=(\d+)\b", message)
            failed_match = re.search(r"\bfailed=(\d+)\b", message)
            if not poll_match or not failed_match:
                malformed_metric_log_count += 1
            else:
                metric_run_count += 1
                poll_errors = int(poll_match.group(1))
                failures = int(failed_match.group(1))
                poll_error_run_count += int(bool(poll_errors))
                poll_error_total += poll_errors
                terminal_failure_run_count += int(bool(failures))

        # Current read-only monitoring emits "media recovery monitoring:" and
        # aggregate *_count fields. The old parser silently ignored this format.
        if "media recovery monitoring:" in message:
            fields = {}
            for key in ("pending_count", "failed_count", "expired_lease_count", "unacknowledged_upload_count"):
                match = re.search(rf"\b{key}=(\d+)\b", message)
                if match:
                    fields[key] = int(match.group(1))
            if len(fields) != 4:
                malformed_metric_log_count += 1
            else:
                metric_run_count += 1
                pending_total = max(pending_total, fields["pending_count"])
                terminal_failure_run_count += int(bool(fields["failed_count"]))
                expired_lease_total = max(expired_lease_total, fields["expired_lease_count"])
                unacknowledged_upload_total = max(
                    unacknowledged_upload_total, fields["unacknowledged_upload_count"]
                )

    if monitoring_skipped_count:
        monitoring_status = "UNAVAILABLE"
    elif metric_run_count == 0 or malformed_metric_log_count:
        monitoring_status = "NO_VALID_METRICS"
    elif disabled_guard_log_count:
        monitoring_status = "RECOVERY_DISABLED_MONITORING_HEALTHY"
    else:
        monitoring_status = "HEALTHY"

    healthy = (
        metric_run_count > 0
        and poll_error_run_count == 0
        and terminal_failure_run_count == 0
        and expired_lease_total == 0
        and unacknowledged_upload_total == 0
        and monitoring_skipped_count == 0
        and malformed_metric_log_count == 0
    )
    return {
        "healthy": healthy,
        "monitoring_status": monitoring_status,
        "metric_run_count": metric_run_count,
        "pending_count": pending_total,
        "poll_error_run_count": poll_error_run_count,
        "poll_error_total": poll_error_total,
        "terminal_failure_run_count": terminal_failure_run_count,
        "expired_lease_total": expired_lease_total,
        "unacknowledged_upload_total": unacknowledged_upload_total,
        "disabled_guard_log_count": disabled_guard_log_count,
        "monitoring_skipped_count": monitoring_skipped_count,
        "malformed_metric_log_count": malformed_metric_log_count,
    }


def summarize_render_backup_watchdog_logs(logs: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate the newest complete watchdog result; retain older alerts as diagnostics."""
    failed = 0
    alert_count = 0
    pending_count = 0
    pass_count = 0
    status_records: list[tuple[datetime, str]] = []
    untimestamped_status_count = 0
    for entry in logs:
        if not isinstance(entry, dict):
            raise ValueError("Render application log entry is invalid")
        message = str(entry.get("message") or entry.get("text") or "")
        marker = "INDEPENDENT_BACKUP_WATCHDOG="
        if marker not in message:
            continue
        status = message.split(marker, 1)[1].split(None, 1)[0].strip()
        if status not in {"FAILED", "ALERT", "PENDING", "PASS", "HEALTHY"}:
            continue
        if status == "FAILED":
            failed += 1
        elif status == "ALERT":
            alert_count += 1
        elif status == "PENDING" and "workflow=" in message:
            pending_count += 1
        elif status == "PASS":
            pass_count += 1
        timestamp_value = entry.get("timestamp")
        if not isinstance(timestamp_value, str) or not timestamp_value.strip():
            untimestamped_status_count += 1
            continue
        try:
            status_records.append((_timestamp(timestamp_value), status))
        except ValueError:
            untimestamped_status_count += 1

    terminal_records = [
        item for item in status_records if item[1] in {"FAILED", "HEALTHY"}
    ]
    latest_status_at = max((item[0] for item in status_records), default=None)
    latest_terminal_at = max((item[0] for item in terminal_records), default=None)
    latest_alert_or_pending_at = max(
        (timestamp for timestamp, value in status_records if value in {"ALERT", "PENDING"}),
        default=None,
    )
    if not status_records or not terminal_records:
        status = "NO_EVIDENCE" if not status_records else "INCOMPLETE"
    elif (
        untimestamped_status_count
        or latest_status_at > latest_terminal_at
        or (latest_alert_or_pending_at is not None and latest_alert_or_pending_at >= latest_terminal_at)
    ):
        # A newer partial invocation without its terminal result is not a PASS.
        status = "INCOMPLETE"
    else:
        latest_terminal_statuses = {
            value for timestamp, value in terminal_records if timestamp == latest_terminal_at
        }
        status = (
            "FAILED" if "FAILED" in latest_terminal_statuses
            else "HEALTHY" if latest_terminal_statuses == {"HEALTHY"}
            else "INCOMPLETE"
        )
    return {
        # Historical failures/alerts remain available for diagnosis, but they
        # do not keep the monitor unhealthy after a newer complete HEALTHY run.
        "healthy": status == "HEALTHY",
        "failed_count": failed,
        "alert_count": alert_count,
        "pending_count": pending_count,
        "pass_count": pass_count,
        "latest_status_at": latest_status_at.isoformat() if latest_status_at else None,
        "latest_terminal_at": latest_terminal_at.isoformat() if latest_terminal_at else None,
        "status": status,
    }


def collect_render_media_health(
    service_id: str,
    token: str,
    api_url: str,
    *,
    owner_id: str,
    now: datetime | None = None,
    window_hours: int = 24,
) -> dict[str, Any]:
    """Read Render Cron events and application logs for one bounded monitoring window."""
    if not service_id or not token or not owner_id:
        raise ValueError("Render service ID, API token, and workspace owner ID are required")
    if not 1 <= window_hours <= 168:
        raise ValueError("Render monitoring window must be between 1 and 168 hours")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    start = (current - timedelta(hours=window_hours)).isoformat().replace("+00:00", "Z")
    root = api_url.rstrip("/")
    encoded_id = urllib.parse.quote(service_id, safe="")
    event_url = (
        f"{root}/services/{encoded_id}/events?"
        + urllib.parse.urlencode([
            ("type", "cron_job_run_ended"),
            ("limit", "100"),
            ("startTime", start),
        ])
    )
    logs_url = (
        f"{root}/logs?"
        + urllib.parse.urlencode([
            ("ownerId", owner_id),
            ("resource", service_id),
            ("startTime", start),
            ("endTime", current.isoformat().replace("+00:00", "Z")),
            ("type", "app"),
            ("limit", "100"),
            ("direction", "backward"),
        ])
    )
    events = []
    event_page_url = event_url
    seen_event_cursors: set[str] = set()
    for page_number in range(MAX_RENDER_EVENT_PAGES):
        try:
            event_payload = _render_get(event_page_url, token)
        except Exception as exc:
            status_code = exc.code if isinstance(exc, urllib.error.HTTPError) else None
            raise RenderRequestError("events", type(exc).__name__, status_code) from None
        page_items = event_payload.get("events", event_payload.get("items", []))
        if not isinstance(page_items, list):
            raise ValueError("Render API events response is invalid")
        events.extend(_unwrap_render_items(event_payload, "events"))
        if len(page_items) < 100:
            break
        # Render's documented List Events response is an array of wrappers:
        # {"event": {...}, "cursor": "..."}. _render_get normalizes a raw
        # array into `items`, so the continuation cursor belongs to the last
        # item rather than the response envelope. Keep envelope support for
        # older adapters/tests, but prefer the API's per-item cursor.
        cursor = event_payload.get("cursor")
        if page_items and isinstance(page_items[-1], dict):
            item_cursor = page_items[-1].get("cursor")
            if isinstance(item_cursor, str) and item_cursor.strip():
                cursor = item_cursor
        if not isinstance(cursor, str) or not cursor.strip() or cursor in seen_event_cursors:
            raise ValueError("Render Cron event pagination cursor is missing or repeated")
        seen_event_cursors.add(cursor)
        if page_number == MAX_RENDER_EVENT_PAGES - 1:
            raise ValueError("Render Cron event pagination exceeded the safe page limit")
        parsed_event_url = urllib.parse.urlsplit(event_url)
        query = urllib.parse.parse_qsl(parsed_event_url.query, keep_blank_values=True)
        query.append(("cursor", cursor))
        event_page_url = urllib.parse.urlunsplit((
            parsed_event_url.scheme,
            parsed_event_url.netloc,
            parsed_event_url.path,
            urllib.parse.urlencode(query),
            parsed_event_url.fragment,
        ))
    logs = []
    page_url = logs_url
    seen_log_cursors: set[tuple[str, str]] = set()
    previous_end = current
    max_log_pages = min(MAX_RENDER_LOG_PAGES, int(window_hours * 1.5) + 1)
    for page_number in range(max_log_pages):
        try:
            log_payload = _render_get(page_url, token)
        except Exception as exc:
            status_code = exc.code if isinstance(exc, urllib.error.HTTPError) else None
            raise RenderRequestError("logs", type(exc).__name__, status_code) from None
        logs.extend(_unwrap_render_items(log_payload, "logs"))
        if not log_payload.get("hasMore", False):
            break
        next_start = log_payload.get("nextStartTime")
        next_end = log_payload.get("nextEndTime")
        if not isinstance(next_start, str) or not next_start or not isinstance(next_end, str) or not next_end:
            raise ValueError("Render log pagination cursor is missing")
        cursor = (next_start, next_end)
        next_end_at = _timestamp(next_end)
        next_start_at = _timestamp(next_start)
        if cursor in seen_log_cursors or next_end_at >= previous_end or next_start_at > next_end_at:
            raise ValueError("Render log pagination cursor is repeated or does not advance backwards")
        seen_log_cursors.add(cursor)
        previous_end = next_end_at
        page_url = (
            f"{root}/logs?"
            + urllib.parse.urlencode([
                ("ownerId", owner_id),
                ("resource", service_id),
                ("startTime", next_start),
                ("endTime", next_end),
                ("type", "app"),
                ("limit", "100"),
                ("direction", "backward"),
                ])
        )
    else:
        raise ValueError("Render log pagination exceeded the safe page limit")

    event_summary = summarize_render_cron_events(events, now=current)
    log_summary = summarize_render_media_logs(logs)
    watchdog_summary = summarize_render_backup_watchdog_logs(logs)
    return {
        "healthy": event_summary["healthy"] and log_summary["healthy"] and watchdog_summary["healthy"],
        "window_hours": window_hours,
        "event_summary": event_summary,
        "log_summary": log_summary,
        "watchdog_summary": watchdog_summary,
    }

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
    try:
        hourly_recovery = recover_missed_hourly_backup(
            repository, token, api_url,
            enabled=os.environ.get("BACKUP_AUTO_RECOVERY_ENABLED", "false").strip().lower() == "true",
        )
    except Exception as exc:
        hourly_recovery = {"state": "dispatch_failed", "reason": f"hourly backup recovery check failed ({type(exc).__name__})"}
    print(
        f"BACKUP_HOURLY_RECOVERY={hourly_recovery['state'].upper()} "
        f"slot={hourly_recovery.get('slot', '')} next_slot={hourly_recovery.get('next_slot', '')} "
        f"reason={hourly_recovery.get('reason', '')}"
    )
    hourly_result = next((item for item in results if item["workflow"] == "hourly-database-backup.yml"), None)
    if hourly_result and hourly_recovery["state"] in {"not_due", "recovered"}:
        hourly_result.update(healthy=True, reason=hourly_recovery.get("reason", "recent hourly backup verified"), url=hourly_recovery.get("url", hourly_result.get("url", "")))
    elif hourly_result and hourly_recovery["state"] in {"approval_required", "dispatched", "pending", "failed", "dispatch_failed"}:
        hourly_result.update(healthy=False, reason=hourly_recovery.get("reason", hourly_recovery["state"]), url=hourly_recovery.get("url", ""))

    try:
        daily_recovery = recover_missed_daily_backup(
            repository, token, api_url,
            enabled=os.environ.get("DAILY_BACKUP_AUTO_RECOVERY_ENABLED", "false").strip().lower() == "true",
        )
    except Exception as exc:
        daily_recovery = {"state": "dispatch_failed", "reason": f"daily backup recovery check failed ({type(exc).__name__})"}
    print(
        f"BACKUP_DAILY_RECOVERY={daily_recovery['state'].upper()} "
        f"slot={daily_recovery.get('slot', '')} reason={daily_recovery.get('reason', '')}"
    )
    daily_result = next((item for item in results if item["workflow"] == "daily-database-backup.yml"), None)
    if daily_result and daily_recovery["state"] == "recovered":
        daily_result.update(healthy=True, reason=f"daily slot {daily_recovery['slot']} recovered by successful encrypted backup", url=daily_recovery.get("url", ""))
    elif daily_result and daily_recovery["state"] in {"dispatched", "pending", "failed", "dispatch_failed"}:
        daily_result.update(healthy=False, reason=f"{daily_recovery.get('reason', daily_recovery['state'])}; slot={daily_recovery.get('slot', '')}", url=daily_recovery.get("url", ""))

    try:
        recovery = recover_missed_freshness_slot(repository, token, api_url)
    except Exception as exc:
        recovery = {"state": "dispatch_failed", "reason": f"freshness recovery check failed ({type(exc).__name__})"}
    print(
        f"BACKUP_FRESHNESS_RECOVERY={recovery['state'].upper()} "
        f"slot={recovery.get('slot', '')} reason={recovery.get('reason', '')}"
    )
    freshness_result = next((item for item in results if item["workflow"] == "monitor-database-backup-freshness.yml"), None)
    if freshness_result and recovery["state"] == "recovered":
        freshness_result.update(
            healthy=True,
            reason=(
                f"scheduled slot {recovery['slot']} recovered "
                "by successful read-only dispatch"
            ),
            url=recovery.get("url", ""),
        )
    elif freshness_result and recovery["state"] in {"dispatched", "pending", "failed", "dispatch_failed"}:
        freshness_result.update(
            healthy=False,
            reason=(
                f"{recovery.get('reason', recovery['state'])}; "
                f"slot={recovery.get('slot', '')}"
            ),
            url=recovery.get("url", ""),
        )
    for item in results:
        print(
            f"{'BACKUP_WORKFLOW=PASS' if item['healthy'] else 'BACKUP_WORKFLOW=ALERT'} "
            f"workflow={item['workflow']} reason={item['reason']} url={item.get('url', '')}"
        )

    render_token = os.environ.get("RENDER_API_KEY", "").strip()
    render_service_id = os.environ.get("RENDER_MEDIA_RECOVERY_SERVICE_ID", "").strip()
    render_owner_id = os.environ.get("RENDER_OWNER_ID", "").strip()
    if render_token and render_service_id and render_owner_id:
        try:
            render_health = collect_render_media_health(
                render_service_id, render_token,
                os.environ.get("RENDER_API_URL", "https://api.render.com/v1"),
                owner_id=render_owner_id,
            )
        except Exception as exc:
            detail = _safe_render_error_detail(exc)
            reason = f"Render read-only monitoring request failed: {type(exc).__name__}"
            if detail:
                reason += f" ({detail})"
            results.append({
                "workflow": "Render backup and media monitor Cron",
                "healthy": False,
                "reason": reason,
                "url": "",
            })
            suffix = f" detail={detail}" if detail else ""
            endpoint = f" endpoint={exc.endpoint}" if isinstance(exc, RenderRequestError) else ""
            error_type = exc.error_type if isinstance(exc, RenderRequestError) else type(exc).__name__
            status_code = (
                f" status_code={exc.status_code}"
                if isinstance(exc, RenderRequestError) and exc.status_code is not None
                else ""
            )
            print(f"RENDER_MEDIA_MONITOR=ERROR{endpoint} error_type={error_type}{status_code}{suffix}")
        else:
            event_metrics = render_health["event_summary"]
            log_metrics = render_health["log_summary"]
            watchdog_metrics = render_health.get("watchdog_summary", {"status": "NO_EVIDENCE"})
            monitoring_status = log_metrics.get("monitoring_status", "LEGACY_METRICS")
            print(
                "RENDER_MEDIA_MONITOR "
                f"healthy={render_health['healthy']} "
                f"runs_completed={event_metrics['completed_count']} "
                f"runs_failed={event_metrics['failed_count']} "
                f"runs_canceled={event_metrics['canceled_count']} "
                f"poll_error_runs={log_metrics['poll_error_run_count']} "
                f"poll_error_total={log_metrics['poll_error_total']} "
                f"terminal_failure_runs={log_metrics['terminal_failure_run_count']} "
                f"monitoring_skipped={log_metrics['monitoring_skipped_count']} "
                f"monitoring_status={monitoring_status} "
                f"backup_watchdog={watchdog_metrics['status']} "
                f"missed_run_status={event_metrics['missed_run_status']}"
            )
            if not render_health["healthy"]:
                results.append({
                    "workflow": "Render backup and media monitor Cron",
                    "healthy": False,
                    "reason": (
                        f"failed_runs={event_metrics['failed_count']}; "
                        f"canceled_runs={event_metrics['canceled_count']}; "
                        f"unknown_status_runs={event_metrics['unknown_status_count']}; "
                        f"poll_error_runs={log_metrics['poll_error_run_count']}; "
                        f"poll_error_total={log_metrics['poll_error_total']}; "
                        f"terminal_failure_runs={log_metrics['terminal_failure_run_count']}; "
                        f"monitoring_status={monitoring_status}; "
                        f"monitoring_skipped={log_metrics['monitoring_skipped_count']}; "
                        f"malformed_metric_logs={log_metrics['malformed_metric_log_count']}; "
                        f"expired_leases={log_metrics.get('expired_lease_total', 0)}; "
                        f"unacknowledged_uploads={log_metrics.get('unacknowledged_upload_total', 0)}; "
                        f"backup_watchdog_status={watchdog_metrics['status']}; "
                        f"backup_watchdog_alerts={watchdog_metrics.get('alert_count', 0)}; "
                        f"backup_watchdog_failures={watchdog_metrics.get('failed_count', 0)}"
                    ),
                    "url": "",
                })
    else:
        print("RENDER_MEDIA_MONITOR=NOT_CONFIGURED required=RENDER_API_KEY,RENDER_MEDIA_RECOVERY_SERVICE_ID,RENDER_OWNER_ID")
        results.append({
            "workflow": "Render backup and media monitor Cron",
            "healthy": False,
            "reason": "Render monitoring configuration missing: RENDER_API_KEY, service ID, or workspace owner ID is not configured",
            "url": "",
        })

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

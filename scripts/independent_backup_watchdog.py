"""Independent Render-scheduled watchdog for backup workflow freshness and slots.

This process runs outside GitHub Actions so it can detect a disabled or missed
GitHub Actions scheduler. It can dispatch one idempotent encrypted hourly
backup only when the explicit owner recovery flag is enabled. The database
connection used by the backup workflow remains read-only.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from scripts.check_backup_workflow_health import (
        SCHEDULES,
        WORKFLOWS,
        _github_get,
        _github_post,
        evaluate_expected_slots,
        evaluate_latest_run,
        _hourly_backup_job_succeeded,
        _timestamp,
        recover_missed_hourly_backup,
        recover_missed_daily_backup,
        recover_missed_freshness_slot,
    )
except ModuleNotFoundError:
    # Direct execution from Render's repository root places scripts/ on sys.path.
    from check_backup_workflow_health import (
        SCHEDULES,
        WORKFLOWS,
        _github_get,
        _github_post,
        evaluate_expected_slots,
        evaluate_latest_run,
        _hourly_backup_job_succeeded,
        _timestamp,
        recover_missed_hourly_backup,
        recover_missed_daily_backup,
        recover_missed_freshness_slot,
    )


# Start slot enforcement at the new backup cadence rollout. Historical missed
# slots before this baseline remain in the audit trail but do not keep the
# repaired watchdog permanently unhealthy.
WATCHDOG_ENFORCEMENT_START_UTC = datetime(2026, 12, 17, 1, 30, tzinfo=timezone.utc)
# Encrypted backup runs can take about two minutes; allow bounded time for upload and job verification.
HOURLY_RECOVERY_COMPLETION_WAIT_SECONDS = 180
HOURLY_RECOVERY_POLL_INTERVAL_SECONDS = 5


def wait_for_hourly_backup_recovery(
    repository: str,
    token: str,
    api_url: str,
    dispatch: dict[str, Any],
    *,
    timeout_seconds: int = HOURLY_RECOVERY_COMPLETION_WAIT_SECONDS,
    poll_interval_seconds: int = HOURLY_RECOVERY_POLL_INTERVAL_SECONDS,
) -> dict[str, Any]:
    """Wait briefly for the exact dispatched backup job to finish and verify.

    GitHub's dispatch endpoint returns before the workflow completes. Without
    this bounded read-only verification, Render exits non-zero while a valid
    recovery is still running, then only discovers success on its next cron.
    This function never dispatches or retries a backup.
    """
    if timeout_seconds <= 0 or poll_interval_seconds <= 0:
        raise ValueError("hourly recovery wait and poll interval must be positive")
    workflow_id = dispatch.get("workflow_id")
    dispatched_at = dispatch.get("dispatched_at")
    if not isinstance(workflow_id, int) or workflow_id <= 0 or not isinstance(dispatched_at, str):
        return {**dispatch, "state": "failed", "reason": "dispatched hourly recovery lacks verification identity"}
    try:
        dispatch_time = _timestamp(dispatched_at)
    except (TypeError, ValueError):
        return {**dispatch, "state": "failed", "reason": "dispatched hourly recovery timestamp is invalid"}
    root = api_url.rstrip("/")
    runs_url = f"{root}/repos/{repository}/actions/workflows/{workflow_id}/runs?branch=main&per_page=20"
    deadline = time.monotonic() + timeout_seconds
    latest_run: dict[str, Any] | None = None

    while True:
        try:
            payload = _github_get(runs_url, token)
            runs = payload.get("workflow_runs")
            if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
                raise ValueError("GitHub hourly backup run history response is invalid")
            matching_runs = [
                item for item in runs
                if item.get("event") == "workflow_dispatch"
                and isinstance(item.get("created_at"), str)
                and _timestamp(item["created_at"]) >= dispatch_time - timedelta(seconds=10)
            ]
            if matching_runs:
                latest_run = max(matching_runs, key=lambda item: _timestamp(item["created_at"]))
                status = latest_run.get("status")
                if status == "completed":
                    if latest_run.get("conclusion") == "success" and _hourly_backup_job_succeeded(latest_run, token):
                        return {
                            **dispatch,
                            "state": "recovered",
                            "reason": "dispatched encrypted backup job completed and was verified",
                            "url": str(latest_run.get("html_url") or ""),
                        }
                    return {
                        **dispatch,
                        "state": "failed",
                        "reason": "dispatched hourly recovery did not complete the encrypted backup job successfully",
                        "url": str(latest_run.get("html_url") or ""),
                    }
                if status not in {"queued", "in_progress", "requested", "waiting", "pending"}:
                    return {
                        **dispatch,
                        "state": "failed",
                        "reason": f"dispatched hourly recovery reached unexpected status {status or 'unknown'}",
                        "url": str(latest_run.get("html_url") or ""),
                    }
        except Exception as exc:
            return {**dispatch, "state": "failed", "reason": f"hourly recovery completion verification failed ({type(exc).__name__})"}

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval_seconds, remaining))

    if latest_run and latest_run.get("status") in {"queued", "in_progress", "requested", "waiting", "pending"}:
        return {
            **dispatch,
            "state": "pending",
            "reason": (
                "dispatched hourly recovery is still in progress; "
                f"completion remains unverified after {timeout_seconds} seconds"
            ),
            "url": str(latest_run.get("html_url") or ""),
        }
    return {
        **dispatch,
        "state": "failed",
        "reason": (
            "dispatched hourly recovery did not produce a verifiable workflow run "
            f"within {timeout_seconds} seconds"
        ),
        "url": str(latest_run.get("html_url") or "") if latest_run else "",
    }


FRESHNESS_RECOVERY_COMPLETION_WAIT_SECONDS = 90
FRESHNESS_RECOVERY_POLL_INTERVAL_SECONDS = 5
# EX_TEMPFAIL: the watchdog ran correctly, but a dispatched backup is still in flight.
PENDING_EXIT_CODE = 75


def _freshness_readonly_job_succeeded(run: dict[str, Any], token: str) -> bool:
    """Require the read-only authenticated B2 verification job and its step."""
    jobs_url = run.get("jobs_url")
    if not isinstance(jobs_url, str) or not jobs_url.startswith("https://api.github.com/"):
        return False
    payload = _github_get(jobs_url, token)
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        return False
    job = next(
        (item for item in jobs if isinstance(item, dict) and item.get("name") == "Read-only authenticated B2 RPO verification"),
        None,
    )
    if not job or job.get("conclusion") != "success":
        return False
    steps = job.get("steps")
    if not isinstance(steps, list):
        return False
    return any(
        isinstance(step, dict)
        and step.get("name") == "Verify authenticated encrypted backups without recovery side effects"
        and step.get("conclusion") == "success"
        for step in steps
    )


def wait_for_freshness_backup_recovery(
    repository: str,
    token: str,
    api_url: str,
    dispatch: dict[str, Any],
    *,
    timeout_seconds: int = FRESHNESS_RECOVERY_COMPLETION_WAIT_SECONDS,
    poll_interval_seconds: int = FRESHNESS_RECOVERY_POLL_INTERVAL_SECONDS,
) -> dict[str, Any]:
    """Wait for the exact read-only freshness dispatch and verify its B2 job."""
    if timeout_seconds <= 0 or poll_interval_seconds <= 0:
        raise ValueError("freshness recovery wait and poll interval must be positive")
    workflow_id = dispatch.get("workflow_id")
    dispatched_at = dispatch.get("dispatched_at")
    slot = dispatch.get("slot")
    if (
        not isinstance(workflow_id, int) or workflow_id <= 0
        or not isinstance(dispatched_at, str) or not isinstance(slot, str)
    ):
        return {**dispatch, "state": "failed", "reason": "dispatched freshness recovery lacks verification identity"}
    try:
        dispatch_time = _timestamp(dispatched_at)
    except (TypeError, ValueError):
        return {**dispatch, "state": "failed", "reason": "dispatched freshness recovery timestamp is invalid"}
    root = api_url.rstrip("/")
    runs_url = (
        f"{root}/repos/{repository}/actions/workflows/{workflow_id}/runs"
        "?branch=main&event=workflow_dispatch&per_page=20"
    )
    expected_title = f"Backup freshness recovery [{slot}]"
    deadline = time.monotonic() + timeout_seconds
    latest_run: dict[str, Any] | None = None

    while True:
        try:
            payload = _github_get(runs_url, token)
            runs = payload.get("workflow_runs")
            if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
                raise ValueError("GitHub freshness run history response is invalid")
            matching_runs = [
                item for item in runs
                if item.get("event") == "workflow_dispatch"
                and item.get("display_title") == expected_title
                and isinstance(item.get("created_at"), str)
                and _timestamp(item["created_at"]) >= dispatch_time - timedelta(seconds=10)
            ]
            if matching_runs:
                latest_run = max(matching_runs, key=lambda item: _timestamp(item["created_at"]))
                status = latest_run.get("status")
                if status == "completed":
                    if latest_run.get("conclusion") == "success" and _freshness_readonly_job_succeeded(latest_run, token):
                        return {
                            **dispatch,
                            "state": "recovered",
                            "verified_current_run": True,
                            "reason": "read-only authenticated B2 freshness job completed and was verified",
                            "url": str(latest_run.get("html_url") or ""),
                        }
                    return {
                        **dispatch,
                        "state": "failed",
                        "reason": "dispatched freshness workflow did not complete its read-only B2 verification job successfully",
                        "url": str(latest_run.get("html_url") or ""),
                    }
                if status not in {"queued", "in_progress", "requested", "waiting", "pending"}:
                    return {
                        **dispatch,
                        "state": "failed",
                        "reason": f"dispatched freshness workflow reached unexpected status {status or 'unknown'}",
                        "url": str(latest_run.get("html_url") or ""),
                    }
        except Exception as exc:
            return {**dispatch, "state": "failed", "reason": f"freshness recovery completion verification failed ({type(exc).__name__})"}

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval_seconds, remaining))

    if latest_run and latest_run.get("status") in {"queued", "in_progress", "requested", "waiting", "pending"}:
        return {
            **dispatch,
            "state": "pending",
            "reason": (
                "dispatched freshness recovery is still in progress; "
                f"completion remains unverified after {timeout_seconds} seconds"
            ),
            "url": str(latest_run.get("html_url") or ""),
        }
    return {
        **dispatch,
        "state": "failed",
        "reason": f"dispatched freshness recovery did not produce a verifiable workflow run within {timeout_seconds} seconds",
        "url": str(latest_run.get("html_url") or "") if latest_run else "",
    }


def _safe_http_status(exc: Exception) -> int | None:
    """Expose only a bounded HTTP status for diagnosis; never log request URLs."""
    status = getattr(exc, "code", None)
    return status if isinstance(status, int) and 100 <= status <= 599 else None


def _safe_http_error_diagnostics(exc: Exception) -> dict[str, str | None]:
    """Extract only GitHub's bounded error message and request ID.

    Never log the response body, URL, authorization header, or arbitrary
    response fields. This gives operators actionable 401/403 diagnostics
    without disclosing credentials or endpoint details.
    """
    message: str | None = None
    request_id: str | None = None
    headers = getattr(exc, "headers", None)
    if headers is not None:
        candidate_id = headers.get("X-GitHub-Request-Id")
        if isinstance(candidate_id, str):
            request_id = candidate_id[:80]
    try:
        raw_body = exc.read(4096)
        payload = json.loads(raw_body.decode("utf-8", errors="replace"))
        candidate = payload.get("message") if isinstance(payload, dict) else None
        if isinstance(candidate, str):
            candidate = re.sub(r"[\x00-\x1f\x7f]+", " ", candidate)
            candidate = re.sub(
                r"(?:github_pat_[A-Za-z0-9_]{10,}|gh[pousr]_[A-Za-z0-9_]{10,})",
                "[REDACTED]",
                candidate,
            )
            message = candidate[:160].strip() or None
    except Exception:
        pass
    return {"message": message, "request_id": request_id}



def collect_watchdog_health(
    repository: str,
    token: str,
    api_url: str,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    if not repository.strip() or not token.strip():
        raise ValueError("GitHub repository and read-only token are required")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    root = api_url.rstrip("/")
    payload = _github_get(
        f"{root}/repos/{repository}/actions/workflows?per_page=100", token
    )
    workflows = payload.get("workflows")
    if not isinstance(workflows, list):
        raise ValueError("GitHub workflow inventory response is invalid")
    by_name = {
        str(item.get("path", "")).rsplit("/", 1)[-1]: item
        for item in workflows if isinstance(item, dict)
    }

    results: list[dict[str, Any]] = []
    for filename, max_age_hours in WORKFLOWS.items():
        workflow = by_name.get(filename)
        if workflow is None:
            results.append({
                "workflow": filename,
                "healthy": False,
                "reason": "required backup workflow was not found",
                "checked_slots": 0,
            })
            continue
        if workflow.get("state") != "active":
            results.append({
                "workflow": filename,
                "healthy": False,
                "reason": f"required backup workflow is not active ({workflow.get('state') or 'unknown'})",
                "checked_slots": 0,
            })
            continue

        workflow_id = workflow.get("id")
        if not isinstance(workflow_id, int) or workflow_id <= 0:
            results.append({
                "workflow": filename,
                "healthy": False,
                "reason": "required backup workflow has an invalid ID",
                "checked_slots": 0,
            })
            continue
        encoded_id = urllib.parse.quote(str(workflow_id), safe="")
        run_payload = _github_get(
            f"{root}/repos/{repository}/actions/workflows/{encoded_id}/runs"
            "?branch=main&per_page=100",
            token,
        )
        runs = run_payload.get("workflow_runs")
        if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
            raise ValueError(f"{filename} returned invalid workflow run history")
        age_result = evaluate_latest_run(runs, now=current, max_age_hours=max_age_hours)
        # A successful workflow_dispatch executes the same backup or freshness
        # check as its cron trigger. Count it for slot coverage too; otherwise
        # a successful recovery is reported as a permanently missing cron slot.
        # Backup-slot coverage may include an explicitly dispatched recovery,
        # because that run can produce the missing encrypted artifact. Native
        # scheduler coverage must remain schedule-only so manual recovery never
        # masks a missed GitHub cron trigger.
        slot_runs = [
            item for item in runs
            if item.get("event") in {"schedule", "workflow_dispatch"}
        ]
        scheduled_slot_runs = [
            item for item in runs if item.get("event") == "schedule"
        ]
        if filename == "daily-database-backup.yml":
            # A workflow-level success can still mean its conditional backup
            # job was skipped. Validate the actual backup job for the small
            # number of daily runs inside the rolling slot window.
            recent_daily_runs = []
            recent_scheduled_daily_runs = []
            for item in slot_runs:
                created_at = item.get("created_at")
                if not isinstance(created_at, str):
                    continue
                created = _timestamp(created_at)
                if current - timedelta(hours=24) <= created <= current:
                    verified = _hourly_backup_job_succeeded(item, token)
                    print(
                        "DAILY_BACKUP_JOB_CHECK "
                        f"run_id={item.get('id', 'unknown')} "
                        f"event={item.get('event', 'unknown')} "
                        f"created_at={created_at} verified={str(verified).lower()}"
                    )
                    if verified:
                        recent_daily_runs.append(item)
                        if item.get("event") == "schedule":
                            recent_scheduled_daily_runs.append(item)
            # Hourly and daily workflows upload the same verified encrypted
            # PostgreSQL archive format to the same private B2 prefix. A
            # successful hourly backup after the daily slot therefore covers
            # the daily data-protection requirement even when GitHub delays or
            # drops the separate daily schedule. Keep native daily schedule
            # coverage separate so this never hides a missed daily trigger.
            hourly_workflow = by_name.get("hourly-database-backup.yml")
            hourly_runs_seen = 0
            if hourly_workflow and hourly_workflow.get("state") == "active":
                hourly_workflow_id = hourly_workflow.get("id")
                if isinstance(hourly_workflow_id, int) and hourly_workflow_id > 0:
                    hourly_encoded_id = urllib.parse.quote(str(hourly_workflow_id), safe="")
                    hourly_payload = _github_get(
                        f"{root}/repos/{repository}/actions/workflows/{hourly_encoded_id}/runs"
                        "?branch=main&per_page=100",
                        token,
                    )
                    hourly_runs = hourly_payload.get("workflow_runs")
                    if not isinstance(hourly_runs, list) or any(not isinstance(item, dict) for item in hourly_runs):
                        raise ValueError("hourly backup workflow returned invalid run history")
                    hourly_runs_seen = len(hourly_runs)
                    daily_schedule = SCHEDULES["daily-database-backup.yml"]
                    daily_hour, daily_minute = daily_schedule["slots"][0]
                    daily_grace = timedelta(hours=daily_schedule["grace_hours"])
                    daily_enforcement_start = daily_schedule["enforcement_start_utc"].astimezone(timezone.utc)
                    for day_offset in (1, 0):
                        slot_day = (current - timedelta(days=day_offset)).date()
                        expected_daily_slot = datetime(
                            slot_day.year, slot_day.month, slot_day.day,
                            daily_hour, daily_minute, tzinfo=timezone.utc,
                        )
                        if (
                            expected_daily_slot < current - timedelta(hours=24)
                            or expected_daily_slot < daily_enforcement_start
                            or current < expected_daily_slot + daily_grace
                        ):
                            continue
                        next_daily_slot = expected_daily_slot + timedelta(days=1)
                        candidates = [
                            item for item in hourly_runs
                            if item.get("event") in {"schedule", "workflow_dispatch"}
                            and isinstance(item.get("created_at"), str)
                            and item.get("status") == "completed"
                            and item.get("conclusion") == "success"
                            and expected_daily_slot <= _timestamp(item["created_at"]) < next_daily_slot
                        ]
                        if not candidates:
                            continue
                        latest_candidate = max(candidates, key=lambda item: _timestamp(item["created_at"]))
                        if _hourly_backup_job_succeeded(latest_candidate, token):
                            recent_daily_runs.append(latest_candidate)
                            print(
                                "DAILY_BACKUP_HOURLY_COVERAGE_CHECK "
                                f"run_id={latest_candidate.get('id', 'unknown')} "
                                f"created_at={latest_candidate['created_at']} verified=true"
                            )

            slot_runs = recent_daily_runs
            scheduled_slot_runs = recent_scheduled_daily_runs
            print(
                "DAILY_BACKUP_SLOT_AUDIT "
                f"runs_seen={len(runs)} hourly_runs_seen={hourly_runs_seen} "
                f"candidates_24h={len(slot_runs)}"
            )
        slot_result = None
        if filename in SCHEDULES:
            schedule = SCHEDULES[filename]
            slot_result = evaluate_expected_slots(
                slot_runs,
                now=current,
                slots=schedule["slots"],
                grace_hours=schedule["grace_hours"],
                early_tolerance_minutes=schedule.get("early_tolerance_minutes", 0),
                enforcement_start_utc=max(
                    schedule["enforcement_start_utc"].astimezone(timezone.utc),
                    WATCHDOG_ENFORCEMENT_START_UTC,
                ),
                allow_late_success_until_next_slot=True,
            )
            if filename == "daily-database-backup.yml":
                print(
                    "DAILY_BACKUP_SLOT_AUDIT "
                    f"healthy={str(slot_result['healthy']).lower()} "
                    f"checked_slots={slot_result.get('checked_slots', 0)} "
                    f"reason={slot_result['reason']}"
                )
        scheduler_result = None
        if filename in SCHEDULES:
            schedule = SCHEDULES[filename]
            scheduler_result = evaluate_expected_slots(
                scheduled_slot_runs,
                now=current,
                slots=schedule["slots"],
                grace_hours=schedule["grace_hours"],
                early_tolerance_minutes=schedule.get("early_tolerance_minutes", 0),
                enforcement_start_utc=max(
                    schedule["enforcement_start_utc"].astimezone(timezone.utc),
                    WATCHDOG_ENFORCEMENT_START_UTC,
                ),
                allow_late_success_until_next_slot=True,
            )
        # The health-alert workflow is a notification safety net, not a backup
        # data-plane job. GitHub schedule dispatch is best-effort; its freshness
        # SLO is the configured 8-hour latest-run bound above. Preserve missed
        # half-hour slots as warnings without making a recent successful alert
        # run fail the independent backup monitor.
        slot_coverage_is_warning_only = filename == "backup-workflow-health-alert.yml"
        healthy = age_result["healthy"] and (
            slot_result is None or slot_result["healthy"] or slot_coverage_is_warning_only
        )
        reasons = []
        if not age_result["healthy"]:
            reasons.append(age_result["reason"])
        if slot_result is not None and not slot_result["healthy"] and not slot_coverage_is_warning_only:
            reasons.append(slot_result["reason"])
        result = {
            "workflow": filename,
            "healthy": healthy,
            "reason": "; ".join(reasons) if reasons else age_result["reason"],
            "latest_run_healthy": age_result["healthy"],
            "checked_slots": slot_result.get("checked_slots", 0) if slot_result else 0,
        }
        if slot_coverage_is_warning_only and slot_result is not None and not slot_result["healthy"]:
            result["schedule_warning"] = slot_result["reason"]
        if scheduler_result is not None and not scheduler_result["healthy"]:
            result["scheduler_warning"] = (
                "native scheduled slot coverage is incomplete: " + scheduler_result["reason"]
            )
            result["scheduler_checked_slots"] = scheduler_result.get("checked_slots", 0)
        else:
            result["scheduler_checked_slots"] = (
                scheduler_result.get("checked_slots", 0) if scheduler_result else 0
            )
        results.append(result)
    return results



def dispatch_backup_health_alert_fallback(
    repository: str,
    token: str,
    api_url: str,
    *,
    enabled: bool = False,
    unhealthy: bool = False,
    now: datetime | None = None,
    cooldown_minutes: int = 30,
) -> dict[str, Any]:
    """Dispatch an alert-only health workflow when its GitHub schedule is stale.

    This fallback is opt-in. It never dispatches backup recovery; the target
    workflow receives alert_only=true and disables hourly/daily recovery for
    that run. A recent or in-flight health-alert run suppresses duplicates.
    """
    if not enabled:
        return {"state": "disabled", "reason": "alert fallback dispatch is disabled"}
    if not unhealthy:
        return {"state": "not_needed", "reason": "backup watchdog is healthy"}
    if not repository.strip() or not token.strip():
        return {"state": "dispatch_failed", "reason": "GitHub repository and dispatch token are required"}
    if cooldown_minutes <= 0:
        raise ValueError("alert fallback cooldown must be positive")

    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    root = api_url.rstrip("/")
    workflow_payload = _github_get(
        f"{root}/repos/{repository}/actions/workflows?per_page=100", token
    )
    workflows = workflow_payload.get("workflows")
    if not isinstance(workflows, list):
        raise ValueError("GitHub workflow inventory response is invalid")
    workflow = next((
        item for item in workflows
        if isinstance(item, dict)
        and item.get("path", "").rsplit("/", 1)[-1] == "backup-workflow-health-alert.yml"
    ), None)
    if workflow is None:
        return {"state": "dispatch_failed", "reason": "backup health-alert workflow was not found"}
    if workflow.get("state") != "active":
        return {"state": "dispatch_failed", "reason": f"backup health-alert workflow is not active ({workflow.get('state') or 'unknown'})"}
    workflow_id = workflow.get("id")
    if not isinstance(workflow_id, int) or workflow_id <= 0:
        return {"state": "dispatch_failed", "reason": "backup health-alert workflow ID is invalid"}

    encoded_id = urllib.parse.quote(str(workflow_id), safe="")
    runs_payload = _github_get(
        f"{root}/repos/{repository}/actions/workflows/{encoded_id}/runs?branch=main&per_page=20",
        token,
    )
    runs = runs_payload.get("workflow_runs")
    if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
        raise ValueError("GitHub backup health-alert run history response is invalid")
    valid_runs = [item for item in runs if isinstance(item.get("created_at"), str)]
    if valid_runs:
        latest = max(valid_runs, key=lambda item: _timestamp(item["created_at"]))
        if latest.get("status") in {"queued", "in_progress", "requested", "waiting", "pending"}:
            return {"state": "in_flight", "reason": "a backup health-alert workflow run is already in flight"}
        latest_created = _timestamp(latest["created_at"])
        if current - latest_created < timedelta(minutes=cooldown_minutes):
            return {"state": "not_due", "reason": "a recent backup health-alert workflow run suppresses duplicate dispatch"}

    dispatch_url = f"{root}/repos/{repository}/actions/workflows/{encoded_id}/dispatches"
    _github_post(dispatch_url, token, {
        "ref": "main",
        "inputs": {"alert_only": "true"},
    })
    return {
        "state": "dispatched",
        "reason": "backup health-alert schedule is stale; alert-only fallback dispatched",
        "workflow_id": workflow_id,
    }

def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com").strip()
    try:
        results = collect_watchdog_health(repository, token, api_url)
    except Exception as exc:
        status = _safe_http_status(exc)
        details = _safe_http_error_diagnostics(exc)
        fields = []
        if status is not None:
            fields.append(f"http_status={status}")
        if details["message"]:
            safe_message = re.sub(r"[^A-Za-z0-9_.-]+", "_", details["message"]).strip("_")
            fields.append(f"github_error={safe_message[:160]}")
        if details["request_id"]:
            fields.append(f"github_request_id={details['request_id']}")
        suffix = (" " + " ".join(fields)) if fields else ""
        print(f"INDEPENDENT_BACKUP_WATCHDOG=ERROR error_type={type(exc).__name__}{suffix}")
        return 2

    recovery_enabled = os.environ.get("BACKUP_AUTO_RECOVERY_ENABLED", "false").strip().lower() == "true"
    try:
        recovery = recover_missed_hourly_backup(
            repository, token, api_url, enabled=recovery_enabled
        )
    except Exception as exc:
        recovery = {"state": "dispatch_failed", "reason": f"hourly recovery check failed ({type(exc).__name__})"}
    recovery_state = str(recovery.get("state", "unknown"))
    if (
        recovery_state in {"dispatched", "pending"}
        and isinstance(recovery.get("workflow_id"), int)
        and isinstance(recovery.get("dispatched_at"), str)
    ):
        recovery = wait_for_hourly_backup_recovery(
            repository, token, api_url, recovery,
        )
        recovery_state = str(recovery.get("state", "unknown"))
    print(
        f"BACKUP_HOURLY_RECOVERY={recovery_state.upper()} "
        f"slot={recovery.get('slot', '')} next_slot={recovery.get('next_slot', '')} "
        f"reason={recovery.get('reason', '')}"
    )
    hourly_result = next((item for item in results if item["workflow"] == "hourly-database-backup.yml"), None)
    if (recovery_state == "recovered" or recovery.get("latest_slot_covered") is True) and hourly_result:
        if not hourly_result.get("healthy", False):
            hourly_result["schedule_warning"] = hourly_result.get("reason", "historical hourly slot gaps")
        hourly_result.update(
            healthy=True,
            reason=recovery.get("reason", "verified encrypted backup covers the latest due hourly slot"),
        )
    elif recovery_state in {"dispatched", "pending"} and hourly_result:
        # A dispatch is not backup evidence. Keep the slot unhealthy until the
        # exact encrypted backup job and resulting B2 artifact are verified.
        hourly_result.update(
            healthy=False,
            pending=True,
            reason="hourly encrypted backup recovery is pending; completion remains unverified",
        )
    elif recovery_state in {"approval_required", "failed", "dispatch_failed", "unknown"} and hourly_result:
        hourly_result.update(
            healthy=False,
            reason=f"{recovery.get('reason', recovery_state)}; verified backup recovery state={recovery_state}",
        )

    daily_recovery_enabled = os.environ.get("DAILY_BACKUP_AUTO_RECOVERY_ENABLED", "false").strip().lower() == "true"
    daily_state = "disabled"
    freshness_state = "disabled"
    if daily_recovery_enabled:
        try:
            daily_recovery = recover_missed_daily_backup(
                repository, token, api_url, enabled=True
            )
        except Exception as exc:
            daily_recovery = {"state": "dispatch_failed", "reason": f"daily recovery check failed ({type(exc).__name__})"}
        daily_state = str(daily_recovery.get("state", "unknown"))
        print(
            f"BACKUP_DAILY_RECOVERY={daily_state.upper()} "
            f"slot={daily_recovery.get('slot', '')} reason={daily_recovery.get('reason', '')}"
        )
        daily_result = next((item for item in results if item["workflow"] == "daily-database-backup.yml"), None)
        if daily_result and daily_state == "recovered":
            daily_result.update(healthy=True, reason=daily_recovery.get("reason", "daily backup recovered"))
        elif daily_result and daily_state == "scheduled_run_verified":
            daily_result.update(healthy=True, reason=daily_recovery.get("reason", "scheduled daily backup verified"))
        elif daily_result and daily_state in {"dispatched", "pending", "scheduled_run_observed"}:
            daily_result.update(healthy=False, pending=True, reason="daily encrypted backup recovery is pending; completion remains unverified")
        elif daily_result and daily_state != "not_due":
            daily_result.update(healthy=False, reason=daily_recovery.get("reason", "daily backup recovery is not verified"))
    else:
        print("BACKUP_DAILY_RECOVERY=DISABLED reason=dedicated_owner_flag_not_enabled")

    if recovery_enabled:
        try:
            freshness_recovery = recover_missed_freshness_slot(
                repository, token, api_url
            )
        except Exception as exc:
            freshness_recovery = {"state": "dispatch_failed", "reason": f"freshness recovery check failed ({type(exc).__name__})"}
        freshness_state = str(freshness_recovery.get("state", "unknown"))
        if (
            freshness_state in {"dispatched", "pending"}
            and isinstance(freshness_recovery.get("workflow_id"), int)
            and isinstance(freshness_recovery.get("dispatched_at"), str)
            and isinstance(freshness_recovery.get("slot"), str)
        ):
            freshness_recovery = wait_for_freshness_backup_recovery(
                repository, token, api_url, freshness_recovery,
            )
            freshness_state = str(freshness_recovery.get("state", "unknown"))
        print(
            f"BACKUP_FRESHNESS_RECOVERY={freshness_state.upper()} "
            f"slot={freshness_recovery.get('slot', '')} reason={freshness_recovery.get('reason', '')}"
        )
        freshness_result = next((item for item in results if item["workflow"] == "monitor-database-backup-freshness.yml"), None)
        if freshness_result and freshness_state == "recovered":
            if freshness_recovery.get("verified_current_run", False):
                freshness_result.update(
                    healthy=True,
                    latest_run_healthy=True,
                    reason=freshness_recovery.get("reason", "verified current read-only freshness run"),
                )
            elif freshness_result.get("latest_run_healthy", False):
                # A recovery for an older slot cannot override a stale latest
                # monitor run; only clear slot-coverage alerts when the latest
                # monitor execution itself remains inside its freshness SLO.
                freshness_result.update(healthy=True, reason=freshness_recovery.get("reason", "freshness slot recovered"))
            else:
                freshness_result.update(
                    healthy=False,
                    reason=freshness_result.get("reason", "freshness slot recovered but latest monitor execution is unhealthy"),
                )
        elif freshness_result and freshness_state == "scheduled_run_verified":
            if freshness_result.get("latest_run_healthy", False):
                freshness_result.update(healthy=True, reason=freshness_recovery.get("reason", "scheduled freshness run verified"))
            else:
                freshness_result.update(healthy=False, reason=freshness_result.get("reason", "scheduled freshness run verified but latest monitor execution is unhealthy"))
        elif freshness_result and freshness_state in {"dispatched", "pending", "scheduled_run_observed"}:
            freshness_result.update(healthy=False, pending=True, reason="backup freshness recovery is pending; completion remains unverified")
        elif freshness_result and freshness_state != "not_due":
            freshness_result.update(healthy=False, reason=freshness_recovery.get("reason", "backup freshness recovery is not verified"))

    unhealthy = []
    pending = []
    for result in results:
        if result.get("schedule_warning"):
            print(
                "INDEPENDENT_BACKUP_WATCHDOG=SCHEDULE_WARNING "
                f"workflow={result['workflow']} reason={result['schedule_warning']}"
            )
        if result.get("scheduler_warning"):
            print(
                "INDEPENDENT_BACKUP_WATCHDOG=SCHEDULER_WARNING "
                f"workflow={result['workflow']} "
                f"checked_slots={result.get('scheduler_checked_slots', 0)} "
                f"reason={result['scheduler_warning']}"
            )
        state = "PASS" if result["healthy"] else "PENDING" if result.get("pending") else "ALERT"
        print(
            f"INDEPENDENT_BACKUP_WATCHDOG={state} "
            f"workflow={result['workflow']} "
            f"checked_slots={result.get('checked_slots', 0)} "
            f"reason={result['reason']}"
        )
        if result.get("pending"):
            pending.append(result)
        elif not result["healthy"]:
            unhealthy.append(result)
    if recovery_state in {"approval_required", "failed", "dispatch_failed", "unknown"} and not any(
        item["workflow"] == "hourly-database-backup.yml" for item in results
    ):
        unhealthy.append({"workflow": "hourly-backup-recovery", "reason": "latest encrypted backup could not be verified"})
    if daily_recovery_enabled and daily_state not in {"not_due", "recovered", "dispatched", "pending", "scheduled_run_verified"}:
        unhealthy.append({"workflow": "daily-backup-recovery", "reason": "owner-enabled recovery did not complete safely"})
    if (
        recovery_enabled
        and freshness_state not in {"not_due", "recovered", "dispatched", "pending", "scheduled_run_observed", "scheduled_run_verified"}
        and not any(
            item.get("workflow") == "monitor-database-backup-freshness.yml"
            for item in results
        )
    ):
        # The freshness workflow result above already represents this recovery
        # failure when present. Add a synthetic recovery failure only when the
        # workflow inventory omitted that result, avoiding duplicate counts.
        unhealthy.append({"workflow": "freshness-backup-recovery", "reason": "owner-enabled recovery did not complete safely"})
    alert_fallback_enabled = os.environ.get(
        "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED", "false"
    ).strip().lower() == "true"
    try:
        alert_fallback = dispatch_backup_health_alert_fallback(
            repository, token, api_url,
            enabled=alert_fallback_enabled,
            unhealthy=bool(unhealthy or pending),
        )
    except Exception as exc:
        alert_fallback = {
            "state": "dispatch_failed",
            "reason": f"alert fallback dispatch failed ({type(exc).__name__})",
        }
    print(
        f"BACKUP_ALERT_FALLBACK={str(alert_fallback.get('state', 'unknown')).upper()} "
        f"reason={alert_fallback.get('reason', '')}"
    )

    if unhealthy:
        print(f"INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows={len(unhealthy)}")
        return 1
    if pending:
        print(f"INDEPENDENT_BACKUP_WATCHDOG=PENDING pending_workflows={len(pending)}")
        return PENDING_EXIT_CODE
    print("INDEPENDENT_BACKUP_WATCHDOG=HEALTHY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

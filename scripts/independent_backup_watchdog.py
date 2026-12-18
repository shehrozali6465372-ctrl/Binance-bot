"""Independent Render-scheduled watchdog for backup workflow freshness and slots.

This process runs outside GitHub Actions so it can detect a disabled or missed
GitHub Actions scheduler. It can dispatch one idempotent encrypted hourly
backup only when the explicit owner recovery flag is enabled. The database
connection used by the backup workflow remains read-only.
"""
from __future__ import annotations

import os
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from scripts.check_backup_workflow_health import (
        SCHEDULES,
        WORKFLOWS,
        _github_get,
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
        slot_runs = [
            item for item in runs
            if item.get("event") in {"schedule", "workflow_dispatch"}
        ]
        if filename == "daily-database-backup.yml":
            # A workflow-level success can still mean its conditional backup
            # job was skipped. Validate the actual backup job for the small
            # number of daily runs inside the rolling slot window.
            recent_daily_runs = []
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
            slot_runs = recent_daily_runs
            print(
                "DAILY_BACKUP_SLOT_AUDIT "
                f"runs_seen={len(runs)} candidates_24h={len(slot_runs)}"
            )
        slot_result = None
        if filename in SCHEDULES:
            schedule = SCHEDULES[filename]
            slot_result = evaluate_expected_slots(
                slot_runs,
                now=current,
                slots=schedule["slots"],
                grace_hours=schedule["grace_hours"],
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
        healthy = age_result["healthy"] and (slot_result is None or slot_result["healthy"])
        reasons = []
        if not age_result["healthy"]:
            reasons.append(age_result["reason"])
        if slot_result is not None and not slot_result["healthy"]:
            reasons.append(slot_result["reason"])
        results.append({
            "workflow": filename,
            "healthy": healthy,
            "reason": "; ".join(reasons) if reasons else age_result["reason"],
            "checked_slots": slot_result.get("checked_slots", 0) if slot_result else 0,
        })
    return results


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com").strip()
    try:
        results = collect_watchdog_health(repository, token, api_url)
    except Exception as exc:
        print(f"INDEPENDENT_BACKUP_WATCHDOG=ERROR error_type={type(exc).__name__}")
        return 2

    recovery_enabled = os.environ.get("BACKUP_AUTO_RECOVERY_ENABLED", "false").strip().lower() == "true"
    try:
        recovery = recover_missed_hourly_backup(
            repository, token, api_url, enabled=recovery_enabled
        )
    except Exception as exc:
        recovery = {"state": "dispatch_failed", "reason": f"hourly recovery check failed ({type(exc).__name__})"}
    recovery_state = str(recovery.get("state", "unknown"))
    print(
        f"BACKUP_HOURLY_RECOVERY={recovery_state.upper()} "
        f"slot={recovery.get('slot', '')} next_slot={recovery.get('next_slot', '')} "
        f"reason={recovery.get('reason', '')}"
    )
    hourly_result = next((item for item in results if item["workflow"] == "hourly-database-backup.yml"), None)
    if recovery_state in {"approval_required", "failed", "dispatch_failed", "unknown"} and hourly_result:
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
        if daily_state == "recovered":
            daily_result = next((item for item in results if item["workflow"] == "daily-database-backup.yml"), None)
            if daily_result:
                daily_result.update(healthy=True, reason=daily_recovery.get("reason", "daily backup recovered"))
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
        print(
            f"BACKUP_FRESHNESS_RECOVERY={freshness_state.upper()} "
            f"slot={freshness_recovery.get('slot', '')} reason={freshness_recovery.get('reason', '')}"
        )
        if freshness_state == "recovered":
            freshness_result = next((item for item in results if item["workflow"] == "monitor-database-backup-freshness.yml"), None)
            if freshness_result:
                freshness_result.update(healthy=True, reason=freshness_recovery.get("reason", "freshness slot recovered"))

    unhealthy = []
    for result in results:
        state = "PASS" if result["healthy"] else "ALERT"
        print(
            f"INDEPENDENT_BACKUP_WATCHDOG={state} "
            f"workflow={result['workflow']} "
            f"checked_slots={result.get('checked_slots', 0)} "
            f"reason={result['reason']}"
        )
        if not result["healthy"]:
            unhealthy.append(result)
    if recovery_state in {"approval_required", "failed", "dispatch_failed", "unknown"} and not any(
        item["workflow"] == "hourly-database-backup.yml" for item in results
    ):
        unhealthy.append({"workflow": "hourly-backup-recovery", "reason": "latest encrypted backup could not be verified"})
    if daily_recovery_enabled and daily_state not in {"not_due", "recovered", "dispatched", "pending"}:
        unhealthy.append({"workflow": "daily-backup-recovery", "reason": "owner-enabled recovery did not complete safely"})
    if recovery_enabled and freshness_state not in {"not_due", "recovered", "dispatched", "pending", "scheduled_run_observed"}:
        unhealthy.append({"workflow": "freshness-backup-recovery", "reason": "owner-enabled recovery did not complete safely"})
    if unhealthy:
        print(f"INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows={len(unhealthy)}")
        return 1
    print("INDEPENDENT_BACKUP_WATCHDOG=HEALTHY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

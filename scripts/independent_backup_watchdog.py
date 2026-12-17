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
from datetime import datetime, timezone
from typing import Any

try:
    from scripts.check_backup_workflow_health import (
        SCHEDULES,
        WORKFLOWS,
        _github_get,
        evaluate_expected_slots,
        evaluate_latest_run,
        recover_missed_hourly_backup,
    )
except ModuleNotFoundError:
    # Direct execution from Render's repository root places scripts/ on sys.path.
    from check_backup_workflow_health import (
        SCHEDULES,
        WORKFLOWS,
        _github_get,
        evaluate_expected_slots,
        evaluate_latest_run,
        recover_missed_hourly_backup,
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
        scheduled_runs = [item for item in runs if item.get("event") == "schedule"]
        slot_result = None
        if filename in SCHEDULES:
            schedule = SCHEDULES[filename]
            slot_result = evaluate_expected_slots(
                scheduled_runs,
                now=current,
                slots=schedule["slots"],
                grace_hours=schedule["grace_hours"],
                enforcement_start_utc=max(
                    schedule["enforcement_start_utc"].astimezone(timezone.utc),
                    WATCHDOG_ENFORCEMENT_START_UTC,
                ),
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
    if recovery_enabled:
        try:
            recovery = recover_missed_hourly_backup(
                repository, token, api_url, enabled=True
            )
        except Exception as exc:
            recovery = {"state": "dispatch_failed", "reason": f"hourly recovery check failed ({type(exc).__name__})"}
        recovery_state = str(recovery.get("state", "unknown"))
        print(
            f"BACKUP_HOURLY_RECOVERY={recovery_state.upper()} "
            f"reason={recovery.get('reason', '')}"
        )
    else:
        recovery_state = "disabled"
        print("BACKUP_HOURLY_RECOVERY=DISABLED reason=owner_flag_not_enabled")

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
    if recovery_enabled and recovery_state not in {"not_due", "recovered", "dispatched", "pending"}:
        unhealthy.append({"workflow": "hourly-backup-recovery", "reason": "owner-enabled recovery did not complete safely"})
    if unhealthy:
        print(f"INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows={len(unhealthy)}")
        return 1
    print("INDEPENDENT_BACKUP_WATCHDOG=HEALTHY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

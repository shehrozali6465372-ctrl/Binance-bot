"""Independent Render-scheduled watchdog for GitHub backup workflow slots.

This process runs outside GitHub Actions so it can detect a disabled or missed
GitHub Actions scheduler. It deliberately does not dispatch recovery or mutate
backup/database resources; an unhealthy result exits non-zero so Render's
independent Cron failure notification can alert the owner.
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
        _github_get,
        evaluate_expected_slots,
    )
except ModuleNotFoundError:
    # Direct execution from Render's repository root places scripts/ on sys.path.
    from check_backup_workflow_health import (
        SCHEDULES,
        _github_get,
        evaluate_expected_slots,
    )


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
    for filename, schedule in SCHEDULES.items():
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
            "?event=schedule&branch=main&per_page=100",
            token,
        )
        runs = run_payload.get("workflow_runs")
        if not isinstance(runs, list) or any(not isinstance(item, dict) for item in runs):
            raise ValueError(f"{filename} returned invalid workflow run history")
        result = evaluate_expected_slots(
            runs,
            now=current,
            slots=schedule["slots"],
            grace_hours=schedule["grace_hours"],
            enforcement_start_utc=schedule["enforcement_start_utc"],
        )
        results.append({"workflow": filename, **result})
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
    if unhealthy:
        print(f"INDEPENDENT_BACKUP_WATCHDOG=FAILED unhealthy_workflows={len(unhealthy)}")
        return 1
    print("INDEPENDENT_BACKUP_WATCHDOG=HEALTHY")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

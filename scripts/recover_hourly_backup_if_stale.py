"""Owner-gated, idempotent dispatch of the existing encrypted hourly backup."""
from __future__ import annotations

import os
import sys

try:
    from scripts.check_backup_workflow_health import recover_missed_hourly_backup
except ModuleNotFoundError:
    # Direct execution from a GitHub Actions step places scripts/ on sys.path.
    from check_backup_workflow_health import recover_missed_hourly_backup


def main() -> int:
    enabled = os.environ.get("BACKUP_AUTO_RECOVERY_ENABLED", "false").strip().lower() == "true"
    if not enabled:
        print("BACKUP_HOURLY_RECOVERY=DISABLED reason=owner_flag_not_enabled")
        return 0

    repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com").strip()
    if not repository or not token:
        print("BACKUP_HOURLY_RECOVERY=CONFIG_ERROR missing=GITHUB_REPOSITORY,GITHUB_TOKEN")
        return 2

    try:
        result = recover_missed_hourly_backup(repository, token, api_url, enabled=True)
    except Exception as exc:
        print(f"BACKUP_HOURLY_RECOVERY=ERROR error_type={type(exc).__name__}")
        return 1

    state = str(result.get("state", "unknown"))
    print(
        f"BACKUP_HOURLY_RECOVERY={state.upper()} "
        f"slot={result.get('slot', '')} next_slot={result.get('next_slot', '')} "
        f"reason={result.get('reason', '')}"
    )
    if state in {"not_due", "recovered", "dispatched", "pending"}:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

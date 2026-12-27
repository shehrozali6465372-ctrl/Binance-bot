"""Run Render's independent backup watchdog and media-ticket monitor.

The existing Render Cron service is reused, so no additional paid service is
created. Backup recovery is owner-gated and disabled by default; this entrypoint
runs the media monitor and independent GitHub backup workflow watchdog.
"""
from __future__ import annotations

import os
import subprocess
import sys


REPOSITORY = "shehrozali6465372-ctrl/Binance-bot"
MEDIA_MONITOR_TIMEOUT_SECONDS = 90
# Hourly (180s) and read-only freshness (90s) checks can run sequentially.
# Keep a bounded buffer for GitHub API latency and watchdog setup/teardown.
BACKUP_WATCHDOG_TIMEOUT_SECONDS = 420
# The child watchdog uses EX_TEMPFAIL (75) for a verified in-flight/pending state.
BACKUP_WATCHDOG_PENDING_EXIT_CODE = 75
BASE_CHILD_ENV_KEYS = ("PATH", "PYTHONPATH", "TMPDIR", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE")
MEDIA_CHILD_ENV_KEYS = (
    "POSTGRES_DSN", "POSTGRES_ALLOWED_HOST", "POSTGRES_ALLOWED_DATABASE",
    "MEDIA_RECOVERY_ENABLED", "SQUARE_API_KEY",
)
BACKUP_CHILD_ENV_KEYS = (
    "GITHUB_TOKEN", "GITHUB_REPOSITORY", "GITHUB_API_URL",
    "BACKUP_AUTO_RECOVERY_ENABLED", "DAILY_BACKUP_AUTO_RECOVERY_ENABLED",
    "BACKUP_ALERT_FALLBACK_DISPATCH_ENABLED",
)


def _child_environment(allowed_keys: tuple[str, ...], defaults: dict[str, str] | None = None) -> dict[str, str]:
    keys = (*BASE_CHILD_ENV_KEYS, *allowed_keys)
    environment = {key: os.environ[key] for key in keys if os.environ.get(key) is not None}
    if defaults:
        for key, value in defaults.items():
            environment.setdefault(key, value)
    return environment


def _run_child(command: list[str], *, environment: dict[str, str], timeout: int, label: str) -> int:
    try:
        return subprocess.run(command, check=False, env=environment, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        print(f"RENDER_BACKUP_MONITOR=TIMEOUT child={label} timeout_seconds={timeout}")
        return 124
    except OSError as exc:
        print(f"RENDER_BACKUP_MONITOR=ERROR child={label} error_type={type(exc).__name__}")
        return 127


def main() -> int:
    media_required = (
        "POSTGRES_DSN",
        "POSTGRES_ALLOWED_HOST",
        "POSTGRES_ALLOWED_DATABASE",
    )
    media_missing = [name for name in media_required if not os.environ.get(name, "").strip()]
    recovery_enabled = os.environ.get("MEDIA_RECOVERY_ENABLED", "").strip().lower()

    media_status = 2
    if recovery_enabled not in {"false", "0", "no"}:
        print("RENDER_BACKUP_MONITOR=CONFIG_ERROR MEDIA_RECOVERY_ENABLED_must_remain_false")
    elif media_missing:
        print("RENDER_BACKUP_MONITOR=CONFIG_ERROR media_monitor_missing=" + ",".join(media_missing))
    else:
        media_command = [sys.executable, "scripts/recover_media_upload_tickets.py", "--limit", "5"]
        media_status = _run_child(
            media_command,
            environment=_child_environment(MEDIA_CHILD_ENV_KEYS),
            timeout=MEDIA_MONITOR_TIMEOUT_SECONDS,
            label="media_monitor",
        )

    backup_status = 2
    if not os.environ.get("GITHUB_TOKEN", "").strip():
        print("RENDER_BACKUP_MONITOR=CONFIG_ERROR backup_watchdog_missing=GITHUB_TOKEN")
    else:
        backup_command = [sys.executable, "scripts/independent_backup_watchdog.py"]
        backup_status = _run_child(
            backup_command,
            environment=_child_environment(
                BACKUP_CHILD_ENV_KEYS,
                {"GITHUB_REPOSITORY": REPOSITORY, "GITHUB_API_URL": "https://api.github.com"},
            ),
            timeout=BACKUP_WATCHDOG_TIMEOUT_SECONDS,
            label="backup_watchdog",
        )

    if media_status != 0 or backup_status not in {0, BACKUP_WATCHDOG_PENDING_EXIT_CODE}:
        print("RENDER_BACKUP_MONITOR=FAILED media_monitor=" + str(media_status) + " backup_watchdog=" + str(backup_status))
        return 1
    if backup_status == BACKUP_WATCHDOG_PENDING_EXIT_CODE:
        print("RENDER_BACKUP_MONITOR=PENDING media_monitor=0 backup_watchdog=75 recovery_disabled=true")
        return 0
    print("RENDER_BACKUP_MONITOR=HEALTHY recovery_disabled=true")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

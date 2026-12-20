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
        media_status = subprocess.run(media_command, check=False).returncode

    backup_status = 2
    if not os.environ.get("GITHUB_TOKEN", "").strip():
        print("RENDER_BACKUP_MONITOR=CONFIG_ERROR backup_watchdog_missing=GITHUB_TOKEN")
    else:
        os.environ.setdefault("GITHUB_REPOSITORY", REPOSITORY)
        os.environ.setdefault("GITHUB_API_URL", "https://api.github.com")
        backup_command = [sys.executable, "scripts/independent_backup_watchdog.py"]
        backup_status = subprocess.run(backup_command, check=False).returncode

    if media_status != 0 or backup_status != 0:
        print("RENDER_BACKUP_MONITOR=FAILED media_monitor=" + str(media_status) + " backup_watchdog=" + str(backup_status))
        return 1
    print("RENDER_BACKUP_MONITOR=HEALTHY recovery_disabled=true")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

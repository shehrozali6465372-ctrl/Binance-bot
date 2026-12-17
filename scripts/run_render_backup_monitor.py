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
    required = (
        "POSTGRES_DSN",
        "POSTGRES_ALLOWED_HOST",
        "POSTGRES_ALLOWED_DATABASE",
        "GITHUB_TOKEN",
    )
    missing = [name for name in required if not os.environ.get(name, "").strip()]
    if missing:
        print("RENDER_BACKUP_MONITOR=CONFIG_ERROR missing=" + ",".join(missing))
        return 2

    recovery_enabled = os.environ.get("MEDIA_RECOVERY_ENABLED", "").strip().lower()
    if recovery_enabled not in {"false", "0", "no"}:
        print("RENDER_BACKUP_MONITOR=CONFIG_ERROR MEDIA_RECOVERY_ENABLED_must_remain_false")
        return 2

    os.environ.setdefault("GITHUB_REPOSITORY", REPOSITORY)
    os.environ.setdefault("GITHUB_API_URL", "https://api.github.com")

    commands = (
        [sys.executable, "scripts/recover_media_upload_tickets.py", "--limit", "5"],
        [sys.executable, "scripts/independent_backup_watchdog.py"],
    )
    results = []
    for command in commands:
        result = subprocess.run(command, check=False)
        results.append(result.returncode)
    if any(code != 0 for code in results):
        print("RENDER_BACKUP_MONITOR=FAILED media_monitor=" + str(results[0]) + " backup_watchdog=" + str(results[1]))
        return 1
    print("RENDER_BACKUP_MONITOR=HEALTHY recovery_disabled=true")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

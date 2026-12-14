"""Validate the protected AGE private identity against its public recipient only."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path


def verify_identity(identity_value: str, expected_recipient: str) -> str:
    """Return the matching recipient; never include private material in errors."""
    if not identity_value or not identity_value.strip():
        raise ValueError("protected AGE private identity is missing")
    if not expected_recipient or not re.fullmatch(r"age1[0-9a-z]{50,60}", expected_recipient):
        raise ValueError("configured public AGE recipient is missing or malformed")

    with tempfile.TemporaryDirectory(prefix="binance-age-identity-check-") as directory:
        identity_path = Path(directory) / "identity.txt"
        identity_path.write_text(identity_value.rstrip() + "\n", encoding="utf-8")
        os.chmod(identity_path, 0o600)
        try:
            result = subprocess.run(
                ["age-keygen", "-y", str(identity_path)],
                check=True, capture_output=True, text=True,
            )
        except subprocess.CalledProcessError:
            raise ValueError("protected secret is not a valid complete AGE private identity") from None
        except FileNotFoundError:
            raise ValueError("age-keygen is not installed on this runner") from None
        derived_recipient = result.stdout.strip()
        if not re.fullmatch(r"age1[0-9a-z]{50,60}", derived_recipient):
            raise ValueError("AGE private identity did not derive a valid public recipient")
        if derived_recipient != expected_recipient:
            raise ValueError("valid AGE private identity does not match BACKUP_AGE_RECIPIENT")
        return derived_recipient


def main() -> int:
    identity = os.environ.get("BACKUP_AGE_IDENTITY_PROTECTED", "")
    recipient = os.environ.get("BACKUP_AGE_RECIPIENT", "")
    verify_identity(identity, recipient)
    print("AGE_IDENTITY_VALIDATION=PASS")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"AGE_IDENTITY_VALIDATION=FAIL: {exc}")
        raise SystemExit(1)

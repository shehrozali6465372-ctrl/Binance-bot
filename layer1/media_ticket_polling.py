"""Typed, non-persistent outcomes for Binance Square media ticket polling."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


MediaTicketPollStatus = Literal["COMPLETED", "PENDING", "FAILED", "ERROR"]


@dataclass(frozen=True)
class MediaTicketPollResult:
    status: MediaTicketPollStatus
    image_url: str | None = None
    reason_code: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"COMPLETED", "PENDING", "FAILED", "ERROR"}:
            raise ValueError("media ticket poll status is invalid")
        if self.status == "COMPLETED":
            if not isinstance(self.image_url, str) or not self.image_url.strip():
                raise ValueError("completed media poll requires an image URL")
            if self.reason_code is not None:
                raise ValueError("completed media poll cannot include an error reason")
        elif self.image_url is not None:
            raise ValueError("non-completed media poll cannot include an image URL")
        if self.reason_code is not None and (
            not isinstance(self.reason_code, str)
            or not self.reason_code
            or len(self.reason_code) > 64
            or not self.reason_code.replace("_", "").isalnum()
        ):
            raise ValueError("media ticket poll reason code is invalid")

    @classmethod
    def completed(cls, image_url: str) -> "MediaTicketPollResult":
        return cls("COMPLETED", image_url=image_url.strip() if isinstance(image_url, str) else image_url)

    @classmethod
    def pending(cls, reason_code: str = "POLL_BUDGET_EXHAUSTED") -> "MediaTicketPollResult":
        return cls("PENDING", reason_code=reason_code)

    @classmethod
    def failed(cls, reason_code: str = "PROVIDER_REPORTED_FAILURE") -> "MediaTicketPollResult":
        return cls("FAILED", reason_code=reason_code)

    @classmethod
    def error(cls, reason_code: str = "POLL_REQUEST_FAILED") -> "MediaTicketPollResult":
        return cls("ERROR", reason_code=reason_code)

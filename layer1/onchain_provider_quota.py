"""Database-backed, account-wide Alchemy throughput-CU token bucket.

Alchemy documents a ten-second rolling throughput token bucket shared across
apps/chains in an account. The account's actual CU/s allowance and method costs
are supplied explicitly by deployment config; this module invents neither.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import sqlite3
from typing import Optional


class ProviderQuotaConfigurationMismatch(RuntimeError):
    pass


class ProviderQuotaCostExceedsCapacity(ValueError):
    pass


class ProviderQuotaUnavailable(RuntimeError):
    def __init__(self, wait_seconds: float):
        self.wait_seconds = float(wait_seconds)
        super().__init__(
            "Alchemy account-wide throughput quota is exhausted; no provider request was sent; "
            f"retry after at least {self.wait_seconds:.3f}s"
        )


@dataclass(frozen=True)
class ProviderQuotaDecision:
    granted: bool
    remaining_cu: float
    wait_seconds: float


def _validate(bucket_id, cu_per_second, cost_cu, config_fingerprint):
    if not isinstance(bucket_id, str) or not bucket_id.strip() or len(bucket_id) > 128:
        raise ValueError("provider quota bucket_id must be a non-empty string up to 128 characters")
    for name, value in (("cu_per_second", cu_per_second), ("cost_cu", cost_cu)):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise ValueError(f"{name} must be a positive finite number")
    if (not isinstance(config_fingerprint, str)
            or len(config_fingerprint) != 64
            or any(ch not in "0123456789abcdef" for ch in config_fingerprint)):
        raise ValueError("config_fingerprint must be a lowercase SHA-256 digest")
    capacity = float(cu_per_second) * 10.0
    if not math.isfinite(capacity) or float(cost_cu) > capacity:
        raise ProviderQuotaCostExceedsCapacity(
            "single provider request cost exceeds the configured ten-second throughput bucket"
        )
    return bucket_id.strip(), float(cu_per_second), float(cost_cu), capacity, config_fingerprint


def _same_rate(left, right):
    return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-9)


class SQLiteOnChainProviderQuotaStore:
    """SQLite parity implementation for deterministic tests and local runs."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("provider quota SQLite database path is required")
        self.conn = sqlite3.connect(database_path, timeout=30, isolation_level=None)
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.execute("""CREATE TABLE IF NOT EXISTS layer1_onchain_provider_quota_buckets (
            bucket_id TEXT PRIMARY KEY,
            capacity_cu REAL NOT NULL CHECK (capacity_cu > 0),
            refill_cu_per_second REAL NOT NULL CHECK (refill_cu_per_second > 0),
            config_fingerprint TEXT NOT NULL CHECK (length(config_fingerprint) = 64),
            available_cu REAL NOT NULL CHECK (available_cu >= 0),
            updated_at REAL NOT NULL
        )""")

    def _now(self) -> float:
        row = self.conn.execute(
            "SELECT (julianday('now') - 2440587.5) * 86400.0"
        ).fetchone()
        return float(row[0])

    def reserve(self, bucket_id: str, cu_per_second: float, cost_cu: float, *,
                config_fingerprint: str) -> ProviderQuotaDecision:
        bucket_id, rate, cost, capacity, fingerprint = _validate(
            bucket_id, cu_per_second, cost_cu, config_fingerprint,
        )
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            now = self._now()
            self.conn.execute(
                """INSERT INTO layer1_onchain_provider_quota_buckets
                   (bucket_id, capacity_cu, refill_cu_per_second, config_fingerprint, available_cu, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(bucket_id) DO NOTHING""",
                (bucket_id, capacity, rate, fingerprint, capacity, now),
            )
            row = self.conn.execute(
                """SELECT capacity_cu, refill_cu_per_second, config_fingerprint, available_cu, updated_at
                   FROM layer1_onchain_provider_quota_buckets WHERE bucket_id=?""",
                (bucket_id,),
            ).fetchone()
            if (not _same_rate(row[0], capacity) or not _same_rate(row[1], rate)
                    or row[2] != fingerprint):
                raise ProviderQuotaConfigurationMismatch(
                    "workers sharing an Alchemy quota bucket must use identical account CU/s and method-cost configuration"
                )
            elapsed = max(0.0, now - float(row[4]))
            available = min(capacity, float(row[3]) + elapsed * rate)
            if available >= cost:
                remaining, wait, granted = available - cost, 0.0, True
            else:
                remaining, wait, granted = available, (cost - available) / rate, False
            self.conn.execute(
                "UPDATE layer1_onchain_provider_quota_buckets SET available_cu=?, updated_at=? WHERE bucket_id=?",
                (remaining, now, bucket_id),
            )
            self.conn.commit()
            return ProviderQuotaDecision(granted, remaining, wait)
        except Exception:
            self.conn.rollback()
            raise

    def close(self):
        self.conn.close()


class PostgresOnChainProviderQuotaStore:
    """Cross-process PostgreSQL token bucket shared by all chain workers."""

    def __init__(self, dsn: str):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("provider quota PostgreSQL DSN is required")
        import psycopg
        self.conn = psycopg.connect(dsn.strip(), autocommit=True)

    def reserve(self, bucket_id: str, cu_per_second: float, cost_cu: float, *,
                config_fingerprint: str) -> ProviderQuotaDecision:
        bucket_id, rate, cost, capacity, fingerprint = _validate(
            bucket_id, cu_per_second, cost_cu, config_fingerprint,
        )
        with self.conn.transaction():
            self.conn.execute(
                """INSERT INTO layer1_onchain_provider_quota_buckets
                   (bucket_id, capacity_cu, refill_cu_per_second, config_fingerprint, available_cu, updated_at)
                   VALUES (%s, %s, %s, %s, %s, clock_timestamp())
                   ON CONFLICT (bucket_id) DO NOTHING""",
                (bucket_id, capacity, rate, fingerprint, capacity),
            )
            row = self.conn.execute(
                """SELECT capacity_cu, refill_cu_per_second, config_fingerprint, available_cu,
                          EXTRACT(EPOCH FROM updated_at) AS updated_epoch,
                          EXTRACT(EPOCH FROM clock_timestamp()) AS now_epoch
                   FROM layer1_onchain_provider_quota_buckets
                   WHERE bucket_id=%s FOR UPDATE""",
                (bucket_id,),
            ).fetchone()
            if (not _same_rate(row[0], capacity) or not _same_rate(row[1], rate)
                    or row[2] != fingerprint):
                raise ProviderQuotaConfigurationMismatch(
                    "workers sharing an Alchemy quota bucket must use identical account CU/s and method-cost configuration"
                )
            elapsed = max(0.0, float(row[5]) - float(row[4]))
            available = min(capacity, float(row[3]) + elapsed * rate)
            if available >= cost:
                remaining, wait, granted = available - cost, 0.0, True
            else:
                remaining, wait, granted = available, (cost - available) / rate, False
            self.conn.execute(
                "UPDATE layer1_onchain_provider_quota_buckets SET available_cu=%s, updated_at=clock_timestamp() WHERE bucket_id=%s",
                (remaining, bucket_id),
            )
            return ProviderQuotaDecision(granted, remaining, wait)

    def close(self):
        self.conn.close()

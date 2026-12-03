"""Database-backed request-rate token bucket for providers without published quotas.

The endpoint's safe requests/second and burst are deployment inputs. This module
only enforces those explicit values; it does not infer a provider limit.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import sqlite3


class ProviderRequestRateConfigurationMismatch(RuntimeError):
    pass


class ProviderRequestRateUnavailable(RuntimeError):
    def __init__(self, wait_seconds: float):
        self.wait_seconds = float(wait_seconds)
        super().__init__(
            "provider request-rate budget is exhausted; no provider request was sent; "
            f"retry after at least {self.wait_seconds:.3f}s"
        )


@dataclass(frozen=True)
class ProviderRequestRateDecision:
    granted: bool
    remaining_requests: float
    wait_seconds: float


def _validate(bucket_id, requests_per_second, burst_requests, fingerprint):
    if not isinstance(bucket_id, str) or not bucket_id.strip() or len(bucket_id) > 128:
        raise ValueError("provider request bucket_id must be a non-empty string up to 128 characters")
    if (isinstance(requests_per_second, bool)
            or not isinstance(requests_per_second, (int, float))
            or not math.isfinite(requests_per_second) or requests_per_second <= 0):
        raise ValueError("requests_per_second must be a positive finite number")
    if isinstance(burst_requests, bool) or not isinstance(burst_requests, int) or burst_requests < 1:
        raise ValueError("burst_requests must be a positive integer")
    if (not isinstance(fingerprint, str) or len(fingerprint) != 64
            or any(ch not in "0123456789abcdef" for ch in fingerprint)):
        raise ValueError("request_config_fingerprint must be a lowercase SHA-256 digest")
    return bucket_id.strip(), float(requests_per_second), int(burst_requests), fingerprint


class SQLiteOnChainProviderRequestRateStore:
    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("provider request-rate SQLite database path is required")
        self.conn = sqlite3.connect(database_path, timeout=30, isolation_level=None)
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.execute("""CREATE TABLE IF NOT EXISTS layer1_onchain_provider_request_buckets (
            bucket_id TEXT PRIMARY KEY,
            capacity_requests INTEGER NOT NULL CHECK (capacity_requests > 0),
            refill_requests_per_second REAL NOT NULL CHECK (refill_requests_per_second > 0),
            config_fingerprint TEXT NOT NULL CHECK (length(config_fingerprint) = 64),
            available_requests REAL NOT NULL CHECK (available_requests >= 0 AND available_requests <= capacity_requests),
            updated_at REAL NOT NULL
        )""")

    def _now(self):
        return float(self.conn.execute(
            "SELECT (julianday('now') - 2440587.5) * 86400.0"
        ).fetchone()[0])

    def reserve(self, bucket_id, requests_per_second, burst_requests, *, config_fingerprint):
        bucket_id, rate, capacity, fingerprint = _validate(
            bucket_id, requests_per_second, burst_requests, config_fingerprint,
        )
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            now = self._now()
            self.conn.execute(
                """INSERT INTO layer1_onchain_provider_request_buckets
                   (bucket_id, capacity_requests, refill_requests_per_second,
                    config_fingerprint, available_requests, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(bucket_id) DO NOTHING""",
                (bucket_id, capacity, rate, fingerprint, float(capacity), now),
            )
            row = self.conn.execute(
                """SELECT capacity_requests, refill_requests_per_second, config_fingerprint,
                          available_requests, updated_at
                   FROM layer1_onchain_provider_request_buckets WHERE bucket_id=?""",
                (bucket_id,),
            ).fetchone()
            if (row[0] != capacity or not math.isclose(float(row[1]), rate, rel_tol=1e-9, abs_tol=1e-9)
                    or row[2] != fingerprint):
                raise ProviderRequestRateConfigurationMismatch(
                    "workers sharing a provider request bucket must use identical rate, burst and configuration"
                )
            elapsed = max(0.0, now - float(row[4]))
            available = min(float(capacity), float(row[3]) + elapsed * rate)
            if available >= 1.0:
                remaining, wait, granted = available - 1.0, 0.0, True
            else:
                remaining, wait, granted = available, (1.0 - available) / rate, False
            self.conn.execute(
                "UPDATE layer1_onchain_provider_request_buckets SET available_requests=?, updated_at=? WHERE bucket_id=?",
                (remaining, now, bucket_id),
            )
            self.conn.commit()
            return ProviderRequestRateDecision(granted, remaining, wait)
        except Exception:
            self.conn.rollback()
            raise

    def close(self):
        self.conn.close()


class PostgresOnChainProviderRequestRateStore:
    def __init__(self, dsn: str):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("provider request-rate PostgreSQL DSN is required")
        import psycopg
        self.conn = psycopg.connect(dsn.strip(), autocommit=True)

    def reserve(self, bucket_id, requests_per_second, burst_requests, *, config_fingerprint):
        bucket_id, rate, capacity, fingerprint = _validate(
            bucket_id, requests_per_second, burst_requests, config_fingerprint,
        )
        with self.conn.transaction():
            self.conn.execute(
                """INSERT INTO layer1_onchain_provider_request_buckets
                   (bucket_id, capacity_requests, refill_requests_per_second,
                    config_fingerprint, available_requests, updated_at)
                   VALUES (%s, %s, %s, %s, %s, clock_timestamp())
                   ON CONFLICT (bucket_id) DO NOTHING""",
                (bucket_id, capacity, rate, fingerprint, float(capacity)),
            )
            row = self.conn.execute(
                """SELECT capacity_requests, refill_requests_per_second, config_fingerprint,
                          available_requests, EXTRACT(EPOCH FROM updated_at),
                          EXTRACT(EPOCH FROM clock_timestamp())
                   FROM layer1_onchain_provider_request_buckets
                   WHERE bucket_id=%s FOR UPDATE""",
                (bucket_id,),
            ).fetchone()
            if (row[0] != capacity or not math.isclose(float(row[1]), rate, rel_tol=1e-9, abs_tol=1e-9)
                    or row[2] != fingerprint):
                raise ProviderRequestRateConfigurationMismatch(
                    "workers sharing a provider request bucket must use identical rate, burst and configuration"
                )
            elapsed = max(0.0, float(row[5]) - float(row[4]))
            available = min(float(capacity), float(row[3]) + elapsed * rate)
            if available >= 1.0:
                remaining, wait, granted = available - 1.0, 0.0, True
            else:
                remaining, wait, granted = available, (1.0 - available) / rate, False
            self.conn.execute(
                "UPDATE layer1_onchain_provider_request_buckets SET available_requests=%s, updated_at=clock_timestamp() WHERE bucket_id=%s",
                (remaining, bucket_id),
            )
            return ProviderRequestRateDecision(granted, remaining, wait)

    def close(self):
        self.conn.close()

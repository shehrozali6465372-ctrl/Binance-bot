"""Durable scoped worker leases with fencing tokens.

SQLite support is for local development/tests. PostgreSQL support is the
multi-process production ownership backend; neither implementation falls back
to process-local state.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import sqlite3
from pathlib import Path
import secrets


class WorkerLeaseError(RuntimeError):
    """Base class for worker lease ownership failures."""


class WorkerLeaseUnavailable(WorkerLeaseError):
    """A different live worker currently owns this ingestion scope."""


class WorkerLeaseLost(WorkerLeaseError):
    """The supplied owner or fencing token no longer owns the scope."""


@dataclass(frozen=True)
class WorkerLease:
    network_id: str
    provider: str
    scope: str
    worker_id: str
    fencing_token: int
    expires_at: float
    owner_token: str = field(repr=False)

    @property
    def scope_identity(self) -> tuple[str, str, str]:
        return (self.network_id, self.provider, self.scope)


def _validate_identity(network_id, provider, scope, worker_id):
    values = (network_id, provider, scope, worker_id)
    if any(not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError("network, provider, scope and worker identity are required")


def _validate_scope(network_id, provider, scope, worker_id, lease_seconds):
    _validate_identity(network_id, provider, scope, worker_id)
    if (isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float))
            or not math.isfinite(lease_seconds) or lease_seconds <= 0):
        raise ValueError("lease_seconds must be a positive finite number")


def _validate_lease_shape(lease: WorkerLease) -> None:
    if not isinstance(lease, WorkerLease):
        raise WorkerLeaseLost("a valid worker lease is required")
    try:
        _validate_identity(*lease.scope_identity, lease.worker_id)
    except ValueError as exc:
        raise WorkerLeaseLost("worker lease identity is invalid") from exc
    if (isinstance(lease.fencing_token, bool)
            or not isinstance(lease.fencing_token, int) or lease.fencing_token < 1):
        raise WorkerLeaseLost("worker lease fencing token is invalid")
    if not isinstance(lease.owner_token, str) or not 32 <= len(lease.owner_token) <= 256:
        raise WorkerLeaseLost("worker lease owner token is invalid")
    if (isinstance(lease.expires_at, bool)
            or not isinstance(lease.expires_at, (int, float))
            or not math.isfinite(lease.expires_at)):
        raise WorkerLeaseLost("worker lease expiry is invalid")


class SQLiteOnChainWorkerLeaseStore:
    """SQLite-backed durable lease implementation for local tests/development."""

    def __init__(self, database_path: str):
        Path(database_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(database_path, timeout=30, isolation_level=None)
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS layer1_onchain_worker_leases (
                network_id TEXT NOT NULL,
                provider TEXT NOT NULL,
                scope TEXT NOT NULL,
                worker_id TEXT,
                owner_token TEXT,
                fencing_token INTEGER NOT NULL CHECK (fencing_token >= 0),
                expires_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (network_id, provider, scope),
                CHECK (length(trim(network_id)) > 0),
                CHECK (length(trim(provider)) > 0),
                CHECK (length(trim(scope)) > 0)
            )
        """)
        columns = {row[1] for row in self.conn.execute(
            "PRAGMA table_info(layer1_onchain_worker_leases)"
        ).fetchall()}
        if "owner_token" not in columns:
            # Invalidate pre-token leases but preserve fencing generations. A
            # stale process cannot inherit ownership after this local upgrade.
            self.conn.execute("ALTER TABLE layer1_onchain_worker_leases ADD COLUMN owner_token TEXT")
            now = self._now()
            self.conn.execute(
                "UPDATE layer1_onchain_worker_leases SET worker_id=NULL, owner_token=NULL, expires_at=?, updated_at=?",
                (now, now),
            )

    def _now(self) -> float:
        return float(self.conn.execute(
            "SELECT (julianday('now') - 2440587.5) * 86400.0"
        ).fetchone()[0])

    def acquire(self, network_id: str, provider: str, scope: str,
                worker_id: str, *, lease_seconds: float) -> WorkerLease:
        _validate_scope(network_id, provider, scope, worker_id, lease_seconds)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            now = self._now()
            row = self.conn.execute(
                """SELECT worker_id, owner_token, fencing_token, expires_at
                   FROM layer1_onchain_worker_leases
                   WHERE network_id=? AND provider=? AND scope=?""",
                (network_id, provider, scope),
            ).fetchone()
            if row and row[0] is not None and row[3] > now:
                raise WorkerLeaseUnavailable("worker lease is already held for this scope")
            token = (row[2] + 1) if row else 1
            owner_token = secrets.token_urlsafe(32)
            expires_at = now + float(lease_seconds)
            self.conn.execute(
                """INSERT INTO layer1_onchain_worker_leases
                   (network_id, provider, scope, worker_id, owner_token, fencing_token, expires_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(network_id, provider, scope) DO UPDATE SET
                     worker_id=excluded.worker_id,
                     owner_token=excluded.owner_token,
                     fencing_token=excluded.fencing_token,
                     expires_at=excluded.expires_at,
                     updated_at=excluded.updated_at""",
                (network_id, provider, scope, worker_id, owner_token, token, expires_at, now),
            )
            self.conn.commit()
            return WorkerLease(network_id, provider, scope, worker_id, token, expires_at, owner_token)
        except Exception:
            self.conn.rollback()
            raise

    def renew(self, lease: WorkerLease, *, lease_seconds: float) -> WorkerLease:
        _validate_lease_shape(lease)
        _validate_scope(*lease.scope_identity, lease.worker_id, lease_seconds)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            now = self._now()
            expires_at = now + float(lease_seconds)
            cursor = self.conn.execute(
                """UPDATE layer1_onchain_worker_leases
                   SET expires_at=?, updated_at=?
                   WHERE network_id=? AND provider=? AND scope=?
                     AND worker_id=? AND owner_token=? AND fencing_token=? AND expires_at>?""",
                (expires_at, now, *lease.scope_identity, lease.worker_id,
                 lease.owner_token, lease.fencing_token, now),
            )
            if cursor.rowcount != 1:
                raise WorkerLeaseLost("worker lease owner or fencing token is no longer current")
            self.conn.commit()
            return WorkerLease(*lease.scope_identity, lease.worker_id,
                               lease.fencing_token, expires_at, lease.owner_token)
        except Exception:
            self.conn.rollback()
            raise

    def release(self, lease: WorkerLease) -> None:
        _validate_lease_shape(lease)
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            now = self._now()
            cursor = self.conn.execute(
                """UPDATE layer1_onchain_worker_leases
                   SET worker_id=NULL, owner_token=NULL, expires_at=?, updated_at=?
                   WHERE network_id=? AND provider=? AND scope=?
                     AND worker_id=? AND owner_token=? AND fencing_token=? AND expires_at>?""",
                (now, now, *lease.scope_identity, lease.worker_id,
                 lease.owner_token, lease.fencing_token, now),
            )
            if cursor.rowcount != 1:
                raise WorkerLeaseLost("worker lease owner or fencing token is no longer current")
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

    def close(self):
        self.conn.close()


class PostgresOnChainWorkerLeaseStore:
    """PostgreSQL-backed distributed worker ownership and fencing."""

    def __init__(self, dsn: str):
        if not isinstance(dsn, str) or not dsn.strip():
            raise ValueError("an explicit PostgreSQL DSN is required")
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("PostgreSQL worker leases require psycopg 3") from exc
        self.conn = psycopg.connect(dsn, autocommit=True)

    def acquire(self, network_id: str, provider: str, scope: str,
                worker_id: str, *, lease_seconds: float) -> WorkerLease:
        _validate_scope(network_id, provider, scope, worker_id, lease_seconds)
        owner_token = secrets.token_urlsafe(32)
        with self.conn.transaction():
            row = self.conn.execute(
                """INSERT INTO layer1_onchain_worker_leases
                   (network_id, provider, scope, worker_id, owner_token, fencing_token, expires_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, 1,
                           clock_timestamp() + make_interval(secs => %s), clock_timestamp())
                   ON CONFLICT (network_id, provider, scope) DO UPDATE
                   SET worker_id=EXCLUDED.worker_id,
                       owner_token=EXCLUDED.owner_token,
                       fencing_token=layer1_onchain_worker_leases.fencing_token + 1,
                       expires_at=clock_timestamp() + make_interval(secs => %s),
                       updated_at=clock_timestamp()
                   WHERE layer1_onchain_worker_leases.worker_id IS NULL
                      OR layer1_onchain_worker_leases.expires_at <= clock_timestamp()
                   RETURNING fencing_token, extract(epoch FROM expires_at)""",
                (network_id, provider, scope, worker_id, owner_token,
                 float(lease_seconds), float(lease_seconds)),
            ).fetchone()
            if row is None:
                raise WorkerLeaseUnavailable("worker lease is already held for this scope")
            return WorkerLease(network_id, provider, scope, worker_id, int(row[0]), float(row[1]), owner_token)

    def renew(self, lease: WorkerLease, *, lease_seconds: float) -> WorkerLease:
        _validate_lease_shape(lease)
        _validate_scope(*lease.scope_identity, lease.worker_id, lease_seconds)
        with self.conn.transaction():
            row = self.conn.execute(
                """UPDATE layer1_onchain_worker_leases
                   SET expires_at=clock_timestamp() + make_interval(secs => %s),
                       updated_at=clock_timestamp()
                   WHERE network_id=%s AND provider=%s AND scope=%s
                     AND worker_id=%s AND owner_token=%s AND fencing_token=%s
                     AND expires_at > clock_timestamp()
                   RETURNING extract(epoch FROM expires_at)""",
                (float(lease_seconds), *lease.scope_identity, lease.worker_id,
                 lease.owner_token, lease.fencing_token),
            ).fetchone()
            if row is None:
                raise WorkerLeaseLost("worker lease owner or fencing token is no longer current")
            return WorkerLease(*lease.scope_identity, lease.worker_id,
                               lease.fencing_token, float(row[0]), lease.owner_token)

    def release(self, lease: WorkerLease) -> None:
        _validate_lease_shape(lease)
        with self.conn.transaction():
            row = self.conn.execute(
                """UPDATE layer1_onchain_worker_leases
                   SET worker_id=NULL, owner_token=NULL, expires_at=clock_timestamp(),
                       updated_at=clock_timestamp()
                   WHERE network_id=%s AND provider=%s AND scope=%s
                     AND worker_id=%s AND owner_token=%s AND fencing_token=%s
                     AND expires_at > clock_timestamp()
                   RETURNING fencing_token""",
                (*lease.scope_identity, lease.worker_id, lease.owner_token, lease.fencing_token),
            ).fetchone()
            if row is None:
                raise WorkerLeaseLost("worker lease owner or fencing token is no longer current")

    def close(self):
        self.conn.close()


def validate_sqlite_worker_lease(conn, lease: WorkerLease, scope_identity) -> None:
    _validate_lease_shape(lease)
    if tuple(scope_identity or ()) != lease.scope_identity:
        raise WorkerLeaseLost("worker lease scope does not match ingestion scope")
    now = float(conn.execute(
        "SELECT (julianday('now') - 2440587.5) * 86400.0"
    ).fetchone()[0])
    row = conn.execute(
        """SELECT worker_id, owner_token, fencing_token, expires_at
           FROM layer1_onchain_worker_leases
           WHERE network_id=? AND provider=? AND scope=?""",
        lease.scope_identity,
    ).fetchone()
    if (row is None or row[0] != lease.worker_id or row[1] != lease.owner_token
            or row[2] != lease.fencing_token or row[3] <= now):
        raise WorkerLeaseLost("worker lease expired or fencing token is stale")


def validate_postgres_worker_lease(conn, lease: WorkerLease, scope_identity) -> None:
    _validate_lease_shape(lease)
    if tuple(scope_identity or ()) != lease.scope_identity:
        raise WorkerLeaseLost("worker lease scope does not match ingestion scope")
    row = conn.execute(
        """SELECT worker_id, owner_token, fencing_token
           FROM layer1_onchain_worker_leases
           WHERE network_id=%s AND provider=%s AND scope=%s
             AND worker_id=%s AND owner_token=%s AND fencing_token=%s
             AND expires_at > clock_timestamp()
           FOR UPDATE""",
        (*lease.scope_identity, lease.worker_id, lease.owner_token, lease.fencing_token),
    ).fetchone()
    if row is None:
        raise WorkerLeaseLost("worker lease expired or fencing token is stale")

"""Small durable SQLite queue for the isolated inference service."""

from __future__ import annotations

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class IdempotencyConflict(RuntimeError):
    pass


class CapacityExceeded(RuntimeError):
    pass


class Store:
    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS service_schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            applied = connection.execute(
                "SELECT 1 FROM service_schema_migrations WHERE version = 1"
            ).fetchone()
            if applied is None:
                connection.execute(
                    """
                    CREATE TABLE service_jobs (
                        id TEXT PRIMARY KEY,
                        idempotency_key TEXT UNIQUE,
                        fingerprint TEXT NOT NULL,
                        status TEXT NOT NULL CHECK(status IN (
                            'queued', 'processing', 'completed', 'failed', 'cancelled'
                        )),
                        progress INTEGER,
                        image_path TEXT NOT NULL,
                        audio_path TEXT NOT NULL,
                        duration_seconds REAL NOT NULL,
                        prompt TEXT,
                        resolution TEXT NOT NULL,
                        output_path TEXT,
                        output_size_bytes INTEGER,
                        error_code TEXT,
                        cancellation_requested INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        started_at TEXT,
                        completed_at TEXT
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX idx_service_jobs_status ON service_jobs(status, created_at)"
                )
                connection.execute(
                    "INSERT INTO service_schema_migrations(version, applied_at) VALUES (1, ?)",
                    (_now(),),
                )
        if os.name == "posix":
            os.chmod(self.database_path, 0o600)

    def create_job(
        self,
        *,
        job_id: str,
        idempotency_key: str | None,
        fingerprint: str,
        image_path: str,
        audio_path: str,
        duration_seconds: float,
        prompt: str | None,
        resolution: str,
        max_active_jobs: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if idempotency_key:
                existing = connection.execute(
                    "SELECT * FROM service_jobs WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    if existing["fingerprint"] != fingerprint:
                        raise IdempotencyConflict("Idempotency key reutilizada")
                    return _row(existing), False
            connection.execute(
                """
                INSERT INTO service_jobs(
                    id, idempotency_key, fingerprint, status, image_path, audio_path,
                    duration_seconds, prompt, resolution, created_at, updated_at
                ) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    idempotency_key,
                    fingerprint,
                    image_path,
                    audio_path,
                    duration_seconds,
                    prompt,
                    resolution,
                    now,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM service_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if max_active_jobs is not None:
                active = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM service_jobs
                    WHERE status IN ('queued', 'processing')
                    """
                ).fetchone()
                if active["total"] > max_active_jobs:
                    raise CapacityExceeded("Limite de jobs ativos atingido")
        return _row(row), True

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM service_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return _row(row) if row is not None else None

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM service_jobs ORDER BY rowid").fetchall()
        return [_row(row) for row in rows]

    def recover_pending(self) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id FROM service_jobs
                WHERE status IN ('queued', 'processing')
                ORDER BY created_at, rowid
                """
            ).fetchall()
        return [row["id"] for row in rows]

    def claim(self, job_id: str) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE service_jobs SET status = 'processing', started_at = COALESCE(started_at, ?),
                    progress = COALESCE(progress, 1), updated_at = ?
                WHERE id = ? AND status IN ('queued', 'processing')
                    AND cancellation_requested = 0
                """,
                (now, now, job_id),
            )
            if cursor.rowcount == 0:
                return None
        return self.get(job_id)

    def request_cancel(self, job_id: str) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE service_jobs
                SET cancellation_requested = 1,
                    status = CASE WHEN status = 'queued' THEN 'cancelled' ELSE status END,
                    completed_at = CASE WHEN status = 'queued' THEN ? ELSE completed_at END,
                    updated_at = ?
                WHERE id = ? AND status IN ('queued', 'processing')
                """,
                (now, now, job_id),
            )
        return self.get(job_id)

    def complete(self, job_id: str, output_path: str, output_size_bytes: int) -> dict[str, Any]:
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE service_jobs SET status = 'completed', progress = 100,
                    output_path = ?, output_size_bytes = ?, completed_at = ?, updated_at = ?
                WHERE id = ? AND status = 'processing' AND cancellation_requested = 0
                """,
                (output_path, output_size_bytes, now, now, job_id),
            )
        result = self.get(job_id)
        if result is None:
            raise KeyError(job_id)
        return result

    def fail(self, job_id: str, code: str) -> dict[str, Any]:
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE service_jobs SET status = 'failed', error_code = ?,
                    completed_at = ?, updated_at = ?
                WHERE id = ? AND status IN ('queued', 'processing')
                """,
                (code, now, now, job_id),
            )
        result = self.get(job_id)
        if result is None:
            raise KeyError(job_id)
        return result

    def cancel(self, job_id: str) -> dict[str, Any]:
        now = _now()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE service_jobs SET status = 'cancelled', cancellation_requested = 1,
                    completed_at = ?, updated_at = ?
                WHERE id = ? AND status IN ('queued', 'processing')
                """,
                (now, now, job_id),
            )
        result = self.get(job_id)
        if result is None:
            raise KeyError(job_id)
        return result

    def counts(self) -> dict[str, int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS total FROM service_jobs GROUP BY status"
            ).fetchall()
        return {row["status"]: row["total"] for row in rows}

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("PRAGMA foreign_keys = ON")
        return connection


def _row(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result["cancellation_requested"] = bool(result["cancellation_requested"])
    return result


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

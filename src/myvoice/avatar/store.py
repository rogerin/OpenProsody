"""Additive SQLite persistence for talking-avatar generation jobs."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from myvoice.avatar.domain import (
    AvatarDomainError,
    AvatarStatus,
    ensure_progress,
    ensure_transition,
)
from myvoice.config import ensure_private_directory

_AVATAR_SCHEMA_VERSION = 1
_AVATAR_MIGRATION_V1 = (
    """
    CREATE TABLE avatar_generations (
        id TEXT PRIMARY KEY,
        retry_of_id TEXT REFERENCES avatar_generations(id) ON DELETE SET NULL,
        provider TEXT NOT NULL,
        provider_job_id TEXT,
        idempotency_key TEXT,
        request_fingerprint TEXT NOT NULL
            CHECK(length(request_fingerprint) = 64
                AND request_fingerprint NOT GLOB '*[^0-9a-f]*'),
        status TEXT NOT NULL DEFAULT 'queued'
            CHECK(status IN (
                'queued', 'processing', 'encoding', 'completed',
                'failed', 'cancelled', 'expired'
            )),
        progress INTEGER CHECK(progress IS NULL OR (progress >= 0 AND progress <= 100)),
        image_path TEXT NOT NULL,
        image_sha256 TEXT NOT NULL,
        image_mime_type TEXT NOT NULL,
        image_size_bytes INTEGER NOT NULL CHECK(image_size_bytes >= 0),
        image_width INTEGER,
        image_height INTEGER,
        audio_path TEXT NOT NULL,
        audio_sha256 TEXT NOT NULL,
        audio_mime_type TEXT NOT NULL,
        audio_size_bytes INTEGER NOT NULL CHECK(audio_size_bytes >= 0),
        audio_duration_seconds REAL NOT NULL CHECK(audio_duration_seconds > 0),
        audio_sample_rate INTEGER,
        audio_channels INTEGER,
        prompt TEXT,
        negative_prompt TEXT,
        seed INTEGER,
        duration_seconds REAL NOT NULL CHECK(duration_seconds > 0),
        fps INTEGER,
        resolution TEXT,
        aspect_ratio TEXT,
        settings_json TEXT NOT NULL DEFAULT '{}',
        output_path TEXT,
        output_mime_type TEXT,
        output_size_bytes INTEGER,
        error_code TEXT,
        error_message TEXT,
        cancellation_requested_at TEXT,
        consent_version TEXT NOT NULL CHECK(consent_version GLOB '*[A-Za-z0-9]*'),
        consented_at TEXT NOT NULL,
        queued_at TEXT NOT NULL,
        started_at TEXT,
        completed_at TEXT,
        expires_at TEXT,
        cleanup_completed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE avatar_generation_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        generation_id TEXT NOT NULL REFERENCES avatar_generations(id) ON DELETE CASCADE,
        level TEXT NOT NULL CHECK(level IN ('info', 'error')),
        stage TEXT,
        status TEXT CHECK(status IS NULL OR status IN (
            'queued', 'processing', 'encoding', 'completed',
            'failed', 'cancelled', 'expired'
        )),
        progress INTEGER CHECK(progress IS NULL OR (progress >= 0 AND progress <= 100)),
        message TEXT NOT NULL,
        details_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX uq_avatar_generations_idempotency_key
        ON avatar_generations(idempotency_key)
        WHERE idempotency_key IS NOT NULL
    """,
    """
    CREATE UNIQUE INDEX uq_avatar_generations_provider_job
        ON avatar_generations(provider, provider_job_id)
        WHERE provider_job_id IS NOT NULL
    """,
    """
    CREATE INDEX idx_avatar_generations_status_created
        ON avatar_generations(status, created_at, id)
    """,
    """
    CREATE INDEX idx_avatar_generations_retry_of ON avatar_generations(retry_of_id)
    """,
    """
    CREATE INDEX idx_avatar_generations_created
        ON avatar_generations(created_at DESC, id DESC)
    """,
    """
    CREATE INDEX idx_avatar_generation_events_timeline
        ON avatar_generation_events(generation_id, id)
    """,
)


class AvatarCapacityError(RuntimeError):
    """Raised when an atomic insert would exceed the active-job limit."""


class AvatarStore:
    """Persist avatar jobs alongside, but independently from, existing voice data."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)

    def initialize(self) -> None:
        ensure_private_directory(self.database_path.parent)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS avatar_schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )
                """
            )
            rows = connection.execute(
                "SELECT version FROM avatar_schema_migrations ORDER BY version"
            ).fetchall()
            applied_versions = {row["version"] for row in rows}
            unsupported_versions = {
                version
                for version in applied_versions
                if version < 1 or version > _AVATAR_SCHEMA_VERSION
            }
            if unsupported_versions:
                raise RuntimeError(
                    f"Versão de schema de avatar incompatível: {sorted(unsupported_versions)}"
                )
            if 1 not in applied_versions:
                for statement in _AVATAR_MIGRATION_V1:
                    connection.execute(statement)
                connection.execute(
                    "INSERT INTO avatar_schema_migrations (version, applied_at) VALUES (?, ?)",
                    (1, _utc_now()),
                )
            recorded_versions = [
                row["version"]
                for row in connection.execute(
                    "SELECT version FROM avatar_schema_migrations ORDER BY version"
                ).fetchall()
            ]
            if recorded_versions != list(range(1, _AVATAR_SCHEMA_VERSION + 1)):
                raise RuntimeError(f"Histórico de schema de avatar inválido: {recorded_versions}")
        self._secure_database_files()

    def create_generation(
        self,
        *,
        provider: str,
        image_path: str,
        image_sha256: str,
        image_mime_type: str,
        image_size_bytes: int,
        audio_path: str,
        audio_sha256: str,
        audio_mime_type: str,
        audio_size_bytes: int,
        audio_duration_seconds: float,
        duration_seconds: float,
        consent_version: str,
        request_fingerprint: str,
        generation_id: str | None = None,
        retry_of_id: str | None = None,
        provider_job_id: str | None = None,
        idempotency_key: str | None = None,
        image_width: int | None = None,
        image_height: int | None = None,
        audio_sample_rate: int | None = None,
        audio_channels: int | None = None,
        prompt: str | None = None,
        negative_prompt: str | None = None,
        seed: int | None = None,
        fps: int | None = None,
        resolution: str | None = None,
        aspect_ratio: str | None = None,
        settings: Mapping[str, Any] | None = None,
        expires_at: str | None = None,
        max_active_jobs: int | None = None,
    ) -> dict[str, Any]:
        normalized_consent_version = consent_version.strip() if consent_version else ""
        if not normalized_consent_version:
            raise ValueError("consent_version não pode ficar vazio")
        generation_id = _validated_generation_id(
            str(uuid4()) if generation_id is None else generation_id
        )
        request_fingerprint = _validated_sha256(
            request_fingerprint, field_name="request_fingerprint"
        )
        if provider_job_id is not None:
            provider_job_id = _validated_safe_id(provider_job_id, field_name="provider_job_id")
        now = _utc_now()
        settings_json = json.dumps(
            dict(settings or {}), ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO avatar_generations (
                    id, retry_of_id, provider, provider_job_id, idempotency_key,
                    request_fingerprint, status, progress,
                    image_path, image_sha256, image_mime_type,
                    image_size_bytes, image_width, image_height, audio_path, audio_sha256,
                    audio_mime_type, audio_size_bytes, audio_duration_seconds,
                    audio_sample_rate, audio_channels, prompt, negative_prompt, seed,
                    duration_seconds, fps, resolution, aspect_ratio, settings_json,
                    consent_version, consented_at, queued_at, expires_at, created_at, updated_at
                ) VALUES (
                    :id, :retry_of_id, :provider, :provider_job_id, :idempotency_key,
                    :request_fingerprint,
                    'queued', NULL, :image_path, :image_sha256, :image_mime_type,
                    :image_size_bytes, :image_width, :image_height, :audio_path, :audio_sha256,
                    :audio_mime_type, :audio_size_bytes, :audio_duration_seconds,
                    :audio_sample_rate, :audio_channels, :prompt, :negative_prompt, :seed,
                    :duration_seconds, :fps, :resolution, :aspect_ratio, :settings_json,
                    :consent_version, :consented_at, :queued_at, :expires_at, :created_at,
                    :updated_at
                )
                """,
                {
                    "id": generation_id,
                    "retry_of_id": retry_of_id,
                    "provider": provider,
                    "provider_job_id": provider_job_id,
                    "idempotency_key": idempotency_key,
                    "request_fingerprint": request_fingerprint,
                    "image_path": image_path,
                    "image_sha256": image_sha256,
                    "image_mime_type": image_mime_type,
                    "image_size_bytes": image_size_bytes,
                    "image_width": image_width,
                    "image_height": image_height,
                    "audio_path": audio_path,
                    "audio_sha256": audio_sha256,
                    "audio_mime_type": audio_mime_type,
                    "audio_size_bytes": audio_size_bytes,
                    "audio_duration_seconds": audio_duration_seconds,
                    "audio_sample_rate": audio_sample_rate,
                    "audio_channels": audio_channels,
                    "prompt": prompt,
                    "negative_prompt": negative_prompt,
                    "seed": seed,
                    "duration_seconds": duration_seconds,
                    "fps": fps,
                    "resolution": resolution,
                    "aspect_ratio": aspect_ratio,
                    "settings_json": settings_json,
                    "consent_version": normalized_consent_version,
                    "consented_at": now,
                    "queued_at": now,
                    "expires_at": expires_at,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            if max_active_jobs is not None:
                active = connection.execute(
                    """
                    SELECT COUNT(*) AS total FROM avatar_generations
                    WHERE status IN ('queued', 'processing', 'encoding')
                    """
                ).fetchone()
                assert active is not None
                if active["total"] > max_active_jobs:
                    raise AvatarCapacityError("Limite de gerações ativas atingido")
        generation = self.get(generation_id)
        assert generation is not None
        return generation

    def get(self, generation_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
        return _generation_row(row)

    def list(self, *, limit: int = 25) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 250))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM avatar_generations
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (bounded_limit,),
            ).fetchall()
        return [_generation_row(row) for row in rows]

    def get_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM avatar_generations WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        return _generation_row(row)

    def claim(self, generation_id: str) -> dict[str, Any] | None:
        """Atomically claim a queued generation for one worker."""
        now = _utc_now()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE avatar_generations
                SET status = 'processing', started_at = COALESCE(started_at, ?), updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (now, now, generation_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
        return _generation_row(row)

    def attach_provider_job(self, generation_id: str, provider_job_id: str) -> dict[str, Any]:
        """Atomically attach the provider id while processing, allowing safe replay."""
        normalized_provider_job_id = _validated_safe_id(
            provider_job_id, field_name="provider_job_id"
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
            if row["status"] != AvatarStatus.PROCESSING:
                raise AvatarDomainError("O job do provider só pode ser anexado durante processing")
            existing_provider_job_id = row["provider_job_id"]
            if existing_provider_job_id is not None:
                if existing_provider_job_id != normalized_provider_job_id:
                    raise AvatarDomainError("A geração já possui outro job de provider")
                return_value = row
            else:
                connection.execute(
                    """
                    UPDATE avatar_generations
                    SET provider_job_id = ?, updated_at = ?
                    WHERE id = ? AND status = 'processing' AND provider_job_id IS NULL
                    """,
                    (normalized_provider_job_id, _utc_now(), generation_id),
                )
                return_value = connection.execute(
                    "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
                ).fetchone()
        generation = _generation_row(return_value)
        assert generation is not None
        return generation

    def count_active(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS total FROM avatar_generations
                WHERE status IN ('queued', 'processing', 'encoding')
                """
            ).fetchone()
        assert row is not None
        return int(row["total"])

    def delete(self, generation_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM avatar_generations WHERE id = ?", (generation_id,)
            )
        return cursor.rowcount == 1

    def update_progress(self, generation_id: str, progress: int | None) -> dict[str, Any]:
        """Update progress for active work without changing its status."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
            if row["status"] not in {AvatarStatus.PROCESSING, AvatarStatus.ENCODING}:
                raise AvatarDomainError(
                    f"Progresso não pode ser atualizado no status {row['status']}"
                )
            target_progress = ensure_progress(row["progress"], progress)
            connection.execute(
                """
                UPDATE avatar_generations
                SET progress = ?, updated_at = ?
                WHERE id = ?
                """,
                (target_progress, _utc_now(), generation_id),
            )
            updated = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
        generation = _generation_row(updated)
        assert generation is not None
        return generation

    def transition(
        self,
        generation_id: str,
        *,
        status: AvatarStatus | str,
        progress: int | None = None,
        provider_job_id: str | None = None,
        output_path: str | None = None,
        output_mime_type: str | None = None,
        output_size_bytes: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> dict[str, Any]:
        """Atomically apply one valid state transition and its related metadata."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            updated = self._transition_on_connection(
                connection,
                generation_id,
                status=status,
                progress=progress,
                provider_job_id=provider_job_id,
                output_path=output_path,
                output_mime_type=output_mime_type,
                output_size_bytes=output_size_bytes,
                error_code=error_code,
                error_message=error_message,
            )
        generation = _generation_row(updated)
        assert generation is not None
        return generation

    def transition_with_event(
        self,
        generation_id: str,
        *,
        status: AvatarStatus | str,
        event_level: str,
        event_message: str,
        progress: int | None = None,
        provider_job_id: str | None = None,
        output_path: str | None = None,
        output_mime_type: str | None = None,
        output_size_bytes: int | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        event_stage: str | None = None,
        event_details: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Commit a state transition and its resulting event snapshot atomically."""
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            updated = self._transition_on_connection(
                connection,
                generation_id,
                status=status,
                progress=progress,
                provider_job_id=provider_job_id,
                output_path=output_path,
                output_mime_type=output_mime_type,
                output_size_bytes=output_size_bytes,
                error_code=error_code,
                error_message=error_message,
            )
            event_row = self._append_event_on_connection(
                connection,
                generation_id,
                level=event_level,
                message=event_message,
                stage=event_stage,
                details=event_details,
            )
        generation = _generation_row(updated)
        event = _event_row(event_row)
        assert generation is not None
        assert event is not None
        return generation, event

    def _transition_on_connection(
        self,
        connection: sqlite3.Connection,
        generation_id: str,
        *,
        status: AvatarStatus | str,
        progress: int | None,
        provider_job_id: str | None,
        output_path: str | None,
        output_mime_type: str | None,
        output_size_bytes: int | None,
        error_code: str | None,
        error_message: str | None,
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
        target_status = ensure_transition(row["status"], status)
        target_progress = ensure_progress(row["progress"], progress)
        target_output_path = output_path or row["output_path"]
        if target_status is AvatarStatus.COMPLETED:
            if target_progress != 100:
                raise AvatarDomainError("Uma geração concluída deve ter progresso 100")
            if not target_output_path:
                raise AvatarDomainError("Uma geração concluída deve ter vídeo de saída")
        normalized_error_code = error_code.strip() if error_code else None
        normalized_error_message = error_message.strip() if error_message else None
        if target_status is AvatarStatus.FAILED and (
            not normalized_error_code or not normalized_error_message
        ):
            raise AvatarDomainError("Uma geração com falha deve ter código e mensagem de erro")
        now = _utc_now()
        started_at = row["started_at"]
        if target_status is AvatarStatus.PROCESSING and started_at is None:
            started_at = now
        completed_at = row["completed_at"]
        if target_status in {
            AvatarStatus.COMPLETED,
            AvatarStatus.FAILED,
            AvatarStatus.CANCELLED,
            AvatarStatus.EXPIRED,
        }:
            completed_at = completed_at or now
        connection.execute(
            """
            UPDATE avatar_generations
            SET status = ?, progress = ?,
                provider_job_id = COALESCE(?, provider_job_id),
                output_path = COALESCE(?, output_path),
                output_mime_type = COALESCE(?, output_mime_type),
                output_size_bytes = COALESCE(?, output_size_bytes),
                error_code = COALESCE(?, error_code),
                error_message = COALESCE(?, error_message),
                started_at = ?, completed_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                target_status.value,
                target_progress,
                provider_job_id,
                output_path,
                output_mime_type,
                output_size_bytes,
                normalized_error_code,
                normalized_error_message,
                started_at,
                completed_at,
                now,
                generation_id,
            ),
        )
        updated = connection.execute(
            "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
        ).fetchone()
        assert updated is not None
        return updated

    def request_cancellation(self, generation_id: str) -> dict[str, Any]:
        """Cancel queued work immediately or flag active work for cooperative cancellation."""
        now = _utc_now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
            if row["status"] == AvatarStatus.QUEUED:
                ensure_transition(row["status"], AvatarStatus.CANCELLED)
                connection.execute(
                    """
                    UPDATE avatar_generations
                    SET status = 'cancelled', cancellation_requested_at = ?,
                        completed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, now, generation_id),
                )
            elif row["status"] in {AvatarStatus.PROCESSING, AvatarStatus.ENCODING}:
                connection.execute(
                    """
                    UPDATE avatar_generations
                    SET cancellation_requested_at = COALESCE(cancellation_requested_at, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, generation_id),
                )
            updated = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
        generation = _generation_row(updated)
        assert generation is not None
        return generation

    def append_event(
        self,
        generation_id: str,
        *,
        level: str,
        message: str,
        stage: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._append_event_on_connection(
                connection,
                generation_id,
                level=level,
                message=message,
                stage=stage,
                details=details,
            )
        event = _event_row(row)
        assert event is not None
        return event

    def _append_event_on_connection(
        self,
        connection: sqlite3.Connection,
        generation_id: str,
        *,
        level: str,
        message: str,
        stage: str | None,
        details: Mapping[str, Any] | None,
    ) -> sqlite3.Row:
        normalized_level = level.strip().lower()
        if normalized_level not in {"info", "error"}:
            raise ValueError("Nível de evento de avatar inválido")
        normalized_message = " ".join(message.split())[:1000]
        if not normalized_message:
            raise ValueError("A mensagem do evento de avatar não pode ficar vazia")
        normalized_stage = " ".join(stage.split())[:100] if stage else None
        details_json = json.dumps(
            dict(details or {}), ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        generation = connection.execute(
            "SELECT status, progress FROM avatar_generations WHERE id = ?", (generation_id,)
        ).fetchone()
        if generation is None:
            raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
        cursor = connection.execute(
            """
            INSERT INTO avatar_generation_events (
                generation_id, level, stage, status, progress,
                message, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                generation_id,
                normalized_level,
                normalized_stage,
                generation["status"],
                generation["progress"],
                normalized_message,
                details_json,
                _utc_now(),
            ),
        )
        row = connection.execute(
            "SELECT * FROM avatar_generation_events WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
        assert row is not None
        return row

    def list_events(self, generation_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 250))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM avatar_generation_events
                WHERE generation_id = ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (generation_id, bounded_limit),
            ).fetchall()
        return [_event_row(row) for row in rows]

    def recover_pending(self) -> list[str]:
        """Return active job ids in FIFO order for restart reconciliation."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id FROM avatar_generations
                WHERE status IN ('queued', 'processing', 'encoding')
                ORDER BY created_at ASC, rowid ASC
                """
            ).fetchall()
        return [row["id"] for row in rows]

    def list_due_cleanup(self, now: str) -> list[dict[str, Any]]:
        """Return every expired or due completed job still awaiting asset cleanup."""
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM avatar_generations
                WHERE cleanup_completed_at IS NULL
                  AND (
                    status = 'expired'
                    OR (status = 'completed' AND expires_at IS NOT NULL AND expires_at <= ?)
                  )
                ORDER BY expires_at ASC, created_at ASC, rowid ASC
                """,
                (now,),
            ).fetchall()
        return [_generation_row(row) for row in rows]

    def mark_cleanup_completed(self, generation_id: str) -> dict[str, Any]:
        now = _utc_now()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE avatar_generations
                SET cleanup_completed_at = ?, updated_at = ?
                WHERE id = ? AND status = 'expired' AND cleanup_completed_at IS NULL
                """,
                (now, now, generation_id),
            )
            if cursor.rowcount == 0:
                row = connection.execute(
                    "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
                ).fetchone()
                if row is None:
                    raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
                if row["status"] != AvatarStatus.EXPIRED:
                    raise AvatarDomainError("Somente gerações expiradas podem concluir cleanup")
            row = connection.execute(
                "SELECT * FROM avatar_generations WHERE id = ?", (generation_id,)
            ).fetchone()
        generation = _generation_row(row)
        assert generation is not None
        return generation

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.row_factory = sqlite3.Row
        return connection

    def _secure_database_files(self) -> None:
        if os.name != "posix":
            return
        for path in (
            self.database_path,
            self.database_path.with_name(f"{self.database_path.name}-wal"),
            self.database_path.with_name(f"{self.database_path.name}-shm"),
        ):
            if path.exists():
                os.chmod(path, 0o600)


def _generation_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    generation = dict(row)
    generation["settings"] = json.loads(generation["settings_json"])
    return generation


def _event_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    event = dict(row)
    event["details"] = json.loads(event["details_json"])
    return event


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _validated_generation_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("generation_id deve ser um UUID canônico")
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError) as error:
        raise ValueError("generation_id deve ser um UUID canônico") from error
    if str(parsed) != value:
        raise ValueError("generation_id deve ser um UUID canônico")
    return value


def _validated_sha256(value: str, *, field_name: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError(f"{field_name} deve ser um SHA-256 hexadecimal canônico")
    return value


def _validated_safe_id(value: str, *, field_name: str) -> str:
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}", value) is None
    ):
        raise ValueError(f"{field_name} é inválido")
    return value

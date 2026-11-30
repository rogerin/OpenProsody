"""SQLite persistence for voice profiles, adaptations, and synthesis jobs."""

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from myvoice.config import ensure_private_directory


class SQLiteStore:
    """Small repository that keeps all application metadata on the local disk."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = Path(database_path)

    def initialize(self) -> None:
        ensure_private_directory(self.database_path.parent)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS voices (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    transcript TEXT,
                    reference_path TEXT NOT NULL,
                    reference_sha256 TEXT NOT NULL,
                    duration_seconds REAL NOT NULL,
                    consented_at TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS adaptations (
                    id TEXT PRIMARY KEY,
                    state_code TEXT NOT NULL,
                    original_text TEXT NOT NULL,
                    adapted_text TEXT NOT NULL,
                    model TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS syntheses (
                    id TEXT PRIMARY KEY,
                    voice_id TEXT NOT NULL REFERENCES voices(id) ON DELETE CASCADE,
                    adaptation_id TEXT REFERENCES adaptations(id) ON DELETE SET NULL,
                    state_code TEXT,
                    original_text TEXT NOT NULL,
                    spoken_text TEXT NOT NULL,
                    speed REAL NOT NULL,
                    steps INTEGER NOT NULL,
                    status TEXT NOT NULL
                        CHECK(status IN ('queued', 'processing', 'completed', 'failed')),
                    output_path TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS synthesis_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    synthesis_id TEXT NOT NULL REFERENCES syntheses(id) ON DELETE CASCADE,
                    level TEXT NOT NULL CHECK(level IN ('info', 'error')),
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_syntheses_created_at
                    ON syntheses(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_syntheses_history
                    ON syntheses(created_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_syntheses_status
                    ON syntheses(status);
                CREATE INDEX IF NOT EXISTS idx_syntheses_voice_created
                    ON syntheses(voice_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_syntheses_voice_status
                    ON syntheses(voice_id, status);
                CREATE INDEX IF NOT EXISTS idx_synthesis_events_timeline
                    ON synthesis_events(synthesis_id, id);
                """
            )
        self._secure_database_files()

    def create_voice(
        self,
        *,
        name: str,
        transcript: str | None,
        reference_path: str,
        reference_sha256: str,
        duration_seconds: float,
    ) -> dict[str, Any]:
        voice_id = str(uuid4())
        now = _utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO voices (
                    id, name, transcript, reference_path, reference_sha256,
                    duration_seconds, consented_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    voice_id,
                    name,
                    transcript,
                    reference_path,
                    reference_sha256,
                    duration_seconds,
                    now,
                    now,
                ),
            )
        voice = self.get_voice(voice_id)
        assert voice is not None
        return voice

    def get_voice(self, voice_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM voices WHERE id = ?", (voice_id,)).fetchone()
        return dict(row) if row is not None else None

    def list_voices(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM voices ORDER BY created_at DESC, id DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_voice(self, voice_id: str) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                DELETE FROM voices
                WHERE id = ?
                  AND NOT EXISTS (
                    SELECT 1 FROM syntheses
                    WHERE voice_id = ? AND status IN ('queued', 'processing')
                  )
                """,
                (voice_id, voice_id),
            )
        return cursor.rowcount > 0

    def create_adaptation(
        self,
        *,
        state_code: str,
        original_text: str,
        adapted_text: str,
        model: str,
    ) -> dict[str, Any]:
        adaptation_id = str(uuid4())
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO adaptations (
                    id, state_code, original_text, adapted_text, model, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    adaptation_id,
                    state_code,
                    original_text,
                    adapted_text,
                    model,
                    _utc_now(),
                ),
            )
        adaptation = self.get_adaptation(adaptation_id)
        assert adaptation is not None
        return adaptation

    def get_adaptation(self, adaptation_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM adaptations WHERE id = ?", (adaptation_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def create_synthesis(
        self,
        *,
        voice_id: str,
        adaptation_id: str | None,
        state_code: str | None,
        original_text: str,
        spoken_text: str,
        speed: float,
        steps: int,
    ) -> dict[str, Any]:
        synthesis_id = str(uuid4())
        now = _utc_now()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO syntheses (
                    id, voice_id, adaptation_id, state_code, original_text,
                    spoken_text, speed, steps, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (
                    synthesis_id,
                    voice_id,
                    adaptation_id,
                    state_code,
                    original_text,
                    spoken_text,
                    speed,
                    steps,
                    now,
                    now,
                ),
            )
        synthesis = self.get_synthesis(synthesis_id)
        assert synthesis is not None
        return synthesis

    def get_synthesis(self, synthesis_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM syntheses WHERE id = ?", (synthesis_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def list_syntheses(self, *, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM syntheses ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_syntheses_for_voice(self, voice_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM syntheses
                WHERE voice_id = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (voice_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def has_active_syntheses_for_voice(self, voice_id: str) -> bool:
        """Return whether a voice still has queued or processing work."""
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM syntheses
                WHERE voice_id = ? AND status IN ('queued', 'processing')
                LIMIT 1
                """,
                (voice_id,),
            ).fetchone()
        return row is not None

    def append_synthesis_event(
        self, synthesis_id: str, *, level: str, message: str
    ) -> dict[str, Any]:
        """Record a small, user-safe progress event for one local synthesis."""
        normalized_level = level.strip().lower()
        if normalized_level not in {"info", "error"}:
            raise ValueError("Nível de evento inválido")
        normalized_message = " ".join(message.split())[:1000]
        if not normalized_message:
            raise ValueError("A mensagem do evento não pode ficar vazia")

        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO synthesis_events (synthesis_id, level, message, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (synthesis_id, normalized_level, normalized_message, _utc_now()),
            )
            row = connection.execute(
                "SELECT * FROM synthesis_events WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Síntese não encontrada: {synthesis_id}")
        return dict(row)

    def list_synthesis_events(self, synthesis_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 250))
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM synthesis_events
                WHERE synthesis_id = ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (synthesis_id, bounded_limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_synthesis_status(
        self,
        synthesis_id: str,
        *,
        status: str,
        output_path: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE syntheses
                SET status = ?, output_path = COALESCE(?, output_path), error = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, output_path, error, _utc_now(), synthesis_id),
            )
        if cursor.rowcount == 0:
            raise KeyError(f"Síntese não encontrada: {synthesis_id}")
        synthesis = self.get_synthesis(synthesis_id)
        assert synthesis is not None
        return synthesis

    def claim_synthesis(self, synthesis_id: str) -> dict[str, Any] | None:
        """Atomically move one queued job to processing."""
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE syntheses
                SET status = 'processing', error = NULL, updated_at = ?
                WHERE id = ? AND status = 'queued'
                """,
                (_utc_now(), synthesis_id),
            )
            if cursor.rowcount == 0:
                return None
            row = connection.execute(
                "SELECT * FROM syntheses WHERE id = ?", (synthesis_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def recover_pending_syntheses(self) -> list[str]:
        """Requeue work interrupted by a previous process and return FIFO ids."""
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE syntheses
                SET status = 'queued', error = NULL, updated_at = ?
                WHERE status = 'processing'
                """,
                (_utc_now(),),
            )
            rows = connection.execute(
                """
                SELECT id FROM syntheses
                WHERE status = 'queued'
                ORDER BY created_at ASC, rowid ASC
                """
            ).fetchall()
        return [row["id"] for row in rows]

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


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

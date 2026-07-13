"""Application service for local-first talking-avatar generations."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from myvoice.avatar.domain import AvatarDomainError, AvatarStatus
from myvoice.avatar.media import AvatarMediaProcessor, AvatarMediaValidationError
from myvoice.avatar.store import AvatarCapacityError, AvatarStore
from myvoice.config import ensure_private_directory

CONSENT_VERSION = "avatar-consent-v1"
RESOLUTIONS = ("480p", "720p")
ASPECT_RATIOS = ("1:1", "9:16", "16:9")


class AvatarServiceError(RuntimeError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


class AvatarService:
    def __init__(
        self,
        *,
        store: AvatarStore,
        media: AvatarMediaProcessor,
        queue: Any,
        provider_name: str,
        inputs_dir: Path,
        outputs_dir: Path,
        max_active_jobs: int,
        retention_days: int,
        clock: Callable[[], datetime] | None = None,
        allowed_aspect_ratios: tuple[str, ...] = ASPECT_RATIOS,
        seed_supported: bool = True,
    ) -> None:
        self.store = store
        self.media = media
        self.queue = queue
        self.provider_name = provider_name
        self.inputs_dir = Path(inputs_dir)
        self.outputs_dir = Path(outputs_dir)
        self.max_active_jobs = max_active_jobs
        self.retention_days = retention_days
        self.clock = clock or (lambda: datetime.now(UTC))
        self.allowed_aspect_ratios = allowed_aspect_ratios
        self.seed_supported = seed_supported

    def create(
        self,
        *,
        image_content: bytes,
        image_filename: str,
        audio_content: bytes,
        audio_filename: str,
        consent: bool,
        prompt: str | None,
        resolution: str,
        aspect_ratio: str,
        seed: int | None,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        normalized = self._validated_settings(
            consent=consent,
            prompt=prompt,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            seed=seed,
            idempotency_key=idempotency_key,
        )
        fingerprint = _fingerprint(
            image_content=image_content,
            audio_content=audio_content,
            settings={
                "prompt": normalized["prompt"],
                "resolution": normalized["resolution"],
                "aspect_ratio": normalized["aspect_ratio"],
                "seed": normalized["seed"],
            },
        )
        key = normalized["idempotency_key"]
        if key is not None:
            existing = self.store.get_by_idempotency_key(key)
            if existing is not None:
                return self._idempotent_result(existing, fingerprint)
        generation_id = str(uuid4())
        generation_dir = self.inputs_dir / generation_id
        try:
            image = self.media.prepare_image(
                content=image_content,
                original_filename=image_filename,
                destination=generation_dir / "image.png",
            )
            try:
                audio = self.media.prepare_audio(
                    content=audio_content,
                    original_filename=audio_filename,
                    destination=generation_dir / "audio.wav",
                )
            except AvatarMediaValidationError as error:
                raise AvatarServiceError(422, "AVATAR_AUDIO_INVALID", str(error)) from error
            generation = self.store.create_generation(
                generation_id=generation_id,
                provider=self.provider_name,
                idempotency_key=key,
                request_fingerprint=fingerprint,
                image_path=str(image.path),
                image_sha256=image.sha256,
                image_mime_type=image.mime_type,
                image_size_bytes=image.size_bytes,
                image_width=image.width,
                image_height=image.height,
                audio_path=str(audio.path),
                audio_sha256=audio.sha256,
                audio_mime_type=audio.mime_type,
                audio_size_bytes=audio.size_bytes,
                audio_duration_seconds=audio.duration_seconds,
                audio_sample_rate=audio.sample_rate,
                audio_channels=audio.channels,
                prompt=normalized["prompt"],
                seed=normalized["seed"],
                duration_seconds=audio.duration_seconds,
                resolution=normalized["resolution"],
                aspect_ratio=normalized["aspect_ratio"],
                settings={
                    "resolution": normalized["resolution"],
                    "aspect_ratio": normalized["aspect_ratio"],
                },
                consent_version=CONSENT_VERSION,
                expires_at=_future_timestamp(self.retention_days, self.clock()),
                max_active_jobs=self.max_active_jobs,
            )
        except AvatarCapacityError as error:
            shutil.rmtree(generation_dir, ignore_errors=True)
            raise self._capacity_error() from error
        except AvatarServiceError:
            shutil.rmtree(generation_dir, ignore_errors=True)
            raise
        except AvatarMediaValidationError as error:
            shutil.rmtree(generation_dir, ignore_errors=True)
            raise AvatarServiceError(422, "AVATAR_IMAGE_INVALID", str(error)) from error
        except sqlite3.IntegrityError as error:
            shutil.rmtree(generation_dir, ignore_errors=True)
            if key is not None:
                existing = self.store.get_by_idempotency_key(key)
                if existing is not None:
                    return self._idempotent_result(existing, fingerprint)
            raise AvatarServiceError(
                409, "AVATAR_GENERATION_CONFLICT", "A geração entrou em conflito."
            ) from error
        except Exception:
            shutil.rmtree(generation_dir, ignore_errors=True)
            raise

        self.store.append_event(
            generation_id,
            level="info",
            stage="queued",
            message="A geração de avatar entrou na fila local.",
        )
        try:
            self.queue.submit(generation_id)
        except Exception as error:
            self.store.claim(generation_id)
            self.store.transition_with_event(
                generation_id,
                status=AvatarStatus.FAILED,
                error_code="AVATAR_QUEUE_UNAVAILABLE",
                error_message="A fila de avatar está indisponível.",
                event_level="error",
                event_stage="queue",
                event_message="A fila de avatar está indisponível.",
            )
            raise AvatarServiceError(
                503, "AVATAR_QUEUE_UNAVAILABLE", "A fila de avatar está indisponível."
            ) from error
        return self.serialize(generation)

    def get(self, generation_id: str) -> dict[str, Any]:
        return self.serialize(self._get(generation_id))

    def list(self, *, limit: int = 25) -> list[dict[str, Any]]:
        return [
            self.serialize(self._expire_if_needed(item)) for item in self.store.list(limit=limit)
        ]

    def logs(self, generation_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
        self._get(generation_id)
        return [
            {
                "id": event["id"],
                "level": event["level"],
                "stage": event["stage"],
                "status": event["status"],
                "progress": event["progress"],
                "message": event["message"],
                "details": event["details"],
                "created_at": event["created_at"],
            }
            for event in self.store.list_events(generation_id, limit=limit)
        ]

    def cancel(self, generation_id: str) -> dict[str, Any]:
        generation = self._get(generation_id)
        if AvatarStatus(generation["status"]).is_terminal:
            raise AvatarServiceError(
                409, "AVATAR_JOB_NOT_CANCELLABLE", "Essa geração não pode mais ser cancelada."
            )
        updated = self.store.request_cancellation(generation_id)
        self.store.append_event(
            generation_id,
            level="info",
            stage="cancellation",
            message="O cancelamento da geração foi solicitado.",
        )
        return self.serialize(updated)

    def retry(self, generation_id: str) -> dict[str, Any]:
        original = self._get(generation_id)
        if original["status"] not in {AvatarStatus.FAILED, AvatarStatus.CANCELLED}:
            raise AvatarServiceError(
                409,
                "AVATAR_JOB_NOT_RETRYABLE",
                "Somente gerações falhas ou canceladas podem ser repetidas.",
            )
        new_id = str(uuid4())
        directory = self.inputs_dir / new_id
        try:
            image_source = self._private_input_path(original["image_path"])
            audio_source = self._private_input_path(original["audio_path"])
            ensure_private_directory(directory)
            image_path = directory / "image.png"
            audio_path = directory / "audio.wav"
            shutil.copy2(image_source, image_path)
            shutil.copy2(audio_source, audio_path)
            generation = self.store.create_generation(
                generation_id=new_id,
                retry_of_id=original["id"],
                provider=self.provider_name,
                request_fingerprint=original["request_fingerprint"],
                image_path=str(image_path),
                image_sha256=original["image_sha256"],
                image_mime_type=original["image_mime_type"],
                image_size_bytes=original["image_size_bytes"],
                image_width=original["image_width"],
                image_height=original["image_height"],
                audio_path=str(audio_path),
                audio_sha256=original["audio_sha256"],
                audio_mime_type=original["audio_mime_type"],
                audio_size_bytes=original["audio_size_bytes"],
                audio_duration_seconds=original["audio_duration_seconds"],
                audio_sample_rate=original["audio_sample_rate"],
                audio_channels=original["audio_channels"],
                prompt=original["prompt"],
                negative_prompt=original["negative_prompt"],
                seed=original["seed"],
                duration_seconds=original["duration_seconds"],
                fps=original["fps"],
                resolution=original["resolution"],
                aspect_ratio=original["aspect_ratio"],
                settings=original["settings"],
                consent_version=CONSENT_VERSION,
                expires_at=_future_timestamp(self.retention_days, self.clock()),
                max_active_jobs=self.max_active_jobs,
            )
        except AvatarCapacityError as error:
            shutil.rmtree(directory, ignore_errors=True)
            raise self._capacity_error() from error
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        self.store.append_event(
            new_id,
            level="info",
            stage="queued",
            message="A nova tentativa entrou na fila local.",
        )
        try:
            self.queue.submit(new_id)
        except Exception as error:
            self.store.claim(new_id)
            self.store.transition_with_event(
                new_id,
                status=AvatarStatus.FAILED,
                error_code="AVATAR_QUEUE_UNAVAILABLE",
                error_message="A fila de avatar está indisponível.",
                event_level="error",
                event_stage="queue",
                event_message="A fila de avatar está indisponível.",
            )
            raise AvatarServiceError(
                503, "AVATAR_QUEUE_UNAVAILABLE", "A fila de avatar está indisponível."
            ) from error
        return self.serialize(generation)

    def delete(self, generation_id: str) -> None:
        generation = self._get(generation_id)
        if not AvatarStatus(generation["status"]).is_terminal:
            raise AvatarServiceError(
                409, "AVATAR_JOB_NOT_DELETABLE", "A geração ainda está em andamento."
            )
        if not self._remove_assets(generation):
            raise AvatarServiceError(
                503, "AVATAR_STORAGE_FAILED", "Não foi possível remover os arquivos da geração."
            )
        if not self.store.delete(generation_id):
            raise AvatarServiceError(404, "AVATAR_JOB_NOT_FOUND", "Geração não encontrada.")

    def _remove_assets(self, generation: dict[str, Any]) -> bool:
        input_root = self.inputs_dir.resolve()
        cleanup_succeeded = True
        input_directories = {
            path.parent
            for raw_path in (generation["image_path"], generation["audio_path"])
            if (path := Path(raw_path).resolve()).parent.parent == input_root
        }
        for directory in input_directories:
            if directory.exists():
                try:
                    shutil.rmtree(directory)
                except OSError:
                    cleanup_succeeded = False
        output = generation["output_path"]
        if output:
            output_path = Path(output).resolve()
            if output_path.is_relative_to(self.outputs_dir.resolve()) and output_path.exists():
                try:
                    output_path.unlink()
                except OSError:
                    cleanup_succeeded = False
        return cleanup_succeeded

    def video_path(self, generation_id: str) -> Path:
        generation = self._get(generation_id)
        if generation["status"] == AvatarStatus.EXPIRED:
            raise AvatarServiceError(410, "AVATAR_JOB_EXPIRED", "O vídeo desta geração expirou.")
        if generation["status"] != AvatarStatus.COMPLETED or not generation["output_path"]:
            raise AvatarServiceError(
                409, "AVATAR_VIDEO_NOT_READY", "O vídeo ainda não está pronto."
            )
        path = Path(generation["output_path"]).resolve()
        if not path.is_relative_to(self.outputs_dir.resolve()) or not path.is_file():
            raise AvatarServiceError(404, "AVATAR_VIDEO_NOT_FOUND", "Vídeo não encontrado.")
        return path

    def serialize(self, generation: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": generation["id"],
            "retry_of_id": generation["retry_of_id"],
            "provider": generation["provider"],
            "status": generation["status"],
            "progress": generation["progress"],
            "prompt": generation["prompt"],
            "seed": generation["seed"],
            "duration_seconds": generation["duration_seconds"],
            "resolution": generation["resolution"],
            "aspect_ratio": generation["aspect_ratio"],
            "cancellation_requested": generation["cancellation_requested_at"] is not None,
            "error": (
                {"code": generation["error_code"], "message": generation["error_message"]}
                if generation["error_code"]
                else None
            ),
            "video_url": (
                f"/api/avatar-generations/{generation['id']}/video"
                if generation["status"] == AvatarStatus.COMPLETED and generation["output_path"]
                else None
            ),
            "created_at": generation["created_at"],
            "started_at": generation["started_at"],
            "completed_at": generation["completed_at"],
            "expires_at": generation["expires_at"],
        }

    def _get(self, generation_id: str) -> dict[str, Any]:
        generation = self.store.get(generation_id)
        if generation is None:
            raise AvatarServiceError(404, "AVATAR_JOB_NOT_FOUND", "Geração não encontrada.")
        return self._expire_if_needed(generation)

    def _expire_if_needed(self, generation: dict[str, Any]) -> dict[str, Any]:
        expires_at = generation["expires_at"]
        if generation["status"] != AvatarStatus.COMPLETED or not expires_at:
            return generation
        if _parse_timestamp(expires_at) > self.clock():
            return generation
        try:
            expired, _ = self.store.transition_with_event(
                generation["id"],
                status=AvatarStatus.EXPIRED,
                progress=generation["progress"],
                event_level="info",
                event_stage="expired",
                event_message="A retenção desta geração terminou.",
            )
        except AvatarDomainError:
            latest = self.store.get(generation["id"])
            if latest is None:
                raise AvatarServiceError(
                    404, "AVATAR_JOB_NOT_FOUND", "Geração não encontrada."
                ) from None
            if latest["status"] == AvatarStatus.EXPIRED:
                self._cleanup_expired_assets(latest)
            return latest
        self._cleanup_expired_assets(expired)
        return expired

    def cleanup_due(self) -> int:
        """Expire and retry cleanup for every due generation, without pagination."""
        now = _timestamp(self.clock())
        cleaned = 0
        for generation in self.store.list_due_cleanup(now):
            if generation["status"] == AvatarStatus.COMPLETED:
                self._expire_if_needed(generation)
                refreshed = self.store.get(generation["id"])
                if refreshed is not None and refreshed["cleanup_completed_at"] is not None:
                    cleaned += 1
                continue
            if self._cleanup_expired_assets(generation):
                cleaned += 1
        return cleaned

    def _cleanup_expired_assets(self, generation: dict[str, Any]) -> bool:
        if generation["cleanup_completed_at"] is not None:
            return True
        if self._remove_assets(generation):
            self.store.mark_cleanup_completed(generation["id"])
            return True
        self.store.append_event(
            generation["id"],
            level="error",
            stage="cleanup",
            message="A limpeza dos arquivos expirados falhou e será repetida.",
        )
        return False

    @staticmethod
    def _capacity_error() -> AvatarServiceError:
        return AvatarServiceError(
            429, "AVATAR_QUOTA_EXCEEDED", "O limite de gerações simultâneas foi atingido."
        )

    def _idempotent_result(self, existing: dict[str, Any], fingerprint: str) -> dict[str, Any]:
        if existing["request_fingerprint"] != fingerprint:
            raise AvatarServiceError(
                409,
                "AVATAR_IDEMPOTENCY_CONFLICT",
                "A chave de idempotência já foi usada com outra solicitação.",
            )
        return self.serialize(self._expire_if_needed(existing))

    def _private_input_path(self, raw_path: str) -> Path:
        path = Path(raw_path).resolve()
        if not path.is_relative_to(self.inputs_dir.resolve()) or not path.is_file():
            raise AvatarServiceError(
                409, "AVATAR_INPUT_NOT_FOUND", "Mídia de entrada indisponível."
            )
        return path

    def _validated_settings(
        self,
        *,
        consent: bool,
        prompt: str | None,
        resolution: str,
        aspect_ratio: str,
        seed: int | None,
        idempotency_key: str | None,
    ) -> dict[str, Any]:
        if not consent:
            raise AvatarServiceError(
                400, "AVATAR_CONSENT_REQUIRED", "É preciso confirmar a autorização de imagem e voz."
            )
        normalized_prompt = prompt.strip() if prompt else None
        if normalized_prompt and len(normalized_prompt) > 1000:
            raise AvatarServiceError(
                422, "AVATAR_PROMPT_INVALID", "O prompt aceita até 1000 caracteres."
            )
        if resolution not in RESOLUTIONS:
            raise AvatarServiceError(
                422, "AVATAR_RESOLUTION_UNSUPPORTED", "Resolução não suportada."
            )
        if aspect_ratio not in self.allowed_aspect_ratios:
            raise AvatarServiceError(
                422, "AVATAR_ASPECT_RATIO_UNSUPPORTED", "Enquadramento não suportado."
            )
        if seed is not None and not self.seed_supported:
            raise AvatarServiceError(
                422,
                "AVATAR_SEED_UNSUPPORTED",
                "O provider configurado não oferece controle de seed.",
            )
        if seed is not None and (
            isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**32 - 1
        ):
            raise AvatarServiceError(422, "AVATAR_SEED_INVALID", "A seed é inválida.")
        normalized_key = idempotency_key.strip() if idempotency_key is not None else None
        if normalized_key is not None and (
            not normalized_key or len(normalized_key) > 128 or not normalized_key.isprintable()
        ):
            raise AvatarServiceError(
                422,
                "AVATAR_IDEMPOTENCY_INVALID",
                "A chave de idempotência é inválida.",
            )
        return {
            "prompt": normalized_prompt,
            "resolution": resolution,
            "aspect_ratio": aspect_ratio,
            "seed": seed,
            "idempotency_key": normalized_key,
        }


def _fingerprint(*, image_content: bytes, audio_content: bytes, settings: dict[str, Any]) -> str:
    digest = hashlib.sha256()
    for content in (image_content, audio_content):
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    digest.update(json.dumps(settings, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()


def _future_timestamp(days: int, now: datetime) -> str:
    value = now + timedelta(days=days)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _timestamp(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")

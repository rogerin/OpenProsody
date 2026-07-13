"""Authenticated internal API for LongCat avatar jobs."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import wave
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse

from avatar_service.auth import EarlyBearerMiddleware, require_bearer
from avatar_service.backend import Backend, FakeBackend, LongCatCommandBackend
from avatar_service.body_limit import BodyLimitMiddleware
from avatar_service.config import Settings
from avatar_service.queue import JobQueue, JobRunner
from avatar_service.store import CapacityExceeded, IdempotencyConflict, Store

_SAFE_ERRORS = {
    "AVATAR_PROVIDER_UNAVAILABLE": "O worker GPU não está pronto.",
    "AVATAR_PROVIDER_TIMEOUT": "A geração excedeu o tempo limite.",
    "AVATAR_GPU_OUT_OF_MEMORY": "A geração excedeu a memória disponível da GPU.",
    "AVATAR_ENCODING_FAILED": "A codificação do vídeo falhou.",
    "AVATAR_STORAGE_FAILED": "O resultado não pôde ser armazenado.",
    "AVATAR_GENERATION_FAILED": "A geração de avatar falhou.",
}


def create_app(settings: Settings | None = None, *, backend: Backend | None = None) -> FastAPI:
    configured = settings or Settings.from_env()
    for directory in (
        configured.data_dir,
        configured.inputs_dir,
        configured.outputs_dir,
        configured.work_dir,
    ):
        _private_directory(directory)
    store = Store(configured.database_path)
    store.initialize()
    selected_backend = backend or _backend(configured)
    runner = JobRunner(
        store=store,
        backend=selected_backend,
        output_dir=configured.outputs_dir,
        timeout_seconds=configured.job_timeout_seconds,
        max_output_bytes=configured.max_output_bytes,
    )
    queue = JobQueue(store=store, runner=runner)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        queue.start()
        try:
            yield
        finally:
            queue.shutdown()

    app = FastAPI(
        title="LongCat Avatar Service",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        dependencies=[Depends(require_bearer)],
        lifespan=lifespan,
    )
    app.add_middleware(
        BodyLimitMiddleware,
        maximum=configured.max_image_bytes + configured.max_audio_bytes + 64 * 1024,
    )
    app.add_middleware(EarlyBearerMiddleware, api_key=configured.api_key)
    app.state.settings = configured
    app.state.store = store
    app.state.backend = selected_backend
    app.state.runner = runner
    app.state.queue = queue

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "healthy": True}

    @app.get("/ready")
    def ready(response: Response) -> dict:
        is_ready, reason = selected_backend.ready()
        if not is_ready:
            response.status_code = 503
        return {
            "status": "ready" if is_ready else "not-ready",
            "ready": is_ready,
            "model_loaded": False,
            "reason": reason,
        }

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        counts = store.counts()
        lines = ["# TYPE avatar_service_jobs gauge"]
        for status in ("queued", "processing", "completed", "failed", "cancelled"):
            lines.append(f'avatar_service_jobs{{status="{status}"}} {counts.get(status, 0)}')
        return "\n".join(lines) + "\n"

    @app.post("/v1/generations", status_code=202)
    def create_generation(
        generation_id: Annotated[str, Form()],
        image: Annotated[UploadFile, File()],
        audio: Annotated[UploadFile, File()],
        prompt: Annotated[str | None, Form()] = None,
        negative_prompt: Annotated[str | None, Form()] = None,
        resolution: Annotated[str, Form()] = "480p",
        aspect_ratio: Annotated[str, Form()] = "16:9",
        seed: Annotated[str | None, Form()] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict:
        del negative_prompt
        job_id = _job_id(generation_id)
        if aspect_ratio != "16:9":
            raise _error(422, "AVATAR_ASPECT_RATIO_UNSUPPORTED", "Somente 16:9 é suportado.")
        if seed not in {None, ""}:
            raise _error(422, "AVATAR_SEED_UNSUPPORTED", "Seed não é suportada pelo LongCat.")
        if resolution not in {"480p", "720p"}:
            raise _error(422, "AVATAR_RESOLUTION_UNSUPPORTED", "Resolução não suportada.")
        clean_prompt = prompt.strip() if prompt else None
        if clean_prompt and len(clean_prompt) > 1000:
            raise _error(422, "AVATAR_PROMPT_INVALID", "O prompt aceita até 1000 caracteres.")
        image_bytes = image.file.read(configured.max_image_bytes + 1)
        audio_bytes = audio.file.read(configured.max_audio_bytes + 1)
        _validate_image(image_bytes, configured.max_image_bytes)
        duration = _validate_audio(
            audio_bytes,
            maximum=configured.max_audio_bytes,
            max_duration=configured.max_duration_seconds,
        )
        key = (idempotency_key or job_id).strip()
        if not key or len(key) > 128 or not key.isprintable():
            raise _error(422, "AVATAR_IDEMPOTENCY_INVALID", "Idempotency key inválida.")
        fingerprint = _fingerprint(
            image_bytes,
            audio_bytes,
            {"prompt": clean_prompt, "resolution": resolution, "aspect_ratio": aspect_ratio},
        )
        final_directory = configured.inputs_dir / job_id
        staging = configured.inputs_dir / f".staging-{uuid4().hex}"
        _private_directory(staging)
        staged_image, staged_audio = staging / "image.png", staging / "audio.wav"
        staged_image.write_bytes(image_bytes)
        staged_audio.write_bytes(audio_bytes)
        _private_file(staged_image)
        _private_file(staged_audio)
        try:
            job, created = store.create_job(
                job_id=job_id,
                idempotency_key=key,
                fingerprint=fingerprint,
                image_path=str(final_directory / "image.png"),
                audio_path=str(final_directory / "audio.wav"),
                duration_seconds=duration,
                prompt=clean_prompt,
                resolution=resolution,
                max_active_jobs=configured.max_active_jobs,
            )
            if not created:
                shutil.rmtree(staging, ignore_errors=True)
                return _public(job)
            try:
                staging.rename(final_directory)
            except OSError as error:
                store.fail(job_id, "AVATAR_STORAGE_FAILED")
                raise _error(
                    503,
                    "AVATAR_STORAGE_FAILED",
                    "Não foi possível instalar a mídia preparada.",
                ) from error
            queue.submit(job_id)
            return _public(job)
        except IdempotencyConflict as error:
            shutil.rmtree(staging, ignore_errors=True)
            raise _error(
                409,
                "AVATAR_IDEMPOTENCY_CONFLICT",
                "A chave de idempotência já foi usada com outra entrada.",
            ) from error
        except CapacityExceeded as error:
            shutil.rmtree(staging, ignore_errors=True)
            raise _error(
                429,
                "AVATAR_QUOTA_EXCEEDED",
                "A capacidade interna de gerações foi atingida.",
            ) from error
        except sqlite3.IntegrityError as error:
            shutil.rmtree(staging, ignore_errors=True)
            raise _error(409, "AVATAR_GENERATION_CONFLICT", "A geração já existe.") from error
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    @app.get("/v1/generations/{job_id}")
    def get_generation(job_id: str) -> dict:
        return _public(_get(store, _job_id(job_id)))

    @app.post("/v1/generations/{job_id}/cancel", status_code=202)
    def cancel_generation(job_id: str) -> dict:
        safe_id = _job_id(job_id)
        job = store.request_cancel(safe_id)
        if job is None:
            raise _error(404, "AVATAR_JOB_NOT_FOUND", "Geração não encontrada.")
        queue.cancel(safe_id)
        return _public(job)

    @app.get("/v1/generations/{job_id}/video")
    def get_video(job_id: str) -> FileResponse:
        job = _get(store, _job_id(job_id))
        if job["status"] != "completed" or not job["output_path"]:
            raise _error(409, "AVATAR_VIDEO_NOT_READY", "O vídeo ainda não está pronto.")
        path = Path(job["output_path"]).resolve()
        if not path.is_relative_to(configured.outputs_dir.resolve()) or not path.is_file():
            raise _error(404, "AVATAR_VIDEO_NOT_FOUND", "Vídeo não encontrado.")
        return FileResponse(path, media_type="video/mp4", filename=f"avatar-{job_id}.mp4")

    return app


def _backend(settings: Settings) -> Backend:
    if settings.backend == "fake":
        return FakeBackend()
    return LongCatCommandBackend(
        repo_dir=settings.repo_dir,
        weights_dir=settings.weights_dir,
        work_dir=settings.work_dir,
        gpu_count=settings.gpu_count,
        timeout_seconds=settings.job_timeout_seconds,
    )


def _public(job: dict) -> dict:
    return {
        "id": job["id"],
        "status": job["status"],
        "progress": job["progress"],
        "error_code": job["error_code"],
        "created_at": job["created_at"],
        "started_at": job["started_at"],
        "completed_at": job["completed_at"],
    }


def _get(store: Store, job_id: str) -> dict:
    job = store.get(job_id)
    if job is None:
        raise _error(404, "AVATAR_JOB_NOT_FOUND", "Geração não encontrada.")
    return job


def _job_id(value: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, AttributeError) as error:
        raise _error(422, "AVATAR_JOB_INVALID", "Identificador de geração inválido.") from error


def _validate_image(content: bytes, maximum: int) -> None:
    if len(content) > maximum:
        raise _error(413, "AVATAR_IMAGE_TOO_LARGE", "A imagem ultrapassa o limite.")
    signatures = (
        content.startswith(b"\x89PNG\r\n\x1a\n"),
        content.startswith(b"\xff\xd8\xff"),
        len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP",
    )
    if not content or not any(signatures):
        raise _error(422, "AVATAR_IMAGE_INVALID", "A imagem normalizada é inválida.")


def _validate_audio(content: bytes, *, maximum: int, max_duration: float) -> float:
    if len(content) > maximum:
        raise _error(413, "AVATAR_AUDIO_TOO_LARGE", "O áudio ultrapassa o limite.")
    try:
        import io

        with wave.open(io.BytesIO(content), "rb") as audio:
            if (
                audio.getnchannels() != 1
                or audio.getsampwidth() != 2
                or audio.getframerate() != 16_000
            ):
                raise ValueError
            duration = audio.getnframes() / audio.getframerate()
    except (EOFError, wave.Error, ValueError, ZeroDivisionError) as error:
        raise _error(422, "AVATAR_AUDIO_INVALID", "O WAV normalizado é inválido.") from error
    if duration < 1 or duration > max_duration:
        raise _error(422, "AVATAR_AUDIO_TOO_LONG", "A duração do áudio não é suportada.")
    return duration


def _fingerprint(image: bytes, audio: bytes, settings: dict) -> str:
    digest = hashlib.sha256()
    for content in (image, audio):
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    digest.update(json.dumps(settings, sort_keys=True, separators=(",", ":")).encode())
    return digest.hexdigest()


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        os.chmod(path, 0o700)


def _private_file(path: Path) -> None:
    if os.name == "posix":
        os.chmod(path, 0o600)

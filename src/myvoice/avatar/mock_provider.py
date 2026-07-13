"""Deterministic no-GPU avatar provider for development and contract tests."""

import asyncio
import hashlib
import os
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from myvoice.avatar.domain import AvatarStatus
from myvoice.avatar.provider import (
    AvatarProviderError,
    AvatarProviderInput,
    ProviderArtifact,
    ProviderHealth,
    ProviderJob,
    ProviderJobStatus,
)
from myvoice.config import ensure_private_directory


@dataclass(slots=True)
class _MockJob:
    id: str
    input_data: AvatarProviderInput
    created_at: float
    outcome: str
    cancelled: bool = False


class MockAvatarProvider:
    """Produce a still-image MP4; this provider does not perform lip synchronization."""

    def __init__(
        self,
        *,
        delay_seconds: float = 0.1,
        outcome: str = "success",
        clock: Callable[[], float] = time.monotonic,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        ffmpeg_binary: str = "ffmpeg",
    ) -> None:
        if outcome not in {"success", "failed", "timeout"}:
            raise ValueError("outcome inválido")
        self.delay_seconds = delay_seconds
        self.outcome = outcome
        self.clock = clock
        self.runner = runner
        self.ffmpeg_binary = ffmpeg_binary
        self._jobs: dict[str, _MockJob] = {}
        self._idempotency: dict[tuple[str, str], str] = {}
        self._lock = threading.RLock()

    async def create_job(
        self,
        input_data: AvatarProviderInput,
        *,
        idempotency_key: str,
        timeout_seconds: float | None = None,
    ) -> ProviderJob:
        _operation_timeout(timeout_seconds, default=1)
        if not idempotency_key:
            raise AvatarProviderError("AVATAR_IDEMPOTENCY_REQUIRED", "Idempotency key ausente")
        key = (input_data.generation_id, idempotency_key)
        with self._lock:
            existing_id = self._idempotency.get(key)
            if existing_id is not None:
                return self._provider_job(self._jobs[existing_id])
            job_id = f"mock-{uuid.uuid4().hex}"
            job = _MockJob(job_id, input_data, self.clock(), self.outcome)
            self._jobs[job_id] = job
            self._idempotency[key] = job_id
            return self._provider_job(job)

    async def get_job_status(
        self, job_id: str, *, timeout_seconds: float | None = None
    ) -> ProviderJobStatus:
        _operation_timeout(timeout_seconds, default=1)
        with self._lock:
            job = self._job(job_id)
            return self._status(job)

    async def cancel_job(self, job_id: str, *, timeout_seconds: float | None = None) -> None:
        _operation_timeout(timeout_seconds, default=1)
        with self._lock:
            job = self._job(job_id)
            if self._status(job).status.is_terminal:
                return
            job.cancelled = True

    async def health_check(self) -> ProviderHealth:
        try:
            completed = await asyncio.to_thread(
                self.runner,
                [self.ffmpeg_binary, "-hide_banner", "-encoders"],
                check=True,
                capture_output=True,
                timeout=10,
            )
            output = completed.stdout
            if isinstance(output, bytes):
                output = output.decode("utf-8", errors="replace")
            healthy = isinstance(output, str) and "libx264" in output and "aac" in output
            return ProviderHealth(
                healthy=healthy,
                message=None if healthy else "Encoders H.264/AAC indisponíveis",
            )
        except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return ProviderHealth(healthy=False, message="FFmpeg indisponível")

    async def aclose(self) -> None:
        """Release provider resources; the local mock owns no persistent handles."""

    async def materialize_result(
        self,
        job_id: str,
        destination: Path,
        *,
        timeout_seconds: float | None = None,
    ) -> ProviderArtifact:
        operation_timeout = _operation_timeout(timeout_seconds, default=90)
        with self._lock:
            job = self._job(job_id)
            status = self._status(job)
            if status.status is not AvatarStatus.COMPLETED:
                raise AvatarProviderError(
                    "AVATAR_RESULT_NOT_READY", "O resultado do avatar ainda não está disponível"
                )
            image_path = job.input_data.image_path
            audio_path = job.input_data.audio_path
        destination = Path(destination)
        ensure_private_directory(destination.parent)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix="avatar-mock-", suffix=".mp4", delete=False
            ) as stream:
                temporary = Path(stream.name)
            command = [
                self.ffmpeg_binary,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-loop",
                "1",
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                str(image_path),
                "-protocol_whitelist",
                "file,pipe",
                "-i",
                str(audio_path),
                "-vf",
                "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-c:v",
                "libx264",
                "-tune",
                "stillimage",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-shortest",
                "-movflags",
                "+faststart",
                str(temporary),
            ]
            try:
                await asyncio.to_thread(
                    self.runner,
                    command,
                    check=True,
                    capture_output=True,
                    timeout=operation_timeout,
                )
            except FileNotFoundError as error:
                raise AvatarProviderError(
                    "AVATAR_ENCODING_FAILED", "FFmpeg não está instalado"
                ) from error
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
                raise AvatarProviderError(
                    "AVATAR_ENCODING_FAILED", "Não foi possível criar o vídeo de teste"
                ) from error
            size_bytes, sha256 = self._stream_metadata(temporary)
            if size_bytes == 0:
                raise AvatarProviderError("AVATAR_ENCODING_FAILED", "O vídeo de teste ficou vazio")
            if os.name == "posix":
                os.chmod(temporary, 0o600)
            temporary.replace(destination)
            temporary = None
            if os.name == "posix":
                os.chmod(destination, 0o600)
            return ProviderArtifact(
                path=destination,
                mime_type="video/mp4",
                size_bytes=size_bytes,
                sha256=sha256,
            )
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _stream_metadata(path: Path) -> tuple[int, str]:
        size_bytes = 0
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size_bytes += len(chunk)
                digest.update(chunk)
        return size_bytes, digest.hexdigest()

    def _provider_job(self, job: _MockJob) -> ProviderJob:
        return ProviderJob(id=job.id, status=self._status(job).status)

    def _job(self, job_id: str) -> _MockJob:
        try:
            return self._jobs[job_id]
        except KeyError as error:
            raise AvatarProviderError(
                "AVATAR_JOB_NOT_FOUND", "Job de avatar não encontrado"
            ) from error

    def _status(self, job: _MockJob) -> ProviderJobStatus:
        if job.cancelled:
            return ProviderJobStatus(job.id, AvatarStatus.CANCELLED, progress=None)
        elapsed = max(0.0, self.clock() - job.created_at)
        ratio = 1.0 if self.delay_seconds == 0 else min(elapsed / self.delay_seconds, 1.0)
        if ratio >= 1 and job.outcome == "failed":
            return ProviderJobStatus(
                job.id,
                AvatarStatus.FAILED,
                progress=None,
                error_code="AVATAR_GENERATION_FAILED",
                error_message="A geração simulada falhou",
            )
        if ratio >= 1 and job.outcome == "timeout":
            return ProviderJobStatus(
                job.id,
                AvatarStatus.FAILED,
                progress=None,
                error_code="AVATAR_PROVIDER_TIMEOUT",
                error_message="A geração simulada excedeu o tempo limite",
            )
        if ratio < 0.25:
            return ProviderJobStatus(job.id, AvatarStatus.QUEUED, progress=0)
        if ratio < 0.75:
            return ProviderJobStatus(job.id, AvatarStatus.PROCESSING, progress=int(ratio * 100))
        if ratio < 1:
            return ProviderJobStatus(job.id, AvatarStatus.ENCODING, progress=int(ratio * 100))
        return ProviderJobStatus(job.id, AvatarStatus.COMPLETED, progress=100)


def _operation_timeout(timeout_seconds: float | None, *, default: float) -> float:
    timeout = default if timeout_seconds is None else min(default, timeout_seconds)
    if timeout <= 0:
        raise AvatarProviderError(
            "AVATAR_PROVIDER_TIMEOUT", "A operação do provider excedeu o tempo limite"
        )
    return timeout

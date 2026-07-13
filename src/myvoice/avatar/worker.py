"""Durable sequential execution for asynchronous avatar providers."""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

from myvoice.avatar.domain import AvatarStatus
from myvoice.avatar.provider import (
    AvatarProviderError,
    AvatarProviderInput,
    AvatarVideoProvider,
    ProviderArtifact,
    ProviderJobStatus,
)
from myvoice.avatar.store import AvatarStore
from myvoice.config import ensure_private_directory


class AvatarRunner:
    """Run one database job using one asyncio event loop from start to finish."""

    def __init__(
        self,
        *,
        store: AvatarStore,
        provider: AvatarVideoProvider,
        output_dir: Path,
        timeout_seconds: float,
        poll_interval_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.store = store
        self.provider = provider
        self.output_dir = Path(output_dir)
        self.timeout_seconds = timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.clock = clock
        self.sleeper = sleeper

    def process(self, generation_id: str) -> dict[str, Any]:
        return asyncio.run(self._process(generation_id))

    async def _process(self, generation_id: str) -> dict[str, Any]:
        generation = self.store.claim(generation_id)
        if generation is not None:
            self.store.append_event(
                generation_id,
                level="info",
                stage="processing",
                message="A geração saiu da fila e iniciou o processamento.",
            )
        else:
            generation = self.store.get(generation_id)
            if generation is None:
                raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
            if AvatarStatus(generation["status"]).is_terminal:
                return generation

        deadline = self.clock() + self.timeout_seconds
        temporary_output: Path | None = None
        try:
            provider_job_id = generation["provider_job_id"]
            if provider_job_id is None:
                provider_job = await self.provider.create_job(
                    _provider_input(generation),
                    idempotency_key=generation_id,
                    timeout_seconds=_remaining(deadline, self.clock),
                )
                generation = self.store.attach_provider_job(generation_id, provider_job.id)
                provider_job_id = provider_job.id
                self.store.append_event(
                    generation_id,
                    level="info",
                    stage="provider",
                    message="O provider aceitou a geração.",
                )

            while True:
                generation = self.store.get(generation_id)
                assert generation is not None
                if generation["cancellation_requested_at"] is not None:
                    await _attempt_cancel(
                        self.provider, provider_job_id, _cancel_budget(deadline, self.clock)
                    )
                    return self._cancel(generation_id)
                if self.clock() >= deadline:
                    await _attempt_cancel(
                        self.provider, provider_job_id, _cancel_budget(deadline, self.clock)
                    )
                    return self._fail(
                        generation_id,
                        code="AVATAR_PROVIDER_TIMEOUT",
                        message="O provider excedeu o tempo limite da geração.",
                    )

                provider_status = await self.provider.get_job_status(
                    provider_job_id,
                    timeout_seconds=_remaining(deadline, self.clock),
                )
                generation = self.store.get(generation_id)
                assert generation is not None
                if generation["cancellation_requested_at"] is not None:
                    await _attempt_cancel(
                        self.provider, provider_job_id, _cancel_budget(deadline, self.clock)
                    )
                    return self._cancel(generation_id)

                if provider_status.status in {AvatarStatus.QUEUED, AvatarStatus.PROCESSING}:
                    self._record_progress(generation, provider_status)
                elif provider_status.status is AvatarStatus.ENCODING:
                    generation = self._record_encoding(generation, provider_status)
                elif provider_status.status is AvatarStatus.COMPLETED:
                    if generation["status"] == AvatarStatus.PROCESSING:
                        generation, _ = self.store.transition_with_event(
                            generation_id,
                            status=AvatarStatus.ENCODING,
                            progress=_monotonic_progress(generation, provider_status.progress),
                            event_level="info",
                            event_stage="encoding",
                            event_message=(
                                "O provider concluiu a inferência e iniciou a codificação."
                            ),
                        )
                    ensure_private_directory(self.output_dir)
                    final_output = self.output_dir / f"{generation_id}.mp4"
                    temporary_output = self.output_dir / f".{generation_id}-{uuid4().hex}.tmp.mp4"
                    artifact = await self.provider.materialize_result(
                        provider_job_id,
                        temporary_output,
                        timeout_seconds=_remaining(deadline, self.clock),
                    )
                    latest = self.store.get(generation_id)
                    assert latest is not None
                    if latest["cancellation_requested_at"] is not None:
                        await _attempt_cancel(
                            self.provider,
                            provider_job_id,
                            _cancel_budget(deadline, self.clock),
                        )
                        return self._cancel(generation_id)
                    if self.clock() >= deadline:
                        await _attempt_cancel(
                            self.provider,
                            provider_job_id,
                            _cancel_budget(deadline, self.clock),
                        )
                        return self._fail(
                            generation_id,
                            code="AVATAR_PROVIDER_TIMEOUT",
                            message="O provider excedeu o tempo limite da geração.",
                        )
                    _validate_artifact(artifact, temporary_output, self.output_dir)
                    temporary_output.replace(final_output)
                    temporary_output = None
                    if os.name == "posix":
                        os.chmod(final_output, 0o600)
                    completed, _ = self.store.transition_with_event(
                        generation_id,
                        status=AvatarStatus.COMPLETED,
                        progress=100,
                        output_path=str(final_output),
                        output_mime_type="video/mp4",
                        output_size_bytes=artifact.size_bytes,
                        event_level="info",
                        event_stage="completed",
                        event_message="O vídeo de avatar foi concluído.",
                    )
                    return completed
                elif provider_status.status is AvatarStatus.FAILED:
                    return self._fail(
                        generation_id,
                        code=_safe_error_code(provider_status.error_code),
                        message=_safe_provider_message(provider_status.error_message),
                    )
                elif provider_status.status is AvatarStatus.CANCELLED:
                    return self._cancel(generation_id)
                await self.sleeper(
                    min(
                        self.poll_interval_seconds,
                        _remaining(deadline, self.clock),
                    )
                )
        except AvatarProviderError as error:
            return self._fail(
                generation_id,
                code=_safe_error_code(error.code),
                message=_safe_provider_message(error.message),
            )
        except Exception:
            return self._fail(
                generation_id,
                code="AVATAR_GENERATION_FAILED",
                message="Não foi possível concluir a geração do avatar.",
            )
        finally:
            if temporary_output is not None:
                temporary_output.unlink(missing_ok=True)

    def _record_progress(
        self, generation: dict[str, Any], provider_status: ProviderJobStatus
    ) -> None:
        progress = _monotonic_progress(generation, provider_status.progress)
        if progress == generation["progress"]:
            return
        updated = self.store.update_progress(generation["id"], progress)
        self.store.append_event(
            generation["id"],
            level="info",
            stage="processing",
            message="O provider atualizou o progresso da geração.",
            details={"progress": updated["progress"]},
        )

    def _record_encoding(
        self, generation: dict[str, Any], provider_status: ProviderJobStatus
    ) -> dict[str, Any]:
        progress = _monotonic_progress(generation, provider_status.progress)
        if generation["status"] == AvatarStatus.PROCESSING:
            updated, _ = self.store.transition_with_event(
                generation["id"],
                status=AvatarStatus.ENCODING,
                progress=progress,
                event_level="info",
                event_stage="encoding",
                event_message="O provider iniciou a codificação do vídeo.",
            )
            return updated
        if progress != generation["progress"]:
            return self.store.update_progress(generation["id"], progress)
        return generation

    def _fail(self, generation_id: str, *, code: str, message: str) -> dict[str, Any]:
        current = self.store.get(generation_id)
        if current is None:
            raise KeyError(f"Geração de avatar não encontrada: {generation_id}")
        if AvatarStatus(current["status"]).is_terminal:
            return current
        failed, _ = self.store.transition_with_event(
            generation_id,
            status=AvatarStatus.FAILED,
            progress=current["progress"],
            error_code=code,
            error_message=message,
            event_level="error",
            event_stage="failed",
            event_message=message,
        )
        return failed

    def _cancel(self, generation_id: str) -> dict[str, Any]:
        current = self.store.get(generation_id)
        assert current is not None
        if current["status"] == AvatarStatus.CANCELLED:
            return current
        cancelled, _ = self.store.transition_with_event(
            generation_id,
            status=AvatarStatus.CANCELLED,
            progress=current["progress"],
            event_level="info",
            event_stage="cancelled",
            event_message="A geração de avatar foi cancelada.",
        )
        return cancelled


class AvatarQueue:
    """One-worker local queue backed by durable avatar state."""

    def __init__(self, *, store: AvatarStore, runner: AvatarRunner) -> None:
        self.store = store
        self.runner = runner
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="avatar")
        self._started = False

    def start(self) -> list[Future[dict[str, Any]]]:
        if self._started:
            return []
        self._started = True
        return [self.submit(generation_id) for generation_id in self.store.recover_pending()]

    def submit(self, generation_id: str) -> Future[dict[str, Any]]:
        return self._executor.submit(self.runner.process, generation_id)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=True)


def _provider_input(generation: dict[str, Any]) -> AvatarProviderInput:
    return AvatarProviderInput(
        generation_id=generation["id"],
        image_path=Path(generation["image_path"]),
        audio_path=Path(generation["audio_path"]),
        prompt=generation["prompt"],
        negative_prompt=generation["negative_prompt"],
        resolution=generation["resolution"] or "720p",
        aspect_ratio=generation["aspect_ratio"] or "1:1",
        seed=generation["seed"],
    )


async def _attempt_cancel(
    provider: AvatarVideoProvider, provider_job_id: str, timeout_seconds: float
) -> None:
    try:
        await provider.cancel_job(provider_job_id, timeout_seconds=timeout_seconds)
    except Exception:
        return


def _monotonic_progress(generation: dict[str, Any], progress: int | None) -> int | None:
    current = generation["progress"]
    if progress is None or (current is not None and progress < current):
        return current
    return progress


def _remaining(deadline: float, clock: Callable[[], float]) -> float:
    remaining = deadline - clock()
    if remaining <= 0:
        raise AvatarProviderError(
            "AVATAR_PROVIDER_TIMEOUT", "O provider excedeu o tempo limite da geração."
        )
    return remaining


def _cancel_budget(deadline: float, clock: Callable[[], float]) -> float:
    return max(0.001, deadline - clock())


def _validate_artifact(artifact: ProviderArtifact, destination: Path, output_dir: Path) -> None:
    resolved_destination = destination.resolve()
    if (
        artifact.path.resolve() != resolved_destination
        or not resolved_destination.is_relative_to(output_dir.resolve())
        or artifact.mime_type != "video/mp4"
        or artifact.size_bytes <= 0
        or not resolved_destination.is_file()
        or resolved_destination.stat().st_size != artifact.size_bytes
    ):
        raise AvatarProviderError("AVATAR_STORAGE_FAILED", "O provider retornou um vídeo inválido")


def _safe_error_code(code: str | None) -> str:
    if isinstance(code, str) and re.fullmatch(r"AVATAR_[A-Z0-9_]{1,80}", code):
        return code
    return "AVATAR_GENERATION_FAILED"


def _safe_provider_message(message: str | None) -> str:
    normalized = " ".join(message.split())[:500] if isinstance(message, str) else ""
    return normalized or "Não foi possível concluir a geração do avatar."

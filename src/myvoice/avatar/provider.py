"""Provider-neutral contract for asynchronous avatar video generation."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from myvoice.avatar.domain import AvatarStatus

if TYPE_CHECKING:
    from myvoice.config import Settings


class AvatarProviderError(RuntimeError):
    """Safe provider error with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class AvatarProviderInput:
    generation_id: str
    image_path: Path
    audio_path: Path
    prompt: str | None = None
    negative_prompt: str | None = None
    resolution: str = "720p"
    aspect_ratio: str = "1:1"
    seed: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderJob:
    id: str
    status: AvatarStatus


@dataclass(frozen=True, slots=True)
class ProviderJobStatus:
    id: str
    status: AvatarStatus
    progress: int | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class ProviderArtifact:
    path: Path
    mime_type: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    healthy: bool
    message: str | None = None


class AvatarVideoProvider(Protocol):
    async def create_job(
        self,
        input_data: AvatarProviderInput,
        *,
        idempotency_key: str,
        timeout_seconds: float | None = None,
    ) -> ProviderJob: ...

    async def get_job_status(
        self, job_id: str, *, timeout_seconds: float | None = None
    ) -> ProviderJobStatus: ...

    async def materialize_result(
        self,
        job_id: str,
        destination: Path,
        *,
        timeout_seconds: float | None = None,
    ) -> ProviderArtifact: ...

    async def cancel_job(self, job_id: str, *, timeout_seconds: float | None = None) -> None: ...

    async def health_check(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...


def create_avatar_provider(settings: "Settings") -> AvatarVideoProvider:
    """Select a configured provider without importing an inference runtime."""
    if settings.avatar_provider == "mock":
        from myvoice.avatar.mock_provider import MockAvatarProvider

        return MockAvatarProvider(delay_seconds=settings.avatar_mock_delay_seconds)
    if settings.avatar_provider == "longcat":
        if not settings.avatar_service_url or not settings.avatar_service_api_key:
            raise AvatarProviderError(
                "AVATAR_PROVIDER_CONFIGURATION_INVALID",
                "A configuração do serviço LongCat está incompleta",
            )
        from myvoice.avatar.longcat_provider import LongCatAvatarProvider

        return LongCatAvatarProvider(
            service_url=settings.avatar_service_url,
            api_key=settings.avatar_service_api_key,
            max_output_bytes=settings.avatar_max_output_bytes,
            timeout_seconds=settings.avatar_job_timeout_seconds,
            max_duration_seconds=settings.avatar_max_duration_seconds,
        )
    raise AvatarProviderError(
        "AVATAR_PROVIDER_CONFIGURATION_INVALID", "O provider de avatar não é suportado"
    )

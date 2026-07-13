"""Runtime-only configuration for the internal GPU service."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    api_key: str = field(repr=False)
    data_dir: Path = Path("/data")
    backend: str = "longcat"
    repo_dir: Path = Path("/opt/LongCat-Video")
    weights_dir: Path = Path("/models/LongCat-Video-Avatar-1.5")
    gpu_count: int = 2
    max_image_bytes: int = 10 * 1024 * 1024
    max_audio_bytes: int = 25 * 1024 * 1024
    max_duration_seconds: float = 15
    max_output_bytes: int = 100 * 1024 * 1024
    max_active_jobs: int = 5
    job_timeout_seconds: float = 1800
    poll_interval_seconds: float = 0.25

    def __post_init__(self) -> None:
        if not self.api_key or any(character.isspace() for character in self.api_key):
            raise ValueError("AVATAR_SERVICE_API_KEY é obrigatória e não aceita espaços")
        if self.backend not in {"fake", "longcat"}:
            raise ValueError("AVATAR_SERVICE_BACKEND deve ser fake ou longcat")
        for name in (
            "gpu_count",
            "max_image_bytes",
            "max_audio_bytes",
            "max_duration_seconds",
            "max_output_bytes",
            "max_active_jobs",
            "job_timeout_seconds",
            "poll_interval_seconds",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} deve ser positivo")

    @property
    def database_path(self) -> Path:
        return self.data_dir / "avatar-service.sqlite3"

    @property
    def inputs_dir(self) -> Path:
        return self.data_dir / "inputs"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"

    @classmethod
    def from_env(cls) -> Settings:
        def value(name: str, default: str | None = None) -> str:
            result = os.getenv(name, default)
            if result is None:
                raise ValueError(f"{name} é obrigatória")
            return result

        return cls(
            api_key=value("AVATAR_SERVICE_API_KEY"),
            data_dir=Path(value("AVATAR_SERVICE_DATA_DIR", "/data")),
            backend=value("AVATAR_SERVICE_BACKEND", "longcat").strip().lower(),
            repo_dir=Path(value("AVATAR_SERVICE_LONGCAT_REPO_DIR", "/opt/LongCat-Video")),
            weights_dir=Path(
                value(
                    "AVATAR_SERVICE_LONGCAT_WEIGHTS_DIR",
                    "/models/LongCat-Video-Avatar-1.5",
                )
            ),
            gpu_count=int(value("AVATAR_SERVICE_GPU_COUNT", "2")),
            max_image_bytes=int(value("AVATAR_SERVICE_MAX_IMAGE_MB", "10")) * 1024 * 1024,
            max_audio_bytes=int(value("AVATAR_SERVICE_MAX_AUDIO_MB", "25")) * 1024 * 1024,
            max_duration_seconds=float(value("AVATAR_SERVICE_MAX_DURATION_SECONDS", "15")),
            max_output_bytes=int(value("AVATAR_SERVICE_MAX_OUTPUT_MB", "100")) * 1024 * 1024,
            max_active_jobs=int(value("AVATAR_SERVICE_MAX_ACTIVE_JOBS", "5")),
            job_timeout_seconds=float(value("AVATAR_SERVICE_JOB_TIMEOUT_SECONDS", "1800")),
            poll_interval_seconds=float(value("AVATAR_SERVICE_POLL_INTERVAL_SECONDS", "0.25")),
        )

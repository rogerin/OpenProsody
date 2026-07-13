"""Environment-based application settings."""

import os
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

LOCAL_TRUSTED_HOSTS = ("127.0.0.1", "localhost", "[::1]", "testserver")


def ensure_private_directory(path: Path) -> Path:
    """Create a local-data directory readable only by the current user on POSIX."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        os.chmod(path, 0o700)
    return path


@dataclass(frozen=True, slots=True)
class Settings:
    project_dir: Path
    data_dir: Path
    deepseek_api_key: str | None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    omnivoice_model: str = "k2-fsa/OmniVoice"
    device: str = "auto"
    host: str = "127.0.0.1"
    port: int = 8000
    max_upload_bytes: int = 25 * 1024 * 1024
    trusted_hosts: tuple[str, ...] = LOCAL_TRUSTED_HOSTS
    avatar_video_enabled: bool = False
    avatar_provider: str = "mock"
    avatar_access_mode: str = "local"
    avatar_max_image_bytes: int = 10 * 1024 * 1024
    avatar_max_audio_bytes: int = 25 * 1024 * 1024
    avatar_max_duration_seconds: int = 15
    avatar_job_timeout_seconds: int = 600
    avatar_poll_interval_seconds: float = 1.0
    avatar_max_active_jobs: int = 5
    avatar_retention_days: int = 7
    avatar_mock_delay_seconds: float = 0.1
    avatar_service_url: str | None = None
    avatar_service_api_key: str | None = field(default=None, repr=False)
    avatar_allow_insecure_service_http: bool = False
    avatar_max_output_bytes: int = 100 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.avatar_provider not in {"mock", "longcat"}:
            raise ValueError("avatar_provider deve ser mock ou longcat")
        if self.avatar_access_mode != "local":
            raise ValueError("avatar_access_mode suporta apenas local")
        finite_timings = (
            "avatar_poll_interval_seconds",
            "avatar_mock_delay_seconds",
        )
        for field_name in finite_timings:
            if not isfinite(getattr(self, field_name)):
                raise ValueError(f"{field_name} deve ser finito")
        positive_limits = (
            "avatar_max_image_bytes",
            "avatar_max_audio_bytes",
            "avatar_max_duration_seconds",
            "avatar_job_timeout_seconds",
            "avatar_poll_interval_seconds",
            "avatar_max_active_jobs",
            "avatar_retention_days",
            "avatar_max_output_bytes",
        )
        for field_name in positive_limits:
            if getattr(self, field_name) <= 0:
                raise ValueError(f"{field_name} deve ser maior que zero")
        if self.avatar_mock_delay_seconds < 0:
            raise ValueError("avatar_mock_delay_seconds não pode ser negativo")
        if self.avatar_service_api_key is not None and (
            not self.avatar_service_api_key
            or any(character.isspace() for character in self.avatar_service_api_key)
        ):
            raise ValueError("avatar_service_api_key não pode conter espaços")
        if self.avatar_service_url is not None:
            parsed_url = urlsplit(self.avatar_service_url)
            if (
                parsed_url.scheme not in {"http", "https"}
                or not parsed_url.hostname
                or parsed_url.username is not None
                or parsed_url.password is not None
                or parsed_url.query
                or parsed_url.fragment
            ):
                raise ValueError("avatar_service_url deve ser uma URL HTTP(S) segura")
            if (
                parsed_url.scheme == "http"
                and parsed_url.hostname not in {"localhost", "127.0.0.1", "::1"}
                and not self.avatar_allow_insecure_service_http
            ):
                raise ValueError("avatar_service_url deve usar HTTPS fora de endereços loopback")

    @property
    def database_path(self) -> Path:
        return self.data_dir / "myvoice.sqlite3"

    @property
    def voices_dir(self) -> Path:
        return self.data_dir / "voices"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"

    @property
    def avatar_dir(self) -> Path:
        return self.data_dir / "avatar"

    @property
    def avatar_inputs_dir(self) -> Path:
        return self.avatar_dir / "inputs"

    @property
    def avatar_outputs_dir(self) -> Path:
        return self.avatar_dir / "outputs"

    @classmethod
    def from_env(
        cls,
        *,
        project_dir: Path | None = None,
        env_file: Path | None = None,
    ) -> "Settings":
        root = Path(project_dir or Path.cwd()).resolve()
        resolved_env_file = Path(env_file or root / ".env")
        if resolved_env_file.is_file() and os.name == "posix":
            os.chmod(resolved_env_file, 0o600)
        file_values = dotenv_values(resolved_env_file)

        def value(name: str, default: str | None = None) -> str | None:
            environment_value = os.getenv(name)
            if environment_value is not None:
                return environment_value
            file_value = file_values.get(name)
            return str(file_value) if file_value is not None else default

        configured_data_dir = Path(value("MYVOICE_DATA_DIR", "data") or "data")
        data_dir = (
            configured_data_dir if configured_data_dir.is_absolute() else root / configured_data_dir
        )
        trusted_hosts = _trusted_hosts(
            value("MYVOICE_TRUSTED_HOSTS", ",".join(LOCAL_TRUSTED_HOSTS))
        )
        avatar_provider = (value("MYVOICE_AVATAR_PROVIDER", "mock") or "mock").strip().lower()
        if avatar_provider not in {"mock", "longcat"}:
            raise ValueError("MYVOICE_AVATAR_PROVIDER deve ser mock ou longcat")
        avatar_access_mode = (
            (value("MYVOICE_AVATAR_ACCESS_MODE", "local") or "local").strip().lower()
        )
        if avatar_access_mode != "local":
            raise ValueError("MYVOICE_AVATAR_ACCESS_MODE suporta apenas local")
        return cls(
            project_dir=root,
            data_dir=data_dir,
            deepseek_api_key=value("DEEPSEEK_API_KEY"),
            deepseek_base_url=value("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
            or "https://api.deepseek.com",
            deepseek_model=value("DEEPSEEK_MODEL", "deepseek-v4-flash") or "deepseek-v4-flash",
            omnivoice_model=value("OMNIVOICE_MODEL", "k2-fsa/OmniVoice") or "k2-fsa/OmniVoice",
            device=value("MYVOICE_DEVICE", "auto") or "auto",
            host=value("MYVOICE_HOST", "127.0.0.1") or "127.0.0.1",
            port=int(value("MYVOICE_PORT", "8000") or "8000"),
            max_upload_bytes=int(value("MYVOICE_MAX_UPLOAD_MB", "25") or "25") * 1024 * 1024,
            trusted_hosts=trusted_hosts,
            avatar_video_enabled=_environment_bool(
                value("MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED", "false"),
                "MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED",
            ),
            avatar_provider=avatar_provider,
            avatar_access_mode=avatar_access_mode,
            avatar_max_image_bytes=(
                int(value("MYVOICE_AVATAR_MAX_IMAGE_SIZE_MB", "10") or "10") * 1024 * 1024
            ),
            avatar_max_audio_bytes=(
                int(value("MYVOICE_AVATAR_MAX_AUDIO_SIZE_MB", "25") or "25") * 1024 * 1024
            ),
            avatar_max_duration_seconds=int(
                value("MYVOICE_AVATAR_MAX_DURATION_SECONDS", "15") or "15"
            ),
            avatar_job_timeout_seconds=int(
                value("MYVOICE_AVATAR_JOB_TIMEOUT_SECONDS", "600") or "600"
            ),
            avatar_poll_interval_seconds=float(
                value("MYVOICE_AVATAR_POLL_INTERVAL_SECONDS", "1") or "1"
            ),
            avatar_max_active_jobs=int(value("MYVOICE_AVATAR_MAX_ACTIVE_JOBS", "5") or "5"),
            avatar_retention_days=int(value("MYVOICE_AVATAR_RETENTION_DAYS", "7") or "7"),
            avatar_mock_delay_seconds=float(
                value("MYVOICE_AVATAR_MOCK_DELAY_SECONDS", "0.1") or "0.1"
            ),
            avatar_service_url=(value("MYVOICE_AVATAR_SERVICE_URL") or None),
            avatar_service_api_key=(value("MYVOICE_AVATAR_SERVICE_API_KEY") or None),
            avatar_allow_insecure_service_http=_environment_bool(
                value("MYVOICE_AVATAR_ALLOW_INSECURE_SERVICE_HTTP", "false"),
                "MYVOICE_AVATAR_ALLOW_INSECURE_SERVICE_HTTP",
            ),
            avatar_max_output_bytes=(
                int(value("MYVOICE_AVATAR_MAX_OUTPUT_SIZE_MB", "100") or "100") * 1024 * 1024
            ),
        )


def _trusted_hosts(raw_hosts: str | None) -> tuple[str, ...]:
    hosts = tuple(
        dict.fromkeys(host.strip() for host in (raw_hosts or "").split(",") if host.strip())
    )
    if not hosts:
        raise ValueError("MYVOICE_TRUSTED_HOSTS precisa ter ao menos um host")
    return hosts


def _environment_bool(raw_value: str | None, variable_name: str) -> bool:
    normalized = (raw_value or "").strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"{variable_name} deve ser um booleano")

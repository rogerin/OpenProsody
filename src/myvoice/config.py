"""Environment-based application settings."""

import os
from dataclasses import dataclass
from pathlib import Path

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

    @property
    def database_path(self) -> Path:
        return self.data_dir / "myvoice.sqlite3"

    @property
    def voices_dir(self) -> Path:
        return self.data_dir / "voices"

    @property
    def outputs_dir(self) -> Path:
        return self.data_dir / "outputs"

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
        )


def _trusted_hosts(raw_hosts: str | None) -> tuple[str, ...]:
    hosts = tuple(
        dict.fromkeys(host.strip() for host in (raw_hosts or "").split(",") if host.strip())
    )
    if not hosts:
        raise ValueError("MYVOICE_TRUSTED_HOSTS precisa ter ao menos um host")
    return hosts

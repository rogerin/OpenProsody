from importlib.util import find_spec

import pytest


def test_loads_local_paths_and_secret_from_dotenv(tmp_path, monkeypatch) -> None:
    try:
        spec = find_spec("myvoice.config")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the settings module must exist"

    from myvoice.config import Settings

    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "DEEPSEEK_API_KEY=test-secret",
                "MYVOICE_DEVICE=cpu",
                "MYVOICE_TRUSTED_HOSTS=voz.exemplo.com, app.exemplo.com",
                "",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("MYVOICE_DEVICE", raising=False)

    settings = Settings.from_env(project_dir=tmp_path, env_file=env_file)

    assert settings.deepseek_api_key == "test-secret"
    assert settings.device == "cpu"
    assert settings.data_dir == tmp_path / "data"
    assert settings.database_path == tmp_path / "data" / "myvoice.sqlite3"
    assert settings.voices_dir == tmp_path / "data" / "voices"
    assert settings.outputs_dir == tmp_path / "data" / "outputs"
    assert settings.trusted_hosts == ("voz.exemplo.com", "app.exemplo.com")


def test_uses_loopback_hosts_by_default_for_the_local_studio(tmp_path) -> None:
    from myvoice.config import Settings

    settings = Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")

    assert settings.trusted_hosts == ("127.0.0.1", "localhost", "[::1]", "testserver")


def test_avatar_settings_are_disabled_and_local_by_default(tmp_path) -> None:
    from myvoice.config import Settings

    settings = Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")

    assert settings.avatar_video_enabled is False
    assert settings.avatar_provider == "mock"
    assert settings.avatar_access_mode == "local"
    assert settings.avatar_max_image_bytes == 10 * 1024 * 1024
    assert settings.avatar_max_audio_bytes == 25 * 1024 * 1024
    assert settings.avatar_max_duration_seconds == 15
    assert settings.avatar_job_timeout_seconds == 600
    assert settings.avatar_poll_interval_seconds == 1
    assert settings.avatar_max_active_jobs == 5
    assert settings.avatar_retention_days == 7
    assert settings.avatar_mock_delay_seconds == 0.1
    assert settings.avatar_dir == tmp_path / "data" / "avatar"
    assert settings.avatar_inputs_dir == tmp_path / "data" / "avatar" / "inputs"
    assert settings.avatar_outputs_dir == tmp_path / "data" / "avatar" / "outputs"


def test_loads_avatar_settings_from_prefixed_environment(tmp_path, monkeypatch) -> None:
    from myvoice.config import Settings

    values = {
        "MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED": "true",
        "MYVOICE_AVATAR_PROVIDER": "longcat",
        "MYVOICE_AVATAR_ACCESS_MODE": "local",
        "MYVOICE_AVATAR_MAX_IMAGE_SIZE_MB": "8",
        "MYVOICE_AVATAR_MAX_AUDIO_SIZE_MB": "18",
        "MYVOICE_AVATAR_MAX_DURATION_SECONDS": "12",
        "MYVOICE_AVATAR_JOB_TIMEOUT_SECONDS": "480",
        "MYVOICE_AVATAR_POLL_INTERVAL_SECONDS": "2.5",
        "MYVOICE_AVATAR_MAX_ACTIVE_JOBS": "3",
        "MYVOICE_AVATAR_RETENTION_DAYS": "4",
        "MYVOICE_AVATAR_MOCK_DELAY_SECONDS": "0.25",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    settings = Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")

    assert settings.avatar_video_enabled is True
    assert settings.avatar_provider == "longcat"
    assert settings.avatar_access_mode == "local"
    assert settings.avatar_max_image_bytes == 8 * 1024 * 1024
    assert settings.avatar_max_audio_bytes == 18 * 1024 * 1024
    assert settings.avatar_max_duration_seconds == 12
    assert settings.avatar_job_timeout_seconds == 480
    assert settings.avatar_poll_interval_seconds == 2.5
    assert settings.avatar_max_active_jobs == 3
    assert settings.avatar_retention_days == 4
    assert settings.avatar_mock_delay_seconds == 0.25


@pytest.mark.parametrize("raw_value", ["1", "yes", "on", "TRUE"])
def test_accepts_explicit_true_values_for_avatar_feature_flag(
    tmp_path, monkeypatch, raw_value
) -> None:
    from myvoice.config import Settings

    monkeypatch.setenv("MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED", raw_value)

    settings = Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")

    assert settings.avatar_video_enabled is True


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("MYVOICE_AVATAR_PROVIDER", "unknown", "MYVOICE_AVATAR_PROVIDER"),
        ("MYVOICE_AVATAR_ACCESS_MODE", "public", "MYVOICE_AVATAR_ACCESS_MODE"),
        ("MYVOICE_AVATAR_ACCESS_MODE", "tenant", "MYVOICE_AVATAR_ACCESS_MODE"),
    ],
)
def test_rejects_unsupported_avatar_provider_and_non_local_access(
    tmp_path, monkeypatch, name, value, message
) -> None:
    from myvoice.config import Settings

    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=message):
        Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("avatar_provider", "unknown", "avatar_provider"),
        ("avatar_access_mode", "public", "avatar_access_mode"),
    ],
)
def test_direct_settings_construction_cannot_bypass_avatar_safety(
    tmp_path, field, value, message
) -> None:
    from myvoice.config import Settings

    arguments = {
        "project_dir": tmp_path,
        "data_dir": tmp_path / "data",
        "deepseek_api_key": None,
        field: value,
    }

    with pytest.raises(ValueError, match=message):
        Settings(**arguments)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("avatar_max_image_bytes", 0),
        ("avatar_max_audio_bytes", -1),
        ("avatar_max_duration_seconds", 0),
        ("avatar_job_timeout_seconds", 0),
        ("avatar_poll_interval_seconds", 0),
        ("avatar_max_active_jobs", 0),
        ("avatar_retention_days", 0),
        ("avatar_mock_delay_seconds", -0.1),
    ],
)
def test_rejects_invalid_avatar_operational_limits(tmp_path, field, value) -> None:
    from myvoice.config import Settings

    arguments = {
        "project_dir": tmp_path,
        "data_dir": tmp_path / "data",
        "deepseek_api_key": None,
        field: value,
    }

    with pytest.raises(ValueError, match=field):
        Settings(**arguments)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("avatar_poll_interval_seconds", float("nan")),
        ("avatar_poll_interval_seconds", float("inf")),
        ("avatar_mock_delay_seconds", float("nan")),
        ("avatar_mock_delay_seconds", float("inf")),
    ],
)
def test_rejects_non_finite_avatar_timing_values(tmp_path, field, value) -> None:
    from myvoice.config import Settings

    arguments = {
        "project_dir": tmp_path,
        "data_dir": tmp_path / "data",
        "deepseek_api_key": None,
        field: value,
    }

    with pytest.raises(ValueError, match=field):
        Settings(**arguments)


def test_loads_avatar_service_configuration_without_exposing_key(tmp_path, monkeypatch) -> None:
    from myvoice.config import Settings

    monkeypatch.setenv("MYVOICE_AVATAR_SERVICE_URL", "https://avatar.internal")
    monkeypatch.setenv("MYVOICE_AVATAR_SERVICE_API_KEY", "super-secret")
    monkeypatch.setenv("MYVOICE_AVATAR_MAX_OUTPUT_SIZE_MB", "80")

    settings = Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")

    assert settings.avatar_service_url == "https://avatar.internal"
    assert settings.avatar_service_api_key == "super-secret"
    assert settings.avatar_max_output_bytes == 80 * 1024 * 1024
    assert "super-secret" not in repr(settings)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://avatar.internal",
        "https://user:password@avatar.internal",
        "https://avatar.internal?token=secret",
        "https://avatar.internal/#fragment",
        "not-a-url",
    ],
)
def test_rejects_unsafe_avatar_service_urls(tmp_path, url) -> None:
    from myvoice.config import Settings

    with pytest.raises(ValueError, match="avatar_service_url"):
        Settings(
            project_dir=tmp_path,
            data_dir=tmp_path / "data",
            deepseek_api_key=None,
            avatar_service_url=url,
        )


def test_mock_and_disabled_avatar_do_not_require_service_credentials(tmp_path) -> None:
    from myvoice.config import Settings

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        avatar_provider="mock",
        avatar_video_enabled=False,
    )

    assert settings.avatar_service_url is None
    assert settings.avatar_service_api_key is None


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:9000",
        "http://127.0.0.1:9000",
        "http://[::1]:9000",
    ],
)
def test_allows_http_avatar_service_only_on_explicit_loopback_hosts(tmp_path, url) -> None:
    from myvoice.config import Settings

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        avatar_service_url=url,
    )

    assert settings.avatar_service_url == url


def test_rejects_non_loopback_http_service_without_explicit_opt_in(tmp_path) -> None:
    from myvoice.config import Settings

    with pytest.raises(ValueError, match="HTTPS"):
        Settings(
            project_dir=tmp_path,
            data_dir=tmp_path / "data",
            deepseek_api_key=None,
            avatar_service_url="http://avatar.internal",
        )


def test_explicit_insecure_http_opt_in_is_loaded_from_environment(tmp_path, monkeypatch) -> None:
    from myvoice.config import Settings

    monkeypatch.setenv("MYVOICE_AVATAR_SERVICE_URL", "http://avatar.internal")
    monkeypatch.setenv("MYVOICE_AVATAR_ALLOW_INSECURE_SERVICE_HTTP", "true")

    settings = Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")

    assert settings.avatar_allow_insecure_service_http is True
    assert settings.avatar_service_url == "http://avatar.internal"
    assert "avatar_allow_insecure_service_http=True" in repr(settings)


def test_direct_insecure_http_opt_in_allows_non_loopback_service(tmp_path) -> None:
    from myvoice.config import Settings

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        avatar_service_url="http://avatar.internal",
        avatar_allow_insecure_service_http=True,
    )

    assert settings.avatar_service_url == "http://avatar.internal"


@pytest.mark.parametrize("api_key", ["", " ", "\t\n", " secret", "secret ", "sec ret"])
def test_rejects_blank_avatar_service_api_key_directly(tmp_path, api_key) -> None:
    from myvoice.config import Settings

    with pytest.raises(ValueError, match="avatar_service_api_key"):
        Settings(
            project_dir=tmp_path,
            data_dir=tmp_path / "data",
            deepseek_api_key=None,
            avatar_service_api_key=api_key,
        )


def test_rejects_blank_avatar_service_api_key_from_environment(tmp_path, monkeypatch) -> None:
    from myvoice.config import Settings

    monkeypatch.setenv("MYVOICE_AVATAR_SERVICE_API_KEY", "   ")

    with pytest.raises(ValueError, match="avatar_service_api_key"):
        Settings.from_env(project_dir=tmp_path, env_file=tmp_path / ".missing-env")

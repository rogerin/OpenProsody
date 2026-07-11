from importlib.util import find_spec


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

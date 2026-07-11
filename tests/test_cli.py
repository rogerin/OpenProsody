from importlib.util import find_spec

from myvoice.config import Settings


def test_cli_starts_the_local_server_with_environment_settings(tmp_path, monkeypatch) -> None:
    try:
        spec = find_spec("myvoice.__main__")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the CLI entry point must exist"

    import uvicorn

    from myvoice import __main__

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        host="127.0.0.1",
        port=8123,
    )
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        __main__.Settings,
        "from_env",
        classmethod(lambda _cls: settings),
    )
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs)))

    __main__.main()

    assert calls == [
        (
            ("myvoice.api:create_app",),
            {
                "factory": True,
                "host": "127.0.0.1",
                "port": 8123,
                "reload": False,
            },
        )
    ]


def test_cli_refuses_to_expose_voice_data_on_the_network(tmp_path, monkeypatch) -> None:
    import pytest
    import uvicorn

    from myvoice import __main__

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        host="0.0.0.0",
        port=8123,
    )
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        __main__.Settings,
        "from_env",
        classmethod(lambda _cls: settings),
    )
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append((args, kwargs)))

    with pytest.raises(ValueError, match="somente local"):
        __main__.main()

    assert calls == []

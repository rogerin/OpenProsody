import os
import stat

import pytest

from myvoice.config import Settings


@pytest.mark.skipif(
    os.name != "posix", reason="POSIX permission bits are required only on macOS/Linux"
)
def test_keeps_local_data_private_to_the_current_user(tmp_path) -> None:
    from myvoice.api import create_app

    class Adapter:
        available = False
        model = "deepseek-v4-flash"

    class Queue:
        def start(self) -> list:
            return []

        def shutdown(self) -> None:
            return None

        def submit(self, _synthesis_id: str) -> None:
            return None

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
    )
    create_app(settings=settings, regional_adapter=Adapter(), synthesis_queue=Queue())

    assert stat.S_IMODE(settings.data_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(settings.voices_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(settings.outputs_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(settings.database_path.stat().st_mode) == 0o600


def test_container_does_not_trust_arbitrary_forwarded_client_addresses() -> None:
    dockerfile = (__import__("pathlib").Path(__file__).parents[1] / "Dockerfile").read_text()

    assert '"--forwarded-allow-ips", "*"' not in dockerfile
    assert "ENV FORWARDED_ALLOW_IPS=127.0.0.1" in dockerfile

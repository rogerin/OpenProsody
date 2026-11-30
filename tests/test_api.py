import io
import math
import struct
import wave
from importlib.util import find_spec

from fastapi.testclient import TestClient

from myvoice.config import Settings


class _NoopQueue:
    def __init__(self) -> None:
        self.submitted: list[str] = []

    def start(self) -> list:
        return []

    def submit(self, synthesis_id: str) -> None:
        self.submitted.append(synthesis_id)

    def shutdown(self) -> None:
        return None


class _FakeAdapter:
    available = True
    model = "deepseek-v4-flash"

    def adapt(self, *, state_code: str, text: str) -> str:
        return f"[{state_code}] {text}"


def _settings(tmp_path) -> Settings:
    return Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key="test-key",
        device="cpu",
    )


def _reference_wav(duration: float = 4.0) -> bytes:
    output = io.BytesIO()
    sample_rate = 16_000
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(sample_rate)
        frames = b"".join(
            struct.pack(
                "<h",
                int(8_000 * math.sin(2 * math.pi * 220 * index / sample_rate)),
            )
            for index in range(int(duration * sample_rate))
        )
        audio.writeframes(frames)
    return output.getvalue()


def test_does_not_close_an_injected_regional_adapter(tmp_path) -> None:
    from myvoice.api import create_app

    class CloseAwareAdapter(_FakeAdapter):
        closed = False

        def close(self) -> None:
            self.closed = True

    adapter = CloseAwareAdapter()
    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=adapter,
        synthesis_queue=_NoopQueue(),
    )

    with TestClient(app):
        pass

    assert adapter.closed is False


def test_reports_local_capabilities_and_northeastern_states(tmp_path) -> None:
    try:
        spec = find_spec("myvoice.api")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the FastAPI application module must exist"

    from myvoice.api import create_app

    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )
    with TestClient(app) as client:
        health = client.get("/api/health")
        capabilities = client.get("/api/capabilities")

    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert capabilities.status_code == 200
    assert capabilities.json()["deepseek"]["available"] is True
    assert capabilities.json()["deepseek"]["model"] == "deepseek-v4-flash"
    assert capabilities.json()["states"] == {
        "AL": "Alagoas",
        "BA": "Bahia",
        "CE": "Ceará",
        "MA": "Maranhão",
        "PB": "Paraíba",
        "PE": "Pernambuco",
        "PI": "Piauí",
        "RN": "Rio Grande do Norte",
        "SE": "Sergipe",
    }


def test_requires_consent_then_persists_and_deletes_a_voice(tmp_path) -> None:
    from myvoice.api import create_app

    queue = _NoopQueue()
    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=queue,
    )
    form = {
        "name": "Minha voz cearense",
        "transcript": "Hoje eu acordei cedo e fui tomar café.",
    }
    upload = {"audio": ("referencia.wav", _reference_wav(), "audio/wav")}

    with TestClient(app) as client:
        refused = client.post(
            "/api/voices",
            data={**form, "consent": "false"},
            files=upload,
        )
        created = client.post(
            "/api/voices",
            data={**form, "consent": "true"},
            files=upload,
        )
        voices = client.get("/api/voices")

        assert refused.status_code == 400
        assert "consentimento" in refused.json()["detail"].lower()
        assert created.status_code == 201
        voice = created.json()
        assert voice["name"] == "Minha voz cearense"
        assert 3.95 <= voice["duration_seconds"] <= 4.05
        assert "reference_path" not in voice
        assert voices.json() == [voice]
        stored_path = app.state.store.get_voice(voice["id"])["reference_path"]
        assert tmp_path in __import__("pathlib").Path(stored_path).parents

        deleted = client.delete(f"/api/voices/{voice['id']}")
        missing = client.get(f"/api/voices/{voice['id']}")

    assert deleted.status_code == 204
    assert missing.status_code == 404
    assert not __import__("pathlib").Path(stored_path).exists()


def test_adapts_for_selected_state_and_saves_both_texts_in_sqlite(tmp_path) -> None:
    from myvoice.api import create_app

    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )
    with TestClient(app) as client:
        response = client.post(
            "/api/adaptations",
            json={
                "state_code": "CE",
                "text": "Eu estou chegando em breve.",
            },
        )

    assert response.status_code == 201
    adaptation = response.json()
    assert adaptation["state_code"] == "CE"
    assert adaptation["original_text"] == "Eu estou chegando em breve."
    assert adaptation["adapted_text"] == "[CE] Eu estou chegando em breve."
    assert adaptation["model"] == "deepseek-v4-flash"
    assert app.state.store.get_adaptation(adaptation["id"]) == adaptation


def test_queues_synthesis_with_reviewed_text_and_serves_completed_audio(tmp_path) -> None:
    from myvoice.api import create_app

    queue = _NoopQueue()
    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=queue,
    )
    reference = tmp_path / "data" / "voices" / "voice" / "reference.wav"
    reference.parent.mkdir(parents=True)
    reference.write_bytes(b"RIFF-reference")
    voice = app.state.store.create_voice(
        name="Minha voz",
        transcript="Uma transcrição exata.",
        reference_path=str(reference),
        reference_sha256="e" * 64,
        duration_seconds=5.0,
    )
    adaptation = app.state.store.create_adaptation(
        state_code="CE",
        original_text="Estou muito feliz em receber vocês.",
        adapted_text="Tô feliz demais de receber vocês.",
        model="deepseek-v4-flash",
    )

    with TestClient(app) as client:
        created = client.post(
            "/api/syntheses",
            json={
                "voice_id": voice["id"],
                "adaptation_id": adaptation["id"],
                "state_code": "CE",
                "original_text": adaptation["original_text"],
                "spoken_text": adaptation["adapted_text"],
                "speed": 1.0,
                "steps": 16,
            },
        )

        assert created.status_code == 202
        synthesis = created.json()
        assert synthesis["status"] == "queued"
        assert synthesis["spoken_text"] == "Tô feliz demais de receber vocês."
        assert synthesis["audio_url"] is None
        assert queue.submitted == [synthesis["id"]]
        assert client.get(f"/api/syntheses/{synthesis['id']}").json() == synthesis
        logs = client.get(f"/api/syntheses/{synthesis['id']}/logs")
        assert logs.status_code == 200
        assert logs.json()[0]["level"] == "info"
        assert logs.json()[0]["message"] == "A leitura entrou na fila local."

        output = tmp_path / "data" / "outputs" / f"{synthesis['id']}.wav"
        output.write_bytes(b"RIFF-audio")
        app.state.store.update_synthesis_status(
            synthesis["id"], status="completed", output_path=str(output)
        )
        completed = client.get(f"/api/syntheses/{synthesis['id']}").json()
        audio = client.get(completed["audio_url"])

    assert completed["status"] == "completed"
    assert completed["audio_url"] == f"/api/syntheses/{synthesis['id']}/audio"
    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/wav"
    assert audio.content == b"RIFF-audio"


def test_serves_the_local_voice_studio_interface(tmp_path) -> None:
    from myvoice.api import create_app

    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )
    with TestClient(app) as client:
        page = client.get("/")
        script = client.get("/static/app.js")
        stylesheet = client.get("/static/styles.css")
        favicon = client.get("/static/favicon.svg")

    assert page.status_code == 200
    assert "MeuSotaque" in page.text
    assert "Adapte o texto" in page.text
    assert 'id="current-job-logs"' in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["x-frame-options"] == "DENY"
    assert script.status_code == 200
    assert "loadSynthesisLogs" in script.text
    assert stylesheet.status_code == 200
    assert favicon.status_code == 200
    assert favicon.headers["content-type"] == "image/svg+xml"


def test_does_not_delete_a_voice_while_it_has_active_jobs(tmp_path) -> None:
    from myvoice.api import create_app

    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )
    reference = tmp_path / "data" / "voices" / "voice" / "reference.wav"
    reference.parent.mkdir(parents=True)
    reference.write_bytes(b"RIFF-reference")
    voice = app.state.store.create_voice(
        name="Voz em uso",
        transcript="Transcrição.",
        reference_path=str(reference),
        reference_sha256="f" * 64,
        duration_seconds=5.0,
    )
    app.state.store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Texto",
        spoken_text="Texto",
        speed=1.0,
        steps=16,
    )

    with TestClient(app) as client:
        response = client.delete(f"/api/voices/{voice['id']}")

    assert response.status_code == 409
    assert "fila" in response.json()["detail"].lower()
    assert app.state.store.get_voice(voice["id"]) is not None


def test_rejects_hostile_hosts_and_cross_origin_mutations(tmp_path) -> None:
    from myvoice.api import create_app

    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )
    with TestClient(app) as client:
        hostile_host = client.get("/api/health", headers={"Host": "attacker.example"})
        hostile_origin = client.post(
            "/api/adaptations",
            headers={"Origin": "https://attacker.example"},
            json={"state_code": "CE", "text": "Texto"},
        )
        health = client.get("/api/health")

    assert hostile_host.status_code == 400
    assert hostile_origin.status_code == 403
    assert health.headers["cache-control"] == "no-store"
    assert health.headers["x-content-type-options"] == "nosniff"


def test_allows_the_configured_reverse_proxy_host_for_a_deployment(tmp_path) -> None:
    from myvoice.api import create_app

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key="test-key",
        trusted_hosts=("voz.exemplo.com",),
    )
    app = create_app(
        settings=settings,
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )

    with TestClient(app) as client:
        accepted = client.get("/api/health", headers={"Host": "voz.exemplo.com"})
        rejected = client.get("/api/health", headers={"Host": "outra.exemplo.com"})

    assert accepted.status_code == 200
    assert rejected.status_code == 400


def test_rejects_a_second_server_using_the_same_sqlite_directory(tmp_path) -> None:
    import pytest

    from myvoice.api import create_app

    settings = _settings(tmp_path)
    first = create_app(
        settings=settings,
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )
    second = create_app(
        settings=settings,
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )

    with TestClient(first), pytest.raises(RuntimeError, match="já está usando"), TestClient(second):
        pass


def test_requires_the_original_text_to_match_the_saved_adaptation(tmp_path) -> None:
    from myvoice.api import create_app

    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_FakeAdapter(),
        synthesis_queue=_NoopQueue(),
    )
    reference = tmp_path / "data" / "voices" / "voice" / "reference.wav"
    reference.parent.mkdir(parents=True)
    reference.write_bytes(b"RIFF-reference")
    voice = app.state.store.create_voice(
        name="Voz",
        transcript="Transcrição.",
        reference_path=str(reference),
        reference_sha256="3" * 64,
        duration_seconds=5.0,
    )
    adaptation = app.state.store.create_adaptation(
        state_code="CE",
        original_text="Texto original",
        adapted_text="Texto adaptado",
        model="deepseek-v4-flash",
    )

    with TestClient(app) as client:
        response = client.post(
            "/api/syntheses",
            json={
                "voice_id": voice["id"],
                "adaptation_id": adaptation["id"],
                "state_code": "CE",
                "original_text": "Outro texto",
                "spoken_text": "Edição final permitida",
                "speed": 1.0,
                "steps": 16,
            },
        )

    assert response.status_code == 422
    assert "original" in response.json()["detail"].lower()
